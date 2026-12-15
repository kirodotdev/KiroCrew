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
        patch.object(ctx, "run_in_embed_pool", queued),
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
