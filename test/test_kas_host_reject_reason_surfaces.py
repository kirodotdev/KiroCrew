"""The remaining surfaces that refuse a call on Kiro Crew's behalf say so to KAS's model.

``test_kas_host_reject_reason.py`` covers the reason itself, the dashboard's hook and
auto-decline paths, the headless funnel, Slack and the messaging driver. This file drives
every other surface's real entry point with a request that takes a reason (KAS) and one
that does not, and pins that a person's own no stays bare on each surface that asks one.
"""

from __future__ import annotations

import ast
import asyncio
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _make_runtime, _permission_msg, _register
from dashboard_approval_helpers import (
    _answer_approval,
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _set_stream,
)
from test_approval_threading import _make_gateway
from test_deny_session_override import (
    _RM_ROOT,
    _no_pins,
    _run_answered,
    _scripted_gate,
    _shell_event,
)
from test_deny_session_override import _stream as _rule_stream
from test_kas_host_reject_reason import (
    _RULE_LINE,
    HOST_REJECT_REASON_OPENER,
    _assert_reason_agrees_with_notice,
    _event,
    _QuietRenderer,
    _Recorder,
)
from test_messaging_deny_notice import _make_agent, _make_channel
from test_optimizer_refine_deny_notice import _optimize_request, _refine_state
from test_taskrunner_deny_notice import _planner_ctx, _sessions
from test_webhook_permission_requests import _drive as _drive_webhook

from conftest import MockSlackClient
from kiro_crew import (
    cli_chat,
    deny_notice,
    llm_helpers,
    permission_floor,
    task_planner,
    tool_permission,
)
from kiro_crew.acp import session_handle_permissions
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, AcpEvent, JsonRpcMessage
from kiro_crew.apps import agent_turn_sdk
from kiro_crew.channel import _APPROVAL_FIELD_MAX_CHARS, _stream_task
from kiro_crew.constants import DENY_CAUSE_BATCH_READ_WRITE, DENY_CAUSE_POLICY
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_turn.deny_chokepoints import _reject_after_cancel
from kiro_crew.dashboard.handlers.optimizer import handle_optimize
from kiro_crew.dashboard.handlers.taskrunner import _run_refine
from kiro_crew.eval import runner as eval_runner
from kiro_crew.eval.judge import LLMJudge
from kiro_crew.eval.runner import EvalRunner
from kiro_crew.eval.scenario import Turn
from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, ToolHookResult
from kiro_crew.messaging import APPROVAL_AUTO, TurnDriver, auto_title
from kiro_crew.slack import gateway as slack_gateway
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack import wake_turns
from kiro_crew.subagent_host_decision import HostSpawnDecision
from kiro_crew.testing.wait import async_wait_until

_TAKES = pytest.mark.parametrize("takes", [True, False])
_ENDED_CLAUSE = "had ended or was being ended"
_UNROUTABLE_CLAUSE = "had no open place to ask anyone"


def _assert_bare(provider: _Recorder) -> None:
    """The reject of a person's own no: no reason, no host notice."""
    assert [kwargs for _, kwargs in provider.rejects] == [{}]
    assert provider.steers == []


def _assert_ended_reason(kwargs: dict, takes: bool) -> None:
    if takes:
        assert kwargs["reason"].startswith(HOST_REJECT_REASON_OPENER)
        assert _ENDED_CLAUSE in kwargs["reason"]
    else:
        assert kwargs == {}


# ── The agent channel ──


async def _run_channel(event: AcpEvent, *, decide: str | None = None) -> _Recorder:
    client, agent = _Recorder([event]), _make_agent()
    await _stream_task(agent, _make_channel(agent, decide=decide), client, "hi")
    return client


@pytest.mark.asyncio
@_TAKES
async def test_a_channel_containment_refusal_sends_the_host_reason(takes):
    event = _event(takes=takes)
    event.title = "send_message (kirocrew-core)"
    reason = _assert_reason_agrees_with_notice(await _run_channel(event), takes)
    assert not takes or "only through channel posts" in reason


@pytest.mark.asyncio
@_TAKES
async def test_a_channel_gate_refusal_sends_the_host_reason(takes, monkeypatch):
    monkeypatch.setattr(permission_floor, "refusal_for", lambda event, **kw: _RULE_LINE)
    reason = _assert_reason_agrees_with_notice(await _run_channel(_event(takes=takes)), takes)
    assert not takes or reason.endswith(_RULE_LINE)


@pytest.mark.asyncio
@_TAKES
async def test_a_channel_card_too_long_to_show_sends_the_host_reason(takes, monkeypatch):
    monkeypatch.setattr(permission_floor, "refusal_for", lambda event, **kw: None)
    event = _event(takes=takes)
    event.title = "x" * (_APPROVAL_FIELD_MAX_CHARS + 50)
    client = await _run_channel(event, decide="approved")
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "approval card was too long" in reason


