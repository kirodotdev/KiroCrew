"""``AdaptivePolicy`` -- the pure AIMD state machine (RFC overload-resilience §5.2).

Every test drives the policy with hand-built samples carrying their own
timestamps, so the sequence of caps below is PRODUCED by the controller's
rules, never by calling a lower-cap API by hand. Pinned here:

* the 10 -> 6 -> 4 descent under injected concurrency timeouts, and the plain
  x0.5 descent when nothing in flight is known to be healthy;
* the two tracks read different evidence: loop lag and free memory shape the
  spawn gate only, never the execution cap;
* a single provider's 429s never lower the host cap;
* the decrease cooldown and the hysteresis band (a noisy series around the
  threshold produces no oscillation);
* slow recovery: +1 per clean window, never more;
* pause-and-probe under severe pressure, on the spawn gate only;
* the fresh-start cap (the exec track at its ceiling), the ceiling, and
  ``mode="fixed"``.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from kiro_crew.adaptive.policy import (
    ACTION_DECREASE,
    ACTION_FIXED,
    ACTION_HOLD,
    ACTION_INCREASE,
    ACTION_PAUSE,
    ACTION_PROBE,
    ACTION_RESUME,
    MODE_FIXED,
    AdaptivePolicy,
    PolicyParams,
    params_from_config,
)
from kiro_crew.adaptive.signals import (
    SIGNAL_GATE_FAILURES,
    SIGNAL_GATE_SLOW_INITS,
    SIGNAL_LOOP_LAG,
    SIGNAL_MEMORY,
    SIGNAL_SLOW_KEYS,
    SIGNAL_TIMEOUTS,
    Sample,
    SpawnGateStats,
    Thresholds,
    classify,
)
from kiro_crew.mcp_gateway.admission import OUTCOME_FAILURE, SpawnGate

pytestmark = pytest.mark.timeout(30)


@pytest.mark.parametrize("slow_start,window", [(True, 5), (False, 30)])
def test_fresh_progress_probes_one_slot_without_waiting_for_task_completion(slow_start, window):
    policy = AdaptivePolicy(PolicyParams(exec_initial=1, exec_ceiling=64, slow_start=slow_start))
    sample = Sample(t=0, running=1, queued=63, free_mem_mb=32768)
    policy.observe(sample)
    result = policy.observe(replace(sample, t=window, progressing=1))
    assert result.action == ACTION_INCREASE
    assert result.effective_exec_cap == 2
    assert result.spawn_gate_capacity == 4
    assert "probe" in result.reason
    # Unchanged activity cannot keep buying slots after the clean window.
    result = policy.observe(replace(sample, t=window * 2, running=2))
    assert result.effective_exec_cap == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"per_provider_429": {"provider": 1}},
        {"progressing": 0},
        {"running": 0},
        {"queued": 0},
    ],
)
def test_progress_probe_requires_fresh_progress_waiting_work_and_no_throttle(overrides):
    policy = AdaptivePolicy(PolicyParams(exec_initial=1, exec_ceiling=64, slow_start=True))
    sample = Sample(t=0, running=1, queued=63, free_mem_mb=32768, progressing=1)
    policy.observe(sample)
    result = policy.observe(replace(sample, t=5, **overrides))
    assert result.effective_exec_cap == 1


@pytest.mark.parametrize(
    "overrides", [{"free_mem_mb": -1}, {"free_mem_mb": 3000}, {"loop_lag_ms": 150}]
)
def test_free_memory_and_loop_lag_do_not_gate_the_progress_probe(overrides):
    """The spawn floor prices every start, and the gateway's loop lag is not
    the subagents' health: neither is a term of the exec track's probe."""
    policy = AdaptivePolicy(PolicyParams(exec_initial=1, exec_ceiling=64, slow_start=True))
    sample = Sample(t=0, running=1, queued=63, free_mem_mb=32768, progressing=1)
    policy.observe(sample)
    result = policy.observe(replace(sample, t=5, **overrides))
    assert result.effective_exec_cap == 2


def test_progress_during_pressure_cannot_buy_a_later_probe():
    policy = AdaptivePolicy(PolicyParams(exec_initial=1, exec_ceiling=64))
    sample = Sample(t=0, running=1, queued=63, free_mem_mb=32768)
    policy.observe(sample)
    # A soft WORK signal (a slow start) holds the probe; the clean window then
    # runs from it.
    policy.observe(replace(sample, t=5, progressing=1, start_latency_p95_ms=40_000.0))
    result = policy.observe(replace(sample, t=40))
    assert result.effective_exec_cap == 1
    result = policy.observe(replace(sample, t=45, progressing=1))
    assert result.effective_exec_cap == 2


TH = Thresholds()


def _params(**over: object) -> PolicyParams:
    """Congestion-avoidance params: SLOW START OFF unless a test asks for it.

    Every test below this line pins the steady-state AIMD rules -- the shaped
    descent, the cooldown, the hysteresis band, ``+1`` per clean window -- and
    those rules are unchanged. Slow start is a separate regime that only a
    process which has never met pressure is in, so it gets its own class
    (:class:`TestSlowStart`) rather than shifting every cap in these.
    ``params_from_config`` is where the shipped default (ON) is pinned.
    """
    base: dict[str, object] = dict(exec_ceiling=10, exec_initial=10, floor=1, slow_start=False)
    base.update(over)
    return PolicyParams(**base)  # type: ignore[arg-type]


def _sample(t: float, **over: object) -> Sample:
    """A clean, idle sample at time ``t`` unless ``over`` says otherwise."""
    base: dict[str, object] = dict(
        t=t,
        loop_lag_ms=10.0,
        free_mem_mb=16_000.0,
        running=0,
        queued=0,
        completions=0,
    )
    base.update(over)
    return Sample(**base)  # type: ignore[arg-type]


def _work(t: float, **over: object) -> Sample:
    """Corroborated WORK pressure -- attributable timeouts on two distinct MCP
    servers -- with nothing assumed healthy: the evidence that cuts the exec
    track (and, being two signals, the spawn gate too)."""
    base: dict[str, object] = dict(
        attributable_timeout_rate=0.5, attributable_timeouts=2, slow_or_failing_keys=2
    )
    base.update(over)
    return _sample(t, **base)


def _timeouts(t: float, *, running: int, timed_out: int, completions: int = 0) -> Sample:
    """``running`` starts in flight, ``timed_out`` of them attributable timeouts
    on two distinct MCP servers -- the SPEC's "10 concurrent starts wedge" shape."""
    return _sample(
        t,
        running=running,
        queued=20,
        healthy_in_flight=running - timed_out,
        attributable_timeout_rate=timed_out / max(1, running),
        attributable_timeouts=timed_out,
        slow_or_failing_keys=2,
        completions=completions,
    )


# --- fresh start ---------------------------------------------------------------


class TestFreshStart:
    def test_fresh_process_starts_at_the_ceiling(self) -> None:
        assert AdaptivePolicy(PolicyParams(exec_ceiling=32)).exec_cap == 32
        assert AdaptivePolicy(PolicyParams(exec_ceiling=3)).exec_cap == 3
        # A test that pins a rule from a lower cap passes exec_initial.
        assert AdaptivePolicy(_params(exec_ceiling=32, exec_initial=4)).exec_cap == 4
        assert AdaptivePolicy(_params(exec_ceiling=3, exec_initial=4)).exec_cap == 3

    def test_gate_starts_at_its_own_initial(self) -> None:
        pol = AdaptivePolicy(_params(gate_initial=4, gate_floor=1, gate_ceiling=8))
        assert pol.gate_cap == 4

    def test_params_from_config_defaults(self) -> None:
        p = params_from_config(object(), exec_ceiling=12)
        assert (p.exec_initial, p.floor, p.exec_ceiling) == (None, 1, 12)
        assert p.exec_start == 12  # the exec track starts at the ceiling

        class _Agent:
            adaptive_initial = 4  # deprecated and inert

        class _Cfg:
            agent = _Agent()

        assert params_from_config(_Cfg(), exec_ceiling=12).exec_start == 12
        assert (p.gate_initial, p.gate_floor, p.gate_ceiling) == (4, 1, 8)
        assert p.decrease_factor == 0.5
        assert p.increase_successes == 20
        assert p.thresholds.mem_critical_mb == 2048.0
        # Slow start ships ON: a fresh gateway climbs to what the host allows
        # in seconds instead of ~30 minutes of clean windows.
        assert p.slow_start is True
        assert (p.slow_start_factor, p.slow_start_successes) == (2, 1)
        assert p.slow_start_clean_secs == 5.0

    def test_slow_start_can_be_turned_off_in_config(self) -> None:
        class _Agent:
            adaptive_slow_start = False

        class _Cfg:
            agent = _Agent()

        assert params_from_config(_Cfg(), exec_ceiling=12).slow_start is False


