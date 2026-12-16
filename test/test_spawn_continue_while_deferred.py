"""A second ``spawn_continue`` of a conversation a deferred continuation waits on.

When the memory gate defers a continuation, the accepted run exists only as a
task-store row, which the in-memory conversation lookup cannot see. Each test
below puts the conversation in one state, sends a second continuation, and pins
what that call answers and what the store holds afterwards.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from member_memory_helpers import env as _member_env
from test_spawn_release_queued import (
    ORIGINAL,
    PARENT,
    _close,
    _deferred_continuation,
    _deferring_manager,
)

from kiro_crew import taskq
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager.admission import SpawnAdmissionCoordinator
from kiro_crew.subagent_persistence import create_agent_folder, write_run_agent

pytestmark = [
    pytest.mark.xdist_group("member_memory_api"),
    pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory"),
]

env = _member_env

CONV_KEY = f"subagent:{ORIGINAL}"


async def _pending_on_conversation(mgr: SubagentManager) -> list[str]:
    """Ids of every unstarted sub-agent row that continues ``ORIGINAL``."""
    rows = await mgr._taskq.run(mgr._taskq.list_pending, taskq.KIND_SUBAGENT)
    return [r.id for r in rows if (r.params or {}).get("conversation_key") == CONV_KEY]


async def _continuable(mgr: SubagentManager) -> None:
    """A finished, continuable run of the parent's with nothing on its conversation."""
    mgr._sessions.resumable_sid = MagicMock(return_value="sid-original")
    mgr._sessions.forget_conversation = MagicMock(return_value="sid-original")
    mgr._sessions.conversation_provider = MagicMock(return_value="acp")
    await asyncio.to_thread(create_agent_folder, ORIGINAL, memory_mode="persistent")
    await asyncio.to_thread(write_run_agent, ORIGINAL, "")
    mgr._agents[ORIGINAL] = SubagentInfo(
        id=ORIGINAL, task="first task", done=True, keep=True, parent_session_key=PARENT
    )
    mgr._conversations[CONV_KEY] = 0.0


async def _continue(mgr: SubagentManager, task: str) -> SubagentInfo | None:
    with patch.object(mgr, "_promote_conversation", return_value=object()):
        return await mgr.continue_conversation_async(ORIGINAL, task, parent_session_key=PARENT)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_second_continue_is_busy_while_a_deferred_one_waits(env, monkeypatch) -> None:
    """The defect: the deferred row holds the conversation, so a second
    continuation is refused instead of queued beside it."""
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        first = await _deferred_continuation(mgr)
        second = await _continue(mgr, "second follow-up")
        assert second is not None
        assert (second.done, str(second.error).split(":")[0]) == (True, "conversation_busy"), (
            f"a second continuation was accepted as {second.id} "
            f"while {first.id} still waits on the conversation"
        )
        assert f"run {first.id} is in flight on this conversation" in second.error
        assert await _pending_on_conversation(mgr) == [first.id]
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_second_continue_is_busy_while_the_store_cannot_say(env, monkeypatch) -> None:
    """An unreadable store is not "nothing queued": the call refuses, retryable."""
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        first = await _deferred_continuation(mgr)
        real_list_pending = mgr._taskq.list_pending

        def unreadable(*_a, **_kw):
            raise taskq.TaskStoreUnavailable("test: store locked")

        monkeypatch.setattr(mgr._taskq, "list_pending", unreadable)
        second = await _continue(mgr, "second follow-up")
        assert second is not None and second.done is True
        assert second.error == "conversation_busy: the task queue is unreadable; retry shortly"
        monkeypatch.setattr(mgr._taskq, "list_pending", real_list_pending)
        assert await _pending_on_conversation(mgr) == [first.id]
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_continue_is_busy_while_a_required_store_did_not_open(env, monkeypatch) -> None:
    """A required store that failed to open refuses as the release does."""
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        await _continuable(mgr)
        monkeypatch.setattr(SpawnAdmissionCoordinator, "taskq_store", lambda _self: None)
        monkeypatch.setattr(
            SpawnAdmissionCoordinator,
            "taskq_required_but_unavailable",
            lambda _self: "test: store did not open",
        )
        second = await _continue(mgr, "follow-up")
        assert second is not None and second.done is True
        assert second.error == "conversation_busy: the task queue is unreadable; retry shortly"
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_continue_with_nothing_pending_is_accepted(env, monkeypatch) -> None:
    """Unchanged: no run and no row on the conversation, so the store read
    finds nothing and the continuation is accepted (deferred by the gate)."""
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        await _continuable(mgr)
        cont = await _continue(mgr, "follow-up")
        assert cont is not None and cont.queued is True and not cont.error, cont
        assert await _pending_on_conversation(mgr) == [cont.id]
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_second_continue_is_busy_while_the_first_runs(env, monkeypatch) -> None:
    """Unchanged: a live continuation is answered by the in-memory lookup."""
    mgr, started, free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    free["gb"] = 32.0
    try:
        await _continuable(mgr)
        first = await _continue(mgr, "follow-up")
        assert first is not None and not first.error, first
        live = mgr._agents.get(first.id)
        assert live is not None and not live.done, "fixture: the first continuation runs"
        second = await _continue(mgr, "second follow-up")
        assert second is not None and second.done is True
        assert second.error.startswith(
            f"conversation_busy: run {first.id} is in flight on this conversation"
        ), second.error
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_second_continue_is_busy_while_one_waits_in_the_window(env, monkeypatch) -> None:
    """Unchanged: a continuation queued in the in-memory window (waiting for a
    lane, not for memory) is answered by the in-memory lookup."""
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    entry = {"conversation_key": CONV_KEY, "_preassigned_id": "windowrun1"}
    try:
        await _continuable(mgr)
        mgr._queue.append(entry)
        second = await _continue(mgr, "second follow-up")
        assert second is not None and second.done is True
        assert second.error.startswith(
            "conversation_busy: run windowrun1 is in flight on this conversation"
        ), second.error
        assert await _pending_on_conversation(mgr) == []
    finally:
        if entry in mgr._queue:
            mgr._queue.remove(entry)
        await _close(mgr)
