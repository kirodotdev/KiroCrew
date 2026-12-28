"""Resource subscriptions on a remote Streamable HTTP MCP server (RFC §4.11, Phase 5).

``rfc-mcp-resource-subscriptions.md`` §4.11. The service subscribes on a loopback
:class:`FakeStreamableHttpServer` through a :class:`RemoteResourceHolder`; no
gateway daemon runs (``socket_path`` answers ``None``). The session's url entry,
its stored sign-in and the connector are injected, as the broker injects the
agent-spec lookup, the vault reader and the vetted connector.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Optional

import aiohttp
import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.mcp_gateway.resource_holder_http import RemoteEntry, RemoteToken, classify_entry
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
)
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_MAY_HAVE_CHANGED,
    EVENT_PAUSED,
    EVENT_UPDATED,
    REFUSED_DENIED,
    REFUSED_NOT_SIGNED_IN,
    REFUSED_NOT_SUBSCRIBABLE,
    REFUSED_REMOTE_DISABLED,
    REFUSED_TRANSPORT_UNSUPPORTED,
    RecordingSink,
    ResourceSubscriptionService,
    SubscribeRefused,
    pin_id,
)
from kiro_crew.testing.wait import async_wait_until

SESSION = "dashboard:remote-a"
OTHER = "dashboard:remote-b"
SERVER = "files"
URI = "kirofiles://artifact/art_1/comments"
URI2 = "kirofiles://artifact/art_2/comments"


class _Vault:
    """The stored sign-in, as the engine last wrote it."""

    def __init__(self, token: str = "tok-1") -> None:
        self.token: Optional[str] = token
        self.revision = 1
        self.expires_at_ms = 0

    def rotate(self, token: str) -> None:
        self.token = token
        self.revision += 1

    def reader(self, _url: str) -> Any:
        async def read() -> Optional[RemoteToken]:
            if self.token is None:
                return None
            return RemoteToken(self.token, self.expires_at_ms, f"rev-{self.revision}")

        return read


async def _plain_connector(_url: str) -> Any:
    return aiohttp.TCPConnector


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer().start()
    yield fake
    await fake.stop()


@pytest.fixture(autouse=True)
def _no_leftover_links():
    yield
    assert not rh._LINKS, "a remote link outlived its holders"


def _service(
    tmp_path: Path,
    sink: RecordingSink,
    vault: _Vault,
    entry: Optional[dict[str, Any]],
    *,
    remote_enabled: bool = True,
    ping: float = 0.2,
    still_admitted: bool = True,
) -> ResourceSubscriptionService:
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=remote_enabled)

    async def remote_entry(_session_key: str, name: str) -> Optional[RemoteEntry]:
        return classify_entry(entry) if name == SERVER else None

    remote_still_admitted = _admits(still_admitted)

    return ResourceSubscriptionService(
        store=ResourceSubscriptionStore(tmp_path / "store" / "subscriptions.json"),
        socket_path=lambda: None,
        sink=sink,
        settings=lambda: settings,
        ping_interval_secs=ping,
        reconnect_delay_secs=0.05,
        remote_entry=remote_entry,
        remote_tokens=vault.reader,
        remote_connector=_plain_connector,
        remote_still_admitted=remote_still_admitted,
    )


def _admits(answer: bool) -> Any:
    async def check(_record: HolderRecord) -> bool:
        return answer

    return check


async def _subscribed(
    service: ResourceSubscriptionService, session: str = SESSION, uri: str = URI
) -> dict:
    return await service.subscribe(session, SERVER, uri, instruction="read the new comment")


@pytest.mark.asyncio
async def test_update_on_the_listen_stream_reaches_the_sink_once(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        assert server.subscriptions == [("resources/subscribe", URI)]
        await async_wait_until(lambda: server.stream_count() == 1)
        # An update for a URI nobody holds is dropped.
        server.send(
            {"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": {"uri": URI2}}
        )
        assert server.push(URI) == 1
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
        assert len(sink.of(EVENT_UPDATED)) == 1
        assert not sink.of(EVENT_UPDATED, URI2)
        assert pin_id(service.records(SESSION)[0]).startswith("remote:")
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_session_the_server_ended_is_started_again_with_one_gap(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        first = server.live_sessions[0]
        server.end_session(first)
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        await async_wait_until(lambda: server.stream_count() == 1)
        assert server.live_sessions and server.live_sessions[0] != first
        assert server.subscriptions == [("resources/subscribe", URI)] * 2
        assert len(sink.of(EVENT_MAY_HAVE_CHANGED, URI)) == 1
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_two_sessions_share_one_upstream_session_and_subscribe(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service, SESSION)
        await _subscribed(service, OTHER)
        assert server.calls.count("initialize") == 1
        assert server.subscriptions == [("resources/subscribe", URI)]
        await async_wait_until(lambda: server.stream_count() == 1)
        server.push(URI)
        await async_wait_until(lambda: len(sink.of(EVENT_UPDATED, URI)) == 2)
        assert {e.session_key for e in sink.of(EVENT_UPDATED, URI)} == {SESSION, OTHER}

        assert await service.unsubscribe(SESSION, SERVER, URI)
        assert ("resources/unsubscribe", URI) not in server.subscriptions
        server.push(URI)
        await async_wait_until(lambda: len(sink.of(EVENT_UPDATED, URI)) == 3)
        assert sink.of(EVENT_UPDATED, URI)[-1].session_key == OTHER

        assert await service.unsubscribe(OTHER, SERVER, URI)
        # An explicit removal of the last URI unsubscribes it, then ends the session.
        assert server.subscriptions[-1] == ("resources/unsubscribe", URI)
        await async_wait_until(lambda: "DELETE" in server.calls)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_closing_the_service_ends_a_shared_link_once_with_no_unsubscribes(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service, SESSION, URI)
        await _subscribed(service, OTHER, URI2)  # the same link, a URI of its own
        assert len(rh._LINKS) == 1
    finally:
        await service.close()
    await async_wait_until(lambda: "DELETE" in server.calls)
    assert not [s for s in server.subscriptions if s[0] == "resources/unsubscribe"]
    assert server.calls.count("DELETE") == 1


@pytest.mark.asyncio
async def test_a_restore_whose_check_fails_says_it_resumes_on_its_own(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()

    async def lookup_fails(_record: HolderRecord) -> bool:
        raise ConnectionError("the sign-in provider cannot be read right now")

    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url})
    service2._remote_still_admitted = lookup_fails
    await service2.start()
    try:
        (record,) = service2.records(SESSION)
        assert "could not be checked" in record.dormant_reason
        assert "subscribe again" not in record.dormant_reason
        # The next check finds the server gone: the record now says that instead.
        service2._remote_still_admitted = _admits(False)
        assert await service2.revive_dormant() == 0
        (record,) = service2.records(SESSION)
        assert "does not have the remote server" in record.dormant_reason
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_throttled_reconnect_waits_and_never_pauses(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        server.throttle = (429, "1")
        server.end_session()
        await async_wait_until(
            lambda: server.calls.count("initialize") == 1 and len(server.auths) > 3
        )
        assert not sink.of(EVENT_PAUSED)
        server.throttle = None
        await async_wait_until(lambda: server.calls.count("initialize") == 2)
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        assert not sink.of(EVENT_PAUSED)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_server_with_no_listen_stream_is_refused_not_subscribable(tmp_path, server):
    server.get_status = 405
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == REFUSED_NOT_SUBSCRIBABLE
        assert not service.records(SESSION)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_redirect_is_not_followed(tmp_path, server):
    server.redirect_to = server.url.replace("/mcp", "/elsewhere")
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        with pytest.raises(SubscribeRefused):
            await _subscribed(service)
        assert server.redirect_hits == 0
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_the_bearer_is_presented_fresh_and_leaks_nowhere(tmp_path, server, caplog):
    caplog.set_level(logging.DEBUG)
    sink, vault = RecordingSink(), _Vault("tok-1")
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    await service.start()
    try:
        await _subscribed(service)
        # The engine refreshed: the next ping carries the new token, and the
        # server (which adopts the latest bearer) keeps the session.
        vault.rotate("tok-2")
        server.bearer = "tok-2"
        seen = len(server.auths)
        await async_wait_until(lambda: "Bearer tok-2" in server.auths[seen:])
        assert server.calls.count("initialize") == 1
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
        # A remote record lives in its own file; the stdio store holds none of it.
        assert json.loads((tmp_path / "store" / "subscriptions.json").read_text())["holders"] == []
        store_text = (tmp_path / "store" / "remote-subscriptions.json").read_text()
        record = json.loads(store_text)["holders"][0]
        assert record["transport"] == "http" and "register" not in record
        for secret in ("tok-1", "tok-2"):
            assert secret not in store_text
            assert secret not in caplog.text
            assert all(secret not in repr(e) for e in sink.events)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_short_lived_bearer_inside_the_refresh_window_is_still_presented(tmp_path, server):
    import time

    sink, vault = RecordingSink(), _Vault()
    # Fresh, but shorter-lived than the early-refresh window.
    vault.expires_at_ms = int((time.time() + rh.TOKEN_EXPIRY_SKEW_SECS / 2) * 1000)
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        assert server.subscriptions == [("resources/subscribe", URI)]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_bearer_refused_on_ping_is_renewed_in_place(tmp_path, server):
    sink, vault = RecordingSink(), _Vault("tok-1")

    class _RenewsWhenRefused:
        """A cached bearer with no expiry, renewed only when the server refuses it."""

        async def __call__(self) -> Optional[RemoteToken]:
            return RemoteToken(vault.token or "", 0, f"rev-{vault.revision}")

        def refused(self, _revision: str) -> None:
            vault.rotate("tok-2")

    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    service._remote_tokens = lambda _url: _RenewsWhenRefused()
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        server.bearer = "tok-2"  # the cached bearer expired upstream between pings
        await async_wait_until(lambda: "Bearer tok-2" in server.auths)
        await async_wait_until(lambda: len(server.auths) > server.auths.index("Bearer tok-2") + 2)
        # Same session, same listen stream: no reconnect, so no gap and no pause.
        assert server.calls.count("initialize") == 1 and server.stream_count() == 1
        assert not sink.of(EVENT_MAY_HAVE_CHANGED, URI) and not sink.of(EVENT_PAUSED, URI)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_server_ping_answered_with_an_expired_bearer_is_answered_again(tmp_path, server):
    sink, vault = RecordingSink(), _Vault("tok-1")

    class _RenewsWhenRefused:
        async def __call__(self) -> Optional[RemoteToken]:
            return RemoteToken(vault.token or "", 0, f"rev-{vault.revision}")

        def refused(self, _revision: str) -> None:
            vault.rotate("tok-2")

    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    service._remote_tokens = lambda _url: _RenewsWhenRefused()
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        server.bearer = "tok-2"  # the cached bearer expired upstream before a client ping
        server.send({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"})
        await async_wait_until(lambda: any(a.get("id") == "srv-1" for a in server.client_answers))
        assert [a["result"] for a in server.client_answers if a["id"] == "srv-1"] == [{}]
        assert not sink.of(EVENT_PAUSED, URI)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_refused_answer_invalidates_only_the_bearer_it_sent(tmp_path, server):
    sink, vault = RecordingSink(), _Vault("tok-1")
    refused: list[str] = []

    class _Reader:
        async def __call__(self) -> Optional[RemoteToken]:
            return RemoteToken(vault.token or "", 0, f"rev-{vault.revision}")

        def refused(self, revision: str) -> None:
            refused.append(revision)

    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    service._remote_tokens = lambda _url: _Reader()
    await service.start()
    try:
        await _subscribed(service)
        (link,) = rh._LINKS.values()
        sent: list[str] = []
        answer = link._answer_server

        async def answer_once_late(msg: dict) -> None:
            sent.append(msg["id"])
            if len(sent) == 1:
                vault.rotate("tok-2")  # the ping loop refreshed while this reply was out
                server.bearer = "tok-2"
                link._token = await link._read_token()
                raise rh._Unauthorized("rev-1")
            await answer(msg)

        link._answer_server = answer_once_late
        await link._dispatch({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"})
        assert refused == ["rev-1"]  # the refused one, not the fresh rev-2
        assert sent == ["srv-1", "srv-1"]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_throttled_answer_takes_the_link_out_of_service(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    await service.start()
    try:
        await _subscribed(service)
        (link,) = rh._LINKS.values()

        async def throttled(_msg: dict) -> None:
            raise rh._Throttled(429, 300.0)

        link._answer_server = throttled
        await link._dispatch({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"})
        # The session ends and the reconnect waits the server's 300 s.
        await async_wait_until(lambda: not link._live.is_set())
        assert link._retry_floor >= 300.0 or link._kick.is_set()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_session_ended_on_an_answer_takes_the_link_out_of_service(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    await service.start()
    try:
        await _subscribed(service)
        (link,) = rh._LINKS.values()
        assert URI in link._upstream

        async def ended(_msg: dict) -> None:
            raise rh._SessionEnded()  # the server expired the session meanwhile

        link._answer_server = ended
        # It leaves the dispatch: the stream that carried the ping reads no further.
        with pytest.raises(rh._SessionEnded):
            await link._dispatch({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"})
        assert not link._live.is_set() and not link._upstream  # nothing confirmed holds
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))  # with a gap
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_server_s_retry_after_outlives_the_link_that_heard_it(
    tmp_path, server, monkeypatch
):
    from kiro_crew.mcp_gateway import resource_holder_net as net

    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    service._ready_timeout = 1.0  # flake-ok: the throttled start never gets ready
    await service.start()
    try:
        server.throttle = (429, "300")  # the first initialize is throttled
        with pytest.raises(SubscribeRefused):
            await _subscribed(service)
        await async_wait_until(lambda: not rh._LINKS)  # its holder closed, its link gone
        (key,) = net._RETRY_UNTIL  # this link's own key
        assert rh.retry_after_left(key) > 200
        seen = len(server.auths)
        server.throttle = None
        asked: list[float] = []
        real = rh.retry_after_left

        def recorded(link_key: str) -> float:
            left = real(link_key)
            if link_key == key:
                asked.append(left)
            return left

        monkeypatch.setattr(rh, "retry_after_left", recorded)
        retry = asyncio.ensure_future(_subscribed(service))
        # The replacement link has checked the deadline and is waiting it out.
        await async_wait_until(lambda: bool(asked))
        assert asked[0] > 200 and len(server.auths) == seen
        retry.cancel()
        await asyncio.gather(retry, return_exceptions=True)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_reconnect_waits_out_the_retry_after_its_own_delete_heard(
    tmp_path, server, monkeypatch
):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        starts = server.calls.count("initialize")
        asked: list[float] = []
        real = rh.retry_after_left

        def recorded(link_key: str) -> float:
            left = real(link_key)
            if left > 100:
                asked.append(left)
            return left

        monkeypatch.setattr(rh, "retry_after_left", recorded)
        server.delete_throttle = (503, "120")
        server.end_session()  # a live session ends; its teardown's DELETE is throttled
        # The same link checks that wait before it connects again.
        await async_wait_until(lambda: bool(asked))
        assert "DELETE" in server.calls
        assert server.calls.count("initialize") == starts
    finally:
        server.delete_throttle = None
        await service.close()


@pytest.mark.asyncio
async def test_a_sign_in_the_server_rejects_pauses_sign_in_required(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    await service.start()
    try:
        await _subscribed(service)
        server.bearer = "revoked-elsewhere"
        server.end_session()
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI))
        # The pause is published before the link leaves the registry: wait for both.
        await async_wait_until(lambda: not rh._LINKS)
        assert "did not accept its sign-in" in sink.of(EVENT_PAUSED, URI)[0].reason
        assert "tok-1" not in sink.of(EVENT_PAUSED, URI)[0].reason
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry, vault_token, remote_enabled, code",
    [
        ({"url": "URL"}, "tok-1", False, REFUSED_REMOTE_DISABLED),
        ({"url": "URL", "type": "sse"}, "tok-1", True, REFUSED_TRANSPORT_UNSUPPORTED),
        ({"url": "URL", "headers": {"X-Key": "v"}}, "tok-1", True, REFUSED_TRANSPORT_UNSUPPORTED),
        ({"url": "http://example.com/mcp"}, "tok-1", True, REFUSED_TRANSPORT_UNSUPPORTED),
        ({"url": "URL"}, None, True, REFUSED_NOT_SIGNED_IN),
    ],
)
async def test_refusals_for_a_url_entry(tmp_path, server, entry, vault_token, remote_enabled, code):
    entry = {k: (server.url if v == "URL" else v) for k, v in entry.items()}
    sink, vault = RecordingSink(), _Vault()
    vault.token = vault_token
    service = _service(tmp_path, sink, vault, entry, remote_enabled=remote_enabled)
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == code
        assert server.calls == []
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_close_cancelled_part_way_still_closes_every_holder(tmp_path):
    import asyncio

    service = _service(tmp_path, RecordingSink(), _Vault(), None)
    await service.start()
    gate, inside, closed = asyncio.Event(), asyncio.Event(), []

    class _Holder:
        def __init__(self, name: str) -> None:
            self.name = name

        async def close(self) -> None:
            if self.name == "first":
                inside.set()
                await gate.wait()  # an upstream unsubscribe still on its way
            closed.append(self.name)

    service._holders = {("s", "a"): _Holder("first"), ("s", "b"): _Holder("second")}
    first = asyncio.ensure_future(service.close())
    await asyncio.wait_for(inside.wait(), 30)  # hang ceiling only
    first.cancel()  # a broker stop during a handoff
    await asyncio.gather(first, return_exceptions=True)
    gate.set()
    await service.close()  # the stop path's retry waits for the same close
    assert closed == ["first", "second"]


@pytest.mark.asyncio
async def test_with_no_broker_a_stored_stdio_record_waits_and_takes_no_pin(tmp_path, server):
    from kiro_crew.mcp_gateway import resource_subscriptions as rs

    store = ResourceSubscriptionStore(tmp_path / "store" / "subscriptions.json")
    stdio = HolderRecord(
        session_key=OTHER,
        channel_id="",
        server="local-docs",
        register={"server": "local-docs"},
        initialize={"protocolVersion": "2025-06-18"},
        uris=["file:///notes.md"],
    )
    store.put(stdio)
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    service._remote_only = True  # started with no broker
    service._settings = lambda: McpResourceSubscriptionsConfig(
        enabled=True, remote_enabled=True, max_pinned_backends=1
    )
    await service.start()
    try:
        (record,) = service.records(OTHER)
        assert record.dormant_reason == rs._NO_BROKER
        assert service.pinned_backends() == set()
        # The one pin is free for a reachable remote server.
        await _subscribed(service)
        assert service.records(SESSION)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_restart_restores_the_remote_holder_with_one_gap(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    sink2 = RecordingSink()
    service2 = _service(tmp_path, sink2, vault, {"url": server.url})
    await service2.start()
    try:
        await async_wait_until(lambda: sink2.of(EVENT_MAY_HAVE_CHANGED, URI))
        await async_wait_until(lambda: server.stream_count() == 1)
        server.push(URI)
        await async_wait_until(lambda: sink2.of(EVENT_UPDATED, URI))
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_server_requests_are_declined_and_oversize_events_skipped(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        server.send({"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create", "params": {}})
        server.send({"jsonrpc": "2.0", "id": "srv-2", "method": "ping"})
        await async_wait_until(lambda: len(server.client_answers) == 2)
        by_id = {a["id"]: a for a in server.client_answers}
        assert by_id["srv-1"]["error"]["code"] == -32601
        assert by_id["srv-2"]["result"] == {}
        big = {
            "jsonrpc": "2.0",
            "method": "notifications/resources/updated",
            "params": {"uri": URI, "pad": "x" * (rh.MAX_EVENT_BYTES + 1)},
        }
        server.send(big)
        # The skipped event is counted and its loss reaches the session as a gap.
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        assert [link.dropped_oversize for link in rh._LINKS.values()] == [1]
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
        assert len(sink.of(EVENT_UPDATED, URI)) == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_stored_remote_subscription_stays_down_while_the_switch_is_off(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)
    calls, auths = len(server.calls), len(server.auths)

    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url}, remote_enabled=False)
    await service2.start()
    try:
        assert service2.records(SESSION) and service2.holder(SESSION, SERVER) is None
        assert (len(server.calls), len(server.auths)) == (calls, auths)
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_stored_remote_subscription_its_session_no_longer_admits_stays_down(
    tmp_path, server
):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)
    calls = len(server.calls)

    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url}, still_admitted=False)
    await service2.start()
    try:
        assert service2.records(SESSION) and service2.holder(SESSION, SERVER) is None
        assert service2.pinned_backends() == set()
        assert len(server.calls) == calls
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_live_holder_refuses_a_uri_once_its_session_drops_the_server(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    entry: dict[str, Any] = {"url": server.url}
    service = _service(tmp_path, sink, vault, entry)
    await service.start()
    try:
        await _subscribed(service)
        entry["headers"] = {"X-Key": "v"}  # the session's entry changed shape
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service, uri=URI2)
        assert refused.value.code == "server_not_attached"
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_listen_stream_that_always_answers_404_backs_off(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        server.get_status = 404
        server.end_session()
        before = len(server.initialize_times)
        await async_wait_until(lambda: len(server.initialize_times) >= before + 4)
        times = server.initialize_times[before:]
        gaps = [later - earlier for earlier, later in zip(times, times[1:])]
        # Each retry waits at least the doubled backoff (0.05 s, 0.1 s, 0.2 s):
        # a lower bound a sleep always meets, never a tight loop.
        assert all(gap >= 0.05 * 2**i * 0.9 for i, gap in enumerate(gaps)), gaps
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["refused", "temporary"])
async def test_an_address_lookup_failing_on_reconnect_retries_instead_of_pausing(
    tmp_path, server, failure
):
    from kiro_crew.link_unfurl import UnfurlRejected

    sink, vault = RecordingSink(), _Vault()
    failing = {"on": False, "refused": 0}

    async def connector(_url: str) -> Any:
        if failing["on"]:
            failing["refused"] += 1
            if failure == "temporary":
                raise rh.AddressLookupUnavailable("files.example")
            raise UnfurlRejected("blocked_url")
        return aiohttp.TCPConnector

    service = _service(tmp_path, sink, vault, {"url": server.url})
    service._remote_connector = connector
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        failing["on"] = True
        server.end_session()
        # Two refused lookups in a row: the link retried after the first.
        await async_wait_until(lambda: failing["refused"] >= 2)
        assert not sink.of(EVENT_PAUSED)
        failing["on"] = False
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        assert not sink.of(EVENT_PAUSED)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_turning_the_switch_off_refuses_a_new_uri_on_a_live_holder(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    service = _service(tmp_path, sink, vault, {"url": server.url})
    service._settings = lambda: settings
    await service.start()
    try:
        await _subscribed(service)
        settings.remote_enabled = False
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service, uri=URI2)
        assert refused.value.code == REFUSED_REMOTE_DISABLED
        assert ("resources/subscribe", URI2) not in server.subscriptions
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_redirect_on_a_live_link_is_a_refusal_not_a_crash(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        server.redirect_to = server.url.replace("/mcp", "/elsewhere")
        with pytest.raises(SubscribeRefused):
            await _subscribed(service, uri=URI2)
        assert URI2 not in service.records(SESSION)[0].uris
        assert server.redirect_hits == 0
    finally:
        await service.close()


class _Provider:
    """An edition's sign-in for one endpoint, served through the PlatformContext seam."""

    def __init__(self, monkeypatch, url: str, tokens: list[Any]) -> None:
        from kiro_crew.mcp_gateway import remote_sign_in

        self.url = url
        self.tokens = list(tokens)
        self.mints = 0

        async def mint():
            self.mints += 1
            token = self.tokens.pop(0) if self.tokens else None
            if isinstance(token, BaseException):
                raise token
            return remote_sign_in.Minted(token) if isinstance(token, str) else token

        provider = remote_sign_in.SignInProvider("files-test", mint)
        key = remote_sign_in.url_key(url)
        monkeypatch.setattr(
            remote_sign_in,
            "provider_for",
            lambda u: provider if remote_sign_in.url_key(u) == key else None,
        )


