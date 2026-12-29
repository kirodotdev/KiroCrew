"""One control-plane host that cannot be reached never ends a sign-in by itself.

The client is aiohttp. A reset, a timeout and a TLS failure come from real loopback
servers; a refusal and a failed name lookup are raised where aiohttp connects. The sign-in service's token call is the only scripted answer. Tests of the
order of the failures use scripted hosts.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import socket
import struct
from urllib.parse import urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.abc import AbstractResolver
from test_kas_login_service import (
    _EU_CPS,
    _GAMMA_CPS,
    _US_CPS,
    _begin_oidc,
    _FailingResp,
    _FakeResp,
    _FakeSession,
)

from kiro_crew import http_proxy
from kiro_crew.auth.login import builder_id, control_plane
from kiro_crew.auth.service import KasLoginService, UnknownLoginError
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard.handlers import kas_login as handlers
from kiro_crew.testing.wait import await_until

_ARN = "arn:aws:codewhisperer:eu-central-1:111122223333:profile/AAAAAAAAAAAA"
_START = "https://acme.awsapps.com/start"
_LISTED = {"profiles": [{"arn": _ARN, "profileName": "Alpha"}]}
_REFUSING_HOST = "refusing-host.example"
_DOWN = ["refused", "reset", "timeout", "tls", "dns"]


@pytest.fixture(autouse=True)
def _no_proxy(_floor_monkeypatch):
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"):
        _floor_monkeypatch.delenv(name, raising=False)
        _floor_monkeypatch.delenv(name.lower(), raising=False)
    _floor_monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {})


class _Resolver(AbstractResolver):
    """Loopback for ``localhost``; every other name does not exist."""

    async def resolve(self, host, port=0, family=socket.AF_INET):
        if host != "localhost":
            raise OSError(socket.EAI_NONAME, "Name or service not known")
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": 0,
            }
        ]

    async def close(self):
        return None


class _Connector(aiohttp.TCPConnector):
    """Refuses one host by itself: not every OS refuses a closed port at once."""

    async def connect(self, req, traces, timeout):
        if req.url.host == _REFUSING_HOST:
            refused = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
            raise aiohttp.ClientConnectorError(req.connection_key, refused)
        return await super().connect(req, traces, timeout)


class _Hosts:
    """Loopback control planes, each up, throttled or unreachable in one way."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.hung = asyncio.Event()
        self._servers: list[asyncio.Server] = []
        self._runners: list[web.AppRunner] = []

    async def url(self, kind: str) -> str:
        if kind == "dns":
            return "http://no-such-host.example/"
        if kind == "refused":
            return f"http://{_REFUSING_HOST}/"
        if kind in ("up", "empty", "throttled"):
            return await self._http(kind)

        async def _broken(reader, writer):
            self.asked.append(kind)
            with contextlib.suppress(ConnectionError):
                await reader.read(1)
            if kind == "reset":
                linger = struct.pack("ii", 1, 0)
                sock = writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            elif kind == "tls":
                writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            elif kind == "timeout":
                self.hung.set()
                with contextlib.suppress(ConnectionError):
                    await reader.read()  # answers nothing until the client gives up
            writer.close()

        server = await asyncio.start_server(_broken, "127.0.0.1", 0)
        self._servers.append(server)
        scheme = "https" if kind == "tls" else "http"
        return f"{scheme}://localhost:{server.sockets[0].getsockname()[1]}/"

    async def _http(self, kind: str) -> str:
        async def _answer(request):
            self.asked.append(kind)
            if kind == "throttled":
                return web.json_response({}, status=429)
            return web.json_response(_LISTED if kind == "up" else {"profiles": []})

        app = web.Application()
        app.router.add_post("/", _answer)
        runner = web.AppRunner(app)
        await runner.setup()
        self._runners.append(runner)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        return f"http://localhost:{runner.addresses[0][1]}/"

    async def close(self) -> None:
        for server in self._servers:
            server.close()
        for runner in self._runners:
            await runner.cleanup()


@contextlib.asynccontextmanager
async def _company_sign_in(tmp_path, monkeypatch, kinds: list[str]):
    """An approved company sign-in whose control planes are *kinds*, in that order."""
    hosts = _Hosts()
    urls = [await hosts.url(kind) for kind in kinds]
    monkeypatch.setattr(control_plane, "control_plane_urls", lambda region: urls)
    redeemed: list[str] = []

    async def _approved(client, auth, *, identity, provider, region, session):
        redeemed.append(auth.device_code)
        return KasToken(
            access_token="at-unreachable",
            expires_at=auth.expires_at,
            provider=provider,
            identity=identity,
            region=region,
        )

    monkeypatch.setattr(builder_id, "poll_token_once", _approved)
    async with aiohttp.ClientSession(
        connector=_Connector(resolver=_Resolver()),
        # Short only where a host hangs, so a slow machine fails no other case.
        timeout=aiohttp.ClientTimeout(
            total=2 if "timeout" in kinds else 30  # flake-ok: the hang itself is under test
        ),
    ) as session:
        service = KasLoginService(TokenStore(tmp_path), session=session)
        begun = await _begin_oidc(service, monkeypatch, "idc", start_url=_START)
        try:
            yield service, begun["login_id"], hosts, redeemed
        finally:
            await hosts.close()


