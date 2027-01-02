"""A Bot subscribed to a remote (Streamable HTTP) MCP server's events.

The real MCP source, its ``events.db``, the real remote holders on the loopback
:class:`FakeStreamableHttpServer` (push and poll), the real held-text store, and the real
Bot inbox and its batch look on a real inbox store. Only the turn itself is a stand-in
(``inbox_worker._receive``) that records what the Bot's thread would be given.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer
from test_mcp_resource_subscription_remote import SERVER, SESSION
from test_remote_mcp_events_subscribe import (  # noqa: F401 - fixtures
    ARGS,
    COMMENTS,
    SCHEMA,
    SERVER_TEXT,
    Gateway,
    _a_signing_key,
    _Inbox,
    _no_leftover_links,
    _remote_names,
)

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.channel_host import bot_id, bot_inbox, held_text, inbox_worker, wake_batch
from kiro_crew.channel_host.bot_inbox import BotInbox, _Thread, address_of
from kiro_crew.dashboard.mcp_event_sink import signed_event
from kiro_crew.events.api import Refused
from kiro_crew.mcp_gateway import remote_event_holder as rms
from kiro_crew.mcp_gateway import remote_held_texts as rht
from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

BOT = address_of("momo")
#: The Bot's ``bot_id``, and another Bot's (one that adopted its memory).
OWNER = "bot_" + uuid.UUID(int=1, version=4).hex
OTHER = "bot_" + uuid.UUID(int=2, version=4).hex
#: Another session of the same Bot (a new thread session key).
LATER = "dashboard:member-momo-2"
POLLED = "files.poll.only"


def _owners_turn() -> bool:
    return True


class _Owner:
    """The ``bot_id`` at the Bot's address now, as the source and the inbox read it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = OWNER
        monkeypatch.setattr(bot_id, "current_owner", lambda slug: self.now)

    async def __call__(self, address: str) -> str:
        return self.now if address == BOT else ""


class _Turns:
    """The Bot thread's turns: ``inbox_worker._receive`` recording what it was given. A
    delivery id it took once is a repeat after that, as the thread's own row makes it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.given: list[dict[str, Any]] = []
        #: Raised once before the turn starts, when set (a kill there).
        self.kill_before: BaseException | None = None
        monkeypatch.setattr(inbox_worker, "_receive", self._receive)

        async def already_ran(batcher: Any, rows: list[Any]) -> set[str]:
            return {row.id for row in rows if row.id in self.ids()}

        monkeypatch.setattr(wake_batch.Batcher, "_already_ran", already_ran)

    async def _receive(self, *_a: Any, **kw: Any) -> None:
        message = _a[4]
        if self.kill_before is not None:
            killed, self.kill_before = self.kill_before, None
            raise killed
        if message.delivery_id not in self.ids():
            self.given.append({"id": message.delivery_id, **kw})
        return None

    def ids(self) -> list[str]:
        return [turn["id"] for turn in self.given]


def _thread() -> Any:
    thread = _Thread(BOT)
    thread.tab, thread.member = "member-momo", "Momo"
    return thread


def _handler() -> BotInbox:
    state = SimpleNamespace(get_slot=lambda key: None, conversation_log=None)
    return BotInbox(SimpleNamespace(dashboard_state=state), lambda: None)


async def _subscribe(gw: Gateway, event: str = COMMENTS, session: str = SESSION) -> str:
    answer = await gw.source.subscribe(
        session, BOT, SERVER, event, dict(ARGS), "read it", owner=OWNER, owner_turn=_owners_turn
    )
    assert answer["started"] is True, answer
    return str(answer["id"])


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> _Owner:
    return _Owner(monkeypatch)


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> _Turns:
    return _Turns(monkeypatch)


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer(events_capable=True).start()
    fake.event_types[0]["inputSchema"] = SCHEMA
    fake.event_data = {"comment": SERVER_TEXT}
    yield fake
    await fake.stop()


@pytest_asyncio.fixture
async def gw(tmp_path: Path, server: Any, owner: _Owner):
    inbox = _Inbox()
    kick = _Kick()
    gateway = Gateway(tmp_path, server, inbox, owner_now=owner, poll_sleep=kick)
    gateway.inbox = inbox  # type: ignore[attr-defined]
    gateway.kick = kick  # type: ignore[attr-defined]
    await gateway.start()
    yield gateway
    await gateway.stop()


class _Kick:
    """The poll loop's sleep: each wait lasts until the test logs the next event."""

    def __init__(self) -> None:
        self.event = asyncio.Event()

    async def __call__(self, _secs: float) -> None:
        await self.event.wait()
        self.event.clear()


