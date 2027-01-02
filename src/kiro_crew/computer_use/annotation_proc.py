"""The process the desktop agent's drawings are on. macOS only, run as ``python -m``.

    python -m kiro_crew.computer_use.annotation_proc

It reads one JSON command a line on stdin, shows exactly the items of the last scene, and
answers each command with :data:`DRAWN_LINE`, how many items it made of the scene and whether
they are in sight. The
gateway decides everything else (:mod:`.annotation`, :mod:`.desktop_agent.drawing`): what
may be drawn, where, for how long, and when it is hidden.

**The windows.** One per display: borderless, clear, on every Space, and never key or main.
``setIgnoresMouseEvents:`` lets every click through to what is below, and the process reads
no input at all. ``setSharingType: 0`` keeps the drawing out of the older kind of capture; a
ScreenCaptureKit client on a newer macOS that takes the whole display can still show it. The
agent's own screenshot is one window's buffer, which this is never in. The level is
:data:`WINDOW_LEVEL`: over application windows, and under the desktop agent's own panel,
menus, the menu bar, the Dock, notifications and the alerts macOS shows over other apps,
so those always lie over a drawing.

**What it draws.** ``CAShapeLayer`` strokes with no fill, and ``CATextLayer`` text from a
plain string. The gateway asks this process how wide each text is (``measure``) before it
places it, so a text is as wide as its rectangle says. New items appear stroke by stroke,
as a hand draws, unless the person asked macOS to reduce motion. An item both scenes have
is left as it is; one that moved, or comes back, is there at once.

**When it stops by itself.** An item can carry its end, by the clock every process of a Mac
shares, and goes then, also when the gateway is busy. Each scene and each ``keep`` says when the
screen was read that allowed it. :data:`STALE_SECS` after that nobody knows what stands there now,
a password field for one, so the windows are out of sight until a newer reading comes. That ends
nothing. On end of input (the gateway ended, or
nothing is left to show) and on a line over :data:`MAX_LINE_BYTES` the process closes its
windows and ends.

An item that is not exactly what the gateway sends (a number that is not finite, an unknown
colour, too many points) is dropped, and the answered count tells the gateway so.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import logging
import math
import os
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Final, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use.drawing_items import COLORS, LIGHT_COLORS
from kiro_crew.computer_use.overlay_proc import (
    CGPoint,
    CGRect,
    CGSize,
    CursorOverlayWindow,
    ObjCRuntime,
    read_commands,
)
from kiro_crew.computer_use.types import (
    NS_ACTIVATION_POLICY_ACCESSORY,
    NS_BACKING_STORE_BUFFERED,
    NS_COLLECTION_BEHAVIOR,
    NS_WINDOW_SHARING_NONE,
    NS_WINDOW_STYLE_BORDERLESS,
    OVERLAY_CMD_KEY,
    OVERLAY_READY_LINE,
)

logger = logging.getLogger(__name__)

CMD_SCENE: Final = "scene"
CMD_KEEP: Final = "keep"
CMD_MEASURE: Final = "measure"
DRAWN_LINE: Final = "KIROCREW_DRAWN"
MEASURED_LINE: Final = "KIROCREW_MEASURED"

#: Over normal windows (0) and under every floating one (3): the panel is one of those.
WINDOW_LEVEL: Final = 2
#: Also over an app that fills the screen (``fullScreenAuxiliary``).
COLLECTION_BEHAVIOR: Final = NS_COLLECTION_BEHAVIOR | 256

#: How old the reading of the screen may be on which something is in sight.
STALE_SECS: Final = 2.0
MAX_LINE_BYTES: Final = 1_000_000
MAX_DISPLAYS: Final = 16
MAX_ITEMS: Final = 80
MAX_STROKES: Final = 6
MAX_POINTS: Final = 1000
MAX_LINES: Final = 3
MAX_TEXT: Final = 200
#: The lines of text one ``measure`` asks for: three of each item of a call.
MAX_MEASURED: Final = 72
MAX_COORD: Final = 100_000.0

#: How fast a hand draws: points a second, and the shortest and longest stroke.
STROKE_SPEED: Final = 2600.0
STROKE_SECS: Final = (0.12, 0.7)
#: How fast a line of text appears, in points a second.
TEXT_SPEED: Final = 900.0
#: A scene's new items are all there after this long, however many they are.
SCENE_SECS: Final = 3.0

FRAME_SECS: Final = 0.02
#: How far below its line a letter may reach, in text sizes.
DEEP: Final = 0.3
TEXT_FONT: Final = b"Noteworthy-Bold"

Rect = tuple[float, float, float, float]
Points = tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Item:
    """One item of a scene, read and checked."""

    id: str
    display: int
    strokes: tuple[Points, ...]
    lines: tuple[tuple[str, Rect], ...]
    color: str
    width: float
    size: float
    #: When it goes, by the clock every process of a Mac shares; infinite for no end.
    until: float = field(default=0.0, compare=False)
    #: Whether it is drawn as by hand: it was never on the screen.
    fresh: bool = field(default=False, compare=False)


@dataclass
class _Shown:
    layers: list[Any]
    item: Item


@dataclass
class _Window:
    frame: Rect
    window: Any
    root: Any
    scale: float = 1.0
    visible: bool = field(default=False)


# ── reading a scene ──


def read_scene(command: "dict[str, Any]") -> tuple[tuple[Rect, ...], tuple[Item, ...]]:
    """The displays and the items of a ``scene`` command, without what is not well formed."""
    raw = command.get("displays")
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_DISPLAYS:
        return (), ()
    displays = [_rect(value) for value in raw]
    if any(rect is None for rect in displays):
        return (), ()
    listed = command.get("items")
    items: dict[str, Item] = {}
    for value in listed[:MAX_ITEMS] if isinstance(listed, list) else ():
        item = _item(value, len(displays))
        if item is not None and item.id not in items:
            items[item.id] = item
    return tuple(rect for rect in displays if rect is not None), tuple(items.values())


def _item(raw: Any, displays: int) -> "Item | None":
    if not isinstance(raw, dict):
        return None
    name, display, color = raw.get("id"), raw.get("display"), raw.get("color")
    if not isinstance(name, str) or not 0 < len(name) <= 40:
        return None
    if isinstance(display, bool) or not isinstance(display, int) or not 0 <= display < displays:
        return None
    if not isinstance(color, str) or color not in COLORS:
        return None
    numbers = [_number(raw.get(key), 200.0) for key in ("width", "size")]
    # A null says that it has no end; one that is left out is a fault.
    ends = raw.get("until", "")
    until = math.inf if ends is None else _number(ends, math.inf)
    fresh = raw.get("fresh") is True
    strokes = _strokes(raw.get("strokes"))
    lines = _lines(raw.get("lines"))
    if numbers[0] is None or numbers[1] is None or until is None:
        return None
    if strokes is None or lines is None or not (strokes or lines):
        return None
    return Item(name, display, strokes, lines, color, numbers[0], numbers[1], until, fresh)


def _number(raw: Any, most: float) -> "float | None":
    """*raw* clamped to 0..*most*, or ``None`` when it is no finite number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if isinstance(raw, float) and not math.isfinite(raw):
        return None
    return float(max(0, min(raw, most)))


