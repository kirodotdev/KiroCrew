"""``subscribe`` and ``list`` on a remote (Streamable HTTP) MCP server's events.

The real MCP source, its real ``events.db``, the real remote holder service and link on
the loopback :class:`FakeStreamableHttpServer` (events extension, ``push``). Only the
chat's inbox is a stand-in that keeps one delivery per event id, as the real one does.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Optional

import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer
from test_mcp_resource_subscription_remote import SERVER, SESSION, _service, _Vault

from kiro_crew.channel_host import held_text
from kiro_crew.dashboard.mcp_event_sink import signed_event
from kiro_crew.events.api import Refused
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.mcp_source import McpSource
from kiro_crew.mcp_gateway import remote_event_holder as rms
from kiro_crew.mcp_gateway import remote_held_texts as rht
from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.mcp_gateway.event_holder import AGAIN, NotAttached
from kiro_crew.mcp_gateway.resource_events_http import EventState, EventStreams, event_uri
from kiro_crew.mcp_gateway.resource_holder_entry import classify_entry
from kiro_crew.mcp_gateway.resource_subscriptions import (
    RecordingSink,
    ResourceSubscriptionService,
)
from kiro_crew.mcp_tools.catalog import automation_subscribe
from kiro_crew.testing.wait import async_wait_until

COMMENTS = "files.comment.changed"
ARGS = {"artifactId": "art_1"}
KEY = event_uri(COMMENTS, ARGS)
SCHEMA = {
    "type": "object",
    "properties": {"artifactId": {"type": "string", "maxLength": 64}},
    "required": ["artifactId"],
    "additionalProperties": False,
}
CHAT = "inbox:chat-a"
CHAT_B = "inbox:chat-b"
#: Text only the server wrote, in each event's data.
SERVER_TEXT = "only-the-server-wrote-this"


class _Inbox:
    """The chat inbox: one delivery per event id, as the real one keeps it."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.down = False

    def send(self, *, address: str, event: dict) -> dict:
        if self.down:
            raise ConnectionError("the inbox is down")
        if all(e["id"] != event["id"] for e in self.events):
            self.events.append({**event, "_to": address})
        return {"delivery_id": event["id"]}

    def to(self, address: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["_to"] == address]


class _NoLocal:
    """The gateway's local holders, with no local server."""

    async def ensure(self, session_key: str, server: str, **_kw: Any) -> Any:
        raise NotAttached(f"{server!r} is not attached", absent=True)

    async def release(self, *_a: Any, **_kw: Any) -> None:
        return None

    def remove(self, _row_id: str) -> None:
        return None

    async def attached(self, *_a: Any) -> bool:
        return False

    async def keep(self, *_a: Any) -> None:
        return None

    async def reconcile(self, _live: Any) -> None:
        return None

    async def close(self) -> None:
        return None


class Gateway:
    """One life of the source, its remote holders and the resource service."""

    def __init__(
        self,
        home: Path,
        server: FakeStreamableHttpServer,
        inbox: _Inbox,
        *,
        remote_on: bool = True,
        vault: Optional[_Vault] = None,
        owner_now: Any = None,
        **remote_kw: Any,
    ) -> None:
        from kiro_crew.dashboard import mcp_event_sink

        self.sink = RecordingSink()
        self.vault = vault or _Vault()
        self.service: ResourceSubscriptionService = _service(
            home, self.sink, self.vault, {"url": server.url}  # type: ignore[arg-type]
        )
        self.events = LocalEvents(home / "events" / "events.db", inbox)
        # The gateway's own wiring of the held texts.
        self.texts = mcp_event_sink._held_texts(home, self.events)

        async def to_inbox(address: str, event: dict[str, Any]) -> dict[str, Any]:
            return inbox.send(address=address, event=event)

        send = rht.holding_sender(to_inbox, signed_event, self.texts, self.events)
        # *owner_now*: the bot_id at a Bot's address now (``bot_rows.OwnerNow``).
        owners = {"owner_now": owner_now} if owner_now is not None else {}
        self.source = McpSource(self.events, build_event=signed_event, async_send=send, **owners)
        self.live = True
        #: The two remote switches, read live as the gateway reads them.
        self.remote_on = remote_on
        self.remote = rms.RemoteEventHolders(
            self.source,
            rms.remote_specs(home / "events"),
            service=lambda: self.service,
            provider_of=lambda _sk: object() if self.live else None,
            enabled=lambda: self.remote_on,
            texts=self.texts,
            **remote_kw,
        )
        self.source.bind(rms.RoutedHolders(_NoLocal(), self.remote))

    async def start(self) -> "Gateway":
        await self.service.start()
        await self.source.start()
        return self

    async def stop(self) -> None:
        await self.source.close()
        await self.remote.close()
        await self.service.close()
        held_text.unregister(rht.KIND, self.texts)

    def row(self, row_id: str) -> dict[str, Any]:
        row = self.events.get(row_id)
        assert row is not None
        return row


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer(events_capable=True).start()
    fake.event_types[0]["inputSchema"] = SCHEMA
    yield fake
    await fake.stop()


@pytest.fixture(autouse=True)
def _remote_names(_floor_monkeypatch: pytest.MonkeyPatch, server: FakeStreamableHttpServer) -> None:
    """The session's runtime has the one remote server; idle, its spec is read again."""
    patch = _floor_monkeypatch
    patch.setattr(rh, "remote_names_for_provider", lambda _p, _sk="": frozenset({SERVER}))
    entry = classify_entry({"url": server.url})
    patch.setattr(rh, "stored_entry", lambda *_a, **_k: entry)


@pytest.fixture(autouse=True)
def _a_signing_key(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The gateway's wake signing key, so every wake is signed as the gateway signs it."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32
    )


@pytest.fixture(autouse=True)
def _no_leftover_links():
    yield
    assert not rh._LINKS, "a remote link outlived its holders"


@pytest_asyncio.fixture
async def gw(tmp_path: Path, server: FakeStreamableHttpServer):
    inbox = _Inbox()
    gateway = await Gateway(tmp_path, server, inbox).start()
    gateway.inbox = inbox  # type: ignore[attr-defined]
    yield gateway
    await gateway.stop()


async def _subscribe(gw: Gateway, to: str = CHAT, args: Optional[dict[str, Any]] = None) -> str:
    answer = await gw.source.subscribe(
        SESSION, to, SERVER, COMMENTS, dict(args or ARGS), "read the new comment"
    )
    assert answer["started"] is True, answer
    assert answer["mode"] == "push"
    return answer["id"]


def _texts(events: list[dict[str, Any]]) -> str:
    return json.dumps(events)


