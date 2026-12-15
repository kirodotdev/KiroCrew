"""A header an entry or proxy can add never changes who a Crew API caller is.

A caller on another machine reaches the loopback gateway through an entry in front
of it: a reverse proxy, an internal load balancer, a private link. Such an entry can
add headers, and so can any client that talks to the gateway directly. These tests
pin, for each kind of caller on ``/v1`` (no credential, the owner's bearer, an app's
grant token, the owner's cookie), on the gateway's own port and on the entry port,
that no such header:

* changes the identity the handler sees,
* turns a forwarded or remote caller into a local one or into the owner, or
* lifts a refusal.

A header may only take something away: a forwarding header makes a request
forwarded, and a forwarded app grant token is refused. The tests also pin that the
gateway binds ``127.0.0.1`` by default and when headless.

The socket tests run the real front of the chain (relay-path rule, relay-header
strip, entry gate, token auth) before the real Crew API routes, over loopback, as
``test_entry_gate`` builds it. An inner layer records the identity each request that
reaches a handler carries.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDict
from test_crew_api_app_credential import (  # noqa: F401 -- fixtures register by import
    _grant,
    audit,
    clock,
    store,
)
from test_entry_gate import _two_ports
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _session_token,
    clear_nonces,
)

from kiro_crew.dashboard import crew_api_auth, entry_gate, headless, urls
from kiro_crew.dashboard.origin import is_direct_local_request, is_proxied_request
from kiro_crew.dashboard.routes import local_authorization as oauth_routes
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware

OWNER = "owner"
MODELS = "/v1/models"
OWNER_ROUTE = "/v1/crew/owner/grants"

#: Headers that say a proxy forwarded the request. Each one, in any spelling, makes
#: the request forwarded, so it is never direct local.
_FORWARDING = [
    pytest.param([("X-Forwarded-For", "127.0.0.1")], id="xff-127.0.0.1"),
    pytest.param([("X-Forwarded-For", "::1")], id="xff-ipv6-loopback"),
    pytest.param([("X-Forwarded-For", "::ffff:127.0.0.1")], id="xff-ipv4-mapped-loopback"),
    pytest.param([("X-Forwarded-For", "203.0.113.7")], id="xff-remote"),
    pytest.param([("X-Forwarded-For", "")], id="xff-empty"),
    pytest.param(
        [("X-Forwarded-For", "127.0.0.1"), ("X-Forwarded-For", "127.0.0.1")], id="xff-twice"
    ),
    pytest.param([("x-FORWARDED-for", "127.0.0.1")], id="xff-mixed-case"),
    pytest.param([("X-Real-IP", "127.0.0.1")], id="x-real-ip"),
    pytest.param([("Forwarded", 'for="[::1]";proto=https')], id="forwarded-ipv6"),
    pytest.param([("Forwarded", "for=127.0.0.1")], id="forwarded"),
    pytest.param([("X-Forwarded-Host", "localhost")], id="x-forwarded-host"),
    pytest.param([("X-Forwarded-Proto", "https")], id="x-forwarded-proto"),
]

#: Headers that carry no forwarding meaning here, including every header the code
#: base reads to name a caller somewhere else (a tailnet login, a relay person, an
#: agent session, an internal caller, an app proxy's principal). None of them names
#: a Crew API caller.
_NAMING = [
    pytest.param([("Via", "1.1 entry-proxy")], id="via"),
    pytest.param([("Host", "localhost")], id="host-localhost"),
    pytest.param([("Host", "[::1]")], id="host-ipv6-loopback"),
    pytest.param([("Tailscale-User-Login", "owner@example.com")], id="tailscale-login"),
    pytest.param([("X-Forwarded-User", OWNER)], id="x-forwarded-user"),
    pytest.param([("X-Remote-User", OWNER)], id="x-remote-user"),
    pytest.param([("X-Kiro-Relay-User", OWNER)], id="relay-user"),
    pytest.param([("X-Kiro-Entry-User", OWNER)], id="entry-user"),
    pytest.param([("X-Session-Key", "chat-1")], id="x-session-key"),
    pytest.param([("X-Session-Token", "not-a-session-token")], id="x-session-token"),
    pytest.param([("X-Internal-Caller", OWNER)], id="x-internal-caller"),
    pytest.param([("X-KiroCrew-Principal", OWNER)], id="app-proxy-principal"),
    pytest.param([("X-KiroCrew-Proxy", "1:forged")], id="app-proxy-signature"),
]

_EVERY = _FORWARDING + _NAMING


def _bearer(token: str) -> list[tuple[str, str]]:
    return [("Authorization", f"Bearer {token}")]


@pytest_asyncio.fixture
async def gateway(monkeypatch, store):  # noqa: F811 -- fixtures imported from main's tests
    """The gateway's own port and the entry port, recording each caller a handler sees."""
    seen: list[tuple[str, str]] = []

    @web.middleware
    async def _record(request: web.Request, handler):
        seen.append((str(request.get("user", "")), str(request.get("app", ""))))
        return await handler(request)

    async for served in _two_ports(monkeypatch, token_auth_middleware(), inner=(_record,)):
        served.seen = seen
        yield served