# --- the shaped descent ----------------------------------------------------


class TestDescent:
    def test_ten_six_four_under_injected_concurrency_timeouts(self) -> None:
        """10 in flight, 4 time out -> 6; 6 in flight, 2 time out -> 4.

        The descent is what ``observe`` returns for the injected samples; the
        test never sets a cap. Cooldown is honoured between the two cuts.
        """
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=10))
        caps = [pol.exec_cap]

        d = pol.observe(_timeouts(0.0, running=10, timed_out=4))
        assert d.action == ACTION_DECREASE
        assert {SIGNAL_TIMEOUTS, SIGNAL_SLOW_KEYS} <= set(d.signals)
        caps.append(d.effective_exec_cap)

        # Inside the 30 s cooldown: pressure persists, nothing more is cut.
        d = pol.observe(_timeouts(10.0, running=6, timed_out=2))
        assert d.action == ACTION_HOLD
        assert d.effective_exec_cap == 6

        d = pol.observe(_timeouts(31.0, running=6, timed_out=2))
        assert d.action == ACTION_DECREASE
        caps.append(d.effective_exec_cap)

        assert caps == [10, 6, 4]

    def test_plain_halving_when_no_healthy_floor_is_known(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=8, exec_initial=8, gate_initial=8))
        t = 0.0
        seen = []
        for _ in range(5):
            d = pol.observe(_work(t, running=8, queued=4))
            seen.append(d.effective_exec_cap)
            t += 31.0
        assert seen == [4, 2, 1, 1, 1]
        # Two work signals corroborate for the gate too: it halves alongside,
        # down to its own floor.
        assert pol.gate_cap == 1

    def test_descent_always_makes_progress_and_never_undercuts_healthy_work(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=10))
        # Work pressure with every one of the 10 starts still healthy: the
        # healthy bound would keep the cap at 10, but a decrease always cuts by >= 1.
        d = pol.observe(_work(0.0, running=10, healthy_in_flight=10))
        assert d.action == ACTION_DECREASE and d.effective_exec_cap == 9
        # Healthy work above the halving target is the target: 9 -> 7, not 5.
        d = pol.observe(_timeouts(31.0, running=9, timed_out=2))
        assert d.effective_exec_cap == 7

    def test_at_the_floor_pressure_holds(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=4, exec_initial=1, gate_initial=1))
        d = pol.observe(_work(0.0))
        assert d.action == ACTION_HOLD
        assert d.effective_exec_cap == 1
        assert "floor" in d.reason


# --- corroboration -------------------------------------------------------------


class TestCorroboration:
    def test_a_single_soft_signal_never_decreases(self) -> None:
        pol = AdaptivePolicy(_params())
        d = pol.observe(_sample(0.0, attributable_timeout_rate=0.5, attributable_timeouts=2))
        assert d.action == ACTION_HOLD
        assert d.effective_exec_cap == 10
        d = pol.observe(_sample(31.0, slow_or_failing_keys=3))
        assert d.action == ACTION_HOLD
        assert d.effective_exec_cap == 10

    def test_one_slow_server_is_not_the_host(self) -> None:
        """One PoolKey failing plus a high timeout rate is that server's fault
        until a second key corroborates it."""
        pol = AdaptivePolicy(_params())
        high = dict(attributable_timeout_rate=0.9, attributable_timeouts=9)
        d = pol.observe(_sample(0.0, slow_or_failing_keys=1, **high))
        assert d.action == ACTION_HOLD
        d = pol.observe(_sample(31.0, slow_or_failing_keys=2, **high))
        assert d.action == ACTION_DECREASE

    def test_memory_cuts_the_spawn_gate_alone_and_never_the_exec_cap(self) -> None:
        pol = AdaptivePolicy(_params(gate_initial=4))
        d = pol.observe(_sample(0.0, running=10, free_mem_mb=2048.0))
        assert d.action == ACTION_DECREASE
        assert d.spawn_gate_capacity == 2
        assert d.effective_exec_cap == 10
        assert d.reason.startswith("spawn gate: corroborated pressure")

    def test_loop_lag_moves_neither_track(self) -> None:
        """The gateway's own loop lag is no evidence about the MCP daemon's
        forks: no lag, however severe, cuts or pauses the gate of a host whose
        backends are not failing."""
        for lag in (250.0, 468.0, 9_000.0):
            pol = AdaptivePolicy(_params(gate_initial=4))
            for t in (0.0, 5.0, 10.0):
                d = pol.observe(_sample(t, running=10, loop_lag_ms=lag))
                assert d.action == ACTION_HOLD, (lag, d)
                assert SIGNAL_LOOP_LAG in d.signals, "still reported, just not acted on"
                assert (d.spawn_gate_capacity, d.effective_exec_cap) == (4, 10)
                assert not d.paused

    def test_the_gates_own_evidence_cuts_it_alone(self) -> None:
        failing = SpawnGateStats(capacity=4, in_flight=4, failures=0)
        pol = AdaptivePolicy(_params(gate_initial=4))
        pol.observe(_sample(0.0, spawn_gate=failing))
        d = pol.observe(_sample(5.0, spawn_gate=replace(failing, failures=2)))
        assert d.action == ACTION_DECREASE and d.spawn_gate_capacity == 2
        assert SIGNAL_GATE_FAILURES in d.signals

        slow = SpawnGateStats(capacity=4, in_flight=4, slow_inits=2)
        pol = AdaptivePolicy(_params(gate_initial=4))
        d = pol.observe(_sample(0.0, spawn_gate=slow))
        assert d.action == ACTION_DECREASE and d.spawn_gate_capacity == 2
        assert SIGNAL_GATE_SLOW_INITS in d.signals

    def test_a_cut_gate_climbs_back_to_its_fresh_start_without_demand(self) -> None:
        """A cut is not permanent just because no backend start sits queued at
        the cap: idle and clear of its signals, the gate steps +1 per window up
        to ``gate_start`` and stops there."""
        pol = AdaptivePolicy(_params(gate_initial=4))
        pol.observe(_sample(0.0, free_mem_mb=2048.0))
        pol.observe(_sample(30.0, free_mem_mb=2048.0))
        assert pol.gate_cap == 1
        caps = []
        t = 30.0
        for _ in range(60):  # five minutes of idle, clean samples
            t += 5.0
            caps.append((t, pol.observe(_sample(t)).spawn_gate_capacity))
        assert all(cap == 1 for at, cap in caps if at < 30.0 + 60.0)
        assert caps[-1][1] == 4, caps
        assert max(cap for _, cap in caps) == 4

    def test_loop_lag_does_not_restart_the_gates_recovery_clock(self) -> None:
        pol = AdaptivePolicy(_params(gate_initial=4))
        pol.observe(_sample(0.0, free_mem_mb=2048.0))
        assert pol.gate_cap == 2
        d = pol.observe(_sample(61.0, loop_lag_ms=900.0))
        assert d.spawn_gate_capacity == 3, d

    def test_one_slow_init_is_not_evidence(self) -> None:
        one = SpawnGateStats(capacity=4, in_flight=4, slow_inits=1)
        pol = AdaptivePolicy(_params(gate_initial=4))
        d = pol.observe(_sample(0.0, spawn_gate=one))
        assert d.spawn_gate_capacity == 4 and SIGNAL_GATE_SLOW_INITS not in d.signals

    def test_one_attributable_timeout_is_not_evidence(self) -> None:
        """A rate of 1.0 from a single timed-out start is that start or its
        server, not the host; a second one in the window is."""
        for timed_out, fired in ((1, frozenset()), (2, {SIGNAL_TIMEOUTS})):
            sample = _sample(  # flake-ok: a timeout rate and count, not a wait bound
                0.0, attributable_timeout_rate=1.0, attributable_timeouts=timed_out
            )
            assert classify(sample, TH).signals == fired, timed_out

    def test_nothing_is_sufficient_alone_for_the_exec_cap(self) -> None:
        report = classify(_sample(0.0, loop_lag_ms=3000.0, free_mem_mb=500.0), TH)
        assert report.corroborated and report.severe  # the all-signal verdict
        assert report.exec_signals == frozenset() and not report.exec_corroborated
        report = classify(
            _sample(0.0, attributable_timeout_rate=0.5, attributable_timeouts=2, loop_lag_ms=400.0),
            TH,
        )
        assert report.exec_signals == {SIGNAL_TIMEOUTS} and not report.exec_corroborated

    def test_single_provider_429_does_not_lower_the_cap(self) -> None:
        pol = AdaptivePolicy(_params())
        t = 0.0
        for _ in range(6):
            d = pol.observe(_sample(t, per_provider_429={"bedrock": 40}, running=10, queued=5))
            t += 31.0
            assert d.effective_exec_cap == 10
            assert d.spawn_gate_capacity == 4
            assert d.action == ACTION_HOLD
            # ...but the scope IS reported for the dependency coordinator.
            assert d.throttled_providers == ("bedrock",)

    def test_provider_429_is_not_a_signal_in_the_classifier(self) -> None:
        report = classify(_sample(0.0, per_provider_429={"openai": 3, "bedrock": 0}), TH)
        assert not report.any
        assert report.throttled_providers == frozenset({"openai"})


