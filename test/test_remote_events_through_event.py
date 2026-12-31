"""End to end: an event a remote MCP server pushes reaches the chat's inbox through Event.

The real remote holder service on the loopback :class:`FakeStreamableHttpServer` (events
extension, ``push``), its sink the real Event resource source
(``mcp_gateway.resource_subscriptions.event_service`` on), and the real chat wakes inbox.
Only the chat's turn is a stand-in. A restart closes all three and builds them again on
the same data home.

The source's clock and sleep are the test's own: a window closes only when the test moves
the clock, so what folds into one wake is decided by the test, never by timing.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer
from test_mcp_resource_subscription_remote import SERVER, SESSION, _service, _Vault

from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard import resource_event_sink as sink
from kiro_crew.dashboard.resource_wakes import KIND_MAY_HAVE_CHANGED, KIND_UPDATED
from kiro_crew.events.local import LocalEvents, source_key
from kiro_crew.events.resource_source import SOURCE_RESOURCE, THIS, ResourceSource
from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.mcp_gateway.resource_events_http import event_uri
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_MAY_HAVE_CHANGED,
    EVENT_UPDATED,
    ResourceSubscriptionService,
)
from kiro_crew.mcp_gateway.resource_subscriptions_retire import set_active_service
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until

COMMENTS = "files.comment.changed"
ARGS = {"artifactId": "art_1"}
KEY = event_uri(COMMENTS, ARGS)
INSTRUCTION = "read the new comment"
CHAT = Conversation("remote-a", "dashboard_remote-a", "2026-12-31T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
WINDOW = 60.0


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer(events_capable=True).start()
    yield fake
    await fake.stop()


@pytest.fixture(autouse=True)
def _no_leftover_links():
    yield
    assert not rh._LINKS, "a remote link outlived its holders"


class Chat:
    """The chat's reader: what each turn took."""

    def __init__(self) -> None:
        self.taken: list[dict[str, Any]] = []

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        self.taken.append({"event": message.event, "delivery_id": message.delivery_id, **kw})
        return None

    def ids(self) -> list[str]:
        """Every inbox event taken, one turn or many (``wake_batch``)."""
        return [i for t in self.taken for i in t.get("turn_ids") or [t["delivery_id"]]]


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


class Clock:
    """The source's ``now`` and ``sleep``: a sleep ends only when :meth:`advance` passes it."""

    def __init__(self) -> None:
        self.t = 1_800_000_000.0
        self._moved = asyncio.Event()

    def now(self) -> float:
        return self.t

    async def sleep(self, secs: float) -> None:
        until = self.t + secs
        while self.t < until:
            self._moved.clear()
            await self._moved.wait()

    def advance(self, secs: float) -> None:
        self.t += secs
        self._moved.set()


class Tap:
    """The holder service's sink: records what the holder handed on, then hands it to the
    source. An event of the kind in :attr:`hold` waits here until :meth:`release`, so a
    test decides which of two events the source stores first."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.to: Any = None
        self.hold = ""
        self._held: list[Any] = []

    def __call__(self, event: Any) -> None:
        if event.uri == KEY:
            self.seen.append(event.kind)
            if event.kind == self.hold:
                self._held.append(event)
                return
        self.to(event)

    def release(self) -> None:
        self.hold = ""
        held, self._held = self._held, []
        for event in held:
            self.to(event)


class Gateway:
    """One life of the three parts, built as the broker builds them."""

    def __init__(self, home: Path, server: FakeStreamableHttpServer, clock: Clock) -> None:
        self.tap = Tap()
        self.wakes: ChatWakes = build(_orch(), ENTRY)
        self.service: ResourceSubscriptionService = _service(
            home, self.tap, _Vault(), {"url": server.url}  # type: ignore[arg-type]
        )
        inbox = sink.ChatInbox(lambda: self.wakes)

        async def where(_session_key: str, _to: str) -> str:
            return THIS

        self.events = LocalEvents(sink.store_path(home), inbox)
        self.source = ResourceSource(
            self.events,
            self.service,
            where,
            build_event=sink.signed_event,
            async_send=inbox,
            window_secs=WINDOW,
            now=clock.now,
            sleep=clock.sleep,
            intake_sleep=clock.sleep,
        )
        self.tap.to = self.source.handle
        self._stopped = False

    async def start(self) -> "Gateway":
        await self.wakes.start()
        await self.service.start()
        # The process's service, as the broker installs it: the reader asks it whether a
        # resource wake's subscription is still held (``resource_wake_held``).
        set_active_service(self.service)
        await self.source.start()
        return self

    async def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        await self.source.close()
        await self.service.close()
        set_active_service(None)
        await self.wakes.stop()

    def rows(self) -> list[dict[str, Any]]:
        return self.events.rows(source_key(SOURCE_RESOURCE, SERVER))


#: The chat's tab, open on the subscribed session and showing :data:`CHAT`.
TAB = SimpleNamespace(
    key=CHAT.tab,
    session_key=SESSION,
    messages=[],
    is_closing=False,
    window_pending=False,
    turn_running=False,
    running=False,
    task=None,
    _queue=[],
)


@pytest.fixture(autouse=True)
def _the_tab_shows_the_chat(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import chat_utils
    from kiro_crew.scheduling import chat_wakes

    patch = _floor_monkeypatch
    patch.setattr(chat_wakes, "conversation_of", lambda slot: CHAT if slot is TAB else None)
    patch.setattr(chat_utils, "effective_session_key", lambda slot: slot.session_key)


class _State:
    """The dashboard with the one tab. A class, not a namespace: the reader's tab lookups
    hold it by weak reference."""

    conversation_log = None

    def get_slot(self, key: str) -> Any:
        return TAB if key == CHAT.tab else None

    def notify(self, *_a: Any, **_k: Any) -> None:
        return None


def _orch() -> Any:
    return SimpleNamespace(dashboard_state=_State())


async def _bind(sub_id: str) -> tuple[str, str]:
    """What the subscribing turn's commit stores: the chat's inbox and the setter's right."""
    said = sink._said(SERVER, sub_id, KEY, INSTRUCTION)
    return CHAT.inbox, wake_rights.sign_grant(CHAT.inbox, sub_id, said, follows=True)


