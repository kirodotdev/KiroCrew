"""A store write that runs out of room reports why, not "cannot rollback".

Every writer in ``knowledge/store_parts/item_rows.py``, each source-row writer in
``source_rows.py`` that takes its own write lock, and the other writers of the knowledge,
memory and task stores that open their own transaction, open ``BEGIN IMMEDIATE`` and roll
back when their body raises. On a full disk or an I/O error SQLite may already have
rolled the whole transaction back before the error reaches Python. A ``ROLLBACK`` then
fails with "cannot rollback - no transaction is active", and raised from the ``except``
block that error replaces the one that names the cause.

Two ways in, both on a real store:

* ``PRAGMA max_page_count`` makes SQLite itself refuse to grow the file, with the same
  ``SQLITE_FULL`` a full filesystem gives, on every platform.
* ``_Faulty`` fails one statement the way SQLite fails it. On a full disk the write-ahead
  log append at ``COMMIT`` fails, and SQLite rolls the transaction back before it raises;
  the fake runs that rollback on the real connection, then raises SQLite's error. A
  delete can reuse the pages it frees, so the page cap cannot fail one reliably.

What each check reads is what a person or a log reader is shown: the raised error.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge.store import KnowledgeStore

FULL = "database or disk is full"
LOCKED = "database is locked"


@pytest.fixture
def store(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


class _Faulty:
    """The store's connection, failing each statement in *fail* with its message.

    With *rolled_back*, SQLite's own rollback runs on the real connection first, as on a
    full disk; without it the transaction stays open, as on a busy ``COMMIT``. *seen*
    records every statement the writer sent; the rest reach the real connection.
    """

    def __init__(self, real, fail: dict[str, str], *, rolled_back: bool, error=None) -> None:
        self._real, self._fail, self._rolled_back = real, fail, rolled_back
        self._error = error or sqlite3.OperationalError
        self.seen: list[str] = []

    def execute(self, sql, *args):
        self.seen.append(sql)
        if sql in self._fail:
            if self._rolled_back and self._real.in_transaction:
                self._real.execute("ROLLBACK")
            raise self._error(self._fail[sql])
        return self._real.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._real, name)


@contextlib.contextmanager
def _faulty(store, fail: dict[str, str], *, rolled_back: bool):
    real = store.db
    fake = _Faulty(real, fail, rolled_back=rolled_back)
    store._thread_local.conn = fake
    try:
        yield fake
    finally:
        store._thread_local.conn = real


def _seed(store) -> SimpleNamespace:
    sid = store.add_source("notes", "local_file", "upload://notes")
    ids = [
        store.add_item(
            f"t{i}", f"body {i}", "document", source_id=sid, chunk_index=i, content_hash="H1"
        )
        for i in range(4)
    ]
    # A folder an older build registered by itself: the scan funnel retires it.
    auto = store.add_source(
        "Workspace Documents", "local_folder", "auto-folder", properties={"auto_added": True}
    )
    return SimpleNamespace(sid=sid, ids=ids, auto=auto)


def _rows(store) -> list[tuple]:
    """Every item and source row, to show that a failed write left nothing behind."""
    db = store.db
    items = db.execute("SELECT * FROM items ORDER BY id").fetchall()
    sources = db.execute("SELECT * FROM sources ORDER BY id").fetchall()
    return [tuple(row) for row in items + sources]


def _no_room_to_grow(store) -> None:
    """Cap the database at its size, with a compact index and no free page."""
    db = store.db
    db.execute("INSERT INTO items_fts (items_fts) VALUES ('optimize')")
    db.execute("VACUUM")
    db.execute(f"PRAGMA max_page_count = {db.execute('PRAGMA page_count').fetchone()[0]:d}")


def _replace_group(store, r, **kwargs):
    old, new = r.ids[:2], r.ids[2:]
    store.delete_group_unless_edited(
        store.items_updated_at(old), new, owner_source_id=r.sid, **kwargs
    )


_WRITES = {
    "add_item": lambda s, r: s.add_item("new", "new body", "document", source_id=r.sid),
    "update_item": lambda s, r: s.update_item(r.ids[0], title="renamed"),
    "delete_item": lambda s, r: s.delete_item(r.ids[0]),
    "delete_items_batch": lambda s, r: s.delete_items_batch(r.ids),
    "delete_group_unless_edited": _replace_group,
    "delete_source_cascade": lambda s, r: s.delete_source_cascade(r.sid),
    "merge_source_properties": lambda s, r: s.merge_source_properties(
        r.sid, set_keys={"scan_paused": True}, sync_status="paused"
    ),
    "revise_source_properties": lambda s, r: s.revise_source_properties(r.sid, lambda p: "error"),
    "retire_auto_registered_folder": lambda s, r: s.retire_auto_registered_folder(r.auto),
}


@pytest.mark.parametrize("write", _WRITES.values(), ids=list(_WRITES))
@pytest.mark.parametrize(
    "message, rolled_back",
    [(FULL, True), (LOCKED, False)],
    ids=["sqlite-rolled-back", "transaction-still-open"],
)
def test_a_failed_commit_raises_its_own_error(store, write, message, rolled_back):
    """After SQLite's own rollback the writer sends nothing more; else it rolls back."""
    r = _seed(store)
    before = _rows(store)
    with _faulty(store, {"COMMIT": message}, rolled_back=rolled_back) as fake:
        with pytest.raises(sqlite3.OperationalError) as caught:
            write(store, r)
    assert str(caught.value) == message
    assert fake.seen.count("COMMIT") == 1
    assert fake.seen[-1] == ("COMMIT" if rolled_back else "ROLLBACK")
    assert not store.db.in_transaction
    assert _rows(store) == before


