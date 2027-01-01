"""A recall that wanted the question's vector and got none tells the agent so."""

from __future__ import annotations

from kiro_crew.vector_memory import VectorMemoryStore, _RecallSpaceChanged

# The agent's note, worded as local_knowledge_search's.
WORDS_ONLY_NOTICE = "Vector path unavailable; keyword results only."


def _store(opened, tmp_path, embed_fn, name="memory.db"):
    store = opened(VectorMemoryStore(db_path=tmp_path / name, embedding_dim=2))
    store.init()
    store.embed_fn = embed_fn
    return store


def test_a_recall_without_the_query_vector_says_words_only(opened, tmp_path):
    store = _store(opened, tmp_path, lambda *_args, **_kwargs: None)
    assert store.recall("where do we cut versions").get("recall_notice") == WORDS_ONLY_NOTICE


def test_a_recall_with_the_query_vector_has_no_notice(opened, tmp_path):
    store = _store(opened, tmp_path, lambda *_args, **_kwargs: [1.0, 0.0])
    assert "recall_notice" not in store.recall("where do we cut versions")


def test_a_space_change_retry_on_words_says_words_only(opened, tmp_path, monkeypatch):
    store = _store(opened, tmp_path, lambda *_args, **_kwargs: [1.0, 0.0])
    vectors = []

    def check(query):
        # The space moves once, after the first attempt got the question's vector.
        if query is not None:
            vectors.append(query.vector)
            if query.vector is not None:
                raise _RecallSpaceChanged

    monkeypatch.setattr(store, "_check_recall_query", check)
    result = store.recall("where do we cut versions")
    assert vectors and vectors[0] is not None, "the first attempt had no vector to lose"
    assert None in vectors, "the retry did not run on words"
    assert result.get("recall_notice") == WORDS_ONLY_NOTICE


def test_no_notice_when_no_vector_was_wanted(opened, tmp_path):
    assert "recall_notice" not in _store(opened, tmp_path, None).recall("where do we cut versions")
    blank = _store(opened, tmp_path, lambda *_a, **_k: None, "blank.db")
    assert "recall_notice" not in blank.recall("  ")
