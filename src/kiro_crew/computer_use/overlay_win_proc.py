"""The agent cursor's Windows RENDERER: a separate process, run as ``python -m``.

    python -m kiro_crew.computer_use.overlay_win_proc

The Windows counterpart of :mod:`kiro_crew.computer_use.overlay_proc`. It reads the
same newline-delimited JSON commands on stdin, prints the same ready line, and
paces the glide and the click pulse with the same code (``overlay_proc.GlideWindow``
and ``overlay_proc.serve``); only the window it draws with is a Win32 one. Like the
macOS child it makes no policy decision and reads no config, and the one fact it
reads about another window is the state of the window the command names.

**Where the cursor sits.** A layered, click-through, no-activate tool window
(``WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW``), never
``WS_EX_TOPMOST``. Before every placement and on every frame the child reads the
window the command names, and hides when that window is gone, hidden, minimized,
cloaked, itself topmost, or cannot be read. Otherwise ``SetWindowPos`` with
``SWP_NOACTIVATE`` puts the cursor directly beneath the window just above the
target, which is directly above the target, so every window the user keeps above
that one, their front app included, covers it. ``HWND_TOP`` is used only when
nothing but topmost windows sits above the target: the target is then the top of
the band itself. ``HWND_TOPMOST`` is never asked for.

**It is never in a capture.** ``SetWindowDisplayAffinity`` with
``WDA_EXCLUDEFROMCAPTURE`` keeps the cursor out of screen captures, and a window
that cannot be excluded is not drawn at all: the child reports not ready.

**Click-through.** ``WS_EX_TRANSPARENT`` on a layered window sends every click to
the window beneath, and ``WindowFromPoint`` passes over it the same way.

**Why this module owns its own ctypes.** The same reason as the macOS child: it is
not the gateway process. Its whole address space is disposable, and a fault here
costs one animation. It never imports the gateway's Windows driver modules, so it
can read no tree and capture no pixels. Every symbol it binds declares both
``argtypes`` and ``restype`` (:data:`_SPECS`), and the libraries load only when
:class:`Win32Api` is built, so the module imports on every platform.

**DPI.** The child's one thread is made per-monitor DPI aware (V2) before it makes
a window or reads a metric, so its coordinates are the physical pixels the Windows
driver measures every point in, and the glyph is drawn at the system DPI. The
thread setter, never the process-wide one, the same call the driver's own
``windows_ffi.dpi_awareness_scope`` makes; the child never restores it, because the
thread that set it is the one that makes the window and every call after. Where the
setter does not exist (before Windows 10 1607) the child runs unaware, as the
driver does there; where it exists and fails, the child does not draw.
"""

from __future__ import annotations

import ctypes
import logging
import math
import os
import sys
import time
from ctypes import wintypes  # type aliases only; imports cleanly on every platform
from typing import Any, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use.overlay_proc import GlideWindow, serve
from kiro_crew.computer_use.types import (
    CURSOR_EDGE_WIDTH,
    CURSOR_GLYPH_HEIGHT,
    CURSOR_GLYPH_OUTLINE,
    CURSOR_GLYPH_WIDTH,
    CURSOR_HOTSPOT_X,
    CURSOR_HOTSPOT_Y,
    CURSOR_TINT_RGB,
    FALLBACK_SCREEN_HEIGHT,
    FALLBACK_SCREEN_WIDTH,
)

logger = logging.getLogger(__name__)

#: ``WinDLL``, ``get_last_error`` and ``set_last_error`` exist only in the Windows
#: ``ctypes`` stubs, and CI type-checks on Linux too, so they are reached through an
#: ``Any`` alias, as in ``windows_ffi_com``.
_ct: Any = ctypes

__all__ = ["OVERLAY_EX_STYLE", "Win32Api", "Win32CursorWindow", "glyph_bitmap", "main"]

# ── Win32 values (published ABI constants) ──

