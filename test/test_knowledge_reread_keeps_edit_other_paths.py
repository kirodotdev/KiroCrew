"""A document read again on any non-folder path keeps a chunk the user archived meanwhile.

The folder path's rule (``test_knowledge_folder_reread_keeps_edit.py``) on the
other reads that replace a document's item group: a watched or synced single
local file, a URL sync, an agent's text submission, a re-upload, the scheduled
remote sync, an artifact re-ingest and an agent's re-add of its own document. A
chunk archived through the item PATCH route while the read extracts is the newer
act, so the old group stays as the user left it, is not handed to the
post-ingest de-duplication, and the new text waits for the next read.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import knowledge as kh
from kiro_crew.knowledge.agent_source import add_agent_document
from kiro_crew.knowledge.artifact_ingest import (
    ensure_artifact_source,
    ingest_artifact,
    remove_artifact,
)
from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.dedup import DocRef, _collapse_doc
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.knowledge.sync import SyncScheduler
from kiro_crew.knowledge.url_fetch import FetchedPage
from kiro_crew.knowledge.watcher import KnowledgeWatcher

REPLY = json.dumps(
    {"title": "Doc", "entities": [], "relations": [], "category": "document", "summary": "s"}
)
FIRST = "# Doc\n\nFIRST-VERSION text.\n"
SECOND = "# Doc\n\nSECOND-VERSION text.\n"
THIRD = "# Doc\n\nTHIRD-VERSION text.\n"
URL = "https://example.com/page"


class _EditingPool:
    """An extraction pool that archives one stored item, as the PATCH route does, when asked."""

    def __init__(self, store: KnowledgeStore):
        self.store = store
        self.edit_id: str | None = None
        self.extracted = 0

    async def send_batch(self, prompts, timeout=60.0):
        self.extracted += len(prompts)
        if self.edit_id is not None:
            await asyncio.to_thread(self.store.update_item, self.edit_id, status="archived")
            self.edit_id = None
        return [REPLY for _ in prompts]

    async def send(self, prompt, timeout=60.0):
        return ""


@pytest.fixture
def store(tmp_path, opened) -> KnowledgeStore:
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


def _write(env: dict, text: str) -> None:
    """Write the file with an mtime past the last one, so the sweep sees a change on any clock."""
    env["mtime"] = env.get("mtime", 1_700_000_000) + 10
    env["file"].write_text(text, encoding="utf-8")
    os.utime(env["file"], (env["mtime"], env["mtime"]))


def _source(env: dict, name: str, source_type: str, uri: str) -> str:
    """The one source a path reads into, added before its first read."""
    if "sid" not in env:
        env["sid"] = env["store"].add_source(name, source_type, uri)
    return env["sid"]


async def _watched_file(env: dict, text: str) -> str:
    _write(env, text)
    sid = _source(env, "doc.md", "local_file", str(env["file"]))
    watcher = KnowledgeWatcher(env["store"], env["pipeline"])
    watcher._sweep_chunk_budget = lambda: 0  # type: ignore[method-assign]
    watcher._battery_budget = lambda budget: budget  # type: ignore[method-assign]
    watcher._maybe_reembed_stale = AsyncMock()  # type: ignore[method-assign]
    watcher._maybe_dedup_sweep = AsyncMock()  # type: ignore[method-assign]
    await watcher._scan()
    return sid


async def _local_file_sync(env: dict, text: str) -> str:
    _write(env, text)
    sid = _source(env, "doc.md", "local_file", str(env["file"]))
    await kh._ingest_local_file_task(env["pipeline"], env["store"], str(env["file"]), sid)
    return sid


async def _url_sync(env: dict, text: str) -> str:
    sid = _source(env, "page", "web", URL)
    env["monkeypatch"].setattr(kh, "_doc_ingest_hosts", lambda: ["example.com"])
    env["monkeypatch"].setattr(
        kh, "fetch_page", AsyncMock(return_value=FetchedPage(url=URL, text=text, suffix=".md"))
    )
    await kh._background_url_sync(sid, URL, "page", env["store"], env["pipeline"])
    return sid


def _app(env: dict) -> web.Application:
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = env["store"]
    app["state"] = state
    app["knowledge_pipeline"] = env["pipeline"]
    app["_bg_tasks"] = set()
    app.router.add_post("/api/knowledge/ingest", kh.ingest_file)
    app.router.add_post("/api/knowledge/sources/{id}/ingest-text", kh.ingest_text)
    return app


async def _agent_text(env: dict, text: str) -> str:
    sid = _source(env, "page", "web", URL)
    async with TestClient(TestServer(_app(env))) as client:
        resp = await client.post(f"/api/knowledge/sources/{sid}/ingest-text", json={"text": text})
        assert resp.status == 200, await resp.text()
    return sid


async def _upload(env: dict, text: str) -> str:
    env["monkeypatch"].setattr(kh, "_sel_log", lambda *a, **k: None)
    app = _app(env)
    form = FormData()
    form.add_field("file", text.encode(), filename="notes.md", content_type="text/markdown")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/knowledge/ingest", data=form)
        assert resp.status == 200, await resp.text()
        sid = (await resp.json())["source_id"]
        await asyncio.gather(*app["_bg_tasks"])
    return sid


async def _remote_sync(env: dict, text: str) -> str:
    sid = _source(env, "space", "remote", URL)
    connector = MagicMock(
        detect_changes=AsyncMock(return_value=True), fetch=AsyncMock(return_value=(text, {}))
    )
    result = await SyncScheduler(env["store"], env["pipeline"], {"remote": connector}).sync_source(
        sid
    )
    assert result["synced"], result
    return sid


async def _artifact(env: dict, text: str) -> str:
    art_store = env.setdefault("art_store", ArtifactStore(root=env["file"].parent / "artifacts"))
    if "slug" in env:
        art_store.update(env["slug"], content=text, snapshot=True)
    else:
        env["slug"] = art_store.create(name="Doc", content=text, kind="markdown").slug
    sid, _ = ensure_artifact_source(env["store"])
    await ingest_artifact(env["pipeline"], art_store, env["slug"], sid, {"markdown"})
    return sid


async def _agent_document(env: dict, text: str) -> str:
    env["result"] = await add_agent_document(
        env["pipeline"], title="Doc", content=text, source_uri="test://doc"
    )
    return env["result"]["source_id"]


def _env(store: KnowledgeStore, tmp_path, monkeypatch) -> tuple[dict, _EditingPool]:
    pool = _EditingPool(store)
    pipeline = IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=pool),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
    )
    env = {
        "store": store,
        "pipeline": pipeline,
        "file": tmp_path / "doc.md",
        "monkeypatch": monkeypatch,
    }
    return env, pool


async def _read_twice_archiving(env: dict, pool: _EditingPool, read) -> tuple[str, list[str]]:
    """Read FIRST, then SECOND while one of FIRST's items is archived; return the source and ids."""
    store = env["store"]
    sid = await read(env, FIRST)
    old_ids = [
        r["id"] for r in store.db.execute("SELECT id FROM items WHERE source_id = ?", (sid,))
    ]
    assert old_ids
    # Stamped in the past, so the edit's stamp differs on any clock.
    store.db.execute(
        "UPDATE items SET created_at = '2000-01-01T00:00:00', updated_at = '2000-01-01T00:00:00'"
        " WHERE source_id = ?",
        (sid,),
    )
    store.db.commit()

    pool.edit_id, pool.extracted = old_ids[0], 0
    env["pipeline"]._maybe_dedup = MagicMock(wraps=env["pipeline"]._maybe_dedup)
    assert await read(env, SECOND) == sid
    return sid, old_ids


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read",
    [
        _watched_file,
        _local_file_sync,
        _url_sync,
        _agent_text,
        _upload,
        _remote_sync,
        _artifact,
        _agent_document,
    ],
    ids=[
        "watched-file",
        "local-file-sync",
        "url-sync",
        "agent-text",
        "upload",
        "remote-sync",
        "artifact",
        "agent-document",
    ],
)
async def test_a_chunk_archived_during_a_reread_keeps_the_old_group(
    store, tmp_path, monkeypatch, read
):
    env, pool = _env(store, tmp_path, monkeypatch)
    pipeline = env["pipeline"]
    sid, old_ids = await _read_twice_archiving(env, pool, read)

    assert pool.extracted and pool.edit_id is None, "the second read extracted nothing"
    archived = store.get_item(old_ids[0])
    assert archived is not None, "the read deleted the item archived during extraction"
    assert archived["status"] == "archived"
    rows = store.db.execute("SELECT id, content FROM items WHERE source_id = ?", (sid,)).fetchall()
    assert sorted(r["id"] for r in rows) == sorted(old_ids)
    assert not any("SECOND-VERSION" in r["content"] for r in rows)
    pipeline._maybe_dedup.assert_not_called()  # a collapse could delete the kept edit


