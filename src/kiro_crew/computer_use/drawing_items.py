"""What the desktop agent may draw on the screen, and how each item looks. Pure.

An item the model names is one of a closed set of kinds (:data:`KINDS`), with a colour, a
width and a text size from closed lists. :func:`make` turns one, placed in a
:class:`Place`, into a :class:`Mark`: plain polylines and lines of text at global
top-left screen points, which is all the drawing child is ever told. Nothing here fills a
shape, and there is no image, font, markup or free colour to ask for.

Every number and text is checked here, so a wrong item is refused with a sentence
(:class:`ItemRefused`) and the others are still drawn. Text loses its control and format
characters, is scrubbed of credentials, and is cut to :data:`MAX_LINES` lines of
:data:`MAX_LINE_CHARS` characters.

A shape is drawn as a hand draws it: a line bows a little, and a circle runs past its own
start. The same item always gives the same strokes.
"""

from __future__ import annotations

import math
import unicodedata
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any, Callable, Final, Sequence

Point = tuple[float, float]
Rect = tuple[float, float, float, float]
Stroke = tuple[Point, ...]
#: A line of text and its size -> how far each of its characters begins from its start, and
#: at last where it ends, in points, as the font that draws it sets them.
Advances = Callable[[str, float], Sequence[float]]

KIND_TEXT: Final = "text"
KIND_LINE: Final = "line"
KIND_ARROW: Final = "arrow"
KIND_CIRCLE: Final = "circle"
KIND_BOX: Final = "box"
KIND_PATH: Final = "path"
KIND_RING: Final = "ring"
#: What signs a call's strokes. No item can ask for it.
KIND_GHOST: Final = "ghost"
KINDS: Final = (KIND_TEXT, KIND_LINE, KIND_ARROW, KIND_CIRCLE, KIND_BOX, KIND_PATH, KIND_RING)
#: The kinds that may name an element: a ring, a circle and a box go around it, a line under
#: it, an arrow points at it and a text is written beside it.
ELEMENT_KINDS: Final = frozenset(KINDS) - {KIND_PATH}
#: How many points each kind takes, fewest and most. An element replaces them, and an
#: arrow at an element may still name where it starts.
POINT_COUNTS: Final[dict[str, tuple[int, int]]] = {
    KIND_TEXT: (1, 1),
    KIND_LINE: (2, 2),
    KIND_ARROW: (2, 2),
    KIND_CIRCLE: (2, 2),
    KIND_BOX: (2, 2),
    KIND_PATH: (2, 200),
    KIND_RING: (0, 0),
}

IN_DISPLAY: Final = "display"
IN_WINDOW: Final = "window"
PLACES: Final = (IN_DISPLAY, IN_WINDOW)

#: The colour names, as sRGB. The child draws a white edge under each, and a dark one
#: under the light ones (:data:`LIGHT_COLORS`), so a stroke shows on any background.
COLORS: Final[dict[str, tuple[float, float, float]]] = {
    "blue": (0.0, 0.48, 1.0),
    "red": (0.93, 0.16, 0.18),
    "orange": (0.96, 0.49, 0.0),
    "yellow": (1.0, 0.82, 0.1),
    "green": (0.1, 0.65, 0.27),
    "purple": (0.56, 0.27, 1.0),
    "black": (0.1, 0.1, 0.12),
    "white": (1.0, 1.0, 1.0),
}
LIGHT_COLORS: Final = frozenset({"yellow", "white"})
WIDTHS: Final[dict[str, float]] = {"thin": 2.5, "medium": 4.5, "thick": 8.0}
SIZES: Final[dict[str, float]] = {"small": 18.0, "medium": 28.0, "large": 44.0}
DEFAULT_COLOR: Final = "blue"
DEFAULT_WIDTH: Final = "medium"
DEFAULT_SIZE: Final = "medium"

#: The most items one call names, and the most that are on the screen at once.
MAX_ITEMS: Final = 24
MAX_SHOWN: Final = 40
MAX_LINES: Final = 3
MAX_LINE_CHARS: Final = 80
#: The longest text an item may carry before it is cleaned and cut.
MAX_TEXT_CHARS: Final = 1000

