"""An entity's description and aliases reach a reader only from documents it may read.

An entity row is shared: bot A's document may write its description and aliases,
and a Global document may later mention the same name. Once A's document is gone
(its source removed, or the item deleted) only the Global mention is left, and
nothing but ``entity_text_writers`` remembers whose document wrote the text. Each test reads
one path class (page reads, alias lookup, export) and fails without that record.
"""

from __future__ import annotations

import json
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
    """A writer whose audience is unknown is not recorded as Global."""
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


def _restore(tmp_path, bundle) -> KnowledgeStore:
    target = KnowledgeStore(str(tmp_path / "restored.db"))
    target.import_bundle(bundle)
    return target


@pytest.mark.parametrize("kind", ["full", "namespace", "single item"])
def test_a_restored_owner_backup_keeps_bot_written_text_hidden(tmp_path, kind):
    """The bot's document wrote the text and is gone; only a Global mention is left."""
    origin, ids, items = _library(tmp_path, "member-a")
    _remove_writer(origin, ids, items, "item")
    bundle = {
        "full": origin.export_all,
        "namespace": lambda: origin.export_all(namespace="default"),
        "single item": lambda: origin.export_item(items["global"]),
    }[kind]()
    target = _restore(tmp_path, bundle)
    try:
        entity = target.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert target.find_entity(SECRETS[1])["id"] == entity["id"]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        assert audience.visible_entities(target.db, BOT_A) == {entity["id"]: True}
        assert target.find_entity(SECRETS[1], scope=APP) is None
    finally:
        target._close_all_for_tests()
        origin._close_all_for_tests()


def _strip_writers(bundle: dict, how: str) -> dict:
    """*bundle* as a backup made before writer audiences travelled."""
    if how == "absent":
        bundle.pop("entity_text_writers", None)
    else:
        rows = bundle.get("entity_text_writers", [])
        bundle["entity_text_writers"] = [{**w, "audience": None} for w in rows]
    return bundle


@pytest.mark.parametrize("writers", ["absent", "audience not text"])
def test_an_old_backup_of_global_documents_restores_text_for_every_reader(tmp_path, writers):
    origin, _ids, _items = _library(tmp_path, None)
    target = _restore(tmp_path, _strip_writers(origin.export_all(), writers))
    try:
        entity = target.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: True}
        assert audience.visible_entities(target.db, BOT_A) == {entity["id"]: True}
        assert target.find_entity(SECRETS[1], scope=APP)["id"] == entity["id"]
    finally:
        target._close_all_for_tests()
        origin._close_all_for_tests()


def _sourceless(bundle: dict, *names: str) -> dict:
    """*bundle* with the documents titled *names* in no source, as an old backup may hold them."""
    ids = {i["id"] for i in bundle["items"] if i["title"] in names}
    for item in bundle["items"]:
        if item["id"] in ids:
            item["source_id"] = None
    bundle["source_locations"] = [
        loc for loc in bundle.get("source_locations", []) if loc.get("item_id") not in ids
    ]
    return bundle


@pytest.mark.parametrize("writers", ["absent", "audience not text"])
def test_an_old_backup_of_sourceless_documents_restores_text_for_every_reader(tmp_path, writers):
    """A document in no source is Global, as the live library reads one."""
    origin, _ids, _items = _library(tmp_path, None)
    bundle = _sourceless(_strip_writers(origin.export_all(), writers), "writer note", "global note")
    target = _restore(tmp_path, bundle)
    try:
        entity = target.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: True}
        assert target.find_entity(SECRETS[1], scope=APP)["id"] == entity["id"]
    finally:
        target._close_all_for_tests()
        origin._close_all_for_tests()


