"""Computer Use keeps the display on while it drives the desktop, and only then.

The hold is ``display_awake.DisplayAwakeHold``. With the owner's
``keep_screen_awake`` on, an authorized tool call takes a lease for its session, ``computer_end_turn`` ends it, and a run that stops calling
lets it expire. ``power.SleepInhibitor(keep_display_on=True)`` is what it holds.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state

from kiro_crew import platform_compat, power
from kiro_crew.computer_use import display_awake
from kiro_crew.computer_use.types import ERROR_PREFIX, TOOL_END_TURN, TOOL_LIST_APPS
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FakeSleepInhibitor
from kiro_crew.testing.wait import default_timeout, wait_until


@pytest.fixture(name="inhibitor")
def inhibitor_fixture() -> FakeSleepInhibitor:
    """Install a shared hold whose inhibitor this test can read."""
    inhibitor = FakeSleepInhibitor()
    display_awake.register_shared(display_awake.DisplayAwakeHold(lambda: inhibitor))
    return inhibitor


def _engaged_then_released(inhibitor: FakeSleepInhibitor) -> bool:
    return True in inhibitor.calls and inhibitor.calls[-1] is False


def test_a_computer_use_call_holds_the_display_until_end_turn(
    keystone: Path, fake_backend: Any, inhibitor: FakeSleepInhibitor
) -> None:
    _enable(keystone, keep_screen_awake=True)

    assert not _get_state().startswith(ERROR_PREFIX)
    wait_until(lambda: inhibitor.active)

    assert not _dispatch(TOOL_END_TURN).startswith(ERROR_PREFIX)
    wait_until(lambda: _engaged_then_released(inhibitor))


@pytest.mark.parametrize("stored", [None, False, "true", 1])
def test_with_the_setting_off_a_call_holds_nothing(
    keystone: Path, fake_backend: Any, inhibitor: FakeSleepInhibitor, stored: object
) -> None:
    """Off by default: only a real JSON ``true`` in the keystone turns the hold on."""
    _enable(keystone, **({} if stored is None else {"keep_screen_awake": stored}))

    assert not _get_state().startswith(ERROR_PREFIX)
    assert not _dispatch(TOOL_END_TURN).startswith(ERROR_PREFIX)

    assert display_awake.get_shared()._thread is None
    assert inhibitor.calls == []


def test_a_refused_call_holds_nothing(
    keystone: Path, fake_backend: Any, inhibitor: FakeSleepInhibitor
) -> None:
    # Computer Use is off: the gate refuses before the run starts.
    keystone.write_text('{"enabled": false, "keep_screen_awake": true}', encoding="utf-8")
    assert _dispatch(TOOL_LIST_APPS).startswith(ERROR_PREFIX)
    assert display_awake.get_shared()._thread is None
    assert inhibitor.calls == []


def test_a_policy_that_forbids_the_hold_keeps_the_display_free(
    keystone: Path,
    fake_backend: Any,
    inhibitor: FakeSleepInhibitor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``capabilities.keep_screen_awake`` pinned off wins over the owner's ``true``."""
    from types import SimpleNamespace

    from kiro_crew.platform import context as pc
    from kiro_crew.platform.governance import parse_policy

    doc = {"version": 1, "boot": {}, "capabilities": {"keep_screen_awake": {"enabled": False}}}
    ctx = SimpleNamespace(governance=parse_policy(doc))
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    monkeypatch.setattr(pc, "installed_context", lambda: ctx)
    _enable(keystone, keep_screen_awake=True)

    assert not _get_state().startswith(ERROR_PREFIX)
    assert not _dispatch(TOOL_END_TURN).startswith(ERROR_PREFIX)

    assert display_awake.get_shared()._thread is None
    assert inhibitor.calls == []


def test_end_turn_alone_holds_nothing(
    keystone: Path, fake_backend: Any, inhibitor: FakeSleepInhibitor
) -> None:
    _enable(keystone, keep_screen_awake=True)
    assert not _dispatch(TOOL_END_TURN).startswith(ERROR_PREFIX)
    assert display_awake.get_shared()._thread is None
    assert inhibitor.calls == []


def test_a_run_that_stops_calling_releases_when_its_lease_ends() -> None:
    """A failed or abandoned run never calls end_turn; its lease still ends."""
    inhibitor = FakeSleepInhibitor()
    clock = ManualClock()
    # The clock is frozen, so the lease cannot expire before the hold engages; the
    # short lease only sets how often the loop's timed wait re-reads the clock.
    hold = display_awake.DisplayAwakeHold(lambda: inhibitor, lease_secs=0.05, clock=clock.monotonic)
    try:
        hold.hold(_SESSION)
        wait_until(lambda: inhibitor.active)
        clock.advance(1.0)
        wait_until(lambda: _engaged_then_released(inhibitor))
    finally:
        hold.stop()


