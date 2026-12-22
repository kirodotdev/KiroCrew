"""Delivered schedules: the next start's hold of a one-shot whose run ended but whose merge never landed.

The run writes its outcome marker before the merge. A hard exit before the merge leaves
the one-shot in the store; the next start's loop-stall breaker files its row from the
marker and, while the job still has the schedule the run fired for, holds the consume
the merge owed (``removal_held``) in the same write. Each test below fails if the guard
it names is removed.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import _ADMITTED, _START, _deliver, _rows, _service, _tick

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.service import delivery as delivery_mod
from kiro_crew.cron_service.service import stall_breaker as breaker_mod
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


def _dispatch(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr(delivery_mod, "configured_dispatch", lambda: mode)


def _edit(base: Path, job_id: str, change: Callable[[CronJob], None]) -> None:
    """Another writer of the store at *base* changes *job_id*."""
    other = CronService(base_dir=base)
    with other._file_lock():
        other._sync_for_write()
        job = other.get_job(job_id)
        assert job is not None
        change(job)
        other._save()


async def _cut_before_merge(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, runs: list[str]
) -> tuple[str, Path]:
    """A delivered one-shot that ran; the process ends at its merge. Returns (job id, snapshot)."""
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)

    def cut_at_the_merge(self: CronService, job: object) -> None:
        shutil.copytree(live, snap)
        raise CronStoreBusy("the process ends here")

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "_merge_job_result", cut_at_the_merge):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    svc._pending_removals.clear()
    svc._owed_marker_rows.clear()
    await svc.stop()
    (marker,) = cron_inflight.read_markers(snap)
    assert marker.outcome is not None and marker.outcome.schedule
    return once.id, snap


async def _next_start(snap: Path, runs: list[str], mode: str, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """The next start, after a hard exit: the marker's writer is gone for the rest of the test."""
    _dispatch(monkeypatch, mode)
    monkeypatch.setattr(cron_inflight.RunningMarker, "owner_alive", lambda self: False)
    return await _service(snap, runs)


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_paused_during_its_run_is_still_consumed(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    runs: list[str] = []
    job_id, snap = await _cut_before_merge(tmp_path, clock, monkeypatch, runs)

    def owner_pause(job: CronJob) -> None:
        job.enabled, job.user_paused, job.user_pause_requested = False, True, True

    _edit(snap, job_id, owner_pause)
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        held = reborn.get_job(job_id)
        assert held is None or held.removal_held, "a paused one-shot that ran was not held"
        for _ in range(3):
            clock.advance(30)
            await _tick(reborn)
        assert reborn.get_job(job_id) is None
        assert runs == [job_id]
        assert [r["status"] for r in await _rows(reborn, job_id)] == ["success"]
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_moved_during_its_run_is_kept_and_runs_at_its_new_time(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The merge keeps a one-shot whose schedule changed since its fire; so does the start.
    runs: list[str] = []
    job_id, snap = await _cut_before_merge(tmp_path, clock, monkeypatch, runs)
    later = _START + 3600

    def move(job: CronJob) -> None:
        job.schedule = CronSchedule(kind="at", at_ts=later)

    _edit(snap, job_id, move)
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        kept = reborn.get_job(job_id)
        assert kept is not None and not kept.removal_held and kept.enabled
        assert [r["status"] for r in await _rows(reborn, job_id)] == ["success"]
        clock.advance(later - clock.time() + 5)
        if mode == "delivery":
            assert (await _deliver(reborn, job_id, later, "exec-new")).result == "ran"
        else:
            await _tick(reborn)
        assert runs == [job_id, job_id], "the moved one-shot's new time was lost"
    finally:
        await reborn.stop()


@pytest.mark.parametrize("failures", [1, 3])
@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_hold_write_that_fails_keeps_the_marker_until_it_lands(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str, failures: int
) -> None:
    runs: list[str] = []
    job_id, snap = await _cut_before_merge(tmp_path, clock, monkeypatch, runs)
    real_save = CronService._save
    real_file = breaker_mod._file_cut_run
    refused: list[int] = []
    filing: list[bool] = []

    def file_cut_run(self: CronService, marker: cron_inflight.RunningMarker) -> bool:
        filing.append(True)
        try:
            return real_file(self, marker)
        finally:
            filing.pop()

    def save(self: CronService, *args: object, **kwargs: object) -> None:
        if filing and len(refused) < failures:
            refused.append(1)
            raise OSError(28, "No space left on device")
        real_save(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(CronService, "_file_cut_run", file_cut_run)
    monkeypatch.setattr(CronService, "_save", save)
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        for _ in range(failures + 3):
            clock.advance(30)
            await _tick(reborn)
        assert len(refused) == failures
        assert runs == [job_id], "a one-shot ran again while its hold could not be written"
        assert reborn.get_job(job_id) is None
        assert [r["status"] for r in await _rows(reborn, job_id)] == ["success"]
        assert cron_inflight.read_markers(snap) == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_failed_hold_write_is_undone_so_a_second_pass_holds_again(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A breaker pass right after the failed one, before any drain, then a hard exit: the
    # store must hold the job, or a timer start runs it again.
    runs: list[str] = []
    job_id, snap = await _cut_before_merge(tmp_path, clock, monkeypatch, runs)
    real_save = CronService._save
    refused: list[int] = []

    def save_fails_once(self: CronService, *args: object, **kwargs: object) -> None:
        if not refused:
            refused.append(1)
            raise OSError(28, "No space left on device")
        real_save(self, *args, **kwargs)  # type: ignore[arg-type]

    with patch.object(CronService, "_save", save_fails_once):
        reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        assert refused
        reborn._apply_loop_stall_breaker()
        on_disk = CronService(base_dir=snap).get_job(job_id)
        assert on_disk is None or on_disk.removal_held
    finally:
        reborn._pending_removals.clear()
        await reborn.stop()
    timer = await _next_start(snap, runs, "timer", monkeypatch)
    try:
        for _ in range(3):
            clock.advance(30)
            await _tick(timer)
        assert runs == [job_id]
    finally:
        await timer.stop()


# ── The fired occurrence ──


@pytest.mark.asyncio
async def test_a_timer_run_cut_mid_run_is_decided_after_a_switch_to_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    t0 = datetime(2027, 11, 10, 17, 29, 0, tzinfo=timezone.utc).timestamp()  # 09:29 PST
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    _dispatch(monkeypatch, "timer")
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: 0.0)
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(live, runs, gate)
    job = await svc.add_job_async(
        "daily", "m", cron_expr="30 9 * * *", timezone="America/Los_Angeles"
    )
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        for _ in range(3):
            clk.advance(30)
            await svc._on_timer()
            if runs:
                break

        await async_wait_until(lambda: runs)
    assert runs == [job.id]
    await async_wait_until(lambda: cron_inflight.read_markers(live))
    shutil.copytree(live, snap)  # the process ends mid-run
    gate.set()
    await svc.stop()
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        occurrence = t0 + 60
        assert reborn.get_job(job.id).last_fired_occurrence == occurrence
        assert (await _deliver(reborn, job.id, occurrence, "exec-cloud")).result == "already_ran"
        assert runs == [job.id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_delivery_older_than_the_timers_last_fire_is_that_eras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A minutely job the timer ran through 17:32; after the switch, the cloud scheduler's
    # late 17:31 delivery is one the timer already ran.
    t0 = datetime(2027, 11, 10, 17, 29, 50, tzinfo=timezone.utc).timestamp()
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    _dispatch(monkeypatch, "timer")
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: 0.0)
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("minutely", "m", cron_expr="* * * * *", timezone="UTC")
    await _tick(svc)
    clk.advance(75)  # 17:31:05: the 17:30 tick never came
    await _tick(svc)
    for _ in range(2):
        clk.advance(30)
        await _tick(svc)
    fired = len(runs)
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored is not None and stored.last_fired_occurrence == t0 + 10 + 120  # 17:32
    await svc.stop()
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        minute_31 = t0 + 10 + 60
        assert (await _deliver(svc, job.id, minute_31, "exec-31")).result == "already_ran"
        assert len(runs) == fired
    finally:
        await svc.stop()


def test_the_fired_minute_is_the_one_a_late_tick_ran() -> None:
    from kiro_crew.cron_service.schedule import fired_cron_minute

    job = CronJob(
        id="j",
        name="n",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr="30 17 * * *"),
        timezone="UTC",
        created_ts=0.0,
    )
    minute = datetime(2027, 11, 10, 17, 30, tzinfo=timezone.utc).timestamp()
    assert fired_cron_minute(job, minute + 5) == minute
    # A tick at 17:31:05 after one at 17:29:50 fires the skipped 17:30.
    assert fired_cron_minute(job, minute + 65, since=minute - 10) == minute
    assert fired_cron_minute(job, minute + 65) is None


@pytest.mark.asyncio
async def test_a_sub_hourly_job_on_a_fall_back_night_runs_each_wall_time_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Newer instants move the recorded occurrence on, so the repeated hour's first
    # instance is found among the decided ones.
    t0 = datetime(2027, 11, 7, 8, 0, 0, tzinfo=timezone.utc).timestamp()  # 01:00 PDT
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async(
            "quarterly", "m", cron_expr="*/15 * * * *", timezone="America/Los_Angeles"
        )
        for quarter in range(4):  # 01:00 to 01:45 PDT
            at = t0 + quarter * 900
            clk.advance(max(0.0, at + 5 - clk.time()))
            assert (await _deliver(svc, job.id, at, f"pdt-{quarter}")).result == "ran"
        repeated = t0 + 3600  # 01:00 PST
        clk.advance(repeated + 5 - clk.time())
        assert (await _deliver(svc, job.id, repeated, "pst-0")).result == "already_ran"
        assert len(runs) == 4
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_lift_derives_enabled_from_the_pause_it_keeps(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another writer moves the held job and asks for a pause in one save; nothing but
    # the lift derives ``enabled`` from it.
    from test_cron_delivery_settle import _consumed_with_failed_append

    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
        with patch.object(svc.get_history(), "file_run_sync", return_value=False):
            svc._tick_scan_locked()
        # After a restart nothing else is pending for the job: the lift alone decides.
        svc._pending_removals.clear()
        svc._fired_schedules.clear()
        await svc.stop()
        svc = await _service(tmp_path, runs)

        def move_and_ask_for_a_pause(job: CronJob) -> None:
            job.schedule = CronSchedule(kind="at", at_ts=_START + 3600)
            job.user_pause_requested = True

        _edit(tmp_path, once.id, move_and_ask_for_a_pause)
        svc._tick_scan_locked()
        on_disk = CronService(base_dir=tmp_path).get_job(once.id)
        assert on_disk is not None and not on_disk.removal_held
        assert on_disk.user_paused and not on_disk.enabled
        # And in the listing the due scan reads right after the drain, not only on disk.
        listed = svc.get_job(once.id)
        assert listed is not None and not listed.enabled
    finally:
        await svc.stop()
