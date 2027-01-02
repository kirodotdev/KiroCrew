"""The whole-install usage routes refuse an app token; an app reads its own turns.

``/api/usage`` and ``/api/usage/kiro`` serve the install's billing, plan, Codex windows
and per-model spend, so a request carrying an app claim is answered 404 and writes one
``app_isolation`` SEL row, as ``/api/usage/series`` and ``/api/usage/wrapped`` do. The
owner and the agent get the same 200 body as before, and an app keeps reading its own
rows from ``/api/usage/turns``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import sel as sel_mod
from kiro_crew.dashboard.handlers import telemetry
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers.usage import api_kiro_usage, api_usage
from kiro_crew.dashboard.handlers.usage_series import api_usage_series
from kiro_crew.dashboard.handlers.usage_wrapped import api_usage_wrapped

APP = "app-x"
_BILLING = {
    "credits_used": 412.5,
    "credits_plan": 1000,
    "credits_overage": 0,
    "percentage": 41.25,
    "cost_usd": 3.2,
    "resets": "2027-01-01",
    "plan": "Pro",
    "overage_rate": 0.04,
}


class _Sel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.rows.append(kw)


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> _Sel:
    sink = _Sel()
    monkeypatch.setattr(sel_mod, "sel", lambda: sink)
    return sink


@pytest.fixture()
def stub_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Synthetic usage data behind every reader the Kiro usage route calls."""

    async def _sessions() -> tuple[dict[str, Any], bool]:
        return {"total": 2}, False

    monkeypatch.setattr(usage_mod, "_CACHE", {})
    monkeypatch.setattr(usage_mod, "_CACHE_TS", 0.0)
    monkeypatch.setattr(usage_mod, "_usage_sessions_snapshot", _sessions)
    monkeypatch.setattr(usage_mod, "get_usage_cache", lambda: dict(_BILLING))
    monkeypatch.setattr(usage_mod, "read_codex_rate_limits", lambda: {"windows": []})
    monkeypatch.setattr(usage_mod, "_parse_token_history", lambda: {"days": []})
    monkeypatch.setattr(usage_mod.getpass, "getuser", lambda: "owner")


def _get(path: str, **claims: Any) -> Any:
    req = make_mocked_request("GET", path)
    for key, value in claims.items():
        req[key] = value
    return req


def _refused(operation: str) -> list[dict[str, Any]]:
    return [
        {
            "caller": APP,
            "operation": operation,
            "outcome": "denied",
            "source": "app_isolation",
            "error": "dashboard-only endpoint",
        }
    ]


# --- the bad case: an app reads the owner's billing -------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "path"), [(api_kiro_usage, "/api/usage/kiro"), (api_usage, "/api/usage")]
)
async def test_an_app_is_refused_the_kiro_usage_routes(
    audit: _Sel, stub_usage: None, handler: Any, path: str
) -> None:
    resp = await handler(_get(path, app=APP, auth_token="signed-app-token"))
    assert resp.status == 404
    body = json.loads(resp.body)
    assert body == {"error": "not found", "code": "not_found"}
    assert "billing" not in body
    assert audit.rows == _refused("usage_kiro")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "path"), [(api_kiro_usage, "/api/usage/kiro"), (api_usage, "/api/usage")]
)
async def test_a_failing_audit_still_answers_the_app_404(
    monkeypatch: pytest.MonkeyPatch, stub_usage: None, handler: Any, path: str
) -> None:
    def _broken() -> Any:
        raise RuntimeError("audit log could not start")

    monkeypatch.setattr(sel_mod, "sel", _broken)
    resp = await handler(_get(path, app=APP, auth_token="signed-app-token"))
    assert resp.status == 404
    assert json.loads(resp.body) == {"error": "not found", "code": "not_found"}


@pytest.mark.asyncio
async def test_a_warm_cache_is_not_served_to_an_app(audit: _Sel, stub_usage: None) -> None:
    owner = await api_kiro_usage(_get("/api/usage/kiro", app="", auth_token="dash"))
    assert owner.status == 200
    resp = await api_kiro_usage(_get("/api/usage/kiro", app=APP, auth_token="signed-app-token"))
    assert resp.status == 404
    assert "billing" not in json.loads(resp.body)


# --- legit uses that keep working -------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claims",
    [
        {"app": "", "auth_token": "signed-dashboard-token"},  # the owner in the dashboard
        {"internal_auth": True},  # the agent / CLI over the internal secret
    ],
)
@pytest.mark.parametrize(
    ("handler", "path"), [(api_kiro_usage, "/api/usage/kiro"), (api_usage, "/api/usage")]
)
async def test_the_owner_and_the_agent_read_the_same_body(
    audit: _Sel, stub_usage: None, claims: dict[str, Any], handler: Any, path: str
) -> None:
    resp = await handler(_get(path, **claims))
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["billing"] == _BILLING
    assert body["username"] == "owner"
    assert body["sessions"] == {"total": 2}
    assert body["codex"] == {"windows": []}
    assert body["tokens"] == {"days": []}
    assert audit.rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "path", "operation"),
    [
        (api_usage_series, "/api/usage/series", "usage_series"),
        (api_usage_wrapped, "/api/usage/wrapped?year=2026", "usage_wrapped"),
    ],
)
async def test_series_and_wrapped_keep_their_refusal(
    audit: _Sel, handler: Any, path: str, operation: str
) -> None:
    resp = await handler(_get(path, app=APP, auth_token="signed-app-token"))
    assert resp.status == 404
    assert json.loads(resp.body) == {"error": "not found", "code": "not_found"}
    assert audit.rows == _refused(operation)


@pytest.mark.asyncio
async def test_an_app_still_reads_its_own_turns(
    audit: _Sel, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def _turns(slot: str, days: int, *, app: str | None = None, until: Any = None) -> list:
        seen.update(slot=slot, app=app)
        return [{"credits": 1.0}]

    monkeypatch.setattr(telemetry, "_app_is_enabled", lambda _name: True)
    monkeypatch.setattr(telemetry, "slot_turn_usage", _turns)
    resp = await telemetry.api_usage_turns(
        _get("/api/usage/turns?slot=app-x--bot", app=APP, auth_token="signed-app-token")
    )
    assert resp.status == 200
    assert seen == {"slot": "app-x--bot", "app": APP}
    assert [r["outcome"] for r in audit.rows] == ["allowed"]


def test_the_exact_turns_grant_admits_only_the_turns_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import token_auth
    from kiro_crew.dashboard import token_auth_app_scope as scope

    # Through the facade: ``_sel_fn`` is shared by the token-auth family.
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: _Sel())
    monkeypatch.setattr(scope, "_app_api_allowlist", lambda _app: ["=/api/usage/turns"])
    allowed = {
        p: scope.app_token_path_allowed(APP, p)
        for p in ("/api/usage/turns", "/api/usage", "/api/usage/kiro")
    }
    assert allowed == {"/api/usage/turns": True, "/api/usage": False, "/api/usage/kiro": False}
