"""An entity's description and aliases reach a reader only from documents it may read.

An entity row is shared: bot A's document may write its description and aliases,
and a Global document may later mention the same name. Once A's document is gone
(its source removed, or the item deleted) only the Global mention is left, and
nothing but ``entity_text_writers`` remembers whose document wrote the text. Each test reads
one path class (page reads, alias lookup, export) and fails without that record.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_knowledge_audience import _page_app

from kiro_crew.knowledge import audience
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore

SECRETS = ("Asecretdesc", "Asecretalias")
APP = audience.scope_for(audience.GLOBAL_ONLY)


def _ingest(store, item_id, entity: dict) -> None:
    pipeline = IngestionPipeline(
        store=store, extractor=MagicMock(), chunker=MagicMock(), reader=FileReader(), embedder=None
    )
    pipeline._store_entities({"entities": [entity]}, item_id)


def _library(tmp_path, writer_audience: str | None) -> tuple[KnowledgeStore, dict, dict]:
    """A writer document (for *writer_audience*) names Driftwood first; a Global one later."""
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    ids = {
        "global": store.add_source("Global docs", "local_folder", "/g"),
        "writer": store.add_source("Writer docs", "local_folder", "/w", audience=writer_audience),
    }
    items = {k: store.add_item(f"{k} note", f"the {k} note", "chunk", s) for k, s in ids.items()}
    store.db.commit()
    _ingest(
        store,
        items["writer"],
        {"name": "Driftwood", "type": "thing", "description": SECRETS[0], "aliases": [SECRETS[1]]},
    )
    _ingest(store, items["global"], {"name": "Driftwood", "type": "thing"})
    return store, ids, items


def _remove_writer(store, ids, items, how: str) -> None:
    if how == "source":
        store.delete_source_cascade(ids["writer"])
    else:
        store.delete_item(items["writer"])


@pytest.fixture(params=["source", "item"], ids=["writer source removed", "writer item deleted"])
def bot_writer_gone(request, tmp_path):
    store, ids, items = _library(tmp_path, "member-a")
    _remove_writer(store, ids, items, request.param)
    yield store, items
    store._close_all_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["entity list", "document detail"])
async def test_page_reads_drop_text_a_removed_bot_document_wrote(bot_writer_gone, route):
    store, items = bot_writer_gone
    path = {
        "entity list": "/api/knowledge/entities?q=Drift",
        "document detail": f"/api/knowledge/items/{items['global']}",
    }[route]
    app = _page_app(store, {"app": "notes", "user": "notes"})
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(path)
        body = await resp.text()
    assert resp.status == 200 and "Driftwood" in body, body
    assert not any(s in body for s in SECRETS), body
    # The owner still reads the text.
    row = store.db.execute("SELECT description FROM entities WHERE name = 'Driftwood'").fetchone()
    assert row[0] == SECRETS[0]


def test_alias_lookup_skips_an_alias_a_removed_bot_document_wrote(bot_writer_gone):
    store, _ = bot_writer_gone
    assert store.find_entity(SECRETS[1], scope=APP) is None
    assert store.find_entity("Driftwood", scope=APP)["name"] == "Driftwood"
    assert store.find_entity(SECRETS[1])["name"] == "Driftwood"


@pytest.mark.asyncio
async def test_export_drops_text_a_removed_bot_document_wrote(bot_writer_gone):
    store, _ = bot_writer_gone
    app = _page_app(store, {"app": "notes", "user": "notes"})
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/knowledge/export")
        body = await resp.text()
    assert resp.status == 200 and "Driftwood" in body
    assert not any(s in body for s in SECRETS), body


@pytest.mark.parametrize("how", ["source", "item"])
def test_text_a_removed_global_document_wrote_stays_readable(tmp_path, how):
    store, ids, items = _library(tmp_path, None)
    try:
        _remove_writer(store, ids, items, how)
        clean = audience.visible_entities(store.db, APP)
        assert list(clean.values()) == [True]
        assert store.find_entity(SECRETS[1], scope=APP)["name"] == "Driftwood"
    finally:
        store._close_all_for_tests()


def test_a_library_from_before_the_writer_table_upgrades_and_reads_as_before(tmp_path):
    """Old rows have no writer: the owner reads all, others by today's mention rule."""
    path = str(tmp_path / "old.db")
    store = KnowledgeStore(path)
    g = store.add_source("Global docs", "local_folder", "/g")
    a = store.add_source("A docs", "local_folder", "/a", audience="member-a")
    g_item = store.add_item("g note", "the g note", "chunk", g)
    a_item = store.add_item("a note", "the a note", "chunk", a)
    shared = store.add_entity("Shared", "thing", description="Sdesc", aliases=["Salias"])
    open_ = store.add_entity("Open", "thing", description="Odesc", aliases=["Oalias"])
    store.add_mention(g_item, shared)
    store.add_mention(a_item, shared)
    store.add_mention(g_item, open_)
    # The schema before this change: no writer table, trigger or index.
    store.db.executescript("DROP TRIGGER entity_text_writers_del; DROP TABLE entity_text_writers;")
    counts = {
        t: store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
        for t in ("items", "entities", "mentions", "entity_aliases")
    }
    store._close_all_for_tests()

    store = KnowledgeStore(path)
    try:
        assert store.db.execute("SELECT COUNT(*) FROM entity_text_writers").fetchone()[0] == 0
        for t, n in counts.items():
            assert store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == n  # noqa: S608
        rows = store.db.execute("SELECT name, description, aliases FROM entities").fetchall()
        assert {tuple(r) for r in rows} == {
            ("Shared", "Sdesc", '["Salias"]'),
            ("Open", "Odesc", '["Oalias"]'),
        }
        # Owner: everything, aliases included.
        assert store.find_entity("Salias")["id"] == shared
        assert store.find_entity("Oalias")["id"] == open_
        # Global reader: text only where no hidden document mentions the entity.
        assert audience.visible_entities(store.db, APP) == {shared: False, open_: True}
        assert store.find_entity("Oalias", scope=APP)["id"] == open_
        assert store.find_entity("Salias", scope=APP) is None
        bot_a = audience.scope_for(audience.for_member("member-a"))
        assert audience.visible_entities(store.db, bot_a) == {shared: True, open_: True}
    finally:
        store._close_all_for_tests()


