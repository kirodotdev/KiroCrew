"""Diagram-mode templates: each example draws cleanly, and the agent can find and read them."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools import surfaces as tools
from kiro_crew.surfaces import briefs
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_ops_diagram as OD
from kiro_crew.surfaces import canvas_review as R
from kiro_crew.surfaces import canvas_templates as T

GUIDE = "## How to work this board"


def _draw(steps: list[dict[str, Any]]) -> dict[str, Any]:
    doc, _ = ops.apply({"nodes": [], "edges": []}, [{"op": "mode", "mode": "diagram"}, *steps])
    OD.take_notes(doc)
    return doc


def _box(n: dict[str, Any]) -> tuple[float, float, float, float]:
    return n["x"], n["y"], n["width"], n["height"]


def _inside(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ax, ay, aw, ah = _box(a)
    bx, by, bw, bh = _box(b)
    return ax >= bx and ay >= by and ax + aw <= bx + bw and ay + ah <= by + bh


def _overlaps(doc: dict[str, Any]) -> list[tuple[str, str]]:
    """Shapes over one another, other than a shape inside its own frame."""
    ns = [n for n in doc["nodes"] if n.get("type") in ("text", "group")]
    out = []
    for i, a in enumerate(ns):
        for b in ns[i + 1 :]:
            ax, ay, aw, ah = _box(a)
            bx, by, bw, bh = _box(b)
            apart = ax >= bx + bw or bx >= ax + aw or ay >= by + bh or by >= ay + ah
            if not apart and not _inside(a, b) and not _inside(b, a):
                out.append((a["id"], b["id"]))
    return out


@pytest.mark.parametrize("tid", sorted(T.TEMPLATES))
def test_each_example_draws_on_an_empty_diagram_board_with_nothing_over_anything(
    tid: str,
) -> None:
    doc = _draw(T.TEMPLATES[tid]["steps"])
    assert _overlaps(doc) == []
    assert R.review(doc) == []


@pytest.mark.parametrize("tid", sorted(T.TEMPLATES))
def test_each_example_carries_its_guide_page_and_a_title_over_the_drawing(tid: str) -> None:
    doc = _draw(T.TEMPLATES[tid]["steps"])
    by = {n["id"]: n for n in doc["nodes"]}
    assert by["guide"]["text"].startswith(GUIDE)
    # The title heads the board, its subtitle right under it.
    assert by["title"]["y"] == min(n["y"] for n in doc["nodes"])
    assert (
        by["title"]["y"]
        < by["subtitle"]["y"]
        < min(n["y"] for n in doc["nodes"] if n["id"] not in ("title", "subtitle"))
    )


def test_the_flowchart_runs_down_with_each_branch_in_its_own_column() -> None:
    by = {n["id"]: n for n in _draw(T.TEMPLATES["flowchart"]["steps"])["nodes"]}

    def cx(i: str) -> float:
        return by[i]["x"] + by[i]["width"] / 2

    main = ["start", "upload", "check", "big", "run", "advice", "paid"]
    assert len({cx(i) for i in main}) == 1
    assert [by[i]["y"] for i in main] == sorted(by[i]["y"] for i in main)
    assert cx("manager") > cx("big") and cx("reject") > cx("approved")


def test_the_diagram_brief_names_every_template() -> None:
    for tid in T.TEMPLATES:
        assert f"- {tid}:" in briefs.DIAGRAM_BRIEF
    assert "canvas_summary(template=" in briefs.DIAGRAM_BRIEF
    assert "canvas_summary(template=" not in briefs.THINKING_BRIEF


def test_the_diagram_brief_keeps_boards_tight_and_thinking_is_untouched() -> None:
    assert "1 to 4 words" in briefs.DIAGRAM_BRIEF
    for rule in ("KEEP IT TIGHT", "One title for the whole board", "At most 3 or 4 stickies"):
        assert rule in briefs.DIAGRAM_BRIEF
        assert rule not in briefs.THINKING_BRIEF


@pytest.mark.parametrize("tid", sorted(T.TEMPLATES))
def test_each_example_follows_the_tight_rules(tid: str) -> None:
    steps = T.TEMPLATES[tid]["steps"]
    roles = [s.get("role") for s in steps if s.get("op") == "add"]
    assert roles.count("title") == 1 and "heading" not in roles
    assert sum(1 for s in steps if s.get("kind") == "sticky") <= 4
    labels = [
        s["text"] for s in steps if s.get("op") == "add" and s.get("type") not in (None, "page")
    ]
    assert all(len(t.split()) <= 4 for t in labels), [t for t in labels if len(t.split()) > 4]


def test_canvas_summary_returns_a_template_without_reading_the_board(monkeypatch) -> None:
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:t1")

    def no_read(*a: Any, **k: Any) -> Any:
        raise AssertionError("a template is not read from the board")

    monkeypatch.setattr(mcp_core, "_get", no_read)
    got = json.loads(tools.canvas_summary("canvas_summary", {"template": "flowchart"}))
    assert got["id"] == "flowchart" and got["steps"] == T.TEMPLATES["flowchart"]["steps"]


def test_auto_layout_stacks_the_texts_it_is_given_above_in_order() -> None:
    doc = _draw(
        [
            {"op": "add", "id": "title", "role": "title", "text": "Big"},
            {"op": "add", "id": "sub", "role": "subtitle", "text": "Small, under it"},
            {"op": "add", "id": "a", "type": "service", "text": "A"},
            {"op": "add", "id": "b", "type": "service", "text": "B"},
            {"op": "connect", "from": "a", "to": "b"},
            {"op": "auto_layout", "direction": "LR", "above": ["title", "sub"]},
        ]
    )
    by = {n["id"]: n for n in doc["nodes"]}
    assert by["title"]["y"] < by["sub"]["y"] < by["a"]["y"]
    assert by["title"]["x"] == by["sub"]["x"] == by["a"]["x"]


def test_auto_layout_refuses_an_above_that_is_not_a_list_of_ids() -> None:
    with pytest.raises(ops.CanvasOpError, match="above must be a list"):
        _draw([{"op": "auto_layout", "above": "title"}])


def test_the_work_brief_has_the_board_show_its_work_and_thinking_does_not() -> None:
    work = briefs.DIAGRAM_BRIEF
    assert "SHOW YOUR WORK" in work and "SHOW YOUR WORK" not in briefs.THINKING_BRIEF
    assert '{"shape":"<node id>"}' in work.format(slug="b")
    assert "surface_status_set" in work and "tick each item" in work
