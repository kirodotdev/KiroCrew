"""The Cursor Motion overlay RENDERER — a separate process, run as ``python -m``.

    python -m kiro_crew.computer_use.overlay_proc

Reads newline-delimited JSON commands on stdin and draws a fake mouse cursor on
the real desktop. That is its entire job: it makes no policy decisions, reads no
config, computes no paths, and never touches the accessibility or capture
surfaces. Every "should we?" question was already answered by
:mod:`kiro_crew.computer_use.overlay` before a byte reached this process.

**Where the cursor sits.** At the normal window level, ordered directly above the
window the action addresses (the number each command carries), so every window
the user keeps above that one, their front app included, covers it. Before every
order and on every frame the child checks that the number is still on screen,
and hides when it is not or when a command named no window. AppKit orders a
window relative to a number it does not know above every window of its level,
which is the user's front app, so the check is what keeps that from happening.
The one fact this process reads about other windows is that one: which window
numbers are visible, never a title, an owner or a pixel.

**Why this module owns its own ctypes, when ``macos_ffi`` and its owners are otherwise
the only modules allowed to.** That invariant exists so the FFI hazards of the AX/CG
surface — the segfault-on-missing-argtypes, the CFString lifetime discipline, the
uncatchable ``CFArrayGetValueAtIndex`` abort — are audited in ONE module family inside
the gateway process. This module is not in the gateway process. It is a separate
executable whose entire address space is disposable: it touches the AppKit/ObjC
runtime (a surface ``macos_ffi`` does not model at all), it needs a main-thread
run loop that the gateway's main thread cannot provide because that thread is the
asyncio loop, and if it segfaults the only consequence is that no fake cursor is
drawn. Merging this into ``macos_ffi`` would drag AppKit into the gateway's
address space to no benefit and would put a run-loop pump next to code that must
never block. The separation is the safety property, not a violation of it.

Hard-won FFI facts encoded below, each of which cost a real debugging cycle:

* **``objc_msgSend`` is a SINGLE ctypes function object.** Assigning
  ``restype``/``argtypes`` mutates it GLOBALLY, so a cached, pre-configured
  binding goes stale the instant anything else calls it — the observed symptom was
  ``TypeError: this function takes at least 4 arguments``. :func:`_msg` therefore
  re-declares the signature at every call site. It looks wasteful; it is the only
  correct pattern short of hand-rolling separate function pointers.
* **Every symbol needs BOTH ``restype`` and ``argtypes``.** A missing ``argtypes``
  makes ctypes marshal a Python int as a 32-bit C int and TRUNCATE a 64-bit
  pointer, which is a SIGSEGV rather than an exception. There is no partial
  declaration in this file.
* **``setSharingType: 0`` (NSWindowSharingNone) makes the overlay invisible to
  ``screencapture``** — A/B verified. It stays on: the agent's own decoration must
  never pollute the screenshots the agent takes, which would otherwise feed a fake
  cursor back into the model's observations as if it were part of the UI.
* **NSWindow's origin is BOTTOM-left; the rest of computer use is TOP-left.** The
  single flip lives in :func:`_place`, so no other module has to think about it.
* **``setIgnoresMouseEvents:True``** makes the window click-THROUGH. Without it a
  purely decorative window would swallow the user's own clicks — turning a
  cosmetic feature into an input-blocking bug.
* **Each stack check runs inside its own ``NSAutoreleasePool``.** The window-number
  list and the number it is searched for are autoreleased, this process runs no
  event loop that drains a pool, and the check runs on every frame, so without one
  each frame would keep its list for the life of the process.

Lifecycle: the process exits cleanly on stdin EOF. That is the primary guarantee
that a crashed gateway cannot leave an orphan cursor parked on the user's screen —
when the parent dies its end of the pipe closes, ``readline`` returns ``""``, and
this process orders the window out and returns. :data:`OVERLAY_IDLE_HIDE_SECS` is
the backstop for the rarer case where the pipe stays open but nobody writes.
"""

from __future__ import annotations

import abc
import ctypes
import ctypes.util
import json
import logging
import math
import os
import sys
import threading
import time
from typing import Any, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use.types import (
    CLICK_PULSE_DEPTH,
    CLICK_PULSE_GAP_MS,
    CLICK_PULSE_MAX_STEP,
    CLICK_PULSE_MS,
    CURSOR_EDGE_WIDTH,
    CURSOR_GLYPH_HEIGHT,
    CURSOR_GLYPH_OUTLINE,
    CURSOR_GLYPH_WIDTH,
    CURSOR_HOTSPOT_X,
    CURSOR_HOTSPOT_Y,
    CURSOR_TINT_RGB,
    FALLBACK_SCREEN_HEIGHT,
    FALLBACK_SCREEN_WIDTH,
    MAX_CLICK_COUNT,
    MAX_MOVE_DURATION_MS,
    MIN_MOVE_DURATION_MS,
    NS_ACTIVATION_POLICY_ACCESSORY,
    NS_BACKING_STORE_BUFFERED,
    NS_COLLECTION_BEHAVIOR,
    NS_NORMAL_WINDOW_LEVEL,
    NS_WINDOW_ABOVE,
    NS_WINDOW_NUMBER_LIST_ALL_APPLICATIONS,
    NS_WINDOW_SHARING_NONE,
    NS_WINDOW_STYLE_BORDERLESS,
    OVERLAY_CMD_CLICK,
    OVERLAY_CMD_HIDE,
    OVERLAY_CMD_KEY,
    OVERLAY_CMD_MOVE,
    OVERLAY_CMD_QUIT,
    OVERLAY_FRAME_SLICE_SECS,
    OVERLAY_IDLE_HIDE_SECS,
    OVERLAY_IDLE_SLICE_SECS,
    OVERLAY_KEY_COUNT,
    OVERLAY_KEY_MS,
    OVERLAY_KEY_POINTS,
    OVERLAY_KEY_WINDOW,
    OVERLAY_KEY_X,
    OVERLAY_KEY_Y,
    OVERLAY_READY_LINE,
)

