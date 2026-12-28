"""Insert a semantic value without replacing an existing one: ``insert_if_absent``.

The importers' and the owner copy's write path, split from ``semantic`` so
that module stays under its size target. Callers reach it as the store's
``set_semantic_if_absent``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from kiro_crew import memory_schema

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.vector_memory import VectorMemoryStore


def _find_tombstone(store: VectorMemoryStore, key: str) -> dict | None:
    """The forgotten row that holds *key* when a copy job's undo forgot it, or ``None``.

    Only those come back, and only while that forget is the key's last write
    (``memory_copy_job.UNDONE_TOMBSTONE``). A key the owner or an agent forgot stays
    forgotten, and the insert reports it ``existing``. The caller holds the
    (reentrant) lock already; taking it here keeps the statement lock-serialized.
    """
    # Provenance lives only on the crew lineage's writable relation, so a v1
    # store, which a copy never targets, has no tombstone an undo marked.
    if store._lineage != memory_schema.LINEAGE_CREW:
        return None
    from kiro_crew.memory_copy_job import UNDONE_TOMBSTONE

    with store._db_lock:
        marked = store.db.execute(
            f"SELECT 1 FROM {store._sem_rel} WHERE key = ?{store._sem_guard} "
            f"AND {UNDONE_TOMBSTONE}",
            (key,),
        ).fetchone()
        found = (
            store.db.execute(
                "SELECT * FROM semantic_memory WHERE key = ? AND is_deleted = 1", (key,)
            ).fetchone()
            if marked is not None
            else None
        )
    return dict(found) if found is not None else None


def _same(stored: str, value: object) -> bool:
    """Whether the stored value JSON holds *value* (key order and spacing aside).

    Compared as canonical JSON text, not with ``==``: Python counts ``True == 1``
    at any depth, and a target holding ``1`` where the copy has ``true`` keeps its own.
    """

    def canonical(item: object) -> str:
        return json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    try:
        return canonical(json.loads(stored)) == canonical(value)
    except (TypeError, ValueError):
        return False


def _forgotten(store: VectorMemoryStore, key: str) -> bool:
    with store._db_lock:
        return (
            store.db.execute(
                "SELECT 1 FROM semantic_memory WHERE key = ? AND is_deleted = 1", (key,)
            ).fetchone()
            is not None
        )


def insert_if_absent(
    store: VectorMemoryStore,
    key: str,
    value: object,
    confidence: float,
    source: str,
    *,
    facets: "memory_schema.MemoryFacets | None" = None,
    metadata: dict | None = None,
    before_commit: "Callable[[str], None] | None" = None,
    revive_forgotten: bool = False,
    after_commit: "list[Callable[[], None]] | None" = None,
) -> str:
    """Insert a semantic value without replacing a concurrent native write.

    With *revive_forgotten* (an owner's explicit copy), a key that a copy
    job's undo forgot is written again in place of its tombstone, and a key
    the store already holds is ``existing`` only with the same value: one it
    holds with another value, or forgot itself, is ``kept_own`` (the store
    keeps its own; nothing is written). Without it, both are ``existing``.

    *metadata* is a record-metadata patch written with the row (a copy carries
    its source's category and validity window this way). *before_commit* is
    called with the key inside the inserting transaction, before it commits.

    *after_commit* means the caller holds an open write transaction (a copy
    job's group, ``memory_copy_job``): the insert and its audit event run in
    their own SAVEPOINT inside it and never begin, commit or roll back the
    caller's transaction. Work that must follow the commit (a refusal's audit
    event, the scoring cache drop) is appended to the list for the caller to
    run once its transaction commits. Without it, nothing changes for other
    callers.
    """
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    grouped = after_commit is not None
    # Raw dump for the same reason as set_semantic: the gate must measure
    # the persisted bytes, not an ensure_ascii-escaped inflation.
    value_json = json.dumps(value, ensure_ascii=False)
    result = store.validate_semantic(key, value, confidence, source, value_json=value_json)
    if result is not None:
        code, reason = result
        if after_commit is not None:
            # The audit write commits, so it waits for the caller's transaction.
            after_commit.append(
                lambda: store.log_reject_event(code, key, value, source, value_json=value_json)
            )
        else:
            store.log_reject_event(code, key, value, source, value_json=value_json)
        return "rejected"
    with store._db_lock:
        existing = store.db.execute(
            "SELECT value_json FROM semantic_memory WHERE key = ? AND is_deleted = 0",
            (key,),
        ).fetchone()
        if existing is not None:
            return "existing" if not revive_forgotten or _same(existing[0], value) else "kept_own"
        tombstone = None
        if revive_forgotten and store._lineage == memory_schema.LINEAGE_CREW:
            tombstone = _find_tombstone(store, key)
            if tombstone is None and _forgotten(store, key):
                # The store's owner forgot this key: that is the store's own call.
                return "kept_own"
        now = vm._now_iso()

        def undo() -> None:
            with store._db_lock:
                if not grouped:
                    store.db.rollback()
                elif store.db.in_transaction:
                    store.db.execute("ROLLBACK TO memory_insert_if_absent")
                    store.db.execute("RELEASE memory_insert_if_absent")

        if grouped:
            store.db.execute("SAVEPOINT memory_insert_if_absent")
        try:
            if tombstone is not None:
                from kiro_crew.memory_copy_job import UNDONE_TOMBSTONE

                # Only a row that is still the tombstone an undo left is revived,
                # checked in the same statement: a writer that restored the key
                # since the check above keeps its value, and a forget made since
                # (it moves the revision) stays forgotten.
                revived = store.db.execute(
                    f"UPDATE {store._sem_rel} SET value_json = ?, text = ?, confidence = ?, "
                    "source = ?, updated_at = ?, is_deleted = 0, embedding = NULL "
                    f"WHERE key = ?{store._sem_guard} AND {UNDONE_TOMBSTONE}",
                    (value_json, value_json, confidence, source, now, key),
                )
                if revived.rowcount != 1:
                    undo()
                    return "existing"
            else:
                store.db.execute(
                    memory_schema.semantic_insert(store._lineage),
                    memory_schema.semantic_insert_params(
                        store._lineage, key, value_json, confidence, source, now
                    ),
                )
            if store._lineage == memory_schema.LINEAGE_CREW and facets is not None:
                store.db.execute(
                    memory_schema.FACET_STAMP_SQL,
                    memory_schema.facet_stamp_params(memory_schema.semantic_item_id(key), facets),
                )
            store._record_mutation(
                "directive" if key.startswith("lesson.") else "fact",
                key,
                tombstone,
                source,
                metadata=(
                    {**(metadata or {}), "source_ref": facets.derived_from}
                    if facets and facets.derived_from
                    else metadata
                ),
                operation="create",
            )
            if before_commit is not None:
                before_commit(key)
            if after_commit is not None:
                # The audit event commits with the caller's transaction, or not at all.
                store._log_event("create", "semantic", key, None, value_json, source, commit=False)
                store.db.execute("RELEASE memory_insert_if_absent")
                after_commit.append(lambda: store._invalidate_semantic_scoring(key))
            else:
                store.db.commit()
                store._invalidate_semantic_scoring(key)
        except vm.sqlite3.IntegrityError:
            undo()
            return "existing"
        except Exception:
            # Both versions write audit metadata in this transaction. A
            # failed stamp must not leak an INSERT into the next operation.
            undo()
            raise
    if after_commit is None:
        store._log_event("create", "semantic", key, None, value_json, source)
    return "imported"
