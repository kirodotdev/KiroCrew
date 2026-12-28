"""A folder file whose chunks were all stored with no extraction is read again once.

An extraction outage stores chunks with no entities and no summary, and the file's
row is written ``done`` under its content hash, so an unchanged file would never be
read again. Each sweep with a pool selects only untouched active chunks for a
re-read. A cutoff on the source excludes replacement chunks from later sweeps,
and the source is stamped once no eligible files remain. Each sweep rechecks
archive status and whether the user edited any chunk.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from kiro_crew.knowledge.chunker import MAX_CHUNKS_PER_FILE, HeadingAwareChunker, _fit_cap
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.llm_pool import KnowledgeHarnessUnavailable, KnowledgeSpecUnconfirmed
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore

#: The stamp a checked source carries (``folder_extraction_backfill.EXTRACTION_BACKFILL_KEY``).
EXTRACTION_BACKFILL_KEY = "extraction_backfill"

GOOD_REPLY = json.dumps(
    {
        "title": "Billing storage",
        "entities": [{"name": "DynamoDB", "type": "technology", "description": "db"}],
        "relations": [],
        "category": "design_doc",
        "summary": "Billing stores invoices in DynamoDB.",
    }
)


class _Pool:
    def __init__(self, reply: str):
        self.reply = reply
        self.batch_prompts: list[str] = []

    async def send_batch(self, prompts, timeout=60.0):
        self.batch_prompts.extend(prompts)
        return [self.reply for _ in prompts]

    async def send(self, prompt, timeout=60.0):
        return ""


@pytest.fixture
def kstore(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


def _pipeline(store, pool) -> IngestionPipeline:
    return IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=pool),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )


def _source(store, source_id: str) -> dict:
    return dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())


def _summaries(store, source_id: str) -> list[str]:
    return [
        r["summary"] or ""
        for r in store.db.execute(
            "SELECT summary FROM items WHERE source_id = ? AND status = 'active'", (source_id,)
        ).fetchall()
    ]


async def _scan(store, source_id: str, pool) -> None:
    await FolderWatcher(store, _pipeline(store, pool)).scan_source(_source(store, source_id))


def _backdate(store, source_id: str) -> None:
    """Put the source's chunks well before any cutoff, so no test rests on two clock reads."""
    store.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
    )
    store.db.commit()


@pytest.mark.asyncio
async def test_an_outage_file_is_read_again_once_and_extracted_files_are_left(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "good.md").write_text("# Good\n\nGOOD-FILE-TEXT is here.\n")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, _Pool(GOOD_REPLY))

    # The outage: the new file's chunks get no usable reply.
    (folder / "outage.md").write_text("# Outage\n\nOUTAGE-FILE-TEXT is here.\n")
    await _scan(kstore, source_id, _Pool("not json"))
    assert "" in _summaries(kstore, source_id)
    _backdate(kstore, source_id)

    # A database written before this build carries no stamp.
    kstore.merge_source_properties(
        source_id, remove_keys=(EXTRACTION_BACKFILL_KEY, "extraction_backfill_since")
    )

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert any("OUTAGE-FILE-TEXT" in p for p in pool.batch_prompts)
    assert not any("GOOD-FILE-TEXT" in p for p in pool.batch_prompts)
    assert "" not in _summaries(kstore, source_id)
    row = kstore.db.execute(
        "SELECT status, content_hash FROM folder_file_state WHERE file_path = ?",
        (str(folder / "outage.md"),),
    ).fetchone()
    assert row["status"] == "done" and row["content_hash"]

    # Stamped: a file that still extracts to nothing is not re-read every sweep.
    (folder / "nothing.md").write_text("# Nothing\n\nNOTHING-FILE-TEXT is here.\n")
    await _scan(kstore, source_id, _Pool("not json"))
    later = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, later)
    assert later.batch_prompts == []


@pytest.mark.asyncio
async def test_no_pool_leaves_the_source_unstamped(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\nA-FILE-TEXT is here.\n")
    source_id = kstore.add_source("docs", "local_folder", str(folder))

    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    props = json.loads(_source(kstore, source_id)["properties"] or "{}")
    assert EXTRACTION_BACKFILL_KEY not in props

    # The first sweep that can extract re-reads the file.
    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)
    assert any("A-FILE-TEXT" in p for p in pool.batch_prompts)
    assert "" not in _summaries(kstore, source_id)