@pytest.mark.asyncio
@_TAKES
async def test_a_channel_card_nobody_answered_sends_the_host_reason(takes, monkeypatch):
    monkeypatch.setattr(permission_floor, "refusal_for", lambda event, **kw: None)
    monkeypatch.setattr("kiro_crew.channel_approval_card._APPROVAL_TIMEOUT_SECS", 0.01)
    reason = _assert_reason_agrees_with_notice(await _run_channel(_event(takes=takes)), takes)
    assert not takes or "its approval prompt expired unanswered" in reason


@pytest.mark.asyncio
async def test_a_channel_readers_own_deny_stays_bare(monkeypatch):
    monkeypatch.setattr(permission_floor, "refusal_for", lambda event, **kw: None)
    _assert_bare(await _run_channel(_event(takes=True), decide="rejected"))


# ── kirocrew chat ──


class _AllowGate:
    def on_tool_call(self, _title, **_kw):
        return ToolHookResult(action=TOOL_ALLOW)


async def _run_cli(monkeypatch, *, takes: bool, interactive: bool) -> _Recorder:
    monkeypatch.setattr(cli_chat, "sel", lambda: MagicMock())
    monkeypatch.setattr(cli_chat, "_stdin_poisoned", False)
    monkeypatch.setattr(cli_chat, "_print_permission_notice", lambda _msg: None)
    monkeypatch.setattr(cli_chat, "_can_prompt", lambda wanted: wanted)

    async def _says_no(_event):
        return cli_chat._PromptAnswer(allowed=False)

    monkeypatch.setattr(cli_chat, "_prompt_answer", _says_no)
    event = AcpEvent(
        kind="permission_request",
        request_id="req-1",
        title="Read notes",
        tool_kind="read",
        shell_classified=True,
        options=[{"id": "allow", "label": "Allow Once"}],
        takes_rejection_reason=takes,
    )
    provider = _Recorder()
    gate = cli_chat._ToolGate(hooks=_AllowGate(), agent="cli-tester")
    await cli_chat._answer_permission(provider, event, interactive=interactive, gate=gate)
    return provider


@pytest.mark.asyncio
@_TAKES
async def test_a_cli_run_with_no_terminal_sends_the_host_reason(monkeypatch, takes):
    provider = await _run_cli(monkeypatch, takes=takes, interactive=False)
    reason = _assert_reason_agrees_with_notice(provider, takes)
    assert not takes or "no terminal to ask the person" in reason


@pytest.mark.asyncio
async def test_a_terminal_read_that_failed_is_not_the_persons_no(monkeypatch):
    def _closed(_prompt):
        raise ValueError("I/O operation on closed file")

    monkeypatch.setattr(cli_chat, "_read_line_blocking", _closed)
    monkeypatch.setattr(cli_chat, "_stdin_poisoned", False)
    with pytest.raises(OSError, match="terminal read failed"):
        await cli_chat._read_line("? ")
    monkeypatch.setattr(cli_chat, "_read_line_blocking", lambda _prompt: "")
    assert await cli_chat._read_line("? ") == ""  # EOF still denies


@pytest.mark.asyncio
async def test_a_cli_persons_own_no_stays_bare(monkeypatch):
    _assert_bare(await _run_cli(monkeypatch, takes=True, interactive=True))


# ── Turns that run no tools, or have nobody to ask ──


@pytest.mark.asyncio
@_TAKES
async def test_an_auto_title_refusal_sends_the_host_reason(takes):
    client = _Recorder([_event(takes=takes)])
    await auto_title._stream_title(client, "name it", source="test")
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "tool-free by contract" in reason


@pytest.mark.asyncio
@_TAKES
@pytest.mark.parametrize("has_hooks", [True, False])
async def test_a_planner_refusal_sends_the_host_reason(takes, has_hooks):
    client = _Recorder([_event(takes=takes)])
    verdict = ToolHookResult(action=TOOL_DENY, reason=_RULE_LINE)
    ctx = _planner_ctx(verdict) if has_hooks else None
    await task_planner.decompose("spec", _sessions(client), ctx=ctx, task_id="t1")
    reason = _assert_reason_agrees_with_notice(client, takes)
    wanted = _RULE_LINE if has_hooks else "planning phase runs no tools"
    assert not takes or wanted in reason


@_TAKES
def test_a_webhook_refusal_sends_the_host_reason(monkeypatch, takes):
    client = _Recorder([_event(takes=takes)])
    _drive_webhook(monkeypatch, TOOL_ALLOW, client=client)
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "tool policy of the surface" in reason


@pytest.mark.asyncio
@_TAKES
async def test_an_optimizer_refusal_sends_the_host_reason(takes):
    client = _Recorder([_event(takes=takes)])
    await handle_optimize(_optimize_request(client))
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "runs no tools" in reason


@pytest.mark.asyncio
@_TAKES
async def test_a_refine_refusal_sends_the_host_reason(takes):
    client = _Recorder([_event(takes=takes)])
    await _run_refine(_refine_state(client), "build a thing")
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "runs no tools" in reason


