"""A layered (Sugiyama-style) layout for one figure.

``layout`` works a flow out from its lines: cycle breaking, longest-path layering,
barycenter crossing reduction, and coordinates that keep lines straight. Frames are
compound: a frame's children are laid out by the same algorithm, and the frame
becomes one block of the outer flow. A level whose blocks spread further than its
budget wraps into a grid.

It is used for a figure written as Mermaid (:mod:`kiro_crew.surfaces.canvas_mermaid`),
whose source names nodes and lines but no positions. It lays out that figure alone,
never the board round it. It is pure: it takes sizes and returns positions.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

#: Width:height a diagram should read at. Screens are landscape, so slightly wide.
TARGET_ASPECT = 1.4
#: A figure inside a section reads left to right: it takes the flow nearest this shape.
FIGURE_ASPECT = 3.0
#: How far a whole diagram may spread across the cross axis before rows wrap.
BOARD_EXTENT = 1800.0
#: A frame inside a flow stays a narrow stack until its column gets taller than this.
COLUMN_EXTENT = 1100.0
#: Tops closer than this are meant to be level; left edges closer, to line up.
NEAR = 64.0
GRID = 8.0

Rect = tuple[float, float, float, float]


@dataclass
class Block:
    """One shape to lay out, at its current place and size."""

    id: str
    x: float
    y: float
    w: float
    h: float
    #: ``frame``, ``node``, ``page``, ``text`` or ``other``.
    kind: str = "other"
    #: A frame's direct children, by id.
    children: list[str] = field(default_factory=list)
    #: A frame's label length in characters, for its narrowest width.
    label_chars: int = 0
    #: How far a frame's contents sit below its top: its title band.
    header: float = 0.0
    #: A frame's padding round its contents.
    pad: float = 24.0
    #: A text's size, for ordering titles biggest first.
    font: float = 14.0
    #: A frame's title width, when its board measures it itself; else from label_chars.
    title_w: float = 0.0


def _bounds(rects: list[Rect]) -> Rect:
    if not rects:
        return (0.0, 0.0, 0.0, 0.0)
    x0 = min(r[0] for r in rects)
    y0 = min(r[1] for r in rects)
    x1 = max(r[0] + r[2] for r in rects)
    y1 = max(r[1] + r[3] for r in rects)
    return (x0, y0, x1 - x0, y1 - y0)


def _score(m: dict[str, Rect], target: float = TARGET_ASPECT) -> float:
    """How far a layout's shape is from *target*, as a ratio (1 is spot on)."""
    b = _bounds(list(m.values()))
    if b[2] <= 0 or b[3] <= 0:
        return math.inf
    a = b[2] / b[3]
    return max(a / target, target / a)


def _cross(direction: str) -> str:
    return "TB" if direction in ("LR", "RL") else "LR"


def _min_width(b: Block) -> float:
    if b.title_w:
        return math.ceil(b.title_w / GRID) * GRID
    if not b.label_chars:
        return 0.0
    return math.ceil((b.label_chars * 14 * 0.62 + 2 * b.pad + 8) / GRID) * GRID


