"""A harness refusal from the extraction pool ends a knowledge sweep's reads.

The refusal says nothing about the file in hand, and no file can be extracted
until the harness is fixed. Reading every changed file would log a traceback per
file and, for a signed-out Kiro CLI, start a refused worker per file. A refused
single-file source is read again on the next sweep. A refused watched-folder file
reads ``failed`` with the refusal's text and Retry, and the files the scan did not
reach are read on a later sweep.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from llm_pool_helpers import FakeWorker, _make_pool_with_fake_workers

from kiro_crew.knowledge import llm_pool
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.knowledge.watcher import KnowledgeWatcher

FILES = 3
GOOD_REPLY = json.dumps(
    {
        "title": "Billing storage",
        "entities": [{"name": "DynamoDB", "type": "technology", "description": "db"}],
        "relations": [],
        "category": "design_doc",
        "summary": "Billing stores invoices in DynamoDB.",
    }
)
REFUSALS = pytest.mark.parametrize(
    "refusal",
    [
        llm_pool.KnowledgeKiroCliSignedOut,
        lambda: llm_pool.KnowledgeSpecUnconfirmed("knowledge_spec_unconfirmed: test"),
    ],
    ids=["kiro_cli_signed_out", "spec_unconfirmed"],
)


def _one_chunk(text, **_kw):
    return [
        {"content": text, "chunk_index": 0, "section_title": None, "line_start": 0, "line_end": 0}
    ]


def _pipeline(kstore, pool) -> IngestionPipeline:
    chunker = MagicMock()
    for name in ("chunk", "chunk_markdown", "chunk_code", "chunk_slides"):
        getattr(chunker, name).side_effect = _one_chunk
    return IngestionPipeline(
        store=kstore,
        extractor=EntityExtractor(pool=pool),
        chunker=chunker,
        reader=FileReader(),
        embedder=None,
    )


def _refusing_pool(monkeypatch, refusal) -> tuple[llm_pool.LLMPool, list[int]]:
    """A one-worker pool whose worker is dead and whose every start is refused."""
    starts: list[int] = []

    class _RefusedWorker(FakeWorker):
        def __init__(self, **_kw):
            super().__init__()

        async def start(self):
            starts.append(1)
            raise refusal()

    monkeypatch.setattr(llm_pool, "is_claude_code", lambda _p: True)
    monkeypatch.setattr(llm_pool, "CCWorker", _RefusedWorker)
    monkeypatch.setattr(llm_pool, "_get_sandbox_mode", lambda *a, **k: "off")
    pool = _make_pool_with_fake_workers(pool_size=1)
    pool._workers[0]._alive = False  # dead, so an acquire starts a replacement
    return pool, starts


def _watcher(kstore, pool) -> KnowledgeWatcher:
    watcher = KnowledgeWatcher(store=kstore, pipeline=_pipeline(kstore, pool))
    watcher._maybe_reembed_stale = AsyncMock()  # type: ignore[method-assign]
    watcher._maybe_dedup_sweep = AsyncMock()  # type: ignore[method-assign]
    watcher._sweep_chunk_budget = lambda: 0  # type: ignore[method-assign]
    watcher._battery_budget = lambda budget: budget  # type: ignore[method-assign]
    return watcher


def _props(kstore, source_id: str) -> dict:
    row = kstore.db.execute("SELECT properties FROM sources WHERE id = ?", (source_id,)).fetchone()
    return json.loads(row["properties"] or "{}")


def _file_rows(kstore, source_id: str) -> list[dict]:
    return [
        dict(row)
        for row in kstore.db.execute(
            "SELECT file_path, status, error_message FROM folder_file_state WHERE source_id = ?",
            (source_id,),
        ).fetchall()
    ]


def _warnings_and_up(caplog) -> list[logging.LogRecord]:
    """The sweep's warnings and errors, not the pool's own lines for its worker."""
    return [
        r
        for r in caplog.records
        if r.name.startswith("kiro_crew.knowledge")
        and r.name != llm_pool.logger.name
        and r.levelno >= logging.WARNING
    ]


@pytest.mark.asyncio
@REFUSALS
async def test_a_refusal_ends_the_single_file_sweep_and_the_next_sweep_reads_every_file(
    tmp_path, opened, monkeypatch, caplog, refusal
):
    pool, starts = _refusing_pool(monkeypatch, refusal)
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    sids = []
    for i in range(FILES):
        doc = tmp_path / f"doc{i}.md"
        doc.write_text(f"# Doc {i}\n\nbody number {i}\n", encoding="utf-8")
        sids.append(kstore.add_source(f"doc{i}.md", "local_file", str(doc)))

    with caplog.at_level(logging.INFO, logger="kiro_crew.knowledge"):
        await _watcher(kstore, pool)._scan()

    assert len(starts) == 1, "each further file started a refused worker"
    logged = _warnings_and_up(caplog)
    assert [r.levelno for r in logged] == [logging.WARNING], "one warning, not an error per file"
    assert str(refusal()) in logged[0].getMessage()
    assert not any(r.exc_info for r in logged)
    assert not any("budget exhausted" in r.getMessage() for r in caplog.records)
    assert all("content_hash" not in _props(kstore, sid) for sid in sids)

    working = _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY])
    await _watcher(kstore, working)._scan()

    assert all("content_hash" in _props(kstore, sid) for sid in sids)


@pytest.mark.asyncio
@REFUSALS
async def test_a_refusal_ends_the_folder_scan_and_the_refused_file_reads_failed_with_its_text(
    tmp_path, opened, monkeypatch, caplog, refusal
):
    pool, starts = _refusing_pool(monkeypatch, refusal)
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder = tmp_path / "docs"
    folder.mkdir()
    for i in range(FILES):
        (folder / f"doc{i}.md").write_text(f"# Doc {i}\n\nbody number {i}\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))

    def _source() -> dict:
        row = kstore.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        return dict(row)

    with caplog.at_level(logging.INFO, logger="kiro_crew.knowledge"):
        stats = await FolderWatcher(kstore, _pipeline(kstore, pool)).scan_source(_source())

    assert len(starts) == 1, "each further file started a refused worker"
    logged = _warnings_and_up(caplog)
    assert [r.levelno for r in logged] == [logging.WARNING], "one warning, not an error per file"
    assert not any(r.exc_info for r in logged)
    rows = _file_rows(kstore, source_id)
    assert [(r["status"], r["error_message"]) for r in rows] == [("failed", str(refusal())[:500])]
    assert stats["failed"] == 1

    working = _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY])
    await FolderWatcher(kstore, _pipeline(kstore, working)).scan_source(_source())

    statuses = sorted(r["status"] for r in _file_rows(kstore, source_id))
    assert statuses == ["done"] * (FILES - 1) + ["failed"], "the files not reached need no Retry"
