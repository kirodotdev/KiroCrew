"""Where the macOS agent cursor sits, and the window readers that leave it out.

The overlay child draws at the normal window level, ordered directly above the window
the action addresses, so every window the user keeps above that one covers it. Three
claims are pinned here, with no AppKit and no real child:

* **The renderer never orders relative to a window it has not seen on screen.**
  AppKit orders a window relative to an unknown number above every window of its
  level, which is the user's front app. So before every order and on every frame the
  child checks the number against the visible window numbers, and hides when the
  check fails or the command named no window.
* **The supervisor knows the child's own window number, and only while that child is
  alive and supervised.** The ready line carries it; a line without a positive number
  is a failed start. A number the window server may hand to some other window once the
  child is gone must not keep being left out.
* **The window-list readers leave out exactly that window.** The real-pointer guard's
  snapshot and ``list_apps`` drop the window with the reported number, and only while
  the child's pid owns it, so a recycled number on another app's window is still seen.
"""

from __future__ import annotations

import io

import pytest
import test_computer_use_overlay as overlay_suite
from computer_use_point_guard_helpers import (  # noqa: F401 -- fixtures are requested by name
    PointFacts,
    point_facts_fixture,
)
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- by name
from test_computer_use_overlay import _OWN_WINDOW, _TARGET, _FakeRuntime
from test_computer_use_point_guard_macos import (
    DOCK_PID,
    TEXTEDIT,
    TEXTEDIT_PID,
    _desktop,
    _win,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import apps_macos, macos_ffi
from kiro_crew.computer_use import overlay as overlay_mod
from kiro_crew.computer_use import overlay_proc as proc_mod
from kiro_crew.computer_use import point_guard_macos
from kiro_crew.computer_use.overlay import CursorOverlay, reset_shared_overlay
from kiro_crew.computer_use.point_guard_macos import DOCK_EXECUTABLE, point_verdict
from kiro_crew.computer_use.types import (
    CURSOR_GLYPH_HEIGHT,
    CURSOR_GLYPH_OUTLINE,
    NS_WINDOW_ABOVE,
    OVERLAY_CMD_KEY,
    OVERLAY_CMD_MOVE,
    OVERLAY_KEY_POINTS,
    OVERLAY_KEY_WINDOW,
    OVERLAY_READY_LINE,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

# The overlay suite's fixtures, requested by name: macOS with the opt-in on, and a
# recording fake in place of the real spawn.
enabled = overlay_suite.enabled
spawned = overlay_suite.spawned

#: The overlay child, as the window list reports it: a layer-0 window of the child's
#: pid, directly above TextEdit and covering the point a click aims at.
OVERLAY_PID = UNALLOCATABLE_PID
OVERLAY_WINDOW = _win(_OWN_WINDOW, OVERLAY_PID, "Python", 0, (508.0, 307.0, 22.0, 30.0))
#: The point a ``global`` click on TextEdit aims at, under the drawn tip.
POINT = (513.0, 310.0)


def _orders(runtime: _FakeRuntime) -> list[tuple]:
    return runtime.args_for("orderWindow:relativeTo:")


# ── the renderer: never ordered relative to a window it has not seen ──


class TestTheRendererOrdersOnlyAboveAVisibleTarget:
    def test_a_visible_target_gets_the_cursor_directly_above_it(self):
        runtime = _FakeRuntime(on_screen={_TARGET})
        window = proc_mod.CursorOverlayWindow(runtime)
        window.move_along([(10.0, 10.0), (200.0, 150.0)], 100, _TARGET)
        assert _orders(runtime)
        assert set(_orders(runtime)) == {(NS_WINDOW_ABOVE, _TARGET)}
        assert window.visible is True

    def test_a_target_that_is_not_on_screen_hides_and_is_never_ordered_against(self):
        runtime = _FakeRuntime(on_screen={_TARGET + 1})
        window = proc_mod.CursorOverlayWindow(runtime)
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        assert _orders(runtime) == []
        assert "orderOut:" in runtime.selectors()
        assert window.visible is False

    @pytest.mark.parametrize("target", [0, -4])
    def test_a_command_that_names_no_window_draws_nothing(self, target):
        runtime = _FakeRuntime()
        window = proc_mod.CursorOverlayWindow(runtime)
        window.move_along([(10.0, 10.0)], 100, target)
        assert _orders(runtime) == []
        # No window to check against, so the visible list is never even read.
        assert "windowNumbersWithOptions:" not in runtime.selectors()
        assert window.visible is False

    def test_a_move_command_without_a_window_key_draws_nothing(self):
        runtime = _FakeRuntime()
        window = proc_mod.CursorOverlayWindow(runtime)
        proc_mod._handle(
            window, {OVERLAY_CMD_KEY: OVERLAY_CMD_MOVE, OVERLAY_KEY_POINTS: [[1.0, 2.0]]}
        )
        assert _orders(runtime) == []
        assert window.visible is False

    def test_a_target_that_closes_mid_glide_stops_the_glide_hidden(self):
        class _ClosesAfterOneFrame(_FakeRuntime):
            def msg(self, receiver, selector, restype, argtypes, *args):
                answer = super().msg(receiver, selector, restype, argtypes, *args)
                if selector == "containsObject:":
                    self.on_screen = set()
                return answer

        runtime = _ClosesAfterOneFrame()
        window = proc_mod.CursorOverlayWindow(runtime)
        points = [(float(step), float(step)) for step in range(0, 400, 40)]
        window.move_along(points, 10_000, _TARGET)
        assert len(_orders(runtime)) == 1
        assert window.visible is False
        # The glide stopped where the window closed rather than drawing on to the end.
        assert len(runtime.origins()) == 2

    def test_a_shown_cursor_hides_when_its_window_closes_between_commands(self):
        runtime = _FakeRuntime()
        window = proc_mod.CursorOverlayWindow(runtime)
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        assert window.visible is True
        ordered = len(_orders(runtime))
        runtime.on_screen = set()
        window.keep_pinned()
        assert window.visible is False
        assert len(_orders(runtime)) == ordered

    def test_a_shown_cursor_is_reordered_above_its_window_between_commands(self):
        runtime = _FakeRuntime()
        window = proc_mod.CursorOverlayWindow(runtime)
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        ordered = len(_orders(runtime))
        window.keep_pinned()
        assert len(_orders(runtime)) == ordered + 1
        assert window.visible is True

    def test_an_unreadable_window_list_hides(self):
        class _NoList(_FakeRuntime):
            def msg(self, receiver, selector, restype, argtypes, *args):
                if selector == "windowNumbersWithOptions:":
                    self.sends.append((selector, args))
                    return None
                return super().msg(receiver, selector, restype, argtypes, *args)

        runtime = _NoList()
        window = proc_mod.CursorOverlayWindow(runtime)
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        assert _orders(runtime) == []
        assert window.visible is False
        # The early return still drains the check's autorelease pool.
        assert runtime.selectors().count("drain") == runtime.selectors().count(
            "windowNumbersWithOptions:"
        )

    def test_a_failing_stack_check_hides(self):
        runtime = _FakeRuntime(fail_on={"containsObject:"})
        window = proc_mod.CursorOverlayWindow(runtime)
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        assert _orders(runtime) == []
        assert window.visible is False

    def test_a_failing_order_hides(self):
        runtime = _FakeRuntime(fail_on={"orderWindow:relativeTo:"})
        window = proc_mod.CursorOverlayWindow(runtime)
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        assert window.visible is False

    def test_every_stack_check_drains_its_own_autorelease_pool(self):
        runtime = _FakeRuntime()
        window = proc_mod.CursorOverlayWindow(runtime)
        window.move_along([(10.0, 10.0), (200.0, 150.0)], 100, _TARGET)
        checks = runtime.selectors().count("windowNumbersWithOptions:")
        assert checks >= 1
        assert runtime.selectors().count("drain") == checks

    def test_a_show_after_a_hidden_pulse_starts_at_full_opacity(self):
        runtime = _FakeRuntime()
        window = proc_mod.CursorOverlayWindow(runtime)
        window.ensure()
        window._set_alpha(0.4)
        before = len(runtime.alphas())
        window.pulse_click(400.0, 400.0, 1, _TARGET)
        assert runtime.alphas()[before] == pytest.approx(1.0)


class TestTheWindowNumberTheChildReports:
    @pytest.mark.parametrize(
        "raw",
        [True, False, 0, -1, 1.5, "7301", None, [7301]],
    )
    def test_anything_but_a_positive_integer_names_no_window(self, raw):
        assert proc_mod._coerce_window(raw) == 0

    def test_a_positive_integer_names_that_window(self):
        assert proc_mod._coerce_window(_TARGET) == _TARGET

    def test_the_window_number_is_read_from_the_window(self):
        assert proc_mod.CursorOverlayWindow(_FakeRuntime()).window_number() == _OWN_WINDOW

    @pytest.mark.parametrize("number", [0, -3, True])
    def test_a_window_without_a_usable_number_reports_none(self, number):
        assert proc_mod.CursorOverlayWindow(_FakeRuntime(number=number)).window_number() == 0

    def test_a_failing_number_read_reports_none(self):
        runtime = _FakeRuntime(fail_on={"windowNumber"})
        assert proc_mod.CursorOverlayWindow(runtime).window_number() == 0

    def test_the_ready_line_carries_the_number(self, monkeypatch, capsys):
        runtime = _FakeRuntime()
        monkeypatch.setattr(platform_compat, "IS_MACOS", True)
        monkeypatch.setattr(proc_mod, "ObjCRuntime", lambda: runtime)
        monkeypatch.setattr(proc_mod.sys, "stdin", io.StringIO(""))
        assert proc_mod.main([]) == 0
        assert capsys.readouterr().out == f"{OVERLAY_READY_LINE} 1 {_OWN_WINDOW}\n"

    def test_a_child_without_a_window_number_reports_not_ready(self, monkeypatch, capsys):
        runtime = _FakeRuntime(number=0)
        monkeypatch.setattr(platform_compat, "IS_MACOS", True)
        monkeypatch.setattr(proc_mod, "ObjCRuntime", lambda: runtime)
        monkeypatch.setattr(proc_mod.sys, "stdin", io.StringIO(""))
        assert proc_mod.main([]) == 0
        assert capsys.readouterr().out == f"{OVERLAY_READY_LINE} 0\n"


class TestTheDrawnGlyph:
    def test_the_outline_is_flipped_into_layer_coordinates(self):
        runtime = _FakeRuntime()
        proc_mod.CursorOverlayWindow(runtime).ensure()
        assert runtime.paths == [
            tuple((x, CURSOR_GLYPH_HEIGHT - y) for x, y in CURSOR_GLYPH_OUTLINE)
        ]
        assert "addSublayer:" in runtime.selectors()

    def test_it_is_not_the_system_arrow(self):
        runtime = _FakeRuntime()
        proc_mod.CursorOverlayWindow(runtime).ensure()
        assert "arrowCursor" not in runtime.selectors()

    @pytest.mark.parametrize("fail_on", [set(), {"addSublayer:"}, {"setPath:"}])
    def test_the_path_is_released_once_on_every_exit(self, fail_on):
        runtime = _FakeRuntime(fail_on=fail_on)
        assert proc_mod.CursorOverlayWindow(runtime).ensure() is True
        assert len(runtime.released) == 1


# ── the supervisor: the child's own window, only while it is the live child ──


def _ready(number: object) -> bytes:
    return f"{OVERLAY_READY_LINE} 1 {number}\n".encode()


class TestTheSupervisorKnowsItsChildsWindow:
    @pytest.mark.asyncio
    async def test_a_ready_line_with_a_number_records_the_childs_window(self, enabled, spawned):
        overlay = CursorOverlay()
        assert overlay.own_window() is None
        assert await overlay.move_to(1.0, 1.0, window_id=_TARGET) is True
        assert overlay.own_window() == (spawned["procs"][0].pid, _OWN_WINDOW)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "line",
        [
            f"{OVERLAY_READY_LINE} 1\n".encode(),
            _ready(0),
            _ready(-7),
            _ready("abc"),
            _ready("٣"),
            f"{OVERLAY_READY_LINE} 1 {_OWN_WINDOW} extra\n".encode(),
            f"{OVERLAY_READY_LINE} 2 {_OWN_WINDOW}\n".encode(),
            f"NOT_READY 1 {_OWN_WINDOW}\n".encode(),
        ],
    )
    async def test_a_ready_line_without_a_usable_number_is_a_failed_start(
        self, enabled, spawned, line
    ):
        spawned["configure"](ready=line)
        overlay = CursorOverlay()
        assert await overlay.move_to(1.0, 1.0, window_id=_TARGET) is False
        assert spawned["procs"][0].stdin.closed is True
        assert overlay.own_window() is None

    @pytest.mark.asyncio
    async def test_a_dead_child_owns_no_window(self, enabled, spawned):
        overlay = CursorOverlay()
        await overlay.move_to(1.0, 1.0, window_id=_TARGET)
        spawned["procs"][0].returncode = 1
        assert overlay.own_window() is None

    @pytest.mark.asyncio
    async def test_a_replaced_child_reports_its_own_window_not_the_old_one(self, enabled, spawned):
        overlay = CursorOverlay()
        await overlay.move_to(1.0, 1.0, window_id=_TARGET)
        spawned["procs"][0].returncode = 1
        spawned["configure"](ready=_ready(_OWN_WINDOW + 1), pid=UNALLOCATABLE_PID)
        await overlay.move_to(2.0, 2.0, window_id=_TARGET)
        assert overlay.own_window() == (UNALLOCATABLE_PID, _OWN_WINDOW + 1)

    @pytest.mark.asyncio
    async def test_a_child_the_supervisor_dropped_owns_no_window(self, enabled, spawned):
        overlay = CursorOverlay()
        await overlay.move_to(1.0, 1.0, window_id=_TARGET)
        overlay._proc = None
        assert overlay.own_window() is None

    @pytest.mark.asyncio
    async def test_a_stopped_overlay_owns_no_window(self, enabled, spawned):
        overlay = CursorOverlay()
        await overlay.move_to(1.0, 1.0, window_id=_TARGET)
        await overlay.stop()
        assert overlay.own_window() is None

    @pytest.mark.asyncio
    async def test_both_commands_carry_the_target_window(self, enabled, spawned):
        overlay = CursorOverlay()
        await overlay.move_to(1.0, 1.0, window_id=_TARGET)
        await overlay.pulse_click(1.0, 1.0, 1, window_id=_TARGET)
        commands = spawned["procs"][0].stdin.commands
        assert [command[OVERLAY_KEY_WINDOW] for command in commands] == [_TARGET, _TARGET]


class TestTheSharedLookup:
    @pytest.fixture(autouse=True)
    def _clean(self):
        reset_shared_overlay()
        yield
        reset_shared_overlay()

    def test_asking_never_creates_an_overlay(self):
        assert overlay_mod.overlay_window() is None
        assert overlay_mod._shared_overlay is None

    @pytest.mark.asyncio
    async def test_it_answers_the_shared_overlays_window(self, enabled, spawned):
        await overlay_mod.get_shared_overlay().move_to(1.0, 1.0, window_id=_TARGET)
        assert overlay_mod.overlay_window() == (spawned["procs"][0].pid, _OWN_WINDOW)

    def test_it_never_raises(self, monkeypatch):
        class _Broken(CursorOverlay):
            def own_window(self):
                raise RuntimeError("boom")

        monkeypatch.setattr(overlay_mod, "_shared_overlay", _Broken())
        assert overlay_mod.overlay_window() is None


# ── the window-list readers ──


@pytest.fixture
def guard(fakes, point_facts: PointFacts) -> PointFacts:
    """The guard's facts on the facade, over the fake frameworks."""
    point_facts.paths[DOCK_PID] = DOCK_EXECUTABLE
    # Accessibility names TextEdit's own window under the drawn tip: the overlay
    # window ignores mouse events, so the hit test sees through it.
    point_facts.hits[POINT] = macos_ffi.AXHit(pid=TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    return point_facts


def _with_overlay(windows: list) -> list:
    """*windows* with the overlay window inserted directly above TextEdit."""
    out = list(windows)
    out.insert(out.index(TEXTEDIT), OVERLAY_WINDOW)
    return out


def _live_overlay(monkeypatch, own=(OVERLAY_PID, _OWN_WINDOW)) -> None:
    monkeypatch.setattr(overlay_mod, "overlay_window", lambda: own)


class TestTheWindowListLeavesOutTheCursor:
    def test_only_the_live_childs_own_window_is_left_out(self, monkeypatch):
        recycled = _win(_OWN_WINDOW, TEXTEDIT_PID, "TextEdit", 0, (0, 0, 10, 10))
        sibling = _win(_OWN_WINDOW + 1, OVERLAY_PID, "Python", 0, (0, 0, 10, 10))
        windows = [OVERLAY_WINDOW, recycled, sibling, TEXTEDIT]
        monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
        _live_overlay(monkeypatch)
        assert point_guard_macos.on_screen_windows() == (recycled, sibling, TEXTEDIT)

    def test_with_no_live_child_nothing_is_left_out(self, monkeypatch):
        windows = [OVERLAY_WINDOW, TEXTEDIT]
        monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
        _live_overlay(monkeypatch, own=None)
        assert point_guard_macos.on_screen_windows() == tuple(windows)

    def test_a_global_click_under_the_drawn_cursor_reaches_its_target(self, guard, monkeypatch):
        guard.use_windows(_with_overlay(_desktop()))
        _live_overlay(monkeypatch)
        verdict = point_verdict(TEXTEDIT_PID, [POINT])
        assert verdict.granted is True, verdict.label
        assert "TextEdit" in verdict.label

    def test_the_same_window_is_still_seen_once_its_child_is_gone(self, guard, monkeypatch):
        guard.use_windows(_with_overlay(_desktop()))
        _live_overlay(monkeypatch, own=None)
        verdict = point_verdict(TEXTEDIT_PID, [POINT])
        assert verdict.granted is False
        assert "Python" in verdict.label

    def test_a_recycled_number_on_another_apps_window_is_still_seen(self, guard, monkeypatch):
        # The window server handed the overlay's old number to another app's window.
        other = _win(_OWN_WINDOW, DOCK_PID + 5, "Notes", 0, OVERLAY_WINDOW.bounds)
        windows = _desktop()
        windows.insert(windows.index(TEXTEDIT), other)
        guard.use_windows(windows)
        _live_overlay(monkeypatch)
        verdict = point_verdict(TEXTEDIT_PID, [POINT])
        assert verdict.granted is False
        assert "Notes" in verdict.label

    def test_another_window_of_the_childs_pid_is_still_seen(self, guard, monkeypatch):
        other = _win(_OWN_WINDOW + 1, OVERLAY_PID, "Python", 0, OVERLAY_WINDOW.bounds)
        windows = _desktop()
        windows.insert(windows.index(TEXTEDIT), other)
        guard.use_windows(windows)
        _live_overlay(monkeypatch)
        verdict = point_verdict(TEXTEDIT_PID, [POINT])
        assert verdict.granted is False

    def test_the_refusal_label_never_names_the_cursor(self, guard, monkeypatch):
        guard.use_windows(_with_overlay(_desktop()))
        _live_overlay(monkeypatch)
        assert "Python" not in point_guard_macos.point_verdict(UNALLOCATABLE_PID, [POINT]).label

    def test_list_apps_never_lists_the_cursor_as_an_app(self, monkeypatch):
        monkeypatch.setattr(macos_ffi, "window_list", lambda: [OVERLAY_WINDOW, TEXTEDIT])
        monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
        apps_macos.reset_identity_cache()
        _live_overlay(monkeypatch)
        try:
            assert [app.pid for app in apps_macos.list_apps()] == [TEXTEDIT_PID]
        finally:
            apps_macos.reset_identity_cache()