# --- cooldown + hysteresis -----------------------------------------------------


class TestCooldownAndHysteresis:
    def test_cooldown_blocks_a_second_cut_and_discards_successes(self) -> None:
        pol = AdaptivePolicy(_params(increase_successes=5))
        pol.observe(_work(0.0, completions=0))
        assert pol.exec_cap == 5
        # 29 s later, still failing: a hold, not a cut.
        d = pol.observe(_work(29.0))
        assert d.action == ACTION_HOLD and pol.exec_cap == 5
        # Successes that landed before the next decrease do not count towards
        # an increase afterwards: after the cut the base is reset.
        pol.observe(_work(31.0, completions=50))
        assert pol.exec_cap == 3
        d = pol.observe(_sample(62.0, completions=50, running=3, queued=2))
        assert d.action == ACTION_HOLD  # 0 successes since the cut

    def test_a_gate_only_cut_keeps_the_exec_track_earned_successes(self) -> None:
        """Exec already at its floor, the gate cut by a memory sample: the exec
        completions counted so far survive the cut, so the next clean window
        buys exec its increase with NO further completion.

        This is the shape of a host that ran one subagent at a time for two
        days: every ``>= 250 ms`` loop-lag tick lowered the gate (or held it at
        its floor) and, with both tracks reset on every transition, wiped the
        exec completions earned since the last exec change. Serial completions
        take 15-30 minutes each here, so re-owing them after each tick meant
        the exec cap never climbed back from 1.

        Completions are held CONSTANT across the cut, which is what isolates
        the base: a surviving base leaves a positive delta and increases, while
        a base reset to the count at the cut leaves zero and holds. The memory
        sample carries no exec demand, so the exec track cannot spend the
        completions on that sample either.
        """
        pol = AdaptivePolicy(
            _params(
                exec_ceiling=4,
                exec_initial=1,
                gate_initial=4,
                gate_floor=1,
                increase_successes=20,
            )
        )
        pol.observe(_sample(0.0))  # first sample fixes the clean-window baseline
        d = pol.observe(_sample(40.0, free_mem_mb=2048.0, completions=19))
        assert d.action == ACTION_DECREASE
        assert (pol.exec_cap, pol.gate_cap) == (1, 2)  # exec at floor, gate cut
        # 31 s of clean samples later, with NO new completion: the 19 already
        # earned still count, because the cut moved the gate and not exec.
        d = pol.observe(_sample(71.0, completions=19, running=1, queued=5))
        assert d.action == ACTION_INCREASE, d
        assert pol.exec_cap == 2

    def test_an_exec_only_cut_keeps_the_gate_track_earned_inits(self) -> None:
        """The mirror image: gate at its floor, exec cut, the gate's inits survive."""
        pol = AdaptivePolicy(
            _params(
                exec_ceiling=8,
                exec_initial=4,
                gate_initial=1,
                gate_floor=1,
                gate_ceiling=8,
                increase_successes=20,
            )
        )
        pol.observe(_sample(0.0))
        busy = SpawnGateStats(capacity=1, in_flight=1, queued=2, successes=19)
        d = pol.observe(_work(40.0, spawn_gate=busy, running=4, queued=4))
        assert d.action == ACTION_DECREASE
        assert (pol.exec_cap, pol.gate_cap) == (2, 1)  # exec cut, gate at floor
        busy = SpawnGateStats(capacity=1, in_flight=1, queued=2, successes=20)
        d = pol.observe(_sample(71.0, spawn_gate=busy, running=0, queued=0))
        assert d.action == ACTION_INCREASE, d
        assert (pol.exec_cap, pol.gate_cap) == (2, 2)  # exec had no demand

    def test_the_cut_track_still_discards_its_own_successes(self) -> None:
        """Per-track means the moved track IS reset: exec cut, exec re-owes 20."""
        pol = AdaptivePolicy(_params(exec_ceiling=8, exec_initial=4, increase_successes=20))
        pol.observe(_sample(0.0))
        d = pol.observe(_work(40.0, completions=19, running=4, queued=4))
        assert d.action == ACTION_DECREASE and pol.exec_cap == 2
        d = pol.observe(_sample(71.0, completions=20, running=2, queued=4))
        assert d.action == ACTION_HOLD and pol.exec_cap == 2  # 1 success since the cut
        d = pol.observe(_sample(102.0, completions=39, running=2, queued=4))
        assert d.action == ACTION_INCREASE and pol.exec_cap == 3

    def test_noisy_series_around_the_threshold_does_not_oscillate(self) -> None:
        """Free memory bouncing across the critical line: the gate cuts, then
        holds; the execution cap never moves.

        The gate's increase side needs memory at or above the pressure line AND
        30 s without any of its signals, so the samples between critical and
        pressure neither cut nor raise -- the hysteresis band absorbs the noise.
        """
        pol = AdaptivePolicy(_params(exec_ceiling=8, exec_initial=8, gate_initial=8))
        mems = [2000.0, 3000.0, 2000.0, 3000.0, 3000.0, 2000.0, 3000.0, 2000.0, 3000.0, 3000.0]
        gates = []
        t = 0.0
        for mem in mems:
            busy = SpawnGateStats(capacity=pol.gate_cap, in_flight=pol.gate_cap, queued=4)
            d = pol.observe(
                _sample(t, free_mem_mb=mem, running=8, queued=8, completions=1000, spawn_gate=busy)
            )
            gates.append(d.spawn_gate_capacity)
            assert d.effective_exec_cap == 8
            t += 5.0
        assert gates[0] == 4
        # After the first cut inside the cooldown nothing moves; past the
        # cooldown the critical samples cut again (that IS pressure), but never
        # is a cut followed by a raise within the series.
        assert all(b <= a for a, b in zip(gates, gates[1:])), gates

    def test_a_gate_increase_needs_the_hysteresis_side_not_merely_no_signal(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=8, exec_initial=8, increase_successes=1))
        # Memory between critical and pressure: no signal, but not clear.
        for i in range(10):
            busy = SpawnGateStats(capacity=4, in_flight=4, queued=2, successes=(i + 1) * 5)
            d = pol.observe(_sample(float(i * 31), free_mem_mb=3000.0, spawn_gate=busy))
            assert d.spawn_gate_capacity == 4, d
        assert d.action == ACTION_HOLD
        # Loop lag inside the old hysteresis band is not the gate's to read.
        busy = SpawnGateStats(capacity=4, in_flight=4, queued=2, successes=500)
        d = pol.observe(_sample(400.0, loop_lag_ms=150.0, spawn_gate=busy))
        assert d.spawn_gate_capacity == 5

    def test_the_exec_track_has_no_lag_or_memory_hysteresis(self) -> None:
        """The band that holds the gate is a host question; the exec track climbs
        on its own work evidence inside it."""
        pol = AdaptivePolicy(_params(exec_ceiling=8, exec_initial=4, increase_successes=1))
        pol.observe(_sample(0.0))
        d = pol.observe(_sample(31.0, loop_lag_ms=150.0, running=4, queued=4, completions=5))
        assert d.effective_exec_cap == 5
        d = pol.observe(_sample(62.0, free_mem_mb=3000.0, running=5, queued=4, completions=10))
        assert d.effective_exec_cap == 6