logger = logging.getLogger(__name__)

__all__ = ["CursorOverlayWindow", "GlideWindow", "ObjCRuntime", "main", "read_commands", "serve"]

# ── ctypes struct layouts ──
# Real ``ctypes.Structure`` types, never "two doubles": a CGPoint passed as two
# separate arguments is mis-marshalled on arm64 (the same class of bug that made
# ``CGEventCreateMouseEvent`` misbehave in the FFI probe).


class CGPoint(ctypes.Structure):
    """CoreGraphics point. Bottom-left origin when it reaches an NSWindow."""

    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    """CoreGraphics size."""

    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    """CoreGraphics rect (origin + size)."""

    _fields_ = [("origin", CGPoint), ("size", CGSize)]


_RUNLOOP_MODE = b"kCFRunLoopDefaultMode"


class ObjCRuntime:
    """A minimal, self-contained binding to the ObjC runtime and AppKit.

    Instantiating this is what LOADS the native libraries, so nothing happens at
    import time and this module can be imported (and its pure helpers tested) on a
    Linux CI shard. Tests substitute a fake with the same three primitives —
    ``cls`` / ``sel`` / ``msg`` — which is the whole reason the window code below
    talks to this object rather than to ``ctypes`` directly.
    """

    def __init__(self) -> None:
        objc_path = ctypes.util.find_library("objc")
        if not objc_path:  # pragma: no cover - present on every macOS
            raise OSError("libobjc not found")
        self._objc = ctypes.CDLL(objc_path)
        appkit_path = ctypes.util.find_library("AppKit")
        if appkit_path:
            # Loading AppKit REALIZES the NSApplication/NSWindow classes so
            # ``objc_getClass`` can find them. The handle itself is unused.
            ctypes.CDLL(appkit_path)
        cg_path = ctypes.util.find_library("CoreGraphics")
        self._cg = ctypes.CDLL(cg_path) if cg_path else None

        # BOTH restype and argtypes on every symbol — see the module docstring.
        self._objc.objc_getClass.restype = ctypes.c_void_p
        self._objc.objc_getClass.argtypes = [ctypes.c_char_p]
        self._objc.sel_registerName.restype = ctypes.c_void_p
        self._objc.sel_registerName.argtypes = [ctypes.c_char_p]
        if self._cg is not None:
            self._cg.CGMainDisplayID.restype = ctypes.c_uint32
            self._cg.CGMainDisplayID.argtypes = []
            self._cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
            self._cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
            self._cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
            self._cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
            self._cg.CGPathCreateMutable.restype = ctypes.c_void_p
            self._cg.CGPathCreateMutable.argtypes = []
            self._cg.CGPathMoveToPoint.restype = None
            self._cg.CGPathMoveToPoint.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_double,
                ctypes.c_double,
            ]
            self._cg.CGPathAddLineToPoint.restype = None
            self._cg.CGPathAddLineToPoint.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_double,
                ctypes.c_double,
            ]
            self._cg.CGPathCloseSubpath.restype = None
            self._cg.CGPathCloseSubpath.argtypes = [ctypes.c_void_p]
            self._cg.CGPathRelease.restype = None
            self._cg.CGPathRelease.argtypes = [ctypes.c_void_p]

    def cls(self, name: str) -> Any:
        """``objc_getClass`` — the class object for *name*, or ``None``."""
        return self._objc.objc_getClass(name.encode("utf-8"))

    def sel(self, name: str) -> Any:
        """``sel_registerName`` — the selector for *name*."""
        return self._objc.sel_registerName(name.encode("utf-8"))

    def msg(
        self, receiver: Any, selector: Any, restype: Any, argtypes: Sequence[Any], *args: Any
    ) -> Any:
        """Send *selector* to *receiver*, declaring the signature AT THE CALL.

        ``objc_msgSend`` is one shared ctypes function object, so its
        ``restype``/``argtypes`` are process-global mutable state: caching a
        configured binding and reusing it later is the bug that raised
        ``TypeError: this function takes at least 4 arguments`` in the prototype.
        Re-declaring on every send is the fix.
        """
        fn = self._objc.objc_msgSend
        fn.restype = restype
        fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + list(argtypes)
        return fn(receiver, selector, *args)

    def screen_size(self) -> tuple[float, float]:
        """Main-display size in points, or the fallback constants.

        Used only to clamp a target point into something finite. An approximate
        clamp on an exotic multi-display setup is strictly better than refusing to
        draw, because the overlay is cosmetic.
        """
        if self._cg is None:  # pragma: no cover - CoreGraphics is always present
            return (FALLBACK_SCREEN_WIDTH, FALLBACK_SCREEN_HEIGHT)
        try:
            display = self._cg.CGMainDisplayID()
            width = float(self._cg.CGDisplayPixelsWide(display))
            height = float(self._cg.CGDisplayPixelsHigh(display))
        except Exception:
            logger.debug("overlay: display size probe failed", exc_info=True)
            return (FALLBACK_SCREEN_WIDTH, FALLBACK_SCREEN_HEIGHT)
        if width <= 0.0 or height <= 0.0:
            return (FALLBACK_SCREEN_WIDTH, FALLBACK_SCREEN_HEIGHT)
        return (width, height)

    def closed_path(self, points: Sequence[tuple[float, float]]) -> Any:
        """A new closed ``CGPath`` through *points*, or ``None``.

        The caller owns the path and hands it back to :meth:`release_path` once a
        layer holds its own reference. CoreGraphics rather than ``NSBezierPath``,
        because a layer takes a ``CGPath`` and ``NSBezierPath`` only converts to one
        from macOS 14 on.
        """
        if self._cg is None or not points:  # pragma: no cover - CoreGraphics is always present
            return None
        path = self._cg.CGPathCreateMutable()
        if not path:
            return None
        first_x, first_y = points[0]
        self._cg.CGPathMoveToPoint(path, None, first_x, first_y)
        for x, y in points[1:]:
            self._cg.CGPathAddLineToPoint(path, None, x, y)
        self._cg.CGPathCloseSubpath(path)
        return path

    def release_path(self, path: Any) -> None:
        """Drop the reference :meth:`closed_path` returned."""
        if self._cg is not None and path:
            self._cg.CGPathRelease(path)


