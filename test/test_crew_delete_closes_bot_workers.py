"""Deleting a Bot closes the workers its open thread manages.

Closing a Bot's thread tab closes the line of workers it manages
(``test_conductor_close_closes_workers.py``). Deleting the Bot closes the same
workers with the same managed close, so none keeps its own session and turn for
a Bot that is gone. The thread slot itself stays for a same-name adopt to retire,
and a slug another live crew still derives keeps its workers. The workers close
before the worktree sweep, so the Bot's shared worktree is not kept for one of
them (a worker's close never removes it, and nothing else would once the Bot is
gone), unless its close cleanup still holds the worker's key at the bound or a
start still runs there. A start on a closed worker that asks for the worker's key
only after the sweep read which workers are live is refused, so none runs in a
worktree the sweep removes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from chat_test_helpers import _make_state
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _init,
    git_here_fixture,
    repo_fixture,
)

from kiro_crew import crew_mode
from kiro_crew import crewmate_worktree as cw
from kiro_crew.agent_discovery import AgentInfo
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import crewmate_worktree_scope as scope
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_managers
from kiro_crew.dashboard.handlers import agents
from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_delete
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.session_map import SessionMap
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

THREAD = "member-mate"
WORKERS = ("w1", "w2", "w1-sub")
DELETE = "DELETE /api/agents/{name}"
PRUNE = "POST /api/agents/sync prune"


@pytest.fixture(autouse=True)
def _owner_and_quiet_close(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    session_managers.reset_cache()
    _floor_monkeypatch.setattr(handlers, "save_slot_off_loop", AsyncMock(return_value=True))
    _floor_monkeypatch.setattr(sc, "manager_chain_enabled", lambda: False)
    yield
    session_managers.reset_cache()


def _seed(**extra: KiroCrewAgentConfig) -> None:
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "mate": KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="mate"),
        **extra,
    }
    cfg.default_agent = "kirocrew"
    cfg.save()


def _crew(tmp_path, thread: str = THREAD):
    """A Bot thread, two workers it opened, a worker one of them opened, and a bystander."""
    state = _make_state(tmp_path)
    state.sessions._session_map = SessionMap()
    state.sessions.refresh_defaults = AsyncMock()
    state.crons = None
    slots = {thread: state.get_or_create_slot(thread, mode=crew_mode.MATE_SLOT_MODE)}
    slots |= {n: state.get_or_create_slot(n) for n in (*WORKERS, "other")}
    slots["w1"]._created_by = thread
    slots["w2"]._created_by = thread
    slots["w1-sub"]._created_by = "w1"
    return state


def _delete_request(name: str, state: object):
    request = MagicMock(spec=web.Request)
    request.method = "DELETE"
    request.match_info = {"name": name}
    request.app = {"state": state}
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("thread", [THREAD, f"{THREAD}.memory-earlier-store"])
async def test_deleting_a_bot_closes_the_workers_its_thread_manages(tmp_path, thread):
    _seed()
    state = _crew(tmp_path, thread)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert set(state._slots) == {thread, "other"}


@pytest.mark.asyncio
async def test_a_slug_another_live_crew_derives_keeps_its_workers(tmp_path):
    _seed(twin=KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="mate"))
    state = _crew(tmp_path)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert set(state._slots) == {THREAD, "other", *WORKERS}


@pytest.mark.asyncio
async def test_the_agent_sync_prune_closes_the_pruned_bots_workers(tmp_path):
    """``POST /api/agents/sync`` prunes a package Bot whose spec is gone: same close."""
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "mate": KiroCrewAgentConfig(kiro_agent="mate", source="package"),
    }
    cfg.default_agent = "kirocrew"
    cfg.save()
    state = _crew(tmp_path)
    request = MagicMock()
    request.get.return_value = "dashboard"
    request.app = {"state": state}
    installed = AgentInfo(
        name="kirocrew", filename="kirocrew.json", description="", model="auto", source="package"
    )

    with (
        patch.object(agents, "list_agents", return_value=[installed]),
        patch.object(agents, "_sel", return_value=MagicMock()),
    ):
        resp = await agents._do_agents_sync(request)

    assert resp.status == 200
    assert "mate" not in KiroCrewConfig.load().agents
    assert set(state._slots) == {THREAD, "other"}


async def _bot_with_open_worker(repo, tmp_path, monkeypatch, door):
    """A Bot whose thread manages one open worker, ``w2``, in the Bot's shared worktree."""
    import kiro_crew.config.loader as loader

    ws = str(tmp_path / "ws-mate")
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: ws)
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "mate": (
            KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="mate")
            if door == DELETE
            # A package Bot whose spec is gone: the sync prunes it.
            else KiroCrewAgentConfig(kiro_agent="mate", source="package")
        ),
    }
    cfg.default_agent = "kirocrew"
    cfg.save()
    shared = cw.ensure("mate", ws, os.path.join(repo, "docs"))
    assert os.path.isdir(shared.path)

    state = _make_state(tmp_path)
    state.sessions._session_map = SessionMap()
    state.sessions.refresh_defaults = AsyncMock()
    state.crons = None
    state.get_or_create_slot(THREAD, mode=crew_mode.MATE_SLOT_MODE)
    await _open_worker(state, "w2", shared.cwd, created_by=THREAD)
    return state, shared


