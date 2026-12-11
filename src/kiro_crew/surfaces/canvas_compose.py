"""Keeping a board tidy as it is written: membership, frame fitting, levelling and tidy.

Frames are ``section`` shapes and hold no list of children: a shape belongs to the
smallest section whose box holds its centre, so membership is always read from where
things are.

* :func:`frame_members` and :func:`parent_of` read that membership.
* :func:`hug` fits frames round their members, innermost first.
* :func:`compose` is the correction made after every write. It acts only on the shapes
  the write touched and the frames around them: it snaps them to the grid, levels rows
  that are a few units off, opens up shapes that touch, evens roughly alike gaps, fits
  the frames, and then keeps the gap below a frame that grew.
* :func:`tidy` straightens a hand-placed arrangement of top-level blocks without
  changing their order.

Every function changes the document in place and returns short lines saying what moved.
A shape that is locked, inside a locked frame, or a frame holding a locked shape, never
moves. A frame moves together with everything inside it.
"""

from __future__ import annotations

import math
from typing import Any

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_summary as cs
from kiro_crew.surfaces import canvas_work

Box = tuple[float, float, float, float]

GRID = D.STEP
#: Room kept inside a frame on its left, right and bottom, and above its heading band:
#: the same room the diagram engine's own frames keep.
PAD = D.FRAME_PAD
#: Extra room beside a frame's contents for a line that loops back up the side.
LOOP_ROOM = 48
#: Centres closer than this vertically sit in one row.
ROW_NEAR = 24
#: Neighbours closer than this are pushed apart, to the row's own gap or at least GUTTER.
TOO_CLOSE = 16
GUTTER = 32
#: Gaps within this band around the row's median gap are taken to be meant as one gap.
EVEN_LOW, EVEN_HIGH = 0.5, 2.0
#: Text at or above this size is a heading of the board, not a member of a frame.
TITLE_SIZE = 24
#: Tidy: tops within this of a row's first block share the row, and left edges within it
#: line up; the gutter between blocks is clamped to the range.
TIDY_NEAR = 64
TIDY_GUTTER = (48, 160)
TIDY_GUTTER_DEFAULT = 96
EPS = 0.01


def _grid(v: float) -> int:
    return int(math.floor(v / GRID + 0.5)) * GRID


def _num(v: float) -> int | float:
    v = round(v, 6)
    return int(v) if v == int(v) else v


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _is_title(n: dict[str, Any]) -> bool:
    if cs._kind(n) != "text":
        return False
    size = n.get("fontSize")
    big = isinstance(size, (int, float)) and not isinstance(size, bool) and size >= TITLE_SIZE
    return big or n.get("role") == "title"


def _is_page(n: dict[str, Any]) -> bool:
    return n.get("format") == "md" or cs._kind(n) == "page"


def _overlap_x(a: Box, b: Box) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2]


def _say(dx: float, dy: float) -> str:
    parts = []
    if abs(dx) > EPS:
        parts.append(f"{'right' if dx > 0 else 'left'} {_num(abs(dx))}")
    if abs(dy) > EPS:
        parts.append(f"{'down' if dy > 0 else 'up'} {_num(abs(dy))}")
    return " and ".join(parts)


