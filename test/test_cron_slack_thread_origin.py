"""A job made with ``cron_add`` in a Slack thread posts back into that thread.

An engine that starts Crew's MCP servers itself hands them the session key alone, so the
call names no channel. ``POST /api/crons/tools`` fills it in from the thread's live session.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import member_memory_auth
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard.handlers import cron

pytestmark = pytest.mark.asyncio

THREAD = "1765000000.000100"
KEY = f"slack:{THREAD}"
HERE, ELSEWHERE = "C0AAA11111", "C0BBB22222"


@pytest.fixture
def state(tmp_path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    built = _make_state(tmp_path)
    built.crons = CronService(base_dir=config_dir())
    live = {KEY: SimpleNamespace(_owning_channel_id=lambda: HERE)}
    monkeypatch.setattr(built.sessions, "get_provider", live.get)
    return built


async def _added(state: Any, key: str, **arguments: Any) -> tuple[str, str]:
    """The channel and thread of the job *key*'s ``cron_add`` stored."""

    @web.middleware
    async def _internal(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/crons/tools",
            json={
                "name": "cron_add",
                "arguments": {"name": "tea", "message": "tea", "every": 3600, **arguments},
            },
            headers={"X-Session-Key": key},
        )
        said = str((await resp.json())["result"])
    assert said.startswith("Added job: "), said
    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    return job.channel or "", job.thread_ts or ""


@pytest.mark.parametrize(
    ("arguments", "destination"),
    [
        ({}, (HERE, THREAD)),
        ({"channel": HERE}, (HERE, THREAD)),
        ({"thread_ts": ""}, (HERE, "")),
        ({"channel": ELSEWHERE}, (ELSEWHERE, "")),
    ],
)
async def test_the_thread_is_the_default_and_a_named_place_wins(
    state: Any, arguments: dict[str, str], destination: tuple[str, str]
) -> None:
    assert await _added(state, KEY, **arguments) == destination


@pytest.mark.parametrize("key", ["dashboard:chat-1", "slack:1765000000.000999"])
async def test_a_caller_with_no_live_slack_thread_gets_no_channel(state: Any, key: str) -> None:
    assert (await _added(state, key))[0] == ""