# --- slow recovery -------------------------------------------------------------


class TestSlowRecovery:
    def test_plus_one_per_clean_window_with_demand_and_successes(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, increase_successes=20))
        completions = 0
        caps = []
        t = 0.0
        # Plenty of successes every 5 s, demand always at the cap.
        for _ in range(40):
            completions += 30
            d = pol.observe(_sample(t, running=pol.exec_cap, queued=10, completions=completions))
            caps.append(d.effective_exec_cap)
            t += 5.0
        # One step per 30 s window: at 30, 60, 90 ... (first at t=30: 7th sample).
        assert caps[:7] == [4, 4, 4, 4, 4, 4, 5]
        increases = [i for i, (a, b) in enumerate(zip(caps, caps[1:])) if b > a]
        gaps = [b - a for a, b in zip(increases, increases[1:])]
        assert gaps and all(g >= 6 for g in gaps), (caps, increases)
        assert all(b - a <= 1 for a, b in zip(caps, caps[1:]))

    def test_no_demand_no_increase(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, increase_successes=1))
        for i in range(8):
            d = pol.observe(_sample(float(i * 31), running=2, queued=0, completions=i * 10))
        assert d.effective_exec_cap == 4

    def test_gate_earns_on_inits_and_its_own_demand(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=4, exec_initial=4, increase_successes=20))
        pol.observe(_sample(0.0))  # first sample fixes the clean-window baseline
        busy = SpawnGateStats(capacity=4, in_flight=4, queued=3, successes=25)
        d = pol.observe(_sample(31.0, spawn_gate=busy, running=0, queued=0))
        assert d.spawn_gate_capacity == 5
        assert d.effective_exec_cap == 4  # exec had no demand and is at ceiling
        idle = SpawnGateStats(capacity=5, in_flight=0, queued=0, successes=60)
        d = pol.observe(_sample(62.0, spawn_gate=idle))
        assert d.spawn_gate_capacity == 5


# --- per-admission-point saturation and the cut floor --------------------------


class TestPerAdmissionPointSaturation:
    """The runner lane and the sub-agent manager are two admission points on
    one effective cap. Demand sums across them for reporting, but the earn
    gate's pressure test is a per-point question (``saturating_demand`` = the
    busier point's running + queued), the progress probe's is per-point running
    (``saturating``), and lane slots -- which carry no stall signal -- are never
    the cut floor."""

    def test_demand_split_below_cap_at_both_points_earns_nothing(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, increase_successes=1))
        # running = 4 (two manager + two lane) satisfies the OLD summed test,
        # but neither point carries cap-deep demand: saturating_demand =
        # max(2, 2) = 2 < cap 4 with nothing queued at either point.
        d = None
        for i in range(8):
            d = pol.observe(
                _sample(
                    float(i * 31),
                    running=4,
                    saturating=2,
                    saturating_demand=2,
                    queued=0,
                    completions=i * 10,
                )
            )
        assert d is not None and d.effective_exec_cap == 4  # no step without a saturated point

    def test_a_single_point_cap_deep_demand_earns(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, increase_successes=1))
        pol.observe(_sample(0.0))  # baseline
        # One point carries cap-deep demand on its own (two running + a queue):
        # saturating_demand = 4 >= cap 4, so a completion earns the step up.
        d = pol.observe(
            _sample(
                31.0,
                running=2,
                saturating=2,
                saturating_demand=4,
                queued=2,
                completions=50,
            )
        )
        assert d.effective_exec_cap == 5

    def test_slow_start_earns_with_running_below_cap_and_a_deep_queue(self) -> None:
        """A completion with the busy point's running BELOW the cap but a
        cap-deep queue still earns -- the queue is that point's demand, so the
        per-point demand test passes even though no slot is at the cap yet."""
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, increase_successes=1))
        pol.observe(_sample(0.0))
        d = pol.observe(
            _sample(
                31.0,
                running=3,
                saturating=3,
                saturating_demand=63,  # 3 running + a 60-deep queue at one point
                queued=60,
                completions=50,
            )
        )
        assert d.effective_exec_cap == 5

    def test_at_cap_demand_defaults_to_total_demand_when_not_measured(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, increase_successes=1))
        pol.observe(_sample(0.0))
        # A sample with no per-point measure (pre-lane shape) reads total
        # ``demand`` -- running + queued -- for the earn gate.
        d = pol.observe(_sample(31.0, running=4, queued=10, completions=50))
        assert d.effective_exec_cap == 5

    def test_lane_running_is_not_the_cut_floor(self) -> None:
        """A corroborated cut with the lane at the cap HALVES: lane slots have
        no stall detection, so they do not enter ``healthy_in_flight`` and
        cannot prop the decrease target up to a one-slot trim."""
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=10))
        # 10 "running" are all on the lane (healthy_in_flight stays 0, as the
        # controller leaves lane slots out of healthy), with corroborated
        # work pressure.
        d = pol.observe(_work(0.0, running=10, saturating=10, healthy_in_flight=0))
        assert d.action == ACTION_DECREASE
        assert d.effective_exec_cap == 5  # halved, not 9


# --- slow start and the host cap -----------------------------------------------


