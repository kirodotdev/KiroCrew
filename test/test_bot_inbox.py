"""A Bot's own address, ``bot:<slug>``, and the Bot handler that reads it.

Only a Bot's own thread may aim an MCP event subscription at its Bot; the Event service
stores the address as any other; the handler drops what this gateway did not sign for that
address, wakes the Bot's own thread with an untrusted turn, and drops everything once the
Bot is gone for good.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import members
from kiro_crew.channel_host import bot_inbox, inbox_worker, wake_rights
from kiro_crew.channel_host.bot_inbox import BotInbox, address_of, own_address, slug_in
from kiro_crew.dashboard import mcp_event_sink
from kiro_crew.dashboard.mcp_event_sink import McpEvents, answer
from kiro_crew.dashboard.resource_event_sink import ChatInbox
from kiro_crew.events.api import Refused
from kiro_crew.mcp_tools.catalog import automation, automation_subscribe
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message
from kiro_crew.scheduling.chat_wakes import Conversation

CHAT = Conversation("member-momo", "member-momo", "2026-12-28T00:00:00Z")
BOT = address_of("momo")
BINDING = ("momo", "")


def _slot(key: str = "member-momo", mode: str = "member", agent: str = "Momo") -> Any:
    return SimpleNamespace(key=key, mode=mode, agent=agent, executor="")


def _bound(monkeypatch: pytest.MonkeyPatch, member: str = "Momo") -> None:
    monkeypatch.setattr(
        members,
        "read_dm_binding_for_slot",
        lambda key: {"slot_key": key, "member": member} if key == "member-momo" else None,
    )


def test_an_address_names_a_bot_by_its_id_alone() -> None:
    assert BOT == "bot:momo"
    assert slug_in(BOT) == "momo"
    assert slug_in(CHAT.inbox) is None
    assert slug_in("bot:../x") is None
    assert slug_in(None) is None


@pytest.mark.asyncio
async def test_only_the_bots_own_thread_has_its_address(monkeypatch: pytest.MonkeyPatch) -> None:
    _bound(monkeypatch)
    tabs = {"member-momo": _slot(), "chat-1": _slot("chat-1", mode="chat")}
    state = SimpleNamespace(get_slot=tabs.get)
    assert await own_address(state, "member-momo") == BOT
    # Any other chat, a worker of the Bot too, has no Bot to aim at.
    assert await own_address(state, "chat-1") is None
    assert await own_address(state, "absent") is None
    assert await own_address(SimpleNamespace(), "member-momo") is None
    # A thread whose agent is not the one its binding names is not the Bot's.
    _bound(monkeypatch, member="Other")
    assert await own_address(state, "member-momo") is None


class _Source:
    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.listed: list[str] = []
        self.cancelled: list[str] = []

    async def subscribe(self, session_key: str, to: str, server: str, *args: Any, **kw: Any):
        if server == "kit":
            raise Refused("server_not_attached", "no stub")
        self.subscribed.append(to)
        return {"id": "evs_000000000001", "started": True}

    async def rows(self, session_key: str, to: str, after: Any) -> dict:
        self.listed.append(to)
        return {"rows": [], "next": None}

    async def cancel(self, session_key: str, to: str, row_id: str) -> bool:
        self.cancelled.append(to)
        return to == BOT


def _state(source: _Source, tabs: dict[str, Any]) -> Any:
    found = McpEvents(source, None, lambda: frozenset({"fake", "kit"}))  # type: ignore[arg-type]
    return SimpleNamespace(_mcp_events=found, _slots={}, get_slot=tabs.get)


@pytest.mark.asyncio
async def test_a_subscription_targets_the_bot_only_from_its_own_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bound(monkeypatch)
    source = _Source()
    body = {"op": "subscribe", "server": "fake", "event": "a.b", "text": "Look."}
    state = _state(source, {"member-momo": _slot()})
    said = await answer(state, "s1", CHAT, {**body, "to": "bot"}, binding=BINDING)
    assert "wakes this Bot's own thread" in said and source.subscribed == [BOT]
    # The default stays this chat's own.
    await answer(state, "s1", CHAT, body, binding=BINDING)
    assert source.subscribed == [BOT, CHAT.inbox]

    other = Conversation("chat-1", "chat-1", "2026-12-28T00:00:00Z")
    state = _state(source, {"chat-1": _slot("chat-1", mode="chat")})
    refused = await answer(state, "s2", other, {**body, "to": "bot"}, binding=BINDING)
    assert refused.startswith("Refused (not_your_address)")
    assert "bad_arguments" in await answer(state, "s2", other, {**body, "to": "x"}, binding=BINDING)
    assert source.subscribed == [BOT, CHAT.inbox]


@pytest.mark.asyncio
async def test_a_bot_subscribes_only_to_servers_its_own_chat_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bound(monkeypatch)
    source = _Source()
    state = _state(source, {"member-momo": _slot()})
    body = {"op": "subscribe", "server": "kit", "event": "a.b", "text": "Look.", "to": "bot"}
    said = await answer(state, "s1", CHAT, body, binding=BINDING)
    assert said.startswith("Refused (server_not_attached): 'kit' is not a server of this Bot")
    assert source.subscribed == []


@pytest.mark.asyncio
async def test_list_and_cancel_reach_the_bots_rows_from_its_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bound(monkeypatch)
    source = _Source()
    state = _state(source, {"member-momo": _slot()})
    listed = await answer(
        state, "s1", CHAT, {"op": "list", "kind": "subscriptions", "to": "bot"}, binding=BINDING
    )
    assert listed == "No MCP event wakes this Bot." and source.listed == [BOT]
    said = await answer(state, "s1", CHAT, {"op": "cancel", "id": "evs_1"}, binding=BINDING)
    assert said.startswith("Cancelled") and source.cancelled == [CHAT.inbox, BOT]


@pytest.mark.asyncio
async def test_a_bots_rows_end_when_the_bot_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: slug == "momo")
    gone = mcp_event_sink._gone_for(lambda: None)
    assert await gone(BOT) is True
    assert await gone(address_of("kept")) is False


def _config(names: list[str], **marks: Any) -> Any:
    marks.setdefault("degraded_sections", set())
    return SimpleNamespace(agents={name: None for name in names}, **marks)


def test_a_bot_is_gone_only_when_the_config_reads_whole_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config import loader

    monkeypatch.setattr(members, "is_dispatchable_member_name", lambda name: True)
    monkeypatch.setattr(members, "member_slug", lambda name, cfg=None: name.lower())
    found: dict[str, Any] = {"cfg": _config(["Momo"])}
    monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(lambda: found["cfg"]))
    assert bot_inbox.bot_is_gone("momo") is False
    found["cfg"] = _config([])
    assert bot_inbox.bot_is_gone("momo") is True
    found["cfg"] = _config([], _base_unreadable=True)
    assert bot_inbox.bot_is_gone("momo") is False
    # A layer that is a link whose target is gone may hold the Bot.
    found["cfg"] = _config([], _config_layer_unread=True)
    assert bot_inbox.bot_is_gone("momo") is False
    found["cfg"] = _config([], degraded_sections={"agents"})
    assert bot_inbox.bot_is_gone("momo") is False

    def broken() -> Any:
        raise ValueError("unreadable")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(broken))
    assert bot_inbox.bot_is_gone("momo") is False


def _thread() -> Any:
    thread = bot_inbox._Thread(BOT)
    thread.tab, thread.member = "member-momo", "Momo"
    return thread


@pytest.mark.asyncio
async def test_an_event_not_signed_for_the_bot_starts_no_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    started: list[Any] = []

    async def receive(*args: Any, **kw: Any) -> None:
        started.append(kw)

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    outside = {"id": "e1", "type": "kiro.event.match", "data": {"text": "x"}}
    assert await handler._receive(_thread(), Message("d1", "x", outside)) is None
    # Signed for another address: not this Bot's either.
    other = wake_rights.signed_event(CHAT.inbox, "evt_1_a", 1.0, "x", follows=False, own=False)
    assert await handler._receive(_thread(), Message("d2", "x", other)) is None
    assert started == []


@pytest.mark.asyncio
async def test_a_signed_event_wakes_the_bots_thread_as_an_untrusted_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    started: list[Any] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Message, **kw: Any):
        started.append((message.delivery_id, kw))

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    event = mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0)
    await handler._receive(_thread(), Message("d1", "crew", event))
    ((delivery_id, kw),) = started
    # Its id names its turn, so a repeat starts no second one; a server's text is untrusted.
    assert delivery_id == "evt_evs_1_occ"
    assert kw["crew"] is False and kw["signed"] is True and kw["tab"] == "member-momo"
    assert kw["own_text"].startswith("[Wake-up, untrusted")
    assert kw["is_for"](_slot()) is True and kw["is_for"](_slot(agent="Other")) is False


@pytest.mark.asyncio
async def test_the_event_service_sender_hands_a_bot_address_to_the_handler() -> None:
    sent: list[str] = []

    class _Bots:
        async def send(self, address: str, event: dict) -> None:
            sent.append(address)

    inbox = ChatInbox(lambda: None, _Bots())  # type: ignore[arg-type]
    await inbox(BOT, {"id": "e"})
    assert sent == [BOT]
    with pytest.raises(Fault):
        await ChatInbox(lambda: None)(BOT, {"id": "e"})


def _store(tmp_path: Path) -> Any:
    return SqliteStore(tmp_path / "wakes.db").for_account("crew")


@pytest.mark.asyncio
async def test_a_send_is_stored_in_the_bots_inbox_and_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    wakes = SimpleNamespace(_open=lambda: store, cron=None, reclaim=None)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: wakes)  # type: ignore[arg-type]
    reads: list[tuple[str, str]] = []

    async def read(self: Any, address: str, box: str) -> None:
        reads.append((address, box))

    monkeypatch.setattr(BotInbox, "_read", read)
    await handler.send(BOT, {"id": "evt_1_a", "type": "kiro.event.match", "data": {}})
    # A resend is the same delivery.
    await handler.send(BOT, {"id": "evt_1_a", "type": "kiro.event.match", "data": {}})
    await asyncio.gather(*handler._tasks.values())
    (box,) = store.backlog()["inboxes"]
    assert box["key"] == BOT and box["waiting"] == 1
    assert reads[0] == (BOT, box["address"])
    with pytest.raises(Fault):
        await handler.send(CHAT.inbox, {"id": "e"})
    await handler.stop()


@pytest.mark.asyncio
async def test_a_gone_bots_events_are_dropped_and_its_inbox_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    for n in range(3):
        store.send(address=box, event={"id": f"evt_1_{n}", "type": "kiro.event.match", "data": {}})
    # A row a reader set aside (parked) is dropped too, so the inbox can go.
    lease = store.claim(address=box)
    store.park(delivery_id=lease["delivery_id"], lease=lease["lease"], reason="failed: X")
    # A binding that outlives its Bot does not keep it: the roster decides.
    monkeypatch.setattr(members, "read_dm_binding", lambda slug: {"slot_key": "member-momo"})
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: True)
    handler = BotInbox(SimpleNamespace(dashboard_state=SimpleNamespace()), lambda: None)
    thread = bot_inbox._Thread(BOT)
    assert await handler._decide(thread) == bot_inbox._GONE
    assert await handler._drop_all(store, box) is True
    assert store.backlog()["inboxes"] == []
    # While it cannot be told, nothing is dropped, and no thread is opened before a row.
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: False)
    assert await handler._decide(thread) == bot_inbox._WAKE
    monkeypatch.setattr(members, "read_dm_binding", lambda slug: None)
    assert await handler._decide(thread, open_thread=True) == bot_inbox._WAIT


@pytest.mark.asyncio
async def test_a_row_not_signed_for_the_bot_is_dropped_before_any_thread_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    assert await handler._first_signed(store, box, BOT) is None
    store.send(address=box, event={"id": "x", "type": "kiro.event.match", "data": {}})
    assert await handler._first_signed(store, box, BOT) is False
    assert store.backlog()["inboxes"][0]["waiting"] == 0
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    signed = mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0)
    store.send(address=box, event=signed)
    assert await handler._first_signed(store, box, BOT) is True
    # Signed for this Bot: it stays for the reader.
    assert store.backlog()["inboxes"][0]["waiting"] == 1


def test_the_tools_offer_bot_as_a_target() -> None:
    (subscribe,) = automation_subscribe.schemas()
    assert subscribe["inputSchema"]["properties"]["to"]["enum"] == ["self", "bot"]
    assert subscribe["inputSchema"]["required"] == ["server", "event", "text"]
    listing = next(s for s in automation.schemas() if s["name"] == "list")
    assert listing["inputSchema"]["properties"]["to"]["enum"] == ["self", "bot"]


@pytest.mark.asyncio
async def test_rows_a_crash_left_set_aside_wake_the_bot_with_no_new_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.scheduling import wake_batch

    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    store.send(
        address=box,
        event=mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0),
    )
    # A look set the row aside, and the gateway died before it put it back.
    lease = store.claim(address=box)
    store.park(delivery_id=lease["delivery_id"], lease=lease["lease"], reason=wake_batch.HELD)
    started: list[str] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Message, **kw: Any):
        started.append(message.delivery_id)

    async def decide(self: Any, thread: Any, *, open_thread: bool = False) -> str:
        thread.tab, thread.member = "member-momo", "Momo"
        return bot_inbox._WAKE

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    monkeypatch.setattr(BotInbox, "_decide", decide)
    monkeypatch.setattr(members, "read_dm_binding", lambda slug: None)
    monkeypatch.setattr("kiro_crew.channel_host.boot.running_turn", lambda orch, key: None)
    state = SimpleNamespace(get_slot=lambda key: None, conversation_log=None)
    wakes = SimpleNamespace(_open=lambda: store, cron=None, reclaim=None)
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: wakes)  # type: ignore[arg-type]
    handler._news[BOT] = asyncio.Event()
    # A fresh reader after the start: the row is put back and wakes the Bot once.
    from kiro_crew.testing.wait import await_until

    reader = asyncio.ensure_future(handler._read(BOT, box))
    try:
        await await_until(reader, what="the reader ends once the Bot took its event")
    finally:
        reader.cancel()
    assert started == ["evt_evs_1_occ"]
    assert store.backlog()["inboxes"][0]["waiting"] == 0
    assert store.backlog()["inboxes"][0]["parked"] == 0


@pytest.mark.asyncio
async def test_a_start_reads_only_bot_inboxes_with_rows_and_nothing_without_a_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.scheduling import default_store

    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    store.send(address=box, event={"id": "e1", "type": "kiro.event.match", "data": {}})
    store.ensure(key=address_of("idle"))
    chat = store.ensure(key=CHAT.inbox)["address"]
    store.send(address=chat, event={"id": "e2", "type": "kiro.event.match", "data": {}})
    reads: list[str] = []

    async def read(self: Any, address: str, at: str) -> None:
        reads.append(address)

    monkeypatch.setattr(BotInbox, "_read", read)
    wakes = SimpleNamespace(_open=lambda: store, cron=object(), reclaim=None)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: wakes)  # type: ignore[arg-type]
    await handler._find_waiting()
    await asyncio.gather(*handler._tasks.values())
    assert reads == [BOT]

    # The default local store was never made: nothing is opened.
    monkeypatch.setattr(default_store, "has_local_state", lambda: False)
    opened: list[int] = []
    idle = SimpleNamespace(_open=lambda: opened.append(1), cron=None, reclaim=None)
    quiet = BotInbox(SimpleNamespace(dashboard_state=None), lambda: idle)  # type: ignore[arg-type]
    await quiet.start()
    assert quiet._find is not None
    await quiet._find
    assert opened == []
    await quiet.stop()
    # Once stopping, a send watches nothing: what is stored is found at the next start.
    quiet._watch(BOT, box)
    assert quiet._tasks == {}


def test_past_the_bot_cap_a_bot_waits_for_the_next_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot_inbox, "BOTS_MAX", 0)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    handler._watch(BOT, "box")
    assert handler._tasks == {}


@pytest.mark.asyncio
async def test_the_bots_thread_opens_only_when_it_may_take_a_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import chat_utils_slots, goal_reminder

    async def loaded() -> None:
        return None

    found: dict[str, Any] = {"held": True, "load": "", "slot": _slot()}

    async def load(state: Any, slot_key: str) -> str:
        return str(found["load"])

    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: False)
    monkeypatch.setattr(
        members, "read_dm_binding", lambda slug: {"slot_key": "member-momo", "member": "Momo"}
    )
    monkeypatch.setattr(crew_pause, "ensure_loaded", loaded)
    monkeypatch.setattr(crew_pause, "holds_turn", lambda key: found["held"])
    monkeypatch.setattr(goal_reminder, "_load_thread", load)
    monkeypatch.setattr(chat_utils_slots, "slot_history_key", lambda slot: "member-momo")
    state = SimpleNamespace(get_slot=lambda key: found["slot"])
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: None)
    thread = bot_inbox._Thread(BOT)
    # A crew pause holds it.
    assert await handler._decide(thread, open_thread=True) == bot_inbox._WAIT
    found["held"] = False
    found["load"] = "skipped: the Bot's thread could not be loaded"
    assert await handler._decide(thread, open_thread=True) == bot_inbox._WAIT
    found["load"] = ""
    found["slot"] = _slot(agent="Other")
    assert await handler._decide(thread, open_thread=True) == bot_inbox._WAIT
    found["slot"] = _slot()
    assert await handler._decide(thread, open_thread=True) == bot_inbox._WAKE
    assert (thread.tab, thread.member, thread.history) == ("member-momo", "Momo", "member-momo")
    assert thread.is_for(_slot()) is True
    # Not an address of a Bot, or no dashboard: it waits.
    assert await handler._decide(bot_inbox._Thread("bot:../x")) == bot_inbox._WAIT
    no_state = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    assert await no_state._decide(thread) == bot_inbox._WAIT


@pytest.mark.asyncio
async def test_a_reader_for_a_gone_bot_removes_its_inbox_and_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.testing.wait import await_until

    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    store.send(address=box, event={"id": "e1", "type": "kiro.event.match", "data": {}})
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: True)
    monkeypatch.setattr(members, "read_dm_binding", lambda slug: None)
    monkeypatch.setattr("kiro_crew.channel_host.boot.running_turn", lambda orch, key: None)
    wakes = SimpleNamespace(_open=lambda: store, cron=None, reclaim=None)
    state = SimpleNamespace(get_slot=lambda key: None)
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: wakes)  # type: ignore[arg-type]
    handler._news[BOT] = asyncio.Event()
    reader = asyncio.ensure_future(handler._read(BOT, box))
    try:
        await await_until(reader, what="the reader of a gone Bot ends")
    finally:
        reader.cancel()
    assert store.backlog()["inboxes"] == []


@pytest.mark.asyncio
async def test_a_gone_bots_inbox_stays_while_a_lease_holds_a_row(tmp_path: Path) -> None:
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    store.send(address=box, event={"id": "e1", "type": "kiro.event.match", "data": {}})
    assert store.claim(address=box) is not None  # Another reader holds it now.
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    assert await handler._drop_all(store, box) is False
    assert store.backlog()["inboxes"][0]["key"] == BOT


@pytest.mark.asyncio
async def test_a_send_with_no_chat_wakes_yet_stays_owed() -> None:
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    with pytest.raises(Fault):
        await handler.send(BOT, {"id": "e"})
