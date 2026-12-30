"""The owner's own request through ``tailscale serve`` needs no token.

Every request goes through the real ``token_auth_middleware``. The Tailscale
daemon is mocked at ``tailnet._run_json_detail`` and the kernel proof that the
loopback client is the daemon at ``tailnet.loopback_client_is_daemon``, so no
test runs a real ``tailscale`` binary or inspects a real socket.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from app_token_records import mark_apps_live
from multidict import CIMultiDict

from kiro_crew.dashboard import (
    tailnet,
    tailnet_direct,
    tailnet_localapi,
    tailnet_owner,
    tailnet_proxy_proof,
    tailnet_serve,
    tailnet_serve_owner,
)
from kiro_crew.dashboard.tailnet import TailnetTrust
from kiro_crew.dashboard.tailnet_direct import DirectGate, SelfNode
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware
from kiro_crew.shared_crew import people
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, Provenance
from kiro_crew.testing.wait import await_until

_REAL_TCP_FORWARDS_TO = tailnet_serve.tcp_forwards_to
_REAL_PROVES_HOLDER = tailnet_proxy_proof.proves_holder
OWNER_LOGIN = "owner@example.com"
TOKEN_TTL_SECS = 86_400
TRUST = TailnetTrust(
    trust_identity=True,
    allowed_logins=(OWNER_LOGIN, "bob@example.com", "tagged-devices"),
    pin_scope="login",
)
ADDRS = {
    "100.64.0.1": (OWNER_LOGIN, "crew.tail.ts.net."),
    "100.64.0.5": (OWNER_LOGIN, "owner-phone.tail.ts.net."),
    "100.64.0.6": (OWNER_LOGIN.upper(), "owner-ipad.tail.ts.net."),
    "100.64.0.7": ("bob@example.com", "bob-laptop.tail.ts.net."),
    "100.64.0.8": ("tagged-devices", "ci-runner.tail.ts.net."),
    "100.64.0.10": ("carol@example.com", "carol.tail.ts.net."),
}
OWNER = SelfNode(
    addresses=("100.64.0.1",),
    login=OWNER_LOGIN,
    user_id="11",
    dns_name="crew.tail.ts.net",
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, _floor_monkeypatch):
    import kiro_crew.dashboard.revocation_gen as rg
    import kiro_crew.dashboard.token_auth as ta

    monkeypatch = _floor_monkeypatch
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    mark_apps_live(monkeypatch)
    monkeypatch.setattr(rg, "_gen", 0)
    monkeypatch.setattr(ta, "_revoked_store_singleton", None)
    monkeypatch.setattr(tailnet, "IS_POSIX", True)
    ta._state.clear_all()
    ta._app_perms_cache.clear()
    tailnet._whois_cache.clear()
    people.reset_for_tests()

    def whois(argv: list[str]) -> tuple[Any, bool]:
        hit = ADDRS.get(argv[-1])
        if hit is None:
            return None, False
        return {"Node": {"Name": hit[1]}, "UserProfile": {"LoginName": hit[0]}}, False

    monkeypatch.setattr(tailnet, "_run_json_detail", MagicMock(side_effect=whois))
    monkeypatch.setattr(tailnet, "loopback_client_is_daemon", lambda *_a: True)
    monkeypatch.setattr(tailnet_proxy_proof, "proves_holder", lambda: True)
    # Serve reaches the gateway through its HTTP handler.
    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", lambda _port: False)
    monkeypatch.setattr(tailnet_localapi, "status", lambda: tailnet_localapi.Answer({}, "test"))
    monkeypatch.setattr(tailnet_direct, "parse_status", lambda _data: OWNER)
    yield
    ta._state.clear_all()
    tailnet._whois_cache.clear()
    people.reset_for_tests()


def _gate(**kw: Any) -> DirectGate:
    return DirectGate(owner=OWNER, port=5476, allowed_logins=(OWNER_LOGIN,), **kw)


def _request(
    *,
    ip: str = "100.64.0.5",
    token: str = "",
    path: str = "/api/whoami",
    method: str = "GET",
    headers: list[tuple[str, str]] | None = None,
    cookies: dict[str, str] | None = None,
) -> Any:
    """A request double that stores items, so what the middleware set is readable."""
    req = MagicMock(spec=web.Request)
    store: dict[str, Any] = {}
    req.__setitem__.side_effect = store.__setitem__
    req.__getitem__.side_effect = store.__getitem__
    req.__contains__.side_effect = store.__contains__
    req.get.side_effect = store.get
    req.path = path
    req.method = method
    req.query = {"token": token} if token else {}
    req.cookies = cookies or {}
    req.remote = "127.0.0.1"
    req.headers = CIMultiDict([("X-Forwarded-For", ip), *(headers or [])])
    req.store = store
    return req


async def _handler(request: web.Request) -> web.Response:
    return web.Response(text="ok")


def _mw(**kw: Any) -> Any:
    kw.setdefault("tailnet_trust", TRUST)
    kw.setdefault("tailnet_direct", _gate())
    return token_auth_middleware(**kw)


@pytest.mark.asyncio
async def test_the_owner_through_serve_is_admitted_without_a_token():
    req = _request()
    resp = await _mw()(req, _handler)
    assert resp.status == 200
    assert req.store["auth_tailnet_direct"] is True
    assert req.store["auth_token"] == ""
    assert req.store["app"] == ""
    assert req.store["is_dashboard_user"] is True
    assert req.store[tailnet_owner.OWNER_WHOIS_REQUEST_KEY] is True
    actor = req.store[ACTOR_REQUEST_KEY]
    assert actor.principal.provenance is Provenance.TAILSCALE_SERVE
    assert actor.principal.display.login == OWNER_LOGIN


@pytest.mark.asyncio
async def test_the_owner_login_is_matched_without_regard_to_case():
    req = _request(ip="100.64.0.6")
    assert (await _mw()(req, _handler)).status == 200
    assert req.store["auth_tailnet_direct"] is True


@pytest.mark.asyncio
async def test_a_stale_cookie_does_not_stop_the_owner():
    req = _request(cookies={"mc_token_5476": "not-a-valid-session"})
    assert (await _mw()(req, _handler)).status == 200
    assert req.store["auth_tailnet_direct"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("ip", ["100.64.0.7", "100.64.0.8", "100.64.0.10"])
async def test_anyone_else_on_the_tailnet_still_needs_a_token(ip):
    req = _request(ip=ip)
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_tagged_node_is_never_the_owner_even_when_the_owner_login_is_tagged(monkeypatch):
    tagged_owner = SelfNode(addresses=("100.64.0.1",), login="tagged-devices", user_id="11")
    monkeypatch.setattr(tailnet_direct, "parse_status", lambda _data: tagged_owner)
    req = _request(ip="100.64.0.8")
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_an_owner_without_a_user_id_is_not_known_and_gets_no_arm(monkeypatch):
    unknown = SelfNode(addresses=("100.64.0.1",), login=OWNER_LOGIN, user_id="")
    monkeypatch.setattr(tailnet_direct, "parse_status", lambda _data: unknown)
    req = _request()
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_client_the_kernel_does_not_prove_is_the_daemon_needs_a_token(monkeypatch):
    monkeypatch.setattr(tailnet, "loopback_client_is_daemon", lambda *_a: False)
    req = _request()
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_without_the_direct_listener_there_is_no_arm():
    req = _request()
    assert (await _mw(tailnet_direct=None)(req, _handler)).status in (401, 403)


@pytest.mark.asyncio
async def test_without_identity_trust_there_is_no_arm():
    off = TailnetTrust(trust_identity=False, allowed_logins=(OWNER_LOGIN,), pin_scope="login")
    req = _request()
    assert (await _mw(tailnet_trust=off)(req, _handler)).status in (401, 403)


@pytest.mark.asyncio
async def test_without_an_allowlist_there_is_no_arm():
    none = TailnetTrust(trust_identity=True, allowed_logins=(), pin_scope="login")
    req = _request()
    assert (await _mw(tailnet_trust=none)(req, _handler)).status in (401, 403)


@pytest.mark.asyncio
async def test_an_owner_login_the_allowlist_omits_needs_a_token():
    other = TailnetTrust(
        trust_identity=True, allowed_logins=("bob@example.com",), pin_scope="login"
    )
    req = _request()
    assert (await _mw(tailnet_trust=other)(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_without_the_preview_there_is_no_arm(monkeypatch):
    monkeypatch.delenv("KIROCREW_SHARED_CREW_PREVIEW", raising=False)
    req = _request()
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_an_app_token_keeps_its_own_scope():
    app_token = generate_token("local-app", TOKEN_TTL_SECS, app="notes")
    req = _request(token=app_token, path="/api/other")
    await _mw()(req, _handler)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_an_internal_secret_keeps_the_machine_to_machine_check():
    req = _request(headers=[("X-Internal-Secret", "nope")])
    resp = await _mw()(req, _handler)
    assert "auth_tailnet_direct" not in req.store
    assert resp.status in (401, 403)


@pytest.mark.asyncio
async def test_a_strict_internal_path_keeps_its_own_check():
    req = _request(path="/api/internal/x")
    resp = await _mw(internal_paths=frozenset({"/api/internal/x"}))(req, _handler)
    assert "auth_tailnet_direct" not in req.store
    assert resp.status in (401, 403)


@pytest.mark.asyncio
async def test_an_irreversible_action_needs_the_confirmation_header():
    req = _request(path="/api/sessions", method="DELETE")
    resp = await _mw()(req, _handler)
    assert resp.status == 428
    assert "auth_tailnet_direct" not in req.store

    ok = _request(
        path="/api/sessions",
        method="DELETE",
        headers=[(tailnet_owner.CONFIRM_HEADER, tailnet_owner.CONFIRM_VALUE)],
    )
    assert (await _mw()(ok, _handler)).status == 200


@pytest.mark.asyncio
async def test_a_token_free_request_cannot_mint_a_bearer_link():
    from kiro_crew.dashboard.handlers import _shared_access

    req = _request()
    await _mw()(req, _handler)
    carried, ttl = _shared_access._caller_bounds(req)
    assert ttl == 0
    assert carried == {"no_refresh": "1"}


@pytest.mark.asyncio
async def test_the_owner_is_admitted_on_a_mixed_internal_path():
    mw = _mw(
        internal_paths=frozenset({"/api/chat", "/api/internal/x"}),
        mixed_internal_paths=frozenset({"/api/chat"}),
    )
    req = _request(path="/api/chat")
    assert (await mw(req, _handler)).status == 200
    assert req.store["auth_tailnet_direct"] is True
    assert req.store[tailnet_owner.OWNER_WHOIS_REQUEST_KEY] is True


@pytest.mark.asyncio
async def test_anyone_else_is_refused_on_a_mixed_internal_path():
    mw = _mw(mixed_internal_paths=frozenset({"/api/chat"}))
    req = _request(ip="100.64.0.7", path="/api/chat")
    assert (await mw(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_an_irreversible_action_on_a_mixed_path_needs_the_confirmation_header():
    mw = _mw(mixed_internal_paths=frozenset({"/api/sessions"}))
    req = _request(path="/api/sessions", method="DELETE")
    assert (await mw(req, _handler)).status == 428


@pytest.mark.asyncio
async def test_a_strict_internal_path_is_never_the_owners_without_a_cookie():
    mw = _mw(internal_paths=frozenset({"/api/internal/x"}))
    req = _request(path="/api/internal/x")
    assert (await mw(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_crew_api_request_with_a_bearer_keeps_its_own_rules():
    req = _request(path="/v1/whoami", headers=[("Authorization", "Bearer not-an-app-token")])
    resp = await _mw()(req, _handler)
    assert resp.status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_crew_api_request_with_a_query_token_keeps_its_own_rules():
    req = _request(path="/v1/whoami", token="anything")
    resp = await _mw()(req, _handler)
    assert resp.status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_the_owner_with_no_credential_reaches_a_crew_api_route_the_dashboard_calls():
    req = _request(path="/v1/crew/owner/bots")
    assert (await _mw()(req, _handler)).status == 200
    assert req.store["auth_tailnet_direct"] is True


@pytest.mark.asyncio
async def test_a_valid_sign_in_link_stays_with_the_token_flow():
    req = _request(token=generate_token("local-app", TOKEN_TTL_SECS))
    assert (await _mw()(req, _handler)).status == 200
    assert "auth_tailnet_direct" not in req.store
    assert req.store["auth_from_query_token"] is True


@pytest.mark.asyncio
async def test_a_process_dialling_this_machines_own_name_is_not_the_owner():
    req = _request(ip="100.64.0.1")
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_partly_unreadable_identity_policy_falls_back_to_the_token_flow():
    degraded = TailnetTrust(
        trust_identity=True,
        allowed_logins=(OWNER_LOGIN,),
        pin_scope="login",
        identity_unknown=True,
    )
    req = _request()
    assert (await _mw(tailnet_trust=degraded)(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_an_owner_the_configured_list_omits_needs_a_token_even_when_the_live_set_has_them():
    from kiro_crew.dashboard import tailnet_live_allowlist

    tailnet_live_allowlist.reset_for_tests()
    tailnet_live_allowlist.grant(OWNER_LOGIN)
    other = TailnetTrust(
        trust_identity=True, allowed_logins=("bob@example.com",), pin_scope="login"
    )
    try:
        req = _request()
        assert (await _mw(tailnet_trust=other)(req, _handler)).status in (401, 403)
        assert "auth_tailnet_direct" not in req.store
    finally:
        tailnet_live_allowlist.reset_for_tests()


@pytest.mark.asyncio
async def test_a_refused_irreversible_action_is_audited_under_the_owners_login(monkeypatch):
    import kiro_crew.dashboard.token_auth as ta

    rows: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        ta, "_log_auth", lambda _r, caller, outcome, why: rows.append((caller, outcome, why))
    )
    req = _request(path="/api/sessions", method="DELETE")
    assert (await _mw()(req, _handler)).status == 428
    assert (OWNER_LOGIN, "denied", "tailnet serve owner: confirm required") in rows


@pytest.mark.asyncio
async def test_an_unreadable_identity_policy_with_a_live_allowlist_grants_no_token_free_access():
    from kiro_crew.dashboard import tailnet_live_allowlist

    tailnet_live_allowlist.reset_for_tests()
    tailnet_live_allowlist.grant(OWNER_LOGIN)
    unreadable = TailnetTrust(
        trust_identity=False,
        allowed_logins=(OWNER_LOGIN,),
        pin_scope="login",
        identity_unknown=True,
    )
    try:
        req = _request()
        assert (await _mw(tailnet_trust=unreadable)(req, _handler)).status in (401, 403)
        assert "auth_tailnet_direct" not in req.store
    finally:
        tailnet_live_allowlist.reset_for_tests()


def _session_cookie() -> dict[str, str]:
    session = generate_token("local-app", TOKEN_TTL_SECS, session=True, register_nonce=False)
    return {"mc_token_5476": session}


@pytest.mark.asyncio
async def test_a_valid_session_cookie_stays_with_the_token_flow():
    req = _request(cookies=_session_cookie())
    assert (await _mw()(req, _handler)).status == 200
    assert "auth_tailnet_direct" not in req.store
    assert req.store["auth_token"]


@pytest.mark.asyncio
async def test_a_request_the_arm_cannot_admit_validates_its_credential_once(monkeypatch):
    from kiro_crew.dashboard import tailnet_serve_owner

    calls: list[str] = []
    real = tailnet_serve_owner.validate_token_with_app_off_loop

    async def counted(token: str, **kw: Any) -> Any:
        calls.append(token)
        return await real(token, **kw)

    monkeypatch.setattr(tailnet_serve_owner, "validate_token_with_app_off_loop", counted)
    req = _request(cookies=_session_cookie())
    assert (await _mw(tailnet_direct=None)(req, _handler)).status == 200
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("forwards", [True, None])
async def test_a_raw_tcp_forward_or_an_unreadable_serve_config_needs_a_token(monkeypatch, forwards):
    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", lambda _port: forwards)
    req = _request()
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


def _status(doc: Any, rc: int = 0) -> Any:
    import json

    return lambda _args, _timeout: (rc, json.dumps(doc), "")


@pytest.mark.parametrize(
    ("doc", "rc", "expected"),
    [
        ({"TCP": {"8443": {"TCPForward": "127.0.0.1:5476"}}}, 0, True),
        (
            {
                "TCP": {"443": {"HTTPS": True}},
                "Web": {"h:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:5476"}}}},
            },
            0,
            False,
        ),
        ({"TCP": {"8443": {"TCPForward": "127.0.0.1:9999"}}}, 0, False),
        ({}, 0, False),
        ({}, 1, None),
    ],
)
def test_tcp_forwards_to_reads_the_serve_status(monkeypatch, doc, rc, expected):
    monkeypatch.setattr(tailnet_serve, "_run", _status(doc, rc))
    assert _REAL_TCP_FORWARDS_TO(5476) is expected


@pytest.mark.asyncio
async def test_a_serve_owner_who_stops_verifying_loses_the_connection(monkeypatch):
    monkeypatch.setattr(tailnet_direct, "WEBSOCKET_REVERIFY_SECS", 0)
    closed = asyncio.Event()
    req = _request()
    req.transport = MagicMock()
    req.transport.close.side_effect = closed.set
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def lost(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", lost)

    async def open_socket(_request: Any) -> None:
        await await_until(closed, what="the connection to close")

    await tailnet_serve_owner.run_with_reverify(req, peer, open_socket, gate=_gate(), trust=TRUST)
    assert closed.is_set()


@pytest.mark.asyncio
async def test_a_serve_owner_who_still_verifies_keeps_the_connection():
    req = _request()
    req.transport = MagicMock()
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def short(_request: Any) -> str:
        return "done"

    assert (
        await tailnet_serve_owner.run_with_reverify(req, peer, short, gate=_gate(), trust=TRUST)
        == "done"
    )
    req.transport.close.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "now",
    [
        tailnet.ForwardedPeer(login="bob@example.com", node="bob", address="100.64.0.5"),
        tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.6"),
        tailnet.ForwardedPeer(login=OWNER_LOGIN, node="crew", address="100.64.0.1"),
    ],
)
async def test_a_serve_owner_whose_peer_changes_loses_the_connection(monkeypatch, now):
    monkeypatch.setattr(tailnet_direct, "WEBSOCKET_REVERIFY_SECS", 0)
    closed = asyncio.Event()
    req = _request()
    req.transport = MagicMock()
    req.transport.close.side_effect = closed.set
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def changed(*_a: Any, **_k: Any) -> tailnet.ForwardedPeer:
        return now

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", changed)

    async def open_socket(_request: Any) -> None:
        await await_until(closed, what="the connection to close")

    await tailnet_serve_owner.run_with_reverify(req, peer, open_socket, gate=_gate(), trust=TRUST)
    assert closed.is_set()


@pytest.mark.asyncio
async def test_the_serve_configuration_is_read_for_the_port_the_gateway_bound(monkeypatch):
    asked: list[int] = []

    def forwards(port: int) -> bool:
        asked.append(port)
        return False

    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", forwards)
    gate = DirectGate(owner=OWNER, port=6000, allowed_logins=(OWNER_LOGIN,))
    req = _request()
    assert (await _mw(tailnet_direct=gate, port=0)(req, _handler)).status == 200
    assert asked == [6000]


@pytest.mark.asyncio
async def test_a_connection_is_read_once_when_the_answer_is_definite(monkeypatch):
    asked: list[int] = []

    def forwards(port: int) -> bool:
        asked.append(port)
        return False

    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", forwards)
    transport = MagicMock()
    for _ in range(3):
        req = _request()
        req.transport = transport
        assert (await _mw()(req, _handler)).status == 200
    assert asked == [5476]


@pytest.mark.asyncio
async def test_a_failed_read_is_not_remembered_for_the_connection(monkeypatch):
    asked: list[int] = []

    def unreadable(port: int) -> None:
        asked.append(port)

    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", unreadable)
    transport = MagicMock()
    for _ in range(2):
        req = _request()
        req.transport = transport
        assert (await _mw()(req, _handler)).status in (401, 403)
    assert asked == [5476, 5476]


@pytest.mark.asyncio
async def test_the_machines_own_address_is_read_fresh_for_each_connection(monkeypatch):
    # The gate still holds the address from start; the daemon now reports another.
    moved = SelfNode(
        addresses=("100.64.0.5",), login=OWNER_LOGIN, user_id="11", dns_name="crew.tail.ts.net"
    )
    monkeypatch.setattr(tailnet_direct, "parse_status", lambda _data: moved)
    req = _request(ip="100.64.0.5")
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_serve_owner_loses_an_open_connection_that_serve_now_reaches_over_raw_tcp(
    monkeypatch,
):
    monkeypatch.setattr(tailnet_direct, "WEBSOCKET_REVERIFY_SECS", 0)
    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", lambda _port: True)
    closed = asyncio.Event()
    req = _request()
    req.transport = MagicMock()
    tailnet_serve_owner._connections[req.transport] = OWNER  # admitted over HTTP earlier
    req.transport.close.side_effect = closed.set
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def still_owner(*_a: Any, **_k: Any) -> tailnet.ForwardedPeer:
        return peer

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", still_owner)

    async def open_socket(_request: Any) -> None:
        await await_until(closed, what="the connection to close")

    await tailnet_serve_owner.run_with_reverify(req, peer, open_socket, gate=_gate(), trust=TRUST)
    assert closed.is_set()


@pytest.mark.asyncio
async def test_a_bearer_on_a_mixed_route_keeps_the_token_flow():
    mw = _mw(mixed_internal_paths=frozenset({"/v1/chat/completions"}))
    req = _request(
        path="/v1/chat/completions", headers=[("Authorization", "Bearer not-a-real-token")]
    )
    assert (await mw(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_status_with_no_tailnet_address_is_not_remembered_and_grants_nothing(monkeypatch):
    bare = SelfNode(addresses=(), login=OWNER_LOGIN, user_id="11")
    monkeypatch.setattr(tailnet_direct, "parse_status", lambda _data: bare)
    transport = MagicMock()
    for _ in range(2):
        req = _request()
        req.transport = transport
        assert (await _mw()(req, _handler)).status in (401, 403)
        assert "auth_tailnet_direct" not in req.store
    assert transport not in tailnet_serve_owner._connections


@pytest.mark.asyncio
async def test_a_proof_that_names_only_the_socket_owners_uid_grants_no_token_free_access(
    monkeypatch,
):
    monkeypatch.setattr(tailnet_proxy_proof, "proves_holder", lambda: False)
    req = _request()
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


def test_only_a_proof_that_reads_the_holding_process_names_the_holder(monkeypatch):
    for platform, expected in (("darwin", True), ("linux", False), ("win32", False)):
        monkeypatch.setattr(tailnet_proxy_proof.sys, "platform", platform)
        assert _REAL_PROVES_HOLDER() is expected


@pytest.mark.asyncio
async def test_a_fresh_lookup_sees_a_revoked_login_the_cache_still_holds():
    req = _request()
    cached = await tailnet.resolve_forwarded_peer(req, TRUST)
    assert cached is not None and cached.login == OWNER_LOGIN
    ADDRS["100.64.0.5"] = ("carol@example.com", "owner-phone.tail.ts.net.")
    try:
        assert (await tailnet.resolve_forwarded_peer(req, TRUST)).login == OWNER_LOGIN
        assert (await tailnet.resolve_forwarded_peer(req, TRUST, fresh=True)).login == (
            "carol@example.com"
        )
    finally:
        ADDRS["100.64.0.5"] = (OWNER_LOGIN, "owner-phone.tail.ts.net.")


@pytest.mark.asyncio
async def test_the_scheduled_recheck_asks_the_daemon_instead_of_the_cache(monkeypatch):
    monkeypatch.setattr(tailnet_direct, "WEBSOCKET_REVERIFY_SECS", 0)
    closed = asyncio.Event()
    asked: list[bool] = []
    req = _request()
    req.transport = MagicMock()
    req.transport.close.side_effect = closed.set
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def lookup(*_a: Any, fresh: bool = False) -> None:
        asked.append(fresh)

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", lookup)

    async def open_socket(_request: Any) -> None:
        await await_until(closed, what="the connection to close")

    await tailnet_serve_owner.run_with_reverify(req, peer, open_socket, gate=_gate(), trust=TRUST)
    assert asked and all(asked)


@pytest.mark.asyncio
async def test_a_status_without_the_owners_profile_is_not_remembered(monkeypatch):
    partial = SelfNode(addresses=("100.64.0.1",), login="", user_id="")
    monkeypatch.setattr(tailnet_direct, "parse_status", lambda _data: partial)
    transport = MagicMock()
    req = _request()
    req.transport = transport
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert transport not in tailnet_serve_owner._connections


@pytest.mark.asyncio
async def test_a_valid_sign_in_link_never_waits_on_the_serve_status(monkeypatch):
    asked: list[int] = []
    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", lambda port: asked.append(port))
    req = _request(token=generate_token("local-app", TOKEN_TTL_SECS))
    assert (await _mw()(req, _handler)).status == 200
    assert asked == []


@pytest.mark.asyncio
async def test_a_watcher_whose_peer_changed_closes_before_reading_the_machine(monkeypatch):
    monkeypatch.setattr(tailnet_direct, "WEBSOCKET_REVERIFY_SECS", 0)
    closed = asyncio.Event()
    asked: list[int] = []
    monkeypatch.setattr(tailnet_serve, "tcp_forwards_to", lambda port: asked.append(port))
    req = _request()
    req.transport = MagicMock()
    req.transport.close.side_effect = closed.set
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def other(*_a: Any, **_k: Any) -> tailnet.ForwardedPeer:
        return tailnet.ForwardedPeer(login="bob@example.com", node="bob", address="100.64.0.7")

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", other)

    async def open_socket(_request: Any) -> None:
        await await_until(closed, what="the connection to close")

    await tailnet_serve_owner.run_with_reverify(req, peer, open_socket, gate=_gate(), trust=TRUST)
    assert closed.is_set() and asked == []


@pytest.mark.asyncio
async def test_a_fresh_lookup_replaces_what_the_cache_holds():
    req = _request()
    await tailnet.resolve_forwarded_peer(req, TRUST)
    ADDRS["100.64.0.5"] = ("carol@example.com", "owner-phone.tail.ts.net.")
    try:
        await tailnet.resolve_forwarded_peer(req, TRUST, fresh=True)
        assert (await tailnet.resolve_forwarded_peer(req, TRUST)).login == "carol@example.com"
    finally:
        ADDRS["100.64.0.5"] = (OWNER_LOGIN, "owner-phone.tail.ts.net.")


@pytest.mark.asyncio
async def test_a_websocket_upgrade_asks_the_daemon_instead_of_the_cache(monkeypatch):
    asked: list[bool] = []
    real = tailnet_serve_owner.resolve_forwarded_peer

    async def record(request: Any, trust: Any, *, fresh: bool = False) -> Any:
        asked.append(fresh)
        return await real(request, trust, fresh=fresh)

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", record)
    plain = _request()
    assert (await _mw()(plain, _handler)).status == 200
    upgrade = _request(headers=[("Upgrade", "websocket")])
    assert (await _mw()(upgrade, _handler)).status == 200
    assert asked == [False, True]


@pytest.mark.asyncio
async def test_a_node_that_serves_tailscale_ssh_needs_a_token(monkeypatch):
    status = {"Self": {"SSH_HostKeys": ["ssh-ed25519 AAAA"]}}
    monkeypatch.setattr(tailnet_localapi, "status", lambda: tailnet_localapi.Answer(status, "test"))
    req = _request()
    assert (await _mw()(req, _handler)).status in (401, 403)
    assert "auth_tailnet_direct" not in req.store


@pytest.mark.asyncio
async def test_a_recheck_that_raises_closes_the_connection(monkeypatch):
    monkeypatch.setattr(tailnet_direct, "WEBSOCKET_REVERIFY_SECS", 0)
    closed = asyncio.Event()
    req = _request()
    req.transport = MagicMock()
    req.transport.close.side_effect = closed.set
    peer = tailnet.ForwardedPeer(login=OWNER_LOGIN, node="owner-phone", address="100.64.0.5")

    async def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("executor is shut down")

    monkeypatch.setattr(tailnet_serve_owner, "resolve_forwarded_peer", broken)

    async def open_socket(_request: Any) -> None:
        await await_until(closed, what="the connection to close")

    await tailnet_serve_owner.run_with_reverify(req, peer, open_socket, gate=_gate(), trust=TRUST)
    assert closed.is_set()