def test_an_update_with_no_room_left_reports_a_full_disk(store):
    """SQLite's own SQLITE_FULL: the UPDATE needs pages the cap refuses."""
    r = _seed(store)
    before = _rows(store)
    _no_room_to_grow(store)
    raised = []
    for n in range(3):
        with pytest.raises(sqlite3.OperationalError) as caught:
            store.update_item(r.ids[0], content=f"grown text {n} " * 4000)
        raised.append(str(caught.value))
    assert raised == [FULL] * 3
    assert not store.db.in_transaction
    assert _rows(store) == before


def test_saving_ignore_patterns_with_no_room_left_reports_a_full_disk(store):
    """The same through a source row: the Knowledge page saves a long ignore list."""
    r = _seed(store)
    before = _rows(store)
    _no_room_to_grow(store)
    raised = []
    for n in range(3):
        patterns = [f"build-output-{n}-{i}/**" for i in range(1000)]
        with pytest.raises(sqlite3.OperationalError) as caught:
            store.merge_source_properties(r.sid, set_keys={"ignore_patterns": patterns})
        raised.append(str(caught.value))
    assert raised == [FULL] * 3
    assert not store.db.in_transaction
    assert _rows(store) == before


def _rename_to_null(store, r):
    store.update_item(r.ids[0], title=None)


def _caller_write_fails(store, r):
    def fail(group):
        raise RuntimeError("the caller's write failed")

    _replace_group(store, r, in_txn=fail)


def _insert_too_big(store, r):
    _no_room_to_grow(store)
    store.add_item("big", "zz " * 40000, "document", source_id=r.sid)


def _revise_fails(store, r):
    def revise(props):
        props["half"] = "written"
        raise ValueError("the revision failed")

    store.revise_source_properties(r.sid, revise)


@pytest.mark.parametrize(
    "write, error, message",
    [
        (_rename_to_null, sqlite3.IntegrityError, "NOT NULL constraint failed: items.title"),
        (_caller_write_fails, RuntimeError, "the caller's write failed"),
        (_insert_too_big, sqlite3.OperationalError, FULL),
        (_revise_fails, ValueError, "the revision failed"),
    ],
    ids=["constraint", "caller-raise", "statement-full", "revise-raise"],
)
def test_an_error_with_the_transaction_open_is_rolled_back_and_raised(store, write, error, message):
    """Left alone: each fails inside the transaction and leaves it for the writer to end."""
    r = _seed(store)
    before = _rows(store)
    with pytest.raises(error) as caught:
        write(store, r)
    assert str(caught.value) == message
    assert not store.db.in_transaction
    assert _rows(store) == before


