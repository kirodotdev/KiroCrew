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

The fact rows V2 recall scores (``recall_rows.fact_rows``) are kept under a token that
also leaves out the rows a lesson tier change wrote (:func:`note_fact_neutral_write`):
such a write touches no fact row, so a run of re-tiers does not make every concurrent
recall read every fact again. That fill is single-flight: a recall that misses while
another fill for the same token is running waits for it and shares its rows rather than
reading every fact itself, so a burst of recalls on a cold token does one full read.

A plain read never waits for the writer lock (it runs on the store's reader pool), so
outside a single-flight fill the token is read only when the lock is free right now and
the thread runs no event loop. Otherwise, while the store's connection has a transaction open (its rows are not
committed and may roll back), and on a library too old to report ``data_version``, the
store counts on every call, as before. A connection swap (``init`` again, or
``close``) also empties the cache, so a reopened or restored file counts afresh.

A single-flight caller reads the token by waiting for the lock, so a writer holding
it delays the read instead of sending the caller to a full read of its own. It waits
only off an event loop and when its thread does not already hold the lock; otherwise it
takes the non-blocking path above.

Store fields written: ``_count_cache``, ``_count_cache_ignored``,
``_fact_rows_ignored`` and ``_count_cache_fills`` (under ``_count_cache_fill_guard``).
Read: ``_db_lock``, ``_connection_generation`` and ``db``.
"""

from __future__ import annotations

import threading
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


class _Fill:
    """One running single-flight fill, which callers on the same token wait for."""

    __slots__ = ("token", "done", "value", "ok")

    def __init__(self, token: tuple[int, int, int]) -> None:
        self.token = token
        self.done = threading.Event()
        self.value: object = None
        self.ok = False

    def wait(self) -> bool:
        """Block until the fill ends; whether it produced a value to share."""
        self.done.wait()
        return self.ok


def _may_wait(store: VectorMemoryStore) -> bool:
    """Whether this thread can wait for the lock or a fill without blocking a loop or itself."""
    return (
        asyncio_events._get_running_loop() is None and not store._db_lock.held_by_current_thread()
    )


def _token(store: VectorMemoryStore, *, facts: bool = False) -> tuple[int, int, int] | None:
    """The change token; call holding ``_db_lock``. *facts* leaves out fact-neutral writes."""
    if store.db.in_transaction:
        return None
    data_version = store._sqlite_data_version()
    if data_version is None:
        return None
    return (
        store._connection_generation,
        store.db.total_changes
        - store._count_cache_ignored
        - (store._fact_rows_ignored if facts else 0),
        data_version,
    )


def cached_count(
    store: VectorMemoryStore,
    name: str,
    count: Callable[[], T],
    *,
    keep: Callable[[T], bool] | None = None,
    facts: bool = False,
    single_flight: bool = False,
) -> T:
    """*count()*'s answer, reused while the store's change token stays the same.

    The count runs after the token is read and outside the lock, so it sees at least
    every write the token saw; a write that lands during it costs one more recount.
    *keep*, when given, decides whether an answer is retained at all: one it refuses
    is returned, not kept, and drops the answer held under *name*. *facts* keys the
    answer on the fact-row token, for a value derived from fact rows alone.
    *single_flight* makes a caller that misses while a fill for the same token is
    running wait for that fill and return its answer instead of counting again.
    """
    waits = single_flight and _may_wait(store)
    if waits:
        store._db_lock.acquire()
    elif not _try_lock(store):
        return count()
    try:
        token = _token(store, facts=facts)
        hit = store._count_cache.get(name)
        if token is not None and hit is not None and hit[0] == token:
            return hit[1]  # type: ignore[return-value]
    finally:
        store._db_lock.release()
    if not waits or token is None:
        return _fill(store, name, count, keep, token, waits=False, facts=facts)
    with store._count_cache_fill_guard:
        running = store._count_cache_fills.get(name)
        if running is None or running.token != token:
            running = None
            mine = store._count_cache_fills[name] = _Fill(token)
    if running is not None:
        if running.wait():
            return running.value  # type: ignore[return-value]
        return _fill(store, name, count, keep, token, waits=True, facts=facts)
    try:
        value = count()
        mine.value, mine.ok = value, True
    finally:
        # Waiters take the answer before this caller waits for the lock to store it.
        mine.done.set()
        with store._count_cache_fill_guard:
            if store._count_cache_fills.get(name) is mine:
                del store._count_cache_fills[name]
    _keep(store, name, value, keep, token, waits=True, facts=facts)
    return value


def _fill(
    store: VectorMemoryStore,
    name: str,
    count: Callable[[], T],
    keep: Callable[[T], bool] | None,
    token: tuple[int, int, int] | None,
    *,
    waits: bool,
    facts: bool,
) -> T:
    """Run *count()* and keep its answer under *token* when *keep* allows it."""
    value = count()
    _keep(store, name, value, keep, token, waits=waits, facts=facts)
    return value


def _keep(
    store: VectorMemoryStore,
    name: str,
    value: T,
    keep: Callable[[T], bool] | None,
    token: tuple[int, int, int] | None,
    *,
    waits: bool,
    facts: bool,
) -> None:
    """Hold *value* under *token* when *keep* allows it; *waits* waits for the lock.

    Both outcomes compare against the token live now, so a caller that finishes
    late never drops or replaces an answer another caller kept for a newer token.
    """
    refused = keep is not None and not keep(value)
    if (refused or token is not None) and _lock(store, waits=waits):
        try:
            if store._db is None:
                return  # closed during the count, and close() emptied the cache
            live = _token(store, facts=facts)
            if refused:
                # A refused answer must not leave an older one held that no token can match.
                held = store._count_cache.get(name)
                if held is not None and held[0] != live:
                    del store._count_cache[name]
            elif live == token:
                # A write or connection swap during the count leaves it under no live token.
                store._count_cache[name] = (token, value)
        finally:
            store._db_lock.release()


def _lock(store: VectorMemoryStore, *, waits: bool) -> bool:
    if waits:
        return store._db_lock.acquire()
    return _try_lock(store)


def note_fact_neutral_write(store: VectorMemoryStore, changes_before: int) -> None:
    """Leave the rows a write that changed no fact row made out of the fact-row token.

    Same contract as :func:`note_access_stamp`: call holding ``_db_lock`` across the
    write and its commit, with ``total_changes`` read under that hold before it ran.
    """
    store._fact_rows_ignored += store.db.total_changes - changes_before


def note_access_stamp(store: VectorMemoryStore, changes_before: int) -> None:
    """Leave the rows an access stamp just changed out of the change token.

    Call holding ``_db_lock``, right after the stamp's commit, with ``total_changes``
    read under the same hold before the stamp ran: nothing else wrote in between, so
    the difference is the stamp's rows alone.
    """
    store._count_cache_ignored += store.db.total_changes - changes_before
