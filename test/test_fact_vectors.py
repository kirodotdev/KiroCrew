"""The resident fact vectors in one matrix: same bytes, same cosines.

``cosines`` is compared with the scorer that reads one row at a time. A BLAS may add the
terms of one dot in another order when the vector lies elsewhere in memory, so the values
have to be equal where every order gives the same sum (``_eighths``), and within the
rounding of a float64 sum elsewhere.
"""

from __future__ import annotations

import math
from contextlib import closing

import numpy as np
import pytest

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import (
    fact_vectors,
    one_step_reads,
    term_index,
    text_scoring,
)


@pytest.fixture(autouse=True)
def _small_sets(_floor_monkeypatch):
    _floor_monkeypatch.setattr(fact_vectors, "MIN_ROWS", 1)


def _blob(values) -> bytes:
    return np.asarray(values, dtype=np.float32).tobytes()


def _eighths(rng, width: int) -> np.ndarray:
    """A random vector in steps of 1/8: a sum of its products is exact in any order."""
    return np.round(rng.standard_normal(width) * 8) / 8


def _rows(blobs: list[bytes | None]) -> list[dict]:
    return [{"key": f"k{i}", "embedding": blob} for i, blob in enumerate(blobs)]


_FACTS = one_step_reads.PackedRows("key", "embedding", vector="embedding")


