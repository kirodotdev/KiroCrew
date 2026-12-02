"""Repair stored memory rows that need no model, a few batches per idle repair visit.

Two passes, each resumable through one ``memory_meta`` row that holds its cursor:

* **Wrong-width vectors.** A vector whose byte length is not the store's width
  (``_embedding_dim`` float32 values) is skipped by every similarity scorer, and the
  backfill sweeps only refill NULL vectors, so it would stay forever. The pass sets
  it to NULL; the NULL-vector backfill then recomputes it. The pass runs once per
  vector space: a new space is already cleared whole by ``reconcile_embedding_space``.
* **Empty memories.** A live episode whose text is blank is forgotten through the
  store's own forget (``delete_episodic``), which writes the tombstone, the revision
  and the audit event a person's forget writes, and ``restore_episodic`` brings it
  back. A fact whose value the write gate refuses as empty, or a lesson with neither
  rule nor NOT-clause, has no restore path, so the same pass only counts it and
  lists its key. Nothing is hard-deleted. The pass runs once per store; the write
  gates already refuse new empty rows.

A third pass only records: :func:`record_duplicate_lessons` counts the exact
duplicate lessons a fold would merge and lists their keys, and merges nothing. It
pages and resumes the same way, from its own ``memory_meta`` row, and publishes the
count when a scan finishes.
``memory_stats`` reports all three (:func:`stats`).

Each batch reads at most :data:`BATCH_ROWS` live rows in identity order and commits
once; a visit runs at most :data:`BATCHES_PER_VISIT` batches and stops between
batches when *should_stop* answers True. The caller (the gateway's repair visit)
decides when the host is idle enough to run at all.
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger(__name__)

#: Rows one batch reads; one short transaction each.
BATCH_ROWS = 256
#: Batches one visit runs, so a visit reads at most 4,096 rows per pass.
BATCHES_PER_VISIT = 16
#: The ``source`` of a forget this module writes, in the revision and the audit event.
REPAIR_SOURCE = "memory_repair"

#: Most keys each record lists (duplicate lessons, empty facts, empty lessons).
DUPLICATE_IDS_KEPT = 50
#: How old the duplicate record may get before a visit counts again.
DUPLICATE_RECOUNT_SECS = 24 * 3600

_WIDTH_KEY = "memory_self_repair:vector_width"
_EMPTY_KEY = "memory_self_repair:empty_rows"
_DUPLICATE_KEY = "memory_self_repair:duplicate_lessons"
_DUPLICATE_SCAN_KEY = "memory_self_repair:duplicate_lessons_scan"
#: Bump when what counts as empty changes, so every store is read once more.
_EMPTY_RULES = "1"

# One batch: (store, kind index, identity to start after, the pass's saved state, which
# it may add to) -> (rows repaired, the last identity read, or None once the kind has
# no rows left).
_Batch = Callable[["VectorMemoryStore", int, str, dict], "tuple[int, str | None]"]


def _kinds(store: VectorMemoryStore) -> tuple[tuple[str, str, str, str], ...]:
    """(readable view, identity, writable relation, kind guard) per kind of row."""
    return (
        ("episodic_memories", "id", store._epi_rel, store._epi_guard),
        ("semantic_memory", "key", store._sem_rel, store._sem_guard),
    )


def _page(
    store: VectorMemoryStore, index: int, after: str, column: str, params: tuple = ()
) -> list:
    """One batch of live rows after *after*: (identity, *column*) in identity order."""
    view, identity, _, _ = _kinds(store)[index]
    return store._fetch_all_locked(
        f"SELECT {identity}, {column} FROM {view} "
        f"WHERE is_deleted = 0 AND {identity} > ? ORDER BY {identity} LIMIT ?",
        (*params, after, BATCH_ROWS),
    )


def _last(rows: list) -> str | None:
    return str(rows[-1][0]) if len(rows) == BATCH_ROWS else None


def _run(
    store: VectorMemoryStore,
    meta_key: str,
    tag: str,
    batch: _Batch,
    should_stop: Callable[[], bool],
) -> int:
    """Run up to one visit of batches from the stored cursor. Returns rows repaired."""
    try:
        state = json.loads(store._read_meta(meta_key) or "{}")
    except ValueError:
        state = {}
    if not isinstance(state, dict) or state.get("tag") != tag:
        state = {"tag": tag, "kind": 0, "after": "", "repaired": 0}
    kinds = len(_kinds(store))
    if state["kind"] >= kinds:
        return 0
    repaired = 0
    for _ in range(BATCHES_PER_VISIT):
        if state["kind"] >= kinds or should_stop():
            break
        count, last = batch(store, state["kind"], state["after"], state)
        repaired += count
        state["repaired"] += count
        if last is None:
            state["kind"], state["after"] = state["kind"] + 1, ""
        else:
            state["after"] = last
        store._write_meta(meta_key, json.dumps(state))
    if state["kind"] >= kinds:
        logger.info("Memory self-repair %s finished: %d rows", meta_key, state["repaired"])
    return repaired


def clear_wrong_width_vectors(
    store: VectorMemoryStore, space: str, dim: int, should_stop: Callable[[], bool]
) -> int:
    """Set live vectors whose length is not *dim* floats to NULL. Returns rows cleared.

    Call only when *space* is the store's recorded vector space and *dim* the width
    of the model that space names: every vector of that space has that width.
    """
    width = dim * 4

    def batch(
        store: VectorMemoryStore, index: int, after: str, state: dict
    ) -> tuple[int, str | None]:
        _, identity, relation, guard = _kinds(store)[index]
        cleared = 0
        with store._db_lock:
            rows = _page(
                store, index, after, "embedding IS NOT NULL AND length(embedding) != ?", (width,)
            )
            wrong = [row[0] for row in rows if row[1]]
            if wrong:
                marks = ",".join("?" * len(wrong))
                with store.db:
                    cleared = store.db.execute(
                        f"UPDATE {relation} SET embedding = NULL WHERE {identity} IN ({marks}) "
                        f"AND is_deleted = 0 AND length(embedding) != ?{guard}",
                        (*wrong, width),
                    ).rowcount
                # The resident scoring set of this kind holds the old vectors.
                if index == 0:
                    store._invalidate_episodic_scoring()
                else:
                    store._invalidate_semantic_scoring()
        return max(0, cleared), _last(rows)

    return _run(store, _WIDTH_KEY, f"{space}:{dim}", batch, should_stop)


def _empty_semantic(key: str, value_json: str | None) -> bool:
    # Imported here: both modules import the store facade.
    from kiro_crew.vector_memory_runtime.semantic import (
        _is_degenerate_value,
        _is_degenerate_value_json,
    )

    if value_json is None or _is_degenerate_value_json(value_json):
        return True
    if not key.startswith("lesson."):
        return False
    try:
        decoded = json.loads(value_json)
    except (ValueError, RecursionError):
        return False
    # A mapping lesson is empty only when both of its text fields are.
    return (
        isinstance(decoded, dict)
        and _is_degenerate_value(decoded.get("rule"))
        and _is_degenerate_value(decoded.get("negative"))
    )


def forget_empty_memories(store: VectorMemoryStore, should_stop: Callable[[], bool]) -> int:
    """Forget live episodes that hold no text; record empty facts and lessons.

    Returns episodes forgotten. A forgotten episode comes back through
    ``restore_episodic``. Facts and lessons have no such path, so an empty one is
    only counted, its key listed, and its row left as it is.
    """

    def batch(
        store: VectorMemoryStore, index: int, after: str, state: dict
    ) -> tuple[int, str | None]:
        rows = _page(store, index, after, "text" if index == 0 else "value_json")
        forgotten = 0
        for identity, body in rows:
            if index == 0:
                if not (body or "").strip():
                    forgotten += store.delete_episodic(identity, REPAIR_SOURCE)
            elif _empty_semantic(identity, body):
                kind = "lessons" if identity.startswith("lesson.") else "facts"
                record = state.setdefault(kind, {"count": 0, "ids": []})
                record["count"] += 1
                if len(record["ids"]) < DUPLICATE_IDS_KEPT:
                    record["ids"].append(identity)
        return forgotten, _last(rows)

    return _run(store, _EMPTY_KEY, _EMPTY_RULES, batch, should_stop)


def record_duplicate_lessons(store: VectorMemoryStore, should_stop: Callable[[], bool]) -> bool:
    """Count, over one or more visits, the live lessons a fold would merge. Changes none.

    Two lessons are one rule when they share a scope (``canonical_scope``) and their
    rule, split from its NOT-clause the way the lesson codec splits it
    (``_lesson_fields_for_row``), is equal under ``resolve_exact_rule``'s
    normalisation (stripped, ``lower()``). A lesson a person taught (``user_explicit``,
    the fold's predicate) is never counted: it is the one kept. Of the other copies
    the newest is kept unless a taught copy exists.

    A visit reads at most :data:`BATCHES_PER_VISIT` pages and saves its cursor and,
    per rule, only the copy kept so far; the count and the first
    :data:`DUPLICATE_IDS_KEPT` keys are published when a scan reaches the last
    lesson, and a new scan starts :data:`DUPLICATE_RECOUNT_SECS` after that. True
    when this visit published.
    """
    import hashlib

    from kiro_crew.project_scope import canonical_scope
    from kiro_crew.vector_memory_runtime import lessons as _lessons

    def read(key: str) -> dict:
        try:
            value = json.loads(store._read_meta(key) or "{}")
        except ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    scan = read(_DUPLICATE_SCAN_KEY)
    if "after" not in scan:
        recorded = read(_DUPLICATE_KEY).get("at", 0)
        if isinstance(recorded, (int, float)) and time.time() - recorded < DUPLICATE_RECOUNT_SECS:
            return False
        scan = {"after": "", "keepers": {}, "count": 0, "ids": []}
    keepers: dict[str, list] = scan["keepers"]
    for _ in range(BATCHES_PER_VISIT):
        if should_stop():
            break
        rows = store._fetch_all_locked(
            "SELECT key, value_json, source, updated_at FROM semantic_memory "
            "WHERE is_deleted = 0 AND key LIKE 'lesson.%' AND key > ? ORDER BY key LIMIT ?",
            (scan["after"], BATCH_ROWS),
        )
        for key, value_json, source, updated_at in rows:
            try:
                decoded = json.loads(value_json)
            except (TypeError, ValueError, RecursionError):
                continue
            if _lessons._lesson_scope_unusable(decoded):
                continue
            fields = _lessons._lesson_fields_for_row(decoded, key)
            if fields is None or not fields[0].strip():
                continue
            scope = canonical_scope(_lessons._lesson_scope(decoded))
            # A digest keeps the saved state free of lesson text.
            rule = json.dumps([scope, fields[0].strip().lower()])
            group = hashlib.sha256(rule.encode()).hexdigest()[:24]
            copy = [source == "user_explicit", str(updated_at or ""), key]
            kept = keepers.get(group)
            if kept is None:
                keepers[group] = copy
                continue
            # Taught first, then newest: the larger copy is the one a fold keeps.
            if copy > kept:
                keepers[group], copy = copy, kept
            if not copy[0]:
                scan["count"] += 1
                if len(scan["ids"]) < DUPLICATE_IDS_KEPT:
                    scan["ids"].append(copy[2])
        if len(rows) < BATCH_ROWS:
            store._write_meta(
                _DUPLICATE_KEY,
                json.dumps({"at": time.time(), "count": scan["count"], "ids": scan["ids"]}),
            )
            store._write_meta(_DUPLICATE_SCAN_KEY, "{}")
            logger.info(
                "Memory self-repair: %d duplicate lessons a fold would merge", scan["count"]
            )
            return True
        scan["after"] = rows[-1][0]
    # shortcut: the saved state holds one short entry per distinct rule read so far,
    # tens of bytes each; bound it if a store ever holds far more than thousands.
    store._write_meta(_DUPLICATE_SCAN_KEY, json.dumps(scan))
    return False


def stats(store: VectorMemoryStore) -> dict:
    """What the passes have done in *store*, for ``memory_stats``."""

    def read(key: str) -> dict:
        try:
            value = json.loads(store._read_meta(key) or "{}")
        except ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    duplicates, empty = read(_DUPLICATE_KEY), read(_EMPTY_KEY)
    facts, lessons = empty.get("facts", {}), empty.get("lessons", {})
    return {
        "vectors_cleared": read(_WIDTH_KEY).get("repaired", 0),
        "empty_forgotten": empty.get("repaired", 0),
        # Recorded only: facts and lessons have no restore path, so these stay live.
        "empty_facts": facts.get("count", 0),
        "empty_fact_ids": facts.get("ids", []),
        "empty_lessons": lessons.get("count", 0),
        "empty_lesson_ids": lessons.get("ids", []),
        "duplicate_lessons": duplicates.get("count", 0),
        "duplicate_lesson_ids": duplicates.get("ids", []),
    }


def repair_visit(store: VectorMemoryStore, should_stop: Callable[[], bool]) -> None:
    """Run the passes for one gateway repair visit. Builds and loads no model."""
    from kiro_crew.embeddings import (
        embedding_rebuild_generation,
        embedding_space_signature,
        peek_ready_shared_embedder,
    )
    from kiro_crew.memory_lesson_dedup import automatic_writes_off

    backend = peek_ready_shared_embedder()
    space = store.recorded_embedding_space()
    generation = embedding_rebuild_generation()
    # The width is known only while a ready model's space is the recorded one at the
    # store's width; any other state is the reconcile's, which clears vectors whole.
    if (
        backend is not None
        and space is not None
        and backend.dim == store._embedding_dim
        and space == embedding_space_signature(backend.model_id, backend.dim)
        and not (generation and store.recorded_rebuild_generation() != generation)
    ):
        clear_wrong_width_vectors(store, space, store._embedding_dim, should_stop)
    # Forgetting is an automatic write, so a memory switch that stops those stops it.
    if not automatic_writes_off():
        forget_empty_memories(store, should_stop)
    record_duplicate_lessons(store, should_stop)