def test_a_rollback_that_fails_with_the_transaction_open_still_raises(store):
    """Left alone: the ROLLBACK's own error surfaces, the commit's kept as its context."""
    r = _seed(store)
    fail = {"COMMIT": LOCKED, "ROLLBACK": "disk I/O error"}
    with _faulty(store, fail, rolled_back=False) as fake:
        with pytest.raises(sqlite3.OperationalError) as caught:
            store.delete_item(r.ids[0])
    assert fake.seen[-2:] == ["COMMIT", "ROLLBACK"]
    assert (str(caught.value), str(caught.value.__context__)) == ("disk I/O error", LOCKED)
    store.db.execute("ROLLBACK")


def test_an_error_before_the_transaction_begins_is_raised_as_is(store):
    r = _seed(store)
    with _faulty(store, {"BEGIN IMMEDIATE": LOCKED}, rolled_back=False) as fake:
        with pytest.raises(sqlite3.OperationalError, match=LOCKED):
            store.delete_item(r.ids[0])
    assert fake.seen == ["BEGIN IMMEDIATE"]


# -- the other writers: knowledge, memory and task stores -----------------------------
#
# Each entry seeds what its writer needs on the real connection and returns the write,
# so only the writer itself runs on the failing one.


def _pipeline(store):
    from kiro_crew.knowledge.ingestion import IngestionPipeline
    from kiro_crew.knowledge.readers import FileReader

    return IngestionPipeline(
        store=store, extractor=MagicMock(), chunker=MagicMock(), reader=FileReader(), embedder=None
    )


def _skip_as_duplicate(store, r):
    again = store.add_source("again.md", "upload", "upload://again.md")
    return functools.partial(_pipeline(store)._skip_as_duplicate, "H1", again)


def _settle_done(store, r):
    from kiro_crew.knowledge.folder_watcher import FolderWatcher

    watcher = FolderWatcher(store, MagicMock())
    watcher._update_state(r.sid, "/notes/doc.md", "H1", 1.0, "[]", "now", "scanning", attempts=1)
    return functools.partial(
        watcher._settle_done, r.sid, "/notes/doc.md", "H1", 1.0, r.ids[:1], "now", None
    )


def _collapse_doc(store, r):
    from kiro_crew.knowledge import dedup

    dup = store.add_source("copy", "local_file", "upload://copy")
    copy = store.add_item("t0", "body 0", "document", source_id=dup, content_hash="H1")

    def ref(source_id, ids):
        return dedup.DocRef(source_id, "local_file", "notes", ids, "H1", None, 1.0, 1.0)

    return functools.partial(dedup._collapse_doc, store, ref(dup, [copy]), ref(r.sid, r.ids))


def _write_ingest_intent(store, r):
    from kiro_crew.knowledge import agent_source

    return functools.partial(agent_source._write_ingest_intent, store, r.sid, "notes", "H1")


def _write_ownership_if_intact(store, r):
    from kiro_crew.knowledge import artifact_ingest

    return functools.partial(
        artifact_ingest._write_ownership_if_intact, store, r.sid, "notes", "H1", r.ids, "notes"
    )


def _start_rebuild_job(store, r):
    from kiro_crew.knowledge import ingestion_rebuild

    return functools.partial(ingestion_rebuild.start_rebuild_job, store)


def _add_entity_aliases(store, r):
    return functools.partial(
        store.add_entity_aliases, store.add_entity("Alpha", "concept"), ["Alef"]
    )


def _merge_entities(store, r):
    keep, merge = store.add_entity("Alpha", "concept"), store.add_entity("Beta", "concept")
    return functools.partial(store.merge_entities, keep, merge)


def _import_bundle(store, r):
    return functools.partial(store.import_bundle, store.export_all())


