"""Supersession retirement applies its cosine line inside the search, before the pool cut.

``retire_stale_episodic_v1`` asks ``search_episodic`` for 50 rows and retires up to three
above cosine 0.7 to ``"<key suffix>: <old value>"``. The search ranks by recall score
(cosine, importance, age) and then cuts to 50, so the line travels with the query
(``above_cosine``) and runs before that ranking. Every retirement case drives the real
write path with made-up episodes in a store under ``tmp_path``: episodes are written, a
semantic value is set, then changed. Each runs on the three rungs of the cosine scan
(resident scoring set, per-call read, stdlib loop) and with the FAISS accelerator in front
of it (the repository's exact stand-in). The embedder gives each distinct word its own
axis, so a pair's cosine follows from the words the two texts share. No episode holds the
old value as the phrase the text fallback matches: every retirement is the vector arm's.
"""

from __future__ import annotations

import functools
import math
import re
import types
from pathlib import Path

import pytest
from test_episodic_search_index_race import _DropIndexOnFirstAcquire, _StubIndex
from test_memory_recall_window_before_limit import _FlatIP

from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import VectorMemoryStore

_DIM = 256
KEY, OLD, NEW = "user.favorite_color", "crimson red", "navy blue"
#: The retirement query for ``KEY`` and ``OLD``: four words.
QUERY = "favorite color: crimson red"
#: Seven words, four of them the query's: cosine 4 / (2 * sqrt(7)) = 0.756, above the line.
RESTATES = "red crimson color favorite banner logo sign"
#: Ten words, four of them the query's: cosine 0.632, under the line.
UNDER = "crimson color red favorite window door wall roof floor lamp"


class _CountingIndex(_FlatIP):
    """The FAISS stand-in, counting the searches it answers."""

    def __init__(self, dim: int) -> None:
        super().__init__(dim)
        self.searches = 0

    def search(self, query, k: int):
        self.searches += 1
        return super().search(query, k)


@pytest.fixture(params=["resident", "per-call", "stdlib", "faiss"])
def rung(request, monkeypatch) -> str:
    """How the V1 store under test searches: one of the scan's three rungs, or the scan
    with the FAISS accelerator in front of it.

    Episodes are written with the accelerator off, so its write-time duplicate check has
    no part in which rows a case holds; ``_index`` builds the index once they are in.
    """
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    if request.param == "per-call":
        monkeypatch.setattr(vm, "_EPISODIC_SCORING_MAX_BYTES", 16)
    if request.param == "stdlib":
        monkeypatch.setattr(vm, "_HAS_NUMPY", False)
    return request.param


def _word_axes():
    """An embedder that gives each distinct word one axis of a unit vector."""
    axis: dict[str, int] = {}

    def embed(text: str) -> list[float]:
        vec = [0.0] * _DIM
        for word in re.findall(r"\w+", text.lower()):
            vec[axis.setdefault(word, len(axis))] += 1.0
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    return embed


def _store(tmp_path: Path, opened) -> VectorMemoryStore:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=_DIM))
    store.init()
    store.embed_fn = _word_axes()
    return store


def _crowd_text(index: int, words: int) -> str:
    """``words`` distinct words, four of them the query's: cosine 4 / (2 * sqrt(words))."""
    filler = " ".join(f"w{(index * 7 + j) % 60:02d}" for j in range(words - 5))
    return f"color red favorite crimson {filler} n{index:03d}"


def _live(store: VectorMemoryStore) -> set[str]:
    rows = store._fetch_all_locked("SELECT text FROM episodic_memories WHERE is_deleted=0")
    return {r["text"] for r in rows}


def _index(store: VectorMemoryStore, rung: str, monkeypatch) -> None:
    """Put the FAISS stand-in in front of the store's rows on the ``faiss`` rung."""
    if rung != "faiss":
        return
    monkeypatch.setattr(
        vm, "faiss", types.SimpleNamespace(IndexFlatIP=_CountingIndex), raising=False
    )
    monkeypatch.setattr(vm, "_HAS_FAISS", True)
    assert store.build_faiss_index() == len(_live(store))


