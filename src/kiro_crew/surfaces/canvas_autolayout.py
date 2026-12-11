"""Laying out a whole board along its lines, and finding a spot for a shape with none.

``auto_layout`` takes the connector graph of the board (or of some shapes and what they
hold) and arranges it with the layered layout of :mod:`kiro_crew.surfaces.canvas_layered`:
sections are compound blocks whose members flow in the cross direction, shapes in one
section share the widest width, titles stand above the drawing, and notes (stickies, free
text, pages nothing joins) go in a band under it, or a tall page beside it. The drawing
keeps its old top-left corner and everything lands on the 8-unit grid.

Locked shapes, anything in a locked section, pen strokes and the insides of a Mermaid
figure are never moved: a figure is one block that carries its contents along.

``free_spot`` and ``annotation_spot`` say where a new shape that names no position goes.
"""

from __future__ import annotations

import math
from typing import Any

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_layered as L
from kiro_crew.surfaces import canvas_summary as cs
from kiro_crew.surfaces import canvas_work

Box = tuple[float, float, float, float]

GRID = 8
#: Room a section leaves between its edge and what it holds.
PAD = 40.0
#: Gap before a shape placed to the right of the board, and under its main drawing.
SPOT_GAP = 48.0
#: Clearance kept to what already sits in the row of notes under the drawing.
ROW_CLEAR = 24.0
#: The width:height a board reads at when a page may go beside the drawing.
PAGE_ASPECT = 1.6
#: A free text this big or bigger is a title.
TITLE_PX = 24.0
DIRECTIONS = {
    "LR": "left to right",
    "RL": "right to left",
    "TB": "top to bottom",
    "BT": "bottom to top",
}
#: A line label is drawn at 11px: about this wide per character, plus its plate.
LABEL_CHAR = 7.8
LABEL_PLATE = 16.0


def _snap(v: float) -> int:
    return int(round(v / GRID) * GRID)


def _up(v: float) -> int:
    return int(math.ceil(v / GRID) * GRID)


