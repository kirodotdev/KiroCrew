"""Fakes and stubs for the macOS real-pointer guard (``computer_use/point_guard_macos.py``).

Two layers, for the two kinds of test that read the guard's facts:

* :class:`FakeHitTest` puts the six symbols the guard binds (the system-wide element,
  the hit test and the pid read, the display lookup and its bounds, the button state)
  on the fake ApplicationServices and CoreGraphics libraries of
  ``test_computer_use_ffi.py``. ``_Fakes`` installs one on every fake framework set, so
  the one bind pass finds every required symbol and a test can drive the real
  ``macos_ffi`` bodies. Its defaults fail closed: no element at any point, no display
  and no button held.
* the ``point_facts`` fixture stubs the same facts one level up, on the ``macos_ffi``
  facade, for tests of the verdict and of the driver: one display, no held button, the
  executable paths a test names, and a hit test that agrees with the window list
  unless a test stages its own answer at a point. Requested by name, never autouse.

The stubs are installed with ``raising=False`` so the same tests can run against a tree
that predates the guard and show what it refused there;
``test_computer_use_point_guard_macos.py`` pins that every stubbed name exists on the
facade, so a misspelt stub cannot go unnoticed. This module is never collected, and it
imports nothing from ``test_computer_use_ffi``, which imports it.
"""

from __future__ import annotations

import contextlib
from typing import Any, Iterator

import pytest

from kiro_crew.computer_use import macos_ffi

#: The display the recorded window lists were taken on, and the stubs' default.
DISPLAY = (0.0, 0.0, 1728.0, 1117.0)
#: ``kAXErrorNoValue``: what the hit test answers over the Dock's edge band.
AX_ERR_NO_VALUE = -25212
#: ``kAXErrorIllegalArgument``: what ``_AXUIElementGetWindow`` answers for a non-window.
AX_ERR_ILLEGAL_ARGUMENT = -25201
#: The facade names :class:`PointFacts` replaces.
STUBBED_FACTS = (
    "display_bounds_at",
    "mouse_button_down",
    "executable_path",
    "ax_system_wide",
    "ax_element_at",
)


class _Fn:
    """A fake ctypes function: callable, and it accepts ``restype`` and ``argtypes``."""

    def __init__(self, fn: Any) -> None:
        self._fn = fn
        self.restype = None
        self.argtypes = None

    def __call__(self, *args: Any) -> Any:
        return self._fn(*args)


def _value(arg: Any) -> Any:
    """The value of a ctypes scalar, or the plain value a caller passed."""
    return getattr(arg, "value", arg)


def _write(out_ref: Any, value: Any) -> None:
    """Write *value* through a ``ctypes.byref`` out-parameter."""
    target = getattr(out_ref, "_obj", None)
    if target is not None:
        target.value = value


def _contains(bounds: Any, x: float, y: float) -> bool:
    left, top, width, height = bounds
    return left <= x < left + width and top <= y < top + height


