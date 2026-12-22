"""A slow desktop loop keeps its gateway; a stuck one still ends on the budget."""

from __future__ import annotations

import concurrent.futures
import logging
import sys
import threading
import time

import pytest
from test_crash_dump_store import opened_dump_file
from test_stall_enrichment import loop_thread, wait_until_inside_handle

from kiro_crew import platform_compat_metrics
from kiro_crew.dashboard import loop_watchdog
from kiro_crew.dashboard.crash_dump_store import _alarm_due
from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog

BUDGET = 25.0
POLL = 5.0
CAP = 145.0
WATCHDOG_LOG = "kiro_crew.dashboard.loop_watchdog"


class Callback:
    """Stands for an asyncio Handle: compared by identity, weakly held."""


class Host:
    """A silent loop under a watchdog, on a clock the test moves by polls."""

    def __init__(self, handles, cpu_per_poll, *, dump_file=None, **watchdog):
        self.now = 1000.0
        self.used = 0.0
        self.cpu_per_poll = cpu_per_poll
        self.current = Callback()
        self.handles = handles
        self.due = None
        self.wd = LoopStallWatchdog(
            exit_after=BUDGET,
            poll_interval=POLL,
            now=lambda: self.now,
            wall=lambda: self.now,
            suspend_clock=lambda: None,
            dump=lambda: None,
            enrich=lambda silence: [],
            arm_later=self._arm,
            cancel_later=lambda: None,
            dump_file=dump_file,
            desktop_hosted=True,
            progress=loop_watchdog.LoopProgress(
                BUDGET,
                handle=lambda tid: self.current,
                cpu=lambda tid: None if self.cpu_per_poll is None else self.used,
            ),
            **watchdog,
        )
        self.wd._later_active = True
        self.wd.beat()
        self.start = self.now

    def _arm(self, seconds):
        self.due = self.now + seconds

    def poll(self):
        self.now += POLL
        self.used += self.cpu_per_poll or 0.0
        if self.handles == "new":
            self.current = Callback()
        elif self.handles == "idle":
            self.current = None
        self.wd.check()

    def ends_after(self, limit=400.0):
        """Seconds of silence at which the armed alarm fires, None when it outlives *limit*."""
        while self.now + POLL < self.due:
            if self.now - self.start > limit:
                return None
            self.poll()
        return self.due - self.start


@pytest.mark.parametrize(
    ("handles", "cpu_per_poll", "ends"),
    [
        pytest.param("same", 0.0, BUDGET, id="blocked call"),
        pytest.param("same", 0.002 * POLL, BUDGET, id="blocked call that wakes every 10 ms"),
        pytest.param("same", POLL, BUDGET, id="endless loop, cpu free"),
        pytest.param("same", None, BUDGET, id="no cpu reading on this platform"),
        pytest.param("same", 0.014 * POLL, CAP, id="one callback that gets little cpu"),
        pytest.param("new", 0.0, CAP, id="callbacks move on"),
        pytest.param("idle", 0.0, CAP, id="loop idle, heartbeat waits"),
    ],
)
def test_when_a_silent_desktop_gateway_ends(handles, cpu_per_poll, ends):
    assert Host(handles, cpu_per_poll).ends_after() == pytest.approx(ends, abs=0.5)


def test_the_floor_lies_between_the_measured_stuck_and_working_loops():
    from kiro_crew.dashboard.loop_progress import CPU_FLOOR

    assert 0.002 < CPU_FLOOR < 0.014


def test_a_beat_starts_a_new_silence_with_the_whole_cap():
    host = Host("new", 0.0)
    for _ in range(20):
        host.poll()
    host.wd.beat()
    host.start = host.now
    assert host.ends_after() == pytest.approx(CAP, abs=0.5)


def test_a_callback_that_sticks_after_progress_gets_one_budget():
    host = Host("new", 0.0)
    for _ in range(8):
        host.poll()
    host.handles = "same"
    assert host.ends_after() == pytest.approx(8 * POLL + BUDGET, abs=0.5)


def test_a_wedged_executor_gets_no_extra_time():
    host = Host("new", 0.0)
    host.wd._executor_stalled = True
    assert host.ends_after() == pytest.approx(BUDGET, abs=0.5)


def test_the_moved_deadline_is_in_the_dump_header_at_once(tmp_path):
    with opened_dump_file(tmp_path) as dump:
        host = Host("new", 0.0, dump_file=dump)
        for _ in range(8):
            host.poll()
            assert _alarm_due(dump.path) == int(host.due)


def test_the_wait_is_logged_once_per_silence(caplog):
    host = Host("new", 0.0)
    with caplog.at_level(logging.WARNING, logger=WATCHDOG_LOG):
        host.ends_after()
    lines = [r.getMessage() for r in caplog.records if r.name == WATCHDOG_LOG]
    assert len([line for line in lines if "still working" in line]) == 1


@pytest.mark.parametrize(
    ("desktop", "exit_after", "on"),
    [(True, 25.0, True), (False, 25.0, False), (True, 90.0, False), (True, None, False)],
)
def test_only_a_desktop_budget_has_the_rule(desktop, exit_after, on):
    wd = LoopStallWatchdog(exit_after=exit_after, desktop_hosted=desktop)
    assert (wd._progress is not None) is on


def test_running_handle_is_the_callback_the_loop_is_inside():
    from kiro_crew.dashboard.loop_progress import running_handle

    gate = threading.Lock()
    gate.acquire()
    with loop_thread() as (loop, thread_id):
        scheduled = loop.call_soon_threadsafe(gate.acquire)
        try:
            wait_until_inside_handle(thread_id)
            assert running_handle(thread_id) is scheduled
        finally:
            gate.release()
    assert running_handle(thread_id) is None


@pytest.mark.skipif(sys.platform == "win32", reason="no thread CPU reader on Windows")
def test_thread_cpu_seconds_reads_another_threads_cpu_time():
    """Burns 0.3 s of the loop thread's own CPU clock, so host load changes nothing."""
    burned = concurrent.futures.Future()

    def burn():
        while time.thread_time() < 0.3:
            pass
        burned.set_result(time.thread_time())

    with loop_thread() as (loop, thread_id):
        loop.call_soon_threadsafe(burn)
        own = burned.result(60)
        read = platform_compat_metrics.thread_cpu_seconds(thread_id)
    assert read == pytest.approx(own, rel=0.2)