class GlideWindow(abc.ABC):
    """The platform-free half of the agent cursor's window: pacing, pulses, pinning.

    Each child draws with its own platform's window and supplies the primitives
    below; the glide, the pulse and the re-pin between commands are written once
    here, so the cursor keeps the same pace on every platform that draws it. Every
    primitive is best-effort and swallows its own failures, as the animation does.

    *screen* is ``(left, top, width, height)`` of the area a point is clamped to,
    in TOP-LEFT screen coordinates.
    """

    def __init__(self, screen: "tuple[float, float, float, float]") -> None:
        self._screen_left, self._screen_top, self._screen_width, self._screen_height = screen
        self._visible = False
        # The window the last command addressed; 0 means none.
        self._target = 0

    @abc.abstractmethod
    def ensure(self) -> bool:
        """Create the window if needed. Returns whether one exists."""

    @abc.abstractmethod
    def window_number(self) -> int:
        """The platform's id for this window, or 0 when there is none."""

    @abc.abstractmethod
    def hide(self) -> None:
        """Take the window off screen. Safe to call when nothing was ever created."""

    @abc.abstractmethod
    def close(self) -> None:
        """Hide and release the window: the teardown path on EOF or quit."""

    @abc.abstractmethod
    def pump(self, seconds: float) -> None:
        """Run the platform's event loop for *seconds*."""

    @abc.abstractmethod
    def _pin(self) -> bool:
        """Put the window directly above the target, or hide it. Returns whether it shows."""

    @abc.abstractmethod
    def _place(self, x_top: float, y_top: float) -> None:
        """Place the glyph so its tip lands on the given TOP-LEFT point."""

    @abc.abstractmethod
    def _set_alpha(self, alpha: float) -> None:
        """Set the window's opacity, clamped to ``[0, 1]``."""

    def keep_pinned(self) -> None:
        """Re-check and re-order a shown cursor between commands.

        Another window raised over the target, or the target closing, changes the
        stack while no command is running; this is what follows it.
        """
        if self._visible:
            self._pin()

    def move_along(
        self, points: Sequence[tuple[float, float]], duration_ms: int, target: int
    ) -> None:
        """Animate the tip along *points* over *duration_ms*, above window *target*.

        Frame pacing is by WALL CLOCK against the requested duration, not by
        "one point per pumped frame": the point list is a shape, not a schedule, so
        a slow frame skips ahead rather than stretching the animation. The tip is
        always placed at the LAST point before returning, so a skipped frame can
        never leave the cursor short of the target the caller asked for. Every
        frame re-pins, and the glide stops hidden as soon as the target window
        leaves the screen.
        """
        if not points:
            return
        if not self.ensure():
            return
        self._target = target
        duration = min(max(int(duration_ms), MIN_MOVE_DURATION_MS), MAX_MOVE_DURATION_MS) / 1000.0
        started = time.monotonic()
        last = len(points) - 1
        while True:
            elapsed = time.monotonic() - started
            progress = 1.0 if duration <= 0.0 else min(max(elapsed / duration, 0.0), 1.0)
            index = min(int(round(progress * last)), last)
            self._place(points[index][0], points[index][1])
            if not self._pin():
                return
            if progress >= 1.0:
                break
            self.pump(OVERLAY_FRAME_SLICE_SECS)
        self._place(points[last][0], points[last][1])
        self.pump(OVERLAY_FRAME_SLICE_SECS)

    def pulse_click(self, x: float, y: float, count: int, target: int) -> None:
        """Draw *count* click pulses at the given TOP-LEFT point, above window *target*.

        One sine half-period of alpha dip per click. Alpha (rather than a scale
        transform) because scaling the window would move its content rect and
        therefore its tip anchor, so the "click" would visibly drift off the
        element it is announcing. Every frame re-pins, as in :meth:`move_along`.
        """
        if not self.ensure():
            return
        self._target = target
        self._place(x, y)
        if not self._pin():
            return
        pulses = min(max(int(count), 1), MAX_CLICK_COUNT)
        duration = CLICK_PULSE_MS / 1000.0
        for pulse in range(pulses):
            started = time.monotonic()
            progress = 0.0
            while True:
                if duration <= 0.0:
                    target_progress = 1.0
                else:
                    target_progress = min(max((time.monotonic() - started) / duration, 0.0), 1.0)
                # Follow the clock, but never let one frame jump the whole pulse:
                # alpha is `sin(progress * pi)`, which is 0 at progress 0.0 AND
                # 1.0, so a stall spanning the pulse would draw alpha 1.0 twice
                # and the dip that IS the click would never reach the screen.
                # Capping the advance keeps the peak on screen on a loaded
                # machine, at a floor of ceil(1 / CLICK_PULSE_MAX_STEP) frames.
                progress = (
                    target_progress
                    if duration <= 0.0
                    else min(target_progress, progress + CLICK_PULSE_MAX_STEP)
                )
                self._set_alpha(1.0 - CLICK_PULSE_DEPTH * math.sin(progress * math.pi))
                if progress >= 1.0:
                    break
                self.pump(OVERLAY_FRAME_SLICE_SECS)
                if not self._pin():
                    return
            self._set_alpha(1.0)
            if pulse < pulses - 1:
                self.pump(CLICK_PULSE_GAP_MS / 1000.0)
                if not self._pin():
                    return

    def _clamp(self, x_top: float, y_top: float) -> tuple[float, float]:
        """Keep a point on the measured screen.

        Deliberately forgiving about a non-finite input (mapped to the origin
        corner): a cosmetic renderer must not raise on a malformed command, and
        the supervisor already validated the shape.
        """
        left, top = self._screen_left, self._screen_top
        x = float(x_top) if math.isfinite(x_top) else left
        y = float(y_top) if math.isfinite(y_top) else top
        max_x = left + max(self._screen_width - 1.0, 0.0)
        max_y = top + max(self._screen_height - 1.0, 0.0)
        return (min(max(x, left), max_x), min(max(y, top), max_y))

    @property
    def visible(self) -> bool:
        """Whether the window is currently ordered in."""
        return self._visible


