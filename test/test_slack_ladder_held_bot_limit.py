"""What the native Slack ladder's own rungs answer of a held call.

A held call is under a moved Bot's limit its worker could not carry exactly
(``mate_held_rules``) or one no rule may approve (``person_ask``). YOLO answers a
Bot's limit; on every other rung that would approve on its own (a hook grant by name,
the spawn rung, ``auto`` approval, a trusted session) such a call still reaches the
interactive prompt. A call no held limit covers is approved by each rung.
An organisation's ``ask`` reaches the prompt past YOLO too, and a Kiro Agent plan
handoff is held only past the hook and spawn rungs.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import mate_held_rules
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.slack import handler


def _turn(approval_mode: str, context_builder=None) -> handler._SlackTurn:
    turn = handler._SlackTurn.__new__(handler._SlackTurn)
    for name, value in {
        "slack": MagicMock(),
        "channel": "C1",
        "reply_ts": "1.2",
        "approval_mode": approval_mode,
        "context_builder": context_builder,
        "session_key": "slack:1.2",
        "user_id": "U1",
        "_agent": "zxc",
        "answer": MagicMock(
            accumulated="",
            prepare_for_approval=AsyncMock(),
            resume_after_approval=AsyncMock(),
            on_tool_rejected=AsyncMock(),
            on_notice=AsyncMock(),
        ),
        "task": MagicMock(),
    }.items():
        setattr(turn, name, value)
    return turn


def _rung(monkeypatch, rung: str) -> handler._SlackTurn:
    """A turn on which exactly *rung* would approve the call on its own."""
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: rung == "yolo")
    monkeypatch.setattr(handler, "is_session_trusted", lambda key: rung == "trust")
    monkeypatch.setattr(handler, "_should_auto_approve_spawn", lambda cb, ev: rung == "spawn")
    builder = None
    if rung == "hook":
        verdict = SimpleNamespace(action=handler.TOOL_AUTO_APPROVE, reason="")

        async def gate(fn, *args, **kwargs):
            return verdict

        monkeypatch.setattr(handler, "run_in_tool_gate_pool", gate)
        monkeypatch.setattr(handler.name_grant, "refusal_for_event", AsyncMock(return_value=None))
        builder = MagicMock()
    mode = handler.APPROVAL_AUTO if rung == "auto" else handler.APPROVAL_INTERACTIVE
    return _turn(mode, builder)


@pytest.mark.asyncio
@pytest.mark.parametrize("rung", ["hook", "spawn", "auto", "trust", "yolo"])
@pytest.mark.parametrize("held", [True, False])
async def test_every_auto_rung_but_yolo_asks_for_a_held_call_and_approves_the_rest(
    monkeypatch, rung, held
):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: ["deny shell"] if held else [])
    monkeypatch.setattr(handler, "sel", MagicMock())
    prompt = AsyncMock(return_value=False)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()
    event = LLMEvent(kind=EVENT_PERMISSION_REQUEST, title="Run: ls", request_id="r1")

    await handler._answer_permission_request(_rung(monkeypatch, rung), client, event)

    if held and rung != "yolo":
        client.approve_tool.assert_not_awaited()
        prompt.assert_awaited_once()
        assert prompt.await_args.kwargs["requester"] == "U1"  # the prompt names its asker
    else:
        client.approve_tool.assert_awaited_once_with("r1")
        prompt.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("rung", ["hook", "spawn", "auto", "trust", "yolo"])
@pytest.mark.parametrize("edition", ["lts", "oss"])
@pytest.mark.parametrize("tool_id", ["web_fetch", "disclose_context"])
async def test_an_org_ask_on_a_kas_web_call_reaches_the_prompt_on_every_auto_rung(
    monkeypatch, rung, edition, tool_id
):
    """``web_ask_rule``: in LTS no auto rung answers KAS's ask on an organisation's web
    rule; an ``oss`` build approves it on that rung as before."""
    from kiro_crew import web_ask_rule

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    monkeypatch.setattr(web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: edition == "lts"))
    monkeypatch.setattr(handler, "sel", MagicMock())
    prompt = AsyncMock(return_value=False)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Fetching https://example.com",
        request_id="r1",
        harness_tool_id=tool_id,
        kas_builtin_ids=True,
        kas_managed_ask=True,
    )

    await handler._answer_permission_request(_rung(monkeypatch, rung), client, event)

    if edition == "lts":
        client.approve_tool.assert_not_awaited()
        prompt.assert_awaited_once()
    else:
        client.approve_tool.assert_awaited_once_with("r1")
        prompt.assert_not_awaited()


def _plan_handoff() -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Approve the workflow plan",
        request_id="r1",
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rung", ["auto", "trust", "yolo"])
async def test_auto_trust_or_yolo_answers_a_kas_plan_handoff(monkeypatch, rung):
    """``person_ask.held_past_trust``: the ``auto`` mode, a trusted session and YOLO
    approve a Kiro Agent workflow plan handoff like any other call."""
    # Given: a Slack turn under ``auto``, a trusted session or YOLO
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    monkeypatch.setattr(handler, "sel", MagicMock())
    prompt = AsyncMock(return_value=False)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()

    # When: KAS asks to approve a workflow plan
    await handler._answer_permission_request(_rung(monkeypatch, rung), client, _plan_handoff())

    # Then: it goes ahead, and nobody is asked
    client.approve_tool.assert_awaited_once_with("r1")
    prompt.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("rung", ["hook", "spawn"])
async def test_a_kas_plan_handoff_reaches_the_prompt_past_a_hook_or_spawn_rule(monkeypatch, rung):
    """``person_ask``: neither a hook's auto-approve nor the spawn rule answers a Kiro
    Agent workflow plan handoff, in any build;
    ``test_every_auto_rung_but_yolo_asks_for_a_held_call_and_approves_the_rest`` shows
    each rung approving an ordinary call."""
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    monkeypatch.setattr(handler, "sel", MagicMock())
    prompt = AsyncMock(return_value=False)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()

    await handler._answer_permission_request(_rung(monkeypatch, rung), client, _plan_handoff())

    client.approve_tool.assert_not_awaited()
    prompt.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_hook_deny_still_refuses_a_kas_plan_handoff(monkeypatch):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    monkeypatch.setattr(handler, "sel", MagicMock())
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    verdict = SimpleNamespace(action=handler.TOOL_DENY, reason="blocked by policy", tier="")

    async def gate(fn, *args, **kwargs):
        return verdict

    monkeypatch.setattr(handler, "run_in_tool_gate_pool", gate)
    client = MagicMock(supports_refusal_steer=False)
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()

    await handler._answer_permission_request(
        _turn(handler.APPROVAL_AUTO, MagicMock()), client, _plan_handoff()
    )

    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited_once_with("r1")
    prompt.assert_not_awaited()
