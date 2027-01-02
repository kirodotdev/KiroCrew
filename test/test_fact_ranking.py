"""A large store ranks its facts in array operations and answers what scoring each one answers.

The stores are generated from a seed and hold the cases a shortcut gets wrong first:
equal scores, scores closer together than float32 can tell, vectors that are zero, missing
or very long, deleted and ineligible facts, facts with an identity label, non-ASCII text,
escapes, and stored values that are not valid JSON. Every answer is compared, whole and in
order, with the path that reads the table and scores each row by itself.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from kiro_crew import memory_recall
from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew import memory_v2
from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import fact_ranking, fact_vectors, recall, semantic
from kiro_crew.vector_memory_runtime.embedding import _EmbeddingVector

_DIM = 16
_WORDS = [
    *("deploy", "deploys", "pipeline", "pipelines", "memory", "recall", "rust", "python"),
    *("tokyo", "paris", "café", "naïve", "東京", "메모리", "gateway", "x", "42", "the", "and"),
]
_TEXTS = [
    "deploy the gateway pipeline in Tokyo",
    "memory recalls 東京 café",
    "rust python",
    "x",
    "the and ?!",
    "42 메모리 pipelines",
]


@pytest.fixture(autouse=True)
def _small_matrix(_floor_monkeypatch):
    """Every store of 40 facts or more keeps its vectors in one matrix."""
    _floor_monkeypatch.setattr(fact_vectors, "MIN_ROWS", 40)


def _steps(vector: np.ndarray, step: float = 2.0**-6) -> np.ndarray:
    """*vector* in multiples of *step*, coarse enough for float64 to add products exactly.

    The ranking and the scan it is compared with then get the same cosine on every BLAS,
    whatever the order in which it adds the terms of a dot.
    """
    return np.round(vector / step) * step


def _question_vector() -> np.ndarray:
    return _steps(np.random.default_rng(99).standard_normal(_DIM))


def _vector(rng: np.random.Generator, i: int) -> bytes | None:
    base = _question_vector()
    kind = i % 20
    if kind == 0:
        return None
    if kind == 1:
        vector = np.zeros(_DIM)
    elif kind < 5:
        vector = base  # equal cosines
    elif kind < 9:  # equal cosines in float32, not exactly
        vector = _steps(base * (1 + 3e-7 * rng.standard_normal(_DIM)), 2.0**-22)
    elif kind < 12:
        vector = _steps(-base * rng.random())
    elif kind == 12:
        vector = _steps(base * 10 + rng.standard_normal(_DIM)) * 2.0**53
    else:
        vector = _steps(base * rng.random() + rng.standard_normal(_DIM))
    return vector.astype(np.float32).tobytes()


def _value(rnd: random.Random, i: int) -> str:
    """A stored ``value_json``, in every shape a store holds."""
    text = " ".join(rnd.choice(_WORDS) for _ in range(rnd.randrange(1, 7)))
    kind = i % 11
    if kind == 0:
        return json.dumps({"place": text, "n": i, "tags": ["deploy", "café"]}, ensure_ascii=False)
    if kind == 1:
        return json.dumps([text, None, True])
    if kind == 2:
        return json.dumps(i % 50)
    if kind == 3:
        return json.dumps(f"{text}\nrecall\tpipeline\x07")
    if kind == 4:
        return json.dumps(f"{text} " * 30)
    if kind == 5:
        return "{not json " + text
    if kind == 6:
        return json.dumps(text + "\U0001f600" * 40)  # twelve stored characters for each one
    return json.dumps(text, ensure_ascii=bool(i % 2))


def _key(i: int) -> str:
    kind = i % 9
    if kind == 0:
        return f"pref.style_{i}"
    if kind == 1:
        return f"lesson.rule_{i}"
    if kind == 2:
        return f"project.deploy_{i}.pipeline"
    if kind == 3:
        return f"n{i}"
    return f"project.item_{i}.fact"


def _put(store: VectorMemoryStore, rows: list[tuple]) -> None:
    store.db.executemany(
        "INSERT OR REPLACE INTO semantic_memory "
        "(key, value_json, confidence, source, created_at, updated_at, is_deleted, embedding) "
        "VALUES (?, ?, 1.0, 'user_explicit', ?, ?, ?, ?)",
        rows,
    )
    store.db.commit()


def _describe(store: VectorMemoryStore, key: str, **columns: str) -> None:
    """Give *key* a metadata row: an identity, or a status that makes it ineligible."""
    row = {
        **{"record_id": f"key:{key}", "kind": "fact", "revision": 1, "content_hash": ""},
        **{"updated_at": "2026-01-01T00:00:00+00:00", **columns},
    }
    store.db.execute(
        f"INSERT OR REPLACE INTO memory_record_meta ({', '.join(row)}) "
        f"VALUES ({', '.join('?' * len(row))})",
        tuple(row.values()),
    )
    store.db.commit()


@pytest.fixture
def store(tmp_path: Path, opened) -> VectorMemoryStore:
    """An empty store, closed when the test ends."""
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=_DIM))
    store.init()
    store.embed_fn = lambda text: None  # only its presence is read, see _ask
    return store


def _fill(store: VectorMemoryStore, n: int, seed: int = 1) -> None:
    rng, rnd = np.random.default_rng(seed), random.Random(seed)
    rows = []
    for i in range(n):
        # Most rows share a time, and some have none that can be read.
        at = f"2026-01-{1 + rnd.randrange(3):02d}T00:00:00+00:00" if i % 5 else ""
        rows.append((_key(i), _value(rnd, i), at, at, int(i % 13 == 12), _vector(rng, i)))
    rnd.shuffle(rows)
    _put(store, rows)
    for i in range(0, n, 17):
        _describe(store, _key(i), subject=f"Tokyo {i}", predicate="deploys", scope="x")
    for i in range(5, n, 19):
        _describe(store, _key(i), status="forgotten")
    for i in range(7, n, 23):
        _describe(store, _key(i), valid_until="2026-01-02T00:00:00+00:00")
    for i in range(8, n, 29):
        _describe(store, _key(i), valid_from="2026-01-02T00:00:00+00:00")


def _vectors() -> dict[str, list[float] | None]:
    base = _question_vector()
    return {
        "near": base.tolist(),
        "instructed": _EmbeddingVector(base.tolist(), (None, ""), instructed=True),
        "far": _steps(np.random.default_rng(5).standard_normal(_DIM)).tolist(),
        "none": None,
        "zero": [0.0] * _DIM,
        "empty": [],
        "narrow": base[:7].tolist(),
    }


def _ask(store: VectorMemoryStore, vector: list[float] | None) -> None:
    """Answer the store's next embeddings with *vector*."""
    store._try_embed = lambda *args, **kwargs: vector  # type: ignore[method-assign]