def _reclaim_orphan_sources(store, r):
    gone = store.add_source("gone.md", "upload", "upload://gone.md")
    store.update_source(gone, sync_status="synced")
    return functools.partial(store.reclaim_orphans)


def _reclaim_orphan_relations(store, r):
    # No orphan source, so the chunk loop sends nothing: only the prune has work.
    store.add_entity("Loose", "concept")
    return functools.partial(store.reclaim_orphans)


def _retire_stale_include_text(store, r):
    from kiro_crew.knowledge.folder_watcher import FolderWatcher

    watcher = FolderWatcher(store, MagicMock())
    watcher._update_state(r.sid, "/notes/doc.adoc", "H1", 1.0, json.dumps(r.ids), "now", "done")
    return functools.partial(watcher._retire_stale_include_text, r.sid, ["/notes/doc.adoc"])


def _dashboard_skip_file(store, r):
    from kiro_crew.dashboard.handlers.knowledge_sources import _set_file_state
    from kiro_crew.knowledge.folder_watcher import FolderWatcher

    watcher = FolderWatcher(store, MagicMock())
    watcher._update_state(r.sid, "/notes/doc.md", "H1", 1.0, "[]", "now", "failed")
    return functools.partial(_set_file_state, store, r.sid, "/notes/doc.md", "skipped")


def _agent_residue(store, *, gone_group: bool) -> str:
    """An agent document's unowned items and the marker of the ingest that wrote them."""
    from kiro_crew.knowledge.agent_source import ensure_agent_source

    sid, _ = ensure_agent_source(store)
    store.add_item("doc", "residue body", "document", source_id=sid, content_hash="R1")
    store.db.execute(
        "INSERT INTO agent_ingest_intent (source_id, slug, content_hash, started_at) "
        "VALUES (?, ?, ?, ?)",
        (sid, "doc", "R1", "2000-01-01T00:00:00"),
    )
    if gone_group:
        # The replaced version's row names a group of which nothing exists any more.
        store.db.execute(
            "INSERT INTO agent_item_state (source_id, slug, content_hash, item_ids, "
            "updated_at, name, status, source_uri) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, "doc", "R0", json.dumps(["gone"]), "2000-01-01", "doc", "active", "u"),
        )
    store.db.commit()
    return sid


def _adopt_sole_copy_residue(store, r):
    sid = _agent_residue(store, gone_group=True)
    return functools.partial(store._adopt_agent_sole_copy_residue, sid)


def _reclaim_agent_residue(store, r):
    sid = _agent_residue(store, gone_group=False)
    # The adoption step is a transaction of its own (the row above): run it here, so
    # the sweep's first COMMIT is its delete chunk's.
    spared = store._adopt_agent_sole_copy_residue(sid)
    store._adopt_agent_sole_copy_residue = lambda source_id: spared
    return functools.partial(store.reclaim_agent_source_residue)


def _ensure_entity_alias_index(store, r):
    from kiro_crew.knowledge.store_parts.entity_graph import ENTITY_ALIAS_INDEX

    store.add_entity("Alpha", "concept", aliases=["Alef"])
    store.db.execute(f"DROP INDEX IF EXISTS {ENTITY_ALIAS_INDEX}")
    assert not store.entity_alias_index_ready()
    return functools.partial(store._ensure_entity_alias_index)


_OTHER_WRITES = {
    "skip_as_duplicate": _skip_as_duplicate,
    "settle_done": _settle_done,
    "collapse_doc": _collapse_doc,
    "write_ingest_intent": _write_ingest_intent,
    "write_ownership_if_intact": _write_ownership_if_intact,
    "start_rebuild_job": _start_rebuild_job,
    "add_entity_aliases": _add_entity_aliases,
    "merge_entities": _merge_entities,
    "import_bundle": _import_bundle,
    "reclaim_orphans:sources": _reclaim_orphan_sources,
    "reclaim_orphans:relations": _reclaim_orphan_relations,
    "retire_stale_include_text": _retire_stale_include_text,
    "dashboard_skip_file": _dashboard_skip_file,
    "adopt_agent_sole_copy_residue": _adopt_sole_copy_residue,
    "reclaim_agent_source_residue:chunk": _reclaim_agent_residue,
    "ensure_entity_alias_index": _ensure_entity_alias_index,
}


