"""A refused field on ``POST`` / ``PATCH /api/crons`` answers a stable ``code``.

The dashboard localizes a refusal from its ``code``; ``error`` is English prose.
A field both routes validate gets the same code on each, except ``cron``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron import CronService
from kiro_crew.dashboard.handlers.cron import api_cron_update, api_crons_create


@web.middleware
async def _owner(request: web.Request, handler):  # type: ignore[no-untyped-def]
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


async def _send(crons: CronService, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(
        crons=crons,
        push_refresh=MagicMock(),
        ack_notification=AsyncMock(),
        has_slot=MagicMock(return_value=False),
        _folders=[],
    )
    app.router.add_post("/api/crons", api_crons_create)
    app.router.add_patch("/api/crons/{job_id}", api_cron_update)
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, path, json=body)
        text = await resp.text()
    assert resp.status == 400, text
    return json.loads(text)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"schedule": 5}, "invalid_schedule"),
        ({"cron": ["* * * * *"]}, "invalid_cron_expression"),
        ({"cron": ",".join(map(str, range(60))) + " * * * *"}, "invalid_cron_expression"),
        ({"cron": "0 9 * * 8", "every": None}, "invalid_cron"),
        ({"name": 5}, "invalid_name"),
        ({"name": "x" * 1000}, "invalid_name"),
        ({"name": ""}, "invalid_name"),
        ({"name": "  "}, "invalid_name"),
        ({"message": ["m"]}, "invalid_message"),
        ({"message": ""}, "invalid_message"),
        ({"channel": 5}, "invalid_channel"),
        ({"channel": "not a channel"}, "invalid_channel"),
        ({"timezone": 5}, "invalid_timezone"),
        ({"timezone": "Mars/Base"}, "invalid_timezone"),
        ({"agent": 5}, "invalid_agent"),
        ({"member_id": 5}, "invalid_member_id"),
        ({"model": 5}, "invalid_model"),
        ({"model": "bad model!"}, "invalid_model"),
    ],
)
async def test_create_names_the_refused_field(tmp_path, fields: dict[str, Any], code: str) -> None:
    crons = CronService(base_dir=tmp_path)
    base = {"name": "n", "message": "m", "every": 3600}

    payload = await _send(crons, "POST", "/api/crons", {**base, **fields})

    assert payload["code"] == code
    assert payload["error"]
    assert crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"channel": "not a channel"}, "invalid_channel"),
        ({"timezone": "Mars/Base"}, "invalid_timezone"),
        ({"model": 5}, "invalid_model"),
        ({"model": "bad model!"}, "invalid_model"),
        ({"cron": "not a cron"}, "invalid_cron"),
    ],
)
async def test_update_names_the_refused_field(tmp_path, fields: dict[str, Any], code: str) -> None:
    crons = CronService(base_dir=tmp_path)
    job = await crons.add_job_async(name="n", message="m", every_secs=3600)

    payload = await _send(crons, "PATCH", f"/api/crons/{job.id}", fields)

    assert payload["code"] == code
    (saved,) = crons.list_jobs(include_disabled=True)
    assert saved.schedule.every_secs == 3600
