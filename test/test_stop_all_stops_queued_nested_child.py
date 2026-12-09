"""Stop all in a chat stops a nested sub-agent that is still queued in that chat's tree.

A run spawned by another sub-agent has ``subagent:<id>`` as its parent and
records the chat its tree started from (``_root_session_key``). The root chat's
Stop all (``cancel_for_parent``) already stops a RUNNING nested run by that
root. A nested row still waiting for a slot was left in the window: the slot the
stop freed then started it, so work the person had just stopped began running in
the same panel, and Stop all's answer counted it nowhere.

Counted, not timed: the test records every run that starts and waits on the
nested row's own end (it starts, or its stopped record is published).
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew.execution_context import execution_for_store
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

ROOT = "dashboard:root"


@pytest.mark.asyncio
@pytest.mark.timeout(120)
async def test_stop_all_stops_a_queued_nested_child_of_its_chat() -> None:
    manager = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn(), max_concurrent=1
    )
    manager._spawn_stagger_secs = 0.0
    # A sub-agent of the chat that has finished its own turn, leaving a child it
    # spawned in the background still waiting for a slot.
    parent = SubagentInfo(
        execution_context=execution_for_store(""),
        id="parent01",
        task="fan out",
        parent_session_key=ROOT,
        depth=1,
    )
    parent.done = True
    manager._agents[parent.id] = parent

    started: list[str] = []
    first_started = asyncio.Event()

    async def _park(self: SubagentManager, info: SubagentInfo) -> None:
        started.append(info.id)
        first_started.set()
        await asyncio.wait_for(asyncio.Event().wait(), timeout=FALLBACK_TIMEOUT_SECS)

    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch.object(SubagentManager, "_run", new=_park),
    ):
        try:
            running = manager.spawn("root work", parent_session_key=ROOT)
            assert running is not None
            await asyncio.wait_for(first_started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
            nested = manager.spawn("nested work", parent_session_key="subagent:parent01")
            assert nested is not None and nested.queued is True, "fixture: the one slot is taken"
            window = {str(p.get("_preassigned_id")): p for p in manager._queue}
            assert window[nested.id]["_root_session_key"] == ROOT, "fixture: a nested row"

            # The refill hold, read at the store pass (inside the hold): the nested row's
            # own parent is fenced beside the chat, since the refill fences by that key.
            pending_read = manager._admission.taskq_pending_ids_for_async
            held_at_read: list[set[str]] = []

            async def _read(_coordinator: object, key: str) -> list[str]:
                held_at_read.append(set(manager._stopping_parents))
                return await pending_read(key)

            admission_cls = type(manager._admission)
            with patch.object(admission_cls, "taskq_pending_ids_for_async", new=_read):
                answer = await manager.cancel_for_parent(ROOT)
            assert held_at_read == [{ROOT, "subagent:parent01"}], held_at_read
            assert not manager._stopping_parents, "every hold is released"

            def _nested_ended() -> bool:
                record = manager._agents.get(nested.id)
                return nested.id in started or (record is not None and record.done)

            await async_wait_until(
                _nested_ended,
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: f"started={started} queue={[p.get('_preassigned_id') for p in manager._queue]}",
            )
            assert started == [
                running.id
            ], f"a nested child of the stopped chat started after Stop all: {started}"
            record = manager._agents.get(nested.id)
            assert record is not None and record.queued and record.user_stopped
            # Its stopped card draws where its queued card did: the root chat's panel.
            assert record.root_session_key == ROOT, record.root_session_key
            assert answer == (1, 1), f"Stop all answered {answer}"
        finally:
            await manager.cancel_all()


@pytest.mark.asyncio
@pytest.mark.timeout(120)
async def test_stop_all_stops_a_queued_nested_child_whose_parent_still_runs() -> None:
    """The nested row's own parent is the chat's running sub-agent: Stop all stops the
    parent and must also stop the row before the freed slot starts it."""
    manager = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn(), max_concurrent=1
    )
    manager._spawn_stagger_secs = 0.0
    started: list[str] = []
    first_started = asyncio.Event()

    async def _park(self: SubagentManager, info: SubagentInfo) -> None:
        started.append(info.id)
        first_started.set()
        await asyncio.wait_for(asyncio.Event().wait(), timeout=FALLBACK_TIMEOUT_SECS)

    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch.object(SubagentManager, "_run", new=_park),
    ):
        try:
            running = manager.spawn("fan out", parent_session_key=ROOT)
            assert running is not None
            await asyncio.wait_for(first_started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
            nested = manager.spawn("nested work", parent_session_key=f"subagent:{running.id}")
            assert nested is not None and nested.queued is True, "fixture: the one slot is taken"

            answer = await manager.cancel_for_parent(ROOT)

            def _nested_ended() -> bool:
                record = manager._agents.get(nested.id)
                return nested.id in started or (record is not None and record.done)

            await async_wait_until(
                _nested_ended,
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: f"started={started}",
            )
            assert started == [running.id], f"the nested row started after Stop all: {started}"
            record = manager._agents.get(nested.id)
            assert record is not None and record.queued and record.user_stopped
            # Its stopped card draws where its queued card did: the root chat's panel.
            assert record.root_session_key == ROOT, record.root_session_key
            assert answer == (1, 1), f"Stop all answered {answer}"
        finally:
            await manager.cancel_all()
