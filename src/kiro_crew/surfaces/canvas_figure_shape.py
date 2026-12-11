"""Keeping a thinking board's figures near one shape: never a long strip of cards.

A frame whose cards were sent as one straight line, a row or a column of
:data:`MIN_LINE` or more, is folded into a block of rows instead: four cards become
two rows of two. How many go in a row is the count that brings the block nearest
:data:`TARGET` (width to height), with the rows as even as they can be, so the last
row is never left with one card under several. A Mermaid chain read left to right
folds the same way (:func:`per_row`).

Only a board in thinking mode does this; a whiteboard and a Work board keep the rows
they were sent.
"""

from __future__ import annotations

import math
from typing import Any

#: The width to height a figure is folded towards.
TARGET = 1.6
#: A straight line of this many cards or more is folded.
MIN_LINE = 4

Box = tuple[float, float, float, float]


def _even(n: int, c: int) -> bool:
    """Whether *n* cards in rows of *c* leave a last row of at least *c* - 1."""
    rest = n % c
    return rest == 0 or rest >= c - 1


def per_row(n: int, w: float, h: float, gap: float, row_gap: float) -> int:
    """How many of *n* cards, each *w* by *h*, go in a row: all of them for a short
    line, else the even count that brings the block nearest :data:`TARGET`."""
    if n < MIN_LINE:
        return n

    def off(c: int) -> float:
        rows = math.ceil(n / c)
        width = c * w + (c - 1) * gap
        height = rows * h + (rows - 1) * row_gap
        return abs(math.log((width / max(height, 1.0)) / TARGET))

    return min((c for c in range(2, n) if _even(n, c)), key=off, default=n)


def fold_rows(
    rows: list[list[Any]], boxes: dict[str, Box], gap: float, row_gap: float
) -> list[list[Any]] | None:
    """*rows* folded into a block when they are one straight line of cards, else None.

    A line is a single row, or a single column, of :data:`MIN_LINE` or more ids with
    no empty cell. The cards keep their reading order, left to right and down.
    """
    if len(rows) == 1:
        line = rows[0]
    elif rows and all(isinstance(r, list) and len(r) == 1 for r in rows):
        line = [r[0] for r in rows]
    else:
        return None
    if len(line) < MIN_LINE or not all(isinstance(i, str) and i in boxes for i in line):
        return None
    w = max(boxes[i][2] for i in line)
    h = max(boxes[i][3] for i in line)
    c = per_row(len(line), w, h, gap, row_gap)
    if c >= len(line):
        return None
    return [line[k : k + c] for k in range(0, len(line), c)]
