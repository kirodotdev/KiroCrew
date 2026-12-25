"""A loaded loop that is behind, not wedged, does not end the gateway.

With 512 chats the gateway's loop went silent for 17-22 s five times and
recovered each time (its innermost frame a non-blocking ``os.read`` or the
self-pipe ``send``, so it waited its turn behind other threads), and one silence
past the 25 s budget of a plain ``kirocrew gateway`` launch ended the process and
every session on it. The watchdog now defers the exit while the loop thread's CPU
ticks and context switches still rise, up to a grace cap; a thread blocked for
good keeps them flat and exits on its budget.
"""

from __future__ import annotations

import logging
import sys
import threading

import pytest

from kiro_crew.dashboard import loop_watchdog_fabric
from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog
from kiro_crew.dashboard.loop_watchdog_fabric import read_thread_progress
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

# The busy deferral runs only with the runtime fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_DESKTOP_BUDGET = 25.0
_MANAGED_BUDGET = 90.0


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class _Fixture:
    def __init__(self, exit_after: float, *, real_reader: bool = False) -> None:
        self.clock = _Clock()
        self.arms: list[float] = []
        self.exits: list[float] = []
        self.progress: int | None = 0
        self.faults = 0
        self.records = _Records()
        log = logging.Logger("test.loop_watchdog.busy")
        log.addHandler(self.records)
        self.wd = LoopStallWatchdog(
            stall_after=30.0,
            exit_after=exit_after,
            poll_interval=5.0,
            now=self.clock,
            suspend_clock=lambda: None,
            dump=lambda: None,
            arm_later=self.arms.append,
            cancel_later=lambda: None,
            loop_major_faults=lambda tid: None if tid is None else self._read("faults"),
            loop_progress=(
                None if real_reader else lambda tid: None if tid is None else self._read("progress")
            ),
            enrich=lambda _s: [],
            log=log,
            exit_now=lambda: self.exits.append(self.clock.t - self.wd._last_beat),
        )
        self.wd._run = lambda: None  # type: ignore[method-assign]
        self.wd.start()
        self.wd.beat()
        self.arms.clear()
        # The reader ("progress" or "faults") inside which the loop beats once,
        # between a deferral's sample of the beat generation and its re-arm.
        self.beat_in: str | None = None

    def _read(self, which: str) -> int | None:
        if self.beat_in == which:
            self.beat_in = None
            self.wd.beat()
        return self.progress if which == "progress" else self.faults

    def poll_at(self, silence: float, *, add: int = 0, faults: int = 0) -> None:
        self.clock.t = self.wd._last_beat + silence
        self.faults += faults
        if self.progress is not None:
            self.progress += add
        self.wd.check()

    def busy_lines(self) -> list[str]:
        return [m for m in self.records.messages if "behind, not wedged" in m]


def test_a_loaded_loop_on_the_plain_launch_budget_is_not_ended_at_25_s():
    fx = _Fixture(_DESKTOP_BUDGET)
    try:
        fx.poll_at(10.0)  # the baseline
        fx.poll_at(15.0, add=40)
        fx.poll_at(20.0, add=40)
        # Each poll that saw progress armed a fresh alarm one budget out.
        assert fx.arms == [_DESKTOP_BUDGET, _DESKTOP_BUDGET]
        assert len(fx.busy_lines()) == 1
    finally:
        fx.wd.stop()


def test_a_loop_blocked_for_good_keeps_its_budget():
    fx = _Fixture(_DESKTOP_BUDGET)
    try:
        for silence in (10.0, 15.0, 20.0):
            fx.poll_at(silence)
        assert fx.arms == []
        assert fx.busy_lines() == []
    finally:
        fx.wd.stop()


def test_a_managed_loop_that_keeps_running_defers_its_exit():
    fx = _Fixture(_MANAGED_BUDGET)
    try:
        fx.poll_at(85.0)
        fx.poll_at(90.0, add=5)
        assert fx.wd._exit_due > 90.0
        # The kernel backstop sits one budget behind, inside the grace cap.
        assert fx.arms == [_MANAGED_BUDGET + loop_watchdog_fabric.BUSY_GRACE_MAX_SECS - 90.0]
    finally:
        fx.wd.stop()


def test_a_busy_deferral_never_shortens_the_paging_alarm_armed_on_the_same_poll():
    """Paging and running both rise: the 120 s busy cap must not replace the
    600 s paging grace's later alarm, or a paging gateway ends minutes early."""
    fx = _Fixture(_MANAGED_BUDGET)
    try:
        fx.poll_at(85.0)
        fx.poll_at(90.0, add=5, faults=5)
        paging_backstop = _MANAGED_BUDGET + fx.wd._backstop_slack
        assert fx.arms == [paging_backstop]
        assert fx.wd._alarm_due_at == fx.clock.t + paging_backstop
    finally:
        fx.wd.stop()


