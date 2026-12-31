"""``POST /api/knowledge/agent-document`` refuses an incognito or temporary session.

An incognito or temporary chat learns nothing new, so its agent must not file a
document in the persistent Global library either. The route uses the same
restricted-session test the memory writes take and recognizes no session of its own,
so every other caller still stores under ``knowledge.auto_add_documents``.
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
    return SimpleNamespace(
        memory_mode=mode, is_restricted=mode != "persistent", blocks_reads=mode == "temporary"
    )


def _make_app(slots: dict) -> web.Application:
    @web.middleware
    async def internal(request, handler):
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    state = MagicMock()
    state._slots = slots
    state._restricted_keys = {f"dashboard:{n}" for n, s in slots.items() if s.is_restricted}
    state.context_builder = SimpleNamespace(_session_memory_modes={})
    state.subagents = SimpleNamespace(running=[])
    state.sessions = SimpleNamespace(has_session=lambda key: False)
    app["state"] = state
    app["knowledge_pipeline"] = MagicMock()
    app.router.add_post(ROUTE, kh.add_agent_document_route)
    return app


@pytest.fixture
def add_doc(monkeypatch):
    """The switch is on, the caller is no bot, and its execution record says *mode*."""
    monkeypatch.setattr(
        kh.KiroCrewConfig,
        "load",
        classmethod(lambda cls: MagicMock(knowledge=MagicMock(auto_add_documents=True))),
    )
    fake = AsyncMock(return_value={"status": "added", "title": "t"})
    monkeypatch.setattr(kh, "add_agent_document", fake)
    fake.record_mode = "persistent"

    async def scope_of(request):
        execution = SimpleNamespace(member_id=None, memory_mode=fake.record_mode)
        session = request.headers.get("X-Session-Key", "")
        return SimpleNamespace(session=session, verified=True, store="", execution=execution)

    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.member_request_scope", scope_of)
    return fake


async def _post(app: web.Application, key: str):
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(ROUTE, json=BODY, headers={"X-Session-Key": key})
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_private_chat_is_refused_and_nothing_is_stored(mode, add_doc):
    status, body = await _post(_make_app({"priv": _slot(mode)}), "dashboard:priv")
    assert (status, body["code"]) == (403, "restricted_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_worker_of_a_private_chat_is_refused(mode, add_doc):
    """A worker carries its chat's mode in its execution record, not in a slot."""
    add_doc.record_mode = mode
    status, body = await _post(_make_app({}), "subagent:w1")
    assert (status, body["code"]) == (403, "restricted_session")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "status"),
    [((True, "incognito"), 403), ((True, "temporary"), 403), ((True, None), 403)]
    + [((True, "persistent"), 200), ((False, None), 200)],
    ids=["incognito", "temporary", "unreadable", "persistent", "no-transcript"],
)
async def test_a_chat_whose_tab_closed_answers_by_its_saved_mode(
    monkeypatch, saved, status, add_doc
):
    """A tab closed while its upload ran has no slot left; its transcript keeps the mode."""
    seen: list[str] = []

    def probe(slot_name):
        seen.append(slot_name)
        return saved

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared_session_memory._probe_persisted_session", probe
    )
    status_got, body = await _post(_make_app({}), "dashboard:gone")
    assert status_got == status, body
    assert seen == ["gone"]
    assert add_doc.await_count == (1 if status == 200 else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["", "   "])
async def test_a_caller_naming_no_session_is_refused(key, add_doc):
    """With no session named, nothing shows the caller is not a private chat."""
    status, body = await _post(_make_app({}), key)
    assert (status, body["code"]) == (400, "missing_session_key")
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_persistent_chat_stores_the_document(add_doc):
    status, body = await _post(_make_app({"main": _slot("persistent")}), "dashboard:main")
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    ["cli_chat", "cron:job1", "cron:job1:run7", "hook:default:run-a1", "channel:r1:a1"],
)
async def test_a_headless_persistent_caller_still_stores(key, add_doc):
    """Terminal, scheduled, webhook and room runs have no slot; they store as before."""
    status, body = await _post(_make_app({}), key)
    assert (status, body["status"]) == (200, "added")
    add_doc.assert_awaited_once()