def _scans(store: VectorMemoryStore, monkeypatch) -> list[int]:
    """Count the cosine scans the store runs from here on."""
    calls: list[int] = []
    scan = store._sqlite_vector_search

    def counted(*args, **kwargs):
        calls.append(1)
        return scan(*args, **kwargs)

    monkeypatch.setattr(store, "_sqlite_vector_search", counted)
    return calls


def _retired_by_the_change(store: VectorMemoryStore, rung: str, monkeypatch) -> set[str]:
    """Set the value, change it, and return the episode texts the change retired."""
    assert store.set_semantic(KEY, OLD, 1.0, "user_explicit") is None
    before = _live(store)
    _index(store, rung, monkeypatch)
    assert store.set_semantic(KEY, NEW, 1.0, "user_explicit") is None
    return before - _live(store)


@pytest.mark.parametrize(
    ("words", "crowd"),
    [(14, 10), (14, 60), (10, 60)],
    ids=["ten-at-0.535", "sixty-at-0.535", "sixty-at-0.632"],
)
def test_an_episode_above_the_line_is_retired_whatever_outranks_it(
    tmp_path: Path, opened, rung: str, monkeypatch, words: int, crowd: int
) -> None:
    """A crowd under the line does not push the restating episode out of the pool.

    The restating episode has importance 0 and every crowd row importance 1, so each crowd
    row has the higher recall score although its cosine is under the line (0.535 is under
    the admission floor too, 0.632 above it). Sixty of them fill a pool of 50 cut by score.
    """
    store = _store(tmp_path, opened)
    assert store.write_episodic(RESTATES, conversation_id="c1", importance=0.0)
    for index in range(crowd):
        text = _crowd_text(index, words)
        assert store.write_episodic(text, conversation_id="c1", importance=1.0)
    assert _retired_by_the_change(store, rung, monkeypatch) == {RESTATES}


def test_rows_under_the_line_stay_live(tmp_path: Path, opened, rung: str, monkeypatch) -> None:
    """Every row above the line is retired, and a row just under it is not.

    Eight words, four of them the query's: cosine 4 / (2 * sqrt(8)) = 0.707, above the line.
    """
    store = _store(tmp_path, opened)
    above = {
        "red crimson color favorite banner logo sign shop",
        "crimson red favorite color poster flag mast pole",
    }
    for text in (*sorted(above), UNDER):
        assert store.write_episodic(text, conversation_id="c1")
    assert _retired_by_the_change(store, rung, monkeypatch) == above


def test_the_budget_goes_to_the_best_recall_scores(
    tmp_path: Path, opened, rung: str, monkeypatch
) -> None:
    """Five episodes above the line: one write retires the three with the best scores."""
    store = _store(tmp_path, opened)
    things = {"desk": 0.1, "lamp": 0.3, "rug": 0.5, "sofa": 0.7, "vase": 0.9}
    importance = {f"red crimson color favorite {thing}": w for thing, w in things.items()}
    for text, weight in importance.items():
        assert store.write_episodic(text, conversation_id="c1", importance=weight)
    best = {text for text, weight in importance.items() if weight >= 0.5}
    assert _retired_by_the_change(store, rung, monkeypatch) == best


def test_more_rows_above_the_line_than_the_window_holds_go_by_score(
    tmp_path: Path, opened, rung: str, monkeypatch
) -> None:
    """105 episodes above the line: the three retired are among the five best-scored.

    The accelerator's window, the 100 nearest rows, is the hundred at cosine 0.894 with
    importance 0. Its last hit is above the line, so the scan answers and finds the five
    at 0.816 with importance 1.
    """
    store = _store(tmp_path, opened)
    for index in range(100):
        text = f"red crimson color favorite n{index:03d}"
        assert store.write_episodic(text, conversation_id="c1", importance=0.0)
    best = {f"red crimson color favorite b{index} c{index}" for index in range(5)}
    for text in sorted(best):
        assert store.write_episodic(text, conversation_id="c1", importance=1.0)
    assert store.set_semantic(KEY, OLD, 1.0, "user_explicit") is None
    before = _live(store)
    _index(store, rung, monkeypatch)
    scans = _scans(store, monkeypatch)
    assert store.set_semantic(KEY, NEW, 1.0, "user_explicit") is None
    retired = before - _live(store)
    assert len(retired) == 3 and retired <= best
    assert scans == [1]


