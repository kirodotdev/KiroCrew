"""A source for one bot is found by that bot and by no other reader, on every read path.

The leak matrix of the RFC "Knowledge sources for one bot, next to the Global library
every bot reads": each read path a bot or an app reaches, with the reader the gateway
names, against a library holding one Global document, one document for bot A and one
for bot B.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from knowledge_agent_search_helpers import gateway_post

from kiro_crew.knowledge import audience
from kiro_crew.knowledge.agent_source import agent_source_uri, ensure_agent_source
from kiro_crew.knowledge.retrieval import ANY_EMBEDDING_SPACE, HybridRetriever
from kiro_crew.knowledge.store import KnowledgeStore

_VEC = [1.0, 0.0, 0.0]
WORD = "zephyrquartz"


def _library(path) -> tuple[KnowledgeStore, dict[str, str]]:
    """A store with a Global, an A-only and a B-only source, one matching document each."""
    store = KnowledgeStore(str(path))
    ids = {
        "global": store.add_source("Global docs", "local_folder", "/g"),
        "a": store.add_source("A docs", "local_folder", "/a", audience="member-a"),
        "b": store.add_source("B docs", "local_folder", "/b", audience="member-b"),
    }
    for key, sid in ids.items():
        item = store.add_item(f"{key} note", f"{WORD} lives in the {key} note", "chunk", sid)
        store.db.execute(
            "UPDATE items SET embedding = ?, embedding_sig = 'x' WHERE id = ?",
            (json.dumps(_VEC), item),
        )
        entity = store.find_entity("Quartzling") or {"id": store.add_entity("Quartzling", "thing")}
        store.add_mention(item, entity["id"])
    store.db.commit()
    return store, ids


@pytest.fixture
def library(tmp_path):
    db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    store, ids = _library(db)
    yield store, ids, tmp_path
    store._close_all_for_tests()


READERS = {
    "owner": (audience.OWNER, {"global", "a", "b"}),
    "bot A": (audience.for_member("member-a"), {"global", "a"}),
    "bot B": (audience.for_member("member-b"), {"global", "b"}),
    "not a bot": (audience.GLOBAL_ONLY, {"global"}),
}


def _seen(results) -> set[str]:
    return {r["title"].split()[0] for r in results}


@pytest.mark.parametrize("who", list(READERS))
@pytest.mark.parametrize("leg", ["keyword", "vector", "graph"])
def test_each_search_leg_returns_only_what_the_reader_may_read(library, who, leg):
    store, _ids, _ = library
    reader, allowed = READERS[who]
    hidden = audience.scope_for(reader)
    retriever = HybridRetriever(store, embedder=lambda q: list(_VEC), embed_sig=ANY_EMBEDDING_SPACE)
    if leg == "keyword":
        found = retriever._keyword_search(WORD, scope=hidden)
    elif leg == "vector":
        found = retriever._vector_search("anything", scope=hidden)
    else:
        found = retriever._graph_search("Quartzling", scope=hidden)
    titles = {
        store.db.execute("SELECT title FROM items WHERE id = ?", (i,)).fetchone()[0].split()[0]
        for i, _ in found
    }
    assert titles == allowed
    assert _seen(retriever.search(WORD, limit=5, scope=hidden)) == allowed


@pytest.mark.parametrize("indexed", [True, False])
def test_search_resolves_only_readable_entity_names_and_aliases(library, indexed, monkeypatch):
    store, ids, _ = library
    shared = store.add_entity("Harbor", "place")
    items = {
        key: store.db.execute("SELECT id FROM items WHERE source_id = ?", (sid,)).fetchone()[0]
        for key, sid in ids.items()
    }
    store.add_mention(items["global"], shared)
    store.add_mention(items["a"], shared)
    store.add_entity_aliases(shared, ["Beacon"])
    if not indexed:
        monkeypatch.setattr(store, "entity_alias_index_ready", lambda: False)
    search = HybridRetriever(store).search
    for reader in (audience.OWNER, audience.for_member("member-a")):
        assert _seen(search("Beacon", scope=audience.scope_for(reader))) == {"global", "a"}
    scope = audience.scope_for(audience.for_member("member-b"))
    assert _seen(search("Harbor", scope=scope)) == {"global"}
    assert search("Beacon", scope=scope) == search("Uncharted", scope=scope) == []

    # A hidden alias must not displace a later readable alias of the same spelling.
    other = store.add_entity("Lighthouse", "place", aliases=["Beacon"])
    store.add_mention(items["b"], other)
    assert _seen(search("Beacon", scope=scope)) == {"b"}


def test_a_document_also_in_a_global_source_stays_visible(library):
    store, ids, _ = library
    a_item = store.db.execute("SELECT id FROM items WHERE source_id = ?", (ids["a"],)).fetchone()[0]
    store.add_source_location(a_item, ids["global"])
    hidden = audience.scope_for(audience.for_member("member-b"))
    assert a_item not in audience.hidden_item_ids(store.db, hidden)


def test_a_document_two_bots_hold_is_visible_to_both_and_hidden_from_the_rest(library):
    store, ids, _ = library
    a_item = store.db.execute("SELECT id FROM items WHERE source_id = ?", (ids["a"],)).fetchone()[0]
    store.add_source_location(a_item, ids["b"])
    for reader, hidden_expected in (
        (audience.for_member("member-b"), False),
        (audience.for_member("member-c"), True),
    ):
        hidden = audience.scope_for(reader)
        assert (a_item in audience.hidden_item_ids(store.db, hidden)) is hidden_expected


def test_an_item_with_no_source_is_global(library):
    store, _ids, _ = library
    loose = store.add_item("loose", "no holder", "chunk", None)
    hidden = audience.scope_for(audience.GLOBAL_ONLY)
    assert loose not in audience.hidden_item_ids(store.db, hidden)


@pytest.mark.parametrize("view, shown", [(None, True), ("member-a", False)])
def test_the_pickers_bot_view_hides_an_item_with_no_holder(library, view, shown):
    # The owner's picker: Global shows a holderless item, one bot's view does not.
    store, _ids, _ = library
    loose = store.add_item("loose", "no holder", "chunk", None)
    store.db.commit()
    scope = audience.scope_for(audience.OWNER).with_view(view)
    assert (loose not in audience.hidden_item_ids(store.db, scope)) is shown
    totals = audience.readable_totals(store.db, scope)
    assert totals["unowned_items"] == (1 if shown else 0)


def test_a_library_with_no_bot_sources_hides_nothing(tmp_path):
    store = KnowledgeStore(str(tmp_path / "k.db"))
    store.add_source("Global docs", "local_folder", "/g")
    try:
        assert audience.scope_for(audience.GLOBAL_ONLY).source_ids(store.db) == frozenset()
    finally:
        store._close_all_for_tests()


def test_a_library_before_the_audience_column_hides_nothing():
    from kiro_crew._sqlite_compat import sqlite3

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sources (id TEXT)")
    assert audience.source_audiences(db) == {}


def test_bot_search_before_the_audience_column_matches_the_owner(tmp_path):
    path = str(tmp_path / "legacy.db")
    store = KnowledgeStore(path)
    try:
        source = store.add_source("Global docs", "local_folder", "/g")
        item = store.add_item("A note", "Solstice", "chunk", source)
        entity = store.add_entity("Harbor", "place", aliases=["Beacon"])
        store.add_mention(item, entity)
        store.db.execute("ALTER TABLE sources DROP COLUMN audience")
    finally:
        store.close()

    store = KnowledgeStore.open_read_only(path)
    try:
        search = HybridRetriever(store).search
        for term, leg in (("Beacon", "graph"), ("Solstice", "keyword")):
            expected = search(term)
            assert [(r["id"], r["match_type"]) for r in expected] == [(item, leg)]
            assert search(term, scope=audience.scope_for(audience.for_member("b"))) == expected
    finally:
        store.close()


def test_every_existing_source_migrates_to_global(tmp_path):
    from kiro_crew._sqlite_compat import sqlite3

    path = tmp_path / "old.db"
    store = KnowledgeStore(str(path))
    store.add_source("old", "local_folder", "/old")
    store._close_all_for_tests()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE sources DROP COLUMN audience")
    raw.commit()
    raw.close()
    store = KnowledgeStore(str(path))
    try:
        assert store.db.execute("SELECT audience FROM sources").fetchone()[0] is None
    finally:
        store._close_all_for_tests()


# ---- the MCP tools: the gateway names the bot, the tool hides the rest ----------------


def _tool(library, name, args, member, *, gateway_up=True):
    from kiro_crew import mcp_core

    store, _ids, home = library
    calls = []

    def fake_get(path, session_key=None, *, timeout=10):
        calls.append(path)
        if not gateway_up:
            raise OSError("gateway down")
        return {"member": member}

    # The search's gateway leg, answering as the reader the gateway names.
    search = gateway_post(store, reader=audience.for_member(member))

    def fake_post(path, body, *a, **kw):
        calls.append(path)
        if not gateway_up:
            raise OSError("gateway down")
        return search(path, body)

    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_get", side_effect=fake_get),
        patch.object(mcp_core, "_post", side_effect=fake_post),
    ):
        return mcp_core._call_tool_inner(name, args), calls


@pytest.mark.parametrize(
    ("member", "allowed"),
    [
        ("member-a", {"global", "a"}),
        ("member-b", {"global", "b"}),
        (None, {"global"}),
    ],
    ids=["bot A", "bot B", "not a bot"],
)
def test_local_knowledge_search_returns_only_what_the_gateway_reader_may_read(
    library, member, allowed
):
    text, calls = _tool(library, "local_knowledge_search", {"query": WORD, "limit": 5}, member)
    assert calls == ["/api/knowledge/agent-search"]
    for key in ("global", "a", "b"):
        assert (f"{key} note" in text) is (key in allowed)


def test_local_knowledge_search_with_the_gateway_down_reads_nothing(library):
    text, _ = _tool(
        library, "local_knowledge_search", {"query": WORD, "limit": 5}, "member-a", gateway_up=False
    )
    assert text.startswith("Could not search the knowledge library:")
    assert "note" not in text


def test_another_bots_source_id_reads_as_absent(library):
    _store, ids, _ = library
    text, _ = _tool(
        library, "local_knowledge_search", {"query": WORD, "source_id": ids["a"]}, "member-b"
    )
    assert "No knowledge source with id" in text
    assert "a note" not in text


def test_knowledge_list_sources_lists_only_the_readers_sources(library):
    text, _ = _tool(library, "knowledge_list_sources", {}, "member-a")
    assert "A docs" in text and "[this bot only]" in text
    assert "B docs" not in text
    assert "2 source(s)" in text


def test_knowledge_dedup_never_names_another_bots_document(library):
    store, ids, _ = library
    store.add_item("b copy", f"{WORD} lives in the b note", "chunk", ids["global"])
    text, _ = _tool(library, "knowledge_dedup", {}, "member-a")
    assert "B docs" not in text and "b note" not in text


def test_the_gateway_is_asked_once_even_when_no_source_is_for_one_bot(library):
    store, ids, _ = library
    store.db.execute("UPDATE sources SET audience = NULL")
    store.db.commit()
    text, calls = _tool(library, "knowledge_list_sources", {}, None)
    assert calls == ["/api/knowledge/agent-scope"]
    assert "B docs" in text


# ---- the gateway: who the reader is, and the page routes --------------------------------


def _request(*, internal=False, app="", member=None, store=None):
    req = {"internal_auth": True} if internal else {}
    if not internal:
        req["app"] = app
    request = SimpleNamespace(
        get=req.get,
        app={"state": SimpleNamespace(knowledge_store=store)},
    )
    execution = SimpleNamespace(member_id=member) if member else None
    scope = SimpleNamespace(verified=True, execution=execution)
    return request, scope


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ({"internal": True, "member": "member-a"}, audience.for_member("member-a")),
        ({"internal": True}, audience.GLOBAL_ONLY),
        ({"app": "notes"}, audience.GLOBAL_ONLY),
        ({}, audience.OWNER),
    ],
    ids=["bot session", "other session", "app token", "owner"],
)
def test_the_reader_comes_from_the_callers_identity(kind, expected):
    from kiro_crew.dashboard.handlers import knowledge_access

    request, scope = _request(**kind)

    async def fake_scope(_request):
        return scope

    with patch("kiro_crew.dashboard.handlers._shared.member_request_scope", fake_scope):
        assert asyncio.run(knowledge_access.knowledge_reader(request)) == expected


def test_an_unverified_session_reads_global_only():
    from kiro_crew.dashboard.handlers import knowledge_access

    request, _ = _request(internal=True)

    async def fake_scope(_request):
        return SimpleNamespace(verified=False, execution=SimpleNamespace(member_id="member-a"))

    with patch("kiro_crew.dashboard.handlers._shared.member_request_scope", fake_scope):
        assert asyncio.run(knowledge_access.knowledge_reader(request)) == audience.GLOBAL_ONLY


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("none", audience.GLOBAL_ONLY),
        ("read", audience.for_member("member-a")),
        ("read_write", audience.for_member("member-a")),
        (OSError("grants unreadable"), audience.GLOBAL_ONLY),
    ],
    ids=["memory none", "memory read", "memory read_write", "grant unreadable"],
)
def test_an_app_grants_session_reads_the_bots_own_documents_only_with_its_memory(setting, expected):
    """A grant's session without the Bot's memory reads Global documents, never the Bot's own."""
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
    from kiro_crew.dashboard.handlers import knowledge_access

    request, scope = _request(internal=True, member="member-a")
    planted = {"internal_auth": True, "app": f"{LOCAL_GRANT_APP_PREFIX}g1"}
    request.get = planted.get

    async def fake_scope(_request):
        return scope

    def memory_setting(grant_id):
        assert grant_id == "g1"
        if isinstance(setting, Exception):
            raise setting
        return setting

    authorization = SimpleNamespace(memory_setting=memory_setting)
    with (
        patch("kiro_crew.dashboard.handlers._shared.member_request_scope", fake_scope),
        patch.object(la, "gateway_local_authorization", lambda: authorization),
    ):
        assert asyncio.run(knowledge_access.knowledge_reader(request)) == expected