async def _call(gateway, path: str, headers, *, entry: bool, cookie: str = ""):
    """``(status, caller the handler saw or None)`` for one request."""
    gateway.seen.clear()
    sent = CIMultiDict(headers)
    if cookie:
        port = gateway.entry_port if entry else gateway.client.port
        sent.add("Cookie", f"mc_token_{port}={cookie}")
    resp = await gateway.send(path, entry=entry, headers=sent)
    await resp.read()
    return resp.status, (gateway.seen[-1] if gateway.seen else None)


# ── no credential ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [False, True], ids=["gateway-port", "entry-port"])
@pytest.mark.parametrize("path", [MODELS, OWNER_ROUTE])
@pytest.mark.parametrize("headers", _EVERY)
async def test_no_credential_is_refused_whatever_header_it_carries(
    gateway, headers, path, entry
) -> None:
    status, seen = await _call(gateway, path, headers, entry=entry)
    assert seen is None
    assert status in (400, 401, 403)


# ── the owner's bearer ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [MODELS, OWNER_ROUTE])
@pytest.mark.parametrize("headers", _EVERY)
async def test_the_owners_bearer_stays_the_owner_on_the_gateway_port(
    gateway, headers, path
) -> None:
    token = _session_token(OWNER)
    assert await _call(gateway, path, _bearer(token), entry=False) == (200, (OWNER, ""))
    assert await _call(gateway, path, _bearer(token) + headers, entry=False) == (
        200,
        (OWNER, ""),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _EVERY)
async def test_the_owners_bearer_stays_the_owner_and_owner_routes_stay_shut_on_the_entry_port(
    gateway, headers
) -> None:
    token = _session_token(OWNER)
    host = [] if any(name.lower() == "host" for name, _ in headers) else [("Host", "127.0.0.1")]
    sent = _bearer(token) + host + headers
    assert await _call(gateway, MODELS, sent, entry=True) == (200, (OWNER, ""))
    status, seen = await _call(gateway, OWNER_ROUTE, sent, entry=True)
    assert (status, seen) == (403, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _NAMING)
async def test_a_header_naming_the_owner_does_not_make_an_app_session_the_owner(
    gateway, monkeypatch, headers
) -> None:
    """An installed app's own session token stays that app, and owner-only refuses it."""
    monkeypatch.setattr("kiro_crew.dashboard.token_auth._app_api_allowlist", lambda name: (MODELS,))
    token = generate_token("local-app", app="file-explorer")
    plain = await _call(gateway, MODELS, _bearer(token), entry=False)
    named = await _call(gateway, MODELS, _bearer(token) + headers, entry=False)
    assert plain == named == (403, ("local-app", "file-explorer"))


