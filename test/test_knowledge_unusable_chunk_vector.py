"""A chunk whose vector comes back unusable stays to be embedded, not embedded for good.

The knowledge library asks the shared model for a chunk's vector and stamps the row with
the current embedding signature. The re-embed sweep is gated on that signature, and the
vector leg of search gives a vector with no usable direction (as stored, a NaN, an
infinity or all zeros) no rank. So a chunk stored with such a vector is never embedded
again and never comes back from a vector search.

The real store, embedder wrapper, ingest embed step, sweep and vector leg run here. Only
the model is stood in, through ``embeddings.get_shared_embedder`` as
``session_meaning_helpers.py`` does: a two-topic vector for every text, except that the
text of the chunk titled "beta" gets the vector the test names.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from knowledge_helpers import store_fixture  # noqa: F401

from kiro_crew import embeddings
from kiro_crew.knowledge import retrieval
from kiro_crew.knowledge.embedder import InProcessEmbedder, embedder_signature
from kiro_crew.knowledge.ingestion import (
    _REEMBED_RETRY_BACKOFF,
    IngestionPipeline,
    count_stale_items,
    rebuild_embeddings,
)

UNUSABLE = {
    "nan": [math.nan, 1.0, 0.0, 0.0],
    "infinity": [math.inf, 1.0, 0.0, 0.0],
    "negative-infinity": [0.0, -math.inf, 0.0, 0.0],
    "all-zeros": [0.0, 0.0, 0.0, 0.0],
    # Usable as Python floats, not as the 32-bit floats a chunk's vector is stored in:
    # the first value is an infinity there, the second is zero.
    "too-large-for-32-bits": [1e39, 1.0, 0.0, 0.0],
    "zero-in-32-bits": [1e-46, 0.0, 0.0, 0.0],
}
_each_unusable = pytest.mark.parametrize("vector", UNUSABLE.values(), ids=list(UNUSABLE))


class _Model:
    """Stands in for the in-process model: one axis per topic and two small rest axes.

    Four values wide: the retriever reads a stored vector of under 16 bytes as none.
    """

    model_id = "topics-1"
    dim = 4

    def __init__(self) -> None:
        self.beta: list[float] | None = None

    def is_ready(self) -> bool:
        return True

    def prefetch(self) -> None:
        return None

    def embed(self, text, *, priority=embeddings.PRIORITY_NORMAL, role="document"):
        if self.beta is not None and "beta" in text:
            return list(self.beta)
        return [float("gateway" in text), float("scheduler" in text), 0.05, 0.05]


@pytest.fixture
def model(monkeypatch) -> _Model:
    stand_in = _Model()
    monkeypatch.setattr(embeddings, "get_shared_embedder", lambda: stand_in)
    return stand_in


def _two_chunks(store) -> str:
    sid = store.add_source("notes", "local_file", "upload://notes")
    store.add_item(
        "alpha",
        "the gateway restarts cleanly",
        "document",
        source_id=sid,
        chunk_index=0,
        content_hash="H1",
    )
    return store.add_item(
        "beta",
        "the scheduler queue drains in order",
        "document",
        source_id=sid,
        chunk_index=1,
        content_hash="H2",
    )


def _ranked(store, embedder, query: str) -> list[str]:
    """The titles the vector leg ranks for *query*, best first."""
    embed, sig = retrieval.vector_leg(embedder)
    hits = retrieval.HybridRetriever(store, embed, embed_sig=sig)._vector_search(query) or []
    titles = dict(store.db.execute("SELECT id, title FROM items").fetchall())
    return [titles[item_id] for item_id, _rank in hits]


def _sweep(store, embedder) -> int:
    return asyncio.run(rebuild_embeddings(store, embedder, pace=False))


@_each_unusable
def test_an_unusable_vector_from_the_model_is_no_vector(model, caplog, vector):
    """The wrapper answers None, says why once, and still reports the model available."""
    embedder = InProcessEmbedder()
    model.beta = vector
    with caplog.at_level(logging.WARNING, logger="kiro_crew.knowledge.embedder"):
        assert embedder.embed("beta") is None
    said = [rec for rec in caplog.records if rec.name == "kiro_crew.knowledge.embedder"]
    assert [rec.levelno for rec in said] == [logging.WARNING]
    # The model answered, so its cached availability stands: nothing is probed again.
    assert embedder._available is True
    assert embedder.embed("alpha gateway") == [1.0, 0.0, 0.05, 0.05]


def test_only_the_first_unusable_vector_is_warned_about(model, caplog):
    """Later ones log at debug level, so a model that answers nothing else cannot fill the log."""
    embedder = InProcessEmbedder()
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.knowledge.embedder"):
        for vector in UNUSABLE.values():
            model.beta = vector
            assert embedder.embed("beta") is None
        model.beta = None  # a usable vector in between does not bring the warning back
        assert embedder.embed("beta") == [0.0, 0.0, 0.05, 0.05]
        model.beta = UNUSABLE["nan"]
        assert embedder.embed("beta") is None
    said = [
        rec.levelno
        for rec in caplog.records
        if rec.name == "kiro_crew.knowledge.embedder" and "no vector" in rec.getMessage()
    ]
    assert said == [logging.WARNING] + [logging.DEBUG] * len(UNUSABLE)


@_each_unusable
def test_a_chunk_whose_vector_is_unusable_stays_to_be_embedded(store, model, vector):
    """The sweep counts it failed, leaves its row unstamped, and takes it again later."""
    beta = _two_chunks(store)
    embedder = InProcessEmbedder()
    sig = embedder_signature(embedder)
    model.beta = vector

    assert _sweep(store, embedder) == 1
    row = store.db.execute(
        "SELECT embedding, embedding_sig, embedded_at FROM items WHERE id = ?", (beta,)
    ).fetchone()
    assert row["embedding"] is None and row["embedding_sig"] != sig
    assert _ranked(store, embedder, "scheduler") == ["alpha"]
    # The attempt is stamped, so the watcher waits out the backoff before it asks again.
    # Both instants are counted from the stamp itself, not from a second clock read.
    attempted = datetime.fromisoformat(row["embedded_at"])
    assert count_stale_items(store, sig, now=attempted) == 0
    assert count_stale_items(store, sig, now=attempted + _REEMBED_RETRY_BACKOFF * 2) == 1

    model.beta = None  # the model answers a usable vector the next time
    assert _sweep(store, embedder) == 1
    assert _ranked(store, embedder, "scheduler") == ["beta", "alpha"]


def test_an_ingest_leaves_a_chunk_whose_vector_is_unusable_unstamped(store, model):
    """The ingest's own embed step stamps alpha and stores nothing for beta."""
    beta = _two_chunks(store)
    alpha = store.db.execute("SELECT id FROM items WHERE title = 'alpha'").fetchone()["id"]
    embedder = InProcessEmbedder()
    sig = embedder_signature(embedder)
    model.beta = [math.nan, 1.0, 0.0, 0.0]
    pipeline = IngestionPipeline(store, MagicMock(), MagicMock(), MagicMock(), embedder=embedder)

    asyncio.run(pipeline._embed_item(alpha, "alpha", None, "the gateway restarts cleanly"))
    asyncio.run(pipeline._embed_item(beta, "beta", None, "the scheduler queue drains in order"))

    stamps = dict(store.db.execute("SELECT title, embedding_sig FROM items").fetchall())
    assert stamps == {"alpha": sig, "beta": None}
    vectors = dict(store.db.execute("SELECT title, embedding IS NOT NULL FROM items").fetchall())
    assert vectors == {"alpha": 1, "beta": 0}
    # Unstamped, so the sweep counts it at once: there is no attempt to back off from.
    assert count_stale_items(store, sig) == 1


