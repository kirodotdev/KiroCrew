"""The Windows cursor child's Win32 calls: what each ``Win32Api`` method hands the system.

``test_computer_use_overlay_windows.py`` drives the cursor window through a fake with
``Win32Api``'s methods. This file tests the layer under that: ``Win32Api`` itself,
built against stand-in libraries loaded through the module's own ``_ct`` seam, so
it runs on every platform and loads no DLL.

* **Binding.** All four libraries load with the last error kept, every symbol the
  system exports gets both halves of its signature, and one it lacks is skipped.
* **The window.** The class routes every message to ``DefWindowProcW``, a class this
  process registered already is reused, and any other refusal makes no window.
* **The glyph.** ``paint`` copies at most one bitmap of pixels, hands the layered
  window an opaque per-pixel-alpha blend, and releases every GDI object it took,
  in GDI's order, on every path, including a call that raises.
* **The reads.** Cloaking and the extended style read as ``None`` when they cannot
  be read, and an error left by an earlier call is not read as this one's.
* **The pump.** Queued messages are dispatched, then it waits on input for only the
  time that is left, on a clock the test owns.
"""

from __future__ import annotations

import ctypes
import importlib
from ctypes import wintypes

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use.types import FALLBACK_SCREEN_HEIGHT, FALLBACK_SCREEN_WIDTH

OWN = 0x777
TARGET = 0x500
ABOVE = 0x600
SCREEN_DC = 0xD100
MEMORY_DC = 0xD200
BITMAP = 0xB100
PREVIOUS_BITMAP = 0xB0FF
INSTANCE = 0x40000000
WNDPROC = 0x7FF01000
CLASS_ATOM = 0xC001
ERROR_INVALID_PARAMETER = 87
ERROR_INVALID_WINDOW_HANDLE = 1400
E_INVALIDARG = -2147024809
DWM_CLOAKED_SHELL = 2
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_USER = 0x0400
#: More waits than any test below needs: a pump that loops past this fails fast.
MAX_WAITS = 16


def _win():
    """The child under test, imported when called so this module collects without it."""
    return importlib.import_module("kiro_crew.computer_use.overlay_win_proc")


def _value(arg):
    """A call argument as what it carries: a handle's number, a reference's target."""
    if isinstance(arg, ctypes.c_void_p):
        return arg.value
    target = getattr(arg, "_obj", None)  # what ``ctypes.byref`` points at
    return arg if target is None else target


def _values(call: tuple) -> tuple:
    return tuple(_value(arg) for arg in call)


class _Symbol:
    """One exported function: records each call and answers through ``answer``."""

    def __init__(self, name: str, log: list, answer) -> None:
        self.name = name
        self.answer = answer
        self.restype = None
        self.argtypes = None
        self.calls: list[tuple] = []
        self._log = log

    def __call__(self, *args):
        self.calls.append(args)
        self._log.append(self.name)
        return self.answer(*args)


class _Library:
    """A loaded library: one attribute per symbol it exports, and no other."""

    def __init__(self, symbols: dict) -> None:
        self.symbols = symbols

    def __getattr__(self, name: str):
        try:
            return self.__dict__["symbols"][name]
        except KeyError:
            raise AttributeError(name) from None


class _Ctypes:
    """The ``ctypes`` names the module reaches through ``_ct``."""

    def __init__(self, libraries: dict) -> None:
        self.libraries = libraries
        self.loaded: list[tuple[str, bool]] = []
        self.last_error = 0

    def WinDLL(self, name: str, use_last_error: bool = False):
        self.loaded.append((name, use_last_error))
        return self.libraries[name]

    def set_last_error(self, value: int) -> int:
        previous, self.last_error = self.last_error, value
        return previous

    def get_last_error(self) -> int:
        return self.last_error