@pytest.mark.asyncio
async def test_a_url_no_provider_serves_is_refused_not_signed_in(tmp_path, server):
    # The public default: no edition provider, and the engine's own grant is never read.
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == REFUSED_NOT_SIGNED_IN
        assert server.calls == []
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_the_provider_bearer_is_presented_and_refreshed_once_after_a_401(
    tmp_path, server, monkeypatch
):
    # The subscribe's own check and the link it opens share one reader: tok-1 once.
    provider = _Provider(monkeypatch, server.url, ["tok-1", "tok-2", "tok-3"])
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    service._remote_tokens = rh.provider_token_reader
    await service.start()
    try:
        server.bearer = "tok-2"  # the first bearer is refused; one fresh mint is accepted
        await _subscribed(service)
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
        assert "Bearer tok-2" in server.auths
        # Refused again on the fresh one: it pauses rather than minting forever.
        server.bearer = "revoked"
        server.end_session()
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI))
        await async_wait_until(lambda: not rh._LINKS)
        assert provider.mints == 3  # tok-3 was the one fresh retry; no fourth mint
        assert "tok-" not in sink.of(EVENT_PAUSED, URI)[0].reason
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_the_provider_reader_caches_renews_and_backs_off(monkeypatch):
    from kiro_crew.mcp_gateway import remote_sign_in

    url = "https://files.example/mcp"
    expired = remote_sign_in.Minted("tok-old", expires_at_ms=1)
    provider = _Provider(monkeypatch, url, [expired, "tok-1", "tok-2", OSError("down"), None])
    reader = rh.ProviderTokenReader(url)
    first = await reader()  # expired on arrival: renewed on the next read
    assert first is not None and first.access_token == "tok-old"
    renewed = await reader()
    assert renewed is not None and renewed.access_token == "tok-1"
    assert (await reader()) is renewed and provider.mints == 2  # cached
    reader.refused(renewed.revision)
    fresh = await reader()
    assert fresh is not None and fresh.access_token == "tok-2"
    assert fresh.revision != renewed.revision
    reader.refused(fresh.revision)
    with pytest.raises(rh.SignInInProgress):  # a mint that fails is never "no sign-in"
        await reader()
    assert await reader() is None  # the provider has no sign-in now
    assert await rh.ProviderTokenReader("https://files.example/MCP")() is None  # not its endpoint

    def broken(_url):
        raise OSError("edition provider store unreadable")

    monkeypatch.setattr(remote_sign_in, "provider_for", broken)
    with pytest.raises(rh.SignInInProgress):  # a failed lookup is not "no provider"
        await rh.ProviderTokenReader(url)()