@pytest.mark.asyncio
@_TAKES
@pytest.mark.parametrize("gate_reason", [_RULE_LINE, None])
async def test_an_eval_refusal_sends_the_host_reason(monkeypatch, takes, gate_reason):
    monkeypatch.setattr(eval_runner, "refusal_for", lambda event, **kw: gate_reason)
    client = _Recorder([_event(takes=takes)])
    runner = EvalRunner(provider_factory=lambda key, **kw: client)
    await runner._run_turn(client, Turn(user="go"), "eval-session")
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or (gate_reason or "read-only") in reason


@pytest.mark.asyncio
@_TAKES
async def test_an_eval_judge_refusal_sends_the_host_reason(takes):
    client = _Recorder([_event(takes=takes)])
    judge = LLMJudge(provider_factory=lambda key, **kw: client)
    await judge.start()
    await judge.judge_turn("desc", "criteria", "user", "assistant")
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "runs no tools" in reason


# ── The permission ladder (sub-agents, task runner steps) ──


async def _refuse_by_ladder(refusal: tool_permission.Refusal, *, takes: bool) -> _Recorder:
    client = _Recorder()
    ask = tool_permission.Ask(_event(takes=takes), tool_permission.AcpWire(client), "k")
    policy = SimpleNamespace(narrator=tool_permission.SILENT, audit=MagicMock())
    await tool_permission._refuse(ask, policy, refusal)
    return client


@pytest.mark.asyncio
@_TAKES
async def test_a_ladder_host_refusal_sends_the_host_reason(takes):
    refusal = tool_permission.Refusal.host("hook_deny", _RULE_LINE, DENY_CAUSE_POLICY)
    client = await _refuse_by_ladder(refusal, takes=takes)
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or reason.endswith(_RULE_LINE)


@pytest.mark.asyncio
@_TAKES
async def test_a_ladder_teardown_says_the_run_was_ending_and_steers_nothing(takes):
    client = await _refuse_by_ladder(tool_permission.Refusal.teardown("turn_limit"), takes=takes)
    [(_, kwargs)] = client.rejects
    _assert_ended_reason(kwargs, takes)
    assert not takes or "turn limit" in kwargs["reason"]
    assert client.steers == []


@pytest.mark.asyncio
async def test_a_rule_card_a_person_rejected_sends_no_not_the_user_reason():
    client = _Recorder()
    ask = tool_permission.Ask(_event(takes=True), tool_permission.AcpWire(client), "k")
    ask.deny_card_rejected = True
    await ask.wire.refuse(ask, tool_permission.Notice(DENY_CAUSE_POLICY, _RULE_LINE))
    assert client.rejects == [("req-1", {})]


@pytest.mark.asyncio
async def test_a_ladder_persons_own_no_stays_bare():
    _assert_bare(await _refuse_by_ladder(tool_permission.Refusal.person("interactive"), takes=True))


async def _ladder_answer(approver, *, takes: bool, on_error=None) -> _Recorder:
    client = _Recorder()
    responder = tool_permission.CallbackResponder(
        lambda: approver, attended=lambda: True, name="callback", on_error=on_error
    )
    ask = tool_permission.Ask(_event(takes=takes), tool_permission.AcpWire(client), "k")
    policy = SimpleNamespace(
        narrator=tool_permission.SILENT,
        audit=MagicMock(),
        stopping=None,
        child=tool_permission.ChildRule(),
        late=None,
    )
    await tool_permission._ask_person(ask, policy, responder, [])
    return client


@pytest.mark.asyncio
@_TAKES
async def test_a_decline_the_gateway_made_alone_is_the_hosts(takes):
    async def _alone(_event):
        return HostSpawnDecision(False, "")

    reason = _assert_reason_agrees_with_notice(await _ladder_answer(_alone, takes=takes), takes)
    assert not takes or deny_notice.HOST_DECLINED_REASON in reason


@pytest.mark.asyncio
@_TAKES
async def test_an_approver_that_failed_is_not_a_persons_no(takes):
    async def _broken(_event):
        raise RuntimeError("the approval surface exploded")

    client = await _ladder_answer(_broken, takes=takes, on_error=lambda: None)
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or "asking for approval failed" in reason


@pytest.mark.asyncio
async def test_a_persons_no_through_the_gateway_stays_bare():
    async def _no(_event):
        return False

    _assert_bare(await _ladder_answer(_no, takes=True))


@pytest.mark.asyncio
@_TAKES
async def test_a_headless_decline_with_nobody_asked_is_the_hosts(takes):
    async def _alone(_event) -> bool:
        llm_helpers.note_host_declined()
        return False

    client = _Recorder()
    ok = await llm_helpers._resolve_permission(
        client,
        _event(takes=takes),
        llm_helpers.ToolApprovalPolicy.HOOK_BASED,
        None,
        on_tool_approval=_alone,
    )
    assert ok is False
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or deny_notice.HOST_DECLINED_REASON in reason