@pytest.mark.parametrize("writers", ["absent", "audience not text"])
def test_an_old_backup_with_a_sourceless_and_a_bot_only_mention_keeps_text_hidden(
    tmp_path, writers
):
    origin, _ids, _items = _library(tmp_path, "member-a")
    bundle = _sourceless(_strip_writers(origin.export_all(), writers), "global note")
    target = _restore(tmp_path, bundle)
    try:
        entity = target.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        # The bot's source goes: only the sourceless mention is left, and the text
        # stays hidden because the restore recorded its writer as unknown.
        writer = target.db.execute("SELECT id FROM sources WHERE name = 'Writer docs'").fetchone()
        target.delete_source_cascade(writer[0])
        assert target.find_entity(SECRETS[1])["id"] == entity["id"]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        assert target.find_entity(SECRETS[1], scope=APP) is None
    finally:
        target._close_all_for_tests()
        origin._close_all_for_tests()


@pytest.mark.parametrize("writers", ["absent", "audience not text"])
def test_an_old_backup_with_a_bot_only_mention_restores_text_for_the_owner_only(tmp_path, writers):
    origin, ids, _items = _library(tmp_path, "member-a")
    target = _restore(tmp_path, _strip_writers(origin.export_all(), writers))
    try:
        entity = target.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert target.find_entity(SECRETS[1])["id"] == entity["id"]
        assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        # The bot's source goes too: only the Global mention is left.
        writer = target.db.execute("SELECT id FROM sources WHERE name = 'Writer docs'").fetchone()
        target.delete_source_cascade(writer[0])
        assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        assert audience.visible_entities(target.db, BOT_A) == {entity["id"]: False}
    finally:
        target._close_all_for_tests()
        origin._close_all_for_tests()


def test_a_scoped_export_carries_only_writer_audiences_its_reader_may_read(tmp_path):
    origin, _ids, _items = _library(tmp_path, "member-a")
    try:
        full = origin.export_all()
        eid = origin.find_entity("Driftwood")["id"]
        assert full["entity_text_writers"] == [{"entity_id": eid, "audience": "member-a"}]
        # The app reads the name only: no text, and no writer audience with it.
        as_app = audience.scoped_bundle(origin.db, full, APP)
        assert as_app["entities"][0]["description"] is None
        assert as_app["entity_text_writers"] == []
        # Bot A reads its own text, and the bundle says whose it is.
        as_bot = audience.scoped_bundle(origin.db, full, BOT_A)
        assert as_bot["entity_text_writers"] == full["entity_text_writers"]
        target = _restore(tmp_path, as_bot)
        try:
            assert audience.visible_entities(target.db, APP) == {eid: False}
            assert audience.visible_entities(target.db, BOT_A) == {eid: True}
        finally:
            target._close_all_for_tests()
    finally:
        origin._close_all_for_tests()


def test_a_bundle_whose_writer_audiences_are_not_a_list_is_refused():
    from kiro_crew.dashboard.handlers.knowledge_bundles import _validate_knowledge_bundle

    assert _validate_knowledge_bundle({"entity_text_writers": "member-a"}) == (
        "'entity_text_writers' must be a list"
    )


def test_writer_audiences_go_with_a_pruned_entity(tmp_path):
    """A later entity of the same name starts with no writer of the old text."""
    store, ids, items = _library(tmp_path, "member-a")
    try:
        store.delete_items_batch([items["writer"], items["global"]])
        assert store.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0
        assert store.db.execute("SELECT COUNT(*) FROM entity_text_writers").fetchone()[0] == 0
        new_item = store.add_item("g note", "another note", "chunk", ids["global"])
        store.db.commit()
        _ingest(store, new_item, {"name": "Driftwood", "type": "thing", "description": "open"})
        entity = store.find_entity("Driftwood")
        assert audience.visible_entities(store.db, APP) == {entity["id"]: True}
    finally:
        store._close_all_for_tests()


def test_a_split_entity_merge_carries_the_merged_entitys_writers(tmp_path):
    from kiro_crew.knowledge.entity_resolution import merge_split_entities

    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        g = store.add_source("Global docs", "local_folder", "/g")
        a = store.add_source("A docs", "local_folder", "/a", audience="member-a")
        g_item = store.add_item("g note", "the g note", "chunk", g)
        a_item = store.add_item("a note", "the a note", "chunk", a)
        keep = store.add_entity("Moscow", "place", aliases=["Москва"], item_id=g_item)
        target = store.add_entity("Москва", "place", description=SECRETS[0], item_id=a_item)
        store.add_mention(g_item, keep)
        store.add_mention(a_item, target)
        store.db.commit()
        assert merge_split_entities(store) == 1
        store.delete_source_cascade(a)
        assert SECRETS[0] in store.find_entity("Moscow")["description"]
        assert audience.visible_entities(store.db, APP) == {keep: False}
        assert audience.visible_entities(store.db, BOT_A) == {keep: True}
    finally:
        store._close_all_for_tests()