class FakeWindows:
    """user32, gdi32, kernel32 and dwmapi, answering as a working desktop does.

    A test changes one answer with :meth:`answer`; ``log`` names every call in order.
    """

    def __init__(self) -> None:
        win = _win()
        self.log: list[str] = []
        self.metrics = {
            win.SM_XVIRTUALSCREEN: -1920,
            win.SM_YVIRTUALSCREEN: 0,
            win.SM_CXVIRTUALSCREEN: 3840,
            win.SM_CYVIRTUALSCREEN: 1080,
        }
        #: The memory ``CreateDIBSection`` hands out, and its spare bytes past the bitmap.
        self.dib: ctypes.Array | None = None
        self.dib_spare = 0
        self.queue: list[int] = []
        self.waits: list[tuple] = []
        self.on_wait = None
        self.ctypes = _Ctypes({})
        defaults = {
            "SetThreadDpiAwarenessContext": lambda context: 0x10,
            "GetDpiForSystem": lambda: 96,
            "GetSystemMetrics": lambda index: self.metrics[index],
            "RegisterClassExW": lambda wndclass: CLASS_ATOM,
            "CreateWindowExW": lambda *args: OWN,
            "DestroyWindow": lambda hwnd: 1,
            "SetWindowDisplayAffinity": lambda hwnd, affinity: 1,
            "SetWindowPos": lambda *args: 1,
            "ShowWindow": lambda hwnd, command: 1,
            "GetWindow": lambda hwnd, relation: ABOVE,
            "IsWindow": lambda hwnd: 1,
            "IsWindowVisible": lambda hwnd: 1,
            "IsIconic": lambda hwnd: 0,
            "GetWindowLongW": lambda hwnd, index: 0x100,
            "GetDC": lambda hwnd: SCREEN_DC,
            "ReleaseDC": lambda hwnd, dc: 1,
            "UpdateLayeredWindow": lambda *args: 1,
            "PeekMessageW": self._peek,
            "TranslateMessage": lambda message: 0,
            "DispatchMessageW": lambda message: 0,
            "MsgWaitForMultipleObjects": self._wait,
            "CreateCompatibleDC": lambda dc: MEMORY_DC,
            "CreateDIBSection": self._dib_section,
            "SelectObject": lambda dc, obj: PREVIOUS_BITMAP if obj == BITMAP else BITMAP,
            "DeleteObject": lambda obj: 1,
            "DeleteDC": lambda dc: 1,
            "GetModuleHandleW": lambda name: INSTANCE,
            "DwmGetWindowAttribute": self._cloaked_attribute(win.S_OK, 0),
        }
        libraries: dict[str, dict] = {"user32": {}, "gdi32": {}, "kernel32": {}, "dwmapi": {}}
        for lib, symbol, _restype, _argtypes in win._SPECS:
            libraries[lib][symbol] = _Symbol(symbol, self.log, defaults[symbol])
        # An address, not a call: the class points at it and the child never calls it.
        libraries["user32"]["DefWindowProcW"] = WNDPROC
        self.ctypes.libraries = {name: _Library(symbols) for name, symbols in libraries.items()}

    def symbol(self, name: str) -> _Symbol:
        for library in self.ctypes.libraries.values():
            if name in library.symbols:
                return library.symbols[name]
        raise KeyError(name)

    def answer(self, name: str, answer) -> None:
        self.symbol(name).answer = answer

    def calls(self, name: str) -> list[tuple]:
        return [_values(call) for call in self.symbol(name).calls]

    def drop(self, lib: str, name: str) -> None:
        """Make *lib* not export *name*, as an older Windows does not."""
        del self.ctypes.libraries[lib].symbols[name]

    def _dib_section(self, dc, info, usage, bits, section, offset):
        self.dib = ctypes.create_string_buffer(
            b"\xee" * (self._bitmap_bytes(info) + self.dib_spare)
        )
        _value(bits).value = ctypes.addressof(self.dib)
        return BITMAP

    @staticmethod
    def _bitmap_bytes(info) -> int:
        header = _value(info).bmiHeader
        return header.biWidth * abs(header.biHeight) * header.biBitCount // 8

    @staticmethod
    def _cloaked_attribute(result: int, cloaked: int):
        def _read(hwnd, attribute, out, size):
            _value(out).value = cloaked
            return result

        return _read

    def _peek(self, message, hwnd, first, last, remove):
        if not self.queue:
            return 0
        _value(message).message = self.queue.pop(0)
        return 1

    def _wait(self, count, handles, wait_all, milliseconds, mask):
        self.waits.append((count, handles, wait_all, milliseconds, mask))
        assert len(self.waits) < MAX_WAITS, self.waits
        if self.on_wait is not None:
            self.on_wait(milliseconds)
        return 0