@pytest.mark.asyncio
async def test_list_shows_the_remote_server_and_its_schema(gw: Gateway) -> None:
    page = await gw.source.sources(SESSION, {SERVER})
    assert [s["server"] for s in page["servers"]] == [SERVER]
    assert COMMENTS in json.dumps(page)
    described = await gw.source.describe(SESSION, SERVER, COMMENTS)
    assert described["inputSchema"] == SCHEMA
    assert "push" in described["delivery"]


@pytest.mark.asyncio
async def test_one_event_is_one_inbox_event_with_its_data(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    server.event_data = {"comment": SERVER_TEXT}
    row_id = await _subscribe(gw)
    assert gw.row(row_id)["source"]["server"] == SERVER
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-one")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT)) == 1)  # type: ignore[attr-defined]
    sent = gw.inbox.to(CHAT)[0]  # type: ignore[attr-defined]
    # The inbox holds a fixed line and a reference: no server text, not even the eventId.
    assert SERVER_TEXT not in _texts([sent]) and "ev-one" not in _texts([sent])
    assert sent["data"]["text"] == rht.fixed_line(gw.row(row_id))
    # Handed over to its own chat, the reference is the event's data, framed untrusted.
    text = held_text.resolve(sent, CHAT)
    assert isinstance(text, str) and SERVER_TEXT in text and "[MCP event, untrusted]" in text
    assert "skipped" not in text  # a new row starts from now, owing no gap
    assert held_text.resolve(sent, CHAT_B) is held_text.GONE  # another chat's inbox: never
    # The row keeps no server text: its cursor and the eventIds only.
    assert SERVER_TEXT not in json.dumps(gw.row(row_id))
    assert gw.row(row_id)["state"]["cursor"] == "c.0"
    # Kept until the inbox lets go of the row, then gone.
    assert gw.texts.count(row_id) == 1
    held_text.let_go(sent, CHAT)
    assert gw.texts.count(row_id) == 0 and held_text.resolve(sent, CHAT) is held_text.GONE
    # The same eventId again is dropped.
    server.emit_event(COMMENTS, ARGS, "ev-one")
    server.emit_event(COMMENTS, ARGS, "ev-two")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT)) == 2)  # type: ignore[attr-defined]
    assert server.event_stream_count() == 1


@pytest.mark.asyncio
async def test_a_bad_argument_is_refused_before_any_stream(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    with pytest.raises(Refused) as refused:
        await gw.source.subscribe(SESSION, CHAT, SERVER, COMMENTS, {"artifactId": 7}, "x")
    assert "inputSchema" in refused.value.reason and "artifactId" in refused.value.reason
    with pytest.raises(Refused) as extra:
        await gw.source.subscribe(SESSION, CHAT, SERVER, COMMENTS, {**ARGS, "x": 1}, "x")
    assert "inputSchema" in extra.value.reason
    assert server.stream_requests == []
    assert gw.events.rows_of_kind("mcp") == []


@pytest.mark.asyncio
async def test_a_restart_goes_on_from_the_stored_cursor_with_no_repeat(
    tmp_path: Path, server: FakeStreamableHttpServer
) -> None:
    inbox = _Inbox()
    first = await Gateway(tmp_path, server, inbox).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-a")
    await async_wait_until(lambda: len(inbox.events) == 1)
    await first.stop()
    # While down: one more event. The next life's session runtime is not running.
    server.emit_event(COMMENTS, ARGS, "ev-b")
    second = Gateway(tmp_path, server, inbox)
    second.live = False
    await second.start()
    try:
        await async_wait_until(
            lambda: len(inbox.events) == 2,
            describe=lambda: f"{second.events.get(row_id)} {server.stream_requests}",
        )
        assert server.stream_requests[-1]["cursor"] == "c.0"  # the row's stored cursor
        server.emit_event(COMMENTS, ARGS, "ev-c")
        await async_wait_until(lambda: len(inbox.events) == 3)
        assert len({e["id"] for e in inbox.events}) == 3
        assert second.row(row_id)["state"]["cursor"] == "c.2"
    finally:
        await second.stop()


@pytest.mark.asyncio
async def test_one_row_failing_once_wakes_no_one_twice(
    gw: Gateway, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = await _subscribe(gw, CHAT)
    b = await _subscribe(gw, CHAT_B)
    # The old path on the same key, in the same session: one stream serves all three.
    held = await gw.service.subscribe(SESSION, SERVER, KEY)
    assert "result" in held
    await async_wait_until(lambda: server.event_stream_count() >= 1)
    assert server.event_stream_count() == 1
    real = gw.source.on_page
    failed: list[str] = []

    async def once(row_id: str, events: list, cursor: Any, truncated: bool) -> str:
        if events and row_id == b and not failed:
            failed.append(row_id)
            return AGAIN
        return await real(row_id, events, cursor, truncated)

    monkeypatch.setattr(gw.source, "on_page", once)
    server.emit_event(COMMENTS, ARGS, "ev-x")
    await async_wait_until(lambda: len(gw.inbox.events) == 2)  # type: ignore[attr-defined]
    await async_wait_until(lambda: any(e.uri == KEY for e in gw.sink.events))
    assert failed == [b]
    assert len(gw.inbox.to(CHAT)) == 1 and len(gw.inbox.to(CHAT_B)) == 1  # type: ignore
    updates = [e for e in gw.sink.events if e.uri == KEY and e.kind == "updated"]
    assert len(updates) == 1
    assert gw.row(a)["state"]["cursor"] == gw.row(b)["state"]["cursor"] == "c.0"


@pytest.mark.asyncio
async def test_a_cancelled_or_ended_row_never_ends_the_shared_stream(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    a = await _subscribe(gw, CHAT)
    b = await _subscribe(gw, CHAT_B)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    # Ended underneath the holder (as the policy or a deleted chat would end it).
    gw.events.delete(id=a)
    server.emit_event(COMMENTS, ARGS, "ev-1")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT_B)) == 1)  # type: ignore[attr-defined]
    assert await gw.source.cancel(SESSION, CHAT_B, b)
    await async_wait_until(lambda: server.event_stream_count() == 0)
    assert gw.inbox.to(CHAT) == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_full_outbox_drops_the_event_for_that_row_alone(
    gw: Gateway, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rms, "OUTBOX_MAX", 1)
    a = await _subscribe(gw, CHAT)
    b = await _subscribe(gw, CHAT_B)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-1")
    await async_wait_until(lambda: len(gw.inbox.events) == 2)  # type: ignore[attr-defined]
    # Both sent: nothing owed in either outbox, but each inbox still holds a reference.
    await async_wait_until(
        lambda: gw.events.outbox_size(a) == gw.events.outbox_size(b) == 0, off_loop=True
    )
    assert gw.texts.count(a) == gw.texts.count(b) == 1
    # A replay of the event row a has, at its cap: dropped as a repeat, never as lost.
    server.emit_event(COMMENTS, ARGS, "ev-1")
    # Row b's chat takes its event; row a's chat does not yet.
    held_text.let_go(gw.inbox.to(CHAT_B)[0], CHAT_B)  # type: ignore[attr-defined]
    server.emit_event(COMMENTS, ARGS, "ev-2")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT_B)) == 2)  # type: ignore[attr-defined]
    await async_wait_until(lambda: gw.row(a)["health"] == "retrying", off_loop=True)
    row_a = gw.row(a)
    assert row_a["state"]["cursor"] == "c.2"
    assert "1 events were dropped" in row_a["reason"]  # ev-2 only, not the replay
    # The held text counts: the second event is lost for row a alone, and both say so.
    assert len(gw.inbox.to(CHAT)) == 1  # type: ignore[attr-defined]
    assert row_a["state"]["skipped"] is True
    assert row_a["health"] == "retrying" and "dropped" in row_a["reason"]
    assert gw.row(b)["health"] == "ok"


