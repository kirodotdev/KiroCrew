"""A run of an app's job waits for that app to start, and loses nothing by it.

An app starts after a gateway start when somebody needs it, and its own job is one who
does. The run holds its claim while it waits and has begun nothing, so no occurrence is
lost, failed or timed out for the wait. A stop leaves it due, or on record as cut when no
later start would find it due. The app's start matches its jobs to its current manifest,
and a person can turn the app or its job off, so what runs is the job as it is stored then.

The service, the store and the timer tick are real. Time is one ``ManualClock``, installed on
every cron module that stamps or compares when a job is due, and the app is up when the test
says so.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from app_boot_helpers import Start

from kiro_crew import cron as cron_module
from kiro_crew import cron_inflight
from kiro_crew.apps import boot_start, hooks_integration
from kiro_crew.apps.manager import app_lifecycle_lock
from kiro_crew.cron import CronService
from kiro_crew.cron_service import claims
from kiro_crew.cron_service import fields as job_fields
from kiro_crew.cron_service import schedule
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

_APP = "notes"
_DAY = 86_400
#: 09:00 UTC, the minute of the cron expression below.
_NINE = 4_102_477_200.0
#: The modules that decide when a job is due read one clock: ``job_fields`` stamps its
#: creation, ``claims`` the start of a run, which is an ``every`` job's ``last_run_ts``, and
#: ``cron_module`` and ``schedule`` compare both with now. With ``claims`` on the host's
#: clock such a job is due again as soon as it has run, for as long as the timer runs.
_CLOCKED = (cron_module, claims, job_fields, schedule)


class _Scheduler:
    """A cron service over *base*, whose app comes up when ``app_up`` is set."""

    def __init__(self, base: Path, clock: ManualClock) -> None:
        self.base, self.clock = base, clock
        self.ran: list[str] = []
        self.asked: list[str] = []
        self.app_up = asyncio.Event()
        self.gateway_stops = False
        self.svc: CronService = None  # type: ignore[assignment]

    async def open(self) -> "_Scheduler":
        async def on_job(job: Any) -> str:
            self.ran.append(job.message)
            return "done"

        async def start_app(name: str) -> bool:
            self.asked.append(name)
            await self.app_up.wait()
            return not self.gateway_stops

        self.svc = await CronService.create(base_dir=self.base, on_job=on_job)
        self.svc.set_app_starter(start_app)
        return self

    async def add(self, message: str = "sync", app: str = _APP, **fields: Any) -> str:
        owner = f"app:{app}" if app else ""
        fields.setdefault("every_secs", _DAY)
        job = await self.svc.add_job_async(
            name="sync", message=message, created_by=owner, timezone="UTC", **fields
        )
        return job.id

    async def tick(self) -> None:
        await self.svc._on_timer()

    async def end_of_run(self, job_id: str) -> None:
        self.app_up.set()
        await async_wait_until(lambda: not self.svc.is_running(job_id))

    async def rows(self, job_id: str) -> list[dict[str, Any]]:
        rows, _total = await self.svc._history.get_job_history(job_id)
        return rows


def _markers(scheduler: _Scheduler) -> int:
    return len(list(cron_inflight.running_dir(scheduler.base).glob("*.json")))


@pytest_asyncio.fixture
async def scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Scheduler:
    clock = ManualClock(start=_NINE - 60)
    for module in _CLOCKED:
        clock.install(monkeypatch, module)
    monkeypatch.setattr(CronService, "_compute_jitter", staticmethod(lambda _job: 0.0))
    return await _Scheduler(tmp_path, clock).open()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"every_secs": _DAY},
        {"every_secs": None, "cron_expr": "0 9 * * *"},
        {"every_secs": None, "at_ts": _NINE, "delete_after_run": True},
        {"every_secs": _DAY, "timeout_secs": 3},
    ],
    ids=["every", "cron-expression", "one-shot", "a limit of 3 s"],
)
async def test_the_occurrence_is_kept_through_the_wait(
    scheduler: _Scheduler, fields: dict[str, Any]
) -> None:
    job_id = await scheduler.add(**fields)
    scheduler.clock.advance(_DAY + 60 if fields["every_secs"] else 60)
    await scheduler.tick()
    await until_parked(scheduler.app_up)
    claim = scheduler.svc._claims[job_id]
    assert (claim.started_monotonic, claim.deadline_awake) == (None, None)
    scheduler.clock.advance(1200)  # past the cron minute and past every limit
    await scheduler.tick()
    assert scheduler.asked == [_APP], "the next tick claimed the job again"

    await scheduler.end_of_run(job_id)
    assert scheduler.ran == ["sync"]
    await async_wait_until(lambda: claim.history_written)
    (row,) = await scheduler.rows(job_id)
    assert row["status"] == "success"
    stored = await scheduler.svc.get_job_async(job_id)
    if fields.get("delete_after_run"):
        assert stored is None
    else:
        assert stored is not None
        assert (stored.last_status, stored.consecutive_failures) == ("ok", 0)


@pytest.mark.asyncio
async def test_a_job_no_app_owns_waits_for_no_app(scheduler: _Scheduler) -> None:
    job_id = await scheduler.add(app="")
    scheduler.clock.advance(_DAY + 60)
    await scheduler.tick()
    await async_wait_until(lambda: scheduler.ran == ["sync"])
    await async_wait_until(lambda: not scheduler.svc.is_running(job_id))
    assert scheduler.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["the scheduler stops", "the app start stops first"])
@pytest.mark.parametrize("fields", [{}, {"every_secs": None, "at_ts": _NINE}])
async def test_a_stop_in_the_wait_leaves_the_occurrence_due(
    scheduler: _Scheduler, fields: dict[str, Any], ending: str
) -> None:
    """Nothing of the run is on record: no row, no notice, no marker, and the next start
    runs the job."""
    alerts: list[Any] = []
    scheduler.svc.set_interrupt_alert(lambda *a: alerts.append(a))
    job_id = await scheduler.add(**fields)
    scheduler.clock.advance(_DAY + 60)
    await scheduler.tick()
    await until_parked(scheduler.app_up)
    if ending == "the app start stops first":
        scheduler.gateway_stops = True
        await scheduler.end_of_run(job_id)
    await await_until(asyncio.create_task(scheduler.svc.stop()))
    assert (scheduler.ran, alerts, await scheduler.rows(job_id)) == ([], [], [])

    after = await _Scheduler(scheduler.base, scheduler.clock).open()
    after.app_up.set()
    await after.svc.start()
    try:
        await async_wait_until(lambda: after.ran and not after.svc.is_running(job_id))
        await after.tick()  # the occurrence is on record as run: no tick finds it due again
        assert (after.ran, after.svc.is_running(job_id)) == (["sync"], False)
    finally:
        await after.svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["the scheduler stops", "the app start stops first", "killed"])
@pytest.mark.parametrize("trigger", ["scheduled", "manual"])
async def test_a_run_no_later_start_finds_due_is_filed_when_the_wait_is_cut(
    scheduler: _Scheduler, monkeypatch: pytest.MonkeyPatch, trigger: str, ending: str
) -> None:
    """A cron minute is due in the process that ticked in it, and a press on Run in the one
    that was pressed. A start after that minute files the run as one cut in its jitter wait,
    says so, and runs nothing."""
    if trigger == "manual":
        job_id = await scheduler.add()
        assert scheduler.svc.trigger_run(job_id)
    else:
        job_id = await scheduler.add(every_secs=None, cron_expr="0 9 * * *")
        scheduler.clock.advance(60)
        await scheduler.tick()
    await until_parked(scheduler.app_up)
    await async_wait_until(lambda: _markers(scheduler) == 1)
    if ending == "the app start stops first":
        scheduler.gateway_stops = True
        await scheduler.end_of_run(job_id)
    if ending != "killed":
        await await_until(asyncio.create_task(scheduler.svc.stop()))
    assert (scheduler.ran, await scheduler.rows(job_id)) == ([], [])

    monkeypatch.setattr(cron_inflight, "_IMAGE", "the next process")
    scheduler.clock.advance(60)
    after = await _Scheduler(scheduler.base, scheduler.clock).open()
    after.app_up.set()
    alerts: list[str] = []

    async def _alert(job: Any, _note: str) -> None:
        alerts.append(job.id)

    after.svc.set_interrupt_alert(_alert)
    await after.svc.start()
    try:
        await async_wait_until(lambda: alerts == [job_id])
        await after.tick()
        assert (after.ran, after.svc.is_running(job_id)) == ([], False)
        (row,) = await after.rows(job_id)
        assert (row["status"], row["trigger"]) == ("cancelled", trigger)
        assert _markers(after) == 0
    finally:
        await after.svc.stop()
        if ending == "killed":
            await scheduler.svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["message", "removed", "paused", "schedule"])
async def test_what_runs_is_the_job_as_the_app_s_start_left_it(
    scheduler: _Scheduler, change: str
) -> None:
    """The app was updated while the gateway was down. Its start drops or changes the stored
    job, and no run of the old entry may happen."""
    job_id = await scheduler.add()
    scheduler.clock.advance(_DAY + 60)
    await scheduler.tick()
    await until_parked(scheduler.app_up)
    # The CLI writes the store in a process of its own.
    other = (await _Scheduler(scheduler.base, scheduler.clock).open()).svc
    if change == "message":
        await other.update_job_async(job_id, message="sync the new way")
    elif change == "schedule":
        await other.update_job_async(job_id, cron_expr="0 21 * * *")
    elif change == "paused":
        await other.enable_job_async(job_id, enabled=False)
    else:
        await other.remove_job_async(job_id, actor="test", source="test")
    await scheduler.end_of_run(job_id)
    assert scheduler.ran == (["sync the new way"] if change == "message" else [])
    if change != "message":
        assert await scheduler.rows(job_id) == []


@pytest.mark.asyncio
async def test_a_person_can_cancel_the_wait(scheduler: _Scheduler) -> None:
    job_id = await scheduler.add(every_secs=None, cron_expr="0 9 * * *")
    scheduler.clock.advance(60)
    await scheduler.tick()
    await until_parked(scheduler.app_up)
    # A worker thread writes the marker: a count taken before it lands proves nothing.
    await async_wait_until(lambda: _markers(scheduler) == 1, off_loop=True)
    assert await scheduler.svc.cancel(job_id) is True
    scheduler.app_up.set()
    # The cancel frees the claim; the run's own task clears its marker on a worker thread.
    await async_wait_until(lambda: not scheduler.svc.is_running(job_id))
    await async_wait_until(lambda: _markers(scheduler) == 0, off_loop=True)
    assert scheduler.ran == []
    assert [row["status"] for row in await scheduler.rows(job_id)] == ["cancelled"]


@pytest.mark.asyncio
async def test_the_reaper_leaves_a_run_that_waits_alone(
    scheduler: _Scheduler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app can install its dependencies for longer than the job may run. The run beside it
    is as old and waits for nothing: each sweep reaps it."""
    job_id = await scheduler.add()
    scheduler.clock.advance(_DAY + 60)
    await scheduler.tick()
    await until_parked(scheduler.app_up)
    scheduler.svc._claim_run("hangs", "scheduled")
    scheduler.clock.advance(2 * _DAY)
    reaped: list[str] = []

    async def _reap(reaped_id: str, *_a: Any, **_kw: Any) -> None:
        reaped.append(reaped_id)

    monkeypatch.setattr(scheduler.svc, "_force_reap", _reap)
    monkeypatch.setattr(cron_module, "_REAPER_INTERVAL", 0)
    reaper = asyncio.create_task(scheduler.svc._reaper_loop())
    await async_wait_until(lambda: len(reaped) > 1)
    reaper.cancel()
    assert set(reaped) == {"hangs"}
    await scheduler.end_of_run(job_id)
    assert scheduler.ran == ["sync"]


