"""The knowledge library's connections, one per thread, and their close-together reopen.

Another opener's close can delete ``knowledge.db-wal`` and ``-shm`` while this process
still holds them (``sqlite_wal.keep_wal_on_close`` says how). Every later commit then
lands in a file no new connection reads, and a crash loses it. SQLite shares one
``-shm`` mapping among a process's connections to a file, so a connection opened while
another still maps the deleted one would write a new ``-wal`` under the old index: all of
them must close before any reopens.

Each thread therefore holds a :class:`LibraryConnection`, which stays valid while the
SQLite connection inside it is replaced. Before a statement that starts on an idle
connection, and after a write commits, :class:`LibraryConnections` compares the files it
recorded with those on disk. On a mismatch it holds new statements back, waits for every
open transaction and unread result to finish, and puts the deleted log back under its name.
Each thread reconnects on its next statement, and SQLite recovers from the log as after a
crash.

The library file is never written from a deleted log: a checkpoint that stopped part way
would leave a file that only that log can repair. The order is what keeps every commit in a
file with a name:

1. The log is written to ``knowledge.db-wal.held-<library's time>-<size>-<pid>-<time>`` and synced,
   while every connection is open.
2. Every connection closes, without a checkpoint and without deleting a file.
3. The file also gets the name ``knowledge.db-wal``, unless another program has a log there.
4. The next connection opens the log, and the first name goes.

Before a first connection opens, :func:`put_back_kept_log` does step 3 for a log that waits,
if the library is still the one the log belongs to. So a kill at any point after 1, or
another deletion before 4, loses nothing. A file that does not fit is named in the error log
at the next start (:func:`kept_copies`).

A transaction or a read is never cut. When one outlives the wait, or the log cannot be
written, everything stays open and a later statement tries again. Until then reads go on,
and a write raises ``database is locked``: it would be reported as saved while it exists
only in the deleted file.

The log fits only the library it was made for. When another program changed the library
since the files were last seen whole, or has commits in a new log, the two cannot be
joined. The held state is copied to ``knowledge.db.split-<utc>-<pid>``, and until a restart
the open connections go on reading it while every write is refused. What changed the file
cannot be told, so this also happens when another program only closed the library while a
transaction here was open. Closing the last connection follows the same rules.

shortcut: known limits.
- A kill after the deletion and before step 1 is done loses what only the deleted log held.
- When the disk has no room for the log either, the library stays as it is, and closing it
  loses those commits; the error log says so.
- Another program's commit and checkpoint between the last look and step 3, or while an
  ordinary checkpoint runs here and the log is deleted, is not seen and can be overwritten.
  SQLite has no lock that both programs still share once the files are deleted.
- While another program that opened the library after the deletion keeps it open, step 3
  waits, and every statement gets ``database is locked``. Once it closes, the log goes back.
- Several writers that wait for one reopen each wait their own 5 s when it cannot finish.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import glob
import logging
import os
import re
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew import sqlite_wal

from .._sqlite_compat import sqlite3
from ..atomic_write import fsync_dir, replace_with_retry
from ..owner_only_files import (
    OWNER_ONLY_FILE_MODE,
    SQLITE_SIDECAR_SUFFIXES,
    prepare_owner_only_sqlite,
)
from ..sqlite_uri import read_only_uri, read_write_uri

logger = logging.getLogger("kiro_crew.knowledge.store")

#: How long a reopen waits for running transactions and reads before it gives up.
_DRAIN_SECS = 5.0
#: How long the event loop waits for the lock, which is otherwise held for microseconds.
_LOOP_LOCK_SECS = 0.5
#: The pause after a reopen that did not finish, so statements do not each wait again.
_RETRY_SECS = 10.0
_LOCKED = (
    "database is locked: the knowledge library's log file was deleted and it cannot reopen yet, "
    "try again"
)
_DIVERGED = (
    "database is locked: another program changed the knowledge library after its log file was "
    "deleted, so nothing can be saved until Kiro Crew restarts"
)
#: For a write that did commit, into the deleted log: a later reopen can still save it.
_UNSAVED = (
    "database is locked: this change is not safely saved yet, because the knowledge library's log "
    "file was deleted; it may still appear later, so look before repeating it"
)
#: At this log length, each commit tries to finish the checkpoint, as in SQLite.
_CHECKPOINT_PAGES = 1000
#: What follows the library's path in the name of a log that waits to be put back.
_HELD_LOG = "-wal.held-"
#: Statements that only read. Any other may write, and must not start while a reopen is owed.
_READS = ("SELECT", "PRAGMA", "WITH", "EXPLAIN")
#: What a ``WITH`` that writes holds, and what makes a write return rows.
_WRITES_TOO = re.compile(r"\b(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)
_RETURNING = re.compile(r"\bRETURNING\b", re.IGNORECASE)
#: Tries to open a connection while the files are being deleted under it, a few ms each. One
#: deletion can cost three: to put the log back, to make its index, to see both files whole.
_OPEN_TRIES = 20


def _close_keeping_wal(conn: sqlite3.Connection) -> None:
    """Close *conn* without deleting the ``-wal`` and ``-shm`` beside the library.

    Another process may still write through them after losing its locks on the
    file (``sqlite_wal.keep_wal_on_close`` says how); a driver without that
    option closes through ``sqlite_wal.close_keeping_wal``.
    """
    if sqlite_wal.keep_wal_on_close(conn):
        conn.close()
    else:
        sqlite_wal.close_keeping_wal(conn)


def _db_stamp(path: str) -> tuple[int, int] | None:
    """What changes when a checkpoint writes to the database file; None when it is gone."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


