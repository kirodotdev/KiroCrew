"""Characterization: where an ``every`` job's next run is counted from.

Event-routing plan, Phase 0 (contract row "Interval anchor"). This pins what
``main`` does TODAY so a later routing change can be held to it. It is not a
statement of what the behaviour should be.

Today an ``every`` job's next run is counted from the moment its run STARTED, not
from when it ended: ``cron_service.execution.close_run`` restamps ``last_run_ts``
with the run's ``started_at`` "to prevent cumulative drift". So a 10-minute job
that starts at 09:00 and takes 8 minutes is next due at 09:10, not 09:18. A run
longer than its interval is due again the moment it ends; the run claim keeps the
two from overlapping.

The real ``add_job_async``, ``_on_timer``, ``_run_job_isolated``, ``_execute`` and
``close_run`` run unmodified. Only the cron modules' clock is a ``ManualClock``,
and the callback advances it to stand for the run's duration.
"""

from __future__ import annotations

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from test_cron_merge_result_busy_store import _ADMITTED, _service, _tick

import kiro_crew.cron as cron_mod
from kiro_crew.cron import CronJob
from kiro_crew.cron_service import claims as claims_mod
from kiro_crew.cron_service import schedule as schedule_mod
from kiro_crew.cron_service.schedule import compute_next_run_ts
from kiro_crew.testing.clock import ManualClock

#: Sub-hourly, so a scheduled run waits out no jitter (``schedule.jitter_bound``).
_EVERY_SECS = 600


def _clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    for module in (cron_mod, claims_mod, schedule_mod):
        clock.install(monkeypatch, module)
    return clock


@pytest.mark.parametrize(
    ("run_secs", "next_due_after_start"),
    [(480, _EVERY_SECS), (720, 720)],
    ids=["run-shorter-than-interval", "run-longer-than-interval"],
)
@pytest.mark.asyncio
async def test_an_every_job_is_next_due_one_interval_after_its_run_started(
    tmp_path, monkeypatch: pytest.MonkeyPatch, run_secs: int, next_due_after_start: int
) -> None:
    clock = _clock(monkeypatch)
    runs: list[str] = []
    service = await _service(tmp_path, runs)

    async def on_job(job: CronJob) -> None:
        runs.append(job.id)
        clock.advance(run_secs)  # the run takes run_secs of wall time
        job.last_status, job.last_error = "ok", ""

    service._on_job = on_job
    try:
        job = await service.add_job_async("check", "check it", every_secs=_EVERY_SECS)
        created = clock.time()
        clock.advance(_EVERY_SECS)
        started = clock.time()
        monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
        await _tick(service, job.id)
        ran = service.get_job(job.id)
    finally:
        await service.stop()

    assert runs == [job.id]
    assert ran is not None
    assert started == created + _EVERY_SECS
    # The stamp is the run's START, not its end (close_run restamps it).
    assert ran.last_run_ts == started
    assert clock.time() == started + run_secs
    # Next due: start + interval when that is still ahead, else "now" (the end).
    assert compute_next_run_ts(ran, now=clock.time()) == started + next_due_after_start
