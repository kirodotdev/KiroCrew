"""A remote API call goes through the configured forward proxy.

aiohttp ignores ``HTTPS_PROXY``, so on a host whose only way out is the proxy a
call that dials directly never reaches the service: a connection's sign-in token
and revoke calls and the tool calls Kiro Crew relays to the provider, the
Tailscale API, the Sprites API, and the git requests a remote session relays to
its code host.
"""

from __future__ import annotations

import asyncio
import types
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.connections import crew_oauth, crew_oauth_proxy
from kiro_crew.connections.crew_oauth import Tokens
from kiro_crew.remote_session.git_gateway import GitProxyChannel, parse_request
from kiro_crew.shared_crew.tailscale_api import TailscaleApi
from kiro_crew.sprites_session.client import SpritesClient

#: Every variable the proxy lookup reads, cleared so the host's own cannot leak in.
_PROXY_VARS = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
    "no_proxy",
)
_PROXY = "http://proxy.invalid:3128"
_TOKENS = Tokens("access-probe", "refresh-probe", None, "")


class _Dialed(Exception):
    """Raised by the fake session once it has recorded the request's proxy."""


class _Session:
    def __init__(self, proxies: list[str | None]) -> None:
        self._proxies = proxies

    def request(self, *args: Any, **kwargs: Any) -> Any:
        self._proxies.append(kwargs.get("proxy"))
        raise _Dialed

    post = delete = ws_connect = request

    async def close(self) -> None:
        return None

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def _use(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)


async def _connection_token(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    _use(monkeypatch, session)
    await crew_oauth._post_token("github", {"grant_type": "refresh_token"})


async def _connection_revoke_form(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    _use(monkeypatch, session)
    await crew_oauth._revoke("slack", _TOKENS)


async def _connection_revoke_github(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    _use(monkeypatch, session)
    client = types.SimpleNamespace(client_id="client-probe", client_secret="secret-probe")
    monkeypatch.setattr(crew_oauth, "_client", lambda slug: client)
    await crew_oauth._revoke("github", _TOKENS)


async def _connection_relay(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    # The handler imports these at call time; patch the objects it will get.
    import kiro_crew.dashboard.origin as origin
    from kiro_crew.connections import crew_oauth as live

    async def _token(
        slug: str, *, force: bool = False, refused: str | None = None
    ) -> tuple[str, str]:
        return "access-probe", "rev-1"

    bridge = types.SimpleNamespace(
        slug="github", mcp_url="https://mcp.example/mcp", extra_headers=None
    )
    monkeypatch.setattr(origin, "request_is_unix_socket", lambda request: True)
    monkeypatch.setattr(crew_oauth_proxy, "admit_bridge", lambda *a: (bridge, ""))
    monkeypatch.setattr(live, "custody_on", lambda slug: True)
    monkeypatch.setattr(live, "access_grant", _token)
    _use(monkeypatch, session)
    request = make_mocked_request("DELETE", crew_oauth_proxy.PROXY_PATH)
    request["internal_auth"] = True
    await crew_oauth_proxy.handle(request)


async def _tailscale_api(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    await TailscaleApi("tskey-probe", session_factory=lambda: session)._call(
        "GET", "/tailnet/-/keys"
    )


async def _sprites_api(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    _use(monkeypatch, session)
    await SpritesClient("token-probe")._request("GET", "/v1/sprites")


async def _sprites_ws(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    _use(monkeypatch, session)
    await SpritesClient("token-probe")._ws("/v1/sprites/probe/exec", [])


async def _git_relay(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    channel = GitProxyChannel(None, "probe-session", agent="researcher", http_session=session)
    request = parse_request("GET", "/github.com/acme/w/info/refs?service=git-upload-pack")
    await channel._forward(1, {}, request, "", asyncio.Queue())


_Call = Callable[[pytest.MonkeyPatch, _Session], Awaitable[None]]
#: call -> (the host its request names, one call through its own request path)
_CALLS: dict[str, tuple[str, _Call]] = {
    "connection_relay": ("mcp.example", _connection_relay),
    "connection_revoke_form": ("slack.com", _connection_revoke_form),
    "connection_revoke_github": ("api.github.com", _connection_revoke_github),
    "connection_token": ("github.com", _connection_token),
    "git_relay": ("github.com", _git_relay),
    "sprites_api": ("api.sprites.dev", _sprites_api),
    "sprites_ws": ("api.sprites.dev", _sprites_ws),
    "tailscale_api": ("api.tailscale.com", _tailscale_api),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bypassed", "expected"), [(False, _PROXY), (True, None)], ids=["proxied", "no-proxy-host"]
)
@pytest.mark.parametrize("call", sorted(_CALLS))
async def test_api_call_goes_through_the_configured_proxy(
    monkeypatch: pytest.MonkeyPatch, call: str, bypassed: bool, expected: str | None
) -> None:
    for var in _PROXY_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", _PROXY)
    host, run = _CALLS[call]
    if bypassed:
        # A host the operator lists in NO_PROXY is still dialed directly.
        monkeypatch.setenv("NO_PROXY", host)
    proxies: list[str | None] = []

    with pytest.raises(_Dialed):
        await run(monkeypatch, _Session(proxies))

    assert proxies == [expected]
