"""The pane relay's per-capability bounds (RFC rfc-remote-crew-pane-relay, phase 1b).

A capability is a bearer secret in a URL, so a leaked one must not be a free proxy:
each carries a request rate and a count of open WebSockets, and the relay answers
``429`` past either. The bounds are checked against the real route over real
sockets; the bucket arithmetic is checked on its own.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer
from test_instance_pane_doc_relay import _doc_app, _doc_location
from test_instance_pane_relay_ws import _build_apps

from kiro_crew.dashboard import instance_pane_doc_relay as doc_mod
from kiro_crew.dashboard import instance_pane_relay as store_mod
from kiro_crew.dashboard import instance_pane_relay_route as route_mod
from kiro_crew.instances import ssh_tunnel_manager_peer as peer_mod
from kiro_crew.instances.ssh_tunnel_manager_peer import ProxyRequestError
from kiro_crew.testing.wait import async_wait_until

# A pane loads a few hundred assets at once, so a burst of 300 is allowed. These routes
# are driven past 400 to prove the bound exists without naming the module that holds it.
_MANY = 400
_PREFLIGHT = {"Origin": "null"}


def _freeze_refill_clock(monkeypatch) -> None:
    """Pin the bucket's own clock so no refill happens between requests.

    Where the bounds module does not exist yet there is no clock to pin, and the
    route tests then fail on what they assert, not on an import.
    """
    try:
        from kiro_crew.dashboard import instance_pane_bounds as bounds_mod
    except ImportError:
        return
    monkeypatch.setattr(bounds_mod, "time", SimpleNamespace(monotonic=lambda: 100.0))


def _unreachable(*_a, **_k):
    raise ProxyRequestError("proxy_unreachable", "no remote in this test", http_status=502)


async def _first_refusal(client: TestClient, url: str) -> list[int]:
    """Forwarded GETs until the first ``429``. The test manager has no HTTP
    forward, so each one the bound lets through answers ``502``."""
    statuses: list[int] = []
    for _ in range(_MANY):
        statuses.append((await client.get(url, headers=_PREFLIGHT)).status)
        if statuses[-1] == 429:
            break
    return statuses


@pytest.mark.asyncio
async def test_requests_past_the_rate_bound_get_429_with_retry_after(tmp_path, monkeypatch):
    _freeze_refill_clock(monkeypatch)
    events: list = []
    monkeypatch.setattr(
        route_mod, "_audit", lambda op, outcome, **k: events.append((op, outcome, dict(k)))
    )
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    mgr.proxy_request = _unreachable
    try:
        async with TestClient(TestServer(app)) as client:
            url = f"/instance-pane/{cap}/api/ws"
            statuses = await _first_refusal(client, url)
            assert statuses[-1] == 429 and 429 not in statuses[:-1]
            assert len(statuses) > 100  # a pane's normal burst is not refused
            refused = await client.get(url, headers=_PREFLIGHT)
            assert refused.status == 429
            assert refused.headers["Retry-After"] == "1"
            assert refused.headers["Cache-Control"] == "no-store"
            # An opaque-origin pane can only read the answer if it carries CORS, and
            # only read Retry-After if the answer exposes it.
            assert refused.headers["Access-Control-Allow-Origin"] == "*"
            exposed = refused.headers["Access-Control-Expose-Headers"].split(", ")
            assert "Retry-After" in exposed
            # A 429 naming no `error` is one the dashboard reads as a throttle and retries.
            assert await refused.json() == {"code": "pane_relay_rate_limited"}
        # Two refused requests in one spell write one audit line.
        denied = [e for e in events if e[1] == "denied"]
        assert denied == [
            ("pane_relay_serve", "denied", {"request_id": "cdd2", "error": "rate bound"})
        ]
    finally:
        await remote_server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tail", "headers", "status"),
    [
        ("api/ws", {"Origin": "https://elsewhere.example"}, 403),  # foreign Origin
        ("api/not-a-route.json", _PREFLIGHT, 404),  # route not allowed
        ("a%2fb", _PREFLIGHT, 400),  # encoded separator
    ],
    ids=["foreign-origin", "route-not-allowed", "encoded-separator"],
)
async def test_a_refused_request_keeps_its_answer_and_spends_no_request(
    tmp_path, monkeypatch, tail, headers, status
):
    _freeze_refill_clock(monkeypatch)
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    mgr.proxy_request = _unreachable
    try:
        async with TestClient(TestServer(app)) as client:
            refused = {
                (await client.get(f"/instance-pane/{cap}/{tail}", headers=headers)).status
                for _ in range(_MANY)
            }
            assert refused == {status}
            # The bucket is still full, so the pane's next request is forwarded.
            allowed = await client.get(f"/instance-pane/{cap}/api/ws", headers=_PREFLIGHT)
            assert allowed.status == 502
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_a_preflight_is_answered_and_costs_nothing_past_the_rate_bound(tmp_path, monkeypatch):
    # A JSON POST needs a preflight first: refusing it would turn the POST's own 429
    # into a browser network error.
    _freeze_refill_clock(monkeypatch)
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    mgr.proxy_request = _unreachable
    try:
        async with TestClient(TestServer(app)) as client:
            url = f"/instance-pane/{cap}/api/ws"
            assert (await _first_refusal(client, url))[-1] == 429
            preflights = {
                (await client.options(url, headers=_PREFLIGHT)).status for _ in range(_MANY)
            }
            assert 429 not in preflights
            assert (await client.get(url, headers=_PREFLIGHT)).status == 429
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_the_rate_bound_is_per_capability(tmp_path, monkeypatch):
    _freeze_refill_clock(monkeypatch)
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    mgr.proxy_request = _unreachable
    try:
        other = store_mod.get_store(app).mint(
            instance_id="cdd2",
            forward_generation=1.0,
            forward_port=53900,
            pane_slot="other",
            peer="ip:127.0.0.1",
        )
        async with TestClient(TestServer(app)) as client:
            assert (await _first_refusal(client, f"/instance-pane/{cap}/api/ws"))[-1] == 429
            assert (
                await client.get(f"/instance-pane/{other}/api/ws", headers=_PREFLIGHT)
            ).status != 429
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_a_document_handed_out_by_a_pane_spends_from_the_pane_bucket(tmp_path, monkeypatch):
    # A doc capability can be fetched again and again for minutes, so one redirect
    # must not buy GETs to the remote that the pane's own bucket never sees.
    _freeze_refill_clock(monkeypatch)
    events: list = []
    monkeypatch.setattr(
        doc_mod, "_audit", lambda op, outcome, **k: events.append((op, outcome, dict(k)))
    )
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        statuses: list[int] = []
        for _ in range(_MANY):
            statuses.append((await client.get(location)).status)
            if statuses[-1] == 429:
                break
        assert statuses[-1] == 429
        # Every GET before the refusal was forwarded and got the remote's answer.
        assert set(statuses[:-1]) == {200}
        refused = await client.get(location)
        assert refused.status == 429
        assert refused.headers["Retry-After"] == "1"
    # A refused GET reaches nothing on the remote.
    assert len(mgr.calls) == len(statuses) - 1
    # Its two refused GETs are one spell, so they write one audit line.
    denied = [e for e in events if e[1] == "denied"]
    assert denied == [
        ("pane_relay_doc_serve", "denied", {"request_id": "cdd2", "error": "rate bound"})
    ]


@pytest.mark.asyncio
async def test_an_unknown_capability_gets_the_plain_404_not_a_429(tmp_path, monkeypatch):
    # The bound is checked after the capability, so no unknown capability reaches a bucket.
    app, remote_server, _cap, _mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            statuses = {
                (
                    await client.get("/instance-pane/not-a-capability/api/ws", headers=_PREFLIGHT)
                ).status
                for _ in range(_MANY)
            }
            assert statuses == {404}
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_a_socket_past_the_open_limit_is_refused_and_a_closed_one_frees_a_place(
    tmp_path, monkeypatch
):
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            url = f"/instance-pane/{cap}/api/ws"
            sockets = []
            for _ in range(8):
                sockets.append(await client.ws_connect(url, headers=_PREFLIGHT))
                first = await sockets[-1].receive(timeout=5)  # flake-ok: bounded, fails fast
                assert first.type == WSMsgType.TEXT
            dialled = len(mgr.ws_calls)
            upgrade = {**_PREFLIGHT, "Upgrade": "websocket", "Connection": "Upgrade"}
            refused = await client.get(url, headers=upgrade)
            assert refused.status == 429
            # The remote was never dialled for the refused socket.
            assert len(mgr.ws_calls) == dialled
            entry = store_mod.get_store(app).lookup(cap)
            assert entry is not None
            await sockets[0].close()

            await async_wait_until(
                lambda: entry.bounds.sockets <= 7,
                describe=lambda: f"open sockets: {entry.bounds.sockets}",
            )
            reopened = await client.ws_connect(url, headers=_PREFLIGHT)
            await reopened.close()
            for ws in sockets[1:]:
                await ws.close()
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_a_socket_that_fails_to_dial_gives_its_place_back(tmp_path, monkeypatch):
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        entry = store_mod.get_store(app).lookup(cap)
        assert entry is not None

        def _failing(*_a, **_k):
            raise RuntimeError("dial failed")

        mgr.proxy_websocket = _failing
        async with TestClient(TestServer(app)) as client:
            upgrade = {**_PREFLIGHT, "Upgrade": "websocket", "Connection": "Upgrade"}
            await client.get(f"/instance-pane/{cap}/api/ws", headers=upgrade)
        assert entry.bounds.sockets == 0
    finally:
        await remote_server.close()


class _StalledSession:
    """An upstream that accepts the connection and never answers the upgrade."""

    def __init__(self, *_a, **_k):
        self.closed = False
        _StalledSession.made.append(self)

    async def ws_connect(self, *_a, **_k):
        await asyncio.Event().wait()

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_a_stalled_upstream_handshake_ends_and_closes_its_session(monkeypatch):
    # The session timeout bounds only the TCP connect. Without a handshake deadline
    # a stalled upgrade never returns, and its open-socket slot is never given back.
    _StalledSession.made = []
    monkeypatch.setattr(peer_mod.aiohttp, "ClientSession", _StalledSession)
    # The upstream never answers, so the deadline always fires: no race on its length.
    monkeypatch.setattr(peer_mod, "_WS_HANDSHAKE_TIMEOUT_SECS", 0.05)  # flake-ok: never answered

    async def _headers(*_a):
        return {}

    mgr = SimpleNamespace(
        _peer_target=lambda _i, _p: ("http://127.0.0.1:1/api/ws", "c"),
        _peer_forward_stamp=lambda _i: 1.0,
        _peer_headers_for=_headers,
    )
    with pytest.raises(ProxyRequestError) as raised:
        async with peer_mod.proxy_websocket(mgr, "cdd2", "/api/ws"):
            pass
    assert raised.value.http_status == 502
    assert [s.closed for s in _StalledSession.made] == [True]
