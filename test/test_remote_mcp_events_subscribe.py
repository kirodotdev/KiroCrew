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
from kiro_crew.events import remote_held_texts as rht
from kiro_crew.events import remote_mcp_source as rms
from kiro_crew.events.api import Refused
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.mcp_source import McpSource, unsigned_event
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
    "properties": {"artifactId": {"type": "string", "pattern": "^(a+)+$"}},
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

    def __init__(self, home: Path, server: FakeStreamableHttpServer, inbox: _Inbox) -> None:
        self.sink = RecordingSink()
        self.service: ResourceSubscriptionService = _service(
            home, self.sink, _Vault(), {"url": server.url}  # type: ignore[arg-type]
        )
        self.events = LocalEvents(home / "events" / "events.db", inbox)
        self.lost: list[str] = []
        self.texts = rht.EventHeldTexts(home / "events" / rht.FILENAME, on_lost=self.lost.append)
        self.source = McpSource(
            self.events,
            build_event=rht.holding_builder(
                unsigned_event, lambda row: self.remote.is_remote_row(row), self.texts
            ),
        )
        self.live = True
        self.remote = rms.RemoteEventHolders(
            self.source,
            rms.remote_specs(home / "events"),
            service=lambda: self.service,
            provider_of=lambda _sk: object() if self.live else None,
            enabled=lambda: True,
            texts=self.texts,
        )
        self.source.bind(rms.RoutedHolders(_NoLocal(), self.remote))

    async def start(self) -> "Gateway":
        held_text.register(rht.KIND, self.texts)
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
def _remote_names(monkeypatch: pytest.MonkeyPatch, server: FakeStreamableHttpServer) -> None:
    """The session's runtime has the one remote server; idle, its spec is read again."""
    monkeypatch.setattr(rh, "remote_names_for_provider", lambda _p, _sk="": frozenset({SERVER}))
    entry = classify_entry({"url": server.url})
    monkeypatch.setattr(rh, "stored_entry", lambda *_a, **_k: entry)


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
    held_text.let_go(sent)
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
    assert gw.events.outbox_size(a) == gw.events.outbox_size(b) == 0
    assert gw.texts.count(a) == gw.texts.count(b) == 1
    # Row b's chat takes its event; row a's chat does not yet.
    held_text.let_go(gw.inbox.to(CHAT_B)[0])  # type: ignore[attr-defined]
    server.emit_event(COMMENTS, ARGS, "ev-2")
    await async_wait_until(lambda: len(gw.inbox.to(CHAT_B)) == 2)  # type: ignore[attr-defined]
    await async_wait_until(lambda: gw.row(a)["state"]["cursor"] == "c.1")
    row_a = gw.row(a)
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


def test_argument_problem_names_the_path_and_skips_patterns() -> None:
    assert rms.argument_problem(SCHEMA, ARGS) == ""
    assert rms.argument_problem(SCHEMA, {"artifactId": "zzz"}) == ""  # pattern left out
    assert "artifactId" in rms.argument_problem(SCHEMA, {"artifactId": 3})
    assert rms.argument_problem({"type": "nonsense"}, ARGS) == ""  # not checkable here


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

        def let_go(self, ref: str) -> None:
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
    from types import SimpleNamespace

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
    subs = SimpleNamespace(enabled=True, remote_enabled=True)
    orch = SimpleNamespace(
        _cfg=SimpleNamespace(mcp_gateway=SimpleNamespace(resource_subscriptions=subs))
    )
    texts = mcp_event_sink._held_texts(orch, tmp_path, events)
    try:
        texts.lost("evt_evs_000000000001_ab", CHAT)
        row = events.get("evs_000000000001")
        assert row is not None and "an event was lost" in row["reason"]
    finally:
        held_text.unregister(rht.KIND, texts)


def test_an_old_text_goes_at_start_when_its_let_go_was_missed(tmp_path: Path) -> None:
    now = [1_800_000_000.0]
    texts = rht.EventHeldTexts(tmp_path / rht.FILENAME, clock=lambda: now[0])
    texts.put("evt_evs_1_aa", "evs_1", CHAT, "kept")
    now[0] += rht.KEEP_SECS + 1
    again = rht.EventHeldTexts(tmp_path / rht.FILENAME, clock=lambda: now[0])
    assert again.count("evs_1") == 0 and again.text("evt_evs_1_aa", CHAT) is None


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


@pytest.mark.parametrize("enabled,remote", [(False, True), (True, False), (False, False)])
def test_with_either_switch_off_nothing_of_remote_events_runs(
    tmp_path: Path, enabled: bool, remote: bool
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import mcp_event_sink

    subs = SimpleNamespace(enabled=enabled, remote_enabled=remote)
    orch = SimpleNamespace(
        _cfg=SimpleNamespace(mcp_gateway=SimpleNamespace(resource_subscriptions=subs))
    )
    events = LocalEvents(tmp_path / "events" / "events.db", _Inbox())
    assert mcp_event_sink._held_texts(orch, tmp_path, events) is None
    assert not (tmp_path / "events" / rht.FILENAME).exists()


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
