"""The memory graph's background pass over stores it holds only by their path.

``memory_graph_service.start_due_build`` with ``(name, database path)`` entries: what a
graph read in flight may be handed, which stores get a ``StoreGraph``, the order, the
caps and what an idle pass reads. Helpers and the ``env`` fixture are the layout API
tests' own.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import struct
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from test_memory_graph_layout_api import (
    EVERYWHERE,
    _build_here,
    _built_copy,
    _closed,
    _db,
    _finished_from,
    _get,
    _seed,
    _spawned,
    _stores,
    _tier,
)

from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env


class _GatedBuild:
    """A build child that runs until the test lets it exit 0."""

    def __init__(self):
        self.done = False

    def poll(self):
        return 0 if self.done else None

    def kill(self):
        self.done = True

    def wait(self, timeout=None):
        return 0


def _set_times(path: Path, seconds: int) -> None:
    """Set *path*'s modification time to *seconds* past a fixed instant."""
    ns = (10**9 + seconds) * 10**9
    os.utime(path, ns=(ns, ns))


def _wal(env, name) -> Path:
    return Path(f"{_db(env, name)}-wal")


@pytest.mark.asyncio
async def test_a_read_in_flight_is_never_handed_a_layout_nobody_reconciled(env, monkeypatch):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    # A usable layout that is due a rebuild: one from before a forget cleared names.
    old = _build_here(env, name)
    db = sqlite3.connect(old)
    db.execute("DELETE FROM meta WHERE key = ?", (memory_graph_service.gl.FORGET_CLEARS_NAMES,))
    db.commit()
    db.close()
    built = await _built_copy(env, name, 1.0)
    child = _GatedBuild()

    def spawn(_db_path, out):
        # The child's file holds all 30 rows: it read the store before the forget.
        shutil.copy(built, out)
        return child

    _spawned(monkeypatch, spawn)
    closed = _closed(env, name)
    assert memory_graph_service.start_due_build(closed) is True
    tier.delete_semantic("user.n3", "user_explicit")
    real = memory_graph_service.StoreGraph.refresh

    def refresh_then_pass(self, *args, **kwargs):
        status = real(self, *args, **kwargs)
        # Between this read's reconcile and its read: the child exits, the pass runs.
        child.done = True
        memory_graph_service.start_due_build(closed)
        return status

    monkeypatch.setattr(memory_graph_service.StoreGraph, "refresh", refresh_then_pass)
    body = await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE)
    assert body["count"] == 29

    # The next read adopts the finished build and reconciles it.
    monkeypatch.setattr(memory_graph_service.StoreGraph, "refresh", real)
    body = await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE)
    assert body["count"] == 29
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph._build is None
    assert memory_graph_service.gl.FORGET_CLEARS_NAMES in graph.sidecar.meta()


