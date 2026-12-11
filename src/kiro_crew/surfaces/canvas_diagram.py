"""Diagram mode: typed nodes, frames and an explicit grid for diagrams and docs.

A board whose document carries ``"mode": "diagram"`` is drawn by these rules instead
of the whiteboard's containers. The agent names what each box IS (a ``type`` such as
``service`` or ``database``) and decides which row and column it sits in; this module
gives a node its shape, tint and size from its type and label, wraps a frame round its
children, and works out the exact geometry of an ``arrange`` grid. The agent never
picks a size or a coordinate, so a diagram cannot come out with tiny text or boxes
piled on each other.

The steps it backs, run by :mod:`kiro_crew.surfaces.canvas_ops`:

* ``add`` with ``type``: a node, with no position needed;
* ``frame`` ``{id, label, rows | children, color?, gap?}``: a section round its
  children, laid out in the grid ``rows`` (or one row of ``children``);
* ``arrange`` ``{rows, gap?, row_gap?, above?, beside?, below?, place?}``: the board's
  grid of node and frame ids, a frame moving with everything in it.
"""

from __future__ import annotations

import math
import re
from typing import Any

from kiro_crew.surfaces import canvas_metrics as M

MODES = ("whiteboard", "thinking", "diagram")
#: The modes drawn by these rules: typed nodes, frames, pages and lines. "thinking"
#: is an explanation read section by section; "diagram" is one living diagram that is
#: kept up to date. They differ in their brief, not in how a piece is drawn.
DIAGRAM_MODES = frozenset({"thinking", "diagram"})

#: A node's kind and tint by its type. The tint says what the box is, so the label
#: names the thing and nothing else.
NODE_TYPES: dict[str, tuple[str, str]] = {
    "service": ("rect", "sky"),
    "api": ("rect", "sky"),
    "worker": ("rect", "ice"),
    "function": ("rect", "ice"),
    "database": ("rect", "mint"),
    "storage": ("rect", "mint"),
    "queue": ("rect", "lavender"),
    "stream": ("rect", "lavender"),
    "cache": ("rect", "peach"),
    "client": ("rect", "cream"),
    "user": ("rect", "cream"),
    "external": ("rect", "smoke"),
    "step": ("rect", "smoke"),
    "decision": ("rect", "peach"),
    "start": ("rect", "mint"),
    "end": ("rect", "rose"),
    "note": ("rect", "yellow"),
}
#: Every node is the same rounded box, so a figure reads as one set; the tint alone
#: says what a node is.

#: A diagram is dense, like a page of figures: everything sits on an 8-unit grid,
#: with small text and tight gaps, so a whole picture fits on a screen or two.
STEP = 8
NODE_TEXT = 13
NODE_MIN_W, NODE_MAX_W, NODE_PAD = 112, 224, 14

#: The gap between cells in a frame, and between the board's sections.
GAP = 24
BOARD_GAP = 40
#: Between nodes in a figure: wide enough that a line between two shows its shaft,
#: not just its arrowhead, and that lines fanning into one node stay apart.
NODE_GAP = 40
NODE_ROW_GAP = 40
#: A frame's padding round its children.
FRAME_PAD = 24
#: The band at a diagram frame's top that its title (and subtitle) is drawn in, inside
#: the frame (``FRAME_HEAD`` in canvasModel.ts).
FRAME_BAND = 40
FRAME_BAND_SUBTITLE = 56
#: Extra room above a row that holds a section whose title tab is drawn above it.
TITLE_TAB = 48
STACK_GAP = 16

#: A page's type, as PageBody.tsx draws it: text sizes and the padding round them.
PAGE = {"h1": 20, "h2": 15, "h3": 13, "body": 12, "pad": 14}
PAGE_W = 320
PAGE_MAX_H = 1440

#: Text roles at the diagram's scale: (text size, bold, widest).
ROLE_PX: dict[str, tuple[int, bool, int]] = {
    "title": (34, True, 1200),
    "subtitle": (13, False, 960),
    "heading": (16, True, 640),
    "note": (12, False, 480),
    "eyebrow": (10, True, 240),
    "number": (24, True, 320),
    "caption": (11, False, 240),
}