#: The ``-shm`` files watched in this process: ``(st_dev, st_ino)`` to a descriptor, how
#: many stores read through it, and when the last of them let go. Closing any descriptor of
#: the file drops every lock the process holds on it
#: (https://www.sqlite.org/howtocorrupt.html, section 2.2). So one serves all stores and is
#: kept while the file has a name, since anything here may open it again. A deleted file gets
#: no new reader; its descriptor lingers for the short reads under way, then closes.
_SHM_FDS: dict[tuple[int, int], tuple[int, int, float]] = {}
_SHM_LINGER_SECS = 5.0
#: Re-entrant for the reason ``LibraryConnections._cond`` is.
_SHM_FDS_LOCK = threading.RLock()


def _watch_shm(path: str, file: tuple[int, int]) -> bool:
    """Keep a descriptor of the ``-shm`` *file* at *path*; False when it is another one now."""
    with _SHM_FDS_LOCK:
        now = time.monotonic()
        for old, (fd, stores, let_go) in list(_SHM_FDS.items()):
            if stores or now - let_go <= _SHM_LINGER_SECS or os.fstat(fd).st_nlink:
                continue
            del _SHM_FDS[old]
            os.close(fd)
        fd, stores, _let_go = _SHM_FDS.get(file, (-1, 0, 0.0))
        if fd < 0:
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            except FileNotFoundError:
                return False
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) != file:
                os.close(fd)
                return False
        _SHM_FDS[file] = (fd, stores + 1, 0.0)
        return True


def _unwatch_shm(file: tuple[int, int]) -> None:
    with _SHM_FDS_LOCK:
        fd, stores, _let_go = _SHM_FDS[file]
        _SHM_FDS[file] = (fd, stores - 1, time.monotonic())


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class _Slot:
    """One thread's SQLite connection, and how many calls and unread results use it."""

    __slots__ = ("raw", "users", "closed", "changes")

    def __init__(self) -> None:
        self.raw: sqlite3.Connection | None = None
        self.users = 0
        self.closed = False
        #: ``total_changes`` of ``raw`` at the last write that was checked.
        self.changes = 0

    @property
    def in_transaction(self) -> bool:
        raw = self.raw
        return raw is not None and raw.in_transaction

    def close_raw(self, *, held_open: bool = False) -> None:
        """*held_open*: another connection keeps this close from touching any file."""
        raw, self.raw = self.raw, None
        self.changes = 0
        if raw is not None:
            raw.close() if held_open else _close_keeping_wal(raw)


#: By path: held while a connection closes, so that two stores on one library do not each
#: leave the log to the other. Entries stay; a process opens few libraries.
_LAST_CLOSE: dict[str, Any] = {}
#: Every live instance, to find others that map the same files.
_LIBRARIES: weakref.WeakSet[LibraryConnections] = weakref.WeakSet()