#: The keys an item may have. Anything else refuses it.
ITEM_KEYS: Final = frozenset(
    {"kind", "text", "points", "element", "from", "in", "color", "width", "size"}
)

LINE_HEIGHT: Final = 1.6
#: How far the pale or dark edge under a stroke reaches past it.
EDGE: Final = 1.5
#: The room between a mark and the edge of its display, and around an element.
MARGIN: Final = 12.0
RING_PAD: Final = 8.0
#: A path keeps a corner that turns more than this (radians), and rounds the others.
CORNER_TURN: Final = 0.9
ARROW_REACH: Final = 110.0
#: How far from its element an arrow's tip is.
TIP_GAP: Final = 6.0
#: The ghost's height as a mark of its own; in front of a text it follows the text's size.
GLYPH_HEIGHT: Final = 24.0

#: How many of a call's shapes are tried for a free place beside them.
SIGN_BY: Final = 6
#: The corner of a window with its close, minimize and zoom buttons, which the ghost keeps off.
WINDOW_BUTTONS: Final = (84.0, 36.0)

#: Kiro Crew's ghost as an open outline and two eyes, in units of its height, so a drawing
#: reads as Kiro Crew's. Drawn as strokes, never filled.
GHOST_ASPECT: Final = 0.82
GLYPH_WIDTH: Final = GLYPH_HEIGHT * GHOST_ASPECT
_GHOST: Final[tuple[Stroke, ...]] = (
    # fmt: off
    (
        (0.16, 0.78), (0.13, 0.88), (0.15, 0.95), (0.20, 0.99), (0.27, 1.00), (0.35, 0.98),
        (0.44, 0.93), (0.47, 0.98), (0.52, 1.00), (0.58, 0.99), (0.63, 0.95), (0.69, 0.91),
        (0.73, 0.85), (0.78, 0.72), (0.81, 0.60), (0.82, 0.49), (0.82, 0.39), (0.81, 0.32),
        (0.80, 0.28), (0.72, 0.12), (0.59, 0.03), (0.45, 0.00), (0.30, 0.03), (0.18, 0.12),
        (0.11, 0.28), (0.09, 0.35), (0.08, 0.42), (0.08, 0.49), (0.07, 0.53), (0.05, 0.60),
        (0.03, 0.65), (0.01, 0.68), (0.00, 0.74), (0.04, 0.79), (0.14, 0.78),
    ),
    # fmt: on
    ((0.45, 0.27), (0.45, 0.40)),
    ((0.63, 0.27), (0.63, 0.40)),
)


class ItemRefused(ValueError):
    """Why one item is not drawn, as a sentence for the model."""


@dataclass(frozen=True)
class Place:
    """Where an item's fractions count from, and the display it lands on.

    *frame* is the display's or the window's rectangle, and *element* the element's, all in
    global top-left points. *start* is the element an arrow comes from.
    """

    frame: Rect
    display: Rect
    element: "Rect | None" = None
    start: "Rect | None" = None


@dataclass(frozen=True)
class TextLine:
    """One line of text and the rectangle it is drawn in."""

    text: str
    rect: Rect


@dataclass(frozen=True)
class Mark:
    """One drawn item: its strokes and lines at global top-left points."""

    kind: str
    strokes: tuple[Stroke, ...]
    lines: tuple[TextLine, ...]
    color: str
    width: float
    size: float
    #: Everything it draws lies in here.
    rect: Rect
    #: What was cut from it, as a sentence, or ``""``.
    cut: str = ""
    #: The elements it names: the ghost keeps off them, and they must be in the open.
    near: tuple[Rect, ...] = ()


