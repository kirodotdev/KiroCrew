"""The views that list cron jobs name an unreadable store instead of "no jobs".

An unreadable ``crons.json`` loads as an empty job list and only latches the
service's unreadable flag. The Schedule page (``GET /api/crons``) and the Slack
App Home tab must say the store could not be read; a missing store still lists
as empty. Tests drive a real ``CronService`` over a real file.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.slack.events import _publish_home_tab

# Real records behind bytes that are not valid UTF-8, so the load fails.
_UNREADABLE = b'{"version": 2, "jobs": [{"id": "j-keep", "name": "keep"}], "n": "\xff\xfe"}'


def _svc(tmp_path: Path, raw: bytes | None) -> CronService:
    if raw is not None:
        (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / _CRONS_FILE).write_bytes(raw)
    return CronService(base_dir=tmp_path)


def _client(svc: CronService) -> TestClient:
    from kiro_crew.dashboard.handlers.cron import api_crons

    app = web.Application()
    app["state"] = SimpleNamespace(crons=svc, has_slot=lambda _k: False)
    app.router.add_get("/api/crons", api_crons)
    return TestClient(TestServer(as_owner(app)))


@pytest.mark.asyncio
async def test_schedule_list_names_an_unreadable_store(tmp_path: Path) -> None:
    svc = _svc(tmp_path, _UNREADABLE)
    async with _client(svc) as client:
        resp = await client.get("/api/crons")
        body = await resp.json()
    assert resp.status == 409
    assert body["code"] == "cron_store_unreadable"
    assert body["retryable"] is False
    assert "Move the unreadable file aside" in body["error"]


@pytest.mark.asyncio
async def test_schedule_list_of_a_missing_store_is_empty(tmp_path: Path) -> None:
    svc = _svc(tmp_path, None)
    async with _client(svc) as client:
        resp = await client.get("/api/crons")
        body = await resp.json()
    assert resp.status == 200
    assert body["jobs"] == []


async def _home_tab_text(svc: CronService) -> str:
    orch = MagicMock()
    orch.slack = AsyncMock()
    orch.sessions = None
    orch.ctx_builder = None
    orch.cron_svc = svc
    with patch("kiro_crew.slack.events.is_yolo_mode", return_value=False):
        await _publish_home_tab(orch, "U123")
    return str(orch.slack.views_publish.call_args[1]["view"]["blocks"])


@pytest.mark.asyncio
async def test_home_tab_names_an_unreadable_store(tmp_path: Path) -> None:
    text = await _home_tab_text(_svc(tmp_path, _UNREADABLE))
    assert "Cron jobs unavailable: the job store could not be read." in text
    assert "No cron jobs" not in text


@pytest.mark.asyncio
async def test_home_tab_of_a_missing_store_shows_no_jobs(tmp_path: Path) -> None:
    text = await _home_tab_text(_svc(tmp_path, None))
    assert "No cron jobs" in text
    assert "could not be read" not in text