class TestSlowStart:
    """The climb a process gets before it has ever met pressure.

    The asymmetry these pin is the one that made a 64 ceiling unreachable:
    a decrease HALVES on one corroborated sample, while the old increase was
    ``+1`` per 30 s gated on a flat 20 completions -- so crossing 4 -> 64 cost
    ~30 minutes of perfectly clean windows and ~1200 finished runs, and a cap
    cut to the floor needed 20 SERIAL runs to buy its first step back.
    """

    def _ss(self, **over: object) -> PolicyParams:
        base: dict[str, object] = dict(exec_ceiling=64, exec_initial=4, floor=1, slow_start=True)
        base.update(over)
        return PolicyParams(**base)  # type: ignore[arg-type]

    def _busy(self, t: float, cap: int, completions: int, **over: object) -> Sample:
        """Clear sample with real demand at *cap*."""
        return _sample(t, running=cap, queued=50, completions=completions, **over)

    def test_doubles_per_window_up_to_the_user_ceiling(self) -> None:
        pol = AdaptivePolicy(self._ss(exec_ceiling=16))
        completions = 0
        caps = []
        t = 0.0
        for _ in range(8):
            completions += 5
            caps.append(pol.observe(self._busy(t, pol.exec_cap, completions)).effective_exec_cap)
            t += 5.0
        # First sample fixes the clean-window baseline, then x2 per 5 s window,
        # and the user's ceiling is where it stops.
        assert caps == [4, 8, 16, 16, 16, 16, 16, 16], caps

    def test_no_static_host_prediction_sits_under_the_user_ceiling(self) -> None:
        """The ceiling is the user's number; the host is judged live, not guessed.

        A p90-peak memory/CPU prediction clamping the climb pins a 32-core host
        with tens of GB free at its fresh-start cap. Only the live pressure
        signals in the sample decide whether an increase is safe, and a clear
        host with demand climbs all the way to the configured ceiling.
        """
        pol = AdaptivePolicy(self._ss(exec_ceiling=64))
        completions = 0
        t = 0.0
        for _ in range(8):
            completions += 5
            d = pol.observe(self._busy(t, pol.exec_cap, completions))
            t += 5.0
        assert d.effective_exec_cap == 64
        assert "host_cap" not in pol.snapshot()

    def test_free_memory_neither_brakes_nor_cuts_the_exec_track(self) -> None:
        """Free memory is the spawn floor's to judge, start by start: the exec
        track neither withholds growth under the pressure line nor cuts at the
        critical one. The gate still reads it."""
        pol = AdaptivePolicy(self._ss(exec_ceiling=64))
        for i in range(3):
            pol.observe(self._busy(float(i * 5), pol.exec_cap, (i + 1) * 5))
        assert pol.exec_cap == 16
        d = pol.observe(self._busy(15.0, 16, 100, free_mem_mb=3072.0))
        assert d.effective_exec_cap == 32
        d = pol.observe(self._busy(20.0, 32, 200, free_mem_mb=1024.0))
        assert d.effective_exec_cap == 32
        assert SIGNAL_MEMORY in d.signals and d.spawn_gate_capacity < 4

    def test_one_corroborated_pressure_ends_slow_start_for_the_process(self) -> None:
        pol = AdaptivePolicy(self._ss())
        pol.observe(self._busy(0.0, 4, 5))
        d = pol.observe(self._busy(5.0, 4, 10))
        assert d.effective_exec_cap == 8 and pol.slow_start is True
        # Corroborated work pressure: halve, and leave slow start.
        pol.observe(
            self._busy(
                10.0,
                8,
                10,
                attributable_timeout_rate=0.5,
                attributable_timeouts=4,
                slow_or_failing_keys=2,
            )
        )
        assert pol.exec_cap == 4 and pol.slow_start is False
        # From here the climb is +1 per 30 s window, never x2 again.
        caps = []
        completions = 10
        t = 41.0
        for _ in range(4):
            completions += 30
            caps.append(pol.observe(self._busy(t, pol.exec_cap, completions)).effective_exec_cap)
            t += 31.0
        assert caps == [5, 6, 7, 8], caps

    def test_config_off_then_on_restores_slow_start_before_pressure(self) -> None:
        pol = AdaptivePolicy(self._ss())
        pol.update_params(replace(pol.params, slow_start=False))
        assert pol.slow_start is False
        pol.update_params(replace(pol.params, slow_start=True))
        assert pol.slow_start is True
        pol.observe(self._busy(0.0, 4, 1))
        d = pol.observe(self._busy(5.0, 4, 2))
        assert d.action == ACTION_INCREASE
        assert d.effective_exec_cap == 8

    def test_pressure_held_by_the_cooldown_retires_slow_start(self) -> None:
        pol = AdaptivePolicy(self._ss())
        pol.observe(self._busy(0.0, 4, 5, loop_lag_ms=300.0))  # cut, cooldown starts
        assert pol.slow_start is False
        pol.update_params(replace(pol.params, slow_start=False))
        pol.update_params(replace(pol.params, slow_start=True))
        assert pol.slow_start is False, "pressure already seen does not expire on a config edit"

    def test_severe_pressure_pause_retires_slow_start(self) -> None:
        pol = AdaptivePolicy(self._ss())
        for t in (0.0, 5.0):
            pol.observe(self._busy(t, 4, 0, free_mem_mb=1000.0))
        assert pol.paused is True and pol.slow_start is False
        pol.update_params(replace(pol.params, slow_start=False))
        pol.update_params(replace(pol.params, slow_start=True))
        assert pol.slow_start is False, "a pause retires slow start for the process lifetime"

    def test_the_increase_bar_scales_with_the_cap_not_a_flat_twenty(self) -> None:
        """``min(increase_successes, cap)`` -- one wave of the CURRENT cap.

        At the floor the old flat 20 meant twenty runs each executed ALONE
        before a second slot was allowed, which is what kept a floored cap
        floored on a busy gateway.
        """
        pol = AdaptivePolicy(_params(exec_ceiling=64, exec_initial=4, increase_successes=20))
        pol.observe(_sample(0.0))
        d = pol.observe(_sample(31.0, running=4, queued=50, completions=4))
        assert d.effective_exec_cap == 5, d
        # The bar never exceeds increase_successes: at cap 20+ it is 20 again.
        pol = AdaptivePolicy(_params(exec_ceiling=64, exec_initial=30, increase_successes=20))
        pol.observe(_sample(0.0))
        assert pol.observe(_sample(31.0, running=30, queued=50, completions=19)).action == (
            ACTION_HOLD
        )
        assert pol.observe(_sample(62.0, running=30, queued=50, completions=20)).action == (
            ACTION_INCREASE
        )

    def test_slow_start_still_needs_demand_and_a_clear_sample(self) -> None:
        pol = AdaptivePolicy(self._ss())
        # Idle: no demand, no growth, however clean the host is.
        for i in range(6):
            d = pol.observe(_sample(float(i * 5), running=0, queued=0, completions=i * 5))
        assert d.effective_exec_cap == 4
        # A soft work signal (slow starts) on every sample: not clear for growth.
        for i in range(6):
            d = pol.observe(
                _sample(
                    200.0 + i * 5,
                    start_latency_p95_ms=40_000.0,
                    running=4,
                    queued=50,
                    completions=100 + i,
                )
            )
        assert d.effective_exec_cap == 4

    def test_an_idle_step_beside_a_doubled_gate_step_reports_both_moves(self) -> None:
        # Slow start doubles the gate step: the note names the real move.
        pol = AdaptivePolicy(
            _params(exec_ceiling=9, exec_initial=1, slow_start=True, increase_successes=1)
        )
        pol.observe(_sample(0.0))
        # A raised fresh-start value leaves the cap below it without any
        # pressure, so slow start is still on.
        pol.update_params(replace(pol.params, exec_initial=4))
        assert pol.exec_cap == 1 and pol.slow_start
        busy = SpawnGateStats(capacity=4, in_flight=4, queued=2, successes=5)
        d = pol.observe(_sample(60.0, spawn_gate=busy))
        assert d.effective_exec_cap == 2 and d.spawn_gate_capacity == 8
        assert "spawn gate target 4 -> 8 on backend inits" in d.reason
        # The idle figure is the clock the rule judged, not one reset by the step.
        assert "idle and clear for 60s" in d.reason

    def test_snapshot_reports_the_regime(self) -> None:
        pol = AdaptivePolicy(self._ss())
        pol.observe(self._busy(0.0, 4, 1))
        snap = pol.snapshot()
        assert snap["slow_start"] is True
        assert snap["exec_ceiling"] == 64

    def test_slow_start_does_not_lower_the_spawn_gate_bar(self) -> None:
        """Slow start eases the EXECUTION bar only; the gate still owes 20.

        The gate's whole range is ``4 -> 8`` -- one doubling -- so easing its bar
        to a single success would hand a respawned daemon its full backend
        capacity back for one init, against the restart-rebase contract that
        pins the bar to ``increase_successes``.
        """
        pol = AdaptivePolicy(self._ss(increase_successes=20))
        gate = SpawnGateStats(capacity=4, in_flight=4, queued=10, successes=1)
        # Clean, gate demand present, one init landed: exec doubles, gate holds.
        d = pol.observe(self._busy(0.0, 4, 1, spawn_gate=gate))
        assert d.spawn_gate_capacity == 4
        d = pol.observe(self._busy(5.0, pol.exec_cap, 5, spawn_gate=gate))
        assert d.effective_exec_cap == 8  # the exec track DID move
        assert d.spawn_gate_capacity == 4
        # Strictly between the gate's own cap (4) and the bar (20): this is the
        # sample that separates the flat bar from a cap-scaled one. A
        # ``min(increase_successes, gate_cap)`` bar would open the gate here.
        mid = SpawnGateStats(capacity=4, in_flight=4, queued=10, successes=10)
        d = pol.observe(self._busy(10.0, pol.exec_cap, 20, spawn_gate=mid))
        assert d.spawn_gate_capacity == 4
        # Only the full bar opens it.
        paid = SpawnGateStats(capacity=4, in_flight=4, queued=10, successes=20)
        d = pol.observe(self._busy(15.0, pol.exec_cap, 50, spawn_gate=paid))
        assert d.spawn_gate_capacity == 8


