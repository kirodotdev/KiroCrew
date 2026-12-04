"""Holding a vector store to the same lesson total that ``lessons.jsonl`` keeps.

A store keeps at most ``MAX_LESSONS_TOTAL`` active ``lesson.*`` rows. Past that it
evicts in the file store's order (``lesson_validation.lessons_to_evict``): past
findings, then unclassified rows, then standing rules, each oldest first by
``created_at``. ``admits`` answers, before a write, whether a new row would be the
first to go; ``hold`` evicts the excess after a write has landed. Each eviction is
a ``delete_semantic`` supersede, so it leaves a tombstone and an audit event. The
absent-only writer (``semantic.insert_if_absent``) refuses a new automated lesson at
the total on its own, so a merge never evicts anything.

Two limits keep eviction from taking what a person kept:

* A row the owner wrote, seeded, migrated or imported (``PROTECTED_SOURCES``, or a
  row whose writer is unknown) is never evicted. A write that finds no row it may evict lands anyway,
  so a store holding only such rows passes the total, and ``hold`` logs it.
* One write evicts at most as many rows as it adds. A store already past the total
  (one written before the total applied) is held where it is, never trimmed in bulk;
  its owner removes rows the usual way.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING

from kiro_crew.lesson_validation import MAX_LESSONS_TOTAL, lessons_to_evict
from kiro_crew.vector_memory_runtime import lessons as _lessons

if TYPE_CHECKING:
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger("kiro_crew.vector_memory")

#: The ``supersede_reason`` every eviction's audit event carries.
EVICTION_REASON = "lesson_total"

#: The writers whose lessons eviction never removes: a person (``learn_add``, the
#: Memory tab, the CLI), the owner's seed of a Bot, a lesson migrated from
#: ``lessons.jsonl`` (which records no writer) and the onboarding import of the
#: operator's own instruction files. A row whose writer is unknown is protected too,
#: as the contradiction sweep treats it.
PROTECTED_SOURCES = frozenset({"user_explicit", "user_seed", "migration", "import"})

#: The owner's own writes, which land even at the total: a person's lesson and a
#: Bot seed. A migration or an import is protected once stored, but a merge of one
#: still stops at the total (``semantic.insert_if_absent``).
OWNER_SOURCES = frozenset({"user_explicit", "user_seed"})

#: The active lesson rows; ``semantic_memory`` is a view in the crew lineage.
_ACTIVE = "FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"

#: Appended to a tombstone UPDATE: it applies only to a row an automated writer
#: wrote, and only while the store holds more than ``?`` lessons, both decided
#: inside that statement so a concurrent re-save or eviction cannot slip between.
OVER_TOTAL_GUARD = (
    " AND source IS NOT NULL AND source != ''"
    f" AND source NOT IN ({', '.join(repr(name) for name in sorted(PROTECTED_SOURCES))})"
    f" AND (SELECT COUNT(*) {_ACTIVE}) > ?"
)

#: How many fresh reads ``hold`` makes when concurrent writers keep moving its rows.
_PASSES = 3


def is_protected(source: object) -> bool:
    """Whether a lesson written by *source* is one eviction never removes."""
    return not isinstance(source, str) or not source or source in PROTECTED_SOURCES


def _rows_oldest_first(store: VectorMemoryStore) -> list[dict]:
    # ``key`` breaks a ``created_at`` tie, so the order is total on a coarse clock.
    rows = store._fetch_all_locked(
        f"SELECT key, value_json, source, created_at {_ACTIVE} ORDER BY created_at, key",
        scan="semantic",
    )
    return [dict(row) for row in rows]


def live_lesson_count(store: VectorMemoryStore) -> int:
    """The active ``lesson.*`` rows, counted now rather than through the count cache."""
    rows = store._fetch_all_locked(f"SELECT COUNT(*) AS n {_ACTIVE}")
    return int(rows[0]["n"]) if rows else 0


def is_full(db: sqlite3.Connection) -> bool:
    """Whether connection *db* sees the total already held; the caller holds its lock."""
    return int(db.execute(f"SELECT COUNT(*) {_ACTIVE}").fetchone()[0]) >= MAX_LESSONS_TOTAL


def _tier(row: dict) -> str:
    return _lessons._lesson_applies(_lessons._decoded_lesson_value(row))


def _survives(
    rows: list[dict],
    key: str,
    applies: str | None,
    leaving: Collection[str],
    kept: Collection[str],
    budget: int,
) -> bool:
    staying = [row for row in rows if row["key"] != key and row["key"] not in leaving]
    over = min(len(staying) + 1 - MAX_LESSONS_TOTAL, budget)
    tiers: list[str | None] = [
        _tier(row) for row in staying if not is_protected(row["source"]) and row["key"] not in kept
    ]
    # Only rows ``hold`` may evict can make room. With none, the write lands and the
    # store passes the total; with fewer than *over*, only that many can go.
    over = min(over, len(tiers))
    tiers.append(applies)
    return len(tiers) - 1 not in lessons_to_evict(tiers, over)


def admits(
    store: VectorMemoryStore,
    key: str,
    applies: str | None,
    source: str,
    *,
    leaving: Collection[str] = (),
) -> bool:
    """Whether a new row *key* at tier *applies*, written by *source*, would survive.

    The new row is the newest of its class, as an appended ``lessons.jsonl`` line
    is. Rows in *leaving* are about to be superseded by this write and do not count.
    A person's row is always admitted; an automated one is refused only when an
    evictable row outranks it, so the one row this write may evict would be itself.
    """
    if is_protected(source) or live_lesson_count(store) < MAX_LESSONS_TOTAL:
        return True
    return _survives(_rows_oldest_first(store), key, applies, leaving, (), 1)


def admits_in_transaction(
    db: sqlite3.Connection,
    key: str,
    applies: str | None,
    source: str,
    *,
    kept: Collection[str] = (),
    budget: int = 1,
) -> bool:
    """``admits`` for a writer inside its own transaction on *db*, which sees its rows.

    *kept* are the rows this transaction already wrote, new or updated: ``hold`` will
    not evict them. *budget* is how many rows the pass may evict once this one is
    added, one per new row. A key already active is an update, which adds no row and
    is always admitted.
    """
    if is_protected(source):
        return True
    rows = [
        dict(row)
        for row in db.execute(
            f"SELECT key, value_json, source, created_at {_ACTIVE} ORDER BY created_at, key"
        )
    ]
    if len(rows) < MAX_LESSONS_TOTAL or any(row["key"] == key for row in rows):
        return True
    return _survives(rows, key, applies, (), kept, budget)


def hold(
    store: VectorMemoryStore, source: str, *, written: Collection[str], budget: int = 1
) -> None:
    """Evict up to *budget* lessons past the total after the rows in *written* landed.

    *budget* is the number of rows the write added, so a store past the total is
    never trimmed by more than that. Rows in *written* are never evicted (inserts
    ``admits`` already let in), nor are protected rows (``is_protected``). Each
    tombstone is guarded on the row's writer and on the store still holding more
    than the total, in the UPDATE itself, so overlapping passes (another thread or
    process) never take the store below it. A delete that loses its compare is
    retried on a fresh read, at most ``_PASSES`` times.

    shortcut: nothing serializes ``admits`` with this call, so two concurrent writes
    at the total can each be admitted and one can then evict the other's new row
    after it reported ``inserted``; a store-wide lesson write lock would close it.
    """
    evicted = 0
    total = 0
    winner = next(iter(written), "")
    for _ in range(_PASSES):
        if evicted >= budget or live_lesson_count(store) <= MAX_LESSONS_TOTAL:
            break
        rows = _rows_oldest_first(store)
        total = max(total, len(rows))
        over = min(len(rows) - MAX_LESSONS_TOTAL, budget - evicted)
        if over <= 0:
            break
        rows = [
            row for row in rows if row["key"] not in written and not is_protected(row["source"])
        ]
        missed = False
        for index in lessons_to_evict([_tier(row) for row in rows], over):
            row = rows[index]
            if store.delete_semantic(
                row["key"],
                source,
                expect_value_json=row["value_json"],
                superseded_by=winner,
                supersede_reason=EVICTION_REASON,
                while_lessons_over=MAX_LESSONS_TOTAL,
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
            winner,
        )
    elif total > MAX_LESSONS_TOTAL:
        logger.info(
            "Lesson total: %d lessons, past %d, and none may be evicted (%s)",
            total,
            MAX_LESSONS_TOTAL,
            winner,
        )
