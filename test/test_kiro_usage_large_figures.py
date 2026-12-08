"""A usage answer whose credit figures pass 1,000,000 still gives a reading.

``_map_response`` reads the plan's limit and used amount through ``_bounded``,
which drops any figure above ``_MAX_CREDITS``. A shared credit pool puts figures
past a million within reach of one account: each seat adds 500 credits a month,
and a user's limit may be set up to the pool's credits. Such an account must get
a reading on the credit pill, in the chat's ``/usage`` and in a plan-credit
alert, and an account that crosses a million used credits mid-cycle must get
its new reading instead of keeping the last one dimmed as stale.

The answer is faked at the HTTP transport (``kiro_usage_api._post``); the
mapping, Crew's sign-in refresh, the GET route, the chat ``/usage`` text and the
alert decision are the real ones. A figure above the bound or otherwise not a
credit count, a plan with no limit, ordinary plans and a 999,999 limit keep
their answers.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.sessions as sessions_mod
from kiro_crew.dashboard import kas_local_commands
from kiro_crew.dashboard.handlers import plan_credit_alerts

_ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/EXAMPLE"
_FP = "fp-a"
_CLAIMS = {"identity": "social", "provider": "Google"}


def _answer(used: object, limit: object, **pool: object) -> dict:
    """A GetUsageLimits answer with one CREDIT pool."""
    entry = {"resourceType": "CREDIT", "currentUsage": used, "usageLimit": limit, **pool}
    return {"usageBreakdownList": [entry], "nextDateReset": 1798761600}


@pytest.fixture(autouse=True)
def _fresh_usage_state(_floor_monkeypatch):
    """Each test starts with no cached reading; ``_floor_monkeypatch``'s undo restores them."""
    for name, value in (
        ("_usage_cache", {}),
        ("_usage_cache_ts", 0.0),
        ("_usage_fetching", False),
        ("_usage_scrape_failures", 0),
        ("_usage_scrape_backoff_until", 0.0),
        ("_usage_cache_vault_fp", ""),
        ("_usage_cache_user_id", None),
        ("_vault_signin_marker", None),
    ):
        _floor_monkeypatch.setattr(sessions_mod, name, value)
    _floor_monkeypatch.setattr(api, "_PROFILE_ARN_CACHE", {})
    _floor_monkeypatch.setattr(api, "_PROFILE_NAME_CACHE", {})


def _transport(answer: dict):
    """``_post`` answering the profile probe and GetUsageLimits; no network, no real token."""

    def post(token, target, payload, *, endpoint=None, token_type=""):
        if target == api._TARGET_LIST_PROFILES:
            body = {"profiles": [{"arn": _ARN, "profileName": "Example"}]}
            return api._Resp(200, json.dumps(body))
        assert target == api._TARGET_GET_USAGE
        return api._Resp(200, json.dumps(answer))

    return post