_ALWAYS = (90.0, float("inf"))


def _rises(window: tuple[float, float] | None, silence: float) -> bool:
    return window is not None and window[0] <= silence <= window[1]


def _poll_rising(fx: _Fixture, silence: float, progress, faults) -> None:
    fx.poll_at(
        silence,
        add=5 if _rises(progress, silence) else 0,
        faults=5 if _rises(faults, silence) else 0,
    )


def _drive_until_exit(fx: _Fixture, progress, faults) -> tuple[float, float]:
    """Poll every interval on the fixture clock until the daemon thread exits.

    Returns the silence it exited at and the armed alarm's deadline, both on
    the silence clock. The kernel alarm is the backstop, so it must not come
    due before the poll at which the daemon thread exits.
    """
    silence = 0.0
    while not fx.exits and silence < 1500.0:
        silence += 5.0
        due = fx.wd._alarm_due_at
        assert due is None or due >= fx.wd._last_beat + silence, (
            f"the kernel alarm comes due at silence {due - fx.wd._last_beat}, "
            f"before the daemon thread exits"
        )
        _poll_rising(fx, silence, progress, faults)
    assert fx.exits, "the daemon thread never exited"
    assert fx.wd._alarm_due_at is not None
    return fx.exits[0], fx.wd._alarm_due_at - fx.wd._last_beat


# Each row: when the loop thread's CPU progress and its major faults rise (the
# silence windows each counter rises in, None for never), and where the daemon
# thread's exit and the kernel alarm must stand, given the paging grace cap P.
# Managed budget: exit_after 90, backstop 90 behind, busy cap 120.
_DEFERRAL_ORDERS = {
    "busy only": (_ALWAYS, None, lambda p: (210.0, 210.0)),
    "paging only": (None, _ALWAYS, lambda p: (90.0 + p, 90.0 + p)),
    "paging then busy": (
        (90.0, float("inf")),
        (90.0, 90.0),
        lambda p: (210.0, min(270.0, 90.0 + p)),
    ),
    "busy then paging": (_ALWAYS, (150.0, float("inf")), lambda p: (90.0 + p, 90.0 + p)),
    "paging and busy": (_ALWAYS, _ALWAYS, lambda p: (90.0 + p, 90.0 + p)),
    "wedged": (None, None, lambda p: (90.0, 180.0)),
    "paging then wedged": (None, (90.0, 90.0), lambda p: (180.0, min(270.0, 90.0 + p))),
    "busy then wedged": ((90.0, 90.0), None, lambda p: (180.0, 210.0)),
    "paging and busy then wedged": (
        (90.0, 90.0),
        (90.0, 90.0),
        lambda p: (180.0, min(270.0, 90.0 + p)),
    ),
    "busy then paging then wedged": (
        (90.0, 145.0),
        (150.0, 150.0),
        lambda p: (min(240.0, 90.0 + p), min(330.0, 90.0 + p)),
    ),
}


@pytest.mark.parametrize("order", list(_DEFERRAL_ORDERS))
def test_each_deferral_order_keeps_its_grace_and_a_wedged_loop_its_line(order: str):
    """A gateway only busy or only paging gets its full grace, a wedged one exits
    on its line, and no deferral shortens a later alarm already pending."""
    progress, faults, expected = _DEFERRAL_ORDERS[order]
    fx = _Fixture(_MANAGED_BUDGET)
    try:
        assert _drive_until_exit(fx, progress, faults) == expected(fx.wd._paging_grace_max)
    finally:
        fx.wd.stop()


@pytest.mark.parametrize(
    ("reader", "progress", "faults", "beat_at"),
    [
        ("progress", (90.0, float("inf")), (90.0, 90.0), 100.0),
        ("faults", _ALWAYS, _ALWAYS, 560.0),
    ],
    ids=["inside the busy deferral", "inside the paging deferral"],
)
def test_a_beat_since_the_sample_wins_over_the_deferral(reader, progress, faults, beat_at):
    fx = _Fixture(_MANAGED_BUDGET)
    try:
        silence = 0.0
        while silence < beat_at:
            silence += 5.0
            if silence == beat_at:
                fx.beat_in = reader
            _poll_rising(fx, silence, progress, faults)
        # The beat's full budget is the last arm; the deferral armed nothing after it.
        assert fx.wd._beat_generation == 2
        assert fx.arms[-1] == _MANAGED_BUDGET + fx.wd._backstop_slack
        # Then the loop is wedged: it exits on its line from the beat.
        assert _drive_until_exit(fx, None, None) == (90.0, 180.0)
    finally:
        fx.wd.stop()