def _snap(v: float) -> int:
    return int(round(v / STEP) * STEP)


def _up(v: float) -> int:
    return max(STEP, int(math.ceil(v / STEP) * STEP))


def role_box(role: str, text: str) -> tuple[int, int, int]:
    """A text role's ``(w, h, text size)`` at the diagram's scale."""
    px, bold, widest = ROLE_PX[role]
    longest = max(M.text_width(p, px, bold) for p in (text or " ").split("\n"))
    w = min(widest, max(64, longest + 8))
    lines = M.wrap_count(text, px, w - 8, bold)
    return _up(w), _up(lines * px * 1.3 + 8), px


Box = tuple[float, float, float, float]


class DiagramError(ValueError):
    """A diagram step that cannot apply, and why."""


def mode_of(doc: dict[str, Any]) -> str:
    mode = doc.get("mode")
    return mode if mode in DIAGRAM_MODES else "whiteboard"


def drawn_as_diagram(doc: dict[str, Any]) -> bool:
    """Whether *doc* is drawn by these rules (thinking or diagram mode)."""
    return doc.get("mode") in DIAGRAM_MODES


def is_diagram_board(doc: dict[str, Any]) -> bool:
    """Whether *doc* is in diagram mode itself: its own node sizes, layout steps and
    cleanup after each write. A thinking board shares the pieces, not these."""
    return doc.get("mode") == "diagram"


#: A diagram-mode node's width bounds and the step its width grows in, so centred
#: nodes keep their middles on the grid and the lines between them run straight.
BOARD_NODE_MIN_W, BOARD_NODE_MAX_W, BOARD_NODE_W_STEP = 160, 256, 16
#: A diagram-mode node's room round its label, and its least height.
BOARD_NODE_PAD, BOARD_NODE_MIN_H = 20, 64


def board_node_size(label: str) -> tuple[int, int]:
    """A diagram-mode node's size for its label at :data:`NODE_TEXT`: wide enough for
    its longest line plus 40, in steps of 16, wrapping past the widest; at least 64 tall."""
    one_line = (
        max(M.text_width(p, NODE_TEXT) for p in (label or " ").split("\n")) + 2 * BOARD_NODE_PAD
    )
    step = BOARD_NODE_W_STEP
    w = min(BOARD_NODE_MAX_W, max(BOARD_NODE_MIN_W, math.ceil(one_line / step) * step))
    lines = M.wrap_count(label, NODE_TEXT, w - 2 * BOARD_NODE_PAD)
    h = lines * NODE_TEXT * 1.35 + 28
    return int(w), max(BOARD_NODE_MIN_H, _up(h))


def node_size(kind: str, label: str) -> tuple[int, int]:
    """A node's size for its label at :data:`NODE_TEXT`, every edge on the grid."""
    if kind == "sticky":
        return 192, max(112, _up(math.ceil(len(label) / 26) * 18 + 40))
    one_line = max(M.text_width(p, NODE_TEXT) for p in (label or " ").split("\n")) + 2 * NODE_PAD
    w = min(NODE_MAX_W, max(NODE_MIN_W, one_line))
    if kind in ("ellipse", "diamond"):
        # The text sits in the middle of the shape, which is narrower than its box.
        w = min(NODE_MAX_W + 32, w * 1.3)
    lines = M.wrap_count(label, NODE_TEXT, w - 2 * NODE_PAD)
    # The editor pads a shape's text 14 on every side.
    h = lines * NODE_TEXT * 1.35 + 28
    if kind == "diamond":
        h = max(h * 1.6, 88)
    return _up(w), max(48, _up(h))