# ── an app's grant token ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _NAMING)
async def test_a_grant_token_keeps_its_own_caller_beside_a_naming_header(
    gateway, store, clock, headers  # noqa: F811 -- fixtures imported from main's tests
) -> None:
    tokens = _grant(store, clock)
    caller = (f"app:{tokens['grant_id']}", f"local-grant:{tokens['grant_id']}")
    sent = _bearer(tokens["access_token"])
    assert await _call(gateway, MODELS, sent, entry=False) == (200, caller)
    assert await _call(gateway, MODELS, sent + headers, entry=False) == (200, caller)
    # Never the owner: the Owner routes refuse it with or without the header.
    for extra in ([], headers):
        status, seen = await _call(gateway, OWNER_ROUTE, sent + extra, entry=False)
        assert (status, seen) == (403, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _FORWARDING)
async def test_a_forwarded_grant_token_is_refused_and_never_lifted(
    gateway, store, clock, headers  # noqa: F811 -- fixtures imported from main's tests
) -> None:
    """A forwarding header takes the grant token's admission away; it never adds one."""
    tokens = _grant(store, clock)
    sent = _bearer(tokens["access_token"])
    assert (await _call(gateway, MODELS, sent, entry=False))[0] == 200
    assert await _call(gateway, MODELS, sent + headers, entry=False) == (401, None)
    assert await _call(gateway, OWNER_ROUTE, sent + headers, entry=False) == (401, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [pytest.param([], id="no-header"), *_EVERY])
async def test_a_grant_token_on_the_entry_port_is_refused_whatever_header_it_carries(
    gateway, store, clock, headers  # noqa: F811 -- fixtures imported from main's tests
) -> None:
    tokens = _grant(store, clock)
    host = [] if any(name.lower() == "host" for name, _ in headers) else [("Host", "127.0.0.1")]
    sent = _bearer(tokens["access_token"]) + host + headers
    for path in (MODELS, OWNER_ROUTE):
        status, seen = await _call(gateway, path, sent, entry=True)
        assert seen is None
        assert status in (401, 403)


# ── the owner's cookie ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _EVERY)
async def test_the_owners_cookie_stays_the_owner_and_is_no_credential_on_the_entry_port(
    gateway, headers
) -> None:
    cookie = _session_token(OWNER)
    assert await _call(gateway, MODELS, [], entry=False, cookie=cookie) == (200, (OWNER, ""))
    status, seen = await _call(gateway, MODELS, headers, entry=False, cookie=cookie)
    assert seen in (None, (OWNER, ""))
    if seen is None:
        # A forwarding header may take the cookie's session away; it gives no other.
        assert status in (401, 403)
    host = [] if any(name.lower() == "host" for name, _ in headers) else [("Host", "127.0.0.1")]
    status, seen = await _call(gateway, MODELS, host + headers, entry=True, cookie=cookie)
    assert (status, seen) == (401, None)


# ── local authorization, which issues grant tokens ───────────────────────────

_OAUTH_ROUTES = [
    ("GET", "/.well-known/oauth-authorization-server"),
    ("GET", "/oauth/authorize"),
    ("POST", "/oauth/token"),
    ("POST", "/oauth/revoke"),
]


