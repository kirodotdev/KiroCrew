"""A document whose end the chunker dropped says so, on the source and in the tool's reply.

These drive the real chunker, pipeline, store and routes with a stand-in extractor and
a small chunk size, so a short document passes the same piece cap a 650 KB one does.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers.knowledge import list_source_files, list_sources
from kiro_crew.knowledge.agent_source import add_agent_document
from kiro_crew.knowledge.chunker import (
    MAX_CHUNKS_PER_FILE,
    MAX_MERGE_WIDTH,
    HeadingAwareChunker,
)
from kiro_crew.knowledge.dedup import dedup_sweep
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.partial_index import mark_partial, partial_lines, partial_sources
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.mcp_core import _call_tool_inner

_KEPT = MAX_CHUNKS_PER_FILE * MAX_MERGE_WIDTH
_TOTAL = _KEPT + 30
#: One piece per line at target size 10, so the cap falls after line _KEPT.
_LONG = "\n".join(f"w{i} a b c d e f" for i in range(1, _TOTAL + 1))
_CUT = {"indexed_lines": _KEPT, "document_lines": _TOTAL}


def _chunker() -> HeadingAwareChunker:
    return HeadingAwareChunker(target_size=10, overlap=0)


@pytest.fixture()
def store(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


@pytest.fixture()
def pipeline(store):
    extractor = MagicMock()
    extractor._pool = None
    extractor.extract_batch = AsyncMock(
        side_effect=lambda contents: [
            {"category": "document", "summary": "s", "entities": []} for _ in contents
        ]
    )
    return IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=_chunker(),
        reader=FileReader(),
        embedder=None,
        dedup_enabled=False,
    )


async def _get(store, path: str):
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    state.owner_id = ""
    app["state"] = state
    app.router.add_get("/api/knowledge/sources", list_sources)
    app.router.add_get("/api/knowledge/sources/{id}/files", list_source_files)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/knowledge/sources" + path)
        assert resp.status == 200, await resp.text()
        return await resp.json()


def _slides(count: int) -> str:
    return "\n".join(f"## Slide {i}\nbody {i}" for i in range(count))


@pytest.mark.parametrize(
    ("chunks", "partial"),
    [
        (lambda c: c.chunk(_LONG), (_KEPT, _TOTAL)),
        (lambda c: c.chunk_markdown(f"# T\n{_LONG}"), (_KEPT, _TOTAL + 1)),
        (lambda c: c.chunk_slides(_slides(_TOTAL)), (_KEPT * 2, _TOTAL * 2)),
        # The cut falls inside the only line, so no whole line is kept.
        (lambda c: c.chunk("あ" * 10 * _TOTAL), (0, 1)),
    ],
    ids=["text", "markdown", "slides", "one-line"],
)
def test_every_chunk_of_a_cut_document_carries_how_far_it_goes(chunks, partial):
    out = chunks(_chunker())
    assert len(out) == MAX_CHUNKS_PER_FILE
    assert {c["partial"] for c in out} == {partial}


@pytest.mark.parametrize("overlap", [1, 5, 200])
def test_overlap_between_chunks_does_not_move_the_reported_line(overlap):
    # Overlap repeats kept text at the next chunk's start, never text past the cut.
    out = HeadingAwareChunker(target_size=10, overlap=overlap).chunk(_LONG)
    stored = {word for c in out for word in c["content"].split() if word[1:]}
    assert stored == {f"w{i}" for i in range(1, _KEPT + 1)}
    assert {c["partial"] for c in out} == {(_KEPT, _TOTAL)}


def test_a_document_that_fits_carries_no_mark():
    whole = "\n".join(_LONG.split("\n")[:_KEPT])
    for out in (_chunker().chunk(whole), _chunker().chunk_slides(_slides(_KEPT))):
        assert len(out) == MAX_CHUNKS_PER_FILE
        assert not any("partial" in c for c in out)


@pytest.mark.asyncio
async def test_a_partly_indexed_file_says_so_on_its_source_until_it_fits(store, pipeline, tmp_path):
    doc = tmp_path / "long.txt"
    doc.write_text(_LONG, encoding="utf-8")
    await pipeline.ingest_file(str(doc))
    (source,) = await _get(store, "")
    assert source["sync_status"] == "synced"
    assert source["partial"] == {"documents": 1, **_CUT}

    # The mark lives on the replaced chunks, so a version that fits clears it.
    doc.write_text("short", encoding="utf-8")
    await pipeline.ingest_file(str(doc))
    (source,) = await _get(store, "")
    assert source["partial"] is None


@pytest.mark.asyncio
async def test_a_synced_text_is_marked_too(store, pipeline):
    await pipeline.ingest_text(_LONG, "fetched page")
    (source,) = await _get(store, "")
    assert source["partial"] == {"documents": 1, **_CUT}


@pytest.mark.asyncio
async def test_a_folder_counts_its_partly_indexed_files_and_names_them(store, pipeline, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "long.txt").write_text(_LONG, encoding="utf-8")
    (folder / "short.txt").write_text("short", encoding="utf-8")
    source_id = store.add_source("docs", "local_folder", str(folder))
    source = dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())
    await FolderWatcher(store, pipeline).scan_source(source)

    (source,) = await _get(store, "")
    # No line figures: they would read as the folder's own.
    assert source["partial"] == {"documents": 1}
    listed = (await _get(store, f"/{source_id}/files"))["files"]
    files = {Path(f["file_path"]).name: f for f in listed}
    assert {k: files["long.txt"][k] for k in _CUT} == _CUT
    assert "document_lines" not in files["short.txt"]


@pytest.mark.asyncio
async def test_an_agent_add_reports_the_cut_on_the_first_add_and_every_repeat(store, pipeline):
    async def add(uri: str) -> dict:
        return await add_agent_document(pipeline, title="Long", content=_LONG, source_uri=uri)

    first, again, twin = await add("doc://a"), await add("doc://a"), await add("doc://b")
    assert [r["status"] for r in (first, again, twin)] == ["added", "duplicate", "duplicate"]
    for result in (first, again, twin):
        assert {k: result[k] for k in _CUT} == _CUT

    short = await add_agent_document(pipeline, title="S", content="short", source_uri="doc://s")
    assert short["status"] == "added" and "document_lines" not in short


@pytest.mark.asyncio
async def test_an_agent_add_another_source_already_holds_reports_that_copys_cut(
    store, pipeline, tmp_path
):
    doc = tmp_path / "long.md"
    doc.write_text(_LONG, encoding="utf-8")
    source_id = store.add_source("long", "local_folder", str(tmp_path))
    await pipeline.ingest_file(str(doc), source_id=source_id)
    result = await add_agent_document(pipeline, title="L", content=_LONG, source_uri="doc://a")
    assert result["status"] == "duplicate"
    assert {k: result[k] for k in _CUT} == _CUT


@pytest.mark.asyncio
async def test_an_agent_add_never_reports_the_cut_of_another_readers_copy(store, pipeline):
    content_hash = hashlib.sha256(b"body").hexdigest()
    for name, audience, cut in (("bot", "member-a", (3, 9)), ("all", None, None)):
        source_id = store.add_source(name, "local_folder", f"/{name}", audience=audience)
        item_id = store.add_item(
            "t", "body", "document", source_id=source_id, content_hash=content_hash
        )
        store.add_source_location(item_id=item_id, source_id=source_id)
        mark_partial(store, item_id, cut)
    result = await add_agent_document(pipeline, title="L", content="body", source_uri="doc://a")
    assert result["status"] == "duplicate" and "document_lines" not in result


@pytest.mark.asyncio
async def test_two_files_of_the_same_long_text_count_as_two(store, pipeline, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("a.txt", "b.txt"):
        (folder / name).write_text(_LONG, encoding="utf-8")
    source_id = store.add_source("docs", "local_folder", str(folder))
    source = dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())
    await FolderWatcher(store, pipeline).scan_source(source)
    (source,) = await _get(store, "")
    assert source["partial"] == {"documents": 2}


@pytest.mark.parametrize(("marked", "expected"), [(True, _CUT), (False, {})])
@pytest.mark.asyncio
async def test_a_collapse_leaves_the_surviving_copy_its_own_mark(store, pipeline, marked, expected):
    async def add() -> dict:
        return await add_agent_document(pipeline, title="L", content=_LONG, source_uri="doc://a")

    agent_source = (await add())["source_id"]
    content_hash, last = store.db.execute(
        "SELECT content_hash, content FROM items ORDER BY chunk_index DESC LIMIT 1"
    ).fetchone()
    other = store.add_source("long.md", "local_folder", "/workspace/project/long.md")
    # The same last chunk proves no cut: another chunker may store such a text whole.
    item_id = store.add_item("t", last, "document", source_id=other, content_hash=content_hash)
    mark_partial(store, item_id, (_KEPT, _TOTAL) if marked else None)
    store.add_source_location(item_id=item_id, source_id=other)
    dedup_sweep(store, apply=True)
    assert [r["source_id"] for r in store.db.execute("SELECT source_id FROM items")] == [other]

    assert partial_lines(store, content_hash, agent_source) == expected
    again = await add()
    assert again["status"] == "duplicate"
    assert {k: again[k] for k in _CUT if k in again} == expected


def _reply(resp: dict) -> str:
    with patch("kiro_crew.mcp_core._post", return_value=resp), patch("kiro_crew.mcp_core.sel"):
        return _call_tool_inner(
            "knowledge_add_document",
            {"title": "Long", "content": "body", "source_uri": "doc://a"},
        )


@pytest.mark.parametrize("status", ["added", "duplicate"])
def test_the_tool_never_calls_a_partly_indexed_document_searchable(status):
    out = _reply({"status": status, "items": 50, **_CUT})
    assert f"Only the first {_KEPT} of its {_TOTAL} lines" in out
    # Not "the rest": a cut inside a line leaves that line's start searchable.
    assert "the document's end was left out and is NOT searchable" in out
    assert "the rest" not in out
    assert "now searchable" not in out


def test_the_tool_names_no_line_when_the_cut_is_inside_the_first_one():
    out = _reply({"status": "added", "items": 50, "indexed_lines": 0, "document_lines": 1})
    assert "Only the start of its text" in out


def test_the_tool_still_calls_a_whole_document_searchable():
    out = _reply({"status": "added", "items": 3})
    assert out.endswith("(3 chunk(s)). It is now searchable via local_knowledge_search.")


def test_a_library_from_before_the_columns_opens_and_marks_nothing(tmp_path, opened):
    path = tmp_path / "old.db"
    old = opened(KnowledgeStore(str(path)))
    old.add_item("t", "legacy chunk", "document", content_hash="h")
    old.close()
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("DROP INDEX idx_items_partial")
        raw.execute("ALTER TABLE items DROP COLUMN indexed_lines")
        raw.execute("ALTER TABLE items DROP COLUMN document_lines")
        raw.commit()

    reopened = opened(KnowledgeStore(str(path)))
    assert partial_sources(reopened) == {}
    source_id = reopened.add_source("s", "local_folder", "/s")
    item_id = reopened.add_item("t", "new chunk", "document", content_hash="n")
    reopened.add_source_location(item_id=item_id, source_id=source_id)
    mark_partial(reopened, item_id, (3, 9))
    # The edit guard reads a moved stamp as a user's edit.
    item = reopened.get_item(item_id)
    assert item["created_at"] == item["updated_at"]
    assert partial_lines(reopened, "n", source_id) == {"indexed_lines": 3, "document_lines": 9}
