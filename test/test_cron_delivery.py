"""Schedules a cloud scheduler delivers: ``cron.dispatch = delivery``.

The invariant: in delivery mode every run maps to exactly one delivery of one
``(job_id, occurrence)``, and no run starts from the gateway's timer. Each test
below fails if the guard it names is removed.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kiro_crew.cron as cron_mod
from kiro_crew.config.service_sections import CronConfig
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.execution import apply_run_record
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.schedule import _TIMER_POLL_SECS
from kiro_crew.cron_service.service import delivery as delivery_mod
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")
_REFUSED = SimpleNamespace(admitted=False, reason="memory critical")
_START = datetime(2026, 12, 14, 10, 0, 30, tzinfo=timezone.utc).timestamp()
_MINUTE = 60.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


@pytest.fixture
def delivery_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery_mod, "configured_dispatch", lambda: "delivery")


async def _retire_real_timer(svc: CronService) -> None:
    """Make the test's own ``_on_timer()`` calls the only ticks."""
    svc._arm_timer = lambda: None  # type: ignore[method-assign]
    task, svc._timer_task = svc._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _service(
    tmp_path: Path, runs: list[str], gate: asyncio.Event | None = None
) -> CronService:
    async def on_job(job: CronJob) -> None:
        runs.append(job.id)
        if gate is not None:
            await gate.wait()

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    return svc


async def _settle(svc: CronService) -> None:
    for claim in list(svc._claims.values()):
        if claim.task is not None:
            await asyncio.wait_for(claim.task, timeout=30)


async def _tick(svc: CronService, admission: SimpleNamespace = _ADMITTED) -> None:
    with patch("kiro_crew.cron.admission_check", return_value=admission):
        await svc._on_timer()
    await _settle(svc)


async def _deliver(
    svc: CronService,
    job_id: str,
    occurrence: float,
    delivery_id: str = "exec-1",
    admission: SimpleNamespace = _ADMITTED,
) -> delivery_mod.DeliveryAnswer:
    with patch("kiro_crew.cron.admission_check", return_value=admission):
        answer = await svc.run_delivered(job_id, occurrence, delivery_id)
    await _settle(svc)
    return answer


async def _entered(event: asyncio.Event, producer: asyncio.Future[object]) -> None:
    """Wait, bounded, until *producer* reaches the patched write that sets *event*.

    Fails with the producer's own result when it ends first, instead of hanging.
    """
    waiter = asyncio.ensure_future(event.wait())
    done, _ = await asyncio.wait(
        {waiter, producer}, timeout=30, return_when=asyncio.FIRST_COMPLETED
    )
    if waiter in done:
        return
    waiter.cancel()
    outcome = producer.result() if producer.done() else "still running after 30 s"
    raise AssertionError(f"the producer never reached its write: {outcome!r}")


async def _rows(svc: CronService, job_id: str) -> list[dict[str, object]]:
    rows, _total = await svc.get_history().get_job_history(job_id)
    return rows


async def _every_job(svc: CronService, every: int = 300) -> CronJob:
    return await svc.add_job_async("tick", "m", every_secs=every)


# ── The invariant ──


