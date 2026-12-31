"""A held irreversible cloud command's Slack and channel cards show the high-risk line.

``security.soft_confirm`` holds the call for a person on every card. The dashboard
card draws its own warning (``SoftConfirmWarning``); a Slack card (the transport
renderer, the native handler's ladder, a relayed sub-agent prompt) and a channel
card draw it as text with the catalog row's reason. An ordinary command's card is
drawn as before. Each surface is driven through its real entry point with fakes for
Slack, the provider and the channel.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _permission
from test_channel_blocked_tools import _open_gates
from test_messaging_driver import _ScriptedProvider
from test_slack_ladder_held_bot_limit import _rung
from test_slack_renderer import _RecSlack

from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent
from kiro_crew.security import soft_confirm

#: A row of the shipped catalog, and a read the catalog leaves alone.
_HELD = "aws s3 rb s3://made-up-bucket --force"
_ORDINARY = "aws s3 ls"
_LINE = "High risk: this cloud command cannot be undone."


@pytest.fixture(autouse=True)
def _no_row_turned_off():
    soft_confirm.reset_cache()
    off = soft_confirm.OffState(all_off=False, off_ids=frozenset(), on_ids=frozenset())
    with patch.object(soft_confirm, "off_state", return_value=off):
        yield
    soft_confirm.reset_cache()


def _shell(command: str) -> LLMEvent:
    return _permission(title=command, tool_input=json.dumps({"command": command}), request_id="r1")


def _assert_line(text: str, command: str) -> None:
    row = soft_confirm.matching_row(command)
    if command == _HELD:
        assert row is not None and row.why
        assert _LINE in text and row.why in text, text
    else:
        assert row is None and "cannot be undone" not in text, text


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [_HELD, _ORDINARY], ids=["held", "ordinary"])
async def test_the_slack_transport_card(monkeypatch, command) -> None:
    """``messaging/driver.py`` -> ``SlackRenderer.on_prompt_choice``'s blocks."""
    from kiro_crew.messaging import driver as driver_mod
    from kiro_crew.messaging.driver import TurnDriver
    from kiro_crew.slack.renderer import SlackRenderer

    monkeypatch.setattr(driver_mod.name_grant, "refusal_for_event", AsyncMock(return_value=None))
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", None, reactions_enabled=False)
    provider = _ScriptedProvider([_shell(command), LLMEvent(kind=EVENT_COMPLETE)])

    async def decider(event) -> bool:
        return False

    await TurnDriver(provider, renderer, decider=decider, soft_confirm_yolo=lambda: False).run("hi")

    (blocks,) = [
        kw["blocks"]
        for method, kw in slack.calls
        if method == "post_blocks" and any(b["type"] == "actions" for b in kw["blocks"])
    ]
    _assert_line(json.dumps(blocks, ensure_ascii=False), command)
    assert provider.approved == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [_HELD, _ORDINARY], ids=["held", "ordinary"])
async def test_the_native_slack_card(monkeypatch, command) -> None:
    """``slack/handler_runtime/permission_ladder.py`` -> ``_request_approval``'s blocks."""
    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "sel", MagicMock())
    slack = MagicMock()
    slack.post_blocks = AsyncMock(side_effect=RuntimeError("stop after the post"))
    turn = _rung(monkeypatch, "none")
    turn.slack = slack
    client = MagicMock()
    client.reject_tool = AsyncMock()

    with pytest.raises(RuntimeError):
        await handler._answer_permission_request(turn, client, _shell(command))

    blocks = slack.post_blocks.await_args.args[1]
    _assert_line(json.dumps(blocks, ensure_ascii=False), command)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [_HELD, _ORDINARY], ids=["held", "ordinary"])
async def test_the_relayed_slack_card(command) -> None:
    """``slack/gateway_runtime/turn_approvals.py``: a sub-agent of a dashboard chat."""
    from test_slack_approval_requester import _answered, _gateway

    gateway = _gateway()
    with (
        patch("kiro_crew.slack.handler.is_yolo_mode", return_value=False),
        patch("kiro_crew.slack.handler._PendingApproval", return_value=_answered("rejected")),
    ):
        approve = gateway._interactive_approval("subagent")
        assert await approve(_shell(command), "dashboard:made-up-chat") is False

    blocks = gateway.slack.post_blocks.await_args.args[1]
    _assert_line(json.dumps(blocks, ensure_ascii=False), command)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [_HELD, _ORDINARY], ids=["held", "ordinary"])
async def test_the_channel_card(monkeypatch, command) -> None:
    """``channel.py``: an agent in a dashboard channel asks on its card."""
    from kiro_crew.channel import _stream_task

    _open_gates(monkeypatch)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    agent = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name="made-up-agent",
        session_key="channel:made-up",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
        _pending_approval_person_only=False,
    )
    cards: list[str] = []

    async def post(agent_id, prose, **kwargs):
        if kwargs.get("msg_type") == "approval":
            cards.append(prose)
            agent._approval_future.set_result("rejected")

    channel = SimpleNamespace(id="c1", trusted=False, members={}, _broadcast=MagicMock(), post=post)

    async def stream(message):
        yield _shell(command)
        yield SimpleNamespace(kind=EVENT_COMPLETE)

    client = SimpleNamespace(
        stream=stream, approve_tool=AsyncMock(), reject_tool=AsyncMock(), steer=AsyncMock()
    )

    await _stream_task(agent, channel, client, "hi")

    (prose,) = cards
    _assert_line(prose, command)
    client.approve_tool.assert_not_awaited()
