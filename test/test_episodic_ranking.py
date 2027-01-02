"""An episode search reads only the rows its rerank reaches, and answers what reading all does.

The reference is the store's own scan, which reads every episode and scores it by itself. The
stores are generated from a seed and hold equal scores, texts that repeat each other,
ineligible episodes among the best ones, and non-ASCII text. Their vectors are ones whose
products every BLAS adds to the same cosine (``_exact``).
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import episodic_ranking, text_scoring
from kiro_crew.vector_memory_runtime.embedding import _EmbeddingVector

_DIM = 16
_NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
_WORDS = [
    *("deploy", "pipeline", "memory", "recall", "rust", "python", "tokyo", "paris", "café"),
    *("naïve", "東京", "메모리", "gateway", "x", "42", "the", "and", "chart", "table", "index"),
]
_TAGS = ["work", "Deploy", "café", "home", "東京"]
_BASE = np.where(np.random.default_rng(99).standard_normal(_DIM) < 0, -0.25, 0.25)


def _questions() -> list[list[float]]:
    """Of length one, which leaves the components as they are when the search normalizes."""
    signs = [np.where(np.arange(_DIM) < n, -1, 1) for n in (0, 1, 3, _DIM)]
    signs.append(np.where(np.random.default_rng(8).standard_normal(_DIM) < 0, -1, 1))
    return [(_BASE * sign).tolist() for sign in signs]


def _exact(vector: np.ndarray) -> np.ndarray:
    """*vector* at length one, in steps of 1/1024.

    Its products with a question are steps of 2**-12 and add up to less than two, so a
    float32 sum of them is exact in whatever order a BLAS adds.
    """
    return np.round(vector / np.linalg.norm(vector) * 1024) / 1024


def _vector(rng: np.random.Generator, i: int) -> bytes:
    """A vector between the first question's and a random one, some of them shared."""
    mix = [0.0, 0.05, 0.4, 0.9, 1.5, 4.0][i % 6]
    noise = np.zeros(_DIM) if i % 18 == 0 else rng.standard_normal(_DIM) * mix / 3
    vector = _BASE * (-1 if i % 31 == 30 else 1) + noise
    return _exact(vector).astype(np.float32).tobytes()


def _text(rnd: random.Random, i: int) -> str:
    if i % 7 == 0:
        return "deploy the gateway pipeline in 東京"
    words = [rnd.choice(_WORDS) for _ in range(rnd.randrange(1, 9))]
    return " ".join(words) * (60 if i % 11 == 0 else 1)


