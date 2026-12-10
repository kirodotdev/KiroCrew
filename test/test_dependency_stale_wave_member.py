"""DependencyCoordinator: only the current wake wave answers the scope's probe.

A wave is one ``waiting -> probe`` move and the ramp batches that follow it. Its
first failure counts it once and sends the scope back to ``waiting``; its other
members are often still running when the next probe goes out. Most tests here
start from that shape: wave 1 (probe ``t1``, ramp ``t2`` + ``t3``) counted by
``t2``'s failure, ``t1`` and ``t3`` still out, and ``t4`` woken as wave 2's probe.
A late report or finish from ``t1`` or ``t3`` is not ``t4`` answering. The last
tests cover a task joining around a probe: with ``t1`` finished and ``t2`` re-woken
as wave 2's probe with no waiter left behind it, a joiner waits one spacing before
the ramp may take it; a joiner never holds back a ramp that is due; and a joiner
carrying a server-stated reset keeps it while the probe is out.
"""

from __future__ import annotations

import pytest
from overload_fakes import Clock, FixedRng, backoff

from kiro_crew.taskq.dependency import (
    KIND_RATE_LIMITED,
    PHASE_PROBE,
    PHASE_RAMP,
    PHASE_WAITING,
    DependencyCoordinator,
    DependencySignal,
)

T0 = 1_000_000.0
GH = "github:api"


def _signal(retry_at: float | None = None) -> DependencySignal:
    return DependencySignal(
        kind=KIND_RATE_LIMITED, dependency_scope=GH, source="test", retry_at=retry_at
    )


def _second_probe_out(clock: Clock) -> DependencyCoordinator:
    """Wave 1 counted with ``t1`` and ``t3`` still out; ``t4`` is wave 2's probe."""
    coord = DependencyCoordinator(
        None,
        clock=clock,
        rng=FixedRng(),
        backoff=backoff(2.0, 900.0),
        wake_spacing_secs=5.0,
        wake_per_tick=2,
    )
    for tid in ("t1", "t2", "t3", "t4", "t5"):
        coord.report(tid, _signal())
    clock.advance(2.0)
    assert coord.tick() == ["t1"]
    clock.advance(5.0)
    assert coord.tick() == ["t2", "t3"]
    assert coord.report("t2", _signal()).attempts == 2
    sched = coord.schedule(GH)
    assert sched is not None and sched.phase == PHASE_WAITING
    clock.t = sched.retry_at
    assert coord.tick() == ["t4"]
    assert sched.phase == PHASE_PROBE and sched.attempts == 2
    return coord


def _probe_took_the_last_waiter(clock: Clock) -> DependencyCoordinator:
    """Wave 1 counted with ``t3`` still out; ``t2``, wave 2's probe, took the last waiter."""
    coord = DependencyCoordinator(
        None,
        clock=clock,
        rng=FixedRng(),
        backoff=backoff(2.0, 900.0),
        wake_spacing_secs=5.0,
        wake_per_tick=2,
    )
    for tid in ("t1", "t2", "t3"):
        coord.report(tid, _signal())
    clock.advance(2.0)
    assert coord.tick() == ["t1"]
    coord.forget("t1")
    assert coord.tick() == ["t2", "t3"]
    assert coord.report("t2", _signal()).attempts == 2
    sched = coord.schedule(GH)
    assert sched is not None and sched.phase == PHASE_WAITING
    clock.t = sched.retry_at
    assert coord.tick() == ["t2"]
    assert sched.phase == PHASE_PROBE and not sched.waiters
    return coord


def test_a_late_failure_from_the_counted_wave_does_not_charge_the_new_probe() -> None:
    coord = _second_probe_out(Clock(T0))

    for late in ("t3", "t1"):
        verdict = coord.report(late, _signal())
        sched = coord.schedule(GH)
        assert sched is not None
        assert (verdict.attempts, sched.phase) == (2, PHASE_PROBE), (
            f"a late report from {late}, a member of a counted wave, was charged as the "
            f"probe t4 failing (attempts {verdict.attempts}, phase {sched.phase})"
        )