@pytest.mark.asyncio
async def test_a_file_with_an_archived_chunk_is_not_read_again(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "old.md").write_text("# Old\n\nARCHIVED-FILE-TEXT is here.\n")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, _Pool("not json"))
    kstore.merge_source_properties(
        source_id, remove_keys=(EXTRACTION_BACKFILL_KEY, "extraction_backfill_since")
    )
    kstore.db.execute("UPDATE items SET status = 'archived' WHERE source_id = ?", (source_id,))
    kstore.db.commit()

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert pool.batch_prompts == []
    assert _summaries(kstore, source_id) == []


@pytest.mark.asyncio
async def test_a_user_tagged_outage_file_is_not_read_again(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "tagged.md").write_text("# Tagged\n\nTAGGED-FILE-TEXT is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    items = kstore.db.execute(
        "SELECT id, summary FROM items WHERE source_id = ?", (source_id,)
    ).fetchall()
    assert items and all(not item["summary"] for item in items)
    kstore.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
    )
    kstore.db.commit()
    for item in items:
        kstore.update_item(item["id"], tags=["mine"])

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert pool.batch_prompts == []
    saved = kstore.db.execute(
        "SELECT id, tags, status FROM items WHERE source_id = ?", (source_id,)
    ).fetchall()
    assert {item["id"] for item in saved} == {item["id"] for item in items}
    assert all(
        json.loads(item["tags"]) == ["mine"] and item["status"] == "active" for item in saved
    )
    assert json.loads(_source(kstore, source_id)["properties"])[EXTRACTION_BACKFILL_KEY]


@pytest.mark.asyncio
async def test_a_budget_stop_rechecks_archives_before_the_next_sweep(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    files = {str(folder / f"{name}.md"): f"{name.upper()}-OUTAGE-TEXT" for name in ("a", "b")}
    for path, marker in files.items():
        Path(path).write_text(f"# Outage\n\n{marker} is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    assert _summaries(kstore, source_id) == ["", ""]
    _backdate(kstore, source_id)
    hashes = {
        row["file_path"]: row["content_hash"]
        for row in kstore.db.execute(
            "SELECT file_path, content_hash FROM folder_file_state WHERE source_id = ?",
            (source_id,),
        ).fetchall()
    }
    assert all(hashes.values())

    pool = _Pool(GOOD_REPLY)
    stats = await FolderWatcher(kstore, _pipeline(kstore, pool)).scan_source(
        _source(kstore, source_id), chunk_budget=1
    )
    assert stats["budget_reached"] == 1 and stats["changed"] == 1
    assert len(pool.batch_prompts) == 1
    assert EXTRACTION_BACKFILL_KEY not in json.loads(_source(kstore, source_id)["properties"])
    remaining = [path for path, marker in files.items() if marker not in pool.batch_prompts[0]]
    assert len(remaining) == 1
    row = kstore.db.execute(
        "SELECT content_hash, item_ids FROM folder_file_state WHERE source_id = ? AND file_path = ?",
        (source_id, remaining[0]),
    ).fetchone()
    assert row["content_hash"] == hashes[remaining[0]]
    old_ids = json.loads(row["item_ids"])
    assert old_ids
    for item_id in old_ids:
        kstore.db.execute("UPDATE items SET status = 'archived' WHERE id = ?", (item_id,))
    kstore.db.commit()

    later = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, later)

    assert later.batch_prompts == []
    assert json.loads(_source(kstore, source_id)["properties"])[EXTRACTION_BACKFILL_KEY]
    archived = kstore.db.execute(
        "SELECT id FROM items WHERE source_id = ? AND status = 'archived'", (source_id,)
    ).fetchall()
    assert {item["id"] for item in archived} == set(old_ids)


@pytest.mark.asyncio
async def test_a_title_edited_outage_file_is_not_read_again(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "edited.md").write_text("# Edited\n\nEDITED-FILE-TEXT is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    items = kstore.db.execute(
        "SELECT id, summary FROM items WHERE source_id = ?", (source_id,)
    ).fetchall()
    assert len(items) == 1 and not items[0]["summary"]
    item_id = items[0]["id"]
    kstore.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", item_id),
    )
    kstore.db.commit()
    kstore.update_item(item_id, title="My title")

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert pool.batch_prompts == []
    saved = kstore.get_item(item_id)
    assert saved is not None and saved["title"] == "My title"
    assert saved["status"] == "active" and not saved["summary"]
    props = json.loads(_source(kstore, source_id)["properties"])
    assert props[EXTRACTION_BACKFILL_KEY]
    assert "extraction_backfill_since" not in props