@pytest.mark.asyncio
async def test_list_answers_within_the_budget_and_reuses_the_answer(
    gw: Gateway, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rms, "REMOTE_LIST_SECS", 0.3)  # flake-ok: the server never answers in it
    hold = server.hold_events_list = asyncio.Event()
    # The server never answers events/list while this call runs: the page comes back
    # anyway, the server shown with its reason, not waited for.
    page = await gw.source.sources(SESSION, {SERVER})
    assert not hold.is_set()
    assert page["servers"][0]["server"] == SERVER and "reason" in json.dumps(page)
    hold.set()
    server.hold_events_list = None
    # The holder the call started stays up a while: its read fills the answer.
    holder = gw.remote._holders[(SESSION, SERVER)]
    await holder.wait_live(rms.LISTING_WAIT_SECS * 3)
    await holder.list_events()
    page = await gw.source.sources(SESSION, {SERVER})
    assert COMMENTS in json.dumps(page)
    listed = server.calls.count("events/list")
    await gw.source.sources(SESSION, {SERVER})
    assert server.calls.count("events/list") == listed  # reused, nothing sent


def test_a_row_seeds_the_key_and_the_old_path_keeps_its_seen_ids() -> None:
    class _Link:
        _refs: dict[str, set[Any]] = {}

    streams = EventStreams(_Link())  # type: ignore[arg-type]
    assert streams.adopt_rows(KEY, "c.3") is False
    owed = streams.adopt({KEY: EventState("c.9", ["ev-8", "ev-9"], 10, "c.0").to_json()})
    assert owed == [KEY]  # it cannot be compared with the row: owed a gap
    held = streams.state[KEY]
    assert held.cursor == "c.3" and held.seen == ["ev-8", "ev-9"]
    # A second row on another cursor is told it may have missed events.
    assert streams.adopt_rows(KEY, "c.5") is True


def test_argument_problem_names_the_path() -> None:
    assert rms.argument_problem(SCHEMA, ARGS) == ""
    assert "artifactId" in rms.argument_problem(SCHEMA, {"artifactId": 3})
    assert rms.argument_problem({"type": "nonsense"}, ARGS) == ""  # not checkable here


SLOW = "^(a+)+$"


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"q": {"type": "string", "pattern": SLOW}}},
        # Reached through a same-document ``$ref`` from a keyword no walk knows.
        {"type": "object", "x": {"pattern": SLOW}, "properties": {"q": {"$ref": "#/x"}}},
        # Under ``not``: stripping it would refuse what the server accepts.
        {"type": "object", "properties": {"q": {"not": {"pattern": "^_"}}}},
        # Draft 7 schema-valued ``dependencies``.
        {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "dependencies": {"q": {"properties": {"q": {"pattern": SLOW}}}},
        },
        {"type": "object", "patternProperties": {"^a": {}}, "additionalProperties": False},
    ],
)
def test_a_schema_with_a_regex_anywhere_is_left_to_the_server(schema: dict[str, Any]) -> None:
    """No regex the server wrote runs here, wherever it sits; nothing is stripped, so
    nothing is refused that the server would accept."""
    assert rms.argument_problem(schema, {"q": "a" * 40 + "!"}) == ""
    assert rms.argument_problem(schema, {"q": "_reserved"}) == ""


def test_the_tool_text_says_local_only_while_remote_is_off() -> None:
    off = automation_subscribe.schemas()[0]["description"]
    on = automation_subscribe.schemas(remote=True)[0]["description"]
    assert "this session's local MCP servers" in off
    assert "this session's MCP servers" in on and "local MCP" not in on


@pytest.mark.asyncio
async def test_a_cancelled_row_s_waiting_event_still_wakes_its_chat_once(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    server.event_data = {"comment": SERVER_TEXT}
    row_id = await _subscribe(gw)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-w")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT)) == 1)  # type: ignore[attr-defined]
    assert await gw.source.cancel(SESSION, CHAT, row_id)
    # As a local row's event already in the inbox: it still comes, once, with its text.
    sent = gw.inbox.to(CHAT)[0]  # type: ignore[attr-defined]
    text = held_text.resolve(sent, CHAT)
    assert isinstance(text, str) and SERVER_TEXT in text


def test_a_gone_text_starts_no_turn_and_is_told_once(tmp_path: Path) -> None:
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME, on_lost=(told := []).append)
    texts.put("evt_evs_9_zz", "evs_9", CHAT, "another")  # a readable store, with others
    held_text.register(rht.KIND, texts)
    try:
        event = {
            "id": "evt_evs_1_ab",
            "data": {held_text.HELD_KEY: held_text.reference(rht.KIND, "evt_evs_1_ab")},
        }
        assert held_text.read_all([("d1", event)], CHAT) == {"d1": held_text.GONE}
        held_text.lost(event, CHAT)
        held_text.lost(event, CHAT)  # dropped again: told once
        assert told == ["evt_evs_1_ab"]
        assert rht.row_of("evt_evs_1_ab") == "evs_1"
        # An event with no reference carries its own text, as before.
        assert held_text.resolve({"data": {"text": "x"}}, CHAT) is None
    finally:
        held_text.unregister(rht.KIND, texts)


