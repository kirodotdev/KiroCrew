"""A write that runs out of room inside a savepoint reports why, not "no such savepoint".

A lesson write's bookkeeping steps (the kind-routing log, the lesson dedup log, the
pending list and the record positions) and the knowledge store's ``add_entity`` each
run under a savepoint and undo it with ``ROLLBACK TO`` when their body raises. On a
full disk or an I/O error SQLite may already have rolled the whole transaction back,
and every savepoint with it, before the error reaches Python. ``ROLLBACK TO`` then
fails with "no such savepoint", and raised from the ``except`` block that error
replaces the one that names the cause.

Two ways in, as in ``test_knowledge_full_disk_write_error.py``:

* ``PRAGMA max_page_count`` makes SQLite itself refuse to grow the file, with the same
  ``SQLITE_FULL`` a full filesystem gives. A one-row write that fails that way ends the
  transaction.
* ``_FailsInside`` fails the first write sent inside a savepoint the way SQLite fails
  it. With *rolled_back* it runs SQLite's rollback on the real connection first;
  without it the transaction stays open, as when SQLite undoes one statement only.
"""

from __future__ import annotations

import contextlib
import logging

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_kind_routing as mkr
from kiro_crew import memory_lesson_dedup as mld
from kiro_crew import memory_record_position as mrp
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.vector_memory import open_member_database

FULL = "database or disk is full"
SPAN = mrp.Position(
    "dashboard:chat-7", "2026-12-01T09:00:00+00:00", "2026-12-01T09:04:00+00:00", None, None
)
RECORDED_AT = "2026-12-01T09:05:00+00:00"

_both_modes = pytest.mark.parametrize(
    "rolled_back", [True, False], ids=["sqlite-rolled-back", "transaction-still-open"]
)


@pytest.fixture
def knowledge(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


@pytest.fixture
def member(tmp_path, monkeypatch):
    from kiro_crew import memory_stores

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    store = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=4
    )
    yield store
    store.close()


class _FailsInside:
    """A store's connection that fails the first write sent inside *savepoint*.

    *after* lists what the writer sent once that write had failed.
    """

    def __init__(self, real, savepoint: str, *, rolled_back: bool) -> None:
        self._real, self._opens, self._rolled_back = real, f"SAVEPOINT {savepoint}", rolled_back
        self._inside = self._failed = False
        self.after: list[str] = []

    def _send(self, method: str, sql: str, *args):
        if self._failed:
            self.after.append(sql)
        elif self._inside and not sql.startswith("SELECT"):
            self._failed = True
            if self._rolled_back and self._real.in_transaction:
                self._real.execute("ROLLBACK")
            raise sqlite3.OperationalError(FULL)
        self._inside = self._inside or sql == self._opens
        return getattr(self._real, method)(sql, *args)

    def execute(self, sql: str, *args):
        return self._send("execute", sql, *args)

    def executemany(self, sql: str, *args):
        return self._send("executemany", sql, *args)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _no_room_to_grow(db) -> None:
    """Cap the database at its size, with no free page."""
    db.execute("VACUUM")
    db.execute(f"PRAGMA max_page_count = {db.execute('PRAGMA page_count').fetchone()[0]:d}")


# ── the lesson write's bookkeeping steps ──────────────────────────────────────


def _kind_log(store):
    decisions = (mkr.KindDecision("project.app.ci_status", mkr.KIND_STATE, "green"),)
    routing = mkr.KindRouting({}, mkr.MODE_ENFORCE, decisions)
    return mkr.record_kind_routing_in_transaction(store, routing, "consolidation:s1")


def _dedup_log(store):
    log = mld.DedupLog(mld.MODE_ENFORCE)
    log.count("checked")
    return mld.record_in_transaction(store.db, log)


def _pending(store):
    return mld.remember_pending_in_transaction(store.db, ["lesson.late"])


def _positions(store):
    return mrp.record_in_transaction(store.db, SPAN, ["key:lesson.late"], RECORDED_AT)


_LOG_STEPS = {
    "kind_log": ("memory_kind_log", _kind_log),
    "dedup_log": ("memory_dedup_log", _dedup_log),
    "pending_list": ("memory_dedup_pending", _pending),
    "record_positions": ("memory_record_position", _positions),
}
_each_log_step = pytest.mark.parametrize(
    "savepoint, write", _LOG_STEPS.values(), ids=list(_LOG_STEPS)
)


@contextlib.contextmanager
def _caller_transaction(store, savepoint: str, *, rolled_back: bool):
    """A caller's open transaction holding one write, on a connection failing in *savepoint*."""
    real = store.db
    with store._db_lock:
        real.execute("BEGIN IMMEDIATE")
        real.execute(
            "INSERT INTO memory_meta (key, value, updated_at) VALUES ('caller', 'write', 'now')"
        )
        store._db = fake = _FailsInside(real, savepoint, rolled_back=rolled_back)
        try:
            yield fake
        finally:
            store._db = real
            if real.in_transaction:
                real.rollback()


