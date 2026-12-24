"""V2 fact recall reads the fact population once per store state, not once per recall.

Without an answering memory index, every V2 recall scores every live fact. The rows
are kept until a write moves the store's change token, so concurrent session starts
on an unchanged member store do not each read every fact and its vector again. The
read counters are the evidence, not timing.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import vector_memory as vm
from kiro_crew.memory_index import recall_rows
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_member import create_member_database, open_member_database
from kiro_crew.vector_memory_runtime import count_cache


def _member_store(tmp_path: Path, opened) -> VectorMemoryStore:
    path = tmp_path / "member" / "memory.db"
    create_member_database(path, member_id="alice", store_id="member-alice")
    store = opened(open_member_database(path, member_id="alice", store_id="member-alice"))
    assert store.algorithm_version == "v2"
    for i in range(3):
        assert store.set_semantic(f"project.tea{i}", f"green tea batch {i}", 0.9, "user") is None
    return store


def _scans(store: VectorMemoryStore) -> int:
    return store.read_counters()["semantic_full_scans"]


def test_a_repeat_recall_on_an_unchanged_store_reads_no_facts_again(tmp_path, opened) -> None:
    store = _member_store(tmp_path, opened)
    first = store.get_semantic_context("green tea batch", 4000)
    scans = _scans(store)
    assert store.get_semantic_context("green tea batch", 4000) == first
    assert _scans(store) == scans


def test_a_fact_write_is_seen_by_the_next_recall(tmp_path, opened) -> None:
    store = _member_store(tmp_path, opened)
    store.get_semantic_context("green tea batch", 4000)
    scans = _scans(store)
    assert store.set_semantic("project.tea9", "green tea batch nine", 0.9, "user") is None
    assert "project.tea9" in store.get_semantic_context("green tea batch", 4000)
    assert _scans(store) == scans + 1


def test_a_lesson_tier_change_does_not_make_recall_read_the_facts_again(tmp_path, opened) -> None:
    store = _member_store(tmp_path, opened)
    assert store.write_lesson("Rebase before merging.", category="preference", applies="always")
    store.get_semantic_context("green tea batch", 4000)
    for current, applies in (("always", "on_topic"), ("on_topic", "always")):
        outcome = store.update_lesson_applies(
            "Rebase before merging.", current=current, applies=applies
        )
        assert outcome == "updated"
        # The re-tier reads the lesson population itself; only the recall is measured.
        scans = _scans(store)
        store.get_semantic_context("green tea batch", 4000)
        assert _scans(store) == scans
    assert store.set_semantic("project.tea9", "green tea batch nine", 0.9, "user") is None
    assert "project.tea9" in store.get_semantic_context("green tea batch", 4000)


def test_a_population_over_the_scoring_budget_is_read_per_recall(
    tmp_path, opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _member_store(tmp_path, opened)
    store.get_semantic_context("green tea batch", 4000)
    assert "fact_rows" in store._count_cache
    monkeypatch.setattr(vm, "_SEMANTIC_SCORING_MAX_BYTES", 1)
    assert store.set_semantic("project.tea9", "green tea batch nine", 0.9, "user") is None
    store.get_semantic_context("green tea batch", 4000)
    # The rows it could not keep also release the ones held from before.
    assert "fact_rows" not in store._count_cache
    scans = _scans(store)
    store.get_semantic_context("green tea batch", 4000)
    assert _scans(store) == scans + 1


def test_recalls_that_miss_together_share_one_fact_read(tmp_path, opened, monkeypatch) -> None:
    store = _member_store(tmp_path, opened)
    filling, release, waiting = threading.Event(), threading.Event(), threading.Event()
    readers: list[str] = []
    read_all = recall_rows._all_fact_rows
    wait_for_fill = count_cache._Fill.wait

    def held_read(target: VectorMemoryStore) -> tuple:
        readers.append(threading.current_thread().name)
        filling.set()
        assert release.wait(10)
        return read_all(target)

    def noted_wait(fill: count_cache._Fill) -> bool:
        waiting.set()
        return wait_for_fill(fill)

    monkeypatch.setattr(recall_rows, "_all_fact_rows", held_read)
    monkeypatch.setattr(count_cache._Fill, "wait", noted_wait)
    results: dict[str, str] = {}

    def recall() -> None:
        results[threading.current_thread().name] = store.get_semantic_context(
            "green tea batch", 4000
        )

    first = threading.Thread(target=recall, name="first")
    second = threading.Thread(target=recall, name="second")
    first.start()
    try:
        assert filling.wait(10)
        second.start()
        assert waiting.wait(10)
    finally:
        release.set()
        first.join(10)
        if second.ident is not None:
            second.join(10)
    assert readers == ["first"]
    assert results["first"] == results["second"]
    assert "project.tea0" in results["second"]


def test_a_refused_read_that_finishes_late_keeps_the_rows_kept_since(tmp_path, opened) -> None:
    store = _member_store(tmp_path, opened)

    def late_read() -> tuple:
        # While this read runs, a fact write lands and another recall keeps the new rows.
        assert store.set_semantic("project.tea9", "green tea batch nine", 0.9, "user") is None
        store.get_semantic_context("green tea batch", 4000)
        return ()

    count_cache.cached_count(store, "fact_rows", late_read, keep=lambda _: False, facts=True)
    assert "fact_rows" in store._count_cache
    scans = _scans(store)
    assert "project.tea9" in store.get_semantic_context("green tea batch", 4000)
    assert _scans(store) == scans


def test_the_budget_charges_text_at_its_resident_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm, "_semantic_scoring_max_bytes", lambda: 3000)
    assert recall_rows._fits_budget((("a" * 1001,),))
    # One astral character makes Python hold all 1,001 characters at four bytes each.
    assert not recall_rows._fits_budget((("a" * 1000 + "\U0001f375",),))


def test_the_budget_charges_sqlite_row_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = sqlite3.connect(":memory:")
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE facts (id INTEGER, key TEXT, score REAL, live INTEGER)")
        connection.executemany(
            "INSERT INTO facts VALUES (?, ?, ?, ?)",
            ((1, "project.tea", 0.9, 1), (2, "pref.drink", 0.8, 1)),
        )
        rows = tuple(connection.execute("SELECT * FROM facts"))
    finally:
        connection.close()

    charge = sys.getsizeof(rows) + sum(
        sys.getsizeof(row) + sys.getsizeof(tuple(row)) + sum(sys.getsizeof(value) for value in row)
        for row in rows
    )
    limit = [charge]
    monkeypatch.setattr(vm, "_semantic_scoring_max_bytes", lambda: limit[0])
    assert recall_rows._fits_budget(rows)
    limit[0] -= 1
    assert not recall_rows._fits_budget(rows)


@pytest.mark.parametrize("single_flight", [False, True])
def test_a_count_that_finishes_after_close_still_returns_its_answer(
    tmp_path, opened, single_flight: bool
) -> None:
    store = _member_store(tmp_path, opened)

    def closing_count() -> int:
        store.close()
        return 7

    answer = count_cache.cached_count(
        store, "fact_rows", closing_count, facts=True, single_flight=single_flight
    )
    assert answer == 7
    assert store._count_cache == {}