def make(raw: Any, place: Place, scrub: Callable[[str], str], advances: Advances) -> Mark:
    """The :class:`Mark` for one item, its text measured by *advances*. Raises
    :class:`ItemRefused`."""
    kind = kind_of(raw)
    color = _choice(raw, "color", COLORS, DEFAULT_COLOR)
    width = WIDTHS[_choice(raw, "width", WIDTHS, DEFAULT_WIDTH)]
    size = _size(raw)
    if (kind == KIND_TEXT) != ("text" in raw):
        raise ItemRefused("text goes with kind text, and only with it")
    points = _points(raw, kind, place)
    if kind == KIND_TEXT:
        return _text(raw["text"], points, place, scrub, advances, color, size)
    strokes = _shape(kind, points, place)
    pad = width / 2 + 2.0
    near = tuple(rect for rect in (place.element, place.start) if rect is not None)
    return Mark(kind, strokes, (), color, width, 0.0, _around(strokes, pad), near=near)


def kind_of(raw: Any) -> str:
    """The kind of the item *raw*. Raises :class:`ItemRefused` for no item of ours."""
    if not isinstance(raw, dict):
        raise ItemRefused("an item is an object")
    unknown = sorted(str(k)[:20] for k in raw if k not in ITEM_KEYS)
    if unknown:
        raise ItemRefused(f"unknown key {unknown[0]}")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ItemRefused(f"kind is one of {', '.join(KINDS)}")
    return kind


def element_of(raw: "dict[str, Any]", kind: str) -> "int | None":
    """The element index an item names, or ``None``. Raises :class:`ItemRefused`."""
    if "element" not in raw:
        if kind == KIND_RING:
            raise ItemRefused("a ring needs an element")
        return None
    if kind not in ELEMENT_KINDS:
        raise ItemRefused("a path takes no element")
    return _index(raw["element"])


def start_of(raw: "dict[str, Any]", kind: str) -> "int | None":
    """The element index an arrow starts at, or ``None``. Raises :class:`ItemRefused`."""
    if "from" not in raw:
        return None
    if kind != KIND_ARROW or "element" not in raw or raw.get("points"):
        raise ItemRefused("from goes with an arrow to an element, in place of points")
    return _index(raw["from"])


def place_of(raw: "dict[str, Any]", default: str) -> str:
    """What an item's points are fractions of. Raises :class:`ItemRefused`."""
    return _choice(raw, "in", PLACES, default)


def span(raw: "dict[str, Any]", frame: Rect) -> "Rect | None":
    """Where the points of *raw* lie in *frame*, or ``None`` when it has none to read."""
    points = raw.get("points")
    if not isinstance(points, list) or not points:
        return None
    placed = [_placed(pair, frame) for pair in points]
    return _around((tuple(placed),), 0.5)


def ghost(left: float, top: float, height: float) -> tuple[Stroke, ...]:
    """The ghost glyph's strokes with its top left corner at (*left*, *top*)."""
    return tuple(tuple((left + x * height, top + y * height) for x, y in s) for s in _GHOST)


def glyph_mark(
    marks: Sequence[Mark], display: Rect, keep_off: Sequence[Rect]
) -> "tuple[int, Mark | None]":
    """The ghost that signs *marks*, the shapes of one call, and which of them it stands by.

    It stands beside the start or the end of one of them, or else beside its whole rectangle: at
    the first such place that is clear of the elements they name, of *keep_off* and of the call's
    strokes, or else of the first two. ``None`` in its stead says that there is no place at all.
    """
    taken = [*keep_off, *(rect for mark in marks for rect in mark.near)]
    free = [
        (index, sign)
        for places in (_by_ends, _by_sides)
        for index, mark in enumerate(marks[:SIGN_BY])
        for sign in (_ghost_at(x, y, mark.color, display) for x, y in places(mark))
        if not any(overlap(sign.rect, rect) for rect in taken)
    ]
    clear = (spot for spot in free if not any(covers(spot[1].rect, mark) for mark in marks))
    return next(clear, free[0] if free else (0, None))


def _by_ends(mark: Mark) -> list[Point]:
    """Each corner of where *mark* starts, and then of where it ends."""
    return [
        (left, top)
        for x, y in (mark.strokes[0][0], mark.strokes[0][-1])
        for left in (x - GLYPH_WIDTH - 8.0, x + 8.0)
        for top in (y - GLYPH_HEIGHT - 10.0, y + 10.0)
    ]