class FakeHitTest:
    """The guard's six bound symbols, on one fake AX library and one fake CG library.

    Elements live on the fake AX library's heap, so the hit test honours the Create
    Rule the real one follows: each copy mints a fresh handle naming the staged
    element, and ``heap.live`` shows whether the caller released it.
    """

    def __init__(self, ax: Any, cg: Any) -> None:
        self._ax = ax
        self.calls: list[tuple[str, tuple]] = []
        #: ``(x, y)`` -> the staged element there, or the AX error the copy answers.
        self.elements: dict[tuple[float, float], int] = {}
        #: Element handle -> the pid ``AXUIElementGetPid`` reports for it.
        self.pids: dict[int, int] = {}
        #: The pid of every other element, the app of the snapshot tests. 0 answers an error.
        self.other_pid = 4242
        #: Element handle -> the id ``_AXUIElementGetWindow`` reports for it.
        self.window_ids: dict[int, int] = {}
        #: ``(display_id, (left, top, width, height))``, searched in order.
        self.displays: list[tuple[int, tuple[float, float, float, float]]] = []
        #: The ``CGError`` ``CGGetDisplaysWithPoint`` answers; non-zero fails the call.
        self.display_error = 0
        #: ``CGMouseButton`` numbers reported as held.
        self.held: set[int] = set()
        #: Buttons held over Screen Sharing: the combined session state alone has them.
        self.held_remotely: set[int] = set()
        #: Every system-wide element handed out, and every element a hit test copied out.
        self.system_wide: list[int] = []
        self.copies: list[int] = []
        ax.AXUIElementCreateSystemWide = _Fn(self._create_system_wide)
        ax.AXUIElementCopyElementAtPosition = _Fn(self._element_at)
        ax.AXUIElementGetPid = _Fn(self._get_pid)
        cg.CGGetDisplaysWithPoint = _Fn(self._displays_with_point)
        cg.CGDisplayBounds = _Fn(self._display_bounds)
        cg.CGEventSourceButtonState = _Fn(self._button_state)

    # ── staging ──

    def element(self, pid: int) -> int:
        """A new element on the heap, owned by *pid*."""
        handle = self._ax.heap.new(self._ax.AXUIElementGetTypeID(), None)
        self.pids[handle] = pid
        return handle

    def stage(self, x: float, y: float, pid: int, *, window_id: int = 0) -> int:
        """Put an element of *pid* at ``(x, y)``, inside a window with *window_id*.

        A non-zero *window_id* gives the element an ``AXWindow`` attribute naming a
        window element with that id. Use :meth:`enable_window_ids` too, since
        ``_AXUIElementGetWindow`` is an optional symbol the fake does not carry unless
        asked.
        """
        handle = self.element(pid)
        if window_id:
            window = self.element(pid)
            self.window_ids[window] = window_id
            self._ax.attrs[(handle, "AXWindow")] = window
        self.elements[(float(x), float(y))] = handle
        return handle

    def enable_window_ids(self) -> None:
        """Install the optional ``_AXUIElementGetWindow`` on the fake AX library."""
        self._ax._AXUIElementGetWindow = _Fn(self._get_window)

    # ── the fakes ──

    def _create_system_wide(self) -> int:
        handle = self._ax.heap.new(self._ax.AXUIElementGetTypeID(), "system-wide")
        self.system_wide.append(handle)
        self.calls.append(("AXUIElementCreateSystemWide", (handle,)))
        return handle

    def _element_at(self, elem: Any, x: Any, y: Any, out_ref: Any) -> int:
        point = (float(_value(x)), float(_value(y)))
        self.calls.append(("AXUIElementCopyElementAtPosition", (_value(elem), point)))
        staged = self.elements.get(point, AX_ERR_NO_VALUE)
        if staged < 0:
            return staged
        fresh = self._ax.heap.new(self._ax.AXUIElementGetTypeID(), None, origin=staged)
        self.copies.append(fresh)
        _write(out_ref, fresh)
        return 0

    def _get_pid(self, elem: Any, out_ref: Any) -> int:
        identity = self._ax.heap.identity(elem)
        self.calls.append(("AXUIElementGetPid", (identity,)))
        pid = self.pids.get(identity, self.other_pid)
        if not pid:
            return AX_ERR_ILLEGAL_ARGUMENT
        _write(out_ref, pid)
        return 0

    def _get_window(self, elem: Any, out_ref: Any) -> int:
        window_id = self.window_ids.get(self._ax.heap.identity(elem))
        if window_id is None:
            return AX_ERR_ILLEGAL_ARGUMENT
        _write(out_ref, window_id)
        return 0

    def _displays_with_point(self, point: Any, limit: Any, ids_ref: Any, count_ref: Any) -> int:
        self.calls.append(("CGGetDisplaysWithPoint", ((point.x, point.y), _value(limit))))
        if self.display_error:
            return self.display_error
        for display_id, rect in self.displays:
            if _contains(rect, point.x, point.y):
                _write(ids_ref, display_id)
                _write(count_ref, 1)
                return 0
        _write(count_ref, 0)
        return 0

    def _display_bounds(self, display_id: Any) -> Any:
        self.calls.append(("CGDisplayBounds", (_value(display_id),)))
        for known, (left, top, width, height) in self.displays:
            if known == _value(display_id):
                return macos_ffi.CGRect(
                    macos_ffi.CGPoint(left, top), macos_ffi.CGSize(width, height)
                )
        return macos_ffi.CGRect()

    def _button_state(self, state: Any, button: Any) -> bool:
        self.calls.append(("CGEventSourceButtonState", (_value(state), _value(button))))
        return _value(button) in (self.held | (self.held_remotely if _value(state) == 0 else set()))


