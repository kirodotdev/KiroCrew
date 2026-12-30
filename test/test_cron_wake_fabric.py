"""A message cron run is judged on its own run time, not on its time in the fabric's queues
(``kiro_crew.cron_wake_fabric``).

On main nothing holds a cron run's session, so its wake deadline measures the run. With the
fabric on the run first claims an agent-budget slot: other work that fills the budget must
not hold it, and any wait that is left must not be charged to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from kiro_crew import agent_budget, claims_fabric, cron_wake_fabric, platform_compat, start_pause
from kiro_crew.agent_budget import (
    OWN_ENGINE_WEIGHT,
    PERSON_OVERDRAFT,
    PRIORITY_BACKGROUND,
    RESERVE_MB,
    SESSION_COST_MB,
    AgentBudget,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.claims import RUN_CLAIM, _RunClaim
from kiro_crew.cron_service.held_fires import background_jobs_until
from kiro_crew.cron_wake_fabric import CRON_SEATS
from kiro_crew.fabric_engine_capacity import LOW_HOLD_SECS, EngineCapacity
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

fabric_on = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")

#: What the stand-in host's budget holds: m-r15's gateway in a 6 GB scope had 32 slots.
SLOTS = 32
#: Longer than any run's deadline (``timeout_secs`` is capped at a day).
_A_WEEK = 7 * 24 * 3600.0


class _World:
    """A budget of :data:`SLOTS`, and one clock for it, the awake clock and the loop."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, low: bool = False) -> None:
        self.ahead = 0.0
        self.low = low
        loop = asyncio.get_running_loop()
        loop_time, awake = loop.time, platform_compat.awake_now()
        monkeypatch.setattr(loop, "time", lambda: loop_time() + self.ahead)
        monkeypatch.setattr(platform_compat, "awake_now", lambda: awake + self.ahead)
        self.budget = AgentBudget(
            read_free=lambda: max(0, SLOTS - int(self.budget.in_use)),
            read_machine=lambda: SLOTS,
            clock=self.now,
            memory_lifted=lambda: True,
            cap_enabled=lambda: True,
            capacity=EngineCapacity(
                read_available_mb=lambda: 1.0 if self.low else 1e6, read_critical_mb=lambda: 2.0
            ),
        )
        monkeypatch.setattr(agent_budget, "time", SimpleNamespace(monotonic=self.now))
        monkeypatch.setattr(agent_budget, "AGENT_BUDGET", self.budget)
        monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", self.budget)
        self.held: list[asyncio.Task[None]] = []

    def now(self) -> float:
        return 1000.0 + self.ahead

    async def fill(self, workers: int) -> None:
        """*workers* background claims: :data:`SLOTS` hold a slot, the rest stand in line."""
        self.held = [
            asyncio.ensure_future(self.budget.acquire(f"dashboard:chat-1-{i}"))
            for i in range(workers)
        ]
        await self.in_line(workers - SLOTS)
        assert self.budget.in_use == SLOTS

    async def in_line(self, count: int) -> None:
        await async_wait_until(
            lambda: (self.budget.in_use, self.budget.state()["waiting"]) == (SLOTS, count),
            describe=self.budget.state,
        )

    async def pass_time(self, secs: float) -> None:
        """Move every clock *secs* on, then let each timer that came due run."""
        self.ahead += secs
        for _ in range(5):
            await asyncio.sleep(0)

    async def close(self) -> None:
        for task in self.held:
            task.cancel()
        await asyncio.gather(*self.held, return_exceptions=True)
        self.budget._reset_for_tests()


@pytest_asyncio.fixture
async def world(monkeypatch):
    made = _World(monkeypatch)
    yield made
    await made.close()


def _job(name: str, allowed: int = 300) -> CronJob:
    """A message job that may run *allowed* seconds of the world's own clock."""
    # The deadline under test, spent on the injected clock.
    return CronJob(id=name, name=name, message="hi", timeout_secs=allowed)  # flake-ok: subject