def _by_sides(mark: Mark) -> list[Point]:
    """Right of the rectangle of *mark*, under it, left of it and over it."""
    x, y, wide, high = mark.rect
    right, under = x + wide + 6.0, y + high + 6.0
    left, over = x - GLYPH_WIDTH - 6.0, y - GLYPH_HEIGHT - 6.0
    return [(right, y), (x, under), (right - GLYPH_WIDTH, under), (left, y), (right, over)]


def _ghost_at(left: float, top: float, color: str, display: Rect) -> Mark:
    """The ghost with its corner at (*left*, *top*), moved into *display*."""
    left = _clamp(left, display[0] + 2.0, display[0] + display[2] - GLYPH_WIDTH - 2.0)
    top = _clamp(top, display[1] + 2.0, _bottom(display) - GLYPH_HEIGHT - 2.0)
    strokes = ghost(left, top, GLYPH_HEIGHT)
    return Mark(KIND_GHOST, strokes, (), color, 2.0, 0.0, _around(strokes, 2.0))


def covers(rect: Rect, mark: Mark) -> bool:
    """Whether *rect* lies over any part of *mark*: an element it names, its strokes with their
    edge, or its text's rectangle."""
    if any(overlap(rect, element) for element in mark.near):
        return True
    if not overlap(rect, mark.rect):
        return False
    wide = _padded(rect, mark.width / 2 + EDGE)
    return bool(mark.lines) or any(_crosses(stroke, wide) for stroke in mark.strokes)


def within(mark: Mark, display: Rect) -> bool:
    """Whether every stroke of *mark*, with its width and its edge, and every line of its text
    lie wholly on *display*."""
    if any(_inside(display, corner) != corner for line in mark.lines for corner in _ends(line)):
        return False
    pad = mark.width / 2 + EDGE
    x, y, wide, high = _padded(display, -pad)
    points = (point for stroke in mark.strokes for point in stroke)
    return all(x <= px <= x + wide and y <= py <= y + high for px, py in points)


def shifted(mark: Mark, dx: float, dy: float) -> Mark:
    """*mark* moved by (*dx*, *dy*), as the window it belongs to moved."""
    if not dx and not dy:
        return mark

    def move(rect: Rect) -> Rect:
        return rect[0] + dx, rect[1] + dy, rect[2], rect[3]

    return replace(
        mark,
        strokes=tuple(tuple((x + dx, y + dy) for x, y in stroke) for stroke in mark.strokes),
        lines=tuple(TextLine(line.text, move(line.rect)) for line in mark.lines),
        rect=move(mark.rect),
        near=tuple(move(rect) for rect in mark.near),
    )


def refit(mark: Mark, was: Rect, now: Rect) -> Mark:
    """*mark*, which belongs to the display that *was* there and is *now* here. A shape keeps
    its place as a fraction of the display; a text keeps its size too, and is moved into it."""
    if was == now:
        return mark
    wide, high = now[2] / was[2], now[3] / was[3]

    def place(x: float, y: float) -> Point:
        return now[0] + (x - was[0]) * wide, now[1] + (y - was[1]) * high

    if mark.lines:
        x, y = place(*mark.rect[:2])
        x = _clamp(x, now[0] + MARGIN, now[0] + now[2] - MARGIN - mark.rect[2])
        y = _clamp(y, now[1] + MARGIN, _bottom(now) - MARGIN - mark.rect[3])
        return shifted(mark, x - mark.rect[0], y - mark.rect[1])
    strokes = tuple(tuple(place(*point) for point in stroke) for stroke in mark.strokes)
    return replace(mark, strokes=strokes, rect=_around(strokes, mark.width / 2 + 2.0))


def points_into(mark: Mark, rect: Rect) -> bool:
    """Whether the tip of *mark* lies in *rect* or at an element it names, for an arrow; any other
    mark points nowhere. The tip at an element at the edge of *rect* is outside *rect*."""
    if mark.kind != KIND_ARROW:
        return True
    x, y = mark.strokes[1][1]  # the head goes from one side over the tip to the other
    areas = (rect, *(_padded(element, TIP_GAP) for element in mark.near))
    return any(overlap((x - 0.5, y - 0.5, 1.0, 1.0), area) for area in areas)