# --- pause and probe -----------------------------------------------------------


class TestPauseAndProbe:
    """Severe host pressure pauses the SPAWN GATE at its floor. The execution
    cap is never paused: memory is the spawn floor's, and the gateway's loop
    lag is not the subagents' health."""

    def test_severe_pressure_pauses_then_probes_then_resumes_the_gate(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=6))
        d1 = pol.observe(_sample(0.0, free_mem_mb=1000.0, running=6))
        assert d1.action == ACTION_DECREASE  # first severe sample: cut, not yet pause
        assert d1.effective_exec_cap == 6 and d1.spawn_gate_capacity == 2
        d2 = pol.observe(_sample(5.0, free_mem_mb=1000.0, running=6))
        assert d2.action == ACTION_PAUSE
        assert d2.paused and d2.effective_exec_cap == 6
        assert d2.spawn_gate_capacity == 1
        assert SIGNAL_MEMORY in d2.signals
        # Still severe: the gate stays paused; the exec cap is untouched.
        d3 = pol.observe(_sample(10.0, free_mem_mb=900.0, running=6))
        assert d3.action == ACTION_HOLD and d3.effective_exec_cap == 6
        # Cleared: the gate probes.
        d4 = pol.observe(_sample(15.0, free_mem_mb=6000.0, running=0, completions=3))
        assert d4.action == ACTION_PROBE
        assert d4.effective_exec_cap == 6 and d4.probing and d4.paused
        # Probe running, not yet done: hold.
        d5 = pol.observe(_sample(20.0, free_mem_mb=6000.0, running=1, completions=3))
        assert d5.action == ACTION_HOLD and d5.spawn_gate_capacity == 1
        # Probe completed without pressure: the gate resumes at floor + 1.
        d6 = pol.observe(_sample(25.0, free_mem_mb=6000.0, running=0, completions=4))
        assert d6.action == ACTION_RESUME
        assert not d6.paused and d6.effective_exec_cap == 6
        assert d6.spawn_gate_capacity == 2

    def test_probe_that_meets_pressure_re_pauses(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=6))
        pol.observe(_sample(0.0, free_mem_mb=1000.0))
        pol.observe(_sample(5.0, free_mem_mb=1000.0))
        assert pol.paused
        d = pol.observe(_sample(10.0))
        assert d.action == ACTION_PROBE
        d = pol.observe(_sample(15.0, free_mem_mb=2048.0))
        assert d.action == ACTION_PAUSE and d.paused
        assert d.effective_exec_cap == 6 and d.spawn_gate_capacity == 1

    def test_one_severe_sample_is_not_a_pause(self) -> None:
        pol = AdaptivePolicy(_params())
        d = pol.observe(_sample(0.0, free_mem_mb=1000.0))
        assert d.action == ACTION_DECREASE and not d.paused
        d = pol.observe(_sample(5.0))
        assert not d.paused


# --- idle recovery ------------------------------------------------------------


class TestIdleRecovery:
    """A cut the exec track can never earn back is retired once the track is idle.

    The earn rules need demand at the cap and completions. An idle track has
    neither, and neither does load on the runner lane (workflow ``ctx.agent()``
    calls), so without this rule a cap cut during overlapping workflows stayed
    at 1 for the life of the process, however long the host sat clear.
    """

    @staticmethod
    def _cut_to_the_floor(pol: AdaptivePolicy) -> float:
        # Two work-pressure cuts 30 s apart: 4 -> 2 -> 1. The last pressure is at t=35.
        pol.observe(_work(0.0, running=4))
        pol.observe(_work(35.0, running=2))
        assert pol.exec_cap == 1
        return 35.0

    def test_a_cut_cap_climbs_back_to_the_fresh_start_cap_when_idle_and_clear(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4))
        t = self._cut_to_the_floor(pol)
        caps: list[tuple[float, int]] = []
        reasons: set[str] = set()
        for _ in range(120):  # ten minutes of clear, idle samples
            t += 5.0
            d = pol.observe(_sample(t))
            caps.append((t, d.effective_exec_cap))
            if d.action == ACTION_INCREASE:
                reasons.add(d.reason)
        # Nothing moves inside the idle window measured from the last pressure.
        assert all(cap == 1 for at, cap in caps if at < 35.0 + 60.0)
        steps = [at for (at, cap), (_, prev) in zip(caps[1:], caps) if cap > prev]
        # 1 -> 2 -> 3 -> 4, one step per clean window, then it stops: the
        # fresh-start cap bounds the recovery, never the user's ceiling of 9.
        assert [cap for _, cap in caps][-1] == 4
        assert len(steps) == 3
        assert all(b - a >= 30.0 for a, b in zip(steps, steps[1:]))
        assert reasons and all("toward the fresh-start cap 4" in r for r in reasons), reasons

    def test_an_unreported_gate_probe_resumes_when_idle_and_clear(self) -> None:
        """Severe pressure paused the gate and nothing ran to report a probe:
        the gate resumes once the host is idle and clear for the idle window."""
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4))
        pol.observe(_sample(0.0, free_mem_mb=1000.0))
        pol.observe(_sample(5.0, free_mem_mb=1000.0))
        assert pol.paused
        d = pol.observe(_sample(10.0))
        assert d.action == ACTION_PROBE and d.effective_exec_cap == 4
        t = 10.0
        actions = []
        while t < 5.0 + 60.0 - 5.0:
            t += 5.0
            actions.append(pol.observe(_sample(t)).action)
        assert set(actions) == {ACTION_HOLD} and pol.paused
        d = pol.observe(_sample(65.0))
        assert d.action == ACTION_RESUME and not d.paused
        assert d.effective_exec_cap == 4
        assert "no probe result" in d.reason
        # Idle is no evidence about backend inits: the gate stays at its floor.
        assert d.spawn_gate_capacity == 1

    def test_demand_or_any_signal_restarts_the_idle_clock(self) -> None:
        # gate_initial=1: the gate is already at its fresh-start, so its own
        # idle recovery cannot claim the decision this test reads.
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4, gate_initial=1))
        t = self._cut_to_the_floor(pol)
        # 50 s idle, then one sample with a queued run below the cap's reach...
        pol.observe(_sample(t + 50.0))
        pol.observe(_sample(t + 55.0, queued=1))
        # ...so 60 s after the LAST pressure is not enough: the clock restarted.
        d = pol.observe(_sample(t + 65.0))
        assert d.effective_exec_cap == 1 and d.action == ACTION_HOLD
        assert "idle; restoring toward 4" in d.reason
        d = pol.observe(_sample(t + 115.0))
        assert d.effective_exec_cap == 2
        # A single uncorroborated signal cuts nothing but restarts the clock too.
        pol.observe(_sample(t + 120.0, start_latency_p95_ms=40_000.0))
        d = pol.observe(_sample(t + 175.0))
        assert d.effective_exec_cap == 2
        d = pol.observe(_sample(t + 180.0))
        assert d.effective_exec_cap == 3

    def test_a_gate_step_does_not_spend_the_idle_exec_step(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4, increase_successes=1))
        t = self._cut_to_the_floor(pol)
        gate_cap = pol.gate_cap
        # Exec idle, while backend inits keep the gate busy and earning.
        busy = SpawnGateStats(capacity=gate_cap, in_flight=gate_cap, queued=2, successes=0)
        pol.observe(_sample(t + 5.0, spawn_gate=busy))
        d = pol.observe(_sample(t + 60.0, spawn_gate=replace(busy, successes=5)))
        assert d.action == ACTION_INCREASE
        assert d.spawn_gate_capacity == gate_cap + 1
        assert d.effective_exec_cap == 2  # the due idle step landed on the same sample
        # Both moves are explained by the one decision that made them.
        assert "toward the fresh-start cap" in d.reason
        assert f"spawn gate target {gate_cap} -> {gate_cap + 1} on backend inits" in d.reason

    def test_every_gate_step_names_itself_and_only_itself(self) -> None:
        # Gate-only: the reason carries the gate note and no exec note.
        pol = AdaptivePolicy(_params(exec_ceiling=4, exec_initial=4, increase_successes=1))
        pol.observe(_sample(0.0))
        busy = SpawnGateStats(capacity=4, in_flight=4, queued=2, successes=5)
        d = pol.observe(_sample(31.0, spawn_gate=busy))
        assert d.action == ACTION_INCREASE and d.effective_exec_cap == 4
        assert d.reason == "spawn gate target 4 -> 5 on backend inits"
        # Earned exec step and gate step together: both notes.
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4, increase_successes=1))
        pol.observe(_sample(0.0))
        d = pol.observe(_sample(31.0, running=4, queued=2, completions=5, spawn_gate=busy))
        assert d.effective_exec_cap == 5 and d.spawn_gate_capacity == 5
        assert d.reason == "clean window earned +1; spawn gate target 4 -> 5 on backend inits"

    def test_work_below_the_cap_is_not_idle(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4))
        pol.observe(_work(0.0, running=4))
        assert pol.exec_cap == 2
        for i in range(1, 40):
            d = pol.observe(_sample(i * 5.0, running=1))
        # One run under a cap of two neither earns (no demand at the cap) nor
        # idles: the hold says which.
        assert d.effective_exec_cap == 2
        assert "no demand at the cap" in d.reason

    def test_a_cap_at_the_fresh_start_value_does_not_drift_when_idle(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4))
        for i in range(200):
            d = pol.observe(_sample(i * 5.0))
        assert d.effective_exec_cap == 4

    def test_snapshot_names_the_cut_behind_a_low_cap(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4))
        assert pol.snapshot()["last_cut"] is None
        pol.observe(_work(0.0, running=4, loop_lag_ms=400.0))
        cut = pol.snapshot()["last_cut"]
        assert cut["action"] == ACTION_DECREASE and cut["t"] == 0.0
        # The exec cut names the work signals it read, never the loop lag.
        assert cut["signals"] == [SIGNAL_SLOW_KEYS, SIGNAL_TIMEOUTS]
        assert "corroborated pressure" in cut["reason"]
        # A gate pause lowers no exec cap, so it is not the cut on record.
        pol.observe(_sample(10.0, free_mem_mb=1000.0))
        pol.observe(_sample(15.0, free_mem_mb=1000.0))
        assert pol.paused
        cut = pol.snapshot()["last_cut"]
        assert cut["action"] == ACTION_DECREASE and cut["t"] == 0.0
        # An increase does not erase why the cap was lowered.
        pol.observe(_sample(20.0))
        assert pol.snapshot()["last_cut"]["t"] == 0.0

    def test_idle_recovery_never_passes_the_fresh_start_cap(self) -> None:
        # floor == initial: a cut cannot go below 4, and idle evidence buys at
        # most what a restart would start at -- through a gate pause as well.
        pol = AdaptivePolicy(_params(exec_ceiling=9, exec_initial=4, floor=4))
        pol.observe(_work(0.0, running=4))
        pol.observe(_sample(5.0, free_mem_mb=1000.0))
        pol.observe(_sample(10.0, free_mem_mb=1000.0))
        assert pol.paused and pol.exec_cap == 4
        t = 10.0
        for _ in range(60):
            t += 5.0
            d = pol.observe(_sample(t))
        assert not d.paused and d.effective_exec_cap == 4

    def test_the_idle_window_must_be_positive(self) -> None:
        with pytest.raises(ValueError):
            _params(idle_recovery_secs=0.0)


