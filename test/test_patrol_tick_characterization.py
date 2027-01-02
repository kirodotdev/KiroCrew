"""Characterization of one tick of the conductor's default patrol on the old engine.

These cases pin what ``firing._run_timer_callback`` does today for a default work-ledger
patrol, branch by branch and in order: the memory hold, the remote report pull, the
person-wait hold, the cycle cap and the runtime budget with their open-ledger extension,
the approval hold, the start-failure backoff and stand-down, the failed-cycle stand-down,
and the gate (the in-flight marker, a wake, a quiet tick). They drive a real
:class:`AutoNudgeService` on a temporary data home, and patch only the readers below the
rules (``memory_hold.read_admission``, ``probes.work_ledger``, ``irq.poll``), never the rule
functions themselves, so they read the same before and after the rules move to shared
modules.

Each case runs twice: through the old engine's tick, and through the patrol runner's
(:class:`kiro_crew.events.ledger_patrol.PatrolRunner`) with the service's arms and cancels
forwarded to the runner's own table, as a claim forwards them. Both must answer the same.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import conductor_patrol, irq, platform_compat
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import (
    firing,
    gate,
    gated_observe,
    memory_hold,
    model,
    patrol_floor,
    runner_steps,
    tick_bounds,
    timers,
)
from kiro_crew.autonudge_service.model import (
    CONSECUTIVE_FAILURE_REASON,
    SESSION_START_FAILURE_REASON,
)
from kiro_crew.events.ledger_patrol import PatrolRunner
from kiro_crew.monitoring.models import MONITOR_STATE_VERSION, MonitorState
from kiro_crew.probes import work_ledger as ledger_probe
from kiro_crew.testing.clock import ManualClock

BOARD = "chat-conductor"
BRIEFS = "[work-ledger wake] item=it_1 status=done"


@pytest.fixture(params=["old", "runner"])
def engine(request) -> str:
    """Which engine runs the tick."""
    return request.param


@pytest.fixture(autouse=True)
def _engine_of(engine, _floor_monkeypatch):
    """Every ``_run`` of this case uses *engine*."""
    _floor_monkeypatch.setattr(Run, "engine", engine)


#: The modules a patrol tick reads the clock through.
_CLOCKED = (tick_bounds, firing, timers, model, gate, gated_observe, patrol_floor)


@pytest.fixture(autouse=True)
def clock(_floor_monkeypatch) -> ManualClock:
    """One clock, at a fixed start, for the rules and for this file: each tick reads
    it, and only a case moves it."""
    manual = ManualClock()
    for module in _CLOCKED:
        manual.install(_floor_monkeypatch, module)
    # The awake clock the runtime budget counts on.
    _floor_monkeypatch.setattr(platform_compat, "awake_now", manual.monotonic)
    _floor_monkeypatch.setattr(Run, "clock", manual, raising=False)
    return manual


@pytest.fixture(autouse=True)
def _readers(tmp_path, _floor_monkeypatch, clock):
    """The readers below the rules, at their calm answers: memory admits, the ledger
    has open items that moved a minute ago, nobody waits on a person, the kernel wakes."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    async def _admits():
        return True, ""

    _floor_monkeypatch.setattr(memory_hold, "read_admission", _admits)
    _floor_monkeypatch.setattr(ledger_probe, "has_open_items", lambda key: True)
    _floor_monkeypatch.setattr(
        ledger_probe, "last_activity_ts", lambda key, not_after=None: clock.time() - 60
    )
    _floor_monkeypatch.setattr(
        ledger_probe, "person_wait_fingerprint", lambda key, worker_closed=None: None
    )
    _floor_monkeypatch.setattr(ledger_probe, "person_wait_asked", lambda key: False)


class Kernel:
    """``irq.poll``: answers a verdict and records the in-flight marker it saw on disk."""

    def __init__(self, home: Path, outcome: irq.Outcome = irq.Outcome.WAKE) -> None:
        self.home = home
        self.outcome = outcome
        self.calls = 0
        self.marker_on_disk: list[bool] = []

    def __call__(self, identity, message, probe):
        self.calls += 1
        self.marker_on_disk.append(_disk(self.home).get("monitor", {}).get("poll_in_flight"))
        probe.revision = "rev-2"
        body = BRIEFS if self.outcome is irq.Outcome.WAKE else "nothing new"
        return irq.Verdict(self.outcome, body, ())