class _Board:
    """A board's shapes by id, with the membership read from where they are."""

    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = doc
        self.nodes: dict[str, dict[str, Any]] = {
            n["id"]: n
            for n in doc.get("nodes", [])
            if isinstance(n, dict) and isinstance(n.get("id"), str)
        }
        self.parent: dict[str, str | None] = {}
        self.members: dict[str, list[str]] = {}
        self._read_membership()

    def _read_membership(self) -> None:
        boxes = self.boxes()
        sections = [i for i, n in self.nodes.items() if cs._kind(n) == "section"]
        self.members = {s: [] for s in sections}
        self.parent = {}
        for i in self.nodes:
            b = boxes[i]
            held = [
                s
                for s in sections
                if s != i and cs._centre_in(b, boxes[s]) and boxes[s][2] * boxes[s][3] > b[2] * b[3]
            ]
            host = min(held, key=lambda s: boxes[s][2] * boxes[s][3]) if held else None
            self.parent[i] = host
            if host is not None:
                self.members[host].append(i)

    def boxes(self) -> dict[str, Box]:
        return {i: cs._box(n) for i, n in self.nodes.items()}

    def box(self, i: str) -> Box:
        return cs._box(self.nodes[i])

    def is_frame(self, i: str) -> bool:
        return i in self.nodes and cs._kind(self.nodes[i]) == "section"

    def ancestors(self, i: str) -> list[str]:
        out: list[str] = []
        p = self.parent.get(i)
        while p is not None and p not in out:
            out.append(p)
            p = self.parent.get(p)
        return out

    def descendants(self, i: str) -> list[str]:
        out: list[str] = []
        stack = list(self.members.get(i, []))
        while stack:
            cur = stack.pop()
            if cur in out:
                continue
            out.append(cur)
            stack.extend(self.members.get(cur, []))
        return out

    def depth(self, i: str) -> int:
        return len(self.ancestors(i))

    def locked(self, i: str) -> bool:
        """Whether *i* is locked, or sits inside a locked frame."""
        return any(self.nodes[j].get("locked") is True for j in [i, *self.ancestors(i)])

    def pinned(self, i: str) -> bool:
        """Whether *i* must not move: locked, or a frame carrying something locked."""
        return self.locked(i) or any(
            self.nodes[j].get("locked") is True for j in self.descendants(i)
        )

    def set_box(
        self, i: str, x: float, y: float, w: float | None = None, h: float | None = None
    ) -> None:
        n = self.nodes[i]
        n["x"], n["y"] = _num(x), _num(y)
        if w is not None:
            n["width"] = _num(w)
        if h is not None:
            n["height"] = _num(h)

    def shift(self, i: str, dx: float, dy: float) -> None:
        """Move *i* and everything inside it."""
        for j in [i, *self.descendants(i)]:
            x, y, _, _ = self.box(j)
            self.set_box(j, x + dx, y + dy)

    def report(self, before: dict[str, Box]) -> list[str]:
        notes = []
        for i, n in self.nodes.items():
            if i not in before:
                continue
            ox, oy, ow, oh = before[i]
            x, y, w, h = cs._box(n)
            if abs(w - ow) > EPS or abs(h - oh) > EPS:
                notes.append(f"resized {i!r} to {_num(w)} by {_num(h)}")
            if abs(x - ox) > EPS or abs(y - oy) > EPS:
                notes.append(f"moved {i!r} {_say(x - ox, y - oy)}")
        return notes


def frame_members(doc: dict[str, Any]) -> dict[str, list[str]]:
    """Each frame's members: the shapes whose centre lies in it and in no smaller frame."""
    return _Board(doc).members


def parent_of(doc: dict[str, Any]) -> dict[str, str | None]:
    """Each shape's frame, the smallest section holding its centre, or ``None``."""
    return _Board(doc).parent


# ---------------------------------------------------------------------------- hugging


def _band(frame: dict[str, Any], nested: bool = False) -> int:
    """Height of the heading band a frame keeps inside its top: a Work board's, smaller
    for a frame inside another, and a figure's own small one for its parts."""
    head = frame.get("_heading")
    head = {**frame, **head} if isinstance(head, dict) else frame
    if head.get("titleInside") is False:
        return 0
    subtitle = bool(head.get("subtitle"))
    if not subtitle and not cs._text(frame):
        return 0
    if head.get("smallTitle") is True:
        return D.FRAME_BAND_SUBTITLE if subtitle else D.FRAME_BAND
    return canvas_work.frame_band(subtitle, nested)


def _loop_room(b: _Board, kids: list[str]) -> tuple[int, int]:
    """Room needed left and right of *kids* for connectors that loop back up beside them."""
    held = set(kids)
    left = right = False
    for e in b.doc.get("edges", []):
        if not isinstance(e, dict):
            continue
        src, dst = e.get("fromNode"), e.get("toNode")
        if src not in held or dst not in held or src == dst:
            continue
        a, c = b.box(src), b.box(dst)
        if not (c[1] + c[3] <= a[1] and _overlap_x(a, c)):
            continue
        side = e.get("fromSide") or e.get("toSide")
        if side == "left":
            left = True
        elif side == "right":
            right = True
        else:
            left = right = True
    return (LOOP_ROOM if left else 0, LOOP_ROOM if right else 0)


