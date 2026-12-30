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

from types import SimpleNamespace

import pytest
from test_kas_workflows_step_gate import (
    _EDIT_FRAME,
    _EDIT_REQ,
    _OPTIONS,
    _ask_framed,
    _real_identity_router,
    _sent,
)

from kiro_crew import mate_held_rules
from kiro_crew.aws_vend import state as aws_state
from kiro_crew.kas_workflows import router_gate
from kiro_crew.kas_workflows.router_base import ChatModeReader, RunOrigin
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


def _chat_mode(router, mode: str, reason: str, chat: object = None) -> None:
    """The owning chat's mode as its reader tells the router (``kas_step_mode``)."""
    router.note_chat_session(
        "chat-1",
        None,
        mode=ChatModeReader(lambda _from_channel: (mode, reason), chat),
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
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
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
    router_gate._note_run_origin(router, "w0", RunOrigin.CHANNEL)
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


@pytest.mark.asyncio
async def test_a_switch_to_trust_answers_a_waiting_first_aws_use():
    """The card was drawn in Normal; the same request after the switch draws none."""
    router, rt, sink, _, _ = await _real_identity_router("normal")
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert len(router.approvals()) == 1
    _chat_mode(router, "trust", "trust")
    assert await router.recheck_pending(["chat-1"]) == 1
    assert _sent(rt) == ["yes"] and router.approvals() == []


@pytest.mark.parametrize(("switch_to", "answered"), [("yolo", 1), ("trust", 0)])
@pytest.mark.asyncio
async def test_a_switch_answers_a_waiting_held_limit_under_yolo_only(
    monkeypatch, switch_to, answered
):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["ask before a write"])
    router, rt, sink, _, _ = await _real_identity_router("normal")
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
    await _ask_framed(sink, 1, _EDIT_FRAME, _EDIT_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    _chat_mode(router, "trust", switch_to)
    assert await router.recheck_pending(["chat-1"]) == answered
    assert len(router.approvals()) == 1 - answered


@pytest.mark.asyncio
async def test_under_trust_a_yes_to_a_steps_held_limit_covers_it_for_the_chats_session(monkeypatch):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["ask before a write"])
    router, rt, sink, _, _ = await _real_identity_router("trust")
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
    chat = SimpleNamespace(_session_approvals=set())
    _chat_mode(router, "trust", "trust", chat)
    await _ask_framed(sink, 1, _EDIT_FRAME, _EDIT_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    [card] = router.approvals()
    # Each allow says so: none that writes a session's grant is offered as this call's alone.
    grants = {option["kind"]: option["grant"] for option in card["options"]}
    assert grants["allow_once"] == {
        "scope": "session",
        "match": None,
        "sessionLimits": ["ask before a write"],
    }
    assert "sessionLimits" not in grants["reject_once"]
    await router.answer(card["key"], "yes")
    assert chat._session_approvals == {"limit:ask before a write"}
    await _ask_framed(sink, 2, _EDIT_FRAME, _EDIT_REQ)
    await async_wait_until(lambda: len(rt.responses) == 2 or router.approvals())
    assert _sent(rt) == ["yes", "yes"] and router.approvals() == []


@pytest.mark.asyncio
async def test_a_yes_to_a_card_drawn_before_trust_covers_the_one_call_it_said(monkeypatch):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["ask before a write"])
    router, rt, sink, _, _ = await _real_identity_router("normal")
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
    chat = SimpleNamespace(_session_approvals=set())
    _chat_mode(router, "normal", "", chat)
    await _ask_framed(sink, 1, _EDIT_FRAME, _EDIT_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    [card] = router.approvals()
    assert {o["grant"]["scope"] for o in card["options"] if o["kind"] == "allow_once"} == {"once"}
    _chat_mode(router, "trust", "trust", chat)
    await router.answer(card["key"], "yes")
    assert _sent(rt) == ["yes"] and chat._session_approvals == set()


@pytest.mark.asyncio
async def test_a_yes_that_may_not_last_covers_a_steps_one_call(monkeypatch):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["ask before a write"])
    router, rt, sink, _, _ = await _real_identity_router("trust")
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
    chat = SimpleNamespace(_session_approvals=set())
    _chat_mode(router, "trust", "trust", chat)
    await _ask_framed(sink, 1, _EDIT_FRAME, _EDIT_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    [card] = router.approvals()
    await router.answer(card["key"], "yes", standing=False)
    assert _sent(rt) == ["yes"] and chat._session_approvals == set()


@pytest.mark.parametrize("wrote", [False, True])
@pytest.mark.asyncio
async def test_no_mode_answers_for_a_chat_a_teammate_may_steer(monkeypatch, wrote):
    """Its model directs the steps of its runs, whoever wrote to it last."""
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)
    router, rt, sink, _, _ = await _real_identity_router("trust")
    router_gate._note_run_origin(router, "w0", RunOrigin.CHAT)
    _chat_mode(router, "trust", "yolo", SimpleNamespace(_others_wrote=wrote))
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == ([] if wrote else ["yes"])
