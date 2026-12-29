"""Which way the gateway takes to a remote MCP server: direct and pinned, or the HTTP proxy.

A server on this computer or in the private network, and a host ``NO_PROXY`` names, stay
direct. A public name goes through the proxy, which is asked for an address found here; a
name this computer cannot look up is left to the proxy. What the vet refuses without a proxy it refuses with one.
"""

from __future__ import annotations

import asyncio
import functools
import json
import socket
import ssl
import sys
import threading

import aiohttp
import pytest
from connect_proxy_helpers import ConnectProxy, Origin, write_certificate

from kiro_crew import http_proxy, link_unfurl, mcp_oauth_discovery, mcp_remote_route
from kiro_crew.connections import crew_oauth_dcr
from kiro_crew.link_unfurl import UnfurlRejected, UnfurlUnresolved
from kiro_crew.mcp_discovery import McpServerInfo, _probe_cache, _probe_remote
from kiro_crew.mcp_remote_route import route_remote_url

_PASSWORD = "synthetic-pass"
_PROXY = f"http://user:{_PASSWORD}@proxy.example:3128"
_PROBE_RULES = {"allow_any_port": True, "allow_private": True}
_NAMES = {
    "public.example": ["2600:1f14::1", "93.184.216.34"],
    "one.example": ["93.184.216.34"],
    "private.example": ["10.1.2.3"],
    "split.example": ["93.184.216.34", "10.1.2.3"],
    "metadata.example": ["169.254.169.254"],
}


@pytest.fixture(autouse=True)
def _network(_floor_monkeypatch):
    """No proxy settings from the host, and a lookup that knows :data:`_NAMES` alone."""
    for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
        _floor_monkeypatch.delenv(name, raising=False)
        _floor_monkeypatch.delenv(name.upper(), raising=False)
    request = http_proxy.urllib.request
    _floor_monkeypatch.setattr(http_proxy, "_system_proxies", dict)
    _floor_monkeypatch.setattr(request, "getproxies", request.getproxies_environment)
    _floor_monkeypatch.setattr(request, "proxy_bypass", request.proxy_bypass_environment)

    def look_up(host, _port):
        if host not in _NAMES:
            raise OSError("no such name")
        return _NAMES[host]

    _floor_monkeypatch.setattr(link_unfurl, "_default_resolve", look_up)
    _probe_cache.clear()


def _use_proxy(monkeypatch, proxy=_PROXY, no_proxy=""):
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setenv("HTTP_PROXY", proxy)
    monkeypatch.setenv("NO_PROXY", no_proxy)


@pytest.mark.parametrize(
    ("url", "through"),
    [
        ("https://public.example/mcp", True),
        ("https://unknown.example/mcp", True),
        ("https://93.184.216.34/mcp", True),
        ("https://private.example/mcp", False),
        ("https://split.example/mcp", False),
        ("http://public.example/mcp", False),
        ("http://127.0.0.1:8901/mcp", False),
        ("http://10.1.2.3:8901/mcp", False),
        ("https://api.skipped.example/mcp", False),
    ],
)
def test_only_a_public_or_unknown_name_goes_through_the_proxy(monkeypatch, url, through):
    _use_proxy(monkeypatch, no_proxy="skipped.example")
    monkeypatch.setitem(_NAMES, "api.skipped.example", ["93.184.216.34"])
    pinned = []
    monkeypatch.setattr(link_unfurl, "pinned_connector", lambda vetted: pinned.append(vetted))

    route = route_remote_url(url, **_PROBE_RULES)

    assert route.request_options == ({"proxy": _PROXY} if through else {})
    if not through:
        route.connector()
        assert [vetted.url for vetted in pinned] == [url]