def test_the_busy_deferral_stops_at_its_grace_cap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        loop_watchdog_fabric, "BUSY_GRACE_MAX_SECS", 10.0
    )  # flake-ok: the cap under test, read on the fixture's own clock
    fx = _Fixture(_DESKTOP_BUDGET)
    try:
        fx.poll_at(25.0)
        fx.poll_at(30.0, add=1)  # 5 s of the 35 s cap left
        fx.poll_at(40.0, add=1)  # the cap is spent
        assert fx.arms == [5.0]
    finally:
        fx.wd.stop()


def _rising_reader(monkeypatch: pytest.MonkeyPatch) -> list[int | None]:
    """Stand in for the real reader: each read rises 40 and records the thread asked."""
    reads: list[int | None] = []

    def read(tid: int | None) -> int:
        reads.append(tid)
        return 40 * len(reads)

    monkeypatch.setattr(loop_watchdog_fabric, "read_thread_progress", read)
    return reads


def test_a_poll_stepped_on_the_loop_thread_reads_no_progress(monkeypatch: pytest.MonkeyPatch):
    """The thread running the poll is the loop thread: its counters count the poll."""
    reads = _rising_reader(monkeypatch)
    fx = _Fixture(_DESKTOP_BUDGET, real_reader=True)
    try:
        for silence in (10.0, 15.0, 20.0):
            fx.poll_at(silence)
        assert reads == []
        assert fx.arms == []
        assert fx.busy_lines() == []
    finally:
        fx.wd.stop()


def test_the_daemon_threads_poll_reads_the_loop_threads_progress(
    monkeypatch: pytest.MonkeyPatch,
):
    reads = _rising_reader(monkeypatch)
    fx = _Fixture(_DESKTOP_BUDGET, real_reader=True)
    try:
        for silence in (10.0, 15.0, 20.0):
            fx.clock.t = fx.wd._last_beat + silence
            poll = threading.Thread(target=fx.wd.check, name="watchdog-poll")
            poll.start()
            poll.join(timeout=30.0)
            assert not poll.is_alive()
        assert reads == [threading.get_native_id()] * 3
        assert fx.arms == [_DESKTOP_BUDGET, _DESKTOP_BUDGET]
        assert len(fx.busy_lines()) == 1
    finally:
        fx.wd.stop()


def test_the_reader_counts_this_thread_on_linux():
    value = read_thread_progress(threading.get_native_id())
    if sys.platform.startswith("linux"):
        assert isinstance(value, int) and value > 0
    else:
        assert value is None
    assert read_thread_progress(None) is None


def test_the_capture_names_a_thread_that_is_not_idle(monkeypatch: pytest.MonkeyPatch):
    """faulthandler prints at most 100 threads, so on the loaded gateway the dump
    held no loop thread and no GIL holder; the capture names the busy ones. The
    frames are a fixed snapshot: a live capture of a spinning thread sometimes
    lands inside ``Event.is_set`` (``threading.py``), which the capture skips."""
    from kiro_crew.dashboard.stall_enrichment import describe_busy_threads

    def spin() -> object:
        return sys._getframe()

    stop = threading.Event()
    worker = threading.Thread(target=stop.wait, name="busy-probe", daemon=True)
    worker.start()
    try:
        assert worker.ident is not None
        frames = {worker.ident: spin(), threading.get_ident(): sys._getframe()}
        monkeypatch.setattr(sys, "_current_frames", lambda: frames)
        lines = describe_busy_threads(None)
        assert lines[0] == "1 other thread(s) not idle, of 2"
        assert "(busy-probe) is at" in lines[1] and "spin" in lines[1]
    finally:
        stop.set()
        worker.join(5.0)


def _stalled_host(fx: _Fixture) -> None:
    """The host reads as stalled on memory from now on (``_hold_while_host_stalls``)."""
    fx.wd._host_stalled = lambda: True
    fx.wd._host_hold_on = True


def test_a_busy_loop_on_a_stalled_host_is_not_ended_at_25_s():
    """The host-stall hold owns the exit, and a loop that keeps running still defers it."""
    fx = _Fixture(_DESKTOP_BUDGET)
    _stalled_host(fx)
    try:
        for silence in range(5, 145, 5):
            fx.poll_at(float(silence), add=40)
        assert fx.exits == []
        fx.poll_at(150.0, add=40)  # past exit_after + BUSY_GRACE_MAX_SECS
        assert fx.exits == [150.0]
    finally:
        fx.wd.stop()


