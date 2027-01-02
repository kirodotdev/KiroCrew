"""A text reply where the turn's channel message came from goes without asking.

``channel_host.reply_grant``: the host marks the turn with ``(server, bot,
conversation)``; the approval step turns the ask of a reply there, through the facade
the asking client mounted for that server and Bot, into an approval, after every deny
tier, governance and the hook gate passed it. Everything else asks. The runner harness
is ``test_card_turn_untrusted.py``'s.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _settle, _slot
from test_crew_api_app_chat_loaders import app_chat, app_chat_session  # noqa: F401

from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.channel_host import reply_grant
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import slot_queue_repository as repo
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, TOOL_DENY, ToolHookResult
from kiro_crew.sel import SecurityEventLog

HOME = ("slack-momo", "momo", "C0HOME")
#: The facade the asking client mounted under the alias ``slack``.
MOUNTED = {"slack": ("slack-momo", "momo")}


def _home() -> str:
    from kiro_crew.config.paths import data_home

    return str(data_home())


def _element(alias: str = "slack", server: str = "slack-momo", bot: str = "momo") -> dict:
    """The MCP array element a session-array client was sent for a facade: its env as
    name and value pairs, as the array carries it."""
    from kiro_crew.channel_host import bot_grant

    entry = bot_grant.facade_entry(server, bot, _home())
    pairs = [{"name": k, "value": v} for k, v in entry["env"].items()]
    return {"name": alias, **entry, "env": pairs, "type": "stdio"}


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
        # Mounted under the alias, but for another Bot or another server.
        (_call(server="slack"), {("slack-momo", "nana", "C0HOME")}, False),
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
        "another-bot",
    ],
)
def test_only_a_text_reply_where_the_turn_came_from_is_allowed(
    event: AcpEvent, replies: set, allowed: bool
) -> None:
    assert reply_grant.allows(replies, event, MOUNTED) is allowed


def test_a_server_of_the_chat_s_own_under_the_alias_gets_nothing() -> None:
    # The client mounted its own "slack", not the facade: the reply asks.
    own = SimpleNamespace(_session_mcp_cache=[{"name": "slack", "command": "other-slack"}])
    assert reply_grant.mounted_facades(own) == {}
    assert not reply_grant.allows({HOME}, _call(), reply_grant.mounted_facades(own))


def test_the_facades_are_read_from_the_asking_client() -> None:
    from kiro_crew.channel_host import bot_grant

    array = SimpleNamespace(_session_mcp_cache=[_element(), {"name": "x", "command": "y"}])
    assert reply_grant.mounted_facades(array) == MOUNTED
    # Through a provider: its client's array, and the server list a KAS handle recorded
    # once the session's array was final (where KAS hoists the servers).
    provider = SimpleNamespace(_client=SimpleNamespace(_session_mcp_cache=[_element()]))
    assert reply_grant.mounted_facades(provider) == MOUNTED
    hoisted = SimpleNamespace(_handle=SimpleNamespace(_mcp_wire_servers=[_element()]))
    assert reply_grant.mounted_facades(hoisted) == MOUNTED
    # A facade of another gateway's data home is not this one's.
    other = _element()
    other["env"] = [{"name": "KIROCREW_HOME", "value": "/elsewhere"}]
    assert reply_grant.mounted_facades(SimpleNamespace(_session_mcp_cache=[other])) == {}
    kas = SimpleNamespace(
        kas_registered_agents=[
            {
                "id": "mate",
                "mcpServers": {"slack": bot_grant.facade_entry("slack-momo", "momo", _home())},
            },
            {"id": "other", "mcpServers": {"slack": {"command": "own"}}},
        ],
        kas_projected_agent="mate",
        kas_active_mode_id="",
    )
    assert reply_grant.mounted_facades(kas) == MOUNTED
    # A cold array cache is never resolved here, and a harness with neither mounts none.
    assert reply_grant.mounted_facades(SimpleNamespace(_session_mcp_cache=None)) == {}
    assert reply_grant.mounted_facades(object()) == {}


def test_a_session_records_the_array_it_sent_for_the_reply_check() -> None:
    from kiro_crew.acp import session_handle_mcp

    handle = SimpleNamespace(_session_id="s-1")
    session_handle_mcp.record_mcp_launches(handle, {}, [_element()])
    assert handle._mcp_wire_servers == [_element()]
    assert reply_grant.mounted_facades(SimpleNamespace(_handle=handle)) == MOUNTED
    # A load re-declares the servers: the record follows it.
    session_handle_mcp.record_mcp_launches(handle, {}, None)
    assert reply_grant.mounted_facades(SimpleNamespace(_handle=handle)) == {}


def test_a_kas_facade_started_through_the_launcher_is_read_from_its_snapshot() -> None:
    from kiro_crew.acp import kas_env_launch
    from kiro_crew.channel_host import bot_grant

    facade = bot_grant.facade_entry("slack-momo", "momo", _home())
    shim = kas_env_launch.launch_through_shim(
        dict(facade), session_key="dashboard:momo", agent_id="mate", server="slack", env={}
    )
    assert bot_grant.facade_of(shim, _home()) is None  # the launcher hides the arguments
    kas = SimpleNamespace(
        kas_registered_agents=[{"id": "mate", "mcpServers": {"slack": shim}}],
        kas_projected_agent="mate",
        kas_active_mode_id="",
    )
    assert reply_grant.mounted_facades(kas) == MOUNTED
    # Hoisted to the session array, its env as name and value pairs, out of the entry.
    pairs = [{"name": k, "value": v} for k, v in shim["env"].items()]
    element = {"name": "slack", **shim, "env": pairs, "type": "stdio"}
    hoisted = SimpleNamespace(_handle=SimpleNamespace(_mcp_wire_servers=[element]))
    assert reply_grant.mounted_facades(hoisted) == MOUNTED
    # A reference naming another server's snapshot proves nothing.
    args = list(shim["args"])
    args[args.index("--server") + 1] = "other"
    kas.kas_registered_agents = [{"id": "mate", "mcpServers": {"slack": {**shim, "args": args}}}]
    assert reply_grant.mounted_facades(kas) == {}
    # Another executable that keeps the launcher's arguments is not the launcher.
    wrapped = {**shim, "command": "/usr/bin/env"}
    kas.kas_registered_agents = [{"id": "mate", "mcpServers": {"slack": wrapped}}]
    assert reply_grant.mounted_facades(kas) == {}
    # Nor is one with an argument more.
    longer = {**shim, "args": [*shim["args"], "--extra"]}
    kas.kas_registered_agents = [{"id": "mate", "mcpServers": {"slack": longer}}]
    assert reply_grant.mounted_facades(kas) == {}


@pytest.mark.xfail(strict=True, reason="deferred to #59970: pi's facade identity is not read")
def test_pi_s_verified_facade_reply_goes_free() -> None:
    # Pi names the verified server and tool in connection_mcp_identity, and its
    # handoff keeps server names only.
    event = _call(server="")
    event.connection_mcp_identity = ("slack", "send_message")
    pi = SimpleNamespace(_pi_mcp_server_names=("slack",))
    assert reply_grant.allows({HOME}, event, reply_grant.mounted_facades(pi))


def test_a_batch_has_one_destination_or_none() -> None:
    a, b = ("slack-momo", "momo", "C0A"), ("wecom-momo", "momo", "u:bob")
    one = [{"id": "1", repo.CHANNEL_REPLIES_KEY: frozenset({a})}] * 2
    assert repo.batch_channel_replies(one) == {a}
    mixed = [
        {"id": "1", repo.CHANNEL_REPLIES_KEY: frozenset({a})},
        {"id": "2", repo.CHANNEL_REPLIES_KEY: frozenset({b})},
    ]
    assert repo.batch_channel_replies(mixed) == frozenset()
    assert repo.batch_channel_replies([*one, {"id": "3"}]) == frozenset()
    # Only the gateway writes the key; anything else in it is dropped.
    junk = [{"id": "4", repo.CHANNEL_REPLIES_KEY: ["C0X", ("", "a", "b"), ("s", "b", 7)]}]
    assert repo.batch_channel_replies(junk) == frozenset()


def test_a_merge_run_ends_where_the_reply_destination_changes() -> None:
    from kiro_crew.dashboard.chat_utils_injected_rows import _dequeue_next_message

    a, b = frozenset({("slack-momo", "momo", "C0DM")}), frozenset({("slack-momo", "momo", "C0CH")})
    slot = _slot()
    slot._queue = [
        {"id": "1", "content": "from the DM", repo.CHANNEL_REPLIES_KEY: a},
        {"id": "2", "content": "from the channel", repo.CHANNEL_REPLIES_KEY: b},
        {"id": "3", "content": "typed"},
    ]
    _text, consumed = _dequeue_next_message(slot, True)
    assert [c["id"] for c in (consumed if isinstance(consumed, list) else [consumed])] == ["1"]


def test_the_mark_is_kept_in_memory_only() -> None:
    owner = SimpleNamespace(_queue=[{"id": "q1", "content": "hi", "meta": {}}])
    repo.stamp_channel_replies(owner, "q1", frozenset({HOME}))
    repo.stamp_outside_sender(owner, "q1")
    assert owner._queue[0][repo.CHANNEL_REPLIES_KEY] == {HOME}
    assert owner._queue[0][repo.OUTSIDE_SENDER_KEY] is True
    durable = repo.durable_queue_entries(owner._queue)
    marks = {repo.CHANNEL_REPLIES_KEY, repo.OUTSIDE_SENDER_KEY}
    assert all(not marks & entry.keys() for entry in durable)


def test_a_codex_envelope_is_read_for_the_same_tool_only() -> None:
    event = _call()
    event.raw_tool_params = {
        "server": "slack",
        "tool": "send_message",
        "arguments": {"conversation": "C0HOME", "text": "hi"},
    }
    assert reply_grant.allows({HOME}, event, MOUNTED)
    event.raw_tool_params = {**event.raw_tool_params, "tool": "upload_file"}
    assert not reply_grant.allows({HOME}, event, MOUNTED)


async def _turn(
    tmp_path,
    event: AcpEvent,
    gate: Any,
    replies: frozenset,
    *,
    slot: Any = None,
    untrusted: bool = True,
):
    """One channel turn with one permission request; its audit log.

    Untrusted (a card's turn) unless *untrusted* is False. *slot* is the chat it runs in,
    an ordinary one by default; an app's chat runs on its held KAS session, as in
    ``test_crew_api_app_chat_loaders.py``.
    """
    builder = MagicMock()
    if isinstance(gate, list) or callable(gate):
        builder.hooks.on_tool_call.side_effect = gate
    else:
        builder.hooks.on_tool_call.return_value = gate
    builder.hooks._config = SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
    builder.build_message.return_value = ("hello", None)
    state, client = _runner_state(tmp_path, context_builder=builder)
    client._session_mcp_cache = [_element()]
    slot = slot or _slot()
    _set_stream(client, [event, _complete()])
    with (
        patch.object(SecurityEventLog, "_instance", None),
        patch.object(SecurityEventLog, "_initialized", False),
    ):
        audit = SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    with ExitStack() as stack:
        if slot._app:
            state.sessions.get_provider.return_value = client
            stack.enter_context(app_chat_session())
        stack.enter_context(patch.object(chat_runner, "sel", return_value=audit))
        stack.enter_context(
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0)
        )
        stack.enter_context(
            patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None))
        )
        slot._empty_response_retries = 2
        marks = {"_card_origin": True} if untrusted else {}
        await chat_runner._run_chat(state, slot, "[slack] hi", _channel_replies=replies, **marks)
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
async def test_a_trusted_channel_turn_s_reply_home_runs_with_no_card(tmp_path) -> None:
    client, audit, cards = await _turn(
        tmp_path, _call(), ToolHookResult(action=TOOL_ALLOW), frozenset({HOME}), untrusted=False
    )
    client.approve_tool.assert_awaited_once()
    assert cards == []
    rows = [e for e in audit.recent() if e.get("outcome") == "auto_approved"]
    assert [r.get("metadata") for r in rows] == [{"tier": reply_grant.TIER}]


@pytest.mark.asyncio
async def test_an_app_chat_s_channel_reply_waits_for_the_owner_like_every_other_call(
    tmp_path, app_chat  # noqa: F811
) -> None:
    slot, _batch = app_chat
    client, audit, cards = await _turn(
        tmp_path, _call(), ToolHookResult(action=TOOL_ALLOW), frozenset({HOME}), slot=slot
    )
    client.approve_tool.assert_not_awaited()
    assert len(cards) == 1
    assert [e for e in audit.recent() if e.get("outcome") == "auto_approved"] == []


@pytest.mark.asyncio
async def test_the_owner_s_own_chat_still_asks_for_a_send_with_no_channel_mark(tmp_path) -> None:
    client, _audit, cards = await _turn(
        tmp_path, _call(), ToolHookResult(action=TOOL_ALLOW), frozenset(), untrusted=False
    )
    client.approve_tool.assert_not_awaited()
    assert len(cards) == 1


@pytest.mark.asyncio
async def test_the_owner_s_own_chat_still_runs_what_its_hook_gate_approves(tmp_path) -> None:
    client, _audit, cards = await _turn(
        tmp_path, _call(), ToolHookResult(action=TOOL_AUTO_APPROVE), frozenset(), untrusted=False
    )
    client.approve_tool.assert_awaited_once()
    assert cards == []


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
    # second, with governance failing closed, cannot evaluate it: the call reaches the
    # card, as without the grant.
    from kiro_crew.hooks import GOVERNANCE_UNEVALUATED

    unevaluated = ToolHookResult(
        action=TOOL_DENY, reason=GOVERNANCE_UNEVALUATED, security_deny=False
    )
    client, audit, cards = await _turn(
        tmp_path, _call(), [ToolHookResult(action=TOOL_ALLOW), unevaluated], frozenset({HOME})
    )
    client.approve_tool.assert_not_awaited()
    assert len(cards) == 1
    assert [e for e in audit.recent() if e.get("outcome") == "auto_approved"] == []


@pytest.mark.asyncio
async def test_a_fresh_refusal_at_the_second_gate_is_the_call_s_refusal(tmp_path) -> None:
    # The policy changed between the two checks: the second verdict stands, no card.
    refused = ToolHookResult(action=TOOL_DENY, reason="Blocked by policy", security_deny=True)
    client, _audit, cards = await _turn(
        tmp_path, _call(), [ToolHookResult(action=TOOL_ALLOW), refused], frozenset({HOME})
    )
    client.approve_tool.assert_not_awaited()
    assert cards == []


@pytest.mark.asyncio
async def test_the_second_gate_is_not_counted(tmp_path) -> None:
    from kiro_crew import hooks

    uncounted: list[bool] = []

    def gate(*_args: Any, **_kwargs: Any) -> ToolHookResult:
        uncounted.append(hooks._GATE_UNCOUNTED.get())
        return ToolHookResult(action=TOOL_ALLOW)

    client, _audit, _cards = await _turn(tmp_path, _call(), gate, frozenset({HOME}))
    client.approve_tool.assert_awaited_once()
    # One request, one counted decision: the repeat consultation is uncounted.
    assert uncounted == [False, True]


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
        refusal=lambda: None,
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