def _heartbeat(monkeypatch, *, safe: bool, sel):
    monkeypatch.setattr(slack_gateway, "sel", lambda: sel)
    monkeypatch.setattr(slack_gateway, "_is_heartbeat_safe_tool", lambda _event: safe)
    gateway = slack_gateway.GatewayOrchestrator.__new__(slack_gateway.GatewayOrchestrator)
    return gateway._heartbeat_approval


@pytest.mark.asyncio
@_TAKES
@pytest.mark.parametrize("surface", ["heartbeat", "heartbeat-audit", "app"])
async def test_an_unattended_approver_that_says_no_answers_for_the_host(
    monkeypatch, surface, takes
):
    says = "this backend named none it can trust"
    if surface == "app":
        says = deny_notice.HOST_DECLINED_REASON
        approver = agent_turn_sdk._refuse_unsettled
    elif surface == "heartbeat":
        approver = _heartbeat(monkeypatch, safe=False, sel=MagicMock())
    else:
        full = MagicMock()
        full.log_tool_invocation.side_effect = OSError("disk full")
        approver = _heartbeat(monkeypatch, safe=True, sel=full)
        says = "could not write the audit record"
    client = _Recorder()
    ok = await llm_helpers._resolve_permission(
        client,
        _event(takes=takes),
        llm_helpers.ToolApprovalPolicy.HOOK_BASED,
        None,
        on_tool_approval=approver,
    )
    assert ok is False
    reason = _assert_reason_agrees_with_notice(client, takes)
    assert not takes or says in reason


@pytest.mark.asyncio
async def test_a_dashboard_wait_that_was_cancelled_is_not_a_persons_no(tmp_path):
    state, _client = _make_state(tmp_path)
    gateway = _make_gateway()
    gateway.slack, gateway.dashboard_state = None, state
    client = _Recorder()
    asking = asyncio.ensure_future(
        llm_helpers._resolve_permission(
            client,
            _event(takes=True),
            llm_helpers.ToolApprovalPolicy.HOOK_BASED,
            None,
            on_tool_approval=gateway._interactive_approval("app"),
        )
    )
    try:
        await async_wait_until(
            lambda: state._approval_futures, describe=lambda: "no card was drawn"
        )
    finally:
        asking.cancel()
    await async_wait_until(asking.done, describe=lambda: "the cancelled wait never ended")
    assert asking.result() is False
    [(_, kwargs)] = client.rejects
    _assert_ended_reason(kwargs, True)
    assert client.steers == []


# ── The dashboard chat ──


@pytest.mark.asyncio
@_TAKES
async def test_a_dashboard_rule_refusal_sends_the_host_reason(tmp_path, takes):
    verdict = ToolHookResult(action=TOOL_DENY, reason=_RULE_LINE)
    state, client = _make_state(tmp_path, context_builder=_context_builder(verdict))
    _set_stream(client, [_event(takes=takes), _complete_event()])
    with _patch_stats():
        await _run_chat(state, _make_slot(), "hello")
    [reject] = client.reject_tool.call_args_list
    notices = [call.args[0] for call in client.steer.call_args_list if _RULE_LINE in call.args[0]]
    assert notices
    if takes:
        assert reject.kwargs["reason"].startswith(HOST_REJECT_REASON_OPENER)
        assert reject.kwargs["reason"].endswith(_RULE_LINE)
        assert not any("is generic and wrong" in notice for notice in notices)
    else:
        assert reject.kwargs == {}
    client.approve_tool.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [True, False, "by a message"])
async def test_a_dashboard_rule_card_sends_the_host_reason_only_when_nobody_answered(
    tmp_path, monkeypatch, answered
):
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_RM_ROOT]))
    slot = _make_slot()
    _set_stream(client, _rule_stream(_shell_event(takes_rejection_reason=True)))
    if answered == "by a message":
        # What a message sent while the card is open leaves, before it settles the card.
        kept = MagicMock(return_value="Read the next message first.")
        monkeypatch.setattr(type(slot), "take_rejection_reason", kept)
    if answered:
        await _run_answered(state, slot, "rejected")
    else:
        state.approval_timeout_for = MagicMock(return_value=0.05)
        with _patch_stats():
            await _run_chat(state, slot, "hello")
    [reject] = client.reject_tool.call_args_list
    if answered == "by a message":
        assert reject.kwargs == {"reason": "Read the next message first."}
    elif answered:
        assert reject.kwargs == {}
    else:
        assert reject.kwargs["reason"].startswith(HOST_REJECT_REASON_OPENER)
        assert _RM_ROOT in reject.kwargs["reason"]
    client.approve_tool.assert_not_called()


