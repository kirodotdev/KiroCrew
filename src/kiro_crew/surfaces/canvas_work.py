"""How a Work board sizes and dresses its pieces: type scale, badges, line weights.

A Work board is a board in the ``diagram`` mode
(:func:`kiro_crew.surfaces.canvas_diagram.is_diagram_board`); the person sees it named
Work. Nothing here applies to a whiteboard or a thinking board, which refuse the fields
this module adds.

* Text is measured as if it were set in a monospaced face: every character advances
  :data:`ADVANCE` of the text size (more for big text and for spaced capitals). The
  board draws its own face, which is narrower, so a box sized this way always holds its
  text, and every board lays out alike whatever the theme.
* Text roles follow a nine-step scale (:data:`TYPE_SCALE`), from a 64 figure down to an
  11 eyebrow in spaced capitals.
* A text can carry a ``badge``: a coloured plate behind it, round when it is a short
  number (a step marker).
* A line can be ``medium`` or ``thick`` for the main path, and ``dotted`` for what is
  weaker still than dashed.
* Nodes, stickies and pages take this board's own default sizes.

:func:`prepare` turns a step's fields into what the step engine writes; a field it
does not take on this board is refused.
"""

from __future__ import annotations

import math
from typing import Any

#: The grid every size lands on.
GRID = 8
#: How far one character advances, as a share of the text size; text 24 and bigger
#: takes :data:`DISPLAY_TRACK` more, and spaced capitals advance :data:`CAPS_ADVANCE`.
ADVANCE = 7 / 11
DISPLAY_TRACK = 0.08
DISPLAY_FROM = 24
CAPS_ADVANCE = 0.82
LINE_HEIGHT = 1.3

#: The text roles: (size, bold, muted, spaced capitals).
TYPE_SCALE: dict[str, tuple[int, bool, bool, bool]] = {
    "number": (64, True, False, False),
    "display": (48, True, False, False),
    "title": (32, True, False, False),
    "heading": (24, True, False, False),
    "subheading": (18, True, False, False),
    "lead": (16, False, False, False),
    "body": (14, False, False, False),
    "caption": (12, False, True, False),
    "eyebrow": (11, True, True, True),
}
#: Other names for the roles, including the ones other modes use.
ROLE_ALIASES: dict[str, str] = {
    "subtitle": "lead",
    "note": "caption",
    "h1": "title",
    "h2": "heading",
    "h3": "subheading",
    "stat": "number",
    "metric": "number",
    "kpi": "number",
    "label": "eyebrow",
    "kicker": "eyebrow",
    "overline": "eyebrow",
}
#: A free text's width bounds.
TEXT_MIN_W, TEXT_MAX_W = 120, 960
#: Muted text's colour.
MUTED = "dark"

#: A node's text size, its width bounds and step, and its room round the label.
NODE_TEXT = 14
NODE_MIN_W, NODE_MAX_W, NODE_W_STEP = 160, 256, 16
NODE_PAD_X, NODE_PAD_Y, NODE_MIN_H = 20, 20, 64

#: A sticky: its width, text size, line height, padding and least height.
STICKY_W, STICKY_TEXT, STICKY_LINE, STICKY_PAD, STICKY_MIN_H = 224, 13, 1.45, 16, 112
#: A page's width when the step gives none.
PAGE_W = 560

#: Line weights beyond the default thin one.
WEIGHTS = ("thin", "medium", "thick")

#: A frame's title and subtitle sizes, and the band they take inside its top: a frame
#: on the board itself, and one inside another frame. workLook.ts draws the same.
FRAME_TITLE = {False: 32, True: 24}
FRAME_SUBTITLE = {False: 15, True: 13}
FRAME_BAND = {False: 72, True: 56}
FRAME_BAND_SUBTITLE = {False: 96, True: 80}
#: The room either side of a frame's title.
FRAME_TITLE_PAD = 24


class WorkError(ValueError):
    """A step field this board does not take, or a value it refuses, and why."""


def _up(v: float) -> int:
    return max(GRID, int(math.ceil(v / GRID) * GRID))


def advance(px: float, caps: bool = False) -> float:
    """How far one character of text at *px* advances."""
    if caps:
        return px * CAPS_ADVANCE
    return px * (ADVANCE + (DISPLAY_TRACK if px >= DISPLAY_FROM else 0.0))


