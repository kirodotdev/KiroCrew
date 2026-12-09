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
#: Cards in a group sit close and groups sit far apart, so the eye sees groups first.
CARD_GAP = 24
GROUP_GAP_X = 72
#: Groups stacked in a grid leave room for the title tab drawn above a section.
GROUP_GAP_Y = 96
PAD = 24
CONTAINER_GAP = 144
#: Between the sections of a whiteboard, whose headings sit inside them.
PANEL_GAP = 48
#: How many cards wide a section of cards is at the least, so sections share a size.
PANEL_CARDS = 3
TREE_GAP = 96
SEQUENCE_GAP = 96
TITLE_BAND = 48
ROW_TITLE_W = 168

ARRANGEMENTS = ("grid", "sequence", "tree", "cluster")
DIRECTIONS = {"sequence": ("right", "down"), "tree": ("down", "right", "radial")}

#: The editor's named text sizes, in canvas units (``TEXT_SIZES`` in canvasModel.ts).
TEXT_SIZES = {"small": 16, "medium": 20, "large": 28, "xlarge": 40, "huge": 64}

#: What a card is for, and how it looks: ``(kind, text size, bold, default colour)``.
#: A board reads top down through them: a ``title`` (huge plain text) and a quiet
#: ``subtitle`` under it, a ``rule`` (a thin band across, as a divider), group headers
#: (``heading`` text, a numbered ``badge``, or a coloured ``pill``), a ``note`` (a line
#: of small grey text), then the cards, with a ``stamp`` (an emoji) on a card's corner.
#: A ``callout`` is the one card that matters most in its group.
ROLES: dict[str, tuple[str, int | None, bool, str]] = {
    "title": ("text", TEXT_SIZES["huge"], False, "black"),
    "subtitle": ("text", TEXT_SIZES["medium"], False, "dark"),
    "heading": ("text", TEXT_SIZES["large"], True, "black"),
    "note": ("text", TEXT_SIZES["small"], False, "dark"),
    # A rule with no colour of its own is a quiet grey; the brief has it pick one.
    "rule": ("rect", None, False, "silver"),
    "badge": ("rect", TEXT_SIZES["medium"], True, "yellow"),
    "pill": ("rect", TEXT_SIZES["medium"], True, "red"),
    "callout": ("rect", TEXT_SIZES["large"], True, ""),
    "stamp": ("text", TEXT_SIZES["xlarge"], False, "black"),
    # A stat is three texts stacked: an eyebrow naming it, the number, a caption.
    "eyebrow": ("text", TEXT_SIZES["small"], True, "dark"),
    "number": ("text", TEXT_SIZES["xlarge"], True, "black"),
    "caption": ("text", TEXT_SIZES["small"], False, "dark"),
}

#: How far a header row sits above its group's cards, and a stamp's size.
HEADER_H = 48
NOTE_H = 28
STAMP = 48

#: Cards are pale unless the step or a group hue says otherwise, as on a real board.
DEFAULT_CARD = "cream"

#: Section tint and card colour pairs, handed out in turn to sibling sections that set
#: no colour, so each group on the board has a hue of its own.
PALETTE: tuple[tuple[str, str], ...] = (
    ("sky", "blue"),
    ("mint", "green"),
    ("cream", "yellow"),
    ("lavender", "violet"),
    ("peach", "orange"),
    ("blush", "magenta"),
    ("ice", "teal"),
    ("rose", "red"),
)

#: A whiteboard's look, one per board, which every group on it is drawn in:
#: ``paper`` is header text over loose pale stickies, all one colour; ``colour`` is the
#: same with each group's stickies in a bold hue of its own; ``sections`` boxes each
#: group in a pale tint with its stickies in that tint's bold colour.
LOOKS = ("paper", "colour", "sections")
DEFAULT_LOOK = "colour"
#: Each colour of :data:`PALETTE` to its ``(pale, bold)`` pair, from either end.
PAIRS: dict[str, tuple[str, str]] = {c: (t, s) for t, s in PALETTE for c in (t, s)}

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