class CursorOverlayWindow(GlideWindow):
    """The borderless, click-through, screenshot-invisible NSWindow.

    Constructed lazily by :meth:`ensure` so a process that receives only a
    ``quit`` never creates a window at all. Every method is best-effort: a failure
    to draw is logged at debug and swallowed, because this process exists purely to
    put pixels on a screen and the caller (the gateway) has already committed to
    treating a missing cursor as a non-event.

    It is shown only through :meth:`_pin`, which orders it directly above the
    target window and hides it instead whenever that window cannot be shown to be
    on screen.
    """

    def __init__(self, runtime: ObjCRuntime) -> None:
        width, height = runtime.screen_size()
        super().__init__((0.0, 0.0, width, height))
        self._rt = runtime
        self._window: Any = None

    # ── construction ──

    def ensure(self) -> bool:
        """Create the window if needed. Returns whether one exists."""
        if self._window is not None:
            return True
        try:
            self._build()
        except Exception:
            logger.debug("overlay: window construction failed", exc_info=True)
            self._window = None
            return False
        return self._window is not None

    def _build(self) -> None:
        """Create NSApplication + the overlay NSWindow and add the glyph layer."""
        rt = self._rt
        app = rt.msg(rt.cls("NSApplication"), rt.sel("sharedApplication"), ctypes.c_void_p, [])
        # Accessory activation policy: no Dock icon, no menu bar, and — critically
        # — the overlay never becomes the active application, so it cannot steal
        # focus from the app the agent is driving.
        rt.msg(
            app,
            rt.sel("setActivationPolicy:"),
            ctypes.c_bool,
            [ctypes.c_long],
            NS_ACTIVATION_POLICY_ACCESSORY,
        )

        window = rt.msg(rt.cls("NSWindow"), rt.sel("alloc"), ctypes.c_void_p, [])
        # ``defer: False`` gives the window its window-server number now, so the
        # ready line can report it before the window is ever shown.
        window = rt.msg(
            window,
            rt.sel("initWithContentRect:styleMask:backing:defer:"),
            ctypes.c_void_p,
            [CGRect, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool],
            CGRect(CGPoint(0.0, 0.0), CGSize(CURSOR_GLYPH_WIDTH, CURSOR_GLYPH_HEIGHT)),
            NS_WINDOW_STYLE_BORDERLESS,
            NS_BACKING_STORE_BUFFERED,
            False,
        )
        if not window:
            raise OSError("NSWindow allocation returned NULL")

        clear = rt.msg(rt.cls("NSColor"), rt.sel("clearColor"), ctypes.c_void_p, [])
        rt.msg(window, rt.sel("setBackgroundColor:"), None, [ctypes.c_void_p], clear)
        rt.msg(window, rt.sel("setOpaque:"), None, [ctypes.c_bool], False)
        rt.msg(window, rt.sel("setHasShadow:"), None, [ctypes.c_bool], False)
        # CLICK-THROUGH. Without this a decorative window would swallow the user's
        # own clicks in the region it covers.
        rt.msg(window, rt.sel("setIgnoresMouseEvents:"), None, [ctypes.c_bool], True)
        # The normal level, so ordering it relative to the target window places it
        # among application windows rather than above all of them.
        rt.msg(window, rt.sel("setLevel:"), None, [ctypes.c_long], NS_NORMAL_WINDOW_LEVEL)
        # Invisible to screencapture: keeps the agent's own fake cursor out of the
        # screenshots the agent takes. Do not relax this.
        rt.msg(window, rt.sel("setSharingType:"), None, [ctypes.c_long], NS_WINDOW_SHARING_NONE)
        rt.msg(
            window,
            rt.sel("setCollectionBehavior:"),
            None,
            [ctypes.c_ulong],
            NS_COLLECTION_BEHAVIOR,
        )
        rt.msg(window, rt.sel("setAlphaValue:"), None, [ctypes.c_double], 1.0)
        self._add_glyph(window)
        self._window = window

    def _add_glyph(self, window: Any) -> None:
        """Draw the tinted arrow as a shape layer in *window*'s content view.

        Best-effort: a glyph that cannot be built leaves a clear, click-through
        window that draws nothing, which is the same outcome as no overlay.
        """
        rt = self._rt
        path = None
        try:
            content = rt.msg(window, rt.sel("contentView"), ctypes.c_void_p, [])
            if not content:
                return
            rt.msg(content, rt.sel("setWantsLayer:"), None, [ctypes.c_bool], True)
            root = rt.msg(content, rt.sel("layer"), ctypes.c_void_p, [])
            if not root:
                return
            # A layer's origin is bottom-left, the outline's is top-left.
            path = rt.closed_path([(x, CURSOR_GLYPH_HEIGHT - y) for x, y in CURSOR_GLYPH_OUTLINE])
            if not path:
                return
            shape = rt.msg(rt.cls("CAShapeLayer"), rt.sel("new"), ctypes.c_void_p, [])
            if not shape:
                return
            rt.msg(
                shape,
                rt.sel("setFrame:"),
                None,
                [CGRect],
                CGRect(CGPoint(0.0, 0.0), CGSize(CURSOR_GLYPH_WIDTH, CURSOR_GLYPH_HEIGHT)),
            )
            rt.msg(shape, rt.sel("setPath:"), None, [ctypes.c_void_p], path)
            red, green, blue = CURSOR_TINT_RGB
            tint = rt.msg(
                rt.cls("NSColor"),
                rt.sel("colorWithSRGBRed:green:blue:alpha:"),
                ctypes.c_void_p,
                [ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double],
                red,
                green,
                blue,
                1.0,
            )
            edge = rt.msg(rt.cls("NSColor"), rt.sel("whiteColor"), ctypes.c_void_p, [])
            for setter, color in (("setFillColor:", tint), ("setStrokeColor:", edge)):
                cg_color = rt.msg(color, rt.sel("CGColor"), ctypes.c_void_p, [])
                rt.msg(shape, rt.sel(setter), None, [ctypes.c_void_p], cg_color)
            rt.msg(shape, rt.sel("setLineWidth:"), None, [ctypes.c_double], CURSOR_EDGE_WIDTH)
            # A sublayer renders at scale 1 unless told otherwise, which blurs the
            # edge on a Retina display.
            scale = rt.msg(window, rt.sel("backingScaleFactor"), ctypes.c_double, [])
            scale = float(scale) if isinstance(scale, float) and scale > 0.0 else 1.0
            rt.msg(shape, rt.sel("setContentsScale:"), None, [ctypes.c_double], scale)
            rt.msg(root, rt.sel("addSublayer:"), None, [ctypes.c_void_p], shape)
        except Exception:
            logger.debug("overlay: glyph construction failed", exc_info=True)
        finally:
            if path:
                rt.release_path(path)

    def window_number(self) -> int:
        """The window server's number for this window, or 0 when there is none.

        The supervisor learns it from the ready line, so the gateway's window-list
        readers can leave exactly this window out.
        """
        if not self.ensure():
            return 0
        try:
            number = self._rt.msg(self._window, self._rt.sel("windowNumber"), ctypes.c_long, [])
        except Exception:
            logger.debug("overlay: window number read failed", exc_info=True)
            return 0
        if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
            return 0
        return number

    # ── drawing ──

    def _pin(self) -> bool:
        """Order the window directly above the target, or hide it. Returns whether it shows.

        ``orderWindow:relativeTo:`` orders the window in without activating this
        application (``makeKeyAndOrderFront:`` would activate it and pull focus
        from the app the agent drives). It is sent only after the target number
        is seen on screen: ordered relative to a number AppKit does not know, the
        window would go above every window of its level, over the user's front
        app. A failed check hides, because a cursor that may be over the user's
        app is worse than none.
        """
        target = self._target
        if target <= 0 or not self.ensure() or not self._target_on_screen(target):
            self.hide()
            return False
        if not self._visible:
            # A pulse cut short by a hide leaves its dip; start the next show clean.
            self._set_alpha(1.0)
        try:
            self._rt.msg(
                self._window,
                self._rt.sel("orderWindow:relativeTo:"),
                None,
                [ctypes.c_long, ctypes.c_long],
                NS_WINDOW_ABOVE,
                target,
            )
        except Exception:
            logger.debug("overlay: ordering above the target failed", exc_info=True)
            self.hide()
            return False
        self._visible = True
        return True

    def _target_on_screen(self, number: int) -> bool:
        """Whether window *number* is among the visible windows of every app.

        Numbers only: ``windowNumbersWithOptions:`` names no title, owner or
        bounds. Inside its own autorelease pool, drained before returning, because
        this runs on every frame (see the module docstring). Any failure answers
        False, so the caller hides.
        """
        rt = self._rt
        pool = None
        try:
            pool = rt.msg(rt.cls("NSAutoreleasePool"), rt.sel("alloc"), ctypes.c_void_p, [])
            pool = rt.msg(pool, rt.sel("init"), ctypes.c_void_p, [])
            numbers = rt.msg(
                rt.cls("NSWindow"),
                rt.sel("windowNumbersWithOptions:"),
                ctypes.c_void_p,
                [ctypes.c_ulong],
                NS_WINDOW_NUMBER_LIST_ALL_APPLICATIONS,
            )
            if not numbers:
                return False
            wanted = rt.msg(
                rt.cls("NSNumber"),
                rt.sel("numberWithInteger:"),
                ctypes.c_void_p,
                [ctypes.c_long],
                number,
            )
            if not wanted:
                return False
            return bool(
                rt.msg(numbers, rt.sel("containsObject:"), ctypes.c_bool, [ctypes.c_void_p], wanted)
            )
        except Exception:
            logger.debug("overlay: stack check failed", exc_info=True)
            return False
        finally:
            if pool:
                try:
                    rt.msg(pool, rt.sel("drain"), None, [])
                except Exception:
                    logger.debug("overlay: autorelease pool drain failed", exc_info=True)

    def hide(self) -> None:
        """Order the window out. Safe to call when nothing was ever created."""
        if self._window is None:
            self._visible = False
            return
        try:
            self._rt.msg(self._window, self._rt.sel("orderOut:"), None, [ctypes.c_void_p], None)
        except Exception:
            logger.debug("overlay: hide failed", exc_info=True)
        self._visible = False

    def close(self) -> None:
        """Hide and release the window — the teardown path on EOF/quit."""
        self.hide()
        if self._window is None:
            return
        try:
            self._rt.msg(self._window, self._rt.sel("close"), None, [])
        except Exception:
            logger.debug("overlay: close failed", exc_info=True)
        self._window = None

    def pump(self, seconds: float) -> None:
        """Run the AppKit run loop for *seconds*.

        Manual pumping rather than ``NSApp run``: that call never returns, and this
        process must stay in control of its own stdin-reading loop so the EOF exit
        (the anti-orphan-window guarantee) keeps working.
        """
        rt = self._rt
        try:
            run_loop = rt.msg(rt.cls("NSRunLoop"), rt.sel("currentRunLoop"), ctypes.c_void_p, [])
            date = rt.msg(
                rt.cls("NSDate"),
                rt.sel("dateWithTimeIntervalSinceNow:"),
                ctypes.c_void_p,
                [ctypes.c_double],
                float(max(seconds, 0.0)),
            )
            mode = rt.msg(
                rt.cls("NSString"),
                rt.sel("stringWithUTF8String:"),
                ctypes.c_void_p,
                [ctypes.c_char_p],
                _RUNLOOP_MODE,
            )
            rt.msg(
                run_loop,
                rt.sel("runMode:beforeDate:"),
                ctypes.c_bool,
                [ctypes.c_void_p, ctypes.c_void_p],
                mode,
                date,
            )
        except Exception:
            logger.debug("overlay: run-loop pump failed", exc_info=True)
            # Still yield the CPU, so a broken pump cannot turn into a spin.
            time.sleep(max(seconds, 0.0))

    # ── internals ──

    def _place(self, x_top: float, y_top: float) -> None:
        """Place the glyph so its TIP lands on the given top-left point.

        Two conversions happen here and only here:

        * TOP-LEFT to BOTTOM-LEFT (``y_bottom = screen_height - y_top``), because
          every other computer-use module speaks top-left and ``NSWindow``'s origin
          is bottom-left;
        * tip to window ORIGIN, by subtracting the glyph's hot spot. The hot spot
          is in top-left glyph coordinates, so the vertical component is measured
          from the glyph's top edge and the window origin sits
          ``glyph_height - hotspot_y`` below the tip.
        """
        if self._window is None:
            return
        px, py = self._clamp(x_top, y_top)
        origin_x = px - CURSOR_HOTSPOT_X
        origin_y = (self._screen_height - py) - (CURSOR_GLYPH_HEIGHT - CURSOR_HOTSPOT_Y)
        if not (math.isfinite(origin_x) and math.isfinite(origin_y)):
            # A NaN reaches AppKit as an un-placeable window rather than an error;
            # dropping the frame is the honest behaviour.
            return
        try:
            self._rt.msg(
                self._window,
                self._rt.sel("setFrameOrigin:"),
                None,
                [CGPoint],
                CGPoint(origin_x, origin_y),
            )
        except Exception:
            logger.debug("overlay: place failed", exc_info=True)

    def _set_alpha(self, alpha: float) -> None:
        """Set window alpha, clamped to ``[0, 1]``."""
        if self._window is None:
            return
        value = min(max(float(alpha), 0.0), 1.0)
        try:
            self._rt.msg(
                self._window, self._rt.sel("setAlphaValue:"), None, [ctypes.c_double], value
            )
        except Exception:
            logger.debug("overlay: alpha failed", exc_info=True)


