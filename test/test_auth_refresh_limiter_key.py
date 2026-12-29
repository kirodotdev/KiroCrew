"""What ``POST /api/auth/refresh`` rate-limits on.

Behind a same-host proxy (``tailscale serve``, cloudflared, nginx) every client
reaches the gateway from one peer address. A per-address bucket then let anyone's
cookie-less calls spend the shared allowance and 429 a real session's refresh.
A call that hands out a credential is now charged to its refresh chain, after
the peer-binding and reuse checks; refused calls keep the per-peer bucket.

Requests are built with ``make_mocked_request`` (no socket bound) and the refresh
state lives in ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import collections
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import refresh_tokens as rt
from kiro_crew.dashboard.handlers import auth_refresh as h
from kiro_crew.dashboard.refresh_tokens import (
    RefreshStateManager,
    generate_refresh_token,
    refresh_cookie_name,
)

PORT = 7777
COOKIE = refresh_cookie_name(str(PORT))


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(h, "_refresh_rate_buckets", {})
    _floor_monkeypatch.setattr(h, "_refresh_rate_last_sweep", float("-inf"))
    # raising=False: the fail-on-main proof runs this file against code without it.
    _floor_monkeypatch.setattr(h, "_refresh_worker_slots", 0, raising=False)
    _floor_monkeypatch.setattr(h, "_audit", lambda *args, **kwargs: None)
    _floor_monkeypatch.setattr(
        rt, "_state_singleton", RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    )


def _mk(*, token: str = "", remote: str = "127.0.0.1", proxied: bool = False) -> web.Request:
    app = web.Application()
    app["port"] = PORT
    app["allowed_origins"] = {"http://localhost:7777"}
    headers = {"Host": f"localhost:{PORT}"}
    if token:
        headers["Cookie"] = f"{COOKIE}={token}"
    if proxied:
        headers["X-Forwarded-For"] = "198.51.100.77"
    transport = MagicMock()
    transport.get_extra_info = lambda key, default=None: (
        (remote, 44444) if key == "peername" else default
    )
    return make_mocked_request(
        "POST", "/api/auth/refresh", headers=headers, app=app, transport=transport
    )


@pytest.mark.asyncio
async def test_cookieless_calls_behind_a_proxy_do_not_429_a_valid_chain() -> None:
    statuses = [
        (await h.api_auth_refresh(_mk(proxied=True))).status
        for _ in range(h._REFRESH_RATE_MAX_CALLS + 5)
    ]
    # The refused calls share the proxy's peer bucket and limit each other.
    assert statuses.count(401) == h._REFRESH_RATE_MAX_CALLS
    assert statuses[-5:] == [429] * 5
    token, _chain, _jti, _exp = generate_refresh_token("alice", family="fam")
    response = await h.api_auth_refresh(_mk(token=token, proxied=True))
    assert response.status == 200


@pytest.mark.asyncio
async def test_one_chain_hits_its_own_limit_whatever_address_it_uses() -> None:
    token, _chain, _jti, _exp = generate_refresh_token("alice", family="fam")
    for i in range(h._REFRESH_RATE_MAX_CALLS):
        response = await h.api_auth_refresh(_mk(token=token, remote=f"198.51.100.{i + 1}"))
        assert response.status == 200
        token = response.cookies[COOKIE].value
    response = await h.api_auth_refresh(_mk(token=token, remote="203.0.113.1"))
    assert response.status == 429
    # Another chain from an address the first one used is not affected.
    other, _chain, _jti, _exp = generate_refresh_token("bob", family="fam")
    response = await h.api_auth_refresh(_mk(token=other, remote="198.51.100.1"))
    assert response.status == 200


@pytest.mark.asyncio
async def test_a_refused_peer_bound_call_does_not_spend_the_chain_allowance() -> None:
    token, chain_id, _jti, _exp = generate_refresh_token(
        "phone", family="fam", require_peer=True, peer_key="ts:node:phone@example.com|phone"
    )
    for i in range(h._REFRESH_RATE_MAX_CALLS + 5):
        response = await h.api_auth_refresh(_mk(token=token, remote=f"198.51.100.{i + 1}"))
        assert response.status == 401
    assert f"chain:{chain_id}" not in h._refresh_rate_buckets


@pytest.mark.asyncio
async def test_identity_checks_in_flight_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = asyncio.Event()
    started: list[str] = []

    async def _slow_peer(_request: web.Request, claimed: str = "") -> str:
        started.append(claimed)
        # Only the calls that fill the cap are held, so a cap that admits one
        # more fails the status assertion below instead of hanging.
        if len(started) <= h._REFRESH_WORKER_SLOTS_MAX:
            await gate.wait()
        return ""

    monkeypatch.setattr(h, "_verified_peer_key", _slow_peer)
    token, _chain, _jti, _exp = generate_refresh_token(
        "phone", family="fam", require_peer=True, peer_key="ts:node:phone@example.com|phone"
    )
    pending = [
        asyncio.ensure_future(h.api_auth_refresh(_mk(token=token, remote=f"198.51.100.{i + 1}")))
        for i in range(h._REFRESH_WORKER_SLOTS_MAX)
    ]
    try:
        await asyncio.sleep(0)
        assert len(started) == h._REFRESH_WORKER_SLOTS_MAX
        extra = await h.api_auth_refresh(_mk(token=token, remote="203.0.113.1"))
        assert extra.status == 429
        assert len(started) == h._REFRESH_WORKER_SLOTS_MAX
    finally:
        gate.set()
        statuses = [r.status for r in await asyncio.gather(*pending)]
    assert statuses == [401] * len(pending)
    assert h._refresh_worker_slots == 0


@pytest.mark.asyncio
async def test_a_duplicate_with_no_free_worker_slot_retries_without_queuing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token, chain_id, jti, exp = generate_refresh_token("alice", family="fam")
    state = rt._get_state()
    state.mark_consumed(jti, chain_id=chain_id, exp=exp, ip="127.0.0.1", replacement="")
    timeouts: list[float | None] = []

    def _pending(*_args: object, timeout: float | None = None) -> bool:
        timeouts.append(timeout)
        return True

    monkeypatch.setattr(state, "await_pending_rotation", _pending)
    monkeypatch.setattr(h, "_refresh_worker_slots", h._REFRESH_WORKER_SLOTS_MAX)
    response = await h.api_auth_refresh(_mk(token=token))
    assert response.status == 503
    # Only the non-waiting probe ran; no wait was queued on the executor.
    assert timeouts == [0]
    assert not state.is_chain_revoked(chain_id)


@pytest.mark.asyncio
async def test_confirmed_reuse_still_revokes_with_no_free_worker_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token, chain_id, jti, exp = generate_refresh_token("alice", family="fam")
    state = rt._get_state()
    state.mark_consumed(jti, chain_id=chain_id, exp=exp, ip="198.51.100.7", replacement="")
    monkeypatch.setattr(h, "_refresh_worker_slots", h._REFRESH_WORKER_SLOTS_MAX)
    response = await h.api_auth_refresh(_mk(token=token, remote="203.0.113.9"))
    assert response.status == 401
    assert state.is_chain_revoked(chain_id)


@pytest.mark.asyncio
async def test_reuse_still_revokes_when_the_chain_bucket_is_full() -> None:
    token, chain_id, jti, exp = generate_refresh_token("alice", family="fam")
    h._refresh_rate_buckets[f"chain:{chain_id}"] = collections.deque(
        [time.time()] * h._REFRESH_RATE_MAX_CALLS
    )
    state = rt._get_state()
    state.mark_consumed(jti, chain_id=chain_id, exp=exp, ip="198.51.100.7", replacement="")
    response = await h.api_auth_refresh(_mk(token=token, remote="203.0.113.9"))
    assert response.status == 401
    assert state.is_chain_revoked(chain_id)


@pytest.mark.asyncio
async def test_a_late_family_refusal_answers_401_even_with_a_full_chain_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token, chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")
    full = collections.deque([time.time()] * h._REFRESH_RATE_MAX_CALLS)
    h._refresh_rate_buckets[f"chain:{chain_id}"] = full
    monkeypatch.setattr(h, "credential_family_refusal", lambda *_args: "family revoked")
    response = await h.api_auth_refresh(_mk(token=token))
    assert response.status == 401
    assert len(full) == h._REFRESH_RATE_MAX_CALLS


@pytest.mark.asyncio
async def test_a_valid_refresh_from_an_unknown_peer_fails_closed() -> None:
    token, _chain, _jti, _exp = generate_refresh_token("alice", family="fam")
    response = await h.api_auth_refresh(_mk(token=token, remote=""))
    assert response.status == 429


@pytest.mark.asyncio
async def test_direct_loopback_invalid_calls_are_still_limited() -> None:
    for _ in range(h._REFRESH_RATE_MAX_CALLS):
        response = await h.api_auth_refresh(_mk(token="not.a.token"))
        assert response.status == 401
    response = await h.api_auth_refresh(_mk(token="not.a.token"))
    assert response.status == 429
    response = await h.api_auth_refresh(_mk())
    assert response.status == 429
