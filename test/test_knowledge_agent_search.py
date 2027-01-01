"""The gateway's search for ``local_knowledge_search`` (``knowledge/agent_search.py``).

The tool asks the gateway to search, on the gateway's one model. These tests pin
that the answer matches the retriever's own steps: the same rows, in the same
order, rendered as the same text, on a small and on a filled library; that an empty library answers without an embed; that only
the embed holds an embed-pool slot; and that the MCP process never loads a model.
Who reads what, through the real route and a signed session, is
``test/integration/test_knowledge_agent_search_route.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import random
import threading
from unittest.mock import patch

import pytest
from knowledge_agent_search_helpers import gateway_post
from local_asyncio_helpers import asyncio_with_sleep

from kiro_crew import executors
from kiro_crew.embeddings import PRIORITY_NORMAL
from kiro_crew.knowledge import agent_search, audience
from kiro_crew.knowledge.audience import EVERYTHING
from kiro_crew.knowledge.embedder import embedder_signature, floats_to_bytes
from kiro_crew.knowledge.retrieval import HybridRetriever, vector_leg
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import await_until

_DIM = 16
_WORDS = (
    "quorum lease raft replica snapshot ledger cache shard tenant audit token "
    "rotate vault queue backoff retry window budget index vector graph entity "
    "relation ingest folder upload artifact namespace archive "
).split()


def _vector(text: str) -> list[float]:
    """A deterministic bag-of-words vector, so similar texts score close."""
    vec = [0.0] * _DIM
    for word in text.lower().split():
        slot = int(hashlib.sha256(word.encode()).hexdigest(), 16) % _DIM
        vec[slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class _Embedder:
    """InProcessEmbedder-shaped: declares a space, embeds by :func:`_vector`, counts calls."""

    model = "fake-embed"
    dim = _DIM
    content_budget = 2000

    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.calls: list[str] = []

    def is_available(self) -> bool:
        return self.available

    async def is_available_async(self) -> bool:
        return self.available

    def embed(self, text, *, priority=PRIORITY_NORMAL):
        self.calls.append(text)
        return _vector(text)


def _fill(store: KnowledgeStore, emb: _Embedder, chunks: int, seed: int = 7) -> dict[str, str]:
    """*chunks* embedded chunks over a Global, a bot-A and a bot-B source."""
    rng = random.Random(seed)
    ids = {
        "global": store.add_source("Global docs", "local_folder", "/g"),
        "a": store.add_source("A docs", "local_folder", "/a", audience="member-a"),
        "b": store.add_source("B docs", "local_folder", "/b", audience="member-b"),
    }
    sig = embedder_signature(emb)
    keys = list(ids)
    # The rows are background, not the subject: each add_item is its own commit, and
    # a WAL fsync per commit made 2000 rows outrun the 180 s timeout on a Windows shard.
    durability = store.db.execute("PRAGMA synchronous").fetchone()[0]
    store.db.execute("PRAGMA synchronous=OFF")
    try:
        for n in range(chunks):
            words = " ".join(rng.choice(_WORDS) for _ in range(12))
            sid = ids[keys[n % 3]]
            title = f"doc {n} {words.split()[0]}"
            item = store.add_item(
                title,
                f"{words} chunk {n}",
                "chunk",
                sid,
                chunk_index=n,
                embedding=floats_to_bytes(_vector(f"{title} {words}")),
                namespace="ns-even" if n % 2 == 0 else "ns-odd",
            )
            store.db.execute("UPDATE items SET embedding_sig = ? WHERE id = ?", (sig, item))
        store.db.commit()
    finally:
        store.db.execute(f"PRAGMA synchronous={int(durability)}")
    return ids


def _main_rows(store, emb, query, limit, *, source_id=None, namespace=None, scope=EVERYTHING):
    """The local rows main's in-process tool rendered: its exact steps."""
    embed_fn, embed_sig = vector_leg(emb)
    retriever = HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig)
    rows = retriever.search(
        query, limit=limit, source_id=source_id, namespace=namespace, scope=scope
    )
    return [r for r in rows if r.get("score", 0) >= agent_search.MIN_CONFIDENCE_SCORE]


def _answer(store, emb, query, limit=3, **kw):
    kw.setdefault("source_id", None)
    kw.setdefault("namespace", None)
    kw.setdefault("scope", EVERYTHING)
    return asyncio.run(agent_search.answer(store, emb, query, limit, **kw))


@pytest.fixture
def store(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "kb.db")))


_QUERIES = ("quorum lease", "vault token rotate", "graph entity relation", "nothing-matches-x")
_READERS = {
    "owner": audience.OWNER,
    "bot A": audience.for_member("member-a"),
    "not a bot": audience.GLOBAL_ONLY,
}