BOT_A = audience.scope_for(audience.for_member("member-a"))


def test_a_bot_keeps_its_own_text_when_its_changed_file_is_re_ingested(tmp_path):
    """A re-ingest adds the new items first and deletes the old ones after."""
    store, ids, items = _library(tmp_path, "member-a")
    try:
        new_item = store.add_item("writer note", "the changed note", "chunk", ids["writer"])
        store.db.commit()
        _ingest(store, new_item, {"name": "Driftwood", "type": "thing"})
        store.delete_items_batch([items["writer"]])
        entity = store.find_entity("Driftwood")
        assert audience.visible_entities(store.db, BOT_A) == {entity["id"]: True}
        assert store.find_entity(SECRETS[1], scope=BOT_A)["id"] == entity["id"]
        assert audience.visible_entities(store.db, APP) == {entity["id"]: False}
    finally:
        store._close_all_for_tests()


def test_a_merge_carries_the_merged_entitys_writers(tmp_path):
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        g = store.add_source("Global docs", "local_folder", "/g")
        a = store.add_source("A docs", "local_folder", "/a", audience="member-a")
        g_item = store.add_item("g note", "the g note", "chunk", g)
        a_item = store.add_item("a note", "the a note", "chunk", a)
        store.db.commit()
        _ingest(store, g_item, {"name": "Keeper", "type": "thing"})
        _ingest(store, a_item, {"name": "Merged", "type": "thing", "description": SECRETS[0]})
        keep, merged = store.find_entity("Keeper")["id"], store.find_entity("Merged")["id"]
        store.merge_entities(keep, merged)
        store.delete_source_cascade(a)
        assert SECRETS[0] in store.find_entity("Keeper")["description"]
        assert audience.visible_entities(store.db, APP) == {keep: False}
        assert audience.visible_entities(store.db, BOT_A) == {keep: True}
    finally:
        store._close_all_for_tests()


def test_an_alias_a_bot_document_added_stays_hidden_after_its_source_goes(tmp_path):
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        g = store.add_source("Global docs", "local_folder", "/g")
        a = store.add_source("A docs", "local_folder", "/a", audience="member-a")
        g_item = store.add_item("g note", "the g note", "chunk", g)
        a_item = store.add_item("a note", "the a note", "chunk", a)
        store.db.commit()
        _ingest(store, g_item, {"name": "Driftwood", "type": "thing"})
        _ingest(store, a_item, {"name": "Driftwood", "type": "thing", "aliases": [SECRETS[1]]})
        store.delete_source_cascade(a)
        assert store.find_entity(SECRETS[1])["name"] == "Driftwood"
        assert store.find_entity(SECRETS[1], scope=APP) is None
        assert store.find_entity(SECRETS[1], scope=BOT_A)["name"] == "Driftwood"
    finally:
        store._close_all_for_tests()


def test_text_from_a_document_whose_source_is_gone_reads_as_hidden(tmp_path):
    """A writer whose audience can no longer be told is not recorded as Global."""
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        g = store.add_source("Global docs", "local_folder", "/g")
        a = store.add_source("A docs", "local_folder", "/a", audience="member-a")
        g_item = store.add_item("g note", "the g note", "chunk", g)
        a_item = store.add_item("a note", "the a note", "chunk", a)
        store.db.commit()
        # The source goes between the item's commit and its entity pass.
        store.db.execute("PRAGMA foreign_keys = OFF")
        store.db.execute("DELETE FROM sources WHERE id = ?", (a,))
        store.db.commit()
        store.db.execute("PRAGMA foreign_keys = ON")
        _ingest(store, a_item, {"name": "Driftwood", "type": "thing", "description": SECRETS[0]})
        _ingest(store, g_item, {"name": "Driftwood", "type": "thing"})
        entity = store.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert audience.visible_entities(store.db, APP) == {entity["id"]: False}
    finally:
        store._close_all_for_tests()


def test_an_imported_bot_documents_text_stays_hidden_after_its_source_goes(tmp_path):
    origin, _ids, _items = _library(tmp_path, "member-a")
    target = KnowledgeStore(str(tmp_path / "target.db"))
    try:
        target.import_bundle(origin.export_all())
        writer = target.db.execute("SELECT id FROM sources WHERE name = 'Writer docs'").fetchone()
        target.delete_source_cascade(writer[0])
        entity = target.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        assert audience.visible_entities(target.db, BOT_A) == {entity["id"]: True}
    finally:
        target._close_all_for_tests()
        origin._close_all_for_tests()
