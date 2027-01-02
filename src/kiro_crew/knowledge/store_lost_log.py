"""What the knowledge library does when its write-ahead log is deleted while it is open.

Another program's close can delete ``knowledge.db-wal`` and ``-shm`` while this process
still holds them (``sqlite_wal.keep_wal_on_close`` says how). Every later commit then
lands in a file without a name, and is gone when the process ends.

The library is in one of two states:

* **Fine.** The two files on disk are the ones the connections opened.
* **Lost.** They are not. This lasts until Kiro Crew restarts. What this process sees is
  copied once, with SQLite's backup, to ``knowledge.db.unsaved-<utc>-<pid>`` beside the
  library, and checked. Every write is refused with one sentence that names that file.
  Reads go on, from the copy. Nothing is written to the library, and nothing is joined:
  no lock is shared with the other program any more, so what it wrote since cannot be told.
  The next start opens the library as it is on disk and names the file once.

The files are compared before each statement and after each commit. So a commit that went to
a deleted log raises. It is in the copy too, unless it ended after the copy was begun.

shortcut: known limits.
- A kill between the deletion and the next statement loses what only the deleted log held.
- When the disk has no room for the copy, only the deleted log is kept, as
  ``...unsaved-<utc>-<pid>.log``. Together with the library as it was then it holds every
  item; nothing here reads it back, and a restart that comes first can change that library.
  The full copy is tried again every 10 s, and so is the log when it did not fit either. A
  thread that has no connection yet cannot read until there is a full copy.
- While nothing could be kept, an empty ``...unsaved-<utc>-<pid>.lost`` tells other programs
  not to write. Where not even an empty file can be made, they are not told.
- A commit that is running while the files are deleted can still copy its pages into the
  library (SQLite's automatic checkpoint), as before.
- A log that a person deletes, not SQLite, after SQLite copied only a part of it into the
  library leaves a library that needs that log. The next start then moves it aside as
  damaged; the copy is whole.
- Two stores on one library in one process share SQLite's index. Open only one.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import os
import re
import shutil
import stat
import threading
import time
import weakref
from collections.abc import Callable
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
from ..sqlite_uri import read_only_uri

logger = logging.getLogger("kiro_crew.knowledge.store")

_SIDE_FILE = ".unsaved-"
_MARK = ".lost"
_STAMP = r"\d{8}T\d{12}Z-\d+"
#: The pause before the next try while there is no full copy.
_RETRY_SECS = 10.0
#: How long SQLite may answer "busy" to the backup before it is given up.
_BACKUP_BUSY_SECS = 30.0
_LOST = (
    "The knowledge library's log file was deleted while Kiro Crew had it open, so nothing can "
    "be saved until you restart Kiro Crew"
)
_DELETED = (
    "The knowledge library was deleted while Kiro Crew had it open, so nothing can be saved "
    "until you restart Kiro Crew."
)


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _is_gone(path: str) -> bool:
    """Whether *path* was deleted. A look that fails for another reason says nothing."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


#: Those that hold files. When a store goes away with its connections, the garbage collector
#: could otherwise close the reader before the last connection has looked.
_WATCHES: set[LogWatch] = set()