def role_size(role: str, text: str) -> tuple[int, int]:
    """The size a card of *role* takes for its text, at that role's text size."""
    _kind, px, _bold, _color = ROLES[role]
    if role == "rule":
        # Stretched across its container when laid out; this is its width alone.
        return 960, 8
    if role == "stamp":
        return STAMP, STAMP
    assert px is not None
    # A glyph is about 0.56 of the text size wide; a line is 1.25 of it tall.
    glyph = px * 0.56
    n = max(len(text), 1)
    if role == "badge":
        return max(HEADER_H, snap(n * glyph + 24)), HEADER_H
    if role == "pill":
        return max(144, snap(n * glyph + 48)), HEADER_H
    widest = {
        "title": 1440,
        "subtitle": 1200,
        "heading": 960,
        "note": 720,
        "eyebrow": 360,
        "number": 480,
        "caption": 360,
    }.get(role)
    if widest is not None:
        # Bold glyphs run wider than regular ones.
        w = snap(min(widest, max(144, n * glyph * (1.12 if _bold else 1.0) + 48)))
        pad = 6
    else:
        w, pad = 456, 24
    per_line = max(1, int((w - 2 * pad) // glyph))
    lines = sum(max(1, math.ceil(len(part) / per_line)) for part in text.split("\n"))
    h = snap(lines * px * 1.25 + 2 * pad)
    return w, max(h, 144 if role == "callout" else GRID)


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
    #: Text size in canvas units, when it differs from the kind's own.
    size: int | None = None
    bold: bool = False
    role: str | None = None
    #: The look fields of the shape this card is ``like``, copied onto it as they are.
    look: dict[str, Any] = field(default_factory=dict)
    #: A section whose heading is drawn inside it, as the group's own header row.
    inside: bool = False


#: The fields that make up a shape's look, copied from the shape a card is ``like``.
LOOK_FIELDS = (
    "hex",
    "fill",
    "weight",
    "border",
    "borderColor",
    "borderHex",
    "ink",
    "inkHex",
    "fontSize",
    "bold",
    "strike",
    "align",
)


def _up(v: float) -> int:
    """*v* rounded up to the grid, so a card the size of a hand-drawn one stays on it."""
    return max(GRID, int(math.ceil(v / GRID) * GRID))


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
    #: The section this container is drawn as, when it is one ("" for a bare grid of
    #: groups, whose first shape may be a section of one of its children).
    own: str = ""

    def boxed(self) -> bool:
        """Whether this is a container drawn as its own section, first of its shapes."""
        return bool(self.own) and bool(self.items) and self.items[0].id == self.own

    def shift(self, dx: float, dy: float) -> None:
        for it in self.items:
            it.x += dx
            it.y += dy


def _is_container(spec: Any) -> bool:
    return isinstance(spec, dict) and (
        "title" in spec
        or "heading" in spec
        or "arrange" in spec
        or ("children" in spec and "text" not in spec)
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
    sizes: list[tuple[float, float]], cols: int, containers: bool, gap: float | None = None
) -> tuple[list[tuple[float, float]], float, float]:
    """*gap* sets the space between groups, for groups whose titles sit inside them."""
    gx: float
    gy: float
    gx, gy = (GROUP_GAP_X, GROUP_GAP_Y) if containers else (CARD_GAP, CARD_GAP)
    if containers and gap is not None:
        gx = gy = gap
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


def sequence_gap(a: str | None, b: str | None) -> int:
    """The gap between two parts of a sequence with no arrows, by their roles."""
    if a in ("title", "heading") and b == "subtitle":
        return 0
    if "rule" in (a, b):
        return GRID
    return CONTAINER_GAP // 2


def arrange_sequence(
    sizes: list[tuple[float, float]], direction: str, gaps: list[int] | None = None
) -> tuple[list[tuple[float, float]], float, float]:
    offs: list[tuple[float, float]] = []
    at = 0.0
    for i, (w, h) in enumerate(sizes):
        offs.append((at, 0.0) if direction == "right" else (0.0, at))
        gap = gaps[i] if gaps is not None and i < len(gaps) else SEQUENCE_GAP
        end = at + (w if direction == "right" else h)
        # Up to the grid, so a part thinner than a grid step (a rule) keeps the next on it.
        at = math.ceil((end + gap) / GRID) * GRID
    span = max(end, 0) if sizes else 0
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
    def __init__(
        self,
        taken: set[str],
        colors: frozenset[str],
        kinds: tuple[str, ...],
        looks: dict[str, dict[str, Any]] | None = None,
        look: str = "",
    ) -> None:
        #: Shapes on the board a card may look like, by id.
        self.looks = looks or {}
        #: The board's look (:data:`LOOKS`), which every group here is drawn in.
        self.look = look
        #: Whether a group with a heading is drawn as a tinted section holding its header
        #: row and cards, rather than as a header over loose cards.
        self.boxed = look == "sections"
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
        if spec.get("like") is not None:
            return self._like(spec, text, cid, at)
        if spec.get("type") == "page":
            # A page among cards: a white markdown card sized to its text.
            from kiro_crew.surfaces import canvas_diagram

            pw = spec.get("w")
            width = pw if isinstance(pw, (int, float)) and not isinstance(pw, bool) else None
            page = canvas_diagram.page_card(text, width)
            return Item(
                id=self.new_id(spec.get("id"), f"{cid}-{at + 1}"),
                kind="rect",
                x=0,
                y=0,
                w=float(page["w"]),
                h=float(page["h"]),
                text=text,
                color="white",
                layout={"in": cid, "at": at},
                look={"format": "md"},
            )
        if spec.get("type") is not None:
            raise LayoutError("a card's type is page, or leave it out for a sticky")
        role = spec.get("role")
        if role is not None and role not in ROLES:
            raise LayoutError(f"a card's role must be one of {', '.join(ROLES)}")
        kind = ROLES[role][0] if role else spec.get("kind", "sticky")
        if kind not in self.kinds or kind == "section":
            raise LayoutError(
                f"a card's kind must be one of {', '.join(k for k in self.kinds if k != 'section')}"
            )
        w, h = role_size(role, text) if role else card_size(kind, text)
        default = (ROLES[role][3] if role else "") or card_color
        if not role and kind == "text":
            default = "black"
        return Item(
            id=self.new_id(spec.get("id"), f"{cid}-{at + 1}"),
            kind=kind,
            x=0,
            y=0,
            w=w,
            h=h,
            text=text,
            color=self.color(spec.get("color"), default),
            layout={"in": cid, "at": at, **({"role": role} if role else {})},
            size=ROLES[role][1] if role else None,
            bold=ROLES[role][2] if role else False,
            role=role,
        )

    def _like(self, spec: dict[str, Any], text: str, cid: str, at: int) -> Item:
        """A card drawn like a shape on the board: its kind, size and whole look, new text."""
        ref = spec["like"]
        node = self.looks.get(ref) if isinstance(ref, str) else None
        if node is None:
            raise LayoutError(f"like names {ref!r}, which is not a shape on the board")
        kind = node.get("shape")
        if kind not in self.kinds or kind == "section":
            raise LayoutError(f"like names {ref!r}, a section; a card is like a card")
        w = float(node.get("width") or 200)
        h = float(node.get("height") or 120)
        example = node.get("text") if isinstance(node.get("text"), str) else ""
        if kind == "text" and example and len(text) > len(example):
            # Longer text than the example's wraps onto more lines of the same width.
            h *= len(text) / len(example)
        color = spec.get("color", node.get("swatch") or "white")
        return Item(
            id=self.new_id(spec.get("id"), f"{cid}-{at + 1}"),
            kind=str(kind),
            x=0,
            y=0,
            w=_up(w),
            h=_up(h),
            text=text,
            color=self.color(color, "white"),
            layout={"in": cid, "at": at, "like": ref},
            look={k: node[k] for k in LOOK_FIELDS if k in node},
        )

    def card_laid(self, spec: Any, cid: str, at: int, card_color: str) -> Laid:
        """A card as a laid-out part, with the stamp its step asks for on its corner and
        the caption it asks for close under it."""
        it = self.card(spec, cid, at, card_color)
        part = Laid(it.w, it.h, [it], [], it.id)
        caption = spec.get("caption") if isinstance(spec, dict) else None
        if caption is not None:
            cap_spec = {"text": caption} if isinstance(caption, str) else caption
            if not isinstance(cap_spec, dict) or not isinstance(cap_spec.get("text"), str):
                raise LayoutError("a caption is text, or {text, like}")
            if "like" not in cap_spec:
                cap_spec = {**cap_spec, "role": "note"}
            cap = self.card(cap_spec, cid, at, card_color)
            cap.id = self.new_id(None, f"{it.id}-caption")
            cap.layout = {"in": cid, "label": "caption", "on": it.id}
            cap.y = _up(it.h + GRID / 2)
            part.items.append(cap)
            part.w = max(part.w, cap.w)
            part.h = cap.y + cap.h
        stamp = spec.get("stamp") if isinstance(spec, dict) else None
        if stamp is not None:
            if not isinstance(stamp, str) or not stamp or len(stamp) > 8:
                raise LayoutError("a stamp is an emoji or a few characters, such as '👍' or '?'")
            self.count += 1
            part.items.append(
                Item(
                    self.new_id(None, f"{it.id}-stamp"),
                    "text",
                    it.w - STAMP,
                    it.h - STAMP,
                    STAMP,
                    STAMP,
                    stamp,
                    "black",
                    {"in": cid, "label": "stamp", "on": it.id},
                    size=ROLES["stamp"][1],
                    role="stamp",
                )
            )
        return part

    def container(
        self,
        spec: dict[str, Any],
        cid: str,
        card_color: str,
        depth: int,
        stack: bool = False,
        tint: str = "smoke",
        hued: bool = False,
    ) -> Laid:
        """*stack*: the parent sets this container beside its siblings in a row, so a grid
        of cards defaults to one column (a kanban or retro column), not one row.

        *tint* is the section colour when the step sets none, and *hued* says this
        container already sits in a group with a hue of its own, so the sections in it
        stay white rather than each taking another."""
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
        if (
            self.look in ("colour", "sections")
            and spec.get("heading") is not None
            and spec.get("color") in PAIRS
            and "card_color" not in spec
        ):
            # A group given a colour keeps the board's look: a pale box and bold cards
            # in sections, bold cards in colour, whichever end of the pair was named.
            pale, bold = PAIRS[str(spec["color"])]
            spec = {**spec, "color": pale, "card_color": bold}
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
        sec_color = self.color(spec.get("color"), tint)
        boxed = title is not None or (self.boxed and spec.get("heading") is not None)
        # Inside a titled section, nested sections are white so the outer tint shows.
        inner = (hued or sec_color not in ("smoke", "white")) if boxed else hued
        in_frame = boxed or hued
        if arrange == "tree":
            laid = self._tree(children, cid, card_color, depth, str(direction), inner, in_frame)
        else:
            laid = self._flat(
                spec, arrange, children, cid, card_color, depth, meta, stack, inner, in_frame
            )
        laid.anchor = next((it.id for it in laid.items if "label" not in it.layout), cid)
        line_like = spec.get("lines_like")
        if line_like is not None:
            if not isinstance(line_like, str):
                raise LayoutError("lines_like names a line on the board")
            for _a, _b, lay, _style in laid.edges:
                if lay.get("in") == cid:
                    lay["like"] = line_like
        if spec.get("heading") is not None:
            if title is not None:
                raise LayoutError(
                    "a container has a title (a box) or a heading (a header row), not both"
                )
            head, hw, hh = self._header(spec, cid)
            laid.shift(0, hh)
            laid.items[:0] = head
            laid.w, laid.h = max(laid.w, hw), laid.h + hh
        if boxed:
            top = frame_top(any(it.layout.get("frame") for it in laid.items))
            width = laid.w + 2 * PAD
            if title is None and arrange == "grid" and not any(_is_container(c) for c in children):
                # Every panel of cards is at least three cards wide, so a board of them is
                # a grid of one size whatever each holds.
                floor = PANEL_CARDS * card_size("sticky", "")[0] + (PANEL_CARDS - 1) * CARD_GAP
                if width < floor + 2 * PAD:
                    width = floor + 2 * PAD
                    meta["fill"] = "width"
            sec = Item(
                id=cid,
                kind="section",
                x=0,
                y=0,
                w=width,
                h=laid.h + PAD + top,
                text=title if title is not None else "",
                color=sec_color,
                layout={"in": cid, "frame": True, **meta},
                inside=title is None,
            )
            laid.shift(PAD, top)
            laid.items.insert(0, sec)
            laid.w, laid.h = sec.w, sec.h
            laid.anchor = cid
            laid.own = cid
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
        hued: bool = False,
        in_frame: bool = False,
    ) -> Laid:
        parts: list[Laid] = []
        is_box = [_is_container(c) for c in children]
        looks = hues(
            children,
            card_color,
            hued,
            in_frame,
            boxed=self.boxed,
            tinted=self.look in ("colour", "sections"),
        )
        if self.boxed and arrange == "grid" and any(is_box) and "columns" not in spec:
            # A grid of sections reads as panels: at most three across, two by two for four.
            n = len(children)
            spec = {**spec, "columns": n if n <= 3 else 2 if n == 4 else 3}
        # Whether this container sets its children side by side in one row. A lone
        # child is not a row: its cards keep their own grid rather than one column.
        in_row = (arrange == "sequence" and meta.get("direction") == "right") or (
            len(children) > 1
            and arrange == "grid"
            and grid_columns(len(children), any(is_box), spec.get("columns")) == len(children)
        )
        for i, c in enumerate(children):
            if is_box[i]:
                sub_id = self.new_id(c.get("id"), f"{cid}-{i + 1}")
                tint, cc, sub_hued = looks[i]
                # A section is a panel with its cards in their own grid, not a narrow
                # column of them, so sections in a row are never squeezed into one.
                panel = self.boxed and isinstance(c, dict) and c.get("heading") is not None
                sub = self.container(
                    c,
                    sub_id,
                    cc,
                    depth + 1,
                    stack=in_row and not panel,
                    tint=tint,
                    hued=sub_hued,
                )
                self._link(sub, sub_id, cid, i)
                parts.append(sub)
            else:
                parts.append(self.card_laid(c, cid, i, card_color))
        # Sections side by side in a row share one height (lanes), and stacked ones in a
        # downward sequence share one width, so the row reads evenly and arrows run straight.
        down = arrange == "sequence" and meta.get("direction") == "down"
        if in_row or down:
            framed = [p for p in parts if p.boxed()]
            if len(framed) > 1:
                span = max(p.w if down else p.h for p in framed)
                for p in framed:
                    sec = p.items[0]
                    if down:
                        sec.w = p.w = span
                    else:
                        sec.h = p.h = span
                    sec.layout["fill"] = "width" if down else "height"
        if self.boxed and arrange == "grid" and all(is_box) and len(parts) > 1:
            _even_sections(parts, grid_columns(len(parts), True, spec.get("columns")))
        # On a whiteboard a group's callout is its takeaway: a band across the foot
        # of its cards, so its width never opens a hole in their grid.
        banded: list[Laid] = []
        if self.look in LOOKS and arrange == "grid" and not any(is_box):
            keep = [p.items[0].role != "callout" if p.items else True for p in parts]
            if any(keep) and not all(keep):
                banded = [p for p, k in zip(parts, keep) if not k]
                parts = [p for p, k in zip(parts, keep) if k]
                is_box = [False] * len(parts)
        roles = [
            p.items[0].role if len(p.items) and not is_box[i] else None for i, p in enumerate(parts)
        ]
        # A rule takes no width of its own: it is stretched across the container below.
        sizes = [(GRID if r == "rule" else p.w, p.h) for p, r in zip(parts, roles)]
        containers = any(is_box)
        labels: list[Item] = []
        if arrange == "grid":
            cols = grid_columns(
                len(parts),
                containers,
                spec.get("columns") or (1 if stack and not containers else None),
            )
            meta["columns"] = cols
            if self.boxed and containers:
                meta["gap"] = PANEL_GAP
            offs, w, h = arrange_grid(sizes, cols, containers, meta.get("gap"))
            if not containers:
                # Cards in one row share its height, so a row reads as a tidy band.
                tallest: dict[float, float] = {}
                for (_x, y), (_w, ch) in zip(offs, sizes):
                    tallest[y] = max(tallest.get(y, 0.0), ch)
                for p, (_x, y) in zip(parts, offs):
                    captioned = any(i.layout.get("label") == "caption" for i in p.items)
                    if p.items[0].kind == "sticky" and not captioned:
                        grow = tallest[y] - p.items[0].h
                        p.items[0].h = p.h = tallest[y]
                        for st in p.items[1:]:
                            st.y += grow
                sizes = [(p.w, p.h) for p in parts]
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
            gaps = None
            if spec.get("arrows", True) is False:
                # A page of parts with no arrows: a subtitle hugs the title above it, a
                # rule sits close, and groups keep the wide gap between them.
                gaps = [sequence_gap(a, b) for a, b in zip(roles, roles[1:])]
                meta["gaps"] = gaps
            offs, w, h = arrange_sequence(sizes, meta["direction"], gaps)
        else:
            offs, w, h = arrange_cluster(sizes, containers)
        for p, r in zip(parts, roles):
            if r == "rule" and arrange == "sequence" and meta.get("direction") == "down":
                p.items[0].w = p.w = w
        for band in banded:
            sec = band.items[0]
            band.shift(-sec.x, -sec.y)
            sec.w = band.w = w
            parts.append(band)
            offs.append((0.0, h + CARD_GAP))
            h += CARD_GAP + band.h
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
        self,
        children: list[Any],
        cid: str,
        card_color: str,
        depth: int,
        direction: str,
        hued: bool = False,
        in_frame: bool = False,
    ) -> Laid:
        if len(children) != 1:
            raise LayoutError(
                "a tree has one child, its root; the root's children are the branches"
            )
        nodes: list[Laid] = []
        under: list[int] = []
        node_ids: list[str] = []
        root_kids = children[0].get("children", []) if isinstance(children[0], dict) else []
        branch_looks = (
            hues(root_kids, card_color, hued, in_frame, cards=True)
            if isinstance(root_kids, list)
            else []
        )

        def visit(spec: Any, parent: int, look: tuple[str, str, bool]) -> None:
            at = len(nodes)
            tint, cc, sub_hued = look
            if _is_container(spec):
                if parent < 0:
                    raise LayoutError("a tree's root is a card, not a container")
                sub_id = self.new_id(spec.get("id"), f"{cid}-{at + 1}")
                sub = self.container(spec, sub_id, cc, depth + 1, tint=tint, hued=sub_hued)
                self._link(sub, sub_id, cid, at, under=node_ids[parent])
                nodes.append(sub)
                under.append(parent)
                node_ids.append(sub.anchor)
                return
            part = self.card_laid(spec, cid, at, cc)
            it = part.items[0]
            if parent >= 0:
                it.layout["under"] = node_ids[parent]
            nodes.append(part)
            under.append(parent)
            node_ids.append(it.id)
            kids = spec.get("children", []) if isinstance(spec, dict) else []
            if not isinstance(kids, list):
                raise LayoutError("a tree node's children must be a list")
            for j, k in enumerate(kids):
                # The root's branches each take a look of their own; deeper nodes keep
                # their branch's, so a branch reads as one colour.
                below = branch_looks[j] if parent < 0 else ("white", cc, True)
                visit(k, at, below)

        visit(children[0], -1, ("smoke", card_color, hued))
        offs, w, h = arrange_tree([(n.w, n.h) for n in nodes], under, direction)
        out = Laid(w, h)
        for i, (n, (ox, oy)) in enumerate(zip(nodes, offs)):
            n.shift(ox, oy)
            out.items.extend(n.items)
            out.edges.extend(n.edges)
            out.registry.update(n.registry)
            if under[i] >= 0:
                # A tree's lines leave each node on the side the tree grows toward.
                sides = {"right": ["right", "left"], "down": ["bottom", "top"]}.get(direction)
                out.edges.append(
                    (
                        node_ids[under[i]],
                        n.anchor,
                        {"in": cid, **({"sides": sides} if sides else {})},
                        "spoke" if direction == "radial" else None,
                    )
                )
        return out

    def _header(self, spec: dict[str, Any], cid: str) -> tuple[list[Item], float, float]:
        """A group's header row, with no box round the group: a badge and heading text,
        or the heading in a pill, then an optional note under it. Returns the shapes,
        the row's width and how far the group's cards sit below its top."""
        heading, badge, note, pill = (spec.get(k) for k in ("heading", "badge", "note", "pill"))
        if not isinstance(heading, str) or not heading or len(heading) > 200:
            raise LayoutError("a heading must be a string of 1-200 characters")
        if badge is not None and (not isinstance(badge, str) or not badge or len(badge) > 8):
            raise LayoutError("a badge is a short string, such as '1' or '#2'")
        if note is not None and (not isinstance(note, str) or len(note) > 300):
            raise LayoutError("a note must be a string of at most 300 characters")
        if pill is not None and pill is not True and pill not in self.colors:
            raise LayoutError("pill is true or a colour")

        def item(role: str, which: str, x: float, y: float, text: str, color: str) -> Item:
            self.count += 1
            w, h = role_size(role, text)
            return Item(
                self.new_id(None, f"{cid}-{which}"),
                ROLES[role][0],
                x,
                y,
                w,
                h,
                text,
                color,
                {"in": cid, "label": which},
                size=ROLES[role][1],
                bold=ROLES[role][2],
                role=role,
            )

        out: list[Item] = []
        x = 0.0
        if pill is not None:
            out.append(item("pill", "head", 0, 0, heading, "red" if pill is True else str(pill)))
        else:
            if badge is not None:
                b = item("badge", "badge", 0, 0, badge, ROLES["badge"][3])
                out.append(b)
                x = b.w + GRID
            out.append(item("heading", "head", x, 0, heading, ROLES["heading"][3]))
        top = HEADER_H
        if note:
            out.append(item("note", "note", 0, top, note, ROLES["note"][3]))
            top += NOTE_H
        width = max(it.x + it.w for it in out)
        return out, width, snap(top + CARD_GAP)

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