def test_a_loop_making_no_progress_on_a_stalled_host_exits_on_its_budget():
    """Main's host-stall hold for a loop that is not busy: the exit at 25 s stays."""
    fx = _Fixture(_DESKTOP_BUDGET)
    _stalled_host(fx)
    try:
        for silence in (5.0, 10.0, 15.0, 20.0, 25.0):
            fx.poll_at(silence)
        assert fx.exits == [25.0]
        assert fx.busy_lines() == []
    finally:
        fx.wd.stop()


def test_a_busy_loop_is_not_ended_when_the_host_stall_starts_past_its_budget():
    """The hold first takes the exit on a poll past the budget; the busy deferral on that
    same poll then moves it, so a loop that keeps running is not ended there."""
    fx = _Fixture(_DESKTOP_BUDGET)
    try:
        for silence in range(5, 145, 5):
            if silence == 30:
                _stalled_host(fx)
            fx.poll_at(float(silence), add=40)
        assert fx.exits == []
    finally:
        fx.wd.stop()


def test_with_the_fabric_off_a_busy_loop_on_a_stalled_host_exits_as_on_main(monkeypatch):
    """Off there is no busy deferral, as on main: the host-stall hold ends a loop that
    keeps running at its 25 s budget, and no "behind, not wedged" line is written."""
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    fx = _Fixture(_DESKTOP_BUDGET)
    _stalled_host(fx)
    try:
        for silence in (5.0, 10.0, 15.0, 20.0, 25.0):
            fx.poll_at(silence, add=40)
        assert fx.exits == [25.0]
        assert fx.busy_lines() == []
    finally:
        fx.wd.stop()


def _park_c(ev: threading.Event, expired: list[bool]) -> None:
    # The test reads the parked frame, so a park that ran out must fail it, not pass.
    expired.append(not ev.wait(FALLBACK_TIMEOUT_SECS))


def _in_its_wait(thread: threading.Thread) -> bool:
    """Whether *thread* sits in ``Condition.wait``'s own lock, past its last helper call:
    the frame a capture then names cannot change until the event is set."""
    frame = sys._current_frames().get(thread.ident or 0)
    return (
        frame is not None
        and frame.f_code is threading.Condition.wait.__code__
        and "saved_state" in frame.f_locals
    )


def _park_b(ev: threading.Event, expired: list[bool]) -> None:
    _park_c(ev, expired)


@pytest.mark.parametrize("switch", ["off", "on"])
def test_the_stall_capture_is_mains_unless_the_fabric_is_on(
    monkeypatch: pytest.MonkeyPatch, switch: str
):
    """The 15 s capture with the runtime fabric off is main's whole text: the
    collector's lines (none here) and the loop thread's frame, no caller lines, no
    busy-thread walk. On, the caller lines and busy threads follow."""
    import re

    from kiro_crew import edition_locks

    if switch == "off":
        monkeypatch.setenv(edition_locks.RUNTIME_FABRIC_ENV, "0")
    walked: list[object] = []
    monkeypatch.setattr(
        loop_watchdog_fabric,
        "describe_busy_threads",
        lambda tid: walked.append(tid) or ["BUSY-LINE"],
    )
    ev = threading.Event()
    expired: list[bool] = []
    parked = threading.Thread(target=_park_b, args=(ev, expired), daemon=True)
    parked.start()
    fx = _Fixture(_DESKTOP_BUDGET)
    fx.wd._loop_thread_id = parked.ident
    try:
        wait_until(lambda: _in_its_wait(parked), describe=lambda: "the thread is not parked")
        for silence in (5.0, 10.0, 15.0):
            fx.poll_at(silence)
        captures = [m for m in fx.records.messages if "stall enrichment captured" in m]
        assert len(captures) == 1
        lines = captures[0].split("\n")
        assert lines[0] == "event loop silent 15.0s — stall enrichment captured:"
        assert re.fullmatch(
            rf"loop thread {parked.ident:#x} is at \(.*threading\.py:\d+\):wait", lines[1]
        )
        if switch == "on":
            assert any(line.endswith(":_park_c") for line in lines[2:])
            assert lines[-1] == "BUSY-LINE" and walked
        else:
            assert len(lines) == 2 and not walked
    finally:
        ev.set()
        parked.join(5.0)
        fx.wd.stop()
    assert expired == [False]
