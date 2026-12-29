"""A hybrid search reads its fused candidates' rows in one statement.

``HybridRetriever.search`` resolves every fused candidate before it ranks them:
the recency tie-break and the result rows read the same item. These tests pin
that the candidates' rows come from one read per chunk of ids rather than one
``get_item`` (``SELECT *`` plus a base64 copy of the stored embedding) per
candidate, and that the rows a search returns keep their fields and order.

The ``store`` fixture comes from ``knowledge_helpers.py``.
"""

from __future__ import annotations

import re

from knowledge_helpers import store_fixture  # noqa: F401

from kiro_crew.knowledge import retrieval
from kiro_crew.knowledge.embedder import floats_to_bytes
from kiro_crew.knowledge.retrieval import ANY_EMBEDDING_SPACE, HybridRetriever

_ITEM_READ = re.compile(r"\bFROM items\s+WHERE id\b")


def _vec(i: int) -> list[float]:
    return [float((i * 7 + k * 13) % 17 - 8) or 1.0 for k in range(8)]


def _library(store, n: int) -> HybridRetriever:
    sid = store.add_source("docs", "local_folder", "/x/docs")
    for i in range(n):
        store.add_item(
            f"doc {i}",
            f"alpha topic {i}" if i % 2 else f"beta note {i}",
            "doc",
            source_id=sid,
            summary=None if i % 3 else f"summary {i}",
            embedding=floats_to_bytes(_vec(i)),
        )
    return HybridRetriever(store, embedder=lambda q: _vec(3), embed_sig=ANY_EMBEDDING_SPACE)


def _item_reads_for_one_search(store, retriever, query: str, limit: int):
    statements: list[str] = []
    store.db.set_trace_callback(statements.append)
    try:
        results = retriever.search(query, limit=limit)
    finally:
        store.db.set_trace_callback(None)
    return sum(1 for s in statements if _ITEM_READ.search(s)), results


def test_one_search_reads_its_candidates_rows_in_one_statement(store):
    retriever = _library(store, 120)
    retriever.search("alpha topic", limit=5)

    reads, results = _item_reads_for_one_search(store, retriever, "alpha topic", limit=5)

    assert 5 <= len(results) <= 6
    assert reads == 1, (
        f"{reads} item-row reads for one search returning {len(results)} rows; "
        "one read of the fused candidates' ids answers it"
    )


def test_result_rows_keep_their_fields_and_ranking(store):
    retriever = _library(store, 40)

    results = retriever.search("alpha topic", limit=8)

    assert len(results) >= 8
    first = results[0]
    assert list(first)[:7] == ["id", "title", "summary", "content", "score", "source", "match_type"]
    by_id = {r["id"]: store.get_item(r["id"]) for r in results}
    for row in results:
        item = by_id[row["id"]]
        assert (row["title"], row["summary"], row["content"], row["source"]) == (
            item["title"],
            item["summary"],
            item["content"],
            item["source_id"],
        )
    scores = [r["score"] for r in results[:8]]
    assert scores == sorted(scores, reverse=True)


def test_candidates_past_one_chunk_read_in_chunks_with_the_same_results(store, monkeypatch):
    retriever = _library(store, 60)
    whole = retriever.search("alpha topic", limit=40)
    chunk = 7
    monkeypatch.setattr(retrieval, "_CANDIDATE_IN_CHUNK", chunk)

    statements: list[str] = []
    store.db.set_trace_callback(statements.append)
    try:
        chunked = retriever.search("alpha topic", limit=40)
    finally:
        store.db.set_trace_callback(None)

    reads = [s for s in statements if _ITEM_READ.search(s)]
    assert len(reads) > 1
    assert all(0 < len(re.findall(r"'[^']*'", s)) <= chunk for s in reads)
    assert chunked == whole


def test_an_equal_score_tie_ranks_the_newer_item_first(store, monkeypatch):
    sid = store.add_source("docs", "local_folder", "/x/docs")
    older = store.add_item("older", "alpha", "doc", source_id=sid)
    newer = store.add_item("newer", "alpha", "doc", source_id=sid)
    store.db.execute("UPDATE items SET updated_at = ? WHERE id = ?", ("2026-01-01T00:00:00", older))
    store.db.execute("UPDATE items SET updated_at = ? WHERE id = ?", ("2026-06-01T00:00:00", newer))
    retriever = HybridRetriever(store)
    monkeypatch.setattr(retriever, "_keyword_search", lambda *a, **k: [(older, 1.0)])
    monkeypatch.setattr(retriever, "_graph_search", lambda *a, **k: [(newer, 1.0)])
    monkeypatch.setattr(retriever, "_vector_search", lambda *a, **k: [])

    results = retriever.search("alpha", limit=2)

    assert [r["id"] for r in results] == [newer, older]
    assert results[0]["score"] == results[1]["score"]
