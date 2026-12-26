"""The store's bookkeeping tables: record revisions, the audit trail and ``memory_meta``.

Both lineages carry these tables. Record revisions and eligibility (``_record_mutation``,
``with_record_metadata``, ``_ineligible_ids``, ``_eligible_rows``) keep
``memory_record_meta`` and ``memory_revisions`` in step with every write. ``_log_event``
appends to the ``memory_events`` audit trail; ``get_events``, ``rotate_events`` and
``get_rejection_stats`` read and bound it. ``_read_meta``, ``_write_meta`` and
``_write_meta_in_transaction`` read and upsert ``memory_meta``.

The functions are bound on ``VectorMemoryStore`` as the class attributes of the same name
and take the store as ``self``. Store fields read: ``_db_lock``, ``_sem_rel``,
``_sem_guard``, ``_epi_rel`` and ``_epi_guard``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew import memory_record_metadata as record_meta
from kiro_crew.vector_memory_runtime import count_cache as _count_cache

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

# The store's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.vector_memory")


_MAX_EVENTS = 10_000


def with_record_metadata(self: VectorMemoryStore, rows: list[dict]) -> list[dict]:
    """Attach the current revision to the trusted pre-extraction snapshot."""
    with self._db_lock:
        result = []
        for raw in rows:
            row = dict(raw)
            metadata = record_meta.get_record_metadata(self.db, f"key:{row['key']}")
            result.append(
                {
                    **row,
                    "record_revision": metadata.get("revision", 0),
                    "record_metadata": {
                        field: metadata[field]
                        for field in (
                            "category",
                            "subject",
                            "predicate",
                            "scope",
                            "valid_from",
                            "valid_until",
                        )
                        if metadata.get(field)
                    },
                }
            )
        return result


#: The ``memory_record_meta`` rows that can make a record ineligible; a record with
#: no such row is eligible at every instant. SQL over that table's columns.
MAY_BLOCK = "status != 'active' OR valid_from != '' OR valid_until != ''"


def _may_block_query(scope: str) -> str:
    """Select eligibility metadata under one caller-specific SQL *scope*."""
    return (
        "SELECT record_id, status, valid_from, valid_until "
        f"FROM memory_record_meta WHERE ({scope}) AND ({MAY_BLOCK})"
    )


def _ineligible_ids(
    self: VectorMemoryStore,
    record_ids: list[str] | None = None,
    written: dict[str, Any] | None = None,
    *,
    whole_population: str | None = None,
) -> set[str]:
    """Filter before rank/cap; validity is evaluated again on every recall. *written*
    dates the rows the caller holds (``memory_recall_filters.held_stamps``)."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _MAX_SQL_PARAMS = vm._MAX_SQL_PARAMS

    unique = [] if record_ids is None else list(dict.fromkeys(record_ids))
    if record_ids is None:
        rows = self._fetch_all_locked(_may_block_query("1"))
    elif whole_population is not None and len(unique) > _MAX_SQL_PARAMS:
        # A caller that already read a whole population too large for one keyed query
        # picks its ids from one cached MAY_BLOCK read. The kind scope keeps metadata
        # from another id space out while retaining every blocking row in this one.
        kinds = record_meta.kinds_in_record_id_space(whole_population)
        placeholders = ",".join("?" * len(kinds))

        def may_block_rows() -> dict[str, Any]:
            # Shared between callers: read only.
            return {
                row["record_id"]: row
                for row in self._fetch_all_locked(
                    _may_block_query(f"kind IN ({placeholders})"), kinds
                )
            }

        cache_key = f"may_block:{','.join(kinds)}"
        held = _count_cache.cached_count(self, cache_key, may_block_rows, single_flight=True)
        rows = [held[record_id] for record_id in unique if record_id in held]
    else:
        rows = []
        for start in range(0, len(unique), _MAX_SQL_PARAMS):
            chunk = unique[start : start + _MAX_SQL_PARAMS]
            placeholders = ",".join("?" * len(chunk))
            rows.extend(
                self._fetch_all_locked(
                    _may_block_query(f"record_id IN ({placeholders})"), tuple(chunk)
                )
            )
    # A timed recall leaves out what was written outside its filters here, so a search that
    # dates its rows drops it before its limit rather than after it. MAY_BLOCK keeps every
    # row with a valid_from, so these rows name each record that has one.
    outside = (
        recall_filters.written_outside(
            written, {row["record_id"] for row in rows if row["valid_from"]}
        )
        if written
        else set()
    )
    as_of = recall_filters.as_of_now()
    if as_of is not None:
        # A recall asked what was true at a past instant: judge each record's
        # window at that instant, so a fact whose window has since closed is found.
        stamp = as_of.isoformat()
        return outside | {
            row["record_id"] for row in rows if not record_meta.eligible(dict(row), now=stamp)
        }
    return outside | record_meta.ineligible_record_ids(rows)