def page_size(text: str, w: float = PAGE_W) -> tuple[int, int]:
    """A page's size for its markdown at width *w*: tall enough for every line it wraps to."""
    inner = max(80.0, w - 2 * PAGE["pad"])
    h = 2.0 * PAGE["pad"]
    # Adjacent blocks' margins collapse to the larger, as the editor's do.
    prev_bottom = 0.0
    first = True
    table: list[list[str]] = []

    def block(height: float, top: float, bottom: float) -> None:
        nonlocal h, prev_bottom, first
        h += height + (0.0 if first else max(prev_bottom, top))
        prev_bottom, first = bottom, False

    def flush_table() -> None:
        if not table:
            return
        size = PAGE["body"] - 1
        ncols = max(len(r) for r in table)
        cells_of = [[_plain(c) for c in r] + [""] * (ncols - len(r)) for r in table]
        # A browser gives each column width in proportion to the longest line in it,
        # and never less than its longest word.
        want = [
            max(M.text_width(cells[c], size, i == 0) + 10 for i, cells in enumerate(cells_of))
            for c in range(ncols)
        ]
        least = [
            max(
                max((M.text_width(wd, size, i == 0) for wd in cells[c].split()), default=0.0) + 10
                for i, cells in enumerate(cells_of)
            )
            for c in range(ncols)
        ]
        spare = inner - sum(least)
        extra = [max(0.0, w - m) for w, m in zip(want, least)]
        share = spare / sum(extra) if sum(extra) > 0 and spare > 0 else 0.0
        widths = [m + e * min(1.0, share) for m, e in zip(least, extra)]
        rows = 0.0
        for i, cells in enumerate(cells_of):
            lines = max(M.wrap_count(cells[c], size, widths[c] - 10, i == 0) for c in range(ncols))
            rows += lines * size * 1.4 + 7
        block(rows, 4, 4)
        table.clear()

    for raw in text.split("\n"):
        t = raw.strip()
        if t.startswith("|"):
            cells = [c.strip() for c in t.strip("|").split("|")]
            if not all(c and set(c) <= set("-:") for c in cells):
                table.append(cells)
            continue
        flush_table()
        if not t:
            block(4, 0, 0)
            continue
        body, indent = PAGE["body"], 0.0
        size, bold, lh, top, bottom = body, False, 1.4, 2.0, 2.0
        for mark, key, line_h, mt, mb in (
            ("### ", "h3", 1.4, 6, 2),
            ("## ", "h2", 1.3, 8, 3),
            ("# ", "h1", 1.25, 10, 4),
        ):
            if t.startswith(mark):
                size, bold, lh, top, bottom = PAGE[key], True, line_h, mt, mb
                t = t[len(mark) :]
                break
        else:
            if re.match(r"^[-*] \[[ xX]\] ", t):
                indent, t = 17.0, t[6:]
            elif t[:2] in ("- ", "* "):
                indent, t = 18.0, t[2:]
            elif re.match(r"^\d+[.)] ", t):
                indent, t = 18.0, t.split(" ", 1)[1]
        lines = M.wrap_count(_plain(t), size, inner - indent, bold)
        block(lines * size * lh, top, bottom)
    flush_table()
    return _up(w), min(PAGE_MAX_H, _up(h + 4))


def _plain(text: str) -> str:
    """*text* as it is drawn: bold marks, code ticks and link addresses dropped."""
    text = re.sub(r"\[([^\]]+)\]\(https?://[^\s)]+\)", r"\1", text).replace("**", "")
    # Code spans are wider than the text round them; mark them so they are measured so.
    return re.sub(r"`([^`]+)`", lambda m: M.mono(m.group(1)), text)


def page_card(text: str, w: Any = None) -> dict[str, Any]:
    """The ``add`` fields a page takes: a white card sized to its markdown."""
    width = float(w) if isinstance(w, (int, float)) and not isinstance(w, bool) else PAGE_W
    pw, ph = page_size(text, max(192.0, min(800.0, width)))
    return {"kind": "rect", "color": "white", "w": pw, "h": ph, "_page": True}


def node(type_: str, label: str, *, board_sizes: bool = False) -> dict[str, Any]:
    """The ``add`` fields a node of *type_* takes: kind, colour, size and text size.

    *board_sizes* gives it a diagram-mode board's node size (:func:`board_node_size`).
    """
    if type_ not in NODE_TYPES:
        raise DiagramError(f"type must be one of {', '.join(NODE_TYPES)}, page")
    kind, color = NODE_TYPES[type_]
    w, h = board_node_size(label) if board_sizes and kind == "rect" else node_size(kind, label)
    return {"kind": kind, "color": color, "w": w, "h": h, "_px": NODE_TEXT}


