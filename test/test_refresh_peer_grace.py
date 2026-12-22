"""A node-bound chain survives its own device replaying the head it already spent.

A phone signed in through the tailnet QR holds a ``require_peer`` chain pinned to
its tailnet node. iOS can suspend a home-screen web app after the server rotated
its refresh cookie and before the new ``Set-Cookie`` was stored, so the app comes
back minutes later presenting the chain head it already consumed. Outside the
60-second grace window that read as theft and revoked the chain, signing the phone
out while in use.

What is asserted here:

* the fix: a replay of the chain head by the verified node it is pinned to, past
  60 seconds and inside ``REFRESH_PEER_GRACE_SECS``, re-serves the head's pair and
  is audited as ``peer_grace_replay``;
* the theft signal everywhere else: an older consumed jti, a login-scoped or
  unbound chain, a connection not proven to come from the tailnet proxy, a pair
  whose access cookie has run out and the end of the window still revoke, and a
  caller verified as another node is refused before reuse detection runs;
* a replay while the head's replacement is being rotated is told to retry;
* the store keeps a node-bound grace entry for the window, and only that one.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import refresh_tokens as rt
from kiro_crew.dashboard import tailnet
from kiro_crew.dashboard import token_auth as ta
from kiro_crew.dashboard.handlers import auth_refresh as h
from kiro_crew.dashboard.refresh_tokens import (
    REFRESH_GRACE_SECS,
    REFRESH_PEER_GRACE_SECS,
    RefreshStateManager,
    SuccessorRotationPending,
    refresh_cookie_name,
)
from kiro_crew.dashboard.tailnet import ForwardedPeer, TailnetTrust
from kiro_crew.dashboard.token_auth import generate_token
from kiro_crew.dashboard.token_auth_tokens import MAX_SESSION_TTL_SECS
from kiro_crew.testing.wait import async_wait_until

PORT = 5477
PHONE = "phone.tail.ts.net"
LAPTOP = "laptop.tail.ts.net"
PHONE_KEY = f"ts:node:user@example.com|{PHONE}"
LAPTOP_KEY = f"ts:node:user@example.com|{LAPTOP}"
LOGIN_KEY = "ts:login:user@example.com"
# Long past the 60-second window, well inside the verified-device one.
SUSPENDED_SECS = 10 * 60


def _peer(node: str) -> ForwardedPeer:
    return ForwardedPeer(login="user@example.com", node=node, address="100.64.0.5")


def _trust(*, pin_scope: str = "node", bind_refresh_chains: bool = True) -> TailnetTrust:
    return TailnetTrust(
        trust_identity=True,
        allowed_logins=("user@example.com",),
        pin_scope=pin_scope,
        bind_refresh_chains=bind_refresh_chains,
    )


@pytest.fixture(autouse=True)
def _isolate_token_state(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    """The same isolation ``test_refresh_peer_binding.py`` uses for the real middleware.

    Patched through the floor's own instance, so a test's ``monkeypatch.undo()``
    cannot lift it.
    """
    import kiro_crew.dashboard.revocation_gen as _rg

    _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(_rg, "_gen", 0)
    _floor_monkeypatch.setattr(ta, "_revoked_store_singleton", None)
    ta._state.clear_all()
    ta._app_perms_cache.clear()
    yield
    _floor_monkeypatch.setattr(_rg, "_gen", 0)
    _floor_monkeypatch.setattr(ta, "_revoked_store_singleton", None)
    ta._state.clear_all()
    ta._app_perms_cache.clear()


@pytest.fixture(autouse=True)
def _reset_rate_limiter(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(h, "_refresh_rate_buckets", {})
    _floor_monkeypatch.setattr(h, "_refresh_rate_last_sweep", float("-inf"))


@pytest.fixture(autouse=True)
def _proven_proxy(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel says every connection here was opened by ``tailscaled``."""
    _floor_monkeypatch.setattr(tailnet, "loopback_client_is_daemon", lambda *_a: True)