@pytest.mark.asyncio
async def test_an_answer_under_another_id_confirms_nothing(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        server.stale_answer_uris.add(URI2)
        with pytest.raises(SubscribeRefused):
            await _subscribed(service, uri=URI2)
        assert URI2 not in service._holders[(SESSION, SERVER)].uris
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_teardown_cancelled_during_its_delete_still_closes_its_clients(
    tmp_path, server, monkeypatch
):
    closed: list[int] = []
    real_close = aiohttp.ClientSession.close

    async def recording_close(self: aiohttp.ClientSession) -> None:
        closed.append(id(self))
        await real_close(self)

    monkeypatch.setattr(aiohttp.ClientSession, "close", recording_close)
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=30.0)
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        server.hold_delete = asyncio.Event()
        before = len(closed)
        kick = next(iter(rh._LINKS.values()))._kick
        kick.set()  # the session ends; its teardown DELETE waits on the server
        await async_wait_until(lambda: "DELETE" in server.calls)
        await service.unsubscribe(SESSION, SERVER, URI)  # the last holder: the link closes
        # Both of the session's clients (requests and the listen stream) were closed.
        assert len(closed) - before >= 2
    finally:
        if server.hold_delete is not None:
            server.hold_delete.set()
        await service.close()


@pytest.mark.asyncio
async def test_restore_admits_only_what_the_live_lookup_admits_now():
    from kiro_crew.mcp_gateway import resource_subscriptions_retire as retire

    record = HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={},
        initialize={},
        uris=[URI],
        transport="http",
        url="https://files.example/mcp",
        agent="agent-a",
    )
    asked: list[tuple[str, str]] = []

    def lookup(entry: Optional[RemoteEntry]) -> Any:
        async def remote_entry(session_key: str, server: str) -> Optional[RemoteEntry]:
            asked.append((session_key, server))
            return entry

        return remote_entry

    same = RemoteEntry(url=record.url, agent="agent-a", work_dir="")
    assert (await retire._remote_still_admitted(record, remote_entry=lookup(same))) is True
    assert asked == [(SESSION, SERVER)]
    # The live lookup reads the session's own provider: no provider yet, another
    # agent or a non-KAS backend (no entry), or another url all leave it dormant.
    assert (await retire._remote_still_admitted(record, remote_entry=lookup(None))) is not True
    moved = RemoteEntry(url="https://other.example/mcp", agent="agent-a", work_dir="")
    assert (await retire._remote_still_admitted(record, remote_entry=lookup(moved))) is not True
    unsupported = RemoteEntry(url=record.url, unsupported="headers", agent="agent-a")
    assert (
        await retire._remote_still_admitted(record, remote_entry=lookup(unsupported))
    ) is not True
    denied = RemoteEntry(url=record.url, agent="agent-a", tools_denied=True)
    # The entry is there: the record says why, not that the server is gone.
    why = await retire._remote_still_admitted(record, remote_entry=lookup(denied))
    assert isinstance(why, str) and "tools switched off" in why
    assert (await retire._remote_still_admitted(record)) is not True


