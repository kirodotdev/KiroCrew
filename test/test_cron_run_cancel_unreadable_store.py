"""The cron run and cancel routes name an unreadable store instead of "job not found".

An unreadable ``crons.json`` loads as an empty job list and only latches the
service's unreadable flag. A run or cancel request for a job id must then answer
409 ``cron_store_unreadable`` like the other cron views, not a 404 that says the
job is gone (or, with a run-history row, that it "already ran and was removed").
A readable store without the job keeps its 404. Tests drive a real
``CronService`` over a real file.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.cron_trigger import RAN_AND_REMOVED_CODE
from kiro_crew.dashboard.handlers.cron_runs import api_cron_cancel, api_cron_run
from kiro_crew.dashboard.handlers.cron_script_source import api_cron_script_source

# Real records behind bytes that are not valid UTF-8, so the load fails.
_UNREADABLE = b'{"version": 2, "jobs": [{"id": "j-keep", "name": "keep"}], "n": "\xff\xfe"}'
_JOB_ID = "ab12cd34ef"
_RAN_AT = 1_800_000_000.0


def _svc(tmp_path: Path, raw: bytes | None) -> CronService:
    if raw is not None:
        (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / _CRONS_FILE).write_bytes(raw)
    return CronService(base_dir=tmp_path)


def _client(svc: CronService) -> TestClient:
    app = web.Application()
    app["state"] = SimpleNamespace(crons=svc, push_refresh=lambda _k: None)
    app.router.add_post("/api/crons/{job_id}/run", api_cron_run)
    app.router.add_post("/api/crons/{job_id}/cancel", api_cron_cancel)
    app.router.add_get("/api/crons/{job_id}/script", api_cron_script_source)
    return TestClient(TestServer(as_owner(app)))


async def _post(svc: CronService, action: str) -> tuple[int, dict]:
    async with _client(svc) as client:
        resp = await client.post(f"/api/crons/{_JOB_ID}/{action}")
        return resp.status, await resp.json()


async def _get_script(svc: CronService) -> tuple[int, dict]:
    async with _client(svc) as client:
        resp = await client.get(f"/api/crons/{_JOB_ID}/script")
        return resp.status, await resp.json()


async def _keep_a_run_row(svc: CronService) -> None:
    row = CronRunRecord(job_id=_JOB_ID, started_at=_RAN_AT, finished_at=_RAN_AT + 60)
    await svc.get_history().append(row)


@pytest.mark.asyncio
async def test_run_names_an_unreadable_store(tmp_path: Path) -> None:
    status, body = await _post(_svc(tmp_path, _UNREADABLE), "run")
    assert status == 409
    assert body["code"] == "cron_store_unreadable"
    assert body["retryable"] is False


@pytest.mark.asyncio
async def test_run_with_a_history_row_still_names_an_unreadable_store(tmp_path: Path) -> None:
    svc = _svc(tmp_path, _UNREADABLE)
    await _keep_a_run_row(svc)
    status, body = await _post(svc, "run")
    assert status == 409
    assert body["code"] == "cron_store_unreadable"
    assert "removed" not in body["error"]


@pytest.mark.asyncio
async def test_cancel_names_an_unreadable_store(tmp_path: Path) -> None:
    status, body = await _post(_svc(tmp_path, _UNREADABLE), "cancel")
    assert status == 409
    assert body["code"] == "cron_store_unreadable"
    assert body["retryable"] is False


@pytest.mark.asyncio
async def test_run_of_a_missing_job_on_a_readable_store_is_404(tmp_path: Path) -> None:
    status, body = await _post(_svc(tmp_path, None), "run")
    assert status == 404
    assert body["code"] == "job_not_found"


@pytest.mark.asyncio
async def test_run_of_a_removed_job_on_a_readable_store_names_its_run(tmp_path: Path) -> None:
    svc = _svc(tmp_path, None)
    await _keep_a_run_row(svc)
    status, body = await _post(svc, "run")
    assert status == 404
    assert body["code"] == RAN_AND_REMOVED_CODE


@pytest.mark.asyncio
async def test_cancel_of_a_missing_job_on_a_readable_store_is_404(tmp_path: Path) -> None:
    status, body = await _post(_svc(tmp_path, None), "cancel")
    assert status == 404
    assert body["error"] == "job not found"


@pytest.mark.asyncio
async def test_cancel_finds_a_job_another_process_wrote_after_the_cache_loaded(
    tmp_path: Path,
) -> None:
    svc = _svc(tmp_path, None)
    job = CronService(base_dir=tmp_path).add_job("added-elsewhere", "msg", every_secs=3600)
    assert all(j.id != job.id for j in svc.list_jobs(include_disabled=True))
    svc.cancel = AsyncMock(return_value=True)  # type: ignore[method-assign]
    async with _client(svc) as client:
        resp = await client.post(f"/api/crons/{job.id}/cancel")
        body = await resp.json()
    assert resp.status == 200
    assert body["ok"] is True
    svc.cancel.assert_awaited_once_with(job.id)


@pytest.mark.asyncio
async def test_script_source_names_an_unreadable_store(tmp_path: Path) -> None:
    status, body = await _get_script(_svc(tmp_path, _UNREADABLE))
    assert status == 409
    assert body["code"] == "cron_store_unreadable"
    assert body["retryable"] is False


@pytest.mark.asyncio
async def test_script_source_of_a_missing_job_on_a_readable_store_is_404(tmp_path: Path) -> None:
    status, body = await _get_script(_svc(tmp_path, None))
    assert status == 404
    assert body["code"] == "job_not_found"