@pytest.mark.asyncio
async def test_a_kept_artifact_is_read_again_only_once_it_changes(store, tmp_path, monkeypatch):
    env, pool = _env(store, tmp_path, monkeypatch)
    sid, old_ids = await _read_twice_archiving(env, pool, _artifact)
    row = store.db.execute(
        "SELECT content_hash, item_ids FROM artifact_item_state WHERE slug = ?", (env["slug"],)
    ).fetchone()
    assert row["content_hash"] == hashlib.sha256(SECOND.encode()).hexdigest()
    assert sorted(json.loads(row["item_ids"])) == sorted(old_ids)

    pool.extracted = 0
    await ingest_artifact(env["pipeline"], env["art_store"], env["slug"], sid, {"markdown"})
    assert pool.extracted == 0, "the unchanged artifact was read again"
    await _artifact(env, THIRD)
    assert store.get_item(old_ids[0]) is None, "the artifact's next change kept the old group"


@pytest.mark.asyncio
async def test_a_collapsed_kept_artifact_gives_up_its_claim_when_removed(
    store, tmp_path, monkeypatch
):
    env, pool = _env(store, tmp_path, monkeypatch)
    sid, old_ids = await _read_twice_archiving(env, pool, _artifact)
    kept_hash = store.db.execute(
        "SELECT content_hash FROM items WHERE id = ?", (old_ids[0],)
    ).fetchone()["content_hash"]
    other = store.add_source("copy", "web", "https://example.com/copy")
    twin = store.add_item("Doc", FIRST, "document", source_id=other, content_hash=kept_hash)
    store.add_source_location(twin, other)
    # The collapse keeps a loser with an archived item; this test is about the claim.
    store.db.execute("UPDATE items SET updated_at = created_at WHERE source_id = ?", (sid,))
    store.db.commit()

    def doc(source_id: str, item_ids: list[str], recency: float) -> DocRef:
        return DocRef(
            source_id=source_id,
            source_type="web",
            filename="Doc",
            item_ids=item_ids,
            content_hash=kept_hash,
            embedding_sig=None,
            recency=recency,
            resident_since=1.0,
        )

    assert _collapse_doc(store, doc(sid, old_ids, 1.0), doc(other, [twin], 2.0))
    assert sid in store.sources_holding_item(twin)
    remove_artifact(store, sid, env["slug"])
    assert sid not in store.sources_holding_item(twin), "the removed artifact kept its claim"


@pytest.mark.asyncio
async def test_a_kept_agent_add_is_not_reported_added_and_the_next_add_reads_again(
    store, tmp_path, monkeypatch
):
    env, pool = _env(store, tmp_path, monkeypatch)
    _, old_ids = await _read_twice_archiving(env, pool, _agent_document)
    assert env["result"]["status"] == "duplicate"
    slug = env["result"]["slug"]
    row = store.db.execute(
        "SELECT content_hash, item_ids FROM agent_item_state WHERE slug = ?", (slug,)
    ).fetchone()
    assert row["content_hash"] == hashlib.sha256(FIRST.encode()).hexdigest()
    assert sorted(json.loads(row["item_ids"])) == sorted(old_ids)
    intent = store.db.execute("SELECT 1 FROM agent_ingest_intent WHERE slug = ?", (slug,))
    assert not intent.fetchall()

    await _agent_document(env, SECOND)
    assert env["result"]["status"] == "added"
    assert store.get_item(old_ids[0]) is None, "the agent's next add kept the old group"
