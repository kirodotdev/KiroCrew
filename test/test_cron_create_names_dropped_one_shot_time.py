"""``POST /api/crons`` names a one-shot time it does not use.

A create body with a repeating schedule (``cron`` or ``every``) and a one-shot
time (``at``, ``delay`` or ``at_time``) stores the repeating job, as the
``cron_add`` tool does. The answer's ``warnings`` list then carries the sentence
``cron_add`` gives for the same body, so the caller can tell its person that the
time it asked for is not the one the job runs at. The stored job is unchanged.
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
from kiro_crew.dashboard.handlers.cron import api_crons_create

# The literal text, not the shared name, so the test reads what a caller reads.
_NOTE = "at/delay/at_time is not used; the job repeats"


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


# Built when the test runs, so an absolute ``at`` is always two hours ahead.
_ONE_SHOT: dict[str, Callable[[], dict[str, object]]] = {
    "at": lambda: {"at": time.time() + 7200},
    "delay": lambda: {"delay": 7200},
    "at_time": lambda: {"at_time": "in 2 hours"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat", [{"cron": "0 9 * * *"}, {"every": 3600}], ids=["cron", "every"])
@pytest.mark.parametrize("one_shot", sorted(_ONE_SHOT))
async def test_a_one_shot_time_beside_a_repeat_is_named(tmp_path, repeat, one_shot) -> None:
    svc = CronService(base_dir=tmp_path)
    body = {"name": "n", "message": "m", **repeat, **_ONE_SHOT[one_shot]()}
    async with TestClient(TestServer(_app(svc))) as client:
        resp = await client.post("/api/crons", json=body)
        answer = json.loads(await resp.text())
    assert resp.status == 200, answer
    assert answer.get("warnings", []).count(_NOTE) == 1, answer
    [job] = svc.list_jobs()
    assert job.schedule.kind == next(iter(repeat))
    assert job.delete_after_run is False


@pytest.mark.asyncio
async def test_a_one_shot_alone_and_a_repeat_alone_carry_no_warning(tmp_path) -> None:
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
    assert sorted(j.schedule.kind for j in svc.list_jobs()) == ["at", "cron", "every"]