def _page_app(store, identity: dict):
    """The page routes an app reads, behind a middleware that plants the caller."""
    from aiohttp import web

    from kiro_crew.dashboard.handlers import knowledge as kh

    @web.middleware
    async def caller(request, handler):
        for key, value in identity.items():
            request[key] = value
        return await handler(request)

    app = web.Application(middlewares=[caller])
    app["state"] = SimpleNamespace(knowledge_store=store, owner_id="owner")
    app["knowledge_pipeline"] = None
    for path, handler in [
        ("/api/knowledge/sources", kh.list_sources),
        ("/api/knowledge/items", kh.list_items),
        ("/api/knowledge/items/{id}", kh.get_item),
        ("/api/knowledge/items/{id}/content", kh.get_item_content),
        ("/api/knowledge/items/{id}/related", kh.get_related_items),
        ("/api/knowledge/items/{id}/export", kh.export_item),
        ("/api/knowledge/source-counts", kh.source_counts),
        ("/api/knowledge/namespaces", kh.list_namespaces),
        ("/api/knowledge/entities", kh.list_entities),
        ("/api/knowledge/entities/by-name/{name}/items", kh.get_entity_items),
        ("/api/knowledge/graph", kh.get_full_graph),
        ("/api/knowledge/stats", kh.get_stats),
        ("/api/knowledge/export", kh.export_all),
        ("/api/knowledge/search-for-context", kh.search_for_context),
        ("/api/knowledge/sources/{id}/files", kh.list_source_files),
    ]:
        app.router.add_get(path, handler)
    app.router.add_delete("/api/knowledge/sources/{id}", kh.delete_source)
    app.router.add_post("/api/knowledge/import", kh.import_bundle)
    return app


