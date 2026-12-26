"""A delivered run whose merge did not land, a resume that reopens a parked one-shot,
and the edges of the start settle.

The merge marks its run's claim ``merged`` in its own write; a filed row does not say
the merge landed, since a busy store refuses the merge and the row is appended anyway.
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

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight, host_timezone
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.service import delivery as delivery_mod
from kiro_crew.cron_service.service.stall_breaker import unknown_outcome_note
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)
    return clock


async def _paying_service(base: Path, runs: list[str], fails: bool) -> CronService:
    async def on_job(job: CronJob) -> None:
        runs.append(job.id)
        if fails:
            raise RuntimeError("the agent failed")

    svc = CronService(base_dir=base, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    return svc


def _busy_merge(self: CronService, job: object) -> None:
    raise CronStoreBusy("the store lock is busy")


async def _settled(reborn: CronService, clock: ManualClock) -> None:
    for _ in range(3):
        clock.advance(30)
        await _tick(reborn)


# ── A1: a busy merge, the row lands, the process ends ──


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_failed_one_shot_whose_merge_was_busy_is_parked_once_its_row_landed(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _paying_service(live, runs, fails=True)
    real_append = CronHistoryStore.append

    async def append_then_exit(self: CronHistoryStore, record: CronRunRecord) -> bool:
        written = await real_append(self, record)
        shutil.copytree(live, snap)  # the process ends right after the row
        return written

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        patch.object(CronService, "_merge_job_result", _busy_merge),
        patch.object(CronHistoryStore, "append", append_then_exit),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    await svc.stop()
    on_disk = CronService(base_dir=snap).get_job(once.id)
    assert on_disk is not None and on_disk.enabled and not on_disk.auto_paused
    assert [c.get("merged") for c in on_disk.delivery_claims] == [None]
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        await _settled(reborn, clock)
        if mode == "delivery":
            assert (await _deliver(reborn, once.id, _START + 10, "exec-2")).result == "already_ran"
        kept = reborn.get_job(once.id)
        assert kept is not None and kept.auto_paused and not kept.enabled
        assert "the agent failed" in str(kept.last_error)
        assert kept.delivery_claims == []
        assert [r["status"] for r in await _rows(reborn, once.id)] == ["failure"]
        assert runs == [once.id], "a failed one-shot ran twice"
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_failed_one_shot_whose_merge_and_row_were_both_refused_is_parked(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The claim turned into the failure row it owes, in a write that also carried the
    # held run record (the failure's park): the next start files it and runs nothing.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _paying_service(live, runs, fails=True)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        patch.object(CronService, "_merge_job_result", _busy_merge),
        patch.object(CronHistoryStore, "append", return_value=False),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    shutil.copytree(live, snap)
    (owed,) = CronService(base_dir=snap).get_job(once.id).delivery_claims
    assert owed.get("status") == "failure"
    for state in (svc._pending_removals, svc._owed_marker_rows, svc._unsettled_claims):
        state.clear()
    await svc.stop()
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        await _settled(reborn, clock)
        kept = reborn.get_job(once.id)
        assert kept is not None and kept.auto_paused and not kept.enabled
        assert [r["status"] for r in await _rows(reborn, once.id)] == ["failure"]
        assert runs == [once.id], "a failed one-shot ran twice"
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_one_shot_whose_merge_was_busy_keeps_its_claim_until_the_merge_lands(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The run succeeded and its row landed, but the store refused its merge: the run
    # must not drop its claim, which is what tells the next start the job still stands.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _paying_service(live, runs, fails=False)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch.object(CronService, "_merge_job_result", _busy_merge):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    shutil.copytree(live, snap)  # the process ends after the run's own settle
    _drop = (svc._pending_removals, svc._owed_marker_rows, svc._unsettled_claims)
    on_disk = CronService(base_dir=snap).get_job(once.id)
    assert on_disk is not None and len(on_disk.delivery_claims) == 1
    for state in _drop:
        state.clear()
    await svc.stop()
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        # Held from the start's own write: no tick may run it before the drain removes it.
        held = reborn.get_job(once.id)
        assert held is not None and not held.enabled and held.removal_held
        await _settled(reborn, clock)
        assert reborn.get_job(once.id) is None, "a one-shot that ran was not consumed"
        assert runs == [once.id], "a one-shot ran twice"
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_kept_claim_settles_once_the_busy_merge_lands(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The claim goes only in a write that carries the run's merge too: the held record
    # is applied to every write after the refused one.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _paying_service(tmp_path, runs, fails=False)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        clock.advance(20)
        with patch.object(CronService, "_merge_job_result", _busy_merge):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        (claim,) = CronService(base_dir=tmp_path).get_job(job.id).delivery_claims
        assert claim.get("merged") is None
        await _tick(svc)
        stored = CronService(base_dir=tmp_path).get_job(job.id)
        assert stored.delivery_claims == []
        assert (stored.last_run_ts or 0.0) >= claim["at"], "the claim went before the merge"
        assert not svc._unsettled_claims
    finally:
        await svc.stop()


# ── B1: a resume of a parked one-shot runs it once ──


async def _parked_by_settle(tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, runs: list[str], mode: str):  # type: ignore[no-untyped-def]
    _dispatch(monkeypatch, "delivery")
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
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    await _settled(reborn, clock)
    return reborn, once.id, snap


async def _parked_by_breaker(tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, runs: list[str], mode: str):  # type: ignore[no-untyped-def]
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    gate = asyncio.Event()
    svc = await _service(live, runs, gate)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        assert (await svc.run_delivered(once.id, _START + 10, "exec-1")).result == "ran"
    # The snapshot is taken mid-run, with the run's marker on disk, or the test fails.
    await async_wait_until(lambda: bool(runs) and bool(cron_inflight.read_markers(live)))
    shutil.copytree(live, snap)
    assert len(cron_inflight.read_markers(snap)) == 1
    gate.set()
    await svc.stop()
    runs.clear()
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    await _settled(reborn, clock)
    return reborn, once.id, snap


@pytest.mark.parametrize("by", ["settle", "breaker"])
@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_resume_of_a_parked_one_shot_runs_it_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str, by: str
) -> None:
    runs: list[str] = []
    park = _parked_by_settle if by == "settle" else _parked_by_breaker
    reborn, job_id, _snap = await park(tmp_path, clock, monkeypatch, runs, mode)
    try:
        parked = reborn.get_job(job_id)
        assert parked is not None and parked.auto_paused
        assert parked.last_error == unknown_outcome_note(job_id)
        assert await reborn.enable_job_async(job_id, True)
        await _settled(reborn, clock)
        if mode == "delivery":
            assert (await _deliver(reborn, job_id, _START + 10, "exec-3")).result != "ran"
            await _settled(reborn, clock)
        assert runs == [job_id], "a resumed one-shot did not run exactly once"
        assert reborn.get_job(job_id) is None
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_resume_written_by_another_process_runs_the_parked_one_shot_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `kirocrew cron resume` writes the store itself: the gateway's tick finds the
    # queued claim that write added and runs it.
    runs: list[str] = []
    reborn, job_id, snap = await _parked_by_settle(tmp_path, clock, monkeypatch, runs, "delivery")
    try:
        assert CronService(base_dir=snap).enable_job(job_id, True)
        await _settled(reborn, clock)
        assert runs == [job_id]
        assert reborn.get_job(job_id) is None
    finally:
        await reborn.stop()


def test_a_resume_of_a_one_shot_still_to_be_delivered_queues_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Its occurrence is not decided: the scheduler delivers it at its time.
    _dispatch(monkeypatch, "delivery")
    svc = CronService(base_dir=tmp_path)
    once = svc.add_job("once", "m", at_ts=_START + 3600, delete_after_run=True)

    def failed_earlier(stored: CronJob) -> None:
        stored.enabled, stored.auto_paused = False, True

    _edit(tmp_path, once.id, failed_earlier)
    assert CronService(base_dir=tmp_path).enable_job(once.id, True)
    assert CronService(base_dir=tmp_path).get_job(once.id).delivery_claims == []


@pytest.mark.asyncio
async def test_a_run_whose_merge_landed_drops_its_claim_with_its_row(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    svc = await _paying_service(tmp_path, [], fails=False)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        clock.advance(20)
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        assert CronService(base_dir=tmp_path).get_job(job.id).delivery_claims == []
        assert not svc._unsettled_claims
    finally:
        await svc.stop()


def test_a_resume_under_the_timer_queues_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "timer")
    svc = CronService(base_dir=tmp_path)
    once = svc.add_job("once", "m", at_ts=_START + 10, delete_after_run=True)

    def parked(stored: CronJob) -> None:
        stored.enabled, stored.auto_paused = False, True
        stored.last_delivered_occurrence = _START + 10
        stored.decided_occurrences = [_START + 10]

    _edit(tmp_path, once.id, parked)
    assert CronService(base_dir=tmp_path).enable_job(once.id, True)
    assert CronService(base_dir=tmp_path).get_job(once.id).delivery_claims == []


# ── D1: one unreadable history file does not hold every delivery off ──


@pytest.mark.asyncio
async def test_a_seed_read_that_fails_skips_only_that_job(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    legacy = await svc.add_job_async("legacy", "m", cron_expr="0 10 * * *", timezone="UTC")
    other = await svc.add_job_async("other", "m", every_secs=300)
    await svc.stop()

    def older_build(stored: CronJob) -> None:
        stored.last_run_ts = _START - 3600

    _edit(tmp_path, legacy.id, older_build)
    real = CronHistoryStore.last_started_sync

    def unreadable(self: CronHistoryStore, job_id: str, trigger: str) -> float:
        if job_id == legacy.id:
            raise PermissionError(13, "Permission denied")
        return real(self, job_id, trigger)

    _dispatch(monkeypatch, "delivery")
    with patch.object(CronHistoryStore, "last_started_sync", unreadable):
        svc = await _service(tmp_path, runs)
        try:
            assert svc._deliveries_ready
            assert (await _deliver(svc, other.id, _START)).result == "ran"
            assert svc.get_job(legacy.id).last_fired_occurrence == 0.0
        finally:
            await svc.stop()


# ── The start settle's edges ──


async def _cut_before_launch(tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, runs: list[str], **job_kw: object):  # type: ignore[no-untyped-def]
    _dispatch(monkeypatch, "delivery")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, **job_kw)
    clock.advance(20)
    with patch.object(CronService, "_launch_delivered", lambda self, job, claim: None):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    shutil.copytree(live, snap)
    svc._claims.clear()
    await svc.stop()
    return once.id, snap


@pytest.mark.asyncio
async def test_a_parked_job_keeps_its_own_pause_and_note(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    job_id, snap = await _cut_before_launch(
        tmp_path, clock, monkeypatch, runs, delete_after_run=True
    )

    def already_parked(stored: CronJob) -> None:
        stored.enabled, stored.auto_paused = False, True
        stored.last_status, stored.last_error, stored.last_run_ts = "error", "parked before", 5.0

    _edit(snap, job_id, already_parked)
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        kept = reborn.get_job(job_id)
        assert kept.last_error == "parked before" and kept.last_run_ts == 5.0
        (row,) = await _rows(reborn, job_id)
        assert "outcome unknown" in str(row.get("summary"))
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_one_shot_moved_since_its_claim_is_not_parked_and_runs_at_its_new_time(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    job_id, snap = await _cut_before_launch(
        tmp_path, clock, monkeypatch, runs, delete_after_run=True
    )

    def moved(stored: CronJob) -> None:
        stored.schedule = CronSchedule(kind="at", at_ts=_START + 3600)

    _edit(snap, job_id, moved)
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        kept = reborn.get_job(job_id)
        assert kept.enabled and not kept.auto_paused
        clock.advance(3600)
        assert (await _deliver(reborn, job_id, _START + 3600, "exec-new")).result == "ran"
        assert runs == [job_id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_one_shot_without_delete_after_run_is_not_parked_by_a_cut_claim(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The breaker's own boundary (``_parks_cut``), kept as on main.
    runs: list[str] = []
    job_id, snap = await _cut_before_launch(tmp_path, clock, monkeypatch, runs)
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        kept = reborn.get_job(job_id)
        assert not kept.auto_paused
        (row,) = await _rows(reborn, job_id)
        assert "Not run" in str(row.get("summary"))
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_park_stamps_the_claims_time_and_is_audited(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    job_id, snap = await _cut_before_launch(
        tmp_path, clock, monkeypatch, runs, delete_after_run=True
    )
    (claim,) = CronService(base_dir=snap).get_job(job_id).delivery_claims
    audited: list[str] = []
    with patch.object(
        CronJob, "_audit_pause_change", lambda self, outcome: audited.append(outcome)
    ):
        reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        parked = reborn.get_job(job_id)
        assert parked.last_run_ts >= claim["at"]
        assert parked.last_error == unknown_outcome_note(job_id)
        assert audited == ["auto_paused_cut_run"]
    finally:
        await reborn.stop()


def test_a_settle_whose_write_fails_leaves_every_job_as_the_store_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A cut one-shot's claim (park), and a legacy job's fire (seed), then a refused write.
    svc = CronService(base_dir=tmp_path)
    once = svc.add_job("once", "m", at_ts=_START + 10, delete_after_run=True)
    legacy = svc.add_job("legacy", "m", cron_expr="0 10 * * *", timezone="UTC")
    claim = {"run": "r1", "occurrence": _START + 10, "delivery_id": "d", "at": _START + 20}

    def cut(stored: CronJob) -> None:
        stored.delivery_claims = [claim]
        stored.last_delivered_occurrence = _START + 10

    def older_build(stored: CronJob) -> None:
        stored.last_run_ts = _START - 3600

    _edit(tmp_path, once.id, cut)
    _edit(tmp_path, legacy.id, older_build)
    assert svc.get_history().append_sync(
        CronRunRecord(
            run_id="old",
            job_id=legacy.id,
            job_name="legacy",
            trigger="scheduled",
            started_at=_START - 3600,
            finished_at=_START - 3590,
            status="success",
        )
    )
    reader = CronService(base_dir=tmp_path)
    reader._dispatch = delivery_mod.CRON_DISPATCH_DELIVERY
    with patch.object(CronService, "_save", side_effect=CronStoreBusy("busy")):
        assert reader._settle_cut_deliveries() == (False, [])
    job = reader.get_job(once.id)
    assert job.enabled and not job.auto_paused and job.delivery_claims == [claim]
    assert reader.get_job(legacy.id).last_fired_occurrence == 0.0
    assert reader._settle_cut_deliveries()[0] is True
    assert reader.get_job(once.id).auto_paused
    assert reader.get_job(legacy.id).last_fired_occurrence == _START - 3600


# ── GPT F2: a restart into timer mode files what was queued ──


@pytest.mark.asyncio
async def test_a_queued_delivery_is_filed_when_the_gateway_restarts_on_its_own_timer(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="UTC")
    assert (await _deliver(svc, job.id, _START - 30, admission=_REFUSED)).result == "queued"
    await svc.stop()
    _dispatch(monkeypatch, "timer")
    svc = await _service(tmp_path, runs)
    try:
        assert not svc._delivery_queue
        assert svc.get_job(job.id).delivery_claims == []
        (row,) = await _rows(svc, job.id)
        assert "own timer" in str(row.get("summary"))
    finally:
        await svc.stop()
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        assert (await _deliver(svc, job.id, _START - 30, "exec-2")).result == "already_ran"
        assert runs == []
    finally:
        await svc.stop()


# ── GPT F3: a Cancel during a delivery's decision ──


# ── GPT F6: a queued local-zone entry after the host moved ──


@pytest.mark.asyncio
async def test_a_queued_local_zone_delivery_is_edited_once_the_host_zone_moves(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    zone = ["UTC"]
    monkeypatch.setattr(host_timezone, "published_host_timezone", lambda: zone[0])
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    try:
        job = await svc.add_job_async("daily", "m", cron_expr="0 10 * * *", timezone="local")
        assert (await _deliver(svc, job.id, _START - 30, admission=_REFUSED)).result == "queued"
        zone[0] = "America/Chicago"  # 10:00 UTC is 04:00 there, which the schedule does not name
        await _tick(svc)
        assert runs == []
        (row,) = await _rows(svc, job.id)
        assert row["status"] == "cancelled"
    finally:
        await svc.stop()


# ── GPT F9: one failing marker row does not stop the others ──


@pytest.mark.asyncio
async def test_a_failing_marker_row_does_not_hold_the_next_one(tmp_path: Path) -> None:
    svc = await _service(tmp_path, [])
    try:
        first = CronRunRecord(run_id="r1", job_id="j1", job_name="a", status="success")
        second = CronRunRecord(run_id="r2", job_id="j2", job_name="b", status="success")
        svc._owed_marker_rows.update({"r1": ("j1", first), "r2": ("j2", second)})
        real = CronHistoryStore.file_run_sync

        def first_fails(self: CronHistoryStore, record: CronRunRecord) -> bool:
            return False if record.run_id == "r1" else real(self, record)

        with patch.object(CronHistoryStore, "file_run_sync", first_fails):
            await svc._settle_ended_deliveries()
        assert set(svc._owed_marker_rows) == {"r1"}
    finally:
        svc._owed_marker_rows.clear()
        await svc.stop()


# ── GPT F10: a recovered outcome row keeps its duration ──


@pytest.mark.asyncio
async def test_a_recovered_outcome_row_says_how_long_the_run_took(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    await svc.stop()
    cron_inflight.write_marker(
        tmp_path,
        once.id,
        once.name,
        _START,
        run="ended",
        trigger="delivered",
        outcome=cron_inflight.RunOutcome(status="success", finished_at=_START + 5),
    )
    reborn = await _next_start(tmp_path, runs, "delivery", monkeypatch)
    try:
        (row,) = await _rows(reborn, once.id)
        assert row["duration_ms"] == 5000
    finally:
        await reborn.stop()