@pytest.mark.parametrize("proxy", [None, "socks5://proxy.example:1080"])
def test_without_a_usable_proxy_the_connection_is_pinned(monkeypatch, proxy):
    if proxy:
        _use_proxy(monkeypatch, proxy)
    pinned = []
    monkeypatch.setattr(link_unfurl, "pinned_connector", lambda vetted: pinned.append(vetted))
    route = route_remote_url("https://one.example/mcp", **_PROBE_RULES)
    route.connector()
    assert route.proxy is None
    assert list(pinned[0].addresses) == ["93.184.216.34"]
    with pytest.raises(UnfurlUnresolved):
        route_remote_url("https://unknown.example/mcp", **_PROBE_RULES)


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest",
        "http://169.254.169.254/latest",
        "https://metadata.google.internal/mcp",
        "https://metadata.example/mcp",
        "https://user:pass@public.example/mcp",
        "ftp://public.example/mcp",
        "https://localhostx/mcp",
        "https://printer.local/mcp",
        "https://build.internal/mcp",
        "https://svc.localhost/mcp",
    ],
)
def test_the_proxy_reaches_nothing_the_vet_refuses(monkeypatch, url):
    _use_proxy(monkeypatch)
    with pytest.raises(UnfurlRejected):
        route_remote_url(url, **_PROBE_RULES)


def test_a_caller_that_needs_a_public_host_still_gets_one(monkeypatch):
    _use_proxy(monkeypatch)
    for url in ("https://private.example/x", "https://split.example/x", "https://127.0.0.1/x"):
        with pytest.raises(UnfurlRejected):
            route_remote_url(url)
    with pytest.raises(UnfurlRejected):
        mcp_oauth_discovery._route_discovery_url("http://public.example/x")
    assert mcp_oauth_discovery._route_discovery_url("https://public.example/x").proxy == _PROXY


def test_a_lookup_that_never_answers_counts_as_unknown(monkeypatch):
    _use_proxy(monkeypatch)
    release = threading.Event()
    monkeypatch.setattr(
        mcp_remote_route,  # flake-ok: the lookup waits for release, so no speed matters
        "LOCAL_LOOKUP_SECS",
        0.01,
    )
    monkeypatch.setattr(link_unfurl, "_default_resolve", lambda _h, _p: release.wait() and [])
    try:
        assert route_remote_url("https://slow.example/mcp", **_PROBE_RULES).proxy == _PROXY
    finally:
        release.set()


def test_one_sign_in_waits_once_for_a_host_that_cannot_be_looked_up(monkeypatch):
    """The lookups of one sign-in run inside its time limit; each can take the full wait."""
    from kiro_crew.acp import mcp_sign_in_probe

    _use_proxy(monkeypatch)
    looked_up, fetched = [], []

    def look_up(host, _port):
        looked_up.append(host)
        raise OSError("no such name")

    async def fetch(_session, url, _timeout, **_options):
        fetched.append(url)
        raise ValueError("no document")

    class _Bare:
        status, headers = 401, {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(link_unfurl, "_default_resolve", look_up)
    monkeypatch.setattr(mcp_oauth_discovery, "_get_json", fetch)
    monkeypatch.setattr(aiohttp.ClientSession, "post", lambda *_a, **_k: _Bare())
    assert asyncio.run(mcp_sign_in_probe.asks_for_sign_in("https://far.example/mcp")) is False
    assert len(fetched) == 2
    assert looked_up == ["far.example"]
    # The next sign-in looks again.
    asyncio.run(mcp_sign_in_probe.asks_for_sign_in("https://far.example/mcp"))
    assert looked_up == ["far.example"] * 2


@pytest.mark.parametrize("custom", [False, True])
def test_client_registration_does_not_wait_again_after_discovery(monkeypatch, custom):
    looked_up = []

    def look_up(host, _port):
        looked_up.append(host)
        raise OSError("no such name")

    async def discover(*_args, **_options):
        with pytest.raises(OSError):
            await asyncio.to_thread(mcp_remote_route._bounded_lookup, "far.example", 443)
        return {}, "https://far.example", ""

    async def register(*_args, **_options):
        with pytest.raises(OSError):
            await asyncio.to_thread(mcp_remote_route._bounded_lookup, "far.example", 443)
        return "plan"

    monkeypatch.setattr(link_unfurl, "_default_resolve", look_up)
    monkeypatch.setattr(crew_oauth_dcr, "_discover", discover)
    monkeypatch.setattr(crew_oauth_dcr, "_endpoints", lambda *_a: {})
    monkeypatch.setattr(crew_oauth_dcr, "redirect_uri", lambda: "http://127.0.0.1:1/callback")
    monkeypatch.setattr(crew_oauth_dcr, "_reuse_or_register", register)
    monkeypatch.setattr(
        crew_oauth_dcr, "get_provider", lambda _slug: {"mcp_url": "https://far.example/mcp"}
    )
    store = object()
    made = (
        crew_oauth_dcr.prepare_custom("key", "https://far.example/mcp", {}, store)
        if custom
        else crew_oauth_dcr.prepare("far", store)
    )
    assert asyncio.run(made) == "plan"
    assert looked_up == ["far.example"]


# ---------------------------------------------------------------------------
# The MCP Servers page's check, against a real proxy on loopback
# ---------------------------------------------------------------------------


def _json(body: dict) -> bytes:
    data = json.dumps(body).encode()
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
        b"Content-Length: %d\r\n\r\n" % len(data) + data
    )