def text_width(line: str, px: float, caps: bool = False) -> float:
    """The width of one line of *line* at *px*."""
    return len(line) * advance(px, caps)


def _pieces(word: str, room: int) -> list[str]:
    """A word too long for a line, cut into pieces, after a natural break if one leaves
    at least a third of the line used, else evenly."""
    out: list[str] = []
    while len(word) > room:
        cut = max((word.rfind(c, room // 3, room) for c in "/-_.:,"), default=-1)
        at = cut + 1 if cut >= 0 else room
        out.append(word[:at])
        word = word[at:]
    return [*out, word] if word else out


def lines(text: str, px: float, width: float, caps: bool = False) -> list[str]:
    """*text* wrapped to *width* at *px*: words filled greedily, long words cut."""
    room = max(1, int(width // advance(px, caps)))
    out: list[str] = []
    for para in (text or "").split("\n"):
        line = ""
        for word in para.split():
            for piece in _pieces(word, room):
                if not line:
                    line = piece
                elif len(line) + 1 + len(piece) <= room:
                    line += " " + piece
                else:
                    out.append(line)
                    line = piece
        out.append(line)
    return out or [""]


def role_of(role: str) -> str | None:
    """The scale's name for *role*, or None when it is not a text role."""
    name = ROLE_ALIASES.get(role, role)
    return name if name in TYPE_SCALE else None


def role_box(role: str, text: str) -> tuple[int, int]:
    """A text role's size for *text*: its longest line plus 16, on the grid, within the
    text width bounds, and as tall as its wrapped lines."""
    px, _bold, _muted, caps = TYPE_SCALE[role]
    longest = max(text_width(p, px, caps) for p in (text or " ").split("\n"))
    w = min(TEXT_MAX_W, max(TEXT_MIN_W, _up(longest + 16)))
    n = len(lines(text, px, w - 16, caps))
    return w, max(24, _up(n * px * LINE_HEIGHT + 8))


def node_size(label: str) -> tuple[int, int]:
    """A node's size for *label*: its longest line plus 40, in steps of 16, within the
    node width bounds, and as tall as its wrapped lines with room, at least 64."""
    longest = max(text_width(p, NODE_TEXT) for p in (label or " ").split("\n"))
    step = NODE_W_STEP
    w = min(NODE_MAX_W, max(NODE_MIN_W, math.ceil((longest + 2 * NODE_PAD_X) / step) * step))
    n = len(lines(label, NODE_TEXT, w - 32))
    return int(w), max(NODE_MIN_H, _up(n * NODE_TEXT * LINE_HEIGHT + NODE_PAD_Y))


def sticky_size(text: str) -> tuple[int, int]:
    """A sticky's size for *text*: the sticky width, as tall as its lines, at least 112.
    A first line that ends where a heading would (a short line, then more) gets room."""
    room = STICKY_W - 2 * STICKY_PAD
    n = len(lines(text, STICKY_TEXT, room))
    heading = 6 if "\n" in (text or "") else 0
    h = n * STICKY_TEXT * STICKY_LINE + 2 * STICKY_PAD + heading
    return STICKY_W, max(STICKY_MIN_H, _up(h))


def badge_box(text: str, px: float) -> tuple[int, int]:
    """A badge's size: it hugs its text, at least as wide as tall; a short number is
    a circle."""
    h = _up(px * LINE_HEIGHT + 8)
    if text.strip().isdigit() and len(text.strip()) <= 2:
        return h, h
    wide = text_width(text, px) + (0.08 * px * len(text) if px >= DISPLAY_FROM else 0)
    return max(h, _up(wide + 16)), h


def _badge(step: dict[str, Any], colors: frozenset[str]) -> str:
    value = step["badge"]
    if value in ("ink", "black", "dark"):
        return "dark"
    if not isinstance(value, str) or value not in colors:
        raise WorkError(f"badge is dark, or one of {', '.join(sorted(colors))}")
    return value


def prepare(op: str, step: dict[str, Any], work: bool, colors: frozenset[str]) -> dict[str, Any]:
    """*step* as the step engine takes it on this board.

    On a Work board an ``add`` gets the board's sizes and type, and its ``badge``; a
    ``connect`` its ``weight`` and ``dotted``. The fields go to the new shape or line
    under ``_extra``. Any other board refuses these fields.
    """
    own = {"badge"} if op == "add" else {"weight", "dotted"} if op == "connect" else set()
    asked = own & set(step)
    if not work:
        if asked:
            raise WorkError(f"{', '.join(sorted(asked))} is for a board in Work mode")
        return step
    if op == "add":
        return _add(step, colors)
    if op == "connect":
        return _connect(step)
    return step


def _add(step: dict[str, Any], colors: frozenset[str]) -> dict[str, Any]:
    out = dict(step)
    extra: dict[str, Any] = {}
    text = str(step.get("text") or "")
    # A shape drawn like another, or a stamp on a card, takes its size from that.
    sized = bool({"w", "h", "like", "on"} & set(step))
    role = role_of(str(step["role"])) if isinstance(step.get("role"), str) else None
    if role is not None:
        px, bold, muted, caps = TYPE_SCALE[role]
        out.pop("role")
        out.setdefault("kind", "text")
        if not sized:
            out["w"], out["h"] = role_box(role, text)
        out["bold"] = out.get("bold", bold)
        if "size" not in step:
            out["_px"] = px
        if muted and "color" not in step and "badge" not in step:
            out["color"] = MUTED
        if caps:
            extra["caps"] = True
    if "badge" in step:
        if out.get("kind", "sticky") != "text":
            raise WorkError("badge sits behind a text: give it a role or kind text")
        extra["badge"] = _badge(step, colors)
        out.pop("badge")
        size = float(out.get("_px", TYPE_SCALE["body"][0]))
        out.setdefault("_px", int(size))
        if not sized:
            out["w"], out["h"] = badge_box(text, size)
    if step.get("type") == "page" and "w" not in step:
        out["w"] = PAGE_W
    if "type" not in step and out.get("kind", "sticky") == "sticky" and not sized:
        out["w"], out["h"] = sticky_size(text)
        if "size" not in step:
            out["_px"] = STICKY_TEXT
    if extra:
        out["_extra"] = {**(out.get("_extra") or {}), **extra}
    return out


def _connect(step: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in step.items() if k not in ("weight", "dotted")}
    extra: dict[str, Any] = {}
    weight = step.get("weight")
    if weight is not None:
        if weight not in WEIGHTS:
            raise WorkError(f"weight is one of {', '.join(WEIGHTS)}")
        if weight != "thin":
            extra["weight"] = weight
    dotted = step.get("dotted")
    if dotted is not None:
        if not isinstance(dotted, bool):
            raise WorkError("dotted is true or false")
        if dotted:
            extra["dotted"] = True
    if extra:
        out["_extra"] = extra
    return out


def frame_band(subtitle: bool, nested: bool = False) -> int:
    """The band a Work frame's heading takes inside its top."""
    return (FRAME_BAND_SUBTITLE if subtitle else FRAME_BAND)[nested]


def frame_title_width(label: str, nested: bool = False) -> float:
    """The width a Work frame needs for its title, with room either side."""
    return text_width(label, FRAME_TITLE[nested]) + 2 * FRAME_TITLE_PAD


def frame_head(label: str, subtitle: bool, work: bool) -> tuple[float, float]:
    """A new frame's heading band and title width; on a Work board, as a frame on the
    board itself, the bigger of the two sizes, which a frame inside another frame is
    fitted down from by the board's cleanup."""
    from kiro_crew.surfaces import canvas_diagram as D

    if not work:
        band = D.FRAME_BAND_SUBTITLE if subtitle else D.FRAME_BAND
        return float(band), len(label) * 14 * 0.62 + 2 * D.FRAME_PAD
    return float(frame_band(subtitle)), frame_title_width(label)


def scale_sizes() -> set[int]:
    """Every text size a Work board sets: the roles', the nodes' and the stickies'."""
    return {px for px, *_rest in TYPE_SCALE.values()} | {NODE_TEXT, STICKY_TEXT}


def role_for_size() -> dict[int, str]:
    """The role each size of the scale stands for, for telling the agent which to use."""
    out = {px: role for role, (px, *_rest) in TYPE_SCALE.items()}
    out.setdefault(NODE_TEXT, "node text")
    out.setdefault(STICKY_TEXT, "sticky text")
    return out