def _coordinate(raw: Any) -> bool:
    return (
        not isinstance(raw, bool)
        and isinstance(raw, (int, float))
        and -MAX_COORD <= raw <= MAX_COORD
    )


def _rect(raw: Any) -> "Rect | None":
    if not isinstance(raw, list) or len(raw) != 4 or not all(_coordinate(v) for v in raw):
        return None
    x, y, width, height = (float(v) for v in raw)
    return (x, y, width, height) if width > 0 and height > 0 else None


def _strokes(raw: Any) -> "tuple[Points, ...] | None":
    if not isinstance(raw, list) or len(raw) > MAX_STROKES:
        return None
    out = []
    for stroke in raw:
        if not isinstance(stroke, list) or not 2 <= len(stroke) <= MAX_POINTS:
            return None
        for pair in stroke:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not all(_coordinate(v) for v in pair)
            ):
                return None
        out.append(tuple((float(x), float(y)) for x, y in stroke))
    return tuple(out)


def _lines(raw: Any) -> "tuple[tuple[str, Rect], ...] | None":
    if not isinstance(raw, list) or len(raw) > MAX_LINES:
        return None
    out = []
    for line in raw:
        if not isinstance(line, list) or len(line) != 2 or not isinstance(line[0], str):
            return None
        rect = _rect(line[1])
        # A NUL would end the C string early, and the gateway sends none.
        if rect is None or not 0 < len(line[0]) <= MAX_TEXT or "\x00" in line[0]:
            return None
        out.append((line[0], rect))
    return tuple(out)


