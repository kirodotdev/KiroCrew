"""A ``spawn_steer(mode="follow_up")`` on a continuation keeps that continuation's settings.

A Bot continues a finished run A with ``spawn_continue(conversation=A, model=...)``,
which mints run B on A's conversation, and then queues a follow-up correction on B.
The watcher dispatches the follow-up by the conversation's root id (A), so that it
shares A's busy check and claim. The follow-up is still "another turn of the same
run" (subagent.md, ``reasoning_effort``: a continuation keeps the model the caller
pinned and the run's effort, and its silence), and the run it follows up is B: it
must start on B's model and B's silence, not on A's.

Drives the real ``spawn``, ``continue_conversation_async``, ``follow_up_run``, the
watcher and the continuation prelude; only the session manager and provider are
doubled. It reads the model each session was started on and the follow-up's record.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
import subagent_continuable_helpers
from subagent_continuable_helpers import _manager, _mock_sessions, _stop_reason

from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")
_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers


async def _follow_up_of_a_continuation(*, b_model: str | None, b_silent: bool):
    sessions = _mock_sessions(resumed=True)
    manager = _manager(sessions)
    manager._spawn_stagger_secs = 0
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        a = manager.spawn("write the parser", keep=True, model="model-a", reasoning_effort="high")
        assert a is not None and not a.error, _stop_reason(a)
        await await_until(manager._tasks[a.id], what="run A finished")
        b = await manager.continue_conversation_async(
            a.id, "now the lexer", model=b_model, silent=b_silent
        )
        assert b is not None and not b.error, _stop_reason(b)
        assert b.conversation_key == f"subagent:{a.id}"
        ok, detail = await manager.follow_up_run(b.id, "also add a test for it")
        assert (ok, detail) == (True, "queued")
        watcher = manager._followup_watchers[b.id]
        task = manager._tasks.get(b.id)
        if task is not None:
            await await_until(asyncio.gather(task, return_exceptions=True), what="run B finished")
        await await_until(watcher, what="the follow-up was dispatched")
        follow = [i for i in manager._agents.values() if i.id not in (a.id, b.id)]
        assert len(follow) == 1, f"expected one follow-up run, got {follow!r}"
        task = manager._tasks.get(follow[0].id)
        if task is not None:
            await await_until(asyncio.gather(task, return_exceptions=True), what="follow-up ended")
    return a, b, follow[0], sessions


@pytest.mark.asyncio
async def test_a_follow_up_of_a_continuation_runs_on_the_continuations_model():
    a, b, follow, sessions = await _follow_up_of_a_continuation(b_model="model-b", b_silent=False)
    assert b.model == "model-b"
    assert follow.conversation_key == f"subagent:{a.id}"
    assert not follow.error, _stop_reason(follow)
    started_on = [c.kwargs.get("model") for c in sessions.get_or_create.await_args_list]
    assert (follow.model, follow.reasoning_effort) == (b.model, b.reasoning_effort), (
        f"the follow-up of run B (model {b.model!r}, effort {b.reasoning_effort!r}) ran on "
        f"model {follow.model!r} with effort {follow.reasoning_effort!r}; "
        f"sessions started on {started_on!r}"
    )
    assert started_on == ["model-a", "model-b", "model-b"], started_on


@pytest.mark.asyncio
async def test_a_follow_up_of_a_silent_continuation_stays_silent():
    a, b, follow, _sessions = await _follow_up_of_a_continuation(b_model=None, b_silent=True)
    assert (a.silent, b.silent) == (False, True)
    assert follow.silent is True, (
        "the follow-up of silent run B was dispatched loud (it took run A's silence), "
        "so its completion rings the bell"
    )