def test_a_search_that_does_not_apply_the_line_retires_nothing_under_it(
    tmp_path: Path, opened, monkeypatch
) -> None:
    """The retirement keeps its own check on what the search hands back."""
    store = _store(tmp_path, opened)
    assert store.write_episodic(UNDER, conversation_id="c1")
    assert store.set_semantic(KEY, OLD, 1.0, "user_explicit") is None
    row = store._fetch_all_locked("SELECT id, text FROM episodic_memories")[0]
    handed_back = [{"id": row["id"], "text": row["text"], "cosine_sim": 0.632}]
    monkeypatch.setattr(store, "search_episodic", lambda **_kwargs: handed_back)
    assert store.set_semantic(KEY, NEW, 1.0, "user_explicit") is None
    assert _live(store) == {UNDER}


def test_above_cosine_keeps_only_rows_above_the_line_before_the_cut(
    tmp_path: Path, opened, rung: str, monkeypatch
) -> None:
    """The search ranks and cuts what is above the line, and the line itself is excluded.

    Twenty rows sit at cosine 0.632 and the restating episode at 0.756. The last of the
    twenty scores best and, with the accelerator, lies outside a window of 16. One row
    under them, at 0.603, scores second.
    """
    store = _store(tmp_path, opened)
    assert store.write_episodic(RESTATES, conversation_id="c1", importance=0.0)
    for index in range(20):
        weight = 1.0 if index == 19 else 0.5
        text = _crowd_text(index, 10)
        assert store.write_episodic(text, conversation_id="c1", importance=weight)
    best, second = _crowd_text(19, 10), _crowd_text(40, 11)
    assert store.write_episodic(second, conversation_id="c1", importance=1.0)
    _index(store, rung, monkeypatch)
    scans = _scans(store, monkeypatch)
    search = functools.partial(
        store.search_episodic, query_embedding=store.embed_fn(QUERY), mmr=False
    )

    ranked = search(limit=3)
    assert RESTATES not in {r["text"] for r in ranked}
    at_the_crowd = ranked[0]["cosine_sim"]
    assert at_the_crowd == pytest.approx(0.6325, abs=1e-4)

    assert [r["text"] for r in search(limit=3, above_cosine=0.7)] == [RESTATES]
    assert [r["text"] for r in search(limit=3, above_cosine=at_the_crowd)] == [RESTATES]
    assert len(search(limit=50, above_cosine=at_the_crowd - 0.0001)) == 21
    assert len(search(limit=50, above_cosine=0.5)) == 22
    if rung == "faiss":
        # Each window so far held every row above its line (the last one is the whole
        # index, its last hit above the line), so the index answered alone.
        assert (store._faiss_index.searches, scans) == (5, [])

    texts = [r["text"] for r in search(limit=3, above_cosine=at_the_crowd - 0.0001)]
    assert len(texts) == 3 and texts[0] == best and second not in texts
    if rung == "faiss":
        # A window of 16 whose last hit is above the line: the scan answers.
        assert (store._faiss_index.searches, scans) == (6, [1])


def test_an_index_dropped_under_the_lock_hands_the_line_to_the_scan(
    tmp_path: Path, opened, monkeypatch
) -> None:
    """The search's lock-held fallback to the scan carries the line with it."""
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    store = _store(tmp_path, opened)
    for text in (RESTATES, UNDER):
        assert store.write_episodic(text, conversation_id="c1")
    query = store.embed_fn(QUERY)
    monkeypatch.setattr(vm, "_HAS_FAISS", True)
    store._faiss_index, store._faiss_id_map = _StubIndex(), ["a", "b", "c"]
    store._faiss_data_version = None
    store._db_lock = _DropIndexOnFirstAcquire(store)

    found = store.search_episodic(query_embedding=query, limit=5, mmr=False, above_cosine=0.7)

    assert [r["text"] for r in found] == [RESTATES]
