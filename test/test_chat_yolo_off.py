"""``POST /api/chat/yolo-off`` ends YOLO for every session and leaves each chat's mode.

Settings > Security's YOLO card calls it for its Turn off
(``src/kiro_crew/dashboard/handlers/yolo_off.py``). The tests drive the real
handlers, registered by the dashboard's own route table, through an aiohttp
``TestClient`` with the real ``SafetyOverride``; the auth middleware is stood in by
an owner, an app or an internal-auth request.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_mode_security_helpers import (  # noqa: F401 -- the fixtures are used by name
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)

from kiro_crew.dashboard import chat_handlers, chat_yolo
from kiro_crew.dashboard.routes import sessions
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.safety_override import safety_override


@web.middleware
async def _owner_request(request: web.Request, handler):
    """The owner's dashboard request (no owner configured: the local subject passes)."""
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


@web.middleware
async def _app_request(request: web.Request, handler):
    request["app"] = "crew-keyboard"
    request["user"] = ""
    return await handler(request)


@web.middleware
async def _internal_request(request: web.Request, handler):
    request["internal_auth"] = True
    request["peer_verified"] = True
    return await handler(request)


def _client(state, middleware) -> TestClient:
    app = web.Application(middlewares=[middleware])
    app["state"] = state
    sessions.register(app)
    return TestClient(TestServer(app))


@pytest.fixture
def audit(monkeypatch) -> list[dict]:
    """Every SEL access record the chat handlers write."""
    events: list[dict] = []
    recorder = SimpleNamespace(log_api_access=lambda **kw: events.append(kw))
    monkeypatch.setattr(chat_handlers, "sel", lambda: recorder)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    return events


def _last_policies(state) -> dict[str, str]:
    """The approval policy each session key was last given."""
    out: dict[str, str] = {}
    for call in state.sessions.set_approval_policy.call_args_list:
        out[call.args[0]] = call.args[1]
    return out


def _yolo_off_rows(audit: list[dict]) -> list[dict]:
    return [
        e
        for e in audit
        if e.get("operation") == "mode_change:yolo" and e.get("outcome") == "disabled"
    ]


@pytest.mark.asyncio
async def test_the_owner_ends_yolo_and_every_chat_keeps_its_mode(state, audit, monkeypatch) -> None:
    # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    a = state.get_or_create_slot("a", origin=SlotOrigin.USER)
    b = state.get_or_create_slot("b", origin=SlotOrigin.USER)
    c = state.get_or_create_slot("c", origin=SlotOrigin.USER)
    async with _client(state, _owner_request) as client:
        for body in (
            {"mode": "trust", "slot": "a"},
            {"mode": "trust_reads", "slot": "b"},
            {"mode": "yolo"},
        ):
            assert (await client.post("/api/chat/mode", json=body)).status == 200
        assert safety_override().is_active() is True
        state.sessions.set_approval_policy.reset_mock()

        resp = await client.post("/api/chat/yolo-off")

        assert (resp.status, await resp.json()) == (200, {"ok": True})
    assert safety_override().is_active() is False
    assert (a._trust, a._trust_reads) == (True, False)
    assert (b._trust, b._trust_reads) == (False, True)
    assert (c._trust, c._trust_reads) == (False, False)
    policies = _last_policies(state)
    assert policies["dashboard:a"] == "auto"
    assert policies["dashboard:c"] == ""
    rows = _yolo_off_rows(audit)
    assert len(rows) == 1
    assert rows[0]["caller"] == "dashboard:mode"
    assert set(rows[0]["resources"].split(",")) == {"a", "b", "c"}
    state.push_slots_update.assert_called()


@pytest.mark.asyncio
async def test_a_declared_grant_is_ended_too(state, audit, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.safety_override.sel", MagicMock())
    safety_override().activate_declared()
    assert safety_override().is_declared is True
    state.get_or_create_slot("a", origin=SlotOrigin.USER)

    async with _client(state, _owner_request) as client:
        resp = await client.post("/api/chat/yolo-off")

    assert resp.status == 200
    assert safety_override().is_active() is False
    assert len(_yolo_off_rows(audit)) == 1


@pytest.mark.asyncio
async def test_an_app_holding_the_session_approval_grant_is_refused(state, audit) -> None:
    safety_override().activate("dashboard")
    state.get_or_create_slot("a", origin=SlotOrigin.USER)

    with patch("kiro_crew.apps.permissions.app_can_manage_session_approvals", return_value=True):
        async with _client(state, _app_request) as client:
            resp = await client.post("/api/chat/yolo-off")
            body = await resp.json()

    assert (resp.status, body["code"]) == (403, "app_yolo_forbidden")
    assert safety_override().is_active() is True
    assert _yolo_off_rows(audit) == []
    assert any(
        e.get("caller") == "crew-keyboard"
        and e.get("operation") == "chat_yolo_off"
        and e.get("outcome") == "allowed"
        for e in audit
    ), "the app passed the session-approval gate before the YOLO refusal"


@pytest.mark.asyncio
async def test_an_attested_cron_caller_is_refused(state, audit) -> None:
    safety_override().activate("dashboard")
    state.get_or_create_slot("a", origin=SlotOrigin.USER)

    attested = AsyncMock(return_value=SimpleNamespace(verified=True, session="cron:nightly"))
    with patch("kiro_crew.dashboard.handlers._shared.member_request_scope", attested):
        async with _client(state, _internal_request) as client:
            resp = await client.post(
                "/api/chat/yolo-off", headers={"X-Session-Key": "cron:nightly"}
            )

    attested.assert_awaited()

    assert resp.status == 403
    assert safety_override().is_active() is True
    assert _yolo_off_rows(audit) == []
    assert any(
        e.get("caller") == "cron:nightly"
        and e.get("operation") == "chat_yolo_off"
        and e.get("outcome") == "denied"
        for e in audit
    )