def test_cannot_tell_is_not_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = "evt_evs_1_ac"
    event = {"id": ref, "data": {held_text.HELD_KEY: held_text.reference("test-kind", ref)}}
    # No store of the kind yet (its sender starts later): wait, never gone.
    assert held_text.resolve(event, CHAT) is held_text.WAIT

    class Flaky:
        fails = 1

        def text(self, ref: str, address: str) -> Optional[str]:
            if self.fails:
                self.fails -= 1
                raise OSError("database is locked")
            return "kept"

        def let_go(self, ref: str, address: str) -> None:
            return None

        def lost(self, ref: str, address: str) -> None:
            raise AssertionError("never lost")

    store = Flaky()
    held_text.register("test-kind", store)
    try:
        assert held_text.resolve(event, CHAT) is held_text.WAIT  # a failed read waits
        assert held_text.resolve(event, CHAT) == "kept"
        # A kind whose sender hands its rows over itself: the generic path does nothing.
        held_text.register("test-kind", store, hands_over=True)
        assert held_text.hands_over(event) and held_text.resolve(event, CHAT) is None
        held_text.lost(event, CHAT)  # never reaches its store
        assert held_text.read_all([("d", event)], CHAT) == {}
    finally:
        held_text.unregister("test-kind", store)
    # Event's own kind opens its file on the first read when no source registered it.
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    mine_ref = "evt_evs_9_aa"
    mine = {"id": mine_ref, "data": {held_text.HELD_KEY: held_text.reference(rht.KIND, mine_ref)}}
    held_text._STORES.pop(rht.KIND, None)
    assert held_text.resolve(mine, CHAT) is held_text.WAIT  # no file yet: cannot tell
    kept = rht.EventHeldTexts(tmp_path / "events" / rht.FILENAME)
    kept.put(mine_ref, "evs_9", CHAT, "from the file")
    try:
        assert held_text.resolve(mine, CHAT) == "from the file"
    finally:
        held_text._STORES.pop(rht.KIND, None)


def test_the_person_sees_a_lost_event_on_its_row(tmp_path: Path) -> None:
    from kiro_crew.dashboard import mcp_event_sink

    events = LocalEvents(tmp_path / "events" / "events.db", _Inbox())
    events.put(
        subscription={
            "id": "evs_000000000001",
            "made_by": SESSION,
            "to": CHAT,
            "grant": "",
            "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS, "arguments": {}},
        }
    )
    texts = mcp_event_sink._held_texts(tmp_path, events)
    try:
        texts.lost("evt_evs_000000000001_ab", CHAT)
        row = events.get("evs_000000000001")
        assert row is not None and "an event was lost" in row["reason"]
    finally:
        held_text.unregister(rht.KIND, texts)


def test_a_held_text_is_never_removed_by_age(tmp_path: Path) -> None:
    """Only the inbox letting go of its row removes a text: a chat closed for weeks still
    gets it."""
    now = [1_800_000_000.0]
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME, clock=lambda: now[0])
    texts.put("evt_evs_1_aa", "evs_1", CHAT, "kept")
    now[0] += 365 * 86400
    again = rht.EventHeldTexts(tmp_path / rht.FILENAME, clock=lambda: now[0])
    assert again.text("evt_evs_1_aa", CHAT) == "kept"
    again.let_go("evt_evs_1_aa", CHAT_B)  # another inbox's let-go: kept
    assert again.text("evt_evs_1_aa", CHAT) == "kept"
    again.let_go("evt_evs_1_aa", CHAT)
    assert again.text("evt_evs_1_aa", CHAT) is None


