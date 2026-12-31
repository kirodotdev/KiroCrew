"""Tests for the WakaTime dashboard export handler.

No network: ``service.build_client`` is patched to a stub client whose read
verbs return canned data, so the handler is exercised end to end through an
aiohttp TestClient without touching WakaTime.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.wakatime as wt
import kiro_crew.wakatime.service as wt_service
from kiro_crew.config import live
from kiro_crew.dashboard.handlers.wakatime import _csv_safe, _rows_by_project
from kiro_crew.secrets import read_audit


class _StubClient:
    def __init__(
        self,
        *,
        summaries: list | None = None,
        stats: dict | None = None,
        fail: bool = False,
        rejected: bool = False,
        api_base: str = "https://wakatime.com/api/v1",
    ) -> None:
        self.api_base = api_base
        self._summaries = summaries or []
        self._stats = stats or {}
        self._fail = fail
        self._rejected = rejected
        self.closed = False

    async def fetch_summaries(self, start: str, end: str, *, project: Any = None) -> list:
        if self._rejected:
            from kiro_crew.wakatime import WakaTimeAuthError

            raise WakaTimeAuthError("stub: summaries read refused")
        if self._fail:
            from kiro_crew.wakatime import WakaTimeUnavailableError

            raise WakaTimeUnavailableError("stub: summaries request failed")
        return self._summaries

    async def fetch_stats(self, wakatime_range: str = "last_7_days") -> dict:
        if self._rejected:
            from kiro_crew.wakatime import WakaTimeAuthError

            raise WakaTimeAuthError("stub: stats read refused")
        if self._fail:
            from kiro_crew.wakatime import WakaTimeUnavailableError

            raise WakaTimeUnavailableError("stub: stats request failed")
        return self._stats

    async def close(self) -> None:
        self.closed = True


def _app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/wakatime/stats", wt.api_wakatime_stats)
    app.router.add_get("/api/wakatime/export", wt.api_wakatime_export)
    return app


@pytest.mark.asyncio
async def test_export_csv_groups_by_project() -> None:
    summaries = [
        {
            "projects": [
                {"name": "oneka", "total_seconds": 3600},
                {"name": "noscere", "total_seconds": 1800},
            ]
        },
        {"projects": [{"name": "oneka", "total_seconds": 1800}]},
    ]
    stub = _StubClient(summaries=summaries)
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-09-01&end=2026-09-03")
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("text/csv")
            assert "attachment" in resp.headers["Content-Disposition"]
            body = await resp.text()
    lines = body.strip().splitlines()
    assert lines[0] == "project,hours,seconds"
    # oneka: 5400s = 1.5h sorts first
    assert lines[1].startswith("oneka,1.5,5400")
    assert lines[2].startswith("noscere,0.5,1800")
    assert stub.closed is True


@pytest.mark.asyncio
async def test_stats_returns_payload_when_configured() -> None:
    stub = _StubClient(stats={"languages": [{"name": "Python", "total_seconds": 3600}]})
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/stats?range=last_7_days")
            assert resp.status == 200
            data = await resp.json()
    assert data == {
        "configured": True,
        "range": "last_7_days",
        "stats": {"languages": [{"name": "Python", "total_seconds": 3600}]},
    }
    assert stub.closed is True


@pytest.mark.asyncio
async def test_stats_empty_state_when_unconfigured() -> None:
    with patch.object(wt_service, "build_client", return_value=None):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/stats")
            assert resp.status == 200
            assert await resp.json() == {"configured": False}


@pytest.mark.asyncio
async def test_stats_rejects_unknown_range() -> None:
    with patch.object(wt_service, "build_client", return_value=_StubClient()):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/stats?range=all_time")
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_range"


@pytest.mark.asyncio
async def test_stats_returns_502_when_upstream_fails() -> None:
    stub = _StubClient(fail=True)
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/stats?range=last_7_days")
            assert resp.status == 502
            assert (await resp.json())["code"] == "upstream_unavailable"


@pytest.mark.asyncio
async def test_stats_asks_to_reconnect_when_wakatime_refuses_the_read() -> None:
    # A 401/403 on a read is a refused credential, not an outage.
    stub = _StubClient(rejected=True)
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/stats?range=last_7_days")
            assert resp.status == 502
            body = await resp.json()
    assert body["code"] == "reconnect_required"
    assert "Reconnect WakaTime" in body["error"]
    assert "unreachable" not in body["error"]
    assert stub.closed is True


@pytest.mark.asyncio
async def test_self_hosted_refused_read_keeps_the_api_key_error() -> None:
    # A self-hosted backend never receives the OAuth token, so "reconnect"
    # cannot fix a refused key there.
    stub = _StubClient(rejected=True, api_base="https://wakapi.example.com/api/compat/wakatime/v1")
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/stats?range=last_7_days")
            assert resp.status == 502
            assert (await resp.json())["code"] == "upstream_unavailable"
    assert stub.closed is True


@pytest.mark.asyncio
async def test_export_asks_to_reconnect_when_wakatime_refuses_the_read() -> None:
    stub = _StubClient(rejected=True)
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-09-01&end=2026-09-02")
            assert resp.status == 502
            assert (await resp.json())["code"] == "reconnect_required"
    assert stub.closed is True


@pytest.mark.asyncio
async def test_export_json_format() -> None:
    summaries = [{"projects": [{"name": "oneka", "total_seconds": 7200}]}]
    with patch.object(wt_service, "build_client", return_value=_StubClient(summaries=summaries)):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get(
                "/api/wakatime/export?start=2026-09-01&end=2026-09-02&format=json"
            )
            assert resp.status == 200
            # JSON export downloads as a file, so callers do not lose the
            # dashboard to a raw blob in the same tab.
            assert "attachment" in resp.headers["Content-Disposition"]
            assert resp.headers["Content-Type"].startswith("application/json")
            data = await resp.json()
    assert data["configured"] is True
    assert data["projects"] == [{"project": "oneka", "seconds": 7200.0, "hours": 2.0}]


@pytest.mark.asyncio
async def test_export_rejects_bad_format() -> None:
    with patch.object(wt_service, "build_client", return_value=_StubClient()):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get(
                "/api/wakatime/export?start=2026-09-01&end=2026-09-02&format=pdf"
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_format"


@pytest.mark.asyncio
async def test_export_rejects_bad_date() -> None:
    with patch.object(wt_service, "build_client", return_value=_StubClient()):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-9-1&end=2026-09-02")
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_date"


@pytest.mark.asyncio
async def test_export_rejects_start_after_end() -> None:
    with patch.object(wt_service, "build_client", return_value=_StubClient()):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-09-05&end=2026-09-01")
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_range"


@pytest.mark.asyncio
async def test_export_empty_state_when_unconfigured() -> None:
    with patch.object(wt_service, "build_client", return_value=None):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-09-01&end=2026-09-02")
            assert resp.status == 200
            assert await resp.json() == {"configured": False}


@pytest.mark.asyncio
async def test_export_returns_502_when_summaries_request_fails() -> None:
    stub = _StubClient(fail=True)
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-09-01&end=2026-09-02")
            assert resp.status == 502
            assert (await resp.json())["code"] == "upstream_unavailable"


@pytest.mark.asyncio
async def test_export_empty_range_is_200_csv_header_only() -> None:
    stub = _StubClient(summaries=[])
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-09-01&end=2026-09-02")
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("text/csv")
            body = await resp.text()
    assert body.strip().splitlines() == ["project,hours,seconds"]


@pytest.mark.asyncio
async def test_export_rejects_invalid_calendar_date() -> None:
    stub = _StubClient(summaries=[{"projects": [{"name": "a", "total_seconds": 60}]}])
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=2026-02-30&end=2026-03-01")
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_date"


@pytest.mark.asyncio
async def test_export_rejects_compact_date() -> None:
    stub = _StubClient(summaries=[{"projects": [{"name": "a", "total_seconds": 60}]}])
    with patch.object(wt_service, "build_client", return_value=stub):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.get("/api/wakatime/export?start=20260901&end=2026-09-02")
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_date"


def test_rows_by_project_folds_and_sorts() -> None:
    summaries = [
        {"projects": [{"name": "a", "total_seconds": 100}, {"name": "b", "total_seconds": 300}]},
        {"projects": [{"name": "a", "total_seconds": 50}]},
        {"projects": None},
        {},
    ]
    rows = _rows_by_project(summaries)
    assert rows == [
        {"project": "b", "seconds": 300.0, "hours": round(300 / 3600, 4)},
        {"project": "a", "seconds": 150.0, "hours": round(150 / 3600, 4)},
    ]


def test_csv_safe_neutralizes_leading_formula_triggers() -> None:
    assert _csv_safe("=cmd|'/C calc'!A0") == "'=cmd|'/C calc'!A0"
    assert _csv_safe("+1+1") == "'+1+1"
    assert _csv_safe("-2") == "'-2"
    assert _csv_safe("@SUM(A1)") == "'@SUM(A1)"
    assert _csv_safe("\tx") == "'\tx"
    assert _csv_safe("my-project") == "my-project"
    assert _csv_safe("") == ""


# ── OAuth flow handlers ──

from unittest.mock import AsyncMock  # noqa: E402

import kiro_crew.dashboard.handlers._shared as _shared  # noqa: E402
import kiro_crew.wakatime.oauth as wt_oauth  # noqa: E402


def _oauth_app() -> web.Application:
    app = web.Application()
    app.router.add_post("/api/wakatime/oauth/authorize", wt.api_wakatime_oauth_authorize)
    app.router.add_get("/api/wakatime/oauth/callback", wt.api_wakatime_oauth_callback)
    app.router.add_post("/api/wakatime/oauth/disconnect", wt.api_wakatime_oauth_disconnect)
    app.router.add_get("/api/wakatime/oauth/status", wt.api_wakatime_oauth_status)
    return app


def _allow_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_shared, "require_owner_dashboard_request", AsyncMock(return_value=None))


@pytest.mark.asyncio
async def test_authorize_returns_url_and_sets_state_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_owner(monkeypatch)
    monkeypatch.setattr(
        wt_oauth,
        "build_authorize_url",
        lambda redirect: ("https://wakatime.com/oauth/authorize?x=1", "st8"),
    )
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.post("/api/wakatime/oauth/authorize")
        assert resp.status == 200
        assert (await resp.json())["authorize_url"].startswith(
            "https://wakatime.com/oauth/authorize"
        )
        assert "wakatime_oauth_state" in resp.cookies


@pytest.mark.asyncio
async def test_authorize_state_cookie_secure_behind_https_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_owner(monkeypatch)
    monkeypatch.setattr(
        wt_oauth,
        "build_authorize_url",
        lambda redirect: ("https://wakatime.com/oauth/authorize?x=1", "st8"),
    )
    async with TestClient(TestServer(_oauth_app())) as client:
        # The TestClient peer is loopback, which is what is_https_request requires
        # before trusting X-Forwarded-Proto, so a TLS-terminating proxy forwarding
        # plain HTTP still yields a Secure cookie.
        resp = await client.post(
            "/api/wakatime/oauth/authorize", headers={"X-Forwarded-Proto": "https"}
        )
        assert resp.status == 200
        cookie = resp.cookies["wakatime_oauth_state"]
        assert cookie["secure"]


@pytest.mark.asyncio
async def test_authorize_409_when_started_off_the_configured_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # dashboard.url names a public host but the owner is on localhost: the
    # host-only state cookie would never reach the callback, so refuse before
    # issuing any state and return where to start instead.
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    monkeypatch.setattr(
        wt, "_oauth_redirect_uri", lambda _r: "https://kiro.example.com/api/wakatime/oauth/callback"
    )
    built: list[str] = []
    monkeypatch.setattr(
        wt_oauth, "build_authorize_url", lambda redirect: built.append(redirect) or ("u", "s")
    )
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.post("/api/wakatime/oauth/authorize")
        assert resp.status == 409
        body = await resp.json()
        assert body["code"] == "wrong_host"
        assert body["dashboard_url"] == "https://kiro.example.com/settings/usage?view=wakatime"
        assert "wakatime_oauth_state" not in resp.cookies
    assert built == []
    assert wt._pending_oauth_states == {}


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("kiro.example.com", True),  # proxy forwarded Host without the port
        ("kiro.example.com:8443", True),
        ("KIRO.example.com:8443", True),  # hostnames are case-insensitive
        # Another port on the same host: its session cookie (mc_token_<port>)
        # would not reach the callback, so send the owner to the configured one.
        ("kiro.example.com:9000", False),
        ("kiro.example.com:abc", True),  # unreadable port: hostnames decide
        ("localhost:5476", False),
        ("evil.example.com:8443", False),
    ],
)
@pytest.mark.asyncio
async def test_authorize_host_check_allows_a_dropped_port_but_not_another_port(
    monkeypatch: pytest.MonkeyPatch, host: str, allowed: bool
) -> None:
    from aiohttp.test_utils import make_mocked_request

    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    monkeypatch.setattr(
        wt,
        "_oauth_redirect_uri",
        lambda _r: "https://kiro.example.com:8443/api/wakatime/oauth/callback",
    )
    monkeypatch.setattr(wt_oauth, "build_authorize_url", lambda redirect: ("u", "s"))
    request = make_mocked_request("POST", "/api/wakatime/oauth/authorize", headers={"Host": host})
    resp = await wt.api_wakatime_oauth_authorize(request)
    assert (resp.status == 200) is allowed


@pytest.mark.asyncio
async def test_authorize_400_when_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_owner(monkeypatch)

    def _boom(_redirect: str) -> None:
        raise wt_oauth.WakaTimeOAuthError("no client id", code="not_configured")

    monkeypatch.setattr(wt_oauth, "build_authorize_url", _boom)
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.post("/api/wakatime/oauth/authorize")
        assert resp.status == 400
        assert (await resp.json())["code"] == "not_configured"


@pytest.fixture
def oauth_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> wt_oauth.SecretVault:
    monkeypatch.setattr(wt_oauth, "config_dir", lambda: tmp_path)
    return wt_oauth.SecretVault(tmp_path)


@pytest.mark.parametrize("has_secret", [False, True])
@pytest.mark.parametrize("connected", [False, True])
@pytest.mark.asyncio
async def test_status_reports_connected_and_client_configured(
    monkeypatch: pytest.MonkeyPatch,
    oauth_vault: wt_oauth.SecretVault,
    has_secret: bool,
    connected: bool,
) -> None:
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt_oauth, "read_access_token", lambda: "stored-access" if connected else "")
    if has_secret:
        oauth_vault.set_sync(wt_oauth.CRED_WAKATIME_OAUTH_CLIENT_SECRET, "placeholder-secret")

    class _Cfg:
        class wakatime:
            oauth_client_id = "client-123"

    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda cls: _Cfg())
    )
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.get("/api/wakatime/oauth/status")
        assert resp.status == 200
        assert await resp.json() == {"connected": connected, "client_configured": has_secret}


@pytest.mark.asyncio
async def test_status_loads_config_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
    oauth_vault: wt_oauth.SecretVault,
) -> None:
    # KiroCrewConfig.load reads (and may rewrite) config.json; on the gateway
    # loop it would stall every other request.
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt_oauth, "read_access_token", lambda: "")
    on_loop: list[bool] = []
    oauth_vault.set_sync(wt_oauth.CRED_WAKATIME_OAUTH_CLIENT_SECRET, "placeholder-secret")

    class _Cfg:
        class wakatime:
            oauth_client_id = "client-123"

    def _load(cls: Any) -> Any:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return _Cfg()

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(_load))
    # The secret read beside the client-id read asks the vault's read audit
    # whether it is on; with no live snapshot that loads config.json once per
    # TTL and caches the answer process-wide. Start both cold so the count does
    # not depend on which test ran first: one load for the client id, one for
    # the audit switch.
    monkeypatch.setattr(live, "snapshot", lambda: None)
    monkeypatch.setattr(read_audit, "_loaded", None)
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.get("/api/wakatime/oauth/status")
        assert resp.status == 200
        assert (await resp.json())["client_configured"] is True
    assert on_loop == [False, False]


@pytest.mark.asyncio
async def test_status_reports_disconnected_when_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt_oauth, "read_access_token", lambda: "")

    class _Cfg:
        class wakatime:
            oauth_client_id = ""

    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda cls: _Cfg())
    )
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.get("/api/wakatime/oauth/status")
        assert resp.status == 200
        assert await resp.json() == {"connected": False, "client_configured": False}


@pytest.mark.asyncio
async def test_callback_redirects_error_on_state_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_owner(monkeypatch)
    async with TestClient(TestServer(_oauth_app())) as client:
        # No state cookie set, so the echoed state cannot match.
        resp = await client.get(
            "/api/wakatime/oauth/callback?code=abc&state=forged", allow_redirects=False
        )
        assert resp.status == 302
        assert resp.headers["Location"].startswith("/settings/usage?view=wakatime&")
        assert "wakatime_oauth=error" in resp.headers["Location"]
        assert "state_mismatch" in resp.headers["Location"]


@pytest.mark.asyncio
async def test_callback_exchanges_and_redirects_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_owner(monkeypatch)
    monkeypatch.setattr(
        wt_oauth,
        "exchange_code",
        AsyncMock(
            return_value=wt_oauth.OAuthTokens(access_token="a", refresh_token="r", expires_at=1)
        ),
    )
    monkeypatch.setattr(wt_oauth, "store_tokens", lambda _t: None)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    wt._remember_oauth_state("good")
    async with TestClient(TestServer(_oauth_app())) as client:
        client.session.cookie_jar.update_cookies({"wakatime_oauth_state": "good"})
        resp = await client.get(
            "/api/wakatime/oauth/callback?code=abc&state=good", allow_redirects=False
        )
        assert resp.status == 302
        assert resp.headers["Location"] == "/settings/usage?view=wakatime&wakatime_oauth=connected"
        # The state is single-use: replaying the same callback is refused.
        replay = await client.get(
            "/api/wakatime/oauth/callback?code=abc&state=good", allow_redirects=False
        )
        assert "state_mismatch" in replay.headers["Location"]


@pytest.mark.asyncio
async def test_callback_refuses_a_planted_cookie_state_the_gateway_never_issued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A page on another port of the same host can set the state cookie and send
    # a matching state. The gateway never issued it, so no exchange runs.
    _allow_owner(monkeypatch)
    exchange = AsyncMock()
    monkeypatch.setattr(wt_oauth, "exchange_code", exchange)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    async with TestClient(TestServer(_oauth_app())) as client:
        client.session.cookie_jar.update_cookies({"wakatime_oauth_state": "planted"})
        resp = await client.get(
            "/api/wakatime/oauth/callback?code=abc&state=planted", allow_redirects=False
        )
        assert resp.status == 302
        assert "state_mismatch" in resp.headers["Location"]
    exchange.assert_not_awaited()


@pytest.mark.asyncio
async def test_callback_refuses_a_non_ascii_state_cookie_as_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_owner(monkeypatch)
    exchange = AsyncMock()
    monkeypatch.setattr(wt_oauth, "exchange_code", exchange)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    wt._remember_oauth_state("good")
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.get(
            "/api/wakatime/oauth/callback?code=abc&state=good",
            headers={"Cookie": "wakatime_oauth_state=g\u00f6od"},
            allow_redirects=False,
        )
        assert (resp.status, "state_mismatch" in resp.headers.get("Location", "")) == (302, True)
    exchange.assert_not_awaited()


@pytest.mark.asyncio
async def test_authorize_records_the_state_the_callback_accepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    monkeypatch.setattr(
        wt_oauth,
        "build_authorize_url",
        lambda redirect: ("https://wakatime.com/oauth/authorize?x=1", "issued"),
    )
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.post("/api/wakatime/oauth/authorize")
        assert resp.status == 200
    assert set(wt._pending_oauth_states) == {"issued"}


def test_pending_oauth_states_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    for i in range(wt._OAUTH_STATE_MAX + 5):
        wt._remember_oauth_state(f"s{i}")
    assert len(wt._pending_oauth_states) == wt._OAUTH_STATE_MAX
    # The newest state survives; the oldest ones were dropped first.
    assert f"s{wt._OAUTH_STATE_MAX + 4}" in wt._pending_oauth_states
    assert "s0" not in wt._pending_oauth_states


@pytest.mark.asyncio
async def test_disconnect_revokes_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_owner(monkeypatch)
    revoke = AsyncMock()
    cleared: list[bool] = []
    monkeypatch.setattr(wt_oauth, "revoke_tokens", revoke)
    monkeypatch.setattr(wt_oauth, "clear_tokens", lambda: cleared.append(True))
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.post("/api/wakatime/oauth/disconnect")
        assert resp.status == 200
        assert (await resp.json()) == {"disconnected": True}
    revoke.assert_awaited_once()
    assert cleared == [True]


@pytest.mark.asyncio
async def test_disconnect_clears_even_when_revoke_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_owner(monkeypatch)

    async def _revoke_boom() -> None:
        raise asyncio.TimeoutError

    cleared: list[bool] = []
    monkeypatch.setattr(wt_oauth, "revoke_tokens", _revoke_boom)
    monkeypatch.setattr(wt_oauth, "clear_tokens", lambda: cleared.append(True))
    async with TestClient(TestServer(_oauth_app())) as client:
        resp = await client.post("/api/wakatime/oauth/disconnect")
        # The provider revoke blew up, but the local tokens must still be gone,
        # so the request surfaces a server error rather than falsely reporting a
        # clean disconnect (aiohttp maps the uncaught TimeoutError to 504).
        assert resp.status >= 500
    assert cleared == [True]


def _mock_config(monkeypatch: pytest.MonkeyPatch, dashboard_url: str) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    class _Dash:
        url = dashboard_url

    class _Cfg:
        dashboard = _Dash()

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(lambda: _Cfg()))


def test_oauth_redirect_uri_prefers_configured_dashboard_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp.test_utils import make_mocked_request

    _mock_config(monkeypatch, "https://kiro.example.com:8443")
    request = make_mocked_request(
        "GET", "/api/wakatime/oauth/authorize", headers={"Host": "attacker.example"}
    )
    uri = wt._oauth_redirect_uri(request)
    assert uri == "https://kiro.example.com:8443/api/wakatime/oauth/callback"


@pytest.mark.parametrize(
    ("dashboard_url", "expected"),
    [
        (
            "https://gateway.example.com/proxy/kirocrew",
            "https://gateway.example.com/proxy/kirocrew/api/wakatime/oauth/callback",
        ),
        (
            "https://gateway.example.com/proxy/kirocrew/",
            "https://gateway.example.com/proxy/kirocrew/api/wakatime/oauth/callback",
        ),
        ("https://kiro.example.com", "https://kiro.example.com/api/wakatime/oauth/callback"),
        ("https://kiro.example.com/", "https://kiro.example.com/api/wakatime/oauth/callback"),
        (
            "https://gateway.example.com:8443/proxy/kirocrew/",
            "https://gateway.example.com:8443/proxy/kirocrew/api/wakatime/oauth/callback",
        ),
        (
            "gateway.example.com:8080/proxy/kirocrew",
            "http://gateway.example.com:8080/proxy/kirocrew/api/wakatime/oauth/callback",
        ),
    ],
)
def test_oauth_redirect_uri_keeps_the_dashboard_sub_path(
    monkeypatch: pytest.MonkeyPatch, dashboard_url: str, expected: str
) -> None:
    from aiohttp.test_utils import make_mocked_request

    _mock_config(monkeypatch, dashboard_url)
    request = make_mocked_request("GET", "/api/wakatime/oauth/authorize")
    assert wt._oauth_redirect_uri(request) == expected


@pytest.mark.asyncio
async def test_sub_path_dashboard_scopes_the_state_cookie_and_start_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp.test_utils import make_mocked_request

    # The browser sees the callback under the proxy's sub-path, so the state
    # cookie must carry that path or the browser never sends it back.
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    _mock_config(monkeypatch, "https://gateway.example.com/proxy/kirocrew/")
    monkeypatch.setattr(wt_oauth, "build_authorize_url", lambda redirect: ("u", "s"))
    external_path = "/proxy/kirocrew/api/wakatime/oauth/callback"

    request = make_mocked_request(
        "POST", "/api/wakatime/oauth/authorize", headers={"Host": "gateway.example.com"}
    )
    resp = await wt.api_wakatime_oauth_authorize(request)
    assert resp.status == 200
    assert resp.cookies["wakatime_oauth_state"]["path"] == external_path

    # Started on another host: the link back opens the panel inside the sub-path.
    request = make_mocked_request(
        "POST", "/api/wakatime/oauth/authorize", headers={"Host": "localhost:5476"}
    )
    resp = await wt.api_wakatime_oauth_authorize(request)
    assert resp.status == 409
    assert json.loads(resp.body)["dashboard_url"] == (
        "https://gateway.example.com/proxy/kirocrew/settings/usage?view=wakatime"
    )

    # A finished callback clears the cookie on the same external path.
    async def _exchange(_code: str, _redirect: str) -> dict[str, str]:
        return {}

    monkeypatch.setattr(wt_oauth, "exchange_code", _exchange)
    monkeypatch.setattr(wt_oauth, "store_tokens", lambda _tokens: None)
    wt._remember_oauth_state("s")
    request = make_mocked_request(
        "GET",
        "/api/wakatime/oauth/callback?code=c&state=s",
        headers={"Host": "gateway.example.com", "Cookie": "wakatime_oauth_state=s"},
    )
    with pytest.raises(web.HTTPFound) as done:
        await wt.api_wakatime_oauth_callback(request)
    assert done.value.cookies["wakatime_oauth_state"]["path"] == external_path
    # The return lands inside the sub-path, on success and on failure.
    panel = "https://gateway.example.com/proxy/kirocrew/settings/usage?view=wakatime"
    assert done.value.location == panel + "&wakatime_oauth=connected"
    request = make_mocked_request(
        "GET",
        "/api/wakatime/oauth/callback?code=c&state=replayed",
        headers={"Host": "gateway.example.com"},
    )
    with pytest.raises(web.HTTPFound) as refused:
        await wt.api_wakatime_oauth_callback(request)
    assert refused.value.location == panel + "&wakatime_oauth=error&reason=state_mismatch"


def test_oauth_redirect_uri_falls_back_to_request_origin_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp.test_utils import make_mocked_request

    _mock_config(monkeypatch, "")
    request = make_mocked_request(
        "GET", "/api/wakatime/oauth/authorize", headers={"Host": "localhost:5476"}
    )
    uri = wt._oauth_redirect_uri(request)
    assert uri == "http://localhost:5476/api/wakatime/oauth/callback"


def _forwarded_request(forwarded_host: str, *, allowed: set[str], host: str = "127.0.0.1:5476"):
    from aiohttp.test_utils import make_mocked_request

    app = web.Application()
    app["allowed_origins"] = allowed
    return make_mocked_request(
        "GET",
        "/api/wakatime/oauth/authorize",
        headers={"Host": host, "X-Forwarded-Host": forwarded_host},
        app=app,
    )


_LOOPBACK_ORIGINS = {"http://127.0.0.1:5476", "http://localhost:5476"}


@pytest.mark.parametrize(
    ("origin", "forwarded", "expected"),
    [
        # tailscale serve fronts the dashboard on 443 with its MagicDNS name.
        ("https://box.tail1234.ts.net", "box.tail1234.ts.net", "box.tail1234.ts.net"),
        # The built-in tunnel adds its public origin at connect.
        (
            "https://abc123.tunnel.example.net",
            "abc123.tunnel.example.net",
            "abc123.tunnel.example.net",
        ),
        # A managed proxy or KIROCREW_CORS_ORIGINS entry with an explicit port.
        ("https://kiro.example.com:8443", "kiro.example.com:8443", "kiro.example.com:8443"),
        # A proxy chain: only the first, client-facing, value counts.
        (
            "https://kiro.example.com:8443",
            "kiro.example.com:8443, 10.0.0.2",
            "kiro.example.com:8443",
        ),
    ],
)
def test_oauth_redirect_uri_honors_an_allowed_forwarded_host_and_keeps_its_port(
    monkeypatch: pytest.MonkeyPatch, origin: str, forwarded: str, expected: str
) -> None:
    _mock_config(monkeypatch, "")
    request = _forwarded_request(forwarded, allowed=_LOOPBACK_ORIGINS | {origin})
    assert wt._forwarded_host(request) == expected
    assert wt._oauth_redirect_uri(request) == f"http://{expected}/api/wakatime/oauth/callback"


@pytest.mark.parametrize(
    "forwarded",
    [
        "evil.example",
        "evil.example:8443",
        "evil.example, box.tail1234.ts.net",  # the allowed host is not first
        "box.tail1234.ts.net:abc",  # malformed port
        "[box.tail1234.ts.net]",  # bracketed non-IPv6
        "box.tail1234.ts.net/@evil.example",
    ],
)
def test_oauth_redirect_uri_ignores_a_forwarded_host_that_is_not_allowed(
    monkeypatch: pytest.MonkeyPatch, forwarded: str
) -> None:
    _mock_config(monkeypatch, "")
    request = _forwarded_request(
        forwarded, allowed=_LOOPBACK_ORIGINS | {"https://box.tail1234.ts.net"}
    )
    assert wt._oauth_redirect_uri(request) == "http://127.0.0.1:5476/api/wakatime/oauth/callback"


def test_oauth_redirect_uri_ignores_a_forwarded_host_without_an_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_config(monkeypatch, "")
    request = _forwarded_request("localhost:9999", allowed=set())
    assert wt._oauth_redirect_uri(request) == "http://127.0.0.1:5476/api/wakatime/oauth/callback"


def test_forwarded_proto_comes_from_is_https_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import origin as origin_mod

    _mock_config(monkeypatch, "")
    request = _forwarded_request("box.tail1234.ts.net", allowed={"https://box.tail1234.ts.net"})
    monkeypatch.setattr(origin_mod, "is_https_request", lambda _r: True)
    assert (
        wt._oauth_redirect_uri(request) == "https://box.tail1234.ts.net/api/wakatime/oauth/callback"
    )
    monkeypatch.setattr(origin_mod, "is_https_request", lambda _r: False)
    assert (
        wt._oauth_redirect_uri(request) == "http://box.tail1234.ts.net/api/wakatime/oauth/callback"
    )


@pytest.mark.asyncio
async def test_authorize_host_check_uses_the_same_forwarded_host_as_the_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A forged X-Forwarded-Host must not be the "start here" host either.
    _allow_owner(monkeypatch)
    monkeypatch.setattr(wt, "_pending_oauth_states", {})
    _mock_config(monkeypatch, "")
    built: list[str] = []
    monkeypatch.setattr(
        wt_oauth, "build_authorize_url", lambda redirect: built.append(redirect) or ("u", "s")
    )
    allowed = _LOOPBACK_ORIGINS | {"https://kiro.example.com:8443"}
    honored = _forwarded_request("kiro.example.com:8443", allowed=allowed)
    forged = _forwarded_request("evil.example", allowed=allowed)
    assert (await wt.api_wakatime_oauth_authorize(honored)).status == 200
    assert (await wt.api_wakatime_oauth_authorize(forged)).status == 200
    assert built == [
        "http://kiro.example.com:8443/api/wakatime/oauth/callback",
        "http://127.0.0.1:5476/api/wakatime/oauth/callback",
    ]