def test_a_dedup_collapse_keeps_the_writer_audience_of_the_collapsed_copy(tmp_path):
    from kiro_crew.knowledge.dedup import dedup_sweep

    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        g = store.add_source("Global docs", "local_folder", "/g")
        upload = store.add_source("Doc.md", "local_file", "upload://Doc.md", audience="member-a")
        folder = store.add_source("A docs", "local_folder", "/a", audience="member-a")
        g_item = store.add_item("g note", "the g note", "chunk", g)
        loser = store.add_item("Doc.md", "body", "document", upload, content_hash="H1")
        winner = store.add_item("Doc.md", "body", "document", folder, content_hash="H1")
        stamp = "2026-01-01T00:00:00"
        store.db.execute("UPDATE items SET created_at = ?, updated_at = ?", (stamp, stamp))
        store.db.execute(
            "INSERT INTO folder_file_state (source_id, file_path, content_hash, mtime, "
            "item_ids, last_seen, status) VALUES (?, '/a/Doc.md', 'b', 1000.0, ?, ?, 'done')",
            (folder, f'["{winner}"]', stamp),
        )
        store.db.commit()
        _ingest(store, loser, {"name": "Driftwood", "type": "thing", "description": SECRETS[0]})
        _ingest(store, g_item, {"name": "Driftwood", "type": "thing"})
        assert [r["reason"] for r in dedup_sweep(store, apply=True)] == ["exact"]
        assert store.get_item(loser) is None
        entity = store.find_entity("Driftwood")
        assert entity["description"] == SECRETS[0]
        assert audience.visible_entities(store.db, APP) == {entity["id"]: False}
        assert audience.visible_entities(store.db, BOT_A) == {entity["id"]: True}
    finally:
        store._close_all_for_tests()


def _two_audiences(tmp_path) -> tuple[KnowledgeStore, dict, dict]:
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    ids = {
        "global": store.add_source("Global docs", "local_folder", "/g"),
        "a": store.add_source("A docs", "local_folder", "/a", audience="member-a"),
    }
    items = {k: store.add_item(f"{k} note", f"the {k} note", "chunk", s) for k, s in ids.items()}
    store.db.commit()
    return store, ids, items


def test_a_global_mention_never_joins_a_bot_only_entity_by_its_alias(tmp_path):
    """Joining by alias would show Global readers the name bot A's document gave."""
    store, _ids, items = _two_audiences(tmp_path)
    try:
        _ingest(store, items["a"], {"name": "Asecretname", "type": "place", "aliases": ["Москва"]})
        _ingest(store, items["global"], {"name": "Москва", "type": "place"})
        names = {n for n in audience.visible_entities(store.db, APP)}
        rows = {r[0]: r[1] for r in store.db.execute("SELECT id, name FROM entities")}
        assert {rows[i] for i in names} == {"Москва"}
        assert len(rows) == 2
    finally:
        store._close_all_for_tests()


def test_a_bot_mention_still_joins_a_global_entity_by_its_alias(tmp_path):
    store, _ids, items = _two_audiences(tmp_path)
    try:
        _ingest(store, items["global"], {"name": "Moscow", "type": "place", "aliases": ["Москва"]})
        _ingest(store, items["a"], {"name": "Москва", "type": "place"})
        assert store.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 1
    finally:
        store._close_all_for_tests()


