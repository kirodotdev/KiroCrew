"""The shared embed cache serves an answer the memory stores cannot use for a bounded time only.

A store's writers and its repair sweep leave a row pending when its vector holds a NaN, an
infinity or only zeros, so the sweep embeds the text again on a later lap. On a gateway the
store embeds through ``make_sync_embed_fn()``, whose cache is keyed by model and text. An
answer the stores cannot use stays in that cache for ``_UNUSABLE_RETRY_SECS`` and is served
as any cached answer; after that the next call asks the model again. So a one-off bad answer
is repaired after one window. While the answer stays cached, a text the model can never embed
costs at most one inference per window; an evicted answer is asked for again on its next
call, as any evicted answer is. Every caller and every coalesced waiter receives the model's
answer as given.

Counts, never time: how often the stand-in model is asked, rows the sweep embeds, and the
episodes a gated recall returns. The cache's clock is a ``ManualClock``.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kiro_crew import embeddings as emb
from kiro_crew import embeddings_shared as shared
from kiro_crew.embeddings import PRIORITY_BULK
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.vector_memory import VectorMemoryStore

DIM = 8
EPISODE = "Moved the billing worker to the new queue and the backlog cleared."
OTHER = "Renamed the staging bucket and updated the deploy script to match."
GOOD = [1.0] + [0.0] * (DIM - 1)
ELSEWHERE = [0.0, 1.0] + [0.0] * (DIM - 2)
UNUSABLE = {
    "nan": [math.nan] + [0.1] * (DIM - 1),
    "inf": [math.inf] + [0.1] * (DIM - 1),
    "zeros": [0.0] * DIM,
}
UNPACKABLE = {
    "int past the float range": [10**400] + [0.1] * (DIM - 1),
    "not a number": ["x"] + [0.1] * (DIM - 1),
}
#: ``_UNUSABLE_RETRY_SECS``: the cache serves an unusable answer for 15 minutes.
WINDOW = 900.0


def test_the_window_is_fifteen_minutes() -> None:
    assert getattr(shared, "_UNUSABLE_RETRY_SECS", None) == WINDOW


class _Model:
    """Stands in for the shared backend: its answers for EPISODE are *answers*, then GOOD."""

    model_id = "stand-in-1"
    dim = DIM

    def __init__(self, *answers: list | None, always: list | None = None) -> None:
        self.answers = list(answers)
        self.always = always
        self.asked = 0

    def is_ready(self) -> bool:
        return True

    def embed(self, text, **_kwargs):
        if text != EPISODE:
            return list(ELSEWHERE)
        self.asked += 1
        if self.always is not None:
            return list(self.always)
        if self.answers:
            answer = self.answers.pop(0)
            return None if answer is None else list(answer)
        return list(GOOD)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    monkeypatch.setattr(emb, "_sync_embed_cache", OrderedDict())
    monkeypatch.setattr(emb, "_sync_embed_flights", {})
    monkeypatch.setattr(emb, "_sync_embed_cache_backend", None)
    manual = ManualClock()
    manual.install(monkeypatch, shared)
    return manual


def _bind(monkeypatch: pytest.MonkeyPatch, model: _Model):
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: model)
    return emb.make_sync_embed_fn()


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_inside_the_window_the_kept_answer_is_served(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    model = _Model(UNUSABLE[kind])
    embed = _bind(monkeypatch, model)
    assert repr(embed(EPISODE)) == repr(UNUSABLE[kind]), "the caller gets the model's answer"
    clock.advance(WINDOW / 2)
    assert repr(embed(EPISODE)) == repr(UNUSABLE[kind])
    assert model.asked == 1, "inside the window the cache answers"


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_after_the_window_the_model_is_asked_again(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    model = _Model(UNUSABLE[kind])
    embed = _bind(monkeypatch, model)
    embed(EPISODE)
    clock.advance(WINDOW)
    second = embed(EPISODE)
    assert (second, model.asked) == (GOOD, 2), (
        f"after the window a {kind} answer is served again ({second!r}) and the model was "
        f"asked {model.asked} time(s)"
    )
    clock.advance(WINDOW)
    assert (embed(EPISODE), model.asked) == (GOOD, 2), "a usable answer stays cached"


def test_an_expired_answer_is_dropped_when_the_next_inference_fails(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Model(UNUSABLE["nan"], None)
    embed = _bind(monkeypatch, model)
    embed(EPISODE)
    clock.advance(WINDOW)
    assert (embed(EPISODE), model.asked) == (None, 2)
    assert list(emb._sync_embed_cache) == [], "the expired answer is still held"


def _store(tmp_path: Path, opened, monkeypatch: pytest.MonkeyPatch, model: _Model):
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: model)
    store = opened(VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=DIM))
    store.init()
    store.embed_fn = emb.make_sync_embed_fn()
    emb.align_store_embedding_space(store)
    return store


def _visit_six_times(store: VectorMemoryStore, clock: ManualClock, apart: float) -> None:
    """Six sweep visits and six recall-style embeds of the episode, *apart* seconds apart."""
    for _visit in range(6):
        clock.advance(apart)
        assert store.backfill_missing_embeddings(pace=False) == 0
        store._try_embed(EPISODE, query=True)


def test_inside_one_window_a_cached_unusable_answer_is_asked_for_once(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened
) -> None:
    model = _Model(always=UNUSABLE["nan"])
    store = _store(tmp_path, opened, monkeypatch, model)
    store.write_episodic(EPISODE)
    _visit_six_times(store, clock, 0.0)
    assert (store.has_pending_embeddings(), model.asked) == (True, 1)


def test_a_cached_unusable_answer_is_asked_for_once_per_window(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened
) -> None:
    """While the answer stays cached, each window costs one model call, never one per visit."""
    model = _Model(always=UNUSABLE["nan"])
    store = _store(tmp_path, opened, monkeypatch, model)
    store.write_episodic(EPISODE)
    _visit_six_times(store, clock, WINDOW)
    assert store.has_pending_embeddings() is True
    assert (
        model.asked == 1 + 6
    ), f"six sweep visits and six queries one window apart asked the model {model.asked} time(s)"


def _recalled(store: VectorMemoryStore) -> int:
    hits = store.search_episodic(
        list(GOOD), query_text="billing worker", limit=5, relevance_filter=True
    )
    return [hit["text"] for hit in hits].count(EPISODE)


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_the_first_sweep_lap_after_the_window_repairs_the_episode(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened, kind: str
) -> None:
    model = _Model(UNUSABLE[kind])
    store = _store(tmp_path, opened, monkeypatch, model)
    store.write_episodic(EPISODE)
    store.write_episodic(OTHER)
    assert store.backfill_missing_embeddings(pace=False) == 0
    assert (store.has_pending_embeddings(), model.asked) == (True, 1)
    clock.advance(WINDOW)
    lap = store.backfill_missing_embeddings(pace=False)
    assert (lap, store.has_pending_embeddings(), model.asked) == (1, False, 2), (
        f"after a {kind} answer and one window, a sweep lap embeds {lap} row(s) and the model "
        f"was asked {model.asked} time(s)"
    )
    assert _recalled(store) == 1


@pytest.mark.parametrize("kind", sorted(UNPACKABLE))
def test_an_answer_the_packer_refuses_is_served_for_one_window(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    model = _Model(UNPACKABLE[kind])
    embed = _bind(monkeypatch, model)
    assert embed(EPISODE) == UNPACKABLE[kind]
    assert (embed(EPISODE), model.asked) == (UNPACKABLE[kind], 1)
    clock.advance(WINDOW)
    assert (embed(EPISODE), model.asked) == (GOOD, 2)


def test_a_usable_answer_is_cached_past_the_window(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Model()
    embed = _bind(monkeypatch, model)
    assert embed(EPISODE) == GOOD
    clock.advance(10 * WINDOW)
    assert (embed(EPISODE), model.asked) == (GOOD, 1)


class _HeldModel(_Model):
    """Holds the owner's inference until a second caller has joined its flight."""

    def __init__(self, *answers: list) -> None:
        super().__init__(*answers)
        self.running = threading.Event()
        self.joined = threading.Event()

    def embed(self, text, **kwargs):
        self.running.set()
        if self.asked == 0:
            assert self.joined.wait(FALLBACK_TIMEOUT_SECS), "no caller joined the flight"
        return super().embed(text, **kwargs)

    def promote_pending(self, _work, _priority) -> None:
        # Called only by a caller that joined a flight in progress.
        self.joined.set()