class LibraryConnections:
    """Every connection one store holds on its file.

    ``_cond`` guards every field. Its lock is re-entrant because the garbage collector can
    run a cursor's or a connection's ``__del__`` in a thread that already holds it.
    """

    def __init__(
        self, path: str, connect: Callable[[], sqlite3.Connection], *, watch: bool
    ) -> None:
        """*connect* opens one connection to *path*. *watch* is False for a read-only store,
        which writes nothing that could be lost, and for one in memory, which has no files."""
        self._connect = connect
        self._watch = watch
        # Beside which SQLite keeps the -wal: its own spelling once a connection is open.
        self._path = os.path.realpath(path)
        self._cond = threading.Condition()
        # Held across one open and the check of the files it opened. Taken before `_cond`.
        self._open_lock = threading.Lock()
        # One per live `LibraryConnection`, also while it connects: a reopen waits for it.
        self._slots: list[_Slot] = []
        # ``(path, wal_files_on_disk(path))`` from the first connection, None when no
        # connection is open or the file is not in WAL.
        self._wal_files: tuple[str, tuple[tuple[int, int] | None, ...]] | None = None
        # The database file when the two log files were last seen whole.
        self._seen: tuple[int, int] | None = None
        # The database file after our last checkpoint that wrote pages, finished or not.
        self._ours: tuple[int, int] | None = None
        # Held by the one thread that runs it.
        self._checkpointing = threading.Lock()
        # The log, opened while it had its name. SQLite takes no lock on this file.
        self._log_fd = -1
        # For a driver that cannot switch off the checkpoint of the last close: a read-only
        # connection, whose presence stops the others' and whose own close writes nothing.
        self._holder: sqlite3.Connection | None = None
        # The log written by the last `_let_go`, until a connection has it open.
        self._kept = ""
        # The -shm the connections map (`_watch_shm`), None when it is not watched.
        self._shm: tuple[int, int] | None = None
        # Another program wrote to the library too, and the held state is in a file of its
        # own. Stays until a restart.
        self._diverged = False
        self._reopening = False
        # The files on disk at the last try that did not finish, and when to repeat it.
        self._tried: tuple[tuple[int, int] | None, ...] = ()
        self._retry_at = 0.0
        _LIBRARIES.add(self)

    def open(self) -> LibraryConnection:
        """A connection for the calling thread, opened before this returns."""
        with self._locked():  # made inside, so a refusal leaves nothing for its finalizer
            conn = LibraryConnection(self)
            self._slots.append(conn._slot)
        conn._enter()
        conn._exit()
        return conn

    @contextlib.contextmanager
    def _locked(self, refusal: str = _LOCKED, lock: Any = None) -> Iterator[None]:
        """Hold ``_cond``, or *lock*. A reopen holds it while it writes the log or a copy, and the event
        loop must not wait for that: there it raises *refusal*."""
        lock = lock or self._cond
        if not lock.acquire(timeout=_LOOP_LOCK_SECS if _on_event_loop() else -1):
            raise sqlite3.OperationalError(refusal)
        try:
            yield
        finally:
            lock.release()

    def close_all(self) -> None:
        """Close every connection for good, whatever its thread is doing."""
        with self._cond:
            for slot in list(self._slots):
                self._drop(slot, force=True)

    def _use(self, slot: _Slot, *, writing: bool = False) -> None:
        """Count one more user of *slot*, waiting for a reopen unless it is already in use."""
        # Outside the lock: three stat calls, and the reopen looks again under it.
        gone = self._gone()
        with self._locked():
            # A transaction or an unread result must go on, or the reopen never drains.
            while not slot.users and not slot.in_transaction:
                if self._reopening:
                    self._wait_for_the_reopen()
                elif gone or (slot.raw is None and self._would_split()):
                    gone = False
                    # A reader with a connection can go on without the reopen.
                    needed = writing or slot.raw is None
                    if not self._reopened(needed=needed):
                        if needed:
                            raise sqlite3.OperationalError(_DIVERGED if self._diverged else _LOCKED)
                        break
                else:
                    break
            if writing and self._diverged:
                raise sqlite3.OperationalError(_DIVERGED)
            slot.users += 1

    def _gone(self) -> bool:
        """Whether a file the connections hold was deleted."""
        held = self._wal_files
        if held is None:
            return False
        seen = _db_stamp(held[0])
        if seen is None or sqlite_wal.wal_files_replaced(held):
            return True
        # Taken before the files were seen whole, so no later writer is missed.
        if self._wal_files is held:
            self._seen = seen
        return False

    def _would_split(self) -> bool:
        """Whether a connection opened now would map other files than the open ones do."""
        held = self._wal_files
        return (
            held is not None
            and any(slot.raw is not None for slot in self._slots)
            and (not os.path.exists(held[0]) or sqlite_wal.wal_files_on_disk(held[0]) != held[1])
        )

    def _wait_for_the_reopen(self, refusal: str = _LOCKED) -> None:
        """Called with ``_cond`` held. The event loop must not wait on other threads."""
        if _on_event_loop():
            raise sqlite3.OperationalError(refusal)
        self._cond.wait()

    def _check_saved(self, slot: _Slot) -> None:
        """Raise unless the write *slot* just committed is where a new process finds it.

        Another thread may have reopened since: then it is.
        """
        if not self._gone():
            return
        with self._locked(_UNSAVED):
            while self._reopening:
                self._wait_for_the_reopen(_UNSAVED)
            if self._gone():
                busy = slot.users or slot.in_transaction
                if busy or not self._reopened(needed=True) or self._diverged:
                    raise sqlite3.OperationalError(_DIVERGED if self._diverged else _UNSAVED)

    def _done(self, slot: _Slot) -> None:
        with self._cond:
            slot.users -= 1
            if self._reopening:
                self._cond.notify_all()

    def _connected(self, slot: _Slot) -> bool:
        """Open *slot*'s connection; False when the files were deleted meanwhile.

        One that opened other files than its peers hold is closed before it is used: it
        would write to a log the others do not read, under the index they share.
        """
        if not self._open_lock.acquire(timeout=_LOOP_LOCK_SECS if _on_event_loop() else -1):
            raise sqlite3.OperationalError(_LOCKED)
        try:
            first = self._watch and self._wal_files is None
            if first:
                put_back_kept_log(self._path)
            # A library in memory has no files, and Windows refuses to look for them.
            files = os.path.exists(self._path)
            before = sqlite_wal.wal_files_on_disk(self._path) if files else (None, None)
            if self._wal_files is not None:
                if before != self._wal_files[1]:
                    return False
            elif files and _log_waits(self._path, before[0]):
                return False  # the library can be half written without it
            if first:
                self._look_for_a_split(before[0])
            raw = None
            try:
                raw = self._connect()
                if files and not self._watch:
                    # It opens the log at its first read, which a put-back can cross.
                    raw.execute("SELECT count(*) FROM sqlite_schema").fetchone()
                    wal = sqlite_wal.wal_files_on_disk(self._path)[0]
                    if _log_waits(self._path, wal) or before[0] not in (None, wal):
                        return False
                with self._cond:
                    if self._watch and not self._maps_the_same_files(raw, before):
                        return False
                    if self._shm is not None:  # `_checkpoint_when_long` does it
                        raw.execute("PRAGMA wal_autocheckpoint=0")
                    slot.raw, raw = raw, None
                return True
            except sqlite3.DatabaseError:
                # Without its log the library can look damaged, until that is put back.
                if self._watch and (
                    sqlite_wal.wal_files_on_disk(self._path) != before
                    or _log_waits(self._path, None)
                ):
                    return False
                raise
            finally:
                if raw is not None:
                    _close_keeping_wal(raw)
        finally:
            self._open_lock.release()

    def _look_for_a_split(self, wal: tuple[int, int] | None) -> None:
        """Refuse writes when the log put aside by :meth:`_let_go` fits no more."""
        log, self._kept = self._kept, ""
        if not log or not os.path.exists(log) or _file_id(log) == wal:
            return
        self._diverged = True
        logger.error(
            "knowledge library %s: another program changed it after its -wal was deleted; "
            "nothing can be saved until Kiro Crew restarts. The latest items are kept in %s",
            self._path,
            log,
        )

    def _maps_the_same_files(
        self, raw: sqlite3.Connection, before: tuple[tuple[int, int] | None, ...]
    ) -> bool:
        """Whether *raw* opened the recorded files; the first connection records them.

        The files *raw* opened are known only when the same ones were there *before* it and
        after. A first connection that created them is closed, and the next try finds them.
        """
        if self._wal_files is not None:
            return sqlite_wal.wal_files_on_disk(self._wal_files[0]) == self._wal_files[1]
        mode = raw.execute("PRAGMA journal_mode").fetchone()[0]
        path = raw.execute("PRAGMA database_list").fetchone()[2]
        if str(mode).lower() != "wal" or not path:
            return True
        self._path = path
        # SQLite creates the files at the first read after the switch into WAL.
        raw.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        files = sqlite_wal.wal_files_on_disk(path)
        # Without a -shm of its own, *raw* maps a deleted one. Windows deletes no open file.
        if None in files or files != before:
            return False
        if os.name != "nt" and not self._hold(raw, path, files):
            return False
        self._seen = _db_stamp(path)
        self._wal_files = (path, files)
        return True

    def _hold(
        self, raw: sqlite3.Connection, path: str, files: tuple[tuple[int, int] | None, ...]
    ) -> bool:
        """Open both files to watch and save them; False when *files* are others now."""
        holder = None
        if not sqlite_wal.keep_wal_on_close(raw):
            holder = sqlite3.connect(
                read_only_uri(Path(path)), uri=True, timeout=30, check_same_thread=False
            )
            holder.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        try:
            fd = os.open(f"{path}-wal", os.O_RDONLY)
        except FileNotFoundError:
            fd = -1
        st = os.fstat(fd) if fd >= 0 else None
        if (
            st is None
            or (st.st_dev, st.st_ino) != files[0]
            or sqlite_wal.wal_files_on_disk(path) != files
            or files[1] is None
            or not _watch_shm(f"{path}-shm", files[1])
        ):
            if fd >= 0:
                os.close(fd)
            if holder is not None:
                holder.close()
            return False
        self._log_fd, self._holder, self._shm = fd, holder, files[1]
        _forget_other_names(path, os.fstat(fd))
        return True

    def _forget_files(self) -> None:
        """Nothing is open any more."""
        self._wal_files = None
        holder, self._holder = self._holder, None
        if holder is not None:
            holder.close()
        fd, self._log_fd = self._log_fd, -1
        if fd >= 0:
            os.close(fd)
        shm, self._shm = self._shm, None
        if shm is not None:
            _unwatch_shm(shm)

    def _drop(self, slot: _Slot, *, force: bool = False) -> None:
        """Close *slot* for good.

        The last connection first puts a deleted log back. When that fails it raises and
        stays open, unless *force* says no one could retry.
        """
        # A finalizer has no caller to refuse, so there the event loop waits too.
        closing = _LAST_CLOSE.setdefault(self._path, threading.RLock())
        with (
            self._cond if force else self._locked(),
            closing if force else self._locked(lock=closing),
        ):
            others = [other for other in self._slots if other is not slot]
            last = not any(other.raw is not None for other in others)
            # Without others nothing holds the log after this, even if *slot* is not connected.
            holds = slot.raw is not None or not others
            # Someone who deleted the library itself gets no copy of it back.
            if last and holds and self._gone() and os.path.exists(self._path):
                if slot.raw is not None and slot.raw.in_transaction:
                    slot.raw.rollback()  # as its close would
                # Another store here that still holds the same log puts it back later.
                # So does a thread here that is connecting now.
                elsewhere = any(other._watch for other in self._others()) or any(
                    other.users for other in others
                )
                if not elsewhere and not self._let_go():
                    if not self._diverged and not force:
                        raise sqlite3.OperationalError(_LOCKED)
            slot.closed = True
            if slot in self._slots:
                self._slots.remove(slot)
            slot.close_raw(held_open=self._holder is not None)
            if not others:  # else an idle thread goes on with these files, and holds the log
                self._forget_files()
            if self._reopening:
                self._cond.notify_all()  # it may have ended a transaction

    def _others(self) -> list[LibraryConnections]:
        """The other stores in this process with a connection to the same library."""
        return [
            other
            for other in list(_LIBRARIES)
            if other is not self
            and other._path == self._path
            and any(slot.raw is not None for slot in list(other._slots))
        ]

    def _reopened(self, *, needed: bool) -> bool:
        """Close every connection together when the files they hold were deleted.

        False when that has to wait, and everything stays open.

        Called with ``_cond`` held, by a thread whose own connection is idle. *needed*
        ignores the pause after a failed try: that caller cannot go on without the reopen.
        """
        held = self._wal_files
        if held is None or not self._gone():
            return True  # another thread reopened meanwhile
        if self._diverged or _on_event_loop():
            return False  # the next statement on a worker reopens
        now = time.monotonic()
        on_disk = sqlite_wal.wal_files_on_disk(held[0])
        if on_disk == self._tried and now < self._retry_at and not needed:
            return False
        self._tried, self._retry_at = on_disk, now + _RETRY_SECS
        path = held[0]
        if not os.path.exists(path):
            # Reopening would start an empty library; the held connections still read this one.
            logger.error("knowledge library %s: the file was deleted while open", path)
            return False
        logger.error(
            "knowledge library %s: its -wal or -shm was deleted while open; reopening", path
        )
        self._reopening = True
        try:
            deadline = now + _DRAIN_SECS
            while any(slot.users or slot.in_transaction for slot in self._slots):
                left = deadline - time.monotonic()
                if left <= 0:
                    logger.error("knowledge library %s: still in use; kept open for now", path)
                    return False
                self._cond.wait(left)
            if self._others():
                # They would share the old index with the connections opened next.
                logger.error("knowledge library %s: open twice here; kept open for now", path)
                return False
            if not self._let_go():
                return False
            self._tried, self._retry_at = (), 0.0
            return True
        finally:
            self._reopening = False
            self._cond.notify_all()

    def _let_go(self) -> bool:
        """Close every connection, and leave no commit in a deleted log only.

        False when that is not possible now, and then nothing was closed.
        """
        held = self._wal_files
        assert held is not None
        path, files = held
        log = ""
        try:
            log = self._second_name(path, files[0])
            if not log and not self._log_is_safe(path):
                if self._diverged:
                    return False
                if _on_event_loop():
                    logger.error("knowledge library %s: its latest items are not saved", path)
                    return False  # writing the log belongs on a worker
                # Looked at first, so that the name never says a state that came later.
                stamp = _db_stamp(path)
                if stamp is None or self._changed_on_disk(path):
                    self._set_aside(path)
                    return False
                log = self._written_log(_name_for_log(path, stamp))
                if self._changed_on_disk(path):
                    os.unlink(log)
                    return False  # the next try sets it aside
        except (sqlite3.Error, OSError):
            logger.error(
                "knowledge library %s: its latest items are only in a deleted file and could not "
                "be saved; they are lost if Kiro Crew stops now. Free some disk space",
                path,
                exc_info=True,
            )
            return False
        for slot in list(self._slots):
            slot.close_raw(held_open=self._holder is not None)
        self._forget_files()
        if log:
            self._kept = log
            try:
                if sqlite_wal.wal_files_on_disk(path)[1] == files[1]:
                    # Only the log was deleted. A process that still writes to it uses this.
                    os.unlink(f"{path}-shm")
                _placed(log, path)
            except OSError:
                logger.error("knowledge library %s: %s waits", path, log, exc_info=True)
        return True

    def _second_name(self, path: str, log: tuple[int, int] | None) -> str:
        """Another name for a held log that still has its own; "" when that is gone too.

        Its own name can be deleted while no connection holds the log.
        """
        stamp = _db_stamp(path)
        if stamp is None:
            return ""
        name = _name_for_log(path, stamp)
        with contextlib.suppress(OSError):
            os.link(f"{path}-wal", name)
            if _file_id(name) == log:
                return name
            os.unlink(name)
        return ""

    def _log_is_safe(self, path: str) -> bool:
        """Whether every commit in the held log is in a file that is not ours to name."""
        header = self._index_header()
        if header and _last_frame(header) == _backfilled(header):
            return True  # in the library
        # Another process that held the same log may have put it back.
        return _is_start_of(self._log_fd, self._log_size(), f"{path}-wal")

    def _log_size(self) -> int:
        """The bytes of the held log up to its last commit; all of it when that is unknown."""
        header = self._index_header()
        if not header:
            return os.fstat(self._log_fd).st_size
        page = int.from_bytes(os.pread(self._log_fd, 4, 8), "big")
        # A file header of 32 bytes, then frames: 24 bytes and a page each.
        return 32 + _last_frame(header) * (24 + page)

    def _written_log(self, name: str) -> str:
        """Write the held log to the new file *name*, and return that."""
        part = f"{name}.part"
        left = self._log_size()
        try:
            fd = os.open(part, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, OWNER_ONLY_FILE_MODE)
            with os.fdopen(fd, "wb") as out:
                at = 0
                while block := os.pread(self._log_fd, min(left - at, 1 << 20), at):
                    at += out.write(block)
                out.flush()
                os.fsync(out.fileno())
            if at != left:
                raise OSError(f"the deleted log ends at {at} of {left} bytes")
            # A file system without hard links fails here, while everything is still open.
            os.link(part, name)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(part)
        fsync_dir(os.path.dirname(name), best_effort=True)
        return name

    def _set_aside(self, path: str) -> None:
        """Copy the library as the open connections read it, and refuse writes from now on."""
        raw = next((slot.raw for slot in self._slots if slot.raw is not None), self._holder)
        target = f"{path}.split-{datetime.now(timezone.utc):%Y%m%dT%H%M%S.%f}Z-{os.getpid()}"
        if raw is None:
            # Nothing is connected, so only the log can be kept. The name must not be one that
            # `put_back_kept_log` takes: the library is another one now.
            target = self._written_log(f"{target}-wal")
            self._refuse_from_now_on(path, target)
            return
        part = f"{target}.part"
        try:
            prepare_owner_only_sqlite(part)
            raw.execute("VACUUM INTO ?", (part,))
            replace_with_retry(part, target)
        except BaseException:
            for suffix in ("", *SQLITE_SIDECAR_SUFFIXES):
                with contextlib.suppress(OSError):
                    os.unlink(part + suffix)
            raise
        self._refuse_from_now_on(path, target)

    def _refuse_from_now_on(self, path: str, target: str) -> None:
        self._diverged = True
        logger.error(
            "knowledge library %s: its -wal was deleted and another program changed it since; "
            "nothing can be saved until Kiro Crew restarts. The latest items may be missing then; "
            "they are kept in %s",
            path,
            target,
        )

    def _checkpoint_when_long(self, raw: sqlite3.Connection) -> None:
        """What SQLite's automatic checkpoint does after a commit, but never from a deleted
        log: a part of that would leave a library that only the deleted log can repair."""
        header = self._index_header()
        if (
            not header
            or _last_frame(header) < _CHECKPOINT_PAGES
            or _backfilled(header) == _last_frame(header)
            or self._gone()
        ):
            return
        if not self._checkpointing.acquire(blocking=False):
            return  # the next commit tries again
        try:
            raw.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
        except sqlite3.Error:  # the commit is safe in the log, and the next one tries again
            logger.debug("knowledge library %s: checkpoint failed", self._path, exc_info=True)
        finally:
            # One of the two grows when pages go in, unless the same part failed before. Then
            # the change counts as another program's, which makes a copy.
            if _checkpoint_advanced(header, self._index_header()):
                self._ours = _db_stamp(self._path)
            self._checkpointing.release()

    def _index_header(self) -> bytes:
        """The start of the held WAL-index, empty when it is not watched.

        Its fields are in the machine's byte order (https://www.sqlite.org/walformat.html,
        section 2.1).
        """
        with _SHM_FDS_LOCK:
            watched = _SHM_FDS.get(self._shm) if self._shm is not None else None
            if watched is None:
                return b""
            os.lseek(watched[0], 0, os.SEEK_SET)
            header = os.read(watched[0], 132)
        return header if len(header) == 132 else b""

    def _changed_on_disk(self, path: str) -> bool:
        """Whether another program may have written to the library since the deletion."""
        if _db_stamp(path) not in (self._seen, self._ours):
            return True
        try:
            return os.stat(f"{path}-wal").st_size > 0
        except FileNotFoundError:
            return False