def _caller_write(store) -> str | None:
    row = store.db.execute("SELECT value FROM memory_meta WHERE key = 'caller'").fetchone()
    return None if row is None else row[0]


@_each_log_step
def test_a_log_step_sqlite_rolled_back_raises_the_error_that_ended_it(member, savepoint, write):
    """The caller's writes went with the transaction, so the step cannot answer False."""
    with _caller_transaction(member, savepoint, rolled_back=True) as fake:
        with pytest.raises(sqlite3.OperationalError) as caught:
            write(member)
        assert not member.db.in_transaction
    assert str(caught.value) == FULL
    assert fake.after == []
    assert _caller_write(member) is None


@_each_log_step
def test_a_log_step_that_fails_with_the_transaction_open_is_undone_alone(
    member, savepoint, write, caplog
):
    """It answers False, logs the cause, and the caller's own write still commits."""
    with caplog.at_level(logging.WARNING):
        with _caller_transaction(member, savepoint, rolled_back=False) as fake:
            assert not write(member)
            assert member.db.in_transaction
            member.db.commit()
    assert fake.after == [f"ROLLBACK TO {savepoint}", f"RELEASE {savepoint}"]
    assert _caller_write(member) == "write"
    (record,) = [rec for rec in caplog.records if rec.exc_info]
    assert str(record.exc_info[1]) == FULL


def test_a_lesson_write_whose_log_step_ran_out_of_room_stores_nothing_and_says_why(member):
    """A step that answered False here would let the receipt commit without its lessons."""
    real = member.db
    member._db = _FailsInside(real, "memory_dedup_log", rolled_back=True)
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            member.apply_consolidation(
                source_id="src-1",
                session_key="s1",
                source_total=1,
                result={"lessons": [{"rule": "Run the linter before every commit"}]},
                snapshot={},
                messages=[{"role": "user", "content": "hi"}],
                lesson_dedup_mode=mld.MODE_ENFORCE,
            )
    finally:
        member._db = real
    assert str(caught.value) == FULL
    assert not real.in_transaction
    assert member.consolidation_receipt("src-1") is None
    assert real.execute("SELECT COUNT(*) FROM semantic_memory").fetchone()[0] == 0


def test_a_pending_list_with_no_room_left_reports_a_full_disk(member, caplog):
    """SQLite's own answer to a one-row write that cannot grow the file.

    Where SQLite ends the transaction the step raises; where it undoes only the
    statement the step logs. Either way the one error shown is the full disk.
    """
    db = member.db
    _no_room_to_grow(db)
    # Size the list from the page size, so the row needs a new page on any
    # SQLite build (64 KiB pages included), not just the default 4 KiB one.
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    width = max(64, 2 * page_size // mld.PENDING_CAP)
    keys = [f"lesson.{i:0{width}d}" for i in range(mld.PENDING_CAP)]
    with member._db_lock, caplog.at_level(logging.WARNING):
        db.execute("BEGIN IMMEDIATE")
        try:
            mld.remember_pending_in_transaction(db, keys)
            shown = [str(rec.exc_info[1]) for rec in caplog.records if rec.exc_info]
        except sqlite3.OperationalError as exc:
            shown = [str(exc)]
        finally:
            db.rollback()
    assert shown == [FULL]


# ── the knowledge store's add_entity ──────────────────────────────────────────


@_both_modes
def test_add_entity_raises_the_error_that_failed_its_insert(knowledge, rolled_back):
    """After SQLite's own rollback it sends nothing more; else it undoes its savepoint."""
    real = knowledge.db
    knowledge._thread_local.conn = fake = _FailsInside(real, "add_entity", rolled_back=rolled_back)
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            knowledge.add_entity("Alpha", "concept", aliases=["Alef"])
    finally:
        knowledge._thread_local.conn = real
    assert str(caught.value) == FULL
    assert fake.after == ([] if rolled_back else ["ROLLBACK TO add_entity", "RELEASE add_entity"])
    assert not real.in_transaction
    assert real.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0


def test_add_entity_with_no_room_left_reports_a_full_disk(knowledge):
    """SQLite's own answer: the insert cannot grow the file, whichever rollback follows."""
    real = knowledge.db
    _no_room_to_grow(real)
    with pytest.raises(sqlite3.OperationalError) as caught:
        knowledge.add_entity("Alpha", "concept", description="d" * 200_000)
    assert str(caught.value) == FULL
    assert not real.in_transaction
    assert real.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0
