"""Diagram-mode checks of the board review, and that thinking boards are reviewed as before."""

from __future__ import annotations

import copy
import json
from typing import Any

from kiro_crew.surfaces import canvas_review


def _n(nid: str, x: float, y: float, w: float, h: float, text: str = "", **kw: Any) -> dict:
    node: dict[str, Any] = {
        "id": nid,
        "type": "text",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "text": text,
    }
    node.update(kw)
    return node


def _frame(nid: str, x: float, y: float, w: float, h: float, label: str = "F") -> dict:
    return {
        "id": nid,
        "type": "group",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "label": label,
    }


def _typed(nid: str, x: float, y: float, text: str = "Node", **kw: Any) -> dict:
    return _n(nid, x, y, 120, 48, text, shape="rect", nodeType="process", **kw)


def _edge(eid: str, a: str, b: str) -> dict:
    return {"id": eid, "fromNode": a, "toNode": b}


def _mixed_board() -> dict:
    nodes = [
        _frame("f1", 0, 0, 400, 300, "One"),
        _frame("f2", 300, 200, 400, 300, "Two"),
        _frame("f3", 1000, 1000, 300, 200, ""),
        _n("t1", 1000, 940, 80, 24, "Heading", fontSize=20),
        _typed("a", 20, 40),
        _typed("b", 200, 40),
        _typed("c", 40, 150, "Lonely"),
        _typed("d", 380, 100, "Out"),
        _typed("e", 100, 230),
        _typed("s1", 1500, 20, "Stray one"),
        _typed("s2", 1500, 400, "Stray two"),
        _n("tx", 600, 600, 100, 24, "Odd size", fontSize=17),
        _typed("o", 40, 40, "Overlapper"),
    ]
    return {"nodes": nodes, "edges": [_edge("l1", "a", "b")]}


def _wide_board() -> dict:
    nodes = [_typed(f"n{i}", i * 300, 0) for i in range(10)]
    return {"nodes": nodes, "edges": [_edge(f"l{i}", f"n{i}", f"n{i + 1}") for i in range(9)]}


def _with_mode(doc: dict, mode: str | None) -> dict:
    out = copy.deepcopy(doc)
    if mode:
        out["mode"] = mode
    return out


THINKING_MIXED = [
    "frames 'f1' and 'f2' overlap: arrange them in separate cells",
    "line 'l1' from 'a' to 'b' runs through 'o': move 'o' out of the way in the frame's rows, "
    "or put 'a' and 'b' side by side",
    "'d' sits half inside frame 'f1': frame it, or arrange it clear",
    "'c' in 'f1' has no line to or from it while its neighbours do: connect it, or take it out "
    "of the figure",
    "'e' in 'f1' has no line to or from it while its neighbours do: connect it, or take it out "
    "of the figure",
    "'o' in 'f1' has no line to or from it while its neighbours do: connect it, or take it out "
    "of the figure",
    "frame 'f3' has no label: give it one, which the board draws inside its top",
]
THINKING_WIDE = [
    "the board is 58.8x wider than tall (2820x48) and will not fit a screen: move whole groups "
    "that sit beside the main row under it instead. Keep a row of stretches of time or of "
    "options in one row"
]


def _diagram(*nodes: dict, edges: list[dict] | None = None) -> dict:
    return {"mode": "diagram", "nodes": list(nodes), "edges": edges or []}


def _hits(doc: dict, needle: str) -> list[str]:
    return [w for w in canvas_review.review(doc) if needle in w]


def test_thinking_output_unchanged() -> None:
    assert canvas_review.review(_with_mode(_mixed_board(), "thinking")) == THINKING_MIXED
    assert canvas_review.review(_with_mode(_wide_board(), "thinking")) == THINKING_WIDE


def test_no_mode_gets_only_the_base_checks() -> None:
    out = canvas_review.review(_with_mode(_mixed_board(), None))
    assert out == THINKING_MIXED[:3]
    assert canvas_review.review(_with_mode(_wide_board(), None)) == []


def test_diagram_keeps_base_checks_in_order() -> None:
    out = canvas_review.review(_with_mode(_mixed_board(), "diagram"))
    assert out[0] == THINKING_MIXED[0]
    assert out.index(THINKING_MIXED[2]) < out.index(THINKING_MIXED[3])


def test_diagram_leaves_lines_to_the_page_router() -> None:
    # The page routes a diagram board's lines round what is between their ends.
    out = canvas_review.review(_with_mode(_mixed_board(), "diagram"))
    assert THINKING_MIXED[1] not in out
    assert not any("runs through" in w or "runs from frame" in w for w in out)


def test_diagram_board_shape_wide_and_tall() -> None:
    wide = canvas_review.review(_with_mode(_wide_board(), "diagram"))
    assert any("wider than tall" in w and "frames that stack" in w for w in wide)
    tall = _diagram(*[_typed(f"n{i}", 0, i * 200) for i in range(8)])
    assert _hits(tall, "taller than wide")