class PointFacts:
    """The facts the guard reads, stubbed on the ``macos_ffi`` facade.

    Each attribute is the answer the matching fact gives, and an exception instance
    there is raised instead. ``hits`` maps a point to what accessibility names there (an
    ``AXHit``, ``None`` or an exception); any other point gets the answer that agrees
    with the window list: the first layer-0 window containing it, its window id given
    only to the pid that asked, as ``macos_ffi.ax_element_at`` does. ``displays_at``
    does the same for the display lookup: a point there gets its own answer (bounds,
    ``None`` or an exception), and any other point gets ``display``.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.display: Any = DISPLAY
        self.button_down: Any = False
        self.paths: dict[int, str] = {}
        self.hits: dict[tuple[float, float], Any] = {}
        self.displays_at: dict[tuple[float, float], Any] = {}
        self.windows: "list[Any] | None" = None
        self.window_list_reads = 0
        self.system_wide_opened = 0
        self.asked: list[tuple[float, float, int]] = []
        for name, stub in (
            ("display_bounds_at", self._display_at),
            ("mouse_button_down", self._button),
            ("executable_path", self._executable),
            ("ax_system_wide", self._system_wide),
            ("ax_element_at", self._element_at),
        ):
            monkeypatch.setattr(macos_ffi, name, stub, raising=False)

    def use_windows(self, windows: "list[Any]") -> None:
        """Serve *windows* as the window list, counting each read."""
        self.windows = list(windows)

        def read() -> "list[Any]":
            self.window_list_reads += 1
            return list(self.windows or [])

        self._monkeypatch.setattr(macos_ffi, "window_list", read)

    def agreeing_hit(self, x: float, y: float, pid: int) -> Any:
        """What accessibility names at ``(x, y)`` when it agrees with the window list."""
        windows = self.windows if self.windows is not None else macos_ffi.window_list()
        for info in windows:
            if info.layer != macos_ffi.CG_WINDOW_LAYER_NORMAL or info.bounds is None:
                continue
            if _contains(info.bounds, x, y):
                window_id = info.window_id if info.pid == pid else 0
                return macos_ffi.AXHit(pid=info.pid, window_id=window_id)
        return None

    @staticmethod
    def _answer(value: Any) -> Any:
        if isinstance(value, BaseException):
            raise value
        return value

    def _display_at(self, x: float, y: float) -> Any:
        point = (float(x), float(y))
        if point in self.displays_at:
            return self._answer(self.displays_at[point])
        display = self._answer(self.display)
        if display is None or not _contains(display, x, y):
            return None
        return display

    def _button(self) -> bool:
        return bool(self._answer(self.button_down))

    def _executable(self, pid: int) -> str:
        return self._answer(self.paths.get(int(pid), ""))

    @contextlib.contextmanager
    def _system_wide(self) -> Iterator[object]:
        self.system_wide_opened += 1
        yield object()

    def _element_at(self, system_wide: Any, x: float, y: float, pid: int) -> Any:
        self.asked.append((float(x), float(y), int(pid)))
        point = (float(x), float(y))
        if point in self.hits:
            return self._answer(self.hits[point])
        return self.agreeing_hit(point[0], point[1], int(pid))


@pytest.fixture(name="point_facts")
def point_facts_fixture(monkeypatch: pytest.MonkeyPatch) -> PointFacts:
    """Stub the guard's facts on the facade (see :class:`PointFacts`)."""
    return PointFacts(monkeypatch)
