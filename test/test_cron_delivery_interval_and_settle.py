"""Delivered schedules: the interval match, the fired schedule, and the start settle's hold.

Each test below fails if the guard it names is removed. Helpers are
``test_cron_delivery``'s and ``test_cron_delivery_breaker_hold``'s.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import _START, _deliver, _rows, _service, _tick
from test_cron_delivery_breaker_hold import _dispatch, _edit, _next_start

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


def _clock_at(monkeypatch: pytest.MonkeyPatch, t0: float) -> ManualClock:
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: 0.0)
    return clk


async def _timer_fired_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every: int
) -> tuple[ManualClock, list[str], CronJob, float]:
    """An interval job the timer fired once, its service stopped. (Near the real clock:
    a run stamps its interval's start from it.)"""
    clk = _clock_at(monkeypatch, _START)
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("iv", "m", every_secs=every)

    def due_now(stored: CronJob) -> None:
        stored.last_run_ts = _START - every + 17

    _edit(tmp_path, job.id, due_now)
    for _ in range(3):
        clk.advance(10)
        await _tick(svc)
    assert runs == [job.id]
    fired = svc.get_job(job.id).last_fired_occurrence
    await svc.stop()
    return clk, runs, job, fired


# ── The half-interval match ──


@pytest.mark.parametrize(
    "offset, expected",
    [
        (-1800, "already_ran"),  # the timer era's
        (1799, "already_ran"),  # within half an interval: the fire's own occurrence
        (1800, "ran"),  # half an interval on: the next one
        (2700, "ran"),
        (3599, "ran"),
    ],
)
@pytest.mark.asyncio
async def test_an_hourly_delivery_after_the_timers_fire_is_its_own_past_half_an_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset: int, expected: str
) -> None:
    clk, runs, job, fired = await _timer_fired_interval(tmp_path, monkeypatch, 3600)
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        occurrence = fired + offset
        clk.advance(max(occurrence - clk.time(), 0) + 5)
        assert (await _deliver(svc, job.id, occurrence, "exec-x")).result == expected
        assert len(runs) == (2 if expected == "ran" else 1)
    finally:
        await svc.stop()


# ── The fired schedule ──


