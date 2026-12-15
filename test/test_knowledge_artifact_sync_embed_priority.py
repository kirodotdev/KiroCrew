"""Artifact auto-sync embeds at the class its caller's attendance calls for.

Saving an artifact re-ingests it with no person waiting, and the start-time
reconcile does the same for every artifact that drifted. Like the folder
watcher's scheduled ingest, that work runs at ``PRIORITY_BULK``: a normal text is
never stopped by a person's embed, so a prompt build that meets one loses its
recall vector at the 5 s deadline, while a bulk text is stopped within a graph
node. The manual Sync on the Artifacts source runs the same reconcile for a
person who pressed the button, so it keeps ``PRIORITY_NORMAL``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.embeddings import PRIORITY_BULK, PRIORITY_NORMAL
from kiro_crew.knowledge.artifact_ingest import ArtifactKnowledgeSync, ensure_artifact_source
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore

KINDS = {"markdown", "text"}
CONTENT = "part one\n\npart two\n\npart three"
CHUNKS = len(CONTENT.split("\n\n"))


class _RecordingEmbedder:
    """Records each embed's scheduling class; an omitted class is the normal one."""

    model, dim, content_budget = "recording", 2, 10_000

    def __init__(self) -> None:
        self.priorities: list[int] = []

    def embed_for_item(self, title, summary, content, priority=PRIORITY_NORMAL):
        self.priorities.append(priority)
        return [1.0, 0.0]


def _chunks(text, **_kw):
    return [
        {"content": part, "chunk_index": i, "section_title": None, "line_start": 0, "line_end": 0}
        for i, part in enumerate(text.split("\n\n"))
    ]


@pytest.fixture
def kstore(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


@pytest.fixture
def embedder() -> _RecordingEmbedder:
    return _RecordingEmbedder()


@pytest.fixture
def pipeline(kstore, embedder) -> IngestionPipeline:
    extractor = MagicMock()
    extractor._pool = None
    extractor.extract_batch = AsyncMock(
        side_effect=lambda chunks: [{"category": "document", "summary": "s", "entities": []}]
        * len(chunks)
    )
    chunker = MagicMock()
    chunker.chunk.side_effect = _chunks
    chunker.chunk_markdown.side_effect = _chunks
    return IngestionPipeline(
        store=kstore, extractor=extractor, chunker=chunker, reader=FileReader(), embedder=embedder
    )


@pytest.fixture
def art_store(tmp_path) -> ArtifactStore:
    return ArtifactStore(root=tmp_path / "artifacts")


def _sync(pipeline, art_store) -> ArtifactKnowledgeSync:
    return ArtifactKnowledgeSync(
        art_store=art_store, pipeline=pipeline, kinds=KINDS, loop=asyncio.get_running_loop()
    )


@pytest.mark.asyncio
async def test_a_save_event_embeds_at_bulk_priority(pipeline, art_store, kstore, embedder):
    sync = _sync(pipeline, art_store)
    await asyncio.to_thread(ensure_artifact_source, kstore)
    art = art_store.create(name="plan", content=CONTENT, kind="markdown")

    await sync._handle("update", art.slug)

    assert (
        embedder.priorities == [PRIORITY_BULK] * CHUNKS
    ), "an artifact save embeds each chunk at the background class, like the folder watcher"


@pytest.mark.asyncio
async def test_the_start_time_reconcile_embeds_at_bulk_priority(pipeline, art_store, embedder):
    sync = _sync(pipeline, art_store)
    art_store.create(name="missed", content=CONTENT, kind="markdown")

    await sync.start()
    assert sync._reconcile_task is not None
    await sync._reconcile_task

    assert embedder.priorities == [PRIORITY_BULK] * CHUNKS


@pytest.mark.asyncio
async def test_a_manual_sync_keeps_the_normal_class(pipeline, art_store, kstore, embedder):
    sync = _sync(pipeline, art_store)
    source_id, _ = await asyncio.to_thread(ensure_artifact_source, kstore)
    art_store.create(name="by-hand", content=CONTENT, kind="markdown")

    await sync.reconcile_now(source_id)

    assert (
        embedder.priorities == [PRIORITY_NORMAL] * CHUNKS
    ), "the dashboard's manual Sync is attended, so it keeps the normal class"