@pytest.mark.asyncio
@_TAKES
@pytest.mark.parametrize("rule_card", [False, True])
async def test_a_stop_on_an_open_card_says_the_turn_was_ending(
    tmp_path, monkeypatch, takes, rule_card
):
    if rule_card:
        _no_pins(monkeypatch)
    gate = _scripted_gate([_RM_ROOT]) if rule_card else _context_builder()
    state, client = _make_state(tmp_path, context_builder=gate)
    slot = _make_slot()
    if rule_card:
        _set_stream(client, _rule_stream(_shell_event(takes_rejection_reason=takes)))
    else:
        _set_stream(client, [_event(takes=takes), _complete_event()])
    # As a Stop does: the card's id is noted, then its future reads "rejected".
    answer = asyncio.ensure_future(
        _answer_approval(
            slot, "req-1", "rejected", before_answer=lambda: slot._approval_stopped.add("req-1")
        )
    )
    with _patch_stats():
        await _run_chat(
            state, slot, "hello", _directive_user_origin=True, _directive_owner_origin=True
        )
    await answer
    [reject] = client.reject_tool.call_args_list
    _assert_ended_reason(reject.kwargs, takes)
    client.approve_tool.assert_not_called()
    assert not any(_RM_ROOT in call.args[0] for call in client.steer.call_args_list)


@pytest.mark.asyncio
@_TAKES
async def test_a_failed_trust_press_on_a_linked_slack_card_is_not_the_persons_no(
    tmp_path, monkeypatch, takes
):
    """The press settles the dashboard's own future, so the chat's turn answers the wire."""
    monkeypatch.setattr(slack_handler, "sel", MagicMock())
    released = MagicMock()
    monkeypatch.setattr("kiro_crew.autonudge.release_approval_hold_for", released)
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot()
    _set_stream(client, [_event(takes=takes), _complete_event()])

    def _press() -> None:
        card = slack_handler._LinkedApproval(
            request_id="req-1", session_key="dashboard:x", trust_grantable=False, slot_key=slot.key
        )
        card.future = slot._approval_futures["req-1"]
        slack_handler._resolve_linked_click(card, "k", slack_handler._ACTION_TRUST, "U1", None)

    answer = asyncio.ensure_future(
        _answer_approval(slot, "req-1", "rejected", before_answer=_press)
    )
    with _patch_stats():
        await _run_chat(state, slot, "hello")
    await answer
    [reject] = client.reject_tool.call_args_list
    if takes:
        assert "failed while it carried out the person's approval" in reject.kwargs["reason"]
    else:
        assert reject.kwargs == {}
    client.approve_tool.assert_not_called()
    # Somebody is back: a loop paused for an approval on this chat goes on.
    assert "an approval was answered" in [call.kwargs["why"] for call in released.call_args_list]


@pytest.mark.asyncio
@_TAKES
async def test_a_request_after_a_cancelled_turn_says_the_turn_had_ended(monkeypatch, takes):
    from kiro_crew.dashboard.chat_turn import deny_chokepoints

    monkeypatch.setattr(deny_chokepoints, "sel", lambda: MagicMock(), raising=False)
    client = _Recorder()
    turn = SimpleNamespace(client=client, session_key="s", slot=SimpleNamespace(agent=""))
    await _reject_after_cancel(turn, _event(takes=takes))
    [(request_id, kwargs)] = client.rejects
    assert request_id == "req-1"
    _assert_ended_reason(kwargs, takes)


# ── A steer cut short still answers with the reason its caller would have sent ──


class _StalledSteer(_Recorder):
    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.steers.append(message)
        await asyncio.Event().wait()
        return True


def _stalled_steer(surface: str, provider: _Recorder, event: AcpEvent):
    # As every caller does: the steer is told whether the caller's reject carries a reason.
    common = {"cause": DENY_CAUSE_POLICY, "reason_sent": event.takes_rejection_reason}
    if surface == "headless":
        return llm_helpers._steer_host_deny(provider, event, _RULE_LINE, **common)
    if surface == "slack":
        return slack_handler._steer_host_deny(provider, event, _RULE_LINE, audited=True, **common)
    driver = TurnDriver(provider, _QuietRenderer(), approval_mode=APPROVAL_AUTO)
    return driver._steer_host_deny(event, _RULE_LINE, audited=True, **common)


@pytest.mark.asyncio
@_TAKES
@pytest.mark.parametrize("surface", ["headless", "slack", "driver"])
async def test_a_cancelled_steer_answers_with_the_host_reason(surface, takes):
    provider = _StalledSteer()
    task = asyncio.ensure_future(_stalled_steer(surface, provider, _event(takes=takes)))
    await _cancel_mid_steer(task, provider)
    [(_, kwargs)] = provider.rejects
    assert bool(kwargs) is takes
    assert not takes or kwargs["reason"].endswith(_RULE_LINE)


async def _cancel_mid_steer(task: asyncio.Future, provider: _StalledSteer) -> None:
    try:
        await async_wait_until(
            lambda: provider.steers or task.done(), describe=lambda: "no steer was sent"
        )
        assert provider.steers, "the surface ended before it steered"
        task.cancel()
        await async_wait_until(task.done, describe=lambda: "the cancelled steer never ended")
        assert task.cancelled()
        await async_wait_until(
            lambda: provider.rejects, describe=lambda: "the cancelled steer left no reject"
        )
    finally:
        task.cancel()


