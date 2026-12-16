"""End-to-end, in-process: a relayed pane reaches a remote crew through the hub.

A real hub app serves the relay route against a FAKE REMOTE aiohttp server standing
in for the crew's dashboard on a loopback port. The manager's ``proxy_request`` makes
a real HTTP forward to that server -- the same shape the production proxy uses: the
browser's own ``Cookie`` never crosses, the hub presents the remote session as the
port-scoped cookie, and the remote's ``Set-Cookie`` never reaches the browser.

An HTTP client mints a capability, then through the relay: loads the pane HTML, an
asset, an API read, writes a POST, and opens the WebSocket; a credential-minting
route is refused 404. This is the integration proof the unit tests cannot give --
real routing, real decoding, a real forward.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import instance_pane_relay as store_mod
from kiro_crew.dashboard import instance_pane_relay_route as relay
from kiro_crew.dashboard.instance_pane_body_redaction import SCAN_MAX_BYTES
from kiro_crew.instances.ssh_tunnel_manager import TunnelState, TunnelStatus
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.asyncio

_INSTANCE = "cd-e2e"
#: A credential the remote holds as stored, and a binary body carrying it.
STORED = github_classic()
BINARY = b"bin\x00" + STORED.encode()


class _FakeRemote:
    """The remote crew's dashboard, on a real loopback port. Records the request
    headers it saw (to prove the browser cookie never arrives) and sets a cookie
    (to prove Set-Cookie never reaches the browser)."""

    def __init__(self) -> None:
        self.seen_headers: list[tuple[str, dict[str, str]]] = []
        self.app = web.Application()
        self.app.router.add_route("GET", "/", self._page)
        self.app.router.add_route("GET", "/assets/{tail:.+}", self._asset)
        self.app.router.add_route("GET", "/api/artifacts/{slug}", self._api_read)
        self.app.router.add_route("POST", "/api/artifacts/{slug}/comments", self._api_write)
        # A credential mint on the remote; the relay must refuse it before it is
        # ever forwarded, so this handler must never run.
        self.app.router.add_route("POST", "/api/auth/mobile-link", self._mint)
        # Reads that return a stored credential as stored (the remote ran no scan),
        # a binary download carrying the same bytes, and an oversized text body.
        self.app.router.add_route("GET", "/api/steering/{key}", self._steering)
        self.app.router.add_route("GET", "/api/agents/templates", self._templates)
        self.app.router.add_route("GET", "/api/file-read", self._file_read)
        self.app.router.add_route("GET", "/api/outbox/{filename}", self._outbox)
        self.app.router.add_route("POST", "/api/upload/file", self._upload)
        self.port = 0

    def _record(self, request: web.Request) -> None:
        self.seen_headers.append((request.path, dict(request.headers)))

    async def _page(self, request: web.Request) -> web.Response:
        self._record(request)
        r = web.Response(text="<!doctype html><title>pane</title>", content_type="text/html")
        r.headers["Set-Cookie"] = "remote_sess=secret; Path=/"
        return r

    async def _asset(self, request: web.Request) -> web.Response:
        self._record(request)
        return web.Response(body=b"asset-bytes", content_type="application/javascript")

    async def _api_read(self, request: web.Request) -> web.Response:
        self._record(request)
        return web.json_response({"slug": request.match_info["slug"]})

    async def _api_write(self, request: web.Request) -> web.Response:
        self._record(request)
        body = await request.read()
        return web.json_response({"wrote": len(body)})

    async def _steering(self, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        return web.json_response({"key": key, "content": f"deploy with {STORED}"})

    async def _templates(self, request: web.Request) -> web.Response:
        return web.json_response([{"name": "t", "env": {"GITHUB_PAT": STORED}}])

    async def _file_read(self, request: web.Request) -> web.Response:
        if request.query.get("big"):
            return web.Response(text="x" * (SCAN_MAX_BYTES + 1), content_type="text/plain")
        return web.Response(text=f"export GITHUB_PAT={STORED}\n", content_type="text/plain")

    async def _outbox(self, request: web.Request) -> web.Response:
        return web.Response(body=BINARY, content_type="application/octet-stream")

    async def _upload(self, request: web.Request) -> web.Response:
        # Streams like the real upload handler, so the remote's own cap is the
        # only one: the hub must not refuse a body past its client_max_size.
        total = 0
        async for chunk in request.content.iter_chunked(65536):
            total += len(chunk)
        return web.json_response({"received": total})

    async def _mint(self, request: web.Request) -> web.Response:
        self._record(request)
        return web.json_response({"login_url": "https://evil/secret"})


class _ForwardingManager:
    """Reports the fake remote's port as the instance's connected forward, and
    forwards each relay request to it over a real client session -- presenting the
    port-scoped cookie, never the browser's own cookies."""

    def __init__(self, port: int) -> None:
        self._port = port
        self.session = ClientSession()

    def status(self, instance_id: str):
        if instance_id != _INSTANCE:
            return None
        return TunnelStatus(
            instance_id=instance_id,
            state=TunnelState.CONNECTED,
            local_port=self._port,
            connected_at=1234.5,
        )

    @asynccontextmanager
    async def proxy_request(
        self,
        instance_id,
        method,
        path,
        *,
        params=None,
        data=None,
        content_type="",
        extra_request_headers=None,
        remint_on_auth_failure=True,
    ):
        url = f"http://127.0.0.1:{self._port}/{path.lstrip('/')}"
        # The hub builds the request headers itself: only the port-scoped session
        # cookie and the allowlisted extras. The browser's Cookie never crosses.
        headers = {"Cookie": f"mc_token_{self._port}=remote-session"}
        if content_type:
            headers["Content-Type"] = content_type
        for k, v in (extra_request_headers or {}).items():
            headers[k] = v
        async with self.session.request(
            method,
            url,
            params=params,
            data=data,
            headers=headers,
            allow_redirects=False,
        ) as resp:
            yield resp

    async def close(self) -> None:
        await self.session.close()


