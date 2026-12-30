"""A channel message reaches a Bot chat that trusts all tools, and its tools still ask.

The channel host starts one turn per message in the Bot's chat. Neither the chat's
Trust nor a live YOLO grant holds a message back; the turn is untrusted, so each
tool call reaches the approval card whoever sent the message. Only while Kiro
Workflows can run does a message wait under either grant.

These tests run the host's own delivery callback (``boot.start_channel_host``) into
a real chat turn (``_run_chat``); the harness is ``test_card_turn_untrusted.py``'s.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import (
    _complete,
    _permission,
    _quiet_sel,
    _runner_state,
    _set_stream,
    _slot,
)

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.channel_host import boot, deliver
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.testing.wait import async_wait_until

SERVER = "slack-momo"
_LS = json.dumps({"command": "ls -la"})


def _message(user: str) -> dict[str, Any]:
    """A ``message.received`` event as the Slack server queues a person's message."""
    return {
        "eventId": "slack:momo:1",
        "name": "message.received",
        "timestamp": "2026-12-14T00:00:00Z",
        "cursor": "1",
        "data": {
            "channel_type": "slack",
            "conversation_id": "D1",
            "thread_id": "",
            "message_id": "171.1",
            "user_id": user,
            "text": "list the folder",
            "kind": "message",
            "sender_is_bot": "false",
        },
    }


@contextlib.asynccontextmanager
async def _host_delivery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    state: Any,
    slot: Any,
    *,
    workflows: bool = False,
) -> AsyncIterator[Callable[[dict[str, Any]], Any]]:
    """The running host's delivery callback for one Slack bot whose chat is *slot*.

    *workflows* turns Kiro Workflows on: the switch on a Kiro Agent gateway.
    """
    captured: list[Any] = []
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.extend(args)

        async def run(self) -> None:
            await release.wait()

    async def resolve(_state: Any, _key: str) -> Any:
        return slot

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted", lambda member, conv: True
    )
    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    # The save is not what these tests read; a refused one would be retried on a timer.
    state.flush_slot_now = MagicMock(return_value=True)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    if workflows:
        cfg.agent.acp_backend = ACP_BACKEND_KAS
        cfg.agent.kas_workflows = True
    # The host reads the switch from the live config first; these tests set it on
    # the config the host was started with.
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    cfg.channel_servers.servers = {
        SERVER: {
            "command": [sys.executable, "-m", "kirocrew_channel_slack"],
            "env": {},
            "account": "momo",
            "channel_type": "slack",
            "bots": {"momo": {"session": f"dashboard:{slot.key}", "allow_senders": ["*"]}},
        }
    }
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=state)
    await boot.start_channel_host(orch, lambda member: True)
    host_deliver = captured[2]
    try:
        yield lambda event: host_deliver(SERVER, "momo", f"dashboard:{slot.key}", event)
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


@pytest.fixture(autouse=True)
def _one_quick_turn() -> Any:
    """No audit trail, no wait on an unanswered card, and no PATH lookup for ``ls``."""
    with (
        _quiet_sel(),
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["trust", "yolo"])
@pytest.mark.parametrize("sender", ["W0OWNER11", "U0OTHER22"])
async def test_a_slack_message_is_delivered_under_a_grant_and_every_tool_still_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grant: str, sender: str
) -> None:
    """Neither grant holds the message back, and neither answers its tool call."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._empty_response_retries = 2
    if grant == "trust":
        slot._trust = True
    else:
        state.is_yolo_active = MagicMock(return_value=True)
    _set_stream(client, [_permission(tool_input=_LS), _complete()])

    async with _host_delivery(monkeypatch, tmp_path, state, slot) as host_deliver:
        assert await host_deliver(_message(sender)) is True
        await async_wait_until(lambda: not slot.running)
        if slot.task is not None:
            await asyncio.wait_for(asyncio.shield(slot.task), 30)

    client.approve_tool.assert_not_awaited()
    assert len([m for m in slot.messages if m.get("role") == "permission"]) == 1
    user_rows = [m for m in slot.messages if m.get("role") == "user"]
    assert user_rows[0]["content"].startswith("[Channel message, untrusted] [slack-momo:D1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("workflows", "grant", "delivered"),
    [(True, "trust", False), (True, "yolo", False), (True, "", True), (False, "trust", True)],
    ids=[
        "switch on, chat on Trust: held",
        "switch on, YOLO live: held",
        "switch on, no grant: delivered",
        "switch off, chat on Trust: delivered",
    ],
)
async def test_a_slack_message_is_held_under_a_grant_only_while_kiro_workflows_is_switched_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workflows: bool, grant: str, delivered: bool
) -> None:
    """A workflow step follows its chat's Trust or YOLO whatever turn started the
    run. While Kiro Workflows can run at all, a chat message waits under either
    grant, as it did before; with the switch off it is delivered."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._empty_response_retries = 2
    if grant == "trust":
        slot._trust = True
    elif grant == "yolo":
        from kiro_crew.safety_override import SafetyOverride

        # The live YOLO here is the dashboard's gateway grant.
        monkeypatch.setattr(SafetyOverride, "is_active", lambda _self: True)
        state.is_yolo_active = MagicMock(return_value=True)
    _set_stream(client, [_permission(tool_input=_LS), _complete()])

    async with _host_delivery(
        monkeypatch, tmp_path, state, slot, workflows=workflows
    ) as host_deliver:
        assert await host_deliver(_message("U0OTHER22")) is delivered
        await async_wait_until(lambda: not slot.running)
        if slot.task is not None:
            await asyncio.wait_for(asyncio.shield(slot.task), 30)

    user_rows = [m for m in slot.messages if m.get("role") == "user"]
    assert len(user_rows) == (1 if delivered else 0)
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_slack_message_is_held_under_trust_in_a_chat_whose_session_kept_the_workflow_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch is off now, but the chat's session was started while it was on
    and keeps the workflow tools: a run it starts would follow the chat's Trust,
    so the message waits as it does while the switch is on."""
    from kas_workflow_helpers import ChatProvider, FakeRuntime

    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.kas_workflows import chat as kas_chat

    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._trust = True
    _set_stream(client, [_permission(tool_input=_LS), _complete()])
    key = effective_session_key(slot)
    # The chat's live Kiro Agent session is the one its start recorded with the tools.
    state.sessions.get_provider = MagicMock(return_value=ChatProvider(FakeRuntime(), "sid-1"))
    kas_chat.note_workflow_chat(key, "sid-1")
    try:
        async with _host_delivery(monkeypatch, tmp_path, state, slot) as host_deliver:
            assert await host_deliver(_message("U0OTHER22")) is False
    finally:
        kas_chat.forget_workflow_chat(key, "sid-1")

    assert [m for m in slot.messages if m.get("role") == "user"] == []
    assert slot.running is False
