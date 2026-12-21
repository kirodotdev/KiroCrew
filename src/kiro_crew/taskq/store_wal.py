"""Notice that the ``-wal`` and ``-shm`` a task store holds were deleted, and reopen it.

Another opener's close can delete both while this process still holds them
(``sqlite_wal.keep_wal_on_close`` says how). Every later commit then lands in a file no
new connection reads, and a crash loses it. Each store records the files it opened;
:func:`reopen_where_wal_was_deleted` compares them with the files on disk and, on a
mismatch, checkpoints through a held connection so every commit reaches the database,
then reopens every store in this process on that file. SQLite shares one ``-shm``
mapping among a process's connections to a file, so a store reopened while another
still maps the deleted one would write a new ``-wal`` under the old index: all of them
close before any reopens, and none of those closes deletes the files on disk.

A function here whose first parameter is ``self`` is a ``TaskStore`` method: the class
binds it under the same name in ``taskq/store.py``.

The ``TaskStore`` fields this module uses. Writes: ``_conn``, ``_previous_incarnation``,
``_wal_files``. Reads: ``_journal_mode``. The check also takes each store's ``_lock``.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import weakref
from typing import TYPE_CHECKING

from kiro_crew import sqlite_wal

if TYPE_CHECKING:
    from .store import TaskStore

logger = logging.getLogger("kiro_crew.taskq.store")

#: Every store that recorded its files; ``_OPEN_LOCK`` guards the set and nothing else.
_OPEN: weakref.WeakSet[TaskStore] = weakref.WeakSet()
_OPEN_LOCK = threading.Lock()


def _note_wal_files(self: TaskStore, conn: sqlite3.Connection) -> None:
    """Record the path SQLite opened and the ``-wal`` and ``-shm`` beside it, or None when
    the file is not in WAL. Called by ``open`` with ``_lock`` held."""
    row = conn.execute("PRAGMA database_list").fetchone()
    opened = str(row[2]) if self._journal_mode == "wal" and row is not None and row[2] else ""
    self._wal_files = (opened, sqlite_wal.wal_files_on_disk(opened)) if opened else None
    with _OPEN_LOCK:
        _OPEN.add(self)


def _drop_connection(self: TaskStore) -> None:
    """Close the connection so that its close deletes no ``-wal`` or ``-shm`` on disk."""
    conn, self._conn = self._conn, None
    if conn is None:
        return
    if sqlite_wal.keep_wal_on_close(conn):
        conn.close()
    else:
        sqlite_wal.close_keeping_wal(conn)


def _reopen_on_disk(self: TaskStore) -> None:
    """``open`` again; the incarnation this process replaced at boot stays the previous one."""
    previous = self._previous_incarnation
    self.open()
    self._previous_incarnation = previous


def _deleted_path(store: TaskStore) -> str | None:
    """The store's database path when a file it holds is not the one on disk, else None."""
    held = store._wal_files
    return held[0] if held is not None and sqlite_wal.wal_files_replaced(held) else None


def reopen_where_wal_was_deleted() -> None:
    """Reopen every store on a file whose ``-wal`` or ``-shm`` was deleted. Off the loop.

    A file missing when a store opened means another connection here still maps the
    deleted one, so the next call tries again, as it does when the checkpoint cannot
    finish or a store does not open; a store that did not open stays closed until then.
    """
    with _OPEN_LOCK:
        stores = sorted(_OPEN, key=id)
    for path in sorted({p for p in map(_deleted_path, stores) if p}):
        peers = [s for s in stores if s._wal_files and s._wal_files[0] == path]
        with contextlib.ExitStack() as locks:
            for store in peers:
                locks.enter_context(store._lock)
            # Under the locks: a store closed or reopened meanwhile is left as it is.
            peers = [s for s in peers if s._wal_files and s._wal_files[0] == path]
            if not any(_deleted_path(s) for s in peers):
                continue
            logger.error("task store %s: its -wal or -shm was deleted while open; reopening", path)
            held = next((s._conn for s in peers if s._conn is not None), None)
            if held is not None and not sqlite_wal.wal_truncated(held):
                logger.error("task store %s: checkpoint busy; kept open for now", path)
                continue
            for store in peers:
                store._drop_connection()
            for store in peers:
                try:
                    store._reopen_on_disk()
                except Exception:  # one store's failure must not keep the others closed
                    logger.error("task store %s: reopen failed", path, exc_info=True)
