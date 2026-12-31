"""A run that lifts a job's auto-pause puts the job back on the gateway's schedule.

A recurring job that paused itself after failing is run by hand once its cause is
fixed, and the run succeeds. When another writer saved the store during that run,
the gateway reloads, and the run's result lands on a disk copy of the job that
still reads paused. That copy must come back enabled, as a reload derives it
(neither user-paused nor auto-paused), or the timer never picks the job again
while the store says it is on. A person's pause made during the run still holds.

The other writer is a second ``CronService`` on the same directory, as a Bot's cron
tool call or ``kirocrew cron ...`` is. The real ``run_job``, ``_run_job_isolated``,
``_merge_job_result``, ``_on_timer`` and ``_load`` run unmodified; only the timer's
wall clock is moved to the job's next due time.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_cron_merge_result_busy_store import _ADMITTED, _service, _tick

import kiro_crew.cron as cron_mod
from kiro_crew.cron import CronJob, CronService

#: Sub-hourly, so a scheduled run waits out no jitter.
_EVERY_SECS = 1800


def _other_writer(tmp_path: Path, job_id: str, kind: str) -> None:
    """Save the store from another ``CronService``, as a cron tool call does."""
    other = CronService(base_dir=tmp_path)
    if kind == "other-writer":
        other.add_job(name="report", message="send it", every_secs=86400)
    else:
        assert other.enable_job(job_id, False)


@pytest.mark.parametrize(
    ("writer", "expected_runs"),
    [("none", 1), ("other-writer", 1), ("paused-during-run", 0)],
    ids=["no-other-writer", "other-writer", "paused-during-run"],
)
@pytest.mark.asyncio
async def test_a_run_that_lifts_the_auto_pause_runs_on_schedule_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str, expected_runs: int
) -> None:
    outcomes = ["fail", "recover"]
    scheduled: list[str] = []

    async def on_job(job: CronJob) -> None:
        # The outcome bookkeeping the gateway's cron callback does (cron_exec.py).
        outcome = outcomes.pop(0) if outcomes else "scheduled"
        if outcome == "fail":
            job.last_status, job.last_error = "error", "the job's cause is not fixed yet"
            job.record_failure()
            return
        if outcome == "recover" and writer != "none":
            await asyncio.to_thread(_other_writer, tmp_path, job.id, writer)
        if outcome == "scheduled":
            scheduled.append(job.id)
        job.last_status, job.last_error = "ok", ""
        job.record_success()

    service = await _service(tmp_path, [])
    service._on_job = on_job
    try:
        job = await service.add_job_async(
            "half-hourly check", "check", every_secs=_EVERY_SECS, auto_pause_after_failures=1
        )
        assert await service.run_job(job.id)
        paused = service.get_job(job.id)
        assert paused is not None and (paused.enabled, paused.auto_paused) == (False, True)
        assert await service.run_job(job.id)
        recovered = service.get_job(job.id)
        assert recovered is not None and recovered.last_status == "ok"

        due = recovered.last_run_ts + _EVERY_SECS + 1
        monkeypatch.setattr(
            cron_mod, "time", SimpleNamespace(**{**vars(time), "time": lambda: due})
        )
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await _tick(service, job.id)
    finally:
        await service.stop()

    assert (
        len(scheduled) == expected_runs
    ), f"scheduled runs after the recovery: {len(scheduled)}, expected {expected_runs}"
