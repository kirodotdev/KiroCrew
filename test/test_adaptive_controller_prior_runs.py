"""Runs that ended before the adaptive controller watched are not this tick's evidence.

``agent.adaptive_concurrency`` is live. Turning it on in a running gateway builds
the controller beside a subagent manager whose run table still holds the runs that
ended earlier (up to 50 completed and 50 failed are kept), and turning it off and on
again leaves the runs that ended meanwhile in the same table. The runner lane's first
reading already seeds its base, because a completion from before the controller
watched is not evidence about the present. These cases pin the same rule for the
manager's run table, for the lane and each run's activity when the controller is
turned back on, and for a tick the setting turned off while it waited, while a run
that ends after the controller watches still counts.
"""

from __future__ import annotations

import pytest
from overload_fakes import Clock
from test_adaptive_controller import FakeGate, FakeManager, _cfg, _controller
from test_adaptive_runner_lane_feed import FakeLane
from test_adaptive_runner_lane_feed import _controller as _lane_controller

from kiro_crew.adaptive.controller import AdaptiveController
from kiro_crew.adaptive.policy import ACTION_DECREASE
from kiro_crew.subagent import SubagentInfo

pytestmark = pytest.mark.timeout(30)

#: The error a run that hit its deadline ends with: an attributable timeout.
_TIMED_OUT = "Timed out after 30 minutes [turn 4/40 | elapsed: 1800s]"
#: A live controller sleeps 5 s between ticks, and each tick lands a little later.
_TICK_SECS = 5.05


def _ended(run_id: str, error: str = "") -> SubagentInfo:
    info = SubagentInfo(id=run_id, task="t")
    info.error = error
    info.done = True
    return info


def _add_ended(mgr: FakeManager, prefix: str, *, timeouts: int, ok: int) -> None:
    for i in range(timeouts):
        mgr._agents[f"{prefix}-timeout-{i}"] = _ended(f"{prefix}-timeout-{i}", _TIMED_OUT)
    for i in range(ok):
        mgr._agents[f"{prefix}-ok-{i}"] = _ended(f"{prefix}-ok-{i}")


async def _ticks(ctl: AdaptiveController, clock: Clock, count: int) -> list[str]:
    actions = []
    for _ in range(count):
        clock.advance(_TICK_SECS)
        actions.append((await ctl.tick(loop_lag_ms=5.0)).action)
    return actions


@pytest.mark.asyncio
@pytest.mark.parametrize("timeouts,ok", [(3, 2), (10, 5), (40, 20)])
async def test_switching_on_beside_runs_that_already_ended_cuts_nothing(
    timeouts: int, ok: int
) -> None:
    """The live switch-on on an idle host: both caps stay where they start."""
    mgr = FakeManager(user_max=32)
    _add_ended(mgr, "earlier", timeouts=timeouts, ok=ok)
    gate = FakeGate()
    ctl, clock = _controller(mgr, gate)

    actions = await _ticks(ctl, clock, 24)  # two minutes with nothing running

    assert ACTION_DECREASE not in actions, actions
    assert mgr.effective == 32 and gate.gate.capacity == 4
    snapshot = ctl.policy.snapshot()
    assert snapshot["last_cut"] is None and snapshot["slow_start"] is True
    assert ctl._samples[-1].completions == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("running_at_build", [False, True])
async def test_a_run_that_ends_after_the_controller_watches_still_counts(
    running_at_build: bool,
) -> None:
    """A first tick beside an empty table, or beside a run still going, counts
    nothing; each run that ends afterwards counts once."""
    mgr = FakeManager(user_max=32)
    running = SubagentInfo(id="running", task="t")
    if running_at_build:
        mgr._agents["running"] = running
    ctl, clock = _controller(mgr, FakeGate())
    await _ticks(ctl, clock, 1)
    assert ctl._samples[-1].completions == 0

    mgr._agents["fresh"] = _ended("fresh")  # started and ended between two ticks
    running.done = True
    await _ticks(ctl, clock, 2)

    assert ctl._samples[-1].completions == (2 if running_at_build else 1)