@pytest.mark.parametrize("down", _DOWN)
@pytest.mark.asyncio
async def test_a_first_host_that_cannot_be_reached_does_not_end_the_sign_in(
    tmp_path, monkeypatch, down
):
    async with _company_sign_in(tmp_path, monkeypatch, [down, "up"]) as (
        service,
        login_id,
        _,
        used,
    ):
        assert await service.poll_device(login_id) == {
            "status": "authorized",
            "provider": "Enterprise",
        }
    assert len(used) == 1
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == _ARN


class _Request:
    """The machine owner's request to the sign-in routes."""

    path = "/api/kas-login"

    def __init__(self, service, body):
        self.app = {"kas_login_service": service}
        self._body = body

    async def json(self):
        return self._body


@pytest.fixture
def owner(monkeypatch):
    async def _allowed(request, action):
        return None

    async def _audit(*args, **kwargs):
        return None

    monkeypatch.setattr(handlers, "_require_owner", _allowed)
    monkeypatch.setattr(handlers, "_require_machine_owner", _allowed)
    monkeypatch.setattr(handlers, "is_host_owner_dashboard_request", lambda request: True)
    monkeypatch.setattr(handlers, "_audit", _audit)


@pytest.mark.parametrize("down", _DOWN)
@pytest.mark.asyncio
async def test_when_no_host_can_be_reached_the_answer_says_so_and_the_code_is_not_used_again(
    tmp_path, monkeypatch, owner, down
):
    async with _company_sign_in(tmp_path, monkeypatch, [down, down]) as (
        service,
        login_id,
        _,
        used,
    ):
        resp = await handlers.api_kas_login_poll(_Request(service, {"login_id": login_id}))
        assert resp.status == 502
        assert json.loads(resp.text)["code"] == "auth_service_unreachable"
        with pytest.raises(UnknownLoginError):
            await service.poll_device(login_id)
    assert len(used) == 1
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.parametrize("kinds", [["refused", "throttled"], ["throttled", "refused"]])
@pytest.mark.asyncio
async def test_a_rate_limit_is_named_when_the_other_host_is_down(tmp_path, monkeypatch, kinds):
    async with _company_sign_in(tmp_path, monkeypatch, kinds) as (service, login_id, _, _used):
        answer = await service.poll_device(login_id)
    assert (answer["status"], answer["code"]) == ("error", "profile_lookup_throttled")


@pytest.mark.parametrize("kinds", [["refused", "empty"], ["empty", "refused"]])
@pytest.mark.asyncio
async def test_a_host_that_is_down_is_never_read_as_no_profile(tmp_path, monkeypatch, kinds):
    async with _company_sign_in(tmp_path, monkeypatch, kinds) as (service, login_id, _, _used):
        with pytest.raises(aiohttp.ClientConnectorError):
            await service.poll_device(login_id)


@pytest.mark.asyncio
async def test_a_cancel_during_the_lookup_asks_no_further_host_and_stores_nothing(
    tmp_path, monkeypatch
):
    async with _company_sign_in(tmp_path, monkeypatch, ["timeout", "up"]) as (
        service,
        login_id,
        hosts,
        _used,
    ):
        poll = asyncio.create_task(service.poll_device(login_id))
        await await_until(hosts.hung)
        poll.cancel()
        with pytest.raises(asyncio.CancelledError):
            await poll
        assert hosts.asked == ["timeout"]
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_a_sign_in_cancelled_while_a_host_hangs_stores_nothing(tmp_path, monkeypatch):
    async with _company_sign_in(tmp_path, monkeypatch, ["timeout", "up"]) as (
        service,
        login_id,
        hosts,
        _used,
    ):
        poll = asyncio.create_task(service.poll_device(login_id))
        await await_until(hosts.hung)
        await service.cancel(login_id)
        with pytest.raises(UnknownLoginError):
            await poll
    assert TokenStore(tmp_path).resolve() is None


# --- which hosts are asked, and which failure is said ---------------------------


@pytest.mark.parametrize("region", ["us-gov-west-1", "us-gov-east-1", "us-east-1", "eu-central-1"])
@pytest.mark.asyncio
async def test_a_host_that_is_down_never_sends_the_token_to_another_partition(region):
    down = [_FailingResp(aiohttp.ClientConnectionError("down")) for _ in range(5)]
    session = _FakeSession(down)
    with pytest.raises(aiohttp.ClientConnectionError):
        await control_plane.list_available_profiles("at", region=region, session=session)
    hosts = [urlsplit(url).hostname or "" for url, _ in session.calls]
    assert len(hosts) == 2
    assert {".us-gov-" in host for host in hosts} == {region.startswith("us-gov-")}


@pytest.mark.asyncio
async def test_the_login_regions_own_host_names_the_failure():
    session = _FakeSession(
        [_FailingResp(aiohttp.ClientConnectionError("down")), _FakeResp(403, {"message": "no"})]
    )
    with pytest.raises(aiohttp.ClientConnectionError):
        await control_plane.list_available_profiles("at", region="us-east-1", session=session)
    assert [url for url, _ in session.calls] == [_US_CPS, _EU_CPS]


@pytest.mark.asyncio
async def test_a_relay_viewer_host_that_is_down_too_does_not_hide_the_network_error():
    session = _FakeSession([_FailingResp(), _FailingResp(), _FailingResp()])
    with pytest.raises(aiohttp.ClientConnectionError):
        await control_plane.list_available_profiles(
            "at", region="us-east-1", session=session, viewer_cps_url=_GAMMA_CPS
        )
    assert [url for url, _ in session.calls] == [_GAMMA_CPS, _US_CPS, _EU_CPS]