@pytest.mark.asyncio
async def test_restore_reads_an_idle_session_s_entry_from_its_admitted_identity(monkeypatch):
    from kiro_crew.mcp_gateway import resource_subscriptions_retire as retire

    record = HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={},
        initialize={},
        uris=[URI],
        transport="http",
        url="https://files.example/mcp",
        agent="agent-a",
        work_dir="/checkout",
        backend="kas",
    )
    assert HolderRecord.from_json(record.to_json()).backend == "kas"  # stored

    async def idle(_session_key: str, _server: str) -> Optional[RemoteEntry]:
        raise rh.SessionNotLive(SESSION)  # an open chat whose runtime was evicted

    read: list[tuple] = []
    answer: dict[str, Optional[RemoteEntry]] = {
        "entry": RemoteEntry(url=record.url, agent="agent-a", work_dir="/checkout")
    }

    def stored(*args):
        read.append(args)
        return answer["entry"]

    monkeypatch.setattr(rh, "stored_entry", stored)
    assert (await retire._remote_still_admitted(record, remote_entry=idle)) is True
    assert read == [("agent-a", SERVER, "/checkout", SESSION, "kas")]
    answer["entry"] = RemoteEntry(url=record.url, agent="agent-a", tools_denied=True)
    assert (await retire._remote_still_admitted(record, remote_entry=idle)) is not True


