"""``POST /api/knowledge/agent-document`` refuses a private or unknown session.

An incognito or temporary chat learns nothing new, so its agent must not file a
document in the persistent Knowledge Library. The route runs the same two checks
the memory write gate runs, in its order: session recognition, then the
restricted-mode refusal.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kh

ROUTE = "/api/knowledge/agent-document"
BODY = {"title": "t", "content": "c", "source_uri": "u"}


def _slot(mode: str) -> SimpleNamespace:
    return SimpleNamespace(memory_mode=mode, is_restricted=mode != "persistent")


def _make_app(slots: dict, live: dict | None = None, unattested: bool = False) -> web.Application:
    """*live* maps a headless session key the gateway runs to its admitted mode;
    a ``None`` mode is a live allocation whose runner bound no mode. *unattested*
    marks the request the way ``token_auth`` marks a TCP caller no transport attests."""
    live = live or {}

    @web.middleware
    async def mark(request, handler):
        request["unattested_session_key"] = unattested
        return await handler(request)

    app = web.Application(middlewares=[mark])
    state = MagicMock()
    state._slots = slots
    state._restricted_keys = {f"dashboard:{n}" for n, s in slots.items() if s.is_restricted}
    state.sessions = SimpleNamespace(has_session=lambda key: key in live)
    state.subagents = None
    state.context_builder = SimpleNamespace(
        _session_memory_modes={k: m for k, m in live.items() if m is not None}
    )
    app["state"] = state
    app["knowledge_pipeline"] = MagicMock()
    app.router.add_post(ROUTE, kh.add_agent_document_route)
    return app


@pytest.fixture
def add_doc(monkeypatch):
    monkeypatch.setattr(
        kh.KiroCrewConfig,
        "load",
        classmethod(lambda cls: MagicMock(knowledge=MagicMock(auto_add_documents=True))),
    )
    fake = AsyncMock(return_value={"status": "added", "title": "t"})
    monkeypatch.setattr(kh, "add_agent_document", fake)
    return fake


async def _post(app: web.Application, key: str | None):
    headers = {"X-Session-Key": key} if key is not None else {}
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(ROUTE, json=BODY, headers=headers)
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_private_session_is_refused_and_nothing_is_stored(mode, add_doc):
    status, body = await _post(_make_app({"priv": _slot(mode)}), "dashboard:priv")
    assert (status, body["code"]) == (403, "restricted_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_persistent_session_stores_the_document(add_doc):
    status, body = await _post(_make_app({"main": _slot("persistent")}), "dashboard:main")
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_plain_terminal_chat_stores_the_document(add_doc):
    """``kirocrew chat`` presents the fixed key ``cli_chat``: no slot, no transcript."""
    status, body = await _post(_make_app({}), "cli_chat")
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["cron:job1", "cron:job1:run7"])
async def test_a_live_persistent_cron_run_stores_the_document(key, add_doc):
    status, body = await _post(_make_app({}, live={key: "persistent"}), key)
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_live_private_cron_run_is_refused(mode, add_doc):
    key = "cron:job1:run7"
    status, body = await _post(_make_app({}, live={key: mode}), key)
    assert (status, body["code"]) == (403, "restricted_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_live_persistent_webhook_run_stores_the_document(add_doc):
    """A webhook run's key is ``hook:...``; its runner binds a persistent mode."""
    key = "hook:default:1797613478-a1b2c3d4e5f6"
    status, body = await _post(_make_app({}, live={key: "persistent"}), key)
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary", None])
async def test_a_live_webhook_run_with_no_persistent_mode_is_refused(mode, add_doc):
    key = "hook:default:1797613478-a1b2c3d4e5f6"
    status, body = await _post(_make_app({}, live={key: mode}), key)
    assert (status, body["code"]) == (403, "restricted_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_live_room_member_stores_the_document(add_doc):
    """A room member's key is ``channel:<room>:<agent>``; it binds no mode."""
    key = "channel:room1:a1b2c3d4"
    status, body = await _post(_make_app({}, live={key: None}), key)
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["hook:default:1797613478-a1b2c3d4e5f6", "channel:room1:a1b2c3d4"])
async def test_a_webhook_or_room_key_with_no_live_run_is_unknown(key, add_doc):
    status, body = await _post(_make_app({}), key)
    assert (status, body["code"]) == (400, "unknown_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["dashboard:main", "cli_chat"])
async def test_an_unattested_caller_is_refused_whatever_key_it_declares(key, add_doc):
    app = _make_app({"main": _slot("persistent")}, unattested=True)
    status, body = await _post(app, key)
    assert (status, body["code"]) == (403, "session_unattested")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_private_chat_named_ui_is_refused(mode, add_doc):
    """``dashboard:ui`` is the browser's unattested placeholder; no chat is known by it."""
    status, body = await _post(_make_app({"ui": _slot(mode)}), "dashboard:ui")
    assert (status, body["code"]) == (400, "unknown_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_persistent_chat_named_ui_is_unknown(add_doc):
    """No transport attests ``dashboard:ui``, so even a persistent ``ui`` chat is unknown."""
    status, body = await _post(_make_app({"ui": _slot("persistent")}), "dashboard:ui")
    assert (status, body["code"]) == (400, "unknown_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_bare_browser_placeholder_is_unknown(add_doc):
    status, body = await _post(_make_app({}), "dashboard:ui")
    assert (status, body["code"]) == (400, "unknown_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["hook:nightly", "cron:nightly"])
async def test_a_live_run_does_not_take_a_same_named_chats_mode(key, add_doc):
    """A persistent run whose key ends like an incognito chat's name still stores."""
    app = _make_app({"nightly": _slot("incognito")}, live={key: "persistent"})
    status, body = await _post(app, key)
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_live_room_member_does_not_take_a_same_named_chats_mode(add_doc):
    key = "channel:room1:a1b2c3d4"
    app = _make_app({"room1:a1b2c3d4": _slot("incognito")}, live={key: None})
    status, body = await _post(app, key)
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_cron_key_with_no_live_run_is_unknown(add_doc):
    status, body = await _post(_make_app({}), "cron:job1:run7")
    assert (status, body["code"]) == (400, "unknown_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,code",
    [(None, "missing_session_key"), ("dashboard:never-opened", "unknown_session")],
)
async def test_unrecognized_key_is_refused_before_the_restricted_check(
    key, code, add_doc, monkeypatch
):
    restricted = MagicMock(return_value=False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.knowledge_agent_context._is_restricted_session",
        restricted,
        raising=False,
    )
    status, body = await _post(_make_app({}), key)
    assert (status, body["code"]) == (400, code)
    restricted.assert_not_called()
    add_doc.assert_not_awaited()
