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
from unittest.mock import patch

import pytest
from knowledge_agent_search_helpers import gateway_post

from kiro_crew import executors
from kiro_crew.embeddings import PRIORITY_NORMAL
from kiro_crew.knowledge import agent_search, audience
from kiro_crew.knowledge.audience import EVERYTHING
from kiro_crew.knowledge.embedder import embedder_signature, floats_to_bytes
from kiro_crew.knowledge.retrieval import HybridRetriever, vector_leg
from kiro_crew.knowledge.store import KnowledgeStore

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
    assert pooled == ["embed"]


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
