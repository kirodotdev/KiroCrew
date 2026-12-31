"""A harness refusal from the extraction pool ends a knowledge sweep's reads.

The refusal says nothing about the file in hand, and no file can be extracted
until the harness is fixed. Reading every changed file would log a traceback per
file and, for a signed-out Kiro CLI, start a refused worker per file. A refused
single-file source is read again on the next sweep. A refused watched-folder file
reads ``failed`` with the refusal's text until a later sweep reads it again, and the
files the scan did not reach are read on a later sweep.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from llm_pool_helpers import FakeWorker, _make_pool_with_fake_workers

from kiro_crew.crewmate_harness import KasUnavailable
from kiro_crew.dashboard.handlers.knowledge_sources import _set_file_state
from kiro_crew.knowledge import llm_pool
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.llm_pool_runtime import KnowledgeKasUnstartable
from kiro_crew.knowledge.llm_pool_session import (
    KnowledgeHostMemoryCritical,
    KnowledgeKasSignedOut,
    KnowledgeSignInNotRenewed,
)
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
        KnowledgeSignInNotRenewed,
    ],
    ids=["kiro_cli_signed_out", "spec_unconfirmed", "sign_in_not_renewed"],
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
            "SELECT file_path, status, error_message, mtime FROM folder_file_state "
            "WHERE source_id = ?",
            (source_id,),
        ).fetchall()
    ]


def _jobs_and_source(kstore, source_id: str) -> tuple:
    """The source's ingestion job count and its row's status and ``updated_at``."""
    jobs = kstore.db.execute(
        "SELECT COUNT(*) FROM ingestion_jobs WHERE source_id = ?", (source_id,)
    ).fetchone()[0]
    row = kstore.db.execute(
        "SELECT sync_status, updated_at FROM sources WHERE id = ?", (source_id,)
    ).fetchone()
    return jobs, row["sync_status"], row["updated_at"]


def _folder(tmp_path, kstore, files: int = FILES):
    """A folder source of *files* markdown files, and a reader of its source row."""
    folder = tmp_path / "docs"
    folder.mkdir()
    for i in range(files):
        (folder / f"doc{i}.md").write_text(f"# Doc {i}\n\nbody number {i}\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))

    def _source() -> dict:
        row = kstore.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        return dict(row)

    return folder, source_id, _source


def _counted(pipeline: IngestionPipeline, fail: bool = False) -> list[str]:
    """The paths *pipeline* is asked to read; with *fail*, every read raises."""
    reads: list[str] = []
    real = pipeline.ingest_file

    async def _ingest_file(path, **kwargs):
        reads.append(str(path))
        if fail:
            raise RuntimeError("reader exploded")
        return await real(path, **kwargs)

    pipeline.ingest_file = _ingest_file  # type: ignore[method-assign]
    return reads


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
    _, source_id, _source = _folder(tmp_path, kstore)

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
    assert statuses == ["done"] * FILES, "the refused file and the files not reached need no Retry"


@pytest.mark.asyncio
@REFUSALS
async def test_a_lasting_refusal_reads_one_file_per_folder_per_sweep_even_in_a_quiet_folder(
    tmp_path, opened, monkeypatch, caplog, refusal
):
    pool, _starts = _refusing_pool(monkeypatch, refusal)
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    _, source_id, _source = _folder(tmp_path, kstore)
    pipeline = _pipeline(kstore, pool)
    reads = _counted(pipeline)
    watcher = FolderWatcher(kstore, pipeline)

    # FILES sweeps fail one file each; the last two find no new or changed file.
    for sweep in range(1, FILES + 3):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="kiro_crew.knowledge"):
            await watcher.scan_source(_source())
        assert len(reads) == sweep, "a sweep read more than one file, or none"
        assert len(_warnings_and_up(caplog)) == 1
        if sweep == FILES:
            before = _jobs_and_source(kstore, source_id)

    # A refused file's re-read leaves no job and does not touch the source row,
    # which orders the sources list.
    assert _jobs_and_source(kstore, source_id) == before
    rows = _file_rows(kstore, source_id)
    assert [(r["status"], r["error_message"]) for r in rows] == [
        ("failed", str(refusal())[:500])
    ] * FILES


@pytest.mark.parametrize(
    "error",
    [
        str(llm_pool.KnowledgeHarnessUnavailable("no harness"))[:500],
        str(llm_pool.KnowledgeKiroCliSignedOut())[:500],
        str(KnowledgeKasSignedOut())[:500],
        str(KnowledgeSignInNotRenewed())[:500],
        # KnowledgeOrganizationBlocked's.
        "Couldn't add the document because your organization's security rules don't allow this "
        "connection to Kiro.",
        str(KnowledgeHostMemoryCritical())[:500],
        str(KnowledgeKasUnstartable(KasUnavailable("KAS could not start", "Restart.")))[:500],
        f"{llm_pool.KnowledgeSpecUnconfirmed.code}: the background agent's spec could not be "
        "confirmed to mount nothing",
        # As an older build stored them.
        "Couldn't add the document because your organization's security settings are blocking "
        "Kiro.",
        # The same, with a Retry step.
        "Knowledge Library extraction needs Kiro CLI signed in when it runs on Kiro CLI. Kiro "
        "CLI is not signed in here, so nothing was added. Run `kiro-cli login` in a terminal "
        "on the gateway host, then add the document again (a watched-folder file: press Retry "
        "on the Knowledge page). Documents already in the library stay searchable.",
        "Knowledge Library extraction did not start because this computer is low on memory, so "
        "nothing was added. Add the document again once memory frees up (a watched-folder "
        "file: press Retry on the Knowledge page). Documents already in the library stay "
        "searchable.",
        "Knowledge Library extraction couldn't renew your Kiro sign-in, so nothing was added. "
        "You don't need to sign in again. Add the document again in a minute (a watched-folder "
        "file is read again on its own). Documents already in the library stay searchable.",
    ],
    ids=[
        "lts",
        "kiro_cli",
        "kas",
        "sign_in_not_renewed",
        "organization_blocked",
        "memory",
        "kas_unstartable",
        "spec",
        "legacy_organization_blocked",
        "legacy_kiro_cli",
        "legacy_memory",
        "legacy_sign_in_not_renewed",
    ],
)
@pytest.mark.asyncio
async def test_only_a_failed_row_holding_a_refusal_is_read_again_unchanged(tmp_path, opened, error):
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    _, source_id, _source = _folder(tmp_path, kstore, files=2)
    pipeline = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY]))
    watcher = FolderWatcher(kstore, pipeline)
    await watcher.scan_source(_source())
    # The rows a refused read and another failure leave, each over the file it failed on.
    for name, reason in (("doc0.md", error), ("doc1.md", "partial ingestion failure")):
        kstore.db.execute(
            "UPDATE folder_file_state SET status = 'failed', error_message = ? "
            "WHERE source_id = ? AND file_path LIKE ?",
            (reason, source_id, f"%{name}"),
        )
    kstore.db.commit()
    reads = _counted(pipeline)

    await watcher.scan_source(_source())

    rows = {os.path.basename(r["file_path"]): r["status"] for r in _file_rows(kstore, source_id)}
    assert rows == {"doc0.md": "done", "doc1.md": "failed"}
    assert [os.path.basename(path) for path in reads] == ["doc0.md"]


@pytest.mark.asyncio
async def test_an_edited_refused_file_keeps_its_newest_first_place_in_the_chunk_budget(
    tmp_path, opened
):
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder, source_id, _source = _folder(tmp_path, kstore, files=1)
    refused_doc, new_doc = folder / "doc0.md", folder / "doc1.md"
    os.utime(refused_doc, (1_700_000_000, 1_700_000_000))
    pipeline = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY]))
    watcher = FolderWatcher(kstore, pipeline)
    await watcher.scan_source(_source())
    kstore.db.execute(
        "UPDATE folder_file_state SET status = 'failed', error_message = ? WHERE source_id = ?",
        (str(llm_pool.KnowledgeKiroCliSignedOut())[:500], source_id),
    )
    kstore.db.commit()
    # A new file, and the refused one edited after it: one chunk each, a budget of one.
    new_doc.write_text("# Doc 1\n\nbody number 1\n", encoding="utf-8")
    os.utime(new_doc, (1_700_000_100, 1_700_000_100))
    refused_doc.write_text("# Doc 0\n\nedited body\n", encoding="utf-8")
    os.utime(refused_doc, (1_700_000_200, 1_700_000_200))
    reads = _counted(pipeline)

    await watcher.scan_source(_source(), chunk_budget=1)

    assert [os.path.basename(path) for path in reads] == ["doc0.md"]
    rows = {os.path.basename(r["file_path"]): r["status"] for r in _file_rows(kstore, source_id)}
    assert rows == {"doc0.md": "done"}


@pytest.mark.asyncio
async def test_a_failed_file_is_read_once_per_content_change(tmp_path, opened):
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder, source_id, _source = _folder(tmp_path, kstore, files=1)
    doc = folder / "doc0.md"
    os.utime(doc, (1_700_000_000, 1_700_000_000))
    pipeline = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1))
    reads = _counted(pipeline, fail=True)
    watcher = FolderWatcher(kstore, pipeline)

    await watcher.scan_source(_source())
    await watcher.scan_source(_source())
    assert len(reads) == 1

    doc.write_text("# Doc 0\n\nedited body\n", encoding="utf-8")
    os.utime(doc, (1_700_000_100, 1_700_000_100))
    await watcher.scan_source(_source())
    await watcher.scan_source(_source())

    assert len(reads) == 2, "an edited failed file is read once, and only once"
    [row] = _file_rows(kstore, source_id)
    assert (row["status"], row["error_message"], row["mtime"]) == (
        "failed",
        "reader exploded",
        1_700_000_100,
    )


@pytest.mark.asyncio
async def test_a_touched_failed_file_keeps_its_reason_and_records_the_new_mtime(tmp_path, opened):
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder, source_id, _source = _folder(tmp_path, kstore, files=1)
    doc = folder / "doc0.md"
    os.utime(doc, (1_700_000_000, 1_700_000_000))
    pipeline = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1))
    reads = _counted(pipeline, fail=True)
    watcher = FolderWatcher(kstore, pipeline)
    await watcher.scan_source(_source())

    os.utime(doc, (1_700_000_100, 1_700_000_100))
    await watcher.scan_source(_source())

    assert len(reads) == 1, "a file whose bytes did not change was read again"
    [row] = _file_rows(kstore, source_id)
    assert (row["status"], row["error_message"], row["mtime"]) == (
        "failed",
        "reader exploded",
        1_700_000_100,
    )


@pytest.mark.asyncio
@REFUSALS
async def test_a_refused_backfill_reread_leaves_the_refused_file_for_the_next_sweep(
    tmp_path, opened, monkeypatch, refusal
):
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder, source_id, _source = _folder(tmp_path, kstore, files=2)
    refused_doc, edited_doc = folder / "doc0.md", folder / "doc1.md"
    os.utime(refused_doc, (1_700_000_000, 1_700_000_000))
    os.utime(edited_doc, (1_700_000_100, 1_700_000_100))
    # Stored with no extraction, before any backfill cutoff.
    await FolderWatcher(kstore, _pipeline(kstore, None)).scan_source(_source())
    kstore.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
    )
    kstore.db.execute(
        "UPDATE folder_file_state SET status = 'failed', error_message = ? "
        "WHERE source_id = ? AND file_path = ?",
        (str(refusal())[:500], source_id, str(refused_doc)),
    )
    kstore.db.commit()
    # A changed backfill file: read in its own place, with its stamps, ahead of the refused one.
    edited_doc.write_text("# Doc 1\n\nedited body\n", encoding="utf-8")
    os.utime(edited_doc, (1_700_000_200, 1_700_000_200))

    def _rows() -> dict:
        return {os.path.basename(r["file_path"]): r for r in _file_rows(kstore, source_id)}

    before = _rows()
    pool, _starts = _refusing_pool(monkeypatch, refusal)
    pipeline = _pipeline(kstore, pool)
    reads = _counted(pipeline)

    stats = await FolderWatcher(kstore, pipeline).scan_source(_source())

    assert [os.path.basename(p) for p in reads] == ["doc1.md"], "a second refused read"
    assert stats["failed"] == 0
    assert _rows() == before

    working = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY]))
    reads = _counted(working)
    await FolderWatcher(kstore, working).scan_source(_source())

    assert sorted(os.path.basename(p) for p in reads) == ["doc0.md", "doc1.md"]
    assert {name: row["status"] for name, row in _rows().items()} == {
        "doc0.md": "done",
        "doc1.md": "done",
    }


@pytest.mark.parametrize(
    ("error", "touched"),
    [
        (str(llm_pool.KnowledgeKiroCliSignedOut())[:500], False),
        ("partial ingestion failure", True),
    ],
    ids=["refused", "touched"],
)
@pytest.mark.asyncio
async def test_a_skip_pressed_during_the_sweep_stands(tmp_path, opened, error, touched):
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder, source_id, _source = _folder(tmp_path, kstore, files=1)
    doc = folder / "doc0.md"
    os.utime(doc, (1_700_000_000, 1_700_000_000))
    pipeline = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY]))
    watcher = FolderWatcher(kstore, pipeline)
    await watcher.scan_source(_source())
    kstore.db.execute(
        "UPDATE folder_file_state SET status = 'failed', error_message = ? WHERE source_id = ?",
        (error, source_id),
    )
    kstore.db.commit()
    if touched:  # a new mtime over the same bytes
        os.utime(doc, (1_700_000_100, 1_700_000_100))
    real_hash = watcher._hash_file

    def _hash_after_a_skip(path: str) -> str | None:
        # The owner presses Skip after the sweep loaded its rows, before the file's turn.
        _set_file_state(kstore, source_id, path, "skipped")
        return real_hash(path)

    watcher._hash_file = _hash_after_a_skip  # type: ignore[method-assign]
    reads = _counted(pipeline)

    await watcher.scan_source(_source())

    [row] = _file_rows(kstore, source_id)
    assert row["status"] == "skipped", "the sweep wrote over the owner's Skip"
    assert reads == [], "the sweep read a file the owner chose to skip"


@pytest.mark.parametrize("outcome", ["done", "failed"])
@pytest.mark.asyncio
async def test_a_skip_pressed_while_the_file_is_read_is_refused(
    tmp_path, opened, monkeypatch, outcome
):
    refusal = str(llm_pool.KnowledgeKiroCliSignedOut())[:500]
    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    folder, source_id, _source = _folder(tmp_path, kstore, files=1)
    os.utime(folder / "doc0.md", (1_700_000_000, 1_700_000_000))
    first = _pipeline(kstore, _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY]))
    await FolderWatcher(kstore, first).scan_source(_source())
    kstore.db.execute(
        "UPDATE folder_file_state SET status = 'failed', error_message = ? WHERE source_id = ?",
        (refusal, source_id),
    )
    kstore.db.commit()
    [row] = _file_rows(kstore, source_id)
    if outcome == "done":
        pool = _make_pool_with_fake_workers(pool_size=1, responses=[GOOD_REPLY])
    else:
        pool, _starts = _refusing_pool(monkeypatch, llm_pool.KnowledgeKiroCliSignedOut)
    pipeline = _pipeline(kstore, pool)
    real = pipeline.ingest_file
    seen: list[tuple] = []

    async def _skip_during_the_read(path, **kwargs):
        # The owner presses Skip once the read has marked the row 'scanning'.
        written = await asyncio.to_thread(
            _set_file_state, kstore, source_id, row["file_path"], "skipped"
        )
        [now] = await asyncio.to_thread(_file_rows, kstore, source_id)
        seen.append((written, now["status"]))
        return await real(path, **kwargs)

    pipeline.ingest_file = _skip_during_the_read  # type: ignore[method-assign]

    await FolderWatcher(kstore, pipeline).scan_source(_source())

    assert seen == [(False, "scanning")], "a Skip landed on the row the read owns"
    after = kstore.db.execute(
        "SELECT status, error_message, item_ids FROM folder_file_state WHERE source_id = ?",
        (source_id,),
    ).fetchone()
    if outcome == "done":
        assert after["status"] == "done"
        assert json.loads(after["item_ids"])
    else:
        assert (after["status"], after["error_message"]) == ("failed", refusal)
