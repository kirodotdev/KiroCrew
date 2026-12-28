"""The CSRF barrier and a Crew API bearer sent from another machine.

An app server reaches the gateway through an ingress on another machine: its peer is
not loopback and it sends no ``Origin``. A ``/v1/`` write with ``Authorization: Bearer``
and no session cookie passes the barrier and is judged by the bearer alone; any
request with a session cookie keeps the Origin check, and ``/api/`` is unchanged.

Driven through the real CSRF barrier and token auth on a socket. The first middleware
stands in for the ingress hop: it gives the request a peer on another machine.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _session_token,
    clear_nonces,
)

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import server as server_mod
from kiro_crew.dashboard.token_auth import token_auth_middleware

ANOTHER_MACHINE = "203.0.113.9"
RESPONSES = "/v1/responses"
OWNER_WRITE = "/v1/crew/owner/grants"
DASHBOARD_WRITE = "/api/chat"
CHAT_COMPLETIONS = "/v1/chat/completions"
CSRF_REFUSAL = "CSRF check failed: request origin not allowed."


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The CSRF barrier's denial audits, recorded instead of written to the log."""
    audits: list[str] = []

    async def _fake_audit(caller: str, request: Any, error: str) -> None:
        audits.append(error)

    monkeypatch.setattr(server_mod, "_audit_denied", _fake_audit)
    return audits


@web.middleware
async def _from_another_machine(request: web.Request, handler: Any) -> web.StreamResponse:
    return await handler(request.clone(remote=ANOTHER_MACHINE))


async def _post(
    path: str,
    *,
    bearer: str | None = None,
    cookie: str = "",
    origin: str = "",
    tailnet_direct: Any = None,
    ssm_gate: Any = None,
):
    """``(status, body)`` of a POST from another machine through the real barrier."""

    async def _write(request: web.Request) -> web.Response:
        return web.json_response({"user": request.get("user")})

    holders = {"tailnet_direct": tailnet_direct, "ssm_gate": ssm_gate}
    listeners = {name: holder for name, holder in holders.items() if holder is not None}
    app = web.Application(
        middlewares=[
            _from_another_machine,
            # The holders are passed only when a test names one, as the headless
            # server builds the barrier with none.
            server_mod._make_csrf_middleware("dashboard_user", **listeners),
            token_auth_middleware(),
        ]
    )
    app["allowed_origins"] = {"http://127.0.0.1:5476"}
    app["state"] = SimpleNamespace(owner_id="owner")
    for route in (RESPONSES, OWNER_WRITE, DASHBOARD_WRITE, CHAT_COMPLETIONS):
        app.router.add_post(route, _write)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        headers = {}
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}".rstrip()
        if cookie:
            headers["Cookie"] = cookie
        if origin:
            headers["Origin"] = origin
        resp = await client.post(path, json={}, headers=headers)
        return resp.status, await resp.text()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [RESPONSES, OWNER_WRITE])
async def test_a_valid_bearer_with_no_origin_is_judged_by_its_token(path, refused) -> None:
    status, body = await _post(path, bearer=_session_token("owner"))
    assert status == 200, body
    assert json.loads(body) == {"user": "owner"}
    assert refused == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bearer", ["not-a-token", ""])
async def test_a_bad_bearer_with_no_origin_is_401_from_token_auth(bearer, refused) -> None:
    status, body = await _post(RESPONSES, bearer=bearer)
    assert status == 401
    assert json.loads(body)["error"]["code"] == "invalid_token"
    assert refused == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cookie_name", ["mc_token_5476", "mc_refresh_5476", "mc_token_9999"])
async def test_a_bearer_beside_a_session_cookie_keeps_the_origin_check(
    cookie_name, refused
) -> None:
    session = _session_token("owner")
    status, body = await _post(RESPONSES, bearer=session, cookie=f"{cookie_name}={session}")
    assert (status, body) == (403, CSRF_REFUSAL)
    assert refused and "CSRF check failed" in refused[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["", "https://evil.example"])
async def test_a_cookie_alone_from_another_machine_keeps_the_origin_check(origin, refused) -> None:
    cookie = f"mc_token_5476={_session_token('owner')}"
    assert await _post(OWNER_WRITE, cookie=cookie, origin=origin) == (403, CSRF_REFUSAL)
    assert refused


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [DASHBOARD_WRITE, CHAT_COMPLETIONS])
async def test_a_bearer_outside_the_crew_api_keeps_the_origin_check(path, refused) -> None:
    """``/api/`` and the frozen ``/v1/chat/completions`` read no bearer, so no change."""
    assert await _post(path, bearer=_session_token("owner")) == (403, CSRF_REFUSAL)
    assert refused


class _Listener:
    """A listener gate that owns every request, as on its own port or address."""

    def owns(self, request: web.Request) -> bool:
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listener",
    [
        pytest.param({"tailnet_direct": _Listener()}, id="direct-tailnet-gate"),
        pytest.param(
            {"tailnet_direct": SimpleNamespace(gate=_Listener())}, id="direct-tailnet-ref"
        ),
        pytest.param({"ssm_gate": SimpleNamespace(gate=_Listener())}, id="ssm-ref"),
    ],
)
async def test_a_bearer_on_a_listener_with_its_own_identity_keeps_the_origin_check(
    listener, refused
) -> None:
    """There the listener's own identity admits the request, not the bearer."""
    assert await _post(RESPONSES, bearer="not-a-token", **listener) == (403, CSRF_REFUSAL)
    assert refused


@pytest.mark.asyncio
async def test_a_bearer_a_relay_delivered_keeps_the_origin_check(monkeypatch, refused) -> None:
    monkeypatch.setattr(server_mod, "published_relay_caller", lambda request: object())
    assert await _post(RESPONSES, bearer="not-a-token") == (403, CSRF_REFUSAL)
    assert refused


@pytest.mark.asyncio
async def test_a_bearer_beside_listeners_it_did_not_arrive_on_is_judged_by_its_token(
    refused,
) -> None:
    class _Elsewhere:
        def owns(self, request: web.Request) -> bool:
            return False

    status, body = await _post(
        RESPONSES,
        bearer="not-a-token",
        tailnet_direct=SimpleNamespace(gate=_Elsewhere()),
        ssm_gate=SimpleNamespace(gate=None),
    )
    assert status == 401 and json.loads(body)["error"]["code"] == "invalid_token"
    assert refused == []


def test_another_scheme_is_not_a_bearer() -> None:
    from token_auth_helpers import _make_request

    basic = _make_request(path=RESPONSES, headers={"Authorization": "Basic b3duZXI6eA=="})
    assert crew_api_auth.bearer_without_session_cookie(basic) is False
    bearer = _make_request(path=RESPONSES, headers={"Authorization": "Bearer abc"})
    assert crew_api_auth.bearer_without_session_cookie(bearer) is True