def _even_sections(parts: list[Laid], cols: int) -> None:
    """Stretch a grid of sections so each column shares one width and each row one
    height: the sections then line up edge to edge, as panels on a board."""
    col_w: dict[int, float] = {}
    row_h: dict[int, float] = {}
    for i, p in enumerate(parts):
        col_w[i % cols] = max(col_w.get(i % cols, 0.0), p.w)
        row_h[i // cols] = max(row_h.get(i // cols, 0.0), p.h)
    for i, p in enumerate(parts):
        if not p.boxed():
            continue
        sec = p.items[0]
        sec.w = p.w = col_w[i % cols]
        sec.h = p.h = row_h[i // cols]
        sec.layout["fill"] = "both"


def hues(
    children: list[Any],
    card_color: str,
    hued: bool,
    framed: bool,
    cards: bool = False,
    boxed: bool = False,
    tinted: bool = False,
) -> list[tuple[str, str, bool]]:
    """``(section tint, card colour, hued)`` for each child, when its step sets none.

    Two or more sibling groups that set no colour each take the next pair of
    :data:`PALETTE`, so every group has a hue of its own: titled containers always,
    and with *cards* (a tree's branches) single cards too. A group already inside a
    hued one does not take another; its sections stay white, and a section inside
    any titled one is white rather than the same grey. With *boxed* or *tinted* (a
    board in the sections or colour look), a group with a heading takes a hue the same
    way, boxed or not.
    """

    def free(c: Any) -> bool:
        if _is_container(c):
            headed = (boxed or tinted) and c.get("heading") is not None
            sectioned = c.get("title") is not None or headed
            return sectioned and "color" not in c and "card_color" not in c
        return cards and (isinstance(c, str) or (isinstance(c, dict) and "color" not in c))

    takers = [i for i, c in enumerate(children) if free(c)]
    looks: list[tuple[str, str, bool]] = []
    plain = ("white" if framed else "smoke", card_color, hued)
    turn = {i: k for k, i in enumerate(takers)} if len(takers) >= 2 and not hued else {}
    for i in range(len(children)):
        if i in turn:
            tint, strong = PALETTE[turn[i] % len(PALETTE)]
            looks.append((tint, strong, True))
        else:
            looks.append(plain)
    return looks


def head_record(laid: Laid, cid: str) -> dict[str, Any]:
    """Where container *cid* keeps its layout: its section's field, or its registry entry."""
    if cid in laid.registry:
        return laid.registry[cid]
    return next(it.layout for it in laid.items if it.id == cid and it.layout.get("frame"))


def build(
    spec: dict[str, Any],
    taken: set[str],
    colors: frozenset[str],
    kinds: tuple[str, ...],
    looks: dict[str, dict[str, Any]] | None = None,
    look: str = "",
) -> tuple[str, Laid]:
    """Lay out a top-level container step, at its own corner; *taken* gains its ids.

    *looks* are the board's shapes by id, for cards that say ``like``; *look* is the
    board's look (:data:`LOOKS`), which every group in the step is drawn in.
    """
    b = _Builder(taken, colors, kinds, looks, look)
    cid = b.new_id(spec.get("id"), "c")
    laid = b.container(spec, cid, DEFAULT_CARD, 0)
    head_record(laid, cid)["parent"] = None
    return cid, laid


# ---- placement -------------------------------------------------------------------

Box = tuple[float, float, float, float]

SIDES = ("right-of", "left-of", "below", "above", "under")


def placement_candidates(
    anchor: Box, w: float, h: float, side: str, gap: float = CONTAINER_GAP
) -> list[tuple[float, float]]:
    """Positions along one side of *anchor*, *gap* away first, then further out."""
    ax, ay, aw, ah = anchor
    out: list[tuple[float, float]] = []
    if side == "under":
        # Close under the anchor, left edges lined up, as a caption sits under a box.
        return [(ax, ay + ah + GRID * (1 + k)) for k in range(40)]
    for ring in range(12):
        step = gap + ring * gap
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
    occupied: list[Box],
    w: float,
    h: float,
    place: str,
    anchor: Box | None,
    gap: float = CONTAINER_GAP,
) -> tuple[int, int]:
    """Where a box of *w* x *h* goes for *place*, clear of *occupied* by about *gap*."""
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
        for x, y in placement_candidates(anchor, w, h, side, gap):
            box = (snap(x), snap(y), w, h)
            margin = GRID / 2 - 1 if side == "under" else gap / 2 - 1
            if not any(_overlap(box, o, margin) for o in occupied):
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
            "place is 'right-of <id>', 'left-of <id>', 'below <id>', 'above <id>', "
            "'under <id>' (close under it), 'near <id>' or 'free'"
        )
    return parts[0], parts[1]
