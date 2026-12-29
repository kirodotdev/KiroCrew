"""A person's Run of a one-time job before its time leaves the job for that time.

The run is an extra one (``execution.starts_before_due``): whatever its outcome, the job
stays stored and enabled. A Run at or after the time, and the scheduler's own run, finish
the one-shot as before.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import execution
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.service import stall_breaker

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_DAY = 86_400.0


async def _run_once(tmp_path: Path, *, at_ts: float, delete_after_run: bool, outcome: str = "ok"):
    """Run a one-shot by hand; return the job as stored after it, and what the run saw."""
    seen: list[bool] = []

    async def on_job(job: CronJob) -> str | None:
        seen.append(execution.runs_once(job))
        if outcome == "raise":
            raise RuntimeError("the turn failed")
        if outcome == "denied":
            job.fire_time_denied = True
            job.last_status = "error"
        return None

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    job = await svc.add_job_async(
        "dentist", "call the dentist", at_ts=at_ts, delete_after_run=delete_after_run
    )
    await svc.run_job(job.id)
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    return stored, seen


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_after_run", [True, False], ids=["reminder", "kept-row"])
@pytest.mark.parametrize("outcome", ["ok", "raise", "denied"])
async def test_a_run_before_the_time_keeps_the_job(tmp_path, delete_after_run, outcome) -> None:
    due = time.time() + 4 * _DAY
    stored, seen = await _run_once(
        tmp_path, at_ts=due, delete_after_run=delete_after_run, outcome=outcome
    )

    assert stored is not None, "Run deleted a reminder whose time had not come"
    assert (stored.enabled, stored.user_paused, stored.auto_paused) == (True, False, False)
    assert stored.schedule.at_ts == due
    assert stored.last_run_ts is not None, "the extra run was not recorded"
    assert seen == [False], "the extra run was taken for the job's last"


@pytest.mark.asyncio
async def test_a_run_after_the_time_still_finishes_the_one_shot(tmp_path) -> None:
    gone, seen = await _run_once(
        tmp_path / "removed", at_ts=time.time() - 60, delete_after_run=True
    )
    parked, _ = await _run_once(tmp_path / "kept", at_ts=time.time() - 60, delete_after_run=False)

    assert gone is None
    assert parked is not None and not parked.enabled
    assert seen == [True]


@pytest.mark.parametrize(
    ("kind", "trigger", "started_at", "expected"),
    [
        ("at", "manual", 99.0, True),
        ("at", "manual", 100.0, False),
        ("at", "scheduled", 99.0, False),
        ("cron", "manual", 99.0, False),
    ],
)
def test_only_a_persons_run_of_a_one_shot_is_early(kind, trigger, started_at, expected) -> None:
    schedule = CronSchedule(kind=kind, at_ts=100.0 if kind == "at" else None)
    assert execution.starts_before_due(schedule, trigger, started_at) is expected


@pytest.mark.parametrize(("started_at", "parks"), [(99.0, False), (101.0, True)])
def test_a_hard_exit_in_an_early_run_parks_nothing(started_at, parks) -> None:
    job = CronJob(
        id="j1",
        name="dentist",
        message="",
        schedule=CronSchedule(kind="at", at_ts=100.0),
        delete_after_run=True,
    )
    marker = SimpleNamespace(phase="running", trigger="manual", started_at=started_at)
    assert marker.phase != cron_inflight.JITTER_PHASE
    assert stall_breaker._parks_cut(job, marker) is parks
