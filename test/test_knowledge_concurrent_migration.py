"""Two stores opening the same library at once both finish its migration.

Each writable open reads a table's columns, then adds the ones it lacks, with no
lock held in between. Another open that adds a column inside that window leaves
this open's ``ALTER`` finding the column already there.
"""

from __future__ import annotations

import types
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge.store import KnowledgeStore


class _ColumnReadHook:
    """A store's connection that calls *meanwhile* once, right after it reads the columns
    of the store's *table*: the moment another open can overtake it."""

    def __init__(self, conn: sqlite3.Connection, store: _OvertakenOpen) -> None:
        self._conn = conn
        self._store = store

    def execute(self, sql: str, *args):
        cursor = self._conn.execute(sql, *args)
        meanwhile = self._store.meanwhile
        if meanwhile is None or sql != f"PRAGMA table_info({self._store.table})":
            return cursor
        self._store.meanwhile = None
        rows = cursor.fetchall()
        meanwhile(self._conn)
        return types.SimpleNamespace(fetchall=lambda: rows)

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


class _OvertakenOpen(KnowledgeStore):
    def __init__(
        self, path: str, table: str, meanwhile: Callable[[sqlite3.Connection], None]
    ) -> None:
        self.table = table
        self.meanwhile: Callable[[sqlite3.Connection], None] | None = meanwhile
        super().__init__(path)

    @property
    def db(self):
        return _ColumnReadHook(super().db, self)


def _columns(path: Path, table: str) -> set[str]:
    with closing(sqlite3.connect(path)) as raw:
        return {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}


def _older_library(path: Path, opened) -> None:
    """A library written before ``items.extraction_failed_at`` existed."""
    store = opened(KnowledgeStore(str(path)))
    store.add_item(title="t", content="legacy chunk", item_type="document")
    store.close()
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("ALTER TABLE items DROP COLUMN extraction_failed_at")
        raw.commit()


@pytest.mark.parametrize(
    ("older", "table", "column"),
    [
        (True, "items", "extraction_failed_at"),
        (False, "items", "extraction_failed_at"),
        (False, "sources", "audience"),
    ],
    ids=["older-library", "new-library-items", "new-library-sources"],
)
def test_an_open_another_open_overtakes_still_opens(
    tmp_path: Path, opened, older: bool, table: str, column: str
) -> None:
    path = tmp_path / "knowledge.db"
    if older:
        _older_library(path, opened)

    def another_open(_conn: sqlite3.Connection) -> None:
        assert column not in _columns(path, table)
        opened(KnowledgeStore(str(path))).close()

    try:
        store = opened(_OvertakenOpen(str(path), table, another_open))
    except sqlite3.OperationalError as exc:
        pytest.fail(f"the overtaken open failed: {exc}")
    assert store.meanwhile is None
    assert column in _columns(path, table)
    opened(KnowledgeStore(str(path)))


def test_an_alter_that_fails_for_another_reason_still_fails_the_open(
    tmp_path: Path, opened
) -> None:
    path = tmp_path / "knowledge.db"
    _older_library(path, opened)
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:

        def another_writer_holds_the_lock(conn: sqlite3.Connection) -> None:
            conn.execute("PRAGMA busy_timeout=0")
            writer.execute("BEGIN IMMEDIATE")

        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            opened(_OvertakenOpen(str(path), "items", another_writer_holds_the_lock))
        writer.execute("ROLLBACK")
    assert "extraction_failed_at" not in _columns(path, "items")