class _Crons:
    """The real service, each job's callback claiming its session as ``get_or_create`` does."""

    def __init__(self, tmp_path, *, hold: asyncio.Event | None = None, cost: object = None) -> None:
        self.started: list[str] = []
        self.hold = hold
        self.svc = CronService(base_dir=tmp_path, on_job=self._turn)
        self.jobs: list[CronJob] = []
        self.claims: list[_RunClaim] = []
        self.runs: list[asyncio.Task[None]] = []

    async def _turn(self, job: CronJob) -> None:
        key = f"cron:{job.id}"
        async with claims_fabric._budget_claim(key, StartPriority.BACKGROUND):
            pass
        try:
            self.started.append(job.id)
            if self.hold is not None:
                await self.hold.wait()
        finally:
            agent_budget.AGENT_BUDGET.release(key)

    def fire(self, count: int, allowed: int = 300, trigger: str = "scheduled") -> None:
        for _ in range(count):
            n = len(self.jobs)
            job = _job(f"c{n}", allowed)
            claim = _RunClaim(
                trigger=trigger,
                claimed_at=time.time(),
                started_monotonic=platform_compat.awake_now(),
                job=job,
            )
            self.jobs.append(job)
            self.claims.append(claim)
            self.runs.append(asyncio.ensure_future(self.svc._execute_with_timeout(job, claim)))

    async def done(self) -> None:
        await finished(asyncio.gather(*self.runs), "the cron runs")


@fabric_on
@pytest.mark.asyncio
async def test_crons_run_while_400_workers_fill_the_budget(tmp_path, world) -> None:
    """R15: main starts all six at once; so does the fabric, with no worker ended for it."""
    await world.fill(400)
    crons = _Crons(tmp_path)
    crons.fire(6)
    await crons.done()

    assert sorted(crons.started) == [f"c{n}" for n in range(6)]
    assert [job.last_status for job in crons.jobs] == ["ok"] * 6
    assert [job.consecutive_failures for job in crons.jobs] == [0] * 6
    assert world.budget.state()["waiting"] == 400 - SLOTS


@fabric_on
@pytest.mark.asyncio
async def test_a_cron_past_the_seats_waits_off_the_clock_then_has_its_whole_deadline(
    tmp_path, world, caplog
) -> None:
    await world.fill(400)
    hold = asyncio.Event()
    crons = _Crons(tmp_path, hold=hold)
    crons.fire(CRON_SEATS, 86400)
    await async_wait_until(
        lambda: len(crons.started) == CRON_SEATS, describe=lambda: "the seated runs"
    )
    crons.fire(1)
    late, claim = crons.jobs[-1], crons.claims[-1]
    await async_wait_until(
        lambda: world.budget.state()["waiting"] == 400 - SLOTS + 1,
        describe=world.budget.state,
    )

    for _ in range(4):
        await world.pass_time(300)  # its deadline four times over, all of it in line
    assert not crons.runs[-1].done(), late.last_error
    assert cron_wake_fabric.queued_secs(claim) == pytest.approx(1200, abs=60)

    with caplog.at_level("INFO", "kiro_crew.cron"):
        world.budget.release("cron:c0")
        await async_wait_until(
            lambda: late.id in crons.started, describe=lambda: "the ninth's start"
        )
    assert "run of 'c8' waited" in caplog.text
    previous = RUN_CLAIM.get()
    RUN_CLAIM.set((late.id, claim))  # what the run reads before it waits for its jobs
    try:
        until, margin = background_jobs_until(late)
    finally:
        RUN_CLAIM.set(previous)
    assert until - platform_compat.awake_now() == pytest.approx(300 - margin, abs=60)

    await world.pass_time(200)
    assert not crons.runs[-1].done()  # 200 s of its own 300
    await world.pass_time(200)
    await finished(crons.runs[-1], "the overrun's end")
    assert late.last_error == "Timed out after 300s"  # its own time still counts
    hold.set()
    await crons.done()


@fabric_on
@pytest.mark.asyncio
async def test_seats_are_counted_in_weight_and_given_back(world) -> None:
    claims = {f"cron:w{n}": _RunClaim(trigger="", claimed_at=0.0) for n in range(4)}
    await world.fill(SLOTS)
    with patch.dict(cron_wake_fabric._RUN_OF, claims):
        for key in ("cron:w0", "cron:w1"):
            assert _seat(world.budget, key)  # 3 slots each
        assert not _seat(world.budget, "cron:w2")  # 6 + 3 > 8
        assert not _seat(world.budget, "cron:other")
        world.budget.release("cron:w0")
        assert _seat(world.budget, "cron:w2")


def _seat(budget: AgentBudget, key: str) -> bool:
    return cron_wake_fabric.take_seat(budget, key, PRIORITY_BACKGROUND, agent_budget.ANYONE, True)


