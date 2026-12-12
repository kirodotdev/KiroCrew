"""A sub-agent blocked in its own ``spawn_sub_agents`` wave is not stalled.

A sub-agent that runs a blocking wave emits no stream frame of its own while its
children work: the tool call is open and the children stream on their own
sessions. The reaper's idle-stall check (``_maybe_flag_stall``) reads only the
parent's own ``last_activity`` and, for a non-shell call, falls back to idle
time. So the parent was badged stalled two sweeps after the idle threshold
while every child it waits on was streaming, and the badge released the root
chat's held user messages (``subagents_hold_user_messages``) mid-wave.

Counts what the reaper does: ``subagent_stalled`` events fired, the ``stalled``
flag, slow-command records written, and the root chat's hold. No clock is read
by the assertions; each sweep is given its ``now``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.dashboard.chat_turn.queue_drain import subagents_hold_user_messages
from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

ROOT = "dashboard:root"


def _manager() -> SubagentManager:
    mgr = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), stall_idle_secs=120)
    mgr._fire_event = AsyncMock()
    return mgr


def _wave_call() -> SimpleNamespace:
    """The tool_call frame for the parent's own blocking ``spawn_sub_agents``."""
    return SimpleNamespace(
        title="spawn_sub_agents",
        tool_input='{"agents": [{"task": "a"}, {"task": "b"}]}',
        tool_call_id="call-wave-1",
        tool_name="spawn_sub_agents",
        mcp_server_name="kirocrew-core",
        mcp_identity_trusted=True,
        is_shell=False,
        sub_session_id="",
    )


def _setup(
    now: float,
    *,
    child_last_activity: float,
    child_stalled: bool = False,
    conversation_key: str = "",
):
    mgr = _manager()
    parent = SubagentInfo(id="parent01", task="research in a wave", agent="")
    parent.parent_session_key = ROOT
    # A continued run keeps the conversation it resumed, so its session key (the
    # one its children name as their parent) is that, not ``subagent:<its id>``.
    parent.conversation_key = conversation_key
    parent.turns = 2
    parent._pid = 4242
    parent._exec_started = now - 900
    parent.last_activity = now - 600  # its own last frame: the wave call, 10 min ago
    mgr._agents[parent.id] = parent
    # The run loop records the wave call as the in-flight tool (monitor_surface).
    mgr._note_tool_dispatch(parent, _wave_call(), "kiro", ())
    children = []
    for cid in ("child001", "child002"):
        child = SubagentInfo(id=cid, task="part", agent="")
        child.parent_session_key = conversation_key or f"subagent:{parent.id}"
        child.turns = 5
        child._pid = 4243
        child._exec_started = now - 590
        child.last_activity = child_last_activity
        child.stalled = child_stalled
        mgr._agents[cid] = child
        children.append(child)
    return mgr, parent, children


def _state(mgr: SubagentManager) -> SimpleNamespace:
    return SimpleNamespace(subagents=mgr)


def _stalled_events(mgr: SubagentManager) -> int:
    return sum(
        1
        for call in mgr._fire_event.await_args_list
        if call.args[0] == "subagent_stalled" and call.args[2].get("stalled") is True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("conversation_key", ["", "subagent:resumed01"], ids=["fresh", "continued"])
async def test_a_parent_waiting_on_streaming_children_is_not_flagged_stalled(conversation_key):
    now = 10_000.0
    mgr, parent, _children = _setup(
        now, child_last_activity=now - 5, conversation_key=conversation_key
    )
    assert subagents_hold_user_messages(_state(mgr), ROOT) is True
    with patch("kiro_crew.subagent.record_slow_command") as rec:
        # Two reaper sweeps, 60 s apart (the two-sweep confirmation).
        await mgr._maybe_flag_stall(parent.id, parent, now)
        await mgr._maybe_flag_stall(parent.id, parent, now + 60)
    events = _stalled_events(mgr)
    records = rec.call_count
    hold = subagents_hold_user_messages(_state(mgr), ROOT)
    assert (parent.stalled, events, records, hold) == (False, 0, 0, True), (
        f"a sub-agent waiting in spawn_sub_agents on children that streamed 5 s ago "
        f"read as stalled: stalled={parent.stalled}, subagent_stalled events={events}, "
        f"slow-command records={records}, root chat still holds user messages={hold}"
    )


@pytest.mark.asyncio
async def test_a_parent_whose_children_are_all_stalled_is_still_flagged():
    """The fallback stands: children that all stalled do not keep the parent clear."""
    now = 10_000.0
    mgr, parent, _children = _setup(now, child_last_activity=now - 600, child_stalled=True)
    with patch("kiro_crew.subagent.record_slow_command"):
        await mgr._maybe_flag_stall(parent.id, parent, now)
        await mgr._maybe_flag_stall(parent.id, parent, now + 60)
    assert parent.stalled is True
    assert _stalled_events(mgr) == 1