def _eligible_rows(
    self: VectorMemoryStore, rows, kind: str, *, whole_population: bool = False
) -> list:
    # Only these candidate rows are ever tested against ``blocked``, so scope
    # the ineligibility lookup to their ids. Index-selected subsets then use the
    # record_id PRIMARY KEY; a caller that read a whole population explicitly
    # opts into picking from the cached MAY_BLOCK rows. ``identity in blocked``
    # is unchanged because ``blocked`` is restricted to ids drawn from these
    # same candidates.
    # A legacy row with no identity carries no metadata and cannot be
    # ranked: recall_evidence drops its non-string id and the payload
    # builder then reads row["id"]. Drop it here (both when blocked is
    # empty and when it is not) so it never reaches ranking; the row
    # stays visible in the read-only list and on disk, untouched.
    candidates = []
    for row in rows:
        identity = record_meta.record_identity_or_none(
            kind, row["id"] if kind == "episode" else row["key"]
        )
        if identity is not None:
            candidates.append((row, identity))
    identities = [identity for _, identity in candidates]
    written = recall_filters.held_stamps(kind, candidates)
    population = kind if whole_population else None
    # Inside one recall attempt on this store the lesson block and the lesson total ask
    # about the same identities, so the second ask reuses the first one's answer.
    answers = recall_filters.shared_eligibility(self)
    if answers is None:
        blocked = self._ineligible_ids(identities, written, whole_population=population)
    else:
        read_key = (
            recall_filters.timed_filters(),
            population,
            frozenset(identities),
        )
        if read_key not in answers:
            answers[read_key] = self._ineligible_ids(
                identities, written, whole_population=population
            )
        blocked = answers[read_key]
    return [row for row, identity in candidates if identity not in blocked]


def _record_mutation(
    self: VectorMemoryStore,
    kind: str,
    item_id: str,
    before: dict | None,
    source: str,
    *,
    metadata: dict | None = None,
    operation: str = "update",
    new_value: bool = False,
) -> dict:
    """Caller holds the lock and transaction; preserve canonical view shape."""
    with self._db_lock:
        relation = "episodic_memories" if kind == "episode" else "semantic_memory"
        column = "id" if kind == "episode" else "key"
        raw_id = item_id if kind == "episode" else item_id.removeprefix("key:")
        if metadata and metadata.get("status") in {"superseded", "expired", "forgotten"}:
            physical = self._epi_rel if kind == "episode" else self._sem_rel
            guard = self._epi_guard if kind == "episode" else self._sem_guard
            self.db.execute(
                f"UPDATE {physical} SET is_deleted=1 WHERE {column}=?{guard}", (raw_id,)
            )
        row = self.db.execute(f"SELECT * FROM {relation} WHERE {column}=?", (raw_id,)).fetchone()
        return record_meta.sync_record(
            self.db,
            kind=kind,
            record_id=item_id,
            before=before,
            after=dict(row) if row is not None else None,
            source=source,
            metadata=metadata,
            operation=operation,
            limit_v1_history=self.algorithm_version == "v1",
            new_value=new_value,
        )


