"""Delivered schedules across a crash, a switch of dispatch mode and a fall-back night.

Each test below fails if the guard it names is removed. The helpers and fixtures are
``test_cron_delivery``'s and ``test_cron_delivery_settle``'s.

Synthetic data only; no network; virtual clock for the jobs.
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
    _held_on_job,
    _retire_real_timer,
    _rows,
    _service,
    _tick,
)
from test_cron_delivery_settle import _consumed_with_failed_append

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.cron import CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.service import delivery as delivery_mod
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


def _dispatch(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr(delivery_mod, "configured_dispatch", lambda: mode)


def _hard_exit(svc: CronService) -> None:
    """What a hard exit leaves: nothing held in memory survives."""
    svc._pending_removals.clear()
    svc._held_run_records.clear()
    svc._unsettled_claims.clear()
    svc._owed_marker_rows.clear()


# ── A crash between the outcome marker and the merge ──


@pytest.mark.parametrize("append_ok", [True, False], ids=["row_written", "row_failed"])
@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_cut_before_its_merge_never_runs_again(
    tmp_path: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    append_ok: bool,
) -> None:
    # The marker carries the run's outcome before the merge; the process ends at the
    # merge, so the store still holds the one-shot, enabled. The next start finishes
    # the consume the merge owed rather than leave it due.
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    runs: list[str] = []
    svc = await _service(live, runs)

    def cut_at_the_merge(self: CronService, job: object) -> None:
        shutil.copytree(live, snap)
        raise CronStoreBusy("the process ends here")

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        patch.object(CronService, "_merge_job_result", cut_at_the_merge),
        patch.object(svc.get_history(), "append", return_value=append_ok),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    _hard_exit(svc)
    await svc.stop()
    _dispatch(monkeypatch, mode)
    with patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: False):
        reborn = await _service(snap, runs)
    try:
        for _ in range(3):
            clock.advance(30)
            await _tick(reborn)
        if mode == "delivery":
            again = await _deliver(reborn, once.id, _START + 10, "exec-2")
            assert again.result != "ran"
        assert runs == [once.id], "a one-shot ran twice"
        assert reborn.get_job(once.id) is None, "the consume the merge owed was not finished"
        rows = [(r["status"], str(r.get("summary"))) for r in await _rows(reborn, once.id)]
        assert [status for status, _ in rows] == ["success"]
        assert not any("Interrupted" in summary for _, summary in rows)
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_drain_before_the_outcome_marker_lands_removes_nothing(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Between the run clearing its marker and writing the outcome one, nothing durable
    # names the run but its job's claim: a drain there must not delete the job.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = cron_inflight.write_marker
    seen: list[bool] = []

    def drain_first(*args: object, **kwargs: object) -> bool:
        if kwargs.get("outcome") is not None and not seen:
            svc._tick_scan_locked()  # already on a worker thread
            seen.append(CronService(base_dir=tmp_path).get_job(once.id) is not None)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with patch.object(cron_inflight, "write_marker", drain_first):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert seen == [True], "the drain deleted the job before its run's record was written"
    finally:
        await svc.stop()


# ── A switch from the timer to a cloud scheduler ──


@pytest.mark.parametrize("night", ["normal", "fallback"])
@pytest.mark.asyncio
async def test_an_occurrence_the_timer_ran_is_decided_after_a_switch_to_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, night: str
) -> None:
    if night == "fallback":
        # The timer runs 01:30 PDT; the cloud scheduler fires the 01:30 PST after it.
        t0 = datetime(2027, 11, 7, 8, 29, 0, tzinfo=timezone.utc).timestamp()
        expr, delivered, gap = "30 1 * * *", t0 + 3660, 3600
    else:
        t0 = datetime(2027, 11, 10, 17, 29, 0, tzinfo=timezone.utc).timestamp()
        expr, delivered, gap = "30 9 * * *", t0 + 60, 0
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    _dispatch(monkeypatch, "timer")
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: 0.0)
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("daily", "m", cron_expr=expr, timezone="America/Los_Angeles")
    for _ in range(4):
        clk.advance(30)
        await _tick(svc)
    assert runs == [job.id]
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored is not None and stored.last_fired_occurrence == t0 + 60
    await svc.stop()
    clk.advance(gap)
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        assert (await _deliver(svc, job.id, delivered, "exec-cloud")).result == "already_ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_the_fired_occurrence_survives_a_store_another_process_wrote_during_the_run(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another writer's save during the run makes the merge reload the store: the
    # occurrence comes back from the run's own record.
    _dispatch(monkeypatch, "timer")
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: 0.0)
    runs: list[str] = []

    async def writes_meanwhile(job: object) -> None:
        runs.append(getattr(job, "id"))
        other = CronService(base_dir=tmp_path)
        await other.add_job_async("other", "m", every_secs=3600)

    svc = CronService(base_dir=tmp_path, on_job=writes_meanwhile)
    await svc.start()
    await _retire_real_timer(svc)
    try:
        job = await svc.add_job_async("daily", "m", cron_expr="1 10 * * *", timezone="UTC")
        for _ in range(4):
            clock.advance(30)
            await _tick(svc)
        assert runs == [job.id]
        stored = CronService(base_dir=tmp_path).get_job(job.id)
        assert stored is not None and stored.last_fired_occurrence == _START + 30
        from kiro_crew.cron_service.schedule import schedule_identity

        assert stored.last_fired_schedule == schedule_identity(stored)
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_both_instances_of_a_fall_back_time_run_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t0 = datetime(2027, 11, 7, 8, 29, 0, tzinfo=timezone.utc).timestamp()  # 01:29 PDT
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async(
            "nightly", "m", cron_expr="30 1 * * *", timezone="America/Los_Angeles"
        )
        clk.advance(65)
        assert (await _deliver(svc, job.id, t0 + 60, "exec-pdt")).result == "ran"
        clk.advance(3600)
        assert (await _deliver(svc, job.id, t0 + 3660, "exec-pst")).result == "already_ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


# ── The removal hold ──


@pytest.mark.asyncio
async def test_lifting_a_hold_keeps_a_pause_the_owner_asked_for(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
        with patch.object(svc.get_history(), "file_run_sync", return_value=False):
            await asyncio.to_thread(svc._tick_scan_locked)
            assert svc.get_job(once.id).removal_held
            svc.enable_job(once.id, False)  # the owner's own pause
            await svc.update_job_async(once.id, every_secs=300)
            await asyncio.to_thread(svc._tick_scan_locked)
        on_disk = CronService(base_dir=tmp_path).get_job(once.id)
        assert on_disk is not None and not on_disk.removal_held
        assert on_disk.user_paused and not on_disk.enabled, "the owner's pause was lifted"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_lift_on_its_own_is_saved(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_cron_delivery_occurrences_and_rows import _move

    from kiro_crew.cron_service.model import CronSchedule

    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
        with patch.object(svc.get_history(), "file_run_sync", return_value=False):
            await asyncio.to_thread(svc._tick_scan_locked)
        # The held claim's row filed meanwhile, so the next drain lifts and nothing else.
        await asyncio.to_thread(svc._settle_delivery_rows)
        svc._pending_removals.discard(once.id)
        _move(tmp_path, once.id, CronSchedule(kind="at", at_ts=_START + 3600))
        await asyncio.to_thread(svc._tick_scan_locked)
        on_disk = CronService(base_dir=tmp_path).get_job(once.id)
        assert on_disk is not None and not on_disk.removal_held and not on_disk.user_paused
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_jobs_filed_rows_are_saved_while_the_rest_wait(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
        with patch.object(svc.get_history(), "file_run_sync", return_value=False):
            await asyncio.to_thread(svc._tick_scan_locked)
        # A second owed row, then a drain in which only the first one files.
        with svc._file_lock():
            svc._sync_for_write()
            job = svc.get_job(once.id)
            assert job is not None
            job.delivery_claims = [
                *job.delivery_claims,
                delivery_mod._row_entry("refused", _START, "Not run: a test row", _START),
            ]
            svc._save()
        real = svc.get_history().file_run_sync
        with patch.object(
            svc.get_history(),
            "file_run_sync",
            side_effect=lambda r: r.run_id != "refused" and real(r),
        ):
            await asyncio.to_thread(svc._tick_scan_locked)
        on_disk = CronService(base_dir=tmp_path).get_job(once.id)
        assert on_disk is not None
        assert [c["run"] for c in on_disk.delivery_claims] == ["refused"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_restart_finishes_a_consume_the_merge_held(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A delivery decided while the one-shot ran owes a row the merge cannot file: the
    # merge holds its consume. After a hard exit, the next start's drain finishes it.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    run = asyncio.ensure_future(_deliver(svc, once.id, _START + 10))
    from kiro_crew.testing.wait import async_wait_until

    await async_wait_until(lambda: runs)
    history = svc.get_history()
    with (
        patch.object(history, "append", return_value=False),
        patch.object(history, "file_run_sync", return_value=False),
    ):
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await svc.run_delivered(once.id, _START + 5, "exec-0")
        gate.set()
        await run
        await async_wait_until(lambda: once.id not in svc._claims)
    held = CronService(base_dir=tmp_path).get_job(once.id)
    assert held is not None and held.removal_held, "the merge's hold is not on the job"
    _hard_exit(svc)
    await svc.stop()
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        assert reborn.get_job(once.id) is None
        assert runs == [once.id]
    finally:
        await reborn.stop()


# ── A held retry in its failure backoff ──


@pytest.mark.asyncio
async def test_a_held_retry_in_its_backoff_is_withheld_by_its_take(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The take decides under the store lock, so a listing read before the backoff began
    # does not run it: the entry stays, its claim with it.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        entry = svc._delivery_queue[once.id]
        other = CronService(base_dir=tmp_path)
        with other._file_lock():
            other._sync_for_write()
            stored = other.get_job(once.id)
            assert stored is not None
            stored.consecutive_failures, stored.last_run_ts = 8, clock.time()
            other._save()
        job, reason = await asyncio.to_thread(svc._take_queued_locked, once.id, entry, clock.time())
        assert (job, reason) == (None, "withheld")
        assert not any("note" in c for c in svc.get_job(once.id).delivery_claims)
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_retry_in_its_backoff_takes_no_store_lock_per_tick(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        listed = svc.get_job(once.id)
        assert listed is not None
        listed.consecutive_failures, listed.last_run_ts = 8, clock.time()
        with patch.object(CronService, "_start_one_queued") as start:
            await svc._start_queued_deliveries()
        start.assert_not_called()
    finally:
        await svc.stop()


# ── The outcome marker is written once ──


@pytest.mark.asyncio
async def test_an_outcome_marker_written_before_the_merge_is_not_written_again(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = cron_inflight.write_marker
    outcomes: list[object] = []

    def counted(*args: object, **kwargs: object) -> bool:
        if kwargs.get("outcome") is not None:
            outcomes.append(kwargs["outcome"])
        return real(*args, **kwargs)  # type: ignore[arg-type]

    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with (
            patch.object(svc.get_history(), "append", return_value=False),
            patch.object(cron_inflight, "write_marker", counted),
        ):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert len(outcomes) == 1
        assert len(cron_inflight.read_markers(svc._dir)) == 1
    finally:
        await svc.stop()


# ── Lanes on 89994f79 ──


@pytest.mark.asyncio
async def test_a_long_cron_identity_survives_the_store(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_cron_delivery import _REFUSED

    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    minutes = ",".join(str(m) for m in range(0, 60))
    expr = f"{minutes},{minutes},{minutes} * * * *"  # past the store's 512-character bound
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("busy", "m", cron_expr=expr, timezone="UTC")
        assert (await _deliver(svc, job.id, _START - 30, admission=_REFUSED)).result == "queued"
        (claim,) = CronService(base_dir=tmp_path).get_job(job.id).delivery_claims
        assert claim.get("schedule"), "the store dropped the queued claim's schedule"
    finally:
        await svc.stop()


@pytest.mark.parametrize("teardown", ["cancel", "reap"])
@pytest.mark.asyncio
async def test_cancelled_and_reaped_owed_rows_keep_the_runs_times(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, teardown: str
) -> None:
    from kiro_crew.testing.wait import async_wait_until

    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        clock.advance(40)  # the run starts 40 s after its occurrence
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            assert (await svc.run_delivered(job.id, _START, "exec-1")).result == "ran"
        await async_wait_until(lambda: runs)
        claim = svc._claims[job.id]
        with patch.object(svc.get_history(), "append", return_value=False):
            if teardown == "cancel":
                assert await svc.cancel(job.id)
            else:
                await svc._force_reap(job.id, 10_000.0, 1, claim=claim)
        (entry,) = CronService(base_dir=tmp_path).get_job(job.id).delivery_claims
        assert entry.get("started_at", 0) >= _START + 40, entry
    finally:
        gate.set()
        await svc.stop()
