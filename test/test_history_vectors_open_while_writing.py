"""Opening the session chunk store must not need the write lock.

The index worker replaces a chat's chunks in one write transaction, and the gateway's
vector fill writes each batch in one, each on a connection of its own. Every other
opener (a search's own log, an archive rewrite) must still open the store while such a
write runs: WAL lets readers in, and an open of a store that has its tables and its
revision row has nothing to write.

If the open writes anyway, it waits behind the running write for the busy timeout and
then fails, and a search by meaning that needed the store answers by text only.

State, never time: a write transaction stays open while a second instance opens, so an
open that needs the lock can only wait out the store's own busy timeout and fail, and an
open that needs no lock returns however long the write lasts.
"""

from __future__ import annotations

import pytest

from kiro_crew import history_vectors
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.history_vectors import SessionVectorStore


@pytest.fixture
def store_file(tmp_path, opened):
    """An existing chunk store, closed again."""
    path = tmp_path / ".index" / "session_vectors.db"
    first = opened(SessionVectorStore(path))
    assert first.indexed_keys() == set()
    first.close()
    return path


def _revision_rows(path) -> list[tuple[int, int]]:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT id, n FROM store_revision").fetchall()
    finally:
        conn.close()


def _run(path, *statements: str) -> None:
    conn = sqlite3.connect(str(path))
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def test_a_store_opened_while_a_write_runs_does_not_wait(store_file, opened):
    # The worker in the middle of a sync: a write transaction is open on the store.
    worker = sqlite3.connect(str(store_file), isolation_level=None)
    try:
        worker.execute("BEGIN IMMEDIATE")
        worker.execute("UPDATE store_revision SET n = n + 1 WHERE id = 1")
        caller = opened(SessionVectorStore(store_file))
        try:
            keys = caller.indexed_keys()
            waited = False
        except sqlite3.OperationalError:
            keys = None
            waited = True
    finally:
        worker.execute("COMMIT")
        worker.close()

    assert not waited, "the open waited on the running write and gave up"
    assert keys == set()
    # The worker's write is the only change: the open added no row and reset nothing.
    assert _revision_rows(store_file) == [(1, 1)]


def test_a_new_store_has_its_revision_row(tmp_path, opened):
    path = tmp_path / ".index" / "session_vectors.db"
    store = opened(SessionVectorStore(path))

    assert store.indexed_keys() == set()
    assert _revision_rows(path) == [(1, 0)]


def test_a_store_that_lost_its_revision_row_gets_it_back(store_file, opened):
    # A stop between creating the table and writing its row leaves the table empty,
    # and the triggers advance nothing without the row.
    _run(store_file, "DELETE FROM store_revision")
    assert _revision_rows(store_file) == []

    store = opened(SessionVectorStore(store_file))
    store.indexed_keys()

    assert _revision_rows(store_file) == [(1, 0)]


def test_a_store_of_another_version_is_rebuilt_with_its_revision_row(store_file, opened):
    _run(
        store_file,
        "UPDATE store_revision SET n = 7 WHERE id = 1",
        f"PRAGMA user_version={history_vectors._STORE_VERSION + 1}",
    )

    store = opened(SessionVectorStore(store_file))
    store.indexed_keys()

    assert _revision_rows(store_file) == [(1, 0)]


def test_a_write_after_a_reopen_still_advances_the_revision(store_file, opened):
    store = opened(SessionVectorStore(store_file))
    before, _ = store.vectors_fingerprint("space-1")

    store._ensure_open().execute(
        "INSERT INTO chunk(text_hash, token_count) VALUES (?, ?)", (b"\x01" * 32, 3)
    )

    after, _ = store.vectors_fingerprint("space-1")
    assert (before, after) == (0, 1)
