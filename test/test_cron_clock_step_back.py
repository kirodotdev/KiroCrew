"""A backward host-clock step does not hold an ``every`` job or a failure backoff.

``last_run_ts`` is a wall-clock stamp. After the host clock steps back, an interval or
a failure backoff counted from a stamp the clock has not reached yet would wait out the
step as well, leaving a job set to run every few minutes silent for the size of the
step. A stamp more than one timer poll ahead of both the time judged and the
clock owes the interval at once and counts no backoff. Within one poll it keeps its
interval, and so does a stamp the clock has passed: the timer re-checks a tick's due
jobs with that tick's time after an await, and a manual run that ended inside the
await is stamped after that time. Each test sets the clock to the time it judges.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kiro_crew.cron as cron_mod
import kiro_crew.cron_service.claims as claims_mod
import kiro_crew.cron_service.fields as fields_mod
import kiro_crew.cron_service.schedule as schedule_mod
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service.model import _AUTO_PAUSE_THRESHOLD
from kiro_crew.cron_service.schedule import (
    _TIMER_POLL_SECS,
    backoff_delaying_next_run,
    compute_next_run_ts,
    is_due,
    next_wake_secs,
)
from kiro_crew.testing.clock import ManualClock

#: 09:00 UTC on the clock before the step: the start of the job's last run.
_LAST = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc).timestamp()
_EVERY = 300


def _every_job(*, last_run_ts: float | None = _LAST, created_ts: float = _LAST - 86_400) -> CronJob:
    return CronJob(
        id="j",
        name="n",
        message="m",
        schedule=CronSchedule(kind="every", every_secs=_EVERY),
        created_ts=created_ts,
        last_run_ts=last_run_ts,
    )


def _past_the_failure_limit(job: CronJob, last_run_ts: float) -> CronJob:
    # Auto-pause off, so the job stays enabled and backs off instead of pausing.
    job.auto_pause_after_failures = 0
    for _ in range(_AUTO_PAUSE_THRESHOLD + 1):
        job.record_failure()
    job.last_run_ts = last_run_ts
    return job


@pytest.fixture
def clock_at(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], ManualClock]:
    """Set the wall clock the schedule reads besides the time it is asked about."""

    def install(ts: float) -> ManualClock:
        clock = ManualClock(start=ts)
        for module in (cron_mod, schedule_mod):
            clock.install(monkeypatch, module)
        return clock

    return install


@pytest.mark.parametrize("step", [200, 3600, 9 * 3600])
def test_an_every_job_is_owed_on_the_first_tick_after_a_step_back(clock_at, step: int) -> None:
    # The step lands 100 s after the run started, leaving its stamp ahead of the clock.
    now = clock_at(_LAST + 100 - step).time()
    job = _every_job()

    assert is_due(job, now), "the job waits out the step before its interval counts"
    assert compute_next_run_ts(job, now) == now
    assert next_wake_secs([job], set(), now) == 0.0


def test_a_step_back_the_clock_has_already_passed_keeps_the_interval(clock_at) -> None:
    # Stepped back 60 s, 100 s after the run: the clock still reads past the stamp.
    clock_at(_LAST + 40)
    job = _every_job()

    assert compute_next_run_ts(job, _LAST + 40) == _LAST + _EVERY
    assert not is_due(job, _LAST + _EVERY - 1)
    assert is_due(job, _LAST + _EVERY)
    # A forward step only makes the job overdue, as before.
    assert compute_next_run_ts(job, _LAST + 3600) == _LAST + 3600


@pytest.mark.parametrize("ahead", [1.0, float(_TIMER_POLL_SECS)])
def test_a_stamp_within_one_poll_of_the_clock_keeps_its_interval(clock_at, ahead: float) -> None:
    # A step back shorter than a poll delays the job by less than one tick.
    now = clock_at(_LAST - ahead).time()
    job = _every_job()

    assert not is_due(job, now), "a step back shorter than a poll ran the job early"
    assert compute_next_run_ts(job, now) == _LAST + _EVERY


def test_a_stamp_the_clock_has_passed_keeps_its_interval_on_a_stale_now(clock_at) -> None:
    # The timer judges a tick's due jobs again with the tick's ``now`` after an await. A
    # manual run that started 45 s after it and has ended is stamped more than a poll
    # past that ``now``, but the clock has passed the stamp: nothing stepped back.
    clock_at(_LAST + 15)
    stale = _LAST - 45
    job = _every_job()

    assert not is_due(job, stale), "the re-check ran a run that had just ended again"
    assert compute_next_run_ts(job, stale) == _LAST + _EVERY
    failing = _past_the_failure_limit(_every_job(), _LAST)
    assert backoff_delaying_next_run(failing, stale) == failing.failure_backoff_until()


def test_a_job_that_never_ran_counts_from_its_creation_the_same_way(clock_at) -> None:
    clock_at(_LAST - 3600)
    job = _every_job(last_run_ts=None, created_ts=_LAST)

    assert is_due(job, _LAST - 3600)
    assert compute_next_run_ts(job, _LAST - 3600) == _LAST - 3600
    assert not is_due(job, _LAST + _EVERY - 1)
    assert is_due(job, _LAST + _EVERY)


def test_a_failure_backoff_does_not_count_from_a_stamp_ahead_of_the_clock(clock_at) -> None:
    job = _past_the_failure_limit(_every_job(), _LAST)
    end = job.failure_backoff_until()
    assert end is not None and end > _LAST + _EVERY
    now = clock_at(_LAST - 3600).time()

    assert is_due(job, now), "the backoff waits out the step"
    assert compute_next_run_ts(job, now) == now
    assert backoff_delaying_next_run(job, now) is None
    assert next_wake_secs([job], set(), now) == 0.0
    assert job.failure_backoff_until(now) is None
    # Read on a clock that has not stepped, the backoff is what it was.
    assert job.failure_backoff_until(_LAST + 10) == end
    assert not is_due(job, _LAST + _EVERY)
    assert backoff_delaying_next_run(job, _LAST + 10) == end


def test_a_cron_job_past_its_limit_runs_at_its_next_slot_after_a_step_back(clock_at) -> None:
    clock_at(_LAST - 3600 + 300)
    job = CronJob(
        id="c",
        name="n",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr="*/5 * * * *"),
        timezone="UTC",
        created_ts=_LAST - 86_400,
    )
    # A cron-expression run stamps its end.
    _past_the_failure_limit(job, _LAST + 10)

    assert is_due(job, _LAST - 3600 + 300), "the backoff held the 08:05 slot"
    assert not is_due(job, _LAST + 300), "without a step the backoff still holds 09:05"


async def _retire_real_timer(svc: CronService) -> None:
    """Make the test's own ``_on_timer()`` call the only tick."""
    svc._arm_timer = lambda: None  # type: ignore[method-assign]
    task, svc._timer_task = svc._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_a_manual_run_inside_the_admission_await_does_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock_at
) -> None:
    """End to end through ``CronService._on_timer``, with no clock step.

    The admission check runs in a thread while the loop is free. A manual run that
    starts 45 s into it and ends in it is stamped more than a poll after the tick's
    ``now``, and the re-check after the await must not dispatch the job again.
    """
    runs: list[str] = []

    async def on_job(job: CronJob) -> None:
        runs.append(job.id)

    clock = clock_at(_LAST)
    # A new job's creation and a run's start (its claim's time) read these modules' clocks.
    for module in (fields_mod, claims_mod):
        clock.install(monkeypatch, module)
    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    await svc.add_job_async("poll", "m", every_secs=_EVERY, strict_schedule=True)
    job_id = svc._jobs[0].id
    loop = asyncio.get_running_loop()

    async def manual_run() -> None:
        await svc.run_job(job_id)

    def slow_admission() -> SimpleNamespace:
        clock.advance(45)
        asyncio.run_coroutine_threadsafe(manual_run(), loop).result(timeout=60)
        clock.advance(15)
        return SimpleNamespace(admitted=True, reason="")

    try:
        clock.advance(_EVERY)
        with patch("kiro_crew.cron.admission_check", side_effect=slow_admission):
            await svc._on_timer()
            claim = svc._claims.get(job_id)
            if claim is not None and claim.task is not None:
                await claim.task
    finally:
        await svc.stop()
    assert runs == [job_id], f"one manual run, and the timer ran the job {len(runs) - 1} more"
