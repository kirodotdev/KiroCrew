"""Holding a vector store to the same lesson total that ``lessons.jsonl`` keeps.

A store keeps at most ``MAX_LESSONS_TOTAL`` active ``lesson.*`` rows. Past that it
evicts in the file store's order (``lesson_validation.lessons_to_evict``): past
findings, then unclassified rows, then standing rules, each oldest first by
``created_at``. ``admits`` answers, before a write, whether a new row would be the
first to go; ``hold`` evicts the excess after a write has landed. Each eviction is
a ``delete_semantic`` supersede, so it leaves a tombstone and an audit event. The
absent-only writer (``semantic.insert_if_absent``) refuses a new lesson at the total
on its own, so a merge never evicts anything.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING

from kiro_crew.lesson_validation import MAX_LESSONS_TOTAL, lessons_to_evict
from kiro_crew.vector_memory_runtime import lessons as _lessons

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger("kiro_crew.vector_memory")

#: The ``supersede_reason`` every eviction's audit event carries.
EVICTION_REASON = "lesson_total"

#: How many fresh reads ``hold`` makes when concurrent writers keep moving its rows.
_PASSES = 3


def _rows_oldest_first(store: VectorMemoryStore) -> list[dict]:
    # ``key`` breaks a ``created_at`` tie, so the order is total on a coarse clock.
    rows = store._fetch_all_locked(
        "SELECT key, value_json, created_at FROM semantic_memory "
        "WHERE is_deleted = 0 AND key LIKE 'lesson.%' ORDER BY created_at, key",
        scan="semantic",
    )
    return [dict(row) for row in rows]


def live_lesson_count(store: VectorMemoryStore) -> int:
    """The active ``lesson.*`` rows, counted now rather than through the count cache."""
    rows = store._fetch_all_locked(
        "SELECT COUNT(*) AS n FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
    )
    return int(rows[0]["n"]) if rows else 0


def _tier(row: dict) -> str:
    return _lessons._lesson_applies(_lessons._decoded_lesson_value(row))


def admits(
    store: VectorMemoryStore, key: str, applies: str | None, *, leaving: Collection[str] = ()
) -> bool:
    """Whether a new row *key* at tier *applies* would survive the lesson total.

    The new row is the newest of its class, as an appended ``lessons.jsonl`` line
    is. Rows in *leaving* are about to be superseded by this write and do not count.
    """
    if live_lesson_count(store) < MAX_LESSONS_TOTAL:
        return True
    tiers: list[str | None] = [
        _tier(row)
        for row in _rows_oldest_first(store)
        if row["key"] != key and row["key"] not in leaving
    ]
    tiers.append(applies)
    return len(tiers) - 1 not in lessons_to_evict(tiers, len(tiers) - MAX_LESSONS_TOTAL)


def hold(store: VectorMemoryStore, source: str, *, written: str, newest: bool) -> None:
    """Evict the lessons past the total after *written* landed.

    *newest* ranks *written* as the newest row whatever its stored ``created_at``
    says (a re-added rule keeps the stamp of its old tombstone) and keeps it out of
    the eviction, which ``admits`` already decided. An enrichment passes ``False``:
    the row keeps its place, as an enriched ``lessons.jsonl`` line does. A delete
    that loses its compare to a concurrent writer is retried on a fresh read, at
    most ``_PASSES`` times.

    shortcut: nothing serializes ``admits`` with this call, so two concurrent writes
    at the total can each be admitted and one can then evict the other's new row
    after it reported ``inserted``; a store-wide lesson write lock would close it.
    """
    evicted = 0
    total = 0
    for _ in range(_PASSES):
        if live_lesson_count(store) <= MAX_LESSONS_TOTAL:
            break
        rows = _rows_oldest_first(store)
        total = max(total, len(rows))
        over = len(rows) - MAX_LESSONS_TOTAL
        if newest:
            rows = [row for row in rows if row["key"] != written]
        missed = False
        for index in lessons_to_evict([_tier(row) for row in rows], over):
            row = rows[index]
            if store.delete_semantic(
                row["key"],
                source,
                expect_value_json=row["value_json"],
                # A row is never recorded as superseded by itself: when the written
                # row is the one to go, its tombstone is a plain forget.
                superseded_by=written if row["key"] != written else None,
                supersede_reason=EVICTION_REASON,
            ):
                evicted += 1
            else:
                missed = True
        if not missed:
            break
    if evicted:
        logger.warning(
            "Lesson total: evicted %d of %d lessons to hold %d (%s)",
            evicted,
            total,
            MAX_LESSONS_TOTAL,
            written,
        )
