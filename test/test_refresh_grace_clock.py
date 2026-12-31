"""The refresh grace window is aged on the wall clock and on a suspend-counting clock.

The second clock is ``grace_clock_now()``, the platform deadline clock
(``platform_compat.deadline_now()``), which keeps counting while the host is suspended.
The refresh handler takes both samples when it starts on the request, so an await
inside the handler does not age the request.

See "Multi-tab grace window" in docs/system-specs/modules/dashboard-token-auth.md.
"""

from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import platform_compat, platform_compat_runtime
from kiro_crew.dashboard import refresh_tokens
from kiro_crew.dashboard.handlers import auth_refresh
from kiro_crew.dashboard.refresh_tokens import (
    REFRESH_GRACE_SECS,
    RefreshStateManager,
    generate_refresh_token,
    refresh_cookie_name,
)
from kiro_crew.dashboard.tailnet import ForwardedPeer, TailnetTrust
from kiro_crew.testing.clock import ManualClock

PORT = 7777
ADDRESS = "203.0.113.9"
PHONE_PEER_KEY = "ts:node:phone@example.com|phone.tail.ts.net"
PHONE_PEER = ForwardedPeer(
    login="phone@example.com", node="phone.tail.ts.net", address="100.64.0.5"
)
PHONE_TRUST = TailnetTrust(
    trust_identity=True, allowed_logins=("phone@example.com",), pin_scope="node"
)
#: A clock id no platform has, selected as the deadline clock so no host clock answers it.
MADE_UP_CLOCK_ID = 999_999


def _time_with(**clocks: Any) -> types.ModuleType:
    """A copy of the ``time`` module with *clocks* replaced; every other name is the real one."""
    copy = types.ModuleType("time")
    vars(copy).update({k: v for k, v in vars(time).items() if not k.startswith("__")})
    vars(copy).update(clocks)
    return copy


def _install_grace_clocks(monkeypatch: pytest.MonkeyPatch, clock: ManualClock) -> None:
    """*clock* as the store's wall clock and as the deadline clock grace entries age on."""
    clock.install(monkeypatch, refresh_tokens)
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)


def test_grace_window_holds_when_the_wall_clock_steps_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wall clock set back an hour does not stretch the 60 s grace window.

    The grace entry lives only in this process, so its age is also read from the
    monotonic clock: past the real window a replay of the head gets no grace and the
    entry is evicted, while a replay inside the window is still absorbed.
    """
    clock = ManualClock()
    _install_grace_clocks(monkeypatch, clock)
    state = RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    state.mark_consumed(
        "jti1", chain_id="c1", exp=clock.time() + 30 * 86400, ip="1.2.3.4", replacement="R"
    )

    clock.advance(30)
    assert state.grace_replacement("c1", "jti1", "1.2.3.4", now=clock.time() - 3600) == "R"

    clock.advance(61)
    assert state.grace_replacement("c1", "jti1", "1.2.3.4", now=clock.time() - 3600) is None

    clock.advance(30)
    state.evict_expired(now=clock.time() - 3600)
    assert "c1" not in state._grace_replacements


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="time.monotonic() counts a sleep on Windows, so there is no stopped clock to model",
)
def test_grace_window_closes_across_a_suspend_that_time_monotonic_does_not_see(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A suspend past the window closes it, even with the wall clock set back on resume.

    ``time.monotonic()`` stops while the host is suspended (``CLOCK_MONOTONIC`` on Linux,
    the mach timebase on macOS). Here it stays frozen while the suspend-counting clock moves
    on, as after a resume, and the wall clock reads an hour behind. A same-address replay
    of the head 91 s later gets no grace, and the entry is evicted after 121 s.
    """
    clock = ManualClock()
    _install_grace_clocks(monkeypatch, clock)
    stopped_at = clock.monotonic()
    monkeypatch.setattr(clock.as_time_module(), "monotonic", lambda: stopped_at)
    state = RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    state.mark_consumed(
        "jti1", chain_id="c1", exp=clock.time() + 30 * 86400, ip="1.2.3.4", replacement="R"
    )

    clock.advance(91)
    assert state.grace_replacement("c1", "jti1", "1.2.3.4", now=clock.time() - 3600) is None

    clock.advance(30)
    state.evict_expired(now=clock.time() - 3600)
    assert "c1" not in state._grace_replacements


def test_the_grace_clock_is_the_one_that_counts_a_suspend(monkeypatch: pytest.MonkeyPatch) -> None:
    """The entry is aged on the platform deadline clock, whichever clock the host picks for it.

    The other tests' manual clock answers every clock with one reading, so this pins the
    source itself: each clock reads a different number here, and only the deadline clock
    may win.
    """
    # The family's clocks are the real ones, apart from the made-up id, which reads 500.
    family_time = _time_with(
        clock_gettime=lambda clk_id: (
            500.0 if clk_id == MADE_UP_CLOCK_ID else time.clock_gettime(clk_id)
        )
    )
    # Every clock the module could read for itself reads another number.
    own_time = _time_with(
        clock_gettime=lambda clk_id: -1.0, monotonic=lambda: -2.0, time=lambda: -3.0
    )
    # Through the facade, which reaches every module of its family that holds ``time``; set
    # before the made-up id is selected, so a reading between the two still has a clock.
    monkeypatch.setattr(platform_compat, "time", family_time)
    monkeypatch.setattr(platform_compat_runtime, "_DEADLINE_CLOCK_ID", MADE_UP_CLOCK_ID)
    monkeypatch.setattr(refresh_tokens, "time", own_time)

    assert refresh_tokens.grace_clock_now() == 500.0