def _bot_only_library(store, ids):
    """Give bot A's document its own entity, which no Global document mentions."""
    a_item = store.db.execute("SELECT id FROM items WHERE source_id = ?", (ids["a"],)).fetchone()[0]
    secret = store.add_entity("Secretname", "thing")
    store.add_mention(a_item, secret)
    shared = store.find_entity("Quartzling")["id"]
    store.add_entity_relation(
        shared, secret, "knows", description="Secretrelation", source_item_id=a_item
    )
    return a_item


@pytest.mark.asyncio
async def test_an_app_reads_the_global_view_of_every_page_route_and_never_a_bots(library):
    from aiohttp.test_utils import TestClient, TestServer

    store, ids, _ = library
    a_item = _bot_only_library(store, ids)
    app = _page_app(store, {"app": "notes", "user": "notes"})
    async with TestClient(TestServer(app)) as client:

        async def text(path):
            resp = await client.get(path)
            return resp.status, await resp.text()

        status, body = await text("/api/knowledge/sources")
        assert status == 200 and "Global docs" in body
        assert "A docs" not in body and "B docs" not in body
        for path in (
            "/api/knowledge/items?limit=50",
            f"/api/knowledge/items?q={WORD}",
            "/api/knowledge/source-counts",
            "/api/knowledge/export",
            f"/api/knowledge/search-for-context?q={WORD}",
            "/api/knowledge/entities?q=Secret",
            "/api/knowledge/entities/by-name/Secretname/items",
            "/api/knowledge/graph",
        ):
            status, body = await text(path)
            assert status == 200, (path, body)
            assert "a note" not in body and "b note" not in body, path
            assert "Secretname" not in body and ids["a"] not in body, path
        status, body = await text(f"/api/knowledge/search-for-context?q={WORD}")
        assert "global note" in body
        for path in (
            f"/api/knowledge/items/{a_item}",
            f"/api/knowledge/items/{a_item}/content",
            f"/api/knowledge/items/{a_item}/export",
        ):
            assert (await client.get(path)).status == 404, path
        assert (await client.delete(f"/api/knowledge/sources/{ids['a']}")).status == 404
        # A Global item's detail carries no relation read out of a bot's document.
        g_item = store.db.execute(
            "SELECT id FROM items WHERE source_id = ?", (ids["global"],)
        ).fetchone()[0]
        status, body = await text(f"/api/knowledge/items/{g_item}")
        assert status == 200 and "Secretrelation" not in body and a_item not in body
        # A bot's source scope is an empty page; a hidden row reads like an absent one.
        page = await (await client.get(f"/api/knowledge/items?source_id={ids['a']}")).json()
        assert page["total"] == 0 and page["items"] == []
        hidden_content = await client.get(f"/api/knowledge/items/{a_item}/content")
        absent_content = await client.get("/api/knowledge/items/no-such-item/content")
        assert hidden_content.content_type == absent_content.content_type
        files = await (await client.get(f"/api/knowledge/sources/{ids['a']}/files")).json()
        assert files["files"] == []
        # An import cannot attach a source to a bot's item.
        resp = await client.post(
            "/api/knowledge/import",
            json={
                "sources": [
                    {"id": "s1", "uri": "/elsewhere", "name": "x", "source_type": "local_file"}
                ],
                "source_locations": [{"id": 1, "item_id": a_item, "source_id": "s1"}],
            },
        )
        assert resp.status == 400
        named_hidden_item = await resp.json()
        # A source at a bot source's uri gets the same answer, naming no uri.
        a_uri = store.db.execute("SELECT uri FROM sources WHERE id = ?", (ids["a"],)).fetchone()[0]
        resp = await client.post(
            "/api/knowledge/import",
            json={
                "sources": [{"id": "s2", "uri": a_uri, "name": "x", "source_type": "local_folder"}]
            },
        )
        assert resp.status == 400
        assert await resp.json() == named_hidden_item
        assert a_uri not in named_hidden_item["error"]
        # And so does a bundle that names a source it does not carry.
        resp = await client.post(
            "/api/knowledge/import",
            json={
                "items": [
                    {
                        "id": "i9",
                        "title": "t",
                        "content": "c",
                        "item_type": "chunk",
                        "source_id": "missing",
                    }
                ]
            },
        )
        assert resp.status == 400
        assert await resp.json() == named_hidden_item
        assert (await client.get(f"/api/knowledge/items/{a_item}")).status == 404
        stats = await (await client.get("/api/knowledge/stats")).json()
        assert stats["items"] == 1 and stats["sources"] == 1
    assert store.db.execute("SELECT 1 FROM sources WHERE id = ?", (ids["a"],)).fetchone()


