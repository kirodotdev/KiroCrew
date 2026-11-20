"""``canvas_ops`` edits a JSON Canvas document by steps, keeping what it does not touch."""

from __future__ import annotations

import json

import pytest

from kiro_crew.surfaces import canvas_ops as ops


def _doc() -> dict:
    return {
        "kirocanvas": 1,
        "nodes": [
            {
                "id": "todo",
                "type": "group",
                "shape": "section",
                "x": 0,
                "y": 0,
                "width": 300,
                "height": 600,
                "label": "To do",
                "swatch": "smoke",
            },
            {
                "id": "a",
                "type": "text",
                "shape": "sticky",
                "x": 24,
                "y": 48,
                "width": 200,
                "height": 200,
                "text": "A",
                "swatch": "yellow",
                "extra": {"kept": True},
            },
            {"id": "pic", "type": "file", "file": "x.png", "x": 900, "y": 0},
        ],
        "edges": [],
        "custom": "kept",
    }


def test_each_step_writes_the_stored_form_the_editor_reads() -> None:
    out, made = ops.apply(
        _doc(),
        [
            {
                "op": "add",
                "id": "doing",
                "kind": "section",
                "x": 348,
                "y": 0,
                "w": 300,
                "h": 600,
                "text": "Doing",
            },
            {"op": "add", "id": "b", "kind": "sticky", "x": 372, "y": 48, "text": "B"},
            {"op": "move", "id": "a", "x": 372, "y": 300},
            {"op": "text", "id": "doing", "text": "In progress"},
            {"op": "style", "id": "b", "color": "red"},
            {"op": "connect", "id": "l1", "from": "a", "to": "b"},
        ],
    )
    assert made == ["doing", "b", "l1"]
    by = {n["id"]: n for n in out["nodes"]}
    assert by["doing"] == {
        "id": "doing",
        "type": "group",
        "x": 348,
        "y": 0,
        "width": 300,
        "height": 600,
        "label": "In progress",
        "shape": "section",
        "swatch": "smoke",
    }
    assert by["b"]["width"] == 200 and by["b"]["swatch"] == "red" and by["b"]["type"] == "text"
    assert (by["a"]["x"], by["a"]["y"], by["a"]["extra"]) == (372, 300, {"kept": True})
    assert out["edges"] == [
        {"id": "l1", "fromNode": "a", "fromEnd": "none", "toNode": "b", "toEnd": "arrow"}
    ]
    # Sections stay behind the shapes; a node it cannot draw and unknown top-level fields stay.
    assert [n["id"] for n in out["nodes"]][:2] == ["todo", "doing"]
    assert by["pic"] == _doc()["nodes"][2] and out["custom"] == "kept"


def test_a_batch_applies_whole_or_not_at_all() -> None:
    doc = _doc()
    with pytest.raises(ops.CanvasOpError) as err:
        ops.apply(
            doc,
            [
                {"op": "add", "id": "b", "kind": "sticky", "x": 0, "y": 0},
                {"op": "move", "id": "nope", "x": 1},
            ],
        )
    assert err.value.index == 1
    assert doc == _doc()


def test_deleting_a_shape_takes_its_lines() -> None:
    doc = _doc()
    doc["edges"] = [{"id": "l1", "fromNode": "a", "toNode": "todo"}]
    out, _ = ops.apply(doc, [{"op": "delete", "id": "a"}])
    assert [n["id"] for n in out["nodes"]] == ["todo", "pic"]
    assert out["edges"] == []


def test_ids_are_unique_and_made_when_missing() -> None:
    with pytest.raises(ops.CanvasOpError, match="already used"):
        ops.apply(_doc(), [{"op": "add", "id": "a", "kind": "sticky", "x": 0, "y": 0}])
    out, made = ops.apply(_doc(), [{"op": "add", "kind": "rect", "x": 0, "y": 0}])
    assert len(made) == 1 and made[0] not in {"todo", "a", "pic"}


@pytest.mark.parametrize(
    "step",
    [
        {"op": "add", "kind": "blob", "x": 0, "y": 0},
        {"op": "add", "kind": "sticky", "x": "1", "y": 0},
        {"op": "add", "kind": "sticky", "x": 0, "y": 0, "color": "chartreuse"},
        {"op": "add", "kind": "sticky", "x": 0, "y": 0, "w": 3},
        {"op": "style", "id": "a"},
        {"op": "connect", "from": "a", "to": "a"},
        {"op": "teleport", "id": "a"},
    ],
)
def test_a_bad_step_is_refused_with_its_reason(step: dict) -> None:
    with pytest.raises(ops.CanvasOpError):
        ops.apply(_doc(), [step])


def test_a_protected_section_and_what_is_inside_it_cannot_change() -> None:
    rules = [{"anchor": {"section": "todo"}, "rule": "deny"}]
    for step in (
        {"op": "text", "id": "a", "text": "x"},
        {"op": "text", "id": "todo", "text": "x"},
        {"op": "add", "kind": "sticky", "x": 40, "y": 300},
        {"op": "move", "id": "a", "x": 2000, "y": 0},
    ):
        with pytest.raises(ops.CanvasOpError, match="protected"):
            ops.apply(_doc(), [step], access_rules=rules)
    out, _ = ops.apply(
        _doc(), [{"op": "add", "kind": "sticky", "x": 2000, "y": 0}], access_rules=rules
    )
    assert len(out["nodes"]) == 4


def test_deny_by_default_allows_only_the_listed_sections() -> None:
    rules = [{"anchor": {"section": "todo"}, "rule": "allow"}]
    ops.apply(
        _doc(), [{"op": "text", "id": "a", "text": "ok"}], access_default="deny", access_rules=rules
    )
    with pytest.raises(ops.CanvasOpError, match="protected"):
        ops.apply(
            _doc(),
            [{"op": "add", "kind": "sticky", "x": 2000, "y": 0}],
            access_default="deny",
            access_rules=rules,
        )


def test_an_empty_artifact_is_an_empty_canvas_and_round_trips() -> None:
    doc = ops.parse("")
    out, _ = ops.apply(doc, [{"op": "add", "id": "s", "kind": "section", "x": 0, "y": 0}])
    assert json.loads(ops.serialize(out))["nodes"][0]["id"] == "s"
    with pytest.raises(ValueError):
        ops.parse("not json")


def test_a_batch_has_a_size_limit() -> None:
    steps = [{"op": "add", "kind": "sticky", "x": i, "y": 0} for i in range(ops.MAX_STEPS + 1)]
    with pytest.raises(ops.CanvasOpError, match="at most"):
        ops.apply(_doc(), steps)