def test_an_older_build_shows_the_fixed_line_untrusted() -> None:
    from kiro_crew.channel_host.wake_receiver import wake_line
    from kiro_crew.portable_events.worker import Message

    row = {"id": "evs_1", "source": {"server": SERVER, "event": COMMENTS}}
    event = {
        "id": "evt_evs_1_aa",
        "data": {
            "text": rht.fixed_line(row),
            "due": 1_800_000_000.0,
            held_text.HELD_KEY: held_text.reference(rht.KIND, "evt_evs_1_aa"),
        },
    }
    line = wake_line(Message("d", "s", event), crew=False, now=1_800_000_000.0)
    assert line.startswith("[Wake-up, untrusted") and rht.fixed_line(row) in line


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,remote", [(False, True), (True, False), (False, False)])
async def test_with_either_switch_off_nothing_of_remote_events_runs(
    tmp_path: Path, enabled: bool, remote: bool
) -> None:
    """Off: no remote server is served, no held-text file is made, and a local row's
    send goes to the inbox as it came."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import mcp_event_sink

    subs = SimpleNamespace(enabled=enabled, remote_enabled=remote)
    orch = SimpleNamespace(
        _cfg=SimpleNamespace(mcp_gateway=SimpleNamespace(resource_subscriptions=subs))
    )
    assert mcp_event_sink._remote_on(orch) is False
    events = LocalEvents(tmp_path / "events" / "events.db", _Inbox())
    texts = mcp_event_sink._held_texts(tmp_path, events)
    try:
        sent: list[dict[str, Any]] = []

        async def to_inbox(_address: str, event: dict[str, Any]) -> None:
            sent.append(event)

        local = {
            "id": "evt_evs_2_aa",
            "data": {"text": "a local event", "payload": {"eventId": "x"}},
        }
        await rht.holding_sender(to_inbox, signed_event, texts, events)(CHAT, local)
        assert sent == [local]
        assert not (tmp_path / "events" / rht.FILENAME).exists()
    finally:
        held_text.unregister(rht.KIND, texts)


@pytest.mark.asyncio
async def test_a_remote_server_refused_while_remote_events_are_off_names_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import mcp_event_sink

    found = SimpleNamespace(remote=None)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _sk: object()))
    said = await mcp_event_sink._not_held(found, state, SESSION, SERVER)  # type: ignore[arg-type]
    assert "remote_enabled" in said and said.startswith("Refused (remote_disabled)")
    other = await mcp_event_sink._not_held(found, state, SESSION, "elsewhere")  # type: ignore
    assert other.startswith("Refused (server_not_attached)")


async def _owed_one(gw: Gateway, server: FakeStreamableHttpServer, row_id: str) -> None:
    """One event of *row_id* stored in its outbox and not sent (as when the inbox was away
    or the gateway died after the store)."""
    await async_wait_until(lambda: gw.events.outbox_size(row_id) >= 1)
    assert gw.inbox.events == []  # type: ignore[attr-defined]


def _held_once(events: list[dict[str, Any]], inbox: _Inbox) -> None:
    """The inbox got the event once, as a reference: never its text, and it reads back."""
    assert len(events) == 1
    assert SERVER_TEXT not in json.dumps(inbox.events)
    text = held_text.resolve(events[0], CHAT)
    assert isinstance(text, str) and SERVER_TEXT in text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["switches_off", "spec_gone"])
async def test_an_owed_remote_entry_is_held_after_a_restart(
    tmp_path: Path, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """(a) the remote switches turned off, (c) the holder's spec missing: an entry the
    row still owes goes out held, by the row's own mark."""
    server.event_data = {"comment": SERVER_TEXT}
    inbox = _Inbox()
    first = Gateway(tmp_path, server, inbox)
    first.inbox = inbox  # type: ignore[attr-defined]
    monkeypatch.setattr(first.source, "_send_soon", lambda _row_id: None)  # nothing sent yet
    await first.start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-owed")
    await _owed_one(first, server, row_id)
    await first.stop()
    if path == "spec_gone":
        (tmp_path / "events" / rms.SPECS_FILENAME).unlink()
    second = Gateway(tmp_path, server, inbox, remote_on=(path != "switches_off"))
    await second.start()
    try:
        await async_wait_until(lambda: len(inbox.events) == 1)
        _held_once(inbox.events, inbox)
    finally:
        await second.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_an_ended_row_s_owed_entry_is_held_after_its_holder_went(
    tmp_path: Path, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    """(b) the row ends with an entry owed, its spec is dropped and its holder closes past
    the linger; the entry, sent later (or after a restart), is still held."""
    monkeypatch.setattr(rms, "LIST_LINGER_SECS", 0)
    server.event_data = {"comment": SERVER_TEXT}
    inbox = _Inbox()
    gw = Gateway(tmp_path, server, inbox)
    gw.inbox = inbox  # type: ignore[attr-defined]
    real_send = gw.source._send_soon
    monkeypatch.setattr(gw.source, "_send_soon", lambda _row_id: None)
    await gw.start()
    try:
        row_id = await _subscribe(gw)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        server.emit_event(COMMENTS, ARGS, "ev-owed")
        await _owed_one(gw, server, row_id)
        server.terminate_events("already_ended")
        await async_wait_until(lambda: gw.row(row_id)["health"] == "gone")
        await async_wait_until(lambda: not gw.remote._holders)
        # Its spec went with it: nothing but the row's own mark says it is remote now.
        specs = tmp_path / "events" / rms.SPECS_FILENAME
        assert not specs.exists() or SESSION not in specs.read_text()
        if not restart:
            monkeypatch.setattr(gw.source, "_send_soon", real_send)
            gw.source._send_soon(row_id)
            await async_wait_until(lambda: len(inbox.events) >= 1)
            _held_once([e for e in inbox.events if "held" in e["data"]], inbox)
    finally:
        await gw.stop()
    if restart:
        second = Gateway(tmp_path, server, inbox)
        await second.start()
        try:
            await async_wait_until(lambda: any("held" in e["data"] for e in inbox.events))
            _held_once([e for e in inbox.events if "held" in e["data"]], inbox)
        finally:
            await second.stop()


@pytest.mark.asyncio
async def test_a_paused_holder_reconnects_after_any_fault(
    gw: Gateway, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A revive that meets a fault other than a refusal (an unreadable spec) tries again."""
    monkeypatch.setattr(rms, "REVIVE_FIRST_SECS", 0)
    row_id = await _subscribe(gw)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-before")
    await async_wait_until(lambda: gw.row(row_id)["state"]["cursor"] == "c.0", off_loop=True)
    holder = gw.remote._holders[(SESSION, SERVER)]
    real = gw.remote._admit
    faults = [OSError("the spec file cannot be read")]

    async def admit(session_key: str, server_name: str) -> Any:
        if faults:
            raise faults.pop()
        return await real(session_key, server_name)

    monkeypatch.setattr(gw.remote, "_admit", admit)
    holder._res.paused_reason = "signed out"  # as the link's pause leaves it
    assert await holder.on_paused("signed out", [])
    n = len(server.stream_requests)
    await async_wait_until(lambda: not faults and not holder._paused())
    await async_wait_until(lambda: len(server.stream_requests) > n)
    # Reopened from the position the row committed, not the one it was added with.
    assert server.stream_requests[-1]["cursor"] == "c.0"
    server.emit_event(COMMENTS, ARGS, "ev-after")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT)) == 2)  # type: ignore[attr-defined]
    assert gw.row(row_id)["health"] == "ok"


@pytest.mark.asyncio
async def test_a_refused_reopen_of_a_row_that_ran_is_tried_again(
    tmp_path: Path, server: FakeStreamableHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rms, "REVIVE_FIRST_SECS", 0)
    inbox = _Inbox()
    first = await Gateway(tmp_path, server, inbox).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    await first.stop()
    server.bad_request_streams = True  # the server refuses the reopen for a while
    second = await Gateway(tmp_path, server, inbox).start()
    try:
        await async_wait_until(lambda: second.row(row_id)["health"] == "retrying", off_loop=True)
        server.bad_request_streams = False
        await async_wait_until(lambda: server.event_stream_count() == 1)
        server.emit_event(COMMENTS, ARGS, "ev-later")
        await async_wait_until(lambda: len(inbox.events) == 1)
    finally:
        await second.stop()


@pytest.mark.asyncio
async def test_a_holder_paused_with_no_rows_serves_a_subscribe_after_sign_in(
    tmp_path: Path, server: FakeStreamableHttpServer
) -> None:
    """A list on a signed-out server pauses its holder; once signed in, a subscribe inside
    the linger connects anew and its row streams."""
    inbox = _Inbox()
    vault = _Vault(token="not-the-bearer")  # admitted, then refused by the server
    gw = Gateway(tmp_path, server, inbox, vault=vault)
    gw.inbox = inbox  # type: ignore[attr-defined]
    await gw.start()
    try:
        page = await gw.source.sources(SESSION, {SERVER})
        assert COMMENTS not in json.dumps(page)
        holder = gw.remote._holders[(SESSION, SERVER)]
        await async_wait_until(holder._paused)
        vault.token = "tok-1"
        row_id = await _subscribe(gw)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        server.emit_event(COMMENTS, ARGS, "ev-signed")
        await async_wait_until(lambda: len(inbox.to(CHAT)) == 1)
        assert gw.row(row_id)["health"] == "ok"
    finally:
        await gw.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["is_marked", "put"])
async def test_a_held_store_fault_sends_nothing_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """The store cannot be read or written: the send raises before anything goes out, so
    the entry stays owed in the row and is sent again later."""
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME)
    texts.mark("evs_1", "https://x", "s", 1.0)

    def broken(*_a: Any) -> Any:
        raise OSError("database is locked")

    monkeypatch.setattr(texts, fails, broken)
    sent: list[dict[str, Any]] = []

    async def to_inbox(_address: str, event: dict[str, Any]) -> None:
        sent.append(event)

    row = {
        "id": "evs_1",
        "to": CHAT,
        "grant": "",
        "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS},
    }
    hold = rht.holding_sender(to_inbox, signed_event, texts, SimpleNamespaceRows(row))
    event = signed_event(
        row, "a" * 32, SERVER_TEXT, {"server": SERVER, "event": COMMENTS, "eventId": "e"}, 1.8e9
    )
    with pytest.raises(OSError):
        await hold(CHAT, event)
    assert sent == []


@pytest.mark.asyncio
async def test_a_wake_that_cannot_be_signed_stays_owed(tmp_path: Path) -> None:
    """No key to sign with: the send raises and keeps nothing, so no unsigned reference
    ever reaches the inbox."""
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME)
    texts.mark("evs_1", "https://x", "s", 1.0)
    sent: list[dict[str, Any]] = []

    async def to_inbox(_address: str, event: dict[str, Any]) -> None:
        sent.append(event)

    def unsigned(*args: Any) -> dict[str, Any]:
        event = signed_event(*args)
        event["data"].pop("mac", None)
        return event

    row = {
        "id": "evs_1",
        "to": CHAT,
        "grant": "",
        "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS},
    }
    hold = rht.holding_sender(to_inbox, unsigned, texts, SimpleNamespaceRows(row))
    event = signed_event(
        row, "a" * 32, SERVER_TEXT, {"server": SERVER, "event": COMMENTS, "eventId": "e"}, 1.8e9
    )
    with pytest.raises(RuntimeError):
        await hold(CHAT, event)
    assert sent == []
    assert texts.count("evs_1") == 0


class SimpleNamespaceRows:
    def __init__(self, row: dict[str, Any]) -> None:
        self.row = row

    def get(self, _row_id: str) -> dict[str, Any]:
        return self.row


def test_a_reference_is_bound_to_its_own_signed_match_event() -> None:
    from kiro_crew.channel_host.wake_rights import WAKE_TYPE

    ref = "evt_evs_1_aa"
    held = {held_text.HELD_KEY: held_text.reference(rht.KIND, ref)}
    assert held_text.held_of({"id": ref, "type": "kiro.match", "data": dict(held)}) is not None
    # Another event's id, a schedule's wake, or a text that is the setter's own: none.
    assert (
        held_text.held_of({"id": "evt_evs_1_bb", "type": "kiro.match", "data": dict(held)}) is None
    )
    assert held_text.held_of({"id": ref, "type": WAKE_TYPE, "data": dict(held)}) is None
    assert (
        held_text.held_of({"id": ref, "type": "kiro.match", "data": {**held, "own": True}}) is None
    )


def test_the_schema_check_never_fetches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request

    def no_fetch(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the schema check fetched a document")

    monkeypatch.setattr(urllib.request, "urlopen", no_fetch)
    far = {"type": "object", "properties": {"a": {"$ref": "https://example.invalid/s.json"}}}
    assert rms.argument_problem(far, {"a": 1}) == ""  # left to the server


@pytest.mark.asyncio
async def test_a_remote_event_offered_neither_by_push_nor_poll_is_refused(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    server.event_types.append({"name": "files.hook.only", "delivery": ["webhook"]})
    with pytest.raises(Refused) as refused:
        await gw.source.subscribe(SESSION, CHAT, SERVER, "files.hook.only", {}, "x")
    assert refused.value.code == "unsupported_delivery"
    assert gw.events.rows_of_kind("mcp") == []


@pytest.mark.asyncio
async def test_a_resource_only_remote_server_is_not_an_event_source(tmp_path: Path) -> None:
    plain = await FakeStreamableHttpServer().start()
    try:
        gw = Gateway(tmp_path, plain, _Inbox())
        await gw.start()
        try:
            page = await gw.source.sources(SESSION, {SERVER})
            assert page["servers"] == []  # omitted, not shown as an outage
        finally:
            await gw.stop()
    finally:
        await plain.stop()


@pytest.mark.asyncio
async def test_remote_events_turned_off_stop_their_streams_and_on_again_resume(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    row_id = await _subscribe(gw)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    gw.remote_on = False
    await gw.remote.refresh()
    await async_wait_until(lambda: server.event_stream_count() == 0)
    await async_wait_until(lambda: gw.row(row_id)["health"] == "retrying", off_loop=True)
    assert "turned off" in gw.row(row_id)["reason"]
    gw.remote_on = True
    await gw.remote.refresh()
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-back")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT)) == 1)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_row_whose_server_moved_stays_dormant(
    tmp_path: Path, server: FakeStreamableHttpServer, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restored, the entry names another url: the row sends that endpoint nothing."""
    inbox = _Inbox()
    first = await Gateway(tmp_path, server, inbox).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    await first.stop()
    n = len(server.stream_requests)
    moved = classify_entry({"url": server.url + "?account=other"})
    _floor_monkeypatch.setattr(rh, "stored_entry", lambda *_a, **_k: moved)
    second = Gateway(tmp_path, server, inbox)
    second.live = False
    await second.start()
    try:
        await async_wait_until(
            lambda: "another url or sign-in" in second.row(row_id)["reason"], off_loop=True
        )
        assert len(server.stream_requests) == n  # no arguments, no cursor went out
    finally:
        await second.stop()


@pytest.mark.asyncio
async def test_a_paused_holder_shows_no_listing_read_under_it(gw: Gateway) -> None:
    await gw.source.sources(SESSION, {SERVER})
    holder = gw.remote._holders[(SESSION, SERVER)]
    await holder.wait_live(rms.LISTING_WAIT_SECS * 3)
    await holder.list_events()
    assert holder._fresh_listing() is not None
    holder._res.paused_reason = "tools switched off"  # as the link's cut leaves it
    assert await holder.on_paused("tools switched off", [])
    assert holder._fresh_listing() is None


def test_the_remote_names_answer_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rms, "NAMES_MAX", 3)
    holders = rms.RemoteEventHolders(
        object(),
        rms.remote_specs(Path("/nonexistent")),
        service=lambda: None,
        provider_of=lambda _sk: object(),
        enabled=lambda: True,
    )
    for n in range(10):
        asyncio.run(holders.names(f"session-{n}"))
    assert len(holders._names) <= 3


def test_the_first_row_on_a_running_stream_reopens_it_once_its_holder_joins() -> None:
    from types import SimpleNamespace

    reopened: list[str] = []
    gaps: list[list[str]] = []

    # A resource holder already on the key: told of the gap, and never the one owed the
    # replay.
    class _Resource:
        _listener = SimpleNamespace(on_gap=gaps.append)

    resource = _Resource()

    class _Link:
        _refs: dict[str, set[Any]] = {KEY: {resource}}  # type: ignore[dict-item]

    streams = EventStreams(_Link())  # type: ignore[arg-type]
    streams.state[KEY] = EventState("c.9", ["ev-8"], 3, "c.0")  # a resource stream ahead
    streams.running = lambda _uri: True  # type: ignore[method-assign]
    streams._reopen = reopened.append  # type: ignore[method-assign]
    row_holder = object()
    assert streams.adopt_rows(KEY, "c.3", row_holder) is False
    assert streams.state[KEY].cursor == "c.3" and streams.state[KEY].seen == ["ev-8"]
    assert gaps == [[KEY]]
    streams.reopen_if_owed(KEY, resource)  # the resource holder subscribing again
    assert reopened == []
    # Not yet: the row's holder is not on the key, so a replay now would miss it.
    assert reopened == []
    # The stream ran on meanwhile; once the holder joins, it goes back to the row's cursor
    # and keeps the ids seen since, so the resource holder is woken for none again.
    streams.state[KEY] = EventState("c.11", ["ev-8", "ev-10"], 4, "c.0")
    streams.reopen_if_owed(KEY, object())  # another subscriber of the key: not for it
    assert reopened == []
    streams.reopen_if_owed(KEY, row_holder)
    assert reopened == [KEY]
    assert streams.state[KEY].cursor == "c.3" and streams.state[KEY].seen == ["ev-8", "ev-10"]
    streams.reopen_if_owed(KEY, row_holder)
    assert reopened == [KEY]  # once


@pytest.mark.asyncio
async def test_an_entry_found_past_page_one_admits_its_stream() -> None:
    class _Link:
        server = SERVER
        _refs: dict[str, set[Any]] = {}

        async def request(self, method: str, params: Any = None) -> dict[str, Any]:
            return {"result": {"events": [{"name": "page.one", "delivery": ["push"]}]}}

    streams = EventStreams(_Link())  # type: ignore[arg-type]
    streams.declared = True
    assert await streams._refusal("page.two") is not None  # page one only: unknown
    streams.known["page.two"] = {"name": "page.two", "delivery": ["push"]}
    assert await streams._refusal("page.two") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("left", ["none", "an earlier subscription's"])
async def test_a_restored_row_with_no_binding_of_its_own_sends_nothing(
    tmp_path: Path, server: FakeStreamableHttpServer, left: str
) -> None:
    """The gateway stopped before the row's binding was written, or after the row was
    cancelled and made again but before the new one was bound: on restore the row waits
    and says why, and no endpoint is sent its arguments."""
    import sqlite3

    inbox = _Inbox()
    first = await Gateway(tmp_path, server, inbox).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    await first.stop()
    if left == "none":
        db = sqlite3.connect(tmp_path / "events" / rht.FILENAME)
        with db:
            db.execute("DELETE FROM remote_row WHERE row_id=?", (row_id,))
    else:  # the row made again: a new ``created``, the binding still the old one's
        db = sqlite3.connect(tmp_path / "events" / "events.db")
        with db:
            db.execute("UPDATE subscription SET created=created+1 WHERE id=?", (row_id,))
    db.close()
    n = len(server.stream_requests)
    second = Gateway(tmp_path, server, inbox)
    second.live = False
    await second.start()
    try:
        await async_wait_until(
            lambda: "was not recorded" in second.row(row_id)["reason"], off_loop=True
        )
        assert len(server.stream_requests) == n
    finally:
        await second.stop()


def test_a_new_subscribe_of_the_same_row_replaces_its_binding(tmp_path: Path) -> None:
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME)
    texts.mark("evs_1", "https://a", "s1", 1.0)
    texts.mark("evs_1", "https://b", "s2", 2.0)  # a restore: the first binding stays
    assert texts.binding("evs_1") == ("https://a", "s1", 1.0)
    texts.mark("evs_1", "https://b", "s2", 2.0, replace=True)  # a subscribe made again
    assert texts.binding("evs_1") == ("https://b", "s2", 2.0)