@pytest.mark.asyncio
async def test_the_owner_still_reads_every_source_on_the_page(library):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import knowledge

    store, ids, _ = library
    _bot_only_library(store, ids)

    async def owner_gate(_request, _operation):
        return None

    app = _page_app(store, {"app": ""})
    with patch.object(knowledge, "require_owner_for_dashboard_caller", owner_gate):
        async with TestClient(TestServer(app)) as client:
            body = await (await client.get("/api/knowledge/sources")).text()
            assert "A docs" in body and "B docs" in body
            body = await (await client.get("/api/knowledge/entities?q=Secret")).text()
            assert "Secretname" in body


def _remove(store, source_id, member):
    from kiro_crew.dashboard.handlers import knowledge

    request, _ = _request(internal=True, store=store)

    async def body(_request, max_bytes=None):
        return {"source_id": source_id}, None

    async def reader(_request):
        return audience.for_member(member)

    with (
        patch.object(knowledge, "read_bounded_json", body),
        patch.object(knowledge, "knowledge_reader", reader),
    ):
        return asyncio.run(knowledge.agent_remove_source(request))


@pytest.mark.parametrize(
    ("target", "member", "status"),
    [
        ("a", "member-a", 200),
        ("b", "member-a", 404),
        ("global", "member-a", 403),
        ("a", None, 403),
    ],
    ids=["own source", "other bot's", "Global", "not a bot"],
)
def test_a_bot_removes_only_its_own_source(library, target, member, status):
    store, ids, _ = library
    answer = _remove(store, ids[target], member)
    assert answer.status == status
    still_there = store.db.execute("SELECT 1 FROM sources WHERE id = ?", (ids[target],)).fetchone()
    assert (still_there is None) is (status == 200)


def test_a_bots_added_documents_go_to_its_own_source(tmp_path):
    store = KnowledgeStore(str(tmp_path / "k.db"))
    try:
        global_id, _ = ensure_agent_source(store)
        own_id, _ = ensure_agent_source(store, "member-a")
        rows = {
            r["id"]: (r["uri"], r["audience"])
            for r in store.db.execute("SELECT id, uri, audience FROM sources").fetchall()
        }
        assert rows[global_id] == ("agent://", None)
        assert rows[own_id] == (agent_source_uri("member-a"), "member-a")
    finally:
        store._close_all_for_tests()


def test_a_bundle_keeps_each_sources_audience(library, tmp_path):
    store, _ids, _ = library
    bundle = store.export_all()
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.import_bundle(bundle)
        assert {
            r["name"]: r["audience"]
            for r in target.db.execute("SELECT name, audience FROM sources").fetchall()
        } == {"Global docs": None, "A docs": "member-a", "B docs": "member-b"}
    finally:
        target._close_all_for_tests()