_ANSWER = _json(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "tools": [{"name": "notes", "inputSchema": {"type": "object"}}],
        },
    }
)


def _check(url: str) -> McpServerInfo:
    async def run() -> McpServerInfo:
        return await _probe_remote(McpServerInfo(name="far", url=url))

    return asyncio.run(run())


def _trust(monkeypatch, certificate):
    """Connectors behind a proxy that trust *certificate* alone."""
    context = ssl.create_default_context(cafile=str(certificate))
    connector = functools.partial(mcp_remote_route.ProxyConnector, ssl=context)
    monkeypatch.setattr(mcp_remote_route, "ProxyConnector", connector)


def test_the_check_reaches_an_outside_server_through_the_proxy(monkeypatch, tmp_path):
    certificate = write_certificate(tmp_path / "origin.pem", ["unknown.example"])
    _trust(monkeypatch, certificate)
    origin = Origin(certificate, {"/mcp": _ANSWER})
    with origin, ConnectProxy(origin.port, user="user", password=_PASSWORD) as proxy:
        _use_proxy(monkeypatch, f"http://user:{_PASSWORD}@127.0.0.1:{proxy.port}")
        result = _check("https://unknown.example/mcp")
        assert (result.status, result.error) == ("ok", "")
        assert set(proxy.asked) == {"unknown.example:443"}


def test_the_proxy_gets_a_checked_address_when_this_computer_has_one(monkeypatch, tmp_path):
    """The proxy cannot look up a name it never gets; the server still sees its own name."""
    certificate = write_certificate(tmp_path / "origin.pem", ["public.example"])
    _trust(monkeypatch, certificate)
    origin = Origin(certificate, {"/mcp": _ANSWER})
    first, second = "93.184.216.34:443", "[2600:1f14::1]:443"
    with origin, ConnectProxy(origin.port, unreachable=(first,)) as proxy:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        result = _check("https://public.example/mcp")
        assert (result.status, result.error) == ("ok", "")
        # IPv4 first; the next address only when the proxy cannot reach that one.
        assert proxy.asked[:2] == [first, second]
        assert set(proxy.asked) == {first, second}
        assert proxy.named == proxy.asked
        assert set(origin.names) == set(origin.hosts) == {"public.example"}


def test_a_refused_address_is_not_followed_by_the_name(monkeypatch, tmp_path):
    with ConnectProxy(0, user="user", password="other") as proxy:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        assert "HTTP 407" in _check("https://public.example/mcp").error
        assert proxy.asked == ["93.184.216.34:443"]
    every = ("93.184.216.34:443", "[2600:1f14::1]:443")
    with ConnectProxy(0, unreachable=every) as proxy:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        assert "HTTP 502" in _check("https://public.example/mcp").error
        assert tuple(proxy.asked) == every


