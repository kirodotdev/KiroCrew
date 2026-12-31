"""A timed ``memory_recall`` finds the episodes written in its window.

``since``/``until`` keep what was written in ``[since, until)``, and ``as_of`` keeps what
was true then, which for an undated episode means written by then. Every search tier
cuts its ranked list to a limit, so the time filters apply before that cut: applied
after it, a store holding more matching episodes outside the window than the limit
(newer ones rank first) answers with none, or only some, of the episodes inside it.
A window holding more matches than the limit still returns only the limit, and one
holding as many as a search keeps is answered from inside it by the tier that reads it
first, the FAISS one too. Each store is read by vector, by vector through the FAISS
accelerator (an exact inner-product stand-in), and by words alone. The tests count the
episodes a recall returns and compare their texts; they wait on no clock and hold on any date.
"""

from __future__ import annotations

import types

import numpy as np
import pytest
from member_memory_helpers import declare_v2_store
from member_memory_helpers import env as _member_env

from kiro_crew import memory_stores
from kiro_crew import vector_memory as vm
from kiro_crew.memory_recall_filters import as_of_now, parse_filters
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

env = _member_env


class _FlatIP:
    """``faiss.IndexFlatIP``: exact inner product over the added rows."""

    def __init__(self, dim: int) -> None:
        self.rows = np.zeros((0, dim), dtype=np.float32)

    @property
    def ntotal(self) -> int:
        return len(self.rows)

    def add(self, vectors) -> None:
        self.rows = np.vstack([self.rows, vectors])

    def search(self, query, k: int):
        sims = self.rows @ query.reshape(-1)
        order = np.argsort(-sims, kind="stable")[:k]
        return sims[order].reshape(1, -1), order.reshape(1, -1)


@pytest.fixture(autouse=True)
def _isolated(_floor_monkeypatch):
    """Keep these tests off the ambient environment's session and memory roots."""


@pytest.fixture(params=["v1", "v1-faiss", "v1-words", "v2", "v2-words"])
def store(request, tmp_path, monkeypatch):
    """A store holding :func:`_fill`'s episodes, and the August ones among them."""
    root = tmp_path / "memory_stores"
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: root)
    # Written without the FAISS dedup, which would refuse the October copies.
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    if request.param.startswith("v2"):
        tier = open_member_database(
            declare_v2_store(tmp_path, "member-alice") / "memory.db",
            member_id="alice",
            store_id="member-alice",
            embedding_dim=2,
        )
    else:
        rates = {"default": 0.0}  # no fade by age, as on V2, so the ranking holds on any date
        tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2, decay_rates=rates)
        tier.init()
    august = _fill(tier)
    if request.param == "v1-faiss":
        monkeypatch.setattr(vm, "faiss", types.SimpleNamespace(IndexFlatIP=_FlatIP), raising=False)
        monkeypatch.setattr(vm, "_HAS_FAISS", True)
        assert tier.build_faiss_index() == len(august) + tier._episodic_limit * 8
    tier.embed_fn = None if request.param.endswith("words") else (lambda _query: [1, 0])
    yield tier, august
    tier.close()


def _episode(store, text: str, written: str, embedding: list[float], importance=0.5) -> None:
    assert store.write_episodic(text, embedding=embedding, importance=importance)
    row = store.db.execute(
        f"SELECT id FROM {store._epi_rel} WHERE text = ?{store._epi_guard}", (text,)
    ).fetchone()
    store.db.execute(f"UPDATE {store._epi_rel} SET created_at=? WHERE id=?", (written, row[0]))
    store.db.commit()
    store._invalidate_episodic_scoring()


def _filters(**raw):
    filters, warning = parse_filters(raw)
    assert warning == "" and filters is not None
    return filters


def _texts(result: dict) -> list[str]:
    return sorted(row["text"] for row in result["retrieval"]["episodes"])


def _fill(store) -> list[str]:
    """Three August episodes, then eight times ``episodic_limit`` newer October ones that
    match the same words (a Bot's store after a busy month), sit nearer the query and matter
    more. October outranks August on every tier; a cut before the window keeps one at most."""
    august = []
    for i in range(3):
        text = f"launch plan reviewed with team{i:03d} in august"
        _episode(store, text, f"2026-08-{i + 2:02d}T12:00:00+00:00", [0.9, 0.3], 0.4)
        august.append(text)
    for i in range(store._episodic_limit * 8):
        _episode(
            store,
            f"launch plan reviewed with team{100 + i:03d} in october",
            f"2026-10-{(i % 28) + 1:02d}T12:{i % 60:02d}:00+00:00",
            [1, 0],
        )
    return sorted(august)


@pytest.mark.parametrize(
    "window",
    [
        {"since": "2026-08-01", "until": "2026-09-01"},
        {"until": "2026-09-01"},
        {"as_of": "2026-09-01"},
    ],
    ids=["since-until", "until", "as-of"],
)
def test_a_timed_recall_finds_every_episode_written_in_its_window(store, window):
    tier, august = store
    result = tier.recall("launch plan", cap=3000, filters=_filters(**window))
    assert _texts(result) == august


def test_a_window_holding_more_matches_than_the_limit_returns_the_limit(store):
    tier, _ = store
    texts = _texts(tier.recall("launch plan", cap=3000, filters=_filters(since="2026-10-01")))
    assert len(texts) == tier._episodic_limit
    assert all(text.endswith("in october") for text in texts)


def test_a_window_that_fills_a_search_answers_from_the_window(store, monkeypatch):
    """Four times the limit more August episodes: a search keeps that many, so the first
    tier finds enough inside the window and answers without handing the recall on."""
    tier, august = store
    more = tier._episodic_limit * 4
    with monkeypatch.context() as patch:
        # Written without the FAISS dedup, which would refuse these copies too.
        patch.setattr(vm, "_HAS_FAISS", False)
        patch.setattr(tier, "_faiss_index", None)
        for i in range(more):
            _episode(
                tier,
                f"launch plan reviewed with team{200 + i:03d} in august",
                f"2026-08-{(i % 28) + 1:02d}T13:{i % 60:02d}:00+00:00",
                [0.9, 0.3],
                0.4,
            )
    if tier._faiss_index is not None:
        assert tier.build_faiss_index() == len(august) + more + tier._episodic_limit * 8
    texts = _texts(tier.recall("launch plan", cap=3000, filters=_filters(until="2026-09-01")))
    assert len(texts) == tier._episodic_limit
    assert all(text.endswith("in august") for text in texts)


def test_the_window_ends_with_the_call(store):
    tier, _ = store
    before = _texts(tier.recall("launch plan", cap=3000))
    tier.recall("launch plan", cap=3000, filters=_filters(as_of="2026-09-01"))
    assert as_of_now() is None
    assert _texts(tier.recall("launch plan", cap=3000)) == before
