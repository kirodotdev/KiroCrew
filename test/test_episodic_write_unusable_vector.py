"""An episode whose embedding holds a NaN, an infinity or only zeros is left for the repair sweep.

A NaN or an infinity survives the normalization (``norm > 0`` is False for a NaN norm, and
``x / inf`` turns the rest into NaN or 0), and an all-zero vector cannot be normalized. Stored,
such a row would read as embedded (its ``embedding`` not NULL): ``has_pending_embeddings``
would say nothing is waiting and the repair sweep, which refills NULL vectors only, would
never visit it again, while no cosine reader can score it, so the recall's relevance gate
(``memory_recall``, the prompt's episode block) would never admit the episode. So the write
and the repair sweep leave such a vector NULL, and a later embed of the same text fills it.
The Ollama backend and the memory import refuse non-finite vectors but accept all zeros; the
built-in llama.cpp path checks neither. A row written with no vector (deferred, or before an
embedder is bound) gets its vector only from the sweep.

Counts, never time: rows stored with an unusable vector, rows the sweep embeds, and the
episodes a semantic recall returns.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from kiro_crew.vector_memory import EpisodicWriteOutcome, VectorMemoryStore

DIM = 8
EPISODE = "Moved the billing worker to the new queue and the backlog cleared."
OTHER = "Renamed the staging bucket and updated the deploy script to match."
GOOD = [1.0] + [0.0] * (DIM - 1)
UNUSABLE = {
    "nan": [math.nan] + [0.1] * (DIM - 1),
    "inf": [math.inf] + [0.1] * (DIM - 1),
    "zeros": [0.0] * DIM,
}


@pytest.fixture
def store(tmp_path: Path, opened) -> VectorMemoryStore:
    tier = opened(VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=DIM))
    tier.init()
    return tier


def _unusable_rows(store: VectorMemoryStore) -> int:
    """Live episodes whose stored vector a cosine reader cannot score."""
    with store._db_lock:
        blobs = [
            r[0]
            for r in store.db.execute(
                "SELECT embedding FROM episodic_memories "
                "WHERE is_deleted = 0 AND embedding IS NOT NULL"
            ).fetchall()
        ]
    count = 0
    for blob in blobs:
        vec = np.frombuffer(blob, dtype=np.float32)
        if not np.isfinite(vec).all() or not vec.any():
            count += 1
    return count


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_an_unusable_vector_is_not_stored_as_embedded(store: VectorMemoryStore, kind: str) -> None:
    store.embed_fn = lambda text: list(UNUSABLE[kind])
    assert store.write_episodic_outcome(EPISODE) is EpisodicWriteOutcome.WRITTEN
    unusable = _unusable_rows(store)
    pending = store.has_pending_embeddings()
    assert (unusable, pending) == (0, True), (
        f"a {kind} vector was stored on {unusable} live episode(s) and the store reports "
        f"pending embeddings={pending}: the row reads as embedded, so the repair sweep never "
        "embeds it again, and no cosine reader can score it"
    )


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_the_episode_is_recalled_once_the_embedder_answers(
    store: VectorMemoryStore, kind: str
) -> None:
    answers = {"bad": True}

    def embed(text: str) -> list[float]:
        if text == EPISODE and answers["bad"]:
            return list(UNUSABLE[kind])
        return list(GOOD) if text == EPISODE else [0.0, 1.0] + [0.0] * (DIM - 2)

    store.embed_fn = embed
    assert store.write_episodic(EPISODE)
    assert store.write_episodic(OTHER)
    answers["bad"] = False  # the next embed of the same text gives a real vector
    refilled = store.backfill_missing_embeddings(pace=False)
    found = [
        hit["text"]
        # As memory_recall and the prompt's episode block search: behind the relevance gate.
        for hit in store.search_episodic(
            list(GOOD), query_text="billing worker", limit=5, relevance_filter=True
        )
    ]
    assert (refilled, found.count(EPISODE)) == (1, 1), (
        f"the repair sweep embedded {refilled} row(s) and semantic recall returned the episode "
        f"{found.count(EPISODE)} time(s) (results: {found}); the episode first stored with a "
        f"{kind} vector stays out of vector recall for good"
    )


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_the_repair_sweep_does_not_store_an_unusable_vector(
    store: VectorMemoryStore, kind: str
) -> None:
    assert store.write_episodic(EPISODE)  # no embedder yet: written with no vector
    store.embed_fn = lambda text: list(UNUSABLE[kind])
    refilled = store.backfill_missing_embeddings(pace=False)
    unusable = _unusable_rows(store)
    pending = store.has_pending_embeddings()
    assert (refilled, unusable, pending) == (0, 0, True), (
        f"the repair sweep stored a {kind} vector: {refilled} row(s) embedded, {unusable} "
        f"unusable, pending embeddings={pending}; the row then reads as embedded for good"
    )