@pytest.fixture()
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RefreshStateManager:
    mgr = RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    monkeypatch.setattr(rt, "_state_singleton", mgr)
    return mgr


@pytest.fixture()
def audits(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record each refresh audit's (outcome, resources) instead of writing SEL."""
    seen: list[tuple[str, str]] = []

    def _record(_user: str, _operation: str, outcome: str, error: str = "") -> None:
        seen.append((outcome, error))

    monkeypatch.setattr(h, "_audit", _record)
    monkeypatch.setattr(ta, "_sel_fn", lambda: MagicMock())
    return seen


def _refresh_request(refresh_cookie: str, trust: TailnetTrust) -> web.Request:
    app = web.Application()
    app["port"] = PORT
    app["allowed_origins"] = {f"http://localhost:{PORT}"}
    app["tailnet_trust"] = trust
    transport = MagicMock()
    # Behind ``tailscale serve`` every request reaches the gateway from loopback.
    transport.get_extra_info = lambda key, default=None: (
        ("127.0.0.1", 44444) if key == "peername" else default
    )
    return make_mocked_request(
        "POST",
        "/api/auth/refresh",
        headers={
            "Host": f"localhost:{PORT}",
            "Cookie": f"{refresh_cookie_name(str(PORT))}={refresh_cookie}",
        },
        app=app,
        transport=transport,
    )


async def _ok_handler(_request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def _sign_in(trust: TailnetTrust, monkeypatch: pytest.MonkeyPatch, node: str) -> str:
    """A real ``?token=`` exchange for a verified peer; returns its refresh cookie."""
    monkeypatch.setattr(ta, "resolve_forwarded_peer", AsyncMock(return_value=_peer(node)))
    mw = ta.token_auth_middleware(port=PORT, tailnet_trust=trust)
    app = web.Application()
    app["port"] = PORT
    transport = MagicMock()
    transport.get_extra_info = lambda key, default=None: (
        ("127.0.0.1", 44444) if key == "peername" else default
    )
    request = make_mocked_request(
        "GET",
        f"/?token={generate_token('user')}",
        headers={"Host": f"localhost:{PORT}"},
        app=app,
        transport=transport,
    )
    return _refresh_cookie_of(await mw(request, _ok_handler))


def _refresh_cookie_of(response: web.StreamResponse) -> str:
    morsel = response.cookies.get(refresh_cookie_name(str(PORT)))
    assert morsel is not None, "no refresh cookie was set"
    return morsel.value


def _body(response: web.StreamResponse) -> Any:
    assert isinstance(response, web.Response)
    raw = response.body
    assert isinstance(raw, bytes)
    return json.loads(raw.decode("utf-8"))


async def _refresh_as(
    cookie: str, node: str, trust: TailnetTrust, monkeypatch: pytest.MonkeyPatch
) -> web.StreamResponse:
    monkeypatch.setattr(h, "resolve_forwarded_peer", AsyncMock(return_value=_peer(node)))
    return await h.api_auth_refresh(_refresh_request(cookie, trust))


def _suspend(state: RefreshStateManager, chain_id: str, secs: float = SUSPENDED_SECS) -> None:
    """Age the chain's grace entry as if the app had been suspended for *secs*."""
    entry = state._grace_replacements[chain_id]
    jti, wall, ip, replacement, steady, peer_key = entry
    state._grace_replacements[chain_id] = (
        jti,
        wall - secs,
        ip,
        replacement,
        steady - secs,
        peer_key,
    )


def _chain_of(cookie: str) -> str:
    return rt.validate_refresh_token(cookie)[3]


# --- the fix -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_pinned_node_replaying_the_head_after_a_suspend_keeps_its_session(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The issue: rotation's response was lost, the phone comes back with the spent head."""
    trust = _trust()
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    rotated = await _refresh_as(spent, PHONE, trust, monkeypatch)
    assert rotated.status == 200
    live = _refresh_cookie_of(rotated)

    _suspend(state, chain_id)
    response = await _refresh_as(spent, PHONE, trust, monkeypatch)

    assert response.status == 200, _body(response)
    # The head's own pair is re-served, so nothing forks the chain.
    assert _refresh_cookie_of(response) == live
    assert not state.is_chain_revoked(chain_id)
    assert audits[-1] == ("peer_grace_replay", chain_id)
    # And the recovered cookie rotates normally afterwards.
    after = await _refresh_as(live, PHONE, trust, monkeypatch)
    assert after.status == 200
    assert audits[-1] == ("ok", "")


# --- the theft signal everywhere else ----------------------------------------


@pytest.mark.asyncio
async def test_an_older_consumed_jti_still_revokes_a_node_bound_chain(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    trust = _trust()
    first = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(first)
    second = _refresh_cookie_of(await _refresh_as(first, PHONE, trust, monkeypatch))
    assert (await _refresh_as(second, PHONE, trust, monkeypatch)).status == 200

    _suspend(state, chain_id)
    response = await _refresh_as(first, PHONE, trust, monkeypatch)

    assert response.status == 401
    assert _body(response)["error"] == "refresh_chain_revoked"
    assert state.is_chain_revoked(chain_id)
    assert audits[-1] == ("reuse_detected", chain_id)


@pytest.mark.asyncio
async def test_another_node_is_refused_before_reuse_detection_and_revokes_nothing(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    trust = _trust()
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200

    _suspend(state, chain_id)
    response = await _refresh_as(spent, LAPTOP, trust, monkeypatch)

    assert response.status == 401
    assert _body(response)["code"] == "peer_identity_mismatch"
    assert not state.is_chain_revoked(chain_id)
    # The phone itself still recovers.
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200


@pytest.mark.asyncio
async def test_a_login_scoped_chain_keeps_the_sixty_second_rule(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login key matches every device of the person, so it proves no device."""
    trust = _trust(pin_scope="login")
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200

    _suspend(state, chain_id)
    response = await _refresh_as(spent, PHONE, trust, monkeypatch)

    assert response.status == 401
    assert state.is_chain_revoked(chain_id)
    assert audits[-1] == ("reuse_detected", chain_id)


@pytest.mark.asyncio
async def test_an_unbound_chain_keeps_the_sixty_second_rule(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    trust = _trust(bind_refresh_chains=False)
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200

    _suspend(state, chain_id)
    response = await _refresh_as(spent, PHONE, trust, monkeypatch)

    assert response.status == 401
    assert state.is_chain_revoked(chain_id)
    assert audits[-1] == ("reuse_detected", chain_id)


@pytest.mark.asyncio
async def test_a_replay_past_the_verified_device_window_still_revokes(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    trust = _trust()
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200

    _suspend(state, chain_id, REFRESH_PEER_GRACE_SECS + 60)
    response = await _refresh_as(spent, PHONE, trust, monkeypatch)

    assert response.status == 401
    assert state.is_chain_revoked(chain_id)
    assert audits[-1] == ("reuse_detected", chain_id)


@pytest.mark.asyncio
async def test_a_connection_not_proven_to_be_the_proxy_keeps_the_sixty_second_rule(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any local process can send the forwarded header, so the node name is not enough."""
    monkeypatch.setattr(tailnet, "loopback_client_is_daemon", lambda *_a: False)
    trust = _trust()
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    # The ordinary rotation and the 60-second grace do not ask for the proof.
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200
    assert audits[-1] == ("grace_replay", "")

    _suspend(state, chain_id)
    response = await _refresh_as(spent, PHONE, trust, monkeypatch)

    assert response.status == 401
    assert not response.cookies[refresh_cookie_name(str(PORT))].value
    assert state.is_chain_revoked(chain_id)
    assert audits[-1] == ("reuse_detected", chain_id)


@pytest.mark.asyncio
async def test_a_replay_while_the_replacement_is_being_rotated_is_told_to_retry(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rotated to B; A comes back while B's own rotation is still being written."""
    trust = _trust()
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    live = _refresh_cookie_of(await _refresh_as(spent, PHONE, trust, monkeypatch))
    _suspend(state, chain_id)

    writing, release = threading.Event(), threading.Event()
    persist = state._persist

    def _held_persist() -> str:
        writing.set()
        assert release.wait(30)
        return persist()

    monkeypatch.setattr(state, "_persist", _held_persist)
    rotation = asyncio.ensure_future(_refresh_as(live, PHONE, trust, monkeypatch))
    try:
        await async_wait_until(writing.is_set)
        response = await _refresh_as(spent, PHONE, trust, monkeypatch)
    finally:
        release.set()
    rotated = await rotation

    assert response.status == 503
    assert _body(response)["code"] == "refresh_state_unavailable"
    assert not response.cookies
    assert ("rotation_in_flight", chain_id) in audits
    assert not state.is_chain_revoked(chain_id)
    # The rotation it met is unharmed, and its cookie is the live one.
    assert rotated.status == 200
    after = await _refresh_as(_refresh_cookie_of(rotated), PHONE, trust, monkeypatch)
    assert after.status == 200


@pytest.mark.asyncio
async def test_a_pair_whose_access_cookie_ran_out_is_past_the_window(
    state: RefreshStateManager, audits: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry's clock starts after the write, so it can outlive the access token."""
    trust = _trust()
    spent = await _sign_in(trust, monkeypatch, PHONE)
    chain_id = _chain_of(spent)
    assert (await _refresh_as(spent, PHONE, trust, monkeypatch)).status == 200

    _suspend(state, chain_id)
    jti, wall, ip, replacement, steady, peer_key = state._grace_replacements[chain_id]
    payload = json.loads(replacement)
    # Under one whole second left: the access cookie cannot be set.
    payload["session_exp"] = time.time() + 0.5
    state._grace_replacements[chain_id] = (
        jti,
        wall,
        ip,
        json.dumps(payload),
        steady,
        peer_key,
    )
    response = await _refresh_as(spent, PHONE, trust, monkeypatch)

    assert response.status == 401
    assert _body(response)["error"] == "refresh_chain_revoked"
    assert ("peer_grace_replay", chain_id) not in audits
    assert audits[-1] == ("reuse_detected", chain_id)


# --- the store ---------------------------------------------------------------


def _consume(mgr: RefreshStateManager, jti: str, peer_key: str, ip: str = "127.0.0.1") -> float:
    assert mgr.mark_consumed(
        jti,
        chain_id="c1",
        exp=time.time() + 86400,
        ip=ip,
        replacement=f'{{"head": "{jti}"}}',
        peer_key=peer_key,
    )
    return mgr._grace_replacements["c1"][1]


def test_the_window_equals_the_access_token_lifetime() -> None:
    """The re-served access token must still be live for the whole window."""
    assert REFRESH_PEER_GRACE_SECS == MAX_SESSION_TTL_SECS
    assert REFRESH_PEER_GRACE_SECS > REFRESH_GRACE_SECS


def test_only_the_verified_pinned_node_gets_the_long_window(tmp_path: Path) -> None:
    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    ts = _consume(mgr, "j1", PHONE_KEY)
    later = ts + SUSPENDED_SECS

    assert mgr.grace_replacement("c1", "j1", "127.0.0.1", now=later, verified_peer_key=PHONE_KEY)
    # No verified key, another node, another address: the 60-second rule.
    assert mgr.grace_replacement("c1", "j1", "127.0.0.1", now=later) is None
    assert (
        mgr.grace_replacement("c1", "j1", "127.0.0.1", now=later, verified_peer_key=LAPTOP_KEY)
        is None
    )
    assert (
        mgr.grace_replacement("c1", "j1", "100.64.0.9", now=later, verified_peer_key=PHONE_KEY)
        is None
    )
    # Inside 60 seconds the ordinary grace still answers without a key.
    assert mgr.grace_replacement("c1", "j1", "127.0.0.1", now=ts + 1)
    # Past the window even the pinned node gets nothing.
    past = ts + REFRESH_PEER_GRACE_SECS + 1
    assert (
        mgr.grace_replacement("c1", "j1", "127.0.0.1", now=past, verified_peer_key=PHONE_KEY)
        is None
    )


def test_a_wall_clock_set_back_cannot_extend_the_long_window(tmp_path: Path) -> None:
    """The long window ages on the steady clock too, for the lookup and the eviction."""
    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    ts = _consume(mgr, "j1", PHONE_KEY)
    steady_ts = mgr._grace_replacements["c1"][4]

    def _served(steady_age: float) -> str | None:
        return mgr.grace_replacement(
            "c1",
            "j1",
            "127.0.0.1",
            now=ts,
            mono_now=steady_ts + steady_age,
            verified_peer_key=PHONE_KEY,
        )

    assert _served(SUSPENDED_SECS)
    assert _served(REFRESH_PEER_GRACE_SECS + 1) is None

    _suspend(mgr, "c1", REFRESH_PEER_GRACE_SECS + 60)
    mgr.evict_expired(now=mgr._grace_replacements["c1"][1])
    assert "c1" not in mgr._grace_replacements


def test_only_the_long_window_refuses_while_another_rotation_is_pending(tmp_path: Path) -> None:
    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    ts = _consume(mgr, "j1", PHONE_KEY)
    mgr._pending_rotations["c1"] = ("j2", "127.0.0.1", threading.Event())
    later = ts + SUSPENDED_SECS

    with pytest.raises(SuccessorRotationPending):
        mgr.grace_replacement("c1", "j1", "127.0.0.1", now=later, verified_peer_key=PHONE_KEY)
    # The 60-second lookup is unchanged, and a replay that does not qualify is still refused.
    assert mgr.grace_replacement("c1", "j1", "127.0.0.1", now=ts + 1)
    assert (
        mgr.grace_replacement("c1", "j0", "127.0.0.1", now=later, verified_peer_key=PHONE_KEY)
        is None
    )


def test_the_long_window_still_accepts_only_the_chain_head(tmp_path: Path) -> None:
    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    _consume(mgr, "j1", PHONE_KEY)
    ts = _consume(mgr, "j2", PHONE_KEY)
    later = ts + SUSPENDED_SECS

    assert mgr.grace_replacement("c1", "j2", "127.0.0.1", now=later, verified_peer_key=PHONE_KEY)
    assert (
        mgr.grace_replacement("c1", "j1", "127.0.0.1", now=later, verified_peer_key=PHONE_KEY)
        is None
    )


def test_a_login_or_unbound_entry_never_gets_the_long_window(tmp_path: Path) -> None:
    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    ts = _consume(mgr, "j1", LOGIN_KEY)
    later = ts + SUSPENDED_SECS
    assert (
        mgr.grace_replacement("c1", "j1", "127.0.0.1", now=later, verified_peer_key=LOGIN_KEY)
        is None
    )

    ts = _consume(mgr, "j2", "")
    assert mgr.grace_replacement("c1", "j2", "127.0.0.1", now=ts + SUSPENDED_SECS) is None


def test_eviction_keeps_a_node_bound_entry_for_the_window_and_no_other(tmp_path: Path) -> None:
    bound = RefreshStateManager(state_path=tmp_path / "bound.json")
    ts = _consume(bound, "j1", PHONE_KEY)
    bound.evict_expired(now=ts + SUSPENDED_SECS)
    assert "c1" in bound._grace_replacements
    bound.evict_expired(now=ts + REFRESH_PEER_GRACE_SECS + 1)
    assert "c1" not in bound._grace_replacements

    for name, key in (("login", LOGIN_KEY), ("unbound", "")):
        mgr = RefreshStateManager(state_path=tmp_path / f"{name}.json")
        ts = _consume(mgr, "j1", key)
        mgr.evict_expired(now=ts + REFRESH_GRACE_SECS * 2 + 1)
        assert "c1" not in mgr._grace_replacements, name
