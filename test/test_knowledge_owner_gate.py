"""Owner gate on the mutating knowledge routes.

A dashboard-user request (``request["app"] == ""``) must come from the owner
before it may change the knowledge library. The other two caller classes keep
the control that already governs them: an internal-secret loopback caller
arrives with no ``app`` key at all, and an app token carries a non-empty app id
that ``_enforce_app_scope`` confines to its manifest's paths.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kh
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.knowledge.store import KnowledgeStore

OWNER = "U0OWNER"
NON_OWNER = "U0NONOWNER"

# Every POST / PATCH / DELETE route setup_knowledge_routes registers.
MUTATING_ROUTES = [
    ("POST", "/api/knowledge/sources", kh.add_source),
    ("POST", "/api/knowledge/pick-folder", kh.pick_folder),
    ("POST", "/api/knowledge/sources/{id}/sync", kh.sync_source),
    ("POST", "/api/knowledge/sources/{id}/confirm", kh.confirm_source),
    ("POST", "/api/knowledge/sources/{id}/pause", kh.pause_source),
    ("POST", "/api/knowledge/sources/{id}/resume", kh.resume_source),
    ("POST", "/api/knowledge/sources/{id}/files/retry", kh.retry_file),
    ("POST", "/api/knowledge/sources/{id}/files/skip", kh.skip_file),
    ("POST", "/api/knowledge/sources/{id}/ingest-text", kh.ingest_text),
    ("DELETE", "/api/knowledge/sources/{id}", kh.delete_source),
    ("PATCH", "/api/knowledge/sources/{id}", kh.rename_source),
    ("POST", "/api/knowledge/ingest", kh.ingest_file),
    ("POST", "/api/knowledge/agent-document", kh.add_agent_document_route),
    ("POST", "/api/knowledge/import", kh.import_bundle),
    ("PATCH", "/api/knowledge/items/{id}", kh.update_item),
    ("DELETE", "/api/knowledge/items/{id}", kh.delete_item),
    ("POST", "/api/knowledge/embedding/generate", kh.batch_embed_items),
    ("POST", "/api/knowledge/search/preview", kh.preview_search),
]

# POST routes that change nothing, so the owner gate does not apply. Each one
# refuses every caller its own gate does not name.
READ_ONLY_POST_ROUTES = {
    # Raw bedrock_kb results for the sandboxed MCP server's remote leg: strict
    # internal (X-Internal-Secret), so no dashboard session reaches it.
    ("POST", "/api/knowledge/remote-search"),
}

# A route only an agent's MCP tool calls: it refuses every caller without the
# internal secret, the owner's own dashboard included, before it reads anything.
AGENT_ONLY_POST_ROUTES = {
    ("POST", "/api/knowledge/agent-remove-source"),
    ("POST", "/api/knowledge/agent-search"),
}


def _caller_middleware(identity: dict, seen: list):
    """Plant one caller class. ``identity`` is copied onto the request as-is,
    so an identity without an ``app`` key yields a request without one."""

    @web.middleware
    async def _mw(request, handler):
        for key, value in identity.items():
            request[key] = value
        seen.append(request)
        return await handler(request)

    return _mw


def _make_app(store, identity: dict, seen: list, pipeline=None):
    app = web.Application(middlewares=[_caller_middleware(identity, seen)])
    state = MagicMock()
    state.knowledge_store = store
    state.owner_id = OWNER
    # Real session maps: a mock slot reads as private whatever the key.
    state._slots = {}
    state._restricted_keys = set()
    state.context_builder._session_memory_modes = {}
    state.subagents.running = []
    app["state"] = state
    app["knowledge_pipeline"] = pipeline if pipeline is not None else MagicMock()
    app["knowledge_llm_pool"] = MagicMock(shutdown=AsyncMock())
    app["knowledge_sync"] = MagicMock(get_connector=MagicMock(return_value=None))
    for method, path, handler in MUTATING_ROUTES:
        app.router.add_route(method, path, handler)
    return app


def _concrete(path: str) -> str:
    return path.replace("{id}", "abc123")


@pytest.fixture()
def real_store(tmp_path):
    s = KnowledgeStore(str(tmp_path / "kb.db"))
    yield s
    s._close_all_for_tests()


def test_route_list_covers_every_mutating_registration():
    """The two tables above are the full set setup_knowledge_routes registers."""
    app = web.Application()
    app["state"] = MagicMock()
    app["knowledge_pipeline"] = MagicMock()
    kh.setup_knowledge_routes(app)
    registered = {
        (r.method, r.resource.canonical)
        for r in app.router.routes()
        if r.method in {"POST", "PUT", "PATCH", "DELETE"}
    }
    listed = {(m, p) for m, p, _ in MUTATING_ROUTES}
    assert registered == listed | READ_ONLY_POST_ROUTES | AGENT_ONLY_POST_ROUTES


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [OWNER, NON_OWNER], ids=["owner", "non-owner"])
@pytest.mark.parametrize(
    ("path", "handler", "body"),
    [
        ("/api/knowledge/agent-remove-source", kh.agent_remove_source, {"source_id": "x"}),
        ("/api/knowledge/agent-search", kh.agent_search, {"query": "x"}),
    ],
    ids=["remove-source", "search"],
)
async def test_the_agent_only_route_refuses_every_dashboard_caller(user, path, handler, body):
    store = MagicMock()
    app = web.Application(middlewares=[_caller_middleware({"user": user, "app": ""}, [])])
    app["state"] = MagicMock(knowledge_store=store)
    app.router.add_post(path, handler)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json=body)
        body = await resp.json()
    assert resp.status == 403
    assert body.get("code") == "internal_only"
    assert store.method_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,handler", MUTATING_ROUTES, ids=[f"{m} {p}" for m, p, _ in MUTATING_ROUTES]
)
async def test_non_owner_dashboard_user_is_refused(method, path, handler, monkeypatch):
    store = MagicMock()
    pipeline = MagicMock()
    add_doc = AsyncMock()
    monkeypatch.setattr(kh, "add_agent_document", add_doc)
    seen: list = []
    app = _make_app(store, {"user": NON_OWNER, "app": ""}, seen, pipeline=pipeline)
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, _concrete(path), json={})
        body = await resp.json()
    assert is_owner_dashboard_request(seen[0]) is False
    assert resp.status == 403
    assert body.get("code") == "owner_only"
    assert store.method_calls == []
    assert pipeline.method_calls == []
    add_doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_can_delete_source(real_store):
    sid = real_store.add_source(name="n", source_type="url", uri="https://example.com/a")
    seen: list = []
    app = _make_app(real_store, {"user": OWNER, "app": ""}, seen)
    async with TestClient(TestServer(app)) as client:
        resp = await client.delete(f"/api/knowledge/sources/{sid}")
    assert is_owner_dashboard_request(seen[0]) is True
    assert resp.status == 200
    assert real_store.db.execute("SELECT 1 FROM sources WHERE id = ?", (sid,)).fetchone() is None


@pytest.mark.asyncio
async def test_internal_secret_caller_keeps_agent_document(monkeypatch):
    """An internal-secret loopback caller carries no ``app`` key at all."""
    monkeypatch.setattr(
        kh.KiroCrewConfig,
        "load",
        classmethod(lambda cls: MagicMock(knowledge=MagicMock(auto_add_documents=True))),
    )
    add_doc = AsyncMock(return_value={"status": "added", "title": "t"})
    monkeypatch.setattr(kh, "add_agent_document", add_doc)
    seen: list = []
    app = _make_app(MagicMock(), {}, seen)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/knowledge/agent-document",
            json={"title": "t", "content": "c", "source_uri": "u"},
            headers={"X-Session-Key": "cli_chat"},
        )
    assert "app" not in seen[0]
    assert resp.status == 200
    add_doc.assert_awaited_once()


def _member_scope(session, verified, member=None, mode="persistent"):
    from types import SimpleNamespace

    execution = SimpleNamespace(member_id=member, memory_mode=mode) if member else None
    return SimpleNamespace(session=session, verified=verified, store="", execution=execution)


def _delegate_scope():
    """A session a bot handed work to on another template: it keeps the bot's member id."""
    from types import SimpleNamespace

    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
    from kiro_crew.mate_worker import is_told_of_own_library

    bot = ExecutionContext(
        "member-a", MemoryStoreRef("store-a", "member-a"), "member", "bot-a", selection_name="bot-a"
    )
    delegate = bot.with_template("critic", "critic")
    assert not is_told_of_own_library(delegate)  # no prompt tells it to add; the route lets it
    return SimpleNamespace(session="chat-1", verified=True, store="store-a", execution=delegate)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "status", "code"),
    [
        (_member_scope("chat-1", True, "member-a"), 200, None),
        (_delegate_scope(), 200, None),
        (_member_scope(None, True), 403, "auto_add_documents_disabled"),
        (_member_scope("chat-1", False), 409, "member_identity_unavailable"),
        (_member_scope("chat-1", True, "member-a", "incognito"), 403, "restricted_session"),
        (_member_scope("chat-1", True, "member-a", "temporary"), 403, "restricted_session"),
    ],
    ids=["bot", "delegate", "no-session", "unproven-session", "incognito-bot", "temporary-bot"],
)
async def test_a_bot_adds_to_its_own_library_with_the_switch_off(monkeypatch, scope, status, code):
    """``knowledge.auto_add_documents`` keeps the Global library to what the owner
    asked it to hold. A bot's document goes to that bot's own source, searched only by
    the bot, its workers and the owner, so the switch does not stop it. A caller
    that is no bot still needs the switch, a session the gateway cannot vouch for
    is refused before the switch is read, and an incognito or temporary bot chat
    adds nothing."""

    async def scope_of(_request):
        return scope

    monkeypatch.setattr(
        kh.KiroCrewConfig,
        "load",
        classmethod(lambda cls: MagicMock(knowledge=MagicMock(auto_add_documents=False))),
    )
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.member_request_scope", scope_of)
    add_doc = AsyncMock(return_value={"status": "added", "title": "t"})
    monkeypatch.setattr(kh, "add_agent_document", add_doc)
    app = _make_app(MagicMock(), {"internal_auth": True}, [])
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/knowledge/agent-document",
            json={"title": "t", "content": "c", "source_uri": "sop/t"},
            headers={"X-Session-Key": "chat-1"},
        )
        body = await resp.json()
    assert resp.status == status, body
    if code is None:
        assert add_doc.await_args.kwargs["member_id"] == "member-a"
    else:
        assert body["code"] == code
        add_doc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("member", "restricted", "status", "code"),
    [
        ("member-a", {"dashboard:x"}, 403, "restricted_session"),
        ("member-a", set(), 200, None),
        (None, {"dashboard:x"}, 403, "restricted_session"),
        (None, set(), 200, None),
    ],
    ids=["bot", "persistent-bot", "plain-chat", "persistent-plain-chat"],
)
async def test_a_live_incognito_chat_with_the_switch_on(
    monkeypatch, member, restricted, status, code
):
    """A chat the dashboard tracks as incognito adds nothing, a bot's or a plain
    one, also when its execution record does not say so; a persistent chat adds."""

    async def scope_of(_request):
        return _member_scope("dashboard:x", True, member)

    monkeypatch.setattr(
        kh.KiroCrewConfig,
        "load",
        classmethod(lambda cls: MagicMock(knowledge=MagicMock(auto_add_documents=True))),
    )
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.member_request_scope", scope_of)
    add_doc = AsyncMock(return_value={"status": "added", "title": "t"})
    monkeypatch.setattr(kh, "add_agent_document", add_doc)
    app = _make_app(MagicMock(), {"internal_auth": True}, [])
    state = app["state"]
    state._restricted_keys = restricted
    # Real maps: a mock slot reads as restricted whatever the key.
    state._slots = {}
    state.context_builder._session_memory_modes = {}
    state.subagents.running = []
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/knowledge/agent-document",
            json={"title": "t", "content": "c", "source_uri": "sop/t"},
            headers={"X-Session-Key": "dashboard:x"},
        )
        body = await resp.json()
    assert (resp.status, body.get("code")) == (status, code)
    assert add_doc.await_count == (0 if code else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lost", "code"),
    [
        ("grant", "grant_memory_read_only"),
        ("incognito", "restricted_session"),
        ("switch", "auto_add_documents_disabled"),
        ("", None),
    ],
    ids=["grant-revoked", "turned-incognito", "switch-off", "nothing-lost"],
)
async def test_a_right_lost_during_the_upload_adds_nothing(monkeypatch, lost, code):
    """The route decides after the whole body is in: a grant revoked, a bot chat
    turned incognito, or the switch turned off while a document uploads stops it.
    The switch is read off the event loop: a slow config file must not hold it."""
    import threading
    from types import SimpleNamespace

    from kiro_crew.dashboard import crew_api_app_turn as app_turn
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.handlers import knowledge_agent_context as route_module

    grants = MagicMock()
    grants.memory_setting.return_value = "read_write"
    switch = SimpleNamespace(auto_add_documents=True)
    # A plain chat for the switch, which stops no bot; a bot's chat for the rest.
    member = None if lost == "switch" else "member-a"

    async def scope_of(_request):
        return _member_scope("dashboard:x", True, member)

    loaded_on: list[int] = []

    def load(_cls):
        loaded_on.append(threading.get_ident())
        return MagicMock(knowledge=switch)

    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)
    monkeypatch.setattr(kh.KiroCrewConfig, "load", classmethod(load))
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.member_request_scope", scope_of)
    add_doc = AsyncMock(return_value={"status": "added", "title": "t"})
    monkeypatch.setattr(kh, "add_agent_document", add_doc)
    claims: dict = {"internal_auth": True}
    if lost == "grant":
        claims["app"] = f"{app_turn.LOCAL_GRANT_APP_PREFIX}grt_0123456789abcdef"
    app = _make_app(MagicMock(), claims, [])
    state = app["state"]
    state._restricted_keys = set()
    state._slots = {}
    state.context_builder._session_memory_modes = {}
    state.subagents.running = []
    read_body = route_module.read_bounded_json

    async def read_then_lose(request, **kwargs):
        read = await read_body(request, **kwargs)
        if lost == "grant":
            grants.memory_setting.return_value = "none"
        elif lost == "incognito":
            state._restricted_keys.add("dashboard:x")
        elif lost == "switch":
            switch.auto_add_documents = False
        return read

    monkeypatch.setattr(kh, "read_bounded_json", read_then_lose)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/knowledge/agent-document",
            json={"title": "t", "content": "c", "source_uri": "sop/t"},
            headers={"X-Session-Key": "dashboard:x"},
        )
        body = await resp.json()
    assert (resp.status, body.get("code")) == (403 if code else 200, code)
    assert threading.get_ident() not in loaded_on
    assert bool(loaded_on) is (lost == "switch")
    assert add_doc.await_count == (0 if code else 1)


@pytest.mark.asyncio
async def test_internal_secret_caller_keeps_source_delete(real_store):
    sid = real_store.add_source(name="n", source_type="url", uri="https://example.com/b")
    seen: list = []
    app = _make_app(real_store, {}, seen)
    async with TestClient(TestServer(app)) as client:
        resp = await client.delete(f"/api/knowledge/sources/{sid}")
    assert "app" not in seen[0]
    assert resp.status == 200


@pytest.mark.asyncio
async def test_app_token_caller_keeps_its_scope_control(real_store):
    """An app token is governed by _enforce_app_scope, not the owner gate."""
    sid = real_store.add_source(name="n", source_type="url", uri="https://example.com/c")
    seen: list = []
    app = _make_app(real_store, {"user": NON_OWNER, "app": "md-notebook"}, seen)
    async with TestClient(TestServer(app)) as client:
        resp = await client.delete(f"/api/knowledge/sources/{sid}")
    assert seen[0]["app"] == "md-notebook"
    assert resp.status == 200