@pytest.mark.asyncio
async def test_a_dormant_record_resumes_once_its_session_admits_it(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    # At boot the session has no provider yet, so the lookup cannot admit it.
    sink2 = RecordingSink()
    service2 = _service(tmp_path, sink2, vault, {"url": server.url}, still_admitted=False)
    await service2.start()
    try:
        assert service2.records(SESSION)[0].dormant_reason
        assert await service2.revive_dormant() == 0
        service2._remote_still_admitted = _admits(True)  # the provider is up now
        assert await service2.revive_dormant() == 1
        assert not service2.records(SESSION)[0].dormant_reason
        await async_wait_until(lambda: server.stream_count() == 1)
        await async_wait_until(lambda: sink2.of(EVENT_MAY_HAVE_CHANGED, URI))
        server.push(URI)
        await async_wait_until(lambda: sink2.of(EVENT_UPDATED, URI))
        assert await service2.revive_dormant() == 0
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_holder_attaching_while_reconnect_cleans_up_is_subscribed(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service, uri=URI)
    await _subscribed(service, uri=URI2)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    subscribed, unsubscribed = asyncio.Event(), asyncio.Event()
    server.hold_subscribe[URI2] = subscribed
    server.hold_unsubscribe[URI2] = unsubscribed
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url})
    await service2.start()
    try:
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/subscribe", URI2)) == 2
        )
        holder = service2._holders[(SESSION, SERVER)]
        link = holder._link
        assert link is not None and not link.is_live
        # URI2's answer is held and its ref goes; reconnect then takes it back,
        # and while that unsubscribe is held a new ref arrives, all before live.
        await holder.unsubscribe(URI2)
        subscribed.set()
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/unsubscribe", URI2)) == 1
        )
        assert not link.is_live
        link._refs.setdefault("kirofiles://artifact/art_3/comments", set()).add(holder)
        unsubscribed.set()
        await async_wait_until(lambda: link.is_live)
        assert link._upstream == set(link._refs)
        assert (
            "resources/subscribe",
            "kirofiles://artifact/art_3/comments",
        ) in server.subscriptions
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_confirmed_uri_removed_before_the_link_is_live_is_taken_back(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service, uri=URI)
    await _subscribed(service, uri=URI2)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    held = asyncio.Event()
    server.hold_subscribe[URI2] = held
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url})
    await service2.start()
    try:
        # URI is confirmed; URI2's answer is held. URI's last ref goes now.
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/subscribe", URI2)) == 2
        )
        holder = service2._holders[(SESSION, SERVER)]
        assert not holder.is_live
        await holder.unsubscribe(URI)
        held.set()
        await async_wait_until(lambda: server.stream_count() == 1)
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/unsubscribe", URI)) == 1
        )
        assert URI not in server.sessions[server.live_sessions[0]].subscribed
    finally:
        await service2.close()


@pytest.mark.parametrize("backend, refused", [("kas", False), ("claude", False)])
def test_any_engine_s_session_can_use_a_provider_sign_in(monkeypatch, backend, refused):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway import resource_holder_stored as rh_stored

    seen: list[tuple[str, str, str]] = []

    def fake_stored_entry(agent, server, work_dir, session_key="", engine=""):
        seen.append((agent, server, work_dir))
        assert engine == backend  # the session's engine picks the spec it is read from
        return RemoteEntry(url="https://files.example/mcp", agent=agent, work_dir=work_dir)

    monkeypatch.setattr(rh_stored, "stored_entry", fake_stored_entry)
    inner = SimpleNamespace(
        _session_agent="worker", cwd="/session/checkout", _work_dir="/runtime", backend=backend
    )
    entry = rh.entry_for_provider(SimpleNamespace(client=inner), SERVER, SESSION)
    assert entry is not None and bool(entry.unsupported) is refused
    # The session's own checkout, not the shared runtime's.
    assert seen == [("worker", SERVER, "/session/checkout")]


@pytest.mark.parametrize(
    "disabled, global_disabled, extra, denied",
    [
        (["read_doc"], [], {}, True),
        ([], ["read_doc"], {}, True),
        ([], [], {"excludedTools": [f"@{SERVER}/delete"]}, True),
        ([], [], {"excludedTools": ["fs_write"]}, False),
        ([], [], {}, False),
    ],
)
def test_a_switched_off_tool_marks_the_stored_entry_denied(
    monkeypatch, disabled, global_disabled, extra, denied
):
    from kiro_crew.acp import session_mcp

    url = "https://files.example/mcp"
    # The effective spec the session's array is built from carries the switch-off.
    spec = {"mcpServers": {SERVER: {"url": url, "disabledTools": disabled}}, **extra}
    monkeypatch.setattr(
        session_mcp, "_session_spec_and_snapshot_for", lambda *_a, **_k: (spec, None)
    )
    # A same-named checkout spec without it must not answer for the session.
    monkeypatch.setattr(
        session_mcp, "_agent_spec_for", lambda *_a, **_k: {"mcpServers": {SERVER: {"url": url}}}
    )
    monkeypatch.setattr(
        session_mcp,
        "_global_settings",
        lambda **_k: {"mcpServers": {SERVER: {"disabledTools": global_disabled}}},
    )
    monkeypatch.setattr(
        session_mcp,
        "session_mcp_servers",
        lambda agent, work_dir=None, spec=None: [{"name": SERVER, "url": url}],
    )
    monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *_a, **_k: False)
    entry = rh.stored_entry("kirocrew-worker", SERVER, "/checkout")
    assert entry is not None and entry.tools_denied is denied


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", [(), ("files-sign-in",)])
async def test_a_server_with_tools_switched_off_is_refused_denied(tmp_path, server, helper):
    # RFC mcp-events §7, for either sign-in source: no subscription, nothing sent.
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})

    async def denied_entry(_session_key: str, name: str) -> Optional[RemoteEntry]:
        return RemoteEntry(url=server.url, helper=helper, tools_denied=True)

    service._remote_entry = denied_entry
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service)
        assert refused.value.code == REFUSED_DENIED
        assert server.calls == [] and not service.records(SESSION)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_tools_switched_off_after_a_subscribe_refuse_the_next_one_denied(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    denied = False

    async def entry(_session_key: str, name: str) -> Optional[RemoteEntry]:
        return RemoteEntry(url=server.url, tools_denied=denied)

    service._remote_entry = entry
    await service.start()
    try:
        await _subscribed(service)
        denied = True
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service, uri=URI2)
        assert refused.value.code == REFUSED_DENIED
        assert ("resources/subscribe", URI2) not in server.subscriptions
        # The saved pause names the switch-off, not a sign-in change.
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI))
        reason = sink.of(EVENT_PAUSED, URI)[0].reason
        assert "tools switched off" in reason and "sign-in" not in reason
    finally:
        await service.close()


