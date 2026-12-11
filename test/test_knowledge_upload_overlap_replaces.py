"""Two uploads of one file name whose ingests overlap leave only the later one.

An upload whose name matches an existing ``upload://`` row re-uses that row, and
its ingest replaces the item group it read at its gate. When the second upload
arrived while the first was still extracting, both gates read the same group, so
each finalize deleted only that group and the row kept both versions: the older
text went on answering search. The second upload now waits for the first one's
ingest, then replaces it, as an upload made after the first had finished does.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kh
from kiro_crew.dashboard.handlers import knowledge_ingest
from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import await_until, until_parked

DRAFT = b"# Notes\nthe draft numbers are wrong\n"
FINAL = b"# Notes\nthe final numbers are right\n"


class _ParkFirstExtraction:
    """Fake extractor: the first extraction waits for ``release``, later ones return."""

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


def _app(store: KnowledgeStore, extractor: _ParkFirstExtraction) -> web.Application:
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    app["state"] = state
    app["knowledge_pipeline"] = IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )
    app["knowledge_sync"] = MagicMock(get_connector=MagicMock(return_value=None))
    app["_bg_tasks"] = set()
    app.router.add_post("/api/knowledge/ingest", kh.ingest_file)
    return app


async def _upload(client: TestClient, app: web.Application, name: str, body: bytes):
    before = set(app["_bg_tasks"])
    form = FormData()
    form.add_field("file", body, filename=name, content_type="text/markdown")
    resp = await client.post("/api/knowledge/ingest", data=form)
    assert resp.status == 200, await resp.text()
    (task,) = set(app["_bg_tasks"]) - before
    return (await resp.json())["source_id"], task


async def _second_has_done_what_it_can(sid: str, task: asyncio.Task) -> None:
    """With the row lock the second ingest parks behind the first; with no lock
    registry it runs to its end on its own. Either way nothing it does later can
    run first, and a tree without the lock fails on the symptom asserted below,
    not on a missing attribute."""
    locks = getattr(knowledge_ingest, "_UPLOAD_ROW_LOCKS", None)
    if locks is None:
        await await_until(task, what="the second upload's ingest")
    else:
        lock, _refs = locks._locks[sid]
        await until_parked(lock)


def _texts(store: KnowledgeStore, sid: str) -> list[str]:
    rows = store.db.execute(
        "SELECT content FROM items WHERE source_id = ? AND status = 'active' "
        "ORDER BY created_at",
        (sid,),
    ).fetchall()
    return [r["content"] for r in rows]


def _hits(store: KnowledgeStore, word: str) -> int:
    return store.db.execute(
        "SELECT count(*) FROM items_fts WHERE items_fts MATCH ?", (word,)
    ).fetchone()[0]


class TestOverlappingUploadsOfOneName:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["notes.md", "日報.md"])
    async def test_the_later_upload_replaces_the_earlier_one(self, store, name):
        extractor = _ParkFirstExtraction()
        app = _app(store, extractor)
        async with TestClient(TestServer(app)) as client:
            sid, first = await _upload(client, app, name, DRAFT)
            await until_parked(extractor.release)
            sid2, second = await _upload(client, app, name, FINAL)
            assert sid2 == sid
            await _second_has_done_what_it_can(sid, second)
            extractor.release.set()
            await await_until(asyncio.gather(first, second), what="both upload ingests")
        texts = _texts(store, sid)
        assert len(texts) == 1, texts
        assert "final numbers" in texts[0]
        assert (_hits(store, "draft"), _hits(store, "final")) == (0, 1)
        row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "synced"

    @pytest.mark.asyncio
    async def test_the_same_file_dropped_twice_is_stored_once(self, store):
        extractor = _ParkFirstExtraction()
        app = _app(store, extractor)
        async with TestClient(TestServer(app)) as client:
            sid, first = await _upload(client, app, "notes.md", DRAFT)
            await until_parked(extractor.release)
            _, second = await _upload(client, app, "notes.md", DRAFT)
            await _second_has_done_what_it_can(sid, second)
            extractor.release.set()
            await await_until(asyncio.gather(first, second), what="both upload ingests")
        assert len(_texts(store, sid)) == 1
        assert _hits(store, "draft") == 1

    @pytest.mark.asyncio
    async def test_uploads_of_two_names_do_not_wait_for_each_other(self, store):
        extractor = _ParkFirstExtraction()
        app = _app(store, extractor)
        async with TestClient(TestServer(app)) as client:
            sid_a, first = await _upload(client, app, "a.md", DRAFT)
            await until_parked(extractor.release)
            sid_b, second = await _upload(client, app, "b.md", FINAL)
            assert sid_b != sid_a
            await await_until(second, what="the other name's ingest, while the first one waits")
            extractor.release.set()
            await await_until(first, what="the first upload's ingest")
        assert len(_texts(store, sid_a)) == 1 and len(_texts(store, sid_b)) == 1

    @pytest.mark.asyncio
    async def test_a_later_upload_after_the_first_ended_still_replaces_it(self, store):
        extractor = _ParkFirstExtraction()
        extractor.release.set()
        app = _app(store, extractor)
        async with TestClient(TestServer(app)) as client:
            sid, first = await _upload(client, app, "notes.md", DRAFT)
            await await_until(first, what="the first upload's ingest")
            _, second = await _upload(client, app, "notes.md", FINAL)
            await await_until(second, what="the second upload's ingest")
        texts = _texts(store, sid)
        assert len(texts) == 1 and "final numbers" in texts[0]
