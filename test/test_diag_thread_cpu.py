"""Per-thread CPU on Windows: the reader, the ledger columns and the stall line."""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.diag import thread_cpu as tc
from kiro_crew.diag import threads as dt
from kiro_crew.testing.clock import ManualClock


@pytest.fixture(autouse=True)
def _reset_ledger_baseline():
    """Clear the cross-sample CPU baseline so each test starts with none."""
    with dt._prev_lock:
        dt._prev_reading.clear()
    yield
    with dt._prev_lock:
        dt._prev_reading.clear()


@pytest.fixture()
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dt.platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(dt.platform_compat, "IS_WINDOWS", True)


def _fake_kernel32(*, handle: int = 7, times_ok: bool = True) -> SimpleNamespace:
    closed: list[int] = []

    def get_thread_times(_handle: int, _creation: Any, _exit: Any, kernel: Any, user: Any) -> bool:
        # 1.5 ms kernel (15000 x 100 ns) and 2 ms user, user's high word included.
        kernel._obj.dwLowDateTime = 15000
        user._obj.dwHighDateTime = 0
        user._obj.dwLowDateTime = 20000
        return times_ok

    class _Fn:
        def __init__(self, impl: Any) -> None:
            self.impl = impl
            self.argtypes: Any = None
            self.restype: Any = None

        def __call__(self, *args: Any) -> Any:
            return self.impl(*args)

    return SimpleNamespace(
        OpenThread=_Fn(lambda _access, _inherit, _tid: handle),
        GetThreadTimes=_Fn(get_thread_times),
        CloseHandle=_Fn(lambda h: closed.append(h) or True),
        closed=closed,
    )


def _install(monkeypatch: pytest.MonkeyPatch, kernel32: SimpleNamespace) -> None:
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)


def test_the_reader_is_none_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dt.platform_compat, "IS_WINDOWS", False)
    assert tc.thread_cpu_ms(threading.get_native_id()) is None


