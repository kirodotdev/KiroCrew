"""A full disk during the one-time FTS rebuild must not leave the writers on the wrong terms.

When the rebuild runs out of room SQLite may roll the whole transaction back on its own
(``database or disk is full``), so ``items_fts`` still holds the legacy terms and
``user_version`` is still 0. The rebuild writes its rows segmented explicitly and
declares the index segmented (a latched True) only after COMMIT returns, so no writer,
on this thread or another, hands segmented terms to FTS5's ``'delete'`` against the
legacy index, which fails with ``database disk image is malformed``.

``PRAGMA max_page_count`` stands in for the full disk: SQLite answers it with the same
``SQLITE_FULL`` and automatic rollback as a full filesystem, on every platform. The cap
is lifted before the edits, so every failure counted below is the declaration's.

Strings are escapes because the repository forbids literal Chinese in source.
"""

from __future__ import annotations

import sqlite3
import threading

from kiro_crew.knowledge.store import FTS_INDEX_VERSION, KnowledgeStore

# Twelve common characters ("knowledge base search system Chinese word test data item").
_CJK = "\u77e5\u8bc6\u5e93\u68c0\u7d22\u7cfb\u7edf\u4e2d\u6587\u5206\u8bcd\u6d4b"
_MEETING = "\u4f1a\u8bae\u8bb0\u5f55"  # "meeting notes"
_RENAMED = "\u65b0\u6807\u9898"  # "new title"

_ITEMS = 200
_EDITS = 60
_DELETES = 30
# Fixed, not the SQLite build's default: the room the rebuild needs depends on it.
_PAGE_SIZE = 4096


def _cjk_body(i: int) -> str:
    # Deterministic, spaceless CJK runs: one legacy term per run, many segmented terms.
    return "".join(_CJK[(i * 7 + j * j) % len(_CJK)] for j in range(400)) + f" doc{i}"


def _latin_body(i: int) -> str:
    return " ".join(f"word{(i * 7 + j * j) % 97}" for j in range(400)) + f" doc{i}"


def _legacy_library(path: str, body, title: str = _MEETING) -> list[str]:
    """A library written before any reader migrated it: raw terms, user_version 0."""
    # Set while the file is empty: once in WAL mode SQLite keeps its page size.
    conn = sqlite3.connect(path)
    try:
        conn.execute(f"PRAGMA page_size = {_PAGE_SIZE:d}")
        conn.execute("VACUUM")
    finally:
        conn.close()
    store = KnowledgeStore(path)
    try:
        ids = [store.add_item(f"{title} {i}", body(i), "note") for i in range(_ITEMS)]
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert store.db.execute("PRAGMA page_size").fetchone()[0] == _PAGE_SIZE
    finally:
        store._close_all_for_tests()
    return ids


def _fill_disk_during_rebuild(store: KnowledgeStore) -> None:
    """Run the real first-read migration with no room for the segmented index."""
    db = store.db
    # No slack: compact index, no free pages, so the re-insert must grow the file.
    db.execute("INSERT INTO items_fts (items_fts) VALUES ('optimize')")
    db.execute("VACUUM")
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    db.execute(f"PRAGMA max_page_count = {pages}")
    store.ensure_fts_index_current()  # the real caller: it logs and returns
    assert store._fts_index_current is False, "the rebuild was expected to run out of room"
    assert db.execute("PRAGMA user_version").fetchone()[0] == 0
    assert not db.in_transaction
    # The person frees space (or the download that filled the disk finishes).
    db.execute("PRAGMA max_page_count = 1073741823")


def _edit_and_delete(store: KnowledgeStore, ids: list[str], renamed: str = _RENAMED) -> list[str]:
    failures = []
    for n, item_id in enumerate(ids[:_EDITS]):
        try:
            store.update_item(item_id, title=f"{renamed} renamed{n}")
        except Exception as exc:  # noqa: BLE001 -- counted, then asserted on
            failures.append(f"update: {exc}")
    for item_id in ids[_EDITS : _EDITS + _DELETES]:
        try:
            store.delete_item(item_id)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"delete: {exc}")
    return failures


_ERRORS = KnowledgeStore.ensure_fts_index_current.__globals__["sqlite3"]  # what the store catches


def _fail_rebuild_on_50th_row(store, monkeypatch, message: str, *, rolled_back: bool) -> None:
    """Run the rebuild with its 50th row write failing as SQLite reports ``message``."""
    real_index, calls = KnowledgeStore._fts_index, []

    def fail_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 50:
            if rolled_back:
                self.db.execute("ROLLBACK")
            raise _ERRORS.OperationalError(message)
        return real_index(self, *args, **kwargs)

    monkeypatch.setattr(KnowledgeStore, "_fts_index", fail_once)
    store.ensure_fts_index_current()
    monkeypatch.setattr(KnowledgeStore, "_fts_index", real_index)
    assert len(calls) == 50, "the rebuild was expected to reach the injected failure"
    assert store._fts_index_current is False and not store.db.in_transaction


