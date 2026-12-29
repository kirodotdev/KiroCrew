"""Delivered one-shots whose outcome a hard exit hid are parked, never consumed.

The start settle (``_settle_cut_deliveries``) leaves a job the merge or the loop-stall
breaker already decided as they left it, and parks a ``delete_after_run`` one-shot
whose claim has neither a marker nor a row, as the breaker parks one whose outcome
it cannot know. Also: the edit side of the timer's last-fire gate, a store from before
the timer recorded its fires, and a marker that carries its run's outcome.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import (
    _ADMITTED,
    _START,
    _deliver,
    _retire_real_timer,
    _rows,
    _service,
    _tick,
)
from test_cron_delivery_breaker_hold import _dispatch, _edit, _next_start

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

_UNKNOWN = "outcome unknown"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)
    return clock


def _clock_at(monkeypatch: pytest.MonkeyPatch, t0: float) -> ManualClock:
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: 0.0)
    return clk


async def _failing_service(base: Path, runs: list[str]) -> CronService:
    async def on_job(job: CronJob) -> None:
        runs.append(job.id)
        raise RuntimeError("the agent failed")

    svc = CronService(base_dir=base, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    return svc


async def _settled_start(
    snap: Path, runs: list[str], mode: str, monkeypatch: pytest.MonkeyPatch, clock: ManualClock
) -> CronService:
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    for _ in range(3):
        clock.advance(30)
        await _tick(reborn)
    return reborn


def _assert_parked(reborn: CronService, job_id: str) -> CronJob:
    job = reborn.get_job(job_id)
    assert job is not None, "a one-shot whose outcome is unknown was deleted"
    assert not job.enabled and job.auto_paused
    assert job.removal_held == ""
    return job


async def _assert_one_interrupted_row(reborn: CronService, job_id: str) -> None:
    (row,) = await _rows(reborn, job_id)
    assert row["status"] == "cancelled"
    text = str(row.get("summary") or row.get("error"))
    assert _UNKNOWN in text and "Not run" not in text


def _drop_process_state(svc: CronService) -> None:
    svc._pending_removals.clear()
    svc._owed_marker_rows.clear()
    svc._unsettled_claims.clear()


# ── Q1: the claim saved, the process ended before the run launched ──


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_cut_before_its_run_launched_is_parked_not_deleted(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "_launch_delivered", lambda self, job, claim: None):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    shutil.copytree(live, snap)
    svc._claims.clear()
    await svc.stop()
    reborn = await _settled_start(snap, runs, mode, monkeypatch, clock)
    try:
        if mode == "delivery":
            assert (await _deliver(reborn, once.id, _START + 10, "exec-2")).result == "already_ran"
        _assert_parked(reborn, once.id)
        await _assert_one_interrupted_row(reborn, once.id)
        assert runs == []
    finally:
        await reborn.stop()


# ── Q2: the run failed, its merge was refused, the process ended ──


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_failed_one_shot_whose_merge_was_lost_is_parked_with_no_not_run_row(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _failing_service(live, runs)

    def cut(self: CronService, job: object) -> None:
        shutil.copytree(live, snap)
        raise CronStoreBusy("the process ends here")

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "_merge_job_result", cut):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    _drop_process_state(svc)
    await svc.stop()
    reborn = await _settled_start(snap, runs, mode, monkeypatch, clock)
    try:
        _assert_parked(reborn, once.id)
        await _assert_one_interrupted_row(reborn, once.id)
        assert runs == [once.id]
    finally:
        await reborn.stop()


# ── Q3: a hard exit during the run; the breaker parks it, the settle leaves it ──


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_the_breaker_parked_after_a_hard_exit_mid_run_is_kept(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    gate = asyncio.Event()
    svc = await _service(live, runs, gate)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        assert (await svc.run_delivered(once.id, _START + 10, "exec-1")).result == "ran"
    await async_wait_until(lambda: bool(runs) and bool(cron_inflight.read_markers(live)))
    shutil.copytree(live, snap)
    assert len(cron_inflight.read_markers(snap)) == 1
    gate.set()
    await svc.stop()
    reborn = await _settled_start(snap, runs, mode, monkeypatch, clock)
    try:
        if mode == "delivery":
            assert (await _deliver(reborn, once.id, _START + 10, "exec-2")).result == "already_ran"
        parked = _assert_parked(reborn, once.id)
        assert parked.delivery_claims == []
        await _assert_one_interrupted_row(reborn, once.id)
        assert runs == [once.id]
    finally:
        await reborn.stop()


# ── A run whose row landed: the settle drops its claim and changes nothing else ──


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_failed_one_shot_whose_claim_outlived_its_row_is_kept(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The merge parked the failed one-shot and its failure row landed; the process
    # ended before the run dropped its claim.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _failing_service(live, runs)

    async def exit_here(self: CronService, *args: object, **kwargs: object) -> None:
        shutil.copytree(live, snap)

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "forget_delivered_claim", exit_here):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    await svc.stop()
    assert CronService(base_dir=snap).get_job(once.id).delivery_claims
    reborn = await _settled_start(snap, runs, mode, monkeypatch, clock)
    try:
        kept = reborn.get_job(once.id)
        assert kept is not None and kept.auto_paused and not kept.enabled
        assert kept.removal_held == "" and kept.delivery_claims == []
        assert [r["status"] for r in await _rows(reborn, once.id)] == ["failure"]
        assert runs == [once.id]
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_denied_one_shot_whose_claim_outlived_its_row_is_left_as_its_merge_left_it(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The merge keeps a one-shot its fire-time policy denied (it resumes when the policy
    # loosens), and its row landed; the process ended before the run dropped its claim.
    # Its outcome is known, so the settle parks nothing.
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()

    async def denied(job: CronJob) -> None:
        job.fire_time_denied = True

    svc = CronService(base_dir=live, on_job=denied)
    await svc.start()
    await _retire_real_timer(svc)

    async def exit_here(self: CronService, *args: object, **kwargs: object) -> None:
        shutil.copytree(live, snap)

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "forget_delivered_claim", exit_here):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    await svc.stop()
    on_disk = CronService(base_dir=snap).get_job(once.id)
    assert on_disk is not None and not on_disk.auto_paused and on_disk.delivery_claims
    rows_before = len(await _rows(svc, once.id))
    runs: list[str] = []
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        kept = reborn.get_job(once.id)
        assert kept is not None and not kept.auto_paused
        assert kept.enabled == on_disk.enabled and kept.last_error == on_disk.last_error
        assert kept.delivery_claims == []
        assert len(await _rows(reborn, once.id)) == rows_before
    finally:
        await reborn.stop()


# ── A recurring delete_after_run job is never parked by a cut claim ──


@pytest.mark.asyncio
async def test_a_recurring_job_with_a_cut_delivered_claim_is_not_parked(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    job = await svc.add_job_async("tick", "m", every_secs=300, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "_launch_delivered", lambda self, job, claim: None):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    shutil.copytree(live, snap)
    svc._claims.clear()
    await svc.stop()
    reborn = await _settled_start(snap, runs, "delivery", monkeypatch, clock)
    try:
        kept = reborn.get_job(job.id)
        assert kept is not None and kept.enabled and not kept.auto_paused
        assert kept.removal_held == ""
        (row,) = await _rows(reborn, job.id)
        assert row["status"] == "cancelled" and "Not run" in str(row.get("summary"))
    finally:
        await reborn.stop()


# ── The edit side of the timer's last-fire gate ──


@pytest.mark.asyncio
async def test_a_cron_job_edited_to_another_cron_keeping_the_fired_minute_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The fire was 30 9 * * *'s; 30 9,10 * * * is a new schedule whose 09:30 is its own.
    t0 = datetime(2027, 11, 10, 17, 29, 50, tzinfo=timezone.utc).timestamp()  # 09:29:50 PST
    clk = _clock_at(monkeypatch, t0)
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async(
        "daily", "m", cron_expr="30 9 * * *", timezone="America/Los_Angeles"
    )
    await _tick(svc)
    clk.advance(15)
    await _tick(svc)
    assert svc.get_job(job.id).last_fired_occurrence == t0 + 10
    await svc.stop()

    def keep_the_minute(stored: CronJob) -> None:
        stored.schedule = CronSchedule(kind="cron", cron_expr="30 9,10 * * *")

    _edit(tmp_path, job.id, keep_the_minute)
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        clk.advance(t0 + 10 + 300 - clk.time())
        assert (await _deliver(svc, job.id, t0 + 10, "exec-new")).result == "ran"
        assert runs == [job.id, job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_one_shot_moved_to_a_time_before_its_last_fire_runs_it(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The store records a fire of the one-shot's old time (a cut run's marker raised
    # it); the owner then moves the one-shot to a time before that fire.
    from kiro_crew.cron_service.schedule import schedule_identity

    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    await svc.stop()

    def fired_then_moved_back(stored: CronJob) -> None:
        stored.last_fired_occurrence = _START + 10
        stored.last_fired_schedule = schedule_identity(stored)
        stored.schedule = CronSchedule(kind="at", at_ts=_START - 50)

    _edit(tmp_path, once.id, fired_then_moved_back)
    svc = await _service(tmp_path, runs)
    try:
        assert (await _deliver(svc, once.id, _START - 50, "exec-moved")).result == "ran"
        assert runs == [once.id]
    finally:
        await svc.stop()


# ── A store from before the timer recorded its fires ──


@pytest.mark.parametrize(
    "rows, expected",
    [
        ([("scheduled", "success", 0)], "already_ran"),
        ([("manual", "success", 0)], "ran"),
        # Held before dispatch (a host sign-in): it did not run its occurrence.
        ([("scheduled", "held", 0)], "ran"),
        # The newest of two timer runs is the last fire.
        ([("scheduled", "success", -86400), ("scheduled", "success", 0)], "already_ran"),
    ],
    ids=["scheduled", "manual", "held", "newest"],
)
@pytest.mark.asyncio
async def test_a_timer_run_from_an_older_store_is_its_last_fire_after_the_switch(
    tmp_path: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str, int]],
    expected: str,
) -> None:
    # The old build ran 10:00 (no fire fields stored); the box restarts straight into
    # delivery mode and the scheduler delivers 10:00. A manual run is not a fire.
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    ten = _START - 30
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
    for i, (trigger, status, offset) in enumerate(rows):
        assert svc.get_history().append_sync(
            CronRunRecord(
                run_id=f"old{i}",
                job_id=job.id,
                job_name=job.name,
                trigger=trigger,
                started_at=ten + offset + 2,
                finished_at=ten + offset + 5,
                status=status,
            )
        )
    await svc.stop()

    def older_build(stored: CronJob) -> None:
        stored.last_run_ts = ten + 2
        stored.last_fired_occurrence, stored.last_fired_schedule = 0.0, ""

    _edit(tmp_path, job.id, older_build)
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        assert (await _deliver(svc, job.id, ten, "exec-cloud")).result == expected
    finally:
        await svc.stop()


# ── A marker that carries its run's outcome is not a run in flight ──


def test_a_marker_with_its_outcome_is_not_listed_as_running(tmp_path: Path) -> None:
    cron_inflight.write_marker(tmp_path, "live", "live", _START, run="r1", trigger="scheduled")
    cron_inflight.write_marker(
        tmp_path,
        "ended",
        "ended",
        _START,
        run="r2",
        trigger="scheduled",
        outcome=cron_inflight.RunOutcome(status="success", finished_at=_START + 5),
    )
    with patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: True):
        assert set(cron_inflight.running_since_by_job(tmp_path)) == {"live"}
