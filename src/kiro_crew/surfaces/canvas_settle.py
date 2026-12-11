"""Settling a diagram board after a write: what the board can put right by itself.

A shape the agent places by hand can land on another. Rather than report that and wait
for the agent to move it, the board pushes the colliding shape clear, as a circuit
router clears room for a new trace: the later of the two moves the smallest distance
that clears the other plus a gutter, whatever it then runs into is pushed along in the
direction it went, and the push is kept only if the board then has fewer overlaps.

Only what this write placed moves. A shape already on the board stays where it was, so
earlier work, and anything the person arranged, is never shuffled by a later write.
Only top-level shapes are settled: a frame's members are placed by its own layout.

The returned lines say what moved, for the agent to read and leave alone.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.surfaces import canvas_summary as cs

Box = tuple[float, float, float, float]

#: Space left between two shapes a push has separated, and between two frames.
GUTTER = 24
FRAME_GUTTER = 48
GRID = 8
#: Rounds of fixing, and how many shapes one push may shove along.
ROUNDS = 4
MAX_SHOVED = 40


def _overlap(a: Box, b: Box) -> bool:
    return (
        a[0] + 1 < b[0] + b[2]
        and b[0] + 1 < a[0] + a[2]
        and a[1] + 1 < b[1] + b[3]
        and b[1] + 1 < a[1] + a[3]
    )


def _snap_up(v: float) -> int:
    return int(-(-v // GRID) * GRID)


def pushes(still: Box, mover: Box, gutter: float) -> list[tuple[int, int]]:
    """The four moves of *mover* that clear *still* by *gutter*, on the grid, shortest first."""
    right = still[0] + still[2] - mover[0]
    left = mover[0] + mover[2] - still[0]
    down = still[1] + still[3] - mover[1]
    up = mover[1] + mover[3] - still[1]
    moves = [
        (_snap_up(right + gutter), 0),
        (-_snap_up(left + gutter), 0),
        (0, _snap_up(down + gutter)),
        (0, -_snap_up(up + gutter)),
    ]
    return sorted(moves, key=lambda m: abs(m[0]) + abs(m[1]))


def push(still: Box, mover: Box, gutter: float) -> tuple[int, int]:
    """The smallest move of *mover* that clears *still*, plus *gutter*, on the grid."""
    return pushes(still, mover, gutter)[0]


def _units(nodes: list[dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, Box]]:
    """Each top-level shape with the ids it carries along, and every shape's box."""
    boxes = {n["id"]: cs._box(n) for n in nodes}
    frames = [n["id"] for n in nodes if cs._kind(n) == "section"]

    def outer(nid: str) -> str | None:
        b = boxes[nid]
        held = [
            f
            for f in frames
            if f != nid and cs._centre_in(b, boxes[f]) and boxes[f][2] * boxes[f][3] > b[2] * b[3]
        ]
        return max(held, key=lambda f: boxes[f][2] * boxes[f][3]) if held else None

    carried: dict[str, list[str]] = {}
    for n in nodes:
        top = outer(n["id"])
        if top is None:
            carried.setdefault(n["id"], []).append(n["id"])
    for n in nodes:
        top = outer(n["id"])
        if top is not None:
            carried.setdefault(top, []).append(n["id"])
    return carried, boxes


