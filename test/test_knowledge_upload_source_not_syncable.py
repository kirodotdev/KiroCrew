"""Sync on an uploaded document's source is refused, like the Auto-added source.

An upload's source row carries the uri ``upload://<name>``, which is a label and
not a path: the staged copy it was read from is gone once the upload ends, so
the local-file task could only fail on it and stamp a healthy document's row
``error``. A manual Sync answers 409 ``source_not_syncable`` with the row's
status and items untouched, and the sources list marks the row
``syncable: false`` so the Sources tab offers no Sync button.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kh
from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import await_until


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
        side_effect=lambda chunks: [
            {"category": "document", "summary": "s", "entities": []} for _ in chunks
        ]
    )
    return IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )


def _make_app(store, pipeline) -> web.Application:
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    app["state"] = state
    app["knowledge_pipeline"] = pipeline
    app["knowledge_sync"] = MagicMock(get_connector=MagicMock(return_value=None))
    app["_bg_tasks"] = set()
    app.router.add_post("/api/knowledge/sources/{id}/sync", kh.sync_source)
    app.router.add_get("/api/knowledge/sources", kh.list_sources)
    return app


async def _upload(store, pipeline, tmp_path, name: str, status: str) -> str:
    staged = tmp_path / "kn_staged.md"
    staged.write_text("# Notes\nthe quarterly numbers\n", encoding="utf-8")
    sid = store.add_source(name=name, source_type="local_file", uri=f"upload://{name}")
    await pipeline.ingest_file(str(staged), original_name=name, source_id=sid)
    staged.unlink()  # the upload route removes its staged copy the same way
    store.db.execute("UPDATE sources SET sync_status = ? WHERE id = ?", (status, sid))
    store.db.commit()
    return sid


def _row(store, sid: str):
    return store.db.execute(
        "SELECT sync_status, "
        "(SELECT count(*) FROM items WHERE source_id = sources.id) AS items "
        "FROM sources WHERE id = ?",
        (sid,),
    ).fetchone()


class TestSyncUploadedSource:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["notes.md", "日報.md"])
    @pytest.mark.parametrize("status", ["synced", "error"])
    async def test_sync_is_refused_and_row_is_left_as_it_was(
        self, store, pipeline, tmp_path, name, status
    ):
        sid = await _upload(store, pipeline, tmp_path, name, status)
        before = tuple(_row(store, sid))
        assert before[1] >= 1
        app = _make_app(store, pipeline)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            body = await resp.json()
        assert resp.status == 409
        assert body["code"] == "source_not_syncable"
        assert not app["_bg_tasks"]
        assert tuple(_row(store, sid)) == before

    @pytest.mark.asyncio
    async def test_a_watched_file_source_still_syncs(self, store, pipeline, tmp_path):
        doc = tmp_path / "doc.md"
        doc.write_text("# Doc\nbody\n", encoding="utf-8")
        sid = store.add_source(name="doc.md", source_type="local_file", uri=str(doc))
        app = _make_app(store, pipeline)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            assert resp.status == 200
        await await_until(asyncio.gather(*list(app["_bg_tasks"])), what="file sync task")
        row = _row(store, sid)
        assert (row["sync_status"], row["items"] >= 1) == ("synced", True)


class TestListSourcesSyncable:
    @pytest.mark.asyncio
    async def test_an_upload_row_is_marked_not_syncable(self, store, pipeline, tmp_path):
        up = await _upload(store, pipeline, tmp_path, "notes.md", "synced")
        watched = store.add_source(
            name="doc.md", source_type="local_file", uri=str(tmp_path / "doc.md")
        )
        async with TestClient(TestServer(_make_app(store, pipeline))) as client:
            resp = await client.get("/api/knowledge/sources")
            rows = {r["id"]: r for r in await resp.json()}
        assert resp.status == 200
        assert rows[up]["syncable"] is False
        assert rows[watched]["syncable"] is True