def _emit(gw: Gateway, server: Any, event: str, event_id: str) -> None:
    if event == COMMENTS:
        server.emit_event(COMMENTS, ARGS, event_id)
    else:
        server.log_event(POLLED, ARGS, event_id)
        gw.kick.event.set()  # type: ignore[attr-defined]


# -- subscribe, one event, one turn -------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("event", [COMMENTS, POLLED], ids=["push", "poll"])
async def test_the_owners_turn_subscribes_the_bot_and_one_event_is_one_untrusted_turn(
    gw: Gateway, server: Any, turns: _Turns, event: str
) -> None:
    row_id = await _subscribe(gw, event)
    row = gw.row(row_id)
    # Owned by the Bot's bot_id, held through the session of the thread that made it.
    assert row["source"]["owner"] == OWNER and row["made_by"] == SESSION and row["to"] == BOT
    if event == COMMENTS:
        await async_wait_until(lambda: server.event_stream_count() == 1)
    _emit(gw, server, event, "ev-one")
    await async_wait_until(lambda: len(gw.inbox.to(BOT)) == 1)  # type: ignore[attr-defined]
    (sent,) = gw.inbox.to(BOT)  # type: ignore[attr-defined]
    # The inbox holds a fixed line and a reference only.
    assert SERVER_TEXT not in json.dumps(sent) and "ev-one" not in json.dumps(sent)
    assert gw.texts.count(row_id) == 1
    sent = {k: v for k, v in sent.items() if k != "_to"}
    assert await _handler()._receive(_thread(), Message("d1", "crew", sent)) is None
    (turn,) = turns.given
    # The server's data reaches the turn, untrusted, inside the outside-data frame.
    assert turn["id"] == sent["id"] and turn["crew"] is False and turn["signed"] is True
    assert turn["own_text"].startswith("[Wake-up, untrusted")
    assert SERVER_TEXT in turn["own_text"] and "MCP event, untrusted]" in turn["own_text"]
    # Let go once the turn took it; a repeat of the same id starts none.
    assert gw.texts.count(row_id) == 0
    assert await _handler()._receive(_thread(), Message("d2", "crew", sent)) is None
    assert turns.ids() == [sent["id"]]


@pytest.mark.asyncio
async def test_only_the_owners_own_turn_subscribes_or_cancels_a_bots_remote_row(
    gw: Gateway, server: Any
) -> None:
    """A turn an event woke (or any other caller) asks with no owner's turn: refused."""
    with pytest.raises(Refused) as refused:
        await gw.source.subscribe(SESSION, BOT, SERVER, COMMENTS, dict(ARGS), "x", owner=OWNER)
    assert refused.value.code == "not_owner_turn"
    assert gw.events.rows_of_kind("mcp") == []
    row_id = await _subscribe(gw)
    with pytest.raises(Refused):
        await gw.source.cancel(SESSION, BOT, row_id, owner=OWNER)
    assert gw.row(row_id)["health"] != "gone"


@pytest.mark.asyncio
async def test_another_session_of_the_bot_lists_and_cancels_it_and_another_bot_sees_nothing(
    gw: Gateway, server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rms, "LIST_LINGER_SECS", 0)
    row_id = await _subscribe(gw)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    listed = await gw.source.rows(LATER, BOT, owner=OWNER)
    assert [r["id"] for r in listed["rows"]] == [row_id]
    assert (await gw.source.rows(LATER, BOT, owner=OTHER))["rows"] == []
    assert await gw.source.cancel(LATER, BOT, row_id, owner=OTHER, owner_turn=_owners_turn) is False
    assert await gw.source.cancel(LATER, BOT, row_id, owner=OWNER, owner_turn=_owners_turn)
    # Its stream and its holder's spec go with it.
    await async_wait_until(lambda: server.event_stream_count() == 0)
    await async_wait_until(lambda: not gw.remote._holders)
    specs = tmp_path / "events" / rms.SPECS_FILENAME
    assert not specs.exists() or SESSION not in specs.read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("now", ["", OTHER], ids=["deleted", "adopted"])
async def test_a_gone_bots_remote_row_wakes_no_one_and_holds_no_text(
    gw: Gateway, server: Any, owner: _Owner, now: str
) -> None:
    row_id = await _subscribe(gw)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    owner.now = now
    server.emit_event(COMMENTS, ARGS, "ev-late")
    # The row ends before any wake is sent, so no text is ever held for it.
    await async_wait_until(
        lambda: (gw.events.get(row_id) or {"health": "gone"})["health"] == "gone", off_loop=True
    )
    assert gw.inbox.to(BOT) == []  # type: ignore[attr-defined]
    assert gw.texts.count(row_id) == 0
    assert (await gw.source.rows(SESSION, BOT, owner=now or OTHER))["rows"] == []