def schedule(items: Sequence[Item], now: float) -> "list[list[tuple[float, float]]]":
    """For each item, each part's ``(start, length)`` in seconds: its strokes, then its lines,
    so the ghost that signs a text is there before the text.

    One after the other, in order, the whole of it within :data:`SCENE_SECS` and within half
    of the shortest time an item has from *now*, so each item is there for a while.
    """
    lengths: list[list[float]] = []
    for item in items:
        parts = [_clamped(_length(s) / STROKE_SPEED) for s in item.strokes]
        lengths.append(parts + [_clamped(rect[2] / TEXT_SPEED) for _text, rect in item.lines])
    total = sum(sum(parts) for parts in lengths)
    within = min([SCENE_SECS, *(max(0.0, item.until - now) / 2 for item in items)])
    squeeze = min(1.0, within / total) if total > 0 else 1.0
    out: list[list[tuple[float, float]]] = []
    at = 0.0
    for parts in lengths:
        row = []
        for part in parts:
            row.append((at, part * squeeze))
            at += part * squeeze
        out.append(row)
    return out


def _clamped(seconds: float) -> float:
    return max(STROKE_SECS[0], min(seconds, STROKE_SECS[1]))


def _length(points: Points) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))


# ── AppKit ──


class DrawingRuntime(ObjCRuntime):
    """:class:`ObjCRuntime` with what a drawing needs on top: open paths and the layer clock."""

    def __init__(self) -> None:
        super().__init__()
        quartz = ctypes.util.find_library("QuartzCore")
        if not quartz or self._cg is None:  # pragma: no cover - present on every macOS
            raise OSError("QuartzCore not found")
        self._quartz = ctypes.CDLL(quartz)
        self._quartz.CACurrentMediaTime.restype = ctypes.c_double
        self._quartz.CACurrentMediaTime.argtypes = []

    def media_time(self) -> float:
        return float(self._quartz.CACurrentMediaTime())

    def open_path(self, points: Points) -> Any:
        """A new ``CGPath`` through *points*, not closed. :meth:`release_path` drops it."""
        cg = self._cg
        assert cg is not None  # __init__ refused to start without it
        path = cg.CGPathCreateMutable()
        if not path:
            return None
        cg.CGPathMoveToPoint(path, None, *points[0])
        for x, y in points[1:]:
            cg.CGPathAddLineToPoint(path, None, x, y)
        return path


