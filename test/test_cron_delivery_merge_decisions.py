"""The merge's decision for a delivered one-shot, kept where a busy store cannot lose it,
and the paths around it: the drain after a flushed merge, a resume, a seed.

A run's history row carries what its merge decides (``CronRunRecord.one_shot``), and the
merge stores how the run came out on the run's claim with the ``merged`` mark.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import (
    _ADMITTED,
    _REFUSED,
    _START,
    _deliver,
    _retire_real_timer,
    _rows,
    _service,
    _tick,
)
from test_cron_delivery_breaker_hold import _dispatch, _edit, _next_start
from test_cron_delivery_interval_and_settle import _no_outcome_writes
from test_cron_delivery_lost_merge import _busy_merge, _parked_by_settle, _settled

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)
    return clock


async def _service_with(base: Path, on_job):  # type: ignore[no-untyped-def]
    svc = CronService(base_dir=base, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    return svc


def _forget_process(svc: CronService) -> None:
    for state in (svc._pending_removals, svc._owed_marker_rows, svc._unsettled_claims):
        state.clear()


def _copy_after_the_row(live: Path, snap: Path):  # type: ignore[no-untyped-def]
    real = CronHistoryStore.append

    async def append_then_exit(self: CronHistoryStore, record: CronRunRecord) -> bool:
        written = await real(self, record)
        shutil.copytree(live, snap)  # the process ends right after the row
        return written

    return patch.object(CronHistoryStore, "append", append_then_exit)


# ── S1: the tick that lands a busy merge removes the consumed one-shot in its write ──


@pytest.mark.parametrize("busy_settle", [False, True], ids=["free", "settle_busy"])
@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_whose_busy_merge_a_tick_lands_is_consumed_in_that_write(
    tmp_path: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    busy_settle: bool,
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "_merge_job_result", _busy_merge):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    if busy_settle:
        # The claim's own settle is refused too, so only the drain can take the job.
        with patch.object(CronService, "_settle_claim_locked", side_effect=CronStoreBusy("busy")):
            await _tick(svc)
    else:
        await _tick(svc)
    shutil.copytree(live, snap)  # one tick after the merge, then the process ends
    _forget_process(svc)
    await svc.stop()
    assert CronService(base_dir=snap).get_job(once.id) is None, "the consume waited past its merge"
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        await _settled(reborn, clock)
        assert reborn.get_job(once.id) is None
        assert runs == [once.id], "a one-shot ran twice"
    finally:
        await reborn.stop()


# ── S2 and GPT F6: a lost merge is decided as the merge would have ──


async def _lost_merge(tmp_path: Path, clock: ManualClock, on_job):  # type: ignore[no-untyped-def]
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service_with(live, on_job)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        patch.object(CronService, "_merge_job_result", _busy_merge),
        _copy_after_the_row(live, snap),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    _forget_process(svc)
    await svc.stop()
    return once.id, snap


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_never_started_one_shot_whose_merge_was_lost_stays_due_and_runs_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # A hold before dispatch (the host's own sign-in) reads as a failure row; the merge
    # it replaces would keep the one-shot due, so the next start does too.
    _dispatch(monkeypatch, "delivery")

    async def held_before_dispatch(job: CronJob) -> None:
        job.last_status, job.last_error = "error", "not started: sign in"
        job.run_never_started = True

    job_id, snap = await _lost_merge(tmp_path, clock, held_before_dispatch)
    (row,) = CronService(base_dir=snap).get_history()._get_job_history_sync(job_id, 0, 10)[0]
    assert row["status"] == "failure" and row["one_shot"] == "retry"
    runs: list[str] = []
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        await _settled(reborn, clock)
        assert runs == [job_id], "a never-started one-shot was not run again"
        assert reborn.get_job(job_id) is None
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_denied_one_shot_whose_merge_was_lost_is_parked_not_consumed(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Its row reads success (close_run) though nothing ran: the row's decision says park.
    _dispatch(monkeypatch, "delivery")

    async def denied(job: CronJob) -> None:
        job.fire_time_denied = True

    job_id, snap = await _lost_merge(tmp_path, clock, denied)
    runs: list[str] = []
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        await _settled(reborn, clock)
        kept = reborn.get_job(job_id)
        assert kept is not None, "a denied one-shot was consumed"
        assert not kept.enabled and kept.auto_paused
        assert runs == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_lost_merge_whose_row_does_not_say_parks_the_one_shot(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A row from a build before the decision was written: never consumed from a bare status.
    _dispatch(monkeypatch, "delivery")

    async def ran(job: CronJob) -> None:
        return None

    # No outcome marker either, so the breaker has nothing to decide it from.
    with (
        patch("kiro_crew.cron_service.service.run_execution.one_shot_decision", return_value=""),
        _no_outcome_writes(),
    ):
        job_id, snap = await _lost_merge(tmp_path, clock, ran)
    runs: list[str] = []
    reborn = await _next_start(snap, runs, "timer", monkeypatch)
    try:
        await _settled(reborn, clock)
        kept = reborn.get_job(job_id)
        assert kept is not None and kept.auto_paused and not kept.enabled
        assert runs == []
    finally:
        await reborn.stop()


# ── GPT F7: a merged run's missing row comes from the run itself ──


@pytest.mark.parametrize("fails", [False, True], ids=["success", "failure"])
@pytest.mark.asyncio
async def test_a_merged_runs_missing_row_is_filed_as_the_run_came_out(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()

    async def on_job(job: CronJob) -> None:
        clock.advance(7)  # the run takes seven seconds
        if fails:
            raise RuntimeError("the agent failed")

    svc = await _service_with(live, on_job)
    job = await svc.add_job_async("tick", "m", every_secs=300)
    clock.advance(20)
    real = CronHistoryStore.append

    async def exit_before_the_row(self: CronHistoryStore, record: CronRunRecord) -> bool:
        shutil.copytree(live, snap)  # merged, and the row never written
        return await real(self, record)

    with patch.object(CronHistoryStore, "append", exit_before_the_row):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    await svc.stop()
    (claim,) = CronService(base_dir=snap).get_job(job.id).delivery_claims
    assert claim.get("merged") is True and claim["outcome"]["status"] == (
        "failure" if fails else "success"
    )
    reborn = await _next_start(snap, [], "delivery", monkeypatch)
    try:
        (row,) = await _rows(reborn, job.id)
        assert row["status"] == ("failure" if fails else "success")
        assert row["duration_ms"] >= 7000
        assert "Not run" not in str(row.get("summary"))
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_merged_quiet_runs_claim_files_no_row(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()

    async def quiet(job: CronJob) -> None:
        job.quiet_run = True  # a quiet run that ends well owes no row

    svc = await _service_with(live, quiet)
    job = await svc.add_job_async("tick", "m", every_secs=300)
    clock.advance(20)

    async def exit_here(self: CronService, *args: object, **kwargs: object) -> None:
        shutil.copytree(live, snap)

    with patch.object(CronService, "forget_delivered_claim", exit_here):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    await svc.stop()
    (claim,) = CronService(base_dir=snap).get_job(job.id).delivery_claims
    assert claim.get("merged") is True and claim.get("quiet") is True
    reborn = await _next_start(snap, [], "delivery", monkeypatch)
    try:
        assert await _rows(reborn, job.id) == []
        assert reborn.get_job(job.id).delivery_claims == []
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_merged_claim_without_an_outcome_files_the_merged_jobs_status(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A merge that stored no outcome (a Cancel's or the reaper's terminal record): the
    # job it merged says how the run came out.
    _dispatch(monkeypatch, "delivery")
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("tick", "m", every_secs=300)

    def merged_failure(stored: CronJob) -> None:
        stored.last_run_ts, stored.last_status, stored.last_error = _START, "error", "boom"
        stored.delivery_claims = [
            {"run": "r1", "occurrence": _START, "delivery_id": "d", "at": _START, "merged": True}
        ]

    _edit(tmp_path, job.id, merged_failure)
    reborn = await _next_start(tmp_path, [], "delivery", monkeypatch)
    try:
        (row,) = await _rows(reborn, job.id)
        assert (row["status"], row.get("error") or row.get("summary")) == ("failure", "boom")
    finally:
        await reborn.stop()


def test_a_row_that_is_no_delivered_one_shots_keeps_its_shape() -> None:
    record = CronRunRecord(run_id="r1", job_id="j1", job_name="a", trigger="scheduled")
    assert "one_shot" not in record.to_dict()
    assert CronRunRecord(run_id="r2", one_shot="park").to_dict()["one_shot"] == "park"


# ── GPT F4: a job whose seed did not read answers retry until it does ──


@pytest.mark.asyncio
async def test_a_job_whose_seed_did_not_read_waits_for_it_then_decides(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    ten = _START - 30
    svc = await _service(tmp_path, runs)
    legacy = await svc.add_job_async("legacy", "m", cron_expr="0 10 * * *", timezone="UTC")
    assert svc.get_history().append_sync(
        CronRunRecord(
            run_id="old",
            job_id=legacy.id,
            job_name="legacy",
            trigger="scheduled",
            started_at=ten + 2,
            finished_at=ten + 5,
            status="success",
        )
    )
    await svc.stop()

    def older_build(stored: CronJob) -> None:
        stored.last_run_ts = ten + 2

    _edit(tmp_path, legacy.id, older_build)
    readable = [False]
    real = CronHistoryStore.last_started_sync

    def flaky(self: CronHistoryStore, job_id: str, trigger: str) -> float:
        if not readable[0]:
            raise OSError(5, "Input/output error")
        return real(self, job_id, trigger)

    _dispatch(monkeypatch, "delivery")
    with patch.object(CronHistoryStore, "last_started_sync", flaky):
        svc = await _service(tmp_path, runs)
        try:
            answer = await _deliver(svc, legacy.id, ten, "exec-1")
            assert (answer.result, answer.reason) == ("retry", "seed_unread")
            readable[0] = True
            await _tick(svc)
            assert (await _deliver(svc, legacy.id, ten, "exec-2")).result == "already_ran"
            assert runs == []
        finally:
            await svc.stop()


# ── S3 and the resume's edges ──


@pytest.mark.asyncio
async def test_a_one_shot_parked_under_the_timer_runs_once_resumed_under_delivery(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    gate = asyncio.Event()
    svc = await _service(live, runs, gate)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        tick = asyncio.ensure_future(svc._on_timer())
        await async_wait_until(lambda: bool(runs) and bool(cron_inflight.read_markers(live)))
    shutil.copytree(live, snap)  # the timer's run is cut mid-run
    gate.set()
    await tick
    await svc.stop()
    runs.clear()
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        await _settled(reborn, clock)
        parked = reborn.get_job(once.id)
        assert parked is not None and parked.auto_paused
        assert await reborn.enable_job_async(once.id, True)
        await _settled(reborn, clock)
        assert runs == [once.id], "a resume of a timer-era park ran nothing"
        assert reborn.get_job(once.id) is None
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_resume_long_after_the_park_still_runs_the_one_shot(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reopened run is held, so no lateness window applies to it, as the timer runs a
    # resumed one-shot whatever its age.
    runs: list[str] = []
    reborn, job_id, _snap = await _parked_by_settle(tmp_path, clock, monkeypatch, runs, "delivery")
    try:
        clock.advance(2 * 3600)
        assert await reborn.enable_job_async(job_id, True)
        await _settled(reborn, clock)
        assert runs == [job_id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_second_park_and_resume_while_the_first_is_queued_runs_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    reborn, job_id, snap = await _parked_by_settle(tmp_path, clock, monkeypatch, runs, "delivery")
    try:
        assert await reborn.enable_job_async(job_id, True)
        await _tick(reborn, _REFUSED)  # queued, admission refused

        def parked_again(stored: CronJob) -> None:
            stored.enabled, stored.auto_paused = False, True

        _edit(snap, job_id, parked_again)
        assert await reborn.enable_job_async(job_id, True)
        launches = [c for c in reborn.get_job(job_id).delivery_claims if "note" not in c]
        assert len(launches) == 1, "a second reopen beside a queued one"
        await _settled(reborn, clock)
        assert runs == [job_id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_resume_while_a_merged_claim_waits_for_its_row_still_reopens(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GPT F10: a failed run's claim, merged and waiting for its row, owns no launch.
    _dispatch(monkeypatch, "delivery")
    svc = CronService(base_dir=tmp_path)
    once = svc.add_job("once", "m", at_ts=_START + 10, delete_after_run=True)

    def failed_and_merged(stored: CronJob) -> None:
        stored.enabled, stored.auto_paused = False, True
        stored.last_delivered_occurrence = _START + 10
        stored.decided_occurrences = [_START + 10]
        stored.delivery_claims = [
            {
                "run": "r1",
                "occurrence": _START + 10,
                "delivery_id": "d",
                "at": _START,
                "merged": True,
            }
        ]

    _edit(tmp_path, once.id, failed_and_merged)
    assert CronService(base_dir=tmp_path).enable_job(once.id, True)
    claims = CronService(base_dir=tmp_path).get_job(once.id).delivery_claims
    assert [c.get("queued") for c in claims if c["run"] != "r1"] == [True]


# ── The timer-mode settle files a held claim too ──


@pytest.mark.asyncio
async def test_a_held_claim_is_filed_when_the_gateway_restarts_on_its_own_timer(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")

    async def held_before_dispatch(job: CronJob) -> None:
        job.last_status, job.last_error = "error", "not started: sign in"
        job.run_never_started = True

    svc = await _service_with(tmp_path, held_before_dispatch)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    assert [c.get("held") for c in svc.get_job(once.id).delivery_claims] == [True]
    svc._delivery_queue.clear()
    await svc.stop()
    reborn = await _next_start(tmp_path, [], "timer", monkeypatch)
    try:
        assert not reborn._delivery_queue
        assert all("note" in c for c in reborn.get_job(once.id).delivery_claims)
        await _tick(reborn)
        rows = await _rows(reborn, once.id)
        assert any("own timer" in str(r.get("summary")) for r in rows)
    finally:
        await reborn.stop()