WS_POPUP = 0x80000000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
#: The cursor window's extended style: layered (per-pixel alpha), click-through, never
#: activated, no taskbar button. ``WS_EX_TOPMOST`` is deliberately absent.
OVERLAY_EX_STYLE = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
GWL_EXSTYLE = -20
GW_HWNDPREV = 3
HWND_TOP = 0
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
#: Every ``SetWindowPos`` this child makes carries these: it never resizes, never
#: activates, and never drags an owner window along.
SWP_BASE = SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
SW_HIDE = 0
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
WDA_EXCLUDEFROMCAPTURE = 0x00000011
DWMWA_CLOAKED = 14
S_OK = 0
PM_REMOVE = 0x0001
QS_ALLINPUT = 0x04FF
BI_RGB = 0
DIB_RGB_COLORS = 0
ERROR_CLASS_ALREADY_EXISTS = 1410
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
USER_DEFAULT_SCREEN_DPI = 96
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
#: The window class every cursor window of this process is made from.
WINDOW_CLASS = "KiroCrewAgentCursor"
#: Samples per pixel along each axis when the glyph is rasterized: enough for an
#: edge that is not stair-stepped, cheap enough to draw once before the ready line.
GLYPH_SUPERSAMPLE = 3
#: The glyph is drawn at the system DPI, within these bounds.
GLYPH_SCALE_RANGE = (1.0, 4.0)

# ── ctypes struct layouts (module scope, so ``POINTER`` memoizes one pair each) ──


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 1)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", wintypes.UINT),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", wintypes.DWORD),
        ("pt", POINT),
        ("lPrivate", wintypes.DWORD),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        # The address of ``DefWindowProcW``: the window handles no message itself,
        # so no Python callback ever runs inside a window procedure.
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", ctypes.c_void_p),
    ]