class DrawingWindows:
    """One window per display, and the layers of the items on them."""

    def __init__(self, runtime: Any, clock: Any = time.monotonic) -> None:
        self._rt = runtime
        self._clock = clock
        self._app: Any = None
        self._windows: list[_Window] = []
        self._shown: dict[str, _Shown] = {}
        #: How many items of the last scene were made, also those whose time ran out meanwhile.
        self.taken = 0
        #: When the screen was last read, and whether that was too long ago as it was last asked.
        self._read_at = 0.0
        self._stale = False

    @property
    def count(self) -> int:
        """How many items there are."""
        return len(self._shown)

    @property
    def in_sight(self) -> bool:
        """Whether they are to be seen: the reading they are on is new enough."""
        return not self._stale

    def start(self) -> bool:
        """Become an app that has no Dock icon and is never in front. ``False`` on failure."""
        try:
            self._app = self._send(self._cls("NSApplication"), "sharedApplication")
            self._send(
                self._app,
                "setActivationPolicy:",
                (ctypes.c_long, NS_ACTIVATION_POLICY_ACCESSORY),
                returns=ctypes.c_bool,
            )
            return bool(self._app)
        except Exception:
            logger.debug("drawing: AppKit unavailable", exc_info=True)
            return False

    def apply(self, command: "dict[str, Any]") -> None:
        """Do one command. A fault while drawing takes everything down."""
        kind, at = command.get(OVERLAY_CMD_KEY), _number(command.get("at"), self._clock()) or 0.0
        if kind == CMD_KEEP:
            self._read_at = at
            self.tick()
        if kind != CMD_SCENE:
            return
        pool = self._send(self._send(self._cls("NSAutoreleasePool"), "alloc"), "init")
        try:
            self._draw(*read_scene(command), at)
        except Exception:
            logger.debug("drawing: a scene failed", exc_info=True)
            self.clear()
        finally:
            self._send(pool, "drain", returns=None)

    def measure(self, command: "dict[str, Any]") -> "list[list[float]]":
        """For each ``[text, size]`` of ``texts``, where each character begins and the text
        ends, set as it is drawn: the same font, and the same stand-in for a character that
        font lacks. An answer shorter than the question says that one could not be measured."""
        texts = command.get("texts")
        out: list[list[float]] = []
        pool = self._send(self._send(self._cls("NSAutoreleasePool"), "alloc"), "init")
        try:
            black = self._color((0.0, 0.0, 0.0))
            for text, size in texts[:MAX_MEASURED] if isinstance(texts, list) else ():
                self.tick()
                if not isinstance(text, str) or len(text) > MAX_TEXT or "\x00" in text:
                    break
                points = _number(size, 200.0)
                if not points:
                    break
                row = [0.0]
                for end in range(1, len(text) + 1):
                    styled = self._styled(text[:end], points, black, 0.0)
                    width = float(self._send(styled, "size", returns=CGSize).width)
                    row.append(round(max(row[-1], width), 1))
                out.append(row)
        except Exception:
            logger.debug("drawing: a text was not measured", exc_info=True)
        finally:
            self._send(pool, "drain", returns=None)
        return out

    def tick(self) -> None:
        """Take each item down at its end, and all out of sight on an old reading."""
        now = self._clock()
        was, self._stale = self._stale, now - self._read_at > STALE_SECS
        over = [name for name, shown in self._shown.items() if now >= shown.item.until]
        for name in over:
            self._remove(name)
        if over or was != self._stale:
            self._order()

    def clear(self) -> None:
        """Take every item down. The windows go first, so nothing shows while they empty."""
        for window in self._windows:
            self._show(window, False)
        for name in list(self._shown):
            self._remove(name)
        self.taken = 0

    def close(self) -> None:
        """Take everything down and close the windows."""
        self.clear()
        windows, self._windows = self._windows, []
        for window in windows:
            try:
                self._send(window.window, "close", returns=None)
            except Exception:
                logger.debug("drawing: close failed", exc_info=True)

    def pump(self, seconds: float) -> None:
        """Run the main thread's run loop for *seconds*."""
        CursorOverlayWindow.pump(self, seconds)  # type: ignore[arg-type]

    # ── drawing ──

    def _draw(self, displays: tuple[Rect, ...], items: tuple[Item, ...], at: float) -> None:
        if [w.frame for w in self._windows] != list(displays):
            self.close()
            self._windows = [self._window(rect, displays[0][3]) for rect in displays]
        # What moves is made anew, and must not fade on the way.
        self._send(
            self._cls("CATransaction"), "setDisableActions:", (ctypes.c_bool, True), returns=None
        )
        now = self._clock()
        wanted = {item.id: item for item in items}
        for name in [n for n, shown in self._shown.items() if wanted.get(n) != shown.item]:
            self._remove(name)
        fresh = [item for item in items if item.fresh and item.id not in self._shown]
        rows = [] if self._reduce_motion() else schedule(fresh, now)
        times = {item.id: row for item, row in zip(fresh, rows)}
        for item in items:
            if item.id in self._shown:
                self._shown[item.id].item = item
                continue
            layers: list[Any] = []
            # Kept before it is filled, so a fault half way still finds its layers.
            self._shown[item.id] = _Shown(layers, item)
            self._add(item, self._windows[item.display], times.get(item.id, []), layers)
        self.taken = len(self._shown)
        # Only now: a newer reading brings nothing back that this scene is to take away.
        self._read_at = at
        self.tick()
        self._order()
        self._send(self._cls("CATransaction"), "flush", returns=None)

    def _add(
        self, item: Item, window: _Window, times: "list[tuple[float, float]]", layers: "list[Any]"
    ) -> None:
        ink = self._color(COLORS[item.color])
        light = item.color in LIGHT_COLORS
        edge = self._color((0.12, 0.12, 0.14) if light else (1.0, 1.0, 1.0))
        for index, stroke in enumerate(item.strokes):
            points = tuple(
                (x - window.frame[0], window.frame[1] + window.frame[3] - y) for x, y in stroke
            )
            when = times[index] if times else None
            for color, width in ((edge, item.width + 3.0), (ink, item.width)):
                self._hang(self._stroke(points, color, width, when, window), window, layers)
        for index, (text, rect) in enumerate(item.lines):
            holder = self._text_line(text, self._local(rect, window), item.size, ink, edge, window)
            wide = rect[2] + item.size * 1.12
            when = times[len(item.strokes) + index] if times else None
            self._reveal(holder, wide, rect[3], item.size * DEEP, when)
            self._hang(holder, window, layers)

    def _stroke(self, points: Points, color: Any, width: float, when: Any, window: _Window) -> Any:
        rt = self._rt
        shape = self._send(self._cls("CAShapeLayer"), "layer")
        path = rt.open_path(points)
        if not shape or not path:
            raise OSError("no layer or path to draw with")
        try:
            self._send(shape, "setPath:", (ctypes.c_void_p, path), returns=None)
        finally:
            rt.release_path(path)
        # No fill, ever: a drawing never hides what is below it.
        self._send(shape, "setFillColor:", (ctypes.c_void_p, None), returns=None)
        self._send(shape, "setStrokeColor:", (ctypes.c_void_p, self._cg(color)), returns=None)
        self._send(shape, "setLineWidth:", (ctypes.c_double, width), returns=None)
        for setter in ("setLineCap:", "setLineJoin:"):
            self._send(shape, setter, (ctypes.c_void_p, self._string(b"round")), returns=None)
        self._send(shape, "setContentsScale:", (ctypes.c_double, window.scale), returns=None)
        if when is not None:
            self._animate(shape, b"strokeEnd", 1.0, when)
        return shape

    def _text_line(
        self, text: str, rect: CGRect, size: float, ink: Any, edge: Any, window: _Window
    ) -> Any:
        """One line: a wide edge below, the text above."""
        holder = self._send(self._cls("CALayer"), "layer")
        self._send(holder, "setFrame:", (CGRect, rect), returns=None)
        # In from the edge, so the outline of the first letter is whole. A text layer cuts
        # what does not fit it, so it is a letter wider than the text was measured, and deeper
        # by what a letter such as j reaches down.
        room = CGSize(rect.size.width + size, rect.size.height + size * DEEP)
        inner = CGRect(CGPoint(size * 0.12, -size * DEEP), room)
        for color, stroke in ((edge, 22.0), (ink, 0.0)):
            layer = self._send(self._cls("CATextLayer"), "layer")
            if not layer:
                raise OSError("no text layer")
            styled = self._styled(text, size, color, stroke)
            self._send(layer, "setFrame:", (CGRect, inner), returns=None)
            self._send(layer, "setString:", (ctypes.c_void_p, styled), returns=None)
            self._send(layer, "setContentsScale:", (ctypes.c_double, window.scale), returns=None)
            self._send(holder, "addSublayer:", (ctypes.c_void_p, layer), returns=None)
        return holder

    def _styled(self, text: str, size: float, color: Any, stroke: float) -> Any:
        """*text* as an ``NSAttributedString``: one font, one colour, an outline or none."""
        named = self._string(TEXT_FONT)
        args = ((ctypes.c_void_p, named), (ctypes.c_double, size))
        font = self._send(self._cls("NSFont"), "fontWithName:size:", *args)
        if not font:
            font = self._send(self._cls("NSFont"), "boldSystemFontOfSize:", args[1])
        style = self._send(self._cls("NSMutableDictionary"), "dictionary")
        pairs = [(b"NSFont", font), (b"NSColor", color)]
        if stroke:
            # Percent of the size; a positive one draws the outline alone.
            pairs += [(b"NSStrokeColor", color), (b"NSStrokeWidth", self._double(stroke))]
        for key, value in pairs:
            self._send(
                style,
                "setObject:forKey:",
                (ctypes.c_void_p, value),
                (ctypes.c_void_p, self._string(key)),
                returns=None,
            )
        made = self._send(self._cls("NSAttributedString"), "alloc")
        made = self._send(
            made,
            "initWithString:attributes:",
            (ctypes.c_void_p, self._string(text.encode("utf-8", "replace"))),
            (ctypes.c_void_p, style),
        )
        return self._send(made, "autorelease")

    def _reveal(self, holder: Any, wide: float, high: float, deep: float, when: Any) -> None:
        """Show a line from its left to its right, as it would be written."""
        if when is None:
            return
        mask = self._send(self._cls("CALayer"), "layer")
        self._send(mask, "setAnchorPoint:", (CGPoint, CGPoint(0.0, 0.0)), returns=None)
        whole = CGRect(CGPoint(0.0, 0.0), CGSize(wide, high + deep))
        self._send(mask, "setBounds:", (CGRect, whole), returns=None)
        self._send(mask, "setPosition:", (CGPoint, CGPoint(0.0, -deep)), returns=None)
        # A mask reads opacity alone; this colour is never seen.
        opaque = self._cg(self._color((0.0, 0.0, 0.0)))
        self._send(mask, "setBackgroundColor:", (ctypes.c_void_p, opaque), returns=None)
        self._send(holder, "setMask:", (ctypes.c_void_p, mask), returns=None)
        self._animate(mask, b"bounds.size.width", wide, when)

    def _animate(self, layer: Any, key: bytes, end: float, when: "tuple[float, float]") -> None:
        name = self._string(key)
        move = self._send(
            self._cls("CABasicAnimation"), "animationWithKeyPath:", (ctypes.c_void_p, name)
        )
        for setter, value in (("setFromValue:", 0.0), ("setToValue:", end)):
            self._send(move, setter, (ctypes.c_void_p, self._double(value)), returns=None)
        begin = self._rt.media_time() + when[0]
        self._send(move, "setBeginTime:", (ctypes.c_double, begin), returns=None)
        self._send(move, "setDuration:", (ctypes.c_double, when[1]), returns=None)
        # Not there before its turn comes.
        backwards = self._string(b"backwards")
        self._send(move, "setFillMode:", (ctypes.c_void_p, backwards), returns=None)
        self._send(
            layer,
            "addAnimation:forKey:",
            (ctypes.c_void_p, move),
            (ctypes.c_void_p, name),
            returns=None,
        )

    def _hang(self, layer: Any, window: _Window, layers: "list[Any]") -> None:
        # Kept by us past this pool, and let go in ``_remove``.
        self._send(layer, "retain")
        layers.append(layer)
        self._send(window.root, "addSublayer:", (ctypes.c_void_p, layer), returns=None)

    def _remove(self, name: str) -> None:
        shown = self._shown.pop(name, None)
        for layer in shown.layers if shown is not None else ():
            try:
                self._send(layer, "removeFromSuperlayer", returns=None)
                self._send(layer, "release", returns=None)
            except Exception:
                logger.debug("drawing: a layer was not removed", exc_info=True)

    # ── windows ──

    def _window(self, rect: Rect, main_height: float) -> _Window:
        """A clear, click-through window over the display *rect* (top-left points)."""
        left, top, width, height = rect
        # AppKit counts from the main display's bottom left corner.
        frame = CGRect(CGPoint(left, main_height - top - height), CGSize(width, height))
        window = self._send(self._cls("NSWindow"), "alloc")
        window = self._send(
            window,
            "initWithContentRect:styleMask:backing:defer:",
            (CGRect, frame),
            (ctypes.c_ulong, NS_WINDOW_STYLE_BORDERLESS),
            (ctypes.c_ulong, NS_BACKING_STORE_BUFFERED),
            (ctypes.c_bool, False),
        )
        if not window:
            raise OSError("NSWindow allocation returned NULL")
        clear = self._send(self._cls("NSColor"), "clearColor")
        for setter, kind, value in (
            ("setBackgroundColor:", ctypes.c_void_p, clear),
            ("setOpaque:", ctypes.c_bool, False),
            ("setHasShadow:", ctypes.c_bool, False),
            # A click or a scroll goes to what is below. Never relax this.
            ("setIgnoresMouseEvents:", ctypes.c_bool, True),
            ("setLevel:", ctypes.c_long, WINDOW_LEVEL),
            # Out of the captures that honour it (see the module docstring).
            ("setSharingType:", ctypes.c_long, NS_WINDOW_SHARING_NONE),
            ("setCollectionBehavior:", ctypes.c_ulong, COLLECTION_BEHAVIOR),
        ):
            self._send(window, setter, (kind, value), returns=None)
        content = self._send(window, "contentView")
        self._send(content, "setWantsLayer:", (ctypes.c_bool, True), returns=None)
        root = self._send(content, "layer")
        if not root:
            raise OSError("the window has no layer")
        self._send(root, "setMasksToBounds:", (ctypes.c_bool, True), returns=None)
        scale = self._send(window, "backingScaleFactor", returns=ctypes.c_double)
        good = isinstance(scale, float) and scale > 0.0
        return _Window(rect, window, root, scale if good else 1.0)

    def _order(self) -> None:
        """Show each window while it has an item to be seen, without coming to the front."""
        used = set() if self._stale else {shown.item.display for shown in self._shown.values()}
        for index, window in enumerate(self._windows):
            self._show(window, index in used)

    def _show(self, window: _Window, show: bool) -> None:
        if window.visible == show:
            return
        try:
            if show:
                self._send(window.window, "orderFrontRegardless", returns=None)
            else:
                self._send(window.window, "orderOut:", (ctypes.c_void_p, None), returns=None)
            window.visible = show
        except Exception:
            logger.debug("drawing: a window was not ordered", exc_info=True)

    def _local(self, rect: Rect, window: _Window) -> CGRect:
        left, top, width, height = rect
        bottom = window.frame[1] + window.frame[3] - top - height
        return CGRect(CGPoint(left - window.frame[0], bottom), CGSize(width, height))

    def _reduce_motion(self) -> bool:
        """The person's Reduce motion setting; a read that fails counts as on."""
        try:
            workspace = self._send(self._cls("NSWorkspace"), "sharedWorkspace")
            wants = "accessibilityDisplayShouldReduceMotion"
            return bool(self._send(workspace, wants, returns=ctypes.c_bool))
        except Exception:
            return True

    # ── the runtime ──

    def _send(
        self, receiver: Any, selector: str, *args: "tuple[Any, Any]", returns: Any = ctypes.c_void_p
    ) -> Any:
        """Send *selector*, each argument with its C type."""
        kinds, values = [kind for kind, _v in args], [value for _k, value in args]
        return self._rt.msg(receiver, self._rt.sel(selector), returns, kinds, *values)

    def _cls(self, name: str) -> Any:
        return self._rt.cls(name)

    def _string(self, text: bytes) -> Any:
        return self._send(self._cls("NSString"), "stringWithUTF8String:", (ctypes.c_char_p, text))

    def _double(self, value: float) -> Any:
        return self._send(self._cls("NSNumber"), "numberWithDouble:", (ctypes.c_double, value))

    def _color(self, rgb: "tuple[float, float, float]") -> Any:
        parts = [(ctypes.c_double, part) for part in (*rgb, 1.0)]
        return self._send(self._cls("NSColor"), "colorWithSRGBRed:green:blue:alpha:", *parts)

    def _cg(self, color: Any) -> Any:
        return self._send(color, "CGColor")


