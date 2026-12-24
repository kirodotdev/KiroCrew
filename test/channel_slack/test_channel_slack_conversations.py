"""Shared Slack inbox admission follows the host without narrowing reply grants."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest

from kirocrew_channel_slack.inbox import Inbox


def _update(n: int, user: str, conversation: str = "C1") -> dict[str, Any]:
    return {
        "update_id": n,
        "message": {"message_id": f"m{n}", "conversation": conversation, "user": user},
        "live": True,
    }


@pytest.mark.parametrize("shared", [True, False])
def test_wrong_conversation_flood_preserves_held_message_and_reply_grants(
    shared: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kirocrew_channel_slack import inbox as inbox_mod
    from kirocrew_channel_slack.server import ReplyGrants

    monkeypatch.setattr(inbox_mod, "MAX_PENDING", 2)
    allow = {"first": ["alice"], "second": ["bob"]}
    grants = ReplyGrants(allow)
    seen: list[str] = []
    logged: list[tuple[str, dict[str, Any]]] = []
    pages = [
        [_update(1, "alice")],
        [_update(n, "bob") for n in range(2, 12)] + [_update(12, "unheard")],
    ]

    async def fetch(offset: int) -> list[dict[str, Any]]:
        if pages:
            return pages.pop(0)
        raise RuntimeError("end of the test feed")

    def note(event: dict[str, Any]) -> None:
        seen.append(event["cursor"])
        grants.note(event["data"])

    box = Inbox(
        "slack",
        "main",
        fetch,
        allow,
        None,
        log=lambda event, **fields: logged.append((event, fields)),
        on_event=note,
        conversations={"first": ["C1"], "second": ["C2"]} if shared else None,
    )
    with pytest.raises(RuntimeError, match="end of the test feed"):
        anyio.run(box.run)
    assert [e["cursor"] for e in box.events] == (["1"] if shared else ["10", "11"])
    assert all(box.is_live(e) for e in box.events)
    assert box.fetched == 12
    assert seen == [str(n) for n in range(1, 12)]
    assert grants.allows("second", "react", "C1", "m11")
    assert ("dropped_sender", {"eventId": "slack:main:m12"}) in logged
    dropped = [fields for name, fields in logged if name == "dropped_conversation"]
    assert dropped == ([{"eventId": f"slack:main:m{n}"} for n in range(2, 12)] if shared else [])


@pytest.mark.parametrize(
    "conversations",
    [
        {"first": ["C1"], "second": []},
        {"first": ["C1"], "second": ["C2"]},
        {"first": ["C1", "D1"], "second": []},
        {"first": [], "second": []},
    ],
)
@pytest.mark.parametrize("conversation", ["C1", "C2", "C3", "D1"])
def test_admission_agrees_with_host_for_each_bots_senders(
    conversations: dict[str, list[str]], conversation: str
) -> None:
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    bots = tuple(
        BotSpec(name, "", (name,), allow_conversations=tuple(ids))
        for name, ids in conversations.items()
    )
    spec = ServerSpec("slack", (), {}, "main", bots, "slack", shared=True)
    pages = [[_update(n, bot.name, conversation) for n, bot in enumerate(bots, 1)]]

    async def fetch(offset: int) -> list[dict[str, Any]]:
        if pages:
            return pages.pop(0)
        raise RuntimeError("end of the test feed")

    box = Inbox(
        "slack",
        "main",
        fetch,
        {bot.name: list(bot.allow_senders) for bot in bots},
        None,
        conversations=conversations,
    )
    with pytest.raises(RuntimeError, match="end of the test feed"):
        anyio.run(box.run)
    assert [event["data"]["user_id"] for event in box.events] == [
        bot.name for bot in bots if spec.takes(bot, conversation)
    ]


@pytest.mark.parametrize("shared", [True, False])
def test_host_supplies_conversations_only_to_shared_server(
    shared: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import host
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    monkeypatch.setattr(host, "_gate_env", lambda: {})
    bots = (
        BotSpec("first", "", ("alice",), allow_conversations=("C1",)),
        BotSpec("second", "", ("bob",)),
    )
    spec = ServerSpec("slack", (), {}, "main", bots, "slack", shared=shared)
    server = host.ServerProcess(spec, tmp_path, dict)
    env = server._child_env()
    if shared:
        assert json.loads(env["CHANNEL_CONVERSATIONS"]) == {"first": ["C1"], "second": []}
    else:
        assert "CHANNEL_CONVERSATIONS" not in env