@pytest.mark.asyncio
async def test_an_owed_entry_carrying_its_hold_is_held_with_no_store(tmp_path: Path) -> None:
    """A partial restore kept ``events.db`` but not the held texts: the entry's own
    flag still holds it, so its text never goes into the inbox."""
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME)  # no file, no mark
    sent: list[dict[str, Any]] = []

    async def to_inbox(_address: str, event: dict[str, Any]) -> None:
        sent.append(event)

    row = {
        "id": "evs_1",
        "to": CHAT,
        "grant": "",
        "source": {"kind": "mcp", "server": SERVER, "event": COMMENTS},
    }

    class _Rows(SimpleNamespaceRows):
        def outbox_head(self, _row_id: str) -> tuple[int, dict[str, Any]]:
            return 1, {"event": {"eventId": "e", rht.HELD_FLAG: True}}

    from kiro_crew.events.mcp_source import occurrence_of

    hold = rht.holding_sender(to_inbox, signed_event, texts, _Rows(row))
    event = signed_event(
        row,
        occurrence_of("e"),
        SERVER_TEXT,
        {"server": SERVER, "event": COMMENTS, "eventId": "e"},
        1.8e9,
    )
    await hold(CHAT, event)
    assert len(sent) == 1 and SERVER_TEXT not in json.dumps(sent)
    assert texts.count("evs_1") == 1


