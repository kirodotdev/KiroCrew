"""A woken task from a wave the scope already counted is not the NEXT probe.

``DependencyCoordinator`` charges one attempt per wake wave: the first report
from a woken task (``in_flight``) while the scope is off ``waiting`` is the
wave failing, and the scope goes back to ``waiting``. The other members of that
wave stay in ``in_flight``. When the next probe is woken, ``phase`` leaves
``waiting`` again, and a LATE report or finish from one of those earlier
members is then read as the new probe answering:

* a late failure charges the scope a second attempt for a wave already counted
  and restarts its backoff, while the real probe has not answered;
* a late finish (``forget``) is read as the probe succeeding and ramps the
  scope before the probe has answered.

A ramp member reports late whenever admission staggers its re-entry or its call
simply takes longer than the backoff step, so this happens on ordinary throttles.
Virtual clock and fixed jitter: nothing waits on wall time.
"""

from __future__ import annotations

import pytest
from overload_fakes import Clock, FixedRng, backoff

from kiro_crew.taskq.dependency import (
    KIND_RATE_LIMITED,
    OUTCOME_WAIT,
    PHASE_PROBE,
    PHASE_WAITING,
    DependencyCoordinator,
    DependencySignal,
)

T0 = 1_000_000.0
SCOPE = "provider:model-x"


def _signal() -> DependencySignal:
    return DependencySignal(kind=KIND_RATE_LIMITED, dependency_scope=SCOPE, source="acp")


def _coord(clock: Clock, *, capacity: int = 4, max_attempts: int = 20) -> DependencyCoordinator:
    return DependencyCoordinator(
        None,
        clock=clock,
        rng=FixedRng(),
        backoff=backoff(2.0, 120.0),
        max_attempts=max_attempts,
        wait_deadline_secs=0.0,
        wake_spacing_secs=1.0,
        capacity=lambda: capacity,
    )


def _first_wave_counted(coord: DependencyCoordinator, clock: Clock) -> None:
    """Six waiters, capacity 4: probe t0, ramp t1..t4, t1 fails, next probe t5.

    After this, t2, t3 and t4 are still in flight from the FIRST wave (already
    counted by t1's failure), t5 is the new probe, and t1 waits behind it.
    """
    for tid in ("t0", "t1", "t2", "t3", "t4", "t5"):
        assert coord.report(tid, _signal()).outcome == OUTCOME_WAIT
    clock.advance(2.0)
    assert coord.tick() == ["t0"]
    clock.advance(1.0)
    assert coord.tick() == ["t1", "t2", "t3", "t4"]
    assert coord.report("t1", _signal()).attempts == 2  # the wave failed: one attempt
    clock.advance(coord.next_deadline() - clock())
    assert coord.tick() == ["t5"]  # the next probe
    sched = coord.schedule(SCOPE)
    assert sched is not None and sched.phase == PHASE_PROBE
    assert coord.waiters(SCOPE) == ["t1"]


def test_a_late_failure_from_a_counted_wave_is_not_the_next_probe_failing() -> None:
    clock = Clock(T0)
    coord = _coord(clock)
    _first_wave_counted(coord, clock)

    clock.advance(0.5)
    late = coord.report("t2", _signal())  # t2 was woken in the FIRST wave
    assert late.outcome == OUTCOME_WAIT
    assert late.attempts == 2, (
        f"a late report from an already counted wave charged the scope again "
        f"(attempts {late.attempts}) while the probe t5 has not answered"
    )
    sched = coord.schedule(SCOPE)
    assert sched is not None and sched.phase == PHASE_PROBE, "the probe t5 is still out"

    # The probe succeeds: the scope ramps and wakes t1 and t2 now, not a backoff later.
    coord.forget("t5")
    assert coord.tick() == ["t1", "t2"]


def test_a_late_finish_from_a_counted_wave_is_not_the_next_probe_succeeding() -> None:
    clock = Clock(T0)
    coord = _coord(clock)
    _first_wave_counted(coord, clock)

    coord.forget("t3")  # t3, woken in the FIRST wave, finishes its turn late
    assert coord.tick() == [], (
        "a first-wave member finishing was read as the probe t5 succeeding, "
        "and the scope ramped before the probe answered"
    )
    clock.advance(1.0)  # one spacing with no failure from the probe: the ramp is due
    assert coord.tick() == ["t1"]


@pytest.mark.parametrize("cycles", [5, 10])
def test_stragglers_do_not_spend_the_probe_budget(cycles: int) -> None:
    """``dependency_max_attempts`` counts probe cycles, not stragglers.

    A rate limit that lifts only partly: each probe gets through (its turn then
    runs on, and ends 30 s later), the scope ramps 4 waiters, and the limit bites
    again. The first ramp member fails 0.2 s after its wake (the wave fails), two
    get through, and the last fails late, 0.1 s after the NEXT probe has gone out
    (its re-entry was staggered, or its call outlived the backoff step). Only the
    ramped waves fail (their first member does); a probe that gets through is no
    failure. So the scope spends one attempt per ramped wave, and the next probe
    that gets through ramps the scope again.
    """
    clock = Clock(T0)
    coord = _coord(clock, capacity=4, max_attempts=1000)
    for i in range(60):
        assert coord.report(f"t{i:02d}", _signal()).outcome == OUTCOME_WAIT
    events: list[tuple[float, str, str]] = []  # (when, "fail" | "done", task)
    stragglers: list[str] = []
    probes = 0
    failed_waves = 0
    for _step in range(10_000):  # bounded: a stalled schedule fails, never hangs
        if probes >= cycles:
            break
        due = coord.next_deadline()
        nxt = min([when for when, _, _ in events] + ([due] if due is not None else []))
        clock.advance(max(0.0, nxt - clock()))
        for event in sorted(e for e in events if e[0] <= clock()):
            events.remove(event)
            _when, what, tid = event
            if what == "fail":
                assert coord.report(tid, _signal()).outcome == OUTCOME_WAIT
            else:
                coord.forget(tid)
        sched = coord.schedule(SCOPE)
        before = sched.phase if sched is not None else None
        woken = coord.tick()
        if not woken:
            continue
        if before == PHASE_WAITING:  # a new probe cycle
            probes += 1
            events.append((clock() + 30.0, "done", woken[0]))
            events.extend((clock() + 0.1, "fail", tid) for tid in stragglers)
            stragglers = []
            continue
        if before == PHASE_PROBE:  # the wave ramps; its first member will fail it
            failed_waves += 1
        events.append((clock() + 0.2, "fail", woken[0]))
        events.extend((clock() + 0.5, "done", tid) for tid in woken[1:-1])
        stragglers.append(woken[-1])
    else:
        pytest.fail(f"the schedule stalled after {probes} of {cycles} probe cycles")
    sched = coord.schedule(SCOPE)
    assert sched is not None
    assert failed_waves >= cycles - 1, (
        f"only {failed_waves} of {probes} probes that got through ramped the scope: "
        f"a straggler from a counted wave was read as the next probe failing"
    )
    assert sched.attempts <= failed_waves + 1, (
        f"{sched.attempts} attempts for {failed_waves} failed waves in {probes} probe cycles: "
        f"stragglers from counted waves spent the budget"
    )
