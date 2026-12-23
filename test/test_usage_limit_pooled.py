"""Credit-pool users and plan-limit windows.

A credit-pool user's reading is built from the entry the credit reader picks (their
own ``NON_POOLED`` share), beside the organization's ``POOLED`` entry. Windows are
read from that same picked entry only: windows on any other entry change nothing,
so the pooled reading stays exactly today's, and the pause rule learns no window
from it. A 402 then keeps today's stop unless a reset is known.
"""

from __future__ import annotations

import copy

import pytest
from kiro_usage_api_helpers import _resp

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_fields as fields
import kiro_crew.usage_limit_contract as contract
from kiro_crew import usage_limit_pause

_RESET = 1_797_400_000.0
_NOW = _RESET - 3_600

_SPENT_WINDOWS = [
    {
        contract.WINDOW_NAME_KEY: "5-hour limit",
        contract.WINDOW_PERCENT_KEY: 100.0,
        contract.WINDOW_RESET_KEY: _RESET,
    }
]


def _pooled_body() -> dict[str, object]:
    """A pool user with no personal limit: their own share, then the organization's pool."""
    return {
        "usageBreakdownList": [
            {
                "resourceType": "CREDIT",
                "currentUsage": 12,
                "usageLimit": 999999,
                "dimensionType": "NON_POOLED",
                "individualLimitStatus": "NO_INDIVIDUAL_LIMIT",
            },
            {
                "resourceType": "CREDIT",
                "currentUsage": 900,
                "usageLimit": 1500,
                "dimensionType": "POOLED",
            },
        ],
        "subscriptionInfo": {"subscriptionTitle": "KIRO PRO"},
        "nextDateReset": _RESET,
    }


def _with_windows_on(body: dict[str, object], index: int) -> dict[str, object]:
    out = copy.deepcopy(body)
    out["usageBreakdownList"][index][contract.USAGE_WINDOWS_KEY] = copy.deepcopy(  # type: ignore[index]
        _SPENT_WINDOWS
    )
    return out


class _Limit(Exception):
    """A Kiro 402 as the raise path tags it: no reset of its own."""

    usage_limit = True
    kiro_usage_limit = True
    usage_limit_reset_at = None


@pytest.fixture(autouse=True)
def _pinned(_floor_monkeypatch):
    _floor_monkeypatch.setattr(fields, "_now", lambda: _NOW)
    usage_limit_pause.reset_state()
    yield
    usage_limit_pause.reset_state()


def _read(monkeypatch, body: object) -> dict[str, object]:
    monkeypatch.setattr(api, "_post", lambda *a, **k: _resp(200, body))
    result = api._get_usage("tok", None, name_anchor=None, endpoint="https://x").result
    assert result is not None and result.usage is not None
    return result.usage


def test_the_pooled_reading_is_todays(monkeypatch):
    usage = _read(monkeypatch, _pooled_body())
    assert usage["credits_no_limit"] is True and usage["credits_used"] == 12.0
    assert usage["credit_pool"] == {"used": 900.0, "total": 1500.0}
    assert "windows" not in usage


def test_windows_on_the_organization_pool_change_nothing(monkeypatch):
    today = _read(monkeypatch, _pooled_body())
    usage_limit_pause.request_usage_refresh()
    other = _read(monkeypatch, _with_windows_on(_pooled_body(), 1))
    assert other == today
    usage_limit_pause.note_published_windows(other.get("windows"))  # as the publish does
    # The pause rule read no window from it: a 402 keeps today's stop.
    assert usage_limit_pause.limit_reset_at(_Limit(), now=_NOW) is None
    assert usage_limit_pause.hold_until(now=_NOW) is None


def test_windows_on_the_users_own_share_replace_its_monthly_block(monkeypatch):
    usage = _read(monkeypatch, _with_windows_on(_pooled_body(), 0))
    assert usage["windows"] == [
        {"name": "5-hour limit", "percent": 100.0, "resets_at": int(_RESET)}
    ]
    assert "credits_no_limit" not in usage and "credits_used" not in usage
    # The organization's pool is not the user's monthly number: it stays.
    assert usage["credit_pool"] == {"used": 900.0, "total": 1500.0}


def test_the_organization_pools_add_ons_are_not_the_users(monkeypatch):
    today = _read(monkeypatch, _pooled_body())
    body = _pooled_body()
    body["usageBreakdownList"][1][contract.ADD_ON_METADATA_KEY] = {  # type: ignore[index]
        contract.ADD_ON_TOTAL_USED_KEY: 100,
        contract.ADD_ON_TOTAL_LIMIT_KEY: 400,
        contract.ADD_ON_TOTAL_USED_AMOUNT_KEY: 10.0,
        contract.ADD_ON_TOTAL_LIMIT_AMOUNT_KEY: 40.0,
    }
    assert _read(monkeypatch, body) == today


def test_a_402_waits_only_for_a_spent_window_in_the_users_own_share(monkeypatch):
    usage_limit_pause.request_usage_refresh()
    usage = _read(monkeypatch, _with_windows_on(_pooled_body(), 0))
    usage_limit_pause.note_published_windows(usage.get("windows"))  # as the publish does
    assert usage_limit_pause.limit_reset_at(_Limit(), now=_NOW) == _RESET
    assert usage_limit_pause.hold_until(now=_NOW) == _RESET