@pytest.mark.parametrize("chunks", [12, 2000], ids=["small library", "filled library"])
def test_the_same_rows_as_the_in_process_search(store, chunks):
    emb = _Embedder()
    ids = _fill(store, emb, chunks)
    for query in _QUERIES:
        for label, reader in _READERS.items():
            scope = audience.scope_for(reader)
            for kw in ({}, {"namespace": "ns-even"}, {"source_id": ids["global"]}):
                expected = _main_rows(store, emb, query, 5, scope=scope, **kw)
                got = _answer(store, emb, query, 5, scope=scope, **kw)
                # Through JSON, as the route sends them.
                assert json.loads(json.dumps(got))["results"] == json.loads(json.dumps(expected)), (
                    query,
                    label,
                    kw,
                )
                assert got["available"] is True


@pytest.mark.parametrize("chunks", [12, 2000], ids=["small library", "filled library"])
def test_the_same_text_as_the_in_process_tool(store, tmp_path, chunks):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import knowledge as tool

    emb = _Embedder()
    _fill(store, emb, chunks)
    db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    db.touch()
    for query in _QUERIES:
        expected_rows = _main_rows(store, emb, query, 3)
        expected = tool._render({"results": expected_rows, "available": True}, query, None)
        with (
            patch.object(mcp_core, "config_dir", return_value=tmp_path),
            patch.object(mcp_core, "_post", gateway_post(store, embedder=emb)),
        ):
            got = mcp_core._call_tool_inner("local_knowledge_search", {"query": query})
        assert got == expected, query


def test_an_empty_library_answers_without_an_embed(store):
    emb = _Embedder()
    assert _answer(store, emb, "quorum") == {"results": [], "available": True}
    assert emb.calls == []


def test_a_library_without_vectors_in_the_scope_answers_without_an_embed(store):
    emb = _Embedder()
    _fill(store, emb, 6)
    store.add_item("plain", "quorum without a vector", "chunk", namespace="bare")
    answer = _answer(store, emb, "quorum", namespace="bare")
    assert [r["title"] for r in answer["results"]] == ["plain"]
    assert emb.calls == []


def test_the_retriever_itself_skips_the_embed_with_no_candidate(store):
    emb = _Embedder()
    embed_fn, embed_sig = vector_leg(emb)
    HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig).search("quorum")
    assert emb.calls == []


def test_a_filled_library_embeds_the_query_once(store):
    emb = _Embedder()
    _fill(store, emb, 30)
    _answer(store, emb, "quorum lease")
    assert emb.calls == ["quorum lease"]


def test_an_unavailable_model_answers_keyword_only(store):
    emb = _Embedder(available=False)
    _fill(store, emb, 30)
    answer = _answer(store, emb, "quorum lease")
    assert answer["available"] is False
    assert answer["results"]
    assert emb.calls == []


def test_only_the_embed_holds_an_embed_pool_slot(store, monkeypatch):
    """The SQL and the ranking run on a thread of their own, never in ``mc-embed``."""
    emb = _Embedder()
    _fill(store, emb, 30)
    pooled: list[str] = []
    real = agent_search.run_in_embed_pool

    async def recording(func, *args, **kwargs):
        pooled.append(getattr(func, "__name__", repr(func)))
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(agent_search, "run_in_embed_pool", recording)
    _answer(store, emb, "quorum lease")
    assert pooled == ["embed_in_space"]


def test_a_search_queued_past_the_wait_answers_without_the_vector_leg(store, monkeypatch):
    emb = _Embedder()
    _fill(store, emb, 30)

    async def saturated(func, *args, **kwargs):
        assert kwargs.get("_admission_timeout") == agent_search.EMBED_ADMISSION_SECS
        raise executors.EmbedAdmissionTimeout()

    monkeypatch.setattr(agent_search, "run_in_embed_pool", saturated)
    answer = _answer(store, emb, "quorum lease")
    assert answer["available"] is False
    assert emb.calls == []
    expected = _main_rows(store, None, "quorum lease", 3)
    assert answer["results"] == expected


