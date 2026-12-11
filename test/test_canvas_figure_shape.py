"""A thinking board keeps its figures near one shape: a straight line of cards folds."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.surfaces import canvas_figure_shape as F
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_ops_diagram as OD


def _cards(n: int) -> list[dict[str, Any]]:
    return [{"op": "add", "id": f"c{k}", "type": "step", "text": f"Step {k}"} for k in range(n)]


def _draw(mode: str, steps: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    doc, _ = ops.apply({"nodes": [], "edges": []}, [{"op": "mode", "mode": mode}, *steps])
    OD.take_notes(doc)
    return {n["id"]: n for n in doc["nodes"]}


def _rows(by: dict[str, dict[str, Any]], ids: list[str]) -> list[list[str]]:
    ys = sorted({by[i]["y"] for i in ids})
    return [sorted((i for i in ids if by[i]["y"] == y), key=lambda i: by[i]["x"]) for y in ys]


@pytest.mark.parametrize("rows", [[["c0", "c1", "c2", "c3"]], [["c0"], ["c1"], ["c2"], ["c3"]]])
def test_four_cards_in_a_line_become_two_rows_of_two(rows: list[list[str]]) -> None:
    by = _draw("thinking", [*_cards(4), {"op": "frame", "id": "fig", "label": "Fig", "rows": rows}])
    assert _rows(by, ["c0", "c1", "c2", "c3"]) == [["c0", "c1"], ["c2", "c3"]]
    fig = by["fig"]
    assert fig["width"] / fig["height"] < 2.6


def test_three_cards_stay_in_their_row_and_a_grid_is_left_alone() -> None:
    by = _draw("thinking", [*_cards(3), {"op": "frame", "id": "f", "rows": [["c0", "c1", "c2"]]}])
    assert _rows(by, ["c0", "c1", "c2"]) == [["c0", "c1", "c2"]]
    by = _draw(
        "thinking",
        [*_cards(5), {"op": "frame", "id": "f", "rows": [["c0", "c1", "c2"], ["c3", "c4"]]}],
    )
    assert _rows(by, [f"c{k}" for k in range(5)]) == [["c0", "c1", "c2"], ["c3", "c4"]]


@pytest.mark.parametrize("mode", ["whiteboard", "diagram"])
def test_other_boards_keep_the_line_they_were_sent(mode: str) -> None:
    steps = [*_cards(4), {"op": "frame", "id": "fig", "rows": [["c0", "c1", "c2", "c3"]]}]
    by = _draw(mode, steps)
    assert len({by[f"c{k}"]["y"] for k in range(4)}) == 1


def test_the_block_is_chosen_for_its_shape_with_even_rows() -> None:
    node = (160.0, 64.0)
    assert F.per_row(3, *node, 24, 24) == 3
    assert F.per_row(4, *node, 24, 24) == 2
    # Never one card left alone under several.
    for n in range(4, 13):
        c = F.per_row(n, *node, 24, 24)
        assert c < n and (n % c == 0 or n % c >= c - 1)


def test_a_mermaid_chain_of_four_folds_into_a_block_on_a_thinking_board() -> None:
    src = "flowchart LR\n  a[One] --> b[Two] --> c[Three] --> d[Four]\n  d --> a"
    thinking = _draw("thinking", [{"op": "mermaid", "id": "m", "label": "M", "source": src}])
    steps = [i for i in thinking if i.startswith("m-")]
    assert len({thinking[i]["y"] for i in steps}) == 2
    work = _draw("diagram", [{"op": "mermaid", "id": "m", "label": "M", "source": src}])
    assert len({work[i]["y"] for i in work if i.startswith("m-")}) == 1