def _hug_one(b: _Board, fid: str) -> None:
    frame = b.nodes[fid]
    kids = [m for m in b.members[fid] if not _is_title(b.nodes[m])]
    if not kids:
        return
    boxes = [b.box(k) for k in kids]
    left_room, right_room = _loop_room(b, kids)
    x0 = min(x for x, _, _, _ in boxes) - PAD - left_room
    x1 = max(x + w for x, _, w, _ in boxes) + PAD + right_room
    nested = b.parent.get(fid) is not None
    y0 = min(y for _, y, _, _ in boxes) - (_band(frame, nested) or PAD)
    y1 = max(y + h for _, y, _, h in boxes) + PAD
    # Rounded outwards so that a member never ends up outside its frame.
    fx, fy = math.floor(x0 / GRID) * GRID, math.floor(y0 / GRID) * GRID
    right, bottom = math.ceil(x1 / GRID) * GRID, math.ceil(y1 / GRID) * GRID
    label_w = (
        len(cs._text(frame)) * 14 * 0.62 + 2 * D.FRAME_PAD
        if frame.get("smallTitle") is True
        else canvas_work.frame_title_width(cs._text(frame), nested)
    )
    width = max(right - fx, math.ceil(label_w / GRID) * GRID)
    b.set_box(fid, fx, fy, width, bottom - fy)


def _hug_all(b: _Board, frames: set[str]) -> None:
    order = sorted(frames, key=lambda f: (-b.depth(f), f))
    for fid in order:
        if b.is_frame(fid) and not b.locked(fid):
            _hug_one(b, fid)


def hug(doc: dict[str, Any], frame_ids: list[str] | set[str]) -> list[str]:
    """Fit each frame round its members, innermost first.

    A frame keeps :data:`PAD` on its left, right and bottom, and that plus its heading band above
    its members. It is never narrower than its title needs, and has 48 more on the side
    a connector loops back up its contents. Edges land on the 8 grid, rounded outwards.
    """
    b = _Board(doc)
    before = b.boxes()
    _hug_all(b, {f for f in frame_ids if b.is_frame(f)})
    return b.report(before)


# --------------------------------------------------------------------------- compose


class _Item:
    """A member's box while rows are worked out, and how far it has moved."""

    def __init__(self, ident: str, box: Box) -> None:
        self.id = ident
        self.x, self.y, self.w, self.h = box
        self.dx = self.dy = 0.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def right(self) -> float:
        return self.x + self.w

    def move(self, dx: float, dy: float) -> None:
        self.x += dx
        self.y += dy
        self.dx += dx
        self.dy += dy


def _gaps(row: list[_Item]) -> list[float]:
    return [row[i].x - row[i - 1].right for i in range(1, len(row))]


def _level_and_space(b: _Board, kids: list[str]) -> dict[str, tuple[float, float]]:
    """Moves that level near-level members of a frame and space those that touch."""
    items = sorted((_Item(k, b.box(k)) for k in kids), key=lambda it: it.cy)
    rows: list[list[_Item]] = []
    for it in items:
        if rows and abs(it.cy - rows[-1][0].cy) <= ROW_NEAR:
            rows[-1].append(it)
        else:
            rows.append([it])
    for row in rows:
        if len(row) < 2:
            continue
        # The outlier moves to the row's middle centre, not the majority.
        target = _median([it.cy for it in row])
        for it in row:
            if abs(target - it.cy) > EPS:
                it.move(0, target - it.cy)
        row.sort(key=lambda it: it.x)
        open_gaps = [g for g in _gaps(row) if g >= TOO_CLOSE]
        push_gap = max(_grid(_median(open_gaps)), GUTTER) if open_gaps else GUTTER
        for i in range(1, len(row)):
            if row[i].x - row[i - 1].right < TOO_CLOSE:
                dx = row[i - 1].right + push_gap - row[i].x
                for it in row[i:]:
                    it.move(dx, 0)
        if len(row) >= 3:
            even = max(_grid(_median(_gaps(row))), GUTTER)
            if all(even * EVEN_LOW <= g <= even * EVEN_HIGH for g in _gaps(row)):
                for i in range(1, len(row)):
                    dx = row[i - 1].right + even - row[i].x
                    if abs(dx) > EPS:
                        for it in row[i:]:
                            it.move(dx, 0)
    return {it.id: (it.dx, it.dy) for it in items if it.dx or it.dy}


def _keep_gaps(b: _Board, before: dict[str, Box]) -> None:
    """Shift top-level blocks down so they keep their gap below a block that grew."""
    tops = sorted((i for i in b.nodes if b.parent[i] is None), key=lambda i: before[i][:2][::-1])
    done: list[str] = []
    for i in tops:
        ox, oy, ow, oh = before[i]
        need: float | None = None
        for p in done:
            px, py, pw, ph = before[p]
            grew = b.box(p)[1] + b.box(p)[3] - (py + ph)
            if grew <= EPS or oy < py + ph - EPS or not _overlap_x(before[p], before[i]):
                continue
            want = b.box(p)[1] + b.box(p)[3] + (oy - (py + ph))
            need = want if need is None else max(need, want)
        if need is not None and not b.pinned(i):
            delta = need - b.box(i)[1]
            if delta > EPS:
                b.shift(i, 0, math.ceil(delta / GRID) * GRID)
        done.append(i)


