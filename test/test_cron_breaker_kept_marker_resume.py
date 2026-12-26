"""A kept cut-run marker holds a one-shot back only while that run's park is missing.

The loop-stall breaker keeps a marker it cannot file (history denied) and stays pending
while a kept marker's ``delete_after_run`` one-shot lacks the park its cut calls for. A
pending tick holds that one-shot out of its due scan by the same test, so a run cut in its
jitter wait keeps nothing pending and a parked one-shot the operator resumes runs.
"""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path

import pytest
from test_cron_loop_stall_breaker import _ONE_SHOT_SLOT, _abandoned_marker

from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.dashboard import crash_dump_store
from kiro_crew.testing.wait import finished

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("ample_host_free_memory")]


@pytest.mark.parametrize(
    "another_park_unsaved", [False, True], ids=["jitter marker kept", "another park unsaved"]
)
async def test_a_resumed_one_shot_runs_while_the_sweep_keeps_its_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, another_park_unsaved: bool
) -> None:
    """History stays denied, so every marker is kept. A one-shot cut in its jitter
    wait keeps no pass pending, and the parked one-shot the operator resumes runs on
    the next tick, even while another one-shot's unsaved park keeps it pending."""
    # Every marker's owner is gone.
    monkeypatch.setattr(crash_dump_store, "pid_exists", lambda pid: False)
    seed = CronService(base_dir=tmp_path)

    def cut_one_shot(name: str, run: str, started_at: float, phase: str | None = None) -> str:
        job = seed.add_job(name=name, message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True)
        _abandoned_marker(tmp_path, job.id, name, 4_100_044, started_at, run=run, phase=phase)
        return job.id

    cut = cut_one_shot("cut-step", "cutrun", _ONE_SHOT_SLOT + 5)
    waiting = cut_one_shot("waiting-step", "waitrun", _ONE_SHOT_SLOT, cron_inflight.JITTER_PHASE)
    unsaved = (
        cut_one_shot("full-step", "fullrun", _ONE_SHOT_SLOT + 6) if another_park_unsaved else ""
    )

    def denied(_history: CronHistoryStore, _job_id: str, _run_id: str) -> bool:
        raise OSError(errno.EACCES, "history denied")

    monkeypatch.setattr(CronHistoryStore, "has_run_sync", denied)
    ran: list[str] = []

    async def on_job(j: CronJob) -> str | None:
        ran.append(j.id)
        return None

    svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
    svc._dumps_dir = tmp_path / "no-dumps"
    monkeypatch.setattr(svc, "_arm_timer", lambda: None)
    save = svc._save

    def refuse_its_park(jobs: list[CronJob] | None = None) -> None:
        # A park sets the job disabled and auto-paused before it saves.
        if any(j.id == unsaved and j.auto_paused and not j.enabled for j in svc._jobs):
            raise OSError(errno.ENOSPC, "disk full")
        save(jobs)

    monkeypatch.setattr(svc, "_save", refuse_its_park)
    await svc.start()
    try:
        parked = CronService(base_dir=tmp_path).get_job(cut)
        assert parked is not None and parked.enabled is False and parked.auto_paused is True
        kept = ["waitrun", "cutrun"] + (["fullrun"] if another_park_unsaved else [])
        assert [m.run_token for m in cron_inflight.abandoned_markers(tmp_path)] == kept
        assert svc._breaker_deferred is another_park_unsaved
        assert CronService(base_dir=tmp_path).enable_job(cut, True) is True
        await svc._on_timer()
        runs = [c.task for c in svc._claims.values() if c.task is not None]
        await finished(asyncio.gather(*runs), what="the runs the tick started")
        assert sorted(ran) == sorted([cut, waiting])
        if another_park_unsaved:
            assert "fullrun" in [m.run_token for m in cron_inflight.read_markers(tmp_path)]
    finally:
        await svc.stop()


@pytest.mark.parametrize("status", ["error", None], ids=["status kept", "status cleared"])
async def test_a_park_for_the_newest_cut_settles_its_older_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str | None
) -> None:
    """History stays denied, so both cuts' markers are kept. The operator resumed the
    park for the older cut, and a save during the newer run may have cleared its status.
    A boot parks the job for the newer cut; once resumed, the next boot leaves the
    resume standing and the tick runs the job."""
    monkeypatch.setattr(crash_dump_store, "pid_exists", lambda pid: False)

    def denied(_history: CronHistoryStore, _job_id: str, _run_id: str) -> bool:
        raise OSError(errno.EACCES, "history denied")

    monkeypatch.setattr(CronHistoryStore, "has_run_sync", denied)
    older, newer = _ONE_SHOT_SLOT + 5, _ONE_SHOT_SLOT + 900
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(name="cut-twice", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True)
    job.last_run_ts, job.last_status = older, status
    seed._save()
    for run, started_at in (("runa", older), ("runb", newer)):
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_045, started_at, run=run)
    ran: list[str] = []

    async def on_job(j: CronJob) -> str | None:
        ran.append(j.id)
        return None

    async def boot() -> CronService:
        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        svc._dumps_dir = tmp_path / "no-dumps"
        monkeypatch.setattr(svc, "_arm_timer", lambda: None)
        await svc.start()
        return svc

    svc = await boot()
    await svc.stop()
    parked = CronService(base_dir=tmp_path).get_job(job.id)
    assert parked is not None and (parked.enabled, parked.auto_paused) == (False, True)
    assert parked.last_run_ts == newer
    assert [m.run_token for m in cron_inflight.abandoned_markers(tmp_path)] == ["runa", "runb"]
    assert svc._breaker_deferred is False
    assert CronService(base_dir=tmp_path).enable_job(job.id, True) is True
    svc = await boot()
    try:
        resumed = CronService(base_dir=tmp_path).get_job(job.id)
        assert resumed is not None and (resumed.enabled, resumed.last_run_ts) == (True, newer)
        assert svc._breaker_deferred is False
        await svc._on_timer()
        runs = [c.task for c in svc._claims.values() if c.task is not None]
        await finished(asyncio.gather(*runs), what="the runs the tick started")
        assert ran == [job.id]
    finally:
        await svc.stop()
