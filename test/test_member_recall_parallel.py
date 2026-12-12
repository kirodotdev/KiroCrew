"""V2 recall stays cheap when several recalls and writes share one member store.

Each recall scans every live row of the store. Three properties keep parallel
recalls from queueing behind each other: a row's terms are tokenized once, the
scan does not hold the store lock while it reads and scores, and a scan whose
caller has given up stops instead of keeping its worker.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct
import sys

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import embeddings, embeddings_settings, memory_stores, memory_v2
from kiro_crew.executors import run_with_recall_deadline
from kiro_crew.memory_index import recall_rows
from kiro_crew.vector_memory import open_member_database
from kiro_crew.vector_memory_runtime.embedding import _RecallQuery


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    opened = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
    )
    try:
        yield opened
    finally:
        opened.close()


def _episode(store, text: str, cosine: float) -> None:
    assert store.write_episodic(text, defer_embedding=True)
    row = next(r for r in store.get_episodic_list() if r["text"] == text)
    blob = struct.pack("2f", cosine, math.sqrt(1 - cosine**2))
    store.db.execute(f"UPDATE {store._epi_rel} SET embedding = ? WHERE id = ?", (blob, row["id"]))
    store.db.commit()
    store._invalidate_episodic_scoring()


@contextlib.contextmanager
def _recall_work(**fields):
    work = embeddings.EmbeddingWork(deadline=math.inf, **fields)  # flake-ok: never expires
    previous = embeddings.embedding_work.get()
    embeddings.embedding_work.set(work)
    try:
        yield work
    finally:
        embeddings.embedding_work.set(previous)


def _search(store):
    return store.search_episodic(
        query_text="deploy pipeline rollback",
        relevance_filter=True,
        recall_query=_RecallQuery([1.0, 0.0], None, None),
    )


def _facts(store):
    return store._semantic_candidates_v2(
        "deploy pipeline rollback", recall_query=_RecallQuery(None, None, None)
    )


def test_a_row_text_is_tokenized_once_and_again_when_it_changes(monkeypatch):
    calls: list[str] = []
    real_terms = memory_v2.terms

    def counting(text: str) -> frozenset[str]:
        calls.append(text)
        return real_terms(text)

    monkeypatch.setattr(memory_v2, "terms", counting)
    monkeypatch.setattr(memory_v2, "_row_terms_cache", type(memory_v2._row_terms_cache)())
    monkeypatch.setattr(memory_v2, "_row_terms_size", 0)
    query = real_terms("deploy pipeline rollback")
    text = "the deploy pipeline needs a rollback step"
    first = memory_v2.lexical_evidence(query, text)
    second = memory_v2.lexical_evidence(query, text)
    assert first == second == (["deploy", "pipeline", "rollback"], 1.0, True)
    assert calls == [text]

    edited = "the deploy pipeline is fine"
    assert memory_v2.lexical_evidence(query, edited)[0] == ["deploy", "pipeline"]
    assert calls == [text, edited]


def test_the_episode_scan_reads_under_the_store_lock_and_scores_outside_it(store, monkeypatch):
    _episode(store, "the deploy pipeline needs a rollback step", 0.9)
    held: list[bool] = []
    real_rows, real_evidence = recall_rows.episode_rows, memory_v2.relevance_evidence

    def reading(*args, **kwargs):
        held.append(store._db_lock.held_by_current_thread())
        return real_rows(*args, **kwargs)

    def scoring(*args, **kwargs):
        held.append(store._db_lock.held_by_current_thread())
        return real_evidence(*args, **kwargs)

    monkeypatch.setattr(recall_rows, "episode_rows", reading)
    monkeypatch.setattr(memory_v2, "relevance_evidence", scoring)
    found = _search(store)
    assert [row["text"] for row in found] == ["the deploy pipeline needs a rollback step"]
    assert held == [True, False]


def test_the_fact_scan_reads_its_rows_without_holding_the_store_lock(store, monkeypatch):
    assert store.set_semantic("project.deploy", "pipeline rollback", 0.9, "test") is None
    held: list[bool] = []
    real = recall_rows.fact_rows

    def reading(*args, **kwargs):
        held.append(store._db_lock.held_by_current_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(recall_rows, "fact_rows", reading)
    assert [row["key"] for row in _facts(store)] == ["project.deploy"]
    assert held == [False]


@pytest.mark.parametrize("stop_scans", [True, False])
def test_an_episode_scan_stops_when_its_recall_gives_up_partway(store, monkeypatch, stop_scans):
    for text in ("the deploy pipeline needs a rollback step", "the deploy pipeline rollback ran"):
        _episode(store, text, 0.9)
    monkeypatch.setattr(embeddings_settings, "SCAN_CHECK_ROWS", 1)
    real = memory_v2.relevance_evidence
    with _recall_work(stop_scans=stop_scans) as work:

        def give_up(*args, **kwargs):
            work.cancelled.set()
            return real(*args, **kwargs)

        monkeypatch.setattr(memory_v2, "relevance_evidence", give_up)
        if stop_scans:
            with pytest.raises(embeddings.ScanAbandoned):
                _search(store)
        else:
            assert len(_search(store)) == 2


def test_a_fact_scan_stops_when_its_recall_gives_up_partway(store, monkeypatch):
    for key in ("project.deploy", "project.rollback"):
        assert store.set_semantic(key, "deploy pipeline rollback", 0.9, "test") is None
    monkeypatch.setattr(embeddings_settings, "SCAN_CHECK_ROWS", 1)
    real = memory_v2.relevance_evidence
    with _recall_work(stop_scans=True) as work:

        def give_up(*args, **kwargs):
            work.cancelled.set()
            return real(*args, **kwargs)

        monkeypatch.setattr(memory_v2, "relevance_evidence", give_up)
        with pytest.raises(embeddings.ScanAbandoned):
            _facts(store)


@pytest.mark.parametrize("scan", [_search, _facts])
def test_a_scan_for_a_recall_that_already_gave_up_reads_nothing(store, monkeypatch, scan):
    _episode(store, "the deploy pipeline needs a rollback step", 0.9)
    assert store.set_semantic("project.deploy", "pipeline rollback", 0.9, "test") is None
    read: list[str] = []
    for name in ("episode_rows", "fact_rows"):
        monkeypatch.setattr(recall_rows, name, lambda *a, _n=name, **k: read.append(_n) or [])
    with _recall_work(stop_scans=True) as work:
        work.cancelled.set()
        with pytest.raises(embeddings.ScanAbandoned):
            scan(store)
    assert read == []


def test_the_recall_deadline_stops_scans_and_reports_a_stopped_scan_as_its_timeout():
    async def read_work():
        return embeddings.embedding_work.get()

    async def abandoned():
        raise embeddings.ScanAbandoned("stopped")

    work = asyncio.run(run_with_recall_deadline(read_work()))
    assert work is not None and work.stop_scans
    unset = embeddings.EmbeddingWork(deadline=math.inf)  # flake-ok: never expires
    assert unset.stop_scans is False
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(run_with_recall_deadline(abandoned()))
    assert not issubclass(embeddings.ScanAbandoned, OSError)


def test_a_space_change_during_the_unlocked_scan_is_answered_keyword_only(store, monkeypatch):
    _episode(store, "the deploy pipeline needs a rollback step", 0.9)
    _episode(store, "the release train left on time", 0.95)
    monkeypatch.setattr(store, "_try_embed", lambda *args, **kwargs: [1.0, 0.0])
    monkeypatch.setattr(store, "embed_fn", lambda *args, **kwargs: [1.0, 0.0])
    vectors: list[object] = []
    real_once = store._recall_once

    def once(*args, **kwargs):
        vectors.append(kwargs["query"].vector)
        return real_once(*args, **kwargs)

    monkeypatch.setattr(store, "_recall_once", once)
    answer = store.recall("deploy pipeline rollback", cap=3000)["episodic_context"]
    assert vectors == [[1.0, 0.0]]
    assert "release train" in answer and "rollback step" in answer

    vectors.clear()
    real_evidence = memory_v2.relevance_evidence
    changed: list[bool] = []

    def change_space(*args, **kwargs):
        if not changed:
            changed.append(True)
            store.begin_space_change()
        return real_evidence(*args, **kwargs)

    monkeypatch.setattr(memory_v2, "relevance_evidence", change_space)
    answer = store.recall("deploy pipeline rollback", cap=3000)["episodic_context"]
    assert vectors == [[1.0, 0.0], None]
    assert "rollback step" in answer and "release train" not in answer


def test_the_row_terms_cache_stays_inside_its_term_budget(monkeypatch):
    monkeypatch.setattr(memory_v2, "_row_terms_cache", type(memory_v2._row_terms_cache)())
    monkeypatch.setattr(memory_v2, "_row_terms_size", 0)
    monkeypatch.setattr(memory_v2, "ROW_TERMS_BUDGET", 2 * (4 + memory_v2.ROW_TERMS_ENTRY_COST))
    query = memory_v2.terms("alpha")
    for index in range(20):
        memory_v2.lexical_evidence(query, f"alpha beta gamma row{index}")
    cost = memory_v2.ROW_TERMS_ENTRY_COST
    sizes = [len(terms) + cost for terms in memory_v2._row_terms_cache.values()]
    assert memory_v2._row_terms_size == sum(sizes) <= memory_v2.ROW_TERMS_BUDGET
    assert len(sizes) == 2


def test_an_evicted_rows_terms_are_released(monkeypatch):
    monkeypatch.setattr(memory_v2, "_row_terms_cache", type(memory_v2._row_terms_cache)())
    monkeypatch.setattr(memory_v2, "_row_terms_vocab", {})
    monkeypatch.setattr(memory_v2, "_row_terms_size", 0)
    monkeypatch.setattr(memory_v2, "ROW_TERMS_BUDGET", 1 + memory_v2.ROW_TERMS_ENTRY_COST)
    monkeypatch.setattr(memory_v2, "ROW_TERMS_VOCAB_MAX", 1)
    unique = "".join(["zq", str(81 * 7), "row"])
    other = "".join(["zq", str(82 * 7), "row"])
    memory_v2.lexical_evidence(memory_v2.terms(unique), unique)
    (term,) = next(iter(memory_v2._row_terms_cache.values()))
    held = sys.getrefcount(term)
    memory_v2.lexical_evidence(memory_v2.terms(other), other)
    memory_v2.lexical_evidence(memory_v2.terms(unique + " x2"), unique + " x2")
    assert term not in {t for terms in memory_v2._row_terms_cache.values() for t in terms}
    # Evicted from the cache and dropped from its vocabulary, the string has only the
    # references this test holds: an immortal one would report a fixed, huge count.
    assert sys.getrefcount(term) < held
    assert len(memory_v2._row_terms_vocab) <= 2
