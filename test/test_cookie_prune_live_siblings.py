"""A sign-in on one port must not log out a live Crew on another port.

Every gateway on 127.0.0.1 shares one browser cookie jar. A hub page with
embedded panes holds its live siblings' ``mc_token_<port>`` /
``mc_refresh_<port>`` cookies there, so once the jar passes the prune
threshold, whole ports are dropped longest-unissued first, only until the jar
is back under it: dead ports go, live ones (which keep re-issuing) stay, and
the jar still always shrinks.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _ok_handler,
    clear_nonces,
)

from kiro_crew.dashboard import refresh_tokens as rt
from kiro_crew.dashboard.handlers import auth_refresh as h
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware

PORT = 7777
LIVE = (5476, 17779)
# Oldest first: the order they must be dropped in.
DEAD = (6821, 6822, 6823)
HOUR = 3600.0


@pytest.fixture(autouse=True)
def _isolated_refresh_state(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(
        rt, "_state_singleton", rt.RefreshStateManager(tmp_path / "chains.json")
    )


def _foreign_token(iat: float, size: int = 600) -> str:
    """A token another gateway signed: readable payload, signature this one cannot check."""
    payload = json.dumps({"sub": "alice", "iat": iat, "pad": "p" * size}).encode()
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode() + ".c2lnbmVkLWVsc2V3aGVyZQ"


def _pair(port: int, iat: float, size: int = 600) -> dict[str, str]:
    token = _foreign_token(iat, size)
    return {f"mc_token_{port}": token, f"mc_refresh_{port}": token}


def _jar() -> dict[str, str]:
    """Two live siblings issued a minute ago, three ports dead for days: over 6 KiB."""
    now = time.time()
    jar: dict[str, str] = {}
    for port in LIVE:
        jar |= _pair(port, now - 60)
    for age, port in enumerate(DEAD):
        jar |= _pair(port, now - (100 - age) * HOUR)
    assert rt.cookie_jar_needs_pruning(jar)
    return jar


async def _sign_in(cookies: dict[str, str]) -> web.StreamResponse:
    req = _make_request(
        query={"token": generate_token("alice")},
        cookies=cookies,
        headers={"Host": f"localhost:{PORT}"},
    )
    app_get = req.app.get
    req.app.get = lambda key, *default: "" if key == "dashboard_url" else app_get(key, *default)
    resp = await token_auth_middleware()(req, _ok_handler)
    assert resp.status == 200
    return resp


def _refresh_trim(cookies: dict[str, str]) -> web.Response:
    app = web.Application()
    app["port"] = PORT
    transport = MagicMock()
    transport.get_extra_info = lambda key, default=None: default
    request = make_mocked_request(
        "POST",
        "/api/auth/refresh",
        headers={
            "Host": f"localhost:{PORT}",
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        },
        app=app,
        transport=transport,
    )
    resp = web.json_response({})
    h._expire_foreign_port_cookies(resp, request)
    return resp


def _expired(resp: web.StreamResponse) -> set[str]:
    return {name for name, morsel in resp.cookies.items() if morsel["max-age"] == "0"}


def _ports(names: set[str]) -> set[int]:
    return {int(name.rsplit("_", 1)[1]) for name in names}


def _left(jar: dict[str, str], expired: set[str]) -> dict[str, str]:
    return {name: value for name, value in jar.items() if name not in expired}


@pytest.mark.asyncio
async def test_signing_in_on_one_port_keeps_live_siblings_and_drops_dead_ports() -> None:
    jar = _jar()
    expired = _expired(await _sign_in(jar)) - {"mc_token"}
    assert _ports(expired) == {DEAD[0], DEAD[1]}
    assert not rt.cookie_jar_needs_pruning(_left(jar, expired))


def test_a_refresh_keeps_live_siblings_and_drops_dead_ports_oldest_first() -> None:
    jar = _jar()
    expired = _expired(_refresh_trim(jar))
    assert expired == {f"mc_{kind}_{port}" for kind in ("token", "refresh") for port in DEAD[:2]}
    assert not rt.cookie_jar_needs_pruning(_left(jar, expired))


def test_a_jar_of_live_ports_alone_still_shrinks_under_the_threshold() -> None:
    now = time.time()
    jar = _pair(LIVE[0], now - 120, 2000) | _pair(LIVE[1], now - 60, 2000)
    stale = rt.prunable_foreign_port_cookies(jar, PORT)
    assert _ports({name for name, _path in stale}) == {LIVE[0]}
    assert not rt.cookie_jar_needs_pruning(_left(jar, {name for name, _path in stale}))


def test_a_cookie_with_no_readable_issue_time_goes_first() -> None:
    now = time.time()
    jar = _pair(LIVE[0], now - 60, 1500) | {"mc_token_9999": "not-a-token" * 300}
    assert rt.prunable_foreign_port_cookies(jar, PORT) == [("mc_token_9999", "/")]


def test_a_small_jar_is_left_alone() -> None:
    assert rt.prunable_foreign_port_cookies(_pair(DEAD[0], 0.0, 10), PORT) == []