def test_a_settled_reference_retried_keeps_no_text(tmp_path: Path) -> None:
    """The inbox stored the wake but the outbox did not hear: while the entry is still
    owed, a retry after the wake settled keeps no text; once it is gone, nothing of it is
    left. Held by the outbox entry itself, never by a clock."""
    owed = {"evt_evs_1_aa"}
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME, owes=lambda ref: ref in owed)
    ref = "evt_evs_1_aa"
    texts.put(ref, "evs_1", CHAT, "t")
    texts.let_go(ref, CHAT)
    texts.put(ref, "evs_1", CHAT, "t")  # the retry
    assert texts.count("evs_1") == 0 and not texts.has(ref)
    assert texts.text(ref, CHAT) is None
    texts.prune("evs_1")
    owed.clear()  # the retry was heard (or the row ended)
    texts.prune("evs_1")
    import sqlite3

    db = sqlite3.connect(tmp_path / rht.FILENAME)
    (left,) = db.execute("SELECT count(*) FROM held").fetchone()
    db.close()
    assert left == 0
    # A ref no entry owes goes at once.
    texts.put("evt_evs_1_bb", "evs_1", CHAT, "t")
    texts.let_go("evt_evs_1_bb", CHAT)
    texts.put("evt_evs_1_bb", "evs_1", CHAT, "t2")  # a new subscription's same event id
    assert texts.text("evt_evs_1_bb", CHAT) == "t2"