def _ends(line: TextLine) -> tuple[Point, Point]:
    """The top left and the bottom right corner of *line*."""
    x, y, wide, high = line.rect
    return (x, y), (x + wide, y + high)


def _crosses(stroke: Stroke, rect: Rect) -> bool:
    """Whether any piece of *stroke* comes into *rect*."""
    return any(_meets(a, b, rect) for a, b in zip(stroke, stroke[1:]))


def _meets(a: Point, b: Point, rect: Rect) -> bool:
    """Whether the straight piece from *a* to *b* touches *rect* (Liang-Barsky)."""
    enter, leave = 0.0, 1.0
    for axis in (0, 1):
        step, low = b[axis] - a[axis], rect[axis] - a[axis]
        high = low + rect[axis + 2]
        if step == 0:
            if low > 0 or high < 0:
                return False
            continue
        near, far = sorted((low / step, high / step))
        enter, leave = max(enter, near), min(leave, far)
        if enter > leave:
            return False
    return True


def texts(items: Sequence[Any], scrub: Callable[[str], str]) -> "tuple[tuple[str, float], ...]":
    """Each line of text in *items* as it will be measured, with its size. A wrong item has
    none: it is refused when it is made."""
    found: dict[tuple[str, float], None] = {}
    for raw in items:
        text = raw.get("text") if isinstance(raw, dict) else None
        if isinstance(text, str) and len(text) <= MAX_TEXT_CHARS:
            with suppress(ItemRefused):
                found.update(dict.fromkeys((line, _size(raw)) for line in clean(text, scrub)[0]))
    return tuple(found)


def clean(raw: str, scrub: Callable[[str], str]) -> tuple[tuple[str, ...], bool]:
    """*raw* as at most :data:`MAX_LINES` lines of :data:`MAX_LINE_CHARS`, and whether it was cut.

    Control and format characters (Unicode Cc, Cf, Zl, Zp, Cs, Co and Cn) go, so no text
    turns its own direction or hides a part of itself. The redactors run on the cleaned
    text as one, before it is cut.
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n")
    text = text.replace("\u2029", "\n").replace("\t", " ")
    kept = "".join(c for c in text if c == "\n" or not _dropped(c))
    lines = [" ".join(line.split()) for line in str(scrub(kept)).split("\n")]
    lines = [line for line in lines if line]
    cut = len(lines) > MAX_LINES or any(len(line) > MAX_LINE_CHARS for line in lines)
    return tuple(line[:MAX_LINE_CHARS].rstrip() for line in lines[:MAX_LINES]), cut


def overlap(a: Rect, b: Rect) -> bool:
    """Whether two rectangles share any area."""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


# ── reading an item ──


def _choice(raw: "dict[str, Any]", key: str, allowed: Any, default: str) -> str:
    value = raw.get(key, default)
    if not isinstance(value, str) or value not in allowed:
        raise ItemRefused(f"{key} is one of {', '.join(allowed)}")
    return value


def _size(raw: "dict[str, Any]") -> float:
    """A text's size in points, for measuring it and for placing it."""
    return SIZES[_choice(raw, "size", SIZES, DEFAULT_SIZE)]


def _points(raw: "dict[str, Any]", kind: str, place: Place) -> Stroke:
    """The item's points as global points; for an element an arrow may name its start."""
    listed = raw.get("points", [])
    fewest, most = POINT_COUNTS[kind]
    if place.element is not None:
        fewest, most = 0, 1 if kind == KIND_ARROW else 0
    if not isinstance(listed, list) or not fewest <= len(listed) <= most:
        many = str(most) if fewest == most else f"{fewest} to {most}"
        raise ItemRefused(f"{kind} takes {many} points here")
    return tuple(_placed(pair, place.frame) for pair in listed)


def _placed(pair: Any, frame: Rect) -> Point:
    if not isinstance(pair, list) or len(pair) != 2 or not all(_fraction(v) for v in pair):
        raise ItemRefused("a point is [x, y], each a fraction from 0 to 1")
    return frame[0] + float(pair[0]) * frame[2], frame[1] + float(pair[1]) * frame[3]


