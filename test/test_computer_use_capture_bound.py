"""``computer_use.capture_bound``: a capture that gives up at its deadline.

Pure Python, so it runs on every platform. Each "capture" is a function that blocks
on an ``Event`` the test owns, and the deadline is decided through the module's
``_wait_done`` seam, so no test waits on the clock. Every blocked worker is released
in a ``finally``, so the process-wide pool is left idle for the next test.

A window is "stuck" in :mod:`stuck_windows`, the one gate every call into a window
holds an entry in; this module keeps no set of its own.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Iterator

import pytest

from kiro_crew.computer_use import capture_bound as B
from kiro_crew.computer_use import stuck_windows
from kiro_crew.computer_use.dispatch_pool import dispatch_executor
from kiro_crew.testing.wait import default_timeout


class _Hung:
    """A capture that blocks until released, and records what happened to it."""

    def __init__(self, result: object = "late") -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.disposed = threading.Event()
        self.disposed_with: list[object] = []
        self.calls = 0
        self._result = result

    def work(self) -> object:
        self.calls += 1
        self.started.set()
        assert self.release.wait(default_timeout()), "the test never released its capture"
        return self._result

    def dispose(self, result: object) -> None:
        self.disposed_with.append(result)
        self.disposed.set()


def _deadline_passes_once_started(hung: _Hung) -> Callable[[int, threading.Event, float], bool]:
    """A ``_wait_done`` whose deadline passes as soon as *hung* is running."""

    def wait(key: int, done: threading.Event, timeout: float) -> bool:
        assert hung.started.wait(default_timeout()), "the capture never started"
        return False

    return wait


@pytest.fixture
def hungs() -> Iterator[list[_Hung]]:
    """The test's hung captures, every one released when it ends."""
    made: list[_Hung] = []
    try:
        yield made
    finally:
        for hung in made:
            hung.release.set()


def _never_called(_result: object) -> None:
    raise AssertionError("a result the caller received was disposed")


class _NotAnException(BaseException):
    """What ``except Exception`` lets through; the worker's call still ends on it."""


class TestACaptureInTime:
    def test_its_result_is_returned_and_never_disposed(self) -> None:
        assert (
            B.run_bounded(0x10, lambda: "frame", _never_called, deadline=default_timeout())
            == "frame"
        )

    def test_its_error_is_raised_to_the_caller(self) -> None:
        """A failed capture and a slow one reach the model as different notes."""
        failure = OSError("GDI failed")

        def work() -> object:
            raise failure

        with pytest.raises(OSError) as raised:
            B.run_bounded(0x11, work, _never_called, deadline=default_timeout())
        assert raised.value is failure

    def test_it_runs_on_the_capture_pool_not_the_dispatch_pool(self) -> None:
        """A dispatch worker waiting on a worker of its own pool starves once every
        dispatch worker waits, so the capture has a pool of its own."""
        name = B.run_bounded(
            0x12, lambda: threading.current_thread().name, _never_called, deadline=default_timeout()
        )
        assert name.startswith(B.THREAD_NAME_PREFIX)
        assert B.capture_executor() is not dispatch_executor()

    def test_a_call_that_ends_on_a_base_exception_still_leaves_the_window(self) -> None:
        """Otherwise the entry stays held past the gate's threshold, and every later
        call into that window is refused as not responding until the gateway restarts."""
        entry = stuck_windows.enter(0x13)
        assert entry is not None

        def work() -> object:
            raise _NotAnException

        with pytest.raises(_NotAnException):
            B._Job(entry, work, _never_called).run()
        assert 0x13 not in stuck_windows._held

    def test_the_pool_is_capped_and_left_out_of_the_exit_join(self) -> None:
        pool = B.capture_executor()
        assert pool._max_workers == B.MAX_CAPTURE_WORKERS
        assert pool._join_at_exit is False


