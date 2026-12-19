"""Main's own tests for ``test_stall_enrichment.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from kiro_crew.dashboard.stall_enrichment import (
    describe_loop_thread,
)
from kiro_crew.testing.wait import wait_until


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


# ── Where the loop thread is ─────────────────────────────────────────────────

_HANDLE_RUN = asyncio.events.Handle._run.__code__


@contextmanager
def loop_thread() -> Iterator[tuple[asyncio.AbstractEventLoop, int]]:
    """An event loop running on its own thread; yields ``(loop, thread ident)``."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="test-stall-loop", daemon=True)
    thread.start()
    started = threading.Event()
    loop.call_soon_threadsafe(started.set)
    assert started.wait(5.0)
    assert thread.ident is not None
    try:
        yield loop, thread.ident
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5.0)
        loop.close()


def wait_until_inside_handle(thread_id: int) -> None:
    """Block until the loop thread's innermost frame is asyncio's ``Handle._run``."""

    def _inside_handle() -> bool:
        frame = sys._current_frames().get(thread_id)
        return frame is not None and frame.f_code is _HANDLE_RUN

    wait_until(
        _inside_handle,
        timeout=5.0,
        describe=lambda: "the loop thread never entered the scheduled callback",
    )


def test_loop_thread_capture_names_a_native_callback() -> None:
    # A native callable scheduled straight onto the loop leaves Handle._run as
    # the innermost Python frame; the capture names what that handle runs.
    gate = threading.Lock()
    gate.acquire()
    with loop_thread() as (loop, thread_id):
        loop.call_soon_threadsafe(gate.acquire)
        try:
            wait_until_inside_handle(thread_id)
            lines = describe_loop_thread(thread_id)
        finally:
            gate.release()

    # The line number is the Python version's own; the file and function are not.
    assert lines[0].startswith(f"loop thread {thread_id:#x} is at (asyncio/events.py:")
    assert lines[0].endswith("):_run")
    assert lines[1:] == [
        "  asyncio Handle._run is running _thread.lock.acquire "
        "(a native callable with no Python frame of its own)"
    ]


class _ReprBomb:
    def __repr__(self) -> str:  # pragma: no cover - the point is that nothing calls it
        raise AssertionError("the capture must not call __repr__")

    def method(self) -> None:  # pragma: no cover - never called
        pass


class _DumpFile:
    """Records every write, so a test can prove the crash sentinel is untouched."""

    def __init__(self) -> None:
        self.writes: list[str] = []

    def write(self, text: str) -> int:
        self.writes.append(text)
        return len(text)

    def fileno(self) -> int:  # pragma: no cover - never armed in these tests
        raise AssertionError("dump_file must not be used by lag enrichment")


def _lag_watchdog(caplog):
    from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog

    calls: list[float] = []
    dump_file = _DumpFile()

    def enrich(lag: float) -> list[str]:
        calls.append(lag)
        return ["=== STALL ENRICHMENT ===", "10.0.0.1:1 -> 52.40.255.127:443 rx_queue=9B"]

    clock = [0.0]
    wd = LoopStallWatchdog(
        now=lambda: clock[0],
        dump_file=dump_file,
        enrich=enrich,
        arm_later=lambda _t: None,
        cancel_later=lambda: None,
    )
    caplog.set_level("WARNING", logger="kiro_crew.dashboard.loop_watchdog")
    return wd, calls, dump_file, clock


def _beat(wd, lag: float) -> None:
    # The heartbeat's own wiring: claim before beat(), capture off the loop.
    capture = wd.claim_lag_enrichment(lag)
    wd.beat()
    if capture:
        wd.log_lag_enrichment(lag)


def _lag_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "heartbeat lag" in r.getMessage()]
