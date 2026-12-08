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
import types
from datetime import datetime, timezone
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
    _written_at,
)

from conftest import make_dir_link, requires_symlinks
from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env


class _GatedBuild:
    """A build child that runs until the test lets it exit with *rc*."""

    def __init__(self, rc: int = 0):
        self.rc = rc
        self.done = False

    def poll(self):
        return self.rc if self.done else None

    def kill(self):
        self.done = True

    def wait(self, timeout=None):
        return self.rc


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

    # The next read reconciles the finished build and adopts it.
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
    make_dir_link(elsewhere, _db(env, bob).parent)
    link = elsewhere / "memory.db"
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
async def test_a_store_already_asked_costs_no_stat_and_a_refused_one_is_stamped_each_pass(
    env, monkeypatch
):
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
    checks: list[str] = []

    def admitted(name):
        checks.append(name)
        return name != "default"

    stores = _closed(env, "member-alice", "member-bob", "default")

    assert memory_graph_service.start_due_build(stores, admitted=admitted) is True
    assert started == [_db(env, "member-bob")]
    assert sorted(stats) == sorted(_db(env, n) for n in ("member-alice", "member-bob", "default"))
    # Bob's build fails; the pass ends it. Alice and Bob are asked: no stat of
    # theirs again. The refused store stays to ask: one stamp and one check a pass.
    memory_graph_service.graph_for(_db(env, "member-bob"))._build.proc.kill()
    for _ in range(2):
        stats.clear()
        checks.clear()
        assert memory_graph_service.start_due_build(stores, admitted=admitted) is False
        assert stats == [_db(env, "default")]
        assert checks.count("default") == 1 and "member-alice" not in checks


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


def _due_layout(env, name) -> None:
    """A usable layout of *name* that is due a rebuild: one from before a forget
    cleared its topics' names."""
    db = sqlite3.connect(_build_here(env, name))
    db.execute("DELETE FROM meta WHERE key = ?", (memory_graph_service.gl.FORGET_CLEARS_NAMES,))
    db.commit()
    db.close()


async def _build_running_after_a_read(env, monkeypatch, name, stores, rc, writes=True):
    """The pass starts *name*'s build (a gated child that exits *rc*), then a
    graph read reconciles the store while it runs. *writes* False: the child
    writes no file. Returns the child, the list of started builds and the graph."""
    _seed(_tier(env, name), 30)
    _due_layout(env, name)
    built = await _built_copy(env, name, 1.0)
    children: list[_GatedBuild] = []

    def spawn(_db_path, out):
        if not writes:
            pass
        elif rc == 0:
            shutil.copy(built, out)
        else:
            Path(out).write_bytes(b"half a build")
        children.append(_GatedBuild(rc))
        return children[-1]

    started = _spawned(monkeypatch, spawn)
    assert memory_graph_service.start_due_build(stores) is True
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_READY
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph._stamp is not None and graph._build is not None
    return children, started, graph


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rc", "writes"), [(1, True), (0, False)], ids=["exit-1", "exit-0-no-file"]
)
async def test_a_failed_build_left_after_a_read_is_finished_by_the_pass_at_once(
    env, monkeypatch, caplog, rc, writes
):
    name = "member-alice"
    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    children, started, graph = await _build_running_after_a_read(
        env, monkeypatch, name, _closed(env, name), rc=rc, writes=writes
    )
    out = graph._build.out
    children[0].done = True

    assert memory_graph_service.start_due_build(_closed(env, name)) is False
    assert graph._build is None and graph._failed_at > 0
    assert not out.exists()
    assert any(f"exited {rc}" in r.getMessage() for r in caplog.records)
    # The retry delay runs from the failure: a read 59 s later starts no build,
    # a read 61 s later does.
    failed_at = graph._failed_at
    for after, builds in ((59, 1), (61, 2)):
        clock = types.SimpleNamespace(monotonic=lambda after=after: failed_at + after)
        monkeypatch.setattr(memory_graph_service, "time", clock)
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_READY
        assert len(started) == builds


@pytest.mark.asyncio
async def test_a_build_left_for_the_next_read_costs_no_admission_call_per_pass(env, monkeypatch):
    name = "member-alice"
    children, _started, graph = await _build_running_after_a_read(
        env, monkeypatch, name, _closed(env, name), rc=0
    )
    children[0].done = True
    checks: list[str] = []

    def admitted(store):
        checks.append(store)
        return True

    for _ in range(2):
        assert memory_graph_service.start_due_build(_closed(env, name), admitted=admitted) is False
    assert checks == [] and graph._build is not None
    # The next read adopts it.
    await _get(env, api.api_memory_graph_overview, name)
    assert graph._build is None
    assert memory_graph_service.gl.FORGET_CLEARS_NAMES in graph.sidecar.meta()


@pytest.mark.asyncio
async def test_the_pass_adopts_an_open_stores_build_after_a_read_reconciled_it(env, monkeypatch):
    name = "member-alice"
    children, _started, graph = await _build_running_after_a_read(
        env, monkeypatch, name, _stores(env, name), rc=0
    )
    children[0].done = True

    assert memory_graph_service.start_due_build(_stores(env, name)) is False
    assert graph._build is None
    assert memory_graph_service.gl.FORGET_CLEARS_NAMES in graph.sidecar.meta()