def _union(boxes: list[Box]) -> Box:
    x = min(b[0] for b in boxes)
    y = min(b[1] for b in boxes)
    return x, y, max(b[0] + b[2] for b in boxes) - x, max(b[1] + b[3] for b in boxes) - y


def grid(
    rows: list[list[Box | None]],
    gap: float,
    row_gap: float,
    framed_rows: set[int],
    align: str = "center",
    top_rows: set[int] | None = None,
) -> tuple[list[list[tuple[float, float] | None]], float, float]:
    """Top-left offsets for each cell's box, each centred in its cell, and the grid's size.

    Columns are as wide as their widest box and rows as tall as their tallest; a row
    with a frame in it gets room above for the frame's title tab.
    """
    ncols = max((len(r) for r in rows), default=0)
    col_w = [0.0] * ncols
    row_h = [0.0] * len(rows)
    for r, row in enumerate(rows):
        for c, b in enumerate(row):
            if b is not None:
                col_w[c] = max(col_w[c], b[2])
                row_h[r] = max(row_h[r], b[3])
    xs, at = [], 0.0
    for w in col_w:
        xs.append(at)
        at += w + (gap if w else 0)
    width = max(at - gap, 0)
    ys, at = [], 0.0
    for r, h in enumerate(row_h):
        if r in framed_rows and r > 0:
            at += TITLE_TAB
        ys.append(at)
        at += h + row_gap
    height = max(at - row_gap, 0)
    offs: list[list[tuple[float, float] | None]] = []
    for r, row in enumerate(rows):
        line: list[tuple[float, float] | None] = []
        for c, b in enumerate(row):
            if b is None:
                line.append(None)
            else:
                line.append(
                    (
                        _snap(xs[c] + (0 if align == "left" else (col_w[c] - b[2]) / 2)),
                        _snap(
                            ys[r]
                            + (
                                0
                                if align == "left" or r in (top_rows or set())
                                else (row_h[r] - b[3]) / 2
                            )
                        ),
                    )
                )
        offs.append(line)
    return offs, width, height


def _ids(rows: Any, what: str) -> list[list[str | None]]:
    if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
        raise DiagramError(f"{what} is a list of rows, each a list of ids (null for an empty cell)")
    for r in rows:
        for cell in r:
            if cell is not None and not isinstance(cell, str):
                raise DiagramError(f"{what} holds shape ids and nulls only")
    return rows


def _list(v: Any, what: str) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(i, str) for i in v):
        raise DiagramError(f"{what} is a list of shape ids")
    return v


def columns(
    rows: list[list[Box | None]], gap: float, row_gap: float
) -> tuple[list[list[tuple[float, float] | None]], float, float]:
    """Top-left offsets for each cell, each column stacked on its own from the top.

    Columns are as wide as their widest box and line up on the left; a column's boxes
    follow one another at *row_gap*, so a short piece never floats beside a tall one.
    """
    ncols = max((len(r) for r in rows), default=0)
    col_w = [0.0] * ncols
    for row in rows:
        for c, b in enumerate(row):
            if b is not None:
                col_w[c] = max(col_w[c], b[2])
    xs, at = [], 0.0
    for cw in col_w:
        xs.append(at)
        at += cw + (gap if cw else 0)
    width = max(at - gap, 0)
    tops = [0.0] * ncols
    offs: list[list[tuple[float, float] | None]] = []
    for row in rows:
        line: list[tuple[float, float] | None] = []
        for c, b in enumerate(row):
            if b is None:
                line.append(None)
                continue
            line.append((_snap(xs[c]), _snap(tops[c])))
            tops[c] += b[3] + row_gap
        offs.append(line)
    height = max((t - row_gap for t in tops if t), default=0.0)
    return offs, width, height


