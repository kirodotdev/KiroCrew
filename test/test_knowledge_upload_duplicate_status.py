"""An upload the duplicate gate refuses must not leave its source 'syncing'.

``POST /api/knowledge/ingest`` stamps the upload's source row 'syncing' before the
pipeline runs, and relies on the pipeline to write the terminal status. The
pre-ingest duplicate gate (``_skip_as_duplicate``) ends the ingest early with a
``skipped_duplicate`` job row and writes no status, so the row would read
'syncing' until the next gateway start moved it to 'error'.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kn
from kiro_crew.knowledge.ingestion import DUPLICATE_JOB_STATUS, IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import await_until

BODY = b"# Notes\n\nThe quarterly plan is to ship the importer.\n"


def _one_chunk(text, **kw):
    return [
        {"content": text, "chunk_index": 0, "section_title": None, "line_start": 0, "line_end": 0}
    ]


@pytest.fixture()
def store(tmp_path):
    s = KnowledgeStore(str(tmp_path / "k.db"))
    yield s
    s.close()


@pytest.fixture()
def pipeline(store):
    extractor = MagicMock()
    extractor._pool = None
    extractor.extract_batch = AsyncMock(
        side_effect=lambda contents: [
            {"category": "document", "summary": "s", "entities": []} for _ in contents
        ]
    )
    chunker = MagicMock()
    for m in ("chunk", "chunk_markdown", "chunk_code", "chunk_slides"):
        getattr(chunker, m).side_effect = _one_chunk
    return IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=chunker,
        reader=FileReader(),
        embedder=None,
        dedup_enabled=False,
    )


def _make_app(store, pipeline) -> web.Application:
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    app["state"] = state
    app["knowledge_pipeline"] = pipeline
    app["_bg_tasks"] = set()
    app.router.add_post("/api/knowledge/ingest", kn.ingest_file)
    return app


async def _upload(client, name: str, body: bytes = BODY) -> str:
    form = FormData()
    form.add_field("file", body, filename=name, content_type="text/markdown")
    resp = await client.post("/api/knowledge/ingest", data=form)
    assert resp.status == 200, await resp.text()
    return (await resp.json())["source_id"]


async def _drain(app) -> None:
    tasks = list(app.get("_bg_tasks", ()))
    if tasks:
        await await_until(asyncio.gather(*tasks), what="upload ingest task")


def _status(store, source_id):
    row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (source_id,)).fetchone()
    return row["sync_status"]


def _last_synced(store, source_id):
    row = store.db.execute("SELECT last_synced FROM sources WHERE id = ?", (source_id,)).fetchone()
    return row["last_synced"]


def _jobs(store, source_id):
    return [
        r["status"]
        for r in store.db.execute(
            "SELECT status FROM ingestion_jobs WHERE source_id = ?", (source_id,)
        ).fetchall()
    ]


@pytest.mark.asyncio
async def test_the_first_upload_settles_synced(store, pipeline, monkeypatch):
    monkeypatch.setattr(kn, "_sel_log", lambda *a, **k: None)
    app = _make_app(store, pipeline)
    async with TestClient(TestServer(app)) as client:
        first = await _upload(client, "plan.md")
        await _drain(app)
    assert _status(store, first) == "synced"


@pytest.mark.asyncio
async def test_a_copy_under_another_name_settles_synced(store, pipeline, monkeypatch):
    monkeypatch.setattr(kn, "_sel_log", lambda *a, **k: None)
    app = _make_app(store, pipeline)
    async with TestClient(TestServer(app)) as client:
        await _upload(client, "plan.md")
        await _drain(app)
        copy = await _upload(client, "plan copy.md")
        await _drain(app)
    assert _jobs(store, copy) == [DUPLICATE_JOB_STATUS]
    assert _status(store, copy) == "synced"
    assert _last_synced(store, copy)


@pytest.mark.asyncio
async def test_a_copy_that_reuses_a_row_settles_synced(store, pipeline, monkeypatch):
    monkeypatch.setattr(kn, "_sel_log", lambda *a, **k: None)
    app = _make_app(store, pipeline)
    async with TestClient(TestServer(app)) as client:
        await _upload(client, "plan.md")
        await _drain(app)
        other = await _upload(client, "other.md", b"# Other\n\nSomething else.\n")
        await _drain(app)
        # The person edits other.md until it equals plan.md, then uploads it again.
        again = await _upload(client, "other.md")
        await _drain(app)
    assert again == other
    assert _status(store, other) == "synced"


@pytest.mark.asyncio
async def test_a_re_upload_of_the_same_file_settles_synced(store, pipeline, monkeypatch):
    monkeypatch.setattr(kn, "_sel_log", lambda *a, **k: None)
    app = _make_app(store, pipeline)
    async with TestClient(TestServer(app)) as client:
        first = await _upload(client, "plan.md")
        await _drain(app)
        again = await _upload(client, "plan.md")
        await _drain(app)
    assert again == first
    assert _status(store, first) == "synced"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "error"])
async def test_a_refused_ingest_leaves_a_row_that_is_not_syncing(store, pipeline, tmp_path, status):
    doc = tmp_path / "plan.md"
    doc.write_bytes(BODY)
    holder = store.add_source("plan.md", "upload", "upload://plan.md")
    await pipeline.ingest_file(str(doc), source_id=holder)
    other = store.add_source("copy.md", "upload", "upload://copy.md")
    store.db.execute("UPDATE sources SET sync_status = ? WHERE id = ?", (status, other))
    await pipeline.ingest_file(str(doc), source_id=other)
    assert _jobs(store, other) == [DUPLICATE_JOB_STATUS]
    assert _status(store, other) == status
    assert _last_synced(store, other) is None