def test_the_seats_and_a_persons_overdraft_fit_the_reserve() -> None:
    assert (CRON_SEATS + PERSON_OVERDRAFT) * SESSION_COST_MB <= RESERVE_MB
    assert OWN_ENGINE_WEIGHT <= CRON_SEATS


@fabric_on
@pytest.mark.asyncio
async def test_below_the_danger_line_a_cron_waits_its_hold_off_the_clock(
    tmp_path, monkeypatch
) -> None:
    """No cron starts a session on a host already short of memory, and none fails for it."""
    world = _World(monkeypatch)
    await world.fill(SLOTS)
    world.low = True
    await world.pass_time(agent_budget.LIMIT_TTL_SECS + 1)
    world.budget.limit()
    crons = _Crons(tmp_path)
    crons.fire(1)
    await world.in_line(1)
    await world.pass_time(LOW_HOLD_SECS / 2)
    world.budget._wake()
    assert crons.started == []
    await world.pass_time(LOW_HOLD_SECS / 2 + 1)
    world.budget._wake()
    await crons.done()
    assert crons.jobs[0].last_status == "ok"
    await world.close()


@fabric_on
@pytest.mark.asyncio
async def test_below_the_danger_line_a_run_someone_asked_for_starts_at_once(
    tmp_path, monkeypatch
) -> None:
    """Somebody pressed Run now and waits for it: main starts it, and so does the fabric."""
    world = _World(monkeypatch)
    await world.fill(SLOTS)
    world.low = True
    await world.pass_time(agent_budget.LIMIT_TTL_SECS + 1)
    world.budget.limit()
    assert world.budget.floor_lost
    crons = _Crons(tmp_path)
    crons.fire(1, trigger="manual")
    await crons.done()
    assert crons.started == ["c0"]
    await world.close()


@fabric_on
@pytest.mark.asyncio
async def test_a_throttle_holds_a_cron_off_the_clock(tmp_path, world) -> None:
    await world.fill(SLOTS)
    world.budget.note_throttle()
    crons = _Crons(tmp_path)
    crons.fire(1, 1)
    await world.in_line(1)
    await world.pass_time(5)
    assert crons.started == []
    await world.pass_time(agent_budget.THROTTLE_HOLD_SECS)
    world.budget._wake()
    await crons.done()
    assert crons.jobs[0].last_status == "ok"


@fabric_on
@pytest.mark.asyncio
async def test_the_start_pause_is_not_run_time(tmp_path, world, monkeypatch) -> None:
    paused = asyncio.Event()
    waits: list[StartPriority] = []

    async def _paging(priority: StartPriority) -> None:
        waits.append(priority)
        await paused.wait()

    monkeypatch.setattr(start_pause, "wait_clear", _paging)
    crons = _Crons(tmp_path)
    crons.fire(1)
    await async_wait_until(lambda: len(waits) == 1, describe=lambda: "the pause")
    await world.pass_time(_A_WEEK)
    assert not crons.runs[0].done()
    paused.set()
    await crons.done()
    assert crons.jobs[0].last_status == "ok"


@fabric_on
@pytest.mark.asyncio
async def test_a_wait_for_an_engine_place_is_not_run_time(tmp_path, world) -> None:
    """The lease table's one wait (``_park``) runs in the start's context."""
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

    table = FabricRuntimeOwnership()
    svc = CronService(base_dir=tmp_path, on_job=lambda _job: table._park(_A_WEEK * 2, None, []))
    job = _job("p")
    run = asyncio.ensure_future(
        svc._execute_with_timeout(job, _RunClaim(trigger="", claimed_at=0.0, job=job))
    )
    await async_wait_until(lambda: bool(table._place_waiters), describe=lambda: "the parked start")
    await world.pass_time(_A_WEEK)
    assert not run.done()
    table._wake_place_waiters()
    await finished(run, "the run")
    assert job.last_status == "ok"


class _Engine:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