@pytest.fixture
def store(tmp_path: Path, opened, monkeypatch) -> VectorMemoryStore:
    """An empty store whose clock stands at ``_NOW``, closed when the test ends."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return _NOW

    monkeypatch.setattr(vm, "datetime", Clock)
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=_DIM))
    store.init()
    return store


def _fill(store: VectorMemoryStore, n: int, *, refused: bool = True) -> None:
    rng, rnd = np.random.default_rng(3), random.Random(3)
    for i in range(n):
        made = _NOW - timedelta(days=rnd.choice([0, 0, 3, 40, 400]), hours=i % 5)
        tags = rnd.sample(_TAGS, rnd.randrange(3))
        store.db.execute(
            "INSERT INTO episodic_memories (id, conversation_id, text, embedding, tags, "
            "importance, created_at, last_accessed_at, is_deleted) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                *(f"e{i:05d}", f"c{i % 9}", _text(rnd, i), _vector(rng, i), json.dumps(tags)),
                *(rnd.choice([0.5, 0.5, 0.9, 0.1]), made.isoformat(), made.isoformat()),
                int(i % 41 == 40),
            ),
        )
        for every, at, column, value in (
            (17, 1, "valid_from", "2026-01-02T00:00:00+00:00"),
            (13, 1, "valid_until", "2026-01-02T00:00:00+00:00"),
            (24, 12, "status", "forgotten"),
        ):
            if refused and i % every == at:
                store.db.execute(
                    "INSERT OR REPLACE INTO memory_record_meta (record_id, kind, revision, "
                    f"content_hash, updated_at, {column}) VALUES (?, 'episode', 1, '', '', ?)",
                    (f"e{i:05d}", value),
                )
    store.db.commit()


_OPTIONS: list[dict] = [
    {"relevance_filter": True},
    {"relevance_filter": True, "instructed": True},
    {},
    {"tag_filter": ["deploy", "東京"]},
    {"above_cosine": 0.85},
]


def _search(store, q: list[float], limit: int, mmr: bool, *, instructed=False, **options):
    """The search's answer, after checking it against the scan's."""
    question = _EmbeddingVector(q, (None, ""), instructed=instructed)

    def answer() -> list[dict]:
        rows = store._sqlite_vector_search(question, "", limit, mmr, **options)
        return [{**row, "last_accessed_at": ""} for row in rows]  # the search itself stamps it

    assert store._episodic_scoring_set(_DIM) is not None
    found = answer()
    with patch.object(store, "_episodic_scoring_set", return_value=None):
        assert found == answer()
    return found


@pytest.mark.parametrize("step", [1, 5, 64])
@pytest.mark.parametrize("n", [0, 1, 40, 700])
def test_the_answer_is_the_one_of_the_scan(store, monkeypatch, n: int, step: int) -> None:
    monkeypatch.setattr(episodic_ranking, "FIRST_READ", step)
    _fill(store, n)
    found = 0
    for q in _questions():
        for options in _OPTIONS:
            for limit, mmr in ((1, True), (6, True), (30, True), (6, False)):
                found += len(_search(store, q, limit, mmr, **options))
    assert found or n == 0


def test_the_pool_ends_where_the_one_of_the_scan_ends(store, monkeypatch) -> None:
    monkeypatch.setattr(text_scoring, "_MMR_MAX_POOL", 25)
    _fill(store, 300)
    for q in _questions():
        for options in _OPTIONS:
            _search(store, q, 40, True, **options)


def test_a_row_deleted_since_the_set_was_built_is_left_out(store) -> None:
    _fill(store, 200)
    scoring = store._episodic_scoring_set(_DIM)
    best = [row["id"] for row in _search(store, _questions()[0], 6, True, relevance_filter=True)]
    # The set is not told, as when the delete lands between the search's check and its read.
    store.db.execute("UPDATE episodic_memories SET is_deleted = 1 WHERE id IN (?, ?)", best[:2])
    store.db.commit()
    again = [row["id"] for row in _search(store, _questions()[0], 6, True, relevance_filter=True)]
    assert store._episodic_scoring_set(_DIM) is scoring
    assert len(again) == 6 and not set(best[:2]) & set(again)


@pytest.mark.parametrize("planted", [["nan"], ["inf"], ["-inf"], ["inf", "-inf", "nan"]])
def test_scores_that_are_no_number_rank_as_in_one_read(store, monkeypatch, planted) -> None:
    _fill(store, 120)
    question = _questions()[1]
    for i, value in enumerate(planted):
        # One component that is not zero, so the cosine is the planted value itself.
        vector = np.zeros(_DIM, dtype=np.float32)
        vector[0] = float(value) * np.sign(question[0])
        store.db.execute(
            "UPDATE episodic_memories SET embedding = ? WHERE id = ?",
            (vector.tobytes(), f"e{3 + 7 * i:05d}"),
        )
    store.db.commit()
    scoring = store._episodic_scoring_set(_DIM)
    for mmr in (True, False):
        answers = []
        for first_read in (5, 10**9):
            monkeypatch.setattr(episodic_ranking, "FIRST_READ", first_read)
            with np.errstate(invalid="ignore"):
                rows = store._rank_from_scoring_set(scoring, question, 6, mmr, None, False, _NOW)
            answers.append([row["id"] for row in rows])
        assert answers[0] == answers[1]


def test_a_timed_recall_drops_the_rows_outside_its_time(store) -> None:
    _fill(store, 400)
    limits = recall_filters.RecallFilters(
        since=_NOW - timedelta(days=41), until=_NOW - timedelta(days=2)
    )
    with recall_filters.as_of_scope(limits):
        assert len(_search(store, _questions()[0], 20, True, relevance_filter=True)) == 20


def test_a_search_reads_a_small_part_of_a_large_pool(store, monkeypatch) -> None:
    _fill(store, 3000, refused=False)
    scoring = store._episodic_scoring_set(_DIM)
    reads: list[int] = []

    def counted(*args, _fetch=store._fetch_all_locked, **options) -> list:
        rows = _fetch(*args, **options)
        reads.append(len(rows))
        return rows

    monkeypatch.setattr(store, "_fetch_all_locked", counted)
    for question in _questions():
        reads.clear()
        store._rank_from_scoring_set(scoring, question, 6, True, None, False, _NOW)
        # One or two slices, each one eligibility statement and one for the rows.
        assert 0 < sum(reads) <= 3 * episodic_ranking.FIRST_READ and len(reads) <= 4
