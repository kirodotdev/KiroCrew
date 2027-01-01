"""A recall's query embed stops waiting in time for the search to answer by words.

The route gives a recall one deadline. The query embed waits at most until that
deadline minus ``SEARCH_RESERVE_SECS``; an embed that would run later leaves the
embedding queue and the recall ranks by words alone, inside the deadline. No test
here waits for a deadline: the embedder's clock is a fake the test moves.
"""

from __future__ import annotations

import contextlib
import json
import math
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import embeddings, embeddings_settings, memory_stores
from kiro_crew.memory_recall import add_recall_notice, recall_json
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from kiro_crew.vector_memory import open_member_database
from kiro_crew.vector_memory_runtime import recall as recall_module

QUERY = "deploy pipeline rollback"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    opened = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
    )
    assert opened.write_episodic("the deploy pipeline needs a rollback step", defer_embedding=True)
    row = opened.get_episodic_list()[0]
    blob = struct.pack("2f", 0.9, math.sqrt(1 - 0.81))
    opened.db.execute(f"UPDATE {opened._epi_rel} SET embedding = ? WHERE id = ?", (blob, row["id"]))
    opened.db.commit()
    opened._invalidate_episodic_scoring()
    try:
        yield opened
    finally:
        opened.close()


@contextlib.contextmanager
def _route_work(deadline: float):
    work = embeddings.EmbeddingWork(deadline=deadline)
    token = embeddings.embedding_work.set(work)
    try:
        yield work
    finally:
        embeddings.embedding_work.reset(token)


def _embed_seeing(seen: list):
    """An embed that answers only while the work it runs under has time left."""

    def embed(text: str):
        work = embeddings.embedding_work.get()
        seen.append(work)
        return None if work is not None and work.expired() else [1.0, 0.0]

    return embed


def _reasons(result: dict) -> list[tuple[str, float | None]]:
    return [
        (row["retrieval"]["reason"], row["retrieval"]["cosine"])
        for row in result["retrieval"]["episodes"]
    ]


def test_an_embed_too_late_for_the_search_answers_by_words(store):
    """Less time left than the reserve: no vector, a words-only answer, same work after."""
    seen: list = []
    store.embed_fn = _embed_seeing(seen)
    with _route_work(time.monotonic() + recall_module.SEARCH_RESERVE_SECS / 2) as route:
        result = store.recall(QUERY)
        assert embeddings.embedding_work.get() is route
    assert _reasons(result) == [("keyword_match", None)]
    assert result["recall_notice"] == recall_module.WORDS_ONLY_NOTICE
    (embed_work,) = seen
    assert embed_work is not route
    assert embed_work.deadline == route.deadline - recall_module.SEARCH_RESERVE_SECS
    assert embed_work.cancelled is route.cancelled and embed_work.phases is route.phases
    assert not route.expired(), "the route still has its reserve for the search"


def test_an_embed_in_time_gives_the_same_answer_as_without_the_reserve(store, monkeypatch):
    seen: list = []
    store.embed_fn = _embed_seeing(seen)
    with _route_work(time.monotonic() + 3600):
        with_reserve = store.recall(QUERY)
        monkeypatch.setattr(recall_module, "SEARCH_RESERVE_SECS", 0.0)
        without = store.recall(QUERY)
    assert _reasons(with_reserve) == _reasons(without) == [("semantic_and_keyword", 0.9)]
    assert with_reserve["episodic_context"] == without["episodic_context"]
    assert "recall_notice" not in with_reserve


def test_a_recall_with_no_route_deadline_embeds_as_before(store):
    seen: list = []
    store.embed_fn = _embed_seeing(seen)
    assert _reasons(store.recall(QUERY)) == [("semantic_and_keyword", 0.9)]
    assert seen == [None]


def test_no_notice_without_an_embedder_even_past_the_reserve(store):
    store.embed_fn = None
    store.embed_fn_factory = None
    with _route_work(time.monotonic() + recall_module.SEARCH_RESERVE_SECS / 2):
        result = store.recall(QUERY)
    assert _reasons(result) == [("keyword_match", None)]
    assert "recall_notice" not in result


def test_an_embed_that_fails_in_time_adds_no_notice(store):
    store.embed_fn = lambda text: None
    with _route_work(time.monotonic() + 3600):
        result = store.recall(QUERY)
    assert _reasons(result) == [("keyword_match", None)]
    assert "recall_notice" not in result


