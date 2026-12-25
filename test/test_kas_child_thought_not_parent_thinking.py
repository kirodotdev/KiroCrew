"""A KAS sub-agent's ``agent_thought_chunk`` is not the parent's thinking.

KAS streams a native sub-agent on its parent's own session, each frame naming the
subtask in ``_meta.kiro.agentSubtaskId``, its thinking included
(``session_handle_tool_silence.note_kas_subtask_frame``). The handle already keeps a
child's reasoning off every surface when it rides an ``agent_message_chunk`` with a
thinking content type (``test_kas_subagent_progress.test_child_thinking_chunk_not_surfaced``).
The same reasoning sent as an ``agent_thought_chunk`` must not come out as the parent
turn's own ``EVENT_THINKING_CHUNK`` either: that event is drawn in the chat's thinking
block and sent to channels as the parent's reasoning.

Each test counts the events a real ``AcpSessionHandle._handle_update`` returns.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    EVENT_THINKING_CHUNK,
    JsonRpcMessage,
)

PARENT = "sess-parent"
CHILD_A = "9890b798-fec7-422a-90ee-08528e755770"
CHILD_B = "118f0e0d-a669-4f4f-8a9f-a2c7d6efa8d2"


def _handle() -> AcpSessionHandle:
    rt = MagicMock(acp_backend=ACP_BACKEND_KAS, pid=None, send_notification=AsyncMock())
    rt.is_alive = MagicMock(return_value=True)
    return AcpSessionHandle(PARENT, asyncio.Queue(), rt)


def _update(handle: AcpSessionHandle, update: dict) -> list:
    msg = JsonRpcMessage(method="session/update", params={"sessionId": PARENT, "update": update})
    return handle._handle_update(msg)


def _dispatch(subtask: str, call: str) -> dict:
    """A KAS ``invoke_sub_agent`` start, shaped as the live two-helpers capture."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call,
        "title": "Sub-agent: kirocrew-helper",
        "kind": "other",
        "status": "pending",
        "rawInput": {"name": "kirocrew-helper", "prompt": "Run `echo one`."},
        "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": subtask}},
    }


def _chunk(session_update: str, text: str, subtask: str | None = None, **kiro: str) -> dict:
    update: dict = {"sessionUpdate": session_update, "content": {"type": "text", "text": text}}
    if subtask is not None:
        update["_meta"] = {"kiro": {"agentSubtaskId": subtask, **kiro}}
    return update


def _thought(text: str, subtask: str | None = None, **kiro: str) -> dict:
    return _chunk("agent_thought_chunk", text, subtask, **kiro)


def _started(handle: AcpSessionHandle, *children: tuple[str, str]) -> AcpSessionHandle:
    for subtask, call in children:
        assert [e.kind for e in _update(handle, _dispatch(subtask, call))] == [EVENT_SUBAGENT_LIST]
    return handle


def test_child_thought_chunks_are_not_counted_as_the_parents_thinking() -> None:
    handle = _started(_handle(), (CHILD_A, "invoke_a"), (CHILD_B, "invoke_b"))

    events: list = []
    # The parent's own reasoning, then two parallel sub-agents thinking.
    events += _update(handle, _thought("parent plans the split"))
    for i in range(5):
        events += _update(handle, _thought(f"child A step {i}", CHILD_A))
        events += _update(handle, _thought(f"child B step {i}", CHILD_B))

    thinking = [e for e in events if e.kind == EVENT_THINKING_CHUNK]
    # One thinking event, the parent's own. Before the fix there were 11: the
    # children's ten, with no sub_session_id, read as the parent's.
    assert len(thinking) == 1, [e.text for e in thinking]
    assert thinking[0].text == "parent plans the split"
    assert not any("child" in e.text for e in events if e.text)


def test_the_parents_own_thought_chunk_is_still_its_thinking() -> None:
    handle = _started(_handle(), (CHILD_A, "invoke_a"))
    [event] = _update(handle, _thought("parent thinking"))
    assert event.kind == EVENT_THINKING_CHUNK
    assert event.text == "parent thinking"
    assert not event.sub_session_id


def test_a_child_thought_with_no_text_is_nothing() -> None:
    handle = _started(_handle(), (CHILD_A, "invoke_a"))
    assert _update(handle, _thought("", CHILD_A)) == []


def test_a_parent_kind_thought_naming_a_subtask_falls_through_as_before() -> None:
    """``kind: agent-subtask`` marks a parent frame, which the shared parser reads."""
    handle = _started(_handle(), (CHILD_A, "invoke_a"))
    events = _update(handle, _thought("dispatching", CHILD_A, kind="agent-subtask"))
    assert [(e.kind, e.text) for e in events] == [(EVENT_THINKING_CHUNK, "dispatching")]


def test_a_childs_text_is_still_its_cards_activity() -> None:
    handle = _started(_handle(), (CHILD_A, "invoke_a"))
    events = _update(handle, _chunk("agent_message_chunk", "child says hi", CHILD_A))
    # The child's redactor may hold back a tail, so the card gets at least the head.
    assert [(e.kind, e.sub_session_id) for e in events] == [(EVENT_SUBAGENT_ACTIVITY, CHILD_A)]
    assert events[0].text.startswith("child says")
