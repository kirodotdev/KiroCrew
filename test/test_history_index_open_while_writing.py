"""Opening the session search index must not need the write lock.

The index worker writes the index from its own process, and one ``sync`` of a
large chat holds SQLite's write lock for the whole insert (seconds for a chat of
tens of millions of characters). Every other opener -- the ``search_chat_history``
call's own log, the cron run prune, a trash move -- must still open the index
while that write runs: WAL lets readers in, and an open of an index that is
already current has nothing to write.

If the open writes anyway, it waits out ``busy_timeout`` behind the worker and
then latches ``available = False`` for the life of that log, so the log's
searches scan every transcript and its deletes refuse with "search index
present but unreadable" even after the writer has finished.

Counting, never timing: the tests count the rows an open changes, and hold a
write transaction open the whole time (a state, not a clock) to check what an
open leaves behind. The rules-change, version-bump and new-index tests pin that
the stored rules marker is still the loaded one wherever it must be written.
"""

from __future__ import annotations

import threading

import pytest

from kiro_crew import history_search
from kiro_crew._sqlite_compat import fts5_available, sqlite3
from kiro_crew.dashboard import display_battery
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import (
    _INDEX_VERSION,
    INDEX_FILENAME,
    SessionSearchIndex,
    loaded_rules_marker,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    """A session directory whose index holds two sessions, closed again."""
    # The transcripts below are written moments before the backfill reads them.
    monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat-a", "user", "the quarterly report draft is in review")
    log.append("chat-b", "user", "deployment notes for the staging cluster")
    report = log._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    assert report["indexed"] == 2
    log._catalog_projection.search_index.close()
    return tmp_path / ".index" / INDEX_FILENAME


def _stored_marker(db_path) -> str | None:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT value FROM index_meta WHERE name = 'redaction_rules'").fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _indexed_keys(index: SessionSearchIndex, base) -> set[str]:
    stats = {"chat-a": (base / "chat-a.jsonl").stat(), "chat-b": (base / "chat-b.jsonl").stat()}
    return set(index.fresh_keys(stats))


def test_opening_a_current_index_writes_nothing(indexed, opened):
    index = opened(SessionSearchIndex(indexed))

    assert index.available
    # ``total_changes`` counts every row this connection inserted, replaced or
    # deleted since it opened; reopening an index already at the current version
    # and rules has no row to change.
    assert index._ensure_open().total_changes == 0
    assert _stored_marker(indexed) == loaded_rules_marker()


def test_a_new_thread_connection_on_an_open_index_writes_nothing(indexed, opened):
    # A pin, not a red test: schema work runs once per instance, so a second
    # thread's connection never reached the marker write.
    index = opened(SessionSearchIndex(indexed))
    changes: list[int] = []

    def _open_here() -> None:
        try:
            changes.append(index._ensure_open().total_changes)
        finally:
            index.close()

    thread = threading.Thread(target=_open_here)
    thread.start()
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert not thread.is_alive()
    assert changes == [0]


def test_a_log_opened_while_the_worker_writes_keeps_its_index(indexed, opened):
    base = indexed.parent.parent
    # The worker mid-``sync``: a write transaction is open on the index.
    worker = sqlite3.connect(str(indexed), isolation_level=None)
    try:
        worker.execute("BEGIN IMMEDIATE")
        worker.execute(
            "UPDATE session_entry SET doc_chars = doc_chars WHERE session_key = 'chat-a'"
        )

        # A per-call log opens the index while that write is still running.
        caller = ConversationLog(base_dir=base)
        index = opened(caller._catalog_projection.search_index)
        available_during_write = index.available
        rows = caller.search_sessions("quarterly report")
    finally:
        worker.execute("COMMIT")
        worker.close()

    assert available_during_write, "the open waited on the worker's write and gave the index up"
    assert [row["key"] for row in rows] == ["chat-a"]
    # The search went through the index: it still vouches for both sessions.
    assert _indexed_keys(index, base) == {"chat-a", "chat-b"}
    # The writer has finished. The same log must now delete normally; a latched
    # ``available = False`` refuses every delete as "present but unreadable".
    assert caller.delete_session("chat-b") is True
    assert not (base / "chat-b.jsonl").exists()


def test_a_change_of_rules_drops_the_rows_and_stores_the_new_marker(indexed, opened, monkeypatch):
    monkeypatch.setattr(display_battery, "LOADED_DIGEST", b"\x02" * 32)
    assert _stored_marker(indexed) != loaded_rules_marker()

    index = opened(SessionSearchIndex(indexed))

    assert index.available
    assert _indexed_keys(index, indexed.parent.parent) == set()
    assert _stored_marker(indexed) == loaded_rules_marker()


def test_a_version_bump_under_the_same_rules_rebuilds_and_keeps_the_marker(indexed, opened):
    conn = sqlite3.connect(str(indexed), isolation_level=None)
    try:
        conn.execute(f"PRAGMA user_version={_INDEX_VERSION - 1}")
    finally:
        conn.close()

    index = opened(SessionSearchIndex(indexed))

    assert index.available
    assert _indexed_keys(index, indexed.parent.parent) == set()
    assert index._ensure_open().execute("PRAGMA user_version").fetchone()[0] == _INDEX_VERSION
    assert _stored_marker(indexed) == loaded_rules_marker()


def test_a_new_index_stores_the_loaded_marker(tmp_path, opened):
    db_path = tmp_path / ".index" / INDEX_FILENAME

    index = opened(SessionSearchIndex(db_path))

    assert index.available
    assert _stored_marker(db_path) == loaded_rules_marker()
