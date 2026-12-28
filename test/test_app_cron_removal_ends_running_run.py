"""Removing an app's cron jobs ends the run of one that is in flight.

``CronService.remove_job*`` and ``remove_jobs_by_owner`` leave a run in flight
alone, so every caller that removes a job ends its run through
``end_removed_runs`` after the removal. The app paths (reload, disable, removal
and an app removing its own jobs) call that step; a path that skips it leaves
the run going to its timeout, and it still delivers a result for a job that no
longer exists.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.apps import bridges_crons
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.cron import CronJob, CronService
from kiro_crew.testing.wait import async_wait_until, finished

APP = "demo"


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    sessions._sessions = {}
    sessions.tearing_down = MagicMock(return_value=[])
    return sessions


async def _removal_ends_run(
    tmp_path: Path,
    remove: Callable[[CronService, str], Awaitable[None]],
    *,
    owner: str = f"app:{APP}",
) -> list[str]:
    """Hold a run of *owner*'s job in flight, remove it, and return what was delivered."""
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc._sessions = _sessions()
    try:
        job = await svc.add_job_async("appjob", "do it", every_secs=3600, created_by=owner)
        assert svc.trigger_run(job.id)
        await async_wait_until(started.is_set, describe=lambda: f"{job.id} never started")
        task = svc._claims[job.id].task
        assert task is not None
        with patch("kiro_crew.sel.sel"):
            await remove(svc, job.id)
        assert svc.get_job(job.id) is None
        assert not svc.is_running(job.id), "the removed job's run is still claimed"
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {job.id} never settled")
        return delivered
    finally:
        release.set()
        await finished(svc.stop(), "the cron service stop")


@pytest.mark.asyncio
async def test_disarm_of_an_app_ends_its_running_job(tmp_path: Path) -> None:
    async def remove(svc: CronService, _jid: str) -> None:
        assert await bridges_crons.disarm_app_crons_for_execution(APP, svc) == 1

    assert await _removal_ends_run(tmp_path, remove) == []


@pytest.mark.asyncio
async def test_reload_retire_ends_the_running_job_it_removes(tmp_path: Path) -> None:
    async def remove(svc: CronService, _jid: str) -> None:
        with patch.object(bridges_crons, "_admitted_app_cron_defs", return_value=([], tmp_path)):
            assert await bridges_crons.retire_app_crons_for_reload(APP, svc) == 1

    assert await _removal_ends_run(tmp_path, remove) == []


@pytest.mark.asyncio
async def test_app_removing_its_own_job_ends_the_running_job(tmp_path: Path) -> None:
    async def remove(svc: CronService, jid: str) -> None:
        assert await CronSDK(APP, svc).remove_job_async(jid) is True

    assert await _removal_ends_run(tmp_path, remove) == []


@pytest.mark.asyncio
async def test_app_removing_all_its_jobs_ends_the_running_job(tmp_path: Path) -> None:
    async def remove(svc: CronService, _jid: str) -> None:
        assert await CronSDK(APP, svc).remove_all_async() == 1

    assert await _removal_ends_run(tmp_path, remove) == []


@pytest.mark.asyncio
async def test_disarm_of_an_app_leaves_another_owners_run_going(tmp_path: Path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc._sessions = _sessions()
    try:
        job = await svc.add_job_async("other", "do it", every_secs=3600, created_by="app:other")
        assert svc.trigger_run(job.id)
        await async_wait_until(started.is_set, describe=lambda: f"{job.id} never started")
        task = svc._claims[job.id].task
        assert task is not None
        with patch("kiro_crew.sel.sel"):
            assert await bridges_crons.disarm_app_crons_for_execution(APP, svc) == 0
        assert svc.is_running(job.id)
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {job.id} never settled")
        assert delivered == [job.id]
    finally:
        release.set()
        await finished(svc.stop(), "the cron service stop")