# --- ceiling + fixed -----------------------------------------------------------


class TestCeilingAndFixed:
    def test_ceiling_is_never_exceeded(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=5, exec_initial=4, increase_successes=1))
        for i in range(20):
            d = pol.observe(_sample(float(i * 31), running=5, queued=9, completions=i * 10))
            assert d.effective_exec_cap <= 5
        assert d.effective_exec_cap == 5
        assert d.action == ACTION_HOLD

    def test_lowered_ceiling_clamps_the_live_cap(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=8))
        from dataclasses import replace

        pol.update_params(replace(pol.params, exec_ceiling=3))
        assert pol.exec_cap == 3
        d = pol.observe(_sample(0.0))
        assert d.effective_exec_cap == 3

    def test_fixed_mode_disables_adaptation(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4, mode=MODE_FIXED))
        for t, lag in ((0.0, 5000.0), (5.0, 5000.0), (10.0, 5000.0), (41.0, 10.0)):
            d = pol.observe(_sample(t, loop_lag_ms=lag, running=4, queued=9, completions=1000))
            assert d.action == ACTION_FIXED
            assert d.effective_exec_cap == 4
            assert d.spawn_gate_capacity == 4
            assert not d.paused

    def test_fixed_mode_from_config_string(self) -> None:
        class _Agent:
            adaptive_concurrency_mode = "fixed"

        class _Cfg:
            agent = _Agent()

        p = params_from_config(_Cfg(), exec_ceiling=6)
        assert p.mode == MODE_FIXED
        d = AdaptivePolicy(p).observe(_sample(0.0, loop_lag_ms=9000.0))
        assert d.effective_exec_cap == 6  # pinned at its initial value: the ceiling
        assert d.spawn_gate_capacity == 4

    def test_invalid_params_are_refused(self) -> None:
        with pytest.raises(ValueError):
            PolicyParams(exec_ceiling=0)
        with pytest.raises(ValueError):
            PolicyParams(exec_ceiling=4, mode="random")
        with pytest.raises(ValueError):
            PolicyParams(exec_ceiling=4, decrease_factor=1.0)


# --- decision bookkeeping ------------------------------------------------------


class TestDecisionShape:
    def test_changed_tracks_caps_and_pause(self) -> None:
        pol = AdaptivePolicy(_params())
        first = pol.observe(_sample(0.0))
        assert first.changed  # first decision always reports its caps
        second = pol.observe(_sample(5.0))
        assert not second.changed
        cut = pol.observe(_sample(10.0, free_mem_mb=2048.0))
        assert cut.changed and SIGNAL_MEMORY in cut.signals
        assert cut.effective_exec_cap == 10 and cut.spawn_gate_capacity == 2

    def test_snapshot_carries_the_state_resource_status_renders(self) -> None:
        pol = AdaptivePolicy(_params(exec_ceiling=10, exec_initial=4))
        pol.observe(_sample(0.0))
        snap = pol.snapshot()
        assert snap["effective_exec_cap"] == 4
        assert snap["exec_ceiling"] == 10
        assert snap["spawn_gate_capacity"] == 4
        assert snap["paused"] is False
        assert snap["last"]["action"] == ACTION_HOLD


# ── D1 (overload experiment): gate failures are a WINDOW count ───────────────


