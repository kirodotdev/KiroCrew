"""A cron run's deadline counts awake time, so a host sleep does not fail the run.

On Windows the event loop's clock (``time.monotonic()``) goes on counting while the
host sleeps, and ``platform_compat.awake_now()`` does not. Here the loop's clock is
moved past every deadline in the middle of a run while the awake clock is not,
which is what a long suspend looks like to the run at wake.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.cron import CronJob, CronService

#: A suspend longer than any run's deadline (``timeout_secs`` is capped at a day).
_A_WEEK = 7 * 24 * 3600.0


def _skipping_loop_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The running loop's clock reads ``skipped[0]`` seconds ahead of real time."""
    loop = asyncio.get_running_loop()
    real_time = loop.time
    skipped = [0.0]
    monkeypatch.setattr(loop, "time", lambda: real_time() + skipped[0])
    return skipped


@pytest.mark.asyncio
async def test_a_host_sleep_past_the_deadline_does_not_fail_the_run(tmp_path, monkeypatch) -> None:
    svc = CronService(base_dir=tmp_path, on_job=AsyncMock(return_value=None))
    job = CronJob(id="s1", name="sleeper", message="hi")
    skipped = _skipping_loop_clock(monkeypatch)
    ran: list[str] = []

    async def _sleeps_mid_run(run: CronJob, claim: object = None) -> None:
        skipped[0] += _A_WEEK
        # The first turn runs the loop's timers now due; the second resumes the run.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        ran.append(run.id)

    monkeypatch.setattr(svc, "_execute", _sleeps_mid_run)
    await svc._execute_with_timeout(job)

    assert ran == ["s1"], f"the deadline ended a run that only slept through it: {job.last_error}"
    assert job.last_status != "error"


@pytest.mark.asyncio
async def test_a_run_past_its_awake_deadline_still_times_out(tmp_path, monkeypatch) -> None:
    svc = CronService(base_dir=tmp_path, on_job=AsyncMock(return_value=None))
    job = CronJob(id="o1", name="overrun", message="hi")
    skipped = _skipping_loop_clock(monkeypatch)
    real_awake_now = platform_compat.awake_now
    monkeypatch.setattr(platform_compat, "awake_now", lambda: real_awake_now() + skipped[0])
    never = asyncio.Event()

    async def _overruns(run: CronJob, claim: object = None) -> None:
        # Awake the whole time: the run itself is past its deadline.
        skipped[0] += _A_WEEK
        await never.wait()

    monkeypatch.setattr(svc, "_execute", _overruns)
    await svc._execute_with_timeout(job)

    assert job.last_status == "error"
    assert job.last_error.startswith("Timed out after ")