class _Board:
    def __init__(
        self,
        blocks: dict[str, Block],
        edges: list[tuple[str, str]],
        label_w: dict[tuple[str, str], float] | None = None,
    ) -> None:
        self.blocks = blocks
        self.edges = edges
        #: The width of each line's label, by its two ends, so the gap it sits in fits it.
        self.label_w = label_w or {}
        #: Blocks the flow starts from (a flowchart's start nodes).
        self.first: set[str] = set()

    def descendants(self, fid: str) -> list[str]:
        out: list[str] = []
        stack = [fid]
        seen: set[str] = set()
        while stack:
            b = self.blocks.get(stack.pop())
            if b is None:
                continue
            for c in b.children:
                if c not in seen:
                    seen.add(c)
                    out.append(c)
                    stack.append(c)
        return out

    def has_lines(self, ids: list[str]) -> bool:
        """Whether a line joins two of *ids*, or anything they hold."""
        own: dict[str, str] = {}
        for i in ids:
            own[i] = i
            for d in self.descendants(i):
                own[d] = i
        return any(a in own and b in own and own[a] != own[b] for a, b in self.edges)

    def fixed(self, fid: str) -> bool:
        """A frame of plain pieces with no lines or frames or pages in it, such as a row
        of stats: its own grid is kept as it is, as one block."""
        kids = self.blocks[fid].children
        if any(self.blocks[k].kind in ("frame", "page") for k in kids):
            return False
        return not self.has_lines(kids)

    def equal_columns(self) -> None:
        """Every node in a frame as wide as the widest node in it, so they line up."""
        for f in list(self.blocks.values()):
            if f.kind != "frame":
                continue
            nodes = [self.blocks[c] for c in f.children if self.blocks[c].kind == "node"]
            if not nodes:
                continue
            widest = max(n.w for n in nodes)
            for n in nodes:
                n.w = widest

    def graph(
        self, ids: list[str], direction: str, spacing: float, extent: float
    ) -> dict[str, Rect]:
        """One level of the flow; frames recurse in the cross direction as single blocks."""
        n = len(ids)
        result: dict[str, Rect] = {}
        if n == 0:
            return result
        index = {i: k for k, i in enumerate(ids)}
        laid: dict[str, dict[str, Rect]] = {}
        size: list[tuple[float, float]] = []
        for i in ids:
            b = self.blocks[i]
            kids = [c for c in b.children if c in self.blocks]
            if b.kind == "frame" and kids and not self.fixed(i):
                # A frame in a flow reads best as a narrow stack: one column of children,
                # taking a second only once one would be taller than a screen.
                widest = max([160.0] + [self.blocks[k].w for k in kids])
                stack = sum(self.blocks[k].h + spacing * 0.75 for k in kids)
                cols = max(1.0, math.ceil(stack / COLUMN_EXTENT))

                def inner(d: str) -> dict[str, Rect]:
                    sub_extent = (
                        cols * (widest + spacing) - spacing if d == "TB" else COLUMN_EXTENT * 0.6
                    )
                    return self.graph(kids, d, spacing * 0.75, sub_extent)

                if self.has_lines(kids):
                    # A figure (a frame whose pieces are joined by lines) takes whichever
                    # flow comes nearest FIGURE_ASPECT, judged as the frame will look,
                    # with its title band and padding.
                    def framed(m: dict[str, Rect], f: Block = b) -> float:
                        sb = _bounds(list(m.values()))
                        box = (0.0, 0.0, sb[2] + 2 * f.pad, sb[3] + (f.header or f.pad) + f.pad)
                        return _score({"f": box}, FIGURE_ASPECT)

                    sub = min((inner("LR"), inner("TB")), key=framed)
                else:
                    sub = inner(_cross(direction))
                sb = _bounds(list(sub.values()))
                w = max(sb[2] + 2 * b.pad, _min_width(b))
                size.append((w, sb[3] + 2 * b.pad + b.header - (b.pad if b.header else 0)))
                laid[i] = sub
                continue
            size.append((b.w, b.h))

        # Edges between these blocks; a line into a nested child counts on its frame.
        owner: dict[str, str] = {}
        for i in ids:
            if self.blocks[i].kind == "frame":
                for d in self.descendants(i):
                    owner[d] = i

        def resolve(sid: str) -> int | None:
            if sid in index:
                return index[sid]
            o = owner.get(sid)
            return index.get(o) if o is not None else None

        edges: set[tuple[int, int]] = set()
        label_w: dict[tuple[int, int], float] = {}
        for a, b2 in self.edges:
            f, t = resolve(a), resolve(b2)
            if f is not None and t is not None and f != t:
                edges.add((f, t))
                w = self.label_w.get((a, b2), 0.0)
                for key in ((f, t), (t, f)):
                    label_w[key] = max(label_w.get(key, 0.0), w)

        # Cycle breaking: depth first from the sources, reversing back edges.
        out: list[list[int]] = [[] for _ in range(n)]
        for f, t in edges:
            out[f].append(t)
        for o in out:
            o.sort()
        state = [0] * n
        dag: set[tuple[int, int]] = set()

        def dfs(u: int) -> None:
            state[u] = 1
            for v in out[u]:
                if state[v] == 1:
                    dag.add((v, u))
                elif state[v] == 0:
                    dag.add((u, v))
                    dfs(v)
                else:
                    dag.add((u, v))
            state[u] = 2

        indeg0 = [0] * n
        for _f, t in edges:
            indeg0[t] += 1
        # A block marked as where the flow starts is searched first, so a loop is cut
        # on the line back into it rather than wherever the search happened to begin.
        starts = {k for k, i in enumerate(ids) if i in self.first}
        for s in sorted(range(n), key=lambda i: (i not in starts, indeg0[i], i)):
            if state[s] == 0:
                dfs(s)

        # Longest-path layering.
        succ: list[list[int]] = [[] for _ in range(n)]
        pred: list[list[int]] = [[] for _ in range(n)]
        for f, t in sorted(dag):
            succ[f].append(t)
            pred[t].append(f)
        layer = [0] * n
        indeg = [len(p) for p in pred]
        q = deque(i for i in range(n) if indeg[i] == 0)
        while q:
            u = q.popleft()
            for v in succ[u]:
                layer[v] = max(layer[v], layer[u] + 1)
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)
        # Blocks with no edges follow the flow instead of sitting in its first layer.
        linked = {k for e in edges for k in e}
        max_layer = max(layer) if layer else 0
        trailing = bool(linked) and len(linked) < n
        layers: list[list[int]] = [[] for _ in range(max_layer + 1 + int(trailing))]
        for v in range(n):
            layers[max_layer + 1 if trailing and v not in linked else layer[v]].append(v)

        horizontal = direction in ("LR", "RL")

        def cross_size(v: int) -> float:
            return size[v][1] if horizontal else size[v][0]

        def main_size(v: int) -> float:
            return size[v][0] if horizontal else size[v][1]

        _wrap(layers, cross_size, spacing, extent)

        # Crossing reduction: barycenter sweeps down and up.
        pos = [0.0] * n
        for lay in layers:
            for k, v in enumerate(lay):
                pos[v] = float(k)
        for it in range(8):
            down = it % 2 == 0
            rng = range(1, len(layers)) if down else range(len(layers) - 2, -1, -1)
            for li in rng:
                keyed = []
                for v in layers[li]:
                    nb = pred[v] if down else succ[v]
                    bc = sum(pos[u] for u in nb) / len(nb) if nb else pos[v]
                    keyed.append((bc, v))
                keyed.sort()
                layers[li] = [v for _b, v in keyed]
                for k, v in enumerate(layers[li]):
                    pos[v] = float(k)

        # Cross axis: start centred, then pull toward neighbours, keeping order.
        cross_at = [0.0] * n
        totals = [
            sum(cross_size(v) for v in lay) + spacing * max(0, len(lay) - 1) for lay in layers
        ]
        widest_total = max(totals) if totals else 0.0
        for li, lay in enumerate(layers):
            # A layer of blocks nothing joins (sections, pages) lines up on its start, as
            # panels do; a layer of joined boxes is centred so its lines run straight.
            joined = any(pred[v] or succ[v] for v in lay)
            c = (widest_total - totals[li]) / 2 if joined else 0.0
            for v in lay:
                cross_at[v] = c
                c += cross_size(v) + spacing

        def centre(v: int) -> float:
            return cross_at[v] + cross_size(v) / 2

        for it in range(6):
            down = it % 2 == 0
            rng = range(1, len(layers)) if down else range(len(layers) - 2, -1, -1)
            for li in rng:
                lay = layers[li]
                want = []
                for v in lay:
                    nb = pred[v] if down else succ[v]
                    want.append(
                        sum(centre(u) for u in nb) / len(nb) - cross_size(v) / 2
                        if nb
                        else cross_at[v]
                    )
                offset = [0.0] * len(lay)
                for k in range(1, len(lay)):
                    offset[k] = offset[k - 1] + cross_size(lay[k - 1]) + spacing
                # Pool adjacent violators: a packed run sits centred on where it wants to be.
                runs: list[tuple[int, int, float]] = []
                for k in range(len(lay)):
                    runs.append((k, k, want[k]))
                    while len(runs) >= 2:
                        a0, a1, ap = runs[-2]
                        _b0, b1, bp = runs[-1]
                        a_end = ap + offset[a1] - offset[a0] + cross_size(lay[a1])
                        if a_end + spacing <= bp + 1e-6:
                            break
                        p = sum(want[m] - (offset[m] - offset[a0]) for m in range(a0, b1 + 1))
                        p /= b1 - a0 + 1
                        runs[-2:] = [(a0, b1, p)]
                for first, last, p in runs:
                    for m in range(first, last + 1):
                        cross_at[lay[m]] = p + offset[m] - offset[first]

        # Main axis: one layer after another, with room for the lines between.
        base = spacing * 2.0 if horizontal else spacing * 1.6
        layer_of = {v: li for li, lay in enumerate(layers) for v in lay}
        # A gap a labelled line crosses holds its label with air either side: across
        # the line in a sideways flow, and its height in a downward one.
        need = [base] * len(layers)
        for (f, t), w in label_w.items():
            lo, hi = sorted((layer_of[f], layer_of[t]))
            if hi == lo + 1 and w:
                need[lo] = max(need[lo], (w if horizontal else 18.0) + spacing)
        order = list(range(len(layers)))
        if direction in ("RL", "BT"):
            order.reverse()
        main_pos = [0.0] * len(layers)
        at = 0.0
        for k, li in enumerate(order):
            main_pos[li] = at
            nxt = order[k + 1] if k + 1 < len(order) else li
            at += max((main_size(v) for v in layers[li]), default=0.0) + need[min(li, nxt)]

        for li, lay in enumerate(layers):
            for v in lay:
                w, h = size[v]
                x, y = (main_pos[li], cross_at[v]) if horizontal else (cross_at[v], main_pos[li])
                result[ids[v]] = (x, y, w, h)

        # A frame kept as it is carries its contents with it.
        for fid in ids:
            fb = self.blocks[fid]
            if fb.kind != "frame" or fid in laid:
                continue
            fx, fy, _fw, _fh = result[fid]
            for d in self.descendants(fid):
                db = self.blocks[d]
                result[d] = (fx + db.x - fb.x, fy + db.y - fb.y, db.w, db.h)
        # Each frame's inner layout dropped into place.
        for fid, sub in laid.items():
            fx, fy, _fw, _fh = result[fid]
            b = self.blocks[fid]
            sb = _bounds(list(sub.values()))
            top = b.header if b.header else b.pad
            dx, dy = fx + b.pad - sb[0], fy + top - sb[1]
            for sid, r in sub.items():
                result[sid] = (r[0] + dx, r[1] + dy, r[2], r[3])
        return result