@pytest.mark.asyncio
async def test_a_store_whose_database_appears_later_is_built_by_a_later_pass(env, monkeypatch):
    alice = _db(env, "member-alice")
    _seed(_tier(env, "member-alice"), 30)
    late = alice.parent.parent / "member-late" / "memory.db"
    late.parent.mkdir()
    started = _spawned(monkeypatch)
    checks: list[str] = []

    def admitted(store):
        checks.append(store)
        return True

    entry = [("member-late", late)]
    assert memory_graph_service.start_due_build(entry, admitted=admitted) is False
    assert checks == [] and os.path.realpath(late) not in memory_graph_service._GRAPHS

    src = sqlite3.connect(alice)
    dst = sqlite3.connect(late)
    src.backup(dst)
    src.close()
    dst.close()
    assert memory_graph_service.start_due_build(entry, admitted=admitted) is True
    assert started == [late]


class _SeenOnce:
    """A child seen running at its first poll and exited 0 at every later one."""

    def __init__(self):
        self.polls = 0

    def poll(self):
        self.polls += 1
        return None if self.polls == 1 else 0

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


@pytest.mark.asyncio
async def test_a_child_that_exits_between_two_looks_is_not_adopted_without_a_tier(env, monkeypatch):
    name = "member-alice"
    _children, _started, graph = await _build_running_after_a_read(
        env, monkeypatch, name, _closed(env, name), rc=0
    )
    graph._build.proc = _SeenOnce()

    # One lock hold, held by path: the child is still running at the one look.
    assert graph.finish_if_exited(None, datetime.now(tz=timezone.utc)) is False
    assert graph._build is not None and graph._build.proc.polls == 1
    # A later hold by path sees it exited 0 and holds it for the read.
    assert graph.finish_if_exited(None, datetime.now(tz=timezone.utc)) is False
    assert graph._build is not None
    # The next read reconciles it and adopts it.
    await _get(env, api.api_memory_graph_overview, name)
    assert graph._build is None
    assert memory_graph_service.gl.FORGET_CLEARS_NAMES in graph.sidecar.meta()


@pytest.mark.asyncio
@requires_symlinks
@pytest.mark.parametrize("over", [True, False], ids=["over", "at"])
async def test_a_database_link_counts_the_wal_beside_its_target(env, monkeypatch, tmp_path, over):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    db = _db(env, name)
    link = tmp_path / "elsewhere" / "memory.db"
    link.parent.mkdir()
    link.symlink_to(db)
    wal_bytes = _wal(env, name).stat().st_size
    assert wal_bytes > 0
    # Equal write times keep the listed alias first, whichever spelling is stamped.
    _set_times(db, 1)
    _set_times(_wal(env, name), 1)
    total = db.stat().st_size + wal_bytes
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_MAX_BYTES", total - int(over))
    started = _spawned(monkeypatch)

    assert memory_graph_service.start_due_build([("via-link", link), (name, db)]) is (not over)
    assert started == ([] if over else [link])


@pytest.mark.asyncio
async def test_opening_a_store_during_a_background_build_of_it_or_another_store_not_open(
    env, monkeypatch
):
    for name in ("member-alice", "member-bob"):
        _seed(_tier(env, name), 30)
    _written_at(env, "member-alice", 2)
    _written_at(env, "member-bob", 1)
    started = _spawned(monkeypatch)
    stores = _closed(env, "member-alice", "member-bob")
    assert memory_graph_service.start_due_build(stores) is True
    assert started == [_db(env, "member-alice")]

    # Alice's open waits for the background build of her store.
    body = await _get(env, api.api_memory_graph_overview, "member-alice")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, "member-alice")]
    # Bob's open is not queued behind it: his build starts at once.
    body = await _get(env, api.api_memory_graph_overview, "member-bob")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, "member-alice"), _db(env, "member-bob")]


@pytest.mark.asyncio
async def test_a_store_not_open_is_adopted_without_a_reconcile_and_its_first_read_reconciles(
    env, monkeypatch
):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    built = await _built_copy(env, name, 1.0)
    _spawned(monkeypatch, _finished_from(built))
    widths: list[str] = []
    real_width = memory_graph_service.StoreGraph._store_width
    monkeypatch.setattr(
        memory_graph_service.StoreGraph,
        "_store_width",
        lambda self: widths.append(self.name) or real_width(self),
    )
    stores = _closed(env, name)
    graph = memory_graph_service.graph_for(_db(env, name))

    assert memory_graph_service.start_due_build(stores) is True
    # Written while the child ran, after the rows it read.
    assert tier.set_semantic("user.late", "written during the build", 0.9, "user_explicit") is None
    # The next pass adopts the file with no open store to reconcile with.
    assert memory_graph_service.start_due_build(stores) is False
    assert graph._build is None and graph.sidecar.meta() is not None
    assert "user.late" not in graph.sidecar.fingerprints()
    # The probe of a store not open never scans it for its vector width.
    assert widths == []

    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_READY
    assert "user.late" in graph.sidecar.fingerprints()


@pytest.mark.asyncio
async def test_the_pass_starts_at_most_its_cap_and_leaves_the_rest_to_their_first_open(
    env, monkeypatch
):
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_CAP", 2)
    for i, name in enumerate(("default", "member-alice", "member-bob")):
        _seed(_tier(env, name), 30)
        _written_at(env, name, 3 - i)
    started = _spawned(monkeypatch)
    stores = _stores(env, "default") + _closed(env, "member-alice", "member-bob")

    for _ in range(4):
        memory_graph_service.start_due_build(stores)
        for graph in list(memory_graph_service._GRAPHS.values()):
            if graph._build is not None:
                graph._build.proc.kill()
    assert started == [_db(env, "default"), _db(env, "member-alice")]
    body = await _get(env, api.api_memory_graph_overview, "member-bob")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started[-1] == _db(env, "member-bob")


@pytest.mark.asyncio
async def test_a_store_over_the_size_cap_is_left_to_its_first_open(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch)
    size = _db(env, name).stat().st_size
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_MAX_BYTES", size - 1)

    assert memory_graph_service.start_due_build(_closed(env, name)) is False
    assert started == []
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, name)]
