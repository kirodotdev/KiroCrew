"""A Diagram-mode figure written as Mermaid, drawn as the board's own pieces.

:func:`draw` reads a Mermaid source and returns a :class:`Drawing`: the steps that
draw the figure's contents (typed nodes, plain boxes, text, frames, lines between
shapes and free lines between points), each placed from the contents' own top-left
corner, and the size they take. canvas_ops puts a figure frame round them and
places the whole figure on the board. Nothing of Mermaid stays on the board.

Each kind of diagram has its own layout: a flowchart flows along its lines
(:mod:`kiro_crew.surfaces.canvas_layered`), a sequence diagram sets participants in
columns and messages in rows (:mod:`kiro_crew.surfaces.canvas_figure_sequence`), a
gantt sets tasks on a time axis (:mod:`kiro_crew.surfaces.canvas_figure_gantt`), and
an event model sets steps in lanes and columns
(:mod:`kiro_crew.surfaces.canvas_figure_events`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from kiro_crew.surfaces import canvas_diagram, canvas_layered, canvas_mermaid
from kiro_crew.surfaces import canvas_metrics as M

#: The kinds of diagram drawn, by the word their source starts with.
KINDS = ("flowchart", "graph", "sequenceDiagram", "gantt", "eventmodeling")

Box = tuple[float, float, float, float]


class FigureError(ValueError):
    """A figure source that cannot be drawn, and why."""


@dataclass
class Drawing:
    w: float
    h: float
    steps: list[dict[str, Any]] = field(default_factory=list)


def text_box(text: str, px: float, bold: bool = False) -> tuple[float, float]:
    """The size a plain text of *text* takes at *px*, one line per newline."""
    parts = text.split("\n") or [""]
    w = max(M.text_width(p, px, bold) for p in parts) + 8
    return float(int(w + 7) // 8 * 8), float(int(len(parts) * px * 1.35 + 8 + 7) // 8 * 8)


def text_step(sid: str, text: str, x: float, y: float, px: float = 11, **extra: Any) -> dict:
    """A step for a plain text at (x, y), sized to its words."""
    w, h = text_box(text, px, bool(extra.get("bold")))
    return {
        "op": "add",
        "id": sid,
        "kind": "text",
        "text": text,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "_px": px,
        **extra,
    }


def draw(source: Any, fid: str, square: bool = False) -> Drawing:
    """The contents of figure *fid* drawn from Mermaid *source*.

    *square*: a chain read left to right of four steps or more folds into a block near
    a figure's usual shape (:mod:`kiro_crew.surfaces.canvas_figure_shape`), as a
    thinking board draws it, instead of rows of :data:`STEPS_PER_ROW`.
    """
    if not isinstance(source, str) or not source.strip():
        raise FigureError("source is the text of a Mermaid diagram")
    first = next(
        (ln.split("%%", 1)[0].strip() for ln in source.split("\n") if ln.split("%%", 1)[0].strip()),
        "",
    )
    word = first.split()[0] if first else ""

    def sid(m: str) -> str:
        return f"{fid}-{m}"[:40]

    def flowchart(src: str, ids: Callable[[str], str]) -> Drawing:
        return _flowchart(src, ids, square)

    drawers: dict[str, Callable[[str, Callable[[str], str]], Drawing]] = {
        "flowchart": flowchart,
        "graph": flowchart,
    }
    from kiro_crew.surfaces import canvas_figure_events as E
    from kiro_crew.surfaces import canvas_figure_gantt as G
    from kiro_crew.surfaces import canvas_figure_sequence as S

    drawers.update({"sequenceDiagram": S.draw, "gantt": G.draw, "eventmodeling": E.draw})
    if word not in drawers:
        raise FigureError(
            "the board draws flowchart, sequenceDiagram, gantt and eventmodeling diagrams; "
            "draw anything else with the board's own shapes"
        )
    try:
        return drawers[word](source, sid)
    except (canvas_mermaid.MermaidError, ValueError) as exc:
        raise FigureError(str(exc)) from exc


def crosses(a: Box, b: Box, box: Box) -> bool:
    """Whether the straight path between *a*'s and *b*'s centres runs through *box*."""
    ax, ay = a[0] + a[2] / 2, a[1] + a[3] / 2
    bx, by = b[0] + b[2] / 2, b[1] + b[3] / 2
    x0, y0, x1, y1 = box[0] + 4, box[1] + 4, box[0] + box[2] - 4, box[1] + box[3] - 4
    for k in range(1, 32):
        t = k / 32
        px, py = ax + (bx - ax) * t, ay + (by - ay) * t
        if x0 <= px <= x1 and y0 <= py <= y1:
            return True
    return False


#: A sideways flow longer than this many steps folds into rows of this many.
STEPS_PER_ROW = 4
#: Room between folded rows, for the line that drops from one row to the next.
FOLD_GAP = 64.0


def _per_row(placed: dict[str, Box]) -> int:
    """How many steps of a left-to-right flow a thinking board puts in each row."""
    from kiro_crew.surfaces import canvas_figure_shape

    n = len({round(b[0]) for b in placed.values()})
    w = max(b[2] for b in placed.values())
    h = max(b[3] for b in placed.values())
    return canvas_figure_shape.per_row(n, w, h, float(canvas_diagram.NODE_GAP), FOLD_GAP)


def fold(placed: dict[str, Box], per_row: int = STEPS_PER_ROW) -> dict[str, int]:
    """Fold a long left-to-right flow into rows of *per_row* steps, read left to right.

    The steps are the flow's columns. Each later row starts again at the left, under
    the one before, so a chain of eight reads as two rows of four instead of one strip.
    Changes *placed* in place and returns each block's row (empty when it fits in one).
    """
    lefts = sorted({round(b[0]) for b in placed.values()})
    if len(lefts) <= per_row:
        return {}
    col = {i: lefts.index(round(b[0])) for i, b in placed.items()}
    slot_w = [0.0] * per_row
    for i, b in placed.items():
        slot_w[col[i] % per_row] = max(slot_w[col[i] % per_row], b[2])
    gap = max(
        min(placed[i][0] for i in placed if col[i] == k + 1)
        - max(placed[i][0] + placed[i][2] for i in placed if col[i] == k)
        for k in range(len(lefts) - 1)
    )
    slot_x, x = [], 0.0
    for w in slot_w:
        slot_x.append(x)
        x += w + gap
    rows = (len(lefts) + per_row - 1) // per_row
    row_of = {i: col[i] // per_row for i in placed}
    top, at = [], 0.0
    for r in range(rows):
        members = [placed[i] for i in placed if row_of[i] == r]
        y0 = min(b[1] for b in members)
        top.append((at, y0))
        at += max(b[1] + b[3] for b in members) - y0 + FOLD_GAP
    for i, (bx, by, bw, bh) in list(placed.items()):
        j = col[i] % per_row
        start, y0 = top[row_of[i]]
        placed[i] = (slot_x[j] + (slot_w[j] - bw) / 2, start + by - y0, bw, bh)
    return row_of


def _flowchart(source: str, sid: Callable[[str], str], square: bool = False) -> Drawing:
    """A flowchart: its nodes laid out along their lines, subgraphs as frames."""
    flow = canvas_mermaid.parse(source, frozenset(canvas_diagram.NODE_TYPES))
    pad = float(canvas_diagram.FRAME_PAD)
    blocks: dict[str, canvas_layered.Block] = {}
    for n in flow.nodes.values():
        typed = canvas_diagram.node(n.type, n.text)
        blocks[sid(n.id)] = canvas_layered.Block(
            sid(n.id), 0.0, 0.0, float(typed["w"]), float(typed["h"]), "node"
        )
    for g in flow.groups.values():
        members = [sid(n.id) for n in flow.nodes.values() if n.group == g.id]
        members += [sid(c.id) for c in flow.groups.values() if c.parent == g.id]
        blocks[sid(g.id)] = canvas_layered.Block(
            sid(g.id),
            0.0,
            0.0,
            160.0,
            64.0,
            "frame",
            members,
            len(g.label),
            float(canvas_diagram.FRAME_BAND),
            pad,
        )
    tops = [sid(n.id) for n in flow.nodes.values() if n.group is None]
    tops += [sid(g.id) for g in flow.groups.values() if g.parent is None]
    lines = [(sid(ln.source), sid(ln.target)) for ln in flow.lines]
    # A label's width as ConnectorLabel.tsx draws it: 11px text and 6 either side.
    label_w = {
        (sid(ln.source), sid(ln.target)): len(ln.text[:120]) * 11 * 0.6 + 12
        for ln in flow.lines
        if ln.text
    }
    starts = {sid(n.id) for n in flow.nodes.values() if n.type == "start"}
    placed = canvas_layered.layout(
        blocks, tops, lines, flow.direction, float(canvas_diagram.NODE_GAP), label_w, starts
    )
    # A long chain read left to right folds into rows of a few steps, as a hand-drawn
    # figure would; a flow with subgraphs keeps its frames' own layout.
    row_of = (
        fold(placed, _per_row(placed) if square else STEPS_PER_ROW)
        if flow.direction == "LR" and not flow.groups
        else {}
    )
    bx = min(r[0] for r in placed.values())
    by = min(r[1] for r in placed.values())
    bw = max(r[0] + r[2] for r in placed.values()) - bx
    bh = max(r[1] + r[3] for r in placed.values()) - by
    # Lines that would run through a node they skip past go round the flow instead:
    # over the top of a sideways flow, down the right of a downward one, with room
    # left for them there.
    sideways = flow.direction in ("LR", "RL")
    rel = {i: r for i, r in placed.items() if blocks[i].kind == "node"}
    # A line between two folded rows leaves the bottom of one row for the top of the
    # next (or the top for the bottom, going back up); it never takes a detour.
    between = {
        k: (row_of[sid(ln.source)], row_of[sid(ln.target)])
        for k, ln in enumerate(flow.lines)
        if sid(ln.source) in row_of
        and sid(ln.target) in row_of
        and row_of[sid(ln.source)] != row_of[sid(ln.target)]
    }
    detour = {
        k
        for k, ln in enumerate(flow.lines)
        if k not in between
        and sid(ln.source) in rel
        and sid(ln.target) in rel
        and any(
            crosses(rel[sid(ln.source)], rel[sid(ln.target)], box)
            for i, box in rel.items()
            if i not in (sid(ln.source), sid(ln.target))
        )
    }
    room_top = 40.0 if detour and sideways else 0.0
    room_right = 40.0 if detour and not sideways else 0.0
    ox, oy = -bx, room_top - by
    steps: list[dict[str, Any]] = []

    def depth(g: canvas_mermaid.Group) -> int:
        d = 0
        while g.parent is not None:
            g, d = flow.groups[g.parent], d + 1
        return d

    # Outer subgraphs first, so each is drawn under the ones it holds.
    for g in sorted(flow.groups.values(), key=depth):
        gx, gy, gw, gh = placed[sid(g.id)]
        steps.append(
            {
                "op": "add",
                "kind": "section",
                "id": sid(g.id),
                "x": gx + ox,
                "y": gy + oy,
                "w": gw,
                "h": gh,
                "text": g.label,
                "color": "smoke",
                "_heading": {"titleInside": True, "smallTitle": True},
            }
        )
    for n in flow.nodes.values():
        nx, ny, nw, nh = placed[sid(n.id)]
        steps.append(
            {
                "op": "add",
                "id": sid(n.id),
                "type": n.type,
                "text": n.text,
                "x": nx + ox,
                "y": ny + oy,
                "w": nw,
                "h": nh,
            }
        )
    around = (
        {"from_side": "top", "to_side": "top"}
        if sideways
        else {"from_side": "right", "to_side": "right"}
    )
    for k, ln in enumerate(flow.lines):
        steps.append(
            {
                "op": "connect",
                "from": sid(ln.source),
                "to": sid(ln.target),
                **(around if k in detour else {}),
                **(
                    (
                        {"from_side": "bottom", "to_side": "top"}
                        if between[k][0] < between[k][1]
                        else {"from_side": "top", "to_side": "bottom"}
                    )
                    if k in between
                    else {}
                ),
                **({"dash": True} if ln.dashed else {}),
                **({"label": ln.text[:120]} if ln.text else {}),
            }
        )
    return Drawing(bw + room_right, bh + room_top, steps)


def fit(steps: list[dict[str, Any]], margin: float = 0.0) -> Drawing:
    """A drawing of *steps*, moved so its top-left is at (0, 0), and the size they take."""
    xs: list[float] = []
    ys: list[float] = []
    for s in steps:
        if "x" in s:
            xs += [s["x"], s["x"] + s.get("w", 0)]
            ys += [s["y"], s["y"] + s.get("h", 0)]
        for key in ("from_point", "to_point"):
            if key in s:
                xs.append(s[key]["x"])
                ys.append(s[key]["y"])
    if not xs:
        return Drawing(0.0, 0.0, steps)
    dx, dy = margin - min(xs), margin - min(ys)
    return Drawing(
        max(xs) - min(xs) + 2 * margin,
        max(ys) - min(ys) + 2 * margin,
        [offset(s, dx, dy) for s in steps],
    )


def vline(x: float, y0: float, y1: float, over: list[dict[str, Any]], **look: Any) -> list[dict]:
    """A vertical free line from *y0* to *y1* at *x*, broken where a shape in *over*
    covers it: lines are drawn over shapes, so a line meant to run behind a bar or a
    note stops at its edges instead."""
    cuts = sorted(
        (s["y"] - 2, s["y"] + s["h"] + 2)
        for s in over
        if "x" in s and s["x"] - 1 <= x <= s["x"] + s.get("w", 0) + 1
    )
    out = []
    at = y0
    for top, bottom in cuts:
        if top > at + 4:
            out.append((at, min(top, y1)))
        at = max(at, bottom)
        if at >= y1:
            break
    if at < y1 - 4:
        out.append((at, y1))
    return [
        {
            "op": "connect",
            "from_point": {"x": x, "y": a},
            "to_point": {"x": x, "y": b},
            "arrows": "none",
            **look,
        }
        for a, b in out
        if b - a > 4
    ]


def offset(step: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
    """*step* moved by (dx, dy): its position, or both ends of a free line."""
    out = dict(step)
    if "x" in out:
        out["x"] = out["x"] + dx
        out["y"] = out["y"] + dy
    for key in ("from_point", "to_point"):
        if key in out:
            out[key] = {"x": out[key]["x"] + dx, "y": out[key]["y"] + dy}
    return out
