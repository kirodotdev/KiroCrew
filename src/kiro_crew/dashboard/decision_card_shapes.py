"""The shapes a decision card's SVG may hold: a short list, and nothing off it.

A few hundred bytes of SVG can ask for so much drawing that the tab stops answering: copies of
copies, a filter whose steps read each other, a million dashes on one line. No frame helps
everywhere, since WebKit draws a locked frame in the dashboard's own process. So a drawing holds
only plain shapes, gradients, a limited number of dashes, and one pattern of one box or line
(:func:`shapes_fault`). A reference never leads to a second one, so within a drawing there is no
chain to follow. This bounds one drawing. A page that repeats one many times, or whose own CSS
asks for much, is slow in its frame.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser

DEPTH_MAX = 100
#: The most see-through shapes and groups in one drawing, each of which may be drawn on a sheet
#: of its own; the most dashes.
SHEETS_MAX = 60
DASHES_MAX = 20_000
#: The least that a pattern's tile measures each way, so that few of them fill a card.
TILE_MIN = 8
#: What a pattern may say: nothing that resizes its tile, or what is in it.
_TILE_ATTRIBUTES = frozenset({"id", "width", "height", "patternunits"})

_PLAIN = frozenset("path rect circle ellipse line polyline polygon".split())
_GRADIENTS = frozenset({"lineargradient", "radialgradient"})
#: Every element, in lower case.
SHAPE_ELEMENTS = (
    _PLAIN | _GRADIENTS | frozenset("svg g defs pattern title desc text tspan stop".split())
)
#: What to do without an element that a Bot is likely to reach for.
_INSTEAD = {
    "use": "write the shape again where you need it",
    "symbol": "write the shape again where you need it",
    "marker": "draw the arrowhead as a small path",
    "mask": "use a gradient with stop-opacity",
    "clippath": "draw the shape as it looks when cut",
    "textpath": "set the words straight",
    "style": "write fill and stroke on the shape",
    "filter": "for a shadow, lay a few pale shapes over one another",
}


def instead_of(tag: str) -> str:
    """What to do without the element *tag*, in brackets, or nothing."""
    words = _INSTEAD.get("filter" if tag.startswith("fe") else tag)
    return f" ({words})" if words else ""


#: Every attribute, in lower case.
_ATTRIBUTES = frozenset(
    "id class role aria-label aria-hidden aria-labelledby lang version xmlns viewbox "
    "preserveaspectratio width height x y cx cy r rx ry x1 y1 x2 y2 d points transform "
    "fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-linecap "
    "stroke-linejoin stroke-miterlimit stroke-dasharray stroke-dashoffset opacity color display visibility "
    "paint-order shape-rendering text-rendering "
    "dx dy font-family font-size font-weight font-style font-variant letter-spacing "
    "word-spacing text-anchor text-decoration dominant-baseline alignment-baseline "
    "baseline-shift offset stop-color stop-opacity gradientunits gradienttransform "
    "spreadmethod fx fy fr patternunits".split()
)
#: Attributes that name no shape. A page's own check reads a ``style``.
_WORDS = frozenset({"id", "class", "aria-label", "aria-labelledby", "style"})
#: The attributes that may name another element, and what they may name.
_PAINTS = ("fill", "stroke")
_MAY_NAME = _GRADIENTS | {"pattern"}
#: A reference is written one way, to an id of plain ASCII, so there is nothing for a browser to
#: decode. A paint may say what to use when it is missing.
_URL = re.compile(
    r"\s*url\((['\"]?)#([A-Za-z_][A-Za-z0-9_.-]*)\1\)\s*(?:[A-Za-z]+|#[0-9A-Fa-f]+)?\s*"
)
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?", re.ASCII | re.I)
#: Where the numbers that say how long an outline is stand.
_OUTLINE = frozenset("d points x y width height r rx ry cx cy x1 y1 x2 y2".split())


@dataclass
class Node:
    """One element of a drawing."""

    tag: str
    attrs: list[tuple[str, str]]
    children: list[Node] = field(default_factory=list)


class _Drawings(HTMLParser):
    """The ``<svg>`` elements of an HTML page. Only a drawing whose elements close in order is
    read the same way by every parser, so any other one is a fault."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[Node] = []
        self.open: list[Node] = []
        self.fault: str | None = None

    def _wrong(self, what: str) -> None:
        self.fault = self.fault or what

    def _add(self, tag: str, attrs: list[tuple[str, str | None]]) -> Node | None:
        if not self.open and tag != "svg":
            return None
        if self.open and self.open[-1].tag in ("title", "desc"):
            self._wrong(f"an element inside a <{self.open[-1].tag}>")
        node = Node(tag, [(name.lower(), value or "") for name, value in attrs])
        (self.open[-1].children if self.open else self.found).append(node)
        return node

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = self._add(tag, attrs)
        if node is None:
            return
        if len(self.open) >= DEPTH_MAX:
            self._wrong(f"more than {DEPTH_MAX} elements inside one another")
            return
        self.open.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._add(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if not self.open:
            return
        if self.open[-1].tag != tag:
            self._wrong(f"an <svg> whose elements do not close in order (</{tag}>)")
        self.open.pop()


def page_drawings(html: str) -> tuple[list[Node], str | None]:
    """Every ``<svg>`` in *html*, and why they cannot be read, if so."""
    reader = _Drawings()
    reader.feed(html)
    reader.close()
    if reader.open:
        reader._wrong(f"a <{reader.open[-1].tag}> that is not closed")
    return reader.found, reader.fault


def _numbers(value: str) -> list[float] | None:
    """The plain numbers in *value*, or None when it holds anything else."""
    parts = re.split(r"[\s,]+", value.strip())
    if not all(_NUMBER.fullmatch(part) for part in parts):
        return None
    return [float(part) for part in parts]


def _path_length(outline: str) -> float | None:
    """The most that a path of capital letters can measure, or None for any other path. A curve
    is never longer than the lines through its control points."""
    if not re.fullmatch(r"\s*M[MLHVCQZ\d\s,.eE+-]*", outline, re.ASCII):
        return None
    x = y = start_x = start_y = length = 0.0
    for letter, rest in re.findall(r"([MLHVCQZ])([^MLHVCQZ]*)", outline):
        numbers = [float(found) for found in _NUMBER.findall(rest)]
        if letter == "H":
            points = [(number, y) for number in numbers]
        elif letter == "V":
            points = [(x, number) for number in numbers]
        elif letter == "Z":
            points = [(start_x, start_y)]
        else:
            points = list(zip(numbers[::2], numbers[1::2]))
        if letter == "M" and points:
            x, y = (start_x, start_y) = points[0]
        for to_x, to_y in points:
            length += math.hypot(to_x - x, to_y - y)
            x, y = to_x, to_y
    return length


def _length(node: Node, held: Mapping[str, str]) -> tuple[float, str | None]:
    """The most that the outline of *node* can measure, or why that cannot be told."""
    if node.tag == "path":
        length = _path_length(held.get("d", "M0 0"))
        if length is None:
            return 0, "a dashed <path> with other letters than M L H V C Q Z (write those capitals)"
        return length, None
    at: dict[str, float] = {}
    for name, value in node.attrs:
        if name in _OUTLINE and name != "points":
            plain = _numbers(value)
            if plain is None or len(plain) != 1:
                return 0, f"{name} {value[:40]!r} on a dashed <{node.tag}> (write a plain number)"
            at[name] = abs(plain[0])
    if node.tag in ("polyline", "polygon"):
        length = _path_length(f"M{held.get('points', '')}")
        if length is None:
            return 0, f"points on a dashed <{node.tag}> that are no plain numbers"
        # The line back to the first point is at most as long as all the others together.
        return 2 * length, None
    # A line, a box, and a circle or an ellipse, whose turn is under 7 of its radius.
    sides = sum(at.get(name, 0) for name in ("x1", "x2", "y1", "y2"))
    box = 2 * (at.get("width", 0) + at.get("height", 0))
    return sides + box + 7 * max(at.get(name, 0) for name in ("r", "rx", "ry")), None


def _dashes(node: Node, held: Mapping[str, str]) -> tuple[float, str | None]:
    """The most dashes *node* can have, each of which costs as much as a line, and why they
    cannot be counted, if so."""
    dashes = held["stroke-dasharray"]
    if node.tag not in _PLAIN:
        return 0, f"stroke-dasharray on a <{node.tag}> (put it on the shape)"
    sizes = _numbers(dashes)
    if sizes is None or min(sizes) < 0 or sum(sizes) <= 0:
        return 0, f"stroke-dasharray {dashes[:40]!r} (write plain numbers)"
    length, fault = _length(node, held)
    return length * len(sizes) / sum(sizes), fault


def _pattern_fault(node: Node, held: Mapping[str, str]) -> str | None:
    """Why the pattern *node* is more than one box or line, over and over."""
    if other := next((name for name in held if name not in _TILE_ATTRIBUTES), None):
        return f"{other} on a <pattern> (leave only id, width, height and patternUnits)"
    if held.get("patternunits") != "userSpaceOnUse":
        return 'a <pattern> without patternUnits="userSpaceOnUse" (add it)'
    for name in ("width", "height"):
        size = _numbers(held.get(name, ""))
        if size is None or len(size) != 1 or not size[0] >= TILE_MIN:
            return f"a <pattern> with {name} {held.get(name, '')[:40]!r} (write {TILE_MIN} or more)"
    if len(node.children) != 1 or node.children[0].tag not in ("rect", "line"):
        return (
            "a <pattern> of something else than one <rect> or one <line> (for a grid, leave the "
            "pattern out and write all lines as one <path>: M0 20H420M0 40H420M20 0V300M40 0V300)"
        )
    for name, value in node.children[0].attrs:
        if name == "stroke-dasharray" or "url(" in value.lower():
            return f"{name} on a shape inside a <pattern> (give it a plain colour)"
    return None


def _patterns(node: Node, by_id: Mapping[str, Sequence[Node]]) -> tuple[int, str | None]:
    """How many times *node* names a pattern, and why one of its attributes may not stand."""
    count = 0
    for name, value in node.attrs:
        if name in _WORDS or ("\\" not in value and "url(" not in value.lower()):
            continue
        found = _URL.fullmatch(value)
        if found is None or name not in _PAINTS:
            return 0, f"{name} {value[:40]!r} (write url(#id), and no backslash)"
        wanted = found[2]
        if wanted not in by_id:
            return 0, f"{name} that names #{wanted[:40]}, which is not in the drawing"
        for target in by_id[wanted]:
            if target.tag not in _MAY_NAME:
                return 0, f"{name} that names #{wanted[:40]}, which is a <{target.tag}>"
            if target.tag == "pattern" and node.tag not in _PLAIN:
                # A group hands its paint down to every shape in it.
                return 0, f"a pattern as the {name} of a <{node.tag}> (put it on the shape)"
        count += any(target.tag == "pattern" for target in by_id[wanted])
    return count, None


def _shape_fault(node: Node, also: frozenset[str]) -> str | None:
    if node.tag not in SHAPE_ELEMENTS | also:
        return f"<{node.tag}> inside an <svg>{instead_of(node.tag)}"
    names = [name for name, _ in node.attrs]
    for name in names:
        if name not in _ATTRIBUTES | also and not name.startswith("xmlns:"):
            return f"{name} on a <{node.tag}>, which a drawing may not use"
    if len(set(names)) < len(names):
        return f"an attribute twice on a <{node.tag}>"
    if any(child.tag == "svg" for child in node.children):
        return "an <svg> inside another (use a <g>)"
    if node.tag in _PLAIN | {"stop"}:
        inside = next((c.tag for c in node.children if c.tag not in ("title", "desc")), None)
        return f"<{inside}> inside a <{node.tag}>" if inside else None
    return None


def shapes_fault(
    roots: Iterable[Node], in_css: Sequence[str] = (), also: frozenset[str] = frozenset()
) -> str | None:
    """Why the drawing *roots* holds more than plain shapes, or None.

    *in_css* holds the ids that the page's styles name with ``url(#id)``: a style reaches any
    number of shapes, so it may name gradients only. *also* names what else this drawing may
    hold: a page's has ``style`` elements and attributes.
    """
    everything: list[Node] = []
    stack = list(roots)
    by_id: dict[str, list[Node]] = {}
    while stack:
        node = stack.pop()
        everything.append(node)
        stack += node.children
        for name, value in node.attrs:
            if name == "id":
                by_id.setdefault(value, []).append(node)
    sheets = patterns = 0
    dashes = 0.0
    for node in everything:
        held = dict(node.attrs)
        fault = _shape_fault(node, also)
        if fault is None:
            named, fault = _patterns(node, by_id)
            patterns += named
        if fault is None and node.tag == "pattern":
            fault = _pattern_fault(node, held)
        if fault is None and held.get("stroke-dasharray", "none").strip() != "none":
            added, fault = _dashes(node, held)
            dashes += added
        if fault is not None:
            return fault
        sheets += "opacity" in held
    for name in in_css:
        if name not in by_id:
            return f"url(#{name[:40]}) in its CSS, which is not in the drawing"
        if any(target.tag not in _GRADIENTS for target in by_id[name]):
            return f"url(#{name[:40]}) in its CSS (a style names gradients; put it on the shape)"
    if sheets > SHEETS_MAX:
        return (
            f"{sheets} uses of opacity; the limit is {SHEETS_MAX}. Use fill-opacity and "
            "stroke-opacity, or a lighter colour"
        )
    if patterns > 1:
        return f"{patterns} uses of a pattern; the limit is 1 (draw the lines as one path)"
    if not dashes <= DASHES_MAX:
        return "too many dashes (dash fewer or shorter lines, or make each dash longer)"
    return None