def test_diagram_board_shape_ratio_edge_and_small_boards() -> None:
    wide_box = _n("b", 0, 100, 1000, 300, "x", shape="rect", nodeType="p")
    ok = _diagram(_typed("a", 0, 0), wide_box)
    assert not _hits(ok, "wider than tall")
    small = _diagram(*[_typed(f"n{i}", i * 130, 0) for i in range(4)])
    assert not _hits(small, "wider than tall")


def test_diagram_overlap_with_ready_move_step() -> None:
    hit = _hits(_diagram(_typed("a", 0, 0), _typed("b", 100, 20)), "overlap")
    assert len(hit) == 1
    step = json.loads(hit[0].split("paste ")[1])
    assert step == {"op": "move", "id": "b", "x": 144, "y": 20}


def test_diagram_overlap_moves_down_when_y_overlap_is_smaller() -> None:
    hit = _hits(_diagram(_typed("a", 0, 0), _typed("b", 10, 40)), "overlap")
    step = json.loads(hit[0].split("paste ")[1])
    assert step == {"op": "move", "id": "b", "x": 10, "y": 72}


def test_diagram_overlap_ignores_frames_and_clear_shapes() -> None:
    doc = _diagram(_frame("f", 0, 0, 400, 300), _typed("a", 20, 40), _typed("b", 200, 40))
    assert not _hits(doc, "overlap")


def test_thinking_does_not_report_overlaps() -> None:
    doc = _with_mode(_diagram(_typed("a", 0, 0), _typed("b", 100, 20)), "thinking")
    assert not _hits(doc, "overlap")


def test_diagram_member_outside_its_frame() -> None:
    doc = _diagram(_frame("f", 0, 0, 400, 300), _typed("a", 300, 40))
    hit = _hits(doc, "sticks out of frame")
    assert hit and "'a'" in hit[0]
    fine = _diagram(_frame("f", 0, 0, 400, 300), _typed("a", 280, 40))
    assert not _hits(fine, "sticks out")
    tolerant = _diagram(_frame("f", 0, 0, 400, 300), _typed("a", 280.5, 40))
    assert not _hits(tolerant, "sticks out")


def test_diagram_trespasser() -> None:
    big = _n("big", 100, 100, 600, 400, "x", shape="rect", nodeType="p")
    hit = _hits(_diagram(_frame("f", 300, 200, 100, 100), big), "sits on frame")
    assert hit and "'big'" in hit[0] and "'f'" in hit[0]


def test_diagram_orphans_need_more_than_one() -> None:
    link = [_edge("l", "a", "b")]
    one = _diagram(_typed("a", 0, 0), _typed("b", 300, 0), _typed("c", 600, 0), edges=link)
    assert not _hits(one, "no line and no frame")
    two = _diagram(
        _typed("a", 0, 0),
        _typed("b", 300, 0),
        _typed("c", 600, 0),
        _typed("d", 900, 0),
        edges=link,
    )
    hit = _hits(two, "no line and no frame")
    assert hit and "'c'" in hit[0] and "'d'" in hit[0]


def test_diagram_orphans_inside_a_frame_do_not_count() -> None:
    doc = _diagram(_frame("f", 0, 0, 800, 200), _typed("a", 20, 40), _typed("b", 300, 40))
    assert not _hits(doc, "no line and no frame")


def test_diagram_text_size_names_nearest_role() -> None:
    hit = _hits(_diagram(_n("t", 0, 0, 100, 24, "Hi", shape="text", fontSize=17)), "type scale")
    # A Work board's own scale: 17 is nearest the lead's 16.
    assert hit and "'lead'" in hit[0] and "(16)" in hit[0]
    assert not _hits(
        _diagram(_n("t", 0, 0, 100, 24, "Hi", shape="text", fontSize=16.4)), "type scale"
    )


def test_diagram_node_text_size_is_checked_only_when_set() -> None:
    assert not _hits(_diagram(_typed("a", 0, 0)), "type scale")
    assert not _hits(_diagram(_typed("a", 0, 0, fontSize=13)), "type scale")
    hit = _hits(_diagram(_typed("a", 0, 0, fontSize=21)), "type scale")
    assert hit and "'a'" in hit[0]


def test_diagram_caps_each_kind_and_the_total() -> None:
    out = canvas_review.review(_diagram(*[_typed(f"n{i}", 0, 0) for i in range(6)]))
    overlap = [w for w in out if "overlap" in w or "more of the same kind" in w]
    assert len(overlap) == 4
    assert "more of the same kind" in overlap[-1]
    assert len(canvas_review.review(_with_mode(_mixed_board(), "diagram"))) <= 12