def plan_frame(
    boxes: dict[str, Box],
    step: dict[str, Any],
    frames: set[str] | None = None,
    docs: set[str] | None = None,
) -> tuple[dict[str, tuple[float, float]], float, float]:
    """Where a frame's children go, from the frame's own top-left, and the frame's size.

    *boxes* holds the children's boxes by id, and *frames* names those that are frames:
    a row holding a frame lines its cells up at the top, as columns of a document do.
    *docs* names the children that are frames or pages; a frame holding only those
    stacks each column on its own.
    """
    frames = frames or set()
    if "rows" in step:
        rows = _ids(step["rows"], "rows")
    else:
        children = _list(step.get("children"), "children")
        if not children:
            raise DiagramError("a frame needs rows or children")
        rows = [list(children)]
    missing = [i for r in rows for i in r if i is not None and i not in boxes]
    if missing:
        raise DiagramError(f"there is no shape {missing[0]!r} to put in the frame")
    # A frame of nodes leaves room for the lines between them; a frame of frames
    # sits its figures close.
    of_frames = any(i in frames for r in rows for i in r if i)
    gap = _gap(step.get("gap"), GAP if of_frames else NODE_GAP)
    row_gap = _gap(step.get("row_gap"), GAP if of_frames else NODE_ROW_GAP)
    if step.get("table") is True:
        # A comparison: each row is one question across every column, so a row's
        # cells share their top and the next row starts under the tallest of them.
        offs, w, h = grid(
            [[boxes[i] if i else None for i in r] for r in rows],
            gap,
            row_gap,
            set(),
            "left",
        )
    elif docs is not None and all(i in docs for r in rows for i in r if i):
        # A section of figures and pages reads as columns of a document: each column
        # stacks its own pieces from the top, whatever the next column holds.
        offs, w, h = columns([[boxes[i] if i else None for i in r] for r in rows], gap, row_gap)
    else:
        offs, w, h = grid(
            [[boxes[i] if i else None for i in r] for r in rows],
            gap,
            row_gap,
            set(),
            _align(step),
            {r for r, row in enumerate(rows) if any(i in frames for i in row if i)},
        )
    # The frame's title and subtitle are drawn in a band inside its top.
    top = FRAME_BAND_SUBTITLE if step.get("subtitle") else FRAME_BAND
    label = str(step.get("label") or "")
    title_w = len(label) * 14 * 0.62 + 2 * FRAME_PAD
    out = {}
    for r, row in enumerate(rows):
        for c, i in enumerate(row):
            o = offs[r][c]
            if i is not None and o is not None:
                out[i] = (FRAME_PAD + o[0], top + o[1])
    return out, _up(max(w + 2 * FRAME_PAD, title_w)), _up(h + top + FRAME_PAD)


def _align(step: dict[str, Any]) -> str:
    align = step.get("align", "center")
    if align not in ("center", "left"):
        raise DiagramError("align is center or left")
    return str(align)


def _gap(v: Any, default: float) -> float:
    if v is None:
        return default
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 400:
        raise DiagramError("gap is a number from 0 to 400")
    return float(v)


def rows_of_panels(
    rows: list[list[Box | None]], gap: float, row_gap: float, framed_rows: set[int]
) -> tuple[list[list[tuple[float, float] | None]], float, float]:
    """Top-left offsets for rows of panels, each row packed on its own.

    A row of frames and pages reads as a row of cards: its panels start at the left
    edge and follow one another at *gap*, tops level, whatever the rows above and
    below hold. A shared grid would make every column as wide as the widest panel in
    it, and centre a narrow row's panels in columns sized for a wide one.
    """
    offs: list[list[tuple[float, float] | None]] = []
    width, y = 0.0, 0.0
    for r, row in enumerate(rows):
        if r in framed_rows and r > 0:
            y += TITLE_TAB
        line: list[tuple[float, float] | None] = []
        x, tallest = 0.0, 0.0
        for b in row:
            if b is None:
                line.append(None)
                continue
            line.append((_snap(x), _snap(y)))
            x += b[2] + gap
            tallest = max(tallest, b[3])
        offs.append(line)
        width = max(width, x - gap)
        if tallest:
            y += tallest + row_gap
    return offs, max(width, 0.0), max(y - row_gap, 0.0)