@atexit.register
def _put_back_at_exit() -> None:
    """Interpreter exit runs no finalizer in time, so an idle store puts its log back here."""
    for library in list(_LIBRARIES):
        with library._cond:
            busy = any(slot.users for slot in library._slots)
            if not busy and library._gone() and os.path.exists(library._path):
                for slot in library._slots:
                    if slot.raw is not None and slot.raw.in_transaction:
                        slot.raw.rollback()  # as its close would
                library._let_go()


def _name_for_log(path: str, stamp: tuple[int, int]) -> str:
    """A new name for a log that belongs to the library at *path* when it looks like *stamp*."""
    return f"{path}{_HELD_LOG}{stamp[0]}-{stamp[1]}-{os.getpid()}-{time.time_ns()}"


def _is_start_of(fd: int, size: int, wal: str) -> bool:
    """Whether the file *wal* starts with the first *size* bytes of *fd*."""
    try:
        with open(wal, "rb") as other:
            at = 0
            while at < size:
                block = os.pread(fd, min(size - at, 1 << 20), at)
                if not block or other.read(len(block)) != block:
                    return False
                at += len(block)
    except FileNotFoundError:
        return False
    return size > 0


def _placed(log: str, path: str) -> bool:
    """Name *log* also the ``-wal`` of the library at *path*; False when another is there.

    No connection of this process may be open: its close could delete the file again.
    """
    wal = f"{path}-wal"
    with contextlib.suppress(FileNotFoundError, sqlite3.Error):
        if os.stat(wal).st_size == 0:
            # Kiro Crew's own closes leave it. SQLite's deletes it when no one else uses it.
            conn = sqlite3.connect(read_write_uri(Path(path)), uri=True, timeout=0)
            try:
                conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            finally:
                conn.close()
    try:
        os.link(log, wal)  # never replaces a file
    except FileExistsError:
        with open(log, "rb") as ours:
            mine = os.fstat(ours.fileno())
            if not _is_start_of(ours.fileno(), mine.st_size, wal):
                return False
        with contextlib.suppress(FileNotFoundError):
            if not os.path.samestat(mine, os.stat(wal)):
                os.unlink(log)  # another process put the same log back, and has it open
    fsync_dir(os.path.dirname(path), best_effort=True)
    return True


