"""When recall last used each V2 memory, and how many times: the ``memory_usage`` table.

A V2 member store keeps recall use in a side table of its own, never on
``memory_items``. Rewriting a memory row for a use would copy its vector's
overflow pages into the WAL and fire the change-noting triggers that track real
edits, for a value no ranker reads. Recall itself writes nothing: the ids it
returned are buffered in the gateway (``recall_pool._queue_touches``) and
:func:`record` writes each buffered batch in one transaction.

A read records a use only inside :func:`collect`, opened by the caller that knows
whose session the read serves. The read only notes its ids there (:func:`note`);
the caller hands them to the buffer with :func:`keep`, which drops them for an
incognito or temporary session, the same rule the injection receipts follow. A
read outside any collection (a dashboard preview, an export) records nothing, and
nothing from a private session ever reaches the shared buffer.

``ident`` is ``memory_items.id``: an episode's uuid, or ``key:<key>`` for a fact,
preference or lesson (``memory_schema.semantic_item_id``). ``uses`` counts the
times recall returned the row; ``last_used_at`` is the time of the batch that
last carried it. The table is derived: it enters no score, decay or eviction,
and losing it loses only these readings.

Member databases are opened without migration, so the table is not part of the
provisioned schema. :func:`record` creates it on its first write, and every
reader treats a file without it as one with no readings.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

TABLE: Final = "memory_usage"

#: ``id(store) -> (store, ids with repeats)`` noted by the reads of one collection.
Uses = dict[int, tuple[Any, Counter[str]]]

_SINK: ContextVar[Uses | None] = ContextVar("memory_usage_sink", default=None)
#: Set inside :func:`untracked`: the reads there record no use on any store.
_UNTRACKED: ContextVar[bool] = ContextVar("memory_usage_untracked", default=False)

# A rowid table on purpose: ``snapshot_redact`` cannot prove a WITHOUT ROWID table
# clean and would drop the whole database from an outbound copy.
_SCHEMA_SQL: Final = (
    "CREATE TABLE IF NOT EXISTS memory_usage ("
    "ident TEXT PRIMARY KEY, last_used_at TEXT NOT NULL, uses INTEGER NOT NULL)"
)

_UPSERT_SQL: Final = (
    "INSERT INTO memory_usage (ident, last_used_at, uses) VALUES (?, ?, ?) "
    "ON CONFLICT(ident) DO UPDATE SET "
    "last_used_at = excluded.last_used_at, uses = memory_usage.uses + excluded.uses"
)


def _exists(db) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)).fetchone()
        is not None
    )


def record(store: VectorMemoryStore, counts: Mapping[str, int]) -> None:
    """Add *counts* (``ident -> times returned``) to the table, in one transaction."""
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    rows = [(ident, n) for ident, n in counts.items() if ident and n > 0]
    if not rows:
        return
    stamp = vm._now_iso()
    with store._db_lock:
        db = store.db
        if not _exists(db):
            db.execute(_SCHEMA_SQL)
        db.executemany(_UPSERT_SQL, [(ident, stamp, n) for ident, n in rows])
        db.commit()


def read(store: VectorMemoryStore, idents: Iterable[str]) -> dict[str, tuple[str, int]]:
    """``ident -> (last_used_at, uses)`` for the *idents* that have a reading."""
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    wanted = list(dict.fromkeys(i for i in idents if i))
    out: dict[str, tuple[str, int]] = {}
    if not wanted:
        return out
    with store._db_lock:
        if not _exists(store.db):
            return out
        for start in range(0, len(wanted), vm._MAX_SQL_PARAMS):
            chunk = wanted[start : start + vm._MAX_SQL_PARAMS]
            marks = ",".join("?" * len(chunk))
            for ident, last_used_at, uses in store.db.execute(
                f"SELECT ident, last_used_at, uses FROM memory_usage WHERE ident IN ({marks})",
                chunk,
            ).fetchall():
                out[str(ident)] = (str(last_used_at), int(uses))
    return out


def note_lessons(store: VectorMemoryStore, entries: Iterable[tuple[object, str]]) -> None:
    """Record the lessons a rendered block carried, on a V2 store. ``(row, text)`` pairs."""
    from kiro_crew import memory_schema

    if store.algorithm_version != "v2":
        return
    keys = [row.get("key") for row, _ in entries if isinstance(row, dict)]
    store._touch_last_accessed([memory_schema.semantic_item_id(k) for k in keys if k])


@contextmanager
def collect() -> Iterator[Uses]:
    """Gather the uses the reads in this block note; read the mapping after it exits."""
    sink: Uses = {}
    token = _SINK.set(sink)
    try:
        yield sink
    finally:
        _SINK.reset(token)


@contextmanager
def untracked() -> Iterator[None]:
    """Record no use for the reads in this block: neither a V1 episode's
    ``last_accessed_at`` nor a V2 note. For a read that is not the agent using a
    memory (an app's Crew API recall). Work handed to a pool from inside the block
    carries it only when the pool copies the caller's context at submit."""
    token = _UNTRACKED.set(True)
    try:
        yield
    finally:
        _UNTRACKED.reset(token)


def is_untracked() -> bool:
    """Whether the current context is inside :func:`untracked`."""
    return _UNTRACKED.get()


def note(store: Any, ids: Iterable[str]) -> None:
    """Note that a read of *store* returned *ids*; a no-op outside :func:`collect`."""
    sink = _SINK.get()
    if sink is None:
        return
    sink.setdefault(id(store), (store, Counter()))[1].update(i for i in ids if i)


def replay(uses: Uses) -> None:
    """Add *uses* gathered elsewhere (an early read) to the current collection."""
    for store, counts in uses.values():
        note(store, counts.elements())


def keep(uses: Uses, memory_mode: object) -> None:
    """Hand *uses* to the gateway's buffer, unless *memory_mode* is a private session."""
    from kiro_crew import injection_receipts, recall_pool

    if not uses or not injection_receipts.records_session(memory_mode):
        return
    for store, counts in uses.values():
        if counts:
            recall_pool._queue_touches(store, counts)
