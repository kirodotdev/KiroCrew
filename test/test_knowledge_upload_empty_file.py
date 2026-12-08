"""An upload of a zero-byte file is refused, as the agent's document add refuses empty content.

``POST /api/knowledge/agent-document`` answers "content is required" for empty text,
and the ``knowledge_add_document`` tool refuses it before it calls the gateway. An
empty upload gets the same answer, so it cannot replace a stored document of the same
name with nothing, or add a source that reads ``synced`` and holds no items.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kn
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


def _app(store: KnowledgeStore) -> web.Application:
    extractor = MagicMock()
    extractor._pool = None
    extractor.extract_batch = AsyncMock(
        side_effect=lambda contents: [
            {"category": "document", "summary": "s", "entities": []} for _ in contents
        ]
    )
    pipeline = IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
        dedup_enabled=False,
    )
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    app["state"] = state
    app["knowledge_pipeline"] = pipeline
    app["_bg_tasks"] = set()
    app.router.add_post("/api/knowledge/ingest", kn.ingest_file)
    return app


async def _upload(client: TestClient, app: web.Application, data: bytes, name: str = "plan.md"):
    form = FormData()
    form.add_field("file", data, filename=name, content_type="text/markdown")
    resp = await client.post("/api/knowledge/ingest", data=form)
    tasks = list(app["_bg_tasks"])
    if tasks:
        await await_until(asyncio.gather(*tasks), what="the upload's background ingest")
    return resp


def _items(store: KnowledgeStore) -> int:
    return store.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]


def _sources(store: KnowledgeStore) -> int:
    return store.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0]


@pytest.mark.asyncio
async def test_an_empty_file_does_not_replace_the_document_it_shares_a_name_with(store) -> None:
    app = _app(store)
    async with TestClient(TestServer(app)) as client:
        first = await _upload(client, app, b"# Plan\nthe real text of the plan\n")
        assert first.status == 200
        assert _items(store) == 1

        resp = await _upload(client, app, b"")

        assert resp.status == 400
        assert await resp.json() == {"error": "content is required", "code": "content_required"}
        assert _items(store) == 1


@pytest.mark.asyncio
async def test_a_first_upload_of_an_empty_file_creates_no_source(store) -> None:
    app = _app(store)
    async with TestClient(TestServer(app)) as client:
        resp = await _upload(client, app, b"", name="empty.md")

        assert resp.status == 400
        assert _sources(store) == 0


@pytest.mark.asyncio
async def test_a_file_with_text_is_still_stored_and_replaced(store) -> None:
    app = _app(store)
    async with TestClient(TestServer(app)) as client:
        assert (await _upload(client, app, b"# Plan\nversion one of the plan\n")).status == 200
        assert (await _upload(client, app, b"# Plan\nversion two of the plan\n")).status == 200

        assert _items(store) == 1
        assert _sources(store) == 1