@pytest.mark.asyncio
async def test_a_bot_row_counts_in_the_rows_of_the_session_that_made_it(
    gw: Gateway, server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shortcut kept as ruled: rows are counted per session of the Bot's thread."""
    from kiro_crew.events import api, local

    monkeypatch.setitem(local.ROWS_PER_MAKER, api.SOURCE_MCP, 1)
    await _subscribe(gw)
    with pytest.raises(Refused):
        await gw.source.subscribe(
            SESSION, "inbox:chat-a", SERVER, COMMENTS, {"artifactId": "art_2"}, "x"
        )
    # Another session of the same Bot counts its own.
    await gw.source.subscribe(
        LATER,
        BOT,
        SERVER,
        COMMENTS,
        {"artifactId": "art_3"},
        "x",
        owner=OWNER,
        owner_turn=_owners_turn,
    )


# -- restarts and the session that made the row -------------------------------


@pytest.mark.asyncio
async def test_with_the_making_session_gone_the_row_polls_on_from_its_stored_spec(
    tmp_path: Path, server: Any, owner: _Owner, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat slot that made the row is deleted and the gateway restarts: its holder is
    admitted from the stored spec, and the Bot's next thread still gets each event once.
    With that checkout gone too, the row waits and says why, and the Bot cancels it."""
    _floor_monkeypatch.setattr(rms, "LIST_LINGER_SECS", 0)
    inbox = _Inbox()
    first = await Gateway(tmp_path, server, inbox, owner_now=owner).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-a")
    await async_wait_until(lambda: len(inbox.to(BOT)) == 1)
    await first.stop()
    server.emit_event(COMMENTS, ARGS, "ev-b")
    second = Gateway(tmp_path, server, inbox, owner_now=owner)
    second.live = False  # No runtime for the session that made it: that slot is gone.
    await second.start()
    try:
        await async_wait_until(lambda: len(inbox.to(BOT)) == 2)
        assert len({e["id"] for e in inbox.to(BOT)}) == 2
        assert [r["id"] for r in (await second.source.rows(LATER, BOT, owner=OWNER))["rows"]] == [
            row_id
        ]
    finally:
        await second.stop()
    # Its checkout is gone as well: no entry can be read for it any more.
    _floor_monkeypatch.setattr(rh, "stored_entry", lambda *_a, **_k: None)
    third = Gateway(tmp_path, server, inbox, owner_now=owner)
    third.live = False
    await third.start()
    try:
        await async_wait_until(
            lambda: "server_not_attached" in third.row(row_id)["reason"],
            off_loop=True,
            describe=lambda: str(third.events.get(row_id)),
        )
        assert third.row(row_id)["health"] == "retrying"
        assert await third.source.cancel(LATER, BOT, row_id, owner=OWNER, owner_turn=_owners_turn)
        await async_wait_until(lambda: not third.remote._holders)
        specs = tmp_path / "events" / rms.SPECS_FILENAME
        assert not specs.exists() or SESSION not in specs.read_text(encoding="utf-8")
    finally:
        await third.stop()


# -- the Bot inbox: hand-over, let go, and the crash order --------------------


#: The inbox store's wall time: fixed, as every wake here is due near it.
_START = 1_800_000_000.0


def _store(tmp_path: Path, late: float = 0.0) -> Any:
    """The Bot inbox store; *late*, seconds on its clock, so a dead reader's lease is over."""
    clock = ManualClock(start=_START + late, monotonic_start=_START + late)
    return SqliteStore(tmp_path / "wakes.db", clock=clock.time).for_account("crew")


async def _held_wakes(
    tmp_path: Path, texts: list[str], lost: list[str] | None = None
) -> tuple[rht.EventHeldTexts, list[dict[str, Any]]]:
    """The wakes a remote row of the Bot sends, each text held in the real store."""
    store = rht.EventHeldTexts(
        tmp_path / "events" / rht.FILENAME, on_lost=(lost.append if lost is not None else None)
    )
    held_text.register(rht.KIND, store)
    row = {
        "id": "evs_000000000001",
        "to": BOT,
        "grant": "",
        "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS, "owner": OWNER},
    }
    store.mark(row["id"], "https://x", "s", 1.0)
    built: list[dict[str, Any]] = []

    async def keep(_address: str, event: dict[str, Any]) -> None:
        built.append(event)

    hold = rht.holding_sender(keep, signed_event, store, SimpleNamespace(get=lambda _id: row))
    for n, text in enumerate(texts):
        payload = {"server": SERVER, "event": COMMENTS, "eventId": f"ev-{n}"}
        await hold(BOT, signed_event(row, f"{n:032x}", text, payload, 1.8e9 + n))
    return store, built


@pytest.mark.asyncio
async def test_a_batch_look_hands_the_text_over_and_lets_it_go_before_the_ack(
    tmp_path: Path, owner: _Owner, turns: _Turns
) -> None:
    texts, (one, two) = await _held_wakes(tmp_path, ["SECRET-ONE", "SECRET-TWO"])
    port = _store(tmp_path)
    box = port.ensure(key=BOT)["address"]
    for event in (one, two):
        port.send(address=box, event=event)
    handler = _handler()
    thread = _thread()

    async def take(message: Message) -> Any:
        return await handler._receive(thread, message)

    batcher = handler.batcher(thread)
    while await batcher.dispatch(port, box, take):
        pass
    # One turn for both, with each text; both let go; nothing waits.
    shown = " ".join(turn["own_text"] for turn in turns.given)
    assert "SECRET-ONE" in shown and "SECRET-TWO" in shown
    assert texts.count("evs_000000000001") == 0
    assert port.backlog()["inboxes"][0]["waiting"] == 0
    # The outbox sends one again (it did not hear the ack): no turn, nothing read as lost.
    port.send(address=box, event=two)
    while await batcher.dispatch(port, box, take):
        pass
    assert len(turns.given) == 1


@pytest.mark.asyncio
async def test_a_gone_text_starts_no_turn_and_one_that_cannot_be_read_waits(
    tmp_path: Path, owner: _Owner, turns: _Turns
) -> None:
    lost: list[str] = []
    texts, (gone, kept) = await _held_wakes(tmp_path, ["GONE", "KEPT"], lost)
    texts.let_go(gone["id"], BOT)
    handler = _handler()
    assert await handler._receive(_thread(), Message("d1", "crew", gone)) is None
    assert lost == [gone["id"]] and turns.given == []
    # Its store not there yet: the row waits, never lost, never let go.
    moved = tmp_path / "moved.db"
    held_text.unregister(rht.KIND, texts)
    # Off the loop: on the event-loop thread the helper does not retry on Windows.
    await asyncio.to_thread(rename_with_retry, tmp_path / "events" / rht.FILENAME, moved)
    answer = await handler._receive(_thread(), Message("d2", "crew", kept))
    assert answer is not None and "cannot be read yet" in answer.reason
    await asyncio.to_thread(rename_with_retry, moved, tmp_path / "events" / rht.FILENAME)
    held_text.register(rht.KIND, texts)
    assert texts.count("evs_000000000001") == 1 and turns.given == []


@pytest.mark.asyncio
async def test_a_row_for_another_bot_and_a_gone_bots_rows_let_their_texts_go(
    tmp_path: Path, owner: _Owner, turns: _Turns
) -> None:
    texts, (first, second, third) = await _held_wakes(tmp_path, ["A", "B", "C"])
    owner.now = OTHER  # Another Bot adopted the slug.
    handler = _handler()
    assert await handler._receive(_thread(), Message("d1", "crew", first)) is None
    assert turns.given == [] and texts.count("evs_000000000001") == 2
    # Dropped at the first look, before any thread opens: its text goes too.
    port = _store(tmp_path)
    box = port.ensure(key=BOT)["address"]
    port.send(address=box, event=second)
    assert await handler._first_signed(port, box, BOT) == bot_inbox._DROPPED
    assert texts.count("evs_000000000001") == 1
    # The Bot is gone for good: every row is dropped, its text with it, before the ack.
    port.send(address=box, event=third)
    assert await handler._drop_all(port, box, BOT) is True
    assert texts.count("evs_000000000001") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", ["stripped", "rewritten"])
async def test_a_deleted_bots_text_never_reaches_the_bot_that_took_its_address(
    tmp_path: Path, owner: _Owner, turns: _Turns, edit: str
) -> None:
    """The event's ``owner`` is not signed, so the text is handed over only for the
    ``bot_id`` its store kept at the send: an inbox event whose owner was removed or set to
    the new Bot's starts no turn, by the batch look or alone, and its text goes."""
    lost: list[str] = []
    texts, (event, again) = await _held_wakes(tmp_path, ["PREDECESSOR-1", "PREDECESSOR-2"], lost)
    owner.now = OTHER  # Another Bot took the address.
    for sent in (event, again):
        if edit == "stripped":
            del sent["data"]["owner"]
        else:
            sent["data"]["owner"] = OTHER
        assert bot_inbox.foreign(BOT, sent) is False  # the event alone cannot tell
    assert held_text.resolve(event, BOT) is held_text.GONE
    port = _store(tmp_path)
    box = port.ensure(key=BOT)["address"]
    port.send(address=box, event=event)
    handler = _handler()
    thread = _thread()

    async def take(message: Message) -> Any:
        return await handler._receive(thread, message)

    batcher = handler.batcher(thread)
    while await batcher.dispatch(port, box, take):
        pass
    assert await handler._receive(thread, Message("d1", "crew", again)) is None
    assert turns.given == [] and sorted(lost) == sorted([event["id"], again["id"]])
    assert texts.count("evs_000000000001") == 0
    # The Bot's own bot_id cannot be read now: the text waits, never lost.
    owner.now = None  # type: ignore[assignment]
    texts2, (later,) = await _held_wakes(tmp_path / "b", ["LATER"])
    assert held_text.resolve(later, BOT) is held_text.WAIT


def test_a_webhook_message_to_a_bot_is_never_foreign() -> None:
    """A webhook message names a held text of its own kind and no owner: it is the Bot's."""
    event = {
        "id": "evt_w_1",
        "type": "kiro.webhook.message",
        "data": {held_text.HELD_KEY: held_text.reference("webhook", "evt_w_1")},
    }
    assert held_text.held_of(event) is not None
    assert bot_inbox.foreign(BOT, event) is False


class _Kill(BaseException):
    """The gateway dies here: nothing after it in this process runs."""


@pytest.mark.asyncio
@pytest.mark.parametrize("at", ["before_turn", "before_let_go", "before_ack", "after_ack"])
async def test_a_kill_at_each_step_gives_one_turn_and_leaves_no_text(
    tmp_path: Path, owner: _Owner, turns: _Turns, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    """Turn start, let go, ack, in that order: a kill between any two, then a fresh reader
    of the same store, gives one turn, loses no text before it, and keeps none after."""
    texts, (event,) = await _held_wakes(tmp_path, ["THE-TEXT"])
    port = _store(tmp_path)
    box = port.ensure(key=BOT)["address"]
    port.send(address=box, event=event)
    thread = _thread()
    handler = _handler()

    async def take(message: Message) -> Any:
        return await handler._receive(thread, message)

    real_let_go, real_ack = held_text.let_go, type(port).ack
    if at == "before_turn":
        turns.kill_before = _Kill()
    elif at == "before_let_go":

        def let_go(*_a: Any) -> None:
            raise _Kill()

        monkeypatch.setattr(held_text, "let_go", let_go)
    elif at == "before_ack":

        def ack(*_a: Any, **_k: Any) -> None:
            raise _Kill()

        monkeypatch.setattr(type(port), "ack", ack)
    if at != "after_ack":
        with pytest.raises(_Kill):
            await handler.batcher(thread).dispatch(port, box, take)
    else:
        assert await handler.batcher(thread).dispatch(port, box, take)
        # The outbox did not hear the ack: it sends the same wake again.
        port.send(address=box, event=event)
    monkeypatch.setattr(held_text, "let_go", real_let_go)
    monkeypatch.setattr(type(port), "ack", real_ack)
    # A fresh gateway: the dead one's lease is over.
    again = _store(tmp_path, late=4000.0)
    fresh = _handler()

    async def take_again(message: Message) -> Any:
        return await fresh._receive(thread, message)

    batcher = fresh.batcher(thread)
    while await batcher.dispatch(again, box, take_again):
        pass
    assert turns.ids() == [event["id"]]
    assert "THE-TEXT" in turns.given[0]["own_text"]
    assert texts.count("evs_000000000001") == 0
    assert again.backlog()["inboxes"][0]["waiting"] == 0


def test_a_held_texts_file_an_earlier_build_made_gets_the_owner_column(tmp_path: Path) -> None:
    """Its texts keep working for a chat; a Bot's text needs the owner this build keeps."""
    import sqlite3

    path = tmp_path / rht.FILENAME
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE held (ref TEXT PRIMARY KEY, row_id TEXT NOT NULL, address TEXT NOT NULL,"
        " text TEXT NOT NULL, kept REAL NOT NULL, settled INTEGER NOT NULL DEFAULT 0);"
        "INSERT INTO held(ref, row_id, address, text, kept) VALUES"
        " ('evt_evs_1_a', 'evs_1', 'inbox:chat-a', 'old', 1.0);"
    )
    db.close()
    texts = rht.EventHeldTexts(path)
    assert texts.text("evt_evs_1_a", "inbox:chat-a") == "old"
    texts.put("evt_evs_1_b", "evs_1", BOT, "new", OWNER)
    assert texts.count("evs_1") == 2