def test_one_session_ending_keeps_the_hold_for_another() -> None:
    inhibitor = FakeSleepInhibitor()
    hold = display_awake.DisplayAwakeHold(lambda: inhibitor)
    try:
        hold.hold("dashboard:a")
        hold.hold("dashboard:b")
        wait_until(lambda: inhibitor.active)
        applied = len(inhibitor.calls)
        hold.release("dashboard:a")
        # Each pass of the hold's loop applies its reading once.
        wait_until(lambda: len(inhibitor.calls) > applied)
        assert False not in inhibitor.calls
        hold.release("dashboard:b")
        wait_until(lambda: _engaged_then_released(inhibitor))
    finally:
        hold.stop()


def test_stop_releases_and_refuses_later_holds() -> None:
    """The gateway's shutdown and in-place restart call stop: nothing may outlive it."""
    inhibitor = FakeSleepInhibitor()
    hold = display_awake.DisplayAwakeHold(lambda: inhibitor)
    hold.hold(_SESSION)
    wait_until(lambda: inhibitor.active)

    hold.stop()
    wait_until(lambda: hold._thread is None)

    assert inhibitor.calls[-1] is False
    hold.hold(_SESSION)
    assert hold._thread is None
    assert not inhibitor.active


def test_a_failing_inhibitor_never_breaks_the_hold() -> None:
    class _Broken:
        def set_active(self, active: bool) -> None:
            raise OSError("no backend")

    hold = display_awake.DisplayAwakeHold(_Broken)
    hold.hold(_SESSION)
    wait_until(lambda: hold._thread is None)
    hold.stop()


def test_macos_display_hold_adds_the_display_flag_and_follows_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(power, "_resolve_trusted", lambda paths: paths[0])
    argvs: list[list[str]] = []

    class _P:
        def __init__(self, argv: list[str], **_: Any) -> None:
            argvs.append(argv)

    monkeypatch.setattr(power.subprocess, "Popen", _P)

    power._spawn_posix_inhibitor("r", keep_display_on=True)
    power._spawn_posix_inhibitor("r")

    pid = str(os.getpid())
    assert argvs == [
        ["/usr/bin/caffeinate", "-d", "-i", "-w", pid],
        ["/usr/bin/caffeinate", "-i", "-w", pid],
    ]


def test_windows_display_hold_requires_the_display(monkeypatch: pytest.MonkeyPatch) -> None:
    flags: list[int] = []

    class _Fn:
        argtypes: object = None
        restype: object = None

        def __call__(self, value: int) -> int:
            flags.append(value)
            return 1

    class _Kernel32:
        SetThreadExecutionState = _Fn()

    monkeypatch.setattr(power.ctypes, "WinDLL", lambda *a, **k: _Kernel32(), raising=False)

    assert power._set_windows_execution_state(keep_awake=True, keep_display_on=True)
    assert power._set_windows_execution_state(keep_awake=True)
    assert power._set_windows_execution_state(keep_awake=False, keep_display_on=True)

    continuous, system, display = 0x80000000, 0x1, 0x2
    assert flags == [continuous | system | display, continuous | system, continuous]