@pytest.mark.asyncio
async def test_a_persons_reject_stays_bare_when_its_steer_is_cancelled():
    provider = _StalledSteer()
    ask = tool_permission.Ask(_event(takes=True), tool_permission.AcpWire(provider), "k")
    ask.deny_card_rejected = True
    notice = tool_permission.Notice(DENY_CAUSE_POLICY, _RULE_LINE)
    await _cancel_mid_steer(asyncio.ensure_future(ask.wire.refuse(ask, notice)), provider)
    assert provider.rejects == [("req-1", {})]


# ── Native Slack: a prompt that never went up, and a wake turn nothing may post ──


@pytest.mark.asyncio
@_TAKES
async def test_a_slack_prompt_that_cannot_be_posted_sends_the_host_reason(takes):
    slack, provider = MockSlackClient(), _Recorder()
    slack.post_blocks = AsyncMock(side_effect=RuntimeError("slack down"))
    with pytest.raises(RuntimeError, match="slack down"):
        await slack_handler._request_approval(slack, provider, "C1", "t1", _event(takes=takes))
    [(_, kwargs)] = provider.rejects
    assert bool(kwargs) is takes
    assert not takes or "approval prompt could not be delivered" in kwargs["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["approval_timeout", "turn_ended"])
async def test_a_slack_card_nobody_answered_names_the_hosts_cause(monkeypatch, cause):
    """The caller's audit row reads it, so the row is no person's rejection."""
    provider, slack = _Recorder(), MockSlackClient()
    slack.post_blocks = AsyncMock(return_value="ts1")
    monkeypatch.setattr(slack_handler, "_APPROVAL_TIMEOUT", 0.01)
    if cause == "turn_ended":
        monkeypatch.setattr("kiro_crew.slack.retry.post_card", AsyncMock(return_value=None))
    outcome = await slack_handler._request_approval(
        slack, provider, "C1", "t1", _event(takes=True), "sess-9"
    )
    assert outcome == slack_handler._OUTCOME_REJECTED and outcome.cause == cause


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["_ACTION_TRUST", "_ACTION_REJECT"])
async def test_a_slack_yes_that_failed_is_not_called_the_persons_no(monkeypatch, pressed):
    provider, slack = _Recorder(), MockSlackClient()
    slack.post_blocks = AsyncMock(return_value="ts1")
    monkeypatch.setattr(slack_handler, "_owner_id", "U1")
    monkeypatch.setattr(slack_handler, "sel", MagicMock())
    monkeypatch.setattr(
        slack_handler, "add_trusted_session", MagicMock(side_effect=RuntimeError("bookkeeping"))
    )
    waiting = asyncio.ensure_future(
        slack_handler._request_approval(slack, provider, "C1", "t1", _event(takes=True), "sess-9")
    )
    try:
        await async_wait_until(
            lambda: "C1:ts1" in slack_handler._pending_approvals,
            describe=lambda: "the prompt was never registered",
        )
        press = slack_handler.handle_interaction(
            "C1", "ts1", getattr(slack_handler, pressed), "U1", sessions=MagicMock()
        )
        if pressed == "_ACTION_TRUST":
            with pytest.raises(RuntimeError, match="bookkeeping"):
                await press
        else:
            await press
        await async_wait_until(
            waiting.done, describe=lambda: "the press left its waiter without an answer"
        )
        assert waiting.result() == slack_handler._OUTCOME_REJECTED
        cause = getattr(waiting.result(), "cause", "")
        assert cause == ("answer_failed" if pressed == "_ACTION_TRUST" else "")
    finally:
        waiting.cancel()
        slack_handler._pending_approvals.pop("C1:ts1", None)
    [(_, kwargs)] = provider.rejects
    if pressed == "_ACTION_TRUST":
        assert "failed while it carried out the person's approval" in kwargs["reason"]
    else:
        assert kwargs == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "batch, floor, cause",
    [
        ("a read and a write in one batch", None, DENY_CAUSE_BATCH_READ_WRITE),
        (None, "Blocked: a rule", DENY_CAUSE_POLICY),
        (None, permission_floor.REASON_GATE_UNAVAILABLE, "check_failed"),
        (None, permission_floor.REASON_NO_ALLOW_OFFERED, "no_allow_offered"),
    ],
    ids=["batch-guard", "floor", "floor-down", "no-allow"],
)
async def test_a_slack_yes_the_transport_refuses_is_not_the_persons_no(
    monkeypatch, batch, floor, cause
):
    """``approve_tool`` answers False, having told the model why; the card's row follows."""
    provider, slack = _Recorder(), MockSlackClient()
    provider.approve_tool = AsyncMock(return_value=False)
    provider.take_batch_refusal = lambda _request_id: batch
    provider.take_floor_refusal = lambda _request_id: floor
    slack.post_blocks = AsyncMock(return_value="ts1")
    monkeypatch.setattr(slack_handler, "_owner_id", "U1")
    monkeypatch.setattr(slack_handler, "sel", MagicMock())
    waiting = asyncio.ensure_future(
        slack_handler._request_approval(slack, provider, "C1", "t1", _event(takes=True), "sess-9")
    )
    try:
        await async_wait_until(
            lambda: "C1:ts1" in slack_handler._pending_approvals,
            describe=lambda: "the prompt was never registered",
        )
        pressed = await slack_handler.handle_interaction(
            "C1", "ts1", slack_handler._ACTION_APPROVE, "U1", sessions=MagicMock()
        )
        await async_wait_until(
            waiting.done, describe=lambda: "the press left its waiter without an answer"
        )
        outcome = waiting.result()
    finally:
        waiting.cancel()
        slack_handler._pending_approvals.pop("C1:ts1", None)
    assert pressed == slack_handler._ACTION_REJECT
    assert outcome == slack_handler._OUTCOME_REJECTED and outcome.cause == cause
    assert provider.rejects == [], "the transport answered the request itself"


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["_ACTION_TRUST", "_ACTION_REJECT"])
async def test_a_failed_yes_on_a_helpers_slack_card_is_not_the_persons_no(monkeypatch, pressed):
    """A sub-agent's card in Slack: the waiting run answers the wire, not the press."""
    client, slack = _Recorder(), MockSlackClient()
    slack.post_blocks = AsyncMock(return_value="ts1")
    gateway = _make_gateway()
    gateway.slack, gateway.dashboard_state = slack, None
    gateway.sessions.get_channel = MagicMock(return_value="C1")
    gateway.sessions.get_thread = MagicMock(return_value="1775113012.860459")
    monkeypatch.setattr(slack_handler, "_owner_id", "U1")
    monkeypatch.setattr(slack_handler, "sel", MagicMock())
    monkeypatch.setattr(
        slack_handler, "add_trusted_session", MagicMock(side_effect=RuntimeError("bookkeeping"))
    )
    ask = gateway._interactive_approval("subagent")
    waiting = asyncio.ensure_future(
        llm_helpers._resolve_permission(
            client,
            _event(takes=True),
            llm_helpers.ToolApprovalPolicy.HOOK_BASED,
            None,
            on_tool_approval=lambda event: ask(event, "1775113012.860459"),
        )
    )
    try:
        await async_wait_until(
            lambda: "C1:ts1" in slack_handler._pending_approvals or waiting.done(),
            describe=lambda: "the prompt was never registered",
        )
        press = slack_handler.handle_interaction(
            "C1", "ts1", getattr(slack_handler, pressed), "U1", sessions=MagicMock()
        )
        if pressed == "_ACTION_TRUST":
            with pytest.raises(RuntimeError, match="bookkeeping"):
                await press
        else:
            await press
        await async_wait_until(
            waiting.done, describe=lambda: "the press left its waiter without an answer"
        )
        assert waiting.result() is False
    finally:
        waiting.cancel()
        slack_handler._pending_approvals.pop("C1:ts1", None)
    if pressed == "_ACTION_TRUST":
        reason = _assert_reason_agrees_with_notice(client, True)
        assert "failed while it carried out the person's approval" in reason
    else:
        _assert_bare(client)


