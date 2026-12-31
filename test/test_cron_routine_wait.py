"""A routine that works in apps waits for the person's screen before its run begins.

The scheduler, its store, its claims and its history are real, on the virtual clock of the
waiting-run tests; what the routine waits for (``dashboard.desktop_routine.wait_to_start``) is a
stand-in.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew import cron as cron_module
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service import fields as fields_module
from kiro_crew.cron_service.claims import RUN_CLAIM
from kiro_crew.cron_service.schedule import LATE_ROUTINE_SECS, is_due, routine_time
from kiro_crew.cron_service.service import run_execution
from kiro_crew.cron_service.store_location import store_path
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, default_timeout

NINE = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc).timestamp()
HOUR = 3600.0
_ADMITTED = SimpleNamespace(admitted=True, reason="")


class _Gate:
    """What keeps the routine, until :attr:`free` is set."""

    def __init__(self) -> None:
        self.keeps, self.free, self.asked = True, asyncio.Event(), []

    async def __call__(self, _job: Any, claim: Any) -> None:
        self.asked.append((claim.due_at, claim.was_on))
        if self.keeps:
            await self.free.wait()


async def _world(
    tmp_path: Path, monkeypatch: Any, start: float = NINE, **schedule: Any
) -> SimpleNamespace:
    ran: list[CronJob] = []

    async def on_job(job: CronJob) -> str:
        ran.append(job)
        return "written"

    clock = ManualClock(start=start)
    clock.install(monkeypatch, cron_module)
    clock.install(monkeypatch, fields_module)  # the job's created_ts
    svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
    kwargs = schedule or {"cron_expr": "0 9 * * *"}
    fixed = {"timezone": "UTC", "strict_schedule": True, "works_in_apps": True}
    job = await asyncio.to_thread(svc.add_job, "notes", "Write it.", **fixed, **kwargs)
    gate = _Gate()
    svc.set_routine_gate(gate)
    return SimpleNamespace(svc=svc, job=job, gate=gate, ran=ran, clock=clock)


async def _due(world: SimpleNamespace) -> "asyncio.Task[Any]":
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        await world.svc._on_timer()
    task = world.svc._claims[world.job.id].task
    assert task is not None
    return task


async def _waits(world: SimpleNamespace) -> "asyncio.Task[Any]":
    task = await _due(world)
    await async_wait_until(lambda: bool(world.gate.asked), describe=lambda: "the wait")
    return task


async def _over(task: "asyncio.Task[Any]") -> None:
    done, _ = await asyncio.wait({task}, timeout=default_timeout())
    assert done


@pytest.mark.asyncio
async def test_it_shows_as_waiting_and_runs_once_when_the_wait_is_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    task = await _waits(world)
    # The Schedule page: it waits, and starts by one o'clock at the latest.
    assert world.svc.run_waiting_until(world.job.id) == NINE + LATE_ROUTINE_SECS
    assert cron_inflight.read_markers(world.svc._dir) == [], "a restart cuts no run that goes on"
    world.clock.advance(2 * HOUR)
    # Its next minutes start no second run, and the reaper sees no run that hangs.
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        await world.svc._on_timer()
    claim = world.svc._claims[world.job.id]
    assert claim.task is task and claim.jitter >= LATE_ROUTINE_SECS and world.ran == []
    world.gate.free.set()
    await _over(task)
    assert len(world.ran) == 1 and world.gate.asked == [(NINE, True)]
    rows, _ = await world.svc._history.get_job_history(world.job.id)
    assert [row["status"] for row in rows] == ["success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["runs", "stopped", "paused"])
async def test_a_run_that_found_the_screen_taken_waits_again_and_has_begun_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    world.job.last_status, world.job.last_error = "error", "the run before"
    world.gate.keeps = False
    tries: list[float] = []

    async def work(job: CronJob) -> str | None:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        tries.append(cron_module.time.time())
        if len(tries) == 1:
            of_run[1].waits_again = world.gate.keeps = True
            return None
        return "written"

    world.svc._on_job = work
    task = await _due(world)
    await async_wait_until(lambda: len(world.gate.asked) == 2, describe=lambda: "the wait again")
    claim = world.svc._claims[world.job.id]
    assert world.svc.run_waiting_until(world.job.id) == NINE + LATE_ROUTINE_SECS
    # A restart, a hard exit too, finds a run that has done nothing.
    assert cron_inflight.read_markers(world.svc._dir) == [] and not claim.outcome_reset
    assert claim.jitter >= LATE_ROUTINE_SECS and world.job.last_error == "the run before"
    world.clock.advance(HOUR)
    if ends == "stopped":
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        [stored] = CronService(tmp_path).list_jobs()
        assert stored.enabled and is_due(stored, NINE + HOUR)
        return
    if ends == "paused":
        assert await world.svc.enable_job_async(world.job.id, enabled=False)
    world.gate.free.set()
    await _over(task)
    assert len(tries) == (2 if ends == "runs" else 1)
    stored_jobs = CronService(tmp_path).list_jobs(include_disabled=True)
    assert len(stored_jobs) == (0 if ends == "runs" else 1)


@pytest.mark.asyncio
async def test_another_job_is_not_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = await _world(tmp_path, monkeypatch)
    world.job.works_in_apps = False
    await _over(await _due(world))
    assert world.gate.asked == []


@pytest.mark.asyncio
async def test_a_pause_while_it_waits_is_no_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    task = await _waits(world)
    assert await world.svc.enable_job_async(world.job.id, enabled=False)
    world.gate.free.set()
    await _over(task)
    assert world.ran == []


@pytest.mark.asyncio
async def test_a_pause_right_after_a_run_by_hand_was_taken_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    world.gate.keeps = False
    run = world.svc.run_job(world.job.id)
    claim = world.svc._claims[world.job.id]
    assert await world.svc.enable_job_async(world.job.id, enabled=False)
    await run
    assert world.ran == [] and (claim.was_on, claim.pauses) == (True, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["a stop", "a hard exit"])
async def test_a_restart_in_the_wait_of_an_hourly_one_is_no_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    world = await _world(tmp_path, monkeypatch, start=NINE - HOUR, every_secs=int(HOUR))
    world.clock.advance(HOUR + 60)
    task = await _waits(world)
    if how == "a stop":
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    else:
        [marker] = cron_inflight._all_markers(world.svc._dir)
        assert marker.routine and marker.phase == cron_inflight.JITTER_PHASE
        assert await asyncio.to_thread(world.svc._file_cut_run, marker)
    [stored] = CronService(tmp_path).list_jobs()
    assert stored.last_run_ts is None and is_due(stored, NINE + 120)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_hard_exit_in_the_work_of_an_hourly_one_by_hand_counts_from_its_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = time.time()  # a claim is stamped on the real clock
    world = await _world(tmp_path, monkeypatch, start=began, every_secs=int(HOUR))
    marks: list[cron_inflight.RunningMarker] = []

    async def work(_job: CronJob) -> str:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        await of_run[1].begins()
        marks.extend(cron_inflight.read_markers(world.svc._dir))
        return "written"

    world.svc._on_job = work
    run = asyncio.ensure_future(world.svc.run_job(world.job.id))
    await async_wait_until(lambda: bool(world.gate.asked), describe=lambda: "the wait")
    world.clock.advance(2 * HOUR)
    world.gate.free.set()
    assert await run
    assert marks[0].started_at >= began + 2 * HOUR


def _removed_elsewhere(base: Path, job_id: str) -> None:
    assert CronService(base).remove_job(job_id, actor="user", source="cli")


@pytest.mark.asyncio
async def test_a_removed_one_that_was_paused_as_it_was_started_by_hand_leaves_no_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    assert await world.svc.enable_job_async(world.job.id, enabled=False)
    run = asyncio.ensure_future(world.svc.run_job(world.job.id))
    await async_wait_until(lambda: bool(world.gate.asked), describe=lambda: "the wait")
    await asyncio.to_thread(_removed_elsewhere, tmp_path, world.job.id)
    await world.svc.list_jobs_async(True)
    world.gate.free.set()
    await run
    rows, _ = await world.svc._history.get_job_history(world.job.id)
    assert world.ran == [] and rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["removed", "paused"])
async def test_a_command_line_edit_that_the_run_finds_right_before_its_start_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    from kiro_crew.dashboard import desktop_routine

    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    world.gate.keeps = False
    state = SimpleNamespace(crons=world.svc)

    def elsewhere() -> None:
        if what == "removed":
            _removed_elsewhere(tmp_path, world.job.id)
        else:
            assert CronService(tmp_path).enable_job(world.job.id, enabled=False)

    async def finds(job: CronJob) -> None:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        await asyncio.to_thread(elsewhere)
        assert desktop_routine._over(state, job, of_run[1]) is None
        assert await desktop_routine._read_store(state)
        ended = desktop_routine._over(state, job, of_run[1])
        assert ended is not None and ended[0] == desktop_routine.SKIPPED
        job.run_skipped = True

    world.svc._on_job = finds
    await _over(await _due(world))
    rows, _ = await world.svc._history.get_job_history(world.job.id)
    kept = await asyncio.to_thread(lambda: CronService(tmp_path).get_job(world.job.id))
    if what == "removed":
        assert kept is None and rows == []
    else:
        assert kept is not None and not kept.enabled and len(rows) == 1


@pytest.mark.asyncio
async def test_a_cancel_while_it_waits_ends_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    task = await _waits(world)
    assert await world.svc.cancel(world.job.id)
    await _over(task)
    assert world.ran == [] and world.job.id not in world.svc._claims


@pytest.mark.asyncio
async def test_a_one_time_routine_cut_in_its_wait_is_still_due_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    task = await _waits(world)
    task.cancel()  # as ``stop()`` does
    with contextlib.suppress(asyncio.CancelledError):
        await task
    again = await CronService.create(base_dir=tmp_path)
    [job] = again.list_jobs()
    assert job.works_in_apps and is_due(job, NINE + HOUR)


@pytest.mark.parametrize(("works_in_apps", "after", "due"), [
    (True, 3 * HOUR, True),
    (True, 9 * HOUR, False),
    (False, 3 * HOUR, False),
])  # fmt: skip
def test_a_minute_the_mac_slept_through_is_caught_up_for_a_routine(
    works_in_apps: bool, after: float, due: bool
) -> None:
    schedule = CronSchedule(kind="cron", cron_expr="0 9 * * *")
    job = CronJob("j", "n", "m", schedule, timezone="UTC", works_in_apps=works_in_apps)
    for slept_from in (NINE - 60, NINE - 10 * HOUR):  # a nap, and a whole night
        now = NINE + after
        assert is_due(job, now, slept_from) is due
        # How long it may still wait counts from nine, not from the wake.
        assert routine_time(job, now, slept_from) == (NINE if due else None)
        # Once: its run is on record then.
        after_it = dataclasses.replace(job, last_run_ts=now)
        assert is_due(after_it, now + 60, now) is False


@pytest.mark.asyncio
async def test_a_routine_found_late_waits_until_four_hours_after_its_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, start=NINE - 10 * HOUR)
    world.svc._last_tick_ts = NINE - 10 * HOUR  # and then the Mac slept
    world.clock.advance(13 * HOUR)
    task = await _waits(world)
    assert world.gate.asked == [(NINE, True)]
    assert world.svc.run_waiting_until(world.job.id) == NINE + LATE_ROUTINE_SECS
    world.gate.free.set()
    await _over(task)


@pytest.mark.asyncio
async def test_an_hourly_one_that_waited_through_its_times_runs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, start=NINE - HOUR, every_secs=int(HOUR))
    world.clock.advance(HOUR + 5)
    task = await _waits(world)
    assert world.gate.asked == [(None, True)]
    world.clock.advance(2.5 * HOUR)
    world.gate.free.set()
    await _over(task)
    [job] = world.svc.list_jobs()
    now = NINE + 5 + 2.5 * HOUR
    assert job.last_run_ts == now
    assert not is_due(job, now + HOUR - 1) and is_due(job, now + HOUR)


@pytest.mark.asyncio
async def test_one_with_an_interval_of_days_runs_however_late_it_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import desktop_routine

    world = await _world(tmp_path, monkeypatch, start=NINE, every_secs=int(48 * HOUR))
    monkeypatch.setattr(desktop_routine, "time", cron_module.time)
    monkeypatch.setattr(desktop_routine, "_kept", AsyncMock(return_value=""))
    world.svc._last_tick_ts = NINE + 40 * HOUR
    world.clock.advance(54 * HOUR)  # due six hours ago, while the Mac slept
    said: list[Any] = []

    async def looks(job: CronJob, claim: Any) -> None:
        state = SimpleNamespace(crons=world.svc)
        said.append(await desktop_routine._look(state, None, job, claim))

    world.svc.set_routine_gate(looks)
    task = await _due(world)
    await _over(task)
    assert said == [("go", "")] and len(world.ran) == 1


def test_when_the_time_of_each_kind_came() -> None:
    once = CronSchedule(kind="at", at_ts=NINE)
    job = CronJob("j", "n", "m", once, timezone="UTC", works_in_apps=True)
    assert routine_time(job, NINE + HOUR, None) == NINE
    # An interval is for no part of the day: its wait counts from when it is found.
    every = CronSchedule(kind="every", every_secs=int(HOUR))
    assert routine_time(dataclasses.replace(job, schedule=every), NINE + HOUR, None) is None
    assert routine_time(dataclasses.replace(job, works_in_apps=False), NINE, None) is None


@pytest.mark.asyncio
async def test_new_words_during_a_run_by_hand_leave_its_own_time_to_come(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tomorrow = time.time() + 24 * HOUR  # a claim is stamped on the real clock
    world = await _world(
        tmp_path, monkeypatch, start=time.time(), at_ts=tomorrow, delete_after_run=True
    )
    world.gate.keeps = False

    async def work(job: CronJob) -> str:
        await world.svc.update_job_async(job.id, message="In Pages.", by_owner=True)
        return "written"

    world.svc._on_job = work
    assert await world.svc.run_job(world.job.id)
    [stored] = CronService(tmp_path).list_jobs(include_disabled=True)
    assert (stored.message, stored.enabled, stored.user_paused) == ("In Pages.", True, False)
    assert is_due(stored, tomorrow)


def test_a_day_it_skips_hides_no_time_before_midnight() -> None:
    nine = CronJob("j", "n", "m", CronSchedule(kind="cron", cron_expr="0 9 * * *"), timezone="UTC")
    nine.works_in_apps = True
    assert routine_time(nine, NINE + 45, NINE - 15) == NINE, "a late tick moves no end of the wait"
    half_past = CronSchedule(kind="cron", cron_expr="30 * * * *")
    job = CronJob("j", "n", "m", half_past, timezone="UTC", works_in_apps=True)
    midnight = NINE + 15 * HOUR
    job.skip_dates = ["2026-12-02"]
    assert is_due(job, midnight + 2400, midnight - 3 * HOUR)
    assert routine_time(job, midnight + 2400, midnight - 3 * HOUR) == midnight - 1800
    # Nor in a minute of the skipped day that matches too.
    assert is_due(job, midnight + 1800, midnight - 3 * HOUR)
    assert routine_time(job, midnight + 1800, midnight - 3 * HOUR) == midnight - 1800
    assert not is_due(job, midnight + 5400, midnight + 1860)
    assert not is_due(dataclasses.replace(job, works_in_apps=False), midnight + 1800, None)


@pytest.mark.asyncio
async def test_a_time_that_an_edit_took_away_moves_no_later_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, start=NINE - HOUR, every_secs=int(HOUR))
    world.gate.keeps = False
    await asyncio.to_thread(world.svc.update_job, world.job.id, name="notes")

    async def dropped(job: CronJob) -> None:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        of_run[1].superseded = job.run_skipped = True  # as ``desktop_routine.fire`` has it

    world.svc._on_job = dropped
    world.clock.advance(HOUR + 5)
    task = await _due(world)
    await world.svc.update_job_async(world.job.id, every_secs=int(2 * HOUR), by_owner=True)
    await _over(task)
    [stored] = CronService(tmp_path).list_jobs()
    assert stored.last_run_ts is None and stored.enabled
    assert not is_due(stored, NINE + HOUR - 1) and is_due(stored, NINE + HOUR)


@pytest.mark.asyncio
async def test_a_one_time_routine_whose_time_is_gone_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    world.gate.keeps = False

    async def dropped(job: CronJob) -> None:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        of_run[1].superseded = job.run_skipped = True

    world.svc._on_job = dropped
    await _over(await _due(world))
    [stored] = CronService(tmp_path).list_jobs(include_disabled=True)
    assert stored.enabled and stored.works_in_apps
    rows, _ = await world.svc._history.get_job_history(world.job.id)
    assert [row["status"] for row in rows] == ["skipped"]


@pytest.mark.asyncio
async def test_new_words_and_a_restart_while_it_waits_leave_a_one_time_routine_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    task = await _waits(world)
    await world.svc.update_job_async(world.job.id, message="In Pages.", by_owner=True)
    task.cancel()  # as ``stop()`` does
    await asyncio.gather(task, return_exceptions=True)
    [stored] = CronService(tmp_path).list_jobs()
    assert stored.message == "In Pages." and is_due(stored, NINE + HOUR)


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [{"timezone": "Asia/Tokyo"}, {"skip_dates": ["2026-12-01"]}])
async def test_an_edit_that_could_not_be_saved_is_never_seen_by_a_run_that_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: dict[str, Any]
) -> None:
    world = await _world(tmp_path, monkeypatch)
    seen: list[tuple[Any, ...]] = []

    def full(_jobs: Any = None) -> None:
        [listed] = world.svc.list_jobs()
        seen.append((listed.timezone, listed.skip_dates))
        raise OSError("disk full")

    monkeypatch.setattr(world.svc, "_save", full)
    with pytest.raises(OSError):
        await world.svc.update_job_async(world.job.id, by_owner=True, **edit)
    assert seen == [("UTC", [])]


@pytest.mark.asyncio
async def test_until_its_work_begins_a_hard_exit_leaves_it_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    world.gate.keeps = False
    phases: list[str] = []
    real = cron_inflight.write_marker

    def write(*args: Any, **kwargs: Any) -> None:
        phases.append(kwargs.get("phase", "running"))
        real(*args, **kwargs)

    monkeypatch.setattr(cron_inflight, "write_marker", write)
    seen: list[list[str]] = []

    async def work(_job: CronJob) -> str:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        seen.append(list(phases))
        await of_run[1].begins()
        seen.append(list(phases))
        return "written"

    world.svc._on_job = work
    await _over(await _due(world))
    waiting = cron_inflight.JITTER_PHASE
    assert seen == [[waiting], [waiting, "running"]]


@pytest.mark.asyncio
async def test_a_run_by_hand_is_an_extra_one_also_after_a_wait_past_the_jobs_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    due = time.time() + 300  # a claim is stamped on the real clock
    world = await _world(tmp_path, monkeypatch, start=time.time(), at_ts=due, delete_after_run=True)
    marks: list[cron_inflight.RunningMarker] = []

    async def work(_job: CronJob) -> str:
        of_run = RUN_CLAIM.get()
        assert of_run is not None
        await of_run[1].begins()
        marks.extend(cron_inflight.read_markers(world.svc._dir))
        return "written"

    world.svc._on_job = work
    run = asyncio.ensure_future(world.svc.run_job(world.job.id))
    await async_wait_until(lambda: bool(world.gate.asked), describe=lambda: "the wait")
    world.clock.advance(600)
    world.gate.free.set()
    assert await run
    [mark] = marks
    assert mark.started_at < due


@pytest.mark.asyncio
async def test_a_pause_before_the_first_step_of_a_due_run_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    world.gate.keeps = False
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        await world.svc._on_timer()
    claim = world.svc._claims[world.job.id]
    [live] = world.svc.list_jobs()
    live.enabled = False  # the pause lands before the run's task took a step
    assert claim.started_monotonic is None and claim.task is not None
    await _over(claim.task)
    assert world.ran == []


@pytest.mark.asyncio
async def test_what_the_owner_sets_while_it_waits_holds_for_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    task = await _waits(world)
    edits = {"message": "In Pages.", "timeout_secs": 7200, "wait_for_host_sign_in": False}
    await world.svc.update_job_async(world.job.id, by_owner=True, **edits)
    allowed: list[float] = []
    real = run_execution._wait_awake

    async def waits(work: Any, timeout: float) -> None:
        allowed.append(timeout)
        await real(work, timeout)

    monkeypatch.setattr(run_execution, "_wait_awake", waits)
    world.gate.free.set()
    await _over(task)
    [ran] = world.ran
    assert {name: getattr(ran, name) for name in edits} == edits
    assert allowed[0] >= 7200


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["done", "failed", "cancelled"])
async def test_words_the_owner_gives_a_one_time_routine_during_its_run_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    world = await _world(tmp_path, monkeypatch, at_ts=NINE, delete_after_run=True)
    world.gate.keeps = False
    edited = asyncio.Event()

    async def work(job: CronJob) -> str:
        await world.svc.update_job_async(job.id, message="Write it in Pages.", by_owner=True)
        assert job.message == "Write it.", "the run goes on with the words it began with"
        edited.set()
        if ending == "failed":
            raise RuntimeError("no app")
        if ending == "cancelled":
            await asyncio.Event().wait()
        return "written"

    world.svc._on_job = work
    task = await _due(world)
    await asyncio.wait_for(edited.wait(), default_timeout())
    if ending == "cancelled":
        assert await world.svc.cancel(world.job.id)
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.to_thread(world.svc._tick_scan_locked)
    [stored] = CronService(tmp_path).list_jobs(include_disabled=True)
    assert stored.message == "Write it in Pages." and stored.works_in_apps
    assert (stored.enabled, stored.routine_ended) == (False, False), "not run twice by itself"
    [listed] = world.svc.list_jobs(include_disabled=True)
    assert listed.enabled is False


@pytest.mark.asyncio
async def test_new_words_for_a_routine_that_repeats_leave_it_on_its_schedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(tmp_path, monkeypatch)
    world.gate.keeps = False

    async def work(job: CronJob) -> str:
        await world.svc.update_job_async(
            job.id, message="In Pages.", cron_expr="*/30 * * * *", by_owner=True
        )
        return "written"

    world.svc._on_job = work
    await _over(await _due(world))
    [stored] = CronService(tmp_path).list_jobs()
    assert (stored.message, stored.schedule.cron_expr) == ("In Pages.", "*/30 * * * *")
    assert stored.enabled and stored.works_in_apps and stored.last_status == "ok"


def test_the_store_has_nothing_an_earlier_build_does_not_know(tmp_path: Path) -> None:
    """An hourly routine is a routine's record with an hourly time, and one an earlier build
    wrote loads as it was."""
    crons = CronService(tmp_path)
    once = crons.add_job("r", "Write it.", cron_expr="0 9 * * *", works_in_apps=True)
    [daily] = json.loads(store_path(tmp_path).read_text(encoding="utf-8"))["jobs"]
    crons.update_job(once.id, cron_expr="0 * * * *", by_owner=True)
    [hourly] = json.loads(store_path(tmp_path).read_text(encoding="utf-8"))["jobs"]
    assert hourly.keys() == daily.keys()
    assert {k for k in daily if daily[k] != hourly[k]} == {"schedule"}
    [loaded] = CronService(tmp_path).list_jobs()
    assert loaded.works_in_apps is True