@pytest.mark.asyncio
async def test_switching_off_and_on_again_skips_the_runs_that_ended_while_off() -> None:
    mgr = FakeManager(user_max=32)
    running = SubagentInfo(id="running", task="t")
    mgr._agents["running"] = running
    gate = FakeGate()
    ctl, clock = _controller(mgr, gate)
    await _ticks(ctl, clock, 2)

    ctl.apply_config(_cfg(adaptive_concurrency=False))
    running.error = _TIMED_OUT
    running.done = True
    _add_ended(mgr, "while-off", timeouts=5, ok=2)
    await _ticks(ctl, clock, 2)
    ctl.apply_config(_cfg())

    actions = await _ticks(ctl, clock, 24)

    assert ACTION_DECREASE not in actions, actions
    assert mgr.effective == 32 and gate.gate.capacity == 4
    assert ctl._samples[-1].completions == 0
    mgr._agents["after"] = _ended("after")
    await _ticks(ctl, clock, 1)
    assert ctl._samples[-1].completions == 1


@pytest.mark.asyncio
async def test_switching_back_on_after_a_cut_keeps_the_cut_and_reads_no_old_runs() -> None:
    mgr = FakeManager(user_max=32)
    ctl, clock = _controller(mgr, FakeGate())
    await _ticks(ctl, clock, 1)
    _add_ended(mgr, "watched", timeouts=3, ok=2)
    assert await _ticks(ctl, clock, 1) == [ACTION_DECREASE]
    assert mgr.effective == 16

    ctl.apply_config(_cfg(adaptive_concurrency=False))
    _add_ended(mgr, "while-off", timeouts=5, ok=2)
    await _ticks(ctl, clock, 13)  # off for longer than the evidence window
    ctl.apply_config(_cfg())
    assert mgr.effective == 16  # the earned position comes back, as before

    actions = await _ticks(ctl, clock, 24)

    assert ACTION_DECREASE not in actions, actions
    assert ctl._samples[-1].completions == 2  # the two watched successes only


@pytest.mark.asyncio
async def test_switching_back_on_skips_lane_runs_that_settled_while_off() -> None:
    lane = FakeLane()
    lane.settled_ok = 3
    ctl, clock = _lane_controller(FakeManager(user_max=32), lane)
    await _ticks(ctl, clock, 1)
    assert ctl._samples[-1].completions == 0  # the first reading seeds the base
    lane.settled_ok = 5
    await _ticks(ctl, clock, 1)
    assert ctl._samples[-1].completions == 2

    ctl.apply_config(_cfg(adaptive_concurrency=False))
    lane.settled_ok = 15
    await _ticks(ctl, clock, 2)
    ctl.apply_config(_cfg())
    await _ticks(ctl, clock, 1)
    assert ctl._samples[-1].completions == 2

    lane.settled_ok = 16
    await _ticks(ctl, clock, 1)
    assert ctl._samples[-1].completions == 3


@pytest.mark.asyncio
async def test_a_tick_turned_off_while_it_waits_reads_no_run() -> None:
    """The setting goes off while a tick waits on the gate's stats, and runs end
    meanwhile: that tick reads none of them, so turning it back on cuts nothing."""
    mgr = FakeManager(user_max=32)
    gate = FakeGate()
    ctl, clock = _controller(mgr, gate)
    await _ticks(ctl, clock, 1)

    async def _turned_off_meanwhile() -> dict:
        ctl.apply_config(_cfg(adaptive_concurrency=False))
        _add_ended(mgr, "while-off", timeouts=5, ok=2)
        return await gate.stats()

    ctl._read_gate_stats = _turned_off_meanwhile
    await _ticks(ctl, clock, 1)
    ctl._read_gate_stats = gate.stats
    ctl.apply_config(_cfg())

    actions = await _ticks(ctl, clock, 24)

    assert ACTION_DECREASE not in actions, actions
    assert mgr.effective == 32 and gate.gate.capacity == 4
    assert ctl._samples[-1].completions == 0


@pytest.mark.asyncio
async def test_switching_back_on_reads_no_progress_from_while_off() -> None:
    """A run that streamed while the controller was off has not progressed since
    the turn-on, and a run that left the table meanwhile is not tracked."""
    mgr = FakeManager(user_max=32)
    ctl, clock = _controller(mgr, FakeGate())
    for run_id in ("streaming", "gone"):
        info = SubagentInfo(id=run_id, task="t")
        info._first_stream_started = 1.0
        info.last_activity = 2.0
        mgr._agents[run_id] = info
    await _ticks(ctl, clock, 1)

    ctl.apply_config(_cfg(adaptive_concurrency=False))
    mgr._agents["streaming"].last_activity = 50.0
    del mgr._agents["gone"]
    ctl.apply_config(_cfg())
    await _ticks(ctl, clock, 1)

    assert ctl._samples[-1].progressing == 0
    assert set(ctl._seen_activity) == {"streaming"}
