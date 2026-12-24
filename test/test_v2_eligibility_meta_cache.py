"""Recall reads fact identities, and the eligibility of a large fact population, once
per store state.

A V2 recall asks which of the facts it scores may be shown, and which facts carry an
explicit identity. Both answers come from ``memory_record_meta`` and change only on a
write. Fact identities, and the eligibility rows of a whole population too large for
one keyed query, are kept under the store's change token; every other eligibility
read stays keyed. Concurrent recalls that find the store lock held wait for it
instead of each reading the table again. The read counts are the evidence, not
timing.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import vector_memory as vm
from kiro_crew.memory_index.recall_rows import Candidates
from kiro_crew.testing.wait import wait_until
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_member import create_member_database, open_member_database
from kiro_crew.vector_memory_runtime import count_cache, semantic


def _member_store(tmp_path: Path, opened) -> VectorMemoryStore:
    path = tmp_path / "member" / "memory.db"
    create_member_database(path, member_id="alice", store_id="member-alice")
    store = opened(open_member_database(path, member_id="alice", store_id="member-alice"))
    for i in range(4):
        assert store.set_semantic(f"project.tea{i}", f"green tea batch {i}", 0.9, "user") is None
    refused = store.set_semantic(
        "project.old_tea",
        "green tea batch old",
        0.9,
        "user",
        metadata={"valid_until": "2020-01-01"},
    )
    assert refused is None
    return store


def _meta_reads(store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    real = store._fetch_all_locked

    def counting(sql, params=(), **kwargs):
        if "FROM memory_record_meta" in sql:
            reads.append(sql)
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", counting)
    return reads


def _fact_ids(store: VectorMemoryStore) -> list[str]:
    rows = store.get_all_semantic(exclude_lessons=True)
    return [f"key:{row['key']}" for row in rows]


def test_eligibility_of_a_whole_population_is_read_once_per_store_state(
    tmp_path, opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _member_store(tmp_path, opened)
    monkeypatch.setattr(vm, "_MAX_SQL_PARAMS", 2)
    ids = _fact_ids(store)
    assert len(ids) > vm._MAX_SQL_PARAMS
    reads = _meta_reads(store, monkeypatch)
    assert store._ineligible_ids(ids, whole_population="fact") == {"key:project.old_tea"}
    assert store._ineligible_ids(ids, whole_population="fact") == {"key:project.old_tea"}
    assert len(reads) == 1
    refused = store.set_semantic(
        "project.gone_tea", "black tea", 0.9, "user", metadata={"valid_until": "2020-01-01"}
    )
    assert refused is None
    ids = _fact_ids(store)
    assert store._ineligible_ids(ids, whole_population="fact") == {
        "key:project.old_tea",
        "key:project.gone_tea",
    }
    assert len(reads) == 2


def test_a_fact_population_does_not_cache_episode_metadata(
    tmp_path, opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _member_store(tmp_path, opened)
    monkeypatch.setattr(vm, "_MAX_SQL_PARAMS", 2)
    text = "an episode that has been forgotten"
    assert store.write_episodic(text, defer_embedding=True)
    episode_id = next(row["id"] for row in store.get_episodic_list() if row["text"] == text)
    assert store.delete_episodic(episode_id)
    metadata = store.db.execute(
        "SELECT kind, status FROM memory_record_meta WHERE record_id = ?", (episode_id,)
    ).fetchone()
    assert metadata is not None and tuple(metadata) == ("episode", "forgotten")
    rows = store.get_all_semantic(exclude_lessons=True)
    fetched: list[dict] = []
    real = store._fetch_all_locked

    def capture(sql, params=(), **kwargs):
        result = real(sql, params, **kwargs)
        if "FROM memory_record_meta" in sql and "status, valid_from, valid_until" in sql:
            fetched.extend(dict(row) for row in result)
        return result

    monkeypatch.setattr(store, "_fetch_all_locked", capture)

    store._eligible_rows(rows, "fact", whole_population=True)

    assert episode_id not in {row["record_id"] for row in fetched}
    held = count_cache.cached_count(
        store,
        "may_block:fact,directive",
        lambda: pytest.fail("the fact metadata cache was not filled"),
        single_flight=True,
    )
    assert episode_id not in held


def test_a_few_ids_are_still_looked_up_by_key(tmp_path, opened, monkeypatch) -> None:
    store = _member_store(tmp_path, opened)
    reads = _meta_reads(store, monkeypatch)
    assert store._ineligible_ids(["key:project.old_tea", "key:project.tea1"]) == {
        "key:project.old_tea"
    }
    assert len(reads) == 1 and "record_id IN" in reads[0]


def test_many_index_selected_episode_ids_are_still_looked_up_by_key(
    tmp_path, opened, monkeypatch
) -> None:
    store = _member_store(tmp_path, opened)
    monkeypatch.setattr(vm, "_MAX_SQL_PARAMS", 2)
    ids = [f"episode-{i}" for i in range(5)]
    reads = _meta_reads(store, monkeypatch)

    assert store._ineligible_ids(ids) == set()
    assert len(reads) == 3
    assert all("record_id IN" in sql for sql in reads)


def test_a_whole_population_that_fits_one_query_is_looked_up_by_key(
    tmp_path, opened, monkeypatch
) -> None:
    store = _member_store(tmp_path, opened)
    ids = _fact_ids(store)
    assert len(ids) <= vm._MAX_SQL_PARAMS
    reads = _meta_reads(store, monkeypatch)

    assert store._ineligible_ids(ids, whole_population="fact") == {"key:project.old_tea"}
    assert len(reads) == 1
    assert "record_id IN" in reads[0]


def test_an_answering_fact_index_looks_up_eligibility_by_key(tmp_path, opened, monkeypatch) -> None:
    store = _member_store(tmp_path, opened)
    monkeypatch.setattr(
        semantic._index_rows,
        "fact_candidates",
        lambda candidate_store, query_text, query_vector, *, instructed=False: Candidates(
            candidate_store, {"project.tea1", "project.old_tea"}, True
        ),
    )
    reads = _meta_reads(store, monkeypatch)

    rows = store._semantic_candidates_v2("green tea")

    eligibility_reads = [sql for sql in reads if "status, valid_from, valid_until" in sql]
    assert [row["key"] for row in rows] == ["project.tea1"]
    assert len(eligibility_reads) == 1
    assert "record_id IN" in eligibility_reads[0]


def _blocked_on_lock(thread: threading.Thread) -> bool:
    frame = sys._current_frames().get(thread.ident or -1)
    while frame is not None:
        if frame.f_code.co_name == "acquire" and frame.f_code.co_filename.endswith(
            "vector_memory_lifecycle.py"
        ):
            return True
        frame = frame.f_back
    return False


@pytest.mark.parametrize("ask", ["fact_identities", "eligibility"])
def test_a_recall_that_finds_the_lock_held_waits_for_it_rather_than_reading_again(
    tmp_path, opened, monkeypatch, ask
) -> None:
    store = _member_store(tmp_path, opened)
    monkeypatch.setattr(vm, "_MAX_SQL_PARAMS", 2)
    ids = _fact_ids(store)

    def asking():
        return (
            store._fact_identities()
            if ask == "fact_identities"
            else store._ineligible_ids(ids, whole_population="fact")
        )

    first = asking()
    reads = _meta_reads(store, monkeypatch)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with store._db_lock:
            holding.set()
            assert release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(10)
    answers: list[object] = []
    caller = threading.Thread(target=lambda: answers.append(asking()))
    caller.start()
    # Released only once the caller is parked on the lock, so it must have found it held.
    wait_until(lambda: _blocked_on_lock(caller) or not caller.is_alive())
    release.set()
    caller.join(10)
    holder.join(10)
    assert not caller.is_alive() and not holder.is_alive()
    assert answers == [first]
    assert reads == []