def plan_arrange(
    boxes: dict[str, Box],
    sections: set[str],
    step: dict[str, Any],
    frames: set[str] | None = None,
    panels: set[str] | None = None,
) -> tuple[dict[str, tuple[float, float]], float, float]:
    """Each arranged item's top-left, from the arrangement's own top-left, and its size.

    *boxes* holds every arranged item's box (a frame's is its section's); *sections*
    names the items that are frames. When every cell is one of *panels* (frames and
    pages), each row is packed on its own, as a row of cards; a grid holding nodes
    keeps one width per column, so the lines between its nodes run straight.
    """
    rows = _ids(step.get("rows"), "rows")
    above_raw = step.get("above") or []
    if not isinstance(above_raw, list):
        raise DiagramError("above is a list of shape ids, or of rows of shape ids")
    # A row in above sets its shapes side by side, top-aligned: the stats beside the summary.
    above_rows = [
        _list(a, "a row in above") if isinstance(a, list) else _list([a], "above")
        for a in above_raw
    ]
    above = [i for r in above_rows for i in r]
    beside = _list(step.get("beside"), "beside")
    below = _list(step.get("below"), "below")
    every = [i for r in rows for i in r if i is not None] + above + beside + below
    seen: set[str] = set()
    for i in every:
        if i in seen:
            raise DiagramError(f"{i!r} is placed twice")
        seen.add(i)
        if i not in boxes:
            raise DiagramError(f"there is no shape {i!r} on the canvas")
    gap = _gap(step.get("gap"), BOARD_GAP)
    row_gap = _gap(step.get("row_gap"), gap)
    framed = {r for r, row in enumerate(rows) if any(i in sections for i in row if i)}
    tops = {r for r, row in enumerate(rows) if any(i in (frames or set()) for i in row if i)}
    cells = [i for r in rows for i in r if i is not None]
    if panels is not None and cells and all(i in panels for i in cells):
        offs, gw, gh = rows_of_panels(
            [[boxes[i] if i else None for i in r] for r in rows], gap, row_gap, framed
        )
    else:
        offs, gw, gh = grid(
            [[boxes[i] if i else None for i in r] for r in rows],
            gap,
            row_gap,
            framed,
            _align(step),
            tops,
        )
    out: dict[str, tuple[float, float]] = {}
    y = 0.0
    for line in above_rows:
        x = 0.0
        for i in line:
            out[i] = (_snap(x), _snap(y))
            x += boxes[i][2] + gap
        y += max(boxes[i][3] for i in line) + STACK_GAP / 2
    top = float(_snap(y + (GAP - STACK_GAP / 2) if above else 0))
    if framed and 0 in framed:
        top += TITLE_TAB if above else 0
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            o = offs[r][c]
            if cell is not None and o is not None:
                out[cell] = (o[0], top + o[1])
    width = max([gw] + [out[i][0] + boxes[i][2] for i in above])
    side_x = _snap(gw + gap * 1.5)
    sy: float = top
    for i in beside:
        out[i] = (side_x, _snap(sy))
        sy += boxes[i][3] + STACK_GAP
    bx, by, line_h = 0.0, float(_snap(top + gh + gap)), 0.0
    wrap = max(width, 480)
    for i in below:
        w, h = boxes[i][2], boxes[i][3]
        if bx > 0 and bx + w > wrap:
            bx, by, line_h = 0.0, float(_snap(by + line_h + STACK_GAP)), 0.0
        out[i] = (_snap(bx), by)
        bx += w + STACK_GAP
        line_h = max(line_h, h)
    total_w = max(
        [width] + [side_x + boxes[i][2] for i in beside] + [out[i][0] + boxes[i][2] for i in below]
    )
    total_h = max(
        [top + gh]
        + [out[i][1] + boxes[i][3] for i in beside]
        + [out[i][1] + boxes[i][3] for i in below]
        + [out[i][1] + boxes[i][3] for i in above]
    )
    return out, total_w, total_h