def test_a_split_merge_never_names_a_global_entity_after_a_bot_only_one(tmp_path):
    from kiro_crew.knowledge.entity_resolution import merge_split_entities

    store, _ids, items = _two_audiences(tmp_path)
    try:
        keep = store.add_entity("Moscow", "place", aliases=["Москва"], item_id=items["a"])
        target = store.add_entity("Москва", "place", item_id=items["global"])
        store.add_mention(items["a"], keep)
        store.add_mention(items["global"], target)
        store.db.commit()
        assert merge_split_entities(store) == 0
        visible = audience.visible_entities(store.db, APP)
        assert list(visible) == [target]
        assert store.find_entity("Москва", scope=APP)["id"] == target
    finally:
        store._close_all_for_tests()


def test_an_alias_a_bot_document_gave_a_global_entity_never_joins_a_global_mention(tmp_path):
    """Bot A's alias on a Global entity must not tell Global readers what it means."""
    store, ids, items = _two_audiences(tmp_path)
    try:
        later = store.add_item("later note", "a later Global note", "chunk", ids["global"])
        store.db.commit()
        _ingest(store, items["global"], {"name": "Москва", "type": "place"})
        _ingest(store, items["a"], {"name": "Asecretname", "type": "place", "aliases": ["Москва"]})
        moscow = store.find_entity("Москва")["id"]
        assert store.find_entity("Asecretname")["id"] == moscow  # bot A joined by its alias
        _ingest(store, later, {"name": "Asecretname", "type": "place"})
        joined = store.db.execute(
            "SELECT entity_id FROM mentions WHERE item_id = ?", (later,)
        ).fetchone()[0]
        assert joined != moscow
    finally:
        store._close_all_for_tests()


def test_a_split_merge_never_bridges_by_an_alias_a_bot_document_wrote(tmp_path):
    from kiro_crew.knowledge.entity_resolution import merge_split_entities

    store, ids, items = _two_audiences(tmp_path)
    try:
        later = store.add_item("later note", "a later Global note", "chunk", ids["global"])
        store.db.commit()
        keep = store.add_entity("Moscow", "place", item_id=items["global"])
        store.add_mention(items["global"], keep)
        store.add_entity_aliases(keep, ["Москва"], items["a"])
        store.add_mention(items["a"], keep)
        target = store.add_entity("Москва", "place", item_id=later)
        store.add_mention(later, target)
        store.db.commit()
        assert merge_split_entities(store) == 0
    finally:
        store._close_all_for_tests()


def _older_release_view(bundle: dict) -> dict:
    """What a release before per-bot audiences reads of an export."""
    from kiro_crew.knowledge.store_parts.bundle_transfer import BOT_ENTITIES_KEY, BOT_SOURCES_KEY

    return {k: v for k, v in bundle.items() if k not in (BOT_SOURCES_KEY, BOT_ENTITIES_KEY)}


@pytest.mark.parametrize("kind", ["full, the bot's document gone", "one Global document"])
def test_an_owner_export_carries_no_bot_entity_text_an_older_release_would_read(tmp_path, kind):
    """Entity text and bot-only names travel where an older release never reads them."""
    from kiro_crew.knowledge.store_parts.bundle_transfer import split_bot_sources

    origin, ids, items = _library(tmp_path, "member-a")
    try:
        hidden = origin.add_entity("Asecretentity", "thing", item_id=items["writer"])
        origin.add_mention(items["writer"], hidden)
        origin.db.commit()
        if kind.startswith("full"):
            # The entity text outlives its writer; no bot document is left to refuse.
            origin.delete_item(items["writer"])
            raw = origin.export_all()
        else:
            raw = origin.export_item(items["global"])
        bundle = split_bot_sources(raw, origin.db)
        old = _restore(tmp_path, _older_release_view(bundle))
        try:
            rows = old.db.execute("SELECT name, description, aliases FROM entities").fetchall()
            assert {r[0] for r in rows} == {"Driftwood"}
            assert not any(s in json.dumps([tuple(r) for r in rows]) for s in SECRETS)
        finally:
            old._close_all_for_tests()
        target = KnowledgeStore(str(tmp_path / "head.db"))
        try:
            target.import_bundle(bundle)
            entity = target.find_entity("Driftwood")
            assert entity["description"] == SECRETS[0]
            assert audience.visible_entities(target.db, APP) == {entity["id"]: False}
        finally:
            target._close_all_for_tests()
    finally:
        origin._close_all_for_tests()
