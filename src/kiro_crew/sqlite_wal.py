"""Switch a SQLite connection into WAL mode without losing a race to another opener.

``PRAGMA journal_mode=WAL`` on a file still in a rollback journal mode needs an
exclusive lock, taken by upgrading the read lock the pragma already holds. SQLite
does not call the busy handler for that upgrade, so ``busy_timeout`` does not cover
it: when another connection holds any lock at that moment -- typically a second
opener of the same new file running the same pragma -- the switch fails at once with
"database is locked". A file already in WAL needs no lock to report its mode.

``enable_wal`` reads the mode first and returns when it is already ``wal``; otherwise
it retries the switch while the failure is a lock conflict, until its deadline.

On a network filesystem (NFS, SMB, Amazon EFS) ``enable_wal`` keeps the rollback
journal instead, and moves a file already in WAL back to it. WAL maps the ``-shm``
index into every opener's memory and trusts POSIX locks to say when that index may
be reset (https://www.sqlite.org/wal.html, "WAL does not work over a network
filesystem"). When a network mount loses a lock, another opener resets the ``-shm``
while this process still maps it, and the next read of the mapping kills the
process with SIGBUS. The rollback journal maps nothing. A WAL file another
connection holds there fails the open, as a held lock on the switch into WAL does.

``keep_wal_on_close``, ``close_keeping_wal`` and ``truncate_wal_before_close`` stop
a closing connection from deleting a ``-wal`` that another process may still be
writing through.

``wal_truncated`` empties the ``-wal`` after an erasure and says whether it did.

``wal_files_on_disk`` names the ``-wal`` and ``-shm`` beside a database, and
``wal_files_replaced`` says whether the ones a store recorded when it opened were deleted
under it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.sqlite_uri import read_only_uri


def _stdlib_sqlite3() -> Any:
    """The standard library's driver when this process imported it, else ``None``.

    The stores use the compat module (pysqlite3 where installed), some app stores
    the stdlib one. A connection or error from the stdlib driver exists only once
    something imported it, so a process on pysqlite3 never loads a second SQLite
    library here just to name its error types.
    """
    return sys.modules.get("sqlite3")


def _errors(name: str) -> tuple[type[BaseException], ...]:
    """The *name* error class of both libraries a connection here may come from."""
    std = _stdlib_sqlite3()
    own = getattr(sqlite3, name)
    other = getattr(std, name, None) if std is not None else None
    return (own,) if other is None or other is own else (own, other)


logger = logging.getLogger(__name__)

#: First wait after a refused switch; each later wait doubles, up to the cap.
_FIRST_WAIT_SECS = 0.005
_MAX_WAIT_SECS = 0.1


def enable_wal(
    conn: Any,
    *,
    timeout_secs: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Put *conn*'s database in WAL mode and return the mode SQLite reports.

    Returns without taking a lock when the file is already in WAL. A lock conflict
    on the switch is retried until *timeout_secs* have passed, then re-raised; any
    other error is raised at once. The returned mode is what SQLite kept, which is
    not ``wal`` where WAL is unavailable (an in-memory database); callers that
    ignored the pragma's result before may ignore it here too.

    On a network filesystem the file keeps its rollback journal mode, and a file
    already in WAL is moved out of it (see the module docstring).
    """
    row = conn.execute("PRAGMA journal_mode").fetchone()
    mode = str(row[0]).lower() if row is not None else ""
    network_file = _network_file(conn)
    if network_file:
        if mode != "wal":
            return mode
        return _leave_wal(conn, network_file, timeout_secs=timeout_secs, clock=clock, sleep=sleep)
    if mode == "wal":
        return "wal"
    return _switch(conn, "wal", timeout_secs=timeout_secs, clock=clock, sleep=sleep)