@pytest.mark.asyncio
@_TAKES
async def test_a_wake_turn_being_ended_says_so(monkeypatch, takes):
    monkeypatch.setattr(slack_handler, "sel", lambda: MagicMock())
    provider = _Recorder()
    turn = SimpleNamespace(session_key="slack:t1")
    await wake_turns._refuse(turn, provider, _event(takes=takes), "wake_turn_held")
    [(_, kwargs)] = provider.rejects
    _assert_ended_reason(kwargs, takes)


# ── The transports ──


def _result_frames(proc) -> list[dict]:
    frames = [json.loads(call.args[0].decode()) for call in proc.stdin.write.call_args_list]
    return [frame["result"] for frame in frames if "result" in frame]


def _stray_request(session_id: str, deny_kind: str = "reject_once") -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "id": 55,
            "method": "session/request_permission",
            "params": {
                "sessionId": session_id,
                "toolCall": {"toolCallId": "tc-9", "title": "Running: ls"},
                "options": [
                    {"optionId": "accept", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "reject", "name": "Deny", "kind": deny_kind},
                ],
            },
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO])
@pytest.mark.parametrize("path", ["drained", "unroutable"])
@pytest.mark.parametrize("deny_kind", ["reject_once", "reject_always"])
async def test_a_request_nobody_was_reading_is_not_called_the_users(backend, path, deny_kind):
    rt, _, proc = _make_runtime()
    rt._acp_backend = backend
    rt._audit_denied_off_loop = MagicMock()
    if path == "unroutable":
        await rt._answer_unroutable_permission(_stray_request("ghost", deny_kind), "ghost")
    else:
        queue = _register(rt, "sA")["sA"]
        handle = AcpSessionHandle("sA", queue, rt)
        handle._audit_handle_reject = MagicMock()
        rt.send_request = AsyncMock(side_effect=RuntimeError("stop after the drain"))
        queue.put_nowait(_stray_request("sA", deny_kind))
        with pytest.raises(RuntimeError, match="stop after the drain"):
            async for _ in handle.prompt("hi"):
                pass
    [sent] = _result_frames(proc)
    assert sent["outcome"] == {"outcome": "selected", "optionId": "reject"}
    # KAS reads a reason on its one-time Deny only.
    if backend == ACP_BACKEND_KAS and deny_kind == "reject_once":
        assert _UNROUTABLE_CLAUSE in sent["_meta"]["kiro"]["rejectionReason"]
    else:
        assert "_meta" not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("routing", "told"),
    [
        ("workflow_sink_error", "workflow handling failed"),
        ("roster_overflow_auto_reject", "more helper sessions are open"),
    ],
)
async def test_an_unroutable_request_says_what_kept_it_from_a_person(routing, told):
    rt, _, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._audit_denied_off_loop = MagicMock()
    await rt._answer_unroutable_permission(_stray_request("ghost"), "ghost", reason=routing)
    [sent] = _result_frames(proc)
    reason = sent["_meta"]["kiro"]["rejectionReason"]
    assert told in reason and _ENDED_CLAUSE not in reason