@pytest.fixture
def windows(monkeypatch) -> FakeWindows:
    fake = FakeWindows()
    monkeypatch.setattr(_win(), "_ct", fake.ctypes)
    return fake


@pytest.fixture
def api(windows):
    return _win().Win32Api()


# ── binding the libraries ──


class TestBindingTheLibraries:
    def test_every_library_loads_with_its_last_error_kept(self, windows, api):
        libraries = {lib for lib, _symbol, _restype, _argtypes in _win()._SPECS}
        assert libraries
        assert sorted(windows.ctypes.loaded) == sorted((lib, True) for lib in libraries)

    def test_every_symbol_gets_both_halves_of_its_signature(self, windows, api):
        for lib, symbol, restype, argtypes in _win()._SPECS:
            bound = windows.ctypes.libraries[lib].symbols[symbol]
            assert bound.restype is restype, symbol
            assert bound.argtypes is argtypes, symbol

    def test_a_symbol_the_system_lacks_is_skipped_and_its_default_used(self, windows):
        windows.drop("user32", "GetDpiForSystem")
        assert _win().Win32Api().system_dpi() == _win().USER_DEFAULT_SCREEN_DPI

    def test_building_it_makes_the_thread_per_monitor_aware(self, windows, api):
        v2 = ctypes.c_void_p(_win().DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2).value
        assert windows.calls("SetThreadDpiAwarenessContext") == [(v2,)]

    def test_a_failing_dpi_setter_means_no_window_and_a_clean_exit(
        self, windows, monkeypatch, capsys
    ):
        def _refuse(context):
            windows.ctypes.last_error = ERROR_INVALID_PARAMETER
            return 0

        windows.answer("SetThreadDpiAwarenessContext", _refuse)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        assert _win().main([]) == 0
        assert "unavailable" in capsys.readouterr().err
        assert windows.calls("CreateWindowExW") == []


# ── the metrics ──


class TestTheMetrics:
    @pytest.mark.parametrize("dpi, expected", [(144, 144), (0, 96)])
    def test_the_system_dpi_and_the_default_for_no_answer(self, windows, api, dpi, expected):
        windows.answer("GetDpiForSystem", lambda: dpi)
        assert api.system_dpi() == expected

    def test_the_virtual_screen_spans_every_monitor_in_physical_pixels(self, api):
        screen = api.virtual_screen()
        assert screen == (-1920.0, 0.0, 3840.0, 1080.0)
        assert all(isinstance(part, float) for part in screen)

    @pytest.mark.parametrize(
        "metric, value", [("SM_CXVIRTUALSCREEN", 0), ("SM_CYVIRTUALSCREEN", -1)]
    )
    def test_an_empty_virtual_screen_falls_back(self, windows, api, metric, value):
        windows.metrics[getattr(_win(), metric)] = value
        assert api.virtual_screen() == (0.0, 0.0, FALLBACK_SCREEN_WIDTH, FALLBACK_SCREEN_HEIGHT)


# ── the window ──