def test_the_mcp_tool_never_loads_a_model(store, tmp_path):
    """A search from the tool reaches no embedder in its own process."""
    from kiro_crew import embeddings, mcp_core
    from kiro_crew.knowledge import embedder as knowledge_embedder

    gateway_emb = _Embedder()
    _fill(store, gateway_emb, 30)
    db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    db.touch()
    with (
        patch.object(mcp_core, "config_dir", return_value=tmp_path),
        patch.object(mcp_core, "_post", gateway_post(store, embedder=gateway_emb)),
        patch.object(embeddings, "get_shared_embedder") as shared,
        patch.object(knowledge_embedder, "create_embedder_from_config") as built,
    ):
        text = mcp_core._call_tool_inner("local_knowledge_search", {"query": "quorum lease"})
    assert "Knowledge Library" in text
    assert gateway_emb.calls == ["quorum lease"]
    shared.assert_not_called()
    built.assert_not_called()
    assert not hasattr(mcp_core, "create_embedder_from_config")


def test_the_admission_wait_leaves_the_embed_room():
    """A search queued past admission answers well before the tool stops waiting."""
    from kiro_crew.mcp_tools import knowledge as knowledge_tools

    assert agent_search.EMBED_ADMISSION_SECS + 20 <= knowledge_tools._SEARCH_TIMEOUT_SECS


class _Watched(_Embedder):
    """An embedder that records what touched it, and from which thread."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.touched: list[tuple[str, str]] = []
        self.loop_thread = threading.current_thread().name

    def _note(self, what: str) -> None:
        self.touched.append((what, threading.current_thread().name))

    @property
    def model(self) -> str:  # type: ignore[override]
        self._note("signature")
        return "fake-embed"

    def prefetch(self) -> None:
        self._note("prefetch")

    def is_available(self) -> bool:
        self._note("availability")
        return super().is_available()

    async def is_available_async(self) -> bool:
        raise AssertionError("the availability check runs inside the admitted embed")

    def availability_without_load(self) -> bool:
        self._note("without_load")
        return self.available


def test_the_availability_check_shares_the_embeds_one_admission_wait(store, monkeypatch):
    """A pool still busy at the deadline answers keyword and graph rows; nothing waits
    for the model outside that one admission."""
    emb = _Watched()
    _fill(store, emb, 30)
    emb.touched.clear()
    admitted: list[object] = []

    async def saturated(func, *args, **kwargs):
        admitted.append(kwargs.get("_admission_timeout"))
        raise executors.EmbedAdmissionTimeout()

    monkeypatch.setattr(agent_search, "run_in_embed_pool", saturated)
    answer = _answer(store, emb, "quorum lease")
    assert admitted == [agent_search.EMBED_ADMISSION_SECS]
    assert answer["available"] is False
    assert answer["results"] == _main_rows(store, None, "quorum lease", 3)
    assert [what for what, _ in emb.touched] == ["signature"]


def test_no_model_work_on_the_loop_and_none_without_vectors_to_score(store):
    """The signature is read on a thread; with no stored vector nothing asks the model,
    and nothing prefetches it."""
    emb = _Watched()
    store.add_item("plain", "quorum without a vector", "chunk")
    answer = _answer(store, emb, "quorum")
    assert [r["title"] for r in answer["results"]] == ["plain"]
    assert [what for what, _ in emb.touched] == ["signature", "without_load"]
    assert all(thread != emb.loop_thread for _, thread in emb.touched)
    assert emb.calls == []


def test_an_embed_that_answers_nothing_is_reported_keyword_only(store):
    emb = _Embedder()
    _fill(store, emb, 30)
    emb.embed = lambda text, **kw: None  # type: ignore[method-assign]
    answer = _answer(store, emb, "quorum lease")
    assert answer["available"] is False
    assert answer["results"] == _main_rows(store, None, "quorum lease", 3)


def test_a_model_switched_while_the_search_waited_scores_no_vectors(store):
    """The query vector must come from the space the stored rows were read in."""
    emb = _Embedder()
    _fill(store, emb, 30)
    real_embed = emb.embed

    def embed_then_switch(text, **kw):
        vec = real_embed(text, **kw)
        type(emb).model = "another-model"  # the owner picked a same-width model
        return vec

    emb.embed = embed_then_switch  # type: ignore[method-assign]
    try:
        answer = _answer(store, emb, "quorum lease")
    finally:
        type(emb).model = "fake-embed"
    assert answer["available"] is False
    assert answer["results"] == _main_rows(store, None, "quorum lease", 3)


def test_with_nothing_to_score_a_model_that_cannot_load_still_says_keyword_only(store):
    emb = _Watched(available=False)
    store.add_item("plain", "quorum without a vector", "chunk")
    answer = _answer(store, emb, "quorum")
    assert answer["available"] is False
    assert emb.calls == []


def test_availability_without_load_never_probes_the_model(monkeypatch):
    """No cached verdict, the model out of memory and not loadable: False, and no
    embed (the probe ``is_available`` would send) reaches the backend."""
    from kiro_crew.knowledge import embedder as knowledge_embedder

    class _Backend:
        model_id = "fake"
        dim = 16
        embeds = 0

        def is_ready(self):
            return False

        def can_load_on_demand(self):
            return False

        def embed(self, *_a, **_k):
            _Backend.embeds += 1
            return None

    monkeypatch.setattr(knowledge_embedder._embeddings, "get_shared_embedder", _Backend)
    emb = knowledge_embedder.InProcessEmbedder()
    assert emb.availability_without_load() is False
    assert _Backend.embeds == 0


class _Busy(_Embedder):
    """The model's queue is full for the first *busy* embeds, then takes the query."""

    def __init__(self, busy: int, *, refused: bool = True) -> None:
        super().__init__()
        self.busy = busy
        self.refused = refused

    def embed(self, text, *, priority=PRIORITY_NORMAL):
        from kiro_crew import embeddings

        if len(self.calls) < self.busy:
            self.calls.append(text)
            # Read by name, so the tests also run (and fail) on code without the wait.
            flag = getattr(embeddings, "embed_queue_refused", None)
            if self.refused and flag is not None:
                flag.set(True)
            return None
        return super().embed(text, priority=priority)