@pytest.mark.asyncio
async def test_an_approval_with_no_allow_to_send_says_the_host_refused(monkeypatch):
    monkeypatch.setattr(session_handle_permissions, "offered_allow_id", lambda *a, **kw: None)
    monkeypatch.setattr(permission_floor, "refusal_for", lambda event, **kw: None)
    rt, _, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    handle = AcpSessionHandle("sA", _register(rt, "sA")["sA"], rt)
    event = _event(takes=True)
    handle._permission_options["req-1"] = {"once": "accept", "reject": "reject"}
    handle._permission_gate_events["req-1"] = event
    assert await handle.approve_tool("req-1") is False
    [sent] = _result_frames(proc)
    assert sent["outcome"]["optionId"] == "reject"
    assert "offered no way to allow this one call" in sent["_meta"]["kiro"]["rejectionReason"]


@pytest.mark.asyncio
@_TAKES
@pytest.mark.parametrize("refusal", ["reused_call_id", "zero_tools"])
async def test_a_client_transport_refusal_sends_the_host_reason(takes, refusal):
    client = _Recorder()
    client._session_id = "sA"
    client._audit_spec_restriction = MagicMock()
    client._enforces_zero_tool_ban = True
    client.backend = ACP_BACKEND_KAS
    event = _event(takes=takes)
    event.tool_call_id_reused = refusal == "reused_call_id"
    check = (
        AcpClient._refuse_reused_call_id
        if refusal == "reused_call_id"
        else AcpClient._deny_zero_tools
    )
    assert await check(client, event) is True
    [(_, kwargs)] = client.rejects
    assert bool(kwargs) is takes
    wanted = "call id was already used" if refusal == "reused_call_id" else '"tools": []'
    assert not takes or wanted in kwargs["reason"]


# ── No new bare reject ──

#: Every reject in ``src`` that sends no reason, by enclosing function: how many, and why
#: the bare reject is right there. A new host refusal passes ``**host_reject_kwargs``.
_BARE_REJECTS = {
    "acp/client_permissions.py:approve_tool": (1, "a Mimo Code or opencode session"),
    "acp/client_permissions.py:_refuse_identity_drift": (3, "Copilot and goose only"),
    "acp/client_permissions.py:_tripwire_governed_mcp": (1, "a Mimo Code or opencode session"),
    "acp/session_handle_permissions.py:approve_tool": (1, "no recorded request to read"),
    "acp/session_provider_permissions.py:reject_tool": (1, "forwards what it was given"),
    "providers/acp.py:reject_tool": (1, "forwards what it was given"),
    "cli_chat.py:_answer_permission": (1, "the person said no"),
    "llm_helpers_parts/tool_approval.py:_resolve_permission": (1, "the person said no"),
    "slack/handler_runtime/permission_ladder.py:handle_interaction": (1, "the person pressed Deny"),
}


#: The calls that answer a request with a reject.
_REJECTS = frozenset({"reject_tool", "_reject_orphaned_tool"})


def _bare_rejects() -> Counter[str]:
    src = Path(llm_helpers.__file__).parent
    found: Counter[str] = Counter()
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not any(f"{name}(" in text for name in _REJECTS):
            continue
        tree = ast.parse(text)
        defs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", getattr(node.func, "id", "")) in _REJECTS
                and not any(kw.arg in (None, "reason", "reject_kwargs") for kw in node.keywords)
            ):
                owner = max(
                    (d for d in defs if d.lineno <= node.lineno <= (d.end_lineno or 0)),
                    key=lambda d: d.lineno,
                )
                found[f"{path.relative_to(src).as_posix()}:{owner.name}"] += 1
    return found


def test_every_reject_without_a_reason_is_a_persons_or_not_kas():
    assert _bare_rejects() == {where: count for where, (count, _why) in _BARE_REJECTS.items()}


def test_the_stray_request_helper_matches_the_shared_shape():
    # The frames above stand for what the runtime tests feed: same method, same id field.
    assert _stray_request("sA").method == _permission_msg(55).method