async def _subscribe(gw: Gateway, server: FakeStreamableHttpServer) -> str:
    answer = await gw.service.subscribe(
        SESSION, SERVER, KEY, instruction=INSTRUCTION, bind_for=_bind
    )
    assert "result" in answer
    await async_wait_until(lambda: server.event_stream_count() == 1)
    meta = gw.service.subscription(SESSION, SERVER, KEY)
    assert meta is not None and meta.to == CHAT.inbox
    return meta.id


async def _taken(chat: Chat, n: int) -> None:
    await async_wait_until(lambda: len(chat.ids()) >= n, describe=lambda: f"{chat.taken}")


async def _settled(gw: Gateway) -> dict[str, Any]:
    """The one row once nothing is owed or pending: no further wake can come from it."""

    def done() -> bool:
        rows = gw.rows()
        return len(rows) == 1 and not rows[0]["state"].get("owed") and not rows[0]["pending"]

    await async_wait_until(done, off_loop=True)
    return (await asyncio.to_thread(gw.rows))[0]


@pytest.mark.asyncio
async def test_one_event_is_one_row_and_one_inbox_event_and_a_repeated_id_is_none(
    home: Path, server: FakeStreamableHttpServer, chat: Chat
) -> None:
    clock = Clock()
    gw = await Gateway(home, server, clock).start()
    try:
        sub_id = await _subscribe(gw, server)
        assert server.emit_event(COMMENTS, ARGS, "ev-a") == 1
        await _taken(chat, 1)
        row = await _settled(gw)
        assert row["id"] == sub_id and row["to"] == CHAT.inbox
        assert row["source"] == {"kind": SOURCE_RESOURCE, "server": SERVER, "uri": KEY}
        assert chat.ids() == [f"evt_{sub_id}_1"]
        taken = chat.taken[0]
        assert taken["event"]["data"]["source"] == f"resource:{SERVER}"
        assert KEY in taken["own_text"] and INSTRUCTION in taken["own_text"]
        assert f"- {KIND_UPDATED}" in taken["own_text"]
        # Only the URI and the setter's words: the chat keeps its own mode, as today.
        assert taken["crew"] is True and taken["signed"] is True

        # The window has closed: an event now would wake at once, unfolded.
        clock.advance(WINDOW)
        server.emit_event(COMMENTS, ARGS, "ev-a")  # a repeat of a delivered id
        server.emit_event(COMMENTS, ARGS, "ev-c")
        # One stream, read in order: ev-c handed on means the repeat was read first.
        await async_wait_until(lambda: gw.tap.seen.count(EVENT_UPDATED) == 2)
        assert gw.tap.seen == [EVENT_UPDATED, EVENT_UPDATED]
        await _taken(chat, 2)
        await _settled(gw)
        assert chat.ids() == [f"evt_{sub_id}_1", f"evt_{sub_id}_2"]
        assert len(gw.rows()) == 1
    finally:
        await gw.stop()