def test_the_shipped_hold_asks_for_the_display(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[dict[str, Any]] = []

    class _Recorder:
        def __init__(self, reason: str, **kwargs: Any) -> None:
            built.append({"reason": reason, **kwargs})

    monkeypatch.setattr(power, "SleepInhibitor", _Recorder)
    display_awake._default_inhibitor()
    assert built == [{"reason": display_awake.REASON, "keep_display_on": True}]


#: The two real-OS tests below hold this machine's display and sleep for a moment,
#: so they run only where that is wanted: on a GitHub Actions runner (a throwaway
#: machine), or when an operator sets ``KIROCREW_REAL_POWER_TESTS=1``. An ordinary
#: run on a developer's Mac or Windows PC skips them.
_REAL_POWER_TESTS_OPTED_IN = os.environ.get("GITHUB_ACTIONS") == "true" or (
    os.environ.get("KIROCREW_REAL_POWER_TESTS") == "1"
)
_REAL_POWER_OPT_IN_REASON = "holds the real display; set KIROCREW_REAL_POWER_TESTS=1 to run"


@pytest.mark.skipif(sys.platform != "darwin", reason="reads macOS power assertions")
@pytest.mark.skipif(not _REAL_POWER_TESTS_OPTED_IN, reason=_REAL_POWER_OPT_IN_REASON)
def test_real_macos_assertion_is_held_then_gone() -> None:
    """On a real Mac, ``pmset`` lists the display assertion while held, and not after."""
    inhibitor = power.SleepInhibitor("display-awake real-machine test", keep_display_on=True)
    inhibitor.set_active(True)
    try:
        assert inhibitor._proc is not None
        pid = inhibitor._proc.pid
        wait_until(
            lambda: [
                line for line in _pmset_lines_for(pid) if "PreventUserIdleDisplaySleep" in line
            ]
        )
    finally:
        inhibitor.set_active(False)
    wait_until(lambda: not _pmset_lines_for(pid))


def _pmset_lines_for(pid: int) -> list[str]:
    out = subprocess.run(
        ["/usr/bin/pmset", "-g", "assertions"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=default_timeout(),
    ).stdout
    return [line for line in out.splitlines() if f"pid {pid}(" in line]


@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows execution state")
@pytest.mark.skipif(not _REAL_POWER_TESTS_OPTED_IN, reason=_REAL_POWER_OPT_IN_REASON)
def test_real_windows_request_carries_the_display_flag() -> None:
    """On real Windows, the thread's execution state carries the hold's flags while held.

    On CI's Windows container, which has no interactive session, the state came
    back with ``ES_SYSTEM_REQUIRED`` but without ``ES_DISPLAY_REQUIRED``. So the
    display half is asserted only on a visible window station, the kind a
    signed-in desktop has, and the system-sleep half everywhere.
    """
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
    kernel32.SetThreadExecutionState.restype = ctypes.c_uint
    continuous, system, display = 0x80000000, 0x1, 0x2
    expected = continuous | system | (display if _on_a_visible_window_station() else 0)
    inhibitor = power.SleepInhibitor("display-awake real-machine test", keep_display_on=True)
    inhibitor.set_active(True)
    try:
        # The call returns the state it replaces, and re-applies the same request.
        held = kernel32.SetThreadExecutionState(continuous | system | display)
        assert held == expected
    finally:
        inhibitor.set_active(False)
    assert kernel32.SetThreadExecutionState(continuous) == continuous


def _on_a_visible_window_station() -> bool:
    """Whether this process runs on an interactive, visible window station (WSF_VISIBLE)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL

    class _UserObjectFlags(ctypes.Structure):
        _fields_ = [
            ("fInherit", wintypes.BOOL),
            ("fReserved", wintypes.BOOL),
            ("dwFlags", wintypes.DWORD),
        ]

    flags = _UserObjectFlags()
    needed = wintypes.DWORD()
    uoi_flags, wsf_visible = 1, 0x0001
    ok = user32.GetUserObjectInformationW(
        user32.GetProcessWindowStation(),
        uoi_flags,
        ctypes.byref(flags),
        ctypes.sizeof(flags),
        ctypes.byref(needed),
    )
    assert ok, ctypes.get_last_error()  # type: ignore[attr-defined]
    return bool(flags.dwFlags & wsf_visible)


def test_every_engage_and_release_runs_on_the_holds_own_thread() -> None:
    """The Windows request is thread-scoped: engage and release must share one thread."""
    threads: list[int] = []

    class _ThreadRecorder(FakeSleepInhibitor):
        def set_active(self, active: bool) -> None:
            threads.append(threading.get_ident())
            super().set_active(active)

    inhibitor = _ThreadRecorder()
    hold = display_awake.DisplayAwakeHold(lambda: inhibitor)
    hold.hold("dashboard:a")
    wait_until(lambda: inhibitor.active)
    hold.release("dashboard:a")
    wait_until(lambda: _engaged_then_released(inhibitor))
    hold.stop()

    assert len(set(threads)) == 1
    assert threading.get_ident() not in threads


def test_a_failing_factory_lets_a_later_hold_start_again() -> None:
    attempts: list[int] = []

    def _factory() -> FakeSleepInhibitor:
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("no backend")
        return FakeSleepInhibitor()

    hold = display_awake.DisplayAwakeHold(_factory)
    hold.hold(_SESSION)
    wait_until(lambda: attempts and hold._thread is None)
    hold.hold(_SESSION)
    wait_until(lambda: len(attempts) == 2)
    hold.stop()


def test_a_stop_before_any_hold_still_refuses_a_later_hold() -> None:
    """A call still in flight at gateway stop must not start a helper afterwards."""
    inhibitor = FakeSleepInhibitor()
    display_awake.register_shared(None)
    display_awake.stop_shared()
    shared = display_awake.get_shared()
    shared._inhibitor_factory = lambda: inhibitor

    shared.hold(_SESSION)

    assert shared._thread is None
    assert inhibitor.calls == []