def parse_command(line: str) -> "dict[str, Any] | None":
    """Parse one NDJSON command line, or ``None`` if it is not usable.

    Tolerant by design: this process's stdin is written by our own supervisor, but
    a truncated write during a gateway crash is a real event and a malformed line
    must be skipped rather than kill the renderer (which would leave a cursor on
    screen — the exact failure the EOF exit exists to prevent).
    """
    text = line.strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        logger.debug("overlay: unparseable command line")
        return None
    if not isinstance(payload, dict):
        return None
    kind = payload.get(OVERLAY_CMD_KEY)
    if not isinstance(kind, str) or not kind:
        return None
    return payload


def _coerce_points(raw: Any) -> tuple[tuple[float, float], ...]:
    """Coerce a command's ``points`` payload into finite float pairs.

    Every non-conforming entry is DROPPED rather than defaulted: a point silently
    replaced by ``(0, 0)`` would fling the visible cursor to the corner of the
    screen mid-animation, which is worse than a shorter path.
    """
    if not isinstance(raw, list):
        return ()
    out: list[tuple[float, float]] = []
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            first, second = item[0], item[1]
        elif isinstance(item, dict):
            first, second = item.get(OVERLAY_KEY_X), item.get(OVERLAY_KEY_Y)
        else:
            continue
        if isinstance(first, bool) or isinstance(second, bool):
            continue
        if not isinstance(first, (int, float)) or not isinstance(second, (int, float)):
            continue
        x, y = float(first), float(second)
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        out.append((x, y))
    return tuple(out)


