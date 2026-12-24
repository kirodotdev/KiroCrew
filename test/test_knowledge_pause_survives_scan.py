"""A pause clicked while a folder scan runs stays paused in the sources list.

The Pause route writes ``sync_status='paused'`` and ``scan_paused`` in one take.
A scan that is already running ingests files until its next pause re-read (every
``_PAUSE_RECHECK_FILES`` files), and each ingest finalize stamps the row
``'synced'``. That stamp must not replace the person's pause: the list, the
watcher's pre-scan skip and the Resume control all read the column.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge as kh
from kiro_crew.dashboard.handlers.knowledge_sources import _adopt_source, _pause_source_row
from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import _PAUSE_RECHECK_FILES, FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.llm_pool import LLMPoolClosed
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.knowledge.sync import MAX_FAILURES, SyncScheduler
from kiro_crew.knowledge.url_fetch import FetchedPage
from kiro_crew.knowledge.watcher import KnowledgeWatcher

REPLY = json.dumps(
    {"title": "Doc", "entities": [], "relations": [], "category": "document", "summary": "s"}
)


class _PausingPool:
    """An extraction pool that runs the Pause route's own write on the first call."""

    def __init__(self, on_call=None):
        self.on_call = on_call
        self.calls = 0

    async def send_batch(self, prompts, timeout=60.0):
        self.calls += 1
        if self.calls == 1 and self.on_call is not None:
            await asyncio.to_thread(self.on_call)
        return [REPLY for _ in prompts]

    async def send(self, prompt, timeout=60.0):
        return ""


def _watcher(store: KnowledgeStore, pool) -> FolderWatcher:
    pipeline = IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=pool),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )
    return FolderWatcher(store, pipeline)


@pytest.fixture
def store(tmp_path, opened) -> KnowledgeStore:
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


def _folder(tmp_path, count: int):
    folder = tmp_path / "folder"
    folder.mkdir()
    for i in range(count):
        (folder / f"note{i:03d}.md").write_text(
            f"# Note {i}\n\nText of note {i}.\n", encoding="utf-8"
        )
    return folder


def _row(store: KnowledgeStore, source_id: str) -> dict:
    return dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "files", [1, 3, _PAUSE_RECHECK_FILES + 20], ids=["one", "few", "past-recheck"]
)
async def test_a_pause_during_a_scan_stays_paused(store, tmp_path, files):
    folder = _folder(tmp_path, files)
    source_id = store.add_source("folder", "local_folder", str(folder))
    pool = _PausingPool(on_call=lambda: _pause_source_row(store, source_id))
    watcher = _watcher(store, pool)

    await watcher.scan_source(_row(store, source_id))

    row = _row(store, source_id)
    assert json.loads(row["properties"]).get("scan_paused") is True
    assert row["sync_status"] == "paused", "the scan's ingest stamped over the person's pause"


@pytest.mark.asyncio
async def test_a_pause_after_the_scan_stays_paused(store, tmp_path):
    folder = _folder(tmp_path, 2)
    source_id = store.add_source("folder", "local_folder", str(folder))
    watcher = _watcher(store, _PausingPool())
    await watcher.scan_source(_row(store, source_id))
    assert _row(store, source_id)["sync_status"] == "synced"

    _pause_source_row(store, source_id)

    assert _row(store, source_id)["sync_status"] == "paused"


@pytest.mark.asyncio
async def test_an_unpaused_scan_still_ends_synced(store, tmp_path):
    folder = _folder(tmp_path, 3)
    source_id = store.add_source("folder", "local_folder", str(folder))
    watcher = _watcher(store, _PausingPool())

    await watcher.scan_source(_row(store, source_id))

    assert _row(store, source_id)["sync_status"] == "synced"


@pytest.mark.asyncio
async def test_a_resume_after_a_pause_lost_mid_scan_picks_up_new_files(store, tmp_path):
    folder = _folder(tmp_path, 3)
    source_id = store.add_source("folder", "local_folder", str(folder))
    pool = _PausingPool(on_call=lambda: _pause_source_row(store, source_id))
    await _watcher(store, pool).scan_source(_row(store, source_id))
    assert _row(store, source_id)["sync_status"] == "paused"

    _adopt_source(store, source_id, event="source.resume")
    (folder / "new-note.md").write_text("# New note\n\nAdded after the pause.\n", encoding="utf-8")
    await _watcher(store, _PausingPool()).scan_source(_row(store, source_id))

    row = _row(store, source_id)
    assert row["sync_status"] == "synced"
    assert "scan_paused" not in json.loads(row["properties"])
    contents = [
        r["content"]
        for r in store.db.execute(
            "SELECT content FROM items WHERE source_id = ?", (source_id,)
        ).fetchall()
    ]
    assert any("Added after the pause." in c for c in contents), contents


@pytest.mark.asyncio
async def test_a_resume_after_a_pause_then_syncs(store, tmp_path):
    folder = _folder(tmp_path, 3)
    source_id = store.add_source("folder", "local_folder", str(folder))
    _pause_source_row(store, source_id)
    _adopt_source(store, source_id, event="source.resume")
    watcher = _watcher(store, _PausingPool())

    await watcher.scan_source(_row(store, source_id))

    row = _row(store, source_id)
    assert "scan_paused" not in json.loads(row["properties"])
    assert row["sync_status"] == "synced"


@pytest.mark.asyncio
async def test_a_pause_during_a_text_ingest_stays_paused(store):
    source_id = store.add_source("pasted", "manual", "manual://pasted")
    pool = _PausingPool(on_call=lambda: _pause_source_row(store, source_id))
    pipeline = IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=pool),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )

    await pipeline.ingest_text("# Pasted\n\nSome text.\n", "pasted", "manual", source_id=source_id)

    assert pool.calls >= 1
    assert _row(store, source_id)["sync_status"] == "paused"


