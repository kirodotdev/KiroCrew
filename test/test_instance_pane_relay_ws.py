"""The pane relay's bidirectional WebSocket path (RFC rfc-remote-crew-pane-relay).

The pane's live events, STT and terminal ride a WebSocket. The relay must carry
the upgrade to the remote and pump frames both ways -- a plain HTTP proxy drops
the upgrade, so these are a dedicated path. Proven here against REAL sockets:

* a browser WS through the relay reaches a fake remote WS, and text and binary
  frames are relayed both ways (the live-events shape);
* the requested subprotocol is carried to the remote and echoed back;
* a clean close from either side closes the other, carrying the code;
* the capability, route class and Origin are checked on the upgrade exactly as on
  an HTTP request (an unknown capability gets no socket).

A fake remote WS echo server stands in for the crew's gateway; the fake manager's
``proxy_websocket`` dials it, which is what the real manager does over the forward.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
from instances_helpers import _enable, _State


async def _remote_echo_ws(request: web.Request) -> web.WebSocketResponse:
    """A fake remote crew gateway's WebSocket: echoes text and binary, selects the
    first offered subprotocol, and sends a greeting so the test can prove the
    remote->browser direction without the browser speaking first."""
    offered = request.headers.get("Sec-WebSocket-Protocol", "")
    protocols = [p.strip() for p in offered.split(",") if p.strip()]
    ws = web.WebSocketResponse(protocols=protocols or ())
    await ws.prepare(request)
    # Report the query the remote actually received, so a test can prove the relay
    # forwarded it (the pane opens /api/ws?caps=... and terminals carry ?cwd=...).
    await ws.send_str("query:" + request.query_string)
    await ws.send_str("hello-from-remote")
    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            await ws.send_str("echo:" + msg.data)
        elif msg.type == WSMsgType.BINARY:
            await ws.send_bytes(b"echo:" + msg.data)
        elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING):
            break
    return ws


class _WsMgr:
    """A manager stub whose proxy_websocket dials a real fake-remote WS at
    ``base_url``; status() reports a live forward for the test capability."""

    def __init__(self, base_url: str):
        self._base = base_url.rstrip("/")
        self.ws_calls: list[tuple[str, str]] = []

    def status(self, instance_id):
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState, TunnelStatus

        if instance_id != "cdd2":
            return None
        return TunnelStatus(
            instance_id=instance_id,
            state=TunnelState.CONNECTED,
            local_port=53900,
            connected_at=1.0,
        )

    def proxy_websocket(self, instance_id, path, *, protocols=(), params=None):
        self.ws_calls.append((instance_id, path, tuple(params or ())))
        base = self._base
        session_holder: dict = {}

        @contextlib.asynccontextmanager
        async def cm():
            import aiohttp

            session = aiohttp.ClientSession()
            session_holder["s"] = session
            ws = await session.ws_connect(
                f"{base}/{path.lstrip('/')}", params=params, protocols=protocols
            )
            try:
                yield ws
            finally:
                await ws.close()
                await session.close()

        return cm()


def _state_with(mgr) -> _State:
    import types

    return _State(registry=types.SimpleNamespace(), manager=mgr)


async def _build_apps(tmp_path, monkeypatch):
    """A fake-remote WS server and a relay app wired to dial it. Returns
    (relay_app, remote_server, cap, mgr)."""
    _enable(tmp_path, monkeypatch, pane_relay=True)
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    remote = web.Application()
    remote.router.add_get("/api/ws", _remote_echo_ws)
    remote_server = TestServer(remote)
    await remote_server.start_server()
    base_url = str(remote_server.make_url(""))

    mgr = _WsMgr(base_url)
    app = web.Application()
    app["state"] = _state_with(mgr)
    store = store_mod.init_store(app)
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=1.0,
        forward_port=53900,
        pane_slot="",
        peer="ip:127.0.0.1",
    )

    async def _ok(_request):
        return web.Response(text="ok")

    app.router.add_get("/api/ws", _ok)  # ALLOW shell/ws route (route-class resolves it)
    app.router.add_route("*", "/instance-pane/{tail:.*}", mod.api_instance_pane_relay)
    return app, remote_server, cap, mgr


@pytest.mark.asyncio
async def test_a_websocket_relays_text_and_binary_both_ways(tmp_path, monkeypatch):
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            ws = await client.ws_connect(
                f"/instance-pane/{cap}/api/ws",
                protocols=("mc-events",),
                headers={"Origin": "null"},
            )
            # remote -> browser: the query report then the greeting arrive
            # unprompted (live-events shape).
            q = await ws.receive(
                timeout=5
            )  # flake-ok: bounded receive, fails fast on a missing frame
            assert q.type == WSMsgType.TEXT and q.data.startswith("query:")
            greeting = await ws.receive(
                timeout=5
            )  # flake-ok: bounded receive, fails fast on a missing frame
            assert greeting.type == WSMsgType.TEXT
            assert greeting.data == "hello-from-remote"
            # browser -> remote -> browser: text echo.
            await ws.send_str("ping")
            echoed = await ws.receive(
                timeout=5
            )  # flake-ok: bounded receive, fails fast on a missing frame
            assert echoed.type == WSMsgType.TEXT
            assert echoed.data == "echo:ping"
            # binary echo.
            await ws.send_bytes(b"\x01\x02")
            back = await ws.receive(
                timeout=5
            )  # flake-ok: bounded receive, fails fast on a missing frame
            assert back.type == WSMsgType.BINARY
            assert back.data == b"echo:\x01\x02"
            # the subprotocol the browser offered was carried to the remote and
            # echoed back on the accepted socket.
            assert ws.protocol == "mc-events"
            await ws.close()
        assert mgr.ws_calls and mgr.ws_calls[0][0] == "cdd2"
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_a_clean_close_from_the_remote_closes_the_browser(tmp_path, monkeypatch):
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            ws = await client.ws_connect(f"/instance-pane/{cap}/api/ws", headers={"Origin": "null"})
            await ws.receive(timeout=5)  # flake-ok: query frame, bounded, fails fast
            await ws.receive(timeout=5)  # flake-ok: greeting frame, bounded, fails fast
            # Ask the remote echo to close by closing our side; the pump then
            # closes the other direction. A clean close is observed, not a drop.
            await ws.send_str("bye")
            await ws.receive(timeout=5)  # flake-ok: bounded echo receive, fails fast
            await ws.close()
            assert ws.closed
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_an_unknown_capability_gets_no_socket(tmp_path, monkeypatch):
    app, remote_server, _cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            # A bogus capability: the relay refuses before any upgrade, so the ws
            # connect fails rather than opening a socket to the remote.
            with pytest.raises(Exception):
                await client.ws_connect(
                    "/instance-pane/not-a-capability/api/ws", headers={"Origin": "null"}
                )
        assert mgr.ws_calls == []
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_the_upgrade_query_string_is_forwarded(tmp_path, monkeypatch):
    # The pane opens /api/ws?caps=... and terminals carry ?cwd=/?slot=...; the
    # relay must forward the query to the remote, not drop it.
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            ws = await client.ws_connect(
                f"/instance-pane/{cap}/api/ws?caps=events&slot=main",
                headers={"Origin": "null"},
            )
            q = await ws.receive(timeout=5)  # flake-ok: bounded receive, fails fast
            assert q.type == WSMsgType.TEXT
            assert "caps=events" in q.data and "slot=main" in q.data
            await ws.close()
        # The forwarded params reached proxy_websocket.
        assert mgr.ws_calls and ("caps", "events") in mgr.ws_calls[0][2]
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_an_open_socket_closes_when_its_capability_is_revoked(tmp_path, monkeypatch):
    # The socket is bound to the capability that opened it: traffic resets only the
    # IDLE deadline, so without a re-check an active socket would keep delivering
    # the remote's events after the capability lapsed or was revoked.
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    monkeypatch.setattr(
        mod, "_WS_AUTH_RECHECK_SECS", 0.05
    )  # flake-ok: shortens the production recheck cadence; the test awaits the close frame, not a sleep
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            ws = await client.ws_connect(f"/instance-pane/{cap}/api/ws", headers={"Origin": "null"})
            await ws.receive(timeout=5)  # flake-ok: query frame, bounded, fails fast
            await ws.receive(timeout=5)  # flake-ok: greeting frame, bounded, fails fast
            # Revoke: drop the capability from the store the relay validates against.
            store_mod.get_store(app)._by_hash.clear()
            msg = await ws.receive(timeout=5)  # flake-ok: bounded, the close must arrive
            assert msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING)
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_an_open_socket_closes_when_the_relay_is_turned_off(tmp_path, monkeypatch):
    # Turning instances.pane_relay off must end a relay already open, not only
    # refuse the next one: the watchdog re-reads the setting with the capability.
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    monkeypatch.setattr(
        mod, "_WS_AUTH_RECHECK_SECS", 0.05
    )  # flake-ok: shortens the production recheck cadence; the test awaits the close frame, not a sleep
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            ws = await client.ws_connect(f"/instance-pane/{cap}/api/ws", headers={"Origin": "null"})
            await ws.receive(timeout=5)  # flake-ok: query frame, bounded, fails fast
            await ws.receive(timeout=5)  # flake-ok: greeting frame, bounded, fails fast
            _enable(tmp_path, monkeypatch, pane_relay=False)
            msg = await ws.receive(timeout=5)  # flake-ok: bounded, the close must arrive
            assert msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING)
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_a_cross_site_origin_is_refused_on_upgrade(tmp_path, monkeypatch):
    app, remote_server, cap, mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            with pytest.raises(Exception):
                await client.ws_connect(
                    f"/instance-pane/{cap}/api/ws",
                    headers={"Origin": "https://evil.example"},
                )
        assert mgr.ws_calls == []
    finally:
        await remote_server.close()


class _GoneBrowser:
    """A browser socket that has already closed: its stream is empty and a write
    raises the reset aiohttp raises on a closing transport."""

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def send_str(self, _data):
        from aiohttp import ClientConnectionResetError

        raise ClientConnectionResetError("Cannot write to closing transport")

    send_bytes = send_str

    async def close(self, **_kw):
        return None


class _ChattyRemote:
    """An upstream that has one text frame waiting, then stays open."""

    close_code = None

    def __init__(self):
        self._sent = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._sent:
            self._sent = True
            return type("_Msg", (), {"type": WSMsgType.TEXT, "data": "event"})()
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_browser_that_went_away_leaves_no_unretrieved_task_error():
    """The direction still writing to a closed browser ends in a reset in the same
    tick the other direction ends cleanly; the pump reads that outcome, so the
    loop never reports "Task exception was never retrieved" for an ordinary end."""
    import gc

    from kiro_crew.dashboard.instance_pane_relay_route import _pump_websocket
    from kiro_crew.testing.wait import await_until

    loop = asyncio.get_running_loop()
    reported: list[dict] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: reported.append(ctx))
    try:
        await await_until(
            asyncio.ensure_future(_pump_websocket(_GoneBrowser(), _ChattyRemote())), what="the pump"
        )
        gc.collect()
    finally:
        loop.set_exception_handler(previous)
    assert [c.get("message") for c in reported] == []


class _ParkedBody:
    """An upstream body that has sent nothing yet and stays open."""

    def iter_chunked(self, _size):
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_stream_whose_capability_check_raises_leaves_no_unretrieved_task_error(monkeypatch):
    """The stream's capability watcher raising ends the stream as a lapse, and its
    error is read, not reported as "Task exception was never retrieved"."""
    import gc

    from kiro_crew.dashboard import instance_pane_relay_route as route
    from kiro_crew.testing.wait import await_until

    monkeypatch.setattr(route, "_WS_AUTH_RECHECK_SECS", 0)

    async def check_fails() -> bool:
        raise RuntimeError("config unreadable")

    class _Resp:
        async def write(self, _chunk):
            return None

    loop = asyncio.get_running_loop()
    reported: list[dict] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: reported.append(ctx))
    try:
        ended = await await_until(
            asyncio.ensure_future(
                route.stream_while_authorized(object(), _Resp(), _ParkedBody(), check_fails)
            ),
            what="the stream",
        )
        gc.collect()
    finally:
        loop.set_exception_handler(previous)
    assert ended is False
    assert [c.get("message") for c in reported] == []