async def _open_worker(state, key, project, *, created_by):
    """An open Bot worker whose transcript saved *project*, as its turns save it."""
    worker = state.get_or_create_slot(key)
    worker.agent = MATE_WORKER_AGENT
    worker._created_by = created_by
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        f"dashboard:{key}",
        {"project": project, "agent": MATE_WORKER_AGENT, "created_by": created_by},
    )
    return worker


async def _remove_bot(state, door):
    if door == DELETE:
        return await api_kirocrew_agent_delete(_delete_request("mate", state))
    request = MagicMock()
    request.get.return_value = "dashboard"
    request.app = {"state": state}
    installed = AgentInfo(
        name="kirocrew", filename="kirocrew.json", description="", model="auto", source="package"
    )
    with (
        patch.object(agents, "list_agents", return_value=[installed]),
        patch.object(agents, "_sel", return_value=MagicMock()),
    ):
        resp = await agents._do_agents_sync(request)
    assert "mate" not in KiroCrewConfig.load().agents
    return resp


async def _background_done(state):
    """Wait for the close cleanups the removal started, so nothing still running is counted."""
    while pending := [t for t in state._background_tasks if not t.done()]:
        cleanups = asyncio.gather(*pending, return_exceptions=True)
        await await_until(cleanups, what="the removal's close cleanups")


async def _project_of(state, key):
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, f"dashboard:{key}")
    return meta["project"]


@pytest.mark.asyncio
@pytest.mark.parametrize("door", [DELETE, PRUNE])
async def test_deleting_a_bot_removes_the_shared_worktree_its_closed_worker_ran_in(
    repo, tmp_path, monkeypatch, door
):
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, door)
    # As long as the test's own lost-run bound: only the cleanup's answer ends the wait.
    monkeypatch.setattr(agents, "_CLOSED_WORKER_CLEANUP_WAIT_SECS", FALLBACK_TIMEOUT_SECS)

    resp = await _remove_bot(state, door)

    assert resp.status == 200
    await _background_done(state)
    # The removal closed the worker itself...
    assert "w2" not in state._slots
    # ...so nothing is left that its shared worktree was kept for.
    assert not os.path.exists(shared.path), "the deleted Bot's shared worktree is left behind"
    # And the worker's saved project was moved to the checkout first, as for a closed worker.
    assert await _project_of(state, "w2") == os.path.join(os.path.realpath(repo), "docs")


def _held_look(monkeypatch):
    """Hold the close cleanup's look for a folder of its own until the test lets it answer."""
    looking, may_answer = threading.Event(), threading.Event()
    real = scope._worker_has_own_folder

    def held(*args):
        looking.set()
        assert may_answer.wait(FALLBACK_TIMEOUT_SECS)
        return real(*args)

    monkeypatch.setattr(scope, "_worker_has_own_folder", held)
    return looking, may_answer


@pytest.mark.asyncio
async def test_the_delete_waits_for_a_closed_workers_cleanup_before_its_worktree_step(
    repo, tmp_path, monkeypatch
):
    """The close cleanup holds the worker's key while it looks for a folder of its own.

    The worktree step counts a held key as a live worker, so the workers' close
    returns only once that cleanup has given the key up.
    """
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, DELETE)
    # As long as the test's own lost-run bound: only the cleanup's answer ends the wait.
    monkeypatch.setattr(agents, "_CLOSED_WORKER_CLEANUP_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    looking, may_answer = _held_look(monkeypatch)
    closed = asyncio.Event()
    real_close = agents._close_member_thread_workers

    async def noted_close(*args):
        workers = await real_close(*args)
        closed.set()
        return workers

    monkeypatch.setattr(agents, "_close_member_thread_workers", noted_close)
    delete = asyncio.create_task(_remove_bot(state, DELETE))
    try:
        await async_wait_until(looking.is_set, describe=lambda: "w2's cleanup never looked")
        returned_early = closed.is_set()
    finally:
        may_answer.set()
    resp = await await_until(delete, what="the delete")

    assert not returned_early, "the workers' close returned while w2's cleanup held its key"
    assert resp.status == 200 and "w2" not in state._slots
    await _background_done(state)
    assert not os.path.exists(shared.path), "the deleted Bot's shared worktree is left behind"


@pytest.mark.asyncio
async def test_a_cleanup_still_running_at_the_bound_leaves_the_worktree_kept(
    repo, tmp_path, monkeypatch, caplog
):
    """Past the bound the delete goes on as before the wait: the worktree step keeps the
    shared worktree for the worker still held, and one warning names that worker."""
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, DELETE)
    monkeypatch.setattr(agents, "_CLOSED_WORKER_CLEANUP_WAIT_SECS", 0)
    _looking, may_answer = _held_look(monkeypatch)
    try:
        with caplog.at_level(logging.WARNING, logger=agents.logger.name):
            resp = await await_until(
                asyncio.ensure_future(_remove_bot(state, DELETE)), what="delete"
            )
        assert resp.status == 200 and "w2" not in state._slots
        assert os.path.isdir(shared.path)
    finally:
        may_answer.set()
    await _background_done(state)
    held = [r for r in caplog.records if r.name == agents.logger.name and "worker w2" in r.message]
    assert len(held) == 1, [r.message for r in held]