@fabric_on
@pytest.mark.asyncio
async def test_a_cron_founds_an_engine_when_its_keys_engines_are_full(
    tmp_path, world, monkeypatch
) -> None:
    """The workers fill both the budget and every engine of the key the cron would join."""
    from kiro_crew import runtime_ownership_leases_fabric as rof

    monkeypatch.setattr(rof, "engine_ceiling", lambda: 9)
    monkeypatch.setattr(rof, "burst_processes", lambda: 1000)
    table, made = rof.FabricRuntimeOwnership(), []

    async def _spawn() -> _Engine:
        made.append(_Engine(len(made)))
        return made[-1]

    async def _place(session: str) -> None:
        table.mark_started((await table.acquire("k", session, _spawn, cap=2)).lease)

    await _place("w0")
    await _place("w1")
    await world.fill(SLOTS)
    assert len(made) == 1

    svc = CronService(base_dir=tmp_path, on_job=lambda job: _place(f"cron:{job.id}"))
    job = _job("e")
    run = svc._execute_with_timeout(job, _RunClaim(trigger="", claimed_at=0.0, job=job))
    await finished(run, "the cron's start")
    assert job.last_status == "ok"
    assert len(made) == 2  # its own floor founding
    await finished(_place("w2"), "a worker joins the engine the cron founded")
    assert len(made) == 2


@fabric_on
@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["manual", "scheduled"])
async def test_below_the_danger_line_only_a_run_someone_asked_for_founds_an_engine(
    tmp_path, monkeypatch, trigger
) -> None:
    from kiro_crew import runtime_ownership_leases_fabric as rof

    world = _World(monkeypatch)
    await world.fill(SLOTS)
    world.low = True
    await world.pass_time(agent_budget.LIMIT_TTL_SECS + 1)
    world.budget.limit()
    table, made = rof.FabricRuntimeOwnership(), []

    async def _spawn() -> _Engine:
        made.append(_Engine(len(made)))
        return made[-1]

    svc = CronService(
        base_dir=tmp_path, on_job=lambda job: table.acquire("k", f"cron:{job.id}", _spawn, cap=2)
    )
    job = _job("e")
    run = asyncio.ensure_future(
        svc._execute_with_timeout(job, _RunClaim(trigger=trigger, claimed_at=0.0, job=job))
    )
    await async_wait_until(
        lambda: bool(made or table._place_waiters), describe=lambda: "the start's place"
    )
    assert bool(made) is (trigger == "manual")
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    await world.close()


@fabric_on
@pytest.mark.asyncio
async def test_another_tasks_wait_for_the_runs_session_counts_by_its_key() -> None:
    """An engine's hook answer waits in a task of its own (``await_return``)."""
    claim = _RunClaim(trigger="", claimed_at=0.0)
    claim.deadline_awake = 100.0
    clock = [0.0]

    async def _hook() -> None:
        with cron_wake_fabric.waiting("cron:k"):
            clock[0] += 50

    async def _run() -> None:
        previous = RUN_CLAIM.get()
        RUN_CLAIM.set(("k", claim))
        try:
            with cron_wake_fabric.waiting("cron:k", claims=True):
                clock[0] += 7
        finally:
            RUN_CLAIM.set(previous)
        await asyncio.create_task(_hook())

    with patch.object(platform_compat, "awake_now", lambda: clock[0]):
        cron_wake_fabric.arm(claim)
        await finished(cron_wake_fabric.wait_awake(_run(), 3600), "the run")
        assert cron_wake_fabric.queued_secs(claim) == 57
        assert claim.deadline_awake == 157
        # The run is over: the key names nobody, and a late start of its context is not it.
        await _run()
    assert cron_wake_fabric.queued_secs(claim) == 57
    assert cron_wake_fabric._RUN_OF == {}


@fabric_on
@pytest.mark.asyncio
@pytest.mark.parametrize(("queued", "reaped"), [(3600.0, False), (0.0, True)])
async def test_the_reaper_measures_from_the_same_queue_time(queued, reaped) -> None:
    from kiro_crew.cron import _JOB_TIMEOUT_SECS

    svc = CronService(base_dir=None, on_job=AsyncMock())
    job = _job("r")
    svc._jobs = [job]
    running = asyncio.ensure_future(asyncio.Event().wait())
    claim = svc._claims["r"] = _RunClaim(
        trigger="scheduled",
        claimed_at=time.time(),
        started_monotonic=platform_compat.awake_now() - _JOB_TIMEOUT_SECS - 600,
        task=running,
    )
    cron_wake_fabric._QUEUES[claim] = cron_wake_fabric._Queue(waited=queued)
    once = AsyncMock(side_effect=[None, asyncio.CancelledError])
    sweep = patch("asyncio.sleep", once)  # flake-ok: one reaper sweep, then its loop ends
    with patch.object(svc, "_force_reap", new_callable=AsyncMock) as reap, sweep:
        with pytest.raises(asyncio.CancelledError):
            await svc._reaper_loop()
    assert reap.await_count == int(reaped)
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running