def _index(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ItemRefused("an element is an index of the last computer_get_state")
    return value


def _fraction(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value <= 1


def _dropped(char: str) -> bool:
    return unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn")


# ── shapes ──


def _shape(kind: str, points: Stroke, place: Place) -> tuple[Stroke, ...]:
    element = place.element
    if kind == KIND_ARROW:
        return _arrow(points, place)
    if kind == KIND_PATH:
        return (_smooth(points),)
    if kind == KIND_LINE:
        if element is not None:
            under = element[1] + element[3] + 4.0
            left = max(element[0], place.display[0] + 6.0)
            right = min(element[0] + element[2], place.display[0] + place.display[2] - 6.0)
            points = ((left, under), (right, under))
        return (_bowed(points[0], points[1]),)
    around = _fitted(element, place.display) if element is not None else _corners(points)
    if kind == KIND_BOX:
        return (_box(around),)
    # An ellipse around a wide button would reach far over its neighbours.
    return (_loop(around, 2.0 if element is None else 4.0),)


def _fitted(element: Rect, display: Rect) -> Rect:
    """The rectangle around *element*, with a stroke's room to the edges of *display*: a control
    in a corner of the screen gets its ring too."""
    out = []
    for axis in (0, 1):
        low, extent = _padded(element, RING_PAD)[axis::2]
        room = 6.0 + 0.02 * extent  # the hand comes back a little outside
        end = min(low + extent, display[axis] + display[axis + 2] - room)
        low = max(low, display[axis] + room)
        out.append((low, max(end - low, 4.0)))
    (left, wide), (top, high) = out
    return left, top, wide, high


def _bowed(a: Point, b: Point) -> Stroke:
    """A line from *a* to *b* that bows a little to one side."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1.0:
        raise ItemRefused("the two points are the same")
    bow = min(length * 0.015, 7.0)
    nx, ny = -dy / length, dx / length
    out = []
    for i in range(17):
        t = i / 16
        off = bow * math.sin(math.pi * t)
        out.append((a[0] + dx * t + nx * off, a[1] + dy * t + ny * off))
    return tuple(out)


def _arrow(points: Stroke, place: Place) -> tuple[Stroke, ...]:
    if place.element is None:
        start, tip = points
    else:
        first = points[0] if points else None
        if place.start is not None:
            x, y, wide, high = place.element
            goal = (x + wide / 2, y + high / 2)
            first = _toward(place.start, goal, place.display)[1]
        start, tip = _toward(place.element, first, place.display)
    shaft = _bowed(start, tip)
    length = math.hypot(tip[0] - start[0], tip[1] - start[1])
    head = _clamp(length * 0.24, 10.0, 30.0)
    # The head follows the last part of the bowed shaft.
    back = math.atan2(shaft[-4][1] - tip[1], shaft[-4][0] - tip[0])
    sides = [
        (tip[0] + head * math.cos(back + turn), tip[1] + head * math.sin(back + turn))
        for turn in (0.5, -0.5)
    ]
    return shaft, (sides[0], tip, sides[1])


def _toward(element: Rect, start: "Point | None", display: Rect) -> tuple[Point, Point]:
    """An arrow's start and its tip at the edge of *element*."""
    cx, cy = element[0] + element[2] / 2, element[1] + element[3] / 2
    if start is None:
        # From the side with more room, a little below or above the element.
        right = display[0] + display[2] - cx > cx - display[0]
        down = display[1] + display[3] - cy > cy - display[1]
        start = (
            cx + (element[2] / 2 + ARROW_REACH) * (1 if right else -1),
            cy + (element[3] / 2 + ARROW_REACH * 0.7) * (1 if down else -1),
        )
        start = _inside(display, start)
    box = _padded(element, TIP_GAP)
    dx, dy = start[0] - cx, start[1] - cy
    scale = max(abs(dx) / (box[2] / 2), abs(dy) / (box[3] / 2))
    if scale <= 1.0:
        raise ItemRefused("the arrow starts inside the element")
    return start, (cx + dx / scale, cy + dy / scale)


def _corners(points: Stroke) -> Rect:
    (ax, ay), (bx, by) = points
    if abs(ax - bx) < 4.0 or abs(ay - by) < 4.0:
        raise ItemRefused("the two corners are too close")
    return (min(ax, bx), min(ay, by), abs(ax - bx), abs(ay - by))


def _loop(rect: Rect, power: float) -> Stroke:
    """An ellipse (*power* 2) or a rounder box (4) in *rect*, past its own start."""
    cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    out = []
    steps = 72
    for i in range(steps + 6):
        angle = -2.3 + 2 * math.pi * i / steps
        # The hand comes back a little outside where it began.
        grow = 1.0 + 0.03 * i / steps
        c, s = math.cos(angle), math.sin(angle)
        x = math.copysign(abs(c) ** (2 / power), c)
        y = math.copysign(abs(s) ** (2 / power), s)
        out.append((cx + x * grow * rect[2] / 2, cy + y * grow * rect[3] / 2))
    return tuple(out)


def _box(rect: Rect) -> Stroke:
    left, top, wide, high = rect
    right, bottom = left + wide, top + high
    lean = min(3.0, wide * 0.02, high * 0.02)
    return (
        (left, top + lean),
        (right, top),
        (right - lean, bottom),
        (left + lean, bottom - lean),
        (left, top - lean),
        (left + min(14.0, wide / 4), top - lean),
    )


def _smooth(points: Stroke) -> Stroke:
    """A curve through *points* (Catmull-Rom), with its sharp corners kept."""
    ends = (points[0], *points, points[-1])
    sharp = [_turn(*ends[i - 1 : i + 2]) > CORNER_TURN for i in range(1, len(ends) - 1)]
    # Smooth for few far points, and under the child's limit for many.
    steps = min(16, 900 // len(points))
    out = [points[0]]
    for i in range(1, len(ends) - 2):
        p0, p1, p2, p3 = ends[i - 1 : i + 3]
        # The neighbour across a corner does not pull: that end of the piece runs straight.
        p0 = _mirror(p1, p2) if sharp[i - 1] else p0
        p3 = _mirror(p2, p1) if sharp[i] else p3
        for k in range(1, steps + 1):
            t = k / steps
            out.append(
                (_spline(p0[0], p1[0], p2[0], p3[0], t), _spline(p0[1], p1[1], p2[1], p3[1], t))
            )
    return tuple(out)


def _turn(a: Point, b: Point, c: Point) -> float:
    """How far a hand turns at *b* on its way from *a* to *c*, in radians."""
    turn = math.atan2(c[1] - b[1], c[0] - b[0]) - math.atan2(b[1] - a[1], b[0] - a[0])
    return abs((turn + math.pi) % (2 * math.pi) - math.pi)


def _mirror(at: Point, other: Point) -> Point:
    return (2 * at[0] - other[0], 2 * at[1] - other[1])


def _spline(a: float, b: float, c: float, d: float, t: float) -> float:
    return 0.5 * (
        2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t**3
    )


# ── text ──


def _text(
    raw: Any,
    points: Stroke,
    place: Place,
    scrub: Callable[[str], str],
    advances: Advances,
    color: str,
    size: float,
) -> Mark:
    if not isinstance(raw, str) or len(raw) > MAX_TEXT_CHARS:
        raise ItemRefused(f"text is at most {MAX_LINES} lines of {MAX_LINE_CHARS} characters")
    lines, cut = clean(raw, scrub)
    if not lines:
        raise ItemRefused("the text is empty")
    display = place.display
    glyph = size * 0.95
    indent = glyph * GHOST_ASPECT + size * 0.35
    # A little more than the letters: they begin inside the rectangle, and have an edge.
    spare = size * 0.3
    rows = _wrapped(lines, display[2] - 2 * MARGIN - indent - spare, size, advances)
    cut = cut or len(rows) > MAX_LINES
    rows = rows[:MAX_LINES]
    wide = max(width for _line, width in rows) + spare
    # The last line's deep letters reach a little below it.
    high = len(rows) * size * LINE_HEIGHT + size * 0.2
    if place.element is not None:
        x, y = _beside(place.element, indent + wide, high, display)
    else:
        x, y = points[0]
    # Moved, not cut, when it would leave its display.
    x = _clamp(x, display[0] + MARGIN, display[0] + display[2] - MARGIN - indent - wide)
    y = _clamp(y, display[1] + MARGIN, _bottom(display) - MARGIN - high)
    step = size * LINE_HEIGHT
    placed = tuple(
        TextLine(line, (x + indent, y + i * step, wide, step))
        for i, (line, _width) in enumerate(rows)
    )
    rect = (x - 2.0, y - 2.0, indent + wide + 4.0, high + 4.0)
    said = f"the text was cut to {MAX_LINES} lines" if cut else ""
    # On the first line and on the last: a banner of macOS's can hide one of them, not both.
    signed = sorted({0, len(rows) - 1})
    strokes = tuple(s for i in signed for s in ghost(x, y + i * step + size * 0.4, glyph))
    near = (place.element,) if place.element is not None else ()
    return Mark(KIND_TEXT, strokes, placed, color, max(1.6, size * 0.07), size, rect, said, near)


def _wrapped(
    lines: Sequence[str], room: float, size: float, advances: Advances
) -> list[tuple[str, float]]:
    """*lines* broken to fit *room*, each with its width."""
    out: list[tuple[str, float]] = []
    for line in lines:
        at = advances(line, size)

        def width(begin: int, end: int) -> float:
            return at[begin + len(line[begin:end].rstrip())] - at[begin]

        begin = 0
        for start, end in _words(line):
            if width(begin, end) > room and start > begin:
                out.append((line[begin:start].rstrip(), width(begin, start)))
                begin = start
            while width(begin, end) > room:  # one word longer than the display
                fits = [k for k in range(begin + 1, end) if width(begin, k) <= room]
                stop = fits[-1] if fits else begin + 1
                out.append((line[begin:stop].rstrip(), width(begin, stop)))
                begin = stop
        out.append((line[begin:], width(begin, len(line))))
    return out


def _words(line: str) -> list[tuple[int, int]]:
    """The spans of *line* between the places where it may break: after a space, and on
    either side of a wide character."""
    breaks = [
        i
        for i in range(1, len(line))
        if line[i - 1] == " " or (_wide(line[i]) or _wide(line[i - 1])) and not _joins(line[i])
    ]
    return list(zip([0, *breaks], [*breaks, len(line)]))


def _wide(char: str) -> bool:
    return unicodedata.east_asian_width(char) in ("W", "F")


def _joins(char: str) -> bool:
    return unicodedata.category(char).startswith("M")


def _beside(element: Rect, wide: float, high: float, display: Rect) -> Point:
    """Right of the element, else left of it, else under it, else over it."""
    gap = 16.0
    x, y, w, h = element
    middle = y + h / 2 - high / 2
    if x + w + gap + wide <= display[0] + display[2] - MARGIN:
        return x + w + gap, middle
    if x - gap - wide >= display[0] + MARGIN:
        return x - gap - wide, middle
    if y + h + gap + high <= _bottom(display) - MARGIN:
        return x, y + h + gap
    return x, y - gap - high


# ── rectangles ──


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))


def _bottom(rect: Rect) -> float:
    return rect[1] + rect[3]


def _padded(rect: Rect, pad: float) -> Rect:
    return (rect[0] - pad, rect[1] - pad, rect[2] + 2 * pad, rect[3] + 2 * pad)


def _inside(rect: Rect, point: Point) -> Point:
    return (
        _clamp(point[0], rect[0] + 3.0, rect[0] + rect[2] - 3.0),
        _clamp(point[1], rect[1] + 3.0, _bottom(rect) - 3.0),
    )


def _around(strokes: Sequence[Stroke], pad: float) -> Rect:
    xs = [x for stroke in strokes for x, _y in stroke]
    ys = [y for stroke in strokes for _x, y in stroke]
    return _padded((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)), pad)
