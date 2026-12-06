"""The local index answers the fact and the episode vector search of one recall
from one usearch search, and a write is never answered from the shared result."""

from __future__ import annotations

import random
import struct

import pytest

pytest.importorskip("usearch")

from kiro_crew.memory_index import EmbeddingSpace, IndexDoc, IndexQuery, StoreRef  # noqa: E402
from kiro_crew.memory_index.local import LocalIndex  # noqa: E402

DIM = 8
SPACE = EmbeddingSpace(signature="test", dim=DIM)


def _unit(values: list[float]) -> bytes:
    norm = sum(v * v for v in values) ** 0.5
    return struct.pack(f"{DIM}f", *(v / norm for v in values))


def _doc(rel: str, ident: str, vector: bytes) -> IndexDoc:
    kind = "fact" if rel == "semantic" else "episode"
    return IndexDoc((rel, ident), kind, vector, ident, ident, {"kind": kind, "rel": rel})


def _random_vector(rng: random.Random) -> bytes:
    return _unit([rng.uniform(-1.0, 1.0) for _ in range(DIM)])


def _index(rows: int = 300) -> LocalIndex:
    rng = random.Random(5)
    index = LocalIndex()
    index.open(StoreRef("s"), SPACE, {})
    docs = [
        _doc("semantic" if i % 3 == 0 else "episodic", f"r{i}", _random_vector(rng))
        for i in range(rows)
    ]
    index.upsert(docs, seq=1)
    return index


def _search(index: LocalIndex, vector: bytes, rel: str, k: int = 16) -> list[tuple]:
    hits = index.search(IndexQuery("vector", k, vector=vector, filters={"rel": rel}))
    return [(hit.ident, hit.score) for hit in hits]


class _CountingVectors:
    """The generation's usearch index, counting searches."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.searches = 0

    def search(self, *args, **kwargs):
        self.searches += 1
        return self.inner.search(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def __len__(self) -> int:
        return len(self.inner)

    def __contains__(self, key) -> bool:
        return key in self.inner


def test_shared_search_gives_the_same_hits_as_searching_alone():
    index = _index()
    rng = random.Random(9)
    for _ in range(20):
        query = _random_vector(rng)
        shared = [_search(index, query, "semantic"), _search(index, query, "episodic")]
        alone = []
        for rel in ("semantic", "episodic"):
            index._gen.nearest = None
            alone.append(_search(index, query, rel))
        assert shared == alone
        assert all(ident[0] == "semantic" for ident, _ in shared[0])
        assert all(ident[0] == "episodic" for ident, _ in shared[1])


def test_the_second_search_of_a_recall_reuses_the_first():
    index = _index()
    counting = _CountingVectors(index._gen.vectors)
    index._gen.vectors = counting
    query = _random_vector(random.Random(1))
    _search(index, query, "semantic")
    _search(index, query, "episodic")
    assert counting.searches == 1
    _search(index, _random_vector(random.Random(2)), "semantic")
    assert counting.searches == 2


def test_a_search_deeper_than_the_first_recall_depth_is_not_kept(monkeypatch):
    from kiro_crew.memory_index import local

    monkeypatch.setattr(local, "_NEAREST_KEEP_MAX", 32)
    index = _index()
    query = _random_vector(random.Random(4))
    _search(index, query, "semantic", k=4)  # 16 nearest: kept
    assert index._gen.nearest is not None
    _search(index, query, "semantic", k=16)  # 64 nearest: not kept
    assert index._gen.nearest is None


def test_a_write_after_a_search_is_seen_by_the_next_search():
    index = _index()
    query = _random_vector(random.Random(3))
    before = _search(index, query, "episodic")
    index.upsert([_doc("episodic", "new", query)], seq=2)
    after = _search(index, query, "episodic")
    assert after[0][0] == ("episodic", "new")
    assert after[0][1] == pytest.approx(1.0, abs=0.01)

    index.remove([("episodic", "new"), before[0][0]], seq=3)
    removed = {ident for ident, _ in _search(index, query, "episodic")}
    assert ("episodic", "new") not in removed
    assert before[0][0] not in removed