def test_a_kas_session_reads_the_server_kas_launches_with(monkeypatch):
    from kiro_crew.acp import session_mcp
    from kiro_crew.acp.harness import kas
    from kiro_crew.acp.kas_agents import KasAgentTranslationError

    url = "https://files.example/mcp"
    launched = {"mcpServers": {SERVER: {"url": url, "disabledTools": ["read_doc"]}}}
    calls: list[str] = []

    def projected(_agents_dir, agent, _work_dir):
        calls.append(agent)
        if agent == "unreadable":
            raise KasAgentTranslationError("bad spec")
        return launched, _agents_dir

    # The agent file names no such server; KAS adds it at launch (a default server).
    monkeypatch.setattr(session_mcp, "_session_spec_and_snapshot_for", lambda *_a, **_k: ({}, None))
    monkeypatch.setattr(kas, "resolve_projected_spec", projected)
    monkeypatch.setattr(session_mcp, "_global_settings", lambda **_k: {})
    monkeypatch.setattr(
        session_mcp,
        "session_mcp_servers",
        lambda agent, work_dir=None, spec=None: [
            {"name": n, "url": v["url"]} for n, v in ((spec or {}).get("mcpServers") or {}).items()
        ],
    )
    monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *_a, **_k: False)
    assert rh.stored_entry("custom", SERVER, "/checkout") is None
    entry = rh.stored_entry("custom", SERVER, "/checkout", "", "kas")
    assert entry is not None and entry.url == url and entry.tools_denied
    assert rh.stored_entry("unreadable", SERVER, "/checkout", "", "kas") is None
    assert calls == ["custom", "unreadable"]


def test_a_server_muted_in_the_crew_store_has_no_remote_entry(monkeypatch):
    from kiro_crew import mcp_cleanup
    from kiro_crew.acp import session_mcp

    url = "https://files.example/mcp"
    spec = {"mcpServers": {SERVER: {"url": url}}}  # an installer's spec: no mute stamped
    monkeypatch.setattr(
        session_mcp, "_session_spec_and_snapshot_for", lambda *_a, **_k: (spec, None)
    )
    monkeypatch.setattr(session_mcp, "_global_settings", lambda **_k: {})
    monkeypatch.setattr(
        session_mcp,
        "session_mcp_servers",
        lambda agent, work_dir=None, spec=None: [{"name": SERVER, "url": url}],
    )
    monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *_a, **_k: False)
    muted: set[str] = set()
    asked: list[tuple[str, Any]] = []

    def store_mute(name, entry=None, **_kw):
        asked.append((name, entry))
        return name in muted

    monkeypatch.setattr(mcp_cleanup, "mcp_server_muted_in_any_store", store_mute)
    assert rh.stored_entry("worker", SERVER, "/checkout") is not None
    muted.add(SERVER)  # switched off whole in the Crew store
    assert rh.stored_entry("worker", SERVER, "/checkout") is None
    assert asked[-1] == (SERVER, spec["mcpServers"][SERVER])


def test_a_spec_that_fails_verification_is_no_remote_entry(monkeypatch):
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.agent_sdk import remote_mcp_grant

    def stale(*_args, **_kwargs):
        raise DerivedSpecStale("the derived spec shadows kirocrew-worker")

    monkeypatch.setattr(remote_mcp_grant, "session_remote_element", stale)
    # No authority to connect remotely: the caller goes on to the daemon's check.
    assert rh.stored_entry("kirocrew-worker", SERVER, "/checkout", SESSION) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks",
    [
        [b'data: {"a": 1}\r\r'],
        [b'data: {"a": 1}\r\n\r\n'],
        [b'data: {"a": 1}\r', b"\n\r", b"\n"],
        [b'data: {"a": 1}\n\n'],
    ],
)
async def test_every_sse_line_ending_yields_the_event(chunks):
    class _Content:
        async def iter_any(self):
            for chunk in chunks:
                yield chunk

    got = [msg async for msg in rh._sse_messages(_Content())]
    assert got == [{"a": 1}]


@pytest.mark.asyncio
async def test_each_oversize_event_is_reported_once():
    big = rh.MAX_EVENT_BYTES + 1
    line = b"data: " + b"x" * big
    # One overlong line across chunks, one event over the cap in many lines, one kept.
    chunks = [line[: big // 2], line[big // 2 :] + b"\n\n"]
    chunks += [b"data: " + b"y" * (big // 3) + b"\n"] * 4 + [b"\n", b'data: {"a": 1}\n\n']

    class _Content:
        async def iter_any(self):
            for chunk in chunks:
                yield chunk

    lost: list[int] = []
    got = [msg async for msg in rh._sse_messages(_Content(), lambda: lost.append(1))]
    assert got == [{"a": 1}] and len(lost) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [b"\n", b"\r\n", b"\r"])
async def test_an_overlong_line_ended_in_the_next_chunk_keeps_its_event_dropped(end):
    # The overlong line is cleared unterminated; its terminator opens the next chunk.
    chunks = [b"data: " + b"x" * (rh.MAX_EVENT_BYTES + 10)]
    chunks += [end + b'data: {"rest": 1}\n\n', b'data: {"a": 1}\n\n']

    class _Content:
        async def iter_any(self):
            for chunk in chunks:
                yield chunk

    lost: list[int] = []
    got = [msg async for msg in rh._sse_messages(_Content(), lambda: lost.append(1))]
    assert got == [{"a": 1}] and len(lost) == 1


@pytest.mark.asyncio
async def test_a_lone_cr_ends_an_event_without_waiting_for_more_bytes():
    import asyncio

    idle = asyncio.Event()

    class _Content:
        async def iter_any(self):
            yield b'data: {"a": 1}\r\r'
            await idle.wait()  # the stream then goes quiet

    stream = rh._sse_messages(_Content())
    # A hang ceiling only: the event is yielded at once when the CR ends it.
    assert await asyncio.wait_for(stream.__anext__(), 30) == {"a": 1}
    idle.set()
    await stream.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", [True, "batch-after"])
async def test_an_update_ahead_of_the_subscribe_answer_is_reported(tmp_path, server, shape):
    server.update_before_subscribe_answer = shape
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
        assert len(sink.of(EVENT_UPDATED, URI)) == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_an_oversize_event_ahead_of_the_subscribe_answer_wakes_that_uri(tmp_path, server):
    import asyncio

    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        held = asyncio.Event()
        server.hold_subscribe[URI2] = held
        pending = asyncio.ensure_future(_subscribed(service, uri=URI2))
        await async_wait_until(lambda: ("resources/subscribe", URI2) in server.subscriptions)
        big = {
            "jsonrpc": "2.0",
            "method": "notifications/resources/updated",
            "params": {"uri": URI2, "pad": "x" * (rh.MAX_EVENT_BYTES + 1)},
        }
        server.send(big)
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        held.set()
        await pending
        # A gap, not a confirmed update: the skipped event's URI is unknown.
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI2))
        assert not sink.of(EVENT_UPDATED, URI2)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_many_short_lines_are_each_scanned_once(monkeypatch):
    from kiro_crew.mcp_gateway import resource_holder_sse as sse

    real, scanned = sse._LINE_END, [0]

    class _Counting:
        def search(self, buf, pos):
            found = real.search(buf, pos)
            scanned[0] += (found.end() if found else len(buf)) - pos
            return found

    monkeypatch.setattr(sse, "_LINE_END", _Counting())
    body = b"\n" * 200_000 + b'data: {"a": 1}\n\n'

    class _Content:
        async def iter_any(self):
            yield body

    assert [m async for m in rh._sse_messages(_Content())] == [{"a": 1}]
    assert scanned[0] <= 2 * len(body)  # linear: no byte rescanned per line


@pytest.mark.asyncio
async def test_an_event_nested_too_deep_is_skipped_not_raised():
    deep = b"[" * 100_000 + b"]" * 100_000  # under the byte cap, past the decoder's depth

    class _Content:
        async def iter_any(self):
            yield b"data: " + deep + b'\n\ndata: {"a": 1}\n\n'

    assert [m async for m in rh._sse_messages(_Content())] == [{"a": 1}]


@pytest.mark.asyncio
async def test_a_batch_event_yields_each_message():
    class _Content:
        async def iter_any(self):
            yield b'data: [{"a": 1}, {"b": 2}, 3]\n\n'

    assert [m async for m in rh._sse_messages(_Content())] == [{"a": 1}, {"b": 2}]


@pytest.mark.asyncio
async def test_a_sign_in_gone_mid_session_sends_no_bearer_on_the_way_out(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    await service.start()
    try:
        await _subscribed(service)
        vault.token = None  # the next ping's re-read finds nothing to present
        await async_wait_until(lambda: sink.of(EVENT_PAUSED, URI))
        await async_wait_until(lambda: not rh._LINKS)
        assert "DELETE" not in server.calls
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks", [[b'\xef\xbb\xbfdata: {"a": 1}\n\n'], [b"\xef", b'\xbb\xbfdata: {"a": 1}\n\n']]
)
async def test_a_leading_byte_order_mark_is_not_data(chunks):
    class _Content:
        async def iter_any(self):
            for chunk in chunks:
                yield chunk

    assert [m async for m in rh._sse_messages(_Content())] == [{"a": 1}]


def test_the_event_stream_media_type_is_case_insensitive():
    assert rh._is_event_stream({"Content-Type": "Text/Event-Stream; charset=utf-8"})
    assert not rh._is_event_stream({"Content-Type": "application/json"})


@pytest.mark.asyncio
async def test_a_host_case_change_keeps_the_endpoint_for_restore():
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway import remote_sign_in
    from kiro_crew.mcp_gateway import resource_subscriptions_retire as retire

    assert remote_sign_in.same_endpoint("https://Files.Example/mcp", "HTTPS://files.example/mcp")
    path_case = ("https://files.example/MCP", "https://files.example/mcp")
    assert not remote_sign_in.same_endpoint(*path_case)
    record = SimpleNamespace(
        session_key=SESSION,
        server=SERVER,
        agent="worker",
        url="https://Files.Example/mcp",
        sign_in="",
    )
    found = {"entry": RemoteEntry(url="https://files.example/mcp", agent="worker")}

    async def lookup(_session, _server):
        return found["entry"]

    assert (await retire._remote_still_admitted(record, remote_entry=lookup)) is True
    # The same url with another sign-in (here a helper the record was not made with).
    found["entry"] = RemoteEntry(url="https://files.example/mcp", agent="worker", helper=("tok",))
    assert (await retire._remote_still_admitted(record, remote_entry=lookup)) is not True


def test_the_listen_stream_socket_gets_tcp_keepalive():
    import socket
    from types import SimpleNamespace

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        transport = SimpleNamespace(get_extra_info=lambda name: sock if name == "socket" else None)
        resp = SimpleNamespace(connection=SimpleNamespace(transport=transport))
        assert rh._keep_alive(resp)
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        if hasattr(socket, "TCP_KEEPIDLE"):
            idle = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE)
            assert idle == rh.LISTEN_KEEPALIVE_IDLE_SECS
    assert not rh._keep_alive(SimpleNamespace(connection=None))