def _patrol(**fields) -> NudgeLoop:
    now = Run.clock.time()
    loop = NudgeLoop(
        id="loop-patrol",
        slot_key=BOARD,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
        max_cycles=0,
        max_runtime_secs=7 * 24 * 3600,
        monitor=MonitorState(
            kind=conductor_patrol.PATROL_WATCH,
            target=BOARD,
            objective="review_ready",
            created_ts=now - 3600,
            version=MONITOR_STATE_VERSION,
            ledger_revision="rev-1",
            ledger_delivered_revision="rev-1",
        ),
        gate=True,
        default_patrol=True,
    )
    loop.created_ts = now - 3600
    loop.cycle_count = 2
    loop.last_fire_ts = now - 600
    loop.next_due_ts = now + 3600
    for name, value in fields.items():
        setattr(loop, name, value)
    return loop


def _disk(home: Path) -> dict:
    path = home / "autonudge.json"
    if not path.exists():
        return {}
    rows = json.loads(path.read_text())
    rows = rows["loops"] if isinstance(rows, dict) else rows
    return next((row for row in rows if row["id"] == "loop-patrol"), {})


class Run:
    """A started service with one patrol, its fires, its arms and its events."""

    engine = "old"
    clock: ManualClock

    def __init__(self, svc, loop, on_fire, arms, events, briefs_at_fire, runner):
        self.svc, self.loop, self.on_fire = svc, loop, on_fire
        self.arms, self.events, self.briefs_at_fire = arms, events, briefs_at_fire
        self.runner = runner

    async def tick(self) -> None:
        self.svc._cancel_timer(self.loop.id, drop_claims=False)
        if self.runner is None:
            await self.svc._run_timer_callback(self.loop)
        else:
            await self.runner._tick(self.loop)
            # One engine holds the clock: nothing the runner's tick armed is an old timer.
            assert self.loop.id not in self.svc._timers


async def _run(home: Path, monkeypatch, kernel: Kernel | None = None, **fields) -> Run:
    briefs_at_fire: list[str] = []

    async def _fire(loop):
        briefs_at_fire.append(svc.pending_wake_briefs(loop.id))
        return True

    on_fire = AsyncMock(side_effect=_fire)
    svc = AutoNudgeService(base_dir=home, on_fire=on_fire)
    await svc.start()
    loop = _patrol(**fields)
    svc._loops[loop.id] = loop
    await svc._persist_locked()
    arms: list[float | None] = []
    runner = PatrolRunner(svc, runner_steps) if Run.engine == "runner" else None
    real_arm = svc._arm_timer if runner is None else runner.arm

    def _arm(target, delay=None):
        arms.append(delay)
        real_arm(target, delay)

    monkeypatch.setattr(svc, "_arm_timer", _arm)
    if runner is not None:
        # What a claim forwards: every arm, deadline arm and cancel reaches the runner.
        monkeypatch.setattr(runner, "arm", _arm)
        monkeypatch.setattr(svc, "_arm_from_deadline", runner.arm_from_deadline)
        monkeypatch.setattr(svc, "_cancel_timer", runner.cancel)
        real_stop = svc.stop

        def _stop(**kw):
            for task in runner._tasks.values():
                task.cancel()
            real_stop(**kw)

        monkeypatch.setattr(svc, "stop", _stop)
    events: list[str] = []
    svc.subscribe(lambda event, row: events.append(event) if row is not None else None)
    monkeypatch.setattr(irq, "poll", kernel or Kernel(home))
    return Run(svc, loop, on_fire, arms, events, briefs_at_fire, runner)


@pytest.mark.asyncio
async def test_critical_memory_holds_the_tick_and_rechecks_in_thirty_seconds(
    tmp_path, monkeypatch
) -> None:
    async def _critical():
        return False, "host memory is critical"

    monkeypatch.setattr(memory_hold, "read_admission", _critical)
    run = await _run(tmp_path, monkeypatch)
    await run.tick()
    assert run.on_fire.await_count == 0
    assert run.svc._memory_held == {"loop-patrol": "host memory is critical"}
    assert run.arms == [memory_hold.CRITICAL_HOLD_RECHECK_SECS]
    run.svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", ["manual", "pushed"])
