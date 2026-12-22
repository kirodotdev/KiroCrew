"""A call no rule may approve is answered on a workflow step as on the chat's own turn.

The chat turn asks ``person_ask.needs_person`` before any rung approves a call: an
organization's ``ask`` on a Kiro Agent web term, or the first use of the AWS access
tool for an account and role. The step gate asks the same module. The chat's Trust or
YOLO answers a first AWS use with no card, and with neither a person confirms it; nor
does either answer for a run channel content started. An
organization's ``ask`` waits for a person in every mode
(``test_kas_workflows_step_gate.py``).
"""

from __future__ import annotations

import pytest
from test_kas_workflows_step_gate import _OPTIONS, _ask_framed, _real_identity_router, _sent

from kiro_crew.aws_vend import state as aws_state
from kiro_crew.kas_workflows import router_gate
from kiro_crew.testing.wait import async_wait_until

_AWS_FRAME = {
    "sessionUpdate": "tool_call",
    "toolCallId": "tc-aws",
    "title": "aws_access",
    "kind": "other",
    "status": "in_progress",
    "rawInput": {"profile": "dev", "task": "list the buckets"},
    "_meta": {"kiro": {"mcpServerName": "kirocrew-core", "toolName": "aws_access"}},
}
_AWS_REQ = {
    "sessionId": "s0",
    "toolCall": {
        "toolCallId": "tc-aws",
        "status": "pending",
        "title": "@kirocrew-core/aws_access",
    },
    "options": list(_OPTIONS),
    "_meta": {
        "kiro": {
            "toolId": "mcp_kirocrew_core_aws_access",
            "consent": {"capability": "mcp", "resource": "kirocrew-core/aws_access"},
        }
    },
}


def _chat_mode(router, mode: str, reason: str) -> None:
    """The owning chat's mode as its reader tells the router (``kas_step_mode``)."""
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _from_channel: (mode, reason),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )


@pytest.fixture(autouse=True)
def _no_earlier_ask():
    aws_state.reset()
    yield
    aws_state.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", ["trust", "yolo"])
async def test_trust_or_yolo_answers_a_steps_first_use_of_the_aws_access_tool(answers):
    router, rt, sink, _, _ = await _real_identity_router("trust")
    # The reader names both modes ``trust`` and says which grant it is.
    _chat_mode(router, "trust", answers)
    router_gate._note_run_origin(router, "w0", from_channel=False)
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == ["yes"] and router.approvals() == []
    # The confirm is the mode's, so it covers this chat alone (``aws_vend.state``).
    ask = aws_state.ask_for("tc-aws")
    assert ask is not None and ask.by == answers


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", ["trust", "yolo"])
async def test_no_mode_answers_the_first_aws_use_of_a_run_channel_content_started(answers):
    router, rt, sink, _, _ = await _real_identity_router("trust")
    _chat_mode(router, "trust", answers)
    router_gate._note_run_origin(router, "w0", from_channel=True)
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == [] and len(router.approvals()) == 1
    ask = aws_state.ask_for("tc-aws")
    assert ask is not None and ask.by == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "trust_reads"])
async def test_a_steps_first_use_of_the_aws_access_tool_waits_for_a_person_with_no_mode(mode):
    router, rt, sink, _, _ = await _real_identity_router(mode)
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == [] and len(router.approvals()) == 1