class TestCreatingTheWindow:
    def test_the_class_sends_every_message_to_the_default_procedure(self, windows, api):
        win = _win()
        seen: list[tuple] = []

        def _register(ref):
            wndclass = _value(ref)
            seen.append(
                (
                    wndclass.cbSize,
                    wndclass.lpfnWndProc,
                    wndclass.hInstance,
                    wndclass.lpszClassName,
                )
            )
            return CLASS_ATOM

        windows.answer("RegisterClassExW", _register)
        assert api.create_window(win.OVERLAY_EX_STYLE, win.WS_POPUP, 22, 30) == OWN
        assert seen == [(ctypes.sizeof(win.WNDCLASSEXW), WNDPROC, INSTANCE, win.WINDOW_CLASS)]
        assert windows.calls("GetModuleHandleW") == [(None,)]
        assert windows.calls("CreateWindowExW") == [
            (
                win.OVERLAY_EX_STYLE,
                win.WINDOW_CLASS,
                "",
                win.WS_POPUP,
                0,
                0,
                22,
                30,
                None,
                None,
                INSTANCE,
                None,
            )
        ]

    def test_a_class_this_process_registered_already_is_reused(self, windows, api):
        def _exists(ref):
            windows.ctypes.last_error = _win().ERROR_CLASS_ALREADY_EXISTS
            return 0

        windows.answer("RegisterClassExW", _exists)
        assert api.create_window(_win().OVERLAY_EX_STYLE, _win().WS_POPUP, 22, 30) == OWN

    def test_any_other_registration_failure_makes_no_window(self, windows, api):
        def _refuse(ref):
            windows.ctypes.last_error = ERROR_INVALID_PARAMETER
            return 0

        windows.answer("RegisterClassExW", _refuse)
        assert api.create_window(_win().OVERLAY_EX_STYLE, _win().WS_POPUP, 22, 30) == 0
        assert windows.calls("CreateWindowExW") == []

    def test_an_earlier_calls_error_is_not_read_as_the_registrations(self, windows, api):
        windows.ctypes.last_error = _win().ERROR_CLASS_ALREADY_EXISTS
        windows.answer("RegisterClassExW", lambda ref: 0)
        assert api.create_window(_win().OVERLAY_EX_STYLE, _win().WS_POPUP, 22, 30) == 0
        assert windows.calls("CreateWindowExW") == []

    def test_a_window_the_system_refuses_is_zero(self, windows, api):
        windows.answer("CreateWindowExW", lambda *args: None)
        assert api.create_window(_win().OVERLAY_EX_STYLE, _win().WS_POPUP, 22, 30) == 0

    @pytest.mark.parametrize("answer, expected", [(1, True), (0, False)])
    def test_it_asks_to_be_left_out_of_every_capture(self, windows, api, answer, expected):
        windows.answer("SetWindowDisplayAffinity", lambda hwnd, affinity: answer)
        assert api.exclude_from_capture(OWN) is expected
        assert windows.calls("SetWindowDisplayAffinity") == [(OWN, _win().WDA_EXCLUDEFROMCAPTURE)]


# ── the glyph ──


_CLEANUP = ("SelectObject", "DeleteObject", "DeleteDC", "ReleaseDC")