class TestGateFailureWindow:
    def test_lifetime_failures_before_the_first_sample_are_not_pressure(self):
        pol = AdaptivePolicy(PolicyParams(exec_ceiling=10, exec_initial=4))
        gate = SpawnGateStats(capacity=4, in_flight=4, queued=1, successes=0, failures=7)
        d = pol.observe(_sample(0.0, spawn_gate=gate))
        assert SIGNAL_GATE_FAILURES not in d.signals

    def test_failures_inside_the_window_fire_and_then_age_out(self):
        th = Thresholds(gate_failures=2, gate_failure_window_secs=60.0)
        pol = AdaptivePolicy(PolicyParams(exec_ceiling=10, exec_initial=4, thresholds=th))
        pol.observe(_sample(0.0, spawn_gate=SpawnGateStats(failures=0)))
        d = pol.observe(_sample(5.0, spawn_gate=SpawnGateStats(failures=2)))
        assert SIGNAL_GATE_FAILURES in d.signals
        # The counter stays at 2 (lifetime) but nothing new failed: after one
        # window the signal is gone.
        t = 5.0
        fired = []
        while t < 130.0:
            t += 5.0
            d = pol.observe(_sample(t, spawn_gate=SpawnGateStats(failures=2)))
            fired.append(SIGNAL_GATE_FAILURES in d.signals)
        assert fired[-1] is False
        assert any(fired[:6])  # still on right after the failures landed

    def test_daemon_restart_resets_the_baseline(self):
        pol = AdaptivePolicy(PolicyParams(exec_ceiling=10, exec_initial=4))
        pol.observe(_sample(0.0, spawn_gate=SpawnGateStats(failures=9)))
        # The daemon restarted: the counter went DOWN, then two fresh failures.
        pol.observe(_sample(5.0, spawn_gate=SpawnGateStats(failures=0)))
        d = pol.observe(_sample(10.0, spawn_gate=SpawnGateStats(failures=2)))
        assert SIGNAL_GATE_FAILURES in d.signals


# ── one pool failing again and again is that server, not the host ────────────


class TestOneFailingPool:
    @pytest.mark.asyncio
    async def test_a_pool_failing_two_starts_a_minute_does_not_cut_the_shared_gate(self):
        """The real daemon gate's snapshot feeds the policy: one pool's failures
        leave the gate at 4 however long they go on; a second pool failing in
        the same window still cuts it."""
        clock = [0.0]
        gate = SpawnGate(4, clock=lambda: clock[0])
        pol = AdaptivePolicy(PolicyParams(exec_ceiling=10, exec_initial=4))

        async def fail(label: str) -> None:
            permit = await gate.acquire(label=label)
            permit.settle(OUTCOME_FAILURE)
            permit.release()

        def gate_cap() -> int:
            stats = SpawnGateStats.from_snapshot(gate.snapshot())
            return pol.observe(_sample(clock[0], spawn_gate=stats)).spawn_gate_capacity

        assert gate_cap() == 4
        for _ in range(10):
            clock[0] += 30.0
            await fail("broken-server")
            assert gate_cap() == 4, f"one pool's failures cut the gate at t={clock[0]}"
        await fail("other-server")
        clock[0] += 5.0
        assert gate_cap() == 2

    @pytest.mark.parametrize(
        "count,pools,signal",
        [
            ("failures", "failing_pools", SIGNAL_GATE_FAILURES),
            ("slow_inits", "slow_init_pools", SIGNAL_GATE_SLOW_INITS),
        ],
    )
    def test_one_pool_fires_neither_gate_signal_and_two_pools_do(self, count, pools, signal):
        pol = AdaptivePolicy(PolicyParams(exec_ceiling=10, exec_initial=4))
        pol.observe(_sample(0.0, spawn_gate=SpawnGateStats()))
        one_pool = SpawnGateStats(**{count: 2, pools: 1})
        assert signal not in pol.observe(_sample(5.0, spawn_gate=one_pool)).signals
        two_pools = SpawnGateStats(**{count: 2, pools: 2})
        assert signal in pol.observe(_sample(10.0, spawn_gate=two_pools)).signals


# ── the SAME drop on the gate's success counter ───────────────────────────────


class TestGateSuccessBaseAfterRestart:
    """``spawn_gate.successes`` is the daemon's LIFETIME counter too, so it
    restarts at zero under a live policy exactly as ``failures`` does. The drop
    must cost the gate cap nothing beyond the ``increase_successes`` the fresh
    daemon owes: the base is rebased onto the counter it can actually see."""

    STEP = 10.0
    PER_SAMPLE = 2

    def _busy(self, t: float, successes: int, cap: int) -> Sample:
        """Clean sample, gate demand at the cap, exec pinned at its ceiling."""
        return _sample(
            t, spawn_gate=SpawnGateStats(capacity=cap, in_flight=cap, queued=2, successes=successes)
        )

    def _policy(self) -> AdaptivePolicy:
        return AdaptivePolicy(
            _params(
                exec_ceiling=4,
                exec_initial=4,
                gate_initial=4,
                gate_ceiling=8,
                increase_successes=20,
            )
        )

    def _earn_one_increase(self, pol: AdaptivePolicy) -> tuple[float, int]:
        """Drive rising lifetime successes until the gate cap earns its +1."""
        t = 0.0
        successes = 0
        while pol.gate_cap == 4 and t < 4_000.0:
            successes += self.PER_SAMPLE
            pol.observe(self._busy(t, successes, pol.gate_cap))
            t += self.STEP
        assert pol.gate_cap == 5, (pol.gate_cap, successes)
        return t, successes

    def test_a_restart_costs_the_cap_only_the_fresh_successes(self) -> None:
        pol = self._policy()
        t, earned_at = self._earn_one_increase(pol)
        assert earned_at == 20  # the base the drop makes stale
        # The daemon respawned: its counter starts over at zero and climbs again.
        successes = 0
        samples = 0
        while pol.gate_cap == 5 and samples < 400:
            pol.observe(self._busy(t, successes, pol.gate_cap))
            successes += self.PER_SAMPLE
            t += self.STEP
            samples += 1
        # 20 fresh inits at 2 per sample, plus the sample the drop landed on.
        # Against a stale base of 20 it would be 21: the fresh counter would
        # have to re-pass the vanished daemon's total first.
        assert samples == 11, samples
        assert pol.gate_cap == 6

    def test_a_failed_stats_read_is_not_a_restart(self) -> None:
        pol = self._policy()
        t, base = self._earn_one_increase(pol)
        # ``GatewayManager.stats()`` timed out, so ``gate_snap = {}`` reaches the
        # policy as the all-zero default -- a shape no live daemon reports.
        pol.observe(_sample(t, spawn_gate=SpawnGateStats()))
        # The SAME daemon answers again with base + 5 lifetime inits. Rebasing
        # onto the silence would read those 5 as 25 and buy an unearned +1.
        d = pol.observe(self._busy(t + 40.0, base + 5, pol.gate_cap))
        assert d.spawn_gate_capacity == 5, "silence must not buy the gate cap a +1"

    def test_the_fresh_counter_still_owes_the_full_increase_successes(self) -> None:
        pol = self._policy()
        t, _earned_at = self._earn_one_increase(pol)
        # The respawned daemon already logged 5 inits by the time we look, so
        # the base is 5 and not 0: rebasing is onto what the counter reads.
        pol.observe(self._busy(t, 5, pol.gate_cap))
        d = pol.observe(self._busy(t + 40.0, 24, pol.gate_cap))
        assert d.spawn_gate_capacity == 5  # 19 fresh inits is not 20
        d = pol.observe(self._busy(t + 80.0, 25, pol.gate_cap))
        assert d.spawn_gate_capacity == 6


class TestGateSnapshotFields:
    def test_slow_inits_are_read_from_the_daemon_snapshot(self) -> None:
        stats = SpawnGateStats.from_snapshot({"capacity": 4, "slow_inits": 3, "outcomes": {}})
        assert stats.slow_inits == 3

    def test_an_older_or_garbled_snapshot_reads_as_no_slow_inits(self) -> None:
        for snap in ({"capacity": 4}, {"slow_inits": "x"}):
            assert SpawnGateStats.from_snapshot(snap).slow_inits == 0

    def test_the_gates_clear_test_ignores_loop_lag_but_not_memory(self) -> None:
        th = Thresholds()
        assert classify(_sample(0.0, loop_lag_ms=150.0), th).gate_clear_for_increase
        assert not classify(_sample(0.0, loop_lag_ms=150.0), th).clear_for_increase
        assert not classify(_sample(0.0, free_mem_mb=3000.0), th).gate_clear_for_increase
