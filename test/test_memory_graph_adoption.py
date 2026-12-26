"""A finished memory graph build is reconciled with its store before it is served.

``StoreGraph._finish_build`` with an open store: what a graph read that runs outside
the store's lock sees while another request adopts a build, and what a reconcile that
fails before the adoption leaves. Helpers and the ``env`` fixture are the layout API
tests' own.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from test_memory_graph_layout_api import (
    _build_here,
    _built_copy,
    _db,
    _finished_from,
    _get,
    _seed,
    _spawned,
    _tier,
)

from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api
from kiro_crew.testing.wait import async_wait_until, default_timeout

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")


@pytest.mark.asyncio
async def test_a_read_while_a_build_is_adopted_never_gets_its_unreconciled_rows(env, monkeypatch):
    """A memory forgotten while the build child ran never reaches a reply: a read
    that runs outside the lock while another request adopts the build gets the
    build's rows already reconciled with the store."""
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    built = await _built_copy(env, name, 1.25)
    tier.delete_semantic("user.n0", "user_explicit")
    _spawned(monkeypatch, _finished_from(built))
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    graph = memory_graph_service.graph_for(_db(env, name))
    published, go = threading.Event(), threading.Event()
    adopt = memory_graph_service.LayoutSidecar.adopt

    def adopt_then_hold(sidecar, built_file):
        adopt(sidecar, built_file)
        published.set()
        assert go.wait(default_timeout())

    monkeypatch.setattr(memory_graph_service.LayoutSidecar, "adopt", adopt_then_hold)
    adopting = asyncio.create_task(_get(env, api.api_memory_graph_overview, name))
    try:
        await async_wait_until(published.is_set, describe=lambda: "the build was never adopted")
        reply = await asyncio.to_thread(
            api._read_at_one_layout,
            graph,
            lambda: {"ids": sorted(graph.sidecar.ids_in_box((-1e9, -1e9, 1e9, 1e9)))},
        )
    finally:
        go.set()
        body = await adopting

    assert body["status"] == memory_graph_service.STATUS_READY
    assert reply["ids"] == sorted(f"user.n{i}" for i in range(1, 30))
    assert reply["layout"] == graph.sidecar.revision()


@pytest.mark.asyncio
async def test_a_reconcile_that_fails_before_adoption_leaves_the_build_for_the_next_read(
    env, monkeypatch
):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch, _finished_from(await _built_copy(env, name, 1.25)))
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    graph = memory_graph_service.graph_for(_db(env, name))
    real = graph._reconcile
    failures = [OSError("disk full")]

    def reconcile(*args):
        if failures:
            raise failures.pop()
        real(*args)

    monkeypatch.setattr(graph, "_reconcile", reconcile)
    response = await api.api_memory_graph_overview(request(env, query={"store": name}, owner=True))
    assert response.status == 503
    # The unreconciled build was never renamed in.
    assert not graph.sidecar.path.exists()

    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_READY
    assert len(started) == 1


def _held_rebuild(env, monkeypatch, name, built):
    """Store *name* served from its own layout, a finished rebuild of it waiting,
    and the reconcile of that rebuild held until the returned *go* is set."""
    _build_here(env, name)
    graph = memory_graph_service.graph_for(_db(env, name))
    _spawned(monkeypatch, _finished_from(built))
    with graph._lock:
        assert graph._start_build()
    real = graph._reconcile
    entered, go = threading.Event(), threading.Event()

    def held(tier, now, layout=None):
        if layout is not None and layout.path != graph.sidecar.path:
            entered.set()
            assert go.wait(default_timeout())
        return real(tier, now, layout)

    monkeypatch.setattr(graph, "_reconcile", held)
    return graph, entered, go


def _answered_in_time(call) -> list:
    """*call*'s answer, run on a thread that is waited on for a bounded time."""
    answer: list = []
    thread = threading.Thread(target=lambda: answer.append(call()), daemon=True)
    thread.start()
    thread.join(default_timeout())
    return answer


@pytest.mark.asyncio
async def test_a_request_is_answered_while_a_rebuild_is_reconciled(env, monkeypatch):
    """The pass reconciles a finished rebuild with the store's lock let go: a
    request answers from the served file meanwhile, nobody else finishes that
    build, and the build is adopted once its reconcile ends."""
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    built = await _built_copy(env, name, 1.25)
    built_at = memory_graph_service.LayoutSidecar(built).meta()["built_at"]
    graph, entered, go = _held_rebuild(env, monkeypatch, name, built)
    served = graph.sidecar.revision()
    passing = threading.Thread(target=graph.refresh, args=(tier,), daemon=True)
    passing.start()
    try:
        assert entered.wait(default_timeout())
        assert _answered_in_time(lambda: graph.serve(tier, ask=False)) == [
            memory_graph_service.STATUS_READY
        ]
        assert graph.sidecar.revision() == served
        with graph._lock:
            assert graph._finish_build(tier, datetime.now(tz=timezone.utc)) is False
    finally:
        go.set()
        passing.join(default_timeout())
    assert not passing.is_alive()
    assert graph._build is None
    assert graph.sidecar.meta()["built_at"] == built_at


@pytest.mark.asyncio
async def test_a_rebuild_taken_away_during_its_reconcile_is_not_adopted(env, monkeypatch):
    """The build changed while its reconcile ran (``stop`` takes ``_build`` this
    way): the pass takes the lock again, finds another build, and adopts nothing."""
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    built = await _built_copy(env, name, 1.25)
    graph, entered, go = _held_rebuild(env, monkeypatch, name, built)
    served = graph.sidecar.meta()["built_at"]
    passing = threading.Thread(target=graph.refresh, args=(tier,), daemon=True)
    passing.start()
    try:
        assert entered.wait(default_timeout())
        with graph._lock:
            graph._build = None
    finally:
        go.set()
        passing.join(default_timeout())
    assert not passing.is_alive()
    assert graph.sidecar.meta()["built_at"] == served