def test_a_usable_vector_is_stored_as_the_model_gave_it(store, model):
    """The control: nothing about a usable vector changes."""
    _two_chunks(store)
    embedder = InProcessEmbedder()
    assert _sweep(store, embedder) == 2
    assert count_stale_items(store, embedder_signature(embedder)) == 0
    assert _ranked(store, embedder, "scheduler") == ["beta", "alpha"]
    assert _ranked(store, embedder, "gateway") == ["alpha", "beta"]


def test_a_query_whose_vector_is_unusable_gets_no_vector_leg(store, model):
    """The leg is off for that search, as when the model is not ready; keywords answer."""
    _two_chunks(store)
    embedder = InProcessEmbedder()
    assert _sweep(store, embedder) == 2
    model.beta = [math.nan, 0.0, 0.0, 0.0]
    embed, sig = retrieval.vector_leg(embedder)
    retriever = retrieval.HybridRetriever(store, embed, embed_sig=sig)
    assert retriever._vector_search("beta") is None
    assert [hit["title"] for hit in retriever.search("beta")] == ["beta"]


def test_a_vector_too_large_to_pack_is_no_vector(model, monkeypatch):
    """Python 3.14 raises on a 32-bit pack of 1e39 where 3.12 rounds it to an infinity;
    either way the embedder answers no vector instead of raising into the search."""
    from kiro_crew.knowledge import embedder as embedder_mod

    def overflow(vec):
        raise OverflowError("float too large to pack with f format")

    monkeypatch.setattr(embedder_mod, "floats_to_bytes", overflow)
    model.beta = [1e39, 1.0, 0.0, 0.0]
    assert InProcessEmbedder().embed("beta") is None
