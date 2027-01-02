"""How much two rectangles ``(x, y, width, height)`` cover of each other.

Whether a frame of an app is the X window that was asked for is told by it
(:meth:`~kiro_crew.computer_use.atspi_tree.AtspiClient.find_frame`).

Pure: no I/O, no platform calls.
"""

from __future__ import annotations


def _overlap(rect: tuple[int, int, int, int], bounds: tuple[int, int, int, int]) -> int:
    x, y, width, height = rect
    bx, by, bw, bh = bounds
    if width <= 0 or height <= 0 or bw <= 0 or bh <= 0:
        return 0
    dx = min(x + width, bx + bw) - max(x, bx)
    dy = min(y + height, by + bh) - max(y, by)
    return dx * dy if dx > 0 and dy > 0 else 0


def _match(
    rect: tuple[int, int, int, int], bounds: tuple[int, int, int, int], *, sizes_only: bool
) -> float:
    """How much of the union of the two rectangles both cover, from 0 to 1."""
    if sizes_only:
        rect, bounds = (0, 0, rect[2], rect[3]), (0, 0, bounds[2], bounds[3])
    common = _overlap(rect, bounds)
    if common <= 0:
        return 0.0
    return common / (rect[2] * rect[3] + bounds[2] * bounds[3] - common)
