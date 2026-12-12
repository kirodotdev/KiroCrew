"""Shared Slack access: a shared user's Slack turn keeps off the owner's Crew data.

With ``slack.shared_access`` on, a shared user's turn runs as the owner. Their Slack
message marks the session it enters a turn on, and while it is marked the gateway
refuses that session's owner-data Crew tools; the owner's own next message there
ends that. The gate's own tests are in ``test_slack_shared_turn_owner_data.py``.
This file imports nothing the fix adds at module level, so on a tree without it the
tests here fail on an assertion instead of being skipped.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from slack_owner_trust_helpers import run_shared_users_at_owner_trust

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.section_builders import _build_slack_config
from kiro_crew.messaging import session_trust
from kiro_crew.slack import handler, shared_access


@pytest.fixture(autouse=True)
def _shared_users_at_owner_trust(monkeypatch):
    """These tests cover the ``owner`` trust level (``slack.shared_access.trust``)."""
    run_shared_users_at_owner_trust(monkeypatch)


OWNER = "UOWNER0001"
FRIEND = "UFRIEND001"
TEAM = "T0000TEAM1"


class _FakeWeb:
    """``auth.test`` / ``users.info`` as Slack answers them for the one shared user."""

    async def auth_test(self) -> dict[str, Any]:
        return {"team_id": TEAM}

    async def users_info(self, user: str) -> dict[str, Any]:
        return {"user": {"team_id": TEAM, "name": "friend", "profile": {"display_name": "F"}}}


def _cfg() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.slack = _build_slack_config(
        {"shared_access": {"enabled": True, "user_ids": [FRIEND], "verify_with_slack": True}}
    )
    return cfg


@pytest.fixture(autouse=True)
def _gateway(_floor_monkeypatch):
    shared_access.install(_FakeWeb())
    _floor_monkeypatch.setattr(session_trust, "_trusted_senders", {})
    _floor_monkeypatch.setattr(handler, "_owner_id", OWNER)
    _floor_monkeypatch.setattr(handler, "_orch_cfg", _cfg())
    yield
    shared_access.reset()


async def _confirmed_friend() -> None:
    await shared_access.prime_shared_user(FRIEND)
    assert handler.is_shared_user(FRIEND)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["native", "transport"])
async def test_a_shared_users_turn_marks_its_session_and_the_owners_turn_clears_it(
    _floor_monkeypatch, path: str
) -> None:
    # While marked, the gateway refuses the session's owner-data Crew tools
    # (dashboard/shared_turn.py); the owner's own next message there ends that.
    import importlib

    from slack_handler_helpers import FakeSessionManager

    from conftest import MockSlackClient
    from kiro_crew.slack import transport_dispatch
    from kiro_crew.slack.turn_requester import marked_sessions

    await _confirmed_friend()
    native_sessions = FakeSessionManager()
    golden = importlib.import_module("test_slack_golden_transcript")

    async def _send(user: str, ts: str) -> None:
        if path == "native":
            await handler.handle_message(
                MockSlackClient(), native_sessions, "C1", "hello", "t1", ts, user
            )
            return
        sessions = golden.FakeSessions(golden.ScriptedProvider([golden.make_event("ok")]))
        await transport_dispatch.handle_message_transport(
            golden.RecordingSlackClient(), sessions, "C1", "hello", "t1", ts, user
        )

    await _send(FRIEND, "m1")
    marked = marked_sessions()
    assert len(marked) == 1
    await _send(OWNER, "m2")
    assert marked_sessions() == frozenset()


@pytest.mark.asyncio
async def test_the_gateway_keeps_a_shared_users_turn_off_the_owners_lessons(
    _floor_monkeypatch,
) -> None:
    # The real API middleware chain and token auth: a shared user's Slack message
    # opens the linked slot's turn, and that turn's internal lesson write and memory
    # read are refused. The owner's own next message there gets them served again.
    from unittest.mock import MagicMock, PropertyMock, patch

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    await _confirmed_friend()

    @web.middleware
    async def _through(request: web.Request, handler: Any) -> web.StreamResponse:
        return await handler(request)

    app = web.Application()
    server._install_api_middlewares(
        app,
        deny_audit_middleware=_through,
        host_validation_middleware=_through,
        csrf_middleware=_through,
        internal_secret="per-boot",
        port=25300,
        local_only=True,
        tailnet_trust=None,
    )
    written: list[dict] = []

    async def _create(request: web.Request) -> web.Response:
        written.append(await request.json())
        return web.json_response({"ok": True})

    async def _recall(_request: web.Request) -> web.Response:
        return web.json_response({"memories": ["the owner's saved note"]})

    app.router.add_post("/api/lessons", _create)
    app.router.add_get("/api/memory/recall", _recall)
    _floor_monkeypatch.setattr(server, "sel", lambda: MagicMock())

    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=False)
    slot.key = "slot1"
    slot.linked_session_key = "slack:t1"
    slot._queue = []
    statuses: list[tuple[int, int]] = []

    async with TestClient(TestServer(app)) as client:

        async def _turn(*_a: Any, **_k: Any) -> None:
            # What the turn's learn_add and memory_recall send to the gateway.
            headers = {
                "X-Internal-Secret": "per-boot",
                "X-Session-Key": effective_session_key(slot),
            }
            add = await client.post("/api/lessons", json={"rule": "r"}, headers=headers)
            recall = await client.get("/api/memory/recall", headers=headers)
            statuses.append((add.status, recall.status))

        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds._background_tasks = set()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch("kiro_crew.dashboard.chat._run_chat", side_effect=_turn),
        ):
            for user in (FRIEND, OWNER):
                slack = MagicMock(post_message=AsyncMock(), post_blocks=AsyncMock())
                await handler.route_linked_thread("hello", "slack:t1", user, "C1", slack, "t1")
                await slot.task
    assert statuses == [(403, 403), (200, 200)]
    assert written == [{"rule": "r"}]