@pytest.mark.parametrize("kind", ["all", "one bot document"])
def test_an_importer_that_reads_sources_only_refuses_a_bundle_with_bot_documents(
    library, tmp_path, kind
):
    """A release before audiences reads ``sources`` only: it must refuse, never restore as Global."""
    from kiro_crew.knowledge.store import KnowledgeBundleError
    from kiro_crew.knowledge.store_parts.bundle_transfer import (
        BOT_ENTITIES_KEY,
        BOT_SOURCES_KEY,
        NOT_IN_BUNDLE,
        split_bot_sources,
    )

    store, ids, _ = library
    a_item = store.db.execute("SELECT id FROM items WHERE source_id = ?", (ids["a"],)).fetchone()[0]
    bundle = split_bot_sources(
        store.export_all() if kind == "all" else store.export_item(a_item), store.db
    )
    assert all(s.get("audience") is None for s in bundle["sources"])
    assert {s["audience"] for s in bundle[BOT_SOURCES_KEY]} <= {"member-a", "member-b"}
    # What a release that reads ``sources`` only sees of this bundle.
    old_view = {k: v for k, v in bundle.items() if k not in (BOT_SOURCES_KEY, BOT_ENTITIES_KEY)}
    target = KnowledgeStore(str(tmp_path / "old.db"))
    try:
        with pytest.raises(KnowledgeBundleError, match=NOT_IN_BUNDLE):
            target.import_bundle(old_view)
        assert target.db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
        # This release reads both lists and keeps each audience.
        target.import_bundle(bundle)
        assert (
            dict(target.db.execute("SELECT name, audience FROM sources").fetchall())["A docs"]
            == "member-a"
        )
    finally:
        target._close_all_for_tests()


@pytest.mark.asyncio
async def test_the_owners_export_carries_bot_sources_apart_from_sources(library):
    from aiohttp.test_utils import TestClient, TestServer

    store, _ids, _ = library

    async def owner_gate(_request, _operation):
        return None

    app = _page_app(store, {"app": ""})
    with patch(
        "kiro_crew.dashboard.handlers.knowledge.require_owner_for_dashboard_caller",
        owner_gate,
    ):
        async with TestClient(TestServer(app)) as client:
            body = await (await client.get("/api/knowledge/export")).json()
    assert [s["name"] for s in body["sources"]] == ["Global docs"]
    assert sorted(s["name"] for s in body["bot_sources"]) == ["A docs", "B docs"]


def test_dedup_never_pairs_documents_of_different_audiences(library):
    from kiro_crew.knowledge.dedup import dedup_sweep

    store, ids, _ = library
    b_text = store.db.execute("SELECT content FROM items WHERE source_id = ?", (ids["b"],))
    text = b_text.fetchone()[0]
    copy = store.add_item("b note", text, "chunk", ids["global"], content_hash="same")
    store.db.execute("UPDATE items SET content_hash = 'same' WHERE source_id = ?", (ids["b"],))
    store.db.commit()
    assert dedup_sweep(store, apply=True) == []
    assert store.db.execute("SELECT 1 FROM items WHERE id = ?", (copy,)).fetchone()
    hidden = audience.scope_for(audience.for_member("member-a"))
    b_items = {
        r[0] for r in store.db.execute("SELECT id FROM items WHERE source_id = ?", (ids["b"],))
    }
    assert b_items <= audience.hidden_item_ids(store.db, hidden)


def test_a_visible_row_cites_a_holder_the_reader_may_read(library):
    store, ids, _ = library
    b_item = store.db.execute("SELECT id FROM items WHERE source_id = ?", (ids["b"],)).fetchone()[0]
    store.add_source_location(b_item, ids["global"], section_title="Global part")
    store.add_source_location(b_item, ids["b"], section_title="B part")
    hidden = audience.scope_for(audience.for_member("member-a"))
    retriever = HybridRetriever(store)
    rows = [r for r in retriever.search(WORD, limit=5, scope=hidden) if r["id"] == b_item]
    assert rows and rows[0]["source"] == ids["global"]
    assert rows[0]["source_name"] == "Global docs"
    assert rows[0].get("section_title") != "B part"


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", WORD], ids=["browse", "search"])
async def test_list_labels_come_only_from_readable_holders(library, query):
    from aiohttp.test_utils import TestClient, TestServer

    store, ids, _ = library
    rows = dict(store.db.execute("SELECT source_id, id FROM items"))
    shared = rows[ids["a"]]
    public = rows[ids["global"]]
    store.add_source_location(shared, ids["global"])
    store.add_source_location(public, ids["a"])
    store.db.execute(
        "INSERT INTO folder_file_state (source_id, file_path, item_ids, last_seen) "
        "VALUES (?, ?, ?, 'now')",
        (ids["a"], "internal-notes.md", json.dumps([shared, public])),
    )
    store.db.commit()
    async with TestClient(TestServer(_page_app(store, {"app": "notes"}))) as client:
        response = await client.get("/api/knowledge/items", params={"q": query})
        assert response.status == 200
        items = (await response.json())["items"]
    assert {item["id"] for item in items} == {shared, public}
    assert all("_file_path" not in item for item in items)


def test_a_write_from_a_session_the_gateway_cannot_vouch_for_is_refused():
    from kiro_crew.dashboard.handlers import knowledge

    request, _ = _request(internal=True)

    async def unproven(_request):
        return SimpleNamespace(session="chat-1", verified=False, execution=None)

    with patch("kiro_crew.dashboard.handlers._shared.member_request_scope", unproven):
        member, refusal = asyncio.run(knowledge.knowledge_writer(request))
    assert member is None and refusal is not None and refusal.status == 409


GRANT_SETTINGS = {
    "no grant": (None, True),
    "memory none": ("none", False),
    "memory read": ("read", False),
    "memory read_write": ("read_write", True),
    "grant unreadable": (OSError("grants unreadable"), False),
}


def _grant_call(call, setting, *, member="member-a", verified=True):
    """Run *call(request)* as bot A's tool call under a grant whose memory is *setting*."""
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX

    request, scope = _request(internal=True, member=member)
    scope.session = "chat-1"
    scope.verified = verified
    planted = {"internal_auth": True}
    if setting is not None:
        planted["app"] = f"{LOCAL_GRANT_APP_PREFIX}g1"
    request.get = planted.get

    async def fake_scope(_request):
        return scope

    def memory_setting(_grant_id):
        if isinstance(setting, Exception):
            raise setting
        return setting

    authorization = SimpleNamespace(memory_setting=memory_setting)
    with (
        patch("kiro_crew.dashboard.handlers._shared.member_request_scope", fake_scope),
        patch.object(la, "gateway_local_authorization", lambda: authorization),
    ):
        return asyncio.run(call(request))