@pytest.fixture
def quick_retry(monkeypatch):
    monkeypatch.setattr(
        agent_search,
        "QUEUE_RETRY_SECS",
        0.005,  # flake-ok: a retry gap; tests count tries
        raising=False,
    )


def test_a_full_queue_waits_for_a_place_and_then_embeds(store, quick_retry):
    emb = _Busy(busy=3)
    _fill(store, emb, 30)
    emb.calls.clear()
    answer = _answer(store, emb, "quorum lease")
    assert emb.calls == ["quorum lease"] * 4
    assert answer["available"] is True
    assert answer["results"] == _main_rows(store, _Embedder(), "quorum lease", 3)


def test_a_queue_still_full_at_the_bound_answers_keyword_only(store, quick_retry, monkeypatch):
    monkeypatch.setattr(
        agent_search,
        "QUEUE_WAIT_SECS",
        0.05,  # flake-ok: the queue never frees; any bound ends it
        raising=False,
    )
    emb = _Busy(busy=10**6)
    _fill(store, emb, 30)
    emb.calls.clear()
    answer = _answer(store, emb, "quorum lease")
    assert answer["available"] is False
    assert answer["results"] == _main_rows(store, None, "quorum lease", 3)


def test_a_model_that_cannot_embed_answers_at_once(store, quick_retry):
    """None without a queue refusal (no model, a failed or switched one): no wait."""
    emb = _Busy(busy=10**6, refused=False)
    _fill(store, emb, 30)
    emb.calls.clear()
    answer = _answer(store, emb, "quorum lease")
    assert emb.calls == ["quorum lease"]
    assert answer["available"] is False


def test_a_waiting_search_holds_no_embed_pool_slot(store, quick_retry, monkeypatch):
    """Between tries the search sleeps on the loop, outside the pool."""
    emb = _Busy(busy=3)
    _fill(store, emb, 30)
    inside = 0
    seen_while_sleeping: list[int] = []
    real_pool = agent_search.run_in_embed_pool
    real_sleep = asyncio.sleep

    async def pool(func, *args, **kwargs):
        nonlocal inside
        inside += 1
        try:
            return await real_pool(func, *args, **kwargs)
        finally:
            inside -= 1

    async def sleep(delay, *args, **kwargs):
        seen_while_sleeping.append(inside)
        return await real_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(agent_search, "run_in_embed_pool", pool)
    monkeypatch.setattr(agent_search, "asyncio", asyncio_with_sleep(sleep))
    assert _answer(store, emb, "quorum lease")["available"] is True
    assert seen_while_sleeping == [0, 0, 0]


def test_a_cancelled_search_stops_waiting(store, quick_retry, monkeypatch):
    """Cancelled while it waits for a place, the search tries no more."""
    emb = _Busy(busy=10**6)
    _fill(store, emb, 30)

    async def run() -> int:
        loop = asyncio.get_running_loop()
        waiting = loop.create_future()

        async def sleep(delay, *args, **kwargs):
            # Waits until cancelled, so the search cannot try again on a slow host.
            waiting.set_result(None)
            await loop.create_future()

        monkeypatch.setattr(agent_search, "asyncio", asyncio_with_sleep(sleep))
        task = asyncio.create_task(
            agent_search.answer(
                store, emb, "quorum lease", 3, source_id=None, namespace=None, scope=EVERYTHING
            )
        )
        await await_until(waiting, what="the search waits for a place")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return len(emb.calls)

    assert asyncio.run(run()) == 1
