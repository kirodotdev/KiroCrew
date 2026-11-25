"""Layout steps for a canvas: containers laid out by arrangement, and placement.

A ``container`` step names content and intent and carries no coordinates: an
arrangement (``grid``, ``sequence``, ``tree`` or ``cluster``), an optional title that
draws it as a section, and children that are cards or other containers. This module
lays it out from the inside out, places it on the board without overlapping what is
there, and expands it into the primitive ``add`` and ``connect`` steps
:mod:`kiro_crew.surfaces.canvas_ops` applies.

What the board needs to remember about a layout is the ``layout`` field on the
container's own shapes, which the editor does not read, so a layout never changes how
the board behaves for the person. See the design doc, "Canvas layout steps for the
surface conductor", in the person's Artifacts library.

``layout`` fields:

* a card of container ``c``, at place ``i`` among its children:
  ``{"in": "c", "at": i}``, plus ``"under": "<node id>"`` in a tree;
* a titled container's section (its id is the container's id):
  ``{"in": "c", "frame": true, "arrange": ..., <options>, "parent": p, "parent_at": k}``;
* an untitled container has no shape of its own, so those same keys go in the
  document's top-level ``layouts`` map under its id, which the editor keeps and
  never reads;
* a grid's row and column titles: ``{"in": "c", "label": "col"|"row", "at": j}``;
* a line a container drew: ``{"in": "c"}``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

GRID = 24
CARD_GAP = 24
GROUP_GAP_X = 48
#: Groups stacked in a grid leave room for the title tab drawn above a section.
GROUP_GAP_Y = 72
PAD = 24
CONTAINER_GAP = 72
TREE_GAP = 96
SEQUENCE_GAP = 96
TITLE_BAND = 48
ROW_TITLE_W = 168

ARRANGEMENTS = ("grid", "sequence", "tree", "cluster")
DIRECTIONS = {"sequence": ("right", "down"), "tree": ("down", "right", "radial")}

#: Shapes one container step may expand into.
MAX_SHAPES = 300
MAX_DEPTH = 6


class LayoutError(ValueError):
    """A container that cannot be laid out or placed, and why."""


def snap(v: float) -> int:
    return int(round(v / GRID) * GRID)


def card_size(kind: str, text: str) -> tuple[int, int]:
    """The size a card takes for its text, every edge a multiple of the grid."""
    n = len(text)
    if kind == "sticky":
        if n < 40:
            return 192, 120
        if n <= 120:
            return 192, 192
        lines = math.ceil(n / 30) + text.count("\n")
        return 288, max(192, snap(lines * 22 + 48))
    if kind == "text":
        lines = math.ceil(max(n, 1) / 32) + text.count("\n")
        return 288, max(48, snap(lines * 26 + 12))
    if kind == "ellipse":
        return (264, 144) if n < 60 else (312, 192)
    if kind == "diamond":
        return 192, 168
    return (216, 120) if n < 60 else (264, 168)


@dataclass
class Item:
    """One shape of a laid-out container, at an offset from the container's corner."""

    id: str
    kind: str
    x: float
    y: float
    w: float
    h: float
    text: str
    color: str
    layout: dict[str, Any]


@dataclass
class Laid:
    """A laid-out container: its size, its shapes and its lines, from its own corner."""

    w: float
    h: float
    items: list[Item] = field(default_factory=list)
    #: ``(from, to, layout field, line style or None)``; ``"spoke"`` is a straight line
    #: aimed between the two centres, a radial tree's.
    edges: list[tuple[str, str, dict[str, Any], str | None]] = field(default_factory=list)
    #: The id a line to this container joins: its section, or its first shape.
    anchor: str = ""
    #: Untitled containers' layouts, for the document's top-level ``layouts`` map.
    registry: dict[str, dict[str, Any]] = field(default_factory=dict)

    def shift(self, dx: float, dy: float) -> None:
        for it in self.items:
            it.x += dx
            it.y += dy


def _is_container(spec: Any) -> bool:
    return isinstance(spec, dict) and (
        "title" in spec or "arrange" in spec or ("children" in spec and "text" not in spec)
    )


# ---- arrangements: offsets of sized children, shared with the fits-layout check ----


def frame_top(titled_children: bool) -> int:
    """A section's top padding: room for its children's own title tabs when it has any."""
    return PAD + TITLE_BAND if titled_children else PAD