@pytest.mark.parametrize("new_every, offset", [(7200, 1800), (7200, 3500), (3600, 1700)])
@pytest.mark.asyncio
async def test_an_interval_edited_after_the_timers_fire_runs_its_own_occurrences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, new_every: int, offset: int
) -> None:
    clk, runs, job, fired = await _timer_fired_interval(tmp_path, monkeypatch, 300)

    def widen(stored: CronJob) -> None:
        stored.schedule = CronSchedule(kind="every", every_secs=new_every)

    _edit(tmp_path, job.id, widen)
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        occurrence = fired + offset
        clk.advance(occurrence - clk.time() + 5)
        assert (await _deliver(svc, job.id, occurrence, "exec-new")).result == "ran"
        assert runs == [job.id, job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cron_job_edited_into_an_interval_runs_the_intervals_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    def to_interval(stored: CronJob) -> None:
        stored.schedule = CronSchedule(kind="every", every_secs=7200)

    _edit(tmp_path, job.id, to_interval)
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        ten = t0 + 10 + 1800  # 10:00, after the 09:30 fire of the old schedule
        clk.advance(ten - clk.time() + 5)
        assert (await _deliver(svc, job.id, ten, "exec-new")).result == "ran"
        assert runs == [job.id, job.id]
    finally:
        await svc.stop()


# ── The start settle holds a cut one-shot's consume ──


def _no_outcome_writes():  # type: ignore[no-untyped-def]
    real = cron_inflight.atomic_write

    def refuse(path: Path, text: str, **kw: object) -> None:
        if '"outcome"' in text:
            raise OSError(28, "No space left on device")
        real(path, text, **kw)  # type: ignore[arg-type]

    return patch.object(cron_inflight, "atomic_write", refuse)


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_left_with_neither_marker_nor_merge_is_parked_by_the_next_start(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The outcome write fails, the merge's store lock is busy, the process ends: only
    # the run's claim is left, and the next start parks the one-shot, whose outcome
    # nothing recorded, as the breaker parks one.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)

    def cut(self: CronService, job: object) -> None:
        shutil.copytree(live, snap)
        raise CronStoreBusy("the process ends here")

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with _no_outcome_writes(), patch.object(CronService, "_merge_job_result", cut):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    svc._pending_removals.clear()
    svc._owed_marker_rows.clear()
    svc._unsettled_claims.clear()
    await svc.stop()
    on_disk = CronService(base_dir=snap).get_job(once.id)
    assert on_disk is not None and on_disk.enabled and cron_inflight.read_markers(snap) == []
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        for _ in range(3):
            clock.advance(30)
            await _tick(reborn)
        if mode == "delivery":
            assert (await _deliver(reborn, once.id, _START + 10, "exec-2")).result != "ran"
        assert runs == [once.id], "a one-shot ran twice"
        parked = reborn.get_job(once.id)
        assert parked is not None and parked.auto_paused and not parked.enabled
        assert parked.removal_held == ""
        (row,) = await _rows(reborn, once.id)
        assert "outcome unknown" in str(row.get("summary"))
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_one_shot_whose_outcome_marker_did_not_land_files_its_real_status(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The merge holds the consume and writes the run's row as it came out in place of
    # its claim, so the row filed after an exit before the row does not read "Not run".
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)

    async def exit_at_the_row(record: object) -> bool:
        shutil.copytree(live, snap)
        return False

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with _no_outcome_writes(), patch.object(svc.get_history(), "append", exit_at_the_row):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    svc._pending_removals.clear()
    await svc.stop()
    (owed,) = CronService(base_dir=snap).get_job(once.id).delivery_claims
    assert owed.get("status") == "success" and owed.get("started_at", 0) >= _START
    reborn = await _next_start(snap, runs, "timer", monkeypatch)
    try:
        for _ in range(3):
            clock.advance(30)
            await _tick(reborn)
        (row,) = await _rows(reborn, once.id)
        assert row["status"] == "success"
        assert "Not run" not in str(row.get("summary"))
        assert runs == [once.id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_drain_before_the_merge_writes_and_tells_nothing(
    tmp_path: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The normal path: the outcome lands, a tick drains before the merge takes the lock.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real_merge = CronService._merge_job_result
    seen: list[object] = []

    def drain_then_merge(self: CronService, job: CronJob) -> None:
        self._tick_scan_locked()
        on_disk = CronService(base_dir=tmp_path).get_job(job.id)
        seen.append((on_disk is not None, getattr(on_disk, "removal_held", None)))
        real_merge(self, job)

    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with (
            patch.object(CronService, "_merge_job_result", drain_then_merge),
            caplog.at_level("WARNING", logger="kiro_crew.cron"),
        ):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert seen == [(True, "")], "the drain wrote a hold for a run still settling"
        held = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.cron" and "held until their history rows" in r.getMessage()
        ]
        assert held == []
        assert svc.get_job(once.id) is None
        assert runs == [once.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cut_runs_marker_brings_the_fired_schedule_with_its_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A store that lost the fire (the run never merged) gets both from the marker, so a
    # delivery of that occurrence after the switch reads as the timer era's.
    from kiro_crew.cron_service.schedule import schedule_identity

    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
    cron_inflight.write_marker(
        tmp_path,
        job.id,
        job.name,
        _START,
        run="cut",
        trigger="scheduled",
        fired_occurrence=_START - 30,
        fired_schedule=schedule_identity(job),
    )
    await svc.stop()
    reborn = await _next_start(tmp_path, runs, "delivery", monkeypatch)
    try:
        filed = reborn.get_job(job.id)
        assert filed.last_fired_occurrence == _START - 30
        assert filed.last_fired_schedule == schedule_identity(filed)
        assert (await _deliver(reborn, job.id, _START - 30, "exec-cloud")).result == "already_ran"
        assert runs == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_parked_one_shot_whose_cut_row_history_refuses_stays_paused(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The settle parks the one-shot in the write that owes its row: while history
    # refuses the row, the timer's due scan must not run the job.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)

    def cut(self: CronService, job: object) -> None:
        shutil.copytree(live, snap)
        raise CronStoreBusy("the process ends here")

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with _no_outcome_writes(), patch.object(CronService, "_merge_job_result", cut):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    svc._pending_removals.clear()
    await svc.stop()
    from kiro_crew.cron_history import CronHistoryStore

    with patch.object(CronHistoryStore, "file_run_sync", return_value=False):
        reborn = await _next_start(snap, runs, "timer", monkeypatch)
        try:
            for _ in range(3):
                clock.advance(30)
                await _tick(reborn)
            held = reborn.get_job(once.id)
            assert held is not None and not held.enabled
            assert runs == [once.id], "a parked one-shot ran while its row could not file"
        finally:
            await reborn.stop()


@pytest.mark.asyncio
async def test_a_drain_before_a_held_merge_takes_nothing_the_run_still_owes(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The outcome write fails, a tick drains before the merge, and the process ends at
    # the row: the drain waited for the run's claim, so the next start files the run.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    real_merge = CronService._merge_job_result

    def drain_then_merge(self: CronService, job: CronJob) -> None:
        self._tick_scan_locked()
        real_merge(self, job)

    async def exit_at_the_row(record: object) -> bool:
        shutil.copytree(live, snap)
        return False

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        _no_outcome_writes(),
        patch.object(CronService, "_merge_job_result", drain_then_merge),
        patch.object(svc.get_history(), "append", exit_at_the_row),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    svc._pending_removals.clear()
    await svc.stop()
    reborn = await _next_start(snap, runs, "timer", monkeypatch)
    try:
        for _ in range(3):
            clock.advance(30)
            await _tick(reborn)
        assert len(await _rows(reborn, once.id)) == 1, "the run left no record"
        assert runs == [once.id]
    finally:
        await reborn.stop()
