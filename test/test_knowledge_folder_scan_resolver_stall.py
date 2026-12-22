"""A folder scan keeps a file it could not judge while the resolver is stalled.

The sensitive-path gate fails CLOSED: a path whose canonical form cannot be
established within the resolver budget is refused exactly as a match is. That
is the right answer for a read or a write, but a folder scan is deciding what
to KEEP, not what to open, and the two refusals mean different things. A match
is a fact about the file; a stall (a wedged mount, or the cooldown charged under
its prefix) is a fact about the mount. Taking the skip as a deletion archived
the items of a healthy file and re-created them as new ones on a later sweep,
losing edits and archive marks made in between.

Pinned here: the stalled sweep keeps every item it had indexed, and a genuine
sensitive-path match still stays out of the index.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher, walk_filters
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.security import paths

REPLY = json.dumps(
    {"title": "Doc", "entities": [], "relations": [], "category": "document", "summary": "s"}
)


class _Pool:
    """An extraction pool that answers every prompt, so a scan can index a file."""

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


def _source(store: KnowledgeStore, source_id: str) -> dict:
    return dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())


def _group(store: KnowledgeStore, source_id: str, file_path: str) -> list[str]:
    row = store.db.execute(
        "SELECT item_ids FROM folder_file_state WHERE source_id = ? AND file_path = ?",
        (source_id, file_path),
    ).fetchone()
    return json.loads(row["item_ids"])


def _live_item_ids(store: KnowledgeStore, source_id: str) -> set[str]:
    rows = store.db.execute("SELECT id FROM items WHERE source_id = ?", (source_id,)).fetchall()
    return {row["id"] for row in rows}


@pytest.mark.asyncio
async def test_a_stalled_scan_keeps_the_items_of_a_file_it_could_not_judge(tmp_path, opened):
    folder = tmp_path / "folder"
    folder.mkdir()
    doc = folder / "doc.md"
    doc.write_text("# Doc\n\nBODY text.\n", encoding="utf-8")
    # ``opened`` closes every thread's connection; a bare ``close()`` would leave
    # the walk thread's descriptor behind until the cyclic collector ran.
    store = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    source_id = store.add_source("folder", "local_folder", str(folder))
    watcher = FolderWatcher(store, _pipeline(store))

    first = await watcher.scan_source(_source(store, source_id))
    before = _group(store, source_id, str(doc))
    assert first["new"] == 1 and before
    assert set(before) <= _live_item_ids(store, source_id)
    untracked = folder / "untracked.md"
    untracked.write_text("# Untracked\n\nNEW text.\n", encoding="utf-8")

    # The mount under the folder is wedged: every gate answer for a path
    # beneath it is the fail-closed refusal for the cooldown's lifetime.
    # ``_stall_prefix`` is lexical while the walk hands the gate the
    # RESOLVED spelling, so charge both spellings (the same key wherever the
    # temp dir is not itself a symlink) to keep the sweep stalled on either.
    paths._mark_stalled(paths._stall_prefix(str(folder)), 2.0)
    paths._mark_stalled(paths._stall_prefix(str(folder.resolve())), 2.0)

    second = await watcher.scan_source(_source(store, source_id))

    assert second["deleted"] == 0
    assert second["new"] == 0 and second["changed"] == 0 and second["failed"] == 0
    assert _group(store, source_id, str(doc)) == before
    assert set(before) <= _live_item_ids(store, source_id)
    assert (
        store.db.execute(
            "SELECT 1 FROM folder_file_state WHERE source_id = ? AND file_path = ?",
            (source_id, str(untracked)),
        ).fetchone()
        is None
    )


def test_a_file_under_a_fenced_location_is_still_left_out(tmp_path, monkeypatch):
    """A real match is not a stall: the walk drops it and reports no unseen file.

    Leaving it out of ``unlisted`` is what keeps an already-indexed copy
    removable: the scan archives the row as a deleted file's rather than
    preserving content the fence says must not be indexed.
    """
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "notes.md").write_text("# fenced\n", encoding="utf-8")
    # The sensitive-path gate is HOME-relative and resolves per call, so pointing
    # the home at the fixture makes this directory genuinely protected on both hosts.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    screened: set[str] = set()
    unlisted: set[str] = set()
    unseen_real: set[str] = set()
    found = FolderWatcher(MagicMock(), MagicMock())._walk(
        str(home / ".ssh"),
        screened_out=screened,
        unlisted=unlisted,
        unlisted_real=unseen_real,
        **walk_filters({}),
    )

    assert found == []
    assert screened == set()
    assert unlisted == set()
    assert unseen_real == set()


def _stall_only(monkeypatch, stalled: str) -> None:
    """The gate answers a stall for the one resolved path *stalled*, nothing else."""
    from kiro_crew.knowledge import folder_watcher
    from kiro_crew.security import UNVERIFIABLE_PATH_PREFIX

    monkeypatch.setattr(
        folder_watcher,
        "sensitive_path_refusal",
        lambda p, *a: f"{UNVERIFIABLE_PATH_PREFIX} (stalled): {p}" if p == stalled else None,
    )


def test_a_stalled_file_is_not_resolved_a_second_time(tmp_path, monkeypatch):
    """The walk already resolved the file; noting it unseen must not touch the mount again."""
    import os

    doc = tmp_path / "doc.md"
    doc.write_text("# Doc\n", encoding="utf-8")
    _stall_only(monkeypatch, os.path.realpath(doc))
    real = os.path.realpath
    calls: list[str] = []

    def _counting(path, *args, **kwargs):
        calls.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", _counting)
    unseen_real: set[str] = set()
    FolderWatcher(MagicMock(), MagicMock())._walk(
        str(tmp_path), unlisted=set(), unlisted_real=unseen_real, **walk_filters({})
    )
    monkeypatch.setattr(os.path, "realpath", real)

    assert calls.count(str(doc)) <= 1
    assert os.path.normcase(real(doc)) in unseen_real


def test_a_stalled_link_outside_the_root_is_left_out_not_kept(tmp_path, monkeypatch):
    """Confinement reads only the resolved string, so it still excludes during a stall."""
    import os

    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("# Out\n", encoding="utf-8")
    try:
        (root / "link.md").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not available on this host")
    _stall_only(monkeypatch, os.path.realpath(outside))
    unlisted: set[str] = set()

    found = FolderWatcher(MagicMock(), MagicMock())._walk(
        str(root), unlisted=unlisted, unlisted_real=set(), **walk_filters({"confine_to_root": True})
    )

    assert found == []
    assert unlisted == set()


@pytest.mark.asyncio
async def test_a_stalled_includer_drops_text_from_a_target_the_walk_excluded(
    tmp_path, monkeypatch, opened
):
    import os

    folder = tmp_path / "folder"
    folder.mkdir()
    guide = folder / "guide.adoc"
    (folder / "part.adoc").write_text("PART secret words\n", encoding="utf-8")
    guide.write_text("= Guide\n\ninclude::part.adoc[]\n", encoding="utf-8")
    store = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    source_id = store.add_source("folder", "local_folder", str(folder))
    watcher = FolderWatcher(store, _pipeline(store))
    await watcher.scan_source(_source(store, source_id))
    assert _group(store, source_id, str(guide))

    (folder / ".kiroignore").write_text("part.adoc\n", encoding="utf-8")
    _stall_only(monkeypatch, os.path.realpath(guide))
    await watcher.scan_source(_source(store, source_id))

    assert _group(store, source_id, str(guide)) == []
