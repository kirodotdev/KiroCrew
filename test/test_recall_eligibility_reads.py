"""One recall attempt reads which lessons are eligible once, and no read outlives it.

``recall`` shows the lesson block and reports the lesson total from the same lesson rows.
``memory_recall_filters.eligibility_share`` lets the second of those two reads reuse the
first one's answer. Eligibility depends on the clock and on a recall's ``as_of``, so the
answer lives for one attempt, one store and nothing else. These tests count database reads,
never time.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew.vector_memory import VectorMemoryStore, _RecallSpaceChanged

# Deliberately share no significant words, so write_lesson's topic-overlap dedup keeps
# every one of them.
TABS = "Prefer tabs over spaces in Makefiles"
MIGRATION = "Run the database migration before deploying"
FORCE_PUSH = "Never force push to a shared branch"
DIGEST = "Pin container images by digest rather than tag"
CERTIFICATE = "Rotate the signing certificate every ninety days"
ALL_RULES = (TABS, MIGRATION, FORCE_PUSH, DIGEST, CERTIFICATE)
QUERY = "database migration"


def _open(path: Path) -> VectorMemoryStore:
    memory = VectorMemoryStore(db_path=path)
    memory.init()
    return memory


@pytest.fixture
def store(tmp_path: Path) -> Iterator[VectorMemoryStore]:
    memory = _open(tmp_path / "mem.db")
    for rule in ALL_RULES:
        memory.write_lesson(rule)
    yield memory
    memory.close()


@pytest.fixture
def other(tmp_path: Path) -> Iterator[VectorMemoryStore]:
    memory = _open(tmp_path / "other.db")
    yield memory
    memory.close()


def _shown(block: str) -> list[str]:
    return [line[2:] for line in block.splitlines() if line.startswith("- ")]


def _retire(memory: VectorMemoryStore, rule: str, status: str) -> None:
    key = next(row["key"] for row in memory.get_lessons() if rule in row["value_json"])
    memory.db.execute(
        "INSERT OR REPLACE INTO memory_record_meta"
        " (record_id, kind, revision, status, content_hash, updated_at)"
        " VALUES (?, 'fact', 1, ?, '', '2026-01-01')",
        (f"key:{key}", status),
    )
    memory.db.commit()


def _count_lesson_reads(memory: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of every lesson eligibility read *memory* makes from here on."""
    reads: list[int] = []
    real = memory._ineligible_ids

    def counting(record_ids=None, written=None, *, whole_population=None):
        if record_ids and any(r.startswith("key:lesson.") for r in record_ids):
            reads.append(len(record_ids))
        return real(record_ids, written, whole_population=whole_population)

    monkeypatch.setattr(memory, "_ineligible_ids", counting)
    return reads


def test_one_recall_reads_lesson_eligibility_once(store, monkeypatch):
    reads = _count_lesson_reads(store, monkeypatch)

    store.recall(QUERY, cap=3000)

    assert reads == [len(ALL_RULES)]


def test_recall_answers_the_same_with_ineligible_lessons_present(store):
    _retire(store, FORCE_PUSH, "expired")
    _retire(store, DIGEST, "superseded")
    store.delete_lesson(CERTIFICATE)

    result = store.recall(QUERY, cap=3000)

    assert result["lessons_count"] == 2
    assert sorted(_shown(result["lessons_context"])) == sorted([MIGRATION, TABS])


def test_a_later_recall_sees_a_lesson_retired_after_the_first(store, monkeypatch):
    first = store.recall(QUERY, cap=3000)
    _retire(store, MIGRATION, "expired")
    reads = _count_lesson_reads(store, monkeypatch)

    second = store.recall(QUERY, cap=3000)

    assert MIGRATION in _shown(first["lessons_context"])
    assert MIGRATION not in _shown(second["lessons_context"])
    assert second["lessons_count"] == len(ALL_RULES) - 1
    assert reads == [len(ALL_RULES)]


def test_every_recall_started_inside_an_open_share_reads_for_itself(store, monkeypatch):
    reads = _count_lesson_reads(store, monkeypatch)

    with recall_filters.eligibility_share(store):
        store.recall(QUERY, cap=3000)
        after_first = list(reads)
        store.recall(QUERY, cap=3000)

    assert after_first == [len(ALL_RULES)]
    assert reads == [len(ALL_RULES), len(ALL_RULES)]


def test_a_recall_started_by_the_keep_hook_reads_for_itself(store, monkeypatch):
    reads = _count_lesson_reads(store, monkeypatch)
    inner: list[dict] = []

    def keep(rows):
        if not inner:
            inner.append(store.recall(QUERY, cap=3000))
        return None

    outer = store.recall(QUERY, cap=3000, keep=keep)

    assert inner
    assert outer["lessons_count"] == inner[0]["lessons_count"] == len(ALL_RULES)
    assert reads == [len(ALL_RULES), len(ALL_RULES)]


def test_another_store_inside_a_share_reads_its_own_database(store, other):
    other.write_lesson(MIGRATION)
    _retire(other, MIGRATION, "expired")
    mine = store.get_lessons()
    theirs = other.get_lessons()
    assert {row["key"] for row in theirs} <= {row["key"] for row in mine}

    with recall_filters.eligibility_share(store):
        kept_here = store._eligible_rows(mine, "directive")
        kept_there = other._eligible_rows(theirs, "directive")

    assert len(kept_here) == len(ALL_RULES)
    assert kept_there == []


def test_a_retry_after_a_space_change_reads_eligibility_again(store, monkeypatch):
    attempts: list[int] = []
    real_once = type(store)._recall_once

    def discard_the_first(self, *args, **kwargs):
        result = real_once(self, *args, **kwargs)
        attempts.append(1)
        if len(attempts) == 1:
            raise _RecallSpaceChanged("the space moved under this query")
        return result

    monkeypatch.setattr(type(store), "_recall_once", discard_the_first)
    reads = _count_lesson_reads(store, monkeypatch)

    store.recall(QUERY, cap=3000)

    assert len(attempts) == 2
    assert reads == [len(ALL_RULES), len(ALL_RULES)]
