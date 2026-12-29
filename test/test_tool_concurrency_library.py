"""The bench's Knowledge Library (test/perf/tool_concurrency/make_store.py)."""

from __future__ import annotations

import importlib.util
import sqlite3
from contextlib import closing

from source_corpus import repo_root


class _Embedder:
    model, dim, content_budget = "bench-test", 4, 1000

    def embed_for_item(self, title, summary, content=None):
        return [0.5, 0.5, 0.5, float(len(content or ""))]


def test_the_library_stamps_every_chunk_with_the_search_embedding_space(tmp_path, monkeypatch):
    from kiro_crew.knowledge import embedder

    path = repo_root() / "test" / "perf" / "tool_concurrency" / "make_store.py"
    spec = importlib.util.spec_from_file_location("tool_concurrency_make_store", path)
    assert spec and spec.loader
    make_store = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_store)
    monkeypatch.setattr(embedder, "InProcessEmbedder", _Embedder)
    chunks = [("page one", "first paragraph"), ("page two", "second paragraph text")]

    assert make_store._library(tmp_path / "knowledge.db", chunks) == 2

    signature = embedder.embedder_signature(_Embedder())
    with closing(sqlite3.connect(tmp_path / "knowledge.db")) as conn:
        rows = conn.execute("SELECT title, embedding_sig, source_id FROM items").fetchall()
    assert sorted(title for title, _, _ in rows) == ["page one", "page two"]
    assert {sig for _, sig, _ in rows} == {signature}
    assert len({source for _, _, source in rows}) == 1
