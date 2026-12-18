"""A knowledge write that runs out of room reports why, not "cannot rollback".

Every writer in ``knowledge/store_parts/item_rows.py``, and each source-row writer in
``source_rows.py`` that takes its own write lock, opens ``BEGIN IMMEDIATE`` and rolls
back when its body raises. On a full disk or an I/O error SQLite may already have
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

import contextlib
from types import SimpleNamespace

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

    def __init__(self, real, fail: dict[str, str], *, rolled_back: bool) -> None:
        self._real, self._fail, self._rolled_back = real, fail, rolled_back
        self.seen: list[str] = []

    def execute(self, sql, *args):
        self.seen.append(sql)
        if sql in self._fail:
            if self._rolled_back and self._real.in_transaction:
                self._real.execute("ROLLBACK")
            raise sqlite3.OperationalError(self._fail[sql])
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