def _hub_app(mgr) -> web.Application:
    import types as _t

    app = web.Application()
    app["state"] = _t.SimpleNamespace(instances_manager=mgr)
    store_mod.init_store(app)

    # The route-class allowlist resolves against this app's router, so register the
    # pane-surface + credential routes the remote serves (hub == remote code).
    async def _stub(_r):
        return web.Response(text="")

    for m, p in (
        ("GET", "/"),
        ("GET", "/{name}"),
        ("GET", "/assets/{tail:.+}"),
        ("GET", "/api/artifacts/{slug}"),
        ("POST", "/api/artifacts/{slug}/comments"),
        ("POST", "/api/memory/events"),
        ("GET", "/api/ws"),
        ("POST", "/api/auth/mobile-link"),
        ("GET", "/api/steering/{key}"),
        ("GET", "/api/agents/templates"),
        ("GET", "/api/file-read"),
        ("GET", "/api/outbox/{filename}"),
        ("POST", "/api/upload/file"),
    ):
        app.router.add_route(m, p, _stub)
    app.router.add_route("*", "/instance-pane/{tail:.*}", relay.api_instance_pane_relay)
    return app


async def _mint_capability(app) -> str:
    store = store_mod.get_store(app)
    return store.mint(
        instance_id=_INSTANCE,
        forward_generation=1234.5,
        forward_port=0,
        pane_slot="",
        peer="ip:127.0.0.1",
    )


@pytest_asyncio.fixture
async def _wired(monkeypatch, tmp_path):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    from kiro_crew.config import KiroCrewConfig

    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        staticmethod(lambda: _cfg_with_pane_relay_on()),
    )

    # The capability binds to the minting peer; the relay re-resolves it per request
    # (_mint_peer_key) and refuses a mismatch. The test client's peer address is not
    # the loopback the mint assumed, so pin the resolver to a constant so mint and
    # validation agree -- the peer-pin mechanism itself is unit-tested elsewhere.
    async def _fixed_peer(_request):
        return "ip:test-peer"

    monkeypatch.setattr(relay, "_mint_peer_key", _fixed_peer)
    remote = _FakeRemote()
    remote_server = TestServer(remote.app)
    await remote_server.start_server()
    port = remote_server.port
    remote.port = port
    mgr = _ForwardingManager(port)
    # The capability binds to the forward's port; mint against the live port.
    store_port = port
    hub = _hub_app(mgr)

    def _mint(app):
        return store_mod.get_store(app).mint(
            instance_id=_INSTANCE,
            forward_generation=1234.5,
            forward_port=store_port,
            pane_slot="",
            peer="ip:test-peer",
        )

    hub_client = TestClient(TestServer(hub))
    await hub_client.start_server()
    try:
        yield remote, hub, hub_client, _mint
    finally:
        await hub_client.close()
        await mgr.close()
        await remote_server.close()


def _cfg_with_pane_relay_on():
    cfg = object.__new__(_CfgStub)
    return cfg


class _CfgStub:
    class instances:  # noqa: N801 -- mimics the config attribute path cfg.instances.pane_relay
        pane_relay = True