@pytest_asyncio.fixture
async def oauth(store, monkeypatch):  # noqa: F811 -- fixtures imported from main's tests
    """A client of the four local authorization routes, over loopback."""
    monkeypatch.setattr(oauth_routes, "sel", lambda: Mock(spec=["log_api_access"]))
    app = web.Application()
    app["allowed_origins"] = set()
    oauth_routes.register(app)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield client


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _FORWARDING)
async def test_a_forwarded_caller_is_never_served_local_authorization(oauth, headers) -> None:
    """No grant is asked for, issued or revoked for a caller a proxy forwarded."""
    plain = await oauth.get(_OAUTH_ROUTES[0][1])
    assert plain.status == 200
    for method, path in _OAUTH_ROUTES:
        answer = await oauth.request(method, path, headers=CIMultiDict(headers))
        assert answer.status == 404, path
        assert (await answer.json())["error"] == "not_found"


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", _NAMING)
async def test_a_naming_header_does_not_change_what_local_authorization_answers(
    oauth, headers
) -> None:
    # The metadata names the issuer by the Host the client used; nothing else may move.
    names_host = any(name.lower() == "host" for name, _ in headers)
    for method, path in _OAUTH_ROUTES:
        plain = await oauth.request(method, path)
        named = await oauth.request(method, path, headers=CIMultiDict(headers))
        assert named.status == plain.status, path
        if not names_host:
            assert await named.read() == await plain.read(), path


# ── what the gateway reads from the peer, not from a header ──────────────────


@pytest.mark.parametrize(
    "remote",
    ["203.0.113.7", "::ffff:203.0.113.7", "fe80::1", "10.0.0.5", "169.254.169.254"],
)
@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "localhost"},
        {"Host": "127.0.0.1:5476"},
        {"Host": "[::1]:5476"},
        {"Host": "localhost", "X-Forwarded-For": "127.0.0.1"},
        {"Host": "localhost", "X-Real-IP": "::1"},
    ],
)
def test_a_header_naming_loopback_from_a_remote_peer_is_never_local(remote, headers) -> None:
    request = _make_request(path=MODELS, remote=remote, headers=headers)
    request.get = lambda key, default=None: default
    assert is_direct_local_request(request) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", ["203.0.113.7", "::ffff:203.0.113.7", "10.0.0.5"])
async def test_a_grant_token_from_a_remote_peer_naming_localhost_is_refused(
    store, clock, remote  # noqa: F811 -- fixtures imported from main's tests
) -> None:
    tokens = _grant(store, clock)
    request = _make_request(
        path=MODELS,
        remote=remote,
        headers={"Host": "localhost", "Authorization": f"Bearer {tokens['access_token']}"},
    )
    request.get = lambda key, default=None: default
    assert await crew_api_auth.judge_app_credential(request, tokens["access_token"]) is None


@pytest.mark.parametrize("remote", ["127.0.0.1", "127.0.0.2", "::1", "0:0:0:0:0:0:0:1"])
def test_every_loopback_peer_spelling_without_a_forwarding_header_is_local(remote) -> None:
    request = _make_request(path=MODELS, remote=remote, headers={"Host": "localhost"})
    request.get = lambda key, default=None: default
    assert is_direct_local_request(request) is True
    assert is_proxied_request(request) is False


# ── the bind ──────────────────────────────────────────────────────────────────


def test_the_gateway_binds_loopback_by_default(monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_BIND", raising=False)
    assert urls.is_local_only("", slack_connected=False) is True
    assert urls.is_local_only("", slack_connected=True) is True
    assert urls.bind_address_for(True) == "127.0.0.1"


@pytest.mark.parametrize("configured", ["0.0.0.0", "::", "10.0.0.5", "127.0.0.1"])
def test_a_headless_gateway_binds_loopback_whatever_is_configured(configured) -> None:
    assert headless.bind_address(True, configured) == "127.0.0.1"


@pytest.mark.parametrize("typo", ["0.0.0", "all", "localhost", "*"])
def test_a_bind_override_that_is_no_address_binds_loopback(monkeypatch, typo) -> None:
    monkeypatch.setenv("KIROCREW_BIND", typo)
    assert urls.bind_address_for(True) == "127.0.0.1"


def test_the_entry_port_binds_only_loopback() -> None:
    assert entry_gate.BIND_ADDRESS == "127.0.0.1"
    assert entry_gate.IPV6_BIND_ADDRESS == "::1"