class TestPaintingTheGlyph:
    WIDTH, HEIGHT = 4, 3

    def _paint(self, api, pixels: bytes | None = None) -> bool:
        if pixels is None:
            pixels = bytes(range(self.WIDTH * self.HEIGHT * 4))
        return api.paint(OWN, pixels, self.WIDTH, self.HEIGHT)

    def test_the_rows_reach_the_layered_window_top_down_and_opaque(self, windows, api):
        win = _win()
        header: list[tuple] = []
        update: list[tuple] = []
        create_dib = windows.symbol("CreateDIBSection").answer

        def _dib(dc, info, usage, bits, section, offset):
            h = _value(info).bmiHeader
            header.append(
                (h.biSize, h.biWidth, h.biHeight, h.biPlanes, h.biBitCount, h.biCompression)
            )
            return create_dib(dc, info, usage, bits, section, offset)

        def _update(hwnd, dst, dst_point, size, src, src_point, key, blend, flags):
            s, p, b = _value(size), _value(src_point), _value(blend)
            update.append(
                (
                    _value(hwnd),
                    dst,
                    dst_point,
                    (s.cx, s.cy),
                    src,
                    (p.x, p.y),
                    key,
                    (b.BlendOp, b.BlendFlags, b.SourceConstantAlpha, b.AlphaFormat),
                    flags,
                )
            )
            return 1

        windows.answer("CreateDIBSection", _dib)
        windows.answer("UpdateLayeredWindow", _update)
        pixels = bytes(range(self.WIDTH * self.HEIGHT * 4))
        assert self._paint(api, pixels) is True
        assert windows.dib.raw[: len(pixels)] == pixels
        assert header == [
            (ctypes.sizeof(win.BITMAPINFOHEADER), self.WIDTH, -self.HEIGHT, 1, 32, win.BI_RGB)
        ]
        [(dc, _info, usage, _bits, section, offset)] = windows.calls("CreateDIBSection")
        assert (dc, usage, section, offset) == (SCREEN_DC, win.DIB_RGB_COLORS, None, 0)
        assert update == [
            (
                OWN,
                SCREEN_DC,
                None,
                (self.WIDTH, self.HEIGHT),
                MEMORY_DC,
                (0, 0),
                0,
                (win.AC_SRC_OVER, 0, 255, win.AC_SRC_ALPHA),
                win.ULW_ALPHA,
            )
        ]

    def test_it_puts_the_old_bitmap_back_before_deleting_its_own(self, windows, api):
        assert self._paint(api) is True
        assert windows.calls("SelectObject") == [
            (MEMORY_DC, BITMAP),
            (MEMORY_DC, PREVIOUS_BITMAP),
        ]
        assert windows.calls("DeleteObject") == [(BITMAP,)]
        assert windows.calls("DeleteDC") == [(MEMORY_DC,)]
        assert windows.calls("ReleaseDC") == [(None, SCREEN_DC)]
        # GDI refuses to delete a bitmap still selected into a DC.
        tail = [name for name in windows.log if name in _CLEANUP][-4:]
        assert tail == ["SelectObject", "DeleteObject", "DeleteDC", "ReleaseDC"]

    def test_a_longer_pixel_buffer_is_cut_to_the_bitmap(self, windows, api):
        windows.dib_spare = 8
        size = self.WIDTH * self.HEIGHT * 4
        assert self._paint(api, b"\x11" * (size + 8)) is True
        assert windows.dib.raw[:size] == b"\x11" * size
        assert windows.dib.raw[size : size + 8] == b"\xee" * 8

    @pytest.mark.parametrize(
        "symbol, answer, released",
        [
            ("GetDC", lambda hwnd: None, {}),
            ("CreateCompatibleDC", lambda dc: None, {"ReleaseDC": [(None, SCREEN_DC)]}),
            (
                "CreateDIBSection",
                lambda *args: None,
                {"DeleteDC": [(MEMORY_DC,)], "ReleaseDC": [(None, SCREEN_DC)]},
            ),
            (
                "CreateDIBSection",
                lambda *args: BITMAP,
                {
                    "DeleteObject": [(BITMAP,)],
                    "DeleteDC": [(MEMORY_DC,)],
                    "ReleaseDC": [(None, SCREEN_DC)],
                },
            ),
            (
                "UpdateLayeredWindow",
                lambda *args: 0,
                {
                    "SelectObject": [(MEMORY_DC, BITMAP), (MEMORY_DC, PREVIOUS_BITMAP)],
                    "DeleteObject": [(BITMAP,)],
                    "DeleteDC": [(MEMORY_DC,)],
                    "ReleaseDC": [(None, SCREEN_DC)],
                },
            ),
        ],
        ids=["no-screen-dc", "no-memory-dc", "no-bitmap", "no-bits", "refused"],
    )
    def test_a_failed_step_draws_nothing_and_releases_what_it_took(
        self, windows, api, symbol, answer, released
    ):
        windows.answer(symbol, answer)
        assert self._paint(api) is False
        for name in _CLEANUP:
            assert windows.calls(name) == released.get(name, []), name
        if symbol != "UpdateLayeredWindow":
            assert windows.calls("UpdateLayeredWindow") == []

    def test_an_update_that_raises_still_releases_everything(self, windows, api):
        def _raise(*args):
            raise OSError("UpdateLayeredWindow")

        windows.answer("UpdateLayeredWindow", _raise)
        with pytest.raises(OSError):
            self._paint(api)
        assert windows.calls("DeleteObject") == [(BITMAP,)]
        assert windows.calls("DeleteDC") == [(MEMORY_DC,)]
        assert windows.calls("ReleaseDC") == [(None, SCREEN_DC)]

    @pytest.mark.parametrize("answer, expected", [(1, True), (0, False)])
    def test_opacity_changes_only_the_constant_alpha(self, windows, api, answer, expected):
        win = _win()
        seen: list[tuple] = []

        def _update(hwnd, dst, dst_point, size, src, src_point, key, blend, flags):
            b = _value(blend)
            seen.append(
                (
                    _value(hwnd),
                    dst,
                    dst_point,
                    size,
                    src,
                    src_point,
                    key,
                    (b.BlendOp, b.BlendFlags, b.SourceConstantAlpha, b.AlphaFormat),
                    flags,
                )
            )
            return answer

        windows.answer("UpdateLayeredWindow", _update)
        assert api.set_alpha(OWN, 128) is expected
        assert seen == [
            (
                OWN,
                None,
                None,
                None,
                None,
                None,
                0,
                (win.AC_SRC_OVER, 0, 128, win.AC_SRC_ALPHA),
                win.ULW_ALPHA,
            )
        ]