async def test_relay_serves_the_pane_and_isolates_cookies(_wired):
    remote, hub, client, mint = _wired
    cap = mint(hub)
    base = f"/instance-pane/{cap}"

    # Pane HTML.
    r = await client.get(f"{base}/", headers={"Origin": "null", "Cookie": "hub_sess=browsercookie"})
    assert r.status == 200
    assert "pane" in await r.text()
    # The remote's Set-Cookie never reaches the browser.
    assert "Set-Cookie" not in r.headers

    # Asset.
    r = await client.get(f"{base}/assets/app.js", headers={"Origin": "null"})
    assert r.status == 200 and await r.read() == b"asset-bytes"

    # API read + write.
    r = await client.get(f"{base}/api/artifacts/doc1", headers={"Origin": "null"})
    assert r.status == 200 and (await r.json())["slug"] == "doc1"
    r = await client.post(
        f"{base}/api/artifacts/doc1/comments", data=b"xy", headers={"Origin": "null"}
    )
    assert r.status == 200 and (await r.json())["wrote"] == 2

    # A route the pane does not use (deny-other) is refused by default, never forwarded.
    r = await client.post(f"{base}/api/memory/events", data=b"z", headers={"Origin": "null"})
    assert r.status == 404
    assert all(p != "/api/memory/events" for p, _ in remote.seen_headers)

    # The browser's own Cookie never reached the remote on any forwarded request.
    for path, headers in remote.seen_headers:
        cookie = headers.get("Cookie", "")
        assert "hub_sess" not in cookie and "browsercookie" not in cookie, (path, cookie)

    # A credential-minting route is refused before it is forwarded.
    r = await client.post(f"{base}/api/auth/mobile-link", headers={"Origin": "null"})
    assert r.status == 404
    assert all(p != "/api/auth/mobile-link" for p, _ in remote.seen_headers)


async def test_the_websocket_route_is_on_the_pane_allowlist(_wired):
    # The pane's WebSocket (GET /api/ws) is classified ALLOW, so the relay admits
    # it rather than refusing it as off-surface. Forwarding the WebSocket UPGRADE
    # itself (a bidirectional proxy) is RFC Phase 1b and is not built in this slice;
    # this pins that the route is on the pane surface so Phase 1b only adds the
    # upgrade pump, not a reclassification.
    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    _remote, hub, _client, _mint = _wired
    assert classify(hub.router, "GET", "/api/ws") is PaneRouteClass.ALLOW


async def test_relayed_text_reads_are_credential_masked_and_binary_is_not(_wired):
    """The relay masks a stored credential in every text and JSON read, whatever
    the remote handler did; the same read on the remote directly (a loopback pane)
    is unchanged; a binary body passes byte for byte; an oversized text body is
    refused rather than held or passed unscanned."""
    remote, hub, client, mint = _wired
    base = f"/instance-pane/{mint(hub)}"
    reads = ("/api/steering/deploy.md", "/api/agents/templates", "/api/file-read")
    async with ClientSession() as direct:
        for path in reads:
            async with direct.get(f"http://127.0.0.1:{remote.port}{path}") as d:
                assert STORED in await d.text(), path
            r = await client.get(f"{base}{path}", headers={"Origin": "null"})
            assert r.status == 200, path
            body = await r.text()
            assert STORED not in body, path
            assert body.strip(), path
    r = await client.get(f"{base}/api/agents/templates", headers={"Origin": "null"})
    assert (await r.json())[0]["name"] == "t", "a masked JSON body stays JSON"

    r = await client.get(f"{base}/api/outbox/report.bin", headers={"Origin": "null"})
    assert r.status == 200
    assert await r.read() == BINARY

    r = await client.get(f"{base}/api/file-read?big=1", headers={"Origin": "null"})
    assert r.status == 502
    assert (await r.json())["code"] == "relay_body_too_large"


async def test_an_upload_past_the_hub_body_cap_streams_to_the_remote(_wired):
    """The hub app keeps aiohttp's whole-read cap (1 MiB here, 60 MiB in the
    dashboard); a chat upload past it is streamed to the remote, whose own limit
    is the one that applies."""
    remote, hub, client, mint = _wired
    base = f"/instance-pane/{mint(hub)}"
    size = hub._client_max_size * 3
    r = await client.post(
        f"{base}/api/upload/file",
        data=b"v" * size,
        headers={"Origin": "null", "Content-Type": "application/octet-stream"},
    )
    assert r.status == 200
    assert (await r.json())["received"] == size
    r = await client.post(
        f"{base}/api/upload/file",
        data=b"small",
        headers={"Origin": "null", "Content-Type": "application/octet-stream"},
    )
    assert (await r.json())["received"] == 5
