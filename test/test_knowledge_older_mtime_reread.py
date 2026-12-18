"""A watched file replaced by one with an OLDER modification time is read again.

``cp -p``, ``rsync -t``, ``tar -x``, an unzip or a drag-and-drop copy keep the
source file's timestamp, so a person who restores a backup, or drops in a
colleague's copy last saved before the local one, puts different text on disk
under an mtime that moved backwards. The folder scan and the single-file sweep
both trusted ``mtime`` only when it moved forward, so the new text was never
indexed and the old text kept answering search with nothing marking the file.
Any mtime that differs from the stored one now sends the file through the
content-hash check, as a newer one always did.
"""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock

import pytest

from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.knowledge.watcher import KnowledgeWatcher

REPLY = json.dumps(
    {"title": "Doc", "entities": [], "relations": [], "category": "document", "summary": "s"}
)
#: A fixed past instant, so every stamp below is deterministic on any clock.
NEWER = 1_700_000_000.0
OLDER = NEWER - 86_400.0


class _Pool:
    async def send_batch(self, prompts, timeout=60.0):
        return [REPLY for _ in prompts]

    async def send(self, prompt, timeout=60.0):
        return ""


def _pipeline(store: KnowledgeStore) -> IngestionPipeline:
    return IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=_Pool()),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )


@pytest.fixture
def store(tmp_path, opened) -> KnowledgeStore:
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


def _source(store: KnowledgeStore, source_id: str) -> dict:
    return dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())


def _hits(store: KnowledgeStore, word: str) -> list[str]:
    return [row["id"] for row in store.search_items_fts(word)]


def _write(path, text: str, mtime: float) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


@pytest.mark.asyncio
async def test_folder_file_replaced_by_an_older_stamped_copy_is_read_again(store, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    doc = folder / "plan.md"
    _write(doc, "# Plan\n\nalphaword is the plan.\n", NEWER)
    source_id = store.add_source("notes", "local_folder", str(folder))
    watcher = FolderWatcher(store, _pipeline(store))
    await watcher.scan_source(_source(store, source_id))
    assert _hits(store, "alphaword")

    _write(doc, "# Plan\n\nbetaword is the plan.\n", OLDER)
    stats = await watcher.scan_source(_source(store, source_id))

    assert stats["changed"] == 1, f"the older-stamped copy was not read: {stats}"
    assert _hits(store, "betaword")
    assert not _hits(store, "alphaword")
    # The next sweep trusts the new stamp, so the file is not read a second time.
    again = await watcher.scan_source(_source(store, source_id))
    assert again["changed"] == 0


@pytest.mark.asyncio
async def test_only_the_replaced_file_of_many_is_read_and_a_non_ascii_name_works(store, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    for index in range(3):
        _write(folder / f"keep{index}.md", f"# Keep\n\nkeepword{index} stays.\n", NEWER)
    restored = folder / "résumé 日報.md"
    _write(restored, "# CV\n\nalphaword is old.\n", NEWER)
    source_id = store.add_source("notes", "local_folder", str(folder))
    watcher = FolderWatcher(store, _pipeline(store))
    await watcher.scan_source(_source(store, source_id))

    _write(restored, "# CV\n\nbetaword is restored.\n", OLDER)
    stats = await watcher.scan_source(_source(store, source_id))

    assert stats["changed"] == 1
    assert _hits(store, "betaword") and not _hits(store, "alphaword")
    assert all(_hits(store, f"keepword{index}") for index in range(3))


@pytest.mark.asyncio
async def test_an_older_stamp_with_the_same_text_is_not_read_again(store, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    doc = folder / "plan.md"
    _write(doc, "# Plan\n\nalphaword is the plan.\n", NEWER)
    source_id = store.add_source("notes", "local_folder", str(folder))
    pipeline = _pipeline(store)
    watcher = FolderWatcher(store, pipeline)
    await watcher.scan_source(_source(store, source_id))
    ids_before = _hits(store, "alphaword")

    os.utime(doc, (OLDER, OLDER))
    stats = await watcher.scan_source(_source(store, source_id))

    assert stats["changed"] == 0 and stats["new"] == 0
    assert _hits(store, "alphaword") == ids_before
    row = store.db.execute(
        "SELECT mtime FROM folder_file_state WHERE source_id = ?", (source_id,)
    ).fetchone()
    assert row["mtime"] == OLDER


@pytest.mark.asyncio
async def test_single_watched_file_replaced_by_an_older_stamped_copy_is_read_again(store, tmp_path):
    doc = tmp_path / "plan.md"
    _write(doc, "# Plan\n\nalphaword is the plan.\n", NEWER)
    store.add_source("plan.md", "local_file", str(doc))
    pipeline = _pipeline(store)
    watcher = KnowledgeWatcher(store=store, pipeline=pipeline)
    watcher._maybe_reembed_stale = AsyncMock()  # type: ignore[method-assign]
    await watcher._scan()
    assert _hits(store, "alphaword")

    _write(doc, "# Plan\n\nbetaword is the plan.\n", OLDER)
    await watcher._scan()

    assert _hits(store, "betaword"), "the older-stamped copy was never indexed"
    assert not _hits(store, "alphaword")