def _shapes(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """The shapes a layout may place: text and section nodes. Anything else (an embed,
    a pen stroke) is left where it is."""
    return [
        n
        for n in doc.get("nodes", [])
        if isinstance(n, dict)
        and isinstance(n.get("id"), str)
        and n.get("type") in ("text", "group")
        and n.get("shape") not in ("pen", "stroke")
    ]


def _is_section(n: dict[str, Any]) -> bool:
    return cs._kind(n) == "section"


def _is_figure(n: dict[str, Any]) -> bool:
    return _is_section(n) and isinstance(n.get("mermaid"), str)


def _is_page(n: dict[str, Any]) -> bool:
    return n.get("format") == "md" or n.get("nodeType") == "page"


def _is_title(n: dict[str, Any]) -> bool:
    size = n.get("fontSize")
    big = isinstance(size, (int, float)) and not isinstance(size, bool) and size >= TITLE_PX
    return cs._kind(n) == "text" and (n.get("role") == "title" or big)


def _bounds(boxes: list[Box]) -> Box:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return x0, y0, x1 - x0, y1 - y0


def _parents(nodes: list[dict[str, Any]], boxes: dict[str, Box]) -> dict[str, str]:
    """Each shape's section: the smallest one, bigger than the shape, that holds its centre."""
    sections = [n["id"] for n in nodes if _is_section(n)]
    out: dict[str, str] = {}
    for n in nodes:
        nid = n["id"]
        b = boxes[nid]
        held = [
            s
            for s in sections
            if s != nid and cs._centre_in(b, boxes[s]) and boxes[s][2] * boxes[s][3] > b[2] * b[3]
        ]
        if held:
            out[nid] = min(held, key=lambda s: boxes[s][2] * boxes[s][3])
    return out


def _ancestors(nid: str, parent: dict[str, str]) -> list[str]:
    out: list[str] = []
    seen = {nid}
    while nid in parent and parent[nid] not in seen:
        nid = parent[nid]
        seen.add(nid)
        out.append(nid)
    return out


def _small(frame: dict[str, Any]) -> bool:
    """Whether a frame keeps the small title: a part a figure drew inside itself."""
    return frame.get("smallTitle") is True


def _band_of(frame: dict[str, Any], nested: bool = False) -> float:
    """The band a Work frame's heading takes: smaller inside another frame."""
    sub = frame.get("subtitle")
    has = bool(isinstance(sub, str) and sub.strip())
    if _small(frame):
        return float(D.FRAME_BAND_SUBTITLE if has else D.FRAME_BAND)
    return float(canvas_work.frame_band(has, nested))


def _label(n: dict[str, Any]) -> str:
    raw = n.get("label")
    return raw if isinstance(raw, str) else ""


def _blocks(
    nodes: list[dict[str, Any]],
    scope: list[str],
    parent: dict[str, str],
    boxes: dict[str, Box],
) -> tuple[dict[str, L.Block], set[str]]:
    """A layout block for each shape in *scope*, and the ids of the notes among them."""
    by_id = {n["id"]: n for n in nodes}
    inside = set(scope)
    kids: dict[str, list[str]] = {}
    for nid in scope:
        if parent.get(nid) in inside:
            kids.setdefault(parent[nid], []).append(nid)
    blocks: dict[str, L.Block] = {}
    notes: set[str] = set()
    for nid in scope:
        n = by_id[nid]
        x, y, w, h = boxes[nid]
        if _is_figure(n):
            blocks[nid] = L.Block(nid, x, y, w, h, "other")
        elif _is_section(n):
            blocks[nid] = L.Block(
                nid,
                x,
                y,
                w,
                h,
                "frame",
                kids.get(nid, []),
                len(_label(n)),
                PAD + _band_of(n, parent.get(nid) is not None),
                PAD,
                title_w=(
                    0.0
                    if _small(n)
                    else canvas_work.frame_title_width(_label(n), parent.get(nid) is not None)
                ),
            )
        elif _is_page(n):
            blocks[nid] = L.Block(nid, x, y, w, h, "page")
        elif _is_title(n):
            size = n.get("fontSize")
            font = float(size) if isinstance(size, (int, float)) else 34.0
            blocks[nid] = L.Block(nid, x, y, w, h, "text", font=font)
        elif cs._kind(n) in ("sticky", "text"):
            blocks[nid] = L.Block(nid, x, y, w, h, "other")
            notes.add(nid)
        else:
            blocks[nid] = L.Block(nid, x, y, w, h, "node")
    return blocks, notes


def _say(placed: dict[str, L.Rect], lines: list[tuple[str, str]], direction: str | None) -> str:
    """The flow's direction in words: the one asked for, else the way its lines run."""
    if direction in DIRECTIONS:
        return DIRECTIONS[direction]
    across = down = 0.0
    for a, b in lines:
        if a in placed and b in placed:
            ra, rb = placed[a], placed[b]
            across += abs((ra[0] + ra[2] / 2) - (rb[0] + rb[2] / 2))
            down += abs((ra[1] + ra[3] / 2) - (rb[1] + rb[3] / 2))
    if not across and not down:
        return ""
    return DIRECTIONS["LR"] if across >= down else DIRECTIONS["TB"]


def auto_layout(
    doc: dict[str, Any],
    ids: list[str] | None = None,
    direction: str | None = None,
    spacing: int = 48,
    above: list[str] | None = None,
) -> list[str]:
    """Lay out the board's connector graph in place; what was done, as notes.

    With *ids*, only those shapes and what they hold are laid out. *direction* is
    ``LR``, ``RL``, ``TB`` or ``BT``; ``None`` takes whichever of left to right and top
    to bottom leaves the board nearer a screen's shape. *above* names texts stacked
    over the drawing in that order (a title, then its subtitle); a big text goes there
    without being named. Lines of the shapes moved lose their fixed sides, so they pick
    new ones.
    """
    if direction is not None and direction not in DIRECTIONS:
        raise D.DiagramError(f"direction is one of {', '.join(DIRECTIONS)}")
    nodes = _shapes(doc)
    by_id = {n["id"]: n for n in nodes}
    boxes = {nid: cs._box(n) for nid, n in by_id.items()}
    parent = _parents(nodes, boxes)

    locked = {
        nid
        for nid, n in by_id.items()
        if n.get("locked") or any(by_id[a].get("locked") for a in _ancestors(nid, parent))
    }
    # A figure is one block: whatever lies inside it belongs to it, never to the layout.
    owner: dict[str, str] = {}
    for nid in by_id:
        for a in _ancestors(nid, parent):
            if _is_figure(by_id[a]):
                owner[nid] = a
    held: set[str] = set(by_id) if ids is None else {i for i in ids if i in by_id}
    if ids is not None:
        held |= {nid for nid in by_id if any(a in held for a in _ancestors(nid, parent))}
    scope = [nid for nid in by_id if nid in held and nid not in locked and nid not in owner]
    skipped = sum(1 for nid in held if nid in locked)
    if not scope:
        return [f"left {skipped} locked shapes where they are"] if skipped else []

    blocks, notes = _blocks(nodes, scope, parent, boxes)
    for rank, nid in enumerate(above or []):
        if nid in blocks and blocks[nid].kind not in ("frame", "node"):
            # Stacked over the drawing in the order named: the first one on top.
            blocks[nid].kind, blocks[nid].font = "text", float(10_000 - rank)
            notes.discard(nid)

    def resolve(nid: Any) -> str | None:
        if nid in blocks:
            return str(nid)
        return owner[nid] if nid in owner and owner[nid] in blocks else None

    lines: list[tuple[str, str]] = []
    label_w: dict[tuple[str, str], float] = {}
    moved_edges: list[dict[str, Any]] = []
    for e in doc.get("edges", []):
        if not isinstance(e, dict):
            continue
        end_a, end_b = resolve(e.get("fromNode")), resolve(e.get("toNode"))
        if end_a is None or end_b is None or end_a == end_b:
            continue
        a, b = end_a, end_b
        lines.append((a, b))
        moved_edges.append(e)
        text = e.get("label")
        if isinstance(text, str) and text:
            label_w[(a, b)] = len(text[:120]) * LABEL_CHAR + LABEL_PLATE

    placed = L.layout(
        blocks,
        scope,
        lines,
        direction,
        float(spacing),
        label_w,
        {nid for nid, n in by_id.items() if n.get("nodeType") == "start" and nid in blocks},
        notes,
    )
    for nid, (x, y, w, h) in placed.items():
        n = by_id[nid]
        ox, oy, _w, _h = boxes[nid]
        n["x"], n["y"] = _snap(x), _snap(y)
        if blocks[nid].kind == "frame" and blocks[nid].children:
            n["width"], n["height"] = _up(w), _up(h)
        else:
            n["width"], n["height"] = round(w), round(h)
        if _is_figure(n):
            dx, dy = n["x"] - ox, n["y"] - oy
            for inner, fid in owner.items():
                if fid == nid and inner not in locked:
                    by_id[inner]["x"] = by_id[inner].get("x", 0) + dx
                    by_id[inner]["y"] = by_id[inner].get("y", 0) + dy
    for e in moved_edges:
        e.pop("fromSide", None)
        e.pop("toSide", None)

    way = _say(placed, lines, direction)
    out = [f"laid out {len(placed)} shapes" + (f" {way}" if way else "")]
    if skipped:
        out.append(f"left {skipped} locked shapes where they are")
    return out


def _content(doc: dict[str, Any]) -> list[tuple[dict[str, Any], Box]]:
    return [(n, cs._box(n)) for n in _shapes(doc)]


def free_spot(doc: dict[str, Any], w: float, h: float) -> tuple[int, int]:
    """Where a shape with no position goes: right of everything, top-aligned, on the grid."""
    boxes = [b for _n, b in _content(doc)]
    if not boxes:
        return 0, 0
    x, y, bw, _bh = _bounds(boxes)
    return _snap(x + bw + SPOT_GAP), _snap(y)


def annotation_spot(doc: dict[str, Any], w: float, h: float, kind: str) -> tuple[int, int]:
    """Where a sticky or page with no position goes.

    It sits in a row under the main drawing (everything but stickies and pages), starting
    at the drawing's left edge and sliding right past what is already in that row. A page
    goes beside the board instead when that leaves the board nearer a 1.6 aspect.
    """
    content = _content(doc)
    if not content:
        return 0, 0
    everything = [b for _n, b in content]
    main = [b for n, b in content if cs._kind(n) != "sticky" and not _is_page(n)] or everything
    mx, my, _mw, mh = _bounds(main)
    y = my + mh + SPOT_GAP
    x = mx
    for r in sorted(
        (b for b in everything if b[1] < y + h and b[1] + b[3] > y), key=lambda b: b[0]
    ):
        if r[0] < x + w + ROW_CLEAR and r[0] + r[2] > x - ROW_CLEAR:
            x = r[0] + r[2] + ROW_CLEAR
    below = (_snap(x), _snap(y))
    if kind != "page":
        return below
    bx, _by, bw, _bh = _bounds(everything)
    beside = (_snap(bx + bw + SPOT_GAP), _snap(my))

    def off(at: tuple[int, int]) -> float:
        _x, _y, rw, rh = _bounds(everything + [(at[0], at[1], w, h)])
        return abs(math.log((rw / rh) / PAGE_ASPECT)) if rw > 0 and rh > 0 else math.inf

    return beside if off(beside) < off(below) else below