@pytest.mark.asyncio
async def test_a_sign_in_in_progress_mid_session_reconnects_instead_of_pausing(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    held = {"on": False, "reads": 0}
    reader = vault.reader

    def tokens(url: str) -> Any:
        read = reader(url)

        async def maybe_held():
            if held["on"]:
                held["reads"] += 1
                raise rh.SignInInProgress("held")
            return await read()

        return maybe_held

    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    service._remote_tokens = tokens
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        held["on"] = True
        await async_wait_until(lambda: held["reads"] >= 2)
        assert not sink.of(EVENT_PAUSED)
        held["on"] = False
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        assert not sink.of(EVENT_PAUSED)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_dormant_remote_subscription_is_listed_paused(tmp_path, server):
    from kiro_crew.dashboard.handlers.resource_subscriptions import rows_for

    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()

    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url}, still_admitted=False)
    await service2.start()
    try:
        rows = rows_for(service2.records(SESSION), service2.wakes_per_day)
        assert [r["state"] for r in rows] == ["paused"]
        assert "subscribe again" in rows[0]["reason"]
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_server_moved_to_another_url_starts_with_only_the_new_uri(tmp_path, server):
    from kiro_crew.mcp_gateway.resource_subscriptions import REFUSED_SERVER_NOT_ATTACHED

    other = await FakeStreamableHttpServer().start()
    try:
        sink, vault = RecordingSink(), _Vault()
        service = _service(tmp_path, sink, vault, {"url": server.url})
        await service.start()
        await _subscribed(service)
        await service.close()

        service2 = _service(
            tmp_path, RecordingSink(), vault, {"url": other.url}, still_admitted=False
        )
        await service2.start()
        try:
            # The old server's URI is still saved: the move is refused, never dropping it.
            with pytest.raises(SubscribeRefused) as refused:
                await _subscribed(service2, uri=URI2)
            assert refused.value.code == REFUSED_SERVER_NOT_ATTACHED
            assert service2.records(SESSION)[0].uris == [URI]
            # What the record says to do is a way out the refusal allows.
            assert "unsubscribe these" in service2.records(SESSION)[0].dormant_reason
            assert other.subscriptions == []
            assert await service2.unsubscribe(SESSION, SERVER, URI)
            await _subscribed(service2, uri=URI2)
            assert other.subscriptions == [("resources/subscribe", URI2)]
            assert service2.records(SESSION)[0].uris == [URI2]
        finally:
            await service2.close()
    finally:
        await other.stop()


def test_an_unparsable_url_is_unsupported_not_a_crash():
    entry = classify_entry({"url": "https://[::1/mcp"})
    assert entry is not None and entry.unsupported


@pytest.mark.asyncio
async def test_a_dormant_subscription_admits_no_queued_wake(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url}, still_admitted=False)
    await service2.start()
    try:
        assert service2.paused(SESSION, SERVER, URI)
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_sign_in_starting_during_401_recovery_backs_off_and_resumes(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    state = {"held": False, "reads": 0}
    reader = vault.reader

    def tokens(url: str) -> Any:
        read = reader(url)

        async def maybe_held():
            if state["held"]:
                state["reads"] += 1
                raise rh.SignInInProgress("held")
            return await read()

        return maybe_held

    service = _service(tmp_path, sink, vault, {"url": server.url}, ping=0.1)
    service._remote_tokens = tokens
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        state["held"] = True
        server.bearer = "tok-2"  # the current bearer is refused: 401 on the next ping
        await async_wait_until(lambda: state["reads"] >= 2)
        assert not sink.of(EVENT_PAUSED)
        vault.rotate("tok-2")
        state["held"] = False
        await async_wait_until(lambda: sink.of(EVENT_MAY_HAVE_CHANGED, URI))
        assert not sink.of(EVENT_PAUSED)
    finally:
        await service.close()


def test_retry_after_reads_seconds_and_an_http_date():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    assert rh._retry_after("30") == 30.0
    soon = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=120), usegmt=True)
    assert 100 < rh._retry_after(soon) <= 120
    past = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=60), usegmt=True)
    assert rh._retry_after(past) == 0.0
    far = format_datetime(datetime.now(timezone.utc) + timedelta(days=1), usegmt=True)
    assert rh._retry_after(far) == rh.CAPACITY_RETRY_MAX_SECS
    assert rh._retry_after("soon") == 0.0 and rh._retry_after(None) == 0.0


@pytest.mark.asyncio
async def test_a_refused_cleanup_unsubscribe_starts_a_new_session(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service, uri=URI)
    await _subscribed(service, uri=URI2)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    held = asyncio.Event()
    server.hold_subscribe[URI2] = held
    server.refuse_unsubscribe.add(URI2)
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url})
    await service2.start()
    try:
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/subscribe", URI2)) == 2
        )
        first = server.live_sessions[-1]
        holder = service2._holders[(SESSION, SERVER)]
        await holder.unsubscribe(URI2)
        held.set()
        # The cleanup unsubscribe is refused: that session ends, a new one holds URI only.
        await async_wait_until(lambda: first not in server.live_sessions)
        await async_wait_until(lambda: server.stream_count() == 1 and holder.is_live)
        live = server.live_sessions[-1]
        assert live != first
        assert server.sessions[live].subscribed == {URI}
    finally:
        await service2.close()