class TestACapturePastItsDeadline:
    def test_the_caller_gets_CaptureTimedOut_while_the_capture_still_runs(
        self, monkeypatch, hungs
    ) -> None:
        hung = _Hung()
        hungs.append(hung)
        monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x20, hung.work, hung.dispose)
        assert stuck_windows.enter(0x20) is None, "the given-up window took a new call"
        assert not hung.disposed.is_set()

    def test_the_late_result_is_disposed_and_the_window_cleared(
        self, monkeypatch, hungs, caplog
    ) -> None:
        """No one will ever read a result that arrives after the answer, so the
        worker frees it and names the window in the log; until it arrives, the window
        stays marked."""
        hung = _Hung(result="late bitmap")
        hungs.append(hung)
        monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
        caplog.set_level(logging.WARNING, logger=B.__name__)
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x21, hung.work, hung.dispose)
        hung.release.set()
        assert hung.disposed.wait(default_timeout()), "the late result was never disposed"
        assert hung.disposed_with == ["late bitmap"]
        assert 0x21 not in stuck_windows._held
        # Count only this window's record from the module under test: an earlier
        # test's stuck window can return late while this one runs.
        late = [
            r
            for r in caplog.records
            if r.name == B.logger.name
            and "window 0x21 returned after it was given up" in r.getMessage()
        ]
        assert len(late) == 1
        assert late[0].levelno == logging.WARNING, "the default gateway log level shows it"

    def test_a_late_failure_disposes_nothing(self, monkeypatch, hungs) -> None:
        hung = _Hung(result=None)
        hungs.append(hung)
        monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
        cleared = threading.Event()
        real_leave = stuck_windows.leave

        def leave(entry: stuck_windows.Entry) -> None:
            real_leave(entry)
            # Only this window's entry: an earlier test's stuck capture is released at
            # its teardown and can leave its own window while this test runs.
            if entry.key == 0x22:
                cleared.set()

        monkeypatch.setattr(stuck_windows, "leave", leave)
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x22, hung.work, hung.dispose)
        hung.release.set()
        assert cleared.wait(default_timeout()), "the late capture never cleared its window"
        assert 0x22 not in stuck_windows._held
        assert hung.disposed_with == []

    def test_a_retry_of_the_stuck_window_is_refused_without_a_second_call(
        self, monkeypatch, hungs
    ) -> None:
        """A model retrying a hung window would otherwise strand one worker per try
        until none was left for any other window."""
        hung = _Hung()
        hungs.append(hung)
        real_wait = B._wait_done
        monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x23, hung.work, hung.dispose)
        # A retry that reached the pool would now run and return in time.
        monkeypatch.setattr(B, "_wait_done", real_wait)
        retried: list[int] = []
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(
                0x23, lambda: retried.append(1), _never_called, deadline=default_timeout()
            )
        assert retried == []
        assert hung.calls == 1

    def test_a_walk_into_the_stuck_window_is_refused_until_the_capture_returns(
        self, monkeypatch, hungs
    ) -> None:
        """The capture holds the window's one gate entry, so a walk or an action into
        that window is refused too, and admitted again once the capture returns."""
        hung = _Hung()
        hungs.append(hung)
        monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x26, hung.work, hung.dispose)
        with pytest.raises(stuck_windows.WindowNotResponding):
            with stuck_windows.hold(0x26, "App"):
                raise AssertionError("a walk ran in a window a capture is stuck in")
        hung.release.set()
        assert hung.disposed.wait(default_timeout())
        with stuck_windows.hold(0x26, "App"):
            pass

    def test_another_window_still_captures_while_one_is_stuck(self, monkeypatch, hungs) -> None:
        hung = _Hung()
        hungs.append(hung)
        real_wait = B._wait_done
        monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x24, hung.work, hung.dispose)
        monkeypatch.setattr(B, "_wait_done", real_wait)
        assert (
            B.run_bounded(0x25, lambda: "other", _never_called, deadline=default_timeout())
            == "other"
        )

    def test_a_capture_given_up_in_the_queue_never_runs(self, monkeypatch, hungs) -> None:
        """With every worker held, a capture waits in the queue. Given up there, it
        is cancelled: it never asks the window to paint, and it marks nothing."""
        for key in range(B.MAX_CAPTURE_WORKERS):
            hung = _Hung()
            hungs.append(hung)
            monkeypatch.setattr(B, "_wait_done", _deadline_passes_once_started(hung))
            with pytest.raises(B.CaptureTimedOut):
                B.run_bounded(0x30 + key, hung.work, hung.dispose)
        queued: list[int] = []
        monkeypatch.setattr(B, "_wait_done", lambda key, done, timeout: False)
        with pytest.raises(B.CaptureTimedOut):
            B.run_bounded(0x40, lambda: queued.append(1), _never_called)
        assert 0x40 not in stuck_windows._held
        for hung in hungs:
            hung.release.set()
        for hung in hungs:
            assert hung.disposed.wait(default_timeout())
        # FIFO queue: once this later capture has run, the cancelled one was dequeued.
        monkeypatch.setattr(B, "_wait_done", lambda key, done, timeout: done.wait(timeout))
        assert (
            B.run_bounded(0x41, lambda: "after", _never_called, deadline=default_timeout())
            == "after"
        )
        assert queued == []


class TestTheDefaultDeadline:
    def test_the_deadline_is_read_at_call_time(self, monkeypatch) -> None:
        seen: list[float] = []

        def wait(key: int, done: threading.Event, timeout: float) -> bool:
            seen.append(timeout)
            return done.wait(default_timeout())

        monkeypatch.setattr(B, "_wait_done", wait)
        monkeypatch.setattr(B, "CAPTURE_DEADLINE_SECS", 0.0)
        B.run_bounded(0x50, lambda: "frame", _never_called)
        assert seen == [0.0]

    def test_a_walk_and_a_capture_both_at_their_deadlines_fit_the_shim_timeout(self) -> None:
        """A get_state whose walk and capture both run out must still answer before
        the shim gives up and reports the gateway as unreachable."""
        from kiro_crew.computer_use.windows_ffi_uia import MAX_WALK_SECS
        from kiro_crew.mcp_computer import INVOKE_TIMEOUT_SECS

        assert 0 < MAX_WALK_SECS + B.CAPTURE_DEADLINE_SECS < INVOKE_TIMEOUT_SECS