def _coerce_number(raw: Any, default: float) -> float:
    """A finite float from *raw*, else *default* (``bool`` is not a number here)."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    value = float(raw)
    return value if math.isfinite(value) else default


def _coerce_window(raw: Any) -> int:
    """The window number a command names, or 0 when it names none.

    Only a positive integer counts: 0 is what the window draws as "hide", so a
    malformed number fails closed to no cursor rather than to an order relative
    to a window AppKit does not know.
    """
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return 0
    return raw


def read_commands(stream: Any) -> "Any":
    """Yield parsed commands from *stream* until EOF.

    Written as an explicit ``readline`` loop rather than ``for line in stream``:
    file iteration buffers, so a command could sit unread until the buffer filled —
    which for an animation means arriving after it was relevant. ``readline``
    returning ``""`` is EOF, and EOF is the signal that the parent is gone.
    """
    while True:
        try:
            line = stream.readline()
        except (OSError, ValueError):
            # ValueError: the stream was closed under us during shutdown.
            return
        if not line:
            return
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        command = parse_command(line)
        if command is not None:
            yield command


def _handle(window: GlideWindow, command: "dict[str, Any]") -> bool:
    """Apply one command. Returns False when the renderer should exit."""
    kind = command.get(OVERLAY_CMD_KEY)
    if kind == OVERLAY_CMD_QUIT:
        return False
    if kind == OVERLAY_CMD_HIDE:
        window.hide()
        return True
    if kind == OVERLAY_CMD_MOVE:
        points = _coerce_points(command.get(OVERLAY_KEY_POINTS))
        if not points:
            # A bare {"type":"move","x":..,"y":..} is a legal one-point move: the
            # supervisor uses it to park the cursor with no animation.
            x = command.get(OVERLAY_KEY_X)
            y = command.get(OVERLAY_KEY_Y)
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                if not isinstance(x, bool) and not isinstance(y, bool):
                    points = _coerce_points([[x, y]])
        if points:
            duration = int(_coerce_number(command.get(OVERLAY_KEY_MS), MIN_MOVE_DURATION_MS))
            window.move_along(points, duration, _coerce_window(command.get(OVERLAY_KEY_WINDOW)))
        return True
    if kind == OVERLAY_CMD_CLICK:
        x = _coerce_number(command.get(OVERLAY_KEY_X), math.nan)
        y = _coerce_number(command.get(OVERLAY_KEY_Y), math.nan)
        count = int(_coerce_number(command.get(OVERLAY_KEY_COUNT), 1.0))
        if math.isfinite(x) and math.isfinite(y):
            window.pulse_click(x, y, count, _coerce_window(command.get(OVERLAY_KEY_WINDOW)))
        return True
    logger.debug("overlay: ignoring unknown command %r", kind)
    return True


def _idle_pump(window: GlideWindow, stop: threading.Event, last_seen: "list[float]") -> None:
    """Keep the run loop alive, keep a shown cursor above its window, auto-hide.

    Runs on the READER thread's counterpart: the main thread owns the window, so this
    helper is called FROM the main thread between commands. ``last_seen`` is a
    one-element list rather than a scalar so the caller and this function share one
    mutable cell without a class wrapper for two lines of state.
    """
    if stop.is_set():
        return
    window.pump(OVERLAY_IDLE_SLICE_SECS)
    if not window.visible:
        return
    if (time.monotonic() - last_seen[0]) >= OVERLAY_IDLE_HIDE_SECS:
        # Backstop against a parent that stopped writing without closing the pipe.
        # The primary anti-orphan guarantee is the EOF exit in ``serve``.
        window.hide()
        return
    window.keep_pinned()


def main(argv: "Sequence[str] | None" = None) -> int:
    """Entry point on macOS: build the AppKit window and :func:`serve` it.

    Returns 0 on every path — including "not macOS" and "AppKit unavailable". A
    non-zero exit would make the supervisor log a child failure for a cosmetic
    subsystem that correctly declined to run.
    """
    del argv  # No options: every parameter arrives on stdin.
    if not platform_compat.IS_MACOS:
        # Not an error: the supervisor spawns this module only on macOS, and a
        # user running the module by hand deserves a plain answer.
        sys.stderr.write("this cursor overlay module is macOS-only; nothing to do\n")
        return 0
    try:
        runtime = ObjCRuntime()
    except Exception:
        logger.debug("overlay: ObjC runtime unavailable", exc_info=True)
        sys.stderr.write("cursor overlay: AppKit unavailable\n")
        return 0
    return serve(CursorOverlayWindow(runtime))


def serve(window: GlideWindow) -> int:
    """Draw *window* from the commands on stdin until EOF or ``quit``. Returns 0.

    The thread split is forced by the platform's window: its event loop MUST run
    on the thread that made the window, and ``readline`` blocks. So stdin is read
    on a daemon thread that hands parsed commands to the main thread through a
    lock-guarded list, and the main thread alternates between draining that list
    and pumping the event loop. Each platform's child builds its window and calls
    this, so the reading, the ready line and the exit rules are written once.
    """
    pending: list[dict[str, Any]] = []
    lock = threading.Lock()
    stop = threading.Event()

    def _reader() -> None:
        try:
            for command in read_commands(sys.stdin):
                with lock:
                    pending.append(command)
        finally:
            # EOF (or a closed stream) means the parent is gone — THE anti-orphan
            # guarantee. Setting the event is what makes the main loop tear the
            # window down and return.
            stop.set()

    thread = threading.Thread(target=_reader, name="overlay-stdin", daemon=True)
    thread.start()

    # Announce readiness only after the window exists, so the supervisor can
    # distinguish "spawned" from "actually able to draw". The window's number
    # rides along so the gateway's window-list readers can leave this one window
    # out; a window without one cannot be told apart, so it reports not ready.
    number = window.window_number()
    ready = f"1 {number}" if number > 0 else "0"
    try:
        sys.stdout.write(f"{OVERLAY_READY_LINE} {ready}\n")
        sys.stdout.flush()
    except (OSError, ValueError):
        logger.debug("overlay: ready line write failed", exc_info=True)

    last_seen = [time.monotonic()]
    try:
        while True:
            # Read ``stop`` BEFORE draining: the reader sets it after its last
            # append, so a drain taken after a set ``stop`` is complete. The
            # order is what keeps the reader's final commands out of the gap.
            stopped = stop.is_set()
            with lock:
                batch = pending[:]
                del pending[:]
            if batch:
                last_seen[0] = time.monotonic()
            for command in batch:
                if not _handle(window, command):
                    return 0
            if not batch:
                if stopped:
                    return 0
                _idle_pump(window, stop, last_seen)
    finally:
        # Always tear the window down: an orphan cursor on the user's screen is the
        # single worst failure this process can produce.
        window.close()
        stop.set()


if __name__ == "__main__":  # pragma: no cover - process entry point
    logging.basicConfig(level=os.environ.get("KIROCREW_LOG_LEVEL", "WARNING"))
    sys.exit(main(sys.argv[1:]))