def push_below(doc: dict[str, Any], grown: dict[str, Box]) -> list[str]:
    """Make room under each shape that grew taller: what sits under it moves down.

    *grown* holds each grown shape's box before it grew. The shapes in the same frame
    that sit wholly under its old bottom, across its width, move down by the growth on
    the grid, a frame with everything in it. The frame then fits round the taller
    shape, and if it grew in turn, what sits under it in its own frame moves the same
    way, up to the board's top level.
    """
    b = _Board(doc)
    before = b.boxes()
    for gid in sorted((g for g in grown if g in b.nodes), key=lambda g: before[g][1]):
        cur, old = gid, grown[gid]
        while True:
            now = b.box(cur)
            more = now[1] + now[3] - (old[1] + old[3])
            if more > EPS:
                step = math.ceil(more / GRID) * GRID
                parent = b.parent.get(cur)
                for s in list(b.nodes):
                    sb = b.box(s)
                    if (
                        s != cur
                        and b.parent.get(s) == parent
                        and sb[1] >= old[1] + old[3] - EPS
                        and _overlap_x(sb, old)
                        and not b.pinned(s)
                    ):
                        b.shift(s, 0, step)
            parent = b.parent.get(cur)
            if parent is None or b.locked(parent):
                break
            old = b.box(parent)
            _hug_one(b, parent)
            cur = parent
    return b.report(before)


#: Clearing a collision: the gap left between the two blocks (twice it between two
#: frames), and the most blocks one clearing may push along before it gives up.
CLEAR_GUTTER = 24
CLEAR_MAX_PUSHED = 40


def _side_by_side(b: _Board, mover: str, still: str) -> tuple[str, str] | None:
    """The two blocks that sit side by side in one frame (or at the top level) and hold
    *mover* and *still*; None when one holds the other."""
    chain_a = [mover, *b.ancestors(mover)]
    chain_b = [still, *b.ancestors(still)]
    if mover in chain_b or still in chain_a:
        return None
    for x in chain_a:
        for y in chain_b:
            if b.parent.get(x) == b.parent.get(y):
                return x, y
    return None


def _ahead(box: Box, other: Box, dx: float, dy: float) -> bool:
    """Whether *other* lies ahead of *box* in the direction it moves."""
    if dx > 0:
        return other[0] >= box[0]
    if dx < 0:
        return other[0] + other[2] <= box[0] + box[2]
    if dy > 0:
        return other[1] >= box[1]
    return other[1] + other[3] <= box[1] + box[3]


def _overlap(a: Box, c: Box) -> bool:
    return a[0] < c[0] + c[2] and c[0] < a[0] + a[2] and a[1] < c[1] + c[3] and c[1] < a[1] + a[3]