URL = "https://example.com/page"
TEXT = "# Page\n\nSome text.\n"


async def _local_file_sync(store, pipeline, tmp_path, monkeypatch) -> tuple:
    path = tmp_path / "doc.md"
    path.write_text(TEXT, encoding="utf-8")
    sid = store.add_source("doc.md", "local_file", str(path))
    return sid, lambda: kh._ingest_local_file_task(pipeline, store, str(path), sid)


async def _url_sync(store, pipeline, tmp_path, monkeypatch) -> tuple:
    sid = store.add_source("page", "web", URL)
    monkeypatch.setattr(kh, "_doc_ingest_hosts", lambda: ["example.com"])
    monkeypatch.setattr(
        kh, "fetch_page", AsyncMock(return_value=FetchedPage(url=URL, text=TEXT, suffix=".md"))
    )
    return sid, lambda: kh._background_url_sync(sid, URL, "page", store, pipeline)


async def _ingest_text_route(store, pipeline, tmp_path, monkeypatch) -> tuple:
    sid = store.add_source("page", "web", URL)
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    app["state"] = state
    app["knowledge_pipeline"] = pipeline
    app.router.add_post("/api/knowledge/sources/{id}/ingest-text", kh.ingest_text)

    async def post() -> None:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text", json={"text": TEXT}
            )
            assert resp.status == 200, await resp.text()

    return sid, post


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", [True, False], ids=["paused", "unpaused"])
@pytest.mark.parametrize(
    "route", [_local_file_sync, _url_sync, _ingest_text_route], ids=["file", "url", "ingest-text"]
)
async def test_a_dashboard_sync_keeps_a_pause_clicked_during_it(
    store, tmp_path, monkeypatch, route, pause
):
    holder: dict = {}
    pool = _PausingPool(
        on_call=(lambda: _pause_source_row(store, holder["sid"])) if pause else None
    )
    pipeline = IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=pool),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )
    holder["sid"], run = await route(store, pipeline, tmp_path, monkeypatch)

    await run()

    assert pool.calls >= 1
    assert _row(store, holder["sid"])["sync_status"] == ("paused" if pause else "synced")


class _ClosingPool(_PausingPool):
    """Runs the hook, then fails the ingest the way a pool shut down under it does."""

    async def send_batch(self, prompts, timeout=60.0):
        await super().send_batch(prompts, timeout)
        raise LLMPoolClosed()


def _job_statuses(store: KnowledgeStore, source_id: str) -> list[str]:
    rows = store.db.execute(
        "SELECT status FROM ingestion_jobs WHERE source_id = ?", (source_id,)
    ).fetchall()
    return [r["status"] for r in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", [True, False], ids=["paused", "unpaused"])
async def test_a_failed_sweep_ingest_keeps_a_pause_clicked_during_it(store, tmp_path, pause):
    """'error' is a status the single-file sweep reads. Stamped over a pause, it
    has the next sweep read the file again with nobody resuming it."""
    path = tmp_path / "doc.md"
    path.write_text(TEXT, encoding="utf-8")
    source_id = store.add_source("doc.md", "local_file", str(path))
    pool = _ClosingPool(on_call=(lambda: _pause_source_row(store, source_id)) if pause else None)
    sweeper = KnowledgeWatcher(store=store, pipeline=_watcher(store, pool).pipeline)

    await sweeper._scan()

    assert pool.calls == 1
    assert _row(store, source_id)["sync_status"] == ("paused" if pause else "error")
    assert _job_statuses(store, source_id) == ["failed"], "the failure stays on the job"

    await sweeper._scan()

    assert pool.calls == (1 if pause else 2)


@pytest.mark.asyncio
async def test_a_failed_folder_ingest_keeps_a_pause_clicked_during_it(store, tmp_path):
    folder = _folder(tmp_path, 1)
    source_id = store.add_source("folder", "local_folder", str(folder))
    pool = _ClosingPool(on_call=lambda: _pause_source_row(store, source_id))

    # A pool that shut down ends the scan: the folder watcher hands it on.
    with pytest.raises(LLMPoolClosed):
        await _watcher(store, pool).scan_source(_row(store, source_id))

    assert pool.calls == 1
    assert _row(store, source_id)["sync_status"] == "paused"
    assert _job_statuses(store, source_id) == ["failed"]


@pytest.mark.parametrize("pause", [True, False], ids=["paused", "unpaused"])
def test_a_sync_that_keeps_failing_does_not_end_a_pause(store, pause):
    """The scheduler's failure count is still kept; only the stamp is held back."""
    source_id = store.add_source("remote", "webhook", "x://remote")
    if pause:
        _pause_source_row(store, source_id)
    scheduler = SyncScheduler(store, MagicMock(), {})

    for _ in range(MAX_FAILURES):
        scheduler._record_failure(source_id)

    row = _row(store, source_id)
    assert json.loads(row["properties"])["consecutive_failures"] == MAX_FAILURES
    assert row["sync_status"] == ("paused" if pause else "error")


@pytest.mark.parametrize(
    ("status", "kept"),
    [
        ("paused", True),
        ("pending_confirmation", True),
        ("pending", False),
        ("active", False),
        ("syncing", False),
        ("synced", False),
        ("missing", False),
    ],
)
def test_an_error_stamp_replaces_every_status_but_a_held_one(store, status, kept):
    source_id = store.add_source("doc.md", "local_file", "/nowhere/doc.md")
    store.update_source(source_id, sync_status=status)

    def _fail(props: dict) -> str:
        props["note"] = "written"
        return "error"

    assert store.revise_source_properties(source_id, _fail)["note"] == "written"
    assert _row(store, source_id)["sync_status"] == (status if kept else "error")
