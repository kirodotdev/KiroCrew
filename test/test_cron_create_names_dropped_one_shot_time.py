"""``POST /api/crons`` names a one-shot time it does not use.

A body that carries a repeating schedule (``cron`` or ``every``) and a one-shot
time (``at``, ``delay`` or ``at_time``) makes a repeating job: the one-shot time
is dropped. The ``cron_add`` tool says so in its answer ("at/delay/at_time is not
used; the job repeats") and this route already names a ``cron`` it drops for
``every``. The one-shot time was dropped without a word: the answer was a bare
``ok``. These tests count the warnings in the answer and the jobs in the store.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron import CronService
from kiro_crew.cron_service.schedule import ONE_SHOT_TIME_IGNORED_WARNING
from kiro_crew.dashboard.handlers.cron import api_crons_create


@web.middleware
async def _owner(request: web.Request, handler):  # type: ignore[no-untyped-def]
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _app(crons: object) -> web.Application:
    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(
        crons=crons,
        push_refresh=MagicMock(),
        ack_notification=AsyncMock(),
        has_slot=MagicMock(return_value=False),
    )
    app.router.add_post("/api/crons", api_crons_create)
    return app


# Each builder reads the clock when the test runs, so an ``at`` is always ahead.
_ONE_SHOT_FIELDS: list[Callable[[], dict[str, object]]] = [
    lambda: {"at": time.time() + 7200},
    lambda: {"delay": 7200},
    lambda: {"at_time": "in 2 hours"},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat", [{"cron": "0 9 * * *"}, {"every": 3600}])
@pytest.mark.parametrize("one_shot", _ONE_SHOT_FIELDS, ids=["at", "delay", "at_time"])
async def test_a_dropped_one_shot_time_is_named(tmp_path, repeat, one_shot) -> None:
    svc = CronService(base_dir=tmp_path)
    body = {"name": "n", "message": "m", **repeat, **one_shot()}
    async with TestClient(TestServer(_app(svc))) as client:
        resp = await client.post("/api/crons", json=body)
        answer = json.loads(await resp.text())
    assert resp.status == 200, answer
    jobs = svc.list_jobs()
    assert len(jobs) == 1
    # The job repeats, as before: only the answer changes.
    assert jobs[0].schedule.kind == ("cron" if "cron" in repeat else "every")
    assert jobs[0].delete_after_run is False
    warnings = answer.get("warnings", [])
    named = [w for w in warnings if w == ONE_SHOT_TIME_IGNORED_WARNING]
    assert len(named) == 1, f"the answer names no dropped one-shot time: {answer}"


@pytest.mark.asyncio
async def test_a_one_shot_alone_and_a_repeat_alone_warn_nothing(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    async with TestClient(TestServer(_app(svc))) as client:
        for body in (
            {"name": "o", "message": "m", "delay": 7200},
            {"name": "c", "message": "m", "cron": "0 9 * * *"},
            {"name": "e", "message": "m", "every": 3600},
        ):
            resp = await client.post("/api/crons", json=body)
            answer = json.loads(await resp.text())
            assert resp.status == 200, answer
            assert "warnings" not in answer, answer
    kinds = sorted(j.schedule.kind for j in svc.list_jobs())
    assert kinds == ["at", "cron", "every"]