def clear_collision(doc: dict[str, Any], mover: str, still: str) -> list[str]:
    """Move *mover* clear of *still*, whose words collide; what moved, as notes.

    The blocks moved are the two that sit side by side and hold them, so a shape in one
    frame running into a shape in another moves its whole frame. The mover goes the
    shortest of the four ways out, plus a gutter (doubled between two frames), on the
    grid, and pushes along what it then runs into ahead of it in its own frame. Nothing
    moves when a push would have to move something locked, or more than
    :data:`CLEAR_MAX_PUSHED` blocks. The frames round them then fit, and blocks under a
    frame that grew keep their gap.
    """
    b = _Board(doc)
    if mover not in b.nodes or still not in b.nodes:
        return []
    pair = _side_by_side(b, mover, still)
    if pair is None:
        return []
    unit, other = pair
    if b.pinned(unit):
        if b.pinned(other):
            return []
        unit, other = other, unit
    a, c = b.box(unit), b.box(other)
    gutter = CLEAR_GUTTER * (2 if b.is_frame(unit) and b.is_frame(other) else 1)
    ways = [
        (c[0] + c[2] + gutter - a[0], 0.0),
        (c[0] - gutter - (a[0] + a[2]), 0.0),
        (0.0, c[1] + c[3] + gutter - a[1]),
        (0.0, c[1] - gutter - (a[1] + a[3])),
    ]
    dx, dy = min(ways, key=lambda w: abs(w[0]) + abs(w[1]))
    dx = math.copysign(math.ceil(abs(dx) / GRID) * GRID, dx) if dx else 0.0
    dy = math.copysign(math.ceil(abs(dy) / GRID) * GRID, dy) if dy else 0.0
    before = b.boxes()
    moves: dict[str, tuple[float, float]] = {unit: (dx, dy)}
    queue = [unit]
    parent = b.parent.get(unit)
    siblings = [s for s in b.nodes if b.parent.get(s) == parent and s not in (unit, other)]
    while queue:
        cur = queue.pop(0)
        mx, my = moves[cur]
        cx, cy, cw, ch = before[cur]
        moved = (cx + mx, cy + my, cw, ch)
        for s in siblings:
            if s in moves or not _overlap(moved, before[s]):
                continue
            if not _ahead(before[cur], before[s], dx, dy):
                continue
            if b.pinned(s) or len(moves) >= CLEAR_MAX_PUSHED:
                return []
            sx, sy, sw, sh = before[s]
            if dx > 0:
                need = (moved[0] + cw + CLEAR_GUTTER - sx, 0.0)
            elif dx < 0:
                need = (moved[0] - CLEAR_GUTTER - (sx + sw), 0.0)
            elif dy > 0:
                need = (0.0, moved[1] + ch + CLEAR_GUTTER - sy)
            else:
                need = (0.0, moved[1] - CLEAR_GUTTER - (sy + sh))
            moves[s] = (
                math.copysign(math.ceil(abs(need[0]) / GRID) * GRID, need[0]) if need[0] else 0.0,
                math.copysign(math.ceil(abs(need[1]) / GRID) * GRID, need[1]) if need[1] else 0.0,
            )
            queue.append(s)
    for s, (mx, my) in moves.items():
        b.shift(s, mx, my)
    _hug_all(b, set(b.ancestors(unit)))
    _keep_gaps(b, before)
    return b.report(before)


def _share_width(b: _Board, fid: str) -> None:
    """Give a frame's nodes its widest node's width, each keeping its centre, so its
    columns line up and the lines between them run straight. A figure drawn from
    Mermaid keeps the sizes its own layout gave it."""
    if isinstance(b.nodes[fid].get("mermaid"), str):
        return
    typed = [
        m
        for m in b.members[fid]
        if b.nodes[m].get("nodeType") not in (None, "page")
        and b.nodes[m].get("format") != "md"
        and not b.is_frame(m)
    ]
    if len(typed) < 2:
        return
    widest = max(b.box(m)[2] for m in typed)
    for m in typed:
        x, y, w, h = b.box(m)
        if w < widest - EPS and not b.pinned(m):
            b.set_box(m, _grid(x + w / 2 - widest / 2), y, widest, h)


def compose(doc: dict[str, Any], touched: set[str], created: set[str]) -> list[str]:
    """Correct the drift a write leaves, over the shapes it touched and the frames round them.

    Touched shapes (not frames) are snapped to the grid. In each affected frame, deepest
    first, its nodes take its widest node's width, keeping their centres; members
    whose centres are within 24 of a row's first are levelled on the row's
    median centre; a neighbour closer than 16 is pushed to the row's usual gap, taking
    everything to its right along; a row of three or more with roughly alike gaps gets
    equal gaps. Then the frames are fitted, and a top-level block under a frame that
    grew is moved down to keep the gap it had. A shape created in a frame's body counts
    as one of its members, as every shape in its box does; board titles never do.
    """
    b = _Board(doc)
    touched = {i for i in touched if i in b.nodes}
    if not touched:
        return []
    before = b.boxes()
    affected: set[str] = set()
    for i in touched | {c for c in created if c in b.nodes}:
        if b.is_frame(i) and i in touched:
            affected.add(i)
        if not _is_title(b.nodes[i]):
            affected.update(b.ancestors(i))
    for i in sorted(touched):
        n = b.nodes[i]
        if cs._kind(n) != "section" and not b.pinned(i):
            x, y, _, _ = b.box(i)
            b.set_box(i, _grid(x), _grid(y))
    for fid in sorted(affected, key=lambda f: (-b.depth(f), f)):
        if b.locked(fid):
            continue
        _share_width(b, fid)
        kids = [m for m in b.members[fid] if not _is_title(b.nodes[m]) and not b.pinned(m)]
        for k, (dx, dy) in sorted(_level_and_space(b, kids).items()):
            b.shift(k, dx, dy)
        _hug_one(b, fid)
    _keep_gaps(b, before)
    return b.report(before)


