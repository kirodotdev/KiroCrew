"""Retrying a failed follow-up sends its task again as a follow-up of its conversation."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import subagent_continuable_helpers
from subagent_continuable_helpers import _manager, _mock_sessions

from kiro_crew.testing.wait import await_until

# ``SubagentManager.spawn`` refuses while the host looks short of memory, which is
# the runner's state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers


@pytest.mark.asyncio
@pytest.mark.parametrize("ran_in", ["own-run-dir", "project"])
async def test_a_failed_follow_up_is_retried_as_a_follow_up_of_its_conversation(tmp_path, ran_in):
    """No allowed root holds the workspace. The first run named no cwd and left its run
    directory on disk (or worked in a project under an allowed root); its follow-up
    failed; Retry starts the follow-up's task on the same conversation, in the
    directory the follow-up ran in."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.loader_locations import workspace_root
    from kiro_crew.dashboard.handlers.messaging import api_spawn_retry

    allowed = tmp_path / "allowed"
    allowed.mkdir()

    def narrow_roots():
        cfg = KiroCrewConfig.load()
        cfg.agent.subagent_cwd_allowed_roots = [str(allowed)]
        cfg.save()
        return workspace_root()

    root = await asyncio.to_thread(narrow_roots)
    sessions = _mock_sessions()
    sessions._pool_cwd = str(allowed)
    provider = sessions.get_or_create.return_value[0]
    manager = _manager(sessions)
    manager._spawn_stagger_secs = 0
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        first = manager.spawn("first task", keep=True, task_kind="coding")
        assert first is not None and not first.error
        ran_dir = root / f"subagent_{first.id}" if ran_in == "own-run-dir" else allowed / "proj"
        ran_dir.mkdir()
        provider.cwd = str(ran_dir)
        await await_until(manager._tasks[first.id], what="the first run finishing")
        sessions.get_or_create.return_value = (provider, True, True)
        cwd = await asyncio.to_thread(manager.recorded_cwd, first.id)
        follow_up = manager.continue_conversation(first.id, "next task", cwd=cwd)
        assert follow_up is not None and not follow_up.error
        await await_until(manager._tasks[follow_up.id], what="the follow-up finishing")
        # It ended at its turn limit, which has nothing to do with where it ran.
        follow_up.error = "turn_limit:3"
        assert follow_up.outcome == "failed"

        request = MagicMock()
        request.app = {"state": SimpleNamespace(subagents=manager)}
        request.headers = {}
        request.match_info = {"agent_id": follow_up.id}
        resp = await api_spawn_retry(request)
        body = json.loads(resp.text)
        assert resp.status == 200, body
        retried = manager.get(body["id"])
        assert retried is not None
        assert retried.conversation_key == f"subagent:{first.id}"
        assert retried.task == "next task"
        assert retried.cwd == os.path.realpath(ran_dir)
        # The kind of work goes with the run through the follow-up and its retry.
        assert (follow_up.task_kind, retried.task_kind) == ("coding", "coding")
        await await_until(manager._tasks[retried.id], what="the retry finishing")
        assert not retried.error
        assert sessions.get_or_create.await_args.kwargs["cwd"] == os.path.realpath(ran_dir)
        assert follow_up._retried_as == retried.id