def test_a_name_with_a_private_answer_is_never_asked_of_the_proxy(monkeypatch):
    dialed = []
    monkeypatch.setattr(link_unfurl, "pinned_connector", lambda vetted: dialed.append(vetted))
    with ConnectProxy(0) as proxy:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        for name in ("private.example", "split.example", "metadata.example"):
            with pytest.raises(UnfurlRejected):
                asyncio.run(mcp_oauth_discovery._fetch_json(f"https://{name}/meta"))
        with pytest.raises(UnfurlRejected):
            route_remote_url("https://metadata.example/mcp", **_PROBE_RULES)
        assert dialed == [] and proxy.asked == []


def test_a_proxy_that_leads_to_another_host_gets_no_request(monkeypatch, tmp_path):
    """Whatever the proxy connects to, the certificate check stops the request."""
    certificate = write_certificate(tmp_path / "origin.pem", ["internal.example"])
    _trust(monkeypatch, certificate)
    with Origin(certificate) as origin, ConnectProxy(origin.port) as proxy:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        result = _check("https://unknown.example/mcp")
        assert result.status == "error"
        assert proxy.asked == ["unknown.example:443"]
        assert origin.hosts == []


@pytest.mark.parametrize("case", ["wrong password", "proxy down"])
def test_a_failing_proxy_is_named_without_its_password(monkeypatch, caplog, case):
    # The port of a client's own connection stays taken and refuses on every system. A
    # bound socket that does not listen refuses on Linux; macOS leaves the caller waiting.
    with (
        socket.create_server(("127.0.0.1", 0)) as listener,
        socket.create_connection(listener.getsockname()) as client,
        ConnectProxy(0, user="user", password="other") as proxy,
    ):
        port = client.getsockname()[1] if case == "proxy down" else proxy.port
        _use_proxy(monkeypatch, f"http://user:{_PASSWORD}@127.0.0.1:{port}")
        with caplog.at_level("DEBUG"):
            result = _check("https://unknown.example/mcp")
            with pytest.raises(ConnectionError) as failed:
                asyncio.run(mcp_oauth_discovery._fetch_json("https://unknown.example/meta"))
            with pytest.raises(crew_oauth_dcr.CrewOAuthError):
                asyncio.run(crew_oauth_dcr._post("https://unknown.example/token", form={}))
        asked = list(proxy.asked)
    assert result.status == "error"
    assert asked == ([] if case == "proxy down" else ["unknown.example:443"] * 3)
    assert f"HTTP proxy http://127.0.0.1:{port}" in result.error
    assert ("HTTP 407" in result.error) == (case == "wrong password")
    for text in (result.error, str(failed.value), caplog.text):
        assert _PASSWORD not in text


@pytest.mark.skipif(sys.version_info < (3, 11), reason="asyncio has no TLS inside TLS before")
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
@pytest.mark.parametrize("genuine", [True, False])
def test_a_tls_proxy_proves_its_own_name_before_it_gets_the_password(
    monkeypatch, tmp_path, host, genuine
):
    served = write_certificate(tmp_path / "origin.pem", ["unknown.example"])
    # The other certificate names the target, never the proxy.
    own = write_certificate(tmp_path / "proxy.pem", [host if genuine else "unknown.example"])
    both = tmp_path / "both.pem"
    both.write_bytes(served.read_bytes() + own.read_bytes())
    _trust(monkeypatch, both)
    with (
        Origin(served, {"/mcp": _ANSWER}) as origin,
        ConnectProxy(origin.port, user="user", password=_PASSWORD, certificate=own) as proxy,
    ):
        _use_proxy(monkeypatch, f"https://user:{_PASSWORD}@{host}:{proxy.port}")
        result = _check("https://unknown.example/mcp")
        assert proxy.ended.wait(30)  # flake-ok: a hang guard; the test passes on the event
        asked = set(proxy.asked)
        assert result.status == ("ok" if genuine else "error"), result.error
        assert asked == ({"unknown.example:443"} if genuine else set())
        assert _PASSWORD not in result.error


def test_a_failure_past_the_proxy_keeps_its_own_text(monkeypatch):
    _use_proxy(monkeypatch)
    route = route_remote_url("https://unknown.example/mcp", **_PROBE_RULES)
    assert route.proxy_failure(aiohttp.ClientPayloadError("cut short")) is None
