"""Row counts a store reports, recounted only after a write that could change them.

``memory_stats``, ``count_lessons`` and ``has_any_decodable_lesson`` (the status paths
poll both) and ``embedding_repair_state`` each scanned the whole row table on every
call. :func:`cached_count` keeps each answer on the store with the change token it was
counted under and recounts only when the token moves. There is no time limit: an
unchanged token means an unchanged table. The fact identities every recall reads
(``semantic.fact_identities``) are kept the same way.

The token, read under ``_db_lock`` before the count it guards:

* ``_connection_generation``, which every swap or close of the store's connection moves,
  so no token taken on one connection can match another's (their counters both start
  at zero), and a count that ran across a swap is not stored;
* ``total_changes`` of the store's connection, which every INSERT, UPDATE and DELETE on
  it moves, whichever code path ran it, less the rows the recall's own access stamp
  changed (:func:`note_access_stamp`), which change no count;
* ``PRAGMA data_version``, which moves when any other connection commits to the file,
  in this process or another.

A plain read never waits for the writer lock (it runs on the store's reader pool), so
the token is read only when the lock is free right now and the thread runs no event
loop. Otherwise, while the store's connection has a transaction open (its rows are not
committed and may roll back), and on a library too old to report ``data_version``, the
store counts on every call, as before. A connection swap (``init`` again, or
``close``) also empties the cache, so a reopened or restored file counts afresh.

Store fields written: ``_count_cache`` and ``_count_cache_ignored``. Read: ``_db_lock``,
``_connection_generation`` and ``db``.
"""

from __future__ import annotations

from asyncio import events as asyncio_events
from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

T = TypeVar("T")


def _try_lock(store: VectorMemoryStore) -> bool:
    """Take the writer lock only if that costs no wait and blocks no event loop."""
    if asyncio_events._get_running_loop() is not None:
        return False
    return store._db_lock.acquire(blocking=False)


def _token(store: VectorMemoryStore) -> tuple[int, int, int] | None:
    """The change token; call holding ``_db_lock``."""
    if store.db.in_transaction:
        return None
    data_version = store._sqlite_data_version()
    if data_version is None:
        return None
    return (
        store._connection_generation,
        store.db.total_changes - store._count_cache_ignored,
        data_version,
    )


def cached_count(store: VectorMemoryStore, name: str, count: Callable[[], T]) -> T:
    """*count()*'s answer, reused while the store's change token stays the same.

    The count runs after the token is read and outside the lock, so it sees at least
    every write the token saw; a write that lands during it costs one more recount.
    """
    if not _try_lock(store):
        return count()
    try:
        token = _token(store)
        hit = store._count_cache.get(name)
        if token is not None and hit is not None and hit[0] == token:
            return hit[1]  # type: ignore[return-value]
    finally:
        store._db_lock.release()
    value = count()
    if token is not None and _try_lock(store):
        try:
            # A count that ran across a connection swap belongs to no live token.
            if store._connection_generation == token[0]:
                store._count_cache[name] = (token, value)
        finally:
            store._db_lock.release()
    return value


def note_access_stamp(store: VectorMemoryStore, changes_before: int) -> None:
    """Leave the rows an access stamp just changed out of the change token.

    Call holding ``_db_lock``, right after the stamp's commit, with ``total_changes``
    read under the same hold before the stamp ran: nothing else wrote in between, so
    the difference is the stamp's rows alone.
    """
    store._count_cache_ignored += store.db.total_changes - changes_before