def grid_columns(n: int, containers: bool, columns: Any = None) -> int:
    if isinstance(columns, int) and columns >= 1:
        return min(columns, max(n, 1))
    if containers:
        return n if n <= 6 else math.ceil(math.sqrt(n))
    return n if n <= 3 else 3 if n <= 9 else 4


def arrange_grid(
    sizes: list[tuple[float, float]], cols: int, containers: bool
) -> tuple[list[tuple[float, float]], float, float]:
    gx, gy = (GROUP_GAP_X, GROUP_GAP_Y) if containers else (CARD_GAP, CARD_GAP)
    rows = math.ceil(len(sizes) / cols) if sizes else 0
    col_w = [0.0] * cols
    row_h = [0.0] * rows
    for i, (w, h) in enumerate(sizes):
        col_w[i % cols] = max(col_w[i % cols], w)
        row_h[i // cols] = max(row_h[i // cols], h)
    xs = [sum(col_w[:c]) + gx * c for c in range(cols)]
    ys = [sum(row_h[:r]) + gy * r for r in range(rows)]
    offs = [(xs[i % cols], ys[i // cols]) for i in range(len(sizes))]
    return offs, (xs[-1] + col_w[-1] if cols else 0), (ys[-1] + row_h[-1] if rows else 0)


def arrange_sequence(
    sizes: list[tuple[float, float]], direction: str
) -> tuple[list[tuple[float, float]], float, float]:
    offs: list[tuple[float, float]] = []
    at = 0.0
    for w, h in sizes:
        offs.append((at, 0.0) if direction == "right" else (0.0, at))
        at += (w if direction == "right" else h) + SEQUENCE_GAP
    span = max(at - SEQUENCE_GAP, 0)
    if direction == "right":
        return offs, span, max((h for _, h in sizes), default=0)
    return offs, max((w for w, _ in sizes), default=0), span


def arrange_cluster(
    sizes: list[tuple[float, float]], containers: bool
) -> tuple[list[tuple[float, float]], float, float]:
    gap = GROUP_GAP_X if containers else CARD_GAP
    area = sum(w * h for w, h in sizes)
    # Roughly square, but wide enough for at least two children side by side.
    widest = max((w for w, _ in sizes), default=0)
    target = max(widest * (2 if len(sizes) > 1 else 1) + gap, math.sqrt(area) * 1.4)
    offs: list[tuple[float, float]] = []
    x = y = row_h = width = 0.0
    for w, h in sizes:
        if x > 0 and x + w > target:
            x = 0.0
            y += row_h + (GROUP_GAP_Y if containers else CARD_GAP)
            row_h = 0.0
        offs.append((x, y))
        width = max(width, x + w)
        row_h = max(row_h, h)
        x += w + gap
    return offs, width, y + row_h


def _overlap(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float], m: float = 0
) -> bool:
    return (
        a[0] < b[0] + b[2] + m
        and b[0] < a[0] + a[2] + m
        and a[1] < b[1] + b[3] + m
        and b[1] < a[1] + a[3] + m
    )


def arrange_tree(
    sizes: list[tuple[float, float]], under: list[int], direction: str
) -> tuple[list[tuple[float, float]], float, float]:
    """Offsets for tree nodes; ``under[i]`` is node ``i``'s parent index, -1 for the root."""
    n = len(sizes)
    if not n:
        return [], 0, 0
    kids: dict[int, list[int]] = {i: [] for i in range(n)}
    root = 0
    for i, p in enumerate(under):
        if p < 0:
            root = i
        else:
            kids[p].append(i)
    pos: dict[int, tuple[float, float]] = {}
    if direction in ("down", "right"):
        down = direction == "down"

        def span(i: int) -> float:
            own = sizes[i][0] if down else sizes[i][1]
            cs = kids[i]
            if not cs:
                return own
            return max(own, sum(span(c) for c in cs) + GROUP_GAP_X * (len(cs) - 1))

        def place(i: int, lo: float, depth_at: float) -> None:
            s = span(i)
            w, h = sizes[i]
            own = w if down else h
            across = lo + (s - own) / 2
            pos[i] = (across, depth_at) if down else (depth_at, across)
            nxt = depth_at + (h if down else w) + TREE_GAP
            cs = kids[i]
            total = sum(span(c) for c in cs) + GROUP_GAP_X * (len(cs) - 1)
            at = lo + (s - total) / 2
            for c in cs:
                place(c, at, nxt)
                at += span(c) + GROUP_GAP_X

        place(root, 0.0, 0.0)
    else:
        # Radial: the root in the middle cell of a ring of cells, each branch laid out
        # downward as its own block in one of the cells round it, so every spoke runs
        # straight from the root to its branch without crossing another.
        branches = kids[root]
        slots = radial_slots(len(branches))
        ring = max((max(abs(r), abs(c)) for r, c in slots), default=1)
        blocks: dict[
            tuple[int, int], tuple[int, list[int], list[tuple[float, float]], float, float]
        ] = {}
        for b, slot in zip(branches, slots):
            sub = [b]
            for s_ in sub:
                sub.extend(kids[s_])
            idx = {s_: k for k, s_ in enumerate(sub)}
            offs_b, bw, bh = arrange_tree(
                [sizes[s_] for s_ in sub], [-1] + [idx[under[s_]] for s_ in sub[1:]], "down"
            )
            blocks[slot] = (b, sub, offs_b, bw, bh)
        cells = range(-ring, ring + 1)
        col_w = {c: 0.0 for c in cells}
        row_h = {r: 0.0 for r in cells}
        col_w[0], row_h[0] = sizes[root]
        for (r, c), (_b, _sub, _o, bw, bh) in blocks.items():
            col_w[c] = max(col_w[c], bw)
            row_h[r] = max(row_h[r], bh)
        col_x: dict[int, float] = {}
        row_y: dict[int, float] = {}
        at = 0.0
        for c in cells:
            col_x[c] = at
            at += col_w[c] + (TREE_GAP if col_w[c] else 0)
        at = 0.0
        for r in cells:
            row_y[r] = at
            at += row_h[r] + (TREE_GAP if row_h[r] else 0)

        def centred(r: int, c: int, w: float, h: float) -> tuple[float, float]:
            return col_x[c] + (col_w[c] - w) / 2, row_y[r] + (row_h[r] - h) / 2

        pos[root] = centred(0, 0, *sizes[root])
        for (r, c), (_b, sub, offs_b, bw, bh) in blocks.items():
            bx, by = centred(r, c, bw, bh)
            for s_, (ox, oy) in zip(sub, offs_b):
                pos[s_] = (bx + ox, by + oy)
    xs = [pos[i][0] for i in range(n)]
    ys = [pos[i][1] for i in range(n)]
    x0, y0 = min(xs), min(ys)
    offs: list[tuple[float, float]] = [
        (snap(pos[i][0] - x0), snap(pos[i][1] - y0)) for i in range(n)
    ]
    w = max(offs[i][0] + sizes[i][0] for i in range(n))
    h = max(offs[i][1] + sizes[i][1] for i in range(n))
    return offs, w, h


def radial_slots(n: int) -> list[tuple[int, int]]:
    """``(row, column)`` cells round the root at (0, 0), in the order branches fill them.

    The first ring holds eight: right, left, below, above, then the corners. More
    branches start the next ring out, clockwise from the right, and so on.
    """
    first = [(0, 1), (0, -1), (1, 0), (-1, 0), (-1, 1), (1, -1), (1, 1), (-1, -1)]
    out = first[:n]
    k = 2
    while len(out) < n:
        ring = [
            (r, c) for r in range(-k, k + 1) for c in range(-k, k + 1) if max(abs(r), abs(c)) == k
        ]
        ring.sort(key=lambda rc: (math.atan2(rc[0], rc[1]) + 2 * math.pi) % (2 * math.pi))
        out.extend(ring[: n - len(out)])
        k += 1
    return out


# ---- building a container from a step --------------------------------------------


class _Builder:
    def __init__(self, taken: set[str], colors: frozenset[str], kinds: tuple[str, ...]) -> None:
        self.taken = taken
        self.colors = colors
        self.kinds = kinds
        self.count = 0

    def new_id(self, want: Any, fallback: str) -> str:
        if want is not None:
            if not isinstance(want, str) or not want or len(want) > 40:
                raise LayoutError("an id must be 1-40 characters")
            if want in self.taken:
                raise LayoutError(f"id {want!r} is already used on this canvas")
            self.taken.add(want)
            return want
        made, k = fallback, 1
        while made in self.taken:
            k += 1
            made = f"{fallback}-{k}"
        self.taken.add(made)
        return made

    def color(self, v: Any, default: str) -> str:
        if v is None:
            return default
        if v not in self.colors:
            raise LayoutError(f"color must be one of {', '.join(sorted(self.colors))}")
        return str(v)

    def card(self, spec: Any, cid: str, at: int, card_color: str) -> Item:
        self.count += 1
        if self.count > MAX_SHAPES:
            raise LayoutError(f"one container may make at most {MAX_SHAPES} shapes")
        if isinstance(spec, str):
            spec = {"text": spec}
        if not isinstance(spec, dict):
            raise LayoutError("a card is a string or an object with text")
        text = spec.get("text", "")
        if not isinstance(text, str) or len(text) > 4000:
            raise LayoutError("a card's text must be a string of at most 4000 characters")
        kind = spec.get("kind", "sticky")
        if kind not in self.kinds or kind == "section":
            raise LayoutError(
                f"a card's kind must be one of {', '.join(k for k in self.kinds if k != 'section')}"
            )
        w, h = card_size(kind, text)
        return Item(
            id=self.new_id(spec.get("id"), f"{cid}-{at + 1}"),
            kind=kind,
            x=0,
            y=0,
            w=w,
            h=h,
            text=text,
            color=self.color(spec.get("color"), card_color),
            layout={"in": cid, "at": at},
        )

    def container(
        self, spec: dict[str, Any], cid: str, card_color: str, depth: int, stack: bool = False
    ) -> Laid:
        """*stack*: the parent sets this container beside its siblings in a row, so a grid
        of cards defaults to one column (a kanban or retro column), not one row."""
        if depth > MAX_DEPTH:
            raise LayoutError(f"containers nest at most {MAX_DEPTH} deep")
        arrange = spec.get("arrange", "grid")
        if arrange not in ARRANGEMENTS:
            raise LayoutError(f"arrange must be one of {', '.join(ARRANGEMENTS)}")
        children = spec.get("children", [])
        if not isinstance(children, list) or not children:
            raise LayoutError(f"container {cid!r} needs a non-empty list of children")
        title = spec.get("title")
        if title is not None and (not isinstance(title, str) or len(title) > 200):
            raise LayoutError("a title must be a string of at most 200 characters")
        card_color = self.color(spec.get("card_color"), card_color)
        meta: dict[str, Any] = {"arrange": arrange}
        direction = spec.get("direction")
        if arrange in DIRECTIONS:
            if direction is None:
                direction = DIRECTIONS[arrange][0]
            if direction not in DIRECTIONS[arrange]:
                raise LayoutError(
                    f"a {arrange}'s direction must be one of {', '.join(DIRECTIONS[arrange])}"
                )
            meta["direction"] = direction
        if arrange == "tree":
            laid = self._tree(children, cid, card_color, depth, str(direction))
        else:
            laid = self._flat(spec, arrange, children, cid, card_color, depth, meta, stack)
        laid.anchor = next((it.id for it in laid.items if "label" not in it.layout), cid)
        if title is not None:
            top = frame_top(any(it.layout.get("frame") for it in laid.items))
            sec = Item(
                id=cid,
                kind="section",
                x=0,
                y=0,
                w=laid.w + 2 * PAD,
                h=laid.h + PAD + top,
                text=title,
                color=self.color(spec.get("color"), "smoke"),
                layout={"in": cid, "frame": True, **meta},
            )
            laid.shift(PAD, top)
            laid.items.insert(0, sec)
            laid.w, laid.h = sec.w, sec.h
            laid.anchor = cid
        else:
            laid.registry[cid] = dict(meta)
        return laid

    def _flat(
        self,
        spec: dict[str, Any],
        arrange: str,
        children: list[Any],
        cid: str,
        card_color: str,
        depth: int,
        meta: dict[str, Any],
        stack: bool = False,
    ) -> Laid:
        parts: list[Laid] = []
        is_box = [_is_container(c) for c in children]
        # Whether this container sets its children side by side in one row.
        in_row = (arrange == "sequence" and meta.get("direction") == "right") or (
            arrange == "grid"
            and grid_columns(len(children), any(is_box), spec.get("columns")) == len(children)
        )
        for i, c in enumerate(children):
            if is_box[i]:
                sub_id = self.new_id(c.get("id"), f"{cid}-{i + 1}")
                sub = self.container(c, sub_id, card_color, depth + 1, stack=in_row)
                self._link(sub, sub_id, cid, i)
                parts.append(sub)
            else:
                it = self.card(c, cid, i, card_color)
                parts.append(Laid(it.w, it.h, [it], [], it.id))
        # Sections side by side in a row share one height (lanes), and stacked ones in a
        # downward sequence share one width, so the row reads evenly and arrows run straight.
        down = arrange == "sequence" and meta.get("direction") == "down"
        if in_row or down:
            framed = [
                p
                for p in parts
                if p.items and p.items[0].kind == "section" and p.items[0].id == p.anchor
            ]
            if len(framed) > 1:
                span = max(p.w if down else p.h for p in framed)
                for p in framed:
                    sec = p.items[0]
                    if down:
                        sec.w = p.w = span
                    else:
                        sec.h = p.h = span
                    sec.layout["fill"] = "width" if down else "height"
        sizes = [(p.w, p.h) for p in parts]
        containers = any(is_box)
        labels: list[Item] = []
        if arrange == "grid":
            cols = grid_columns(
                len(parts),
                containers,
                spec.get("columns") or (1 if stack and not containers else None),
            )
            meta["columns"] = cols
            offs, w, h = arrange_grid(sizes, cols, containers)
            dx, dy = 0.0, 0.0
            col_titles = spec.get("column_titles") or []
            row_titles = spec.get("row_titles") or []
            if not isinstance(col_titles, list) or not isinstance(row_titles, list):
                raise LayoutError("column_titles and row_titles must be lists of strings")
            if row_titles:
                dx = ROW_TITLE_W + CARD_GAP
            if col_titles:
                dy = TITLE_BAND + CARD_GAP
            col_x = sorted({o[0] for o in offs})
            row_y = sorted({o[1] for o in offs})
            for j, t in enumerate(col_titles[: len(col_x)]):
                labels.append(
                    self._label(
                        t,
                        cid,
                        "col",
                        j,
                        dx + col_x[j],
                        0,
                        sizes[j][0] if j < len(sizes) else 192,
                        TITLE_BAND,
                    )
                )
            for j, t in enumerate(row_titles[: len(row_y)]):
                labels.append(
                    self._label(t, cid, "row", j, 0, dy + row_y[j], ROW_TITLE_W, TITLE_BAND)
                )
            offs = [(x + dx, y + dy) for x, y in offs]
            w, h = w + dx, h + dy
        elif arrange == "sequence":
            offs, w, h = arrange_sequence(sizes, meta["direction"])
        else:
            offs, w, h = arrange_cluster(sizes, containers)
        out = Laid(w, h, list(labels))
        for p, (ox, oy) in zip(parts, offs):
            p.shift(ox, oy)
            out.items.extend(p.items)
            out.edges.extend(p.edges)
            out.registry.update(p.registry)
        if arrange == "sequence" and spec.get("arrows", True) is not False:
            for a, b in zip(parts, parts[1:]):
                out.edges.append((a.anchor, b.anchor, {"in": cid}, None))
        return out

    def _tree(
        self, children: list[Any], cid: str, card_color: str, depth: int, direction: str
    ) -> Laid:
        if len(children) != 1:
            raise LayoutError(
                "a tree has one child, its root; the root's children are the branches"
            )
        nodes: list[Laid] = []
        under: list[int] = []
        node_ids: list[str] = []

        def visit(spec: Any, parent: int) -> None:
            at = len(nodes)
            if _is_container(spec):
                if parent < 0:
                    raise LayoutError("a tree's root is a card, not a container")
                sub_id = self.new_id(spec.get("id"), f"{cid}-{at + 1}")
                sub = self.container(spec, sub_id, card_color, depth + 1)
                self._link(sub, sub_id, cid, at, under=node_ids[parent])
                nodes.append(sub)
                under.append(parent)
                node_ids.append(sub.anchor)
                return
            it = self.card(spec, cid, at, card_color)
            if parent >= 0:
                it.layout["under"] = node_ids[parent]
            nodes.append(Laid(it.w, it.h, [it], [], it.id))
            under.append(parent)
            node_ids.append(it.id)
            kids = spec.get("children", []) if isinstance(spec, dict) else []
            if not isinstance(kids, list):
                raise LayoutError("a tree node's children must be a list")
            for k in kids:
                visit(k, at)

        visit(children[0], -1)
        offs, w, h = arrange_tree([(n.w, n.h) for n in nodes], under, direction)
        out = Laid(w, h)
        for i, (n, (ox, oy)) in enumerate(zip(nodes, offs)):
            n.shift(ox, oy)
            out.items.extend(n.items)
            out.edges.extend(n.edges)
            out.registry.update(n.registry)
            if under[i] >= 0:
                out.edges.append(
                    (
                        node_ids[under[i]],
                        n.anchor,
                        {"in": cid},
                        "spoke" if direction == "radial" else None,
                    )
                )
        return out

    def _label(
        self, text: Any, cid: str, which: str, at: int, x: float, y: float, w: float, h: float
    ) -> Item:
        if not isinstance(text, str) or len(text) > 200:
            raise LayoutError("a row or column title must be a string of at most 200 characters")
        self.count += 1
        return Item(
            self.new_id(None, f"{cid}-{which}{at + 1}"),
            "text",
            x,
            y,
            w,
            h,
            text,
            "dark",
            {"in": cid, "label": which, "at": at},
        )

    @staticmethod
    def _link(sub: Laid, sub_id: str, parent: str, at: int, under: str | None = None) -> None:
        """Record, where the sub-container keeps its layout, where it sits in its parent."""
        rec = head_record(sub, sub_id)
        rec["parent"] = parent
        rec["parent_at"] = at
        if under is not None:
            rec["under"] = under


def head_record(laid: Laid, cid: str) -> dict[str, Any]:
    """Where container *cid* keeps its layout: its section's field, or its registry entry."""
    if cid in laid.registry:
        return laid.registry[cid]
    return next(it.layout for it in laid.items if it.id == cid and it.layout.get("frame"))


def build(
    spec: dict[str, Any], taken: set[str], colors: frozenset[str], kinds: tuple[str, ...]
) -> tuple[str, Laid]:
    """Lay out a top-level container step, at its own corner; *taken* gains its ids."""
    b = _Builder(taken, colors, kinds)
    cid = b.new_id(spec.get("id"), "c")
    laid = b.container(spec, cid, "yellow", 0)
    head_record(laid, cid)["parent"] = None
    return cid, laid


# ---- placement -------------------------------------------------------------------

Box = tuple[float, float, float, float]

SIDES = ("right-of", "left-of", "below", "above")


def placement_candidates(anchor: Box, w: float, h: float, side: str) -> list[tuple[float, float]]:
    """Positions along one side of *anchor*, nearest first, then further out."""
    ax, ay, aw, ah = anchor
    out: list[tuple[float, float]] = []
    for ring in range(12):
        step = CONTAINER_GAP + ring * CONTAINER_GAP
        for slide in range(0, 40):
            off = slide * GRID
            if side == "right-of":
                out.append((ax + aw + step, ay + off))
            elif side == "left-of":
                out.append((ax - step - w, ay + off))
            elif side == "below":
                out.append((ax + off, ay + ah + step))
            else:
                out.append((ax + off, ay - step - h))
    return out


def find_place(
    occupied: list[Box], w: float, h: float, place: str, anchor: Box | None
) -> tuple[int, int]:
    """Where a box of *w* x *h* goes for *place*, clear of *occupied*."""
    if not occupied:
        return 0, 0
    if anchor is None:
        xs = [b[0] for b in occupied]
        ys = [b[1] for b in occupied]
        anchor = (
            min(xs),
            min(ys),
            max(b[0] + b[2] for b in occupied) - min(xs),
            max(b[1] + b[3] for b in occupied) - min(ys),
        )
        sides = ["right-of", "below"]
    else:
        side = place.split()[0]
        near = ["right-of", "below", "left-of", "above"]
        sides = near if side == "near" else [side, *[s for s in near if s != side]]
    for side in sides:
        for x, y in placement_candidates(anchor, w, h, side):
            box = (snap(x), snap(y), w, h)
            if not any(_overlap(box, o, CONTAINER_GAP / 2 - 1) for o in occupied):
                return int(box[0]), int(box[1])
    raise LayoutError(f"no free space was found for {place!r}")


def parse_place(place: Any) -> tuple[str, str | None]:
    """``(side, anchor id)`` for a ``place`` value; ``free`` has no anchor."""
    if place is None or place == "free":
        return "free", None
    if not isinstance(place, str):
        raise LayoutError("place must be a string such as 'right-of center' or 'free'")
    parts = place.split()
    if len(parts) != 2 or parts[0] not in (*SIDES, "near"):
        raise LayoutError(
            "place is 'right-of <id>', 'left-of <id>', 'below <id>', 'above <id>', 'near <id>' or 'free'"
        )
    return parts[0], parts[1]
