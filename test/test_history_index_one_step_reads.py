"""A session search takes its index rows from SQLite in one step, and stats each chat once.

The SQLite driver gives the interpreter lock away for every row it hands over, and every
``stat`` gives it away too. While another thread computes, each of those waits one switch
interval, so a search over a full window of 2,000 chats spent seconds on rows it read one
by one. These tests count rows and stats, not time.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from kiro_crew._sqlite_compat import fts5_available, rows_in_one_step, sqlite3
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import IndexRow, SessionSearchIndex
from kiro_crew.history_search import parse_search_query

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")


class _CountedCursor:
    def __init__(self, counts: dict[str, int], cursor: sqlite3.Cursor) -> None:
        self._counts = counts
        self._cursor = cursor

    def fetchone(self):
        row = self._cursor.fetchone()
        self._counts["rows"] += row is not None
        return row

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._counts["rows"] += len(rows)
        return rows

    def __iter__(self):
        for row in self._cursor:
            self._counts["rows"] += 1
            yield row


class _CountedConnection:
    """The index's own connection, counting each row SQLite hands to Python."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.counts = {"rows": 0}

    def execute(self, sql: str, params=()):
        return _CountedCursor(self.counts, self._conn.execute(sql, params))


def _store(tmp_path: Path, opened, sessions: int) -> SessionSearchIndex:
    """An index of *sessions* chats that all hold the word ``walrus``."""
    index = opened(SessionSearchIndex(tmp_path / f"{sessions}" / "session_index.db"))
    for i in range(sessions):
        index.sync(f"chat-{i:04d}", mtime_ns=i, size=i, dev=1, ino=i, texts=[f"walrus number {i}"])
    return index


def _rows_handed_over(index: SessionSearchIndex, keys: set[str], query: str) -> int:
    needles, _phrase, _floor = parse_search_query(query)
    counted = _CountedConnection(index._ensure_open())
    index._local.conn = counted
    rows, per_needle = index.shortlist(keys, needles)
    index._local.conn = counted._conn
    assert set(rows) == keys
    assert per_needle is not None and all(found == keys for found in per_needle.values())
    return counted.counts["rows"]


def test_a_shortlist_takes_as_many_rows_from_sqlite_for_300_chats_as_for_3(tmp_path, opened):
    taken = {}
    for sessions in (3, 300):
        index = _store(tmp_path, opened, sessions)
        keys = {f"chat-{i:04d}" for i in range(sessions)}
        taken[sessions] = _rows_handed_over(index, keys, "walrus number")
    assert taken[300] == taken[3], "the rows a search takes grow with the chats it looks at"


_ODD_KEYS = (
    'quote"and\\back',
    "tab\tand\nnewline\x01",
    "\u5185\u5b58\u6cc4\u6f0f",
    "emoji \U0001f600 caf\u00e9",
    "[1, 2]",
    "",
    " ",
)


def _row_by_row(conn: sqlite3.Connection, keys: set[str]) -> dict[str, IndexRow]:
    """The reference: the same rows, one SQLite step each."""
    return {
        key: IndexRow(rowid, doc_chars, bytes(digest).hex(), (mtime_ns, size, dev, ino))
        for key, rowid, mtime_ns, size, dev, ino, doc_chars, digest in conn.execute(
            "SELECT session_key, fts_rowid, mtime_ns, size, dev, ino, doc_chars, digest"
            " FROM session_entry"
        ).fetchall()
        if key in keys
    }


def test_one_step_gives_the_rows_a_row_by_row_read_gives(tmp_path, opened):
    """Odd keys, identities past 64 bits and every byte value in a digest."""
    index = opened(SessionSearchIndex(tmp_path / "session_index.db"))
    rng = random.Random(20270101)
    wide = (0, 1, 2**63 - 1, 2**63, 2**64 - 1, 2**127 + 12345)
    keys = [*_ODD_KEYS, *(f"chat-{i}" for i in range(60))]
    for i, key in enumerate(keys):
        index.sync(
            key,
            mtime_ns=rng.choice((0, 2**62, rng.randrange(2**61))),
            size=rng.randrange(2**40),
            dev=wide[i % len(wide)],
            ino=wide[(i * 5) % len(wide)],
            texts=[f"text {rng.random()} \u5185\u5b58"],
        )
    conn = index._ensure_open()
    asked = set(rng.sample(keys, 50)) | {"never indexed"}
    got = SessionSearchIndex._rows_from(conn, asked)
    assert got == _row_by_row(conn, asked)
    assert set(got) == asked - {"never indexed"}


def test_one_step_reads_an_empty_table_as_no_rows():
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t(a INTEGER, b TEXT)")
        assert rows_in_one_step(conn, "a, b", "t") == []
        conn.executemany("INSERT INTO t VALUES(?, ?)", [(1, "x"), (2**63 - 1, None)])
        assert rows_in_one_step(conn, "a, b", "t WHERE a > ?", (1,)) == [[2**63 - 1, None]]
    finally:
        conn.close()


@pytest.fixture
def indexed(tmp_path, opened):
    """Three indexed chats and one the index has never seen."""
    log = ConversationLog(base_dir=tmp_path)
    opened(log._catalog_projection.search_index)
    for i in range(3):
        log.append(f"chat-{i}", "user", f"walrus number {i}")
        assert log._catalog_projection.index_session(f"chat-{i}")
    log.append("chat-new", "user", "walrus of a chat with no row")
    window = [{"key": key, "title": key} for key in ("chat-0", "chat-1", "chat-2", "chat-new")]
    needles, _phrase, _floor = parse_search_query("walrus")
    return log, window, needles


def test_a_search_stats_each_indexed_chat_once(indexed, monkeypatch):
    log, window, needles = indexed
    projection = log._catalog_projection
    asked: list[str] = []
    real = projection._stat_key

    def counted(key: str) -> os.stat_result:
        asked.append(key)
        return real(key)

    monkeypatch.setattr(projection, "_stat_key", counted)
    allowed, rowids, _per_needle = projection._index_shortlist(window, needles)
    assert sorted(asked) == ["chat-0", "chat-1", "chat-2"]
    assert set(rowids) == {"chat-0", "chat-1", "chat-2"}
    assert allowed == {"chat-0", "chat-1", "chat-2", "chat-new"}


def test_a_chat_that_grew_after_the_rows_were_read_is_scanned(indexed, monkeypatch):
    """The stat comes after the read, so the row's older text cannot decide the match."""
    log, window, _needles = indexed
    projection = log._catalog_projection
    needles, _phrase, _floor = parse_search_query("platypus")
    real = projection.search_index.shortlist

    def grows_after_the_read(keys, needles):
        answer = real(keys, needles)
        log.append("chat-1", "user", "a platypus arrives")
        return answer

    monkeypatch.setattr(projection.search_index, "shortlist", grows_after_the_read)
    allowed, rowids, _per_needle = projection._index_shortlist(window, needles)
    assert "chat-1" not in rowids
    assert allowed == {"chat-1", "chat-new"}


def test_a_chat_whose_file_is_gone_is_not_vouched_for(indexed):
    log, window, needles = indexed
    log._path("chat-2").unlink()
    _allowed, rowids, _per_needle = log._catalog_projection._index_shortlist(window, needles)
    assert set(rowids) == {"chat-0", "chat-1"}