def _wrap(layers: list[list[int]], cross_size, spacing: float, extent: float) -> None:  # type: ignore[no-untyped-def]
    """Split a layer that spreads further than *extent* into consecutive layers: a grid."""

    def width(lay: list[int]) -> float:
        return sum(cross_size(v) for v in lay) + spacing * max(0, len(lay) - 1)

    li = 0
    while li < len(layers):
        w = width(layers[li])
        if w <= extent or len(layers[li]) < 2:
            li += 1
            continue
        rows = max(2, math.ceil(w / extent))
        per = max(1, math.ceil(len(layers[li]) / rows))
        chunks = [layers[li][k : k + per] for k in range(0, len(layers[li]), per)]
        layers[li : li + 1] = chunks
        li += len(chunks)


def layout(
    blocks: dict[str, Block],
    ids: list[str],
    edges: list[tuple[str, str]],
    direction: str | None = None,
    spacing: float = 40.0,
    label_w: dict[tuple[str, str], float] | None = None,
    first: set[str] | None = None,
    notes: set[str] | None = None,
) -> dict[str, Rect]:
    """Where each of *ids* (and everything their frames hold) goes, and its size.

    *blocks* holds every shape named and nested; *label_w* the width of each line's
    label by its ends; *first* the blocks the flow starts from; *notes* shapes that join
    no flow and go in the band under it, whatever their kind. The drawing stays
    anchored at its old top-left corner, on the grid.
    """
    board = _Board(blocks, edges, label_w)
    board.first = set(first or ())
    board.equal_columns()
    child_of = {c for i in ids for c in board.descendants(i) if blocks[i].kind == "frame"}
    linked = {k for e in edges for k in e}

    held = notes or set()

    def loose(i: str) -> bool:
        b = blocks[i]
        return i in held or b.kind == "text" or (b.kind == "page" and i not in linked)

    top = [i for i in ids if i not in child_of and not loose(i)]
    titles = [i for i in ids if i not in child_of and loose(i) and blocks[i].kind == "text"]
    band = [i for i in ids if i not in child_of and loose(i) and blocks[i].kind != "text"]

    # Try each flow at a few wrap widths and keep the layout nearest a screen's shape,
    # so a set of sections becomes a grid of rows rather than a tower or a strip.
    flows = [direction] if direction is not None else ["LR", "TB"]
    tries = [board.graph(top, d, spacing, BOARD_EXTENT * k) for d in flows for k in (0.6, 1.0, 1.4)]
    placed = min(tries, key=_score)

    beside = [
        i for i in band if blocks[i].kind == "page" and _reads_beside(blocks[i], placed, spacing)
    ]
    band = [i for i in band if i not in beside]
    _place_beside([blocks[i] for i in beside], placed, spacing)
    _place_band([blocks[i] for i in band], placed, spacing)
    _place_titles([blocks[i] for i in titles], placed, spacing)

    before = _bounds([(blocks[i].x, blocks[i].y, blocks[i].w, blocks[i].h) for i in ids])
    after = _bounds(list(placed.values()))
    dx, dy = before[0] - after[0], before[1] - after[1]
    return {
        i: (round((r[0] + dx) / GRID) * GRID, round((r[1] + dy) / GRID) * GRID, r[2], r[3])
        for i, r in placed.items()
    }