def _scanned(store: VectorMemoryStore, read: Callable):
    """*read* with the resident set disabled: every row fetched and scored by itself."""
    store._semantic_scoring_set = lambda: None  # type: ignore[method-assign]
    try:
        return read()
    finally:
        del store._semantic_scoring_set


def _in_arrays(store: VectorMemoryStore) -> bool:
    resident = store._semantic_scoring
    return resident is not None and resident.vectors is not None


@pytest.mark.parametrize("n", [0, 1, 50, 3000])
def test_candidates_are_the_ones_of_the_scan(store, n: int) -> None:
    _fill(store, n)
    found = 0
    for name, vector in _vectors().items():
        _ask(store, vector)
        for text in _TEXTS:
            fast = store._semantic_candidates_v1(text)
            assert fast == _scanned(store, lambda: store._semantic_candidates_v1(text)), (
                name,
                text,
            )
            found += len(fast)
    assert _in_arrays(store) is (n >= 50)
    assert found > 0 or n == 0


@pytest.mark.parametrize("facts_only", [False, True])
@pytest.mark.parametrize("rule", ["off", "enforce"])
@pytest.mark.parametrize("n", [0, 1, 50, 3000])
def test_the_facts_block_is_the_one_of_the_scan(store, n: int, rule: str, facts_only: bool) -> None:
    _fill(store, n, seed=2)
    shown = 0
    for name, vector in _vectors().items():
        _ask(store, vector)
        for text in _TEXTS:
            for cap in (90, 1500, 20_000):

                def read() -> str:
                    return store.get_semantic_context(
                        text, cap, facts_only=facts_only, relevance_rule=rule
                    )

                fast = read()
                assert fast == _scanned(store, read), (name, text, cap)
                shown += len(fast)
    assert _in_arrays(store) is (n >= 50)
    assert shown > 0 or n < 2


@pytest.mark.parametrize(
    "named",
    [
        {},
        {"kind": "fact"},
        {"kind": "episode"},
        {"since": "2026-01-02"},
        {"kind": "fact", "until": "2026-01-02"},
        {"as_of": "2026-01-02"},
    ],
    ids=lambda named: "-".join(named) or "all",
)
@pytest.mark.parametrize("n", [1, 50, 900])
def test_recall_returns_what_the_whole_list_gives(store, n: int, named: dict) -> None:
    """At every budget: the room left at the end decides which facts are still read."""
    _fill(store, n, seed=5)
    filters, warning = recall_filters.parse_filters(named)
    assert not warning
    found = 0
    for name in ("near", "none"):
        _ask(store, _vectors()[name])
        for text in _TEXTS[:3]:
            for cap in (200, 270, 300, 345, 410, 560, 900, 1310, 3000, 12_000):

                def read() -> dict:
                    return store.recall(text, cap=cap, filters=filters)

                fast = read()
                assert fast == _scanned(store, read), (name, text, cap)
                found += len(fast["retrieval"]["facts"])
    assert _in_arrays(store) is (n >= 50 and named != {"kind": "episode"})
    assert found > 0 or n == 1 or named == {"kind": "episode"}


