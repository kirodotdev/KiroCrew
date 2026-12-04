"""Free lines: lines whose ends are points on the canvas rather than shapes.

A sequence diagram's lifelines and messages, a timeline's gridlines and a chart's
axes are lines between two points. The editor keeps them in the document's
``freeLines`` list (``FREE_LINES`` in jsonCanvas.ts), each an edge with a
``fromPoint`` and a ``toPoint`` instead of nodes. These helpers build one from a
``connect`` step and move the ones a frame holds when the frame moves.
"""

from __future__ import annotations

from typing import Any

#: The document field the editor reads free lines from.
FREE_LINES = "freeLines"
ARROWS = ("end", "none", "both")
_COORD_LIMIT = 1_000_000

Box = tuple[float, float, float, float]


class LineError(ValueError):
    """A line step that cannot apply, and why."""


def look(step: dict[str, Any], colors: frozenset[str]) -> dict[str, Any]:
    """A line's arrowheads and colour from a step: ``arrows`` and ``color``."""
    out: dict[str, Any] = {}
    arrows = step.get("arrows")
    if arrows is not None:
        if arrows not in ARROWS:
            raise LineError(f"arrows must be one of {', '.join(ARROWS)}")
        out["fromEnd"] = "arrow" if arrows == "both" else "none"
        out["toEnd"] = "none" if arrows == "none" else "arrow"
    if step.get("faint") is True:
        out["faint"] = True
    color = step.get("color")
    if color is not None:
        if color not in colors:
            raise LineError(f"a line's color must be one of {', '.join(sorted(colors))}")
        out["swatch"] = color
    return out


def point(v: Any, what: str) -> dict[str, float]:
    if not isinstance(v, dict):
        raise LineError(f'{what} is a point: {{"x": ..., "y": ...}}')
    xy = {}
    for k in ("x", "y"):
        n = v.get(k)
        if not isinstance(n, (int, float)) or isinstance(n, bool) or abs(n) > _COORD_LIMIT:
            raise LineError(f"{what} needs a number {k}")
        xy[k] = float(n)
    return xy


def record(eid: str, step: dict[str, Any], colors: frozenset[str]) -> dict[str, Any]:
    """The ``freeLines`` entry a ``connect`` step with two points draws."""
    a = point(step.get("from_point"), "from_point")
    b = point(step.get("to_point"), "to_point")
    if a == b:
        raise LineError("a line needs two different points")
    label = step.get("label")
    if label is not None and (not isinstance(label, str) or len(label) > 120):
        raise LineError("a line's label is a string of at most 120 characters")
    return {
        "id": eid,
        "fromPoint": a,
        "fromEnd": "none",
        "toPoint": b,
        "toEnd": "arrow",
        "line": "straight",
        **({"dashed": True} if step.get("dash") is True else {}),
        **({"label": label.strip()} if isinstance(label, str) and label.strip() else {}),
        **look(step, colors),
    }


def within(line: dict[str, Any], box: Box) -> bool:
    """Whether both ends of a free line lie inside *box*."""
    x, y, w, h = box
    for key in ("fromPoint", "toPoint"):
        p = line.get(key)
        if not isinstance(p, dict):
            return False
        px, py = p.get("x"), p.get("y")
        if not isinstance(px, (int, float)) or not isinstance(py, (int, float)):
            return False
        if not (x <= px <= x + w and y <= py <= y + h):
            return False
    return True


def move(line: dict[str, Any], dx: float, dy: float) -> None:
    for key in ("fromPoint", "toPoint"):
        p = line.get(key)
        if isinstance(p, dict):
            p["x"] = round(float(p["x"]) + dx, 2)
            p["y"] = round(float(p["y"]) + dy, 2)