@pytest.mark.asyncio
async def test_the_entry_an_event_row_found_wins_over_a_stale_first_page() -> None:
    class _Link:
        server = SERVER
        _refs: dict[str, set[Any]] = {}

        async def request(self, method: str, params: Any = None) -> dict[str, Any]:
            return {"result": {"events": [{"name": COMMENTS, "delivery": ["poll"]}]}}

    streams = EventStreams(_Link())  # type: ignore[arg-type]
    streams.declared = True
    assert await streams._refusal(COMMENTS) is not None  # poll-only on page one
    streams.known[COMMENTS] = {"name": COMMENTS, "delivery": ["push"]}
    assert await streams._refusal(COMMENTS) is None


@pytest.mark.asyncio
async def test_a_cancelled_row_leaves_no_entry_in_memory(
    gw: Gateway, server: FakeStreamableHttpServer
) -> None:
    row_id = await _subscribe(gw)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    holder = gw.remote._holders[(SESSION, SERVER)]
    link = holder._link()
    assert COMMENTS in link._events.known
    assert await gw.source.cancel(SESSION, CHAT, row_id)
    await async_wait_until(lambda: row_id not in holder.rows)
    assert COMMENTS not in link._events.known
    assert not hasattr(gw.remote, "_marked")  # no per-row set to outlive its rows
    assert gw.texts.binding(row_id) is not None  # the durable mark outlives the row


@pytest.mark.asyncio
async def test_the_remote_holders_follow_once_the_service_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A switch that starts the service reaches the remote holders before it runs; they
    are brought to it again once it does."""
    from types import SimpleNamespace

    from kiro_crew.config.schema import KiroCrewConfig
    from kiro_crew.dashboard import mcp_subscription_switches as switches
    from kiro_crew.mcp_gateway import resource_subscriptions

    order: list[str] = []

    async def started(*_a: Any, **_k: Any) -> None:
        order.append("service")

    async def follow(_orch: Any) -> None:
        order.append("follow")

    monkeypatch.setattr(resource_subscriptions, "start_active_service", started)
    monkeypatch.setattr(switches, "_follow_remote_events", follow)
    ready = asyncio.Event()
    ready.set()
    orch = SimpleNamespace(
        _mcp_launch_approval_ready=ready, _background_tasks=set(), dashboard_state=None
    )
    switches.start_resource_subscriptions(orch, lambda: None, KiroCrewConfig())
    task = orch._mcp_resource_subscription_task
    try:
        await async_wait_until(lambda: order == ["service", "follow"])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_the_remote_names_are_the_url_servers_the_session_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stdio entry, a muted url entry and a malformed element are not named; nothing is
    named when the session's spec cannot be built."""
    from kiro_crew import mcp_cleanup
    from kiro_crew.acp import session_mcp
    from kiro_crew.agent_sdk import remote_mcp_grant

    spec = {
        "mcpServers": {
            "files": {"url": "https://files.example/mcp"},
            "muted": {"url": "https://muted.example/mcp"},
            "local": {"command": "run-it"},
        }
    }
    built: list[tuple[bool, Any]] = [(True, spec)]
    monkeypatch.setattr(remote_mcp_grant, "_session_spec", lambda *_a: built[0])
    monkeypatch.setattr(
        session_mcp,
        "session_mcp_servers",
        lambda *_a, **_k: [{"name": "files"}, {"name": "muted"}, {"name": "local"}, "x", {}],
    )
    monkeypatch.setattr(
        mcp_cleanup, "mcp_server_muted_in_any_store", lambda name, _raw: name == "muted"
    )
    assert remote_mcp_grant.session_remote_names("worker") == frozenset({"files"})
    built[0] = (False, None)  # a KAS spec that does not translate, an unknown Bot
    assert remote_mcp_grant.session_remote_names("worker") == frozenset()


def test_a_provider_s_remote_names_come_from_its_own_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.agent_sdk import remote_mcp_grant
    from kiro_crew.mcp_gateway import resource_holder_stored as stored

    seen: list[tuple[str, Any, str, str]] = []

    def names(agent: str, *, work_dir: Any, session_key: str, backend: str) -> frozenset[str]:
        seen.append((agent, work_dir, session_key, backend))
        return frozenset({"files"})

    monkeypatch.setattr(remote_mcp_grant, "session_remote_names", names)
    inner = SimpleNamespace(_session_agent="worker", cwd="/checkout", backend="kas")
    provider = SimpleNamespace(client=inner)
    assert stored.remote_names_for_provider(provider, SESSION) == frozenset({"files"})
    assert seen == [("worker", "/checkout", SESSION, "kas")]
    assert stored.remote_names_for_provider(SimpleNamespace(), SESSION) == frozenset()

    def stale(*_a: Any, **_k: Any) -> frozenset[str]:
        raise DerivedSpecStale("the derived spec shadows worker")

    monkeypatch.setattr(remote_mcp_grant, "session_remote_names", stale)
    assert stored.remote_names_for_provider(provider, SESSION) == frozenset()


@pytest.mark.asyncio
async def test_a_bots_own_thread_subscribes_the_bot_to_a_remote_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """From a Bot's own thread, ``to=bot`` on a remote server reaches the source with the
    Bot's ``bot_id`` as owner, as on a local server; no ``bot_not_supported`` refusal."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import mcp_event_sink

    made: list[tuple[str, str]] = []

    async def subscribe(_session: str, to: str, *_a: Any, **k: Any) -> dict[str, Any]:
        made.append((to, k.get("owner", "")))
        return {"id": "evs_1", "started": True, "mode": "push"}

    async def names(_session: str) -> frozenset[str]:
        return frozenset({SERVER})

    async def target(_state: Any, _chat: Any, body: dict[str, Any]) -> tuple[str, str]:
        return ("bot:helper" if body.get("to") == "bot" else CHAT), ""

    async def caller_owner(to: str, **_k: Any) -> str:
        return "bot_0123" if to.startswith("bot:") else ""

    monkeypatch.setattr(mcp_event_sink, "_target", target)
    monkeypatch.setattr(mcp_event_sink, "caller_owner", caller_owner)
    monkeypatch.setattr(mcp_event_sink, "_resource_key_held", lambda *_a: "")
    found = SimpleNamespace(
        servers=lambda: frozenset(),
        remote=SimpleNamespace(names=names),
        source=SimpleNamespace(subscribe=subscribe, owns_rows=lambda _to: False),
    )
    chat = SimpleNamespace(inbox=CHAT)
    body = {"server": SERVER, "event": COMMENTS, "arguments": ARGS, "text": "read it", "to": "bot"}
    answer = await mcp_event_sink._subscribe(found, SESSION, chat, body, ("", ""))
    assert answer.startswith("Subscribed.") and "this Bot's own thread" in answer
    assert made == [("bot:helper", "bot_0123")]
