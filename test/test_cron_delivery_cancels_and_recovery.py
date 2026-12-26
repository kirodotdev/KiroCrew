"""A run's owed row through a drain, the seed retry's save, what a recovered row and a
stored outcome keep, and a decided one-shot's next run."""

from __future__ import annotations

import asyncio
import shutil
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import (
    _START,
    _deliver,
    _retire_real_timer,
    _rows,
    _service,
    _tick,
)
from test_cron_delivery_breaker_hold import _dispatch, _edit
from test_cron_delivery_breaker_hold import _next_start
from test_cron_delivery_breaker_hold import _next_start as _start_again
from test_cron_delivery_interval_and_settle import _no_outcome_writes
from test_cron_delivery_lost_merge import _busy_merge, _settled
from test_cron_delivery_merge_decisions import _lost_merge

import kiro_crew.cron as cron_mod
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.schedule import schedule_identity
from kiro_crew.cron_service.service.delivery import reopen_parked_one_shot
from kiro_crew.cron_service.store import CronStoreBusy, _delivery_claims_field
from kiro_crew.testing.clock import ManualClock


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


# ── Opus O1 / GPT F7: a row still owed in memory holds the drain ──


@pytest.mark.asyncio
async def test_a_consumed_one_shot_whose_row_is_owed_in_memory_is_kept_until_the_row_files(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with (
            patch.object(CronService, "_merge_job_result", _busy_merge),
            patch.object(CronHistoryStore, "append", return_value=False),
            patch.object(CronService, "_settle_claim_locked", side_effect=CronStoreBusy("busy")),
        ):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
            # The tick drains removals before it settles claims, and the settle is refused.
            await _tick(svc)
            kept = CronService(base_dir=tmp_path).get_job(once.id)
            assert kept is not None, "the drain removed a job whose row is owed in memory"
        await _settled(svc, clock)
        assert svc.get_job(once.id) is None
        assert [r["status"] for r in await _rows(svc, once.id)] == ["success"]
        assert runs == [once.id]
    finally:
        await svc.stop()


# ── GPT F4: the seed retry clears its flag only once its save lands ──


@pytest.mark.asyncio
async def test_a_seed_whose_save_is_refused_keeps_its_job_on_retry(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, [])
    try:
        legacy = await svc.add_job_async("legacy", "m", cron_expr="0 10 * * *", timezone="UTC")
        assert svc.get_history().append_sync(
            CronRunRecord(
                run_id="old",
                job_id=legacy.id,
                job_name="legacy",
                trigger="scheduled",
                started_at=_START - 28,
                finished_at=_START - 25,
                status="success",
            )
        )
        svc._seed_unread.add(legacy.id)
        with patch.object(CronService, "_save", side_effect=CronStoreBusy("busy")):
            await asyncio.to_thread(svc._retry_unread_seeds)
        assert legacy.id in svc._seed_unread
        assert svc.get_job(legacy.id).last_fired_occurrence == 0.0
        await asyncio.to_thread(svc._retry_unread_seeds)
        assert legacy.id not in svc._seed_unread
        assert (
            CronService(base_dir=tmp_path).get_job(legacy.id).last_fired_occurrence == _START - 28
        )
    finally:
        await svc.stop()


# ── GPT F10: a decided one-shot that nothing runs again shows no next run ──


def test_a_spent_delivered_one_shot_has_no_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = CronService(base_dir=tmp_path)
    once = svc.add_job("once", "m", at_ts=_START + 10, delete_after_run=True)
    once.last_delivered_occurrence = _START + 10
    once.decided_occurrences = [_START + 10]
    svc._dispatch = "delivery"
    assert svc.delivered_one_shot_spent(once)
    once.delivery_claims = [
        {"run": "q", "occurrence": _START + 10, "delivery_id": "", "at": _START, "queued": True}
    ]
    assert not svc.delivered_one_shot_spent(once), "a queued run still runs it"
    once.delivery_claims = []
    svc._dispatch = "timer"
    assert not svc.delivered_one_shot_spent(once), "the timer runs a due one-shot itself"
    svc._dispatch = "delivery"
    fresh = svc.add_job("fresh", "m", at_ts=_START + 10, delete_after_run=True)
    assert not svc.delivered_one_shot_spent(fresh), "an undelivered one-shot is still due"


def test_a_one_shot_the_timer_fired_before_a_switch_is_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # F7: the gate reads that fire as the timer era's, as the reopen does.
    svc = CronService(base_dir=tmp_path)
    svc._dispatch = "delivery"
    once = svc.add_job("once", "m", at_ts=_START + 10, delete_after_run=True)
    once.last_fired_occurrence = _START + 10
    once.last_fired_schedule = schedule_identity(once)
    assert svc.delivered_one_shot_spent(once)
    once.last_fired_schedule = "another schedule"
    assert not svc.delivered_one_shot_spent(once)


def test_the_schedule_api_shows_no_next_run_for_a_spent_one_shot() -> None:
    from kiro_crew.dashboard.crew_api_schedules import served

    once = CronJob(
        id="once",
        name="once",
        message="m",
        schedule=cron_mod.CronSchedule(kind="at", at_ts=time.time() + 3600),
        delete_after_run=True,
    )
    assert served(once, None, spent=True)["next_run_at"] is None
    assert served(once, None, spent=False)["next_run_at"] is not None


@pytest.mark.parametrize("spent", [True, False])
@pytest.mark.asyncio
async def test_the_board_shows_no_next_run_for_a_spent_delivered_one_shot(spent: bool) -> None:
    import json
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.handlers.cron import api_crons

    once = CronJob(
        id="once",
        name="once",
        message="m",
        schedule=cron_mod.CronSchedule(kind="at", at_ts=_START + 10),
        delete_after_run=True,
    )
    state = MagicMock()
    state.crons.list_jobs.return_value = [once]
    state.crons.list_jobs_async = AsyncMock(return_value=[once])
    state.crons.is_running.return_value = False
    state.crons.running_since.return_value = None
    state.crons.delivered_one_shot_spent.return_value = spent
    state.has_slot.return_value = False
    request = MagicMock()
    request.app = {"state": state}
    resp = await api_crons(request)
    assert isinstance(resp.body, bytes)
    (row,) = json.loads(resp.body)["jobs"]
    assert (row["next_run_ts"] is None) is spent


# ── GPT F11: a malformed stored outcome drops only itself ──


def test_a_malformed_stored_outcome_drops_only_itself() -> None:
    (claim,) = _delivery_claims_field(
        [
            {
                "run": "r1",
                "occurrence": _START,
                "at": _START,
                "merged": True,
                "outcome": {
                    "status": ["success"],
                    "started_at": 1,
                    "finished_at": 2,
                    "duration_ms": 1,
                },
            }
        ]
    )
    assert claim["merged"] is True and "outcome" not in claim


# ── GPT F12: a recovered row keeps a Skip()'s idle flag ──


@pytest.mark.asyncio
async def test_a_skipped_runs_recovered_row_stays_idle(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()

    async def skips(job: CronJob) -> None:
        job.idle_run = True  # a script's Skip(): it ran and found nothing to do

    svc = await _service_with(live, skips)
    job = await svc.add_job_async("tick", "m", every_secs=300)
    clock.advance(20)
    real = CronHistoryStore.append

    async def exit_before_the_row(self: CronHistoryStore, record: CronRunRecord) -> bool:
        shutil.copytree(live, snap)
        return await real(self, record)

    with patch.object(CronHistoryStore, "append", exit_before_the_row):
        assert (await _deliver(svc, job.id, _START)).result == "ran"
    await svc.stop()
    (claim,) = CronService(base_dir=snap).get_job(job.id).delivery_claims
    assert claim["outcome"].get("idle") is True
    reborn = await _next_start(snap, [], "delivery", monkeypatch)
    try:
        (row,) = await _rows(reborn, job.id)
        assert row["status"] == "success" and row.get("idle") is True
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_skipped_runs_row_owed_after_a_refused_append_stays_idle(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # F6: the owed row is the claim on disk, so it keeps the flag there too.
    _dispatch(monkeypatch, "delivery")

    async def skips(job: CronJob) -> None:
        job.idle_run = True

    svc = await _service_with(tmp_path, skips)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        clock.advance(20)
        with patch.object(CronHistoryStore, "append", return_value=False):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        (claim,) = CronService(base_dir=tmp_path).get_job(job.id).delivery_claims
        assert "note" in claim and claim.get("idle") is True
        await _tick(svc)
        (row,) = await _rows(svc, job.id)
        assert row["status"] == "success" and row.get("idle") is True
    finally:
        await svc.stop()


# ── GPT F8: the removal drain reads no loop-owned dict from its worker thread ──


class _LoopOnly(dict):  # type: ignore[type-arg]
    """``_unsettled_claims`` that fails a read from any thread but the loop's."""

    def __init__(self, loop_thread: threading.Thread) -> None:
        super().__init__()
        self.loop_thread = loop_thread

    def items(self):  # type: ignore[no-untyped-def]
        assert threading.current_thread() is self.loop_thread, "read off the loop"
        return super().items()

    def __iter__(self):  # type: ignore[no-untyped-def]
        assert threading.current_thread() is self.loop_thread, "read off the loop"
        return super().__iter__()


@pytest.mark.asyncio
async def test_the_removal_drain_reads_unsettled_claims_only_on_the_loop(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, [])
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        loop_only = _LoopOnly(threading.current_thread())
        loop_only["r-settling"] = (once.id, None, True)
        svc._unsettled_claims = loop_only
        svc.defer_removal(once.id, once.schedule)
        assert svc._settling_runs() == frozenset({"r-settling"})
        await asyncio.to_thread(svc._tick_scan_locked, svc._settling_runs())
        await asyncio.to_thread(svc._flush_held_run_records, svc._settling_runs())
        assert svc.get_job(once.id) is None
    finally:
        svc._unsettled_claims = {}
        await svc.stop()


# ── GPT F13: a denial's lost merge parks with the row's own reason ──


@pytest.mark.asyncio
async def test_a_denied_lost_merge_parks_with_the_rows_reason(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A paused Bot's skip: its row says why in the summary and has no error.
    _dispatch(monkeypatch, "delivery")
    svc = CronService(base_dir=tmp_path)
    once = svc.add_job("once", "m", at_ts=_START + 10, delete_after_run=True)

    def claimed(stored: CronJob) -> None:
        stored.last_delivered_occurrence = _START + 10
        stored.decided_occurrences = [_START + 10]
        stored.delivery_claims = [
            {"run": "r1", "occurrence": _START + 10, "delivery_id": "d", "at": _START + 20}
        ]

    _edit(tmp_path, once.id, claimed)
    assert svc.get_history().append_sync(
        CronRunRecord(
            run_id="r1",
            job_id=once.id,
            job_name="once",
            trigger="delivered",
            status="success",
            summary="Skipped: the Bot is paused",
            one_shot="park",
        )
    )
    reborn = await _next_start(tmp_path, [], "delivery", monkeypatch)
    try:
        parked = reborn.get_job(once.id)
        assert parked is not None and parked.auto_paused
        assert parked.last_error == "Skipped: the Bot is paused"
    finally:
        await reborn.stop()


# ── S2 (P1b): a seed whose save was refused survives another writer's reload ──


@pytest.mark.asyncio
async def test_a_seed_whose_save_was_refused_still_answers_after_another_writers_reload(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    ten = _START - 30
    svc = await _service(tmp_path, runs)
    legacy = await svc.add_job_async("legacy", "m", cron_expr="0 10 * * *", timezone="UTC")
    other = await svc.add_job_async("other", "m", every_secs=3600)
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

    def touch(stored: CronJob) -> None:
        stored.message = "edited by the CLI"

    _dispatch(monkeypatch, "delivery")
    with patch.object(CronHistoryStore, "last_started_sync", flaky):
        svc = await _service(tmp_path, runs)
        try:
            assert (await _deliver(svc, legacy.id, ten, "exec-1")).reason == "seed_unread"
            readable[0] = True
            with patch.object(CronService, "_save", side_effect=CronStoreBusy("busy")):
                await asyncio.to_thread(svc._retry_unread_seeds)
            assert legacy.id in svc._seed_unread, "a seed left unread before its save landed"
            _edit(tmp_path, other.id, touch)
            await asyncio.to_thread(svc._sync)
            again = await _deliver(svc, legacy.id, ten, "exec-2")
            assert again.result in ("retry", "already_ran")
            await _settled(svc, clock)
            assert (await _deliver(svc, legacy.id, ten, "exec-3")).result == "already_ran"
            assert runs == [], "the timer's last fire ran again"
        finally:
            await svc.stop()


# ── r20 survivors: a lost merge's keep and retry, the reopen's edges ──


@pytest.mark.asyncio
async def test_a_lost_merge_whose_row_says_keep_leaves_the_one_shot_as_it_was(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N8: a run the merge would keep (say, withdrawn by the owner) is neither parked nor run.
    _dispatch(monkeypatch, "delivery")

    async def ran(job: CronJob) -> None:
        return None

    # No outcome marker either, so only the row's decision says what the merge would do.
    with (
        patch(
            "kiro_crew.cron_service.service.run_execution.one_shot_decision", return_value="keep"
        ),
        _no_outcome_writes(),
    ):
        job_id, snap = await _lost_merge(tmp_path, clock, ran)
    reborn = await _start_again(snap, [], "delivery", monkeypatch)
    try:
        await _settled(reborn, clock)
        kept = reborn.get_job(job_id)
        assert kept is not None and not kept.auto_paused, "a kept one-shot was parked"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_lost_merges_retry_runs_once_past_the_lateness_window_across_restarts(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N15 and N17: the retry is held in the queue and on its claim, so no window ends it.
    _dispatch(monkeypatch, "delivery")

    async def held_before_dispatch(job: CronJob) -> None:
        job.last_status, job.last_error = "error", "not started: sign in"
        job.run_never_started = True

    job_id, snap = await _lost_merge(tmp_path, clock, held_before_dispatch)
    again = tmp_path / "again"
    runs: list[str] = []
    reborn = await _start_again(snap, runs, "delivery", monkeypatch)
    try:
        assert job_id in reborn._delivery_queue
        shutil.copytree(snap, again)  # a second exit before the drain
        clock.advance(2 * 3600)
        await _settled(reborn, clock)
        assert runs == [job_id], "the queued retry was filed late"
    finally:
        await reborn.stop()
    later: list[str] = []
    third = await _start_again(again, later, "delivery", monkeypatch)
    try:
        await _settled(third, clock)
        assert later == [job_id], "the stored retry was filed late"
    finally:
        await third.stop()


def _fired_by_the_timer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CronJob:
    _dispatch(monkeypatch, "delivery")
    once = CronService(base_dir=tmp_path).add_job(
        "once", "m", at_ts=_START + 10, delete_after_run=True
    )
    once.last_fired_occurrence = _START + 10  # fired at its own time, exactly
    once.last_fired_schedule = schedule_identity(once)
    return once


def test_a_reopen_counts_a_timer_fire_at_the_occurrence_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    once = _fired_by_the_timer(tmp_path, monkeypatch)  # N39
    reopen_parked_one_shot(once)
    assert [c.get("queued") for c in once.delivery_claims] == [True]


def test_a_reopen_ignores_a_fire_of_the_schedule_before_a_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    once = _fired_by_the_timer(tmp_path, monkeypatch)  # N38
    once.schedule.at_ts = _START + 5  # moved earlier: its scheduler delivers the new time
    reopen_parked_one_shot(once)
    assert once.delivery_claims == []


def test_a_reopen_beside_a_cut_row_still_owed_still_queues_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    once = _fired_by_the_timer(tmp_path, monkeypatch)  # N41
    once.delivery_claims = [
        {"run": "r0", "occurrence": _START + 10, "at": _START + 20, "note": "Not run: cut"}
    ]
    reopen_parked_one_shot(once)
    assert [c.get("queued") for c in once.delivery_claims if "note" not in c] == [True]
