"""A recall that wanted the question's vector and got none tells the agent so."""

from __future__ import annotations

from kiro_crew.vector_memory import VectorMemoryStore

# The agent's note, worded as local_knowledge_search's.
WORDS_ONLY_NOTICE = "Vector path unavailable; keyword results only."


def _store(tmp_path, embed_fn):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    store.embed_fn = embed_fn
    return store


def test_a_recall_without_the_query_vector_says_words_only(tmp_path):
    store = _store(tmp_path, lambda *_args, **_kwargs: None)
    assert store.recall("where do we cut versions").get("recall_notice") == WORDS_ONLY_NOTICE


def test_a_recall_with_the_query_vector_has_no_notice(tmp_path):
    store = _store(tmp_path, lambda *_args, **_kwargs: [1.0, 0.0])
    assert "recall_notice" not in store.recall("where do we cut versions")


def test_no_notice_when_no_vector_was_wanted(tmp_path):
    assert "recall_notice" not in _store(tmp_path, None).recall("where do we cut versions")
    assert "recall_notice" not in _store(tmp_path, lambda *_a, **_k: None).recall("  ")