async def test_a_manual_or_pushed_tick_is_not_held_by_memory(tmp_path, monkeypatch, mark) -> None:
    async def _critical():
        return False, "host memory is critical"

    monkeypatch.setattr(memory_hold, "read_admission", _critical)
    run = await _run(tmp_path, monkeypatch)
    getattr(run.svc, "_manual_ticks" if mark == "manual" else "_pushed_ticks").add("loop-patrol")
    await run.tick()
    assert run.on_fire.await_count == 1
    assert run.svc._memory_held == {}
    run.svc.stop()


@pytest.mark.asyncio
async def test_memory_is_asked_before_the_approval_hold(tmp_path, monkeypatch) -> None:
    async def _critical():
        return False, "critical"

    monkeypatch.setattr(memory_hold, "read_admission", _critical)
    run = await _run(tmp_path, monkeypatch, approval_stalled=True)
    await run.tick()
    assert run.arms == [memory_hold.CRITICAL_HOLD_RECHECK_SECS]
    run.svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, False])
async def test_the_remote_pull_marks_a_remote_patrol(tmp_path, monkeypatch, answer) -> None:
    run = await _run(tmp_path, monkeypatch)
    seen: list[str] = []

    async def _pull(key):
        seen.append(key)
        assert "loop-patrol" in run.svc._firing, "a push during the pull is deferred"
        return answer

    run.svc._remote_report_puller = _pull
    await run.tick()
    assert seen == [BOARD]
    assert ("loop-patrol" in run.svc._remote_patrols) is answer
    assert run.on_fire.await_count == 1
    run.svc.stop()


@pytest.mark.asyncio
async def test_the_person_wait_hold_holds_then_releases_when_the_ledger_moves(
    tmp_path, monkeypatch, clock
) -> None:
    fp = {"value": "fp-1"}
    monkeypatch.setattr(
        ledger_probe, "person_wait_fingerprint", lambda key, worker_closed=None: fp["value"]
    )
    monkeypatch.setattr(ledger_probe, "person_wait_asked", lambda key: True)
    run = await _run(tmp_path, monkeypatch, ledger_seen_fp="fp-1")
    # The hold begins at T and ends 120 s later.
    before = clock.time()
    await run.tick()
    assert run.on_fire.await_count == 0
    assert run.loop.waiting_on_person is True
    assert _disk(tmp_path)["waiting_on_person"] is True
    assert run.loop.next_due_ts == before + run.loop.idle_secs
    assert "updated" in run.events
    created = run.loop.created_ts
    fp["value"] = "fp-2"
    clock.advance(120)
    await run.tick()
    assert run.loop.waiting_on_person is False
    assert _disk(tmp_path)["waiting_on_person"] is False
    assert run.loop.created_ts == created + 120, "the held span is handed back"
    assert run.on_fire.await_count == 1
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_held_patrol_with_a_spent_budget_is_neither_stopped_nor_extended(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        ledger_probe, "person_wait_fingerprint", lambda key, worker_closed=None: "fp-1"
    )
    monkeypatch.setattr(ledger_probe, "person_wait_asked", lambda key: True)
    run = await _run(tmp_path, monkeypatch, ledger_seen_fp="fp-1", max_runtime_secs=60)
    await run.tick()
    assert run.loop.active is True and run.loop.max_runtime_secs == 60
    assert run.on_fire.await_count == 0
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_spent_cycle_cap_with_open_items_is_extended(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch, max_cycles=3, cycle_count=3)
    await run.tick()
    assert run.loop.active is True
    assert run.loop.max_cycles == 13
    assert run.on_fire.await_count == 0
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_spent_cycle_cap_with_no_open_item_stops(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ledger_probe, "has_open_items", lambda key: False)
    run = await _run(tmp_path, monkeypatch, max_cycles=3, cycle_count=3)
    await run.tick()
    assert run.loop.active is False and run.loop.stopped_reason == "cycle_cap"
    assert "expired" in run.events
    run.svc.stop()