@pytest.mark.parametrize("prepare", _OTHER_WRITES.values(), ids=list(_OTHER_WRITES))
@pytest.mark.parametrize(
    "message, rolled_back",
    [(FULL, True), (LOCKED, False)],
    ids=["sqlite-rolled-back", "transaction-still-open"],
)
def test_the_other_knowledge_writers_raise_their_own_error(store, prepare, message, rolled_back):
    """The same as the item and source writers, for every other writer of the store."""
    write = prepare(store, _seed(store))
    before = _rows(store)
    with _faulty(store, {"COMMIT": message}, rolled_back=rolled_back) as fake:
        with pytest.raises(sqlite3.OperationalError) as caught:
            write()
    assert str(caught.value) == message
    assert "BEGIN IMMEDIATE" in fake.seen
    assert fake.seen.count("COMMIT") == 1
    assert fake.seen[-1] == ("COMMIT" if rolled_back else "ROLLBACK")
    assert not store.db.in_transaction
    assert _rows(store) == before


@pytest.mark.parametrize(
    "message, rolled_back",
    [(FULL, True), (LOCKED, False)],
    ids=["sqlite-rolled-back", "transaction-still-open"],
)
def test_the_task_store_schema_step_raises_its_own_error(tmp_path, message, rolled_back):
    """The task store opens on the standard library's driver, as ``taskq.store`` does."""
    import sqlite3 as stdlib_sqlite3

    from kiro_crew.taskq import migrate

    real = stdlib_sqlite3.connect(str(tmp_path / "tasks.db"), isolation_level=None)
    try:
        fake = _Faulty(
            real,
            {"COMMIT": message},
            rolled_back=rolled_back,
            error=stdlib_sqlite3.OperationalError,
        )
        with pytest.raises(stdlib_sqlite3.OperationalError) as caught:
            migrate.apply_schema(fake)
        assert str(caught.value) == message
        assert fake.seen[-1] == ("COMMIT" if rolled_back else "ROLLBACK")
        assert not real.in_transaction
    finally:
        real.close()


_both_modes = pytest.mark.parametrize(
    "message, rolled_back",
    [(FULL, True), (LOCKED, False)],
    ids=["sqlite-rolled-back", "transaction-still-open"],
)


@_both_modes
def test_the_residue_sweep_marker_retire_raises_its_own_error(store, message, rolled_back):
    """The sweep's last transaction: its delete chunk has committed, so its marker DELETE fails."""
    sid = _agent_residue(store, gone_group=False)
    retire = "DELETE FROM agent_ingest_intent WHERE source_id = ? AND content_hash = ?"
    with _faulty(store, {retire: message}, rolled_back=rolled_back) as fake:
        with pytest.raises(sqlite3.OperationalError) as caught:
            store.reclaim_agent_source_residue()
    assert str(caught.value) == message
    assert fake.seen.count("BEGIN IMMEDIATE") == 3 and fake.seen.count("COMMIT") == 2
    assert fake.seen[-1] == (retire if rolled_back else "ROLLBACK")
    assert not store.db.in_transaction
    assert store.db.execute(
        "SELECT 1 FROM agent_ingest_intent WHERE source_id = ?", (sid,)
    ).fetchone()


def _one_chunk(text, **kwargs):
    return [
        {"content": text, "chunk_index": 0, "section_title": None, "line_start": 0, "line_end": 0}
    ]