@pytest.mark.asyncio
async def test_the_due_scan_launches_nothing_in_delivery_mode(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        await svc.add_job_async("once", "m", at_ts=_START + 5, strict_schedule=True)
        clock.advance(3600)  # both are long due
        await _tick(svc)
        await _tick(svc)
        assert runs == [], "the timer started a run in delivery mode"
        assert svc._effective_delay() == _TIMER_POLL_SECS, "a due job re-arms at zero delay"
        # The next run is still computed for the Schedules page.
        assert cron_mod.compute_next_run_ts(svc.get_job(job.id)) is not None
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_duplicate_occurrence_does_not_run_again(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        first = await _deliver(svc, job.id, _START, "exec-1")
        # A scheduler retry of the same occurrence carries a new execution id.
        again = await _deliver(svc, job.id, _START, "exec-2")
        assert (first.result, again.result) == ("ran", "already_ran")
        assert runs == [job.id]
        rows = await _rows(svc, job.id)
        assert [r["trigger"] for r in rows] == ["delivered"]
        # A fresh process reads the same decision from the store.
        assert CronService(base_dir=tmp_path).get_job(job.id).last_delivered_occurrence == _START
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_busy_store_answers_retry_and_records_nothing(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        real_lock = svc._file_lock

        def busy(*_a: object, **_k: object) -> object:
            raise CronStoreBusy("held by another writer")

        svc._file_lock = busy  # type: ignore[method-assign]
        answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.status) == ("retry", 503)
        assert runs == []
        svc._file_lock = real_lock  # type: ignore[method-assign]
        # Nothing was recorded, so the redelivery runs it.
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_failed_save_answers_retry_and_leaves_nothing_in_memory(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(CronService, "_save", side_effect=OSError("disk full")):
            answer = await _deliver(svc, job.id, _START)
        assert answer.result == "retry"
        assert svc.get_job(job.id).last_delivered_occurrence == 0.0
        assert svc.get_job(job.id).delivery_claims == []
        assert runs == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_crash_after_the_claim_leaves_a_cut_row(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    # The process dies after the locked write and before the run starts.
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    claims = svc.get_job(job.id).delivery_claims
    assert len(claims) == 1
    run = claims[0]["run"]
    await svc.stop()

    reborn = await _service(tmp_path, runs)
    try:
        rows = await _rows(reborn, job.id)
        assert [(r["run_id"], r["status"], r["trigger"]) for r in rows] == [
            (run, "cancelled", "delivered")
        ]
        assert reborn.get_job(job.id).delivery_claims == []
        # The occurrence stays decided: its redelivery does not run it.
        assert (await _deliver(reborn, job.id, _START)).result == "already_ran"
        assert runs == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_settled_run_leaves_no_claim_and_no_cut_row_at_the_next_start(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    assert (await _deliver(svc, job.id, _START)).result == "ran"
    assert svc.get_job(job.id).delivery_claims == []
    await svc.stop()
    reborn = await _service(tmp_path, runs)
    try:
        assert [r["status"] for r in await _rows(reborn, job.id)] == ["success"]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_timer_mode_refuses_deliveries(tmp_path: Path, clock: ManualClock) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.reason, answer.status) == ("skipped", "dispatch_timer", 200)
        assert runs == []
        assert svc.get_job(job.id).last_delivered_occurrence == 0.0
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_queued_delivery_starts_once_when_admission_opens(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        answer = await _deliver(svc, job.id, _START, admission=_REFUSED)
        assert (answer.result, answer.status) == ("queued", 202)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        await _tick(svc, _REFUSED)
        assert runs == []
        await _tick(svc)
        await _tick(svc)
        assert runs == [job.id]
        assert (await _deliver(svc, job.id, _START)).result == "already_ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


# ── Nearby inputs ──


@pytest.mark.asyncio
async def test_a_newer_delivery_replaces_a_queued_older_one(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        clock.advance(300)
        newer = _START + 300
        assert (await _deliver(svc, job.id, newer, admission=_REFUSED)).result == "queued"
        await _tick(svc)
        assert runs == [job.id]
        rows = {r["started_at"]: r["status"] for r in await _rows(svc, job.id)}
        assert rows[_START] == "cancelled"
        assert len(rows) == 2
        assert [c["occurrence"] for c in svc.get_job(job.id).delivery_claims] == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_an_older_occurrence_after_a_newer_one_is_missed_once(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        clock.advance(300)
        assert (await _deliver(svc, job.id, _START + 300)).result == "ran"
        older = await _deliver(svc, job.id, _START)
        assert (older.result, older.reason) == ("missed", "superseded")
        await _deliver(svc, job.id, _START)
        missed = [r for r in await _rows(svc, job.id) if r["status"] == "cancelled"]
        assert len(missed) == 1
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_delivery_past_the_lateness_window_is_missed_and_a_one_shot_stays_enabled(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(10 + delivery_mod.LATENESS_FLOOR_SECS + 1)
        answer = await _deliver(svc, once.id, _START + 10)
        assert (answer.result, answer.reason) == ("missed", "late")
        assert runs == []
        assert svc.get_job(once.id).enabled is True
        assert [r["status"] for r in await _rows(svc, once.id)] == ["cancelled"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_delivery_inside_the_window_runs_and_a_one_shot_is_consumed(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(10 + delivery_mod.LATENESS_FLOOR_SECS - 1)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert runs == [once.id]
        left = svc.get_job(once.id)
        assert left is None or left.enabled is False
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_paused_skip_dated_and_removed_jobs_are_skipped(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        paused = await _every_job(svc)
        await svc.enable_job_async(paused.id, False)
        today = datetime.fromtimestamp(_START, timezone.utc).strftime("%Y-%m-%d")
        dated = await svc.add_job_async(
            "d", "m", every_secs=300, skip_dates=[today], timezone="UTC"
        )
        answers = {
            "paused": await _deliver(svc, paused.id, _START),
            "skip_date": await _deliver(svc, dated.id, _START),
            "removed": await _deliver(svc, "nojob", _START),
        }
        assert {k: (a.result, a.reason) for k, a in answers.items()} == {
            "paused": ("skipped", "paused"),
            "skip_date": ("skipped", "skip_date"),
            "removed": ("skipped", "removed"),
        }
        assert runs == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_failure_backoff_skips_the_delivery(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(
            CronJob, "failure_backoff_until", lambda self, now=None, **_k: _START + 60
        ):
            answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.reason) == ("skipped", "failure_backoff")
        assert runs == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_delivery_while_the_job_runs_answers_running(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    try:
        job = await _every_job(svc)
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            assert (await svc.run_delivered(job.id, _START, "a")).result == "ran"
            # The running occurrence itself, redelivered, is decided already.
            assert (await svc.run_delivered(job.id, _START, "a2")).result == "already_ran"
            clock.advance(300)
            assert (await svc.run_delivered(job.id, _START + 300, "b")).result == "running"
            # Recorded, so a retry of it does not run it after the first run ends.
            gate.set()
            await _settle(svc)
            assert (await svc.run_delivered(job.id, _START + 300, "b2")).result == "already_ran"
        await _settle(svc)
        assert runs == [job.id]
        assert "cancelled" in [r["status"] for r in await _rows(svc, job.id)]
    finally:
        gate.set()
        await svc.stop()


@pytest.mark.asyncio
async def test_held_claims_and_an_unstarted_service_answer_retry(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        svc.hold_claims(True)
        assert (await _deliver(svc, job.id, _START)).result == "retry"
        svc.hold_claims(False)
        svc._deliveries_ready = False
        assert (await _deliver(svc, job.id, _START)).reason == "not_ready"
        assert runs == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_far_future_occurrence_is_refused(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = await _service(tmp_path, [])
    try:
        job = await _every_job(svc)
        with pytest.raises(delivery_mod.OccurrenceRefused):
            await svc.run_delivered(job.id, _START + delivery_mod.MAX_FUTURE_SKEW_SECS + 1, "x")
        assert svc.get_job(job.id).last_delivered_occurrence == 0.0
        # Inside the skew it is the job's own occurrence.
        assert (await _deliver(svc, job.id, _START + 60)).result == "ran"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_delivered_run_waits_out_no_jitter(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = await _service(tmp_path, [])
    seen: list[float | None] = []
    real = CronService._run_job_isolated

    async def spy(self: CronService, job: CronJob, claim: object) -> None:
        await real(self, job, claim)  # type: ignore[arg-type]
        seen.append(claim.jitter)  # type: ignore[attr-defined]

    try:
        job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
        with patch.object(svc, "_compute_jitter", return_value=1800.0):
            with patch.object(CronService, "_run_job_isolated", spy):
                assert (await _deliver(svc, job.id, _START)).result == "ran"
        assert seen == [0]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_request_dropped_mid_write_still_starts_the_accepted_run(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    loop = asyncio.get_running_loop()
    request: list[asyncio.Future[object]] = []
    real = CronService._record_delivery_locked

    def then_drop(self: CronService, *args: object) -> object:
        decided = real(self, *args)  # type: ignore[arg-type]
        # Queued before the write's own completion, so the caller is cancelled while
        # the decision still awaits the write.
        loop.call_soon_threadsafe(request[0].cancel)
        return decided

    try:
        job = await _every_job(svc)
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            with patch.object(CronService, "_record_delivery_locked", then_drop):
                request.append(asyncio.ensure_future(svc.run_delivered(job.id, _START, "x")))
                with pytest.raises(asyncio.CancelledError):
                    await request[0]
                await asyncio.gather(*list(svc._delivery_tasks))
        await _settle(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("mark_lands", [True, False], ids=["marked", "mark_failed"])
async def test_a_delivery_accepted_as_the_service_stops_starts_nothing_now(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, mark_lands: bool
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._record_delivery_locked

    def then_stop(self: CronService, *args: object) -> object:
        decided = real(self, *args)  # type: ignore[arg-type]
        self._running = False
        return decided

    job = await _every_job(svc)
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.object(CronService, "_record_delivery_locked", then_stop))
        if not mark_lands:
            stack.enter_context(
                patch.object(CronService, "_rewrite_claim_locked", side_effect=OSError("disk"))
            )
        answer = await _deliver(svc, job.id, _START)
    # The answer follows the stored claim: queued again at the next start, or cut.
    assert (answer.result, answer.reason) == (
        ("queued", "stopping") if mark_lands else ("missed", "stopping")
    )
    assert runs == []
    assert job.id not in svc._claims
    svc._running = True
    await svc.stop()
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        if mark_lands:
            assert runs == [job.id]
        else:
            assert runs == []
            assert [r["status"] for r in await _rows(reborn, job.id)] == ["cancelled"]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_the_tick_leaves_a_queued_delivery_whose_job_is_being_decided(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        svc._delivery_locks[job.id] = [asyncio.Lock(), 1]
        await _tick(svc)
        assert runs == []
        del svc._delivery_locks[job.id]
        await _tick(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_delivery_before_start_is_retried_not_skipped(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = CronService(base_dir=tmp_path)
    svc._running = True  # serving, as the dashboard does before start() reads the mode
    answer = await svc.run_delivered("abc", _START, "x")
    assert (answer.result, answer.reason) == ("retry", "not_ready")


@pytest.mark.asyncio
async def test_two_deliveries_of_one_job_together_never_both_take_the_queue(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        clock.advance(300)
        with patch("kiro_crew.cron.admission_check", return_value=_REFUSED):
            first, second = await asyncio.gather(
                svc.run_delivered(job.id, _START, "a"),
                svc.run_delivered(job.id, _START + 300, "b"),
            )
        assert (first.result, second.result) == ("queued", "queued")
        # One place in the queue, one claim on disk: the newer replaced the older.
        assert svc._delivery_queue[job.id].occurrence == _START + 300
        claims = svc.get_job(job.id).delivery_claims
        assert [c["occurrence"] for c in claims] == [_START + 300]
        await _tick(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_retry_of_a_ran_occurrence_after_a_newer_one_is_already_ran(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        clock.advance(300)
        assert (await _deliver(svc, job.id, _START + 300)).result == "ran"
        assert (await _deliver(svc, job.id, _START, "retry")).result == "already_ran"
        assert [r["status"] for r in await _rows(svc, job.id)] == ["success", "success"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_pause_saved_by_another_process_holds_a_queued_delivery(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"

        def pause_elsewhere(*_a: object) -> SimpleNamespace:
            # Another process (the CLI) pauses it after the tick's own store read and
            # while the drain waits on admission.
            CronService(base_dir=tmp_path).enable_job(job.id, False)
            return _ADMITTED

        with patch("kiro_crew.cron.admission_check", side_effect=pause_elsewhere):
            await svc._on_timer()
        await _settle(svc)
        assert runs == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_one_shot_is_queued_again_until_it_starts(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]

    async def on_job(job: CronJob) -> None:
        if held[0]:
            # What a host sign-in hold leaves: nothing dispatched, the one-shot due.
            job.run_never_started = True
            job.last_status = "error"
            return
        runs.append(job.id)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert runs == []
        assert once.id in svc._delivery_queue
        assert len(svc.get_job(once.id).delivery_claims) == 1
        held[0] = False
        await _tick(svc)
        assert runs == [once.id]
        assert once.id not in svc._delivery_queue
    finally:
        await svc.stop()


def test_the_run_merge_never_lowers_the_delivered_occurrence() -> None:
    stored = CronJob(
        id="j", name="n", message="m", schedule=CronSchedule(kind="every", every_secs=60)
    )
    stored.last_delivered_occurrence = 200.0
    stored.delivery_claims = [{"run": "new", "occurrence": 200.0, "delivery_id": "", "at": 0.0}]
    run = CronJob(id="j", name="n", message="m", schedule=CronSchedule(kind="every", every_secs=60))
    run.last_delivered_occurrence = 100.0
    run.delivery_claims = [{"run": "old", "occurrence": 100.0, "delivery_id": "", "at": 0.0}]
    run.delivery_run = "old"
    apply_run_record(stored, run)
    assert stored.last_delivered_occurrence == 200.0
    assert [c["run"] for c in stored.delivery_claims] == ["new"]


def test_the_lateness_window_is_one_period_and_at_least_fifteen_minutes() -> None:
    def job(**kw: object) -> CronJob:
        return CronJob(id="j", name="n", message="m", schedule=CronSchedule(**kw), timezone="UTC")  # type: ignore[arg-type]

    floor = delivery_mod.LATENESS_FLOOR_SECS
    assert delivery_mod.lateness_window(job(kind="every", every_secs=300), _START) == floor
    assert delivery_mod.lateness_window(job(kind="every", every_secs=7200), _START) == 7200
    hourly = job(kind="cron", cron_expr="0 * * * *")
    assert delivery_mod.lateness_window(hourly, _START - 30) == 3600
    assert delivery_mod.lateness_window(job(kind="at", at_ts=_START), _START) == floor


def test_an_interval_that_is_not_whole_minutes_is_refused_in_delivery_mode(
    delivery_mode: None,
) -> None:
    with pytest.raises(ValueError, match="whole number of minutes"):
        fields_mod.build_job("x", "m", every_secs=90)
    # Checked as asked, before the timer's 60 s minimum would turn it into a minute.
    with pytest.raises(ValueError, match="whole number of minutes"):
        fields_mod.build_job("x", "m", every_secs=30)
    assert fields_mod.build_job("x", "m", every_secs=120).schedule.every_secs == 120


def test_an_interval_that_is_not_whole_minutes_is_kept_on_the_timer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(delivery_mod, "configured_dispatch", lambda: "timer")
    assert fields_mod.build_job("x", "m", every_secs=90).schedule.every_secs == 90


def test_an_unknown_dispatch_reads_as_the_timer() -> None:
    assert CronConfig(dispatch="cloud").dispatch == "timer"
    assert CronConfig(dispatch="delivery").dispatch == "delivery"
    assert CronConfig().dispatch == "timer"


# ── What a decision owes after it is recorded, and what a queued launch re-checks ──


def _held_on_job(runs: list[str], held: list[bool], quiet: bool = False):  # type: ignore[no-untyped-def]
    async def on_job(job: CronJob) -> None:
        if held[0]:
            # What a host sign-in hold leaves: nothing dispatched, the one-shot due. A
            # retry of an open wait is quiet: it files no row.
            job.run_never_started = True
            job.last_status = "error"
            job.quiet_run = quiet
            return
        runs.append(job.id)

    return on_job


@pytest.mark.asyncio
async def test_a_store_moved_aside_is_neither_run_nor_written_back(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        aside = svc._path.with_name("crons.json.aside")
        svc._path.rename(aside)  # rename-ok: the operator's own move; no handle is open
        answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.reason) == ("skipped", "removed")
        assert runs == []
        assert not svc._path.exists()
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_queued_delivery_is_not_pushed_back_by_runs_ending(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = CronService(base_dir=tmp_path)
    await svc.start()
    try:
        armed = svc._timer_task
        assert armed is not None
        svc._arm_timer()  # what each run's end does
        assert svc._timer_task is armed
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_skip_date_set_while_queued_withholds_the_run_and_files_its_row(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        today = datetime.fromtimestamp(_START, timezone.utc).strftime("%Y-%m-%d")
        await svc.update_job_async(job.id, skip_dates=[today], timezone="UTC")
        await _tick(svc)
        assert runs == []
        assert job.id not in svc._delivery_queue
        assert job.id not in svc._claims, "the drain kept the job it reserved"
        assert svc.get_job(job.id).delivery_claims == []
        assert [r["status"] for r in await _rows(svc, job.id)] == ["cancelled"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_drain_write_that_fails_leaves_the_delivery_queued(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        with patch.object(CronService, "_take_queued_locked", side_effect=CronStoreBusy("held")):
            await _tick(svc)
        assert runs == []
        assert job.id in svc._delivery_queue
        assert job.id not in svc._claims
        await _tick(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])
async def test_a_paused_held_one_shot_waits_and_runs_once_resumed(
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
        await svc.stop()
        CronService(base_dir=tmp_path).enable_job(once.id, False)
        svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
        await svc.start()
        await _retire_real_timer(svc)
    else:
        svc.enable_job(once.id, False)
    try:
        await _tick(svc)
        # As the timer leaves a paused held one-shot due: it waits, nothing filed.
        assert runs == []
        assert once.id in svc._delivery_queue
        assert [c.get("held") for c in svc.get_job(once.id).delivery_claims] == [True]
        svc.enable_job(once.id, True)
        await _tick(svc)
        assert runs == [once.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_retry_cut_after_the_drains_launch_write_is_not_run_again(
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
    held[0] = False
    # The drain's write unmarks the claim, then the process dies as the retry may
    # have dispatched: the next start must not run it a second time.
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        await _tick(svc)
    assert [c.get("held") for c in svc.get_job(once.id).delivery_claims] == [None]
    svc._delivery_queue.clear()
    await svc.stop()

    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        await _tick(reborn)
        assert runs == []
        assert [r["status"] for r in await _rows(reborn, once.id)][0] == "cancelled"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("quiet", [False, True], ids=["told", "quiet_retry"])
async def test_a_held_one_shot_is_queued_again_after_a_restart(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, quiet: bool
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held, quiet))
    await svc.start()
    await _retire_real_timer(svc)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    await svc.stop()

    held[0] = False
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert (await _deliver(reborn, once.id, _START + 10)).result == "queued"
        await _tick(reborn)
        left = reborn.get_job(once.id)
        # The claim's own held mark says it never dispatched, with or without a row.
        assert runs == [once.id]
        assert "cancelled" not in [r["status"] for r in await _rows(reborn, once.id)]
        assert left is None or left.delivery_claims == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_missed_row_whose_append_failed_is_filed_by_a_later_pass(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(10 + delivery_mod.LATENESS_FLOOR_SECS + 1)
        with patch.object(svc.get_history(), "file_run_sync", return_value=False):
            assert (await _deliver(svc, once.id, _START + 10)).result == "missed"
        assert await _rows(svc, once.id) == []
        assert [c.get("note") is not None for c in svc.get_job(once.id).delivery_claims] == [True]
        await _tick(svc)
        assert [r["status"] for r in await _rows(svc, once.id)] == ["cancelled"]
        assert svc.get_job(once.id).delivery_claims == []
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_an_occurrence_older_than_every_kept_one_files_no_row(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        for n in range(1, delivery_mod.MAX_DECIDED_OCCURRENCES + 1):
            await asyncio.to_thread(
                svc._record_delivery_locked, job.id, _START + n, "d", f"r{n}", _START + n, "", True
            )
        answer = await _deliver(svc, job.id, _START, "late-retry")
        assert (answer.result, answer.reason) == ("missed", "superseded")
        await asyncio.to_thread(svc._settle_delivery_rows)
        rows, _total = await svc.get_history().get_job_history(job.id, 0, 1000)
        # The run's own success row; no cancellation for the old occurrence.
        assert [r["status"] for r in rows].count("success") == 1
        assert not any(
            r["status"] == "cancelled"
            and r["run_id"] == delivery_mod._missed_run_id(job.id, _START)
            for r in rows
        )
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_busy_store_at_start_holds_deliveries_until_the_settle_completes(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = CronService(base_dir=tmp_path, on_job=None)
    real = CronService._settle_cut_deliveries

    def busy(self: CronService) -> object:
        return False, []

    with patch.object(CronService, "_settle_cut_deliveries", busy):
        await svc.start()
    await _retire_real_timer(svc)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START)).reason == "not_ready"
        assert CronService._settle_cut_deliveries is real
        await _tick(svc)
        assert svc._deliveries_ready is True
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_job_the_breaker_withholds_is_retried_and_not_recorded(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        with patch.object(CronService, "_breaker_withholds", lambda self, j: True):
            answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.reason) == ("retry", "breaker_hold")
        assert svc.get_job(job.id).last_delivered_occurrence == 0.0
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        # A queued one waits, untouched, while the breaker holds its job.
        other = await _every_job(svc)
        assert (await _deliver(svc, other.id, _START, admission=_REFUSED)).result == "queued"
        with patch.object(CronService, "_breaker_withholds", lambda self, j: True):
            await _tick(svc)
        assert runs == [job.id]
        assert [c.get("queued") for c in svc.get_job(other.id).delivery_claims] == [True]
        await _tick(svc)
        assert runs == [job.id, other.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_no_queued_delivery_starts_before_the_start_settle_completes(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        svc._deliveries_ready = False
        with patch.object(CronService, "_settle_cut_deliveries", lambda self: (False, [])):
            await _tick(svc)
        assert runs == []
        await _tick(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


# ── Readiness rests on the store alone; the drain decides under the job's lock ──


@pytest.mark.asyncio
async def test_history_off_neither_stops_deliveries_nor_keeps_rows(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    job = await _every_job(svc)
    # A cut run's claim, as a crash leaves it.
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    await svc.stop()

    reborn = CronService(base_dir=tmp_path, on_job=None)
    reborn.get_history()._enabled = False
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert reborn._deliveries_ready is True
        assert reborn.get_job(job.id).delivery_claims == []
        clock.advance(10 + delivery_mod.LATENESS_FLOOR_SECS + 1)
        assert (await _deliver(reborn, once.id, _START + 10)).result == "missed"
        assert reborn.get_job(once.id).delivery_claims == []
    finally:
        await reborn.stop()


def test_the_cap_drops_only_rows_owed_never_a_run_claim() -> None:
    run = {"run": "live", "occurrence": 1.0, "delivery_id": "", "at": 1.0}
    rows = [
        delivery_mod._row_entry(f"r{n}", float(n), "note", float(n))
        for n in range(delivery_mod.MAX_DELIVERY_CLAIMS + 5)
    ]
    kept = delivery_mod._capped([run, *rows])
    assert len(kept) == delivery_mod.MAX_DELIVERY_CLAIMS
    assert kept[0] is run
    assert kept[-1]["run"] == rows[-1]["run"]


@pytest.mark.asyncio
async def test_a_job_pending_removal_is_not_delivered_or_started(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        other = await _every_job(svc)
        assert (await _deliver(svc, other.id, _START, admission=_REFUSED)).result == "queued"
        svc._pending_removals.update({job.id, other.id})
        answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.reason) == ("skipped", "removed")
        # The drain itself, as on a tick whose removal drain the store lock refused.
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await svc._start_queued_deliveries()
        await _settle(svc)
        assert runs == []
        assert other.id not in svc._delivery_queue
    finally:
        svc._pending_removals.clear()
        await svc.stop()


@pytest.mark.asyncio
async def test_the_drain_holds_the_job_through_its_claim_write_and_runs_the_held_retry_once(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    real = CronService._take_queued_locked
    claimed: list[bool] = []

    def watch(self: CronService, job_id: str, *args: object) -> object:
        # A manual run and the restart gate's commit both read this: while it holds,
        # neither can take the job between the write and the launch.
        claimed.append(job_id in self._claims)
        return real(self, job_id, *args)  # type: ignore[arg-type]

    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        retry = svc._delivery_queue[once.id]
        held[0] = False
        with patch.object(CronService, "_take_queued_locked", watch):
            await _tick(svc)
        assert claimed == [True]
        assert runs == [once.id]
        assert once.id not in svc._delivery_queue
        assert [r["run_id"] for r in await _rows(svc, once.id)][0] == retry.run
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_the_mode_is_read_before_the_service_runs(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = CronService(base_dir=tmp_path)
    seen: list[str] = []
    history = svc.get_history()
    real = history.rotate_all

    async def spy() -> None:
        # The first await after the service runs: a tick armed now reads the mode.
        seen.append(svc._dispatch)
        await real()

    with patch.object(history, "rotate_all", spy):
        await svc.start()
    try:
        assert seen == ["delivery"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_store_gone_at_start_does_not_hold_deliveries_off(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = await _service(tmp_path, [])
    job = await _every_job(svc)
    await svc.stop()
    reborn = CronService(base_dir=tmp_path)

    def move_aside(self: CronService) -> None:
        # The operator moves the store aside after start() loaded it.
        aside = self._path.with_name("crons.json.aside")
        self._path.rename(aside)  # rename-ok: the operator's own move; no handle is open

    with patch.object(CronService, "_apply_loop_stall_breaker", move_aside):
        await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert reborn._deliveries_ready is True
        assert (await _deliver(reborn, job.id, _START)).reason == "removed"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_held_retry_that_went_ahead_and_was_cut_is_not_queued_again(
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
    retry = svc._delivery_queue[once.id]
    # The retry takes the claim over and dispatches; a hard exit cuts it, and the
    # breaker files its row from the marker. The store still reads as held.
    await asyncio.to_thread(
        svc._rewrite_claim_locked,
        once.id,
        retry.replaces,
        {"run": retry.run, "occurrence": _START + 10, "delivery_id": "", "at": _START + 20},
    )
    assert svc.get_history().append_sync(
        delivery_mod._missed_row(svc.get_job(once.id), _START + 20, retry.run, "Interrupted")
    )
    svc._delivery_queue.clear()
    await svc.stop()

    held[0] = False
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert once.id not in reborn._delivery_queue
        await _tick(reborn)
        assert runs == []
        assert reborn.get_job(once.id).delivery_claims == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_held_retry_that_ended_before_its_merge_is_not_run_again(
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
    retry = svc._delivery_queue[once.id]
    # The retry takes the claim over and runs to its end; a hard exit lands after its
    # marker is cleared and before its merge and row: the store still reads as held.
    await asyncio.to_thread(
        svc._rewrite_claim_locked,
        once.id,
        retry.replaces,
        {"run": retry.run, "occurrence": _START + 10, "delivery_id": "", "at": _START + 20},
    )
    svc._delivery_queue.clear()
    await svc.stop()

    held[0] = False
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert once.id not in reborn._delivery_queue
        await _tick(reborn)
        assert runs == []
    finally:
        await reborn.stop()


def test_a_store_load_past_the_cap_keeps_every_run_claim() -> None:
    from kiro_crew.cron_service.store import _delivery_claims_field

    run = {"run": "live", "occurrence": 1.0, "delivery_id": "", "at": 1.0}
    rows = [
        delivery_mod._row_entry(f"r{n}", float(n), "note", float(n))
        for n in range(delivery_mod.MAX_DELIVERY_CLAIMS + 5)
    ]
    kept = _delivery_claims_field([run, *rows])
    assert len(kept) == delivery_mod.MAX_DELIVERY_CLAIMS
    assert kept[0]["run"] == "live"


@pytest.mark.asyncio
async def test_a_tick_before_the_breaker_runs_does_not_open_deliveries(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    svc = CronService(base_dir=tmp_path)
    svc._running = True  # a write armed a tick during start(), before the breaker
    svc._dispatch = "delivery"
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        await svc._on_timer()
    assert svc._deliveries_ready is False


# ── A queued delivery across a restart, the job a queued launch runs, DST, boot reads ──


@pytest.mark.asyncio
async def test_a_queued_delivery_survives_a_restart_and_runs_once(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
    await svc.stop()

    reborn = await _service(tmp_path, runs)
    try:
        assert job.id in reborn._delivery_queue
        await _tick(reborn)
        assert runs == [job.id]
        assert (await _deliver(reborn, job.id, _START)).result == "already_ran"
        assert reborn.get_job(job.id).delivery_claims == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_queued_delivery_cut_after_its_launch_is_not_queued_again(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
    # The drain clears the queue mark and launches; a hard exit then cuts the run
    # before it left any trace of its own.
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        await _tick(svc)
    assert [c.get("queued") for c in svc.get_job(job.id).delivery_claims] == [None]
    await svc.stop()

    reborn = await _service(tmp_path, runs)
    try:
        assert job.id not in reborn._delivery_queue
        await _tick(reborn)
        assert runs == []
        assert [r["status"] for r in await _rows(reborn, job.id)] == ["cancelled"]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_queued_launch_runs_the_job_as_the_store_holds_it_now(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    seen: list[str] = []

    async def on_job(job: CronJob) -> None:
        seen.append(job.message)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    real = CronService._take_queued_locked

    def edit_first(self: CronService, *args: object) -> object:
        # Another process edits the job while the drain's claim write waits.
        CronService(base_dir=tmp_path).update_job(str(args[0]), message="edited")
        return real(self, *args)  # type: ignore[arg-type]

    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        with patch.object(CronService, "_take_queued_locked", edit_first):
            await _tick(svc)
        assert seen == ["edited"]
    finally:
        await svc.stop()


def test_the_lateness_window_spans_a_spring_forward_day() -> None:
    job = CronJob(
        id="j",
        name="n",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr="0 22 * * *"),
        timezone="America/Los_Angeles",
    )
    # 22:00 PST on the eve of the 2027 spring-forward; the next 22:00 is PDT.
    eve = datetime(2027, 3, 14, 6, 0, tzinfo=timezone.utc).timestamp()
    assert delivery_mod.lateness_window(job, eve) == 23 * 3600


@pytest.mark.asyncio
async def test_a_history_read_error_at_start_neither_strands_a_held_one_shot_nor_cuts_a_claim(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    job = await _every_job(svc)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    # A cut run's claim, as a crash leaves it: only its history row can tell.
    with patch.object(CronService, "_launch_delivered", lambda *_a: None):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    cut = list(svc.get_job(job.id).delivery_claims)
    svc._delivery_queue.clear()
    await svc.stop()

    held[0] = False
    unreadable = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    try:
        with patch.object(
            unreadable.get_history(), "_get_run_detail_sync", side_effect=OSError("io")
        ):
            await unreadable.start()
            await _retire_real_timer(unreadable)
            # The held mark is the store's own: the one-shot is queued again at once.
            assert once.id in unreadable._delivery_queue
            assert unreadable.get_job(job.id).delivery_claims == cut
            await _tick(unreadable)
        assert runs == [once.id]
    finally:
        await unreadable.stop()
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        assert [r["status"] for r in await _rows(reborn, job.id)] == ["cancelled"]
    finally:
        await reborn.stop()


# ── A queued delivery's answer matches what the next start does with it ──


@pytest.mark.asyncio
async def test_a_delivery_queued_as_the_service_stops_answers_queued_and_runs_once(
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
        answer = await _deliver(svc, job.id, _START, admission=_REFUSED)
    # The claim is marked queued, so the next start queues it: the answer says so.
    assert (answer.result, answer.status) == ("queued", 202)
    svc._running = True
    await svc.stop()
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        assert runs == [job.id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_queued_delivery_past_its_window_after_a_long_outage_is_missed(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)  # every 300 s: a 15 min window
    assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
    await svc.stop()
    clock.advance(3 * 86400)
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        assert runs == []
        assert reborn.get_job(job.id).delivery_claims == []
        assert [r["status"] for r in await _rows(reborn, job.id)] == ["cancelled"]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_after_a_long_outage_the_current_occurrence_runs_not_the_stale_one(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs)
    job = await _every_job(svc)
    assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
    await svc.stop()
    clock.advance(3 * 86400)
    reborn = await _service(tmp_path, runs, gate)
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await reborn._on_timer()
            answer = await reborn.run_delivered(job.id, _START + 3 * 86400, "fresh")
        gate.set()
        await _settle(reborn)
        assert answer.result == "ran"
        assert runs == [job.id]
    finally:
        gate.set()
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_delivery_holds_its_job_through_the_decision_write_so_ran_is_true(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._record_delivery_locked
    claimed: list[bool] = []

    def watch(self: CronService, job_id: str, *args: object) -> object:
        # A manual run and the restart gate's commit both read this: while it holds,
        # neither can take the job between the write and the launch.
        claimed.append(job_id in self._claims)
        return real(self, job_id, *args)  # type: ignore[arg-type]

    try:
        job = await _every_job(svc)
        with patch.object(CronService, "_record_delivery_locked", watch):
            answer = await _deliver(svc, job.id, _START)
        assert claimed == [True]
        assert answer.result == "ran"
        assert runs == [job.id]
        assert svc.get_job(job.id).delivery_claims == []
        # A delivery that starts nothing gives the job back.
        with patch.object(CronService, "_record_delivery_locked", watch):
            assert (await _deliver(svc, job.id, _START)).result == "already_ran"
        assert job.id not in svc._claims
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_queued_delivery_held_in_memory_past_its_window_is_missed(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        clock.advance(2 * 3600)
        await _tick(svc)
        assert runs == []
        assert [r["status"] for r in await _rows(svc, job.id)] == ["cancelled"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_one_shot_retry_is_not_held_to_the_lateness_window(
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
        clock.advance(6 * 3600)  # the sign-in stays expired for hours
        held[0] = False
        await _tick(svc)
        assert runs == [once.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_pause_during_the_drains_claim_write_files_the_row_and_drops_the_entry(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._take_queued_locked

    def pause_first(self: CronService, *args: object) -> object:
        # Another process pauses the job while the drain's claim write waits.
        CronService(base_dir=tmp_path).enable_job(str(args[0]), False)
        return real(self, *args)  # type: ignore[arg-type]

    try:
        job = await _every_job(svc)
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        with patch.object(CronService, "_take_queued_locked", pause_first):
            await _tick(svc)
        assert runs == []
        assert job.id not in svc._delivery_queue
        assert svc.get_job(job.id).delivery_claims == []
        assert [r["status"] for r in await _rows(svc, job.id)] == ["cancelled"]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_stop_during_the_drains_write_keeps_a_held_retry_queued_and_held(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    real = CronService._take_queued_locked

    def stop_during(self: CronService, *args: object) -> object:
        taken = real(self, *args)  # type: ignore[arg-type]
        self._running = False  # stop()'s first step lands while the write returns
        return taken

    once = await svc.add_job_async("once", "m", at_ts=_START + 10)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    clock.advance(6 * 3600)  # held past the lateness window
    held[0] = False
    with patch.object(CronService, "_take_queued_locked", stop_during):
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await svc._start_queued_deliveries()
    assert runs == []
    assert [(c.get("queued"), c.get("held")) for c in svc.get_job(once.id).delivery_claims] == [
        (True, True)
    ]
    await svc.stop()
    reborn = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await reborn.start()
    await _retire_real_timer(reborn)
    try:
        await _tick(reborn)
        assert runs == [once.id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_stop_waits_for_a_queue_start_in_its_write(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    real = CronService._take_queued_locked
    entered, release = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow(self: CronService, *args: object) -> object:
        loop.call_soon_threadsafe(entered.set)
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=30)
        return real(self, *args)  # type: ignore[arg-type]

    job = await _every_job(svc)
    assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
    with patch.object(CronService, "_take_queued_locked", slow):
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            # As the real timer runs it: stop() cancels this task mid-write.
            tick = svc._timer_task = asyncio.ensure_future(svc._on_timer())
            await _entered(entered, tick)
            stopping = asyncio.ensure_future(svc.stop())
            # The tick ends once stop() cancels it, and stop() goes from that cancel
            # straight to its wait on the delivery tasks, with no await between.
            await async_wait_until(tick.done)
            assert not stopping.done()
            release.set()
            await stopping
    with contextlib.suppress(asyncio.CancelledError):
        await tick
    assert runs == []
    assert [c.get("queued") for c in svc.get_job(job.id).delivery_claims] == [True]
    reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        assert runs == [job.id]
    finally:
        await reborn.stop()