# ── the one-call wrappers ──


class TestTheOneCallWrappers:
    @pytest.mark.parametrize(
        "method, args, symbol, answer, passed, expected",
        [
            (
                "set_window_pos",
                (OWN, ABOVE, 10, -20, 0x0211),
                "SetWindowPos",
                1,
                (OWN, ABOVE, 10, -20, 0, 0, 0x0211),
                True,
            ),
            (
                "set_window_pos",
                (OWN, ABOVE, 10, -20, 0x0211),
                "SetWindowPos",
                0,
                (OWN, ABOVE, 10, -20, 0, 0, 0x0211),
                False,
            ),
            ("show_window", (OWN, 0), "ShowWindow", 1, (OWN, 0), None),
            ("destroy_window", (OWN,), "DestroyWindow", 1, (OWN,), None),
            ("window_above", (TARGET,), "GetWindow", ABOVE, (TARGET, 3), ABOVE),
            ("window_above", (TARGET,), "GetWindow", None, (TARGET, 3), 0),
            ("is_window", (TARGET,), "IsWindow", 1, (TARGET,), True),
            ("is_window", (TARGET,), "IsWindow", 0, (TARGET,), False),
            ("is_visible", (TARGET,), "IsWindowVisible", 0, (TARGET,), False),
            ("is_iconic", (TARGET,), "IsIconic", 1, (TARGET,), True),
        ],
        ids=[
            "placed",
            "not-placed",
            "show",
            "destroy",
            "above",
            "nothing-above",
            "alive",
            "gone",
            "hidden",
            "minimized",
        ],
    )
    def test_each_hands_its_arguments_through_and_reads_the_answer(
        self, windows, api, method, args, symbol, answer, passed, expected
    ):
        windows.answer(symbol, lambda *call: answer)
        assert getattr(api, method)(*args) == expected
        assert windows.calls(symbol) == [passed]


# ── the reads that can fail ──


