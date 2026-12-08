"""A run that lifts its job's auto-pause puts the job back on the schedule in memory too.

An auto-paused recurring job comes back when a run of it succeeds: a manual run
(the person's Run now, a Bot's ``cron_trigger``) after the cause is fixed.
``record_success`` lifts the pause on the run's own job object. When another
``CronService`` writes ``crons.json`` while that run is in flight, the gateway's
next ``_sync`` lists the disk copy, which still reads auto-paused and so
``enabled=False``. Every Bot cron tool write is such a writer: ``POST
/api/crons/tools`` runs the tool on a fresh ``CronService(base_dir=config_dir())``
(``mcp_cron._call_tool_inner``), as ``kirocrew cron`` in a terminal does. The
result merge lands the run on that copy. It must leave the job enabled, as
``record_success`` and a reload (``_record_is_enabled``) do, or the gateway never
fires the job again until another writer changes the store or the gateway
restarts, while the store and every other reader say it is on.

The other writer is a second ``CronService`` on the same directory, run in a
worker thread as the cron tool pool runs it. The real ``run_job``,
``_run_job_isolated``, ``_merge_job_result``, ``_sync``, ``_load`` and
``_on_timer`` run unmodified. The clock the due check reads is moved through
the module seam with the repo's ``ManualClock``, never slept on.
"""

from __future__ import annotations

import asyncio
import contextlib
import time as real_time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kiro_crew.cron as cron_module
from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronJob, CronService
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")
_EVERY_SECS = 3600


def _write_from_another_process(tmp_path) -> None:
    CronService(base_dir=tmp_path).add_job(name="other", message="x", every_secs=86400)


def _stored(tmp_path, job_id: str) -> CronJob:
    job = CronService(base_dir=tmp_path).get_job(job_id)
    assert job is not None
    return job


async def _quiet_service(tmp_path, on_job) -> CronService:
    """A started service whose timer only fires when the test ticks it."""
    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    svc._arm_timer = lambda: None  # type: ignore[method-assign]
    task, svc._timer_task = svc._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await await_until(task, what="timer task")
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize("other_writer", [False, True], ids=["no-other-writer", "other-writer"])
async def test_a_run_that_lifts_the_auto_pause_runs_on_schedule_again(
    tmp_path, monkeypatch, other_writer: bool
) -> None:
    runs: list[str] = []

    async def on_job(j: CronJob) -> None:
        runs.append(j.id)
        if other_writer and len(runs) == 1:
            await asyncio.to_thread(_write_from_another_process, tmp_path)
        j.record_success()

    svc = await _quiet_service(tmp_path, on_job)
    try:
        job = await svc.add_job_async(
            name="digest", message="go", every_secs=_EVERY_SECS, strict_schedule=True
        )
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            job.record_failure()
        svc._merge_job_result(job)
        assert _stored(tmp_path, job.id).auto_paused is True

        # The person's Run now after the fix: it succeeds and lifts the pause.
        run = asyncio.ensure_future(svc.run_job(job.id))
        assert await await_until(run, what="the manual run") is True
        stored = _stored(tmp_path, job.id)
        assert (stored.auto_paused, stored.enabled, stored.consecutive_failures) == (
            False,
            True,
            0,
        ), "the store does not read the job as recovered"

        listed = [j.id for j in svc.list_jobs()]

        # Two intervals on: the job is due, and the scheduler must run it.
        ManualClock(start=real_time.time() + 2 * _EVERY_SECS).install(monkeypatch, cron_module)
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await svc._on_timer()
            claim = svc._claims.get(job.id)
            if claim is not None and claim.task is not None:
                await await_until(claim.task, what="the scheduled run")
        assert (
            runs.count(job.id) == 2
        ), f"scheduled runs after the recovery: {runs.count(job.id) - 1}, expected 1"
        assert job.id in listed, "the gateway listed the recovered job as paused"
    finally:
        await svc.stop()
