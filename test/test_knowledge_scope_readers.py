"""Each reader a bot or an app reaches inherits the one scope rule in ``knowledge/audience.py``.

One test per reader: a list, a shared entity's own text, a relation's attributes, a
dedup collapse, an export, the search behind an agent's context, an entity's items,
related items, and the ingest gate that decides who holds a duplicate. Each leaves out
what another bot's document put there, and each fails when the central rule in
``audience.py`` (``hidden_item_sql``, ``readable_entity``, ``readable_relation_rows``,
``holder_audiences``, ``cite_readable_holders``, ``may_share_holder``) stops filtering.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_knowledge_audience import WORD, _library, _page_app

from kiro_crew.knowledge import audience
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture
def library(tmp_path):
    db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    store, ids = _library(db)
    yield store, ids
    store._close_all_for_tests()


def _item_of(store, source_id: str) -> str:
    return store.db.execute("SELECT id FROM items WHERE source_id = ?", (source_id,)).fetchone()[0]


async def _app_get(store, path: str):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import knowledge as kh

    app = _page_app(store, {"app": "notes", "user": "notes"})
    app.router.add_get("/api/knowledge/entities/{id}/graph", kh.get_entity_graph)
    app.router.add_get("/api/knowledge/items/{id}/related", kh.get_related_items)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(path)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_list_leaves_out_a_bot_only_document(library):
    store, _ids = library
    status, page = await _app_get(store, "/api/knowledge/items?limit=50")
    assert status == 200
    assert {i["title"] for i in page["items"]} == {"global note"}


@pytest.mark.asyncio
async def test_a_shared_entity_keeps_no_text_a_bot_only_document_wrote(library):
    store, ids = library
    a_item, g_item = _item_of(store, ids["a"]), _item_of(store, ids["global"])
    # Bot A's document names the entity first and writes its text; a Global one names it too.
    shared = store.add_entity(
        "Ravenhold", "place", description="Privatedesc", aliases=["Privalias"]
    )
    store.add_mention(a_item, shared)
    store.add_mention(g_item, shared)
    store.db.commit()
    for path in (
        f"/api/knowledge/items/{g_item}",
        "/api/knowledge/entities?q=Ravenhold",
        "/api/knowledge/export",
    ):
        status, body = await _app_get(store, path)
        text = str(body)
        assert status == 200, path
        assert "Ravenhold" in text, path
        assert "Privatedesc" not in text and "Privalias" not in text, path


@pytest.mark.asyncio
async def test_a_graph_edge_carries_only_a_readable_relations_attributes(library):
    store, ids = library
    a_item, g_item = _item_of(store, ids["a"]), _item_of(store, ids["global"])
    left = store.add_entity("Leftnode", "thing")
    right = store.add_entity("Rightnode", "thing")
    for item in (a_item, g_item):
        store.add_mention(item, left)
        store.add_mention(item, right)
    store.add_entity_relation(left, right, "public_rel", weight=1.0, source_item_id=g_item)
    # Written last, so the store's one edge for the pair carries the private relation.
    store.add_entity_relation(left, right, "private_rel", weight=9.0, source_item_id=a_item)
    store.db.commit()
    for path in ("/api/knowledge/graph", f"/api/knowledge/entities/{left}/graph"):
        status, body = await _app_get(store, path)
        assert status == 200, path
        pair = [e for e in body["edges"] if (e["source"], e["target"]) == (left, right)]
        assert pair == [{"source": left, "target": right, "type": "public_rel", "weight": 1.0}]


def test_dedup_never_widens_who_reads_through_a_holder(library):
    from kiro_crew.knowledge.dedup import dedup_sweep

    store, ids = library
    second_a = store.add_source("A more", "local_folder", "/a2", audience="member-a")
    older = _item_of(store, ids["a"])
    newer = store.add_item("a newer", f"{WORD} lives in the a note", "chunk", second_a)
    store.db.execute("UPDATE items SET content_hash = 'same' WHERE id IN (?, ?)", (older, newer))
    # The older copy is also held by a Global source; the newer one by bot A only.
    store.add_source_location(older, ids["global"])
    store.db.commit()
    assert dedup_sweep(store, apply=True) == []
    # Both copies stay, and Global still cannot read bot A's newer one.
    global_view = audience.scope_for(audience.GLOBAL_ONLY)
    assert audience.visible_ids_among(store.db, [older, newer], global_view) == {older}


@pytest.mark.asyncio
async def test_an_export_reowns_a_kept_item_so_it_still_imports(library, tmp_path):
    store, ids = library
    a_item = _item_of(store, ids["a"])
    store.add_source_location(a_item, ids["global"])
    store.db.commit()
    status, bundle = await _app_get(store, "/api/knowledge/export")
    assert status == 200
    kept = {i["id"]: i for i in bundle["items"]}
    assert a_item in kept and kept[a_item]["source_id"] == ids["global"]
    assert ids["a"] not in str(bundle) and ids["b"] not in str(bundle)
    assert set(kept) == {_item_of(store, ids["global"]), a_item}
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.import_bundle(bundle)
        assert target.db.execute("SELECT 1 FROM items WHERE id = ?", (a_item,)).fetchone()
    finally:
        target._close_all_for_tests()


@pytest.mark.asyncio
async def test_agent_context_hides_a_source_made_while_the_search_was_queued(library):
    from kiro_crew.dashboard.handlers import knowledge_agent_context as ctx

    store, _ids = library
    request = SimpleNamespace(app={"state": SimpleNamespace(knowledge_store=store)})
    late: dict[str, str] = {}

    async def queued(func, *args, **kwargs):
        # A bot B upload lands after the reader was named and before the search runs.
        source = store.add_source("B late", "local_folder", "/late", audience="member-b")
        late["item"] = store.add_item("late note", f"{WORD} in a late note", "chunk", source)
        store.db.commit()
        return func(*args, **kwargs)

    with (
        patch("kiro_crew.dashboard.handlers.knowledge.run_in_embed_pool", queued),
        patch(
            "kiro_crew.knowledge.connectors.bedrock_kb.augment_with_remote", lambda s, q, n, r: r
        ),
    ):
        rows = await ctx.ranked_results(request, WORD, 10, reader=audience.for_member("member-a"))
    titles = {r["title"] for r in rows}
    assert late["item"] and "late note" not in titles
    assert titles == {"global note", "a note"}


@pytest.mark.asyncio
async def test_an_entitys_items_cite_a_readable_holder_never_a_hidden_owner(library):
    store, ids = library
    a_item = _item_of(store, ids["a"])
    store.add_source_location(a_item, ids["global"])
    store.db.commit()
    status, rows = await _app_get(store, f"/api/knowledge/entities/by-name/{WORD}/items")
    assert status == 200
    owners = {r["id"]: r["source_id"] for r in rows}
    assert owners[a_item] == ids["global"]
    assert _item_of(store, ids["b"]) not in owners


@pytest.mark.asyncio
async def test_related_items_cite_a_readable_holder_never_a_hidden_owner(library):
    store, ids = library
    a_item, g_item = _item_of(store, ids["a"]), _item_of(store, ids["global"])
    store.add_source_location(a_item, ids["global"])
    store.db.commit()
    status, rows = await _app_get(store, f"/api/knowledge/items/{g_item}/related")
    assert status == 200
    owners = {r["id"]: r["source_id"] for r in rows}
    assert owners[a_item] == ids["global"]
    assert _item_of(store, ids["b"]) not in owners


@pytest.mark.asyncio
async def test_a_duplicate_from_another_audience_keeps_its_own_holder(tmp_path):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.knowledge.chunker import HeadingAwareChunker
    from kiro_crew.knowledge.ingestion import IngestionPipeline
    from kiro_crew.knowledge.readers import FileReader

    store = KnowledgeStore(str(tmp_path / "k.db"))
    try:
        extractor = MagicMock()
        extractor._pool = None
        extractor.extract_batch = AsyncMock(
            side_effect=lambda contents: [
                {"category": "document", "summary": "s", "entities": []} for _ in contents
            ]
        )
        pipeline = IngestionPipeline(
            store=store,
            extractor=extractor,
            chunker=HeadingAwareChunker(),
            reader=FileReader(),
            embedder=None,
        )
        bot = store.add_source("B notes", "local_file", "upload://b", audience="member-b")
        shared = store.add_source("Global notes", "local_file", "upload://g")
        text = f"{WORD} is the same text in two audiences"
        await pipeline.ingest_text(text, title="B copy", source_id=bot)
        await pipeline.ingest_text(text, title="Global copy", source_id=shared)
        located = store.db.execute(
            "SELECT 1 FROM source_locations sl JOIN items i ON i.id = sl.item_id "
            "WHERE sl.source_id = ? AND i.source_id = ?",
            (shared, bot),
        ).fetchone()
        assert located is None
        owned = store.db.execute(
            "SELECT COUNT(*) FROM items WHERE source_id = ?", (shared,)
        ).fetchone()[0]
        assert owned >= 1
    finally:
        store._close_all_for_tests()


def test_a_scoped_vector_window_stays_under_the_sqlite_variable_limit(library):
    from kiro_crew.knowledge.retrieval import HybridRetriever

    store, _ids = library
    retriever = HybridRetriever(store)
    ranked = [(f"missing-{n}", 1.0) for n in range(40000)]
    kept = retriever._visible_top(ranked, 10000, audience.scope_for(audience.GLOBAL_ONLY))
    assert len(kept) >= 10000


@pytest.mark.asyncio
async def test_an_upload_refused_for_another_audience_gives_back_its_import_budget(library):
    import contextlib
    from unittest.mock import AsyncMock, MagicMock

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import knowledge as kh

    store, _ids = library
    # An older row: bot B's, at the address a Global upload of x.md takes.
    store.add_source("x.md", "local_file", "upload://x.md", audience="member-b")
    pipeline = SimpleNamespace(
        ingest_file=AsyncMock(),
        reserve_import_budget=AsyncMock(return_value="token-1"),
        release_import_budget=MagicMock(),
        ingestion_in_flight=contextlib.nullcontext,
    )
    app = web.Application()
    app["state"] = SimpleNamespace(knowledge_store=store, owner_id="owner")
    app["knowledge_pipeline"] = pipeline
    app.router.add_post("/api/knowledge/ingest", kh.ingest_file)

    async def owner_gate(_request, _operation):
        return None

    # A Global upload of x.md, refused because that row is another audience's.
    raw = (
        b"--b0\r\n"
        b'Content-Disposition: form-data; name="file"; filename="x.md"\r\n'
        b"Content-Type: text/markdown\r\n\r\n# x\nbody\n\r\n--b0--\r\n"
    )
    with patch.object(kh, "require_owner_for_dashboard_caller", owner_gate):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/knowledge/ingest",
                data=raw,
                headers={"Content-Type": "multipart/form-data; boundary=b0"},
            )
            body = await resp.json()
    assert resp.status == 409 and body["code"] == "upload_audience_conflict", body
    pipeline.release_import_budget.assert_called_once_with("token-1")
    pipeline.ingest_file.assert_not_called()


def test_an_item_with_no_source_and_no_holder_stays_visible(library):
    store, _ids = library
    loose = store.add_item("loose note", f"{WORD} with no holder", "chunk", None)
    store.db.commit()
    app_view = audience.scope_for(audience.GLOBAL_ONLY)
    assert audience.visible_ids_among(store.db, [loose], app_view) == {loose}
    assert not audience.item_is_hidden(store.db, loose, app_view)


@pytest.mark.asyncio
async def test_related_items_fill_the_limit_with_items_the_caller_may_read(library):
    store, ids = library
    g_item, a_item = _item_of(store, ids["global"]), _item_of(store, ids["a"])
    other = store.add_item("other global", "another global note", "chunk", ids["global"])
    # Bot A's item shares two entities with the Global item, the other Global one only one.
    extra = store.add_entity("Extraname", "thing")
    for item in (g_item, a_item):
        store.add_mention(item, extra)
    store.add_mention(other, store.find_entity("Quartzling")["id"])
    store.db.commit()
    status, rows = await _app_get(store, f"/api/knowledge/items/{g_item}/related?limit=1")
    assert status == 200
    assert [r["id"] for r in rows] == [other]


@pytest.mark.asyncio
async def test_a_bot_named_global_uploads_for_itself_not_for_global(library):
    import contextlib
    from unittest.mock import AsyncMock, MagicMock

    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import knowledge as kh
    from kiro_crew.dashboard.handlers import knowledge_access

    store, _ids = library
    app = web.Application()
    app["state"] = SimpleNamespace(knowledge_store=store, owner_id="owner")
    app["knowledge_pipeline"] = SimpleNamespace(
        ingest_file=AsyncMock(),
        reserve_import_budget=AsyncMock(return_value=None),
        release_import_budget=MagicMock(),
        ingestion_in_flight=contextlib.nullcontext,
    )
    app.router.add_post("/api/knowledge/ingest", kh.ingest_file)

    async def owner_gate(_request, _operation):
        return None

    form = aiohttp.FormData()
    form.add_field("file", b"# g\nbody\n", filename="g.md", content_type="text/markdown")
    with (
        patch.object(kh, "require_owner_for_dashboard_caller", owner_gate),
        patch.object(kh, "audience_bot_names", lambda: {"member-g": "global"}),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/knowledge/ingest?audience_bot=global", data=form)
            body = await resp.json()
    assert resp.status == 200, body
    row = store.db.execute(
        "SELECT audience FROM sources WHERE id = ?", (body["source_id"],)
    ).fetchone()
    assert row[0] == "member-g"
    # The page's picker reads ?audience=global as that bot, and only ":global" as Global.
    request = SimpleNamespace(query={"audience": "global"}, get={}.get)
    with patch.object(kh, "audience_bot_names", lambda: {"member-g": "global"}):
        assert await knowledge_access.page_view_member(request) == ((True, "member-g"), None)
        request = SimpleNamespace(query={"audience": knowledge_access.GLOBAL_VIEW}, get={}.get)
        assert await knowledge_access.page_view_member(request) == ((True, None), None)


@pytest.mark.parametrize(("setting", "removed"), [("read", False), ("read_write", True)])
def test_a_grants_session_removes_a_source_only_under_read_write(library, setting, removed):
    import asyncio
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import crew_api_app_turn, local_authorization
    from kiro_crew.dashboard.handlers import knowledge as kh

    store, ids = library
    request = SimpleNamespace(
        get={"internal_auth": True}.get,
        app={"state": SimpleNamespace(knowledge_store=store)},
    )
    grants = MagicMock()
    grants.memory_setting.return_value = setting

    async def body(_request, max_bytes=None):
        return {"source_id": ids["a"]}, None

    async def reader(_request):
        return audience.for_member("member-a")

    with (
        patch.object(kh, "read_bounded_json", body),
        patch.object(kh, "knowledge_reader", reader),
        patch.object(crew_api_app_turn, "grant_of_request", lambda _r: "grant-1"),
        patch.object(local_authorization, "gateway_local_authorization", return_value=grants),
        patch("kiro_crew.sel.sel"),
    ):
        answer = asyncio.run(kh.agent_remove_source(request))
    gone = store.db.execute("SELECT 1 FROM sources WHERE id = ?", (ids["a"],)).fetchone() is None
    assert gone is removed
    assert answer.status == (200 if removed else 403)


@pytest.mark.parametrize(
    ("member", "target", "status", "code"),
    [
        (None, "a", 403, "not_a_bot"),
        ("member-a", "b", 404, "unknown_source"),
        ("member-a", "global", 403, "not_own_source"),
    ],
)
def test_a_refused_source_removal_writes_a_denied_event(library, member, target, status, code):
    import asyncio
    from unittest.mock import MagicMock

    from kiro_crew import aws_consent
    from kiro_crew.dashboard import crew_api_app_turn
    from kiro_crew.dashboard.handlers import knowledge as kh
    from kiro_crew.dashboard.handlers import knowledge_access

    store, ids = library
    request = SimpleNamespace(
        get={"internal_auth": True}.get,
        app={"state": SimpleNamespace(knowledge_store=store)},
    )

    async def body(_request, max_bytes=None):
        return {"source_id": ids[target]}, None

    async def reader(_request):
        return audience.for_member(member) if member else audience.GLOBAL_ONLY

    log = MagicMock()
    with (
        patch.object(kh, "read_bounded_json", body),
        patch.object(kh, "knowledge_reader", reader),
        patch.object(crew_api_app_turn, "grant_of_request", lambda _r: None),
        patch.object(aws_consent, "has_source_attestation", lambda _sid: False),
        patch.object(knowledge_access, "sel", log),
    ):
        answer = asyncio.run(kh.agent_remove_source(request))
    assert answer.status == status
    assert store.db.execute("SELECT 1 FROM sources WHERE id = ?", (ids[target],)).fetchone()
    event = log.return_value.log_tool_invocation.call_args.kwargs
    assert event["tool_name"] == "knowledge.agent_source.remove"
    assert event["outcome"] == "denied"
    assert f"'code': '{code}'" in event["resources"]


def test_a_refusal_still_answers_when_the_event_log_fails():
    import asyncio

    from kiro_crew.dashboard.handlers import knowledge_access

    request = SimpleNamespace(get={"internal_auth": True}.get)

    def broken():
        raise OSError("security event log is unwritable")

    with patch.object(knowledge_access, "sel", broken):
        member, answer = asyncio.run(
            knowledge_access.requested_audience(request, {"audience_bot": "ada"})
        )
    assert member is None
    assert answer.status == 403


@pytest.mark.parametrize("bad_id", [7, ["x"]])
def test_a_non_string_member_id_is_no_bot(bad_id):
    from kiro_crew.dashboard.handlers import knowledge_access

    agents = {
        "ada": SimpleNamespace(member_id=bad_id, display_name="Ada"),
        "bram": SimpleNamespace(member_id="m-bram", display_name=""),
    }
    with patch(
        "kiro_crew.config.loader.KiroCrewConfig.load", return_value=SimpleNamespace(agents=agents)
    ):
        assert knowledge_access.audience_bot_names() == {"m-bram": "bram"}
        assert knowledge_access.audience_bot_choices() == [{"name": "bram", "label": "bram"}]
    assert audience.for_member(bad_id) is audience.GLOBAL_ONLY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "seen"),
    [
        ("&slot=chat-for-b", {"global", "b"}),
        ("&slot=chat-no-bot", {"global"}),
        ("&slot=chat-unreadable", {"global"}),
        ("&slot=chat-b-grant-none", {"global"}),
        ("&slot=chat-b-grant-read", {"global", "b"}),
        ("&slot=chat-not-open", {"global"}),
        ("&slot=", {"global"}),
        ("", {"global", "a", "b"}),
    ],
    ids=[
        "bot B's chat",
        "a chat that is no bot's",
        "a record that cannot be read",
        "bot B's app chat whose grant withholds memory",
        "bot B's app chat whose grant reads memory",
        "a chat that is not open",
        "a new chat before its first send",
        "no chat (the palette)",
    ],
)
async def test_the_owners_kb_picker_searches_what_the_destination_chat_may_read(
    library, query, seen
):
    """``@kb`` in bot B's chat never offers bot A's document; a search for no chat reads all."""
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import local_authorization as la

    store, _ids = library
    # Records are filed under the slot's history key, never the bare slot key.
    records = {
        "dashboard:chat-for-b": ("member-b", ""),
        "dashboard:chat-no-bot": (None, ""),
        "dashboard:chat-b-grant-none": ("member-b", "local-grant:g-none"),
        "dashboard:chat-b-grant-read": ("member-b", "local-grant:g-read"),
    }
    live = {
        "chat-for-b",
        "chat-no-bot",
        "chat-unreadable",
        "chat-b-grant-none",
        "chat-b-grant-read",
    }

    def read_execution(key):
        if key == "dashboard:chat-unreadable":
            raise ValueError("unreadable record")
        member, app = records[key]
        return SimpleNamespace(member_id=member, app=app)

    def get_slot(key):
        if key not in live:
            return None
        return SimpleNamespace(key=key, linked_session_key="", channel_origin=False)

    async def owner_gate(_request, _operation):
        return None

    settings = {"g-none": "none", "g-read": "read"}
    authorization = SimpleNamespace(memory_setting=settings.__getitem__)
    app = _page_app(store, {"app": ""})
    app["state"].get_slot = get_slot
    with (
        patch("kiro_crew.execution_context.read_session_execution", read_execution),
        patch.object(la, "gateway_local_authorization", lambda: authorization),
        patch(
            "kiro_crew.dashboard.handlers.knowledge_agent_context."
            "require_owner_for_dashboard_caller",
            owner_gate,
        ),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.get(f"/api/knowledge/search-for-context?q={WORD}{query}")
            assert resp.status == 200
            body = await resp.json()
    assert {r["title"].split()[0] for r in body["results"]} == seen


@pytest.mark.asyncio
async def test_an_app_embeds_and_counts_only_the_documents_it_may_read(library):
    """Generate embeds and counts Global documents for an app; a rebuild and its job are the owner's."""
    from aiohttp.test_utils import TestClient, TestServer
    from knowledge_handlers_coverage_helpers import _FakeEmbedder

    from kiro_crew.dashboard.handlers import knowledge as kh

    store, ids = library
    store.db.execute("UPDATE items SET embedding = NULL")
    store.db.execute(
        "INSERT INTO ingestion_jobs (id, source_id, status, created_at, updated_at) "
        "VALUES ('rebuild-1', NULL, 'processing', '2026-01-01', '2026-01-01')"
    )
    store.db.commit()
    embedder = _FakeEmbedder()
    app = _page_app(store, {"app": "notes", "user": "notes"})
    app["knowledge_embedder"] = embedder
    app.router.add_post("/api/knowledge/embedding/generate", kh.batch_embed_items)
    app.router.add_get("/api/knowledge/jobs/{id}", kh.get_job)
    async with TestClient(TestServer(app)) as client:
        body = await (await client.post("/api/knowledge/embedding/generate", json={})).json()
        assert body == {"embedded": 1, "total": 1, "remaining": 0}
        assert embedder.embed_calls == ["global note"]
        resp = await client.post("/api/knowledge/embedding/generate", json={"rebuild": True})
        assert resp.status == 403
        assert (await client.get("/api/knowledge/jobs/rebuild-1")).status == 404
    unembedded = store.db.execute(
        "SELECT source_id FROM items WHERE embedding IS NULL ORDER BY source_id"
    ).fetchall()
    assert {r[0] for r in unembedded} == {ids["a"], ids["b"]}