# ── the process ──


class _ShortLines:
    """*stream*, ended by a line longer than :data:`MAX_LINE_BYTES`: ours never are."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def readline(self) -> Any:
        line = self._stream.readline(MAX_LINE_BYTES + 1)
        return line if len(line) <= MAX_LINE_BYTES else type(line)()


def serve(windows: DrawingWindows) -> int:
    """Answer the commands on stdin until it ends. Returns 0.

    Stdin is read on its own thread, because the main thread must run the run loop.
    """
    commands: "queue.SimpleQueue[dict[str, Any] | None]" = queue.SimpleQueue()

    def _read() -> None:
        try:
            for command in read_commands(_ShortLines(sys.stdin)):
                commands.put(command)
        finally:
            commands.put(None)

    threading.Thread(target=_read, name="drawing-stdin", daemon=True).start()
    try:
        # The number has no meaning here: the gateway knows these windows by the pid.
        _say(f"{OVERLAY_READY_LINE} {'1 1' if windows.start() else '0'}")
        while True:
            try:
                command = commands.get_nowait()
            except queue.Empty:
                windows.pump(FRAME_SECS)
                windows.tick()
                continue
            if command is None:
                return 0
            if command.get(OVERLAY_CMD_KEY) == CMD_MEASURE:
                _say(
                    f"{MEASURED_LINE} {json.dumps(windows.measure(command), separators=(',', ':'))}"
                )
                continue
            windows.apply(command)
            _say(f"{DRAWN_LINE} {windows.taken} {int(windows.in_sight)}")
    finally:
        windows.close()


def _say(line: str) -> None:
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except (OSError, ValueError):
        logger.debug("drawing: answer not written", exc_info=True)


def main() -> int:
    """Entry point. Returns 0 also where there is nothing to draw with."""
    if not platform_compat.IS_MACOS:
        sys.stderr.write("the drawing module is macOS-only; nothing to do\n")
        return 0
    try:
        runtime = DrawingRuntime()
    except Exception:
        logger.debug("drawing: AppKit unavailable", exc_info=True)
        return 0
    return serve(DrawingWindows(runtime))


if __name__ == "__main__":  # pragma: no cover - process entry point
    logging.basicConfig(level=os.environ.get("KIROCREW_LOG_LEVEL", "WARNING"))
    sys.exit(main())