@pytest.mark.parametrize("case", list(GRANT_SETTINGS))
def test_a_bots_document_is_written_only_under_a_grant_that_may_change_memory(case):
    """The write's own audience check refuses a grant without read_write, never writing Global."""
    from kiro_crew.dashboard.handlers import knowledge

    setting, may_change = GRANT_SETTINGS[case]
    member, refusal = _grant_call(knowledge.knowledge_writer, setting)
    if may_change:
        assert (member, refusal) == ("member-a", None)
    else:
        assert member is None and refusal is not None and refusal.status == 403


@pytest.mark.parametrize("case", list(GRANT_SETTINGS))
def test_the_agent_scope_says_whether_the_caller_may_change_the_library(case):
    from kiro_crew.dashboard.handlers import knowledge

    setting, may_change = GRANT_SETTINGS[case]
    response = _grant_call(knowledge.agent_scope, setting)
    assert json.loads(response.text)["may_change"] is may_change


def test_a_session_the_gateway_cannot_vouch_for_may_not_change_the_library():
    from kiro_crew.dashboard.handlers import knowledge

    response = _grant_call(knowledge.agent_scope, None, verified=False)
    assert json.loads(response.text) == {"member": None, "may_change": False}


def test_a_grants_session_with_no_bot_has_its_document_refused_not_written_global():
    from kiro_crew.dashboard.handlers import knowledge

    member, refusal = _grant_call(knowledge.knowledge_writer, "read_write", member=None)
    assert member is None and refusal is not None and refusal.status == 409


@pytest.mark.parametrize(
    ("scope_reply", "deletes"),
    [
        ({"member": "member-a", "may_change": True}, True),
        ({"member": "member-a", "may_change": False}, False),
        ({"member": "member-a"}, False),
    ],
    ids=["may change", "read-only grant", "old gateway"],
)
def test_knowledge_dedup_deletes_only_when_the_gateway_says_the_caller_may_change(
    library, scope_reply, deletes
):
    from kiro_crew import mcp_core

    _store, _ids, home = library
    applied = []

    def sweep(_store, *, apply, scope=None):
        applied.append(apply)
        return []

    def fake_get(_path, session_key=None, *, timeout=10):
        return scope_reply

    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_get", side_effect=fake_get),
        patch.object(mcp_core, "dedup_sweep", sweep),
    ):
        text = mcp_core._call_tool_inner("knowledge_dedup", {"apply": True})
        preview = mcp_core._call_tool_inner("knowledge_dedup", {})
    if deletes:
        assert applied == [True, False]
    else:
        assert applied == [False] and text.startswith("Not deleted")
    assert preview == "No cross-source duplicate documents found."


@pytest.mark.parametrize("kind", [{"internal": True}, {"app": "notes"}], ids=["tool", "app"])
def test_only_the_owner_picks_whom_a_source_is_for(kind):
    from kiro_crew.dashboard.handlers import knowledge

    request, _ = _request(**kind)
    member, refusal = asyncio.run(knowledge.requested_audience(request, {"audience_bot": "ada"}))
    assert member is None and refusal is not None and refusal.status == 403


def test_a_bot_cannot_remove_a_source_with_a_remote_registration(library):
    store, ids, _ = library
    with patch("kiro_crew.aws_consent.has_source_attestation", return_value=True):
        answer = _remove(store, ids["a"], "member-a")
    assert answer.status == 403
    assert store.db.execute("SELECT 1 FROM sources WHERE id = ?", (ids["a"],)).fetchone()


def test_a_bundle_cannot_file_one_audiences_documents_under_another(library, tmp_path):
    from kiro_crew.knowledge.store import KnowledgeBundleError

    store, _ids, _ = library
    bundle = store.export_all()
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.add_source("Same folder", "local_folder", "/a")  # Global here, A's there
        with pytest.raises(KnowledgeBundleError):
            target.import_bundle(bundle)
        assert target.db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    finally:
        target._close_all_for_tests()


@pytest.mark.parametrize(
    ("uri", "planted", "moved_to"),
    [
        ("agent://bot/member-b", None, "agent/bot/member-b"),
        ("agent://bot/member-b", "member-a", "bot/member-a/agent/bot/member-b"),
        ("upload://bot/member-b/notes.md", None, "global/bot/member-b/notes.md"),
        ("upload://bot/member-b/notes.md", "member-a", "bot/member-a/bot/member-b/notes.md"),
        ("agent://", "member-a", "bot/member-a/agent/"),
    ],
    ids=[
        "auto-added global",
        "auto-added other bot",
        "upload global",
        "upload other bot",
        "global row for a bot",
    ],
)
def test_a_bundle_row_at_another_readers_own_uri_moves_to_its_own(
    library, tmp_path, uri, planted, moved_to
):
    store, _ids, _ = library
    bundle = store.export_all()
    bundle["sources"].append(
        {
            "id": "planted",
            "name": "Planted",
            "source_type": "agent",
            "uri": uri,
            "audience": planted,
            "created_at": "2026-01-01T00:00:00",
        }
    )
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.import_bundle(bundle)
        assert (
            target.db.execute("SELECT COUNT(*) FROM sources WHERE uri = ?", (uri,)).fetchone()[0]
            == 0
        )
        row = target.db.execute(
            "SELECT audience FROM sources WHERE uri = ?", ("upload://" + moved_to,)
        ).fetchone()
        assert row is not None and row["audience"] == planted
        # The rest of the backup restored with it.
        assert {r["name"] for r in target.db.execute("SELECT name FROM sources")} >= {
            "Global docs",
            "A docs",
            "B docs",
            "Planted",
        }
    finally:
        target._close_all_for_tests()


