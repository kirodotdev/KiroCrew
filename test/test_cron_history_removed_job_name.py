"""History names a job that removed itself by its name, not its id.

A one-time job removes itself after its run and keeps its runs in History on
purpose (the run command's "it already ran at ... and was removed" answer reads
them). History looked each run's name up in the live job list, so such a run was
labelled with its job id. Each run record now stores the job's name, and
``GET /api/crons/history`` and ``kirocrew cron history --all`` fall back to it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cli_cron_history import cron_history
from kiro_crew.cron import _JOB_TIMEOUT_SECS, CronJob, CronService
from kiro_crew.cron_history import CronRunRecord, history_job_name
from kiro_crew.dashboard.goal_reminder import MANAGED_PREFIXES
from kiro_crew.dashboard.handlers.cron import (
    api_cron_history,
    api_cron_history_all,
    api_cron_history_detail,
)
from kiro_crew.testing.wait import await_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")


@web.middleware
async def _owner(request: web.Request, handler):  # type: ignore[no-untyped-def]
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


async def _get(crons: CronService, url: str) -> dict:
    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(crons=crons, push_refresh=MagicMock())
    app.router.add_get("/api/crons/history", api_cron_history_all)
    app.router.add_get("/api/crons/{job_id}/history", api_cron_history)
    app.router.add_get("/api/crons/{job_id}/history/{run_id}", api_cron_history_detail)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(url)
        assert resp.status == 200
        return json.loads(await resp.text())


class _Payload:
    """A job callback; ``hang`` makes the run wait until it is killed."""

    def __init__(self, *, hang: bool = False) -> None:
        self.hang = hang
        self.started = asyncio.Event()

    async def __call__(self, job: CronJob) -> None:
        self.started.set()
        if self.hang:
            await asyncio.Event().wait()


async def _service(tmp_path, payload: _Payload) -> CronService:
    """A started service whose timer only fires when the test ticks it."""
    service = CronService(base_dir=tmp_path, on_job=payload)
    await service.start()
    service._arm_timer = lambda: None  # type: ignore[method-assign]
    task, service._timer_task = service._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await await_until(task, what="the cancelled timer task")
    return service


@pytest.mark.asyncio
async def test_a_one_shot_that_removed_itself_is_named_in_history(tmp_path) -> None:
    service = await _service(tmp_path, _Payload())
    try:
        job = await service.add_job_async(
            "remind-once", "msg", at_ts=time.time() - 1, delete_after_run=True
        )
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await service._on_timer()
            claim = service._claims.get(job.id)
            if claim is not None and claim.task is not None:
                await await_until(claim.task, what="the run to end")
        assert service.get_job(job.id) is None, "the one-shot did not remove itself"
        runs = (await _get(service, "/api/crons/history"))["runs"]
        own = (await _get(service, f"/api/crons/{job.id}/history"))["runs"]
        detail = await _get(service, f"/api/crons/{job.id}/history/{runs[0]['run_id']}")
    finally:
        await service.stop()

    assert [(r["job_id"], r["job_name"]) for r in runs] == [(job.id, "remind-once")]
    assert [r["job_name"] for r in own] == ["remind-once"]
    assert detail["job_name"] == "remind-once"


@pytest.mark.asyncio
async def test_history_says_which_jobs_still_exist(tmp_path) -> None:
    service = await _service(tmp_path, _Payload())
    try:
        beat = await service.add_job_async("Heartbeat: Helper", "msg", every_secs=1800)
        beat.managed_by = MANAGED_PREFIXES["heartbeat"] + "helper"
        for job_id in (beat.id, "gone1"):
            await service.get_history().append(CronRunRecord(job_id=job_id))
        runs = (await _get(service, "/api/crons/history"))["runs"]
    finally:
        await service.stop()
    assert {r["job_id"]: r["job_exists"] for r in runs} == {beat.id: True, "gone1": False}


@pytest.mark.asyncio
async def test_a_reaped_run_stores_the_job_name(tmp_path) -> None:
    payload = _Payload(hang=True)
    service = await _service(tmp_path, payload)
    try:
        job = await service.add_job_async("reaped-job", "msg", at_ts=time.time() - 1)
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await service._on_timer()
            await await_until(payload.started, what="the run to start")
            claim = service._claims[job.id]
            task = claim.task
            await service._force_reap(job.id, _JOB_TIMEOUT_SECS + 10, claim=claim)
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await await_until(task, what="the reaped run to unwind")
        rows, _ = await service.get_history().get_job_history(job.id)
    finally:
        await service.stop()

    assert [(r["status"], r["job_name"]) for r in rows] == [("timeout", "reaped-job")]


def test_the_live_name_wins_and_an_old_row_falls_back_to_its_id() -> None:
    names = {"j1": "renamed"}
    assert history_job_name({"job_id": "j1", "job_name": "old"}, names) == "renamed"
    removed = {"job_id": "gone", "job_name": "remind-once"}
    assert history_job_name(removed, names) == "remind-once"
    assert history_job_name({"job_id": "gone"}, names) == "gone"
    assert history_job_name({"job_id": "gone", "job_name": ""}, names) == "gone"


def test_the_cli_names_a_removed_job_by_its_stored_name(tmp_path, capsys) -> None:
    service = CronService(base_dir=tmp_path)
    history = service.get_history()
    asyncio.run(history.append(CronRunRecord(job_id="gone1", job_name="remind-once")))
    args = argparse.Namespace(job_id=None, all=True, json=True, status=None, limit=20)

    cron_history(service, args)

    runs = json.loads(capsys.readouterr().out)["runs"]
    assert [(r["job_id"], r["job_name"]) for r in runs] == [("gone1", "remind-once")]
