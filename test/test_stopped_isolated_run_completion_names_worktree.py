# SPDX-License-Identifier: Apache-2.0
"""A stopped or reaped isolated run's completion still names its worktree and commits.

``spawn_run(isolate="worktree")`` runs a worker in a git worktree of its own, and the
completion event its parent reads ends with the worktree line (where the worktree
is, and its commits) "whatever its outcome: a failed run may have committed too"
(``_compose_subagent_completion``, ``delivery.completion_notes``). The line is read
in the run's own ``finally`` (``run_lifecycle.py``). A Stop, a parent end or a
deadline reap goes through ``_force_reap``, which publishes the report itself: the
test drives a real manager and a real worktree, stops a run that has committed,
and reads what the parent's ``_on_done`` received.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
import subagent_continuable_helpers
from crewmate_worktree_helpers import _commit_in, _init, git_here_fixture  # noqa: F401 - fixtures

from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers
continuation_runtime = subagent_continuable_helpers.continuation_runtime


@pytest.fixture
def world(continuation_runtime, git_here):  # noqa: F811
    from pathlib import Path

    repo = _init(Path(continuation_runtime.project) / "tasklog")
    continuation_runtime.repo = repo
    return continuation_runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["user-stop", "deadline-reap"])
async def test_a_stopped_isolated_run_names_its_worktree_and_commit(world, ending):
    from kiro_crew.slack.gateway import _compose_subagent_completion

    sessions, manager = world.new_manager()
    received: list[str] = []
    reported = asyncio.Event()

    async def on_done(info) -> None:
        # What the parent is told, composed at the moment it is told.
        received.append(_compose_subagent_completion(info, _flush_only=False).announce)
        reported.set()

    manager._on_done = on_done
    streaming = asyncio.Event()
    never = asyncio.Event()
    factory = sessions._provider_factory

    def blocking_factory(*args, **kwargs):
        provider = factory(*args, **kwargs)

        async def stream(message):
            # The worker commits in its worktree, says so, then keeps working.
            _commit_in(provider.cwd, "fix.py", "the fix")
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="committed the fix; now testing")
            streaming.set()
            await never.wait()
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="unreachable")

        provider.stream = stream
        return provider

    sessions._provider_factory = blocking_factory
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            child = manager.spawn(
                "fix it",
                agent="worker",
                cwd=world.repo,
                isolate="worktree",
                parent_session_key=world.parent,
            )
            assert child is not None and not child.error, child and child.error
            await await_until(streaming, what="the isolated worker streaming after its commit")
            run = manager._tasks[child.id]
            if ending == "user-stop":
                assert await manager.cancel(child.id) is True
            else:
                # What the reaper's deadline arm calls (``monitoring.py``).
                await manager._force_reap(child.id, child, 3600.0)
            await await_until(reported, what="the stopped run's completion reaching its parent")
            await await_until(run, what="the stopped run's task ending")
        assert child.outcome == ("stopped" if ending == "user-stop" else "failed"), child.outcome
        assert len(received) == 1, received
        announce = received[0]
        # The worktree line the run's own finally reads, with the commit it made.
        assert child.worktree is not None
        assert child.worktree.path in announce, announce
        assert "1 commit(s)" in announce, announce
    finally:
        await await_until(
            asyncio.create_task(sessions.close_all(drain_timeout=0)), what="the sessions closing"
        )
