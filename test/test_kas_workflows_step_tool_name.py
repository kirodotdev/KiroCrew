"""A step's call is held to the chat turn's tool-name check before anything approves it.

Every approving rung of the chat's own turn, the gate's path before a person is
asked and a person's allow run ``chat_utils._validate_tool_name`` on the call's
title and refuse it when the title cleans to nothing, or when a call with no
canonical name and no command has a title over the cap. A step's request meets the
same function in its input screen, which runs at admission and again before the mode
sweep's or a person's allow.
"""

from __future__ import annotations

from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import _STEP_START, _ask_framed, _no_name_refusal, _sent

from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until

#: A title of hidden characters only: not empty, but nothing is left once cleaned.
_HIDDEN_TITLE = "\u200b\u200d"


def _call(title: str) -> tuple[dict[str, Any], dict[str, Any]]:
    frame = {
        "sessionUpdate": "tool_call",
        "toolCallId": "tc-t",
        "title": title,
        "kind": "execute",
        "status": "pending",
        "rawInput": {"command": "ls"},
        "_meta": {"kiro": {"toolOrigin": "default"}},
    }
    request = {
        "sessionId": "s0",
        "toolCall": {"toolCallId": "tc-t", "status": "pending", "title": title},
        "options": [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Reject"},
        ],
        "_meta": {"kiro": {"toolId": "run_command", "command": "ls"}},
    }
    return frame, request


async def _ask(mode: str, title: str):
    audits: list[dict[str, Any]] = []
    router = make_router(
        audit=lambda **kw: audits.append(kw), identity=None, name_grant=_no_name_refusal
    )
    name_chat_session(router)
    current = [mode]
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: (current[0], current[0]),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    rt = FakeRuntime()  # held: the router keeps the step's runtime by a weak reference
    sink = router.sink_for(rt)
    sink.on_notification(wire.NOTIFY_NODE_START, _STEP_START)
    frame, request = _call(title)
    await _ask_framed(sink, 1, frame, request)
    return router, rt, audits, current


def _chat_check(title: str) -> str | None:
    """What the chat turn's tool-name check says of the same call, or None when it passes."""
    from kiro_crew.dashboard.chat_utils import _validate_tool_name

    try:
        _validate_tool_name(title, is_shell=True, canonical_name="execute_bash")
    except ValueError as e:
        return str(e)
    return None


@pytest.mark.parametrize("mode", ["trust", "trust_reads"])
@pytest.mark.asyncio
async def test_a_title_that_cleans_to_nothing_is_refused_for_the_step(mode):
    # Given: the chat turn's own check refuses a call whose title is hidden characters only
    refusal = _chat_check(_HIDDEN_TITLE)
    assert refusal == "Tool name cannot be empty"
    # When: a step asks for that call while its chat is in Trust or Trust reads
    _router, rt, audits, _mode = await _ask(mode, _HIDDEN_TITLE)
    await async_wait_until(lambda: rt.responses)
    # Then: it is refused with the chat turn's reason, never approved
    assert _sent(rt) == ["no"]
    assert refusal in audits[-1]["metadata"]["reason"]


@pytest.mark.asyncio
async def test_a_held_step_with_such_a_title_is_never_shown_for_a_person_to_allow():
    # Given: the chat is in Normal, where a step's call waits for a person
    router, rt, _audits, _mode = await _ask("normal", _HIDDEN_TITLE)
    # When: the step asks for a call whose title cleans to nothing
    await async_wait_until(lambda: rt.responses or router.approvals())
    # Then: it is refused before any permission request is held, as the chat turn's gate refuses it
    assert _sent(rt) == ["no"]
    assert router.approvals() == []


@pytest.mark.asyncio
async def test_an_unnamed_call_with_a_title_over_the_cap_is_refused_before_a_person_is_asked():
    from kiro_crew.dashboard.chat_utils import _validate_tool_name
    from kiro_crew.validation_parts.input_bounds import MAX_TOOL_NAME_LEN

    # Given: a call that names no tool and no command, its title over the tool-name cap,
    # which the chat turn's own check refuses
    title = "t" * (MAX_TOOL_NAME_LEN + 1)
    with pytest.raises(ValueError) as chat:
        _validate_tool_name(title, is_shell=False, canonical_name="")
    audits: list[dict[str, Any]] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    name_chat_session(router)
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: ("normal", "normal"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    rt = FakeRuntime()  # held: the router keeps the step's runtime by a weak reference
    sink = router.sink_for(rt)
    sink.on_notification(wire.NOTIFY_NODE_START, _STEP_START)
    request = {
        "sessionId": "s0",
        "toolCall": {"title": title, "rawInput": {}},
        "options": [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Reject"},
        ],
    }
    # When: a step asks for it while its chat is in Normal
    sink.on_step_request(1, "s0", "session/request_permission", request)
    await async_wait_until(lambda: rt.responses or router.approvals())
    # Then: it is refused with the chat turn's reason, and no permission request is held
    assert _sent(rt) == ["no"]
    assert str(chat.value) in audits[-1]["metadata"]["reason"]
    assert router.approvals() == []


@pytest.mark.asyncio
async def test_a_title_the_check_passes_is_approved_under_trust():
    # Given: an ordinary title the chat turn's check passes
    assert _chat_check("ls") is None
    # When: a step asks for that call under Trust
    _router, rt, _audits, _mode = await _ask("trust", "ls")
    await async_wait_until(lambda: rt.responses)
    # Then: Trust approves it
    assert _sent(rt) == ["yes"]


def test_the_steps_screen_runs_the_chat_turns_check_on_a_long_unnamed_title():
    from kiro_crew.acp.types import AcpEvent
    from kiro_crew.dashboard.chat_utils import _validate_tool_name
    from kiro_crew.kas_workflows.policy import step_input_denial
    from kiro_crew.validation_parts.input_bounds import MAX_TOOL_NAME_LEN

    # Given: a call with no canonical name and no command whose title is over the cap
    event = AcpEvent(kind="permission_request", title="x" * (MAX_TOOL_NAME_LEN + 1))
    with pytest.raises(ValueError) as chat:
        _validate_tool_name(event.title, is_shell=False, canonical_name="")
    # When: the step's input screen judges it
    reason = step_input_denial(event, None)
    # Then: it refuses with the chat turn's reason
    assert reason == str(chat.value)


def test_the_steps_screen_reads_the_harness_tool_id_as_the_calls_name():
    from kiro_crew.acp.types import AcpEvent
    from kiro_crew.kas_workflows.policy import step_input_denial
    from kiro_crew.validation_parts.input_bounds import MAX_TOOL_NAME_LEN

    # Given: a long search title whose only identity is the harness's tool id
    event = AcpEvent(
        kind="permission_request",
        title="grep " + "x" * (MAX_TOOL_NAME_LEN + 1),
        harness_tool_id="claude#Grep",
    )
    # When: the step's input screen judges it
    reason = step_input_denial(event, None)
    # Then: the title-length check does not refuse it
    assert reason is None or "exceeds max length" not in reason