# ----------------------------------------------------------------------------- tidy


def _tidy_gutter(items: list[tuple[str, Box]], rows: list[list[int]]) -> float:
    gaps = [
        items[w[k + 1]][1][0] - (items[w[k]][1][0] + items[w[k]][1][2])
        for w in rows
        for k in range(len(w) - 1)
    ]
    gaps = [g for g in gaps if g > 0]
    if not gaps:
        return TIDY_GUTTER_DEFAULT
    return min(max(_grid(_median(gaps)), TIDY_GUTTER[0]), TIDY_GUTTER[1])


def _plan_tidy(
    items: list[tuple[str, Box]],
    centred: set[str],
    titles: list[tuple[str, Box]],
    gap: float | None,
) -> dict[str, tuple[float, float]]:
    """The move of each block that tidy makes, as ``id -> (dx, dy)``."""
    if len(items) < 2:
        return {}
    order = sorted(range(len(items)), key=lambda i: items[i][1][1])
    rows: list[list[int]] = []
    for i in order:
        if rows and items[i][1][1] - items[rows[-1][0]][1][1] <= TIDY_NEAR:
            rows[-1].append(i)
        else:
            rows.append([i])
    for r in rows:
        r.sort(key=lambda i: items[i][1][0])
    g = float(gap) if gap is not None else _tidy_gutter(items, rows)

    placed: dict[int, Box] = {}
    columns: list[float] = []
    for row in rows:
        start = items[row[0]][1][0]
        near = [c for c in columns if abs(c - start) <= TIDY_NEAR]
        x0 = min(near, key=lambda c: abs(c - start)) if near else start
        xs = [x0]
        for i in row[:-1]:
            xs.append(xs[-1] + items[i][1][2] + g)
        top: float | None = None
        for x, i in zip(xs, row):
            w = items[i][1][2]
            for px, py, pw, ph in placed.values():
                if px < x + w and x < px + pw:
                    top = py + ph + g if top is None else max(top, py + ph + g)
        if top is None:
            top = min(items[i][1][1] for i in row)
        level = all(items[i][0] in centred for i in row)
        band = max(items[i][1][3] for i in row) if level else 0
        for x, i in zip(xs, row):
            _, y, w, h = items[i][1]
            placed[i] = (x, top + round((band - h) / 2) if level else top, w, h)
            columns.append(x)

    out: dict[str, tuple[float, float]] = {}
    for i, (nid, (x, y, _, _)) in enumerate(items):
        dx, dy = round(placed[i][0] - x), round(placed[i][1] - y)
        if dx or dy:
            out[nid] = (dx, dy)
    for tid, (tx, ty, tw, th) in titles:
        below = [
            i
            for i, (_, r) in enumerate(items)
            if r[1] >= ty and r[0] < tx + tw and tx < r[0] + r[2]
        ]
        if not below:
            continue
        p = placed[min(below, key=lambda i: items[i][1][1])]
        dx, dy = round(p[0] - tx), round(p[1] - th - max(24.0, g * 0.4) - ty)
        if dx or dy:
            out[tid] = (dx, dy)
    return out


def tidy(doc: dict[str, Any], ids: list[str] | None = None, gap: int | None = None) -> list[str]:
    """Straighten a hand-placed arrangement of top-level blocks, keeping its order.

    Blocks form rows by top edge and are spaced by one gutter (the median gap, on the
    grid, 48 to 160, or *gap*); rows line up on left edges already used, sit a gutter
    below what is above them, and a row of plain shapes is centred on its tallest
    member. A frame carries its contents. Locked blocks stay, titles are put flush left
    above the block under them. An already tidy board yields no moves.
    """
    b = _Board(doc)
    before = b.boxes()
    wanted = set(ids) if ids is not None else None
    items: list[tuple[str, Box]] = []
    titles: list[tuple[str, Box]] = []
    centred: set[str] = set()
    for i, n in b.nodes.items():
        if b.parent[i] is not None or b.pinned(i) or (wanted is not None and i not in wanted):
            continue
        if _is_title(n):
            titles.append((i, before[i]))
            continue
        items.append((i, before[i]))
        if cs._kind(n) != "section" and not _is_page(n):
            centred.add(i)
    for i, (dx, dy) in _plan_tidy(items, centred, titles, gap).items():
        b.shift(i, dx, dy)
    return b.report(before)