@_both_modes
@pytest.mark.asyncio
async def test_the_ingest_ownership_transaction_raises_its_own_error(
    store, tmp_path, monkeypatch, message, rolled_back
):
    """``on_committed_in_txn``: the old group's delete and the caller's write, one COMMIT."""
    from kiro_crew.knowledge import ingestion

    r = _seed(store)
    doc = tmp_path / "notes.md"
    doc.write_text("new body", encoding="utf-8")
    pipeline = _pipeline(store)
    pipeline.extractor._pool = None
    pipeline.extractor.extract_batch = AsyncMock(
        side_effect=lambda contents: [{"category": "document", "entities": []} for _ in contents]
    )
    pipeline.chunker.chunk.side_effect = pipeline.chunker.chunk_markdown.side_effect = _one_chunk
    fakes, hop = [], ingestion.run_to_completion

    async def run_to_completion(fn):
        if fn.__name__ != "_finalize":
            return await hop(fn)

        def finalize():  # on the hop's own worker thread and its connection
            with _faulty(store, {"COMMIT": message}, rolled_back=rolled_back) as fake:
                fakes.append(fake)
                return fn()

        return await hop(finalize)

    def owned(ids):
        store.db.execute("UPDATE sources SET name = 'owned' WHERE id = ?", (r.sid,))

    monkeypatch.setattr(ingestion, "run_to_completion", run_to_completion)
    with pytest.raises(sqlite3.OperationalError) as caught:
        await pipeline.ingest_file(
            str(doc),
            source_id=r.sid,
            old_item_ids=r.ids,
            on_committed=owned,
            on_committed_in_txn=True,
        )
    (fake,) = fakes
    assert str(caught.value) == message
    assert "BEGIN IMMEDIATE" in fake.seen
    assert fake.seen.count("COMMIT") == 1
    assert fake.seen[-1] == ("COMMIT" if rolled_back else "ROLLBACK")
    assert not fake.in_transaction
    assert [store.get_item(i) is not None for i in r.ids] == [True] * 4
    assert store.get_source_by_uri("upload://notes")["name"] == "notes"


@_both_modes
@pytest.mark.asyncio
async def test_the_folder_commit_callback_retry_logs_its_own_error(
    store, tmp_path, caplog, message, rolled_back
):
    """The retry under ``BEGIN IMMEDIATE`` logs what ended it, and the scan carries on."""
    from kiro_crew.knowledge.folder_watcher import FolderWatcher

    r = _seed(store)
    doc = tmp_path / "doc.md"
    doc.write_text("body", encoding="utf-8")
    fakes = []

    async def ingest_file(path, *, on_committed=None, **kwargs):
        def commit():
            with _faulty(store, {"COMMIT": message}, rolled_back=rolled_back) as fake:
                fakes.append(fake)
                on_committed(r.ids[:1])

        await asyncio.to_thread(commit)
        return "job-1"

    pipeline = MagicMock()
    pipeline.ingest_file = ingest_file
    watcher = FolderWatcher(store, pipeline)
    watcher._update_state(r.sid, str(doc), "H1", 1.0, "[]", "now", "scanning", attempts=1)
    mark, calls = watcher._mark_committed, []

    def mark_committed(*args):
        calls.append(args)
        if len(calls) == 1:  # the first write loses the writer lock
            raise sqlite3.OperationalError(LOCKED)
        mark(*args)

    watcher._mark_committed = mark_committed
    with caplog.at_level(logging.WARNING, logger="kiro_crew.knowledge.folder_watcher"):
        await watcher._ingest_file(str(doc), r.sid, "default", {}, [])
    (fake,) = fakes
    (record,) = [rec for rec in caplog.records if "deferring to the caller" in rec.getMessage()]
    assert str(record.exc_info[1]) == message
    assert fake.seen.count("BEGIN IMMEDIATE") == 1 and fake.seen.count("COMMIT") == 1
    assert fake.seen[fake.seen.index("COMMIT") + 1 :] == ([] if rolled_back else ["ROLLBACK"])