def put_back_kept_log(path: str) -> None:
    """Put back a log that waits for it and belongs to the library at *path* as it is now."""
    # Logs for one state of the library are all starts of the longest.
    logs = sorted(_kept_logs(path, _db_stamp(path)), key=_size, reverse=True)
    for log in logs[:1]:
        try:
            _placed(log, path)
        except OSError:
            logger.error("knowledge library %s: could not put %s back", path, log, exc_info=True)


def _log_waits(path: str, wal: tuple[int, int] | None) -> bool:
    """Whether a log for the library as it is now is not yet its ``-wal``, the file *wal*.

    Another program's commits in a log of its own end the wait: the two cannot be joined.
    """
    logs = _kept_logs(path, _db_stamp(path))
    return bool(logs) and wal not in map(_file_id, logs) and not _size(f"{path}-wal")


def _size(path: str) -> int:
    try:
        return os.stat(path).st_size
    except FileNotFoundError:
        return 0


def _file_id(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_dev, st.st_ino


def _kept_logs(path: str, stamp: tuple[int, int] | None = None) -> list[str]:
    """The logs that wait to be put back, for the library as *stamp* says or for any."""
    of = f"{stamp[0]}-{stamp[1]}-" if stamp is not None else ""
    found = glob.glob(f"{glob.escape(path)}{_HELD_LOG}{of}*")
    return [log for log in found if not log.endswith(".part")]


def _forget_other_names(path: str, log: os.stat_result) -> None:
    """Delete the names beside ``-wal`` of the file *log* is about, and shorter logs."""
    for name in _kept_logs(path, _db_stamp(path)):
        with contextlib.suppress(OSError):
            with open(name, "rb") as kept:
                mine = os.fstat(kept.fileno())
                if os.path.samestat(mine, log) or _is_start_of(
                    kept.fileno(), mine.st_size, f"{path}-wal"
                ):
                    os.unlink(name)


def kept_copies(path: str) -> list[str]:
    """The files beside the library at *path* that hold items it may lack, oldest first."""
    library = Path(os.path.realpath(path))
    name = glob.escape(library.name)
    found = [*library.parent.glob(f"{name}.split-*"), *library.parent.glob(f"{name}{_HELD_LOG}*")]
    whole = [file for file in found if file.suffix != ".part"]
    return [file.name for file in sorted(whole, key=lambda file: file.stat().st_mtime_ns)]


def _last_frame(header: bytes) -> int:
    """``mxFrame``: how many frames the log has."""
    return int.from_bytes(header[16:20], sys.byteorder)


def _backfilled(header: bytes) -> int:
    """``nBackfill``: how many of them a checkpoint copied."""
    return int.from_bytes(header[96:100], sys.byteorder)


def _attempted(header: bytes) -> int:
    """``nBackfillAttempted``: how many a checkpoint set out to copy, before its first page.

    It can be above ``nBackfill`` from before: after a failed checkpoint or a crash.
    """
    return int.from_bytes(header[128:132], sys.byteorder)


def _checkpoint_advanced(before: bytes, after: bytes) -> bool:
    return _backfilled(after) > _backfilled(before) or _attempted(after) > _attempted(before)


def _check_owner(owner: int) -> None:
    """Refuse another thread than *owner*, in the words of SQLite's own guard."""
    current = threading.get_ident()
    if current != owner:
        raise sqlite3.ProgrammingError(
            "SQLite objects created in a thread can only be used in that same thread. "
            f"The object was created in thread id {owner} and this is thread id {current}."
        )


class _Cursor(sqlite3.Cursor):
    """A cursor whose unread result counts as a user of its connection.

    Reading the last row, ``close`` and the last reference going away end that use. A
    statement runs through :meth:`LibraryConnection._run`, like one on the connection.
    """

    _library: LibraryConnection
    _owner: int
    _pinned = False

    def _own(self, library: LibraryConnection) -> None:
        self._library, self._owner = library, library._owner

    def _check_owner(self) -> LibraryConnection:
        _check_owner(self._owner)
        return self._library

    def execute(self, sql: str, *args: Any) -> _Cursor:
        return self._check_owner()._run("execute", sql, *args, cursor=self)

    def executemany(self, sql: str, rows: Any) -> _Cursor:
        return self._check_owner()._run("executemany", sql, rows, cursor=self)

    def executescript(self, script: str) -> sqlite3.Cursor:
        return self._check_owner()._run("executescript", script, cursor=self)

    def __next__(self) -> Any:
        if threading.get_ident() != self._owner:  # inline: this runs once per row
            _check_owner(self._owner)
        try:
            return super().__next__()
        except StopIteration:
            self._finish()
            raise

    def fetchone(self) -> Any:
        self._check_owner()
        row = super().fetchone()
        if row is None:
            self._finish()
        return row

    def fetchmany(self, size: int | None = None) -> list[Any]:
        self._check_owner()
        size = self.arraysize if size is None else size
        rows = super().fetchmany(size)
        if len(rows) < size:
            self._finish()
        return rows

    def fetchall(self) -> list[Any]:
        self._check_owner()
        rows = super().fetchall()
        self._finish()
        return rows

    def close(self) -> None:
        self._check_owner()
        self._discard()

    def _discard(self) -> None:
        # Close first: an unfinished statement would keep the file open past a reopen.
        super().close()
        self._finish()

    def _finish(self) -> None:
        if self._pinned:
            self._pinned = False
            self._library._exit()

    def __del__(self) -> None:
        if self._pinned:
            with contextlib.suppress(Exception):
                super().close()
            self._finish()


class LibraryConnection:
    """One thread's connection to the library, kept across a reopen.

    Serves the ``sqlite3.Connection`` calls the store's callers use. The SQLite connection
    inside is opened with ``check_same_thread=False``, so that a reopen can close it from
    another thread; the guard against use by another thread is :func:`_check_owner`.
    """

    def __init__(self, library: LibraryConnections) -> None:
        self._library = library
        self._slot = _Slot()
        self._owner = threading.get_ident()

    @property
    def closed(self) -> bool:
        return self._slot.closed

    def _enter(self, *, writing: bool = False) -> sqlite3.Connection:
        """The SQLite connection, protected from a reopen until :meth:`_exit`."""
        _check_owner(self._owner)
        if self._slot.closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        library, slot = self._library, self._slot
        for left in reversed(range(_OPEN_TRIES)):
            library._use(slot, writing=writing)
            if slot.raw is not None:
                return slot.raw
            try:
                if library._connected(slot) and slot.raw is not None:
                    return slot.raw
            except sqlite3.OperationalError:
                # An open across the deletion can fail too; the next try reopens the others.
                if not left or not library._gone():
                    self._exit()
                    raise
            except BaseException:
                self._exit()
                raise
            self._exit()
        raise sqlite3.OperationalError(
            "database is locked: the knowledge library's files keep being deleted, try again"
        )

    def _exit(self) -> None:
        self._library._done(self._slot)

    def cursor(self) -> sqlite3.Cursor:
        """A cursor for several statements of one transaction: a reopen between two ends it."""
        raw = self._enter()
        try:
            cur = raw.cursor(_Cursor)
            cur._own(self)
        finally:
            self._exit()
        return cur

    def _run(self, method: str, sql: str, *args: Any, cursor: _Cursor | None = None) -> _Cursor:
        if cursor is not None:
            cursor._finish()  # the new statement drops its unread rows
        verb = sql.lstrip()[:16].upper()
        # A bare BEGIN takes no write lock: it starts a read snapshot.
        writing = (
            method == "executescript"
            or not (verb.startswith(_READS) or verb.strip() == "BEGIN")
            or (verb.startswith("WITH") and _WRITES_TOO.search(sql) is not None)
        )
        if writing and method != "executescript" and _RETURNING.search(sql):
            # It commits only when its rows are read or dropped, after the caller has them.
            raise sqlite3.NotSupportedError("the knowledge library does not serve RETURNING")
        raw = self._enter(writing=writing)
        slot = self._slot
        try:
            cur = raw.cursor(_Cursor) if cursor is None else cursor
        except BaseException:
            self._exit()
            raise
        cur._own(self)
        cur._pinned = True
        try:
            getattr(sqlite3.Cursor, method)(cur, sql, *args)
        except BaseException:
            cur._discard() if cursor is None else cur._finish()
            raise
        if cur.description is not None:
            return cur
        # No rows to read. Look at the write before a reopen may close the connection.
        wrote = not raw.in_transaction and raw.total_changes != slot.changes
        if wrote:
            slot.changes = raw.total_changes
            self._library._checkpoint_when_long(raw)
        cur._finish()
        if wrote and not verb.startswith("ROLLBACK"):
            self._library._check_saved(slot)
        return cur

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        return self._run("execute", sql, *args)

    def executemany(self, sql: str, rows: Any) -> sqlite3.Cursor:
        return self._run("executemany", sql, rows)

    def executescript(self, script: str) -> sqlite3.Cursor:
        return self._run("executescript", script)

    def commit(self) -> None:
        if self.in_transaction:
            self._run("execute", "COMMIT")

    def rollback(self) -> None:
        if self.in_transaction:
            self._run("execute", "ROLLBACK")

    @property
    def in_transaction(self) -> bool:
        return self._slot.in_transaction

    def __getattr__(self, name: str) -> Any:
        """Any other attribute of the SQLite connection. A reopen does not carry a setting
        made through one; what every connection needs belongs in ``KnowledgeStore._connect``."""
        if name.startswith("_"):
            raise AttributeError(name)
        raw = self._enter()
        self._exit()
        return getattr(raw, name)

    def close(self) -> None:
        _check_owner(self._owner)
        self._library._drop(self._slot)

    def __del__(self) -> None:
        # The thread ended, or the store went away: nothing else would close it.
        with contextlib.suppress(Exception):
            self._library._drop(self._slot, force=True)
