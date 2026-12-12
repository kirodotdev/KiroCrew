"""The overview's ``building`` answer and the build's status file, through the route.

The status file is written only by the build child tied to the gateway
(:func:`kiro_crew.memory_graph_files.child_tied_to_gateway`): each test here
says which mode it runs, since the plain child writes none.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from test_memory_graph_layout_api import (
    EVERYWHERE,
    _built_copy,
    _db,
    _finished_from,
    _get,
    _HeldBuild,
    _seed,
    _spawned,
    _tied,
    _tier,
)

from kiro_crew import memory_graph_progress as gp
from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")


def _building(state: dict) -> dict:
    """The building answer for a usable status *state*."""
    return {"status": "building", "progress": gp.share(state), **state}


@pytest.mark.asyncio
async def test_the_building_overview_carries_what_the_build_status_says(env, monkeypatch):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    _spawned(monkeypatch)

    # The first poll, before the child wrote anything: status alone.
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph._build is not None
    status = gp.progress_path(graph._build.out)
    # A file cut off or foreign is no progress, never an error.
    status.write_bytes(b'{"phase": "titles", "rows": 3')
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    # A clock a second further on at each look, so every share is written.
    seconds = iter(range(1_000))
    progress = gp.BuildProgress(status, clock=lambda: float(next(seconds)))
    progress.phase(gp.PHASE_TITLES, total=30, rows=30)
    progress.advance(12)

    body = await _get(env, api.api_memory_graph_overview, name)
    # The whole build's share, and beside it what the status file says: numbers
    # and the phase id only.
    titles = {"phase": "titles", "rows": 30, "done": 12, "total": 30}
    share = gp.share(titles)
    assert share is not None and 0 < share < 1
    assert body == {"status": "building", "progress": share, **titles}
    progress.phase(gp.PHASE_GROUP)
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body == _building({"phase": "group", "rows": 30})

    # A poll that finds no usable file answers none; the page keeps its largest.
    status.write_bytes(b'{"phase": "titles", "rows": 3')
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    status.unlink()
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    # The other routes' building answers stay as they were.
    gp.BuildProgress(status).phase(gp.PHASE_GROUP, rows=30)
    body = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert body == {"status": "building", "nodes": [], "cursor": None}


@pytest.mark.asyncio
async def test_the_plain_child_s_build_answers_with_no_progress(env, monkeypatch):
    # Untied: the plain child writes no status file, so the bar sweeps.
    _tied(monkeypatch, False)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    _spawned(monkeypatch)

    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph._build is not None
    assert not gp.progress_path(graph._build.out).exists()
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}


@pytest.mark.asyncio
async def test_the_build_status_goes_with_the_build_on_failure_and_on_stop(env, monkeypatch):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    _spawned(monkeypatch)
    await _get(env, api.api_memory_graph_overview, name)
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph._build is not None
    failed = gp.progress_path(graph._build.out)
    gp.BuildProgress(failed).phase(gp.PHASE_GROUP, rows=30)
    # A stage a killed child left between its write and its rename.
    stage = gp.staging_path(failed)
    stage.write_bytes(b"{}")
    assert (await _get(env, api.api_memory_graph_overview, name))["progress"] == gp.share(
        {"phase": "group", "rows": 30}
    )

    graph._build.proc.kill()
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "failed"}
    assert graph._build is None
    assert not failed.exists() and not stage.exists()

    # The retry gap off, so the next read starts a build at once; nothing waits on it.
    monkeypatch.setattr(memory_graph_service, "BUILD_RETRY_SECS", -1.0)  # flake-ok: not a wait
    # The new attempt has written nothing: the failed one's last progress is not its own.
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    assert graph._build is not None
    stopped = gp.progress_path(graph._build.out)
    gp.BuildProgress(stopped).phase(gp.PHASE_GROUP, rows=30)
    memory_graph_service.forget_graphs()
    assert not stopped.exists()


@pytest.mark.asyncio
async def test_a_failed_first_build_answers_failed_until_the_next_one_starts(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch)
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    graph = memory_graph_service.graph_for(_db(env, name))
    graph._build.proc.kill()

    # No layout file and no build running: every route says the build failed,
    # through the retry wait, instead of "building" for a build that is not there.
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "failed"}
    assert await _get(env, api.api_memory_graph_overview, name, poll="1") == {"status": "failed"}
    body = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert body["status"] == "failed"
    assert graph.refresh(_tier(env, name)) == memory_graph_service.STATUS_FAILED
    assert len(started) == 1

    # Retry (a forced read) starts the next build at once, inside the retry wait.
    body = await _get(env, api.api_memory_graph_overview, name, reconcile="1")
    assert body == {"status": "building"}
    assert len(started) == 2 and graph._build is not None


@pytest.mark.asyncio
async def test_the_build_status_goes_when_the_build_is_adopted(env, monkeypatch):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    built = await _built_copy(env, name, 1.0)
    statuses: list[Path] = []

    def finished(db_path, out):
        statuses.append(gp.progress_path(out))
        gp.BuildProgress(statuses[-1]).phase(gp.PHASE_TITLES, total=30, rows=30)
        return _finished_from(built)(db_path, out)

    _spawned(monkeypatch, finished)

    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph.refresh(_tier(env, name)) == memory_graph_service.STATUS_BUILDING
    assert statuses and statuses[0].exists()
    assert graph.refresh(_tier(env, name)) == memory_graph_service.STATUS_READY
    assert not statuses[0].exists()


@pytest.mark.asyncio
async def test_a_leftover_attempts_progress_is_never_read_as_the_current_builds(env, monkeypatch):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    outs: list[Path] = []

    def held(_db, out):
        outs.append(Path(out))
        return _HeldBuild()

    _spawned(monkeypatch, held)
    db = _db(env, name)
    assert memory_graph_service.graph_for(db).refresh(_tier(env, name)) == "building"
    # An in-place restart forgets the first child, which runs on.
    with memory_graph_service._GRAPHS_LOCK:
        memory_graph_service._GRAPHS.clear()
    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    assert len(outs) == 2 and outs[0] != outs[1]
    # The leftover child writes its progress late, to its own attempt's name.
    gp.BuildProgress(gp.progress_path(outs[0])).phase(gp.PHASE_TITLES, total=30, rows=30)

    assert await _get(env, api.api_memory_graph_overview, name) == {"status": "building"}
    gp.BuildProgress(gp.progress_path(outs[1])).phase(gp.PHASE_GROUP, rows=30)
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body == _building({"phase": "group", "rows": 30})
