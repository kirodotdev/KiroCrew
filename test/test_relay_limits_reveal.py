"""The relay refuses the redacted-value reveal to every relayed caller.

``POST /api/security/redacted-value`` hands back the original credential behind a
redacted chat value. The relay admits a relayed owner as the machine owner, and the
reveal gate checks ownership only, so the relay's own table has to hold the route
local: a credential that reached a second device would outlive the relay session.
The relayed-pane table already denies it (``instance_pane_route_class``).

The routes that write a credential (connection mints, an MCP client secret, a cron
job's secrets, the Kiro API key, the Tailscale credential and invites, and the
sign-in link status) are held local the same way (TT P600189833). The agent config
and file-download reads are not.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_kiro_relay_caller_identity import (
    OWNER,
    TEAMMATE,
    _app,
    _personal,
    _relayed,
    _team,
)
from token_auth_helpers import clear_nonces  # noqa: F401 -- the autouse fixture registers by import

from kiro_crew.dashboard.handlers import redacted_reveal
from kiro_crew.dashboard.kiro_relay import limits
from kiro_crew.dashboard.kiro_relay.caller import RelayCaller, RelayCallerKind
from kiro_crew.dashboard.kiro_relay.ingress import (
    RELAY_INGRESS_APP_KEY,
    relay_ingress_middleware,
)
from kiro_crew.dashboard.relay_headers import relay_header_strip_middleware
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware
from kiro_crew.security import reveal_store

_REVEAL = "/api/security/redacted-value"
_SLOT = "slot-relay"
_VALUE = "value-kept-for-the-owner"


def _owner() -> RelayCaller:
    return RelayCaller(kiro_user_id=OWNER, kind=RelayCallerKind.OWNER)


@pytest.mark.parametrize("path", [_REVEAL, _REVEAL + "/"])
def test_the_reveal_route_is_a_local_credential_route(path: str) -> None:
    got = limits.remote_limit_for(path, {}, _owner(), strict_internal_paths=())
    assert got == limits.LOCAL_CREDENTIAL


@pytest.mark.parametrize(
    "path",
    [
        "/api/chat",
        "/api/security/credential-redaction",
        "/api/security/redacted-values",
        "/api/security",
    ],
)
def test_ordinary_routes_next_to_it_stay_open(path: str) -> None:
    assert limits.remote_limit_for(path, {}, _owner(), strict_internal_paths=()) is None


_SECRET_WRITES = [
    "/api/auth/mobile-link/status",
    "/api/connections/mint",
    "/api/connections/premint",
    "/api/mcp/client-secret",
    "/api/mcp/client-secret/clear",
    "/api/crons/job-1/secrets",
    "/api/kas-login/api-key",
    "/api/shared-crew/tailscale/credential",
    "/api/shared-crew/tailscale/invites",
    "/api/shared-crew/tailscale/invites/inv-1",
    "/api/shared-crew/tailscale/invites/inv-1/resend",
]


@pytest.mark.parametrize("path", _SECRET_WRITES + [p + "/" for p in _SECRET_WRITES])
def test_secret_writing_routes_are_local_credential_routes(path: str) -> None:
    got = limits.remote_limit_for(path, {}, _owner(), strict_internal_paths=())
    assert got == limits.LOCAL_CREDENTIAL


@pytest.mark.parametrize(
    "path",
    [
        # Out of scope for P600189833: reads, and writes that store nothing.
        "/api/agent/config",
        "/api/file-download",
        "/api/kas-login",
        "/api/kas-login/api-key/remove",
        "/api/crons/job-1",
        "/api/crons/job-1/secrets/extra",
        "/api/connections",
        "/api/connections/mintx",
        "/api/mcp/client-secrets",
        "/api/shared-crew/tailscale/avatars",
        "/api/shared-crew/tailscale/invites/inv-1/other",
    ],
)
def test_routes_next_to_the_secret_writes_stay_open(path: str) -> None:
    assert limits.remote_limit_for(path, {}, _owner(), strict_internal_paths=()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("crew", ["personal", "team"])
async def test_a_relayed_caller_is_refused_the_reveal_with_the_typed_code(crew: str) -> None:
    ingress, user = (_personal(), OWNER) if crew == "personal" else (_team(), TEAMMATE)
    async with TestClient(TestServer(_app(ingress))) as client:
        resp = await client.post(_REVEAL, json={}, headers=_relayed(ingress, user))
        assert resp.status == 403
        assert (await resp.json())["code"] == limits.LOCAL_CREDENTIAL.code
        # The relayed owner keeps the redaction setting itself.
        resp = await client.get(
            "/api/security/credential-redaction", headers=_relayed(ingress, user)
        )
        assert resp.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/connections/premint"),
        ("POST", "/api/mcp/client-secret"),
        ("PUT", "/api/crons/job-1/secrets"),
        ("POST", "/api/kas-login/api-key"),
        ("POST", "/api/shared-crew/tailscale/credential"),
        ("POST", "/api/auth/mobile-link/status"),
    ],
)
async def test_a_relayed_owner_is_refused_a_secret_write_and_the_local_owner_is_not(
    method: str, path: str
) -> None:
    ingress = _personal()
    async with TestClient(TestServer(_app(ingress))) as client:
        resp = await client.request(method, path, json={}, headers=_relayed(ingress, OWNER))
        assert resp.status == 403
        assert (await resp.json())["code"] == limits.LOCAL_CREDENTIAL.code

        token = generate_token("local-app", ttl_seconds=300)  # flake-ok: token lifetime, not a wait
        resp = await client.request(method, path, params={"token": token}, json={})
        assert resp.status == 200


@pytest.fixture
def _stored_value(monkeypatch: pytest.MonkeyPatch) -> str:
    store = reveal_store.RevealStore()
    monkeypatch.setattr(reveal_store, "STORE", store)
    monkeypatch.setattr(redacted_reveal, "_audit", lambda **_kw: True)
    handle = store.stash(_VALUE, scope=_SLOT)
    assert handle
    return handle


def _reveal_app(ingress) -> web.Application:
    """The real reveal handler behind the gateway's relay and token-auth layers."""
    app = web.Application(
        middlewares=[
            relay_ingress_middleware(strict_internal_paths=_STRICT_INTERNAL_API_PATHS),
            relay_header_strip_middleware,
            token_auth_middleware(port=5476),
        ]
    )
    app["state"] = SimpleNamespace(owner_id="")
    app["allowed_origins"] = set()
    app[RELAY_INGRESS_APP_KEY] = ingress
    app.router.add_post(_REVEAL, redacted_reveal.api_owner_value_reveal)
    return app


@pytest.mark.asyncio
async def test_the_local_owner_still_reveals_and_the_relayed_owner_does_not(
    _stored_value: str,
) -> None:
    ingress = _personal()
    body = {"slot": _SLOT, "id": _stored_value}
    async with TestClient(TestServer(_reveal_app(ingress))) as client:
        resp = await client.post(_REVEAL, json=body, headers=_relayed(ingress, OWNER))
        assert resp.status == 403
        assert (await resp.json())["code"] == limits.LOCAL_CREDENTIAL.code

        token = generate_token("local-app", ttl_seconds=300)  # flake-ok: token lifetime, not a wait
        resp = await client.post(_REVEAL, params={"token": token}, json=body)
        assert resp.status == 200
        assert (await resp.json())["value"] == _VALUE