@pytest.mark.asyncio
@pytest.mark.parametrize("spawning", [False, True])
async def test_turning_the_app_off_is_not_what_runs_its_job(
    scheduler: _Scheduler, monkeypatch: pytest.MonkeyPatch, spawning: bool
) -> None:
    """The teardown ends the app's start as it begins, and takes the jobs out a moment later."""
    scheduler.svc.set_app_starter(boot_start.bring_up_for_job)
    dispatcher = MagicMock(_cron_service=scheduler.svc)
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    start = Start().begin(_APP)
    job_id = await scheduler.add()
    scheduler.clock.advance(_DAY + 60)
    await scheduler.tick()
    await until_parked(boot_start._current._over[_APP])  # type: ignore[union-attr]
    if spawning:
        boot_start.ask(_APP)
        await until_parked(start.spawn_may_end)
    async with boot_start.given_up(_APP):
        start.let_go()
        async with app_lifecycle_lock(_APP):
            off = {"name": _APP, "enabled": True, "manifest": {}}
            await hooks_integration.on_app_disable(_APP, off, startup_stopped=True)
    await async_wait_until(lambda: not scheduler.svc.is_running(job_id))
    assert (scheduler.ran, start.loads) == ([], [])
    assert await scheduler.svc.get_job_async(job_id) is None


@pytest.mark.asyncio
async def test_the_gateway_s_own_start_brings_the_app_up_for_the_job(
    scheduler: _Scheduler,
) -> None:
    """The job starts its app in the background's next turn, and no other app."""
    scheduler.svc.set_app_starter(boot_start.bring_up_for_job)
    start = Start().begin("another-app", _APP)
    job_id = await scheduler.add()
    scheduler.clock.advance(_DAY + 60)
    await scheduler.tick()
    await until_parked(boot_start._current._over[_APP])  # type: ignore[union-attr]
    start.let_go()
    rest = asyncio.create_task(boot_start.start_the_rest(lambda: False))
    await async_wait_until(lambda: scheduler.ran == ["sync"])
    await await_until(rest)
    assert start.loads[0] == _APP
    await async_wait_until(lambda: not scheduler.svc.is_running(job_id))