async def _stored(gw: Gateway, *marks: str) -> None:
    """Until the one row's owed window carries every one of *marks* (``may_have_changed``
    once a gap is folded, ``bare`` once anything with no server text is), and no update
    waits in the source's intake: everything handed to the source is in the row. The
    intake check is what holds: ``handle`` queues at once and the drain task ends only
    after the last queued update is stored."""

    def marked() -> bool:
        rows = gw.rows()
        state = rows[0]["state"] if len(rows) == 1 else {}
        return bool(state.get("owed")) and all(state.get(m) for m in marks)

    await async_wait_until(marked, off_loop=True)
    await async_wait_until(lambda: not gw.source._drainers)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_first", [EVENT_MAY_HAVE_CHANGED, EVENT_UPDATED])
async def test_a_restart_resumes_from_the_stored_cursor_with_no_loss_and_no_repeat(
    home: Path, server: FakeStreamableHttpServer, chat: Chat, stored_first: str
) -> None:
    clock = Clock()
    gw = await Gateway(home, server, clock).start()
    try:
        sub_id = await _subscribe(gw, server)
        # Another key's event first: the stream opened at ``c.0``, and ev-a's own cursor is
        # ``c.1``, so the restart below shows the cursor moved on delivery.
        assert server.emit_event(COMMENTS, {"artifactId": "art_2"}, "ev-other") == 0
        server.emit_event(COMMENTS, ARGS, "ev-a")
        await _taken(chat, 1)
        await _settled(gw)
    finally:
        await gw.stop()
    await async_wait_until(lambda: server.event_stream_count() == 0)
    # Sent while the gateway is down. The server replays from the stored cursor, so the
    # new stream carries ev-a again and then ev-b.
    server.emit_event(COMMENTS, ARGS, "ev-b")

    again = Gateway(home, server, clock)
    # The other of the two waits in the tap, so the source stores *stored_first* first.
    again.tap.hold = (
        EVENT_UPDATED if stored_first == EVENT_MAY_HAVE_CHANGED else EVENT_MAY_HAVE_CHANGED
    )
    try:
        await again.start()
        await async_wait_until(lambda: server.event_stream_count() == 1)
        assert server.stream_requests[0]["cursor"] is None
        assert server.stream_requests[-1]["cursor"] == "c.1"
        # The holder hands on the one "may have changed" it owes a restored key that
        # delivered an event (resource_events_http.py, ``shortcut:``), then ev-b, never
        # ev-a. The order is fixed: the restored holder takes its refs and reports that
        # gap inside ``RemoteResourceHolder.start``, before the link task opens the
        # stream, so ev-b meets a held ref and never waits in ``_pending``.
        await async_wait_until(lambda: len(again.tap.seen) >= 2)
        assert again.tap.seen == [EVENT_MAY_HAVE_CHANGED, EVENT_UPDATED]
        # The first one stored, the other still held in the tap: nothing woke yet.
        await _stored(
            again, "may_have_changed" if stored_first == EVENT_MAY_HAVE_CHANGED else "bare"
        )
        again.tap.release()
        # Both stored in the window of the wake before the restart: they fold into one.
        await _stored(again, "may_have_changed", "bare")
        assert chat.ids() == [f"evt_{sub_id}_1"]
        clock.advance(WINDOW)
        await _taken(chat, 2)
        row = await _settled(again)
        assert row["id"] == sub_id
        assert chat.ids() == [f"evt_{sub_id}_1", f"evt_{sub_id}_2"]
        assert f"- {KIND_MAY_HAVE_CHANGED}" in chat.taken[-1]["own_text"]
        assert len(again.rows()) == 1
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_held_text_reaches_its_turn_and_a_gone_one_starts_none(
    home: Path, chat: Chat
) -> None:
    """The real chat reader hands a held reference over as its text, removes it once the
    turn took it, and takes a reference whose text is gone with no turn, told once."""
    from kiro_crew.channel_host import held_text
    from kiro_crew.dashboard.mcp_event_sink import signed_event
    from kiro_crew.mcp_gateway import remote_held_texts as rht

    lost: list[str] = []
    texts = rht.EventHeldTexts(home / "events" / rht.FILENAME, on_lost=lost.append)
    held_text.register(rht.KIND, texts)
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    try:
        row = {
            "id": "evs_000000000001",
            "to": CHAT.inbox,
            "grant": "",
            "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS},
        }
        texts.mark(row["id"], "https://x", "s", 1.0)
        built: list[dict[str, Any]] = []

        async def keep(_address: str, event: dict[str, Any]) -> None:
            built.append(event)

        rows = SimpleNamespace(get=lambda _row_id: row)
        hold = rht.holding_sender(keep, signed_event, texts, rows)
        payload = {"server": SERVER, "event": COMMENTS}
        for occurrence, text, due in (
            ("a" * 32, "SECRET-ONE", 1.8e9),
            ("b" * 32, "SECRET-TWO", 1.8e9 + 1),
        ):
            said = signed_event(row, occurrence, text, {**payload, "eventId": text}, due)
            await hold(CHAT.inbox, said)
        kept, gone = built
        texts.let_go(gone["id"], CHAT.inbox)  # its text went before the chat took it
        send = sink.ChatInbox(lambda: wakes)
        assert "SECRET" not in str(kept) and "SECRET" not in str(gone)
        await send(CHAT.inbox, kept)
        await _taken(chat, 1)
        assert "SECRET-ONE" in chat.taken[0]["own_text"]
        await async_wait_until(lambda: texts.count(row["id"]) == 0, off_loop=True)
        await send(CHAT.inbox, gone)
        await async_wait_until(lambda: lost == [gone["id"]])
        assert chat.ids() == [kept["id"]]  # no turn for the gone one
    finally:
        await wakes.stop()
        held_text.unregister(rht.KIND, texts)