@pytest.mark.asyncio
async def test_a_budget_stop_reaches_each_outage_file_once_even_when_extraction_stays_empty(
    kstore, tmp_path
):
    folder = tmp_path / "docs"
    folder.mkdir()
    markers = {"A-OUTAGE-TEXT", "B-OUTAGE-TEXT"}
    for index, marker in enumerate(sorted(markers)):
        path = folder / f"{marker}.md"
        path.write_text(f"# Outage\n\n{marker} is here.\n", encoding="utf-8")
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    assert _summaries(kstore, source_id) == ["", ""]
    kstore.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
    )
    kstore.db.commit()

    sent: list[str] = []
    cutoff = None
    for _ in range(2):
        pool = _Pool("not json")
        stats = await FolderWatcher(kstore, _pipeline(kstore, pool)).scan_source(
            _source(kstore, source_id), chunk_budget=1
        )
        assert stats["budget_reached"] == 1 and stats["changed"] == 1
        assert len(pool.batch_prompts) == 1
        sent.extend(marker for marker in markers if marker in pool.batch_prompts[0])
        props = json.loads(_source(kstore, source_id)["properties"])
        assert EXTRACTION_BACKFILL_KEY not in props
        if cutoff is None:
            cutoff = props["extraction_backfill_since"]
        assert props["extraction_backfill_since"] == cutoff

    assert len(sent) == 2 and set(sent) == markers
    assert _summaries(kstore, source_id) == ["", ""]
    later = _Pool("not json")
    await FolderWatcher(kstore, _pipeline(kstore, later)).scan_source(
        _source(kstore, source_id), chunk_budget=1
    )
    assert later.batch_prompts == []
    props = json.loads(_source(kstore, source_id)["properties"])
    assert props[EXTRACTION_BACKFILL_KEY]
    assert "extraction_backfill_since" not in props