def test_the_reader_sums_kernel_and_user_time(windows, monkeypatch: pytest.MonkeyPatch) -> None:
    kernel32 = _fake_kernel32(handle=1 << 40)
    _install(monkeypatch, kernel32)
    assert tc.thread_cpu_ms(1234) == pytest.approx(3.5)
    assert kernel32.closed == [1 << 40]
    # A 64-bit handle survives only with these declarations; ctypes' int default truncates it.
    assert kernel32.OpenThread.restype is wintypes.HANDLE
    assert kernel32.OpenThread.argtypes == [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    assert kernel32.GetThreadTimes.argtypes[0] is wintypes.HANDLE
    assert kernel32.GetThreadTimes.restype is wintypes.BOOL
    assert kernel32.CloseHandle.argtypes == [wintypes.HANDLE]


@pytest.mark.parametrize("native_id", [0, -1, 1 << 32, "12"])
def test_the_reader_refuses_an_id_windows_cannot_name(windows, native_id: Any) -> None:
    assert tc.thread_cpu_ms(native_id) is None


def test_the_reader_is_none_when_open_thread_fails(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    kernel32 = _fake_kernel32(handle=0)
    _install(monkeypatch, kernel32)
    assert tc.thread_cpu_ms(1234) is None
    assert kernel32.closed == []


def test_the_reader_closes_the_handle_when_get_thread_times_fails(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    kernel32 = _fake_kernel32(times_ok=False)
    _install(monkeypatch, kernel32)
    assert tc.thread_cpu_ms(1234) is None
    assert kernel32.closed == [7]


def test_the_reader_never_raises(windows, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    assert tc.thread_cpu_ms(1234) is None


@pytest.mark.parametrize("woke_at, window", [(5.1, "100"), (5.25, "250")])
def test_the_stall_line_reports_cpu_over_the_measured_window(
    windows, woke_at: float, window: str
) -> None:
    readings = iter([10.0, 108.0])
    clock = iter([5.0, woke_at])
    slept: list[float] = []
    lines = tc.loop_thread_cpu_line(
        42,
        read=lambda _tid: next(readings),
        sleep=slept.append,
        clock=lambda: next(clock),
        rss=lambda: 200 * 1024 * 1024,
    )
    assert lines == [f"loop thread cpu: 98 of {window} ms; process working set 200 MB"]
    assert slept == [tc.LOOP_CPU_WINDOW_SECS]


@pytest.mark.parametrize("readings", [[None], [5.0, None]])
def test_a_failed_reading_says_so(windows, readings: list[float | None]) -> None:
    values = iter(readings)
    lines = tc.loop_thread_cpu_line(42, read=lambda _tid: next(values), sleep=lambda _s: None)
    assert lines == ["(loop thread cpu unavailable: OpenThread or GetThreadTimes failed)"]


def test_a_raising_reader_still_returns_a_line(windows) -> None:
    def boom(_tid: int) -> float:
        raise RuntimeError("x")

    (line,) = tc.loop_thread_cpu_line(42, read=boom, sleep=lambda _s: None)
    assert line.startswith("(loop thread cpu capture failed:")


def test_the_stall_line_is_absent_off_windows_or_without_a_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dt.platform_compat, "IS_WINDOWS", True)
    assert tc.loop_thread_cpu_line(None) == []
    monkeypatch.setattr(dt.platform_compat, "IS_WINDOWS", False)
    assert tc.loop_thread_cpu_line(42) == []


_MAIN_TID = 101


@pytest.fixture()
def clock(windows, monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """Pin the ledger's roster to two fake threads and its clock to a manual one."""
    roster = [
        SimpleNamespace(name=name, ident=tid, native_id=tid, daemon=False)
        for name, tid in (("MainThread", _MAIN_TID), ("worker", 102))
    ]
    monkeypatch.setattr(dt, "threading", SimpleNamespace(enumerate=lambda: roster))
    manual = ManualClock()
    manual.install(monkeypatch, dt)
    return manual


def _busy_main_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every read adds a second of CPU to the main thread and nothing to others."""
    calls = {"n": 0}

    def read(tid: int) -> float:
        if tid != _MAIN_TID:
            return 5.0
        calls["n"] += 1
        return calls["n"] * 1000.0

    monkeypatch.setattr(dt, "thread_cpu_ms", read)  # flake-ok: a CPU reader, not a duration


def test_the_windows_ledger_carries_cpu_deltas_and_no_run_queue(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _busy_main_thread(monkeypatch)
    first = dt.ledger_now()
    assert all(t["cpu_delta_ms"] is None for t in first["threads"])

    clock.advance(2.0)
    second = dt.ledger_now()
    assert second["procfs_available"] is False
    assert second["runqueue_wait_pct"] is None
    assert second["interpretation"] == "not measured"
    for entry in second["threads"]:
        assert entry["cpu_delta_ms"] is not None
        assert entry["runqueue_wait_delta_ms"] is None
        assert entry["state"] is None
    main, worker = second["threads"]
    assert (main["cpu_delta_ms"], main["cpu_frac"]) == (1000.0, 0.5)
    assert (worker["cpu_delta_ms"], worker["cpu_frac"]) == (0.0, 0.0)


def test_the_windows_window_summary_ranks_a_busy_thread(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _busy_main_thread(monkeypatch)
    assert dt.window_stats()["top_cpu"] == []
    clock.advance(1.0)
    stats = dt.window_stats()
    assert [t["name"] for t in stats["top_cpu"]] == ["MainThread"]
    assert stats["top_runqueue_wait"] == []


def test_a_quiet_windows_window_lists_no_threads(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def idle(_tid: int) -> float:
        return 5.0

    monkeypatch.setattr(dt, "thread_cpu_ms", idle)  # flake-ok: a CPU reader, not a duration
    dt.window_stats()
    clock.advance(1.0)
    assert dt.window_stats()["top_cpu"] == []


def test_a_windows_stall_enrichment_ends_with_the_loop_thread_cpu_line(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_loop_watchdog import _make_enrich

    _install(monkeypatch, _fake_kernel32())
    wd, clock, _dump_file, _calls, handler = _make_enrich()
    wd._loop_native_thread_id = 1234
    clock.advance(16.0)
    wd.check()
    (message,) = [m for m in handler.messages if "stall enrichment captured" in m]
    last = message.splitlines()[-1]
    assert last.startswith("loop thread cpu: 0 of ") and "ms; process working set " in last