@pytest.mark.asyncio
async def test_the_delete_does_not_wait_for_a_cleanup_while_a_start_runs_in_its_worktree(
    repo, tmp_path, monkeypatch
):
    """A side reply still running at the close keeps the worktree live anyway, so the
    worker's cleanup, which may wait for that reply, is not waited for."""
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, DELETE)
    # No bound: only leaving that worker out lets the delete answer.
    monkeypatch.setattr(agents, "_CLOSED_WORKER_CLEANUP_WAIT_SECS", None)
    reply_may_end = asyncio.Event()

    async def side_reply() -> None:
        assert await scope.settle_worker_project(state, state._slots["w2"])
        await reply_may_end.wait()

    reply = asyncio.create_task(side_reply())
    _looking, may_answer = _held_look(monkeypatch)
    try:
        await async_wait_until(lambda: "w2" in getattr(state, "_worker_starts", {}))
        resp = await await_until(asyncio.ensure_future(_remove_bot(state, DELETE)), what="delete")
        assert resp.status == 200 and "w2" not in state._slots
        assert os.path.isdir(shared.path)
    finally:
        may_answer.set()
        reply_may_end.set()
    await await_until(reply, what="the side reply")
    await _background_done(state)


@pytest.mark.asyncio
async def test_a_late_start_on_a_closed_worker_is_refused_while_its_worktree_is_removed(
    repo, tmp_path, monkeypatch
):
    """A side reply, thread reply or eager spawn on a worker the delete closed that asks for
    the worker's key only after the worktree step read which workers are live is refused,
    so it never runs in the shared worktree that step removes."""
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, DELETE)
    monkeypatch.setattr(agents, "_CLOSED_WORKER_CLEANUP_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    closed_slot = state._slots["w2"]
    closed_slot.project = shared.cwd
    read_live = asyncio.Event()
    real_live = scope.live_worker_keys

    def noted_live(arg):
        live = real_live(arg)
        read_live.set()
        return live

    removing, may_remove = threading.Event(), threading.Event()
    real_remove = scope.remove_for_deleted_bot

    def held_remove(*args, **kwargs):
        removing.set()
        assert may_remove.wait(FALLBACK_TIMEOUT_SECS)
        return real_remove(*args, **kwargs)

    monkeypatch.setattr(scope, "live_worker_keys", noted_live)
    monkeypatch.setattr(scope, "remove_for_deleted_bot", held_remove)

    async def late_start() -> bool:
        await read_live.wait()
        return await scope.settle_worker_project(state, closed_slot)

    start = asyncio.create_task(late_start())
    delete = asyncio.create_task(_remove_bot(state, DELETE))
    try:
        await async_wait_until(removing.is_set, describe=lambda: "the worktree step never ran")
        settled = await await_until(start, what="the late start")
    finally:
        may_remove.set()
    resp = await await_until(delete, what="the delete")

    assert not settled, "a start that asked after the live read was let into the worktree"
    assert resp.status == 200
    await _background_done(state)
    assert not os.path.exists(shared.path), "the deleted Bot's shared worktree is left behind"
    assert "w2" not in state._worker_key_holders, "a place in w2's line was never given up"


@pytest.mark.asyncio
async def test_a_start_behind_a_cleanup_held_at_the_bound_is_refused_once_the_key_frees(
    repo, tmp_path, monkeypatch
):
    """The delete takes the held worker's key after the cleanup, so a start asking after the
    delete is refused once the cleanup ends, and the worktree kept for the cleanup stays."""
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, DELETE)
    closed_slot = state._slots["w2"]
    monkeypatch.setattr(agents, "_CLOSED_WORKER_CLEANUP_WAIT_SECS", 0)
    _looking, may_answer = _held_look(monkeypatch)
    try:
        resp = await await_until(asyncio.ensure_future(_remove_bot(state, DELETE)), what="delete")
        start = asyncio.ensure_future(scope.settle_worker_project(state, closed_slot))
    finally:
        may_answer.set()

    assert resp.status == 200 and os.path.isdir(shared.path)
    assert not await await_until(start, what="the start behind the held cleanup")
    await _background_done(state)
    assert "w2" not in state._worker_key_holders, "a place in w2's line was never given up"


@pytest.mark.asyncio
async def test_a_worker_the_delete_does_not_close_keeps_the_shared_worktree(
    repo, tmp_path, monkeypatch
):
    """A worker no thread of the Bot manages stays open, and so does the worktree it uses."""
    state, shared = await _bot_with_open_worker(repo, tmp_path, monkeypatch, DELETE)
    await _open_worker(state, "w3", shared.cwd, created_by="")

    resp = await _remove_bot(state, DELETE)

    assert resp.status == 200
    await _background_done(state)
    assert "w2" not in state._slots and "w3" in state._slots
    assert os.path.isdir(shared.path)
    assert await _project_of(state, "w3") == shared.cwd