@pytest.mark.asyncio
async def test_a_new_file_is_read_before_the_outage_files_under_a_chunk_budget(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    outage = folder / "outage.md"
    outage.write_text("# Outage\n\nOUTAGE-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(outage, (1_700_000_100, 1_700_000_100))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    kstore.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
    )
    kstore.db.commit()

    # Older than the outage file, so the newest-first walk alone would not put it first.
    added = folder / "added.md"
    added.write_text("# Added\n\nADDED-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(added, (1_700_000_000, 1_700_000_000))

    sent: list[str] = []
    for _ in range(2):
        pool = _Pool(GOOD_REPLY)
        stats = await FolderWatcher(kstore, _pipeline(kstore, pool)).scan_source(
            _source(kstore, source_id), chunk_budget=1
        )
        assert stats["budget_reached"] == 1
        assert len(pool.batch_prompts) == 1
        sent.append(
            next(m for m in ("ADDED-FILE-TEXT", "OUTAGE-FILE-TEXT") if m in pool.batch_prompts[0])
        )

    assert sent == ["ADDED-FILE-TEXT", "OUTAGE-FILE-TEXT"]
    assert "" not in _summaries(kstore, source_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("timing", ["before_gate", "during_extraction"])
@pytest.mark.parametrize(
    "fields",
    [{"title": "My title"}, {"tags": ["mine"]}, {"status": "archived"}],
    ids=["retitled", "tagged", "archived"],
)
async def test_backfill_keeps_an_edit_since_selection(
    kstore, tmp_path, monkeypatch, manual_clock, timing, fields
):
    from kiro_crew.knowledge import folder_extraction_backfill
    from kiro_crew.knowledge.store_parts import item_rows

    folder = tmp_path / "docs"
    folder.mkdir()
    files = {str(folder / f"{name}.md"): f"{name.upper()}-OUTAGE-TEXT" for name in ("a", "b")}
    for path, marker in files.items():
        Path(path).write_text(f"# Outage\n\n{marker} is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    kstore.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE source_id = ?",
        ("2000-01-01T00:00:00", "2000-01-01T00:00:00", source_id),
    )
    kstore.db.commit()
    manual_clock.install(monkeypatch, folder_extraction_backfill, time=False, datetime=True)
    manual_clock.install(monkeypatch, item_rows, time=False, datetime=True)
    old_groups = {
        row["file_path"]: json.loads(row["item_ids"])
        for row in kstore.db.execute(
            "SELECT file_path, item_ids FROM folder_file_state WHERE source_id = ?", (source_id,)
        ).fetchall()
    }
    assert all(len(ids) == 1 for ids in old_groups.values())
    edited_path = None

    class EditingPool(_Pool):
        async def send_batch(self, prompts, timeout=60.0):
            nonlocal edited_path
            if edited_path is None:
                current = next(path for path, marker in files.items() if marker in prompts[0])
                edited_path = (
                    next(path for path in files if path != current)
                    if timing == "before_gate"
                    else current
                )
                await asyncio.to_thread(kstore.update_item, old_groups[edited_path][0], **fields)
            return await super().send_batch(prompts, timeout=timeout)

    pool = EditingPool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert edited_path is not None
    edited_id = old_groups[edited_path][0]
    saved = kstore.get_item(edited_id)
    assert saved is not None, "backfill deleted the item edited after selection"
    assert {
        key: json.loads(saved[key]) if key == "tags" else saved[key] for key in fields
    } == fields
    assert not saved["summary"]
    rows = kstore.db.execute(
        "SELECT file_path, item_ids, status FROM folder_file_state WHERE source_id = ?",
        (source_id,),
    ).fetchall()
    groups = {row["file_path"]: json.loads(row["item_ids"]) for row in rows}
    assert groups[edited_path] == old_groups[edited_path]
    assert all(row["status"] == "done" for row in rows)
    other_path = next(path for path in files if path != edited_path)
    assert set(groups[other_path]).isdisjoint(old_groups[other_path])
    assert all(kstore.get_item(item_id)["summary"] for item_id in groups[other_path])
    stored_ids = {
        row["id"]
        for row in kstore.db.execute("SELECT id FROM items WHERE source_id = ?", (source_id,))
    }
    assert stored_ids == {item_id for ids in groups.values() for item_id in ids}
    assert all(any(marker in prompt for prompt in pool.batch_prompts) for marker in files.values())

    later = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, later)
    assert later.batch_prompts == []
    assert kstore.get_item(edited_id) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [False, True], ids=["unchanged", "edited"])
async def test_backfill_duplicate_gate_keeps_an_edit_since_selection(
    kstore, tmp_path, monkeypatch, manual_clock, edit
):
    from kiro_crew.knowledge import folder_extraction_backfill
    from kiro_crew.knowledge.store_parts import item_rows

    manual_clock.install(monkeypatch, folder_extraction_backfill, time=False, datetime=True)
    manual_clock.install(monkeypatch, item_rows, time=False, datetime=True)
    folder, copy_folder = tmp_path / "docs", tmp_path / "copy"
    folder.mkdir()
    copy_folder.mkdir()
    text = "# Target\n\nSHARED-OUTAGE-TEXT is here.\n"
    target, trigger, copy = folder / "target.md", folder / "trigger.md", copy_folder / "copy.md"
    target.write_text(text, encoding="utf-8")
    trigger.write_text("# Trigger\n\nTRIGGER-OUTAGE-TEXT is here.\n", encoding="utf-8")
    copy.write_text(text, encoding="utf-8")
    os.utime(target, (1_700_000_000, 1_700_000_000))
    os.utime(trigger, (1_700_000_001, 1_700_000_001))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    copy_id = kstore.add_source("copy", "local_folder", str(copy_folder))
    extracting, release = asyncio.Event(), asyncio.Event()

    class InterruptedPool(_Pool):
        async def send_batch(self, prompts, timeout=60.0):
            extracting.set()
            await asyncio.wait_for(release.wait(), timeout=60)
            return await super().send_batch(prompts, timeout=timeout)

        async def send(self, prompt, timeout=60.0):
            # Shutdown after the file's commit callback, before the scan's dedup.
            raise asyncio.CancelledError

    pending = asyncio.create_task(_scan(kstore, copy_id, InterruptedPool(GOOD_REPLY)))
    try:
        await asyncio.wait_for(extracting.wait(), timeout=60)
        # Both initial gates pass before either copy has committed any items.
        # This scan's dedup cannot see the other scan's still-empty group.
        await _scan(kstore, source_id, None)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=60)
    finally:
        if not pending.done():
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending

    states = {
        row["file_path"]: dict(row)
        for row in kstore.db.execute("SELECT * FROM folder_file_state").fetchall()
    }
    assert states[str(target)]["status"] == states[str(copy)]["status"] == "done"
    old_ids = json.loads(states[str(target)]["item_ids"])
    copy_ids = json.loads(states[str(copy)]["item_ids"])
    assert len(old_ids) == len(copy_ids) == 1
    old = kstore.get_item(old_ids[0])
    holder = kstore.get_item(copy_ids[0])
    assert old["content_hash"] == holder["content_hash"]
    assert old["created_at"] == old["updated_at"] and not old["summary"]
    match = kstore.find_doc_by_content_hash(old["content_hash"], exclude_source_id=source_id)
    assert match["source_id"] == copy_id
    manual_clock.advance(1)

    class EditingPool(_Pool):
        async def send_batch(self, prompts, timeout=60.0):
            if edit and any("TRIGGER-OUTAGE-TEXT" in prompt for prompt in prompts):
                await asyncio.to_thread(kstore.update_item, old_ids[0], title="My title")
            return await super().send_batch(prompts, timeout=timeout)

    pool = EditingPool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)
    row = kstore.db.execute(
        "SELECT status, item_ids FROM folder_file_state WHERE source_id = ? AND file_path = ?",
        (source_id, str(target)),
    ).fetchone()
    saved = kstore.get_item(old_ids[0])
    if edit:
        assert saved is not None, "duplicate gate deleted the item edited after selection"
        assert saved["title"] == "My title" and not saved["summary"]
        assert row["status"] == "done" and json.loads(row["item_ids"]) == old_ids
        assert any("SHARED-OUTAGE-TEXT" in prompt for prompt in pool.batch_prompts)
    else:
        assert saved is None
        assert row["status"] == "deduped" and json.loads(row["item_ids"]) == []
        assert not any("SHARED-OUTAGE-TEXT" in prompt for prompt in pool.batch_prompts)
    assert kstore.get_item(copy_ids[0]) is not None
    later = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, later)
    assert later.batch_prompts == []


