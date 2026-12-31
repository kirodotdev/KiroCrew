"""A failed extraction call is recorded on the chunk it left empty, never stored as "found nothing".

The pool can raise, answer ``""`` for a send that failed, or return a reply that does
not parse. Read as the empty payload a chunk that names nothing produces, any of those
would store the chunk as fully extracted under a 'completed' job. These tests drive
the real ``EntityExtractor``, ``IngestionPipeline`` and ``KnowledgeStore`` with a
stand-in pool and pin what is recorded instead: the chunk is
stored and searchable, its row carries ``extraction_failed_at`` (written by the insert,
so ``updated_at`` does not move), and the job row's ``error`` says how many of its
chunks are marked while its status stays 'completed'.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from unittest.mock import MagicMock

import pytest

from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import (
    EXTRACTION_INCOMPLETE_PREFIX,
    IngestionPipeline,
    record_failed_extractions,
)
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.on_loop_db import STORE_STRICT_ENV

pytestmark = pytest.mark.asyncio


def _reply(part: int) -> str:
    return json.dumps(
        {
            "title": f"title of part {part}",
            "category": "design_doc",
            "summary": f"summary of part {part}",
            "entities": [{"name": f"entity{part}", "type": "concept", "description": "d"}],
            "relations": [],
        }
    )


class _Pool:
    """Answers each prompt by the part index its chunk ends with.

    ``answers`` maps a part to ``""`` (a failed send, as ``LLMPool.send_batch``
    reports one), to a non-payload reply, or is missing (a good reply). ``raises``
    makes the whole batch raise.
    """

    def __init__(self, answers: dict[int, str] | None = None, raises: bool = False):
        self.answers = answers or {}
        self.raises = raises

    async def send_batch(self, prompts, timeout=60.0, **_kw):
        if self.raises:
            raise TimeoutError("extraction timed out")
        out = []
        for prompt in prompts:
            part = next(i for i in range(10) if f"body part {i}\n" in prompt)
            out.append(self.answers.get(part, _reply(part)))
        return out

    async def send(self, prompt, timeout=60.0, **_kw):
        return ""


@pytest.fixture()
def store(monkeypatch, tmp_path):
    # The strict store raises on a SQLite take on the event loop, so the new
    # writes are proven to stay inside the pipeline's worker hops.
    monkeypatch.setenv(STORE_STRICT_ENV, "1")
    s = KnowledgeStore(str(tmp_path / "knowledge.db"))
    yield s
    s.close()


def _pipeline(store: KnowledgeStore, pool: _Pool, parts: int = 2) -> IngestionPipeline:
    chunker = MagicMock()

    def _chunks(text, **_kw):
        return [
            {
                "content": f"{text} part {i}\n",
                "chunk_index": i,
                "section_title": None,
                "line_start": 0,
                "line_end": 0,
            }
            for i in range(parts)
        ]

    chunker.chunk.side_effect = _chunks
    chunker.chunk_markdown.side_effect = _chunks
    reader = MagicMock()
    reader.read.return_value = ("some body", {})
    pipeline = IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=pool),
        chunker=chunker,
        reader=reader,
        embedder=None,
    )
    return pipeline


def _items(store: KnowledgeStore, source_id: str) -> list[dict]:
    return [
        dict(r)
        for r in store.db.execute(
            "SELECT id, chunk_index, summary, extraction_failed_at, created_at, updated_at "
            "FROM items WHERE source_id = ? ORDER BY chunk_index",
            (source_id,),
        ).fetchall()
    ]


def _job(store: KnowledgeStore, job_id: str) -> dict:
    return dict(
        store.db.execute(
            "SELECT status, items_processed, items_total, error FROM ingestion_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
    )


async def _ingest_file(store, pipeline, tmp_path) -> tuple[str, str]:
    doc = tmp_path / "notes.txt"
    doc.write_text("some body")
    source_id = await asyncio.to_thread(store.add_source, "notes", "upload", str(doc))
    job_id = await pipeline.ingest_file(str(doc), source_id=source_id)
    return source_id, job_id


@pytest.mark.parametrize(
    "failed_answer",
    ["", "I could not read that chunk.", "[]"],
    ids=["empty-reply", "prose-reply", "non-dict-reply"],
)
async def test_a_file_chunk_whose_call_failed_is_stored_marked_and_counted(
    store, tmp_path, failed_answer
):
    pipeline = _pipeline(store, _Pool({1: failed_answer}))
    source_id, job_id = await _ingest_file(store, pipeline, tmp_path)

    items = await asyncio.to_thread(_items, store, source_id)
    assert [i["extraction_failed_at"] is not None for i in items] == [False, True]
    # Still stored and searchable: the chunk's text is all the Library has of it.
    assert items[1]["summary"] == ""
    hits = await asyncio.to_thread(store.search_items_fts, "body")
    assert {h["id"] for h in hits} >= {items[1]["id"]}
    # The mark is written by the insert itself, never by a later update.
    assert items[1]["created_at"] == items[1]["updated_at"]
    job = await asyncio.to_thread(_job, store, job_id)
    assert job == {
        "status": "completed",
        "items_processed": 2,
        "items_total": 2,
        "error": f"{EXTRACTION_INCOMPLETE_PREFIX}1 of 2 chunks",
    }


async def test_a_batch_that_raises_marks_every_sent_chunk(store, tmp_path):
    pipeline = _pipeline(store, _Pool(raises=True), parts=3)
    source_id, job_id = await _ingest_file(store, pipeline, tmp_path)

    items = await asyncio.to_thread(_items, store, source_id)
    assert len(items) == 3
    assert all(i["extraction_failed_at"] is not None for i in items)
    job = await asyncio.to_thread(_job, store, job_id)
    assert job["status"] == "completed"
    assert job["error"] == f"{EXTRACTION_INCOMPLETE_PREFIX}3 of 3 chunks"


async def test_a_fully_extracted_file_has_no_mark_and_no_error(store, tmp_path):
    pipeline = _pipeline(store, _Pool())
    source_id, job_id = await _ingest_file(store, pipeline, tmp_path)

    items = await asyncio.to_thread(_items, store, source_id)
    assert [i["extraction_failed_at"] for i in items] == [None, None]
    job = await asyncio.to_thread(_job, store, job_id)
    assert job["status"] == "completed"
    assert job["error"] is None


async def test_a_text_ingest_marks_and_counts_the_same_way(store):
    # ingest_text is the remote-sync path (sync.py) and the one the file path
    # does not share its body with.
    pipeline = _pipeline(store, _Pool({0: ""}))
    job_id = await pipeline.ingest_text("some body", "fetched page", source_type="manual")

    source_id = await asyncio.to_thread(
        lambda: store.db.execute(
            "SELECT source_id FROM ingestion_jobs WHERE id = ?", (job_id,)
        ).fetchone()[0]
    )
    items = await asyncio.to_thread(_items, store, source_id)
    assert [i["extraction_failed_at"] is not None for i in items] == [True, False]
    job = await asyncio.to_thread(_job, store, job_id)
    assert job["status"] == "completed"
    assert job["error"] == f"{EXTRACTION_INCOMPLETE_PREFIX}1 of 2 chunks"


def test_the_job_message_is_written_only_for_the_group_this_read_stored(tmp_path):
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        source_id = store.add_source("notes", "upload", "/notes.txt")
        store.db.execute(
            "INSERT INTO ingestion_jobs (id, source_id, status, created_at, updated_at) "
            "VALUES ('j', ?, 'completed', 'now', 'now')",
            (source_id,),
        )
        failed = [{"extraction_failed": True}, {}]

        def error() -> str | None:
            return store.db.execute("SELECT error FROM ingestion_jobs WHERE id = 'j'").fetchone()[0]

        # A rolled-back partial write stored nothing.
        record_failed_extractions(store, "j", failed, processed=1, kept=False)
        assert error() is None
        # The edit guard kept the old group: this read's chunks are not the source's.
        record_failed_extractions(store, "j", failed, processed=2, kept=True)
        assert error() is None
        record_failed_extractions(store, "j", failed, processed=2, kept=False)
        assert error() == f"{EXTRACTION_INCOMPLETE_PREFIX}1 of 2 chunks"
    finally:
        store.close()


def test_a_store_written_before_the_column_gains_it_null(tmp_path):
    path = tmp_path / "knowledge.db"
    store = KnowledgeStore(str(path))
    item_id = store.add_item(title="t", content="legacy chunk", item_type="document")
    store.close()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE items DROP COLUMN extraction_failed_at")
    raw.commit()
    raw.close()

    reopened = KnowledgeStore(str(path))
    try:
        row = reopened.db.execute(
            "SELECT extraction_failed_at FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        assert row[0] is None
    finally:
        reopened.close()


def test_a_bundle_import_does_not_carry_the_mark(tmp_path):
    # The mark describes a call this store made. An imported chunk was never
    # sent from the importing store, so its row starts unmarked.
    src = KnowledgeStore(str(tmp_path / "src.db"))
    dst = KnowledgeStore(str(tmp_path / "dst.db"))
    try:
        item_id = src.add_item(
            title="t", content="chunk", item_type="document", extraction_failed=True
        )
        bundle = src.export_all()
        assert bundle["items"][0]["extraction_failed_at"] is not None
        dst.import_bundle(bundle)
        row = dst.db.execute(
            "SELECT extraction_failed_at FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        assert row is not None and row[0] is None
    finally:
        src.close()
        dst.close()


def test_a_user_edit_keeps_the_mark_and_moves_only_updated_at(tmp_path):
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        item_id = store.add_item(
            title="t", content="chunk", item_type="document", extraction_failed=True
        )
        before = store.db.execute(
            "SELECT extraction_failed_at, created_at, updated_at FROM items WHERE id = ?",
            (item_id,),
        ).fetchone()
        assert before["extraction_failed_at"] is not None
        assert before["created_at"] == before["updated_at"]
        store.update_item(item_id, title="edited", extraction_failed_at=None)
        after = store.db.execute(
            "SELECT title, extraction_failed_at FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        # The PATCH route's writer cannot clear the mark: the column is not one
        # of the fields an item update may set.
        assert after["title"] == "edited"
        assert after["extraction_failed_at"] == before["extraction_failed_at"]
    finally:
        store.close()


class _FailingEditingPool:
    """Answers every call with ``""``; first edits one stored item, as the PATCH route does."""

    def __init__(self, store: KnowledgeStore):
        self.store = store
        self.fail = False
        self.edit_id: str | None = None

    async def send_batch(self, prompts, timeout=60.0, **_kw):
        if self.edit_id is not None:
            await asyncio.to_thread(self.store.update_item, self.edit_id, title="Kept title")
            self.edit_id = None
        if self.fail:
            return ["" for _ in prompts]
        return [_reply(0) for _ in prompts]

    async def send(self, prompt, timeout=60.0, **_kw):
        return ""


@pytest.mark.parametrize("edited", [False, True], ids=["replaced", "kept-by-edit"])
async def test_a_failed_reread_marks_the_group_it_stores_and_never_the_kept_one(tmp_path, edited):
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        folder = tmp_path / "folder"
        folder.mkdir()
        doc = folder / "doc.md"
        doc.write_text("# Doc\n\nFIRST-VERSION text.\n", encoding="utf-8")
        source_id = store.add_source("folder", "local_folder", str(folder))
        pool = _FailingEditingPool(store)
        pipeline = IngestionPipeline(
            store=store,
            extractor=EntityExtractor(pool=pool),
            chunker=HeadingAwareChunker(),
            reader=FileReader(),
            embedder=None,
        )
        watcher = FolderWatcher(store, pipeline)

        def source() -> dict:
            row = store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,))
            return dict(row.fetchone())

        def group() -> list[str]:
            row = store.db.execute(
                "SELECT item_ids FROM folder_file_state WHERE source_id = ?", (source_id,)
            ).fetchone()
            return json.loads(row["item_ids"])

        await watcher.scan_source(source())
        old_ids = group()
        # Stamped in the past, so the edit's stamp differs from it on any clock.
        store.db.execute(
            "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
            ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
        )
        store.db.commit()
        doc.write_text("# Doc\n\nSECOND-VERSION text.\n", encoding="utf-8")
        later = os.stat(doc).st_mtime + 10
        os.utime(doc, (later, later))
        pool.fail = True
        pool.edit_id = old_ids[0] if edited else None
        await watcher.scan_source(source())

        ids = group()
        marks = [
            store.db.execute(
                "SELECT extraction_failed_at FROM items WHERE id = ?", (i,)
            ).fetchone()[0]
            for i in ids
        ]
        error = store.db.execute(
            "SELECT error FROM ingestion_jobs WHERE source_id = ? ORDER BY created_at DESC, "
            "rowid DESC LIMIT 1",
            (source_id,),
        ).fetchone()[0]
        if edited:
            # The edit guard kept the old group: its own ingest extracted it, and
            # the failed read's chunks are not what the source holds.
            assert ids == old_ids
            assert marks == [None] * len(ids)
            assert error is None
        else:
            assert ids and set(ids).isdisjoint(old_ids)
            assert all(m is not None for m in marks)
            assert error == f"{EXTRACTION_INCOMPLETE_PREFIX}{len(ids)} of {len(ids)} chunks"
    finally:
        store.close()
