"""Board modes: Thinking (a walk-through) and Diagram (one living diagram) share the
diagram engine and differ in their brief; a frame sent again is redrawn in place."""

from __future__ import annotations

import pytest

from kiro_crew.surfaces import briefs
from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_summary as cs

SYSTEM = [
    {"op": "add", "id": "a", "type": "service", "text": "API"},
    {"op": "add", "id": "b", "type": "database", "text": "DB"},
    {"op": "frame", "id": "f", "label": "Core", "rows": [["a", "b"]]},
    {"op": "connect", "from": "a", "to": "b", "id": "l1"},
]


def _by_id(doc: dict) -> dict:
    return {n["id"]: n for n in doc["nodes"]}


@pytest.mark.parametrize("mode", ["thinking", "diagram"])
def test_both_modes_draw_as_diagrams(mode: str) -> None:
    doc, _ = ops.apply(ops.parse(""), [{"op": "mode", "mode": mode}, *SYSTEM])
    assert doc["mode"] == mode and D.drawn_as_diagram(doc)
    assert f"({mode} mode)" in cs.summarize(doc)
    ops.apply(doc, [{"op": "mermaid", "id": "m", "source": "flowchart TB\n x --> y"}])


def test_whiteboard_drops_the_mode() -> None:
    doc, _ = ops.apply(ops.parse(""), [{"op": "mode", "mode": "thinking"}])
    doc, _ = ops.apply(doc, [{"op": "mode", "mode": "whiteboard"}])
    assert "mode" not in doc and not D.drawn_as_diagram(doc)


def test_each_mode_gets_its_own_brief() -> None:
    thinking = briefs.brief_for("canvas", "b", "thinking")
    diagram = briefs.brief_for("canvas", "b", "diagram")
    assert "THINKING MODE" in thinking and "ADDING TO A BOARD" in thinking
    assert "DIAGRAM MODE" in diagram and "CHANGING THE BOARD" in diagram
    assert "How to work this board" in diagram and "ADDING TO A BOARD" not in diagram
    for text in (thinking, diagram):
        assert '"op":"frame"' in text and "REVIEW." in text and "{{" not in text


def test_a_frame_sent_again_is_redrawn_round_its_new_members() -> None:
    doc, _ = ops.apply(ops.parse(""), [{"op": "mode", "mode": "diagram"}, *SYSTEM])
    doc, _ = ops.apply(
        doc,
        [
            {"op": "add", "id": "c", "type": "cache", "text": "Cache"},
            {"op": "frame", "id": "f", "label": "Core", "rows": [["a", "c", "b"]]},
        ],
    )
    by = _by_id(doc)
    f = by["f"]
    for i in ("a", "b", "c"):
        n = by[i]
        assert f["x"] <= n["x"] and n["x"] + n["width"] <= f["x"] + f["width"], i
    assert by["a"]["x"] < by["c"]["x"] < by["b"]["x"]
    assert [n["id"] for n in doc["nodes"]].count("f") == 1
    assert any(e.get("id") == "l1" for e in doc["edges"])


def test_a_frame_id_still_cannot_take_over_another_shape() -> None:
    doc, _ = ops.apply(ops.parse(""), [{"op": "mode", "mode": "diagram"}, *SYSTEM])
    with pytest.raises(ops.CanvasOpError, match="already used"):
        ops.apply(doc, [{"op": "frame", "id": "a", "rows": [["b"]]}])