def test_a_backup_with_an_older_global_upload_named_bot_restores_whole(library, tmp_path):
    store, ids, _ = library
    legacy = store.add_source("notes.md", "upload", "upload://bot/archive/notes.md")
    store.add_item("legacy note", "kept text", "chunk", legacy)
    store.db.commit()
    bundle = store.export_all()
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.import_bundle(bundle)
        row = target.db.execute(
            "SELECT id, audience FROM sources WHERE uri = 'upload://global/bot/archive/notes.md'"
        ).fetchone()
        assert row is not None and row["audience"] is None
        assert (
            target.db.execute(
                "SELECT COUNT(*) FROM items WHERE source_id = ?", (row["id"],)
            ).fetchone()[0]
            == 1
        )
        assert target.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == len(ids) + 1
    finally:
        target._close_all_for_tests()


def test_a_bundle_keeps_a_bots_own_row_for_that_bot(library, tmp_path):
    store, _ids, _ = library
    bundle = store.export_all()
    bundle["sources"].append(
        {
            "id": "own",
            "name": "Auto-added",
            "source_type": "agent",
            "uri": "agent://bot/member-b",
            "audience": "member-b",
            "created_at": "2026-01-01T00:00:00",
        }
    )
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.import_bundle(bundle)
        row = target.db.execute(
            "SELECT audience FROM sources WHERE uri = 'agent://bot/member-b'"
        ).fetchone()
        assert row is not None and row["audience"] == "member-b"
    finally:
        target._close_all_for_tests()


@pytest.mark.parametrize(
    ("name", "member", "uri"),
    [
        ("notes.md", None, "upload://notes.md"),
        ("bot/member-b/notes.md", None, "upload://global/bot/member-b/notes.md"),
        ("global/x.md", None, "upload://global/global/x.md"),
        ("notes.md", "member-b", "upload://bot/member-b/notes.md"),
    ],
)
def test_a_global_upload_never_takes_a_bots_own_address(name, member, uri):
    assert audience.upload_uri(name, member) == uri
    reserved, owner = audience.reserved_audience(uri)
    assert (owner if reserved else None) == member


@pytest.mark.asyncio
async def test_related_items_follow_the_page_picker(library):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import knowledge

    async def owner_gate(_request, _operation):
        return None

    store, ids, _ = library
    g_item = store.db.execute(
        "SELECT id FROM items WHERE source_id = ?", (ids["global"],)
    ).fetchone()[0]
    app = _page_app(store, {"app": ""})
    with patch.object(knowledge, "require_owner_for_dashboard_caller", owner_gate):
        async with TestClient(TestServer(app)) as client:
            every = await (await client.get(f"/api/knowledge/items/{g_item}/related")).text()
            resp = await client.get(f"/api/knowledge/items/{g_item}/related?audience=:global")
            global_only = await resp.text()
            assert resp.status == 200, global_only
    assert "a note" in every and "b note" in every
    assert "a note" not in global_only and "b note" not in global_only


def test_the_crew_api_searches_global_only_for_an_app_credential(library):
    from kiro_crew.dashboard.handlers import knowledge_agent_context

    store, _ids, _ = library
    request = SimpleNamespace(app={"state": SimpleNamespace(knowledge_store=store)})
    results = asyncio.run(
        knowledge_agent_context.ranked_results(request, WORD, 5, reader=audience.GLOBAL_ONLY)
    )
    assert _seen(results) == {"global"}


def test_a_source_held_here_for_other_readers_is_refused_in_the_not_found_words(library):
    """The store's refusal names no uri or audience: it reads as a missing source."""
    from kiro_crew.knowledge.store import KnowledgeBundleError
    from kiro_crew.knowledge.store_parts.bundle_transfer import NOT_IN_BUNDLE

    store, ids, _ = library
    a_uri = store.db.execute("SELECT uri FROM sources WHERE id = ?", (ids["a"],)).fetchone()[0]
    with pytest.raises(KnowledgeBundleError) as refused:
        store.import_bundle(
            {"sources": [{"id": "s2", "uri": a_uri, "name": "x", "source_type": "local_folder"}]}
        )
    assert str(refused.value) == NOT_IN_BUNDLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bundle",
    [
        {"bot_entities": [{"id": []}], "entities": []},
        {"bot_entities": [{"id": "e1"}], "entities": [{"id": {}}]},
    ],
    ids=["held id a list", "bare id a dict"],
)
async def test_an_entity_id_that_is_no_string_is_refused_as_a_malformed_bundle(library, bundle):
    """Reading the held entities back never raises: the bundle checks refuse the row."""
    from aiohttp.test_utils import TestClient, TestServer

    store, _, _ = library
    async with TestClient(TestServer(_page_app(store, {"app": "", "user": "owner"}))) as client:
        resp = await client.post("/api/knowledge/import", json=bundle)
        assert resp.status == 400
        assert (await resp.json())["code"] == "malformed_knowledge_bundle"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("knowledge_list_sources", {}),
        ("knowledge_dedup", {}),
        ("knowledge_dedup", {"apply": True}),
    ],
    ids=["list sources", "dedup preview", "dedup apply"],
)
def test_a_shared_turn_is_refused_by_the_agent_scope_not_read_as_global_only(library, tool, args):
    """A 403 from the scope route is a refusal, never the Global-only fallback."""
    from kiro_crew import mcp_core
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, SHARED_TURN_REFUSED_CODE

    _store, _ids, home = library
    swept = []

    def sweep(_store, *, apply, scope=None):
        swept.append(apply)
        return []

    refused = {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}
    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_get", return_value=refused),
        patch.object(mcp_core, "dedup_sweep", sweep),
    ):
        text = mcp_core._call_tool_inner(tool, args)
    assert text == f"Error: {SHARED_TURN_REFUSAL}"
    assert swept == []


