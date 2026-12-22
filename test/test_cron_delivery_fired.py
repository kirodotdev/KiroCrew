"""Delivered schedules: the timer era's fires, read by a delivery after a switch of mode.

``CronJob.last_fired_occurrence`` names the occurrence the timer last fired a job for;
after a switch to ``cron.dispatch = delivery`` a delivery of it, or of anything older,
is the timer era's and answers ``already_ran``. Each test below fails if the guard it
names is removed. Helpers are ``test_cron_delivery``'s and ``test_cron_delivery_breaker_hold``'s.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_delivery import _ADMITTED, _START, _deliver, _rows, _service, _tick
from test_cron_delivery_breaker_hold import _cut_before_merge, _dispatch, _edit, _next_start

import kiro_crew.cron as cron_mod
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.schedule import schedule_identity
from kiro_crew.cron_service.store import _delivery_claims_field
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


def _clock_at(monkeypatch: pytest.MonkeyPatch, t0: float, jitter: float = 0.0) -> ManualClock:
    clk = ManualClock(start=t0)
    clk.install(monkeypatch, cron_mod)
    clk.install(monkeypatch, fields_mod)
    monkeypatch.setattr(CronService, "_compute_jitter", lambda *a, **k: jitter)
    return clk


@pytest.mark.asyncio
async def test_a_late_ticks_skipped_minute_is_decided_after_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The 09:30 tick never came; the 09:31:05 tick runs the skipped 09:30. The timer
    # records that minute, so the scheduler's 09:30 after the switch ran already.
    t0 = datetime(2027, 11, 10, 17, 29, 50, tzinfo=timezone.utc).timestamp()  # 09:29:50 PST
    clk = _clock_at(monkeypatch, t0)
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async(
        "daily", "m", cron_expr="30 9 * * *", timezone="America/Los_Angeles"
    )
    await _tick(svc)
    clk.advance(75)
    await _tick(svc)
    assert runs == [job.id]
    assert svc.get_job(job.id).last_fired_occurrence == t0 + 10
    await svc.stop()
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        assert (await _deliver(svc, job.id, t0 + 10, "exec-0930")).result == "already_ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.parametrize("how", ["hard", "graceful"])
@pytest.mark.asyncio
async def test_a_run_stopped_in_its_jitter_wait_is_the_timer_eras_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    # Nothing ran, but the occurrence is the timer era's: its delivery after the switch
    # is answered ``already_ran``, its row says it did not start, and it never runs.
    t0 = datetime(2027, 11, 10, 17, 29, 0, tzinfo=timezone.utc).timestamp()
    clk = _clock_at(monkeypatch, t0, jitter=600.0)
    _dispatch(monkeypatch, "timer")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    runs: list[str] = []
    in_jitter = asyncio.Event()

    async def jitter_wait(jitter: float, **_: object) -> None:
        in_jitter.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cron_mod, "_sleep_out_jitter", jitter_wait)
    svc = await _service(live, runs)
    job = await svc.add_job_async(
        "daily", "m", cron_expr="30 9 * * *", timezone="America/Los_Angeles"
    )
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        for _ in range(3):
            clk.advance(30)
            await svc._on_timer()
            if in_jitter.is_set():
                break
    await asyncio.wait_for(in_jitter.wait(), 30)
    await async_wait_until(lambda: cron_inflight._all_markers(live))
    if how == "hard":
        shutil.copytree(live, snap)
        await svc.stop()
        reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    else:
        await svc.stop()
        reborn = await _next_start(live, runs, "delivery", monkeypatch)
    try:
        await _tick(reborn)
        occurrence = t0 + 60
        assert reborn.get_job(job.id).last_fired_occurrence == occurrence
        assert (await _deliver(reborn, job.id, occurrence, "exec-cloud")).result == "already_ran"
        assert runs == []
        assert [r["status"] for r in await _rows(reborn, job.id)] == ["cancelled"]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_cut_runs_older_fired_occurrence_does_not_lower_the_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A marker a run left long ago, filed only now, names an older fire than the job's.
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("daily", "m", cron_expr="30 9 * * *", timezone="UTC")

    def fired_late(stored: CronJob) -> None:
        stored.last_fired_occurrence = _START + 86400

    _edit(tmp_path, job.id, fired_late)
    cron_inflight.write_marker(
        tmp_path, job.id, job.name, _START, run="old", trigger="scheduled", fired_occurrence=_START
    )
    await svc.stop()
    reborn = await _next_start(tmp_path, runs, "timer", monkeypatch)
    try:
        assert cron_inflight.read_markers(tmp_path) == []
        assert reborn.get_job(job.id).last_fired_occurrence == _START + 86400
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_paused_hold_lifted_by_a_move_keeps_the_owners_pause(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The owner paused the one-shot during its run; the next start holds it; another
    # process moves it before the first drain, which lifts the hold, not the pause.
    runs: list[str] = []
    job_id, snap = await _cut_before_merge(tmp_path, clock, monkeypatch, runs)

    def pause(job: CronJob) -> None:
        job.enabled, job.user_paused, job.user_pause_requested = False, True, True

    _edit(snap, job_id, pause)
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    later = _START + 3600
    try:
        held = reborn.get_job(job_id)
        assert held is not None and held.removal_held and held.user_pause_requested

        def move(job: CronJob) -> None:
            job.schedule = CronSchedule(kind="at", at_ts=later)

        _edit(snap, job_id, move)
        for _ in range(2):
            clock.advance(30)
            await _tick(reborn)
        lifted = reborn.get_job(job_id)
        assert lifted is not None and not lifted.removal_held
        assert lifted.user_paused and not lifted.enabled
        clock.advance(later - clock.time() + 5)
        if mode == "delivery":
            assert (await _deliver(reborn, job_id, later, "exec-new")).result != "ran"
        else:
            await _tick(reborn)
        assert runs == [job_id], "a one-shot the owner paused ran"
    finally:
        await reborn.stop()


# ── Lanes on 2a501661 ──


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_an_interval_occurrence_the_timer_ran_is_decided_after_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # The timer runs an hourly job; the scheduler's grid names an instant 23 s later.
    # (Near the real clock: a run stamps its interval's start from it.)
    t0 = _START
    clk = _clock_at(monkeypatch, t0)
    _dispatch(monkeypatch, "timer")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    job = await svc.add_job_async("hourly", "m", every_secs=3600)

    def due_now(stored: CronJob) -> None:
        stored.last_run_ts = t0 - 3600 + 17

    _edit(tmp_path, job.id, due_now)
    seen = []
    for _ in range(3):
        clk.advance(10)
        await _tick(svc)
        seen.append(len(runs))
    assert runs == [job.id], seen
    fired = CronService(base_dir=tmp_path).get_job(job.id).last_fired_occurrence
    assert fired > t0
    await svc.stop()
    _dispatch(monkeypatch, "delivery")
    svc = await _service(tmp_path, runs)
    try:
        grid = fired + 23
        clk.advance(30)
        assert (await _deliver(svc, job.id, grid, "exec-cloud")).result == "already_ran"
        # The next hour is its own occurrence.
        clk.advance(3600)
        assert (await _deliver(svc, job.id, grid + 3600, "exec-next")).result == "ran"
        assert runs == [job.id, job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_one_shot_whose_outcome_marker_did_not_land_keeps_its_claim_through_an_exit(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The outcome write fails and the process ends between the merge and the row: the
    # merge held the consume, so the claim is still there for the next start to file.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    real_write = cron_inflight.atomic_write
    snap = tmp_path / "snap"
    live = tmp_path / "live"
    live.mkdir()

    def full_for_the_outcome(path: Path, text: str, **kw: object) -> None:
        if '"outcome"' in text:
            raise OSError(28, "No space left on device")
        real_write(path, text, **kw)  # type: ignore[arg-type]

    svc = await _service(live, runs)

    async def exit_at_the_row(record: object) -> bool:
        # A tick's drain first, between the merge and the row: the run's claim is
        # still unsettled, so it must not take the job, then the process ends.
        svc._tick_scan_locked()
        shutil.copytree(live, snap)
        return False

    once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)
    clock.advance(20)
    with (
        patch.object(cron_inflight, "atomic_write", full_for_the_outcome),
        patch.object(svc.get_history(), "append", exit_at_the_row),
    ):
        assert (await _deliver(svc, once.id, _START + 10)).result == "ran"
    svc._pending_removals.clear()
    await svc.stop()
    for mode in ("timer",):
        reborn = await _next_start(snap, runs, mode, monkeypatch)
        try:
            for _ in range(3):
                clock.advance(30)
                await _tick(reborn)
            rows = await _rows(reborn, once.id)
            assert len(rows) == 1, "the run left no record"
            assert runs == [once.id], "a one-shot ran twice"
            assert reborn.get_job(once.id) is None
        finally:
            await reborn.stop()


@pytest.mark.asyncio
async def test_an_interval_run_cut_mid_run_is_decided_after_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clk = _clock_at(monkeypatch, _START)
    _dispatch(monkeypatch, "timer")
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    runs: list[str] = []
    gate = asyncio.Event()
    svc = await _service(live, runs, gate)
    job = await svc.add_job_async("hourly", "m", every_secs=3600)

    def due_now(stored: CronJob) -> None:
        # The previous hour's fire is recorded, so only the cut run's marker can carry
        # this one (a store with no fire at all is seeded from its history instead).
        stored.last_run_ts = _START - 3600 + 5
        stored.last_fired_occurrence = _START - 3600 + 5
        stored.last_fired_schedule = schedule_identity(stored)

    _edit(live, job.id, due_now)
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        clk.advance(10)
        await svc._on_timer()
        await async_wait_until(lambda: runs)
    await async_wait_until(lambda: cron_inflight.read_markers(live))
    shutil.copytree(live, snap)  # the process ends mid-run
    gate.set()
    await svc.stop()
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        fired = reborn.get_job(job.id).last_fired_occurrence
        assert fired == _START + 10
        assert (await _deliver(reborn, job.id, fired + 20, "exec-cloud")).result == "already_ran"
        assert runs == [job.id]
    finally:
        await reborn.stop()


def test_a_restored_store_keeps_its_claims_bounded() -> None:
    claims = [
        {"run": "x" * 500, "occurrence": 1.0, "at": 1.0},  # no token this code writes
        {"run": "r1", "occurrence": 1.0, "at": 1.0, "delivery_id": "d" * 5000},
        {"run": "r2", "occurrence": 1.0, "at": 2.0, "note": "n" * 50_000},
        *({"run": f"q{i}", "occurrence": 1.0, "at": 10.0 + i} for i in range(40)),
    ]
    kept = _delivery_claims_field(claims)
    assert len(kept) <= 32
    assert all(len(c["run"]) <= 64 for c in kept)
    assert all(len(c["delivery_id"]) <= 256 for c in kept)
    assert all(len(c.get("note", "")) <= 2000 for c in kept)
    assert kept[-1]["run"] == "q39", "the newest claims went"
    assert _delivery_claims_field([claims[0]]) == []
    short = _delivery_claims_field([claims[1], claims[2]])
    assert len(short[0]["delivery_id"]) == 256 and len(short[1]["note"]) == 2000
