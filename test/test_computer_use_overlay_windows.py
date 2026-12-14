"""The agent cursor on Windows: the child, its rank, its spawn, and the point check.

Run with no Win32: the window talks to a recording fake with the same methods as
``Win32Api``, so every claim below is about what the child ASKS Windows to do.

* **The rank.** The cursor window is layered, click-through, never activated and
  never topmost. It goes directly beneath the window just above the target, so it
  sits directly above the target; ``HWND_TOP`` only when nothing but topmost windows
  sits above the target. It hides when the target is gone, hidden, minimized,
  cloaked, topmost or unreadable, and every placement carries ``SWP_NOACTIVATE``.
* **Never in a capture.** A window the capture exclusion fails on is not drawn.
* **The spawn.** On Windows the supervisor runs ``overlay_win_proc`` with no console.
* **The point check.** ``hwnd_owns_point`` passes over the live child's own window,
  only while that child's pid owns it.
"""

from __future__ import annotations

import ast
import asyncio
import ctypes
import importlib
import io
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from computer_use_api_helpers import (  # noqa: F401 -- fixtures are requested by name
    _client,
    config_file_fixture,
    home_fixture,
    mock_sel_fixture,
    no_agent_spec_rewrite,
    no_real_probe,
    profiles_dir_fixture,
    state_file_fixture,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import apps_windows
from kiro_crew.computer_use import overlay as overlay_mod
from kiro_crew.computer_use import overlay_proc as proc_mod
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.overlay import CursorOverlay
from kiro_crew.computer_use.types import (
    CURSOR_HOTSPOT_X,
    CURSOR_HOTSPOT_Y,
    OVERLAY_CMD_KEY,
    OVERLAY_CMD_QUIT,
    OVERLAY_READY_LINE,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    AppRef,
    BackendStatus,
)

_PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "computer_use"
_WIN_PROC_FILE = _PACKAGE_ROOT / "overlay_win_proc.py"

TARGET = 0x500
ABOVE = 0x600
OWN = 0x777
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2


def _win():
    """The child under test, imported when called so this module collects without it."""
    return importlib.import_module("kiro_crew.computer_use.overlay_win_proc")


class FakeWin32:
    """Records what the window asks Windows for; each window's state is a dict."""

    def __init__(self, *, dpi: int = 96, screen=(0.0, 0.0, 1920.0, 1080.0)) -> None:
        self.dpi = dpi
        self.screen = screen
        self.windows: dict[int, dict] = {
            TARGET: {"above": ABOVE},
            ABOVE: {"above": 0},
        }
        self.created: list[tuple[int, int, int, int]] = []
        self.positions: list[tuple[int, int, int, int, int]] = []
        self.shows: list[tuple[int, int]] = []
        self.alphas: list[int] = []
        self.destroyed: list[int] = []
        self.excluded = True
        self.painted = True
        self.paints: list[tuple[int, int, int]] = []
        self.placed_ok = True

    def state(self, hwnd: int) -> dict:
        return self.windows.get(hwnd, {"alive": False})

    def system_dpi(self) -> int:
        return self.dpi

    def virtual_screen(self):
        return self.screen

    def create_window(self, ex_style: int, style: int, width: int, height: int) -> int:
        self.created.append((ex_style, style, width, height))
        return OWN

    def exclude_from_capture(self, hwnd: int) -> bool:
        return self.excluded

    def paint(self, hwnd: int, pixels: bytes, width: int, height: int) -> bool:
        self.paints.append((hwnd, width, height))
        return self.painted

    def set_alpha(self, hwnd: int, alpha: int) -> bool:
        self.alphas.append(alpha)
        return True

    def set_window_pos(self, hwnd, insert_after, x, y, flags) -> bool:
        self.positions.append((hwnd, insert_after, x, y, flags))
        return self.placed_ok

    def show_window(self, hwnd: int, command: int) -> None:
        self.shows.append((hwnd, command))

    def destroy_window(self, hwnd: int) -> None:
        self.destroyed.append(hwnd)

    def window_above(self, hwnd: int) -> int:
        return self.state(hwnd).get("above", 0)

    def is_window(self, hwnd: int) -> bool:
        return self.state(hwnd).get("alive", True)

    def is_visible(self, hwnd: int) -> bool:
        return self.state(hwnd).get("visible", True)

    def is_iconic(self, hwnd: int) -> bool:
        return self.state(hwnd).get("iconic", False)

    def is_cloaked(self, hwnd: int):
        return self.state(hwnd).get("cloaked", False)

    def ex_style(self, hwnd: int):
        # A window that does not exist has no style to read, as ``GetWindowLongW`` says.
        state = self.state(hwnd)
        return state.get("ex_style", 0) if state.get("alive", True) else None

    def pump(self, seconds: float) -> None:
        return None

    @property
    def shown(self) -> list:
        """Every placement that showed the window."""
        win = _win()
        return [p for p in self.positions if p[4] & win.SWP_SHOWWINDOW]


def _window(api: FakeWin32):
    return _win().Win32CursorWindow(api)


def _pin(api: FakeWin32, target: int = TARGET) -> bool:
    window = _window(api)
    window._target = target
    return window._pin()


# ── the window it makes ──


class TestTheWindowItMakes:
    def test_layered_click_through_no_activate_tool_window_never_topmost(self):
        win = _win()
        api = FakeWin32()
        assert _window(api).window_number() == OWN
        [(ex_style, style, _, _)] = api.created
        for bit in (
            win.WS_EX_LAYERED,
            win.WS_EX_TRANSPARENT,
            win.WS_EX_NOACTIVATE,
            win.WS_EX_TOOLWINDOW,
        ):
            assert ex_style & bit
        assert not ex_style & win.WS_EX_TOPMOST
        assert style == win.WS_POPUP

    @pytest.mark.parametrize("failing", ["excluded", "painted"])
    def test_a_window_a_capture_could_show_or_that_has_no_glyph_is_not_drawn(self, failing):
        api = FakeWin32()
        setattr(api, failing, False)
        window = _window(api)
        assert window.window_number() == 0
        assert api.destroyed == [OWN]
        # Built once: a failed window is not retried on every frame.
        assert window.ensure() is False
        assert len(api.created) == 1

    def test_the_glyph_is_drawn_at_the_system_dpi(self):
        api = FakeWin32(dpi=144)
        _window(api).window_number()
        [(_, _, width, height)] = api.created
        assert (width, height) == (33, 45)
        assert api.paints == [(OWN, 33, 45)]


# ── where it sits ──


class TestTheRank:
    def test_it_goes_directly_beneath_the_window_above_the_target(self):
        win = _win()
        api = FakeWin32()
        assert _pin(api) is True
        [(hwnd, insert_after, _, _, flags)] = api.positions
        assert (hwnd, insert_after) == (OWN, ABOVE)
        assert flags & win.SWP_NOACTIVATE and flags & win.SWP_SHOWWINDOW
        assert not flags & win.SWP_NOZORDER

    def test_already_directly_above_the_target_it_keeps_its_rank(self):
        win = _win()
        api = FakeWin32()
        api.windows[TARGET]["above"] = OWN
        assert _pin(api) is True
        [(_, _, _, _, flags)] = api.positions
        assert flags & win.SWP_NOZORDER

    @pytest.mark.parametrize(
        "above_state",
        [None, {"above": 0, "ex_style": 0x00000008}],
        ids=["nothing-above", "only-topmost-above"],
    )
    def test_the_top_of_the_band_only_when_the_target_is_the_top_of_it(self, above_state):
        win = _win()
        api = FakeWin32()
        if above_state is None:
            api.windows[TARGET]["above"] = 0
        else:
            api.windows[ABOVE] = above_state
        assert _pin(api) is True
        [(_, insert_after, _, _, _)] = api.positions
        assert insert_after == win.HWND_TOP

    @pytest.mark.parametrize(
        "change",
        [
            {"alive": False},
            {"visible": False},
            {"iconic": True},
            {"cloaked": True},
            {"cloaked": None},
            {"ex_style": 0x00000008},
            {"ex_style": None},
        ],
        ids=["gone", "hidden", "minimized", "cloaked", "cloak-unreadable", "topmost", "unreadable"],
    )
    def test_it_hides_instead_of_sitting_above_a_target_it_may_not(self, change):
        api = FakeWin32()
        api.windows[TARGET].update(change)
        assert _pin(api) is False
        assert api.shown == []
        assert api.shows == [(OWN, _win().SW_HIDE)]

    def test_no_target_hides(self):
        api = FakeWin32()
        assert _pin(api, target=0) is False
        assert api.shown == []

    def test_an_unreadable_window_above_hides(self):
        api = FakeWin32()
        api.windows[ABOVE]["ex_style"] = None
        assert _pin(api) is False
        assert api.shown == []

    def test_a_refused_placement_hides(self):
        api = FakeWin32()
        api.placed_ok = False
        assert _pin(api) is False
        assert api.shows[-1] == (OWN, _win().SW_HIDE)

    def test_every_placement_never_activates_and_never_asks_for_topmost(self):
        win = _win()
        api = FakeWin32()
        window = _window(api)
        window.move_along([(10.0, 10.0), (50.0, 60.0), (90.0, 90.0)], 100, TARGET)
        window.pulse_click(90.0, 90.0, 2, TARGET)
        window.keep_pinned()
        assert api.positions
        for _, insert_after, _, _, flags in api.positions:
            assert flags & win.SWP_NOACTIVATE
            assert insert_after not in (HWND_TOPMOST, HWND_NOTOPMOST)

    def test_a_target_that_closes_mid_glide_hides_the_cursor(self, monkeypatch):
        api = FakeWin32()
        window = _window(api)
        frames = [0]

        def _pump(seconds):
            frames[0] += 1
            if frames[0] == 2:
                api.windows[TARGET]["alive"] = False

        monkeypatch.setattr(api, "pump", _pump)
        window.move_along([(float(i), float(i)) for i in range(0, 400, 4)], 2000, TARGET)
        assert window.visible is False
        assert api.shows[-1] == (OWN, _win().SW_HIDE)


class TestWhereTheTipLands:
    def test_the_tip_is_the_point_at_the_dpi_scale(self):
        api = FakeWin32(dpi=144)
        window = _window(api)
        window._place(400.0, 300.0)
        window._target = TARGET
        assert window._pin() is True
        _, _, x, y, _ = api.positions[-1]
        assert (x, y) == (
            round(400.0 - CURSOR_HOTSPOT_X * 1.5),
            round(300.0 - CURSOR_HOTSPOT_Y * 1.5),
        )

    def test_a_point_on_a_monitor_left_of_the_primary_is_kept(self):
        api = FakeWin32(screen=(-1920.0, 0.0, 3840.0, 1080.0))
        window = _window(api)
        window._place(-500.0, 10.0)
        window._target = TARGET
        window._pin()
        _, _, x, _, _ = api.positions[-1]
        assert x == round(-500.0 - CURSOR_HOTSPOT_X)

    def test_a_click_pulse_dips_the_opacity_and_ends_opaque(self):
        api = FakeWin32()
        window = _window(api)
        window.pulse_click(100.0, 100.0, 1, TARGET)
        assert min(api.alphas) < 255
        assert api.alphas[-1] == 255


def _raises(calls: list):
    """A Win32 call that records its arguments and fails."""

    def _call(*args):
        calls.append(args)
        raise OSError("the call failed")

    return _call


class TestAFailingCallNeverRaises:
    """A cosmetic child: every Win32 failure is swallowed, and it errs toward hidden."""

    def test_a_window_whose_construction_raises_is_not_drawn_or_retried(self):
        api = FakeWin32()
        attempts: list = []
        api.create_window = _raises(attempts)
        window = _window(api)
        assert window.window_number() == 0
        assert window.ensure() is False
        assert len(attempts) == 1
        window.close()
        assert (api.shows, api.destroyed) == ([], [])

    @pytest.mark.parametrize("step", ["exclude_from_capture", "paint"])
    def test_a_window_made_then_a_step_that_raises_is_destroyed(self, step):
        """The window it made is destroyed, not left for the process exit to take."""
        api = FakeWin32()
        attempts: list = []
        setattr(api, step, _raises(attempts))
        window = _window(api)
        assert window.window_number() == 0
        assert window.ensure() is False
        assert len(attempts) == 1
        assert api.destroyed == [OWN]
        window.close()
        assert (api.shows, api.destroyed) == ([], [OWN])

    def test_no_window_made_means_no_glyph_and_nothing_drawn(self):
        api = FakeWin32()
        api.create_window = lambda *args: 0
        window = _window(api)
        assert window.window_number() == 0
        window.pulse_click(100.0, 100.0, 1, TARGET)
        assert (api.paints, api.destroyed, api.positions, api.alphas) == ([], [], [], [])

    def test_a_placement_that_raises_hides_the_cursor(self):
        api = FakeWin32()
        api.set_window_pos = _raises([])
        window = _window(api)
        window._target = TARGET
        assert window._pin() is False
        assert window.visible is False
        assert api.shows[-1] == (OWN, _win().SW_HIDE)

    def test_a_move_that_raises_keeps_the_point_for_the_next_placement(self):
        api = FakeWin32()
        window = _window(api)
        window._target = TARGET
        assert window._pin() is True
        working = api.set_window_pos
        failed: list = []
        api.set_window_pos = _raises(failed)
        window._place(200.0, 100.0)
        assert len(failed) == 1
        api.set_window_pos = working
        assert window._pin() is True
        _, _, x, y, _ = api.positions[-1]
        assert (x, y) == (round(200.0 - CURSOR_HOTSPOT_X), round(100.0 - CURSOR_HOTSPOT_Y))

    def test_opacity_before_any_window_asks_nothing(self):
        api = FakeWin32()
        _window(api)._set_alpha(0.5)
        assert api.alphas == []

    def test_opacity_is_clamped_to_one_byte(self):
        api = FakeWin32()
        window = _window(api)
        assert window.ensure() is True
        for alpha in (2.0, -1.0, 0.5):
            window._set_alpha(alpha)
        assert api.alphas == [255, 0, 128]

    def test_an_opacity_call_that_raises_is_swallowed(self):
        api = FakeWin32()
        failed: list = []
        api.set_alpha = _raises(failed)
        window = _window(api)
        assert window.ensure() is True
        window._set_alpha(0.5)
        assert failed == [(OWN, 128)]

    def test_a_hide_that_raises_still_counts_as_hidden(self):
        api = FakeWin32()
        window = _window(api)
        window._target = TARGET
        assert window._pin() is True
        api.show_window = _raises([])
        window.hide()
        assert window.visible is False
        # Hidden, so the between-commands re-pin does not show it again.
        placed = len(api.positions)
        window.keep_pinned()
        assert len(api.positions) == placed

    def test_close_releases_the_window_once(self):
        api = FakeWin32()
        window = _window(api)
        assert window.ensure() is True
        window.close()
        window.close()
        assert api.shows == [(OWN, _win().SW_HIDE)]
        assert api.destroyed == [OWN]

    def test_a_close_that_raises_still_lets_go_of_the_window(self):
        api = FakeWin32()
        attempts: list = []
        api.destroy_window = _raises(attempts)
        window = _window(api)
        assert window.ensure() is True
        window.close()
        window.close()
        assert attempts == [(OWN,)]

    def test_a_pump_that_raises_still_yields_for_the_frame(self, manual_clock, monkeypatch):
        win = _win()
        manual_clock.install(monkeypatch, win)
        api = FakeWin32()
        api.pump = _raises([])
        window = _window(api)
        window.pump(0.25)
        window.pump(-1.0)
        assert manual_clock.sleeps == (0.25, 0.0)


# ── the glyph ──


class TestTheGlyph:
    def test_premultiplied_rows_of_the_glyph_size(self):
        width, height, pixels = _win().glyph_bitmap(1.0)
        assert (width, height, len(pixels)) == (22, 30, 22 * 30 * 4)
        for at in range(0, len(pixels), 4):
            blue, green, red, alpha = pixels[at : at + 4]
            assert max(blue, green, red) <= alpha

    def test_tinted_inside_white_edged_and_clear_outside(self):
        width, _, pixels = _win().glyph_bitmap(1.0)

        def pixel(col, row):
            at = (row * width + col) * 4
            return tuple(pixels[at : at + 4])

        assert pixel(0, 0) == (0, 0, 0, 0)
        assert pixel(21, 29) == (0, 0, 0, 0)
        # The tip is on the white edge; inside is the tint, in BGRA order.
        assert pixel(3, 3) == (255, 255, 255, 255)
        assert pixel(4, 7) == (255, 122, 0, 255)

    @pytest.mark.parametrize("scale", [0.0, -2.0, float("nan"), float("inf")])
    def test_a_scale_that_is_not_a_positive_number_draws_at_one(self, scale):
        assert _win().glyph_bitmap(scale)[:2] == (22, 30)


# ── the process ──


class TestTheProcess:
    def test_off_windows_it_returns_zero_and_says_why(self, monkeypatch, capsys):
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert _win().main([]) == 0
        assert "Windows-only" in capsys.readouterr().err

    def test_without_the_libraries_it_returns_zero(self, monkeypatch, capsys):
        win = _win()
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

        def _boom():
            raise OSError("no user32")

        monkeypatch.setattr(win, "Win32Api", _boom)
        assert win.main([]) == 0
        assert "unavailable" in capsys.readouterr().err

    def test_it_serves_the_win32_window_and_reports_its_handle(self, monkeypatch, capsys):
        win = _win()
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(win, "Win32Api", FakeWin32)
        quit_line = json.dumps({OVERLAY_CMD_KEY: OVERLAY_CMD_QUIT}) + "\n"
        monkeypatch.setattr(proc_mod.sys, "stdin", io.StringIO(quit_line))
        assert win.main([]) == 0
        assert capsys.readouterr().out.strip() == f"{OVERLAY_READY_LINE} 1 {OWN}"

    def test_a_window_that_could_not_be_made_reports_not_ready(self, monkeypatch, capsys):
        api = FakeWin32()
        api.excluded = False
        monkeypatch.setattr(proc_mod.sys, "stdin", io.StringIO(""))
        assert proc_mod.serve(_win().Win32CursorWindow(api)) == 0
        assert capsys.readouterr().out.strip() == f"{OVERLAY_READY_LINE} 0"

    @staticmethod
    def _dpi_api(monkeypatch, *, answer, error=0, has_setter=True, stale=None):
        """A ``Win32Api`` whose user32 is a recorder, without loading a library.

        *error* is what the setter leaves as the last error, and ``None`` leaves the
        last error as it found it, which starts as *stale*.
        """
        win = _win()
        calls: list = []
        last_error = {"value": stale}

        class _User32:
            pass

        user32 = _User32()
        if has_setter:

            def _set(context):
                calls.append(context.value)
                if error is not None:
                    last_error["value"] = error
                return answer

            user32.SetThreadDpiAwarenessContext = _set

        def _set_last_error(value):
            last_error["value"] = value

        monkeypatch.setattr(
            win,
            "_ct",
            type(
                "Ct",
                (),
                {
                    "set_last_error": staticmethod(_set_last_error),
                    "get_last_error": staticmethod(lambda: last_error["value"]),
                },
            ),
        )
        api = win.Win32Api.__new__(win.Win32Api)
        api._user32 = user32
        return api, calls

    def test_dpi_awareness_is_set_on_the_thread_per_monitor_v2(self, monkeypatch):
        api, calls = self._dpi_api(monkeypatch, answer=0x10)
        api._set_dpi_awareness()
        v2 = _win().DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        assert calls == [ctypes.c_void_p(v2).value]

    def test_a_null_answer_with_no_error_is_a_success(self, monkeypatch):
        api, calls = self._dpi_api(monkeypatch, answer=None, error=0)
        api._set_dpi_awareness()
        assert len(calls) == 1

    def test_an_earlier_calls_error_is_not_read_as_this_ones(self, monkeypatch):
        api, calls = self._dpi_api(monkeypatch, answer=None, error=None, stale=5)
        api._set_dpi_awareness()
        assert len(calls) == 1

    def test_a_setter_that_fails_stops_the_child_drawing(self, monkeypatch):
        api, _calls = self._dpi_api(monkeypatch, answer=None, error=87)
        with pytest.raises(OSError):
            api._set_dpi_awareness()

    def test_without_the_thread_setter_it_runs_unaware(self, monkeypatch):
        api, calls = self._dpi_api(monkeypatch, answer=None, has_setter=False)
        api._set_dpi_awareness()
        assert calls == []

    def test_no_process_wide_dpi_setter_is_bound(self):
        symbols = {symbol for _lib, symbol, _restype, _argtypes in _win()._SPECS}
        assert "SetThreadDpiAwarenessContext" in symbols
        assert not [
            s for s in symbols if s.startswith("SetProcessDpi") or s == "SetProcessDPIAware"
        ]

    def test_every_bound_symbol_declares_its_signature(self):
        for lib, symbol, _restype, argtypes in _win()._SPECS:
            assert lib in ("user32", "gdi32", "kernel32", "dwmapi"), symbol
            assert isinstance(argtypes, list), symbol

    def test_the_windows_renderer_imports_no_driver_module(self):
        """A renderer, not a driver: no tree, no capture, no input, no policy."""
        tree = ast.parse(_WIN_PROC_FILE.read_text(encoding="utf-8"))
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        allowed = {
            "__future__",
            "ctypes",
            "logging",
            "math",
            "os",
            "sys",
            "time",
            "typing",
            "kiro_crew",
            "kiro_crew.computer_use.overlay_proc",
            "kiro_crew.computer_use.types",
        }
        assert modules
        assert modules <= allowed, sorted(modules - allowed)


# ── the supervisor ──


class TestTheSupervisorOnWindows:
    def test_the_opt_in_draws_on_windows(self, monkeypatch):
        class _Cfg:
            computer_use = type("S", (), {"cursor_motion": True})()

        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            "kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda cls: _Cfg())
        )
        assert overlay_mod.cursor_motion_enabled() is True

    @pytest.mark.asyncio
    async def test_windows_spawns_the_win32_child_with_no_console(self, monkeypatch):
        seen: list = []

        class _Proc:
            pid = 4242
            returncode = None

            def __init__(self):
                self.stdin = None

                class _Out:
                    async def readline(self):
                        return f"{OVERLAY_READY_LINE} 1 {OWN}\n".encode()

                self.stdout = _Out()

        async def _spawn(*argv, **kwargs):
            seen.append((argv, kwargs))
            return _Proc()

        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(platform_compat, "_SUBPROCESS_NO_WINDOW", 0x08000000)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
        supervisor = CursorOverlay()
        assert await supervisor._spawn() is not None
        [(argv, kwargs)] = seen
        assert list(argv[-2:]) == ["-m", overlay_mod.OVERLAY_WIN_MODULE]
        assert kwargs["creationflags"] & 0x08000000
        assert supervisor.own_window() == (4242, OWN)