def _log_event(
    self: VectorMemoryStore,
    event_type: str,
    memory_type: str,
    key: str,
    old_value: str | None,
    new_value: str | None,
    source: str,
    *,
    commit: bool = True,
) -> int | None:
    """Append to the audit trail; return the new row's id, or None when it was not written.

    ``commit=False`` is for a caller that holds its own write transaction (a
    copy job's group): the event then commits, or rolls back, with that write.
    If SQLite ended that transaction on the event's INSERT (a full disk, an I/O
    error), the caller's write is gone too, so the error is raised, not None.
    """

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _now_iso = vm._now_iso

    # Every write path funnels through here, from both locked and
    # unlocked callers, so serialize on the (reentrant) _db_lock: an
    # unsynchronized INSERT races a concurrent writer's implicit BEGIN.
    with self._db_lock:
        try:
            cursor = self.db.execute(
                "INSERT INTO memory_events (event_type, memory_type, memory_key, "
                "old_value, new_value, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event_type, memory_type, key, old_value, new_value, source, _now_iso()),
            )
            if commit:
                self.db.commit()
            return cursor.lastrowid
        except Exception:
            if not commit and not self.db.in_transaction:
                raise
            logger.debug("Failed to log memory event", exc_info=True)
            return None


def get_events(self: VectorMemoryStore, limit: int = 50, offset: int = 0) -> list[dict]:
    """Return recent memory events with pagination."""
    rows = self._fetch_all_locked(
        "SELECT * FROM memory_events ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [dict(r) for r in rows]


def rotate_events(self: VectorMemoryStore, max_rows: int = _MAX_EVENTS) -> int:
    """Delete oldest events if over limit. Returns count deleted."""
    with self._db_lock:
        count = self.db.execute("SELECT COUNT(*) FROM memory_events").fetchone()[0]
        if count <= max_rows:
            return 0
        to_delete = count - max_rows
        self.db.execute(
            "DELETE FROM memory_events WHERE id IN "
            "(SELECT id FROM memory_events ORDER BY id ASC LIMIT ?)",
            (to_delete,),
        )
        self.db.commit()
    return to_delete


def _read_meta(self: VectorMemoryStore, key: str) -> str | None:
    """Read a ``memory_meta`` value, or None when absent."""
    row = self._fetch_one_locked("SELECT value FROM memory_meta WHERE key = ?", (key,))
    return str(row["value"]) if row is not None else None


def _write_meta_in_transaction(self: VectorMemoryStore, key: str, value: str) -> None:
    """Write metadata under the caller's database lock and transaction."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _now_iso = vm._now_iso

    with self._db_lock:
        self.db.execute(
            "INSERT INTO memory_meta (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value, _now_iso()),
        )


def _write_meta(self: VectorMemoryStore, key: str, value: str) -> None:
    """Upsert a ``memory_meta`` value."""
    with self._db_lock:
        self._write_meta_in_transaction(key, value)
        self.db.commit()


def get_rejection_stats(self: VectorMemoryStore) -> dict[str, int]:
    """Return counts of write rejections by reason.

    ``injection_blocked`` is counted across BOTH semantic and episodic
    writes. The other codes
    stay semantic-scoped: ``conflict_skip`` is also emitted for episodic
    FAISS dedup, so counting episodic there would conflate benign
    deduplication with policy rejections. ``consolidation_value_size`` is
    written by the consolidation pass, not by ``validate_semantic``.
    """
    rows = self._fetch_all_locked(
        "SELECT event_type, COUNT(*) as count FROM memory_events "
        "WHERE event_type = 'injection_blocked' "
        "OR (memory_type = 'semantic' AND event_type IN "
        "('allowlist_reject', 'low_confidence', 'conflict_skip', 'value_empty', 'work_state', "
        "'consolidation_value_size')) "
        "GROUP BY event_type"
    )
    return {r["event_type"]: r["count"] for r in rows}