def _clocked_refresh_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ManualClock, RefreshStateManager, list[str]]:
    """One manual clock on the store and the handler, a tmp store, and the audit outcomes."""
    clock = ManualClock()
    _install_grace_clocks(monkeypatch, clock)
    clock.install(monkeypatch, auth_refresh)
    state = RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    monkeypatch.setattr(refresh_tokens, "_state_singleton", state)
    monkeypatch.setattr(auth_refresh, "_refresh_rate_buckets", {})
    monkeypatch.setattr(auth_refresh, "_refresh_rate_last_sweep", float("-inf"))
    outcomes: list[str] = []

    def _record(_user_id: str, _operation: str, outcome: str, _error: str = "") -> None:
        outcomes.append(outcome)

    monkeypatch.setattr(auth_refresh, "_audit", _record)
    return clock, state, outcomes


def _cached_pair(clock: ManualClock) -> str:
    """The replacement pair a first tab's rotation recorded for the grace window."""
    return json.dumps(
        {
            "session_exp": clock.time() + 3600,
            "refresh_exp": clock.time() + 3600,
            "_access_token": "cached-access",
            "_refresh_token": "cached-refresh",
        }
    )


def _refresh_request(token: str, *, trust: TailnetTrust | None = None) -> web.Request:
    """A same-address POST /api/auth/refresh carrying *token* as the refresh cookie."""
    app = web.Application()
    app["port"] = PORT
    app["allowed_origins"] = {f"http://localhost:{PORT}"}
    if trust is not None:
        app["tailnet_trust"] = trust
    transport = MagicMock()
    transport.get_extra_info = lambda key, default=None: (
        (ADDRESS, 44444) if key == "peername" else default
    )
    return make_mocked_request(
        "POST",
        "/api/auth/refresh",
        headers={
            "Host": f"localhost:{PORT}",
            "Cookie": f"{refresh_cookie_name(str(PORT))}={token}",
        },
        app=app,
        transport=transport,
    )


def _assert_served_the_cached_pair(response: web.StreamResponse, pair: str) -> None:
    assert response.status == 200
    assert isinstance(response, web.Response) and isinstance(response.body, bytes)
    public: dict[str, Any] = {k: v for k, v in json.loads(pair).items() if not k.startswith("_")}
    assert json.loads(response.body) == public
    assert response.cookies[refresh_cookie_name(str(PORT))].value == "cached-refresh"


@pytest.mark.asyncio
async def test_a_duplicate_that_arrives_inside_the_window_is_served_after_a_slow_peer_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window is aged from when the duplicate arrives, not from after peer verification.

    The duplicate of the chain head reaches the handler one second before the window
    ends, and the tailnet daemon answers two seconds later. Read after that await, the
    age is past the window, both lookups miss and the handler revokes a chain nobody
    stole. With both samples taken on arrival, the duplicate gets the cached pair.
    """
    clock, state, outcomes = _clocked_refresh_endpoint(tmp_path, monkeypatch)
    token, chain_id, jti, exp = generate_refresh_token(
        "phone", family="fam", require_peer=True, peer_key=PHONE_PEER_KEY
    )
    pair = _cached_pair(clock)
    assert state.mark_consumed(
        jti, chain_id=chain_id, exp=exp, ip=ADDRESS, replacement=pair, peer_key=PHONE_PEER_KEY
    )

    async def _daemon_answers_after_the_window_ends(_request: Any, _trust: Any) -> ForwardedPeer:
        clock.advance(2)
        return PHONE_PEER

    monkeypatch.setattr(
        auth_refresh, "resolve_forwarded_peer", _daemon_answers_after_the_window_ends
    )
    clock.advance(REFRESH_GRACE_SECS - 1)
    response = await auth_refresh.api_auth_refresh(_refresh_request(token, trust=PHONE_TRUST))

    _assert_served_the_cached_pair(response, pair)
    assert outcomes[-1] == "grace_replay"
    assert not state.is_chain_revoked(chain_id)


@pytest.mark.asyncio
async def test_a_duplicate_that_waits_for_the_rotation_write_is_aged_from_its_arrival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lookup after the wait for a pending rotation uses the arrival samples too.

    The duplicate arrives after the first tab's rotation spent the jti and before a usable
    pair is installed (staged here as an empty replacement, which the handler reads as no
    pair). The rotation write lands during the wait and the worker resumes more than a
    window later. Read then, the age is past the window and the duplicate is told the
    rotation did not complete. Aged from its arrival, it gets the pair that landed.
    """
    clock, state, outcomes = _clocked_refresh_endpoint(tmp_path, monkeypatch)
    token, chain_id, jti, exp = generate_refresh_token("alice", family="fam")
    assert state.mark_consumed(jti, chain_id=chain_id, exp=exp, ip=ADDRESS, replacement="")
    pair = _cached_pair(clock)

    def _write_lands_then_the_worker_resumes_late(
        *_args: Any, timeout: float | None = None
    ) -> bool:
        if timeout == 0:
            # The handler's non-waiting probe: the rotation is pending.
            return True
        assert state.mark_consumed(jti, chain_id=chain_id, exp=exp, ip=ADDRESS, replacement=pair)
        clock.advance(REFRESH_GRACE_SECS + 1)
        return True

    monkeypatch.setattr(state, "await_pending_rotation", _write_lands_then_the_worker_resumes_late)
    response = await auth_refresh.api_auth_refresh(_refresh_request(token))

    _assert_served_the_cached_pair(response, pair)
    assert outcomes[-1] == "grace_replay"
    assert not state.is_chain_revoked(chain_id)