def test_a_late_finish_from_the_counted_wave_is_not_the_new_probe_succeeding() -> None:
    coord = _second_probe_out(Clock(T0))

    coord.forget("t3")
    sched = coord.schedule(GH)
    assert sched is not None
    assert sched.phase == PHASE_PROBE, "t3 finishing ramped the scope before the probe t4 answered"
    assert coord.tick() == []


def test_the_new_probe_succeeding_after_a_late_failure_ramps_the_scope() -> None:
    coord = _second_probe_out(Clock(T0))
    coord.report("t3", _signal())

    coord.forget("t4")
    sched = coord.schedule(GH)
    assert sched is not None and sched.phase == PHASE_RAMP
    assert coord.tick() == ["t5", "t2"]


def test_the_new_probe_failing_still_costs_the_scope_one_attempt() -> None:
    coord = _second_probe_out(Clock(T0))
    coord.report("t3", _signal())

    verdict = coord.report("t4", _signal())
    sched = coord.schedule(GH)
    assert sched is not None
    assert (verdict.attempts, sched.phase) == (3, PHASE_WAITING)


@pytest.mark.parametrize("joiner", ["t3", "n1"])
def test_a_task_joining_after_the_probe_took_the_last_waiter_waits_one_spacing(joiner: str) -> None:
    """``t3`` is a late member of the counted wave; ``n1`` is a newcomer the scope never woke."""
    clock = Clock(T0)
    coord = _probe_took_the_last_waiter(clock)

    verdict = coord.report(joiner, _signal())
    sched = coord.schedule(GH)
    assert sched is not None
    assert (verdict.outcome, verdict.attempts, sched.phase) == ("wait", 2, PHASE_PROBE)
    assert coord.tick() == [], f"{joiner} was ramped before the probe t2 answered"

    clock.advance(5.0)
    assert coord.tick() == [joiner]
    assert sched.phase == PHASE_RAMP


def test_a_task_joining_after_the_probe_succeeded_does_not_hold_back_the_ramp() -> None:
    clock = Clock(T0)
    coord = _probe_took_the_last_waiter(clock)
    coord.report("t3", _signal())

    coord.forget("t2")
    sched = coord.schedule(GH)
    assert sched is not None and sched.phase == PHASE_RAMP
    coord.report("n1", _signal())
    assert coord.tick() == ["t3", "n1"], "n1 joining pushed back the ramp the probe t2 opened"


def test_a_task_joining_after_the_probe_succeeded_with_no_waiter_is_let_in_at_once() -> None:
    clock = Clock(T0)
    coord = _probe_took_the_last_waiter(clock)

    coord.forget("t2")
    sched = coord.schedule(GH)
    assert sched is not None and sched.phase == PHASE_RAMP and not sched.waiters
    verdict = coord.report("n1", _signal())
    assert verdict.outcome == "wait"
    assert coord.tick() == ["n1"], "n1 joining after t2's success was held back one spacing"


def test_a_task_joining_when_the_silent_probe_is_due_to_ramp_does_not_hold_it_back() -> None:
    clock = Clock(T0)
    coord = _second_probe_out(clock)
    clock.advance(5.0)

    coord.report("n1", _signal())
    assert coord.tick() == ["t5", "t2"], "n1 joining pushed back the ramp the silent probe t4 owed"
    sched = coord.schedule(GH)
    assert sched is not None and sched.phase == PHASE_RAMP


def test_a_joiner_carrying_a_server_reset_keeps_it_while_the_probe_is_out() -> None:
    clock = Clock(T0)
    coord = _probe_took_the_last_waiter(clock)
    reset = clock.t + 600.0

    verdict = coord.report("n1", _signal(retry_at=reset))
    sched = coord.schedule(GH)
    assert sched is not None
    assert (verdict.outcome, verdict.retry_at, sched.phase) == ("wait", reset, PHASE_PROBE)
    assert sched.retry_at == reset, "n1's server-stated reset was cut down to one spacing"

    clock.advance(5.0)
    assert coord.tick() == [], "n1 was ramped one spacing later, before the reset it stated"

    clock.t = reset
    assert coord.tick() == ["n1"]
