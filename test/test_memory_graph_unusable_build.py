"""A build child that exits 0 with a file this gateway cannot read is a failed build.

The child imports the layout code from disk when it starts, so after ``kirocrew
update`` (which never restarts a running gateway) it runs the new package's
code beside a gateway still running the old one. When the update moved
``LAYOUT_VERSION``, the child's file reads as stale to this gateway
(``LayoutSidecar.meta`` is None). Such a file must not be adopted: it would
replace a layout that serves, and with no usable file the tab would say
``building`` while each read starts one more full build. As a failed build it
is tried again once per ``BUILD_RETRY_SECS``, never once per read.

The child is a stand-in that writes a real layout in this process, marked with
the next layout version, and has exited 0: no process, no clock (the layout that
serves is built by the same stand-in at this version). A retry period passing is
the failure's time moved back by ``BUILD_RETRY_SECS``.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from test_memory_graph_layout_api import _closed, _db, _get, _ready, _seed, _tier

from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

NAME = "member-alice"


class _Exited:
    """A build child that has exited 0."""

    stdin = None

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def _in_process_child(monkeypatch, newer: bool = True) -> list[Path]:
    """Every build the service starts writes what this package's child writes, or,
    with *newer*, what a newer package's child writes."""
    started: list[Path] = []
    gl = memory_graph_service.gl

    def spawn(db_path, out):
        started.append(Path(out))
        gl.build_sidecar(Path(db_path), Path(out))
        gl.file_build_seconds(Path(out), 0.5)
        db = sqlite3.connect(out)
        try:
            db.execute(
                "UPDATE meta SET value = ? WHERE key = 'version'",
                (json.dumps(gl.LAYOUT_VERSION + 1 if newer else gl.LAYOUT_VERSION),),
            )
            db.commit()
        finally:
            db.close()
        return _Exited()

    monkeypatch.setattr(gl, "spawn_rebuild", spawn)
    return started


async def _statuses(env, reads: int, **query) -> list[str]:
    return [
        (await _get(env, api.api_memory_graph_overview, NAME, **query))["status"]
        for _ in range(reads)
    ]


def _retry_period_passes(graph) -> None:
    graph._failed_at -= memory_graph_service.BUILD_RETRY_SECS


@pytest.mark.asyncio
async def test_a_first_build_this_gateway_cannot_read_is_failed_not_restarted(env, monkeypatch):
    _seed(_tier(env, NAME), 30)
    started = _in_process_child(monkeypatch)
    graph = memory_graph_service.graph_for(_db(env, NAME))

    statuses = await _statuses(env, 4, poll="1")

    # One build, read as failed: the tab offers Retry instead of a bar that never ends.
    assert len(started) == 1, f"builds started over 4 reads: {len(started)}; statuses {statuses}"
    assert statuses[-1] == memory_graph_service.STATUS_FAILED, statuses
    assert not graph.sidecar.path.exists()
    assert not started[-1].exists()

    _retry_period_passes(graph)
    statuses = await _statuses(env, 4, poll="1")

    assert len(started) == 2, f"builds started after one retry period: {len(started)}"
    assert statuses[-1] == memory_graph_service.STATUS_FAILED, statuses


@pytest.mark.asyncio
async def test_a_rebuild_this_gateway_cannot_read_keeps_the_layout_that_serves(env, monkeypatch):
    tier = _tier(env, NAME)
    _seed(tier, 30)
    _in_process_child(monkeypatch, newer=False)
    await _ready(env, NAME)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    # A rebuild falls due (drift), and its child runs the newer package.
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    started = _in_process_child(monkeypatch)
    assert (
        tier.set_semantic("user.late", "a row that makes the rebuild due", 0.9, "user_explicit")
        is None
    )

    statuses = await _statuses(env, 4)

    assert len(started) == 1, f"builds started over 4 reads: {len(started)}; statuses {statuses}"
    assert statuses == [memory_graph_service.STATUS_READY] * 4, statuses
    assert graph.sidecar.meta() is not None
    assert graph._build is None and graph._failed_at
    assert not started[-1].exists()

    _retry_period_passes(graph)
    statuses = await _statuses(env, 4)

    assert len(started) == 2, f"builds started after one retry period: {len(started)}"
    assert statuses == [memory_graph_service.STATUS_READY] * 4, statuses
    assert graph.sidecar.meta() is not None


@pytest.mark.asyncio
async def test_a_background_build_this_gateway_cannot_read_is_failed_at_once(env, monkeypatch):
    _seed(_tier(env, NAME), 30)
    started = _in_process_child(monkeypatch)
    closed = _closed(env, NAME)

    # The background pass starts the build of a store it holds by path, then finishes it.
    assert memory_graph_service.start_due_build(closed) is True
    memory_graph_service.start_due_build(closed)

    statuses = await _statuses(env, 3, poll="1")

    assert len(started) == 1, f"builds started over 3 reads: {len(started)}; statuses {statuses}"
    assert statuses == [memory_graph_service.STATUS_FAILED] * 3, statuses
    assert not memory_graph_service.graph_for(_db(env, NAME)).sidecar.path.exists()
    assert not started[-1].exists()