class TestFullDiskDuringFtsRebuild:
    def test_edits_and_deletes_after_a_full_disk_rebuild_succeed(self, tmp_path):
        path = str(tmp_path / "knowledge.db")
        ids = _legacy_library(path, _cjk_body)
        store = KnowledgeStore(path)
        try:
            _fill_disk_during_rebuild(store)
            failures = _edit_and_delete(store, ids)
            assert failures == [], f"{len(failures)} failed; first: {failures[:1]}"
            store.db.execute("INSERT INTO items_fts (items_fts) VALUES ('integrity-check')")
            assert store._fts_terms_segmented() is False  # what the database holds

            # The next search migrates, and finds what the edits wrote.
            hits = store.search_items_fts("renamed0", limit=5)
            assert [h["id"] for h in hits] == [ids[0]]
            assert store._fts_index_current is True
            assert store.search_items_fts(f"doc{_EDITS}", limit=5) == []  # deleted
        finally:
            store._close_all_for_tests()

    def test_latin_only_library_is_handled_as_before(self, tmp_path, monkeypatch):
        """Left alone: non-CJK terms are identical either way (the page cap cannot fail
        a Latin rebuild, so SQLite's rollback and ``database or disk is full`` are injected)."""
        path = str(tmp_path / "knowledge.db")
        ids = _legacy_library(path, _latin_body, title="meeting notes")
        store = KnowledgeStore(path)
        try:
            _fail_rebuild_on_50th_row(
                store, monkeypatch, "database or disk is full", rolled_back=True
            )
            assert _edit_and_delete(store, ids, renamed="new title") == []
            store.db.execute("INSERT INTO items_fts (items_fts) VALUES ('integrity-check')")
            assert [h["id"] for h in store.search_items_fts("renamed3", limit=5)] == [ids[3]]
        finally:
            store._close_all_for_tests()

    def test_a_failure_that_leaves_the_transaction_open_still_rolls_back(
        self, tmp_path, monkeypatch
    ):
        """Left alone: an error SQLite does not roll back itself is rolled back as before."""
        path = str(tmp_path / "knowledge.db")
        ids = _legacy_library(path, _cjk_body)
        store = KnowledgeStore(path)
        try:
            _fail_rebuild_on_50th_row(store, monkeypatch, "database is locked", rolled_back=False)
            assert store._fts_segmented is None
            assert _edit_and_delete(store, ids) == []
            store.db.execute("INSERT INTO items_fts (items_fts) VALUES ('integrity-check')")
            assert [h["id"] for h in store.search_items_fts("renamed1", limit=5)] == [ids[1]]
        finally:
            store._close_all_for_tests()

    def test_a_failed_commit_never_declares_the_index_segmented(self, tmp_path, monkeypatch):
        """COMMIT fails as on a full disk; just before it another thread asks for its terms."""
        path = str(tmp_path / "knowledge.db")
        ids = _legacy_library(path, _cjk_body)
        store = KnowledgeStore(path)
        try:
            real_db, rebuilder = KnowledgeStore.db, threading.get_ident()
            declared, seen = [], []

            class CommitFails:
                def __init__(self, conn):
                    self._conn = conn

                def execute(self, sql, *args):
                    if sql != "COMMIT":
                        return self._conn.execute(sql, *args)
                    declared.append(store._fts_segmented)
                    terms = store._fts_terms  # a writer on another thread reads the format
                    writer = threading.Thread(target=lambda: seen.append(terms(_MEETING, "", "")))
                    writer.start()
                    writer.join(timeout=30)
                    assert not writer.is_alive(), "the writer thread asking for its terms hung"
                    self._conn.execute("ROLLBACK")
                    raise _ERRORS.OperationalError("database or disk is full")

                def __getattr__(self, name):
                    return getattr(self._conn, name)

            def db(s):
                conn = real_db.fget(s)
                return CommitFails(conn) if threading.get_ident() == rebuilder else conn

            monkeypatch.setattr(KnowledgeStore, "db", property(db))
            store.ensure_fts_index_current()
            monkeypatch.setattr(KnowledgeStore, "db", real_db)
            assert declared == [None], "the rebuild declared segmented before its COMMIT"
            assert seen == [(_MEETING, "", "")], "a writer took segmented terms"
            assert store._fts_segmented is None and not store.db.in_transaction
            assert store.db.execute("PRAGMA user_version").fetchone()[0] == 0
            assert _edit_and_delete(store, ids) == []
            store.ensure_fts_index_current()  # with room: declares segmented, bumps the marker
            assert store._fts_segmented is True and store._fts_index_current is True
            assert store.db.execute("PRAGMA user_version").fetchone()[0] == FTS_INDEX_VERSION
            assert [h["id"] for h in store.search_items_fts("renamed2", limit=5)] == [ids[2]]
        finally:
            store._close_all_for_tests()
