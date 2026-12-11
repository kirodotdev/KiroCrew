"""What the person placed lately stays put through a diagram board's own tidying.

Also: overlap clearing never moves a block holding a locked shape, and nodes in one
frame share its widest node's width.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.surfaces import canvas_compose as C
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_pins as P
from kiro_crew.surfaces import canvas_settle as S
from kiro_crew.surfaces import canvas_tidy as T


@pytest.fixture(autouse=True)
def _clean():
    P.reset_for_tests()
    yield
    P.reset_for_tests()


def _node(i: str, x: int, y: int, w: int = 160, h: int = 64, **extra: Any) -> dict[str, Any]:
    return {
        "id": i,
        "type": "text",
        "shape": "rect",
        "text": i,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        **extra,
    }


def _doc(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"mode": "diagram", "nodes": list(nodes), "edges": []}


def _by(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in doc["nodes"]}


def test_a_person_save_pins_the_shapes_it_placed_for_half_an_hour() -> None:
    before = json.dumps(_doc(_node("a", 0, 0), _node("b", 300, 0)))
    after = json.dumps(_doc(_node("a", 0, 0), _node("b", 307, 13), _node("c", 0, 200)))
    P.note_person_edit("board", before, after, now=1000.0)
    assert P.pinned("board", now=1000.0 + 60) == {"b", "c"}
    assert P.pinned("board", now=1000.0 + P.PIN_FOR + 1) == frozenset()
    assert P.pinned("other", now=1000.0) == frozenset()


def test_an_unreadable_save_pins_nothing() -> None:
    P.note_person_edit("board", "not json", "{also not", now=0.0)
    assert P.pinned("board", now=1.0) == frozenset()


def test_the_tidying_after_an_agents_write_leaves_a_pinned_shape_where_it_is() -> None:
    base = _doc(_node("mine", 0, 0), _node("x", 400, 0))
    out, _ = ops.apply(
        base,
        [{"op": "move", "id": "mine", "x": 13, "y": 7}, {"op": "text", "id": "x", "text": "X"}],
        keep_still=frozenset({"mine"}),
    )
    assert (_by(out)["mine"]["x"], _by(out)["mine"]["y"]) == (13, 7)
    free, _ = ops.apply(base, [{"op": "move", "id": "mine", "x": 13, "y": 7}])
    assert (_by(free)["mine"]["x"], _by(free)["mine"]["y"]) == (16, 8)


def test_a_page_fix_never_moves_a_pinned_shape() -> None:
    doc = _doc(_node("a", 0, 0, text="Alpha service"), _node("b", 120, 16, text="Beta"))
    out, notes = T.apply_fixes(doc, [{"id": "b", "clear": "a"}], keep_still=frozenset({"b"}))
    # 'b' is held, so 'a' goes instead.
    assert (_by(out)["b"]["x"], _by(out)["b"]["y"]) == (120, 16)
    assert notes and _by(out)["a"]["x"] != 0


def test_overlap_clearing_never_moves_a_block_holding_a_locked_shape() -> None:
    doc = _doc(_node("old", 0, 0, locked=True), _node("new", 40, 20))
    assert S.settle(doc, {"old"}) == []
    assert (_by(doc)["old"]["x"], _by(doc)["old"]["y"]) == (0, 0)
    assert S.settle(doc, {"new"})
    assert (_by(doc)["old"]["x"], _by(doc)["old"]["y"]) == (0, 0)


def test_nodes_in_a_frame_share_its_widest_nodes_width_round_their_centres() -> None:
    frame = {
        "id": "f",
        "type": "group",
        "shape": "section",
        "label": "F",
        "titleInside": True,
        "x": 0,
        "y": 0,
        "width": 400,
        "height": 300,
    }
    doc = _doc(
        frame,
        _node("a", 40, 56, w=160, nodeType="service"),
        _node("b", 40, 160, w=224, nodeType="service"),
        _node("p", 240, 56, w=120, h=80, nodeType="page", format="md"),
    )
    C.compose(doc, {"a"}, set())
    by = _by(doc)
    assert by["a"]["width"] == by["b"]["width"] == 224
    # Kept round its old centre (120), on the grid.
    assert by["a"]["x"] + by["a"]["width"] / 2 == pytest.approx(120, abs=8)
    # A page keeps its own width.
    assert by["p"]["width"] == 120


def test_a_fix_that_leaves_the_board_worse_is_not_kept(monkeypatch) -> None:
    from kiro_crew.surfaces import canvas_review

    # A review that finds the grown shape now covers words (weight 10), more than the
    # one-word last line the growth answers (weight 1).
    def review(doc: dict[str, Any]) -> list[Any]:
        grown = _by(doc)["a"]["height"] > 64
        return [canvas_review.Finding("text-collision", 0, "covers")] if grown else []

    monkeypatch.setattr(canvas_review, "findings", review)
    doc = _doc(_node("a", 0, 0, text="Alpha"), _node("b", 400, 0, text="Beta"))
    runt = [{"kind": "runt", "id": "a", "text": "'now' alone"}]
    assert T.apply_fixes(doc, [{"id": "a", "h": 200}], glitches=runt) == (doc, [])
    # When the growth answers something heavier than what it causes, it is kept.
    overset = [
        {"kind": "overset", "id": "a", "text": "needs 200"},
        {"kind": "text-collision", "id": "a", "text": "over 'b'"},
    ]
    out, notes = T.apply_fixes(doc, [{"id": "a", "h": 200}], glitches=overset)
    assert _by(out)["a"]["height"] == 200 and notes


def test_when_the_batch_does_not_help_the_best_single_fix_is_kept() -> None:
    doc = _doc(_node("a", 0, 0, text="Alpha service"), _node("b", 120, 16, text="Beta"))
    glitches = [{"kind": "text-collision", "id": "a", "text": "over 'b'"}]
    # The second fix points at a shape that is not there and does nothing.
    out, notes = T.apply_fixes(
        doc, [{"id": "b", "clear": "a"}, {"id": "ghost", "h": 200}], glitches=glitches
    )
    assert any("moved 'b' clear of 'a'" in n for n in notes)
    assert _by(out)["b"]["x"] >= 160
