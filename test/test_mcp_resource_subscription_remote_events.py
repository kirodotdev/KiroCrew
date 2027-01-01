"""SEP-3415 events on a remote Streamable HTTP MCP server, held as subscriptions.

``rfc-mcp-events.md`` §4.2 to §4.5, first slice. An event key
(``mcp-event:<name>?<arguments>``) is subscribed like a resource URI; the remote
link holds it with ``events/stream`` on the loopback
:class:`FakeStreamableHttpServer`, keeps its cursor on the record, drops a
repeated ``eventId`` and wakes the session through the same sink.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer
from test_mcp_resource_subscription_remote import SERVER, SESSION, _service, _Vault

from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.mcp_gateway.resource_events_http import (
    EventState,
    EventStreams,
    event_uri,
    parse_event_uri,
)
from kiro_crew.mcp_gateway.resource_holder import HolderPaused
from kiro_crew.mcp_gateway.resource_subscription_store import ResourceSubscriptionStore
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_MAY_HAVE_CHANGED,
    EVENT_PAUSED,
    EVENT_UPDATED,
    REFUSED_DENIED,
    REFUSED_GATEWAY_UNAVAILABLE,
    RecordingSink,
    SubscribeRefused,
)
from kiro_crew.testing.wait import async_wait_until

COMMENTS = "files.comment.changed"
ARGS = {"artifactId": "art_1"}
KEY = event_uri(COMMENTS, ARGS)


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer(events_capable=True).start()
    yield fake
    await fake.stop()


@pytest.fixture(autouse=True)
def _no_leftover_links():
    yield
    assert not rh._LINKS, "a remote link outlived its holders"


async def _subscribe(service, uri: str = KEY) -> dict:
    return await service.subscribe(SESSION, SERVER, uri, instruction="read the new comment")


def _stored(tmp_path) -> dict:
    # Read as the service reads: under the store lock, which its worker thread
    # holds while it replaces the file. A read outside that lock can open the file
    # during the rename, and Windows refuses that open with PermissionError. Call
    # it off the loop: on the loop thread a held lock is refused, not waited for.
    records = ResourceSubscriptionStore(tmp_path / "store" / "subscriptions.json").load()
    return next((r.event_state for r in records if r.session_key == SESSION), {})


async def _wait_stored(tmp_path, predicate) -> dict:
    """The stored event state once *predicate* holds, read off the loop."""

    def read() -> dict:
        state = _stored(tmp_path)
        return state if predicate(state) else {}

    await async_wait_until(lambda: bool(read()), off_loop=True)
    return await asyncio.to_thread(_stored, tmp_path)


def test_sessions_sharing_a_key_resume_from_the_less_advanced_state():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    streams.adopt({KEY: {"cursor": "c.3", "seen": ["a", "b"], "delivered": 2}})
    streams.adopt({KEY: {"cursor": "c.2", "seen": ["a"], "delivered": 1}})
    assert streams.state[KEY].cursor == "c.2" and streams.state[KEY].seen == ["a"]
    streams.adopt({KEY: {"cursor": "c.3", "seen": ["a", "b"], "delivered": 2}})
    assert streams.state[KEY].cursor == "c.2"  # ahead: the held position serves it
    # Full id windows that overlap but neither contains the other: the count
    # still orders them, so the one further back wins.
    full = [str(i) for i in range(1, 257)]
    streams.adopt({KEY: {"cursor": "c.257", "seen": full[1:] + ["257"], "delivered": 257}})
    streams.adopt({KEY: {"cursor": "c.256", "seen": full, "delivered": 256}})
    assert streams.state[KEY].cursor == "c.2"  # c.2 (1 delivered) is still the furthest back
    legacy = EventState.from_json({"cursor": "c.0", "seen": ["a"]})
    assert legacy.delivered == 0 and legacy.to_json()["delivered"] == 0


def test_counts_from_streams_that_started_apart_never_skip_a_replay():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    # Another session subscribed from the current position: nothing delivered yet.
    streams.adopt({KEY: {"cursor": "c.21", "seen": [], "delivered": 0, "origin": "c.21"}})
    # The original session, restored later: 20 delivered on a stream that began earlier.
    owed = streams.adopt(
        {KEY: {"cursor": "c.20", "seen": ["e20"], "delivered": 20, "origin": "c.0"}}
    )
    # The positions do not compare: record order picks neither, and the restored
    # session is told it may have missed events.
    assert streams.state[KEY].cursor == "c.21" and owed == [KEY]
    # Loaded the other way round, the same: nothing is skipped silently.
    other = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    other.adopt({KEY: {"cursor": "c.20", "seen": ["e20"], "delivered": 20, "origin": "c.0"}})
    owed = other.adopt({KEY: {"cursor": "c.21", "seen": [], "delivered": 0, "origin": "c.21"}})
    assert other.state[KEY].cursor == "c.20" and owed == [KEY]
    # A session with no cursor of its own joining a held key is owed a gap too.
    assert other.adopt({KEY: {"cursor": None, "seen": []}}) == [KEY]


@pytest.mark.asyncio
async def test_a_late_restored_session_behind_a_live_stream_reopens_it_from_its_cursor():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    full = [str(i) for i in range(1, 257)]
    streams.adopt({KEY: {"cursor": "c.257", "seen": full[1:] + ["257"], "delivered": 257}})
    opened: list = []

    async def hold(uri, name, args, ready, *, resumed=False):
        opened.append((uri, streams.state[uri].cursor, resumed, ready.done()))
        await asyncio.Event().wait()

    streams._hold = hold  # type: ignore[method-assign]
    live = asyncio.create_task(asyncio.Event().wait())
    streams._tasks[KEY] = live
    streams.adopt({KEY: {"cursor": "c.257", "seen": full[1:] + ["257"], "delivered": 257}})
    streams.adopt({KEY: {"cursor": None, "seen": []}})  # nothing to replay from
    assert streams._tasks[KEY] is live and streams.state[KEY].cursor == "c.257"
    # The id windows roll over (2..257 against 1..256): incomparable as sets.
    streams.adopt({KEY: {"cursor": "c.256", "seen": full, "delivered": 256}})
    await asyncio.sleep(0)
    assert live.cancelled()
    assert opened == [(KEY, "c.256", True, True)] and streams.state[KEY].seen == full
    await streams.stop_all()


def test_an_event_key_round_trips_and_other_uris_are_not_event_keys():
    key = event_uri(COMMENTS, {"receiverId": "rcv_1", "artifactId": "art 1"})
    assert key == event_uri(COMMENTS, {"artifactId": "art 1", "receiverId": "rcv_1"})
    assert parse_event_uri(key) == (COMMENTS, {"artifactId": "art 1", "receiverId": "rcv_1"})
    assert parse_event_uri("kirofiles://artifact/art_1/comments") is None
    assert parse_event_uri("mcp-event:x?%5B%5D") is None
    assert parse_event_uri("mcp-event:x?" + "[" * 100_000 + "]" * 100_000) is None  # too deep
    restored = EventState.from_json({"cursor": "c" * 5000, "seen": ["a", 1] * 300})
    assert restored.cursor is None and len(restored.seen) == 256


@pytest.mark.asyncio
async def test_an_event_wakes_the_session_once_and_a_repeated_id_is_dropped(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        assert "result" in await _subscribe(service)
        assert server.calls.count("events/list") == 1
        assert "resources/subscribe" not in server.calls
        await async_wait_until(lambda: server.event_stream_count() == 1)
        assert server.stream_requests[0]["arguments"] == ARGS
        assert server.emit_event(COMMENTS, ARGS, "ev-a") == 1
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, KEY))
        server.emit_event(COMMENTS, ARGS, "ev-a")
        server.emit_event(COMMENTS, {"artifactId": "art_2"}, "ev-b")
        server.emit_event(COMMENTS, ARGS, "ev-c")
        await async_wait_until(lambda: len(sink.of(EVENT_UPDATED, KEY)) == 2)
        stored = await _wait_stored(tmp_path, lambda st: st.get(KEY, {}).get("cursor") == "c.3")
        assert stored[KEY]["seen"] == ["ev-a", "ev-c"]
        assert stored[KEY]["delivered"] == 2
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_restart_resumes_from_the_stored_cursor_and_replays_no_seen_event(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribe(service)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-a")
    await _wait_stored(tmp_path, lambda st: st.get(KEY, {}).get("seen") == ["ev-a"])
    await service.close()
    await async_wait_until(lambda: server.event_stream_count() == 0)
    # Missed while down; the server replays from the stored cursor, ev-a included.
    server.emit_event(COMMENTS, ARGS, "ev-b")

    sink2 = RecordingSink()
    service2 = _service(tmp_path, sink2, vault, {"url": server.url})
    await service2.start()
    try:
        await async_wait_until(lambda: sink2.of(EVENT_UPDATED, KEY))
        assert server.stream_requests[-1]["cursor"] == "c.0"
        await _wait_stored(tmp_path, lambda st: st.get(KEY, {}).get("seen") == ["ev-a", "ev-b"])
        assert len(sink2.of(EVENT_UPDATED, KEY)) == 1
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_unsubscribing_cancels_the_stream_and_forgets_its_state(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        server.emit_event(COMMENTS, ARGS)
        await _wait_stored(tmp_path, lambda st: bool(st.get(KEY)))
        assert await service.unsubscribe(SESSION, SERVER, KEY)
        await async_wait_until(lambda: server.event_stream_count() == 0)
        assert len(server.cancelled) == 1
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["files.poll.only", "files.nothing"])
async def test_an_event_type_with_no_push_stream_is_refused(tmp_path, server, name):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        reply = await _subscribe(service, event_uri(name, ARGS))
        assert "error" in reply and "result" not in reply
        assert server.stream_requests == []
        assert service.records(SESSION) == [] or not service.records(SESSION)[0].uris
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_server_without_the_extension_refuses_an_event_key(tmp_path):
    fake = await FakeStreamableHttpServer().start()
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": fake.url})
    await service.start()
    try:
        reply = await _subscribe(service)
        assert "does not declare io.modelcontextprotocol/events" in reply["error"]["message"]
        assert "events/stream" not in fake.calls
    finally:
        await service.close()
        await fake.stop()


@pytest.mark.asyncio
async def test_a_server_with_events_and_no_resource_subscribe_holds_event_keys(tmp_path):
    fake = await FakeStreamableHttpServer(subscribe_capable=False, events_capable=True).start()
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": fake.url})
    await service.start()
    try:
        assert "result" in await _subscribe(service)
        await async_wait_until(lambda: fake.event_stream_count() == 1)
        fake.emit_event(COMMENTS, ARGS)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, KEY))
        # A resource URI on that server is refused without asking it.
        reply = await _subscribe(service, "kirofiles://artifact/art_1/comments")
        assert "resources.subscribe" in reply["error"]["message"]
        assert "resources/subscribe" not in fake.calls
    finally:
        await service.close()
        await fake.stop()


@pytest.mark.asyncio
async def test_a_truncated_stream_is_a_gap_and_terminated_pauses_the_key(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        server.truncate_next = True
        await _subscribe(service)
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, KEY))
        server.terminate_events("access_lost")
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, KEY))
        assert "access_lost" in service.records(SESSION)[0].paused_uris[KEY]
        assert KEY not in service.records(SESSION)[0].uris
        # The holder left holding nothing keeps no backend pin.
        await async_wait_until(lambda: not service.pinned_backends())
        # Subscribing again opens a new stream.
        assert "result" in await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        assert len(server.stream_requests) == 2
        server.emit_event(COMMENTS, ARGS)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, KEY))
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_the_first_cursor_is_kept_with_no_event_and_names_the_event(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribe(service)
    assert server.stream_names == [COMMENTS]
    assert (await asyncio.to_thread(_stored, tmp_path))[KEY]["cursor"] == "c.0"
    await service.close()
    await async_wait_until(lambda: server.event_stream_count() == 0)
    server.emit_event(COMMENTS, ARGS, "ev-down")

    sink2 = RecordingSink()
    service2 = _service(tmp_path, sink2, vault, {"url": server.url})
    await service2.start()
    try:
        await async_wait_until(lambda: sink2.of(EVENT_UPDATED, KEY))
        assert server.stream_requests[-1]["cursor"] == "c.0"
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_throttled_stream_at_restore_is_retried_not_paused(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribe(service)
    await service.close()
    await async_wait_until(lambda: server.event_stream_count() == 0)
    server.stream_throttle = 2

    sink2 = RecordingSink()
    service2 = _service(tmp_path, sink2, vault, {"url": server.url})
    await service2.start()
    try:
        await async_wait_until(lambda: server.event_stream_count() == 1)
        assert server.stream_throttle == 0
        record = service2.records(SESSION)[0]
        assert KEY in record.uris and KEY not in record.paused_uris
        server.emit_event(COMMENTS, ARGS)
        await async_wait_until(lambda: sink2.of(EVENT_UPDATED, KEY))
    finally:
        await service2.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("subscribe_capable", [False, True])
async def test_an_events_server_needs_no_listen_stream(tmp_path, subscribe_capable):
    fake = await FakeStreamableHttpServer(
        subscribe_capable=subscribe_capable, events_capable=True
    ).start()
    fake.get_status = 405
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": fake.url})
    await service.start()
    try:
        assert "result" in await _subscribe(service)
        await async_wait_until(lambda: fake.event_stream_count() == 1)
        fake.emit_event(COMMENTS, ARGS)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, KEY))
        # With no listen stream a resource URI gets no updates, so it is refused here.
        reply = await _subscribe(service, "kirofiles://artifact/art_1/comments")
        assert "resources.subscribe" in reply["error"]["message"]
        assert "resources/subscribe" not in fake.calls
    finally:
        await service.close()
        await fake.stop()


@pytest.mark.asyncio
async def test_an_event_wakes_only_once_its_id_is_on_disk(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        put, failures = service._store.put, []

        def failing_put(record, **kwargs):
            if not failures and record.event_state.get(KEY, {}).get("seen"):
                failures.append(record)
                raise OSError("disk full")
            return put(record, **kwargs)

        service._store.put = failing_put  # type: ignore[method-assign]
        server.emit_event(COMMENTS, ARGS, "ev-a")
        # Not reported while unsaved; the stream reopens from the saved cursor,
        # the server sends it again, and it is reported once, now saved.
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, KEY))
        assert failures and len(server.stream_requests) == 2
        assert len(sink.of(EVENT_UPDATED, KEY)) == 1
        assert (await asyncio.to_thread(_stored, tmp_path))[KEY]["seen"] == ["ev-a"]
        server.emit_event(COMMENTS, ARGS, "x" * 300)
        await async_wait_until(lambda: len(sink.of(EVENT_UPDATED, KEY)) == 2)
        seen = (await asyncio.to_thread(_stored, tmp_path))[KEY][
            "seen"
        ]  # an over-long id is kept as its digest
        assert seen[0] == "ev-a" and seen[1].startswith("sha256:") and len(seen[1]) < 300
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_stream_ended_before_its_subscribe_lands_refuses_it(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        server.terminate_on_open = "access_lost"
        reply = await _subscribe(service)
        assert "access_lost" in reply["error"]["message"]
        server.terminate_on_open = ""
        server.refuse_fragmented = True
        reply = await _subscribe(service, event_uri(COMMENTS, {"artifactId": "art_3"}))
        assert reply["error"]["message"] == "nope"  # read whole, not taken for a drop
        server.refuse_fragmented = False
        server.close_before_active = True
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribe(service, event_uri(COMMENTS, {"artifactId": "art_2"}))
        assert refused.value.code == REFUSED_GATEWAY_UNAVAILABLE
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_terminated_key_on_a_live_link_leaves_nothing_behind(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    other = {"artifactId": "art_2"}
    try:
        await _subscribe(service)
        await _subscribe(service, event_uri(COMMENTS, other))
        await async_wait_until(lambda: server.event_stream_count() == 2)
        server.terminate_events("access_lost", ARGS)
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, KEY))
        (link,) = rh._LINKS.values()
        # The ended stream leaves the running set first and drops its state once the
        # refusal is saved: wait for all of it, not the first step.
        events = link._events
        await async_wait_until(
            lambda: KEY not in events._tasks
            and KEY not in events.state
            and KEY not in events._req_ids
        )
        assert event_uri(COMMENTS, other) in events._tasks
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_key_ended_before_its_subscribe_is_saved_is_refused(tmp_path, server, monkeypatch):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    original = rh.RemoteResourceHolder.subscribe

    async def subscribe_then_end(self, uri):
        reply = await original(self, uri)
        if uri == KEY:  # the stream is live and the ref landed; the record is not saved
            (link,) = rh._LINKS.values()
            server.terminate_events("access_lost", ARGS)
            await async_wait_until(lambda: not link._refs.get(KEY))
        return reply

    try:
        await _subscribe(service, event_uri(COMMENTS, {"artifactId": "art_2"}))
        monkeypatch.setattr(rh.RemoteResourceHolder, "subscribe", subscribe_then_end)
        with pytest.raises(SubscribeRefused):
            await _subscribe(service)
        assert KEY not in service.records(SESSION)[0].uris
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_paused_key_ended_again_before_its_retry_is_saved_stays_paused(
    tmp_path, server, monkeypatch
):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    original = rh.RemoteResourceHolder.subscribe

    async def subscribe_then_end(self, uri):
        reply = await original(self, uri)
        if uri == KEY:
            server.terminate_events("access_lost", ARGS)
            # The refusal reached the service before this subscribe commits.
            await async_wait_until(lambda: (SESSION, SERVER, KEY) in service._refused_unsaved)
        return reply

    try:
        await _subscribe(service, event_uri(COMMENTS, {"artifactId": "art_2"}))
        await _subscribe(service)
        server.terminate_events("access_lost", ARGS)
        await async_wait_until(lambda: KEY in service.records(SESSION)[0].paused_uris)
        monkeypatch.setattr(rh.RemoteResourceHolder, "subscribe", subscribe_then_end)
        with pytest.raises(SubscribeRefused):
            await _subscribe(service)
        record = service.records(SESSION)[0]
        assert KEY not in record.uris and KEY in record.paused_uris
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_forbidden_stream_reopen_pauses_only_that_key(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    other = event_uri(COMMENTS, {"artifactId": "art_2"})
    try:
        await _subscribe(service, other)
        await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 2)
        server.forbid_streams = True
        server.close_event_streams(ARGS)
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, KEY))
        record = service.records(SESSION)[0]
        assert KEY in record.paused_uris and other in record.uris
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_keep_alive_comments_do_not_hold_a_stalled_stream_open(tmp_path, server, monkeypatch):
    from kiro_crew.mcp_gateway import resource_events_http as ev

    # The stall window under test: only its expiry is asserted, never its length.
    monkeypatch.setattr(ev, "STREAM_READ_SECS", 0.5)  # flake-ok: stall window under test
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    stop = asyncio.Event()

    async def keep_alive():
        while not stop.is_set():
            for sid in server.live_sessions:
                for _name, _args, queue in server.sessions[sid].event_streams.values():
                    queue.put_nowait(b": keep-alive\n\n")
            await asyncio.sleep(0.1)  # flake-ok: the fake server's keep-alive cadence, not a wait

    task = asyncio.create_task(keep_alive())
    try:
        await _subscribe(service)
        # Only comments arrive after ``active``: the stream is reopened from its cursor.
        await async_wait_until(lambda: len(server.stream_requests) >= 2)
    finally:
        stop.set()
        await task
        await service.close()


@pytest.mark.asyncio
async def test_a_redirect_on_reopen_ends_the_key_instead_of_retrying():
    link = SimpleNamespace(server="files", _reconnect_delay=0.0, _make_connector=object)
    streams = EventStreams(link)  # type: ignore[arg-type]
    calls: list = []
    ended: list = []

    async def stream_once(uri, name, args, ready, *, resumed):
        calls.append(resumed)
        if not ready.done():
            ready.set_result({"jsonrpc": "2.0", "result": {}})
            raise ConnectionError("dropped")
        raise HolderPaused("redirected")

    async def end(uri, reason, ready):
        ended.append(reason)

    streams._stream_once = stream_once  # type: ignore[method-assign]
    streams._ended = end  # type: ignore[method-assign]
    ready = asyncio.get_running_loop().create_future()
    await streams._hold(KEY, COMMENTS, ARGS, ready)
    assert calls == [False, True] and ended == ["redirected"]


@pytest.mark.asyncio
async def test_the_holder_refuses_to_send_a_method_outside_its_allowlist():
    link = SimpleNamespace(_posts=None)
    with pytest.raises(ValueError):
        await rh._RemoteLink._post(link, {"jsonrpc": "2.0", "id": 1, "method": "tools/call"})
    assert "events/list" in rh.ALLOWED_METHODS and "tools/call" not in rh.ALLOWED_METHODS


@pytest.mark.asyncio
async def test_a_long_event_id_is_still_deduplicated(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    long_id = "e" * 300
    try:
        await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        server.emit_event(COMMENTS, ARGS, long_id)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, KEY))
        server.emit_event(COMMENTS, ARGS, long_id)
        server.emit_event(COMMENTS, ARGS, "ev-short")
        # The wake comes after the store write: wait for it, not for the file alone.
        await async_wait_until(lambda: len(sink.of(EVENT_UPDATED, KEY)) >= 2)
        assert "ev-short" in (await asyncio.to_thread(_stored, tmp_path))[KEY]["seen"]
        assert len(sink.of(EVENT_UPDATED, KEY)) == 2  # the long id's replay was dropped
        assert (await asyncio.to_thread(_stored, tmp_path))[KEY]["seen"][0].startswith("sha256:")
    finally:
        await service.close()


def test_an_oversize_cursor_clears_the_replay_position():
    state = EventState(cursor="c.1")
    assert state.move("c" * 5000) and state.cursor is None
    assert not state.move("c" * 5000)  # already cleared: nothing to save


@pytest.mark.asyncio
async def test_an_oversize_event_frame_is_reported_as_a_gap(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        assert not sink.of(EVENT_MAY_HAVE_CHANGED, KEY)
        huge = b"event: message\ndata: " + b"x" * (rh.MAX_EVENT_BYTES + 10) + b"\n\n"
        for sid in server.live_sessions:
            for _name, _args, queue in server.sessions[sid].event_streams.values():
                queue.put_nowait(huge)
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, KEY))
        assert not sink.of(EVENT_UPDATED, KEY)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_reopen_the_server_refuses_pauses_the_key(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribe(service)
        await async_wait_until(lambda: server.event_stream_count() == 1)
        server.event_types = [t for t in server.event_types if t["name"] != COMMENTS]
        for sid in server.live_sessions:
            for _name, _args, queue in server.sessions[sid].event_streams.values():
                queue.put_nowait(None)  # the stream drops; its reopen is refused
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, KEY))
        assert KEY in service.records(SESSION)[0].paused_uris
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_server_with_tools_switched_off_has_no_event_subscription(tmp_path, server):
    # RFC mcp-events section 7: a rule that denies a server's tools denies its events.
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})

    async def denied_entry(_session_key: str, _name: str) -> rh.RemoteEntry:
        return rh.RemoteEntry(url=server.url, tools_denied=True)

    service._remote_entry = denied_entry
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribe(service)
        assert refused.value.code == REFUSED_DENIED
        assert server.calls == [] and server.event_stream_count() == 0
    finally:
        await service.close()


def _bare_link() -> rh._RemoteLink:
    async def tokens():
        return rh.RemoteToken("tok-1", 0, "rev-1")

    async def connector(_url: str):
        raise AssertionError("no connection is made here")

    return rh._RemoteLink(
        "k",
        "https://files.example/mcp",
        SERVER,
        tokens,
        connector,
        ping_interval_secs=30.0,
        reconnect_delay_secs=0.05,
        on_empty=lambda _link: None,
    )


@pytest.mark.asyncio
async def test_a_key_withdrawn_while_its_start_is_awaited_ends_only_that_key():
    link = _bare_link()
    streams = link._events

    async def no_refusal(_name: str):
        return None

    async def open_forever(*_a, **_k):
        await asyncio.Event().wait()

    streams._refusal = no_refusal  # type: ignore[method-assign]
    streams._stream_once = open_forever  # type: ignore[method-assign]
    start = asyncio.ensure_future(streams.start(KEY))
    await async_wait_until(lambda: streams.running(KEY))
    streams.stop(KEY)  # the user unsubscribed it during a restore
    # The restore that awaited it goes on with its other keys.
    assert await start == {"jsonrpc": "2.0", "result": {}}


@pytest.mark.asyncio
async def test_a_live_event_subscribe_renews_a_refused_bearer_once():
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    revisions = iter(["rev-2"])
    calls: list[str] = []

    async def fresh():
        return rh.RemoteToken("tok-2", 0, next(revisions))

    async def start(uri: str):
        calls.append(link._sent_revision())
        if len(calls) == 1:
            raise rh._Unauthorized("rev-1")
        return {"jsonrpc": "2.0", "result": {}}

    link._tokens = fresh
    link._events.start = start  # type: ignore[method-assign]
    reply = await link._hold_uri(KEY, fresh_on_401=True)
    assert reply == {"jsonrpc": "2.0", "result": {}} and calls == ["rev-1", "rev-2"]


@pytest.mark.asyncio
async def test_an_event_stream_request_waits_out_the_link_s_retry_after():
    from kiro_crew.mcp_gateway import resource_holder_net as net

    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    link._make_connector = lambda: (_ for _ in ()).throw(AssertionError("sent"))
    net.note_retry_after("k", 300.0)
    ready = asyncio.get_running_loop().create_future()
    with pytest.raises(rh._Throttled):
        await link._events._stream_once(KEY, COMMENTS, ARGS, ready, resumed=True)


@pytest.mark.asyncio
async def test_a_replaced_stream_s_request_is_cancelled_upstream_first():
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    order: list[str] = []

    class _Opened(Exception):
        pass

    def connector():
        order.append("open")
        raise _Opened()

    async def cancel(req_id: str, reason: str, *, replacing: bool = False) -> None:
        order.append(f"cancel {req_id} {reason}")

    link._make_connector = connector
    link._events._cancel_upstream = cancel  # type: ignore[method-assign]
    link._events._req_ids[KEY] = "kc-remote-ev-1"  # the stream this replaces
    ready = asyncio.get_running_loop().create_future()
    with pytest.raises(_Opened):
        await link._events._stream_once(KEY, COMMENTS, ARGS, ready, resumed=True)
    assert order == ["cancel kc-remote-ev-1 replaced", "open"]


def test_a_reconnect_gap_leaves_event_keys_to_their_own_streams():
    gaps: list[list[str]] = []
    holder = SimpleNamespace(
        _uris=[KEY, "kirofiles://artifact/art_1/comments"],
        _listener=SimpleNamespace(on_gap=gaps.append),
    )
    rh._gap_resources(holder)  # type: ignore[arg-type]
    assert gaps == [["kirofiles://artifact/art_1/comments"]]


@pytest.mark.asyncio
async def test_a_throttled_cancel_keeps_the_old_request_and_sends_no_replacement():
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    link._make_connector = lambda: (_ for _ in ()).throw(AssertionError("replacement sent"))
    link._posts = object()  # a live session: the cancel is posted

    async def throttled_post(_frame: dict):
        from kiro_crew.mcp_gateway import resource_holder_net as net

        net.note_retry_after("k", 120.0)
        raise rh._Throttled(429, 120.0)

    link._post = throttled_post  # type: ignore[method-assign]
    link._events._req_ids[KEY] = "kc-remote-ev-1"
    ready = asyncio.get_running_loop().create_future()
    with pytest.raises(rh._Throttled):
        await link._events._stream_once(KEY, COMMENTS, ARGS, ready, resumed=True)
    assert link._events._req_ids[KEY] == "kc-remote-ev-1"  # still the server's to cancel


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [rh._Unauthorized("rev-1"), ConnectionError("connection reset")]
)
async def test_a_cancel_that_did_not_land_keeps_the_old_request(failure):
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    link._make_connector = lambda: (_ for _ in ()).throw(AssertionError("replacement sent"))
    link._posts = object()  # a live session: the cancel is posted

    async def failed_post(_frame: dict):
        raise failure

    link._post = failed_post  # type: ignore[method-assign]
    link._events._req_ids[KEY] = "kc-remote-ev-1"
    ready = asyncio.get_running_loop().create_future()
    with pytest.raises(type(failure)):
        await link._events._stream_once(KEY, COMMENTS, ARGS, ready, resumed=True)
    assert link._events._req_ids[KEY] == "kc-remote-ev-1"  # its retry cancels it first


@pytest.mark.asyncio
async def test_a_resubscribe_while_an_ended_stream_saves_its_refusal_opens_a_new_one():
    seen: list[bool] = []
    streams: EventStreams

    async def refuse(*_a):
        seen.append(streams.running(KEY))  # what a resubscribe in this window sees
        return None

    async def retire():
        return False

    link = SimpleNamespace(_refs={KEY: {object()}}, _refuse_uri=refuse, _retire_empty=retire)
    streams = EventStreams(link)  # type: ignore[arg-type]
    ready = asyncio.get_running_loop().create_future()
    ready.set_result({"jsonrpc": "2.0", "result": {}})

    async def own_stream_ends():
        streams._tasks[KEY] = asyncio.current_task()  # type: ignore[assignment]
        await streams._ended(KEY, "ended", ready)

    await asyncio.create_task(own_stream_ends())
    # Not running: start() opens a stream rather than answering for the ended one.
    assert seen == [False]


@pytest.mark.asyncio
async def test_an_ended_stream_leaves_the_stream_that_replaced_it():
    async def refuse(*_a):
        return None

    async def retire():
        return False

    link = SimpleNamespace(_refs={KEY: {object()}}, _refuse_uri=refuse, _retire_empty=retire)
    streams = EventStreams(link)  # type: ignore[arg-type]
    ready = asyncio.get_running_loop().create_future()
    ready.set_result({"jsonrpc": "2.0", "result": {}})
    newer = asyncio.create_task(asyncio.Event().wait())  # opened while the old one's refusal saved

    async def old_stream_ends():
        streams._tasks[KEY] = newer
        streams._req_ids[KEY] = "kc-remote-ev-2"
        streams.state[KEY] = EventState("c.9")
        await streams._ended(KEY, "ended", ready)

    await asyncio.create_task(old_stream_ends())
    assert streams._tasks[KEY] is newer and streams._req_ids[KEY] == "kc-remote-ev-2"
    assert streams.state[KEY].cursor == "c.9"

    async def own_stream_ends():
        streams._tasks[KEY] = asyncio.current_task()  # type: ignore[assignment]
        await streams._ended(KEY, "ended", ready)

    await asyncio.create_task(own_stream_ends())
    assert KEY not in streams._tasks and KEY not in streams._req_ids and KEY not in streams.state
    newer.cancel()


def test_a_cursorless_session_joining_a_cursorless_key_is_owed_a_gap():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    streams.adopt({KEY: {"cursor": None, "seen": []}})
    # Two missing cursors are no shared position: the second session may have
    # missed events the held stream cannot replay for it.
    assert streams.adopt({KEY: {"cursor": None, "seen": []}}) == [KEY]


@pytest.mark.asyncio
async def test_a_reopen_renews_a_refused_bearer_once_then_pauses():
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    revisions = iter(["rev-2", "rev-3", "rev-4"])

    async def fresh():
        return rh.RemoteToken("tok", 0, next(revisions))

    async def refused(*_a, **_k):
        raise rh._Unauthorized(link._sent_revision())

    link._tokens = fresh
    link._make_connector = lambda: None  # a live session
    link._reconnect_delay = 0.0
    streams = link._events
    streams._stream_once = refused  # type: ignore[method-assign]
    ready = asyncio.get_running_loop().create_future()
    ready.set_result({"jsonrpc": "2.0", "result": {}})  # it was active before it dropped
    await streams._hold(KEY, COMMENTS, ARGS, ready, resumed=True)
    assert link._auth_exhausted and link._kick.is_set()
    assert link._token.revision == "rev-2"  # one renewal, not one per refusal


def test_a_restored_key_that_delivered_events_is_owed_a_wake_after_a_restart():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    # Its last event's wake may have been queued behind a turn when the gateway
    # went down; the cursor is past that event, so only a wake owed now brings it back.
    saved = {"cursor": "c.1", "seen": ["a"], "delivered": 1, "origin": "c.0"}
    assert streams.adopt({KEY: saved}) == [KEY]
    quiet = event_uri(COMMENTS, {"artifactId": "art_2"})
    assert streams.adopt({quiet: {"cursor": "c.0", "seen": [], "delivered": 0}}) == []


def test_sessions_with_equal_cursors_are_told_apart_by_what_each_received():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    # An event that carries no cursor leaves it where it was: one session's write
    # of it failed, so equal cursors do not say both received it.
    streams.adopt({KEY: {"cursor": "c.2", "seen": ["a", "b"], "delivered": 2, "origin": "c.0"}})
    streams.adopt({KEY: {"cursor": "c.2", "seen": ["a"], "delivered": 1, "origin": "c.0"}})
    assert streams.state[KEY].seen == ["a"] and streams.state[KEY].delivered == 1


@pytest.mark.asyncio
async def test_a_holder_joining_during_an_event_write_is_not_woken_for_it():
    woken: list[str] = []
    refs: dict = {}

    async def keep(_uri, _state):
        refs[KEY].add(joiner)  # its subscribe lands while this write is awaited
        return True

    class _Holder:  # hashable, as a link's refs need
        def __init__(self, listener):
            self._listener = listener

    holder = _Holder(
        SimpleNamespace(on_update=lambda _u: woken.append("held"), on_event_state=keep)
    )
    joiner = _Holder(SimpleNamespace(on_update=lambda _u: woken.append("joined")))
    refs[KEY] = {holder}
    streams = EventStreams(SimpleNamespace(_refs=refs, _pending={}))  # type: ignore[arg-type]
    ready = asyncio.get_running_loop().create_future()
    ready.set_result({"jsonrpc": "2.0", "result": {}})
    event = {"method": "notifications/events/event", "params": {"eventId": "e1", "cursor": "c.1"}}
    await streams._on_message(KEY, event, ready, resumed=False)
    # The joiner's record does not hold this event: its wake would be one no restart replays.
    assert woken == ["held"]


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [False, True])
async def test_an_ended_stream_whose_refusal_did_not_save_stays_tracked(replaced):
    async def refuse(*_a):
        raise ConnectionError("could not persist a refused resource subscription")

    async def retire():
        return False

    link = SimpleNamespace(_refs={KEY: {object()}}, _refuse_uri=refuse, _retire_empty=retire)
    streams = EventStreams(link)  # type: ignore[arg-type]
    ready = asyncio.get_running_loop().create_future()
    ready.set_result({"jsonrpc": "2.0", "result": {}})
    newer = asyncio.create_task(asyncio.Event().wait())  # a resubscribe's stream
    outcome: list[object] = []

    async def own_stream_ends():
        streams._tasks[KEY] = newer if replaced else asyncio.current_task()  # type: ignore
        try:
            await streams._ended(KEY, "ended", ready)
        except ConnectionError:
            # Its retry loop goes on: the key's task must be the one retrying.
            outcome.append(streams._tasks.get(KEY) is asyncio.current_task())
        else:
            outcome.append("returned")

    await asyncio.create_task(own_stream_ends())
    newer.cancel()
    # A newer stream owns the key and ends this one; otherwise this one stays tracked.
    assert outcome == (["returned"] if replaced else [True])


@pytest.mark.asyncio
async def test_an_unsubscribe_whose_cancel_did_not_land_keeps_the_open_request():
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    link._posts = object()  # a live session: the cancel is posted

    async def failed_post(_frame: dict):
        raise ConnectionError("connection reset")

    link._post = failed_post  # type: ignore[method-assign]
    link._events._req_ids[KEY] = "kc-remote-ev-1"
    await link._end_event_stream(KEY)
    # Still the server's to cancel: a resubscribe cancels it first, and the new
    # session this starts frees it otherwise.
    assert link._events._req_ids.get(KEY) == "kc-remote-ev-1"
    assert link._kick.is_set()


def test_a_session_restored_behind_the_held_position_is_still_owed_a_wake():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    ahead = {"cursor": "c.3", "seen": ["a", "b"], "delivered": 2, "origin": "c.0"}
    behind = {"cursor": "c.2", "seen": ["a"], "delivered": 1, "origin": "c.0"}
    assert streams.adopt({KEY: ahead}) == [KEY]
    assert streams.adopt({KEY: behind}) == [KEY]
    assert streams.state[KEY].cursor == "c.2"
    fresh = {"cursor": "c.0", "seen": [], "delivered": 0, "origin": "c.0"}
    assert streams.adopt({KEY: fresh}) == []  # nothing delivered: no wake owed


def test_two_sessions_at_the_same_position_are_both_owed_a_wake_after_a_restart():
    streams = EventStreams(SimpleNamespace())  # type: ignore[arg-type]
    saved = {"cursor": "c.1", "seen": ["a"], "delivered": 1, "origin": "c.0"}
    assert streams.adopt({KEY: saved}) == [KEY]
    # The second session's trailing wake went with the restart too.
    assert streams.adopt({KEY: saved}) == [KEY]
    quiet = {"cursor": "c.0", "seen": [], "delivered": 0, "origin": "c.0"}
    assert streams.adopt({event_uri(COMMENTS, {"artifactId": "q"}): quiet}) == []


@pytest.mark.asyncio
async def test_a_bad_request_answer_to_a_stream_refuses_only_that_key(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        server.bad_request_streams = True
        reply = await _subscribe(service)
        assert reply["error"]["message"] == "bad event arguments"
        # One request, and the link's session is not torn down to retry it.
        assert len(server.stream_requests) == 1
        assert server.calls.count("initialize") == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_an_oversized_bad_request_answer_refuses_only_that_key(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        server.bad_request_streams = True
        server.huge_bad_request_streams = True
        reply = await _subscribe(service)
        assert "HTTP 400" in reply["error"]["message"]
        # The body is not read past the cap, and the session is not torn down.
        assert len(server.stream_requests) == 1
        assert server.calls.count("initialize") == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_forbidden_events_list_refuses_only_that_key(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        server.forbid_events_list = True
        reply = await _subscribe(service)
        assert "error" in reply
        # The link's session is not torn down to retry it.
        assert server.calls.count("initialize") == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_stream_that_ended_leaves_no_active_mark_behind():
    link = SimpleNamespace(
        server="files", _reconnect_delay=1.0, _make_connector=object, _refs={}, _pending={}
    )
    streams = EventStreams(link)  # type: ignore[arg-type]

    async def stream_once(uri, name, args, ready, *, resumed):
        await streams._on_message(
            uri, {"method": "notifications/events/active"}, ready, resumed=resumed
        )
        assert uri in streams._active
        # The server ended the key: the stream returns, as it does after ``terminated``.

    streams._stream_once = stream_once  # type: ignore[method-assign]
    ready = asyncio.get_running_loop().create_future()
    await streams._hold(KEY, COMMENTS, ARGS, ready)
    assert KEY not in streams._active


@pytest.mark.asyncio
async def test_a_stream_that_reached_active_reconnects_after_the_base_delay(monkeypatch):
    from kiro_crew.mcp_gateway import resource_events_http as ev

    link = SimpleNamespace(
        server="files", _reconnect_delay=1.0, _make_connector=object, _refs={}, _pending={}
    )
    streams = EventStreams(link)  # type: ignore[arg-type]
    delays: list[float] = []

    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise asyncio.CancelledError

    async def stream_once(uri, name, args, ready, *, resumed):
        await streams._on_message(
            uri, {"method": "notifications/events/active"}, ready, resumed=resumed
        )
        raise ConnectionError("a proxy closed the stream")

    # A stand-in for the module's ``asyncio`` (only ``_hold`` runs here): the real one is untouched.
    monkeypatch.setattr(
        ev, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)
    )
    streams._stream_once = stream_once  # type: ignore[method-assign]
    ready = asyncio.get_running_loop().create_future()
    with pytest.raises(asyncio.CancelledError):
        await streams._hold(KEY, COMMENTS, ARGS, ready)
    assert delays == [1.0, 1.0, 1.0]


@pytest.mark.asyncio
async def test_an_event_name_with_a_slash_or_colon_is_not_refused_for_its_spelling():
    streams = EventStreams(SimpleNamespace(server="files"))  # type: ignore[arg-type]
    streams.declared = True
    name = "files/comments:changed"
    streams._types = {name: {"name": name, "delivery": ["push"]}}
    assert await streams._refusal(name) is None
    assert await streams._refusal("bad name") is not None  # a space is still refused


@pytest.mark.asyncio
async def test_a_cancelled_unsubscribe_keeps_the_open_request_and_restarts_the_session():
    link = _bare_link()
    link._token = rh.RemoteToken("tok-1", 0, "rev-1")
    link._posts = object()  # a live session: the cancel is posted

    async def cancelled_post(_frame: dict):
        raise asyncio.CancelledError

    link._post = cancelled_post  # type: ignore[method-assign]
    link._events._req_ids[KEY] = "kc-remote-ev-1"
    with pytest.raises(asyncio.CancelledError):
        await link._end_event_stream(KEY)
    assert link._events._req_ids.get(KEY) == "kc-remote-ev-1" and link._kick.is_set()


@pytest.mark.asyncio
async def test_a_pause_that_did_not_save_is_retried_while_the_stream_owns_the_key():
    saves: list[str] = []

    async def refuse(_uri, _args, reason):
        saves.append(reason)
        if len(saves) == 1:
            raise ConnectionError("could not persist a refused resource subscription")

    async def retire():
        return False

    link = SimpleNamespace(
        server="files",
        _reconnect_delay=0.0,
        _make_connector=object,
        _refs={KEY: {object()}},
        _refuse_uri=refuse,
        _retire_empty=retire,
    )
    streams = EventStreams(link)  # type: ignore[arg-type]
    ready = asyncio.get_running_loop().create_future()
    ready.set_result({"jsonrpc": "2.0", "result": {}})

    async def stream_once(*_a, **_k):
        raise HolderPaused("redirected")

    streams._stream_once = stream_once  # type: ignore[method-assign]

    async def run():
        streams._tasks[KEY] = asyncio.current_task()  # type: ignore[assignment]
        await streams._hold(KEY, COMMENTS, ARGS, ready, resumed=True)

    await asyncio.create_task(run())
    assert saves == ["redirected", "redirected"] and KEY not in streams._tasks
