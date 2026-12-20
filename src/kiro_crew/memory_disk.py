"""Keep memory's disk use to what a person can still read or restore.

Two kinds of bytes grow with nothing reading them. A deleted (tombstoned) row keeps its
vector, about 4 KiB at 1024 dimensions, although no recall, dedup or index reads the
vector of a deleted row; and every V1 backup but the newest sits as a full plain
database that only a restore ever opens. The daily backup pass calls
:func:`reclaim_all_stores` after it copies, which clears the first and compresses the
second. It deletes no row, no tombstone, no event and no backup.

A tombstone keeps its id and text, so restoring it still works: the row comes back
with no vector and the embedding repair loop gives it one, as it does for any row
written without one.

The purge writes through its own connection, as the CLI and a second gateway do; the
change-log triggers record it, so an open store's index and caches see the change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from kiro_crew import member_memory_backup, memory_backup, memory_schema, sqlite_wal
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_paths import database_writer
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, named_store_of_db

logger = logging.getLogger(__name__)

#: Rows cleared per transaction. Each row writes two change-log rows, so a batch stays
#: far inside the log's bound and holds the write lock for milliseconds.
PURGE_BATCH = 256
_BUSY_TIMEOUT_SECS = 5.0


def _purge_targets(lineage: str) -> list[tuple[str, str]]:
    """``(relation, extra WHERE clause)`` pairs whose leading index covers ``is_deleted``.

    A crew file keeps every kind in ``memory_items``, indexed on ``(kind, is_deleted)``,
    so each kind is its own range; a V1 file has one table per kind, each indexed on
    ``is_deleted``.
    """
    if lineage == memory_schema.LINEAGE_CREW:
        kinds = (memory_schema.KIND_DIRECTIVE, memory_schema.KIND_FACT, memory_schema.KIND_EPISODE)
        return [("memory_items", f"kind = '{kind}' AND ") for kind in kinds]
    return [("semantic_memory", ""), ("episodic_memories", "")]


@database_writer
def purge_tombstone_vectors(
    db_path: Path,
    *,
    batch: int = PURGE_BATCH,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """Set ``embedding`` to NULL on *db_path*'s deleted rows. Returns rows cleared.

    Walks each relation by rowid in batches of *batch*, one transaction each, so a long
    backlog never holds the write lock and a row already cleared is not read twice in a
    pass. ``is_deleted = 1`` is re-tested inside the UPDATE, so a row restored between
    the read and the write keeps its vector. ``secure_delete`` zeroes the freed pages,
    so the bytes leave the file and the next backup compresses them away.
    """
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return 0
    lock_fd = None
    if member_memory_backup.is_member_store(db_path):
        lock_fd = member_memory_backup.acquire_store_use_lock(db_path)
    try:
        db = sqlite3.connect(str(db_path), timeout=_BUSY_TIMEOUT_SECS)
        try:
            # The gateway may hold this file open: this close must not delete its -wal.
            sqlite_wal.keep_wal_on_close(db)
            db.execute("PRAGMA secure_delete = ON")
            lineage = memory_schema.detect_lineage(db)
            if lineage is None:
                return 0
            cleared = 0
            for relation, scope in _purge_targets(lineage):
                after = 0
                while not (should_stop is not None and should_stop()):
                    rowids = [
                        row[0]
                        for row in db.execute(
                            f"SELECT rowid FROM {relation} WHERE {scope}is_deleted = 1 "
                            "AND rowid > ? AND embedding IS NOT NULL ORDER BY rowid LIMIT ?",
                            (after, batch),
                        )
                    ]
                    if not rowids:
                        break
                    marks = ",".join("?" * len(rowids))
                    with db:
                        cleared += db.execute(
                            f"UPDATE {relation} SET embedding = NULL "
                            f"WHERE rowid IN ({marks}) AND is_deleted = 1",
                            rowids,
                        ).rowcount
                    after = rowids[-1]
            return cleared
        finally:
            sqlite_wal.close_keeping_wal(db)
    finally:
        member_memory_backup.release_store_use_lock(lock_fd)


def reclaim_all_stores(*, should_stop: Callable[[], bool] | None = None) -> dict[str, int]:
    """Purge tombstone vectors and compress old backups on every active store.

    The stores the backup pass visits, in its order. FAIL SOFT PER STORE: one store
    that cannot be opened costs only its own reclaim. A store whose memory a provider
    replaces is left exactly as it is, like every other upkeep.
    """
    from kiro_crew.memory_provider.resolver import builtin_background_allowed
    from kiro_crew.memory_startup import require_memory_prepared, require_memory_ready

    require_memory_prepared()
    result = {"vectors_cleared": 0, "backup_bytes_saved": 0, "failed": 0}
    for path in memory_backup._stores_to_back_up():
        if should_stop is not None and should_stop():
            break
        name = named_store_of_db(path) or DEFAULT_MEMORY_STORE
        try:
            require_memory_ready(named_store_of_db(path))
            if not builtin_background_allowed(name):
                continue
            result["vectors_cleared"] += purge_tombstone_vectors(path, should_stop=should_stop)
            result["backup_bytes_saved"] += memory_backup.compress_old_backups(
                path, should_stop=should_stop
            )
        except Exception:
            result["failed"] += 1
            logger.warning("memory disk reclaim failed for %s", path, exc_info=True)
    return result