def _run(reader: fact_vectors.RowReader, blobs: list[bytes | None]) -> list[dict]:
    """Have *reader* collect the rows of a table that holds *blobs*."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE facts (key TEXT, embedding BLOB)")
        rows = [(row["key"], row["embedding"]) for row in _rows(blobs)]
        conn.executemany("INSERT INTO facts VALUES (?, ?)", rows)
        sql = "SELECT key, embedding FROM facts ORDER BY rowid"
        return _FACTS(conn, sql, (), reader.collect)


def _read(blobs: list[bytes | None]):
    reader = fact_vectors.RowReader(np)
    rows = _run(reader, blobs)
    return rows, reader.vectors


def _hard_vectors(rng, width: int) -> list[bytes | None]:
    """Vectors of *width* for a question drawn from the same generator."""
    base = rng.standard_normal(width)
    signs = np.where(np.arange(width) % 2 == 0, 1.0, -1.0)
    made: list = [
        base,
        -base,
        base * (1 + 1e-7 * rng.standard_normal(width)),
        base * signs,  # large terms that cancel
        np.zeros(width),
        base * 1e18,
        base * 1e-18,
        base * 1e-30,
        np.full(width, 1e-42),  # subnormal float32
        np.full(width, 3.0e38),
        np.concatenate([[np.inf], np.ones(width - 1)]),
        np.concatenate([[np.nan], np.ones(width - 1)]),
        np.eye(1, width, 0)[0],
    ]
    made += [rng.standard_normal(width) * 10.0 ** rng.integers(-6, 7) for _ in range(40)]
    with np.errstate(over="ignore", under="ignore"):
        blobs: list[bytes | None] = [_blob(vector) for vector in made]
    return [*blobs, None]


def _questions(rng, width: int) -> list[list[float]]:
    base = rng.standard_normal(width)
    return [
        base.tolist(),
        (base * 1e12).tolist(),
        (base * 1e-200).tolist(),
        (base * 1e200).tolist(),
        np.ones(width).tolist(),
        [0.0] * width,
        [float("inf"), *([1.0] * (width - 1))],
        [float("nan"), *([1.0] * (width - 1))],
        base[: width - 1].tolist(),  # another width
        [],
    ]


@pytest.mark.parametrize("width", [2, 7, 16, 384, 1024, 2560])
def test_cosines_are_the_per_row_scorer_s(width: int) -> None:
    rng = np.random.default_rng(width)
    blobs = _hard_vectors(rng, width)
    rows, vectors = _read(blobs)
    assert vectors is not None
    assert all("embedding" not in row for row in rows)
    # Two cosines of one pair, with the dot and both norms added in different orders.
    rounding = (4 * width + 8) * 2.0**-53
    for question in [*_questions(rng, width), rng.standard_normal(width).tolist()]:
        with np.errstate(all="ignore"):
            per_row = VectorMemoryStore._stored_similarity_scorer(question)
            want = [per_row({"embedding": blob}) for blob in blobs]
        got = vectors.cosines(range(len(blobs)), question).tolist()
        assert [math.isnan(x) for x in got] == [math.isnan(x) for x in want]
        assert all(abs(x - y) <= rounding for x, y in zip(got, want) if not math.isnan(y))


def test_cosines_of_exact_sums_are_the_per_row_scorer_s() -> None:
    """Every sum is exact, so both ways give the same double on any BLAS."""
    width = 1024
    rng = np.random.default_rng(width)
    blobs = [_blob(_eighths(rng, width) * 2.0**power) for power in range(-20, 21)]
    blobs += [_blob(np.zeros(width)), None]
    _rows_read, vectors = _read(blobs)
    for scale in (1.0, 2.0**40, 2.0**-40):
        question = (_eighths(rng, width) * scale).tolist()
        per_row = VectorMemoryStore._stored_similarity_scorer(question)
        want = [per_row({"embedding": blob}) for blob in blobs]
        assert vectors.cosines(range(len(blobs)), question).tolist() == want
        assert len(set(want)) > 10


@pytest.mark.parametrize(
    "odd", [_blob([1.0] * 5), b"", b"abc", "text"], ids=["width", "empty", "not-float", "text"]
)
@pytest.mark.parametrize("at", [0, 3, 7])
def test_a_table_with_an_odd_vector_keeps_every_vector_on_its_row(monkeypatch, odd, at) -> None:
    monkeypatch.setattr(fact_vectors, "MIN_ROWS", 3)
    monkeypatch.setattr(fact_vectors, "_BLOCK_BYTES", 64)  # the vectors span several blocks
    rng = np.random.default_rng(7)
    blobs: list = [_blob(rng.standard_normal(8)) for _ in range(8)]
    blobs[2] = None
    blobs[at] = odd
    rows, vectors = _read(blobs)
    assert vectors is None
    assert [row["embedding"] for row in rows] == blobs


def test_a_reader_called_again_starts_over() -> None:
    """A read that moves to another connection calls the same reader once more."""
    reader = fact_vectors.RowReader(np)
    _run(reader, [_blob([1.0, 2.0]), _blob([1.0])])
    assert reader.vectors is None
    _run(reader, [_blob([3.0, 4.0])])
    assert reader.vectors is not None and reader.vectors.blob(0) == _blob([3.0, 4.0])


def test_patches_match_a_fresh_read_and_leave_the_old_set_alone(monkeypatch) -> None:
    monkeypatch.setattr(fact_vectors, "_MIN_SPARE_SLOTS", 3)  # some patches run out of slots
    rng = np.random.default_rng(11)
    blobs: list[bytes | None] = [_blob(_eighths(rng, 8)) for _ in range(6)]
    _rows_read, vectors = _read(blobs)
    # Length one, so the question is exact in float32 as well.
    question = [0.5, 0.0, -0.5, 0.5, 0.0, 0.0, -0.5, 0.0]
    for step in range(40):
        before = (list(blobs), vectors, vectors.cosines(range(len(blobs)), question).tolist())
        drop = None if step % 4 == 0 else int(rng.integers(len(blobs)))
        new = None if step % 5 == 4 else (_blob(_eighths(rng, 8)) if step % 7 else None)
        added = step % 5 != 4
        vectors = vectors.patched(drop, {"embedding": new} if added else None)
        if drop is not None:
            del blobs[drop]
        if added:
            blobs.append(new)
        _again, fresh = _read(blobs)
        assert [vectors.blob(i) for i in range(len(blobs))] == blobs
        assert vectors.stored_bytes() == 32 * (len(blobs) - blobs.count(None))
        positions = range(len(blobs))
        assert (
            vectors.cosines(positions, question).tolist()
            == fresh.cosines(positions, question).tolist()
        )
        # A reader that still holds the earlier set reads that set's own rows.
        assert [before[1].blob(i) for i in range(len(before[0]))] == before[0]
        assert before[1].cosines(range(len(before[0])), question).tolist() == before[2]


def test_a_vector_of_another_width_is_not_patched_in() -> None:
    _rows_read, vectors = _read([_blob([1.0, 2.0])])
    assert vectors.patched(None, {"embedding": _blob([1.0])}) is None
    assert vectors.patched(0, {"embedding": "text"}) is None


def test_a_set_without_a_vector_takes_its_first_one() -> None:
    _rows_read, vectors = _read([None, None])
    assert vectors is not None and vectors.cosines([0, 1], [1.0, 0.0]).tolist() == [0.0, 0.0]
    grown = vectors.patched(0, {"embedding": _blob([2.0, 0.0])})
    assert grown.cosines([0, 1], [1.0, 0.0]).tolist() == [0.0, 1.0]
    assert [grown.blob(0), grown.blob(1)] == [None, _blob([2.0, 0.0])]


@pytest.mark.parametrize("lookup", [3, 1 << 20])
def test_term_counts_are_the_sizes_of_the_matched_sets(monkeypatch, lookup: int) -> None:
    monkeypatch.setattr(term_index, "_LOOKUP_IDS", lookup)
    texts = ["deploy pipelines", "", "Rust memory recalls", "deploy deploy x", "crème brûlée 東京"]
    index = term_index.RowTermIndex.build(texts, np)
    for query in ({"deploy", "rust", "memori"}, {"recal", "recall", "x", "東京"}, {"zz"}, set()):
        found, hits = index.counts(query), index.query(query)
        for i, text in enumerate(texts):
            want = query & text_scoring._row_stem_tokens_uncached(text)
            assert found.matched(i) == hits.matched(i) == want
            assert found.counts[i] == len(want)


def test_an_index_of_one_text_per_row_patches_like_a_build() -> None:
    """Rows with their own term function: the shape the relevance gate indexes."""

    def split(pair) -> list[str]:
        return sorted({*pair[0].split(), *pair[1].split()})

    rows = [("a b", "c"), ("d", "a"), ("", ""), ("c c", "b e")]
    index = term_index.RowTermIndex.build(rows, np, tokens=split, texts_per_row=1)
    patched = index.patched(1, [("z", "a b")])
    want = [rows[0], rows[2], rows[3], ("z", "a b")]
    for query in ({"a", "b"}, {"z", "c", "e"}):
        assert patched.counts(query).counts.tolist() == [
            len(query & set(split(pair))) for pair in want
        ]
    again = term_index.RowTermIndex.build(
        [*want, ("new", "a")], np, (patched, iter(want)), tokens=split, texts_per_row=1
    )
    assert again.counts({"a", "new"}).counts.tolist() == [1, 0, 0, 1, 2]
