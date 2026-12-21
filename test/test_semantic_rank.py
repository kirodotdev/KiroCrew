"""The array rung of the V1 fact ranking returns exactly what the per-row loop returns.

``semantic_rank.rank_resident`` scores a resident set in one pass of array
arithmetic and builds result rows only as they are read. Each test runs the same
store through it and through the loop (the rung answering ``None``, with the
per-row dot forced), and compares rows, order, scores and float bits.
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import numpy as np
import pytest

from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import semantic, semantic_rank

_DIM = 16
_WORDS = ["tokyo", "paris", "deploy", "pipeline", "memory", "recall", "rust", "python", "gate"]


def _embed(text: str) -> list[float]:
    """Deterministic, text-dependent, not normalized (rows carry their own norm)."""
    digest = hashlib.sha256(text.encode()).digest()
    return [(b - 128) / 64.0 for b in digest[:_DIM]]


@pytest.fixture
def make_store(tmp_path: Path, opened):
    """A store built on demand and closed at teardown, whichever way the test ends."""

    def _make(*, vectors: bool = True) -> VectorMemoryStore:
        store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=_DIM))
        store.init()
        store.embed_fn = _embed if vectors else None
        return store

    return _make


def _seed(store: VectorMemoryStore, n: int) -> None:
    for i in range(n):
        value = f"{_WORDS[i % len(_WORDS)]} {_WORDS[(i * 5) % len(_WORDS)]} note {i % 7}"
        assert store.set_semantic(f"project.item_{i}.fact", value, 1.0, "user_explicit") is None


def _loop(store: VectorMemoryStore, monkeypatch, query: str) -> list[dict]:
    """The per-row loop on the same resident set, with the per-row dot."""
    with monkeypatch.context() as m:
        m.setattr(semantic_rank, "rank_resident", lambda *a, **k: None)
        m.setattr(semantic, "_vecdot_exact", False)
        return store._semantic_candidates_v1(query)


def _bits(rows: list[dict]) -> list[tuple]:
    return [(r["key"], repr(r["retrieval"]["score"]), repr(r["retrieval"]["cosine"])) for r in rows]


def _assert_same(store: VectorMemoryStore, monkeypatch, query: str) -> list[dict]:
    calls = []
    real = semantic_rank.rank_resident
    monkeypatch.setattr(
        semantic_rank, "rank_resident", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    fast = store._semantic_candidates_v1(query)
    lazy = store._semantic_candidates_v1(query, lazy=True)
    monkeypatch.setattr(semantic_rank, "rank_resident", real)
    assert calls == [1, 1], "the resident set did not reach the array rung"
    assert isinstance(lazy, semantic_rank.RankedRows)
    reference = _loop(store, monkeypatch, query)
    assert fast == reference
    assert list(lazy) == reference
    assert _bits(fast) == _bits(reference)
    return fast


_QUERIES = ["tokyo deploy", "rust recall memory note", "gate", "nothing matches zzz", "the a"]


@pytest.mark.parametrize("query", _QUERIES)
def test_vector_ranking_matches_the_loop(make_store, monkeypatch, query: str) -> None:
    store = make_store()
    _seed(store, 120)
    # A row with no vector and one of another width score 0.0 on the vector term.
    store.db.execute(
        "UPDATE semantic_memory SET embedding = NULL WHERE key = 'project.item_3.fact'"
    )
    store.db.execute(
        "UPDATE semantic_memory SET embedding = ? WHERE key = 'project.item_4.fact'",
        (struct.pack("4f", 1.0, 0.0, 0.0, 0.0),),
    )
    store.db.commit()
    store._semantic_scoring = None
    _assert_same(store, monkeypatch, query)


@pytest.mark.parametrize("query", _QUERIES)
def test_keyword_only_ties_order_by_updated_at_then_key(
    make_store, monkeypatch, query: str
) -> None:
    store = make_store(vectors=False)
    _seed(store, 90)
    # Many equal keyword scores, and equal timestamps among them, so the order
    # rests on the (updated_at, key) tie-break.
    store.db.execute(
        "UPDATE semantic_memory SET updated_at = '2026-01-01T00:00:00+00:00' "
        "WHERE CAST(substr(key, 14) AS INTEGER) % 3 = 0"
    )
    store.db.commit()
    store._semantic_scoring = None
    fast = _assert_same(store, monkeypatch, query)
    if query == "gate":
        scores = [r["retrieval"]["score"] for r in fast]
        assert len(set(scores)) < len(scores), "the case must hold ties"


def test_ineligible_rows_are_left_out_on_both_rungs(make_store, monkeypatch) -> None:
    store = make_store()
    _seed(store, 40)
    store.db.execute(
        "UPDATE memory_record_meta SET status = 'forgotten' "
        "WHERE record_id IN ('key:project.item_0.fact', 'key:project.item_9.fact')"
    )
    store.db.execute(
        "UPDATE memory_record_meta SET valid_until = '2000-01-01T00:00:00+00:00' "
        "WHERE record_id = 'key:project.item_18.fact'"
    )
    store.db.commit()
    fast = _assert_same(store, monkeypatch, "tokyo note")
    keys = {r["key"] for r in fast}
    assert keys.isdisjoint(
        {"project.item_0.fact", "project.item_9.fact", "project.item_18.fact"}
    ), "an ineligible fact was returned"


def test_an_identity_label_changed_since_the_index_build(make_store, monkeypatch) -> None:
    store = make_store()
    _seed(store, 30)
    store._semantic_scoring = None
    store._semantic_candidates_v1("tokyo")  # builds the index with no identities
    real = store._fact_identities
    renamed = {"project.item_2.fact": {"subject": "Kyoto", "predicate": "trip", "scope": ""}}
    monkeypatch.setattr(store, "_fact_identities", lambda: {**real(), **renamed})
    fast = _assert_same(store, monkeypatch, "kyoto trip")
    row = next(r for r in fast if r["key"] == "project.item_2.fact")
    assert row["retrieval"]["matched_terms"] == ["trip"]
    assert row["identity"] == renamed["project.item_2.fact"]
    # Back to no identity: the misses kept for the renamed identities are not reused.
    monkeypatch.setattr(store, "_fact_identities", real)
    _assert_same(store, monkeypatch, "kyoto trip")


def test_the_key_text_cache_keeps_only_the_rows_own_identities(make_store, monkeypatch) -> None:
    store = make_store()
    _seed(store, 30)
    store._semantic_scoring = None
    real = store._fact_identities
    lesson = {"lesson.keep_it_short": {"subject": "replies", "predicate": "length", "scope": ""}}
    monkeypatch.setattr(store, "_fact_identities", lambda: {**real(), **lesson})
    _assert_same(store, monkeypatch, "tokyo deploy")
    held = store._semantic_scoring.derived[semantic_rank._KEY_TEXT_MISSES]
    assert "lesson.keep_it_short" not in held[1], "a lesson the set never ranks was kept"
    # An identity that appears for a row later is not answered from the kept misses.
    renamed = {"project.item_2.fact": {"subject": "Kyoto", "predicate": "trip", "scope": ""}}
    monkeypatch.setattr(store, "_fact_identities", lambda: {**real(), **lesson, **renamed})
    fast = _assert_same(store, monkeypatch, "kyoto trip")
    row = next(r for r in fast if r["key"] == "project.item_2.fact")
    assert row["retrieval"]["matched_terms"] == ["trip"]


def test_a_write_between_queries_keeps_the_rungs_equal(make_store, monkeypatch) -> None:
    store = make_store()
    _seed(store, 50)
    _assert_same(store, monkeypatch, "pipeline gate")
    assert (
        store.set_semantic("project.item_7.fact", "gate gate pipeline", 1.0, "user_explicit")
        is None
    )
    assert store.set_semantic("project.fresh.fact", "pipeline fresh", 1.0, "user_explicit") is None
    assert store._semantic_scoring is not None, "the writes patch the resident set"
    fast = _assert_same(store, monkeypatch, "pipeline gate")
    assert "project.fresh.fact" in [r["key"] for r in fast]


def test_a_vecdot_that_differs_falls_back_to_the_per_row_dot(make_store, monkeypatch) -> None:
    store = make_store()
    _seed(store, 40)
    real_chunk_dots = semantic._chunk_dots

    class _Numpy:
        """numpy, with a vecdot whose last bits differ.

        The fake computes the per-row dot itself, so the test runs on a NumPy 1.x
        install too, where ``np.vecdot`` does not exist.
        """

        def __getattr__(self, name):
            return getattr(np, name)

        @staticmethod
        def vecdot(a, b):
            per_row = np.array([float(vec @ b) for vec in a], dtype=np.float64)
            return per_row * (1 + 1e-12)

    monkeypatch.setattr(semantic, "_vecdot_exact", None)
    monkeypatch.setattr(
        semantic, "_chunk_dots", lambda _np, wide, q: real_chunk_dots(_Numpy(), wide, q)
    )
    fast = store._semantic_candidates_v1("tokyo deploy")
    assert semantic._vecdot_exact is False, "the check did not catch a differing vecdot"
    assert _bits(fast) == _bits(_loop(store, monkeypatch, "tokyo deploy"))


def test_lazy_rows_are_built_only_as_far_as_the_block_reads(make_store, monkeypatch) -> None:
    store = make_store()
    _seed(store, 400)
    built: list[int] = []
    sizes: list[int] = []
    real_init = semantic_rank.RankedRows.__init__

    def counting_init(self, order, build):
        sizes.append(len(order))
        real_init(self, order, lambda i: built.append(i) or build(i))

    monkeypatch.setattr(semantic_rank.RankedRows, "__init__", counting_init)
    context = store.get_semantic_context(query_text="tokyo deploy note", cap=300)
    assert context
    ranked = sizes[-1]
    assert ranked >= 300, "the case must rank most of the store"
    # cap 300 reads a 20-row window; eligibility may move it on by one more.
    assert len(built) <= 40, f"built {len(built)} of {ranked} ranked rows"
    # Recall's fit reads on past a full budget for a shorter row, so it may build
    # most rows; what it returns is the loop's.
    recalled = store.recall("tokyo deploy note", cap=600)
    assert recalled["retrieval"]["facts"]
    with monkeypatch.context() as m:
        m.setattr(semantic_rank, "rank_resident", lambda *a, **k: None)
        assert store.recall("tokyo deploy note", cap=600) == recalled


def test_ranked_rows_read_like_a_list() -> None:
    made = []

    def build(i: int) -> dict:
        made.append(i)
        return {"key": f"k{i}"}

    rows = semantic_rank.RankedRows([5, 3, 9], build)
    assert len(rows) == 3 and made == []
    assert rows[0] == {"key": "k5"} and rows[-1] == {"key": "k9"}
    assert rows[1:] == [{"key": "k3"}, {"key": "k9"}]
    assert rows[0] is rows[0], "a row read twice is the same dict"
    rows[0]["edited"] = True
    assert list(rows)[0]["edited"] is True
    assert made == [5, 9, 3], "each row is built once"
    with pytest.raises(IndexError):
        rows[3]
    with pytest.raises(IndexError):
        rows[-4]
    assert rows == [{"key": "k5", "edited": True}, {"key": "k3"}, {"key": "k9"}]
    assert [{"key": "k5", "edited": True}, {"key": "k3"}, {"key": "k9"}] == rows
    assert rows != [{"key": "k5"}]
    assert semantic_rank.RankedRows([], build) == []