def settle(doc: dict[str, Any], fresh: set[str]) -> list[str]:
    """Clear overlaps between top-level shapes that this write placed; what moved, as text."""
    nodes = [
        n
        for n in doc.get("nodes", [])
        if isinstance(n, dict)
        and n.get("type") in ("text", "group")
        and isinstance(n.get("id"), str)
    ]
    if not fresh or len(nodes) < 2:
        return []
    by_id = {n["id"]: n for n in nodes}
    carried, boxes = _units(nodes)
    # On a diagram board, a unit holding a locked shape never moves, nor pushes along:
    # that is how the board holds still what the person placed and what is protected.
    held = (
        {u for u, ms in carried.items() if any(by_id[m].get("locked") is True for m in ms)}
        if doc.get("mode") == "diagram"
        else set()
    )
    fixed: list[str] = []
    for _ in range(ROUNDS):
        units = list(carried)
        pairs = [
            (a, b)
            for i, a in enumerate(units)
            for b in units[i + 1 :]
            if _overlap(boxes[a], boxes[b])
        ]
        if not pairs:
            break
        # Reading order: the later of the two is the one that moves.
        moved_any = False
        for a, b in pairs:
            first, later = sorted(
                (a, b), key=lambda u: (round(boxes[u][1] + boxes[u][3] / 2, -1), boxes[u][0])
            )
            fresh_first = any(m in fresh for m in carried[first])
            fresh_later = any(m in fresh for m in carried[later])
            if not (fresh_first or fresh_later):
                continue
            mover, still = (later, first) if fresh_later else (first, later)
            if mover in held:
                continue
            gutter = (
                FRAME_GUTTER
                if cs._kind(by_id[mover]) == "section" and cs._kind(by_id[still]) == "section"
                else GUTTER
            )
            # The shortest way out that runs into no earlier work and leaves fewer overlaps.
            shoved = None
            for dx, dy in pushes(boxes[still], boxes[mover], gutter):
                trial = dict(boxes)
                got = _shove(mover, dx, dy, carried, trial, set(fresh), gutter, held)
                if got is not None and _count(carried, trial) < _count(carried, boxes):
                    shoved = got
                    break
            if shoved is None:
                continue
            for unit, (ux, uy) in shoved.items():
                for m in carried[unit]:
                    x, y, w, h = boxes[m]
                    boxes[m] = (x + ux, y + uy, w, h)
                    by_id[m]["x"], by_id[m]["y"] = (
                        _num(by_id[m]["x"]) + ux,
                        _num(by_id[m]["y"]) + uy,
                    )
            note = f"moved {mover!r} {_say(dx, dy)} to clear {still!r}"
            if len(shoved) > 1:
                note += f", pushing {len(shoved) - 1} more along"
            fixed.append(note)
            moved_any = True
            break
        if not moved_any:
            break
    return fixed


def _num(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _say(dx: int, dy: int) -> str:
    if dx:
        return f"{'right' if dx > 0 else 'left'} {abs(dx)}"
    return f"{'down' if dy > 0 else 'up'} {abs(dy)}"


def _count(carried: dict[str, list[str]], boxes: dict[str, Box]) -> int:
    units = list(carried)
    return sum(
        1 for i, a in enumerate(units) for b in units[i + 1 :] if _overlap(boxes[a], boxes[b])
    )


def _shove(
    mover: str,
    dx: int,
    dy: int,
    carried: dict[str, list[str]],
    boxes: dict[str, Box],
    fresh: set[str],
    gutter: float,
    held: set[str] | None = None,
) -> dict[str, tuple[int, int]] | None:
    """Move *mover* by (dx, dy) in *boxes*, shoving along whatever it now runs into that
    lies ahead, and return each unit's move; ``None`` when too many would have to move,
    or one of them is *held*."""
    moves: dict[str, tuple[int, int]] = {}
    queue = [(mover, dx, dy)]
    while queue:
        unit, mx, my = queue.pop()
        if unit in moves:
            continue
        if len(moves) >= MAX_SHOVED or unit in (held or set()):
            return None
        moves[unit] = (mx, my)
        for m in carried[unit]:
            x, y, w, h = boxes[m]
            boxes[m] = (x + mx, y + my, w, h)
        now = _union([boxes[m] for m in carried[unit]])
        for other in carried:
            if other == unit or other in moves:
                continue
            o = _union([boxes[m] for m in carried[other]])
            if not _overlap(now, o):
                continue
            # Only what lies ahead is pushed on; what is behind is what the move cleared.
            ahead = (o[0] + o[2] / 2 - (now[0] + now[2] / 2)) * mx + (
                o[1] + o[3] / 2 - (now[1] + now[3] / 2)
            ) * my
            if ahead <= 0:
                continue
            if not any(m in fresh for m in carried[other]):
                # Earlier work stays where it is: a push that would shove it is not made.
                return None
            queue.append((other, *push(now, o, gutter)))
    return moves


def _union(boxes: list[Box]) -> Box:
    x = min(b[0] for b in boxes)
    y = min(b[1] for b in boxes)
    return x, y, max(b[0] + b[2] for b in boxes) - x, max(b[1] + b[3] for b in boxes) - y