class LogWatch:
    """The log one store's connections share, and what was done when it was deleted.

    It owns the two handles on the deleted log: they stay open until no connection is left
    and, once the log is lost, until there is a full copy.
    """

    def __init__(self) -> None:
        #: Guards the fields, never held across a copy. Re-entrant because the garbage
        #: collector can close a connection in a thread that already holds it.
        self._lock = threading.RLock()
        #: Held while a copy is made. The event loop never waits for it.
        self._copying = threading.RLock()
        self._users = 0
        #: The library's path and the identity of its two files, while the handles are open.
        self._held: tuple[str, tuple[tuple[int, int] | None, ...]] | None = None
        #: Reads only. It is the source of the copy, and while it is open no other close here
        #: can take the lock under which SQLite writes the log into the library.
        self._reader: sqlite3.Connection | None = None
        self._log_fd = -1
        self._lost = False
        #: Nothing is left to do: there is a full copy, or the library itself was deleted.
        self._safe = False
        self._kept_log = ""
        #: The empty file that says so while nothing could be kept.
        self._mark = ""
        #: What became of the items, as the person was last told.
        self._outcome = ""
        #: Why nothing can be saved, once the log is lost.
        self.refusal: str | None = None
        #: The checked copy that reads go on from.
        self.copy: Path | None = None
        #: Called with ``refusal`` each time it changes: the web API hides an error's text.
        #: Weak, and held by the store: it reaches the dashboard, which holds the store, so
        #: ``_WATCHES`` would keep all of them for good.
        self.tell: weakref.ref[Callable[[str], object]] | None = None

    @property
    def path(self) -> str | None:
        """The library the open connections are on."""
        held = self._held
        return held[0] if held else None

    def add(self, path: str, before: tuple[tuple[int, int] | None, ...]) -> bool:
        """Count one more connection to *path*; the first one settles which files are ours.

        *before* is what was on disk before it opened. False, and nothing is counted, when
        that is not there any more: the connection may then hold files that are deleted.
        """
        with self._lock:
            if self._held is None:
                reader = sqlite3.connect(
                    read_only_uri(Path(path)), uri=True, check_same_thread=False
                )
                try:
                    reader.execute("SELECT count(*) FROM sqlite_schema").fetchone()
                    log_fd = os.open(f"{path}-wal", os.O_RDONLY)
                except FileNotFoundError:
                    reader.close()
                    return False
                except BaseException:
                    reader.close()
                    raise
                if None in before or sqlite_wal.wal_files_on_disk(path) != before:
                    reader.close()
                    os.close(log_fd)
                    return False
                self._held, self._reader, self._log_fd = (path, before), reader, log_fd
                _WATCHES.add(self)
            self._users += 1
            return True

    def drop(self) -> None:
        """A connection closed. The last one may be the last to see that the log is gone."""
        with self._lock:
            self._users -= 1
            last = not self._users
        if not last:
            return
        # Who deleted the library itself gets no copy of it.
        here = self.path is not None and not _is_gone(self.path)
        try:
            lost = here and not self._lost and sqlite_wal.wal_files_replaced(self._held)
        except OSError:
            return  # the folder cannot be read now: keep the handles, at_exit looks again
        if lost:
            self._found_lost()
        else:
            self._let_go()

    def _let_go(self) -> None:
        """Close the handles when nobody needs them. A copy that is being made does it after."""
        if not self._copying.acquire(blocking=False):
            return
        try:
            with self._lock:
                if self._users or (self._lost and not self._safe):
                    return
                self._held = None
                _WATCHES.discard(self)
                reader, self._reader = self._reader, None
                fd, self._log_fd = self._log_fd, -1
            if reader is not None:
                reader.close()
            if fd >= 0:
                os.close(fd)
        finally:
            self._copying.release()

    def look(self) -> str | None:
        """Why nothing can be saved, or None while the log is in place.

        The thread that finds the log lost makes the copy, and the others wait for it. The
        event loop starts a thread instead.
        """
        if self.refusal:
            return self.refusal
        if not self._lost and not sqlite_wal.wal_files_replaced(self._held):
            return None
        self._found_lost()
        return self.refusal or f"{_LOST}."

    def _found_lost(self) -> None:
        with self._lock:
            known, self._lost = self._lost, True
        if not _on_event_loop():
            self._save()
        elif not known:
            threading.Thread(target=self._save, name="knowledge-lost-log").start()

    def _save(self, *, again: bool = False) -> None:
        with self._copying:
            path = self.path
            if path and not self._safe and (again or self.refusal is None):
                self._keep(path)
        self._let_go()

    def at_exit(self) -> None:
        """The last chance to notice, or to try again."""
        if self._held and (self._lost or sqlite_wal.wal_files_replaced(self._held)):
            self._lost = True
            self._save(again=True)

    def _keep(self, path: str) -> None:
        """Save what this process sees beside the library. Called with ``_copying`` held."""
        name = f"{path}{_SIDE_FILE}{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{os.getpid()}"
        if _is_gone(path):
            self._safe = True
            self._say("deleted", _DELETED)
            self._unlink(self._mark)
            return
        if not self._mark and not self._kept_log:
            with contextlib.suppress(OSError):
                os.close(os.open(f"{name}{_MARK}", os.O_CREAT | os.O_WRONLY, OWNER_ONLY_FILE_MODE))
                self._mark = f"{name}{_MARK}"
        try:
            self._copy_library(path, name)
            self.copy, self._safe = Path(name), True
            self._say("copy", f"{_LOST}; the newest items are in {os.path.basename(name)}.")
            self._unlink(self._kept_log)  # the copy has it all
            self._unlink(self._mark)
        except (sqlite3.Error, OSError) as exc:
            logger.error("knowledge library %s: no full copy could be made: %s", path, exc)
            if not self._kept_log:
                self._keep_log_only(path, f"{name}.log", exc)
            retry = threading.Timer(_RETRY_SECS, self._save, kwargs={"again": True})
            retry.daemon = True
            with contextlib.suppress(RuntimeError):  # the interpreter is ending
                retry.start()

    @staticmethod
    def _unlink(name: str) -> None:
        if name:
            with contextlib.suppress(OSError):
                os.unlink(name)

    def _say(self, outcome: str, refusal: str) -> None:
        """Refuse with *refusal* from now on. A try that changed nothing tells nobody again."""
        if outcome == self._outcome:
            return
        self._outcome, self.refusal = outcome, refusal
        logger.error("knowledge library: %s", refusal)
        tell = self.tell() if self.tell is not None else None
        if tell is not None:
            try:
                tell(refusal)
            except Exception:  # the log has it, and the refusal must reach the caller
                logger.exception("knowledge: the lost log could not be shown on the dashboard")

    def _keep_log_only(self, path: str, name: str, why: Exception) -> None:
        try:
            self._copy_log(name)
            self._kept_log = name
            self._unlink(self._mark)
            # A start writes to the library, and the log fits only the library of now.
            self._say(
                "log",
                f"{_LOST}; no full copy could be made ({why}), so the newest items are only in "
                f"{os.path.basename(name)}: free some disk space and wait for the full copy, or "
                f"copy that file and {os.path.basename(path)} elsewhere before you restart.",
            )
        except OSError as exc:
            self._say(
                "nothing",
                f"{_LOST}; the newest items could not be kept either ({exc}), so free some disk "
                "space before you restart.",
            )

    def _copy_library(self, path: str, name: str) -> None:
        assert self._reader is not None
        pages = self._reader.execute("PRAGMA page_count").fetchone()[0]
        self._check_room(name, pages * self._reader.execute("PRAGMA page_size").fetchone()[0])
        part = f"{name}.part"
        give_up = time.monotonic() + _BACKUP_BUSY_SECS

        def progress(_status: int, left: int, _total: int) -> None:
            if left and time.monotonic() > give_up:
                raise TimeoutError("the library stayed busy")

        try:
            prepare_owner_only_sqlite(part)
            copy = sqlite3.connect(part, isolation_level=None)
            try:
                self._reader.backup(copy, progress=progress)
                copy.execute("PRAGMA journal_mode=DELETE").fetchone()  # one file, no sidecars
                found = copy.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                copy.close()
            if found != "ok":
                raise sqlite3.DatabaseError(f"the copy is damaged: {found}")
            with open(part, "rb+") as out:
                os.fsync(out.fileno())
            self._publish(part, name)
        except BaseException:
            for suffix in ("", *SQLITE_SIDECAR_SUFFIXES):
                with contextlib.suppress(OSError):
                    os.unlink(part + suffix)
            raise

    def _copy_log(self, name: str) -> None:
        part = f"{name}.part"
        try:
            size = os.fstat(self._log_fd).st_size
            self._check_room(name, size)
            fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY, OWNER_ONLY_FILE_MODE)
            with os.fdopen(fd, "wb") as out:
                at = 0
                while block := os.pread(self._log_fd, min(size - at, 1 << 20), at):
                    at += out.write(block)
                out.flush()
                os.fsync(out.fileno())
            if at != size:
                raise OSError(f"the deleted log ends at {at} of {size} bytes")
            self._publish(part, name)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part)
            raise

    @staticmethod
    def _check_room(name: str, size: int) -> None:
        """Before a byte is written: a try every 10 s must not fill the disk each time."""
        if shutil.disk_usage(os.path.dirname(name)).free < size:
            raise OSError("the disk is full")

    @staticmethod
    def _publish(part: str, name: str) -> None:
        replace_with_retry(part, name)
        fsync_dir(os.path.dirname(name))