def _reads_beside(page: Block, placed: dict[str, Rect], spacing: float) -> bool:
    """Whether this page leaves the board nearer TARGET_ASPECT beside the drawing than under."""
    b = _bounds(list(placed.values()))
    if b[2] <= 0 or b[3] <= 0:
        return False

    def off(w: float, h: float) -> float:
        return abs(math.log((w / h) / TARGET_ASPECT))

    return off(b[2] + spacing + page.w, max(b[3], page.h)) < off(
        max(b[2], page.w), b[3] + spacing * 1.5 + page.h
    )


def _place_beside(pages: list[Block], placed: dict[str, Rect], spacing: float) -> None:
    if not pages:
        return
    b = _bounds(list(placed.values()))
    x = b[0] + b[2] + spacing
    for p in pages:
        placed[p.id] = (x, b[1], p.w, p.h)
        x += p.w + spacing * 0.5


def _place_band(band: list[Block], placed: dict[str, Rect], spacing: float) -> None:
    """Pages and notes in rows under the drawing, wrapped to its width."""
    if not band:
        return
    b = _bounds(list(placed.values()))
    width = b[2] if b[2] > 0 else 960.0
    gap = spacing * 0.5
    x, y, row_h = b[0], b[1] + b[3] + spacing * 1.5, 0.0
    for s in band:
        if x > b[0] and x + s.w > b[0] + width:
            x, y, row_h = b[0], y + row_h + gap, 0.0
        placed[s.id] = (x, y, s.w, s.h)
        x += s.w + gap
        row_h = max(row_h, s.h)


def _place_titles(titles: list[Block], placed: dict[str, Rect], spacing: float) -> None:
    """Text stacked above the drawing, flush with its left edge, biggest first."""
    if not titles:
        return
    b = _bounds(list(placed.values()))
    y = b[1] - spacing * 0.75
    for t in sorted(titles, key=lambda t: -t.font)[::-1]:
        y -= t.h
        placed[t.id] = (b[0], y, t.w, t.h)
        y -= spacing * 0.25
