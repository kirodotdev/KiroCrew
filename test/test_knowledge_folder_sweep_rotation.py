"""Folder sources share the sweep's chunk budget, and every folder gets a turn.

``KnowledgeWatcher._scan`` serves folder sources until the sweep's chunk budget is
spent and leaves the rest for the next sweep. These tests model folders with more
to read than one sweep allows (a large folder on its first ingest, or one that
changes all the time): each scan spends what it is offered, the way
``FolderWatcher._do_scan`` stops once ``chunks_ingested >= chunk_budget``.
"""

from __future__ import annotations

import json
from collections import Counter
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.fields import field_default
from kiro_crew.config.memory_sections import KnowledgeConfig
from kiro_crew.knowledge import watcher as watcher_mod
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.knowledge.watcher import KnowledgeWatcher
from kiro_crew.testing.clock import ManualClock

SWEEPS = 6
DEFAULT_SWEEP_BUDGET = field_default(KnowledgeConfig, "sweep_chunk_budget")
DEFAULT_FOLDER_BUDGET = field_default(KnowledgeConfig, "folder_ingest_chunk_budget")


@pytest.fixture()
def store(tmp_path, monkeypatch):
    # The rotation orders rows by ``datetime.now()`` stamps; a stepped clock
    # keeps back-to-back stamps distinct on a coarse host clock.
    ManualClock(tick=1.0).install(monkeypatch, watcher_mod, time=False, datetime=True)
    s = KnowledgeStore(str(tmp_path / "knowledge.db"))
    yield s
    s.close()


def _add_folders(store, tmp_path, count: int) -> list[str]:
    sids = []
    for i in range(count):
        folder = tmp_path / f"folder{i}"
        folder.mkdir()
        sids.append(store.add_source(f"folder{i}", "local_folder", str(folder)))
    return sids


def _watcher(store, sweep_budget: int, backlog: dict[str, int] | None = None):
    """A watcher whose folder scans spend what they are offered, up to ``backlog``."""
    pipeline = MagicMock()
    pipeline.embedder = None
    watcher = KnowledgeWatcher(store=store, pipeline=pipeline)
    watcher._maybe_reembed_stale = AsyncMock()  # type: ignore[method-assign]
    watcher._maybe_dedup_sweep = AsyncMock()  # type: ignore[method-assign]
    watcher._sweep_chunk_budget = lambda: sweep_budget  # type: ignore[method-assign]
    served: list[str] = []
    left = dict(backlog or {})

    async def scan_source(source, *, chunk_budget=None, **_kw):
        sid = source["id"]
        spent = chunk_budget if sid not in left else min(chunk_budget, left[sid])
        if sid in left:
            left[sid] -= spent
        served.append(sid)
        return {"new": spent, "changed": 0, "deleted": 0, "chunks_ingested": spent}

    watcher._folder_watcher.scan_source = scan_source  # type: ignore[method-assign]
    return watcher, served


async def _sweep(watcher) -> None:
    with patch.object(watcher_mod, "folder_chunk_budget", lambda props: DEFAULT_FOLDER_BUDGET):
        for _ in range(SWEEPS):
            await watcher._scan()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("folders", "sweep_budget"),
    [
        pytest.param(2, 5, id="two-folders-first-spends-the-budget"),
        pytest.param(3, DEFAULT_SWEEP_BUDGET, id="three-folders-default-budgets"),
    ],
)
async def test_every_busy_folder_gets_a_turn(store, tmp_path, folders, sweep_budget):
    assert (
        folders * min(DEFAULT_FOLDER_BUDGET, sweep_budget) > sweep_budget
    ), "the folders must want more than one sweep's budget"
    sids = _add_folders(store, tmp_path, folders)
    watcher, served = _watcher(store, sweep_budget)

    await _sweep(watcher)

    counts = Counter(served)
    per_folder = [counts[sid] for sid in sids]
    assert min(per_folder) > 0, f"a folder source was never served: {per_folder}"
    assert (
        max(per_folder) - min(per_folder) <= 1
    ), f"busy folders must take turns evenly: {per_folder}"


@pytest.mark.asyncio
async def test_folders_that_fit_the_budget_are_all_scanned_every_sweep(store, tmp_path):
    sids = _add_folders(store, tmp_path, 3)
    watcher, served = _watcher(store, DEFAULT_SWEEP_BUDGET, backlog={sid: 0 for sid in sids})

    await _sweep(watcher)

    assert Counter(served) == {sid: SWEEPS for sid in sids}


@pytest.mark.asyncio
async def test_an_idle_folder_scan_leaves_its_source_row_untouched(store, tmp_path):
    [sid] = _add_folders(store, tmp_path, 1)
    watcher, served = _watcher(store, DEFAULT_SWEEP_BUDGET, backlog={sid: 0})
    query = "SELECT properties, updated_at FROM sources WHERE id = ?"
    before = dict(store.db.execute(query, (sid,)).fetchone())

    await _sweep(watcher)

    assert served == [sid] * SWEEPS
    assert dict(store.db.execute(query, (sid,)).fetchone()) == before


@pytest.mark.asyncio
async def test_a_folder_scan_that_raises_before_charging_leaves_its_row_untouched(store, tmp_path):
    [sid] = _add_folders(store, tmp_path, 1)
    watcher, _ = _watcher(store, DEFAULT_SWEEP_BUDGET)
    watcher._folder_watcher.scan_source = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError("scan failed")
    )
    query = "SELECT properties, updated_at FROM sources WHERE id = ?"
    before = dict(store.db.execute(query, (sid,)).fetchone())

    await watcher._scan()

    assert watcher._folder_watcher.scan_source.await_count == 1
    assert dict(store.db.execute(query, (sid,)).fetchone()) == before


@pytest.mark.asyncio
async def test_a_folder_scan_that_charged_then_errored_is_stamped_and_charged(store, tmp_path):
    # Never-attempted rows tie on the empty key and are served in id order.
    first, second = sorted(_add_folders(store, tmp_path, 2))
    sweep_budget = 5
    spent = 3
    assert DEFAULT_FOLDER_BUDGET >= sweep_budget
    watcher, _ = _watcher(store, sweep_budget)
    offered: dict[str, int] = {}

    async def scan_source(source, *, chunk_budget=None, **_kw):
        offered[source["id"]] = chunk_budget
        if source["id"] == first:
            return {"error": "boom", "failed": 1, "chunks_ingested": spent}
        return {"new": 0, "changed": 0, "deleted": 0, "chunks_ingested": 0}

    watcher._folder_watcher.scan_source = scan_source  # type: ignore[method-assign]

    with patch.object(watcher_mod, "folder_chunk_budget", lambda props: DEFAULT_FOLDER_BUDGET):
        await watcher._scan()

    assert offered == {first: sweep_budget, second: sweep_budget - spent}
    row = store.db.execute("SELECT properties FROM sources WHERE id = ?", (first,)).fetchone()
    assert isinstance(json.loads(row["properties"] or "{}").get("sweep_attempted_at"), str)


@pytest.mark.asyncio
async def test_a_folder_stamped_in_the_future_still_gets_a_turn(store, tmp_path):
    sids = _add_folders(store, tmp_path, 2)
    store.update_source(
        sids[1], properties=json.dumps({"sweep_attempted_at": "9999-01-01T00:00:00"})
    )
    watcher, served = _watcher(store, sweep_budget=5)

    await _sweep(watcher)

    assert sids[1] in served