def _switch(
    conn: Any,
    wanted: str,
    *,
    timeout_secs: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> str:
    """Set ``journal_mode`` to *wanted*, retrying a lock conflict until the deadline."""
    deadline = clock() + timeout_secs
    wait = _FIRST_WAIT_SECS
    while True:
        try:
            row = conn.execute(f"PRAGMA journal_mode={wanted.upper()}").fetchone()
        except _errors("OperationalError") as exc:
            # SQLITE_BUSY reads "database is locked"; SQLITE_LOCKED reads
            # "database table is locked" or "database schema is locked".
            remaining = deadline - clock()
            if "locked" not in str(exc).lower() or remaining <= 0:
                raise
            sleep(min(wait, remaining))
            wait = min(wait * 2, _MAX_WAIT_SECS)
            continue
        return str(row[0]).lower() if row is not None else wanted


def _network_file(conn: Any) -> str:
    """*conn*'s main database file when it is on a network mount, else ``""``.

    Only a positive answer counts: an in-memory database, a path that cannot be
    read, or a mount the detector cannot classify keeps WAL, as before.
    """
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
    except Exception:  # no path to classify: keep the default
        return ""
    path = str(row[2]) if row is not None and row[2] else ""
    if not path:
        return ""
    return path if _network_verdict(Path(path)) is True else ""


#: Page cache for a connection to a database on a network filesystem, in KiB. A ceiling:
#: SQLite allocates a page only when it reads one.
NETWORK_PAGE_CACHE_KIB = 256 * 1024


def widen_page_cache_on_network(conn: Any) -> None:
    """Let *conn* keep its pages in memory when its database is on a network mount.

    For a long-lived connection to a rollback-journal file. There every statement
    takes a file lock, and an NFS client empties its cache of the file when a lock
    is taken, so a page SQLite's own cache dropped is fetched from the server
    again, one round trip per page. The default cache is about 2 MB. SQLite checks
    the file's change counter before it trusts a cached page, so a larger cache
    never serves what another connection has since replaced.
    """
    if _network_file(conn):
        conn.execute(f"PRAGMA cache_size=-{NETWORK_PAGE_CACHE_KIB}")


def _network_verdict(path: Path) -> bool | None:
    """The task store's ``detect_network_filesystem`` answer for *path*."""
    # Deferred, not circular: this leaf helper is imported by every WAL store and by
    # the session index's spawn child, which should not load the task store to start.
    from kiro_crew.taskq.store import detect_network_filesystem

    return detect_network_filesystem(path)


def _leave_wal(
    conn: Any,
    path: str,
    *,
    timeout_secs: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> str:
    """Move *conn*'s database from WAL to the rollback journal; return the mode kept.

    Leaving WAL needs every other connection to the file closed. A lock conflict is
    retried until *timeout_secs* have passed, then raised: a store must not serve a
    network file through WAL, so the open fails and the next one tries again.
    """
    try:
        mode = _switch(conn, "delete", timeout_secs=timeout_secs, clock=clock, sleep=sleep)
    except _errors("OperationalError"):
        logger.warning(
            "%s is on a network filesystem, where WAL can crash the process, and another "
            "connection holds it in WAL; it opens once that connection closes. Move "
            "KIROCREW_HOME to a local disk.",
            path,
        )
        raise
    logger.warning(
        "%s is on a network filesystem: journal_mode=%s instead of WAL, which needs "
        "local shared memory. Move KIROCREW_HOME to a local disk for the default.",
        path,
        mode,
    )
    return mode


def keep_wal_on_close(conn: Any) -> bool:
    """Stop *conn*'s close from checkpointing and deleting the ``-wal`` and ``-shm``.

    When the last connection a process holds on a WAL database closes, SQLite
    tries for an exclusive lock on the file. If it gets one, it checkpoints and
    deletes ``-wal`` and ``-shm``, on the belief that no other process uses them.
    That belief rests on POSIX record locks, and a process loses all of its locks
    on a file when it closes ANY descriptor of that file
    (https://www.sqlite.org/howtocorrupt.html, section 2.2). So a process that has
    lost its locks can still be writing through a ``-wal`` that another process's
    close just deleted. Its later commits land in an unlinked file that no other
    process can see, and the database splits.

    ``SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`` makes the close skip that step, so this
    connection never deletes the files another process may be writing through.
    Committed data is unaffected: the next opener reads the ``-wal`` as usual.
    Callers that want the ``-wal`` emptied on close run
    :func:`truncate_wal_before_close` first.

    Returns whether the option is set. A driver without ``Connection.setconfig``
    (``pysqlite3``, Python before 3.12) keeps SQLite's default and returns False;
    close such a connection with :func:`close_keeping_wal` instead.
    """
    setconfig = getattr(conn, "setconfig", None)
    option = getattr(_stdlib_sqlite3() or sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
    if setconfig is None or option is None:
        return False
    try:
        setconfig(option, True)
    except (*_errors("OperationalError"), *_errors("ProgrammingError")):
        return False
    return True


def truncate_wal_before_close(conn: Any) -> None:
    """Checkpoint *conn*'s database and empty its ``-wal`` in place. Never raises.

    For a connection set up by :func:`keep_wal_on_close`, whose own close does not
    checkpoint. A ``TRUNCATE`` checkpoint copies every committed page into the
    database and cuts the ``-wal`` to zero bytes without deleting it. It is
    coordinated through the ``-shm`` locks, so it is safe while another process
    has the database open: when a reader or writer is active it waits up to the
    connection's busy timeout and then gives up, leaving the ``-wal`` for whichever
    process closes last. An empty ``-wal`` carries nothing an opener could replay.
    """
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except Exception:  # best effort: the committed data is already safe in the -wal
        logger.debug("WAL checkpoint before close did not run", exc_info=True)


#: Tries, and the pause between them, before :func:`wal_truncated` reports failure.
WAL_TRUNCATE_ATTEMPTS = 3
WAL_TRUNCATE_RETRY_SECS = 0.05


def wal_truncated(conn: Any, *, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Truncate *conn*'s WAL, reporting whether it actually happened.

    For an erasure that must not leave deleted rows readable in the ``-wal``.
    ``PRAGMA wal_checkpoint(TRUNCATE)`` does NOT raise when it cannot proceed: it
    returns ``(busy, log_pages, checkpointed_pages)`` with ``busy=1``, so a caller
    that ignores the row reports an erasure it did not perform. A reader outliving
    ``busy_timeout`` is what makes it busy, so a few short retries clear the
    ordinary case without weakening the verdict. Errors propagate.
    """
    for attempt in range(WAL_TRUNCATE_ATTEMPTS):
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if row is None or int(row[0]) == 0:
            return True
        if attempt + 1 < WAL_TRUNCATE_ATTEMPTS:
            sleep(WAL_TRUNCATE_RETRY_SECS)
    return False


def wal_files_on_disk(db_path: str) -> tuple[tuple[int, int] | None, ...]:
    """``(st_dev, st_ino)`` of the ``-wal`` and ``-shm`` beside *db_path*, None when missing."""
    files: list[tuple[int, int] | None] = []
    for suffix in ("-wal", "-shm"):
        try:
            st = os.stat(f"{db_path}{suffix}")
        except FileNotFoundError:
            files.append(None)
            continue
        files.append((st.st_dev, st.st_ino))
    return tuple(files)


def wal_files_replaced(held: tuple[str, tuple[tuple[int, int] | None, ...]] | None) -> bool:
    """Whether the ``(path, wal_files_on_disk(path))`` a store recorded when it opened is
    stale: a file was already missing then, or the disk holds other files now."""
    return held is not None and (None in held[1] or wal_files_on_disk(held[0]) != held[1])


def close_keeping_wal(conn: Any) -> None:
    """Close *conn* so that its close cannot delete the ``-wal`` and ``-shm``.

    For a driver without ``Connection.setconfig``, where :func:`keep_wal_on_close`
    cannot set ``SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE``. The close only deletes the
    files after it takes an exclusive lock on the database. Two things stop that:

    1. A read-only connection to the same file, from the same SQLite library,
       reads once and is still open when *conn* closes. In WAL mode it keeps a
       shared lock, and SQLite refuses an exclusive lock while another connection
       in this process holds a shared one.
    2. That read-only connection closes last. Its descriptor is read-only, so
       its own exclusive lock request fails and its close deletes nothing.

    Committed data is unaffected, as with :func:`keep_wal_on_close`. Run
    :func:`truncate_wal_before_close` first to empty the ``-wal``. When the
    read-only connection cannot be opened, *conn* still closes, with SQLite's
    default behaviour. *conn* is always closed; an error from its close is raised.
    """
    std = _stdlib_sqlite3()
    driver = std if std is not None and isinstance(conn, std.Connection) else sqlite3
    holder = None
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        path = str(row[2]) if row is not None and row[2] else ""
        if path:
            holder = driver.connect(read_only_uri(Path(path)), uri=True)
            holder.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    except Exception:  # fall back to the default close; it never loses committed data
        logger.debug("read-only holder for the close did not open", exc_info=True)
        failed, holder = holder, None
        if failed is not None:
            with contextlib.suppress(Exception):
                failed.close()
    try:
        conn.close()
    finally:
        if holder is not None:
            holder.close()