@pytest.mark.asyncio
async def test_the_approval_hold_fires_nothing_and_arms_nothing(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch, approval_stalled=True)
    await run.tick()
    assert run.on_fire.await_count == 0
    assert run.arms == []
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_spent_budget_below_the_ceiling_is_raised(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch, max_runtime_secs=1800)
    await run.tick()
    assert run.loop.active is True
    assert run.loop.max_runtime_secs == 3600 + 3600
    assert run.on_fire.await_count == 0
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_spent_budget_at_the_ceiling_moves_its_clock_forward(tmp_path, monkeypatch) -> None:
    from kiro_crew.monitoring import limits

    ceiling = lambda: 1800  # noqa: E731
    monkeypatch.setattr(
        limits, "runtime_ceiling_secs", ceiling
    )  # flake-ok: a config ceiling, not a wait
    run = await _run(tmp_path, monkeypatch, max_runtime_secs=1800)
    created = run.loop.created_ts
    await run.tick()
    assert run.loop.active is True
    assert run.loop.max_runtime_secs == 1800
    assert run.loop.created_ts > created
    assert _disk(tmp_path)["created_ts"] == run.loop.created_ts
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_spent_budget_on_a_ledger_quiet_past_the_ceiling_stops(
    tmp_path, monkeypatch, clock
) -> None:
    from kiro_crew.monitoring import limits

    ceiling = lambda: 1800  # noqa: E731
    monkeypatch.setattr(
        limits, "runtime_ceiling_secs", ceiling
    )  # flake-ok: a config ceiling, not a wait
    monkeypatch.setattr(
        ledger_probe, "last_activity_ts", lambda key, not_after=None: clock.time() - 7200
    )
    run = await _run(tmp_path, monkeypatch, max_runtime_secs=1800)
    await run.tick()
    assert run.loop.active is False and run.loop.stopped_reason == "runtime_budget"
    assert "expired" in run.events
    assert run.on_fire.await_count == 0
    run.svc.stop()


@pytest.mark.asyncio
async def test_five_start_failures_stand_the_patrol_down(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch, consecutive_start_failures=5)
    await run.tick()
    assert run.loop.active is False
    assert run.loop.stopped_reason == SESSION_START_FAILURE_REASON
    assert "expired" in run.events
    run.svc.stop()


@pytest.mark.asyncio
async def test_three_start_failures_defer_once_then_fire(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch, consecutive_start_failures=3)
    await run.tick()
    assert run.on_fire.await_count == 0
    assert run.arms == [15]
    await run.tick()
    assert run.on_fire.await_count == 1, "one deferral per streak value"
    run.svc.stop()


@pytest.mark.asyncio
async def test_five_failed_cycles_stand_the_patrol_down(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch, consecutive_failed_cycles=5)
    await run.tick()
    assert run.loop.active is False
    assert run.loop.stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert "expired" in run.events
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_wake_sets_the_marker_on_disk_first_and_fires_with_the_briefs(
    tmp_path, monkeypatch
) -> None:
    kernel = Kernel(tmp_path)
    run = await _run(tmp_path, monkeypatch, kernel=kernel)
    await run.tick()
    assert kernel.marker_on_disk == [True]
    assert run.briefs_at_fire == [BRIEFS]
    assert run.loop.cycle_count == 3
    assert run.loop.monitor is not None and run.loop.monitor.poll_in_flight is False
    assert run.loop.monitor.wakes == 1
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_marker_left_by_a_cut_poll_fires_once_without_polling(
    tmp_path, monkeypatch
) -> None:
    kernel = Kernel(tmp_path)
    run = await _run(tmp_path, monkeypatch, kernel=kernel)
    assert run.loop.monitor is not None
    run.loop.monitor.poll_in_flight = True
    await run.tick()
    assert kernel.calls == 0
    assert run.on_fire.await_count == 1
    assert run.loop.monitor.gate_fallbacks == 1
    assert run.loop.monitor.poll_in_flight is False
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_quiet_tick_counts_and_re_arms_one_interval_out(
    tmp_path, monkeypatch, clock
) -> None:
    run = await _run(tmp_path, monkeypatch, kernel=Kernel(tmp_path, irq.Outcome.QUIET))
    before = clock.time()
    await run.tick()
    assert run.on_fire.await_count == 0
    assert run.loop.monitor is not None and run.loop.monitor.quiet_streak == 1
    assert run.loop.monitor.poll_in_flight is False
    assert run.loop.next_due_ts == before + run.loop.idle_secs
    run.svc.stop()


@pytest.mark.asyncio
async def test_a_refused_fire_keeps_the_wake_owed(tmp_path, monkeypatch) -> None:
    run = await _run(tmp_path, monkeypatch)
    run.on_fire.side_effect = None
    run.on_fire.return_value = False
    await run.tick()
    assert run.svc.pending_wake_briefs("loop-patrol") == BRIEFS
    assert run.loop.cycle_count == 2
    assert run.loop.monitor is not None and run.loop.monitor.followup_ticks == 1
    run.svc.stop()