@_both_modes
def test_the_member_database_upgrade_raises_its_own_error(
    tmp_path, monkeypatch, message, rolled_back
):
    """It opens a connection of its own: the one it opens fails."""
    from kiro_crew import memory_schema, memory_stores

    path = tmp_path / "memory.db"
    connect, fakes = sqlite3.connect, []
    legacy = connect(path)
    try:  # an earlier build's member database: the shared tables, no member ones
        legacy.executescript(memory_schema.CREW_SCHEMA_SQL)
        before = legacy.execute("SELECT name FROM sqlite_schema ORDER BY name").fetchall()
    finally:
        legacy.close()

    def faulty_connect(*args, **kwargs):
        fakes.append(
            _Faulty(connect(*args, **kwargs), {"COMMIT": message}, rolled_back=rolled_back)
        )
        return fakes[-1]

    monkeypatch.setattr(sqlite3, "connect", faulty_connect)
    with pytest.raises(sqlite3.OperationalError) as caught:
        memory_stores._complete_legacy_member_database(
            path, member_id="reviewer", store="member-reviewer"
        )
    (fake,) = fakes
    assert str(caught.value) == message
    assert "BEGIN IMMEDIATE" in fake.seen and fake.seen.count("COMMIT") == 1
    assert fake.seen[-1] == ("COMMIT" if rolled_back else "ROLLBACK")
    check = connect(path)
    try:
        assert check.execute("SELECT name FROM sqlite_schema ORDER BY name").fetchall() == before
    finally:
        check.close()


@_both_modes
def test_the_memory_change_log_install_logs_its_own_error(
    tmp_path, monkeypatch, opened, caplog, message, rolled_back
):
    """It reports False and logs the cause, rather than raising from recall's readiness check."""
    from kiro_crew.memory_index import changelog
    from kiro_crew.memory_index.store_index import IndexSettings, StoreIndex
    from kiro_crew.vector_memory import VectorMemoryStore

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    memory = opened(VectorMemoryStore(db_path=tmp_path / "memory.db"))
    memory.init()
    assert not changelog.is_installed(memory.db, memory._lineage)
    index = StoreIndex(memory, IndexSettings(mode="on"))
    real = memory._db
    memory._db = fake = _Faulty(real, {"COMMIT": message}, rolled_back=rolled_back)
    try:
        with caplog.at_level(logging.WARNING, logger="kiro_crew.memory_index.store_index"):
            assert index._ensure_log() is False
    finally:
        memory._db = real
    (record,) = [
        rec for rec in caplog.records if "could not install the change log" in rec.getMessage()
    ]
    assert str(record.exc_info[1]) == message
    assert fake.seen.count("COMMIT") == 1
    assert fake.seen[fake.seen.index("COMMIT") + 1 :] == ([] if rolled_back else ["ROLLBACK"])
    assert not real.in_transaction
    assert not changelog.is_installed(real, memory._lineage)


_AUDIT_INSERT = (
    "INSERT INTO memory_events (event_type, memory_type, memory_key, "
    "old_value, new_value, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_GROUPED_WRITES = {
    "set_semantic_if_absent": lambda s: s.set_semantic_if_absent(
        "project.app.auth_design", "tokens", 0.9, "copy", after_commit=[]
    ),
    "write_episodic": lambda s: s.write_episodic(
        "The team agreed to cut the release after the freeze.",
        conversation_id="chat-7",
        source="copy",
        preserve_existing=True,
        defer_embedding=True,
        after_commit=[],
    ),
}


@pytest.mark.parametrize("write", _GROUPED_WRITES.values(), ids=list(_GROUPED_WRITES))
def test_a_grouped_memory_write_raises_the_error_its_audit_event_ended_on(
    tmp_path, monkeypatch, opened, write
):
    """A copy job's group sees the full disk, not "no such savepoint", and ends ``disk_full``."""
    from kiro_crew import memory_copy_job
    from kiro_crew.vector_memory import create_member_database, open_member_database

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = tmp_path / "member-alice" / "memory.db"
    create_member_database(path, member_id="alice", store_id="member-alice")
    memory = opened(open_member_database(path, member_id="alice", store_id="member-alice"))
    real = memory._db
    memory._db = fake = _Faulty(real, {_AUDIT_INSERT: FULL}, rolled_back=True)
    try:
        with memory._db_lock:  # the copy job's group: its own transaction, under the lock
            real.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError) as caught:
                write(memory)
    finally:
        memory._db = real
    assert str(caught.value) == FULL
    assert memory_copy_job.disk_full(caught.value)
    assert fake.seen.count(_AUDIT_INSERT) == 1
    assert not real.in_transaction
