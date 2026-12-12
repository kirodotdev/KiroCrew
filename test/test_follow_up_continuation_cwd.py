"""A ``spawn_steer(mode="follow_up")`` continuation starts in the folder its run ran in.

The follow-up watcher dispatches queued messages as a continuation of the run's
conversation. The ``spawn_continue`` route, the app SDK and the restart resume all
pass ``continue_conversation_async`` the run's ``recorded_cwd``, because an empty
cwd resolves to the pool project. The follow-up must pass it too.

Drives the real ``spawn``, ``follow_up_run``, watcher and continuation path; only the
session manager and provider are doubled. It reads the ``cwd`` each session was
started with.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import patch

import pytest
import subagent_continuable_helpers
from subagent_continuable_helpers import _manager, _mock_sessions, _stop_reason

from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")
_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers


async def _allow(root):
    from kiro_crew.config.loader import KiroCrewConfig

    def write():
        cfg = KiroCrewConfig.load()
        cfg.agent.subagent_cwd_allowed_roots = [str(root)]
        cfg.save()

    await asyncio.to_thread(write)


@pytest.mark.asyncio
async def test_follow_up_starts_where_the_run_ran(tmp_path):
    pool = tmp_path / "pool"
    project = tmp_path / "project"
    pool.mkdir()
    project.mkdir()
    await _allow(tmp_path)
    sessions = _mock_sessions()
    sessions._pool_cwd = str(pool)
    provider = sessions.get_or_create.return_value[0]
    provider.cwd = str(project)
    manager = _manager(sessions)
    manager._spawn_stagger_secs = 0
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        run = manager.spawn("write the parser", keep=True, cwd=str(project))
        assert run is not None and not run.error, _stop_reason(run)
        ok, detail = await manager.follow_up_run(run.id, "also add a test for it")
        assert (ok, detail) == (True, "queued")
        watcher = manager._followup_watchers[run.id]
        await await_until(manager._tasks[run.id], what="the run finished")
        sessions.get_or_create.return_value = (provider, True, True)
        await await_until(watcher, what="the follow-up was dispatched")
        follow = next((a for a in manager._agents.values() if a.id != run.id), None)
        assert follow is not None, "no continuation was dispatched"
        task = manager._tasks.get(follow.id)
        if task is not None:
            await await_until(asyncio.gather(task, return_exceptions=True), what="follow-up ended")
    assert not follow.error, _stop_reason(follow)
    started_in = [c.kwargs.get("cwd") for c in sessions.get_or_create.await_args_list]
    assert started_in == [os.path.realpath(project)] * 2, started_in
