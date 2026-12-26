"""A resource wake through the Event service keeps today's rights.

A wake that shows only the URI follows the chat's mode when the turn that subscribed did;
one that holds the server's own text never does, whatever its grant says.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.channel_host import wake_rights
from kiro_crew.dashboard import resource_event_sink as sink
from kiro_crew.events.api import TYPE_MATCH
from kiro_crew.portable_events.api import Fault
from kiro_crew.scheduling.chat_wakes import Conversation

CHAT = Conversation("chat-1-abc", "chat-1-abc", "2026-12-26T06:00:00Z")


@pytest.fixture(autouse=True)
def _key(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32 + label)


def _row(grant: str) -> dict[str, Any]:
    return {
        "id": "rs1",
        "to": CHAT.inbox,
        "grant": grant,
        "source": {"kind": "resource", "server": "files", "uri": "file:///a"},
    }


def _grant(*, follows: bool, instruction: str = "look again") -> str:
    said = sink._said("files", "rs1", "file:///a", instruction)
    return wake_rights.sign_grant(CHAT.inbox, "rs1", said, follows=follows)


def _text(instruction: str = "look again", *, changed: bool = False) -> str:
    return sink.uri_only_texts("files", "rs1", "file:///a", instruction)[int(changed)]


def _event(
    row: dict[str, Any], *, server_text: bool, instruction: str = "look again", text: str = ""
) -> dict:
    payload = {"uri": "file:///a", "kind": "updated", "server_text": server_text}
    text = text or (_text(instruction) if not server_text else "[Resource update] new words")
    return sink.signed_event(row, "1", text, payload, 1_800_000_000.0, instruction)


def test_a_uri_only_wake_follows_the_chat_when_its_setter_did() -> None:
    event = _event(_row(_grant(follows=True)), server_text=False)
    assert event["type"] == TYPE_MATCH
    assert event["id"] == "evt_rs1_1"
    assert event["data"]["coalesce"] == "sub:rs1"
    assert wake_rights.event_follows(CHAT.inbox, event) is True
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is True


def test_a_wake_with_the_servers_text_never_follows_the_chat() -> None:
    event = _event(_row(_grant(follows=True)), server_text=True)
    assert wake_rights.event_follows(CHAT.inbox, event) is False
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is False


@pytest.mark.parametrize("grant", ["", "other", "w1:1:00"])
def test_a_missing_or_wrong_grant_gives_no_right(grant: str) -> None:
    event = _event(_row(grant), server_text=False)
    assert wake_rights.event_follows(CHAT.inbox, event) is False


def test_a_grant_for_another_instruction_or_a_setter_that_did_not_follow_gives_no_right() -> None:
    changed = _event(_row(_grant(follows=True, instruction="old")), server_text=False)
    assert wake_rights.event_follows(CHAT.inbox, changed) is False
    no = _event(_row(_grant(follows=False)), server_text=False)
    assert wake_rights.event_follows(CHAT.inbox, no) is False


def test_the_grant_covers_each_whole_uri_only_text_and_no_other() -> None:
    row = _row(_grant(follows=True))
    may = _event(row, server_text=False, text=_text(changed=True))
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, may) is True
    other = _event(row, server_text=False, text=_text() + " and more")
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, other) is False


def test_the_same_wake_is_the_same_bytes() -> None:
    row = _row(_grant(follows=True))
    assert _event(row, server_text=False) == _event(row, server_text=False)


@pytest.mark.asyncio
async def test_the_chat_inbox_sends_only_to_a_conversation_and_waits_for_the_wakes() -> None:
    inbox = sink.ChatInbox(lambda: None)
    with pytest.raises(Fault) as gone:
        await inbox("not-a-chat", {})
    assert gone.value.code == "forbidden"
    with pytest.raises(Fault) as starting:
        await inbox(CHAT.inbox, {})
    assert starting.value.code == "unavailable"
    with pytest.raises(RuntimeError):
        inbox.send(address=CHAT.inbox, event={})


@pytest.mark.asyncio
async def test_the_grant_asks_the_open_call_for_every_argument_it_signs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard.handlers import automation

    asked: list[tuple[str, dict]] = []
    put: list[dict] = []

    from kiro_crew.events.resource_source import Binding

    class Source:
        def bind(self, *_a: Any, to: str = "", tab: Any = None, task: Any = None) -> Binding:
            return Binding(_a[3], 1, tab, task)

        async def adopt(self, binding: Any, *a: Any) -> bool:
            put.append({"grant": a[-1], "to": binding.to})
            return True

    def take(provider: Any, tool: str, args: dict, *, exact: bool = False) -> bool:
        assert exact is True
        asked.append((tool, args))
        return args.get("instruction") == "the one the turn asked for"

    async def conversation(*_a: Any) -> Conversation:
        return CHAT

    import asyncio

    from kiro_crew.dashboard import chat_utils_slots

    task = asyncio.get_running_loop().create_future()
    slot = SimpleNamespace(running=True, key="tab-1", task=task)
    state = SimpleNamespace(
        _resource_events=Source(),
        sessions=SimpleNamespace(get_provider=lambda _key: object()),
        get_slot=lambda _key: slot,
    )
    monkeypatch.setattr(chat_utils_slots, "effective_session_key", lambda _slot: "dashboard:x")
    monkeypatch.setattr(automation, "_conversation", conversation)
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 1)
    monkeypatch.setattr(automation, "_calling_slot", lambda *_a: slot)
    monkeypatch.setattr(open_calls, "take_open_call", take)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: True)
    for instruction in ("another instruction", "the one the turn asked for"):
        binding = await sink.bind(state, "dashboard:x", "files", "file:///a", (slot, task))
        await sink.hold_row(state, "dashboard:x", "files", "file:///a", "rs1", instruction, binding)
    assert asked == [
        ("resource_subscribe", {"server": "files", "uri": "file:///a", "instruction": i})
        for i in ("another instruction", "the one the turn asked for")
    ]
    said = [
        sink._said("files", "rs1", "file:///a", i)
        for i in ("another instruction", "the one the turn asked for")
    ]
    follows = [
        wake_rights.grant_follows(k["grant"], CHAT.inbox, "rs1", s) for k, s in zip(put, said)
    ]
    assert follows == [False, True]


@pytest.mark.asyncio
async def test_a_turn_that_does_not_follow_the_chats_mode_signs_a_grant_that_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard import chat_utils_slots
    from kiro_crew.dashboard.handlers import automation

    put: list[dict] = []

    from kiro_crew.events.resource_source import Binding

    class Source:
        def bind(self, *_a: Any, to: str = "", tab: Any = None, task: Any = None) -> Binding:
            return Binding(_a[3], 1, tab, task)

        async def adopt(self, binding: Any, *a: Any) -> bool:
            put.append({"grant": a[-1], "to": binding.to})
            return True

    async def conversation(*_a: Any) -> Conversation:
        return CHAT

    task = asyncio.get_running_loop().create_future()
    slot = SimpleNamespace(running=True, key="tab-1", task=task)
    state = SimpleNamespace(
        _resource_events=Source(),
        sessions=SimpleNamespace(get_provider=lambda _key: object()),
        get_slot=lambda _key: slot,
    )
    monkeypatch.setattr(chat_utils_slots, "effective_session_key", lambda _slot: "dashboard:x")
    monkeypatch.setattr(automation, "_conversation", conversation)
    monkeypatch.setattr(open_calls, "take_open_call", lambda *_a, **_k: True)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: False)
    monkeypatch.setattr(automation, "_calling_slot", lambda *_a: slot)
    binding = await sink.bind(state, "dashboard:x", "files", "file:///a", (slot, task))
    await sink.hold_row(state, "dashboard:x", "files", "file:///a", "rs1", "go", binding)
    (row,) = put
    said = sink._said("files", "rs1", "file:///a", "go")
    assert wake_rights.grant_follows(row["grant"], CHAT.inbox, "rs1", said) is False
    event = _event(_row(row["grant"]), server_text=False, instruction="go")
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is False