def _file_rows(store, source_id: str) -> dict:
    return {
        row["file_path"]: dict(row)
        for row in store.db.execute(
            "SELECT file_path, content_hash, mtime, item_ids, status, error_message, attempts "
            "FROM folder_file_state WHERE source_id = ?",
            (source_id,),
        ).fetchall()
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [KnowledgeHarnessUnavailable, KnowledgeSpecUnconfirmed])
async def test_a_refused_backfill_changes_nothing_and_a_later_sweep_repairs_the_files(
    kstore, tmp_path, refusal
):
    folder = tmp_path / "docs"
    folder.mkdir()
    markers = ("A-OUTAGE-TEXT", "B-OUTAGE-TEXT")
    for marker in markers:
        (folder / f"{marker}.md").write_text(f"# Outage\n\n{marker} is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    before = _file_rows(kstore, source_id)
    assert {row["status"] for row in before.values()} == {"done"}
    jobs_before = kstore.db.execute("SELECT COUNT(*) AS n FROM ingestion_jobs").fetchone()["n"]
    status_before = _source(kstore, source_id)["sync_status"]

    class RefusingPool(_Pool):
        async def send_batch(self, prompts, timeout=60.0):
            self.batch_prompts.extend(prompts)
            raise refusal("the pool cannot extract right now")

    for _ in range(2):
        pool = RefusingPool("")
        stats = await FolderWatcher(kstore, _pipeline(kstore, pool)).scan_source(
            _source(kstore, source_id)
        )
        # The first refusal ends the backfill for the sweep: the other file is not read.
        assert len(pool.batch_prompts) == 1
        assert stats["failed"] == 0 and stats["changed"] == 0
        assert _file_rows(kstore, source_id) == before
        assert EXTRACTION_BACKFILL_KEY not in json.loads(_source(kstore, source_id)["properties"])
        # No failed job and no source error is left behind, however long the refusal lasts.
        jobs = kstore.db.execute("SELECT COUNT(*) AS n FROM ingestion_jobs").fetchone()["n"]
        assert jobs == jobs_before
        assert _source(kstore, source_id)["sync_status"] == status_before

    working = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, working)
    assert all(any(marker in p for p in working.batch_prompts) for marker in markers)
    assert "" not in _summaries(kstore, source_id)
    assert {row["status"] for row in _file_rows(kstore, source_id).values()} == {"done"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        {"summary": "Billing stores invoices.", "entities": []},
        {"summary": "", "entities": [{"name": "DynamoDB", "type": "technology"}]},
    ],
    ids=["summary_without_entity", "entity_without_summary"],
)
async def test_a_file_with_either_half_of_an_extraction_is_not_read_again(kstore, tmp_path, reply):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "half.md").write_text("# Half\n\nHALF-FILE-TEXT is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    first = {"title": "Half", "relations": [], "category": "design_doc", **reply}
    await _scan(kstore, source_id, _Pool(json.dumps(first)))
    _backdate(kstore, source_id)
    kstore.merge_source_properties(
        source_id, remove_keys=(EXTRACTION_BACKFILL_KEY, "extraction_backfill_since")
    )

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert pool.batch_prompts == []
    assert json.loads(_source(kstore, source_id)["properties"])[EXTRACTION_BACKFILL_KEY]


@pytest.mark.asyncio
async def test_an_ignored_outage_file_does_not_hold_the_backfill_open(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    ignored = folder / "ignored.md"
    ignored.write_text("# Ignored\n\nIGNORED-OUTAGE-TEXT is here.\n", encoding="utf-8")
    (folder / "kept.md").write_text("# Kept\n\nKEPT-OUTAGE-TEXT is here.\n", encoding="utf-8")
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    # Under the ignore pattern the file's row and items stay, and the walk skips the file.
    kstore.merge_source_properties(source_id, set_keys={"ignore_patterns": ["ignored.md"]})
    before = _file_rows(kstore, source_id)[str(ignored)]
    assert before["status"] == "done" and before["content_hash"]
    ignored_items = {
        row["id"]: dict(row)
        for row in kstore.db.execute(
            "SELECT * FROM items WHERE id IN (SELECT value FROM json_each(?))",
            (before["item_ids"],),
        ).fetchall()
    }
    assert ignored_items

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert any("KEPT-OUTAGE-TEXT" in p for p in pool.batch_prompts)
    assert not any("IGNORED-OUTAGE-TEXT" in p for p in pool.batch_prompts)

    # The next sweep finds nothing it can read to select, so it stamps the source.
    later = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, later)
    assert later.batch_prompts == []
    props = json.loads(_source(kstore, source_id)["properties"])
    assert props[EXTRACTION_BACKFILL_KEY]
    assert "extraction_backfill_since" not in props
    assert _file_rows(kstore, source_id)[str(ignored)] == before
    for item_id, item in ignored_items.items():
        row = kstore.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        assert dict(row) == item


@pytest.mark.asyncio
async def test_a_repair_survives_when_a_stamped_folder_claims_the_old_chunks(kstore, tmp_path):
    folder, copy_folder = tmp_path / "docs", tmp_path / "copy"
    folder.mkdir()
    copy_folder.mkdir()
    text = "# Target\n\nSHARED-OUTAGE-TEXT is here.\n"
    target, copy = folder / "target.md", copy_folder / "copy.md"
    target.write_text(text, encoding="utf-8")
    copy.write_text(text, encoding="utf-8")
    os.utime(target, (1_700_000_000, 1_700_000_000))
    # Newer than the target: between two stored copies, dedup keeps the newer file's.
    os.utime(copy, (1_700_000_100, 1_700_000_100))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    copy_id = kstore.add_source("copy", "local_folder", str(copy_folder))
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    # The duplicate gate refuses the copy, which claims the stored chunks and owns
    # none, so its first sweep with a pool finds nothing to repair and stamps it.
    await _scan(kstore, copy_id, _Pool(GOOD_REPLY))
    assert _file_rows(kstore, copy_id)[str(copy)]["status"] == "deduped"
    assert json.loads(_source(kstore, copy_id)["properties"])[EXTRACTION_BACKFILL_KEY]

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert any("SHARED-OUTAGE-TEXT" in prompt for prompt in pool.batch_prompts)
    stored = kstore.db.execute(
        "SELECT id, source_id, summary FROM items WHERE status = 'active'"
    ).fetchall()
    assert [row["summary"] for row in stored] == ["Billing stores invoices in DynamoDB."]
    assert stored[0]["source_id"] == source_id
    # The copy still holds the document, now through the repaired chunk.
    assert kstore.sources_holding_item(stored[0]["id"], exclude_source_id=source_id) == [copy_id]
    assert _file_rows(kstore, copy_id)[str(copy)]["status"] == "deduped"
    for swept in (source_id, copy_id):
        later = _Pool(GOOD_REPLY)
        await _scan(kstore, swept, later)
        assert later.batch_prompts == []
    assert json.loads(_source(kstore, source_id)["properties"])[EXTRACTION_BACKFILL_KEY]


@pytest.mark.asyncio
async def test_an_edited_outage_file_is_read_in_its_own_place_under_a_chunk_budget(
    kstore, tmp_path
):
    folder = tmp_path / "docs"
    folder.mkdir()
    outage = folder / "outage.md"
    outage.write_text("# Outage\n\nOUTAGE-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(outage, (1_700_000_000, 1_700_000_000))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)

    # The user edits the outage file; a file with an older mtime is added too.
    outage.write_text("# Outage\n\nEDITED-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(outage, (1_700_000_200, 1_700_000_200))
    added = folder / "added.md"
    added.write_text("# Added\n\nADDED-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(added, (1_700_000_100, 1_700_000_100))

    sent: list[str] = []
    stale: list[bool] = []
    for _ in range(2):
        pool = _Pool(GOOD_REPLY)
        stats = await FolderWatcher(kstore, _pipeline(kstore, pool)).scan_source(
            _source(kstore, source_id), chunk_budget=1
        )
        assert stats["budget_reached"] == 1
        assert len(pool.batch_prompts) == 1
        sent.append(
            next(m for m in ("ADDED-FILE-TEXT", "EDITED-FILE-TEXT") if m in pool.batch_prompts[0])
        )
        stale.append(
            kstore.db.execute(
                "SELECT 1 FROM items WHERE status = 'active' AND content LIKE ?",
                ("%OUTAGE-FILE-TEXT%",),
            ).fetchone()
            is not None
        )

    # Newest first, as for any changed file: the old text is gone after the first sweep.
    assert sent == ["EDITED-FILE-TEXT", "ADDED-FILE-TEXT"]
    assert stale == [False, False]
    assert "" not in _summaries(kstore, source_id)


@pytest.mark.asyncio
async def test_a_touched_outage_file_is_repaired_on_the_next_sweep(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    outage = folder / "outage.md"
    outage.write_text("# Outage\n\nOUTAGE-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(outage, (1_700_000_000, 1_700_000_000))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    # Only the mtime moves: the sweep treats it as any touched file and records the mtime.
    os.utime(outage, (1_700_000_200, 1_700_000_200))

    touched = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, touched)
    assert touched.batch_prompts == []
    assert _file_rows(kstore, source_id)[str(outage)]["mtime"] == 1_700_000_200
    assert EXTRACTION_BACKFILL_KEY not in json.loads(_source(kstore, source_id)["properties"])

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)
    assert any("OUTAGE-FILE-TEXT" in prompt for prompt in pool.batch_prompts)
    assert "" not in _summaries(kstore, source_id)


@pytest.mark.asyncio
async def test_a_touched_outage_file_past_the_file_cap_is_still_repaired(kstore, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    outage = folder / "outage.md"
    outage.write_text("# Outage\n\nOUTAGE-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(outage, (1_700_000_000, 1_700_000_000))
    source_id = kstore.add_source("docs", "local_folder", str(folder), properties={"max_files": 1})
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    # Touched, but a newer file takes the one place under the cap: the capped walk
    # does not reach the outage file, so the backfill has to.
    os.utime(outage, (1_700_000_100, 1_700_000_100))
    added = folder / "added.md"
    added.write_text("# Added\n\nADDED-FILE-TEXT is here.\n", encoding="utf-8")
    os.utime(added, (1_700_000_200, 1_700_000_200))

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)
    assert [
        next(m for m in ("ADDED-FILE-TEXT", "OUTAGE-FILE-TEXT") if m in prompt)
        for prompt in pool.batch_prompts
    ] == ["ADDED-FILE-TEXT", "OUTAGE-FILE-TEXT"]
    assert "" not in _summaries(kstore, source_id)
    later = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, later)
    assert later.batch_prompts == []
    assert json.loads(_source(kstore, source_id)["properties"])[EXTRACTION_BACKFILL_KEY]


def _same_text_pair(store) -> tuple[str, str, str, str]:
    """A source's old chunk that a second source also holds, and its same-text replacement."""
    owner = store.add_source("docs", "local_folder", "/docs")
    holder = store.add_source("copy", "local_folder", "/copy")
    old = store.add_item("Old", "SAME-TEXT", "document", source_id=owner, content_hash="h1")
    store.add_source_location(old, owner)
    store.add_source_location(old, holder)
    new = store.add_item("New", "SAME-TEXT", "document", source_id=owner, content_hash="h1")
    store.add_source_location(new, owner)
    return owner, holder, old, new


def test_a_same_text_replace_leaves_an_old_chunk_the_source_does_not_own(kstore):
    owner, holder, old, new = _same_text_pair(kstore)
    stamps = kstore.items_updated_at([old])
    # Another read of the same source finished first and handed the old chunk over.
    kstore.delete_items_batch([old], owner_source_id=owner)
    assert kstore.get_item(old)["source_id"] == holder

    group, kept = kstore.delete_group_unless_edited(stamps, [new], owner)

    assert (group, kept) == ([new], False)
    assert kstore.get_item(old)["source_id"] == holder
    assert kstore.get_item(new)["source_id"] == owner


def test_a_same_text_replace_with_a_missing_new_chunk_hands_the_old_group_over(kstore):
    owner, holder, old, new = _same_text_pair(kstore)
    stamps = kstore.items_updated_at([old])

    group, kept = kstore.delete_group_unless_edited(stamps, [new, "deleted-meanwhile"], owner)

    assert (group, kept) == ([new, "deleted-meanwhile"], False)
    assert kstore.get_item(old)["source_id"] == holder
    assert kstore.sources_holding_item(new) == [owner]


@pytest.mark.parametrize("held", ["edit", "summary"])
def test_a_same_text_replace_hands_over_an_old_chunk_that_holds_more(kstore, held):
    owner, holder, old, new = _same_text_pair(kstore)
    _backdate(kstore, owner)
    if held == "edit":
        # Before the read starts, so the stamps below already carry it.
        kstore.update_item(old, title="My title")
    else:
        kstore.db.execute("UPDATE items SET summary = 'Stores invoices.' WHERE id = ?", (old,))
        kstore.db.commit()
    stamps = kstore.items_updated_at([old])

    group, kept = kstore.delete_group_unless_edited(stamps, [new], owner)

    assert (group, kept) == ([new], False)
    saved = kstore.get_item(old)
    assert saved["source_id"] == holder
    kept_as = ("My title", "") if held == "edit" else ("Old", "Stores invoices.")
    assert (saved["title"], saved["summary"] or "") == kept_as
    assert kstore.sources_holding_item(new) == [owner]


@pytest.mark.asyncio
async def test_a_repair_chunked_differently_hands_the_old_chunk_over(kstore, tmp_path):
    folder, copy_folder = tmp_path / "docs", tmp_path / "copy"
    folder.mkdir()
    copy_folder.mkdir()
    text = "all:\n\tbuild the docs\n"
    target, copy = folder / "target.txt", copy_folder / "copy.txt"
    target.write_text(text, encoding="utf-8")
    copy.write_text(text, encoding="utf-8")
    os.utime(target, (1_700_000_000, 1_700_000_000))
    os.utime(copy, (1_700_000_100, 1_700_000_100))
    source_id = kstore.add_source("docs", "local_folder", str(folder))
    copy_id = kstore.add_source("copy", "local_folder", str(copy_folder))
    await _scan(kstore, source_id, None)
    _backdate(kstore, source_id)
    await _scan(kstore, copy_id, _Pool(GOOD_REPLY))
    assert _file_rows(kstore, copy_id)[str(copy)]["status"] == "deduped"
    # A smaller chunk size splits the text at whitespace the stored chunk holds,
    # so no new chunk carries the tab.
    kstore.merge_source_properties(source_id, set_keys={"chunk_size": 1, "chunk_overlap": 0})

    pool = _Pool(GOOD_REPLY)
    await _scan(kstore, source_id, pool)

    assert len(pool.batch_prompts) > 1
    stored = kstore.db.execute(
        "SELECT source_id, content FROM items WHERE status = 'active'"
    ).fetchall()
    # The stored chunk goes to the copy whole, and the newer copy's document stays.
    assert [tuple(row) for row in stored] == [(copy_id, "all:\n\tbuild the docs")]


def test_a_same_text_replace_with_merged_slide_chunks_hands_the_old_group_over(kstore):
    owner = kstore.add_source("docs", "local_folder", "/docs")
    holder = kstore.add_source("copy", "local_folder", "/copy")
    slides = [
        {
            "content": f"SLIDE-{n} body",
            "section_title": f"Slide {n} title",
            "chunk_index": n,
            "line_start": n,
            "line_end": n,
        }
        for n in range(MAX_CHUNKS_PER_FILE + 1)
    ]

    def stored_as(chunks: list[dict]) -> list[str]:
        ids = []
        for chunk in chunks:
            ids.append(
                kstore.add_item(
                    chunk["section_title"],
                    chunk["content"],
                    "document",
                    source_id=owner,
                    chunk_index=chunk["chunk_index"],
                    content_hash="h1",
                )
            )
            kstore.add_source_location(ids[-1], owner)
        return ids

    old = stored_as(slides)
    for item_id in old:
        kstore.add_source_location(item_id, holder)
    # One slide over the cap: neighbours merge and each merged chunk keeps one title.
    new = stored_as(_fit_cap(slides))
    assert len(new) < MAX_CHUNKS_PER_FILE
    stamps = kstore.items_updated_at(old)

    assert kstore.delete_group_unless_edited(stamps, new, owner) == (new, False)

    kept = kstore.db.execute("SELECT title FROM items WHERE source_id = ?", (holder,)).fetchall()
    assert {row["title"] for row in kept} == {slide["section_title"] for slide in slides}
    assert kstore.sources_holding_item(new[0]) == [owner]


def test_a_same_text_replace_onto_an_archived_new_chunk_hands_the_old_group_over(kstore):
    owner, holder, old, new = _same_text_pair(kstore)
    _backdate(kstore, owner)
    stamps = kstore.items_updated_at([old])
    # Archived after it was written and before the replace.
    kstore.update_item(new, status="archived")

    assert kstore.delete_group_unless_edited(stamps, [new], owner) == ([new], False)

    saved = kstore.get_item(old)
    assert saved["source_id"] == holder and saved["status"] == "active"
    assert kstore.sources_holding_item(new) == [owner]
