"""A Bot's own address, ``bot:<slug>``, and the Bot handler that reads it.

Only a Bot's own thread may aim an MCP event subscription at its Bot; the Event service
stores the address as any other; the handler drops what this gateway did not sign for that
address, wakes the Bot's own thread with an untrusted turn, and drops everything once the
Bot is gone for good.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import members
from kiro_crew.channel_host import bot_inbox, chat_gone, inbox_worker, wake_rights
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


#: The ``bot_id`` the thread of :data:`CHAT` acts as (``bot_id.caller_owner``).
OWNER = "bot_" + uuid.UUID(int=1, version=4).hex


def _bound(monkeypatch: pytest.MonkeyPatch, member: str = "Momo") -> None:
    monkeypatch.setattr(
        members,
        "read_dm_binding_for_slot",
        lambda key: {"slot_key": key, "member": member} if key == "member-momo" else None,
    )

    async def caller_owner(
        address: str, *, subscribing: bool = False, owns_rows: Any = None
    ) -> str:
        return OWNER if address == BOT else ""

    monkeypatch.setattr(mcp_event_sink, "caller_owner", caller_owner)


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
        #: The owner each call above acted as, in order.
        self.owners: list[str] = []

    async def subscribe(self, session_key: str, to: str, server: str, *args: Any, **kw: Any):
        if server == "kit":
            raise Refused("server_not_attached", "no stub")
        self.subscribed.append(to)
        self.owners.append(kw["owner"])
        return {"id": "evs_000000000001", "started": True}

    async def rows(self, session_key: str, to: str, after: Any, owner: str = "") -> dict:
        self.listed.append(to)
        self.owners.append(owner)
        return {"rows": [], "next": None}

    async def cancel(
        self, session_key: str, to: str, row_id: str, owner: str = "", **kw: Any
    ) -> bool:
        self.cancelled.append(to)
        self.owners.append(owner)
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
    # The Bot's row is its bot_id's; the chat's own row has no owner.
    assert source.owners == [OWNER, ""]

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
async def test_a_bot_gets_the_owned_server_refusal_too(monkeypatch: pytest.MonkeyPatch) -> None:
    _bound(monkeypatch)
    source = _Source()

    async def owned(state: Any, found: Any, session_key: str) -> frozenset[str]:
        return frozenset({"kirocrew-watch"})

    monkeypatch.setattr(mcp_event_sink, "gateway_owned", owned)
    found = McpEvents(
        source,  # type: ignore[arg-type]
        None,
        lambda: frozenset({"fake", "kirocrew-watch"}),
        frozenset({"kirocrew-watch"}),
    )
    state = SimpleNamespace(_mcp_events=found, _slots={}, get_slot={"member-momo": _slot()}.get)
    body = {"op": "subscribe", "server": "kirocrew-watch", "event": "a.b", "text": "Look."}
    said = await answer(state, "s1", CHAT, {**body, "to": "bot"}, binding=BINDING)
    # Refused before anything subscribes, as for the chat's own subscribe.
    assert said == mcp_event_sink.OWNED_REFUSAL.format(server="kirocrew-watch")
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
    # The chat's own rows are asked as its session alone, the Bot's as its bot_id.
    assert source.owners == [OWNER, "", OWNER]


@pytest.mark.asyncio
async def test_a_bots_rows_end_when_the_bot_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: slug == "momo")
    assert await chat_gone.address_gone(lambda: None, BOT) is True
    assert await chat_gone.address_gone(lambda: None, address_of("kept")) is False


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


def _wakes_on(store: Any, state: Any = None, cron: Any = None) -> Any:
    """A real chat wakes object whose inbox store is *store*: the one reader path."""
    from kiro_crew.channel_host.wake_receiver import build

    wakes = build(SimpleNamespace(dashboard_state=state), {"path": "w.db", "account": "a"})
    wakes._port = store
    wakes.cron = cron
    return wakes


@pytest.mark.asyncio
async def test_a_send_is_stored_in_the_bots_inbox_and_read_by_the_one_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    wakes = _wakes_on(store)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: wakes)
    reads: list[tuple[str, str]] = []

    async def read(self: Any, key: str, address: str, *args: Any) -> None:
        reads.append((key, address))

    monkeypatch.setattr(BotInbox, "read", read)
    await handler.send(BOT, {"id": "evt_1_a", "type": "kiro.event.match", "data": {}})
    # A resend is the same delivery.
    await handler.send(BOT, {"id": "evt_1_a", "type": "kiro.event.match", "data": {}})
    await asyncio.gather(*wakes.reader._tasks.values())
    (box,) = store.backlog()["inboxes"]
    assert box["key"] == BOT and box["waiting"] == 1
    # The chat wakes' own reader ran it, and handed it to the Bot handler.
    assert reads[0] == (BOT, box["address"])
    with pytest.raises(Fault):
        await handler.send(CHAT.inbox, {"id": "e"})
    await handler.stop()
    assert wakes.reader._kinds == {}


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
    assert await handler._first_signed(store, box, BOT) == bot_inbox._NOTHING
    store.send(address=box, event={"id": "x", "type": "kiro.event.match", "data": {}})
    assert await handler._first_signed(store, box, BOT) == bot_inbox._DROPPED
    assert store.backlog()["inboxes"][0]["waiting"] == 0
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    signed = mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0)
    store.send(address=box, event=signed)
    assert await handler._first_signed(store, box, BOT) == bot_inbox._READY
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
    from kiro_crew.channel_host import wake_batch
    from kiro_crew.testing.wait import await_until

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
    wakes = _wakes_on(store, state)
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: wakes)
    await handler.start()
    await await_until(handler._join, what="the handler joins the chat wakes")
    # A fresh reader after the start: the row is put back and wakes the Bot once.
    wakes.reader.watch(BOT, box)
    reader = wakes.reader._tasks[BOT]
    try:
        await await_until(reader, what="the reader ends once the Bot took its event")
    finally:
        reader.cancel()
    assert started == ["evt_evs_1_occ"]
    assert store.backlog()["inboxes"][0]["waiting"] == 0
    assert store.backlog()["inboxes"][0]["parked"] == 0
    assert BOT not in wakes.reader._tasks


@pytest.mark.asyncio
async def test_joining_finds_only_bot_inboxes_with_rows_and_never_reads_one_as_a_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    store.send(address=box, event={"id": "e1", "type": "kiro.event.match", "data": {}})
    store.ensure(key=address_of("idle"))
    reads: list[str] = []

    async def read(self: Any, key: str, *args: Any) -> None:
        reads.append(key)

    monkeypatch.setattr(BotInbox, "read", read)
    # With no Bot reader joined (MCP event subscriptions off), a full look reads no Bot
    # inbox, and never as a chat.
    wakes = _wakes_on(store, cron=object())
    await wakes.reader._find_waiting()
    assert wakes.reader._tasks == {}
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: wakes)
    assert handler._join_now() is wakes
    await asyncio.gather(*wakes.reader._ends)
    await asyncio.gather(*wakes.reader._tasks.values())
    assert reads == [BOT]
    # The engine never started: nothing was ever stored, so joining looks for nothing.
    quiet = _wakes_on(store)
    BotInbox(SimpleNamespace(dashboard_state=None), lambda: quiet)._join_now()
    assert quiet.reader._ends == set() and quiet.reader._kinds


def test_bot_readers_and_chat_readers_are_counted_apart() -> None:
    from kiro_crew.channel_host import wake_receiver

    wakes = _wakes_on(None)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: wakes)
    wakes.reader._kinds[bot_inbox.PREFIX] = handler
    wakes.reader._tasks = {address_of(f"b{n}"): None for n in range(3)}  # type: ignore[misc]
    wakes.reader._tasks[CHAT] = None  # type: ignore[assignment]
    assert wakes.reader._readers(CHAT) == 1
    assert wakes.reader._readers(BOT) == 3
    assert wake_receiver.CHATS_MAX > 3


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
    state = SimpleNamespace(get_slot=lambda key: None)
    wakes = _wakes_on(store, state)
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: wakes)
    handler._join_now()
    wakes.reader.watch(BOT, box)
    reader = wakes.reader._tasks[BOT]
    try:
        await await_until(reader, what="the reader of a gone Bot ends")
    finally:
        reader.cancel()
    assert store.backlog()["inboxes"] == []
    assert BOT not in wakes.reader._tasks and BOT not in wakes.reader._news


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


def _owner_names() -> set[str]:
    from kiro_crew.channel_host.wake_batch import Owner

    named = {name for name in vars(Owner) if not name.startswith("__")}
    # The Protocol's own bookkeeping is not an ask.
    return (named | set(Owner.__annotations__)) - {"_is_protocol", "_abc_impl"}


def test_every_owner_call_of_the_batcher_is_in_its_interface_and_both_owners_answer_it() -> None:
    import ast

    from kiro_crew.channel_host import wake_batch
    from kiro_crew.scheduling.chat_wakes import ChatWakes

    tree = ast.parse(Path(wake_batch.__file__).read_text(encoding="utf-8"))
    used = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        owner = node.value
        if isinstance(owner, ast.Attribute) and owner.attr == "_wakes":
            used.add(node.attr)
        elif isinstance(owner, ast.Name) and owner.id == "wakes":
            used.add(node.attr)
    names = _owner_names()
    # What the Batcher asks of its owner is written down, so a new ask reaches both owners.
    assert used and used <= names, used - names
    bot = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    chat = ChatWakes(SimpleNamespace(dashboard_state=None), {"path": "w.db", "account": "a"})
    for owner in (bot, chat):
        missing = sorted(name for name in names if not hasattr(owner, name))
        assert missing == [], (type(owner).__name__, missing)


@pytest.mark.asyncio
async def test_a_signed_event_goes_through_the_real_batcher_to_the_bots_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import wake_batch

    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    store.send(
        address=box,
        event=mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0),
    )
    started: list[tuple[str, bool]] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Message, **kw: Any):
        started.append((message.delivery_id, kw["crew"]))

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    state = SimpleNamespace(get_slot=lambda key: None, conversation_log=None)
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: None)
    thread = _thread()
    batcher = wake_batch.Batcher(handler, thread, is_for=thread.is_for)  # type: ignore[arg-type]

    async def take(message: Message) -> Any:
        return await handler._receive(thread, message)

    assert await batcher.dispatch(store, box, take) is True
    # One untrusted turn, named by its event id; the store holds nothing more for it.
    assert started == [("evt_evs_1_occ", False)]
    assert store.backlog()["inboxes"][0]["waiting"] == 0
    assert handler.news_for(thread) is None  # No chat wakes: nothing to mark.
    wakes = _wakes_on(store)
    wakes.reader._news[BOT] = asyncio.Event()
    joined = BotInbox(SimpleNamespace(dashboard_state=None), lambda: wakes)
    assert joined.news_for(thread) is wakes.reader._news[BOT]


@pytest.mark.asyncio
async def test_with_no_signing_key_a_bot_event_is_kept_until_a_start_that_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key: dict[str, Any] = {"value": b"k" * 32}
    monkeypatch.setattr(wake_rights, "_key", lambda label: key["value"])
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    store.send(
        address=box,
        event=mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0),
    )
    started: list[Any] = []

    async def receive(*args: Any, **kw: Any) -> None:
        started.append(kw)

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    # A start that cannot read the key: nothing tells a signed row from one that is not.
    key["value"] = None
    caplog.set_level("WARNING", logger="kiro_crew.channel_host.bot_inbox")
    for _ in range(2):
        assert await handler._first_signed(store, box, BOT) == bot_inbox._NO_KEY
    (inbox,) = store.backlog()["inboxes"]
    assert inbox["waiting"] == 1  # Kept, not acknowledged.
    lease = store.claim(address=box)
    message = Message(lease["delivery_id"], "crew", lease["event"])
    answer = await handler._receive(_thread(), message)
    assert answer is not None and answer.reason == bot_inbox.NO_KEY and started == []
    store.release(delivery_id=lease["delivery_id"], lease=lease["lease"], reason="")
    warned = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.channel_host.bot_inbox" and "cannot be read" in r.getMessage()
    ]
    assert len(warned) == 1  # One plain line per process.
    # A later start reads it: the same row is ready and runs.
    key["value"] = b"k" * 32
    assert await handler._first_signed(store, box, BOT) == bot_inbox._READY


def test_with_no_signing_key_a_bot_event_is_not_made_unsigned_and_a_chats_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wake_rights, "_key", lambda label: None)
    bot_row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    # Raised, the source keeps it owed in the row's outbox and sends it again.
    with pytest.raises(Fault):
        mcp_event_sink.signed_event(bot_row, "occ", "x", {"eventId": "e"}, 1.0)
    chat_row = {"id": "evs_2", "to": CHAT.inbox, "source": {"server": "fake"}}
    event = mcp_event_sink.signed_event(chat_row, "occ", "x", {"eventId": "e"}, 1.0)
    assert "mac" not in event["data"]  # A chat's keeps today's behaviour.


@pytest.mark.asyncio
async def test_a_wrong_signature_with_a_readable_key_is_still_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake"}}
    event = mcp_event_sink.signed_event(row, "occ", "x", {"eventId": "e"}, 1.0)
    event["data"]["mac"] = "0" * 64
    store.send(address=box, event=event)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    assert await handler._first_signed(store, box, BOT) == bot_inbox._DROPPED
    assert store.backlog()["inboxes"][0]["waiting"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "kind"),
    [
        (OWNER, "wakes"),
        ("bot_" + uuid.UUID(int=2, version=4).hex, "dropped"),
        ("", "dropped"),
        (None, "waits"),
    ],
    ids=["same_bot_id", "adopter", "gone", "unreadable"],
)
async def test_a_waiting_wake_of_a_bots_row_wakes_only_its_bot_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: Any, kind: str
) -> None:
    """A wake already in the inbox when its Bot is deleted and its store adopted wakes no
    one: the row's owner rides in the event, and the Bot at the address now must be it,
    at the first look, in a batch and at the turn's start."""
    from kiro_crew.channel_host import bot_id, wake_batch
    from kiro_crew.portable_events.worker import NotNow

    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    monkeypatch.setattr(bot_id, "current_owner", lambda slug: now)
    started: list[Any] = []

    async def receive(*args: Any, **kw: Any) -> None:
        started.append(kw)

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake", "owner": OWNER}}
    event = mcp_event_sink.signed_event(row, "occ", "[MCP event] x", {"eventId": "e"}, 1.0)
    assert event["data"]["owner"] == OWNER
    # Asked off the loop just before a turn of several is handed over.
    held = bot_inbox._hold(BOT, [wake_batch.Row("d1", "crew", event, False)])
    assert held == (None if kind == "wakes" else bot_inbox.OWNER_UNKNOWN)
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    store.send(address=box, event=event)
    handler = BotInbox(SimpleNamespace(dashboard_state=None), lambda: None)
    first = await handler._first_signed(store, box, BOT)
    assert first == (bot_inbox._DROPPED if kind == "dropped" else bot_inbox._READY)
    assert (bot_inbox._follows(BOT, event) is None) is (kind != "wakes")
    answer = await handler._receive(_thread(), Message("d1", "crew", event))
    if kind == "waits":
        assert answer == NotNow(bot_inbox.OWNER_UNKNOWN)
    assert len(started) == (1 if kind == "wakes" else 0)
    # A wake with no owner (a row made before owners) is the address's, as before.
    plain = mcp_event_sink.signed_event(
        {**row, "source": {"server": "fake"}}, "occ2", "[MCP event] x", {"eventId": "f"}, 1.0
    )
    assert "owner" not in plain["data"] and bot_inbox.foreign(BOT, plain) is False