class _Store:
    """A held-text store of a test kind: *fails* reads raise first."""

    def __init__(self, texts: dict[str, str], fails: int = 0) -> None:
        self.texts = dict(texts)
        self.fails = fails
        self.let_go_refs: list[str] = []

    def text(self, ref: str, address: str) -> Any:
        if self.fails:
            self.fails -= 1
            raise OSError("database is locked")
        return self.texts.get(ref)

    def let_go(self, ref: str, address: str) -> None:
        self.let_go_refs.append(ref)

    def lost(self, ref: str, address: str) -> None:
        raise AssertionError("a text that could not be read is never lost")


def _held_event(kind: str, occurrence: str, due: float) -> dict[str, Any]:
    from kiro_crew.channel_host import held_text
    from kiro_crew.dashboard.mcp_event_sink import signed_event

    row = {
        "id": f"evs_{kind[:4]}00000001",
        "to": CHAT.inbox,
        "grant": "",
        "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS},
    }
    sent = signed_event(row, occurrence, "a fixed line", {"eventId": occurrence}, due)
    sent["data"][held_text.HELD_KEY] = held_text.reference(kind, sent["id"])
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["registers_later", "read_fails_once"])
async def test_a_text_that_cannot_be_read_yet_waits_and_runs_once(
    home: Path, chat: Chat, case: str
) -> None:
    """Never lost, never let go while it cannot be read; it holds back no other row."""
    from kiro_crew.channel_host import held_text

    first = _held_event("test-wait", "a" * 32, 1_800_000_000.0)
    other = _held_event("test-other", "b" * 32, 1_800_000_001.0)
    waiting = _Store({first["id"]: "THE-TEXT"}, fails=1_000_000 if case == "read_fails_once" else 0)
    ready = _Store({other["id"]: "OTHER-TEXT"})
    held_text.register("test-other", ready)
    if case == "read_fails_once":
        held_text.register("test-wait", waiting)
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    try:
        send = sink.ChatInbox(lambda: wakes)
        await send(CHAT.inbox, first)
        await send(CHAT.inbox, other)
        # The row behind it starts; the one that cannot be read waits, untold.
        await _taken(chat, 1)
        assert chat.ids() == [other["id"]] and "OTHER-TEXT" in chat.taken[0]["own_text"]
        assert waiting.let_go_refs == []
        waiting.fails = 0
        held_text.register("test-wait", waiting)
        # Any later look reads it again: a third event is the news that starts one.
        third = _held_event("test-other", "c" * 32, 1_800_000_002.0)
        ready.texts[third["id"]] = "THIRD"
        await send(CHAT.inbox, third)
        await async_wait_until(lambda: first["id"] in chat.ids())
        assert chat.ids().count(first["id"]) == 1
        assert any("THE-TEXT" in t.get("own_text", "") for t in chat.taken)
    finally:
        await wakes.stop()
        held_text.unregister("test-wait", waiting)
        held_text.unregister("test-other", ready)


@pytest.mark.asyncio
async def test_a_kind_that_hands_its_rows_over_itself_is_left_alone(home: Path, chat: Chat) -> None:
    from kiro_crew.channel_host import held_text
    from kiro_crew.channel_host.wake_batch import Row

    event = _held_event("test-self", "d" * 32, 1_800_000_000.0)
    store = _Store({})
    held_text.register("test-self", store, hands_over=True)
    assert Row("d", "s", event, signed=False).alone is True
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    try:
        await sink.ChatInbox(lambda: wakes)(CHAT.inbox, event)
        await _taken(chat, 1)
        # Shown as its own sender wrote it (the generic read does nothing for it) ...
        assert "a fixed line" in chat.taken[0]["own_text"]
        # ... and only the inbox's let-go reaches its store.
        await async_wait_until(lambda: store.let_go_refs == [event["id"]])
    finally:
        await wakes.stop()
        held_text.unregister("test-self", store)