async def _refresh(answer: dict) -> dict:
    """One refresh on Crew's own sign-in path, then what GET /api/sessions/usage serves."""
    provider = MagicMock()
    provider.current = AsyncMock(
        return_value=SimpleNamespace(
            access_token="FAKE-access",
            profile_arn=_ARN,
            auth_method=None,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    with (
        patch("kiro_crew.auth.bridge.vault_identity_claims", lambda: (_FP, dict(_CLAIMS))),
        patch("kiro_crew.auth.bridge.default_token_store", MagicMock()),
        patch("kiro_crew.auth.provider.KasAuthProvider", MagicMock(return_value=provider)),
        patch.object(api, "_post", _transport(answer)),
        patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", AsyncMock(return_value=None)),
    ):
        await sessions_mod._fetch_usage_bg(vault_owned=True)
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    app = web.Application()
    app["state"] = SimpleNamespace(_background_tasks=set())
    with (
        patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
        patch("kiro_crew.auth.bridge.vault_identity_fingerprint", return_value=_FP),
    ):
        resp = await sessions_mod.api_sessions_usage(
            make_mocked_request("GET", "/api/sessions/usage", app=app)
        )
    assert not app["state"]._background_tasks, "a fresh reading is served without a refresh"
    return json.loads(resp.body)["usage"]


async def _chat_usage(served: dict) -> str:
    """The chat's local ``/usage`` answer for the reading the GET serves."""
    with patch.object(
        sessions_mod, "cached_usage_for_current_signin", AsyncMock(return_value=served)
    ):
        text, _kind = await kas_local_commands._inspect_usage_text()
    return text


class TestFiguresAboveAMillionAreRead:
    @pytest.mark.parametrize(
        "used, limit, percentage",
        [
            (1234.5, 1_000_001.0, 0.1),
            (1234.5, 5_000_000.0, 0.0),
            (1_500_000.0, 5_000_000.0, 30.0),
            (5_250_000.0, 5_000_000.0, 105.0),
        ],
        ids=["limit-1000001", "limit-5000000", "used-1500000", "used-past-limit"],
    )
    def test_the_mapping_keeps_the_figures(self, used, limit, percentage):
        out = api._map_response(_answer(used, limit))
        assert out is not None, f"no reading for {used:,} used of {limit:,}"
        assert (out["credits_used"], out["credits_plan"]) == (used, limit)
        assert out["percentage"] == percentage
        assert out["credits_covered"] == min(used, limit)
        assert out["credits_overage"] == max(0.0, used - limit)

    def test_the_precision_fields_above_a_million_are_read(self):
        data = _answer(
            None, None, currentUsageWithPrecision=1_500_000.25, usageLimitWithPrecision=5_000_000.0
        )
        out = api._map_response(data)
        assert out is not None, "no reading from the precision fields"
        assert (out["credits_used"], out["credits_plan"]) == (1_500_000.25, 5_000_000.0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "used, limit",
        [(1234.5, 5_000_000.0), (1_500_000.0, 5_000_000.0)],
        ids=["limit-5000000", "used-1500000"],
    )
    async def test_the_pill_and_chat_get_the_reading(self, used, limit):
        served = await _refresh(_answer(used, limit))
        assert served.get("credits_plan") == limit, f"GET /api/sessions/usage served {served}"
        assert served["credits_used"] == used
        text = await _chat_usage(served)
        assert text.startswith("Credits: ") and f"of {limit:,.0f} used" in text, text

    @pytest.mark.asyncio
    async def test_a_reading_that_passes_a_million_mid_cycle_is_updated(self, monkeypatch):
        first = await _refresh(_answer(999_000.0, 1_000_000.0))
        assert (first["credits_used"], first["credits_plan"]) == (999_000.0, 1_000_000.0)
        monkeypatch.setattr(sessions_mod, "_usage_cache_ts", 0.0)
        served = await _refresh(_answer(1_000_500.0, 2_000_000.0))
        shown = (served.get("credits_used"), served.get("credits_plan"), served.get("stale"))
        assert shown == (1_000_500.0, 2_000_000.0, None), served

    def test_an_alert_tells_the_figures_in_full(self):
        reading = api._map_response(_answer(4_500_000.0, 5_000_000.0))
        assert reading is not None, "no reading, so no alert can fire"
        text, _kept = plan_credit_alerts.decide(reading, [80.0], {}, account="acct")
        assert text is not None and "90%" in text, text
        assert "4,500,000" in text and "5,000,000" in text and "e+" not in text, text


class TestKeptAsToday:
    @pytest.mark.parametrize(
        "used, limit",
        [
            (1234.5, api._MAX_CREDITS + 1),
            (1234.5, 1e300),
            (1234.5, float("inf")),
            (1234.5, float("nan")),
            (1234.5, -1),
            (1234.5, "n/a"),
            (api._MAX_CREDITS + 1, api._MAX_CREDITS),
            (-5, 5_000_000.0),
        ],
    )
    def test_a_figure_no_account_can_hold_gives_no_reading(self, used, limit):
        assert api._map_response(_answer(used, limit)) is None

    def test_a_figure_at_the_bound_is_read(self):
        out = api._map_response(_answer(api._MAX_CREDITS, api._MAX_CREDITS))
        assert out is not None
        assert (out["credits_used"], out["credits_plan"]) == (api._MAX_CREDITS, api._MAX_CREDITS)

    @pytest.mark.parametrize("limit", [0, None])
    def test_a_plan_with_no_limit_still_says_so(self, limit):
        data = _answer(15.45, limit)
        assert api._map_response(data) is None
        assert api._plan_without_limit(data) is True

    @pytest.mark.parametrize(
        "used, limit, percentage",
        [(12.0, 1000.0, 1.2), (29527.0, 10000.0, 295.3), (0.0, 999_999.0, 0.0)],
        ids=["plan-1000", "plan-10000-overage", "limit-999999"],
    )
    def test_ordinary_plans_and_a_999999_limit_read_as_before(self, used, limit, percentage):
        out = api._map_response(_answer(used, limit))
        assert (out["credits_used"], out["credits_plan"], out["percentage"]) == (
            used,
            limit,
            percentage,
        )

    @pytest.mark.asyncio
    async def test_a_999999_limit_reaches_the_pill_as_a_limit(self):
        served = await _refresh(_answer(0.0, 999_999.0))
        assert (served["credits_used"], served["credits_plan"], served["percentage"]) == (
            0.0,
            999_999.0,
            0.0,
        )