def test_the_lower_bound_of_a_fact_s_line_is_never_above_the_line(store) -> None:
    _fill(store, 900)
    _ask(store, None)
    ranked = semantic.rank_facts(
        store, semantic.v1_question(store, "deploy"), store._semantic_scoring_set()
    )
    assert isinstance(ranked, fact_ranking.FactRanking)
    reader = recall._RankedFacts(store, ranked, None)
    values = [json.dumps("\U0001f600" * n) for n in (0, 1, 3, 400)]
    values += [_value(random.Random(i), i) for i in range(60)]
    slack = {"whole": [], "cut": []}
    for value in values:
        for key in ("n1", "project.item_1.fact", "k" * 100, "k" * 300):
            for at in ("", "2026-01-01T00:00:00+00:00"):
                row = {"id": f"key:{key}", "key": key, "value_json": value, "updated_at": at}
                body = f"{key}: {memory_v2.visible_json(value)}"
                evidence = memory_recall.recall_evidence(row, body, episodic=False)
                head = memory_recall.context_line_head(evidence, episodic=False)
                whole = len(memory_recall.context_line(evidence, episodic=False))
                cut = len(head) + 1 + recall._MIN_SNIPPET_CHARS
                slack["whole" if whole < cut else "cut"].append(
                    min(whole, cut) - reader.shortest(row)
                )
    assert min(slack["whole"]) == min(slack["cut"]) == 0


def test_a_question_embeds_once_and_reads_no_table(store, monkeypatch) -> None:
    """The count budget of one facts block on a store that did not change."""
    _fill(store, 60)
    _ask(store, _vectors()["far"])
    store.get_semantic_context("deploy rust", 300, facts_only=True, relevance_rule="enforce")

    embeds: list[str] = []
    store._try_embed = lambda text, *a, **k: embeds.append(text)  # type: ignore
    statements: list[str] = []
    monkeypatch.setattr(
        store,
        "_fetch_all_locked",
        lambda sql, *a, _fetch=store._fetch_all_locked, **k: statements.append(sql)
        or _fetch(sql, *a, **k),
    )
    store.get_semantic_context("pipeline python", 300, facts_only=True, relevance_rule="enforce")
    assert embeds == ["pipeline python"]
    assert not [sql for sql in statements if "semantic_memory" in sql]


def _write(store: VectorMemoryStore, rnd: random.Random, rng, step: int) -> None:
    """One change a patched set has to follow."""
    i = rnd.randrange(70)
    key = _key(i) if _key(i).startswith(("project.", "pref.")) else f"project.item_{i}.fact"
    kind = step % 6
    if kind == 5:
        store.delete_semantic(key, "user_explicit")
    elif kind == 4:
        _describe(store, key, subject=f"Paris {step}", predicate="recall", scope=str(step))
    elif kind == 3:
        store.db.execute("DELETE FROM memory_record_meta WHERE subject != '' AND revision = 1")
        store.db.commit()
    else:
        value = " ".join(rnd.choice(_WORDS) for _ in range(4))
        vector = _vector(rng, step * 7 + 2)
        store.embed_semantic = (  # type: ignore[method-assign]
            lambda *a, **k: None if vector is None else np.frombuffer(vector, np.float32).tolist()
        )
        assert store.set_semantic(key, f"{value} {step}", 1.0, "user_explicit") is None


@pytest.mark.parametrize("n", [30, 60])
def test_a_set_patched_by_writes_ranks_like_the_table(store, n: int) -> None:
    """Writes, deletes and label edits after the first question, below and above the size
    from which the vectors live in the matrix."""
    _fill(store, n, seed=3)
    rnd, rng = random.Random(4), np.random.default_rng(4)
    near = _vectors()["near"]
    _ask(store, near)
    store.get_semantic_context("deploy", 1500, relevance_rule="enforce")
    patched = 0
    for step in range(60):
        before = store._semantic_scoring
        _write(store, rnd, rng, step)
        _ask(store, near)
        resident = store._semantic_scoring
        patched += resident is not None and resident is not before
        for text in _TEXTS[:3]:

            def block() -> str:
                return store.get_semantic_context(text, 900, relevance_rule="enforce")

            assert block() == _scanned(store, block), (step, text)
            fast = store._semantic_candidates_v1(text)
            assert fast == _scanned(store, lambda: store._semantic_candidates_v1(text)), step
    assert patched > 20, "most writes must have gone through the patch"
    assert _in_arrays(store)


def test_a_store_without_numpy_scores_every_row(store, monkeypatch) -> None:
    _fill(store, 60)
    _ask(store, _vectors()["near"])
    want = store._semantic_candidates_v1("deploy memory")
    assert _in_arrays(store)
    monkeypatch.setattr(vm, "_HAS_NUMPY", False)
    store._semantic_scoring = None
    plain = store._semantic_candidates_v1("deploy memory")
    assert not _in_arrays(store)
    assert sorted(row["key"] for row in plain) == sorted(row["key"] for row in want)
