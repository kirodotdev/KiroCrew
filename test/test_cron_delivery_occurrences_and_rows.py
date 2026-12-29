"""Delivered schedules: an occurrence is the job's own schedule's, and no owed row is lost.

Each test below fails if the guard it names is removed. The helpers are
``test_cron_delivery``'s.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import _ADMITTED, _START, _deliver, _rows, _service, _tick

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.atomic_write import append_line
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord
from kiro_crew.cron_service import fields as fields_mod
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


def _move(tmp_path: Path, job_id: str, schedule: CronSchedule) -> None:
    """Another writer of the store gives *job_id* *schedule* (no update moves a one-shot)."""
    other = CronService(base_dir=tmp_path)
    with other._file_lock():
        other._sync_for_write()
        moved = other.get_job(job_id)
        assert moved is not None
        moved.schedule = schedule
        other._save()


# ── The occurrence belongs to the job's current schedule ──


@pytest.mark.parametrize(
    "kind, offset, expected",
    [
        ("at", 0, "ran"),
        ("at", 5, "skipped"),
        ("cron", -30, "ran"),  # 10:00:00, the expression's own minute
        ("cron", 0, "ran"),  # 10:00:30, inside that minute
        ("cron", 60 * 60, "skipped"),  # 11:00, not a minute "0 10 * * *" has
        ("every", 17, "ran"),  # an interval has no grid a delivery is checked against
    ],
)
@pytest.mark.asyncio
async def test_a_delivery_runs_only_an_occurrence_its_jobs_schedule_has(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, kind: str, offset: int, expected: str
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        if kind == "at":
            job = await svc.add_job_async("once", "m", at_ts=_START)
        elif kind == "cron":
            job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
        else:
            job = await svc.add_job_async("tick", "m", every_secs=300)
        occurrence = _START + offset
        clock.advance(max(0, offset) + 1)
        answer = await _deliver(svc, job.id, occurrence)
        assert answer.result == expected
        assert runs == ([job.id] if expected == "ran" else [])
        if expected == "skipped":
            assert answer.reason == "edited"
            summaries = [str(r.get("summary")) for r in await _rows(svc, job.id)]
            assert any("not one of the job's current schedule" in s for s in summaries), summaries
            # Decided, so a redelivery is not decided again.
            assert (await _deliver(svc, job.id, occurrence, "exec-2")).result == "already_ran"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_an_occurrence_of_the_schedule_a_cron_job_was_moved_from_does_not_run(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
        await svc.update_job_async(job.id, cron_expr="0 17 * * *")
        assert (await _deliver(svc, job.id, _START - 30)).result == "skipped"
        assert runs == []
        # The moved-from occurrence is not the newest decided: the new one still runs.
        assert svc.get_job(job.id).last_delivered_occurrence < _START - 30
        clock.advance(7 * 3600)
        assert (await _deliver(svc, job.id, _START - 30 + 7 * 3600, "exec-2")).result == "ran"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_newer_delivery_its_schedule_does_not_have_leaves_the_queued_one_owed(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from test_cron_delivery import _REFUSED

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
        assert (await _deliver(svc, job.id, _START - 30, admission=_REFUSED)).result == "queued"
        foreign = await _deliver(svc, job.id, _START + 30, "exec-2")  # 10:01
        assert (foreign.result, foreign.reason) == ("skipped", "edited")
        assert job.id in svc._delivery_queue
        await _tick(svc)
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.parametrize("second", [5.0, 0.0])
@pytest.mark.asyncio
async def test_a_one_shot_whose_consume_a_hard_exit_lost_never_runs_a_second_occurrence(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, second: float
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
    # A hard exit: the deferred consume is in memory only, so the job stays enabled.
    svc._pending_removals.clear()
    svc._held_run_records.clear()
    svc._unsettled_claims.clear()
    svc._owed_marker_rows.clear()
    await svc.stop()
    with patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: False):
        reborn = await _service(tmp_path, runs)
    try:
        await _tick(reborn)
        again = await _deliver(reborn, once.id, _START + 10 + second, "exec-2")
        assert again.result in ("skipped", "already_ran")
        assert runs == [once.id], "a one-shot ran twice"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_one_shot_stored_with_an_int_time_is_the_same_schedule_as_its_float(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from test_cron_delivery import _REFUSED

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        at = int(_START) + 10
        once = await svc.add_job_async("once", "m", at_ts=float(at))
        clock.advance(20)
        assert (await _deliver(svc, once.id, float(at), admission=_REFUSED)).result == "queued"
        _move(tmp_path, once.id, CronSchedule(kind="at", at_ts=at))  # type: ignore[arg-type]
        await _tick(svc)
        assert runs == [once.id]
    finally:
        await svc.stop()


# ── No owed row is deleted with its job ──


@pytest.mark.parametrize("history", ["files", "refused"])
@pytest.mark.asyncio
async def test_a_consumed_one_shot_keeps_a_row_decided_during_its_run(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, history: str
) -> None:
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(tmp_path, runs, gate)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        run = asyncio.ensure_future(_deliver(svc, once.id, _START + 10))
        await async_wait_until(lambda: runs)
        h = svc.get_history()
        with (
            patch("kiro_crew.cron.admission_check", return_value=_ADMITTED),
            patch.object(h, "append", return_value=False),
            patch.object(h, "file_run_sync", return_value=False),
        ):
            older = await svc.run_delivered(once.id, _START + 5, "exec-0")
        assert older.reason == "edited"  # a one-shot has one time
        refusal = (
            patch.object(h, "file_run_sync", return_value=False)
            if history == "refused"
            else patch.object(h, "file_run_sync", wraps=h.file_run_sync)
        )
        with refusal:
            gate.set()
            assert (await run).result == "ran"

            def merged() -> bool:
                job = svc.get_job(once.id)
                return job is None or job.user_paused

            # The run's merge either consumed the job or held its consume.
            await async_wait_until(merged)
        if history == "refused":
            # The consume waits for the row: the job is held, paused, its claim kept.
            held = svc.get_job(once.id)
            assert held is not None and held.user_paused
            assert any("note" in c for c in held.delivery_claims)
            await _tick(svc)
        assert svc.get_job(once.id) is None
        summaries = sorted(str(r.get("summary")) for r in await _rows(svc, once.id))
        assert len(summaries) == 2 and any("current schedule" in s for s in summaries), summaries
    finally:
        gate.set()
        await svc.stop()


@pytest.mark.asyncio
async def test_a_settle_pass_keeps_only_the_rows_history_refused(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        entries = [
            delivery_mod._row_entry(run, _START, "Not run: a test row", _START)
            for run in ("files", "refused")
        ]
        with svc._file_lock():
            svc._sync_for_write()
            stored = svc.get_job(job.id)
            assert stored is not None
            stored.delivery_claims = entries
            svc._save()
        real = svc.get_history().file_run_sync

        def only_one(record: CronRunRecord) -> bool:
            return record.run_id != "refused" and real(record)

        with patch.object(svc.get_history(), "file_run_sync", side_effect=only_one):
            assert await asyncio.to_thread(svc._settle_delivery_rows)
        assert [c["run"] for c in svc.get_job(job.id).delivery_claims] == ["refused"]
        assert [r["run_id"] for r in await _rows(svc, job.id)] == ["files"]
    finally:
        await svc.stop()


def test_completing_the_index_copies_the_runs_own_row_not_the_owed_one(tmp_path: Path) -> None:
    history = CronHistoryStore(tmp_path / "history")
    own = CronRunRecord(
        run_id="r1",
        job_id="j",
        job_name="n",
        started_at=_START,
        finished_at=_START + 42,
        duration_ms=42_000,
        status="success",
    )
    # What an append that failed on the index leaves.
    append_line(history._job_path("j"), json.dumps(own.to_dict(include_trace=True)))
    owed = CronRunRecord(run_id="r1", job_id="j", job_name="n", started_at=_START - 30)
    assert history.file_run_sync(owed)
    (indexed,) = [json.loads(line) for line in history._index_path.read_text().splitlines()]
    assert (indexed["started_at"], indexed["finished_at"], indexed["duration_ms"]) == (
        _START,
        _START + 42,
        42_000,
    )
    assert "trace" not in indexed


# ── An outcome marker stays readable ──


def test_an_outcome_marker_of_escaped_text_fits_its_readers_cap(tmp_path: Path) -> None:
    long = cron_inflight.RunOutcome(status="success", summary="\U0001f600" * 300)
    name = "\U0001f600" * 128
    assert cron_inflight.write_marker(tmp_path, "j", name, _START, run="r", outcome=long)
    (marker,) = cron_inflight.read_markers(tmp_path)
    assert marker.outcome is not None and marker.outcome.status == "success"
    assert marker.outcome.summary  # cut, not dropped


@pytest.mark.asyncio
async def test_an_outcome_rewrite_the_disk_refuses_leaves_no_marker(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    real = cron_inflight.atomic_write

    def full_for_the_outcome(path: Path, text: str, **kw: object) -> None:
        if '"outcome"' in text:
            raise OSError(28, "No space left on device")
        real(path, text, **kw)  # type: ignore[arg-type]

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
        clock.advance(20)
        with (
            patch.object(svc.get_history(), "append", return_value=False),
            patch.object(cron_inflight, "atomic_write", full_for_the_outcome),
        ):
            assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert cron_inflight.read_markers(svc._dir) == []
        # The claim is the run's only record, so the job is held, not deleted with it.
        held = CronService(base_dir=tmp_path).get_job(once.id)
        assert held is not None and held.removal_held and not held.enabled
        assert [c.get("status") for c in held.delivery_claims] == ["success"]
        await _tick(svc)  # the row files, then the job goes
        assert svc.get_job(once.id) is None
        assert [r["status"] for r in await _rows(svc, once.id)] == ["success"]
    finally:
        await svc.stop()


# ── Break-it r12 and the lanes on 6ce3b482 ──


def _utc(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def _cron_job(expr: str, zone: str) -> CronJob:
    return CronJob(
        id="j",
        name="n",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr=expr),
        timezone=zone,
    )


@pytest.mark.parametrize(
    "zone, expr, first, second",
    [
        # A local time a fall-back change repeats: before the shift, then after it.
        ("America/Los_Angeles", "30 1 * * *", "2027-11-07T08:30", "2027-11-07T09:30"),
        ("Europe/Berlin", "30 2 * * *", "2027-10-31T00:30", "2027-10-31T01:30"),
        ("Australia/Sydney", "30 2 * * *", "2027-04-03T15:30", "2027-04-03T16:30"),
    ],
)
def test_a_cron_time_a_fall_back_change_repeats_is_its_schedules_in_either_instance(
    zone: str, expr: str, first: str, second: str
) -> None:
    # A cloud scheduler fires the instance after the shift; croniter steps to the first.
    job = _cron_job(expr, zone)
    for instance in (first, second):
        assert delivery_mod._occurrence_key(job, _utc(instance)) == _utc(instance)
    # The hour itself still holds no other minute of the expression.
    assert delivery_mod._occurrence_key(job, _utc(second) + 60) is None


@pytest.mark.parametrize(
    "zone, gap, after",
    [
        # 02:30 does not exist on a spring-forward day; 03:30 is the instant after the gap.
        ("America/Los_Angeles", "2027-03-14T10:30", "2027-03-14T10:15"),
        ("Europe/Berlin", "2027-03-28T01:30", "2027-03-28T01:15"),
    ],
)
def test_a_spring_forward_gap_holds_no_occurrence_and_the_hour_after_it_its_own(
    zone: str, gap: str, after: str
) -> None:
    # A cloud scheduler skips a time the gap removes, so no minute stands for it; the
    # minute before 03:30 (which croniter given an aware time would take) is no 02:30.
    nightly = _cron_job("30 2 * * *", zone)
    assert delivery_mod._occurrence_key(nightly, _utc(gap)) is None
    assert delivery_mod._occurrence_key(nightly, _utc(gap) - 60) is None
    hourly = _cron_job("15 * * * *", zone)
    assert delivery_mod._occurrence_key(hourly, _utc(after)) == _utc(after)
    assert delivery_mod._occurrence_key(hourly, _utc(after) - 60) is None


@pytest.mark.asyncio
async def test_a_delivery_in_the_repeated_fall_back_hour_runs(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async(
            "nightly", "m", cron_expr="30 1 * * *", timezone="America/Los_Angeles"
        )
        fired = _utc("2027-11-07T09:30")  # 01:30 PST, the instance after the shift
        clock.advance(fired - _START + 5)
        assert (await _deliver(svc, job.id, fired)).result == "ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.parametrize("kind", ["cron", "at"])
@pytest.mark.asyncio
async def test_two_spellings_of_one_occurrence_run_it_once(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, kind: str
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        if kind == "cron":
            job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
            first, second = _START - 30, _START  # 10:00:00 and 10:00:30
        else:
            job = await svc.add_job_async("once", "m", at_ts=_START + 0.5)
            first, second = _START, _START + 0.9  # the one second, spelled twice
        clock.advance(1)
        assert (await _deliver(svc, job.id, first)).result == "ran"
        assert (await _deliver(svc, job.id, second, "exec-2")).result == "already_ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_retry_waits_out_its_failure_backoff_and_then_runs(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from test_cron_delivery import _held_on_job, _retire_real_timer

    runs: list[str] = []
    held = [True]
    svc = CronService(base_dir=tmp_path, on_job=_held_on_job(runs, held))
    await svc.start()
    await _retire_real_timer(svc)
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10)
        clock.advance(20)
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
        assert once.id in svc._delivery_queue
        held[0] = False

        def streak(failures: int) -> None:
            other = CronService(base_dir=tmp_path)
            with other._file_lock():
                other._sync_for_write()
                stored = other.get_job(once.id)
                assert stored is not None
                stored.consecutive_failures = failures
                stored.last_run_ts = clock.time() if failures else stored.last_run_ts
                other._save()

        # An install that keeps failing grows the streak past the backoff threshold.
        streak(8)
        await _tick(svc)
        assert runs == [], "the held retry ran inside its failure backoff"
        assert once.id in svc._delivery_queue
        assert not any("note" in c for c in svc.get_job(once.id).delivery_claims)
        streak(0)
        await _tick(svc)
        assert runs == [once.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_done_removal_with_no_held_record_persists_its_pause(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
    with patch.object(svc.get_history(), "append", return_value=False):
        assert (await _deliver(svc, job.id, _START - 30)).result == "ran"
    assert not svc._held_run_records
    svc.defer_removal(job.id)  # a script's Done(), with no held run record to save
    with patch.object(svc.get_history(), "file_run_sync", return_value=False):
        await asyncio.to_thread(svc._tick_scan_locked)
    on_disk = CronService(base_dir=tmp_path).get_job(job.id)
    assert on_disk is not None and on_disk.user_paused and on_disk.removal_held
    # A hard exit, then the next day's occurrence.
    svc._pending_removals.clear()
    await svc.stop()
    with patch.object(cron_inflight.RunningMarker, "owner_alive", lambda self: False):
        reborn = await _service(tmp_path, runs)
    try:
        clock.advance(86400)
        assert (await _deliver(reborn, job.id, _START - 30 + 86400, "exec-2")).result != "ran"
        assert runs == [job.id]
        # The held consume is the store's: the first drain finishes it.
        await _tick(reborn)
        assert reborn.get_job(job.id) is None
    finally:
        await reborn.stop()


@pytest.mark.parametrize("restart", [False, True], ids=["live", "restarted"])
@pytest.mark.asyncio
async def test_a_held_one_shot_moved_to_a_new_time_runs_at_it(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, restart: bool
) -> None:
    from test_cron_delivery_settle import _consumed_with_failed_append

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
    with patch.object(svc.get_history(), "file_run_sync", return_value=False):
        await asyncio.to_thread(svc._tick_scan_locked)
    assert CronService(base_dir=tmp_path).get_job(once.id).user_paused
    if restart:
        svc._pending_removals.clear()
        await svc.stop()
    _move(tmp_path, once.id, CronSchedule(kind="at", at_ts=_START + 3600))
    if restart:
        svc = await _service(tmp_path, runs)
    try:
        await _tick(svc)
        moved = svc.get_job(once.id)
        assert moved is not None and not moved.user_paused and not moved.removal_held
        clock.advance(3600)
        assert (await _deliver(svc, once.id, _START + 3600, "exec-new")).result == "ran"
        assert runs == [once.id, once.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_hold_that_lasts_writes_the_store_and_warns_once(
    tmp_path: Path, clock: ManualClock, delivery_mode: None, caplog: pytest.LogCaptureFixture
) -> None:
    from test_cron_delivery_settle import _consumed_with_failed_append

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        once = await _consumed_with_failed_append(svc, clock, merge_busy=True)
        saves: list[int] = []
        real = svc._save

        def counted(*args: object, **kwargs: object) -> None:
            saves.append(1)
            real(*args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.object(svc.get_history(), "file_run_sync", return_value=False),
            patch.object(svc, "_save", counted),
            caplog.at_level("WARNING", logger="kiro_crew.cron"),
        ):
            for _ in range(4):
                await asyncio.to_thread(svc._tick_scan_locked)
        held = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.cron"
            and "held until their history rows" in r.getMessage()
            and once.id in r.getMessage()
        ]
        assert len(held) == 1
        assert len(saves) <= 2, saves  # the hold, and the busy merge's held run record
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_consumed_one_shot_cut_between_its_merge_and_its_row_is_filed_as_it_ended(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from test_cron_delivery_settle import _reborn_rows_and_alerts

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    at_the_append: list[str] = []

    async def cut_here(record: CronRunRecord) -> bool:
        # The process ends here: the merge has deleted the job, the row is not written.
        at_the_append.extend(p.read_text() for p in cron_inflight.running_dir(tmp_path).iterdir())
        return False

    with patch.object(svc.get_history(), "append", cut_here):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    assert svc.get_job(once.id) is None
    (marker,) = at_the_append
    assert json.loads(marker).get("outcome", {}).get("status") == "success"
    assert "notice" not in json.loads(marker)
    svc._owed_marker_rows.clear()
    await svc.stop()
    rows, alerts, _job = await _reborn_rows_and_alerts(tmp_path, runs, once.id)
    assert [status for status, _, _ in rows] == ["success"]
    assert alerts == [], "the owner was told a run that succeeded was interrupted"


@pytest.mark.asyncio
async def test_a_queued_delivery_is_kept_under_its_occurrence_not_its_spelling(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    from test_cron_delivery import _REFUSED

    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
        assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"
        assert svc._delivery_queue[job.id].occurrence == _START - 30
        again = await _deliver(svc, job.id, _START - 30, "exec-2", admission=_REFUSED)
        assert again.result == "queued"
        # The scheduler's own retry, spelled as it first was, still reads as queued.
        retry = await _deliver(svc, job.id, _START, "exec-1", admission=_REFUSED)
        assert retry.result == "queued"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_an_older_occurrence_the_schedule_lacks_is_named_so_not_superseded(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
        assert (await _deliver(svc, job.id, _START - 30)).result == "ran"
        older = await _deliver(svc, job.id, _START - 1800, "exec-2")  # 09:30
        assert (older.result, older.reason) == ("skipped", "edited")
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_retried_row_keeps_the_runs_own_times(
    tmp_path: Path, clock: ManualClock, delivery_mode: None
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        clock.advance(40)  # the run starts 40 s after its occurrence
        with patch.object(svc.get_history(), "append", return_value=False):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        (entry,) = svc.get_job(job.id).delivery_claims
        assert entry["started_at"] >= _START + 40
        # Kept by the store too, for a pass after a restart.
        (stored,) = CronService(base_dir=tmp_path).get_job(job.id).delivery_claims
        assert (stored["started_at"], stored["duration_ms"]) == (
            entry["started_at"],
            entry["duration_ms"],
        )
        await _tick(svc)
        (row,) = await _rows(svc, job.id)
        assert row["started_at"] == entry["started_at"] and row["started_at"] != _START
        assert row["status"] == "success"
    finally:
        await svc.stop()