@pytest.mark.asyncio
async def test_a_store_not_admitted_gets_no_graph_and_cannot_lend_its_folder(
    env, monkeypatch, tmp_path
):
    bob = "member-bob"
    _seed(_tier(env, bob), 30)
    _spawned(monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = elsewhere / "memory.db"
    try:
        link.symlink_to(_db(env, bob))
    except OSError:
        pytest.skip("this platform makes no symlink here")
    key = os.path.realpath(_db(env, bob))

    refused = [("member-stray", link)]
    assert (
        memory_graph_service.start_due_build(refused, admitted=lambda n: n != "member-stray")
        is False
    )
    assert key not in memory_graph_service._GRAPHS

    assert memory_graph_service.start_due_build(_closed(env, bob)) is True
    graph = memory_graph_service._GRAPHS[key]
    assert graph.db_path == _db(env, bob)
    assert graph.sidecar.path.parent == _db(env, bob).parent


@pytest.mark.asyncio
async def test_a_store_written_last_only_in_its_wal_is_asked_first(env, monkeypatch):
    for name in ("member-alice", "member-bob"):
        _seed(_tier(env, name), 30)
        assert _wal(env, name).exists()
    _set_times(_db(env, "member-alice"), 1)
    _set_times(_wal(env, "member-alice"), 5)
    _set_times(_db(env, "member-bob"), 3)
    _set_times(_wal(env, "member-bob"), 3)
    started = _spawned(monkeypatch)

    assert memory_graph_service.start_due_build(_closed(env, "member-bob", "member-alice")) is True
    assert started == [_db(env, "member-alice")]


@pytest.mark.asyncio
async def test_a_finished_build_is_adopted_once_the_cap_is_reached(env, monkeypatch):
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_CAP", 1)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    built = await _built_copy(env, name, 1.0)
    _spawned(monkeypatch, _finished_from(built))
    stores = _stores(env, name)

    assert memory_graph_service.start_due_build(stores) is True
    assert memory_graph_service.start_due_build(stores) is False
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph._build is None and graph.sidecar.meta() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [True, False], ids=["over", "at"])
async def test_the_size_cap_counts_the_wal_and_a_store_at_the_cap_is_built(env, monkeypatch, over):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    db_bytes, wal_bytes = _db(env, name).stat().st_size, _wal(env, name).stat().st_size
    assert wal_bytes > 0
    limit = db_bytes + wal_bytes - (1 if over else 0)
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_MAX_BYTES", limit)
    started = _spawned(monkeypatch)

    assert memory_graph_service.start_due_build(_closed(env, name)) is (not over)
    assert started == ([] if over else [_db(env, name)])


@pytest.mark.asyncio
async def test_a_pass_stats_each_store_once_and_nothing_once_every_store_is_asked(env, monkeypatch):
    for name in ("member-alice", "member-bob"):
        _seed(_tier(env, name), 30)
    _build_here(env, "member-alice")
    for name, t in (("member-alice", 2), ("member-bob", 1)):
        _set_times(_db(env, name), t)
        _set_times(_wal(env, name), t)
    started = _spawned(monkeypatch)
    stats: list[Path] = []
    real = memory_graph_service._files_stamp

    def counted(db_path):
        stats.append(Path(db_path))
        return real(db_path)

    monkeypatch.setattr(memory_graph_service, "_files_stamp", counted)
    stores = _closed(env, "member-alice", "member-bob")

    assert memory_graph_service.start_due_build(stores) is True
    assert started == [_db(env, "member-bob")]
    assert sorted(stats) == sorted([_db(env, "member-alice"), _db(env, "member-bob")])
    # Bob's build fails; the pass ends it and has no store left to ask.
    memory_graph_service.graph_for(_db(env, "member-bob"))._build.proc.kill()
    stats.clear()
    for _ in range(2):
        assert memory_graph_service.start_due_build(stores) is False
    assert stats == []


@pytest.mark.asyncio
async def test_a_store_whose_graph_exists_but_was_never_asked_is_still_built(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    # Something else made the store's StoreGraph first (a label read, an edit).
    memory_graph_service.graph_for(_db(env, name))
    started = _spawned(monkeypatch)

    assert memory_graph_service.start_due_build(_closed(env, name)) is True
    assert started == [_db(env, name)]


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", [True, False], ids=["open", "not-open"])
async def test_a_layout_of_another_width_is_rebuilt_by_the_pass_only_for_an_open_store(
    env, monkeypatch, opened
):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    with tier._db_lock:
        tier.db.execute(
            f"UPDATE {table} SET embedding = ?", (struct.pack("4f", 1.0, 0.0, 0.0, 0.0),)
        )
        tier.db.commit()
    layout = _build_here(env, name)
    db = sqlite3.connect(layout)
    db.execute("UPDATE meta SET value = ? WHERE key = 'embed_dim'", (json.dumps(8),))
    db.commit()
    db.close()
    started = _spawned(monkeypatch)
    stores = _stores(env, name) if opened else _closed(env, name)

    # A store not open defers the width check (a scan of the store) to its first read.
    assert memory_graph_service.start_due_build(stores) is opened
    assert started == ([_db(env, name)] if opened else [])
