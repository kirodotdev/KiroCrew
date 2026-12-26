"""A run a person stopped, or one its parent's end stopped, is not a success.

A Stop, and a parent's end through the same ``cancel``, sets ``user_stopped`` and
leaves the run's ``error`` unset on purpose, so the record's own ``outcome`` reads
``stopped``. The adaptive controller's spec puts cancellations in
``non_congestion``, which never feeds the controller. These cases pin a stopped run
as ``non_congestion`` at the classifier and through a real tick: stops in the same
window as timeouts do not hide them, and stops after a real cut earn no increase. A
run nobody stopped keeps its bucket.
"""

from __future__ import annotations

import pytest
from overload_fakes import Clock
from test_adaptive_controller import FakeGate, FakeManager, _controller

from kiro_crew.adaptive.controller import (
    OUTCOME_ATTRIBUTABLE,
    OUTCOME_NON_CONGESTION,
    OUTCOME_SUCCESS,
    AdaptiveController,
    classify_run_outcome,
)
from kiro_crew.adaptive.policy import ACTION_DECREASE, Decision
from kiro_crew.adaptive.signals import SIGNAL_COMPLETION, SIGNAL_TIMEOUTS
from kiro_crew.subagent import SubagentInfo

pytestmark = pytest.mark.timeout(30)

#: The error a run that hit its deadline ends with: an attributable timeout.
_TIMED_OUT = "Timed out after 30 minutes [turn 12/40 | last tool: shell | elapsed: 1800s]"
#: A live controller sleeps 5 s between ticks, and each tick lands a little later.
_TICK_SECS = 5.05


def _stopped(run_id: str, reason: str = "user_stop") -> SubagentInfo:
    """The record ``cancel`` leaves: ``user_stopped`` and the stop's reason, no error."""
    info = SubagentInfo(id=run_id, task="t")
    info.user_stopped = True
    info._reap_reason = reason
    info.done = True
    return info


def _ended(run_id: str, error: str = "") -> SubagentInfo:
    info = SubagentInfo(id=run_id, task="t")
    info.error = error
    info.done = True
    return info


async def _tick(ctl: AdaptiveController, clock: Clock) -> Decision:
    clock.advance(_TICK_SECS)
    return await ctl.tick(loop_lag_ms=5.0)


@pytest.mark.parametrize("reason", ["user_stop", "parent_end"])
@pytest.mark.parametrize("error", ["", _TIMED_OUT])
def test_a_stopped_run_is_non_congestion(reason: str, error: str) -> None:
    """A stop wins over any error text, as the record's own outcome decides it."""
    info = _stopped("s", reason)
    info.error = error
    assert info.outcome == "stopped"
    assert classify_run_outcome(info) == OUTCOME_NON_CONGESTION


@pytest.mark.parametrize(
    "error,expected",
    [
        ("", OUTCOME_SUCCESS),
        (_TIMED_OUT, OUTCOME_ATTRIBUTABLE),
        ("permission denied for tool shell", OUTCOME_NON_CONGESTION),
    ],
)
def test_a_run_nobody_stopped_keeps_its_bucket(error: str, expected: str) -> None:
    info = _ended("r", error)
    assert info.outcome != "stopped"
    assert classify_run_outcome(info) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [5, 10, 20])
async def test_stops_in_the_same_tick_as_timeouts_do_not_hide_them(count: int) -> None:
    """Half a fan-out hits its deadline and the other half is stopped: nothing
    finished, so the controller reads the timeouts as the congestion they are."""
    mgr = FakeManager(user_max=32)
    gate = FakeGate()
    ctl, clock = _controller(mgr, gate)
    await _tick(ctl, clock)
    for i in range(count):
        mgr._agents[f"timed-out-{i}"] = _ended(f"timed-out-{i}", _TIMED_OUT)
        mgr._agents[f"stopped-{i}"] = _stopped(f"stopped-{i}")

    decision = await _tick(ctl, clock)

    sample = ctl._samples[-1]
    assert sample.completions == 0, "a stopped run was counted as a success"
    assert sample.admitted_in_window == count
    assert sample.completion_rate == 0.0
    assert {SIGNAL_COMPLETION, SIGNAL_TIMEOUTS} <= set(decision.signals), decision.reason
    assert decision.action == ACTION_DECREASE
    assert mgr.effective == 16 and gate.gate.capacity == 2


@pytest.mark.asyncio
async def test_stopping_workers_after_a_real_cut_earns_no_increase() -> None:
    mgr = FakeManager(user_max=32)
    ctl, clock = _controller(mgr, FakeGate())
    await _tick(ctl, clock)
    for i in range(3):
        mgr._agents[f"timed-out-{i}"] = _ended(f"timed-out-{i}", _TIMED_OUT)
    for i in range(2):
        mgr._agents[f"ok-{i}"] = _ended(f"ok-{i}")
    assert (await _tick(ctl, clock)).action == ACTION_DECREASE
    assert ctl.policy.snapshot()["slow_start"] is False

    mgr.running_count = 16
    mgr._queue = [{"task": "waiting"}] * 20
    for _ in range(13):  # the cut's evidence leaves the window while work waits
        await _tick(ctl, clock)
    cap = mgr.effective
    assert cap is not None and cap < 32
    for i in range(cap):  # the stuck workers are stopped; waiting ones take their slots
        mgr._agents[f"stopped-{i}"] = _stopped(f"stopped-{i}")
    for _ in range(8):  # past the next clean window
        await _tick(ctl, clock)

    assert mgr.effective == cap
    assert ctl._samples[-1].completions == 2  # the two runs that did finish