def test_a_second_notice_keeps_the_first():
    result = {"recall_notice": "Notebook index unavailable."}
    add_recall_notice(result, recall_module.WORDS_ONLY_NOTICE)
    add_recall_notice(result, recall_module.WORDS_ONLY_NOTICE)
    assert result["recall_notice"] == (
        "Notebook index unavailable. " + recall_module.WORDS_ONLY_NOTICE
    )
    fresh: dict = {}
    add_recall_notice(fresh, "one")
    assert fresh == {"recall_notice": "one"}


def test_the_agent_reply_carries_the_notice(store):
    """The memory_recall tool's own serialization keeps the field for the model."""
    store.embed_fn = _embed_seeing([])
    with _route_work(time.monotonic() + recall_module.SEARCH_RESERVE_SECS / 2):
        result = store.recall(QUERY)
    text = recall_json(
        result, ensure_ascii=False, context_cap=3000, mcp_envelope=True, model_facing=True
    )
    assert json.loads(text)["recall_notice"] == recall_module.WORDS_ONLY_NOTICE


class _FakeClock:
    def __init__(self) -> None:
        self.now = time.monotonic()

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str):
        return getattr(time, name)


class _HeldModel:
    """The first text stays inside the model until the test releases it."""

    def __init__(self) -> None:
        self.inside = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def create_embedding(self, texts):
        self.calls.append(texts[0])
        if len(self.calls) == 1:
            self.inside.set()
            assert self.release.wait(FALLBACK_TIMEOUT_SECS), "never released"
        return {"data": [{"index": 0, "embedding": [1.0]}]}


@pytest.fixture
def held(tmp_path, monkeypatch):
    monkeypatch.setattr(embeddings, "_read_memory_config", lambda: {"embedding_bulk_duty": 1.0})
    instance = embeddings.LlamaCppEmbedder(model_path=tmp_path / "unused.gguf", dim=1)
    model = _HeldModel()
    instance._llm = model
    clock = _FakeClock()
    # Only EmbeddingWork.expired reads this clock; the waits stay real 50 ms polls.
    monkeypatch.setattr(embeddings_settings, "time", clock)
    try:
        yield instance, model, clock
    finally:
        model.release.set()
        instance.close()


class _EmbedderStore:
    def __init__(self, instance) -> None:
        self.instance = instance

    def _try_embed(self, text, priority, *, query=False):
        return self.instance.embed(text, priority=priority)


def _queued(instance) -> None:
    wait_until(lambda: instance._jobs.qsize() == 1, timeout=FALLBACK_TIMEOUT_SECS)


def test_a_queued_query_embed_leaves_the_queue_at_the_reserve(held):
    """The clock passes deadline minus reserve: the job leaves the queue, the route lives."""
    instance, model, clock = held
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(instance.embed, "a person's text before", priority=0)
        assert model.inside.wait(FALLBACK_TIMEOUT_SECS)
        route = embeddings.EmbeddingWork(deadline=clock.now + 9.0, priority=0)

        def query():
            token = embeddings.embedding_work.set(route)
            try:
                return recall_module._embed_query(_EmbedderStore(instance), QUERY)
            finally:
                embeddings.embedding_work.reset(token)

        late = pool.submit(query)
        _queued(instance)
        clock.now += 9.0 - recall_module.SEARCH_RESERVE_SECS
        assert late.result(timeout=FALLBACK_TIMEOUT_SECS) == (None, True)
        assert instance._jobs.qsize() == 0, "the query left no queue entry"
        assert not route.expired()
        model.release.set()
        assert first.result(timeout=FALLBACK_TIMEOUT_SECS) == [1.0]
    assert model.calls == ["a person's text before"], "the dropped query never ran"


def test_a_cancelled_query_embed_leaves_no_queue_entry(held):
    instance, model, clock = held
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(instance.embed, "a person's text before", priority=0)
        assert model.inside.wait(FALLBACK_TIMEOUT_SECS)
        route = embeddings.EmbeddingWork(deadline=clock.now + 9.0, priority=0)

        def query():
            token = embeddings.embedding_work.set(route)
            try:
                return recall_module._embed_query(_EmbedderStore(instance), QUERY)
            finally:
                embeddings.embedding_work.reset(token)

        cancelled = pool.submit(query)
        _queued(instance)
        route.cancelled.set()
        assert cancelled.result(timeout=FALLBACK_TIMEOUT_SECS) == (None, True)
        assert instance._jobs.qsize() == 0
        model.release.set()
        assert first.result(timeout=FALLBACK_TIMEOUT_SECS) == [1.0]
    assert model.calls == ["a person's text before"]
