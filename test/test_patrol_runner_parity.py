"""The patrol runner keeps the old clock's answers, step by step.

One scripted day of a conductor's default patrol (a boot replay, a person's message, a
turn's end, a worker's push, Run now, a delivered turn, a pause, a resume and a removal)
runs twice on a real :class:`AutoNudgeService`: once on the old clock
(``svc._timers``), once with every arm, deadline arm and cancel forwarded to a
:class:`~kiro_crew.events.ledger_patrol.PatrolRunner`, as a claim forwards them. After
each step the armed delay, the push, manual and boot-replay marks and the deadline must
be the same, and exactly one of the two tables holds the patrol. The tick's own rules
run through both engines in ``test_patrol_tick_characterization.py``.

No tick runs here: the countdown is replaced by a wait that records its delay and never
ends, so the script alone moves the clock.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import autonudge, conductor_patrol
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import firing, memory_hold, model, mutations, runner_steps, timers
from kiro_crew.events import ledger_patrol
from kiro_crew.events.ledger_patrol import PatrolRunner
from kiro_crew.monitoring.models import MONITOR_STATE_VERSION, MonitorState
from kiro_crew.testing.clock import ManualClock

BOARD = "chat-conductor"
LOOP = "loop-patrol"


#: The modules the script's arms and ticks read the clock through.
_CLOCKED = (autonudge, timers, firing, mutations, model)


def _clock(monkeypatch) -> ManualClock:
    """One clock at the fixed start; nothing in the script moves it, so every deadline
    reads the same on both runs."""
    manual = ManualClock()
    for module in _CLOCKED:
        manual.install(monkeypatch, module)
    return manual


def _patrol(now: float) -> NudgeLoop:
    loop = NudgeLoop(
        id=LOOP,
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
        ),
        gate=True,
        default_patrol=True,
    )
    loop.created_ts = now - 3600
    loop.cycle_count = 2
    loop.last_fire_ts = now - 600
    loop.next_due_ts = now + 3600
    return loop


class Countdown:
    """The countdown of both engines: records each armed delay by task, never ends."""

    def __init__(self) -> None:
        self.delays: dict[asyncio.Task, float | None] = {}

    async def __call__(self, svc, loop, delay) -> bool:
        self.delays[asyncio.current_task()] = delay
        await asyncio.Event().wait()
        return False


async def _script(home: Path, monkeypatch, engine: str, clock: ManualClock) -> list[dict]:
    seed = AutoNudgeService(base_dir=home)
    await seed.start()
    seed._loops[LOOP] = _patrol(clock.time())
    await seed._persist_locked()
    seed.stop()

    countdown = Countdown()
    monkeypatch.setattr(firing, "_wait_for_tick", countdown)

    async def _admits():
        return True, ""

    monkeypatch.setattr(memory_hold, "read_admission", _admits)
    svc = AutoNudgeService(base_dir=home, on_fire=lambda loop: asyncio.sleep(0, True))
    runner = PatrolRunner(svc, runner_steps) if engine == "runner" else None
    if runner is not None:
        # The boot branch of a claimed patrol: the old clock arms nothing at start and
        # the runner takes the boot replay; from then on every arm is forwarded.
        monkeypatch.setattr(svc, "_arm_timer", lambda loop, delay=None: None)
    await svc.start()
    loop = svc._loops[LOOP]
    if runner is not None:
        svc._pushed_ticks.discard(LOOP)
        runner.boot(loop)
        monkeypatch.setattr(svc, "_arm_timer", lambda loop, delay=None: runner.arm(loop, delay))
        monkeypatch.setattr(svc, "_arm_from_deadline", runner.arm_from_deadline)
        monkeypatch.setattr(svc, "_cancel_timer", runner.cancel)

    steps: list[dict] = []

    async def snap(step: str) -> None:
        for _ in range(3):
            await asyncio.sleep(0)
        old = svc._timers.get(LOOP)
        new = runner.task_of(LOOP) if runner is not None else None
        live = [t for t in (old, new) if t is not None and not t.done()]
        assert len(live) <= 1, f"{step}: both engines hold the patrol"
        if runner is not None:
            assert old is None or old.done(), f"{step}: the old clock holds a claimed patrol"
        task = live[0] if live else None
        row = svc._loops.get(LOOP)
        steps.append(
            {
                "step": step,
                "armed": countdown.delays.get(task, "unstarted") if task is not None else None,
                "pushed": LOOP in svc._pushed_ticks,
                "manual": LOOP in svc._manual_ticks,
                "boot_replay": LOOP in svc._boot_replays,
                "paced": svc._boot_pacer.queued(LOOP),
                "due_in": row.next_due_ts - clock.time() if row and row.next_due_ts else 0,
                "active": bool(row and row.active),
            }
        )

    await snap("boot")
    svc.notify_user_input(BOARD, human=False)
    await snap("a message cancels the replay, which stays owed")
    svc.notify_turn_complete(BOARD)
    await snap("the turn's end replays it now")
    # The replay's tick starts: its push mark moves to the running tick.
    assert not await firing._tick_prologue(svc, loop)
    svc._pushed_running.discard(LOOP)
    await snap("the replay ticked")
    svc.notify_turn_complete(BOARD)
    await snap("a turn ends")
    got, _, status = await svc.fire_now(LOOP, defer_if_firing=True, delay=5.0)
    assert status == 200
    await snap("a worker's push")
    svc.notify_turn_complete(BOARD)
    await snap("a turn ends while the push waits")
    got, _, status = await svc.fire_now(LOOP)
    assert status == 200
    await snap("Run now")
    loop.next_due_ts = 0.0
    svc.notify_turn_complete(BOARD)
    await snap("a delivered turn ends")
    await svc.update(LOOP, active=False)
    await snap("paused")
    await svc.update(LOOP, active=True)
    await snap("resumed")
    await svc.remove(LOOP)
    await snap("removed")
    svc.stop()
    if runner is not None:
        # This step forwards nothing to the service's stop, so the runner's timers go
        # here.
        for task in runner._tasks.values():
            task.cancel()
    return steps


@pytest.mark.asyncio
async def test_the_runner_arms_a_patrol_as_the_old_clock_does(tmp_path, monkeypatch) -> None:
    with monkeypatch.context() as mp:
        old = await _script(tmp_path / "old", mp, "old", _clock(mp))
    with monkeypatch.context() as mp:
        runner = await _script(tmp_path / "runner", mp, "runner", _clock(mp))
    assert runner == old
    # The script reached every kind of arm.
    assert [row["armed"] for row in old] == [
        0.0,
        None,
        0.0,
        0.0,
        300.0,
        5.0,
        5.0,
        0.0,
        300.0,
        None,
        300.0,
        None,
    ]


async def _failing_tick(tmp_path, monkeypatch, fire) -> tuple:
    """A patrol on the runner whose next tick reaches the fire, where *fire* runs in place
    of the fire cycle; every arm and cancel of the service goes to the runner."""
    clock = _clock(monkeypatch)
    countdown = Countdown()
    monkeypatch.setattr(firing, "_wait_for_tick", countdown)

    async def _admits():
        return True, ""

    monkeypatch.setattr(memory_hold, "read_admission", _admits)
    svc = AutoNudgeService(base_dir=tmp_path, on_fire=lambda loop: asyncio.sleep(0, True))
    await svc.start()
    loop = _patrol(clock.time())
    svc._loops[LOOP] = loop
    await svc._persist_locked()
    runner = PatrolRunner(svc, runner_steps)
    arms: list[float | None] = []
    real_arm = runner.arm

    def _arm(target, delay=None):
        arms.append(delay)
        real_arm(target, delay)

    monkeypatch.setattr(runner, "arm", _arm)
    monkeypatch.setattr(svc, "_arm_timer", _arm)
    monkeypatch.setattr(svc, "_arm_from_deadline", runner.arm_from_deadline)
    monkeypatch.setattr(svc, "_cancel_timer", runner.cancel)

    async def _not_quiet(target):
        return False

    monkeypatch.setattr(svc, "_monitor_tick_is_quiet", _not_quiet)
    monkeypatch.setattr(svc, "_run_fire_cycle", lambda target: fire(svc, target))
    return svc, loop, runner, arms, countdown


async def _done(svc, runner) -> None:
    for task in runner._tasks.values():
        task.cancel()
    await asyncio.sleep(0)
    svc.stop()


@pytest.mark.asyncio
async def test_a_tick_that_raises_before_any_delivery_backs_off(tmp_path, monkeypatch) -> None:
    async def _fire(svc, loop):
        raise RuntimeError("the fire cycle failed")

    svc, loop, runner, arms, _ = await _failing_tick(tmp_path, monkeypatch, _fire)
    await runner._tick(loop)
    # The next tick is the one the backoff armed: that timer is the running tick.
    runner.cancel(LOOP, drop_claims=False)
    await runner._tick(loop)
    assert arms == [15, 30]
    assert svc._rearm_fail_count[LOOP] == 2
    await _done(svc, runner)


@pytest.mark.asyncio
async def test_a_push_in_the_fire_window_of_a_tick_that_raises_still_ticks_at_once(
    tmp_path, monkeypatch
) -> None:
    async def _fire(svc, loop):
        # A worker's report lands while the cycle runs; then the cycle fails.
        got, _, status = await svc.fire_now(LOOP, defer_if_firing=True, delay=5.0)
        assert status == 409 and LOOP in svc._pulled_forward
        raise RuntimeError("the fire cycle failed")

    svc, loop, runner, arms, countdown = await _failing_tick(tmp_path, monkeypatch, _fire)
    await runner._tick(loop)
    await asyncio.sleep(0)
    # The fire window's deferred push armed the patrol at once, as a pushed tick, and the
    # failure did not replace it with a backoff.
    assert arms == [0.0]
    assert LOOP in svc._pushed_ticks
    task = runner.task_of(LOOP)
    assert task is not None and not task.done() and countdown.delays[task] == 0.0
    assert LOOP not in svc._rearm_fail_count
    await _done(svc, runner)


@pytest.mark.asyncio
async def test_a_write_that_fails_after_delivery_adds_no_tick_before_the_turn_end(
    tmp_path, monkeypatch
) -> None:
    async def _fire(svc, loop):
        # The turn went out and was charged; the write after it fails.
        firing._rules._charge_delivered_turn(loop, loop.last_fire_ts)
        raise OSError("the settlement write failed")

    svc, loop, runner, arms, _ = await _failing_tick(tmp_path, monkeypatch, _fire)
    cycles = loop.cycle_count
    await runner._tick(loop)
    assert loop.cycle_count == cycles + 1
    # No backoff tick into the running turn, no failure counted: the turn's end re-arms.
    assert arms == []
    assert LOOP not in svc._rearm_fail_count
    await _done(svc, runner)


def test_nothing_starts_a_runner_yet() -> None:
    """Only this step's tests import the runner: no gateway path builds one."""
    src = Path(ledger_patrol.__file__).resolve().parents[1]
    imports = re.compile(r"^\s*(from|import)\s.*ledger_patrol\b", re.MULTILINE)
    users = [
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if imports.search(path.read_text(encoding="utf-8"))
    ]
    assert users == []