def test_the_link_key_keeps_path_case_and_folds_the_host():
    assert rh.link_key("https://Files.Example/MCP", "s") == rh.link_key(
        "https://files.example/MCP", "s"
    )
    assert rh.link_key("https://files.example/MCP", "s") != rh.link_key(
        "https://files.example/mcp", "s"
    )


def test_a_remote_record_round_trips_and_an_older_reader_skips_it():
    record = HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={},
        initialize={},
        uris=[URI],
        transport="http",
        url="https://files.example/mcp",
        sign_in="helper:0123456789abcdef",
    )
    raw = record.to_json()
    assert "register" not in raw and "initialize" not in raw
    again = HolderRecord.from_json(raw)
    assert again is not None and again.remote and again.url == record.url
    assert again.sign_in == record.sign_in
    assert HolderRecord.from_json({**raw, "sign_in": 3}) is None
    # What a build without §4.11 checks: dict register and initialize.
    assert not isinstance(raw.get("register"), dict)


@pytest.mark.asyncio
async def test_a_uri_removed_while_its_restore_subscribe_is_in_flight_is_taken_back(
    tmp_path, server
):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service, uri=URI)
    await _subscribed(service, uri=URI2)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    held = asyncio.Event()
    server.hold_subscribe[URI2] = held
    sink2 = RecordingSink()
    service2 = _service(tmp_path, sink2, vault, {"url": server.url})
    await service2.start()
    try:
        # URI2's subscribe has reached the server and its answer is held; its
        # last ref goes, on the holder itself, before the link is live.
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/subscribe", URI2)) == 2
        )
        holder = service2._holders[(SESSION, SERVER)]
        assert not holder.is_live
        await holder.unsubscribe(URI2)
        held.set()
        await async_wait_until(lambda: server.stream_count() == 1)
        # The first service's close ended its session and sent none; this one must.
        await async_wait_until(
            lambda: server.subscriptions.count(("resources/unsubscribe", URI2)) == 1
        )
        assert URI2 not in server.sessions[server.live_sessions[0]].subscribed
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_replica_affinity_cookie_rides_the_listen_stream(tmp_path, server):
    server.affinity_cookie = "replica-a"
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    try:
        await _subscribed(service)
        await async_wait_until(lambda: server.stream_count() == 1)
        assert server.calls.count("initialize") == 1
        server.push(URI)
        await async_wait_until(lambda: sink.of(EVENT_UPDATED, URI))
    finally:
        await service.close()


def test_a_crewmate_worker_reads_the_server_from_its_own_spec(monkeypatch):
    from kiro_crew.acp import session_mcp, session_mcp_crewmate
    from kiro_crew.agent_sdk.remote_mcp_grant import session_remote_element
    from kiro_crew.mate_worker import WorkerKitUnreadable

    remote = {"url": "https://files.example/mcp"}

    def worker_spec(agent, spec, key, **_kwargs):
        if key == "dashboard:w-gone":
            raise WorkerKitUnreadable("no execution record")
        return {"mcpServers": {SERVER: remote}}

    # The session's effective spec (a checkout's own server is not in it).
    monkeypatch.setattr(
        session_mcp, "_session_spec_and_snapshot_for", lambda agent, work_dir=None: ({}, None)
    )
    monkeypatch.setattr(
        session_mcp,
        "agent_spec_snapshot",
        lambda agent, work_dir=None: {"mcpServers": {SERVER: {"url": "https://checkout/mcp"}}},
    )
    monkeypatch.setattr(session_mcp_crewmate, "_crewmate_worker_spec", worker_spec)
    monkeypatch.setattr(
        session_mcp,
        "session_mcp_servers",
        lambda agent, work_dir=None, spec=None: [
            {"name": n, "url": v["url"]} for n, v in ((spec or {}).get("mcpServers") or {}).items()
        ],
    )
    assert session_remote_element("kirocrew-mate-worker", SERVER) is None
    element = session_remote_element("kirocrew-mate-worker", SERVER, session_key="dashboard:w-1")
    assert element is not None and element["url"] == remote["url"]
    # A worker whose Bot cannot be read gets no entry, as KAS refuses to start it.
    assert session_remote_element(SERVER, SERVER, session_key="dashboard:w-gone") is None
    # A stdio entry that also names a url is the gateway's local process: no remote entry.
    remote.update(type="stdio", command="files-mcp")
    assert (
        session_remote_element("kirocrew-mate-worker", SERVER, session_key="dashboard:w-1") is None
    )


@pytest.mark.asyncio
async def test_the_cookie_jar_keeps_a_bounded_amount():
    from http.cookies import SimpleCookie

    from yarl import URL as YURL

    jar = rh._bounded_cookie_jar(aiohttp)
    jar.update_cookies(SimpleCookie("route=replica-a"), YURL("https://files.example/mcp"))
    assert len(jar) == 1
    many = SimpleCookie()
    for i in range(rh.MAX_COOKIES + 1):
        many[f"c{i}"] = "v"
    jar.update_cookies(many, YURL("https://files.example/mcp"))
    # The cap holds, and the affinity cookie kept first is never the one dropped.
    assert len(jar) == rh.MAX_COOKIES
    assert any(m.key == "route" and m.value == "replica-a" for m in jar)
    jar.update_cookies({"big": "x" * rh.MAX_COOKIE_BYTES}, YURL("https://files.example/mcp"))
    assert len(jar) == rh.MAX_COOKIES and not any(m.key == "big" for m in jar)
    # Replacing a kept cookie is not an addition.
    jar.update_cookies({"route": "replica-b"}, YURL("https://files.example/mcp"))
    assert any(m.key == "route" and m.value == "replica-b" for m in jar)
    # A replacement past the byte budget is refused, and the accepted value stays.
    jar.update_cookies({"route": "y" * rh.MAX_COOKIE_BYTES}, YURL("https://files.example/mcp"))
    assert any(m.key == "route" and m.value == "replica-b" for m in jar)
    # One name on many paths is many cookies: still bounded.
    fresh = rh._bounded_cookie_jar(aiohttp)
    for i in range(rh.MAX_COOKIES * 2):
        pathed = SimpleCookie()
        pathed["same"] = "v"
        pathed["same"]["path"] = f"/p{i}"
        fresh.update_cookies(pathed, YURL("https://files.example/mcp"))
    assert len(fresh) == rh.MAX_COOKIES


@pytest.mark.asyncio
async def test_a_holder_whose_joined_uris_are_all_refused_keeps_no_pin(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service, SESSION, URI)
    await _subscribed(service, OTHER, URI2)
    await service.close()
    await async_wait_until(lambda: server.stream_count() == 0)

    admitted = {SESSION}

    async def admit(record: HolderRecord) -> bool:
        return record.session_key in admitted

    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url})
    service2._remote_still_admitted = admit
    await service2.start()
    try:
        await async_wait_until(lambda: server.stream_count() == 1)
        # OTHER resumes onto the live link, and its only URI is gone upstream.
        server.refuse_uris.add(URI2)
        admitted.add(OTHER)
        assert await service2.revive_dormant() == 1
        await async_wait_until(lambda: (OTHER, SERVER) not in service2._holders)
        other = next(r for r in service2.records(OTHER) if r.server == SERVER)
        assert URI2 in other.paused_uris
        assert (SESSION, SERVER) in service2._holders
    finally:
        await service2.close()