class TestTheReadsThatCanFail:
    @pytest.mark.parametrize(
        "result, cloaked, expected",
        [(0, DWM_CLOAKED_SHELL, True), (0, 0, False), (E_INVALIDARG, DWM_CLOAKED_SHELL, None)],
        ids=["cloaked", "not-cloaked", "unreadable"],
    )
    def test_cloaking_reads_as_none_when_the_attribute_cannot_be_read(
        self, windows, api, result, cloaked, expected
    ):
        windows.answer("DwmGetWindowAttribute", FakeWindows._cloaked_attribute(result, cloaked))
        assert api.is_cloaked(TARGET) is expected
        [(hwnd, attribute, out, size)] = windows.calls("DwmGetWindowAttribute")
        assert (hwnd, attribute) == (TARGET, _win().DWMWA_CLOAKED)
        # The size is the buffer's own: a DWORD, 4 bytes where the call exists.
        assert isinstance(out, wintypes.DWORD)
        assert size == ctypes.sizeof(out)

    @pytest.mark.parametrize(
        "value, error, expected",
        [(0x00040100, 0, 0x00040100), (-2147483640, 0, 0x80000008), (0, 0, 0), (0, 1400, None)],
        ids=["style", "top-bit-set", "no-style", "unreadable"],
    )
    def test_the_extended_style_is_unsigned_or_none(self, windows, api, value, error, expected):
        def _read(hwnd, index):
            windows.ctypes.last_error = error
            return value

        windows.answer("GetWindowLongW", _read)
        assert api.ex_style(TARGET) == expected
        assert windows.calls("GetWindowLongW") == [(TARGET, _win().GWL_EXSTYLE)]

    def test_an_earlier_calls_error_is_not_read_as_the_styles(self, windows, api):
        windows.ctypes.last_error = ERROR_INVALID_WINDOW_HANDLE
        windows.answer("GetWindowLongW", lambda hwnd, index: 0)
        assert api.ex_style(TARGET) == 0


# ── the message pump ──


class TestThePump:
    @pytest.fixture
    def clock(self, manual_clock, monkeypatch):
        manual_clock.install(monkeypatch, _win())
        return manual_clock

    @staticmethod
    def _handled(windows, name: str) -> list[int]:
        return [message.message for (message,) in windows.calls(name)]

    def test_queued_messages_go_out_then_it_waits_for_only_what_is_left(self, windows, api, clock):
        win = _win()
        windows.queue = [WM_TIMER, WM_USER]
        windows.answer(
            "TranslateMessage", lambda m: windows.log.append(f"translate:{_value(m).message}")
        )
        windows.answer(
            "DispatchMessageW", lambda m: windows.log.append(f"dispatch:{_value(m).message}")
        )

        def _wake_with_a_paint(milliseconds):
            if len(windows.waits) == 1:
                windows.queue.append(WM_PAINT)
                clock.advance(0.125)
            else:
                clock.advance(milliseconds / 1000.0)

        windows.on_wait = _wake_with_a_paint
        api.pump(0.25)
        handled = [entry for entry in windows.log if ":" in entry]
        assert handled == [
            f"translate:{WM_TIMER}",
            f"dispatch:{WM_TIMER}",
            f"translate:{WM_USER}",
            f"dispatch:{WM_USER}",
            f"translate:{WM_PAINT}",
            f"dispatch:{WM_PAINT}",
        ]
        assert windows.waits == [
            (0, None, False, 250, win.QS_ALLINPUT),
            (0, None, False, 125, win.QS_ALLINPUT),
        ]
        # Every message of this thread, of any window, removed as it is read.
        for _message, *peek_filter in windows.calls("PeekMessageW"):
            assert tuple(peek_filter) == (None, 0, 0, win.PM_REMOVE)

    @pytest.mark.parametrize("seconds", [0.0, -1.0])
    def test_no_time_left_drains_the_queue_once_and_never_waits(self, windows, api, clock, seconds):
        windows.queue = [WM_TIMER]
        api.pump(seconds)
        assert self._handled(windows, "DispatchMessageW") == [WM_TIMER]
        assert windows.waits == []

    def test_under_a_millisecond_left_still_waits_one(self, windows, api, clock):
        windows.on_wait = lambda milliseconds: clock.advance(milliseconds / 1000.0)
        api.pump(1 / 1024)
        assert [wait[3] for wait in windows.waits] == [1]
