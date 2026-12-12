"""The pane relay's per-capability bounds (RFC rfc-remote-crew-pane-relay, phase 1b).

A capability is a bearer secret in a URL, so a leaked one must not be a free proxy:
each carries a request rate and a count of open WebSockets, and the relay answers
``429`` past either. The bounds are checked against the real route over real
sockets; the bucket arithmetic is checked on its own.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer
from test_instance_pane_relay_ws import _build_apps

from kiro_crew.dashboard import instance_pane_relay as store_mod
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


async def _first_refusal(client: TestClient, url: str) -> list[int]:
    statuses: list[int] = []
    for _ in range(_MANY):
        statuses.append((await client.options(url, headers=_PREFLIGHT)).status)
        if statuses[-1] == 429:
            break
    return statuses


@pytest.mark.asyncio
async def test_requests_past_the_rate_bound_get_429_with_retry_after(tmp_path, monkeypatch):
    _freeze_refill_clock(monkeypatch)
    app, remote_server, cap, _mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            url = f"/instance-pane/{cap}/api/ws"
            statuses = await _first_refusal(client, url)
            assert statuses[-1] == 429 and 429 not in statuses[:-1]
            assert len(statuses) > 100  # a pane's normal burst is not refused
            refused = await client.options(url, headers=_PREFLIGHT)
            assert refused.status == 429
            assert refused.headers["Retry-After"] == "1"
            assert refused.headers["Cache-Control"] == "no-store"
            # An opaque-origin pane can only read the answer if it carries CORS.
            assert refused.headers["Access-Control-Allow-Origin"] == "*"
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_the_rate_bound_is_per_capability(tmp_path, monkeypatch):
    _freeze_refill_clock(monkeypatch)
    app, remote_server, cap, _mgr = await _build_apps(tmp_path, monkeypatch)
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
                await client.options(f"/instance-pane/{other}/api/ws", headers=_PREFLIGHT)
            ).status != 429
    finally:
        await remote_server.close()


@pytest.mark.asyncio
async def test_an_unknown_capability_gets_the_plain_404_not_a_429(tmp_path, monkeypatch):
    # The bound is checked after the capability, so no unknown capability reaches a bucket.
    app, remote_server, _cap, _mgr = await _build_apps(tmp_path, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as client:
            statuses = {
                (
                    await client.options(
                        "/instance-pane/not-a-capability/api/ws", headers=_PREFLIGHT
                    )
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
