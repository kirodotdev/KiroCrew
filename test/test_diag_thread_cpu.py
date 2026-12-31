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

    def get_thread_times(_handle: int, creation: Any, _exit: Any, kernel: Any, user: Any) -> bool:
        creation._obj.dwHighDateTime = 1
        creation._obj.dwLowDateTime = 2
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
    assert tc.thread_times(threading.get_native_id()) is None


def test_the_reader_sums_kernel_and_user_time(windows, monkeypatch: pytest.MonkeyPatch) -> None:
    kernel32 = _fake_kernel32(handle=1 << 40)
    _install(monkeypatch, kernel32)
    clock = ManualClock()
    clock.install(monkeypatch, tc)
    started = clock.monotonic()
    native_read = kernel32.GetThreadTimes.impl

    def slow_return(*args: Any) -> bool:
        clock.advance(0.25)
        return native_read(*args)

    kernel32.GetThreadTimes.impl = slow_return
    # The wait for the native call to return is the reading's slack.
    assert tc.thread_times(1234) == ((1 << 32) + 2, 3.5, started, 0.25)
    assert kernel32.closed == [1 << 40]
    # A 64-bit handle survives only with these declarations; ctypes' int default truncates it.
    assert kernel32.OpenThread.restype is wintypes.HANDLE
    assert kernel32.OpenThread.argtypes == [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    assert kernel32.GetThreadTimes.argtypes[0] is wintypes.HANDLE
    assert kernel32.GetThreadTimes.restype is wintypes.BOOL
    assert kernel32.CloseHandle.argtypes == [wintypes.HANDLE]


@pytest.mark.parametrize("native_id", [0, -1, 1 << 32, "12"])
def test_the_reader_refuses_an_id_windows_cannot_name(windows, native_id: Any) -> None:
    assert tc.thread_times(native_id) is None


def test_the_reader_is_none_when_open_thread_fails(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    kernel32 = _fake_kernel32(handle=0)
    _install(monkeypatch, kernel32)
    assert tc.thread_times(1234) is None
    assert kernel32.closed == []


def test_the_reader_closes_the_handle_when_get_thread_times_fails(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    kernel32 = _fake_kernel32(times_ok=False)
    _install(monkeypatch, kernel32)
    assert tc.thread_times(1234) is None
    assert kernel32.closed == [7]


def test_the_reader_never_raises(windows, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    assert tc.thread_times(1234) is None


_UNTIMED = "(loop thread cpu unavailable: the readings could not be timed closely)"


@pytest.mark.parametrize(
    "read_at, slacks, rss, line",
    [
        (5.1, (0.0, 0.0), 200 << 20, "loop thread cpu: 98 of 100 ms; process working set 200 MB"),
        (5.25, (0.05, 0.05), 0, "loop thread cpu: 98 of 250 ms; process working set unavailable"),
        (5.3, (0.2, 0.0), 0, _UNTIMED),  # descheduled after the first snapshot
        (5.1, (0.0, 0.2), 0, _UNTIMED),  # and after the second
    ],
)
def test_the_stall_line_reports_cpu_over_the_measured_window(
    windows, read_at: float, slacks: tuple[float, float], rss: int, line: str
) -> None:
    readings = iter(
        [tc.ThreadTimes(1, 10.0, 5.0, slacks[0]), tc.ThreadTimes(1, 108.0, read_at, slacks[1])]
    )
    slept: list[float] = []
    lines = tc.loop_thread_cpu_line(
        42, read=lambda _tid: next(readings), sleep=slept.append, rss=lambda: rss
    )
    assert lines == [line]
    assert slept == [tc.LOOP_CPU_WINDOW_SECS]


@pytest.mark.parametrize("readings", [[None], [tc.ThreadTimes(1, 5.0, 5.0, 0.0), None]])
def test_a_failed_reading_says_so(windows, readings: list[Any]) -> None:
    values = iter(readings)
    lines = tc.loop_thread_cpu_line(42, read=lambda _tid: next(values), sleep=lambda _s: None)
    assert lines == ["(loop thread cpu unavailable: OpenThread or GetThreadTimes failed)"]


def test_a_raising_reader_still_returns_a_line(windows) -> None:
    def boom(_tid: int) -> tc.ThreadTimes:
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


def _busy_main_thread(
    monkeypatch: pytest.MonkeyPatch, clock: ManualClock, *, delay: float = 0.0, slack: float = 0.0
) -> None:
    """Every read adds a second of CPU to the main thread and nothing to others.

    *delay* passes before each read of the main thread, *slack* is each reading's own.
    """
    calls = {"n": 0}

    def read(tid: int) -> tc.ThreadTimes:
        if tid != _MAIN_TID:
            return tc.ThreadTimes(1, 5.0, clock.monotonic(), slack)
        calls["n"] += 1
        if calls["n"] > 1:
            clock.advance(delay)
        return tc.ThreadTimes(1, calls["n"] * 1000.0, clock.monotonic(), slack)

    monkeypatch.setattr(dt, "thread_times", read)


def test_a_delay_before_the_read_counts_as_elapsed_time(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _busy_main_thread(monkeypatch, clock, delay=1.5)
    dt.ledger_now()
    clock.advance(0.5)
    assert dt.ledger_now()["threads"][0]["cpu_frac"] == 0.5


def test_a_loosely_timed_window_reports_the_delta_and_no_share(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _busy_main_thread(monkeypatch, clock, slack=0.5)
    dt.ledger_now()
    clock.advance(1.0)
    main = dt.ledger_now()["threads"][0]
    assert main["cpu_delta_ms"] == 1000.0
    assert main.get("cpu_frac") is None


def test_the_windows_ledger_carries_cpu_deltas_and_no_run_queue(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _busy_main_thread(monkeypatch, clock)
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
    _busy_main_thread(monkeypatch, clock)
    assert dt.window_stats()["top_cpu"] == []
    clock.advance(1.0)
    stats = dt.window_stats()
    assert [t["name"] for t in stats["top_cpu"]] == ["MainThread"]
    assert stats["top_runqueue_wait"] == []


def test_a_quiet_windows_window_lists_no_threads(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        dt, "thread_times", lambda _tid: tc.ThreadTimes(1, 5.0, clock.monotonic(), 0.0)
    )
    dt.window_stats()
    clock.advance(1.0)
    assert dt.window_stats()["top_cpu"] == []


@pytest.mark.parametrize("build", [dt.ledger_now, dt.window_stats])
def test_a_reused_windows_thread_id_starts_without_a_baseline(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, build: Any
) -> None:
    """The replacement's first delta is unmeasured; its second is its own."""
    times = {_MAIN_TID: (1, 9000.0), 102: (1, 5.0)}
    monkeypatch.setattr(
        dt, "thread_times", lambda tid: tc.ThreadTimes(*times[tid], clock.monotonic(), 0.0)
    )
    build()
    deltas = []
    for cpu_ms in (800.0, 1700.0):
        clock.advance(1.0)
        times[_MAIN_TID] = (2, cpu_ms)
        build_ledger = dt._build_ledger
        with monkeypatch.context() as patch:
            patch.setattr(
                dt,
                "_build_ledger",
                lambda *a, **k: deltas.append(build_ledger(*a, **k)) or deltas[-1],
            )
            build()
    assert [ledger["threads"][0]["cpu_delta_ms"] for ledger in deltas] == [None, 900.0]
    assert len(dt._ondemand_prev) == 2  # the exited thread's reading is dropped


def test_a_backward_wall_clock_step_does_not_make_a_quiet_window_busy(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    readings = iter([5.0, 5.0, 6.0, 6.0])  # 1 ms per thread between the two samples

    monkeypatch.setattr(
        dt, "thread_times", lambda _tid: tc.ThreadTimes(1, next(readings), clock.monotonic(), 0.0)
    )
    before = clock.time()
    dt.window_stats()
    clock.advance(30.0)
    # The wall clock steps back; the monotonic clock keeps its 30 s.
    stepped = ManualClock(before - 1.0, monotonic_start=clock.monotonic())
    monkeypatch.setattr(dt, "time", stepped.as_time_module())
    assert dt.window_stats()["top_cpu"] == []


@pytest.mark.parametrize("build", [dt.ledger_now, dt.window_stats])
def test_an_overlapping_build_cannot_publish_a_newer_baseline(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, build: Any
) -> None:
    """A second build that starts after this one's timestamp waits for it to finish."""
    _busy_main_thread(monkeypatch, clock)
    dt.window_stats()
    clock.advance(2.0)
    overlapped: list[bool] = []
    ledgers: list[dict[str, Any]] = []
    build_ledger = dt._build_ledger

    def overlap(_callers: Any = None) -> dict[int, str]:
        # Runs between the build's timestamp and its baseline read. Another
        # thread's sample gets in here only if the lock is free.
        if not overlapped:
            free = dt._prev_lock.acquire(blocking=False)
            overlapped.append(free)
            if free:
                dt._prev_lock.release()
                clock.advance(0.001)
                dt.window_stats()
        return {}

    def recording(*args: Any, **kwargs: Any) -> dict[str, Any]:
        ledgers.append(build_ledger(*args, **kwargs))
        return ledgers[-1]

    monkeypatch.setattr(dt, "_top_frames", overlap)
    monkeypatch.setattr(dt, "_build_ledger", recording)
    build()
    assert ledgers[-1]["threads"][0]["cpu_frac"] == 0.5
    assert overlapped == [False]


def test_a_beat_during_the_cpu_sample_discards_the_figure(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CPU spent after the loop recovered must not be paired with the stalled stack."""
    from test_loop_watchdog import _make_enrich

    from kiro_crew.dashboard import loop_watchdog

    wd, clock, _dump_file, _calls, handler = _make_enrich()

    def sample(_native_id: int | None) -> list[str]:
        wd.beat()
        return ["loop thread cpu: 98 of 100 ms; process working set 200 MB"]

    monkeypatch.setattr(loop_watchdog, "loop_thread_cpu_line", sample)
    clock.advance(16.0)
    wd.check()
    (message,) = [m for m in handler.messages if "loop thread cpu" in m]
    assert message.endswith("(loop thread cpu unavailable: the loop beat during the capture)")


def test_a_windows_stall_enrichment_ends_with_the_loop_thread_cpu_line(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_loop_watchdog import _make_enrich

    kernel32 = _fake_kernel32()
    _install(monkeypatch, kernel32)
    ManualClock().install(monkeypatch, tc)
    wd, clock, _dump_file, _calls, handler = _make_enrich()
    logged_before_sample: list[bool] = []
    open_thread = kernel32.OpenThread.impl

    def opened(*args: Any) -> int:
        logged_before_sample.append(any("enrichment captured" in m for m in handler.messages))
        return open_thread(*args)

    kernel32.OpenThread.impl = opened
    wd._loop_native_thread_id = 1234
    clock.advance(16.0)
    wd.check()
    # The exit alarm can fire during the sample, so the rest is logged before it.
    assert logged_before_sample == [True, True]
    last = handler.messages[-1]
    assert "loop thread cpu: 0 of " in last and "ms; process working set " in last
