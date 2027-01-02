"""A file source that two reads overlap on is stored once.

An ingest reads its source's item group before the extraction and deletes that group
after it. When the watcher's sweep started while an add or a Sync was still extracting
the same file, each read missed the other's items and the text was stored twice.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.knowledge.watcher import KnowledgeWatcher
from kiro_crew.testing.wait import await_until, finished, until_parked


class _ParkFirstExtraction:
    """The first extraction waits for ``release``; later ones return."""

    _pool = None

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.calls = 0

    async def extract_batch(self, chunks):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.calls == 1:
            await self.release.wait()
        return [{"category": "document", "summary": "s", "entities": []} for _ in chunks]


@pytest.fixture()
def store(tmp_path):
    s = KnowledgeStore(str(tmp_path / "k.db"))
    yield s
    s.close()


def _setup(store, tmp_path):
    extractor = _ParkFirstExtraction()
    pipeline = IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )
    watcher = KnowledgeWatcher(store=store, pipeline=pipeline)
    watcher._maybe_reembed_stale = AsyncMock()  # type: ignore[method-assign]
    watcher._maybe_dedup_sweep = AsyncMock()  # type: ignore[method-assign]
    doc = tmp_path / "notes.md"
    # Bytes, so Windows adds no carriage return: the add stores a hash of the text and the sweep
    # hashes the bytes, and a file where the two differ is read once more.
    doc.write_bytes(b"# Notes\nthe harbour numbers\n")
    sid = store.add_source("notes.md", "local_file", str(doc))
    return extractor, pipeline, watcher, str(doc), sid


def _count(store, sid: str) -> int:
    return store.db.execute("SELECT count(*) FROM items WHERE source_id = ?", (sid,)).fetchone()[0]


@pytest.mark.asyncio
async def test_the_sweep_leaves_a_file_that_is_being_read(store, tmp_path):
    extractor, pipeline, watcher, doc, sid = _setup(store, tmp_path)
    store.update_source(sid, sync_status="syncing")
    first = asyncio.create_task(pipeline.ingest_file(doc, source_id=sid))
    await until_parked(extractor.release)

    try:
        # A sweep that reads the file waits for the first read, which waits here.
        await finished(watcher._scan(), "the sweep beside the first read")
        assert extractor.calls == 1
    finally:
        extractor.release.set()
        await await_until(first, what="the first read")
    assert _count(store, sid) == 1
    # What the first read stored is what the next sweep compares with.
    await watcher._scan()
    assert (extractor.calls, _count(store, sid)) == (1, 1)


@pytest.mark.asyncio
async def test_a_sync_pressed_during_the_sweeps_read_replaces_it(store, tmp_path):
    extractor, pipeline, watcher, doc, sid = _setup(store, tmp_path)
    sweep = asyncio.create_task(watcher._scan())
    await until_parked(extractor.release)

    second = asyncio.create_task(pipeline.ingest_file(doc, source_id=sid))
    locks = getattr(pipeline, "_source_locks", None)
    if locks is None:
        await await_until(second, what="the second read")
    else:
        await until_parked(locks[sid])
    extractor.release.set()
    await await_until(asyncio.gather(sweep, second), what="both reads")

    assert _count(store, sid) == 1