@pytest.mark.asyncio
async def test_with_the_fabric_off_mains_deadline_runs(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    svc = CronService(base_dir=tmp_path, on_job=AsyncMock(return_value=None))
    job = _job("m")
    with (
        patch.object(cron_wake_fabric, "arm") as armed,
        patch.object(cron_wake_fabric, "wait_awake") as fabric,
    ):
        await svc._execute_with_timeout(job, _RunClaim(trigger="", claimed_at=0.0, job=job))
    assert job.last_status == "ok"
    armed.assert_not_called()
    fabric.assert_not_called()


@fabric_on
@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", ["another start's launch", "the end of its dead engine"])
async def test_a_wait_for_an_engine_to_open_or_end_is_not_run_time(
    tmp_path, world, monkeypatch, held_by
) -> None:
    """Both waits come before the run has a session, and main has neither."""
    from kiro_crew import runtime_ownership_leases_fabric as rof

    monkeypatch.setattr(rof, "BACKGROUND_LAUNCH_WAIT_SECS", 2 * _A_WEEK)  # flake-ok: injected clock
    monkeypatch.setattr(rof, "REAP_BOUND_SECS", 2 * _A_WEEK)  # flake-ok: injected clock
    table, go, begun = rof.FabricRuntimeOwnership(), asyncio.Event(), asyncio.Event()

    async def _spawn() -> _Engine:
        begun.set()
        await go.wait()
        return _Engine(1)

    class _Stalled(_Engine):
        """Declared dead by a stalled write while its process runs on."""

        dead, _process = False, SimpleNamespace(returncode=None)

        def is_alive(self) -> bool:
            return not self.dead

        async def kill(self, **_how: object) -> None:
            begun.set()
            await go.wait()
            self._process.returncode = -9

    if held_by == "another start's launch":
        others = asyncio.ensure_future(table.acquire("k", "w0", _spawn, cap=4))
        await begun.wait()

        def waits() -> bool:
            return len(table._foundings[0].sessions) == 2

    else:
        stalled = _Stalled(2)

        async def _old() -> _Engine:
            return stalled

        others = asyncio.ensure_future(table.acquire("k", "cron:o", _old, cap=4))
        await others
        stalled.dead = True
        waits = begun.is_set

    async def _place(job: CronJob) -> None:
        await table.acquire("k", f"cron:{job.id}", _spawn, cap=4)

    svc = CronService(base_dir=tmp_path, on_job=_place)
    job = _job("o")
    claim = _RunClaim(trigger="", claimed_at=0.0, job=job)
    run = asyncio.ensure_future(svc._execute_with_timeout(job, claim))
    await async_wait_until(waits, describe=lambda: held_by)
    await world.pass_time(_A_WEEK)
    assert not run.done()
    go.set()
    await finished(run, "the run")
    assert job.last_status == "ok"
    await others


@fabric_on
@pytest.mark.asyncio
async def test_a_wait_for_an_earlier_runs_abandoned_load_is_not_run_time(tmp_path, world) -> None:
    """A run that timed out left its load to the engine; the job's next run waits it out."""
    from kiro_crew.acp import abandoned_load_fabric

    go, asked = asyncio.Event(), asyncio.Event()

    class _Shared:
        acp_backend = ACP_BACKEND_KAS

        async def evict_session(self, _sid: str) -> bool:
            asked.set()
            await go.wait()
            return True

    async def _answered() -> None:
        await answer.wait()

    engine, answer = _Shared(), asyncio.Event()
    first = asyncio.ensure_future(
        abandoned_load_fabric.load_or_close(engine, "sid", "cron:l", _answered())
    )
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    answer.set()
    await finished(asked.wait(), "the close of what the load left")

    svc = CronService(
        base_dir=tmp_path, on_job=lambda _job: abandoned_load_fabric.wait_closed(engine, "sid")
    )
    job = _job("l")
    claim = _RunClaim(trigger="", claimed_at=0.0, job=job)
    run = asyncio.ensure_future(svc._execute_with_timeout(job, claim))
    await async_wait_until(lambda: claim.deadline_awake is not None, describe=lambda: "the run")
    await world.pass_time(_A_WEEK)
    assert not run.done()
    go.set()
    await finished(run, "the run")
    assert job.last_status == "ok"