@pytest.fixture
def global_only_home(tmp_path):
    db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    store = KnowledgeStore(str(db))
    store.add_source("Global docs", "local_folder", "/g")
    store.db.commit()
    store._close_all_for_tests()
    return tmp_path


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("knowledge_list_sources", {}),
        ("knowledge_dedup", {}),
        ("knowledge_dedup", {"apply": True}),
    ],
    ids=["list sources", "dedup preview", "dedup apply"],
)
def test_a_shared_turn_is_refused_even_when_the_library_has_only_global_sources(
    global_only_home, tool, args
):
    """No bot-specific source still means one scope call: the 403 refuses every path."""
    from kiro_crew import mcp_core
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, SHARED_TURN_REFUSED_CODE

    swept = []
    refused = {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}
    with (
        patch.object(mcp_core, "config_dir", return_value=global_only_home),
        patch.object(mcp_core, "_get", return_value=refused),
        patch.object(mcp_core, "dedup_sweep", lambda *_a, **_k: swept.append(1) or []),
    ):
        text = mcp_core._call_tool_inner(tool, args)
    assert text == f"Error: {SHARED_TURN_REFUSAL}"
    assert swept == []


def test_an_owner_chat_still_lists_global_sources_of_a_global_only_library(global_only_home):
    from kiro_crew import mcp_core

    def scope(_path, **_k):
        return {"member": None, "may_change": True}

    with (
        patch.object(mcp_core, "config_dir", return_value=global_only_home),
        patch.object(mcp_core, "_get", scope),
    ):
        text = mcp_core._call_tool_inner("knowledge_list_sources", {})
    assert "Global docs" in text


UNREADABLE_SCOPE_REPLIES = {
    "timeout": TimeoutError("timed out"),
    "connection error": ConnectionRefusedError("refused"),
    "malformed json": {"error": "Invalid JSON response: Expecting value"},
    "server error": {"error": "HTTP Error 500", "server_fault": True},
    "no member field": {"may_change": True},
    "not a mapping": ["member-a"],
    "member not a string": {"member": 7},
}
SCOPE_TOOLS = [
    ("knowledge_list_sources", {}),
    ("knowledge_dedup", {}),
    ("knowledge_dedup", {"apply": True}),
]


@pytest.mark.parametrize("reply", list(UNREADABLE_SCOPE_REPLIES))
@pytest.mark.parametrize(("tool", "args"), SCOPE_TOOLS, ids=["list sources", "preview", "apply"])
def test_a_scope_the_gateway_cannot_give_refuses_and_reads_no_store(library, tool, args, reply):
    """Fail closed: anything but a clean scope answer is a refusal, never Global-only."""
    from unittest.mock import MagicMock

    from kiro_crew import mcp_core

    _store, _ids, home = library
    answer = UNREADABLE_SCOPE_REPLIES[reply]

    def fake_get(_path, session_key=None, *, timeout=10):
        if isinstance(answer, Exception):
            raise answer
        return answer

    store_class = MagicMock(wraps=mcp_core.KnowledgeStore)
    swept = []
    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_get", side_effect=fake_get),
        patch.object(mcp_core, "KnowledgeStore", store_class),
        patch.object(mcp_core, "dedup_sweep", lambda *_a, **_k: swept.append(1) or []),
    ):
        text = mcp_core._call_tool_inner(tool, args)
    assert "could not tell who is asking" in text
    assert "docs" not in text and "note" not in text
    assert store_class.mock_calls == [] and swept == []


@pytest.mark.parametrize(("tool", "args"), SCOPE_TOOLS, ids=["list sources", "preview", "apply"])
def test_a_refused_shared_turn_never_opens_the_store(library, tool, args):
    from unittest.mock import MagicMock

    from kiro_crew import mcp_core
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, SHARED_TURN_REFUSED_CODE

    _store, _ids, home = library
    refused = {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}
    store_class = MagicMock(wraps=mcp_core.KnowledgeStore)
    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_get", return_value=refused),
        patch.object(mcp_core, "KnowledgeStore", store_class),
    ):
        text = mcp_core._call_tool_inner(tool, args)
    assert text == f"Error: {SHARED_TURN_REFUSAL}"
    assert store_class.mock_calls == []


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("local_knowledge_search", {"query": WORD}),
        ("knowledge_list_sources", {}),
        ("knowledge_dedup", {}),
    ],
    ids=["search", "list sources", "dedup"],
)
def test_a_refused_knowledge_call_is_logged_as_failed(library, tool, args):
    from unittest.mock import MagicMock

    from kiro_crew import mcp_core, mcp_shared_calls
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, SHARED_TURN_REFUSED_CODE

    _store, _ids, home = library
    refused = {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}
    log = MagicMock()
    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_get", return_value=refused),
        patch.object(mcp_core, "_post", return_value=refused),
        patch.object(mcp_shared_calls, "sel", lambda: log),
    ):
        text = mcp_core._call_tool(tool, args)
    assert [c.kwargs["outcome"] for c in log.log_tool_invocation.call_args_list] == ["failed"]
    assert text == f"Error: {SHARED_TURN_REFUSAL}"


def _search_in(home, reply):
    from kiro_crew import mcp_core

    with (
        patch.object(mcp_core, "config_dir", return_value=home),
        patch.object(mcp_core, "_post", return_value=reply),
    ):
        return mcp_core._call_tool_inner("local_knowledge_search", {"query": WORD})


@pytest.mark.parametrize("has_library", [True, False], ids=["library", "no library"])
def test_a_shared_turn_search_does_not_say_whether_a_library_exists(tmp_path, has_library):
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, SHARED_TURN_REFUSED_CODE

    if has_library:
        db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
        db.parent.mkdir(parents=True)
        db.touch()
    refused = {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}
    assert _search_in(tmp_path, refused) == f"Error: {SHARED_TURN_REFUSAL}"


@pytest.mark.parametrize(
    ("has_library", "expected"),
    [
        (True, "No relevant knowledge found."),
        (False, "Knowledge Library is not configured. Ingest documents via the dashboard first."),
    ],
    ids=["library", "no library"],
)
def test_an_owner_search_keeps_its_answer(tmp_path, has_library, expected):
    if has_library:
        db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
        db.parent.mkdir(parents=True)
        db.touch()
    assert _search_in(tmp_path, {"available": True, "results": []}) == expected
