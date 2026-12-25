"""While a call is parked, the stdio loop waits for its next due step, not every poll tick.

A parked ``wait`` steps once per keepalive (5 s apart), yet the loop read stdin with a
``_POLL_SECS`` timeout for as long as any call was parked. These tests run the loop on a
manual clock and serve its stdin waits themselves: a wait with nothing in flight
returns at once and moves the clock by the wait's own timeout, so the waits between
two steps of one parked call are an exact schedule on any host. A wait while a step is
due or has not called back yet is a real one, ended by the step's wake pipe; "called
back" is counted from the step future's done-callback, never from a pipe byte.
"""

from __future__ import annotations

import pytest
from test_mcp_shared_deferred_tools import _LoopHarness, _tools_call_named

import kiro_crew.mcp_shared as mcp_shared
import kiro_crew.mcp_shared_dispatch as mcp_shared_dispatch
from kiro_crew import platform_compat
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not platform_compat.IS_POSIX,
    reason="the wake pipe is POSIX only; Windows keeps the _POLL_SECS tick",
)

# Binary fractions, so every reading of the manual clock is exact.
_POLL = 0.0625
_CAP = 0.25


class _Ticker(DeferredTool):
    """Parks like ``wait``: one step now, then one every *every* seconds of *clock*;
    the third step answers the call."""

    def __init__(self, clock, every: float) -> None:
        self.clock = clock
        self.every = every
        self.steps = 0
        self.callbacks = 0  # step futures whose done-callback has fired
        self.stepped_at: list[float] = []
        self.next_due = 0.0

    def due_at(self) -> float:
        return self.next_due

    def step(self) -> str | None:
        # Counted before the due time moves, so a step in flight always reads as busy.
        self.steps += 1
        now = self.clock.monotonic()
        self.stepped_at.append(now)
        self.next_due = now + self.every
        return "done" if self.steps >= 3 else None

    def busy(self) -> bool:
        """A step is due (submitted this pass) or has not called back yet."""
        return self.callbacks < self.steps or self.clock.monotonic() >= self.next_due


def _run_parked(monkeypatch, clock, every: float) -> tuple[_Ticker, list[tuple[int, float]]]:
    """Park one ``_Ticker`` until its third step answers; return it and the idle
    waits the loop asked for, each as (steps so far, timeout)."""
    monkeypatch.setattr(mcp_shared, "_POLL_SECS", _POLL)  # flake-ok: served by the manual clock
    monkeypatch.setattr(
        mcp_shared, "_WORKER_WAIT_SECS", _CAP
    )  # flake-ok: served by the manual clock
    clock.install(monkeypatch, mcp_shared_dispatch)
    if runtime_fabric_on():
        # The fabric's half of the loop reads its own ``time`` binding.
        from kiro_crew import mcp_shared_dispatch_fabric

        clock.install(monkeypatch, mcp_shared_dispatch_fabric)
    ticker = _Ticker(clock, every)
    idle_waits: list[tuple[int, float]] = []
    real = mcp_shared._frame_within
    real_wake = mcp_shared._WakePipe.wake

    def wake(self, *args):
        # A step future's done-callback passes the future; the worker passes nothing.
        if args:
            ticker.callbacks += 1
        real_wake(self, *args)

    seen = [0]

    def served(stream, frames, timeout, wake_pipe):
        if timeout is None:
            return real(stream, frames, None, wake_pipe)
        if ticker.busy():
            # A real wait: the step's done-callback ends it. A stale byte ends it
            # early, and the loop then simply waits again.
            return real(stream, frames, FALLBACK_TIMEOUT_SECS, wake_pipe)
        if ticker.callbacks != seen[0]:
            # A callback landed after this pass's harvest check: one uncounted pass
            # lets the loop harvest it. The clock does not move.
            seen[0] = ticker.callbacks
            return real(stream, frames, 0, wake_pipe)
        got = real(stream, frames, 0, wake_pipe)
        if got is mcp_shared.NO_FRAME:
            idle_waits.append((ticker.steps, timeout))
            clock.advance(timeout)
        return got

    monkeypatch.setattr(mcp_shared._WakePipe, "wake", wake)
    monkeypatch.setattr(mcp_shared, "_frame_within", served)
    harness = _LoopHarness(monkeypatch, lambda name, args: ticker)
    try:
        harness.send(_tools_call_named(1, "wait"))
        assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
        reply = next(r for r in harness.responses if r[0] == 1)
        assert reply[1]["content"][0]["text"] == "done"
    finally:
        harness.close()
    return ticker, idle_waits


@pytest.mark.parametrize("ticks", [3, 8])
def test_a_parked_call_waits_for_its_next_step_in_capped_waits(monkeypatch, manual_clock, ticks):
    every = ticks * _CAP
    _, idle_waits = _run_parked(monkeypatch, manual_clock, every)
    between = [timeout for steps, timeout in idle_waits if steps == 2]
    # A loop that polls every _POLL_SECS asks for every / _POLL_SECS short waits.
    assert between == [_CAP] * ticks, (
        f"{len(between)} idle stdin waits between a parked call's steps {every} s apart: "
        f"{between[:6]}...; expected {ticks} waits of {_CAP} s"
    )


def test_a_due_time_inside_the_cap_is_waited_for_exactly(monkeypatch, manual_clock):
    every = _CAP + 3 * _POLL
    _, idle_waits = _run_parked(monkeypatch, manual_clock, every)
    assert [timeout for steps, timeout in idle_waits if steps == 2] == [_CAP, 3 * _POLL]


def test_the_parked_call_steps_on_schedule_and_answers(monkeypatch, manual_clock):
    every = 2 * _CAP
    ticker, _ = _run_parked(monkeypatch, manual_clock, every)
    gaps = [b - a for a, b in zip(ticker.stepped_at, ticker.stepped_at[1:])]
    assert gaps[:2] == [every, every]
