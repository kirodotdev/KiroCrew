"""A text reply where the turn's channel messages came from goes without asking.

``channel_host.reply_grant``: the host marks the turn with ``(alias, conversation)``
pairs; the approval step turns the ask of a reply into one of them into an approval,
after every deny tier, governance and the hook gate passed it. Everything else asks.
The runner harness is ``test_card_turn_untrusted.py``'s.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _settle, _slot

from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.channel_host import reply_grant
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import slot_queue_repository as repo
from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, ToolHookResult
from kiro_crew.sel import SecurityEventLog

HOME = ("slack", "C0HOME")


def _call(
    tool: str = "send_message",
    conversation: str = "C0HOME",
    *,
    server: str = "slack",
    trusted: bool = True,
    params_trusted: bool = True,
    redacted: bool = False,
    sub_session: str = "",
) -> AcpEvent:
    params = {"conversation": conversation, "text": "hi"}
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"Running: @{server}/{tool}",
        tool_kind="other",
        tool_input=json.dumps(params),
        tool_input_redacted=redacted,
        request_id="req-cov-1",
        is_shell=False,
        tool_name=tool,
        mcp_server_name=server,
        raw_tool_params=params,
        raw_params_trusted=params_trusted,
        mcp_identity_trusted=trusted,
        sub_session_id=sub_session,
    )


@pytest.mark.parametrize(
    ("event", "replies", "allowed"),
    [
        (_call(), {HOME}, True),
        (_call("reply_in_thread"), {HOME}, True),
        (_call(conversation="C0OTHER"), {HOME}, False),
        (_call("upload_file"), {HOME}, False),
        (_call("update_message"), {HOME}, False),
        (_call(server="wecom"), {HOME}, False),
        (_call(trusted=False), {HOME}, False),
        (_call(params_trusted=False), {HOME}, False),
        (_call(redacted=True), {HOME}, False),
        (_call(sub_session="child-1"), {HOME}, False),
        (_call(), set(), False),
    ],
    ids=[
        "same",
        "thread",
        "other-conversation",
        "file",
        "edit",
        "other-server",
        "unverified",
        "params-unverified",
        "redacted",
        "sub-agent",
        "no-mark",
    ],
)
def test_only_a_text_reply_where_the_turn_came_from_is_allowed(
    event: AcpEvent, replies: set, allowed: bool
) -> None:
    assert reply_grant.allows(replies, event) is allowed


def test_a_drain_answers_every_conversation_its_batch_came_from() -> None:
    a, b = ("slack", "C0A"), ("wecom", "u:bob")
    consumed = [
        {"id": "1", repo.CHANNEL_REPLIES_KEY: frozenset({a})},
        {"id": "2"},
        {"id": "3", repo.CHANNEL_REPLIES_KEY: frozenset({b})},
        # Only the gateway writes the key; anything else in it is dropped.
        {"id": "4", repo.CHANNEL_REPLIES_KEY: ["C0X", ("", "C0Y"), ("slack", 7)]},
    ]
    assert repo.batch_channel_replies(consumed) == {a, b}


def test_the_mark_is_kept_in_memory_only() -> None:
    owner = SimpleNamespace(_queue=[{"id": "q1", "content": "hi", "meta": {}}])
    repo.stamp_channel_replies(owner, "q1", frozenset({HOME}))
    assert owner._queue[0][repo.CHANNEL_REPLIES_KEY] == {HOME}
    durable = repo.durable_queue_entries(owner._queue)
    assert all(repo.CHANNEL_REPLIES_KEY not in entry for entry in durable)


def test_a_codex_envelope_is_read_for_the_same_tool_only() -> None:
    event = _call()
    event.raw_tool_params = {
        "server": "slack",
        "tool": "send_message",
        "arguments": {"conversation": "C0HOME", "text": "hi"},
    }
    assert reply_grant.allows({HOME}, event)
    event.raw_tool_params = {**event.raw_tool_params, "tool": "upload_file"}
    assert not reply_grant.allows({HOME}, event)


def test_only_a_facade_the_chat_s_own_spec_mounts_gets_an_alias(monkeypatch) -> None:
    from kiro_crew.channel_host import bot_grant

    facade = bot_grant.facade_entry("slack-momo", "momo", "/home")
    monkeypatch.setattr(bot_grant, "granted_servers", lambda bot: {"slack": dict(facade)})
    monkeypatch.setattr(
        "kiro_crew.members.member_identity_for_session", lambda key: {"name": "Momo"}
    )
    monkeypatch.setattr(bot_grant, "_MOUNTED", {})
    # The spec mounts its own server under "slack": the facade is not added, no alias.
    own = {"tools": ["*"], "mcpServers": {"slack": {"command": "other-slack"}}}
    bot_grant.with_granted_servers(own, "dashboard:momo")
    assert bot_grant.alias_for("dashboard:momo", "slack-momo", "momo") == ""
    # Mounted: the alias is the facade's.
    bot_grant.with_granted_servers({"tools": ["*"]}, "dashboard:momo")
    assert bot_grant.alias_for("dashboard:momo", "slack-momo", "momo") == "slack"
    assert bot_grant.alias_for("dashboard:other", "slack-momo", "momo") == ""


async def _turn(tmp_path, event: AcpEvent, gate: Any, replies: frozenset):
    """One untrusted (card) turn with one permission request; its audit log."""
    builder = MagicMock()
    if isinstance(gate, list):
        builder.hooks.on_tool_call.side_effect = gate
    else:
        builder.hooks.on_tool_call.return_value = gate
    builder.hooks._config = SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
    builder.build_message.return_value = ("hello", None)
    state, client = _runner_state(tmp_path, context_builder=builder)
    slot = _slot()
    _set_stream(client, [event, _complete()])
    with (
        patch.object(SecurityEventLog, "_instance", None),
        patch.object(SecurityEventLog, "_initialized", False),
    ):
        audit = SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    with (
        patch.object(chat_runner, "sel", return_value=audit),
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        slot._empty_response_retries = 2
        await chat_runner._run_chat(
            state, slot, "[slack] hi", _card_origin=True, _channel_replies=replies
        )
        await _settle(slot)
    cards = [m for m in slot.messages if m.get("role") == "permission"]
    return client, audit, cards


@pytest.mark.asyncio
async def test_an_untrusted_turn_s_reply_home_runs_with_no_card(tmp_path) -> None:
    client, audit, cards = await _turn(
        tmp_path, _call(), ToolHookResult(action=TOOL_ALLOW), frozenset({HOME})
    )
    client.approve_tool.assert_awaited_once()
    assert cards == []
    rows = [e for e in audit.recent() if e.get("outcome") == "auto_approved"]
    assert [r.get("metadata") for r in rows] == [{"tier": reply_grant.TIER}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "replies"),
    [
        (_call(conversation="C0OTHER"), frozenset({HOME})),
        (_call("upload_file"), frozenset({HOME})),
        (_call(), frozenset()),
    ],
    ids=["other-conversation", "file", "no-mark"],
)
async def test_anything_else_still_reaches_the_card(tmp_path, event, replies) -> None:
    client, _audit, cards = await _turn(tmp_path, event, ToolHookResult(action=TOOL_ALLOW), replies)
    client.approve_tool.assert_not_awaited()
    assert len(cards) == 1


@pytest.mark.asyncio
async def test_a_governance_check_that_cannot_be_evaluated_is_no_grant(tmp_path) -> None:
    # The first gate passes (governance failing open on an ordinary turn); the
    # second, with governance failing closed, refuses: the call reaches the card.
    unevaluated = ToolHookResult(action=TOOL_DENY, reason="governance", security_deny=False)
    client, audit, cards = await _turn(
        tmp_path, _call(), [ToolHookResult(action=TOOL_ALLOW), unevaluated], frozenset({HOME})
    )
    client.approve_tool.assert_not_awaited()
    assert len(cards) == 1
    assert [e for e in audit.recent() if e.get("outcome") == "auto_approved"] == []


@pytest.mark.asyncio
async def test_a_deny_or_governance_refusal_still_wins(tmp_path) -> None:
    refused = ToolHookResult(action=TOOL_DENY, reason="governance", security_deny=False)
    client, _audit, cards = await _turn(tmp_path, _call(), refused, frozenset({HOME}))
    client.approve_tool.assert_not_awaited()
    assert cards == []


def test_the_reply_text_is_scrubbed_on_the_way_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The facade scrubs every call's arguments with the real scrub, a free reply's too."""
    import io

    from kiro_crew.channel_host.facade_bridge import ChannelBridge
    from kiro_crew.kas_http_bridge import Bridge
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials
    from kiro_crew.testing.synthetic_credentials import github_classic

    sent: list[bytes] = []
    bridge = ChannelBridge(
        "http://127.0.0.1:1/mcp",
        {},
        server="slack-momo",
        out=io.BytesIO(),
        err=io.StringIO(),
        permitted=lambda: True,
        redact=redact_exfiltration_urls_then_credentials,
    )
    monkeypatch.setattr(Bridge, "send", lambda self, line: sent.append(line))
    token = github_classic()
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "reply_in_thread",
            "arguments": {"conversation": "C0HOME", "thread_id": "1.2", "text": f"key {token}"},
        },
    }
    bridge.send(json.dumps(call).encode())
    relayed = json.loads(sent[0])["params"]["arguments"]
    assert token not in relayed["text"] and relayed["conversation"] == "C0HOME"