_HANDLE = ctypes.c_void_p
#: ``(library, symbol, restype, argtypes)`` for every call this child makes. Both
#: halves on every row: a missing ``argtypes`` truncates a 64-bit handle.
_SPECS: "tuple[tuple[str, str, Any, list[Any]], ...]" = (
    ("user32", "SetThreadDpiAwarenessContext", _HANDLE, [_HANDLE]),
    ("user32", "GetDpiForSystem", wintypes.UINT, []),
    ("user32", "GetSystemMetrics", ctypes.c_int, [ctypes.c_int]),
    ("user32", "RegisterClassExW", wintypes.WORD, [ctypes.POINTER(WNDCLASSEXW)]),
    (
        "user32",
        "CreateWindowExW",
        _HANDLE,
        [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            _HANDLE,
            _HANDLE,
            _HANDLE,
            _HANDLE,
        ],
    ),
    ("user32", "DestroyWindow", wintypes.BOOL, [_HANDLE]),
    ("user32", "SetWindowDisplayAffinity", wintypes.BOOL, [_HANDLE, wintypes.DWORD]),
    (
        "user32",
        "SetWindowPos",
        wintypes.BOOL,
        [_HANDLE, _HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT],
    ),
    ("user32", "ShowWindow", wintypes.BOOL, [_HANDLE, ctypes.c_int]),
    ("user32", "GetWindow", _HANDLE, [_HANDLE, wintypes.UINT]),
    ("user32", "IsWindow", wintypes.BOOL, [_HANDLE]),
    ("user32", "IsWindowVisible", wintypes.BOOL, [_HANDLE]),
    ("user32", "IsIconic", wintypes.BOOL, [_HANDLE]),
    ("user32", "GetWindowLongW", wintypes.LONG, [_HANDLE, ctypes.c_int]),
    ("user32", "GetDC", _HANDLE, [_HANDLE]),
    ("user32", "ReleaseDC", ctypes.c_int, [_HANDLE, _HANDLE]),
    (
        "user32",
        "UpdateLayeredWindow",
        wintypes.BOOL,
        [
            _HANDLE,
            _HANDLE,
            ctypes.POINTER(POINT),
            ctypes.POINTER(SIZE),
            _HANDLE,
            ctypes.POINTER(POINT),
            wintypes.DWORD,
            ctypes.POINTER(BLENDFUNCTION),
            wintypes.DWORD,
        ],
    ),
    (
        "user32",
        "PeekMessageW",
        wintypes.BOOL,
        [ctypes.POINTER(MSG), _HANDLE, wintypes.UINT, wintypes.UINT, wintypes.UINT],
    ),
    ("user32", "TranslateMessage", wintypes.BOOL, [ctypes.POINTER(MSG)]),
    ("user32", "DispatchMessageW", ctypes.c_ssize_t, [ctypes.POINTER(MSG)]),
    (
        "user32",
        "MsgWaitForMultipleObjects",
        wintypes.DWORD,
        [wintypes.DWORD, _HANDLE, wintypes.BOOL, wintypes.DWORD, wintypes.DWORD],
    ),
    ("gdi32", "CreateCompatibleDC", _HANDLE, [_HANDLE]),
    (
        "gdi32",
        "CreateDIBSection",
        _HANDLE,
        [
            _HANDLE,
            ctypes.POINTER(BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            _HANDLE,
            wintypes.DWORD,
        ],
    ),
    ("gdi32", "SelectObject", _HANDLE, [_HANDLE, _HANDLE]),
    ("gdi32", "DeleteObject", wintypes.BOOL, [_HANDLE]),
    ("gdi32", "DeleteDC", wintypes.BOOL, [_HANDLE]),
    ("kernel32", "GetModuleHandleW", _HANDLE, [wintypes.LPCWSTR]),
    (
        "dwmapi",
        "DwmGetWindowAttribute",
        ctypes.c_long,
        [_HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD],
    ),
)


class Win32Api:
    """The Win32 calls the cursor window makes, one method per call or paint.

    Building this LOADS the libraries and makes the calling thread per-monitor DPI
    aware, so nothing native happens at import and tests substitute a fake with the same
    methods, which is why :class:`Win32CursorWindow` talks to this object rather
    than to ``ctypes``.
    """

    def __init__(self) -> None:
        self._libs = {
            name: _ct.WinDLL(name, use_last_error=True)
            for name in ("user32", "gdi32", "kernel32", "dwmapi")
        }
        for lib, symbol, restype, argtypes in _SPECS:
            function = getattr(self._libs[lib], symbol, None)
            if function is not None:
                function.restype = restype
                function.argtypes = argtypes
        self._user32 = self._libs["user32"]
        self._set_dpi_awareness()

    def _set_dpi_awareness(self) -> None:
        """Make this thread per-monitor aware V2, before any window or metric.

        Raises ``OSError`` when the setter exists and fails, so the child draws
        nothing rather than at a point scaled differently from the driver's. A NULL
        answer with no error is a success whose previous context marshalled falsy,
        the same reading ``windows_ffi.dpi_awareness_scope`` gives it.
        """
        setter = getattr(self._user32, "SetThreadDpiAwarenessContext", None)
        if setter is None:
            return
        _ct.set_last_error(0)
        if setter(_HANDLE(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
            return
        error = _ct.get_last_error()
        if error:
            raise OSError(error, "SetThreadDpiAwarenessContext failed")

    def system_dpi(self) -> int:
        """The system DPI, or the default 96 where the call does not exist."""
        getter = getattr(self._user32, "GetDpiForSystem", None)
        value = int(getter()) if getter is not None else 0
        return value if value > 0 else USER_DEFAULT_SCREEN_DPI

    def virtual_screen(self) -> "tuple[float, float, float, float]":
        """``(left, top, width, height)`` of the whole desktop, in physical pixels."""
        metric = self._user32.GetSystemMetrics
        left, top = metric(SM_XVIRTUALSCREEN), metric(SM_YVIRTUALSCREEN)
        width, height = metric(SM_CXVIRTUALSCREEN), metric(SM_CYVIRTUALSCREEN)
        if width <= 0 or height <= 0:
            return (0.0, 0.0, FALLBACK_SCREEN_WIDTH, FALLBACK_SCREEN_HEIGHT)
        return (float(left), float(top), float(width), float(height))

    def create_window(self, ex_style: int, style: int, width: int, height: int) -> int:
        """Register the class once and make one hidden window of it. 0 on failure."""
        instance = self._libs["kernel32"].GetModuleHandleW(None)
        wndclass = WNDCLASSEXW()
        wndclass.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wndclass.lpfnWndProc = ctypes.cast(self._user32.DefWindowProcW, ctypes.c_void_p).value
        wndclass.hInstance = instance
        wndclass.lpszClassName = WINDOW_CLASS
        _ct.set_last_error(0)
        if not self._user32.RegisterClassExW(ctypes.byref(wndclass)):
            if _ct.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
                return 0
        hwnd = self._user32.CreateWindowExW(
            ex_style, WINDOW_CLASS, "", style, 0, 0, width, height, None, None, instance, None
        )
        return int(hwnd or 0)

    def exclude_from_capture(self, hwnd: int) -> bool:
        """``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)``."""
        return bool(self._user32.SetWindowDisplayAffinity(_HANDLE(hwnd), WDA_EXCLUDEFROMCAPTURE))

    def paint(self, hwnd: int, pixels: bytes, width: int, height: int) -> bool:
        """Give the layered window its premultiplied BGRA *pixels*, fully opaque.

        The system keeps its own copy of a layered window's surface, so the bitmap
        is released before returning, whatever the result.
        """
        gdi32 = self._libs["gdi32"]
        screen = self._user32.GetDC(None)
        memory = gdi32.CreateCompatibleDC(screen) if screen else None
        bitmap = previous = None
        try:
            if not memory:
                return False
            info = BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            info.bmiHeader.biHeight = -height  # top-down rows
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            bitmap = gdi32.CreateDIBSection(
                screen, ctypes.byref(info), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
            )
            if not bitmap or not bits.value:
                return False
            ctypes.memmove(bits, pixels, min(len(pixels), width * height * 4))
            previous = gdi32.SelectObject(memory, bitmap)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            return bool(
                self._user32.UpdateLayeredWindow(
                    _HANDLE(hwnd),
                    screen,
                    None,
                    ctypes.byref(SIZE(width, height)),
                    memory,
                    ctypes.byref(POINT(0, 0)),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
            )
        finally:
            if memory and previous:
                gdi32.SelectObject(memory, previous)
            if bitmap:
                gdi32.DeleteObject(bitmap)
            if memory:
                gdi32.DeleteDC(memory)
            if screen:
                self._user32.ReleaseDC(None, screen)

    def set_alpha(self, hwnd: int, alpha: int) -> bool:
        """Change only the window's constant opacity, keeping its surface and place."""
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, alpha, AC_SRC_ALPHA)
        return bool(
            self._user32.UpdateLayeredWindow(
                _HANDLE(hwnd), None, None, None, None, None, 0, ctypes.byref(blend), ULW_ALPHA
            )
        )

    def set_window_pos(self, hwnd: int, insert_after: int, x: int, y: int, flags: int) -> bool:
        """``SetWindowPos`` with no size change."""
        return bool(
            self._user32.SetWindowPos(_HANDLE(hwnd), _HANDLE(insert_after), x, y, 0, 0, flags)
        )

    def show_window(self, hwnd: int, command: int) -> None:
        """``ShowWindow``; its result is the previous visibility, not success."""
        self._user32.ShowWindow(_HANDLE(hwnd), command)

    def destroy_window(self, hwnd: int) -> None:
        """``DestroyWindow``."""
        self._user32.DestroyWindow(_HANDLE(hwnd))

    def window_above(self, hwnd: int) -> int:
        """The window directly above *hwnd* in the z-order, or 0."""
        return int(self._user32.GetWindow(_HANDLE(hwnd), GW_HWNDPREV) or 0)

    def is_window(self, hwnd: int) -> bool:
        """``IsWindow``."""
        return bool(self._user32.IsWindow(_HANDLE(hwnd)))

    def is_visible(self, hwnd: int) -> bool:
        """``IsWindowVisible``."""
        return bool(self._user32.IsWindowVisible(_HANDLE(hwnd)))

    def is_iconic(self, hwnd: int) -> bool:
        """``IsIconic``: minimized."""
        return bool(self._user32.IsIconic(_HANDLE(hwnd)))

    def is_cloaked(self, hwnd: int) -> "bool | None":
        """Whether DWM cloaks *hwnd*, or ``None`` when that cannot be read."""
        value = wintypes.DWORD(0)
        result = self._libs["dwmapi"].DwmGetWindowAttribute(
            _HANDLE(hwnd), DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value)
        )
        return bool(value.value) if result == S_OK else None

    def ex_style(self, hwnd: int) -> "int | None":
        """The extended style of *hwnd*, or ``None`` when it cannot be read."""
        _ct.set_last_error(0)
        value = int(self._user32.GetWindowLongW(_HANDLE(hwnd), GWL_EXSTYLE))
        if value == 0 and _ct.get_last_error():
            return None
        return value & 0xFFFFFFFF

    def pump(self, seconds: float) -> None:
        """Dispatch this thread's window messages for *seconds*."""
        user32 = self._user32
        deadline = time.monotonic() + max(seconds, 0.0)
        message = MSG()
        while True:
            while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, PM_REMOVE):
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return
            user32.MsgWaitForMultipleObjects(
                0, None, False, max(int(remaining * 1000.0), 1), QS_ALLINPUT
            )


class Win32CursorWindow(GlideWindow):
    """The click-through, no-activate, capture-excluded cursor window.

    Built lazily by :meth:`ensure`, once: a window that could not be built is not
    retried on every frame. It is shown only through :meth:`_pin`, which puts it
    directly above the target window and hides it instead whenever that window is
    not one the cursor may sit on.
    """

    def __init__(self, api: Any) -> None:
        super().__init__(api.virtual_screen())
        self._api = api
        self._hwnd = 0
        self._failed = False
        self._scale = min(
            max(api.system_dpi() / float(USER_DEFAULT_SCREEN_DPI), GLYPH_SCALE_RANGE[0]),
            GLYPH_SCALE_RANGE[1],
        )
        # Where the window's top-left corner goes, in physical pixels.
        self._origin = (0, 0)

    def ensure(self) -> bool:
        if self._hwnd:
            return True
        if self._failed:
            return False
        try:
            self._build()
        except Exception:
            logger.debug("overlay: window construction failed", exc_info=True)
        if not self._hwnd:
            self._failed = True
        return bool(self._hwnd)

    def _build(self) -> None:
        """Make the window, keep it out of captures, and give it the glyph."""
        api = self._api
        width, height, pixels = glyph_bitmap(self._scale)
        hwnd = api.create_window(OVERLAY_EX_STYLE, WS_POPUP, width, height)
        if not hwnd:
            return
        # A cursor a capture could show is not drawn at all, and a window that failed
        # either step, by its answer or by raising, is destroyed here.
        kept = False
        try:
            kept = api.exclude_from_capture(hwnd) and api.paint(hwnd, pixels, width, height)
        finally:
            if not kept:
                api.destroy_window(hwnd)
        if kept:
            self._hwnd = hwnd

    def window_number(self) -> int:
        """The window's handle, or 0. The ready line reports it."""
        return self._hwnd if self.ensure() else 0

    def target_drawable(self, target: int) -> bool:
        """Whether the cursor may sit directly above window *target*.

        Not when it is gone, hidden, minimized, cloaked or topmost, and not when any
        of that cannot be read: a cursor above a window the user cannot see, or in
        the topmost band, is worse than none.
        """
        api = self._api
        if target <= 0 or not api.is_window(target) or not api.is_visible(target):
            return False
        if api.is_iconic(target) or api.is_cloaked(target) is not False:
            return False
        style = api.ex_style(target)
        return style is not None and not style & WS_EX_TOPMOST

    def _pin(self) -> bool:
        target = self._target
        if not self.ensure() or not self.target_drawable(target):
            self.hide()
            return False
        api = self._api
        flags = SWP_BASE | SWP_SHOWWINDOW
        above = api.window_above(target)
        if above == self._hwnd:
            # Already directly above the target: show and move, keep the rank.
            insert_after = HWND_TOP
            flags |= SWP_NOZORDER
        elif not above:
            insert_after = HWND_TOP
        else:
            style = api.ex_style(above)
            if style is None:
                self.hide()
                return False
            # Beneath a topmost window, the target is the top of its band, so the
            # top of that band is directly above it.
            insert_after = HWND_TOP if style & WS_EX_TOPMOST else above
        if not self._visible:
            # A pulse cut short by a hide leaves its dip; start the next show clean.
            self._set_alpha(1.0)
        x, y = self._origin
        try:
            placed = api.set_window_pos(self._hwnd, insert_after, x, y, flags)
        except Exception:
            logger.debug("overlay: placing above the target failed", exc_info=True)
            placed = False
        if not placed:
            self.hide()
            return False
        self._visible = True
        return True

    def _place(self, x_top: float, y_top: float) -> None:
        px, py = self._clamp(x_top, y_top)
        self._origin = (
            int(round(px - CURSOR_HOTSPOT_X * self._scale)),
            int(round(py - CURSOR_HOTSPOT_Y * self._scale)),
        )
        if not (self._hwnd and self._visible):
            return
        try:
            self._api.set_window_pos(
                self._hwnd, HWND_TOP, self._origin[0], self._origin[1], SWP_BASE | SWP_NOZORDER
            )
        except Exception:
            logger.debug("overlay: place failed", exc_info=True)

    def _set_alpha(self, alpha: float) -> None:
        if not self._hwnd:
            return
        value = int(round(min(max(float(alpha), 0.0), 1.0) * 255.0))
        try:
            self._api.set_alpha(self._hwnd, value)
        except Exception:
            logger.debug("overlay: alpha failed", exc_info=True)

    def hide(self) -> None:
        if self._hwnd:
            try:
                self._api.show_window(self._hwnd, SW_HIDE)
            except Exception:
                logger.debug("overlay: hide failed", exc_info=True)
        self._visible = False

    def close(self) -> None:
        self.hide()
        if not self._hwnd:
            return
        try:
            self._api.destroy_window(self._hwnd)
        except Exception:
            logger.debug("overlay: close failed", exc_info=True)
        self._hwnd = 0

    def pump(self, seconds: float) -> None:
        try:
            self._api.pump(seconds)
        except Exception:
            logger.debug("overlay: message pump failed", exc_info=True)
            # Still yield the CPU, so a broken pump cannot turn into a spin.
            time.sleep(max(seconds, 0.0))


def glyph_bitmap(scale: float) -> "tuple[int, int, bytes]":
    """The tinted, white-edged arrow as ``(width, height, premultiplied BGRA rows)``.

    The same outline, tint and edge width the macOS child draws, at *scale* times
    its point size, top row first. Pure: no platform call, so it is tested anywhere.
    """
    if not (isinstance(scale, (int, float)) and math.isfinite(scale) and scale > 0.0):
        scale = 1.0
    width = int(math.ceil(CURSOR_GLYPH_WIDTH * scale))
    height = int(math.ceil(CURSOR_GLYPH_HEIGHT * scale))
    outline = [(x * scale, y * scale) for x, y in CURSOR_GLYPH_OUTLINE]
    edges = list(zip(outline, outline[1:] + outline[:1]))
    half_edge = CURSOR_EDGE_WIDTH * scale / 2.0
    tint = tuple(int(round(channel * 255.0)) for channel in CURSOR_TINT_RGB)
    samples = GLYPH_SUPERSAMPLE * GLYPH_SUPERSAMPLE
    out = bytearray(width * height * 4)
    for row in range(height):
        for col in range(width):
            red = green = blue = covered = 0
            for step in range(samples):
                sx = col + (step % GLYPH_SUPERSAMPLE + 0.5) / GLYPH_SUPERSAMPLE
                sy = row + (step // GLYPH_SUPERSAMPLE + 0.5) / GLYPH_SUPERSAMPLE
                if _near_edge(sx, sy, edges, half_edge):
                    red, green, blue, covered = red + 255, green + 255, blue + 255, covered + 1
                elif _inside(sx, sy, outline):
                    red, green, blue = red + tint[0], green + tint[1], blue + tint[2]
                    covered += 1
            if covered:
                at = (row * width + col) * 4
                out[at : at + 4] = bytes(
                    (
                        blue // samples,
                        green // samples,
                        red // samples,
                        (covered * 255) // samples,
                    )
                )
    return width, height, bytes(out)


def _inside(x: float, y: float, polygon: "Sequence[tuple[float, float]]") -> bool:
    """Even-odd point-in-polygon."""
    inside = False
    last = polygon[-1]
    for point in polygon:
        if (point[1] > y) != (last[1] > y):
            crossing = (last[0] - point[0]) * (y - point[1]) / (last[1] - point[1]) + point[0]
            if x < crossing:
                inside = not inside
        last = point
    return inside


def _near_edge(
    x: float,
    y: float,
    edges: "Sequence[tuple[tuple[float, float], tuple[float, float]]]",
    reach: float,
) -> bool:
    """Whether ``(x, y)`` lies within *reach* of any edge segment."""
    for (ax, ay), (bx, by) in edges:
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = 0.0 if length == 0.0 else min(max(((x - ax) * dx + (y - ay) * dy) / length, 0.0), 1.0)
        if math.hypot(x - (ax + t * dx), y - (ay + t * dy)) <= reach:
            return True
    return False


def main(argv: "Sequence[str] | None" = None) -> int:
    """Entry point on Windows: build the Win32 window and serve it. Returns 0.

    0 on every path, including "not Windows" and "the libraries did not load": a
    non-zero exit would make the supervisor log a failure for a cosmetic child that
    correctly declined to run.
    """
    del argv  # No options: every parameter arrives on stdin.
    if not platform_compat.IS_WINDOWS:
        sys.stderr.write("this cursor overlay module is Windows-only; nothing to do\n")
        return 0
    try:
        api = Win32Api()
    except Exception:
        logger.debug("overlay: Win32 calls unavailable", exc_info=True)
        sys.stderr.write("cursor overlay: the Win32 window calls are unavailable\n")
        return 0
    return serve(Win32CursorWindow(api))


if __name__ == "__main__":  # pragma: no cover - process entry point
    logging.basicConfig(level=os.environ.get("KIROCREW_LOG_LEVEL", "WARNING"))
    sys.exit(main(sys.argv[1:]))
