"""A fact or lesson whose embedding holds a NaN, an infinity or only zeros is left for the sweep.

Facts and lessons are stored un-normalized, and the lesson readers
(``memory_item_identity.unit_vector``) read such a vector as none. Stored, the row would read
as embedded (its ``embedding`` not NULL): ``has_pending_embeddings`` would say nothing is
waiting and the repair sweep, which refills NULL vectors only, would never visit it again. So
the fact write, the lesson write and the sweep's fact and lesson loops leave such a vector
NULL, and a later embed of the same text fills it.

Counts, never time: rows stored with a usable and an unusable vector. The sweep's own
return counts episodes only, so the stored rows are counted instead.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from kiro_crew.vector_memory import VectorMemoryStore

DIM = 8
GOOD = [1.0] + [0.1] * (DIM - 1)
UNUSABLE = {
    "nan": [math.nan] + [0.1] * (DIM - 1),
    "inf": [math.inf] + [0.1] * (DIM - 1),
    "zeros": [0.0] * DIM,
}
RULE = "Run the formatter only on the files a change touches."


@pytest.fixture
def store(tmp_path: Path, opened) -> VectorMemoryStore:
    tier = opened(VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=DIM))
    tier.init()
    return tier


def _stored(store: VectorMemoryStore) -> tuple[int, int]:
    """(usable, unusable) counts of live semantic rows that hold a vector."""
    with store._db_lock:
        blobs = [
            r[0]
            for r in store.db.execute(
                "SELECT embedding FROM semantic_memory "
                "WHERE is_deleted = 0 AND embedding IS NOT NULL"
            ).fetchall()
        ]
    bad = 0
    for blob in blobs:
        vec = np.frombuffer(blob, dtype=np.float32)
        if not np.isfinite(vec).all() or not vec.any():
            bad += 1
    return len(blobs) - bad, bad


def _write_fact(store: VectorMemoryStore) -> None:
    store.set_semantic("user.editor", "helix", 0.9, "user_explicit")


def _write_lesson(store: VectorMemoryStore) -> None:
    assert store.write_lesson(RULE, category="knowledge")


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
@pytest.mark.parametrize("write", [_write_fact, _write_lesson], ids=["fact", "lesson"])
def test_an_unusable_vector_is_not_stored_as_embedded(
    store: VectorMemoryStore, kind: str, write
) -> None:
    store.embed_fn = lambda text: list(UNUSABLE[kind])
    write(store)
    stored = _stored(store)
    pending = store.has_pending_embeddings()
    assert (stored, pending) == ((0, 0), True), (
        f"a {kind} vector left (usable, unusable)={stored} rows and pending={pending}: "
        "the row reads as embedded, so the repair sweep never embeds it again"
    )
    store.embed_fn = lambda text: list(GOOD)
    store.backfill_missing_embeddings(pace=False)
    assert (_stored(store), store.has_pending_embeddings()) == ((1, 0), False)


@pytest.mark.parametrize("kind", sorted(UNUSABLE))
def test_the_repair_sweep_does_not_store_an_unusable_vector(
    store: VectorMemoryStore, kind: str
) -> None:
    _write_fact(store)  # no embedder yet: both written with no vector
    _write_lesson(store)
    assert store.has_pending_embeddings()
    store.embed_fn = lambda text: list(UNUSABLE[kind])
    store.backfill_missing_embeddings(pace=False)
    stored = _stored(store)
    pending = store.has_pending_embeddings()
    assert (stored, pending) == ((0, 0), True), (
        f"the repair sweep stored a {kind} vector: (usable, unusable)={stored}, "
        f"pending={pending}; the rows then read as embedded for good"
    )
    store.embed_fn = lambda text: list(GOOD)
    store.backfill_missing_embeddings(pace=False)
    assert (_stored(store), store.has_pending_embeddings()) == ((2, 0), False)