# ── the point check ──


@contextmanager
def _null_scope():
    yield


class TestThePointCheckPassesOverTheCursor:
    PID = 9100

    @staticmethod
    def _app() -> AppRef:
        return AppRef(
            name="target", pid=42, bundle_id="target.exe", window_id=TARGET, window_title="T"
        )

    @pytest.fixture(autouse=True)
    def _hit_test_names_the_cursor(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(ffi, "dpi_awareness_scope", _null_scope)
        _floor_monkeypatch.setattr(ffi, "window_is_live", lambda h: True)
        _floor_monkeypatch.setattr(ffi, "root_window_at_point", lambda x, y: OWN)
        _floor_monkeypatch.setattr(
            ffi, "root_window_beneath", lambda h, x, y: TARGET if h == OWN else 0
        )
        _floor_monkeypatch.setattr(ffi, "window_pid", lambda h: self.PID if h == OWN else 1)

    def test_the_live_childs_window_is_passed_over(self, monkeypatch):
        monkeypatch.setattr(overlay_mod, "overlay_window", lambda: (self.PID, OWN))
        assert apps_windows.hwnd_owns_point(self._app(), 10.0, 20.0) is True

    @pytest.mark.parametrize(
        "own", [None, (9200, OWN), (9100, 0x778)], ids=["no-child", "other-pid", "other-window"]
    )
    def test_a_window_the_live_child_does_not_own_is_not(self, monkeypatch, own):
        monkeypatch.setattr(overlay_mod, "overlay_window", lambda: own)
        assert apps_windows.hwnd_owns_point(self._app(), 10.0, 20.0) is False

    def test_beneath_the_cursor_another_window_is_still_refused(self, monkeypatch):
        monkeypatch.setattr(overlay_mod, "overlay_window", lambda: (self.PID, OWN))
        monkeypatch.setattr(ffi, "root_window_beneath", lambda h, x, y: 0x999)
        assert apps_windows.hwnd_owns_point(self._app(), 10.0, 20.0) is False


class TestTheWindowBeneath:
    @pytest.fixture
    def zorder(self, monkeypatch):
        """A z-order below the cursor: each handle's next window, and its state."""
        below = {OWN: 0x601, 0x601: 0x602, 0x602: TARGET, TARGET: 0}
        steps: list[int] = []
        state = {
            0x601: {"live": False, "on": True, "bounds": (0.0, 0.0, 500.0, 500.0)},
            0x602: {"live": True, "on": True, "bounds": (300.0, 300.0, 50.0, 50.0)},
            TARGET: {"live": True, "on": True, "bounds": (0.0, 0.0, 800.0, 600.0)},
        }

        class _User32:
            def GetWindow(self, hwnd, step):
                assert step == 2  # GW_HWNDNEXT
                steps.append(int(hwnd.value or 0))
                return below.get(int(hwnd.value or 0), 0)

        monkeypatch.setattr(ffi, "_libraries", lambda: {"user32": _User32()})
        monkeypatch.setattr(ffi, "dpi_awareness_scope", _null_scope)
        monkeypatch.setattr(ffi, "window_is_live", lambda h: state[h]["live"])
        monkeypatch.setattr(ffi, "window_is_on_screen", lambda h: state[h]["on"])
        monkeypatch.setattr(ffi, "window_bounds", lambda h: state[h]["bounds"])
        return below, state, steps

    def test_the_first_live_on_screen_window_holding_the_point(self, zorder):
        assert ffi.root_window_beneath(OWN, 100.0, 100.0) == TARGET
        assert ffi.root_window_beneath(OWN, 310.0, 310.0) == 0x602

    def test_a_window_off_screen_is_stepped_past(self, zorder):
        _, state, _ = zorder
        state[0x602]["on"] = False
        assert ffi.root_window_beneath(OWN, 310.0, 310.0) == TARGET

    def test_nothing_holding_the_point_is_zero(self, zorder):
        assert ffi.root_window_beneath(OWN, 900.0, 900.0) == 0

    def test_a_z_order_that_loops_is_bounded(self, zorder, monkeypatch):
        below, state, steps = zorder
        below[TARGET] = 0x601
        state[TARGET]["bounds"] = (0.0, 0.0, 1.0, 1.0)
        monkeypatch.setattr(
            importlib.import_module("kiro_crew.computer_use.windows_ffi_window"),
            "_WINDOW_BENEATH_MAX_STEPS",
            16,
        )
        assert ffi.root_window_beneath(OWN, 900.0, 900.0) == 0
        assert len(steps) == 16


# ── the Settings row ──


@pytest.mark.usefixtures("home")
class TestTheSettingsRow:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "platform_id, offered",
        [(PLATFORM_MACOS, True), (PLATFORM_WINDOWS, True), (PLATFORM_LINUX, False)],
    )
    async def test_cursor_motion_is_offered_where_a_child_draws(self, platform_id, offered):
        from unittest.mock import MagicMock, patch

        backend = MagicMock()
        backend.status.return_value = BackendStatus(supported=True, platform_id=platform_id)
        with patch("kiro_crew.computer_use.backend.get_shared_backend", return_value=backend):
            async with _client() as client:
                body = await (await client.get("/api/computer-use/config")).json()
        assert body["cursor_motion_supported"] is offered


# ── the readers ──


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_spec_guide_and_skill_say_the_cursor_draws_on_windows():
    root = Path(__file__).resolve().parents[1]
    spec = _flat((root / "docs/system-specs/modules/computer-use.md").read_text(encoding="utf-8"))
    guide = _flat((root / "src/kiro_crew/docs/computer-use.md").read_text(encoding="utf-8"))
    skill = _flat(
        (root / "src/kiro_crew/builtin_skills/computer-use/SKILL.md").read_text(encoding="utf-8")
    )
    assert "### Where the cursor sits (Windows)" in spec
    assert "never `WS_EX_TOPMOST`" in spec
    assert "`SetWindowPos` with `SWP_NOACTIVATE`" in spec
    assert "The Settings row appears only on macOS and Windows" in spec
    assert "The same setting draws it on Windows." in guide
    assert 'a macOS and Windows "Cursor Motion" overlay' in skill
