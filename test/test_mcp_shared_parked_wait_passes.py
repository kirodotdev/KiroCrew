"""While a call is parked, the stdio loop wakes for its next due step, not every poll tick.

A parked ``wait`` steps once per keepalive (5 s apart), yet the loop read stdin with a
``_POLL_SECS`` timeout for as long as any call was parked. These tests count the loop's
stdin waits (``_frame_within``) between two steps of one parked call. They wait on the
call's own steps through the harness, never on a clock; the loop's two wait constants
are scaled down through the facade so a gap of a few ticks stays short.
"""

from __future__ import annotations

import threading
import time

import pytest
from test_mcp_shared_deferred_tools import _LoopHarness, _tools_call_named

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew import platform_compat
from kiro_crew.mcp_shared import DeferredTool

pytestmark = pytest.mark.skipif(
    not platform_compat.IS_POSIX,
    reason="the wake pipe is POSIX only; Windows keeps the _POLL_SECS tick",
)

_POLL = 0.01
_CAP = 0.2


class _Ticker(DeferredTool):
    """Parks like ``wait``: one step now, then one every *every* seconds."""

    def __init__(self, every: float) -> None:
        self.every = every
        self.release = threading.Event()
        self.steps = 0
        self.next_due = 0.0

    def due_at(self) -> float:
        return self.next_due

    def step(self) -> str | None:
        self.steps += 1
        self.next_due = time.monotonic() + self.every
        return "done" if self.release.is_set() else None


def _scale_loop_waits(monkeypatch) -> None:
    # Both are the loop's wait lengths, not a deadline the test races: the
    # tests count waits, and a slow host only makes fewer of them.
    monkeypatch.setattr(mcp_shared, "_POLL_SECS", _POLL)  # flake-ok: a wait length, counted
    monkeypatch.setattr(mcp_shared, "_WORKER_WAIT_SECS", _CAP)  # flake-ok: a wait length, counted


def _waits_between_second_and_third_step(monkeypatch, every: float) -> int:
    _scale_loop_waits(monkeypatch)
    ticker = _Ticker(every)
    seen: list[int] = []
    real = mcp_shared._frame_within

    def counting(stream, frames, timeout, wake):
        seen.append(ticker.steps)
        return real(stream, frames, timeout, wake)

    monkeypatch.setattr(mcp_shared, "_frame_within", counting)
    harness = _LoopHarness(monkeypatch, lambda name, args: ticker)
    try:
        harness.send(_tools_call_named(1, "wait"))
        assert harness.wait_for(lambda: ticker.steps >= 3)
        ticker.release.set()
        assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
    finally:
        ticker.release.set()
        harness.close()
    return seen.count(2)


@pytest.mark.parametrize("ticks", [3, 8])
def test_a_parked_call_wakes_the_loop_once_per_cap_at_most(monkeypatch, ticks):
    every = ticks * _CAP
    waits = _waits_between_second_and_third_step(monkeypatch, every)
    # At most one wait per _WORKER_WAIT_SECS until the next step is due, plus
    # three short ones: the wait the finished step's wake pipe ends, a short
    # leftover wait before the due time, and the wait between submitting the
    # next step and its start. A loop that waits _POLL_SECS each time makes
    # every / _POLL_SECS waits: 60 and 160 here.
    bound = ticks + 3
    assert waits <= bound, (
        f"{waits} stdin waits in one {every:.1f} s gap between a parked call's steps "
        f"(at most {bound}); the loop is polling every {_POLL} s"
    )


def test_the_parked_call_still_steps_and_answers(monkeypatch):
    _scale_loop_waits(monkeypatch)
    ticker = _Ticker(_CAP)
    harness = _LoopHarness(monkeypatch, lambda name, args: ticker)
    try:
        harness.send(_tools_call_named(1, "wait"))
        assert harness.wait_for(lambda: ticker.steps >= 3)
        ticker.release.set()
        assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
        reply = next(r for r in harness.responses if r[0] == 1)
        assert reply[1]["content"][0]["text"] == "done"
    finally:
        ticker.release.set()
        harness.close()
