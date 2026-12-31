"""Build a transcript's index rows without its lock, then write them under it.

The search index worker builds two kinds of rows from a transcript: the keyword
index (``SessionCatalogProjection.index_session``) and the semantic chunk rows
(``history_vectors_index.chunk_session``). Both read every message of the chat,
rotated archive segments included, and derive the rows from it. On a long chat
that is seconds of work: about 21 s for an 80 MB chat in a single-process
measurement. Done under the transcript lock, it made every writer of that chat
wait (a turn marker, the dashboard's periodic save), and a writer in another
process gives up after ``_FLOCK_ACQUIRE_TIMEOUT_S``.

So the read and the derivation run with no lock held, and the lock is taken for
the write alone, after a check that the chat's files are still the ones read.
Anything that changes what a row may describe changes those files: an append, a
rewrite, a rotation, a delete, a retention purge of a segment, a chat moved to
the trash, a privacy edit (the mode lives on the metadata line). When they moved,
nothing is written and the next pass reads the chat again, so no row is lost,
doubled or written from text that is gone. The write itself runs under the lock
exactly as before, so a delete still drops what it wrote.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.history_index import PreparedRow, prepare_row
from kiro_crew.history_locks import HistoryLockTimeout

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_search import SessionCatalogProjection

#: What the rows were read from: the live file's stat, then each archive
#: segment's name and stat. ``None`` when the live file does not exist.
FilesState = tuple[tuple[int, ...], tuple[tuple[str, int, int, int, int], ...]]


def _stamp(st: os.stat_result) -> tuple[int, ...]:
    # ctime as well as mtime: a rewrite that restores the old mtime (a metadata
    # line edit does) still moves ctime.
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def files_state(log: ConversationLog, key: str) -> FilesState | None:
    """The state of *key*'s live file and archive segments, or ``None`` when it is gone.

    Raises ``OSError`` when the archive folder cannot be listed or a segment
    cannot be stat'ed, as the read the rows come from would.
    """
    try:
        live = log._path(key).stat()
    except FileNotFoundError:
        return None
    segments = tuple(
        (p.name, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        for p in rotated_segment_paths(log._dir, key)
        for st in (p.stat(),)
    )
    return (_stamp(live), segments)


#: Whether the rows are read without the lock (see :func:`read_hold`).
_READ_UNLOCKED = platform_compat.IS_POSIX


def read_hold(log: ConversationLog, key: str) -> contextlib.AbstractContextManager[None]:
    """What to hold while the rows are read: nothing on POSIX, the lock on Windows.

    Windows refuses to delete or replace a file another handle has open, and a
    long chat's read keeps its files open for seconds, so there the read stays
    under the lock and a delete or rotation waits for it as before.
    """
    return contextlib.nullcontext() if _READ_UNLOCKED else log._locked(key)


def write_unless_moved(
    log: ConversationLog, key: str, before: FilesState, write: Callable[[], object]
) -> bool:
    """Run *write* under *key*'s lock if its files are still *before*; ``True`` when it ran.

    ``False`` means nothing was written: the files moved since they were read, or
    the lock could not be taken within its bound. The caller's next pass reads
    the chat again.
    """
    try:
        with log._locked(key):
            if files_state(log, key) != before:
                return False
            write()
    except (HistoryLockTimeout, OSError):
        return False
    return True


def index_session(projection: SessionCatalogProjection, key: str) -> bool:
    """Index *key*'s current text, returning ``True`` when a row was written.

    The read and the derivation of the row take no lock: on a long chat they
    take seconds, and every writer of the chat would wait. The row is written
    under the lock, and only when the chat's files are still the ones the text
    was read from (:func:`~kiro_crew.history_index_hold.write_unless_moved`),
    so a delete or a retention purge landing mid-read writes no row, and one
    landing later drops the row it finds, as before. The row records the stat
    taken before the read, the revision its text came from. ``False`` (moved,
    gone, unreadable, lock busy past its bound) keeps the backfill's
    "remaining" count honest; the next pass picks the chat up.
    """
    index = projection.search_index
    if not index.available:
        return False
    try:
        before = files_state(projection._log, key)
        if before is None:
            # The file is gone; make sure no row keeps claiming it.
            index.drop([key])
            return False
        with read_hold(projection._log, key):
            texts = list(projection._log._iter_message_texts(key))
    except (HistoryLockTimeout, OSError):
        return False
    dev, ino, size, mtime_ns, _ctime_ns = before[0]
    try:
        prepared: PreparedRow | None = prepare_row(texts)
    except Exception:  # noqa: BLE001 - sync derives it again and reports the failure
        prepared = None
    # Removing the old document is as slow as inserting the new one on a long
    # chat, and removing a derived row is always safe, so it happens here,
    # without the lock. Until the insert lands no row vouches for the chat and
    # search scans its file instead; if the insert never lands (moved, a crash)
    # the next pass finds the chat unindexed and writes it.
    if not index.drop([key], erase=False):
        return False
    return write_unless_moved(
        projection._log,
        key,
        before,
        lambda: index.sync(
            key,
            mtime_ns=mtime_ns,
            size=size,
            dev=dev,
            ino=ino,
            texts=texts,
            prepared=prepared,
        ),
    )