@atexit.register
def _look_at_exit() -> None:
    for watch in list(_WATCHES):
        with contextlib.suppress(Exception):
            watch.at_exit()


class LibraryConnection(sqlite3.Connection):
    """One thread's connection to the library.

    Opened with ``check_same_thread=False``, because the garbage collector may close it in
    another thread and the last close must come after every other one. Each call the store
    uses refuses another thread with the ``ProgrammingError`` SQLite would raise. What runs on
    a cursor it returned is not checked again, so write through the connection.
    """

    _owner_ident: int = -1
    _watch: LogWatch | None = None
    #: Opened on the copy, not on the library.
    from_copy = False
    _refusing = False
    _checked = 0

    @property
    def is_watched(self) -> bool:
        return self._watch is not None

    def watched(self, watch: LogWatch) -> None:
        self._watch = watch
        self._checked = self.total_changes

    def _check_owner(self) -> None:
        current = threading.get_ident()
        if current != self._owner_ident:
            raise sqlite3.ProgrammingError(
                "SQLite objects created in a thread can only be used in that same thread. "
                f"The object was created in thread id {self._owner_ident} and this is "
                f"thread id {current}."
            )

    def _run(self, call: Any, sql: str, *args: Any) -> Any:
        self._check_owner()
        watch = self._watch
        if watch is None:
            return call(*args)
        refusal = watch.look()
        if refusal:
            self._refuse_writes(refusal, sql)
        try:
            result = call(*args)
        except sqlite3.OperationalError as exc:
            if refusal and "readonly" in str(exc):
                raise sqlite3.OperationalError(refusal) from exc
            raise
        if not self.in_transaction and self.total_changes != self._checked:
            self._checked = self.total_changes
            if not sql.startswith("ROLLBACK") and (refusal := watch.look()):
                raise sqlite3.OperationalError(refusal)
        return result

    def _refuse_writes(self, refusal: str, sql: str) -> None:
        if not self._refusing:
            super().execute("PRAGMA query_only=ON")
            self._refusing = True
        # SQLite lets these through: the first ends a transaction that wrote before the loss.
        unsaved = self.in_transaction and self.total_changes != self._checked
        if (unsaved and sql.startswith(("COMMIT", "END", "RELEASE", "SCRIPT"))) or (
            "WAL_CHECKPOINT" in sql
        ):
            raise sqlite3.OperationalError(refusal)

    def cursor(self, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        self._check_owner()
        return super().cursor(*args, **kwargs)

    def execute(self, sql: str, *args: Any) -> Any:  # type: ignore[override]
        return self._run(super().execute, sql[:40].lstrip().upper(), sql, *args)

    def executemany(self, sql: str, rows: Any) -> Any:  # type: ignore[override]
        return self._run(super().executemany, sql[:40].lstrip().upper(), sql, rows)

    def executescript(self, script: str) -> Any:  # type: ignore[override]
        return self._run(super().executescript, "SCRIPT", script)

    def commit(self) -> None:
        self._run(super().commit, "COMMIT")

    def rollback(self) -> None:
        self._run(super().rollback, "ROLLBACK")

    def close(self) -> None:
        watch, self._watch = self._watch, None
        if watch is None or self.from_copy:
            super().close()
            return
        try:
            super().close()  # the watch's reader is open, so this writes nothing
        finally:
            watch.drop()

    def __del__(self) -> None:
        # The thread ended or the store went away. Before SQLite's own close, which would
        # come after the reader's when both go at once.
        with contextlib.suppress(Exception):
            self.close()


def untold_side_files(path: str) -> list[Path]:
    """The files an earlier run left beside the library at *path* that no start named yet."""
    library = Path(os.path.realpath(path))  # SQLite names the files beside the real one
    # A whole name: a kill while a copy is made leaves others behind.
    ours = re.compile(re.escape(library.name + _SIDE_FILE) + _STAMP + r"(\.log)?")
    try:
        names = set(os.listdir(library.parent))
    except OSError as exc:  # the library itself is open and well
        logger.warning("knowledge: no look for side files beside %s: %s", library, exc)
        return []
    return [
        library.parent / name
        for name in sorted(names)
        if ours.fullmatch(name) and f"{name}.told" not in names
    ]


def _marks(path: str) -> list[Path]:
    """Only what ``_keep`` makes: its exact name, and empty. A person may rename a side file."""
    library = Path(os.path.realpath(path))
    ours = re.compile(re.escape(library.name + _SIDE_FILE) + _STAMP + re.escape(_MARK))
    marks = []
    with contextlib.suppress(OSError):
        for name in os.listdir(library.parent):
            if ours.fullmatch(name):
                found = os.lstat(library.parent / name)
                if stat.S_ISREG(found.st_mode) and not found.st_size:
                    marks.append(library.parent / name)
    return marks


def clear_marks(path: str) -> None:
    """A start: the process that could keep nothing is gone, and its items with it."""
    for mark in _marks(path):
        with contextlib.suppress(OSError):
            mark.unlink()


def waits_for_restart(path: str) -> str:
    """What to do before another program may change the library at *path*, or "".

    Not empty while a running Kiro Crew lost its log, until the next start names the side
    file. A kept log fits only the library as it is, and so does a log that is not kept yet.
    """
    marks = _marks(path)  # first: a mark goes only after the file it stands for is there
    files = untold_side_files(path)
    logs = [file.name for file in files if file.suffix == ".log"]
    lost = "the knowledge library stopped saving because its log file was deleted"
    if logs:
        return (
            f"{lost}, and there is no full copy of it yet. Before you restart Kiro Crew, free some "
            f"disk space and wait for the full copy, or copy {', '.join(logs)} and "
            f"{os.path.basename(os.path.realpath(path))} elsewhere."
        )
    if marks:
        return (
            f"{lost}, and the newest items could not be kept yet. Free some disk space and wait "
            "for the full copy before you restart Kiro Crew."
        )
    return f"{lost}. Restart Kiro Crew first." if files else ""


def mark_told(file: Path) -> None:
    """Remember that the person was told about *file*. A failure only tells them again."""
    with contextlib.suppress(OSError):
        Path(f"{file}.told").touch(mode=OWNER_ONLY_FILE_MODE)
