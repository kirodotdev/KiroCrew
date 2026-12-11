"""Diagram mode's own steps and cleanup, run through ``canvas_ops.apply``.

The same writes on a thinking or whiteboard board keep those modes' behavior.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_ops_diagram as OD


def _board(mode: str) -> dict[str, Any]:
    out, _ = ops.apply({"nodes": [], "edges": []}, [{"op": "mode", "mode": mode}])
    return out


def _by(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in doc["nodes"]}


def _chain() -> list[dict[str, Any]]:
    return [
        {"op": "add", "id": "a", "type": "step", "text": "Read", "x": 0, "y": 0},
        {"op": "add", "id": "b", "type": "step", "text": "Think", "x": 600, "y": 400},
        {"op": "add", "id": "c", "type": "step", "text": "Write", "x": 40, "y": 800},
        {"op": "connect", "from": "a", "to": "b"},
        {"op": "connect", "from": "b", "to": "c"},
    ]


def test_auto_layout_lays_a_chain_out_in_one_row() -> None:
    doc, _ = ops.apply(_board("diagram"), [*_chain(), {"op": "auto_layout", "direction": "LR"}])
    by = _by(doc)
    ys = {by[i]["y"] + by[i]["height"] / 2 for i in "abc"}
    assert len(ys) == 1
    assert by["a"]["x"] < by["b"]["x"] < by["c"]["x"]
    assert OD.take_notes(doc) and OD.NOTES_KEY not in doc


def test_tidy_straightens_blocks_without_reordering_them() -> None:
    doc, _ = ops.apply(
        _board("diagram"),
        [
            {"op": "add", "id": "p", "type": "page", "text": "## One", "x": 0, "y": 0},
            {"op": "add", "id": "q", "type": "page", "text": "## Two", "x": 380, "y": 30},
            {"op": "tidy"},
        ],
    )
    by = _by(doc)
    assert by["p"]["y"] == by["q"]["y"]
    assert by["p"]["x"] < by["q"]["x"]


@pytest.mark.parametrize("mode", ["thinking", "whiteboard"])
@pytest.mark.parametrize("op", ["auto_layout", "tidy"])
def test_the_diagram_steps_are_refused_on_other_boards(mode: str, op: str) -> None:
    with pytest.raises(ops.CanvasOpError, match="diagram mode"):
        ops.apply(_board(mode), [{"op": op}])


def test_a_thinking_board_keeps_its_own_node_sizes_and_free_placement() -> None:
    doc, _ = ops.apply(
        _board("thinking"),
        [
            {"op": "add", "id": "n", "type": "step", "text": "A step", "x": 13, "y": 7},
            {"op": "add", "id": "loose", "type": "step", "text": "Loose"},
        ],
    )
    by = _by(doc)
    assert (by["n"]["width"], by["n"]["height"]) == D.node_size("rect", "A step")
    # No cleanup pass: a hand-placed shape stays exactly where it was put.
    assert (by["n"]["x"], by["n"]["y"]) == (13, 7)
    assert OD.NOTES_KEY not in doc


def test_a_whiteboard_board_is_not_cleaned_up() -> None:
    doc, _ = ops.apply(
        _board("whiteboard"), [{"op": "add", "id": "s", "kind": "sticky", "x": 13, "y": 7}]
    )
    assert (_by(doc)["s"]["x"], _by(doc)["s"]["y"]) == (13, 7)
    assert OD.NOTES_KEY not in doc


def test_a_diagram_board_snaps_a_hand_placed_shape_and_sizes_nodes_for_the_board() -> None:
    doc, _ = ops.apply(
        _board("diagram"),
        [{"op": "add", "id": "n", "type": "step", "text": "A step", "x": 13, "y": 7}],
    )
    n = _by(doc)["n"]
    assert (n["x"] % D.STEP, n["y"] % D.STEP) == (0, 0)
    assert (n["width"], n["height"]) == D.board_node_size("A step")


def test_a_diagram_add_with_no_position_lands_right_of_the_drawing() -> None:
    doc, _ = ops.apply(
        _board("diagram"),
        [
            {"op": "add", "id": "a", "type": "step", "text": "One", "x": 0, "y": 0},
            {"op": "add", "id": "b", "type": "step", "text": "Two"},
        ],
    )
    by = _by(doc)
    assert by["b"]["x"] >= by["a"]["x"] + by["a"]["width"]