def test_a_coalesced_waiter_gets_the_owners_answer(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _HeldModel(UNUSABLE["nan"])
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: model)

    def embed():
        return emb._shared_sync_embed(EPISODE, priority=PRIORITY_BULK)

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(embed)
        owner.add_done_callback(lambda _f: model.running.set())
        assert model.running.wait(FALLBACK_TIMEOUT_SECS), "the owner's inference never started"
        waiter = pool.submit(embed)
        waiter.add_done_callback(lambda _f: model.joined.set())
        answers = [owner.result(timeout=FALLBACK_TIMEOUT_SECS)]
        answers.append(waiter.result(timeout=FALLBACK_TIMEOUT_SECS))
    assert [repr(a) for a in answers] == [repr(UNUSABLE["nan"])] * 2
    assert (repr(embed()), model.asked) == (repr(UNUSABLE["nan"]), 1)
    clock.advance(WINDOW)
    assert (embed(), model.asked) == (GOOD, 2)


def test_an_evicted_unusable_answer_is_asked_for_again_on_the_next_call(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """128 other texts evict a kept answer inside its window, as they evict a usable one."""
    model = _Model(UNUSABLE["zeros"])
    embed = _bind(monkeypatch, model)
    embed(EPISODE)
    for index in range(emb._EMBED_CACHE_MAX):
        embed(f"an unrelated text number {index}")
    assert len(emb._sync_embed_cache) == emb._EMBED_CACHE_MAX
    assert (embed(EPISODE), model.asked) == (GOOD, 2)


def test_a_backend_change_drops_a_kept_answer(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    embed = _bind(monkeypatch, _Model(UNUSABLE["inf"]))
    embed(EPISODE)
    fresh = _Model(UNUSABLE["zeros"])
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: fresh)
    assert (embed(EPISODE), fresh.asked) == (UNUSABLE["zeros"], 1)


#: A usable answer whose float32 norm overflows (1e20 squared is past the float32 range).
LARGE = [1e20] + [0.1] * (DIM - 1)


def test_a_large_valued_answer_is_stored_by_the_writer(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened
) -> None:
    """The writer takes the norm in float64, as the cache's check does, so it stores the row."""
    model = _Model(always=LARGE)
    store = _store(tmp_path, opened, monkeypatch, model)
    store.write_episodic(EPISODE)
    assert (store.has_pending_embeddings(), model.asked) == (False, 1)


def test_a_large_valued_answer_is_stored_by_the_sweep(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened
) -> None:
    """The sweep takes the norm in float64 too, so one lap embeds the row."""
    model = _Model(None, LARGE)
    store = _store(tmp_path, opened, monkeypatch, model)
    store.write_episodic(EPISODE)
    assert store.has_pending_embeddings() is True
    lap = store.backfill_missing_embeddings(pace=False)
    assert (lap, store.has_pending_embeddings(), model.asked) == (1, False, 2)
