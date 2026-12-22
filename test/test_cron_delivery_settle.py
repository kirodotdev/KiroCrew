"""Delivered schedules: how a decided delivery's claim and queue entry are settled.

Each test below fails if the guard it names is removed. The helpers and fixtures are
``test_cron_delivery``'s.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_cron_delivery import (
    _ADMITTED,
    _MINUTE,
    _REFUSED,
    _START,
    _deliver,
    _entered,
    _every_job,
    _held_on_job,
    _retire_real_timer,
    _rows,
    _service,
    _tick,
)

import kiro_crew.cron as cron_mod
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.execution import apply_run_record
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.service import delivery as delivery_mod
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


@pytest.fixture
def delivery_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery_mod, "configured_dispatch", lambda: "delivery")


@pytest.mark.asyncio
async def test_a_hard_exit_between_a_delivered_runs_merge_and_its_row_files_how_it_came_out(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    # The merge landed (its claim says so), so the job holds the run's outcome and the
    # row the next start files reads as the run did, not "Not run".
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)

    async def exit_first(self: CronService, *_a: object, **_kw: object) -> None:
        return None  # the process ends before the run settles its claim

    with (
        patch.object(svc.get_history(), "append", return_value=False),
        patch.object(CronService, "forget_delivered_claim", exit_first),
    ):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    assert runs == [job.id]
    await _tick(svc)  # the tick's pass leaves a claim whose row is not filed
    claims = svc.get_job(job.id).delivery_claims
    assert len(claims) == 1
    await svc.stop()

    reborn = await _service(tmp_path, runs)
    try:
        rows = await _rows(reborn, job.id)
        assert claims[0].get("merged") is True
        assert [(r["run_id"], r["status"]) for r in rows] == [(claims[0]["run"], "success")]
        assert "Not run" not in str(rows[0].get("summary"))
        assert reborn.get_job(job.id).delivery_claims == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_delivered_run_whose_row_append_failed_files_it_later_and_keeps_no_claim(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(svc.get_history(), "append", return_value=False):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        # The claim turned into the row it owes, with the run's own outcome: bounded
        # by the cap, and filed by a later pass.
        claims = svc.get_job(job.id).delivery_claims
        assert [(c.get("note") is not None, c.get("status")) for c in claims] == [(True, "success")]
    finally:
        await svc.stop()
    # Filed by the next process: the status lives in the store, not in this one.
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        rows = await _rows(reborn, job.id)
        assert [(r["run_id"], r["status"]) for r in rows] == [(claims[0]["run"], "success")]
        assert reborn.get_job(job.id).delivery_claims == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_settled_runs_claim_whose_own_drop_failed_goes_on_the_next_tick(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(CronService, "_settle_claim_locked", side_effect=OSError("disk")):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        assert len(svc.get_job(job.id).delivery_claims) == 1
        await _tick(svc)
        assert svc.get_job(job.id).delivery_claims == []
    finally:
        await svc.stop()


def _quiet_on_job(runs: list[str]):  # type: ignore[no-untyped-def]
    async def on_job(job: CronJob) -> None:
        job.quiet_run = True  # a quiet run that ends well files no row
        runs.append(job.id)

    return on_job


@pytest.mark.asyncio
async def test_a_quiet_runs_claim_whose_drop_hit_a_busy_store_files_no_cut_row(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = CronService(base_dir=tmp_path, on_job=_quiet_on_job(runs))
    await svc.start()
    await _retire_real_timer(svc)
    job = await _every_job(svc)
    real = CronService._settle_claim_locked
    fail = [True]

    def busy_once(self: CronService, *args: object) -> None:
        if fail[0]:
            fail[0] = False
            raise CronStoreBusy("lock spin timed out")
        real(self, *args)  # type: ignore[arg-type]

    with patch.object(CronService, "_settle_claim_locked", busy_once):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        # No row will ever say this run ended: the retry must not wait for one.
        await _tick(svc)
    assert runs == [job.id]
    assert svc.get_job(job.id).delivery_claims == []
    await svc.stop()
    reborn = CronService(base_dir=tmp_path, on_job=_quiet_on_job(runs))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert await _rows(reborn, job.id) == [], "a quiet run that succeeded filed as cut"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_claim_settle_retried_by_the_tick_saves_nothing_over_a_removed_store(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(CronService, "_settle_claim_locked", side_effect=OSError("disk")):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        assert svc.get_job(job.id).delivery_claims
        aside = svc._path.with_name("crons.json.aside")
        svc._path.rename(aside)  # rename-ok: the operator's own move; no handle is open
        await _tick(svc)
        assert not svc._path.exists(), "the tick saved cached jobs over the removal"
    finally:
        await svc.stop()


@pytest.mark.parametrize("history_on", [True, False], ids=["history_on", "history_off"])
@pytest.mark.asyncio
async def test_a_cancelled_delivered_run_leaves_no_claim_behind(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, history_on: bool
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    svc.get_history()._enabled = history_on
    try:
        job = await _every_job(svc)
        answer = await asyncio.wait_for(svc.run_delivered(job.id, _START, "exec-1"), 30)
        assert answer.result == "ran"
        await async_wait_until(lambda: runs)
        assert await svc.cancel(job.id)
        # The Cancel settles the claim itself: no merge does, and no tick is needed.
        assert svc.get_job(job.id).delivery_claims == []
        if history_on:
            assert [r["status"] for r in await _rows(svc, job.id)] == ["cancelled"]
    finally:
        gate.set()
        await svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])
async def test_a_held_retry_of_a_one_shot_edited_into_a_schedule_does_not_run(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, restart: bool
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    held[0] = False
    if restart:
        # The held claim carries the schedule its run fired for, so the next start's
        # retry still sees the edit.
        svc._delivery_queue.clear()
        await svc.stop()
        CronService(base_dir=tmp_path).update_job(once.id, every_secs=86400)
        svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
        await svc.start()
        await _retire_real_timer(svc)
    try:
        if not restart:
            await svc.update_job_async(once.id, every_secs=86400)
        assert svc.get_job(once.id).schedule.kind == "every"
        await _tick(svc)
        assert runs == []
        assert once.id not in svc._delivery_queue
        assert svc.get_job(once.id).delivery_claims == []
        # Its own row, under the retry's token: the held run's row is a separate one.
        summaries = [str(r.get("summary")) for r in await _rows(svc, once.id)]
        assert any("schedule was changed" in s for s in summaries), summaries
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_newer_delivery_answered_running_retires_the_queued_older_one(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        assert svc.trigger_run(job.id)  # a manual run takes the job
        await async_wait_until(lambda: runs)
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            answer = await svc.run_delivered(job.id, _START + 5 * _MINUTE, "exec-2")
        assert answer.result == "running"
        assert job.id not in svc._delivery_queue
        gate.set()
        await _tick(svc)
        assert runs == [job.id], "the superseded occurrence ran after the newer one"
        assert svc.get_job(job.id).delivery_claims == []
        assert [r["trigger"] for r in await _rows(svc, job.id)].count("delivered") == 2
    finally:
        gate.set()
        await svc.stop()


@pytest.mark.asyncio
async def test_a_redelivery_of_a_queued_delivery_whose_job_was_removed_is_skipped(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        await svc.remove_job_async(job.id, actor="owner", source="test")
        answer = await _deliver(svc, job.id, _START, "exec-2", admission=_REFUSED)
        assert (answer.result, answer.reason) == ("skipped", "removed")
        assert job.id not in svc._delivery_queue
    finally:
        await svc.stop()


# ── Guards behind run-once, a durable 202 and nothing lost ──


@pytest.mark.asyncio
async def test_a_superseded_queued_delivery_never_runs_after_the_newer_one(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        clock.advance(5 * _MINUTE)
        assert (await _deliver(svc, job.id, _START + 5 * _MINUTE, "exec-2")).result == "ran"
        await _tick(svc)
        await _tick(svc)
        assert runs == [job.id], "the superseded occurrence ran after its row said it did not"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_retry_whose_take_save_fails_runs_on_the_next_tick(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        held[0] = False
        real_save = CronService._save
        fail = [True]

        def save_fails_once(self: CronService) -> None:
            if fail[0]:
                fail[0] = False
                raise OSError("disk full")
            real_save(self)

        # The save inside the take fails: the claims in memory must be put back, or
        # the next take reads the renamed token as replaced and drops the retry.
        with patch.object(CronService, "_save", save_fails_once):
            await _tick(svc)
        assert runs == []
        await _tick(svc)
        assert runs == [once.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_retry_requeued_at_start_keeps_its_exemption_and_a_token_of_its_own(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    old = svc.get_job(once.id).delivery_claims[0]["run"]
    await svc.stop()
    clock.advance(2 * 3600)  # restarted two hours later, past the lateness window
    held[0] = False
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        entry = reborn._delivery_queue[once.id]
        assert (entry.held, entry.replaces) == (True, old)
        assert entry.run != old, "the retry's row would read as the held run's"
        await _tick(reborn)
        assert runs == [once.id]
        assert [r["run_id"] for r in await _rows(reborn, once.id)][0] == entry.run
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_restart_hold_committed_during_the_admission_check_answers_retry(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)

        def hold_then_admit() -> object:
            svc._claims_held = True  # the restart gate commits while no run is claimed
            return _ADMITTED

        with patch("kiro_crew.cron.admission_check", side_effect=hold_then_admit):
            answer = await svc.run_delivered(job.id, _START, "exec-1")
        assert (answer.result, list(svc._claims)) == ("retry", [])
        assert svc.get_job(job.id).last_delivered_occurrence == 0.0
    finally:
        svc._claims_held = False
        await svc.stop()


@pytest.mark.asyncio
async def test_a_manual_claim_between_the_idle_check_and_the_drain_is_left_alone(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        real_idle = CronService._idle_for_queue
        manual: list[object] = []
        loop = asyncio.get_running_loop()

        def idle(self: CronService, job_id: str, entry: object) -> bool:
            ok = real_idle(self, job_id, entry)  # type: ignore[arg-type]
            if ok:
                # A manual run claims the job in the loop step before the drain's task.
                loop.call_soon(lambda: manual.append(self._claim_run(job_id, "manual")))
            return ok

        with patch.object(CronService, "_idle_for_queue", idle):
            with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
                await svc._on_timer()
        assert svc._claims.get(job.id) is manual[0], "the drain replaced a live manual claim"
        assert job.id in svc._delivery_queue
        svc._runs.release(job.id, manual[0])  # type: ignore[arg-type]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_claim_whose_marker_the_breaker_keeps_is_left_for_it_at_start(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    claims = list(svc.get_job(job.id).delivery_claims)
    await svc.stop()
    reborn = CronService(base_dir=tmp_path)
    marker = SimpleNamespace(run_token=claims[0]["run"], job_id=job.id)
    with patch("kiro_crew.cron_inflight.read_markers", return_value=[marker]):
        assert await asyncio.to_thread(reborn._settle_cut_deliveries) == (True, [])
    assert reborn.get_job(job.id).delivery_claims == claims, "a cut row beside the breaker's"
    with patch("kiro_crew.cron_inflight.read_markers", side_effect=OSError("io")):
        # Unlistable markers: no claim is decided, and the pass is retried.
        assert await asyncio.to_thread(reborn._settle_cut_deliveries) == (False, [])
    assert reborn.get_job(job.id).delivery_claims == claims


def test_the_merge_marks_only_the_held_runs_claim_never_a_row_owed() -> None:
    stored = CronJob(id="j", name="n", message="m", schedule=CronSchedule(kind="at", at_ts=1.0))
    row = {"run": "t", "occurrence": 1.0, "delivery_id": "", "at": 1.0, "note": "n"}
    stored.delivery_claims = [row, {"run": "t", "occurrence": 1.0, "delivery_id": "", "at": 1.0}]
    run = CronJob(id="j", name="n", message="m", schedule=CronSchedule(kind="at", at_ts=1.0))
    run.delivery_run, run.run_never_started = "t", True
    apply_run_record(stored, run)
    assert [c.get("held") for c in stored.delivery_claims] == [None, True]


@pytest.mark.asyncio
async def test_a_stop_cut_during_a_delivery_write_still_cancels_runs_and_flushes(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    other = await _every_job(svc)
    job = await _every_job(svc)
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        assert (await svc.run_delivered(other.id, _START, "exec-o")).result == "ran"
    other_run = svc._claims[other.id].task
    assert other_run is not None
    real = CronService._record_delivery_locked
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), asyncio.Event()

    def slow(self: CronService, *args: object) -> object:
        loop.call_soon_threadsafe(entered.set)
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=30)
        return real(self, *args)  # type: ignore[arg-type]

    flushed: list[bool] = []
    try:
        with (
            patch.object(CronService, "_record_delivery_locked", slow),
            patch.object(
                CronService, "_flush_held_run_records", lambda s, *_a: flushed.append(True)
            ),
            patch("kiro_crew.cron.admission_check", return_value=_ADMITTED),
        ):
            pending = asyncio.ensure_future(svc.run_delivered(job.id, _START, "exec-1"))
            await _entered(entered, pending)
            svc._pending_removals.add("gone")  # a removal the store lock deferred
            stopping = asyncio.ensure_future(svc.stop())
            # stop() clears the timer task and goes straight to the delivery wait.
            await async_wait_until(lambda: not svc._running and svc._timer_task is None)
            assert not stopping.done()
            stopping.cancel()  # what a caller's bound does (stop_cron_before_restart)
            with pytest.raises(asyncio.CancelledError):
                await stopping  # the cut goes on to the caller, so its bound holds
            await async_wait_until(lambda: other_run.done())
            assert other_run.cancelled() or other_run.done()
            assert flushed
            release.set()
            # The decision itself is shielded from the cut and still answers.
            assert (await pending).result in ("queued", "missed")
    finally:
        svc._pending_removals.discard("gone")
        release.set()
        gate.set()


# ── Lanes on 1fc9731d ──


@pytest.mark.asyncio
async def test_a_consumed_delivered_one_shot_keeps_its_marker_until_its_row(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._merge_job_result
    seen: list[set[str | None]] = []

    def watch(self: CronService, job: CronJob) -> None:
        # The merge deletes the one-shot and its claim: the marker is all a next start
        # could file the run from until its row is written.
        seen.append({m.run_token for m in cron_inflight.read_markers(self._dir)})
        real(self, job)

    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with patch.object(CronService, "_merge_job_result", watch):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert svc.get_job(once.id) is None
        assert len(seen) == 1 and len(seen[0]) == 1, seen
        assert cron_inflight.read_markers(svc._dir) == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_redelivery_of_a_queued_occurrence_another_process_removed_is_skipped(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        # The CLI removes it; this gateway has not read the store since.
        other = CronService(base_dir=tmp_path)
        assert await other.remove_job_async(job.id, actor="cli", source="test")
        assert svc.get_job(job.id) is not None
        answer = await _deliver(svc, job.id, _START, "exec-2", admission=_REFUSED)
        assert (answer.result, answer.reason) == ("skipped", "removed")
        assert job.id not in svc._delivery_queue
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_newer_delivery_of_a_job_another_process_removed_drops_the_queued_one(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        other = CronService(base_dir=tmp_path)
        assert await other.remove_job_async(job.id, actor="cli", source="test")
        answer = await _deliver(svc, job.id, _START + 5 * _MINUTE, "exec-2")
        assert (answer.result, answer.reason) == ("skipped", "removed")
        assert job.id not in svc._delivery_queue
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_paused_held_retry_takes_no_store_lock_per_tick(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        svc.enable_job(once.id, False)
        held[0] = False
        with patch.object(CronService, "_take_queued_locked", side_effect=AssertionError):
            await _tick(svc)
        assert runs == []
        assert once.id in svc._delivery_queue
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_retry_paused_by_another_process_mid_tick_still_waits(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        held[0] = False

        def pause_then_admit() -> object:
            # Another process pauses it after this tick read the store.
            CronService(base_dir=tmp_path).enable_job(once.id, False)
            return _ADMITTED

        with patch("kiro_crew.cron.admission_check", side_effect=pause_then_admit):
            await svc._on_timer()
        assert runs == []
        assert once.id in svc._delivery_queue
        assert [c.get("held") for c in svc.get_job(once.id).delivery_claims] == [True]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_launched_queued_delivery_is_never_started_again_from_its_entry(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)

    async def not_yet(self: CronService, *_a: object, **_kw: object) -> None:
        return None  # the run ended; its claim is not settled yet

    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        with patch.object(CronService, "forget_delivered_claim", not_yet):
            await _tick(svc)
            await _tick(svc)  # a tick between the run's end and its claim settle
        assert runs == [job.id], "the queued delivery ran twice"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_superseded_held_retry_files_its_row_under_its_own_token(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        retry = svc._delivery_queue[once.id]
        # The owner moves the one-shot (no update does; a writer of the store can); its
        # new occurrence is delivered.
        other = CronService(base_dir=tmp_path)
        with other._file_lock():
            other._sync_for_write()
            moved = other.get_job(once.id)
            assert moved is not None
            moved.schedule = CronSchedule(kind="at", at_ts=_START + 60)
            other._save()
        clock.advance(60)
        held[0] = False
        assert (await _deliver(svc, once.id, _START + 60, "exec-2")).result == "ran"
        rows = {r["run_id"]: r for r in await _rows(svc, once.id)}
        assert retry.run in rows, "the retry's 'not run' row read as the held run's"
        assert "newer occurrence" in str(rows[retry.run].get("summary"))
    finally:
        await svc.stop()


# ── Lanes on 1033f020 and break-it r8 ──


@pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])
@pytest.mark.asyncio
async def test_a_queued_one_shot_edited_into_a_recurring_schedule_does_not_run(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, restart: bool
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10, admission=_REFUSED)).result == "queued"
    await svc.update_job_async(once.id, every_secs=86400)
    if restart:
        await svc.stop()
        svc = await _service(tmp_path, runs)
    try:
        await _tick(svc)
        assert runs == [], "the daily schedule ran for the old one-shot's occurrence"
        summaries = [str(r.get("summary")) for r in await _rows(svc, once.id)]
        assert any("schedule was changed" in s for s in summaries), summaries
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_consumed_one_shot_whose_row_append_failed_keeps_its_marker(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with patch.object(svc.get_history(), "append", return_value=False):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert svc.get_job(once.id) is None
        # The merge deleted the job and its claim: the marker is what files the run.
        assert len(cron_inflight.read_markers(svc._dir)) == 1
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_consumable_one_shot_leaves_no_marker_to_file_it_as_interrupted(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight
    from kiro_crew.cron_service.service import run_execution as rx

    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    real_clear = rx._clear_run_marker
    calls = [0]

    async def clear_first_only(*a: object) -> None:
        calls[0] += 1
        if calls[0] == 1:
            await real_clear(*a)  # type: ignore[arg-type]
        # any later clear: the process died before it

    with (
        patch.object(rx, "_clear_run_marker", clear_first_only),
        patch.object(svc.get_history(), "append", return_value=False),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    # Held, so not consumed: no marker is written back for a breaker to file.
    assert cron_inflight.read_markers(svc._dir) == []
    svc._delivery_queue.clear()  # a hard exit keeps no in-memory queue
    await svc.stop()
    held[0] = False
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        await _tick(reborn)
        assert runs == [once.id]
        interrupted = [
            r for r in await _rows(reborn, once.id) if "Interrupted" in str(r.get("summary"))
        ]
        assert interrupted == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_cancel_whose_append_failed_owes_its_row_and_keeps_no_run_claim(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    try:
        job = await _every_job(svc)
        answer = await asyncio.wait_for(svc.run_delivered(job.id, _START, "exec-1"), 30)
        assert answer.result == "ran"
        run = svc._claims[job.id].marker_run
        await async_wait_until(lambda: runs)
        with patch.object(svc.get_history(), "append", return_value=False):
            assert await svc.cancel(job.id)
        # The run claim turned into a bounded row owed, as the run path's does.
        assert [c.get("note") is not None for c in svc.get_job(job.id).delivery_claims] == [True]
        await _tick(svc)
        assert svc.get_job(job.id).delivery_claims == []
        assert [(r["run_id"], r["status"]) for r in await _rows(svc, job.id)] == [
            (run, "cancelled")
        ]
    finally:
        gate.set()
        await svc.stop()


@pytest.mark.parametrize(
    "history", ["on", "off", "append_fails"], ids=["history_on", "history_off", "append_fails"]
)
@pytest.mark.asyncio
async def test_a_reaped_delivered_run_settles_its_claim(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, history: str
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    svc.get_history()._enabled = history != "off"
    try:
        job = await _every_job(svc)
        answer = await asyncio.wait_for(svc.run_delivered(job.id, _START, "exec-1"), 30)
        assert answer.result == "ran"
        await async_wait_until(lambda: runs)
        claim = svc._claims[job.id]
        if history == "append_fails":
            with patch.object(svc.get_history(), "append", return_value=False):
                await svc._force_reap(job.id, 10_000.0, 1, claim=claim)
            claims = svc.get_job(job.id).delivery_claims
            assert [(c.get("note") is not None, c.get("status")) for c in claims] == [
                (True, "timeout")
            ]
        else:
            await svc._force_reap(job.id, 10_000.0, 1, claim=claim)
            assert svc.get_job(job.id).delivery_claims == []
    finally:
        gate.set()
        await svc.stop()


@pytest.mark.asyncio
async def test_a_quiet_runs_unsettled_claim_is_settled_by_a_graceful_stop(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = CronService(base_dir=tmp_path, on_job=_quiet_on_job(runs))
    await svc.start()
    await _retire_real_timer(svc)
    job = await _every_job(svc)
    with patch.object(CronService, "_settle_claim_locked", side_effect=CronStoreBusy("spin")):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    await svc.stop()  # before any tick retried the settle
    reborn = CronService(base_dir=tmp_path, on_job=_quiet_on_job(runs))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert await _rows(reborn, job.id) == [], "a quiet run that succeeded filed as cut"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_queued_redelivery_answers_retry_on_a_busy_store_and_skips_a_pending_removal(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        with patch.object(CronService, "_queued_claim_stored", side_effect=CronStoreBusy("spin")):
            answer = await _deliver(svc, job.id, _START, "exec-2", admission=_REFUSED)
        assert (answer.result, answer.status) == ("retry", 503)
        assert job.id in svc._delivery_queue
        svc._pending_removals.add(job.id)
        answer = await _deliver(svc, job.id, _START, "exec-3", admission=_REFUSED)
        assert answer.result != "queued"
        assert job.id not in svc._delivery_queue
    finally:
        svc._pending_removals.discard(job.id)
        await svc.stop()


def test_filing_a_row_completes_an_append_that_reached_only_the_job_file(tmp_path: Path) -> None:
    import json

    from kiro_crew.atomic_write import append_line
    from kiro_crew.cron_history import CronHistoryStore, CronRunRecord

    history = CronHistoryStore(tmp_path / "history")
    row = CronRunRecord(run_id="r1", job_id="j", job_name="n", status="success")
    # What an append that failed on the index leaves.
    append_line(history._job_path("j"), json.dumps(row.to_dict(include_trace=True)))
    assert history.has_run_sync("j", "r1")
    assert history.file_run_sync(row)
    index = [json.loads(line) for line in history._index_path.read_text().splitlines()]
    assert [r["run_id"] for r in index] == ["r1"]
    assert history.file_run_sync(row)  # filed once: nothing written twice
    assert len(history._index_path.read_text().splitlines()) == 1
    job_rows = history._job_path("j").read_text().splitlines()
    assert len(job_rows) == 1


@pytest.mark.asyncio
async def test_an_owed_rows_note_is_cut_in_the_store(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(CronService, "_launch_delivered", lambda *_a: None):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        run = svc.get_job(job.id).delivery_claims[0]["run"]
        svc._runs.release(job.id, svc._claims[job.id])
        long_note = "x" * (delivery_mod.OWED_NOTE_MAX_CHARS * 3)
        await asyncio.to_thread(svc._settle_claim_locked, job.id, run, ("success", long_note))
        (entry,) = CronService(base_dir=tmp_path).get_job(job.id).delivery_claims
        assert len(entry["note"]) == delivery_mod.OWED_NOTE_MAX_CHARS
        # Cut by the writer, not only by the next load: the file itself stays bounded.
        assert long_note not in svc._path.read_text(encoding="utf-8")
    finally:
        await svc.stop()


# ── Break-it r9 ──


async def _reborn_rows_and_alerts(
    tmp_path: Path, runs: list[str], job_id: str
) -> tuple[list[tuple[str, str, str]], list[str], CronJob | None]:
    """The next start after a hard exit: its rows for *job_id*, its alerts, the job."""
    from kiro_crew import cron_inflight

    alerts: list[str] = []
    with (
        patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: False),
        patch.object(CronService, "_alert_interrupt", lambda self, job, note: alerts.append(note)),
    ):
        reborn = await _service(tmp_path, runs)
        try:
            await _tick(reborn)
            rows = [
                (str(r["status"]), str(r.get("trigger")), str(r.get("summary")))
                for r in await _rows(reborn, job_id)
            ]
            return rows, alerts, reborn.get_job(job_id)
        finally:
            await reborn.stop()


@pytest.mark.parametrize("ticks", [True, False], ids=["filed_in_process", "filed_next_start"])
@pytest.mark.asyncio
async def test_a_consumed_one_shot_whose_append_failed_is_filed_with_its_real_outcome(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, ticks: bool
) -> None:
    from kiro_crew import cron_inflight

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(svc.get_history(), "append", return_value=False):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    assert svc.get_job(once.id) is None
    if ticks:
        await _tick(svc)  # the marker's row is filed while the process lives
        assert [r["status"] for r in await _rows(svc, once.id)] == ["success"]
        assert cron_inflight.read_markers(svc._dir) == []
        await svc.stop()
    else:
        svc._owed_marker_rows.clear()  # a hard exit keeps nothing in memory
        await svc.stop()
    rows, alerts, _job = await _reborn_rows_and_alerts(tmp_path, runs, once.id)
    assert [(status, trigger) for status, trigger, _ in rows] == [("success", "delivered")]
    assert alerts == [], "the owner was told a run that succeeded was interrupted"


@pytest.mark.asyncio
async def test_a_consumed_one_shot_whose_merge_and_append_failed_is_never_parked(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        patch.object(svc.get_history(), "append", return_value=False),
        patch.object(CronService, "_merge_job_result", side_effect=CronStoreBusy("spin")),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    from kiro_crew import cron_inflight

    # The job is still there and its claim owes the row: no marker is kept for it.
    assert cron_inflight.read_markers(svc._dir) == []
    # A hard exit: nothing in memory survives.
    svc._pending_removals.clear()
    svc._held_run_records.clear()
    svc._unsettled_claims.clear()
    svc._owed_marker_rows.clear()
    await svc.stop()
    rows, alerts, job = await _reborn_rows_and_alerts(tmp_path, runs, once.id)
    assert job is None or not job.auto_paused, "a one-shot that succeeded was paused"
    assert not any("Interrupted" in summary for _, _, summary in rows), rows
    assert [status for status, _, _ in rows] == ["success"]
    assert alerts == []


@pytest.mark.parametrize("edit", ["at_ts", "every_secs", "cron_expr", "timezone"])
@pytest.mark.asyncio
async def test_a_queued_delivery_whose_schedule_was_edited_within_its_kind_does_not_run(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, edit: str
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        if edit == "at_ts":
            job = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
            clock.advance(20)
            occurrence = _START + 10
            change: dict[str, object] = {"at_ts": _START + 7 * 86400}
        elif edit == "every_secs":
            job = await _every_job(svc)
            occurrence, change = _START, {"every_secs": 7 * 86400}
        else:
            job = await svc.add_job_async("cron", "m", cron_expr="0 * * * *", timezone="UTC")
            occurrence = _START - 30  # 10:00 UTC
            change = (
                {"cron_expr": "0 9 * * *"}
                if edit == "cron_expr"
                else {"timezone": "America/Los_Angeles"}
            )
        assert (await _deliver(svc, job.id, occurrence, admission=_REFUSED)).result == "queued"
        if edit == "at_ts":
            # No update moves a one-shot; a writer of the store can (a hand edit, an
            # app that rewrites its job).
            other = CronService(base_dir=tmp_path)
            with other._file_lock():
                other._sync_for_write()
                moved = other.get_job(job.id)
                assert moved is not None
                moved.schedule = CronSchedule(kind="at", at_ts=float(change["at_ts"]))  # type: ignore[arg-type]
                other._save()
        else:
            await svc.update_job_async(job.id, **change)
        await _tick(svc)
        assert runs == [], f"the old occurrence ran under the edited schedule ({edit})"
        summaries = [str(r.get("summary")) for r in await _rows(svc, job.id)]
        assert any("schedule was changed" in s for s in summaries), summaries
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_delivery_queued_as_the_service_stops_keeps_its_schedule_across_the_restart(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._record_delivery_locked

    def then_stop(self: CronService, *args: object) -> object:
        decided = real(self, *args)  # type: ignore[arg-type]
        self._running = False
        return decided

    job = await _every_job(svc)
    with patch.object(CronService, "_record_delivery_locked", then_stop):
        assert (await _deliver(svc, job.id, _START)).reason == "stopping"
    svc._running = True
    await svc.stop()
    CronService(base_dir=tmp_path).update_job(job.id, every_secs=7 * 86400)
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        assert runs == [], "the remark lost the schedule it was accepted for"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_drain_stopped_mid_write_keeps_the_schedule_on_its_remark(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._take_queued_locked

    def stop_during(self: CronService, *args: object) -> object:
        taken = real(self, *args)  # type: ignore[arg-type]
        self._running = False
        return taken

    job = await _every_job(svc)
    assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
    with patch.object(CronService, "_take_queued_locked", stop_during):
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await svc._start_queued_deliveries()
    svc._running = True
    await svc.stop()
    CronService(base_dir=tmp_path).update_job(job.id, every_secs=7 * 86400)
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        assert runs == [], "the drain's remark lost the schedule it was accepted for"
    finally:
        await reborn.stop()


def test_filing_a_row_trims_the_job_file_and_the_index(tmp_path: Path) -> None:
    from kiro_crew.cron_history import CronHistoryStore, CronRunRecord

    history = CronHistoryStore(tmp_path / "history")
    history._max_records_per_job, history._max_index_records = 3, 4
    for n in range(6):
        assert history.file_run_sync(CronRunRecord(run_id=f"r{n}", job_id="j", status="success"))
    assert len(history._job_path("j").read_text().splitlines()) == 3
    assert len(history._index_path.read_text().splitlines()) == 4


@pytest.mark.asyncio
async def test_the_start_pass_completes_the_index_of_a_run_whose_append_reached_only_its_job_file(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    import json

    from kiro_crew.atomic_write import append_line
    from kiro_crew.cron_history import CronRunRecord

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    run = svc.get_job(job.id).delivery_claims[0]["run"]
    history = svc.get_history()
    row = CronRunRecord(run_id=run, job_id=job.id, job_name=job.name, status="success")
    # The run's append wrote its job file, failed on the index, then a hard exit.
    append_line(history._job_path(job.id), json.dumps(row.to_dict(include_trace=True)))
    await svc.stop()
    reborn = await _service(tmp_path, runs)
    try:
        listed, _total = await reborn.get_history().get_all_history(0, 50)
        assert run in [r["run_id"] for r in listed], "the owner's history misses the run"
        assert reborn.get_job(job.id).delivery_claims == []
    finally:
        await reborn.stop()


# ── Break-it r10 ──


async def _consumed_with_failed_append(
    svc: CronService, clock: ManualClock, merge_busy: bool = False
) -> CronJob:
    """A delivered one-shot that ran, whose row's append failed (and its merge, if *merge_busy*)."""
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    busy = patch.object(CronService, "_merge_job_result", side_effect=CronStoreBusy("spin"))
    with (
        patch.object(svc.get_history(), "append", return_value=False),
        busy if merge_busy else contextlib.nullcontext(),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    return once


@pytest.mark.parametrize("drain", ["files", "refused", "raises"])
@pytest.mark.asyncio
async def test_a_consumed_one_shot_whose_merge_was_busy_files_its_owed_row_before_its_removal(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, drain: str
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
        job = svc.get_job(once.id)
        assert job is not None and [c.get("status") for c in job.delivery_claims] == ["success"]
        assert once.id in svc._pending_removals
        refusal = (
            contextlib.nullcontext()
            if drain == "files"
            else patch.object(
                svc.get_history(),
                "file_run_sync",
                **({"return_value": False} if drain == "refused" else {"side_effect": ValueError}),
            )
        )
        with refusal:
            # The drain alone, no loop pass after it: what files the row is the drain.
            await asyncio.to_thread(svc._tick_scan_locked)
        if drain == "files":
            assert svc.get_job(once.id) is None
            assert [r["status"] for r in await _rows(svc, once.id)] == ["success"]
            return
        # History refuses when the drain would delete the job: the job stays, paused
        # on disk, its claim the row's durable copy, its removal still pending.
        assert await _rows(svc, once.id) == []
        on_disk = CronService(base_dir=tmp_path).get_job(once.id)
        assert on_disk is not None and on_disk.user_paused and not on_disk.enabled
        assert [c.get("status") for c in on_disk.delivery_claims] == ["success"]
        assert once.id in svc._pending_removals
        await _tick(svc)
        assert svc.get_job(once.id) is None
        rows = await _rows(svc, once.id)
        assert [(r["status"], r["trigger"]) for r in rows] == [("success", "delivered")]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_removal_s_row_survives_a_hard_exit_and_the_one_shot_never_runs_again(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
    with patch.object(svc.get_history(), "file_run_sync", return_value=False):
        await asyncio.to_thread(svc._tick_scan_locked)
    # A hard exit: nothing in memory survives.
    svc._pending_removals.clear()
    svc._held_run_records.clear()
    svc._unsettled_claims.clear()
    svc._owed_marker_rows.clear()
    await svc.stop()
    with patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: False):
        reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        rows = [(r["status"], r["trigger"]) for r in await _rows(reborn, once.id)]
        assert rows == [("success", "delivered")], "the held row went with the exit"
        for occurrence in (_START + 10, _START + 15):
            again = await _deliver(reborn, once.id, occurrence, f"exec-{occurrence}")
            assert again.result != "ran"
        assert runs == [once.id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_kept_markers_row_that_does_not_file_on_the_tick_keeps_its_marker(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock)
        assert svc.get_job(once.id) is None
        with patch.object(svc.get_history(), "file_run_sync", return_value=False):
            await _tick(svc)
        assert len(cron_inflight.read_markers(svc._dir)) == 1
        assert len(svc._owed_marker_rows) == 1
        await _tick(svc)
        assert [r["status"] for r in await _rows(svc, once.id)] == ["success"]
        assert cron_inflight.read_markers(svc._dir) == []
        assert svc._owed_marker_rows == {}
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_kept_markers_row_that_history_takes_back_before_stop_is_filed_by_stop(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await _consumed_with_failed_append(svc, clock)
    assert len(cron_inflight.read_markers(svc._dir)) == 1
    await svc.stop()  # no tick in between
    assert [r["status"] for r in await _rows(svc, once.id)] == ["success"]
    assert cron_inflight.read_markers(svc._dir) == []


@pytest.mark.asyncio
async def test_an_outcome_marker_whose_row_does_not_file_at_start_is_kept_for_the_next(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight
    from kiro_crew.cron_history import CronHistoryStore

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await _consumed_with_failed_append(svc, clock)
    svc._owed_marker_rows.clear()  # a hard exit keeps nothing in memory
    await svc.stop()
    with patch.object(CronHistoryStore, "file_run_sync", return_value=False):
        reborn = await _service(tmp_path, runs)
        await reborn.stop()
    assert len(cron_inflight.read_markers(tmp_path)) == 1, "the only record of the run went"
    rows, alerts, _job = await _reborn_rows_and_alerts(tmp_path, runs, once.id)
    assert [status for status, _, _ in rows] == ["success"]
    assert alerts == []


@pytest.mark.asyncio
async def test_an_outcome_rewrite_that_does_not_land_leaves_no_marker_to_read_as_interrupted(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from kiro_crew import cron_inflight

    real = cron_inflight.write_marker

    def full_disk_for_the_outcome(*a: object, **kw: object) -> bool:
        return False if kw.get("outcome") is not None else real(*a, **kw)  # type: ignore[arg-type]

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    with patch.object(cron_inflight, "write_marker", full_disk_for_the_outcome):
        once = await _consumed_with_failed_append(svc, clock)
    assert cron_inflight.read_markers(svc._dir) == []
    # The consume is held on the job, whose claim owes the row: a hard exit loses nothing.
    svc._pending_removals.clear()
    svc._owed_marker_rows.clear()
    await svc.stop()
    rows, alerts, job = await _reborn_rows_and_alerts(tmp_path, runs, once.id)
    assert [status for status, _, _ in rows] == ["success"]
    assert alerts == [], "a run that succeeded was told as interrupted"
    assert job is None or job.removal_held, "a one-shot that ran is due again"


@pytest.mark.asyncio
async def test_a_cut_run_whose_row_reached_only_its_job_file_is_indexed_by_the_breaker(
    tmp_path: Path, clock: ManualClock
) -> None:
    import json

    from kiro_crew import cron_inflight
    from kiro_crew.atomic_write import append_line
    from kiro_crew.cron_history import CronRunRecord

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    cron_inflight.write_marker(svc._dir, job.id, job.name, _START, run="cut", trigger="manual")
    row = CronRunRecord(run_id="cut", job_id=job.id, job_name=job.name, status="success")
    # The run's append wrote its job file, failed on the index, then a hard exit.
    append_line(svc.get_history()._job_path(job.id), json.dumps(row.to_dict(include_trace=True)))
    await svc.stop()
    with patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: False):
        reborn = await _service(tmp_path, runs)
    try:
        listed, _total = await reborn.get_history().get_all_history(0, 50)
        assert "cut" in [r["run_id"] for r in listed], "the owner's history misses the run"
        assert cron_inflight.read_markers(tmp_path) == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_held_one_shot_edited_while_its_run_is_in_flight_does_not_run_again(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    edits: list[str] = []
    hold = _held_on_job(runs, held)

    async def on_job(job: CronJob) -> None:
        if held[0] and not edits:
            # Another writer of the store moves the one-shot while this run is held.
            other = CronService(base_dir=tmp_path)
            with other._file_lock():
                other._sync_for_write()
                moved = other.get_job(job.id)
                assert moved is not None
                moved.schedule = CronSchedule(kind="at", at_ts=_START + 7 * 86400)
                other._save()
            edits.append(job.id)
        await hold(job)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert edits == [once.id]
        held[0] = False
        await _tick(svc)
        assert runs == [], "the held retry ran the occurrence the edit moved away"
        summaries = [str(r.get("summary")) for r in await _rows(svc, once.id)]
        assert any("schedule was changed" in s for s in summaries), summaries
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_an_interval_stored_as_a_float_and_saved_again_as_an_int_is_not_an_edit(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300.0)  # type: ignore[arg-type]
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        await svc.update_job_async(job.id, every_secs=300)
        await _tick(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


def test_an_outcome_is_cut_by_its_writer_and_a_bad_status_is_not_read(tmp_path: Path) -> None:
    import json

    from kiro_crew import cron_inflight

    long = cron_inflight.RunOutcome(status="success", summary="x" * 100_000)
    assert cron_inflight.write_marker(tmp_path, "j", "n", _START, run="r", outcome=long)
    (path,) = (m.path for m in cron_inflight.read_markers(tmp_path))
    written = json.loads(path.read_text())["outcome"]["summary"]
    assert len(written) == cron_inflight.OUTCOME_SUMMARY_MAX_CHARS
    assert cron_inflight._outcome_from({"status": "bogus"}) is None
    assert cron_inflight._outcome_from({"status": "success"}) is not None