@pytest.mark.asyncio
async def test_a_batch_whose_bot_id_changes_before_its_turn_starts_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two owned wakes pass the look; the Bot is replaced before the turn is handed over:
    no turn starts, and the next look drops both as another bot_id's."""
    from kiro_crew.channel_host import bot_id, wake_batch

    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)
    now = {"owner": OWNER}
    looks: list[int] = []

    def current_owner(slug: str) -> str:
        looks.append(1)
        # The first two answers are the look's, one per row: the Bot changes after them.
        return OWNER if len(looks) <= 2 else now["owner"]

    monkeypatch.setattr(bot_id, "current_owner", current_owner)
    store = _store(tmp_path)
    box = store.ensure(key=BOT)["address"]
    row = {"id": "evs_1", "to": BOT, "source": {"server": "fake", "owner": OWNER}}
    for occurrence in ("a", "b"):
        event = mcp_event_sink.signed_event(
            row, occurrence, "[MCP event] x", {"eventId": occurrence}, 1.0
        )
        store.send(address=box, event=event)
    started: list[Any] = []

    async def receive(*args: Any, **kw: Any) -> None:
        started.append(kw)

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    state = SimpleNamespace(get_slot=lambda key: None, conversation_log=None)
    handler = BotInbox(SimpleNamespace(dashboard_state=state), lambda: None)
    thread = _thread()
    batcher = wake_batch.Batcher(
        handler, thread, is_for=thread.is_for, follows=bot_inbox._follows, hold=bot_inbox._hold  # type: ignore[arg-type]
    )

    async def take(message: Message) -> Any:
        return await handler._receive(thread, message)

    now["owner"] = "bot_" + uuid.UUID(int=2, version=4).hex
    await batcher.dispatch(store, box, take)
    assert started == []
    while await batcher.dispatch(store, box, take):
        pass
    assert started == []
    assert store.backlog()["inboxes"][0]["waiting"] == 0
