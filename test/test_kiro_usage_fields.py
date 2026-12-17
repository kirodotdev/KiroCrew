"""Usage windows on a GetUsageLimits answer (``kiro_usage_fields``).

Today's answers must map to exactly the reading they mapped to before, with the
``usage_limit_windows`` preview on or off. With it on, an answer that reports windows
gains Kiro Crew's own ``windows`` (and ``pack``) fields, and one with windows but no
credit limit is a reading of those windows instead of "a plan with no credit limit".
The window wire names are the contract module's assumption, read from it here so a
change of assumption needs no edit to this file.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from kiro_usage_api_helpers import _resp
from session_usage_helpers import _IDENTITY_A, _IDENTITY_B

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_fields as fields
import kiro_crew.dashboard.handlers.sessions as sessions_mod
import kiro_crew.usage_limit_contract as contract
from kiro_crew.dashboard import kas_local_commands
from kiro_crew.dashboard.handlers.kiro_usage_fields import has_reading, names_reading, window_fields

_RESET = 1_797_400_000.0
_NOW = _RESET - 3_600


def _credit(**over: object) -> dict[str, object]:
    pool: dict[str, object] = {"resourceType": "CREDIT", "currentUsage": 636, "usageLimit": 2_000}
    pool.update(over)
    return {
        "usageBreakdownList": [pool],
        "subscriptionInfo": {"subscriptionTitle": "KIRO PRO+"},
        "nextDateReset": _RESET,
    }


def _windows() -> list[dict[str, object]]:
    return [
        {
            contract.USAGE_WINDOW_TYPE_KEY: "FIVE_HOUR",
            contract.USAGE_WINDOW_PERCENT_KEY: 42.46,
            contract.USAGE_WINDOW_RESET_KEY: _RESET,
        },
        {contract.USAGE_WINDOW_TYPE_KEY: "WEEKLY", contract.USAGE_WINDOW_PERCENT_KEY: 18},
    ]


def _with_windows(body: dict[str, object], *, pack: object = None) -> dict[str, object]:
    out = {**body, contract.USAGE_WINDOWS_KEY: _windows()}
    if pack is not None:
        out[contract.USAGE_PACK_KEY] = pack
    return out


#: The answers the service sends today, none with a window: a credit plan, a pool
#: whose limit is 0, a pool with no limit key, a pool with no used amount, no pool.
TODAY = {
    "plan": _credit(),
    "usage_limit_zero": _credit(usageLimit=0),
    "usage_limit_absent": _credit(usageLimit=None),
    "no_used": _credit(currentUsage=None),
    "no_pool": {"usageBreakdownList": []},
}


@pytest.fixture
def preview(monkeypatch):
    """Set the ``usage_limit_windows`` preview; the clock is pinned at ``_NOW``."""
    monkeypatch.setattr(fields, "_now", lambda: _NOW)

    def _set(on: bool) -> None:
        monkeypatch.setattr(contract, "usage_limit_windows_on", lambda cfg=None: on)

    return _set


def _read(monkeypatch, body: object, *, token_type: str = "") -> api.UsageResult | None:
    monkeypatch.setattr(api, "_post", lambda *a, **k: _resp(200, body))
    return api._get_usage(
        "tok", None, name_anchor=None, endpoint="https://x", token_type=token_type
    ).result


@pytest.mark.parametrize("name", sorted(TODAY))
@pytest.mark.parametrize("token_type", ["", api.TOKEN_TYPE_API_KEY])
def test_today_s_answers_read_the_same_with_the_preview_on_or_off(
    monkeypatch, preview, name, token_type
):
    preview(False)
    off = _read(monkeypatch, TODAY[name], token_type=token_type)
    preview(True)
    assert _read(monkeypatch, TODAY[name], token_type=token_type) == off


def test_the_windows_are_ignored_with_the_preview_off(monkeypatch, preview):
    preview(False)
    assert _read(monkeypatch, _with_windows(_credit())) == _read(monkeypatch, _credit())
    percent_only = _with_windows(_credit(usageLimit=None))
    result = _read(monkeypatch, percent_only)
    assert result is not None and result.usage is None and result.plan_without_limit is True


@pytest.mark.parametrize("token_type", ["", api.TOKEN_TYPE_API_KEY])
def test_a_credit_answer_gains_one_bar_per_window_and_the_pack(monkeypatch, preview, token_type):
    preview(True)
    body = _with_windows(_credit(), pack={contract.USAGE_WINDOW_PERCENT_KEY: 3})
    result = _read(monkeypatch, body, token_type=token_type)
    assert result is not None and result.usage is not None
    usage = result.usage
    assert usage["credits_plan"] == 2_000.0
    assert usage["windows"] == [
        {"window": "five_hour", "percent": 42.5, "resets_at": int(_RESET)},
        {"window": "weekly", "percent": 18.0},
    ]
    assert usage["pack"] == {"percent": 3.0}


@pytest.mark.parametrize("limit", [None, 0])
def test_a_percent_only_answer_is_a_reading_not_a_plan_with_no_limit(monkeypatch, preview, limit):
    preview(True)
    result = _read(monkeypatch, _with_windows(_credit(usageLimit=limit)))
    assert result is not None and result.plan_without_limit is False
    usage = result.usage
    assert usage is not None and has_reading(usage)
    assert "credits_plan" not in usage
    assert usage["plan"] == "KIRO PRO+" and usage["source"] == "api"
    assert [w["window"] for w in usage["windows"]] == ["five_hour", "weekly"]


def test_a_windows_only_answer_with_no_pool_is_a_reading(monkeypatch, preview):
    preview(True)
    result = _read(monkeypatch, {contract.USAGE_WINDOWS_KEY: _windows()})
    assert result is not None and result.usage is not None
    assert has_reading(result.usage)


def test_entries_it_cannot_draw_are_dropped_and_a_pack_alone_reads_nothing():
    entries = [
        {contract.USAGE_WINDOW_TYPE_KEY: "DAILY", contract.USAGE_WINDOW_PERCENT_KEY: 5},
        {contract.USAGE_WINDOW_TYPE_KEY: "WEEKLY"},
        {contract.USAGE_WINDOW_TYPE_KEY: "WEEKLY", contract.USAGE_WINDOW_PERCENT_KEY: 5_000},
        {contract.USAGE_WINDOW_TYPE_KEY: "WEEKLY", contract.USAGE_WINDOW_PERCENT_KEY: True},
        "not a mapping",
    ]
    assert window_fields({contract.USAGE_WINDOWS_KEY: entries}, _NOW) == {}
    assert (
        window_fields({contract.USAGE_PACK_KEY: {contract.USAGE_WINDOW_PERCENT_KEY: 3}}, _NOW) == {}
    )
    assert window_fields({contract.USAGE_WINDOWS_KEY: "nope"}, _NOW) == {}


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"credits_plan": 100.0}, True),
        ({"credits_plan": 0.0}, True),
        ({"windows": [{"window": "weekly", "percent": 1.0}]}, True),
        ({"windows": []}, False),
        ({"available": False, "reason": "plan_without_limit"}, False),
        ({}, False),
        (None, False),
    ],
)
def test_has_reading(preview, usage, expected):
    preview(True)
    assert has_reading(usage) is expected


def test_a_windows_only_reading_is_no_reading_once_the_preview_is_off(preview):
    preview(False)
    assert names_reading({"windows": [{"window": "weekly", "percent": 1.0}]}) is True
    assert has_reading({"windows": [{"window": "weekly", "percent": 1.0}]}) is False
    assert has_reading({"credits_plan": 100.0, "windows": [{"window": "weekly", "percent": 1.0}]})


class TestAWindowsOnlyReadingIsKeptLikeACreditReading:
    """The usage cache keeps, preserves and attributes a windows-only reading as it does a credit one."""

    @pytest.fixture(autouse=True)
    def _restore(self, preview):
        preview(True)
        orig = sessions_mod._usage_cache
        yield
        sessions_mod._usage_cache = orig

    _READING = {"windows": [{"window": "weekly", "percent": 18.0}], "source": "api", **_IDENTITY_A}

    def test_a_failed_refresh_keeps_it_stale_for_the_same_account(self):
        sessions_mod._usage_cache = dict(self._READING)
        sessions_mod._cache_transient_failure(_IDENTITY_A)
        assert sessions_mod._usage_cache["windows"] == self._READING["windows"]
        assert sessions_mod._usage_cache["stale"] is True

    def test_it_is_never_kept_for_another_account(self):
        sessions_mod._usage_cache = dict(self._READING)
        sessions_mod._cache_transient_failure(_IDENTITY_B)
        assert sessions_mod._usage_cache == {"available": False}

    def test_it_names_an_account(self):
        assert sessions_mod._names_account(self._READING) is True

    @pytest.mark.parametrize("on", [True, False])
    def test_it_names_its_account_whatever_the_preview(self, preview, on):
        preview(on)
        assert sessions_mod._names_account(self._READING) is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [True, False])
    async def test_it_is_foreign_to_another_sign_in_whatever_the_preview(self, preview, on):
        preview(on)
        with patch.object(sessions_mod, "_vault_fingerprint", AsyncMock(return_value="fp-b")):
            assert await sessions_mod._cached_reading_is_foreign(self._READING, "fp-a") is True

    def test_it_is_not_kept_once_the_preview_is_off(self, preview):
        preview(False)
        sessions_mod._usage_cache = dict(self._READING)
        sessions_mod._cache_transient_failure(_IDENTITY_A, reason="plan_without_limit")
        assert sessions_mod._usage_cache == {"available": False, "reason": "plan_without_limit"}


class TestChatUsageNamesTheWindows:
    """The chat's local ``/usage`` reads a windows reading instead of "no credit reading yet"."""

    @staticmethod
    async def _text(served: dict) -> tuple[str, str]:
        with patch.object(
            sessions_mod, "cached_usage_for_current_signin", AsyncMock(return_value=served)
        ):
            return await kas_local_commands._inspect_usage_text()

    @pytest.mark.asyncio
    async def test_a_windows_only_reading_lists_each_window(self):
        text, kind = await self._text(
            {
                "windows": [
                    {"window": "five_hour", "percent": 42.5, "resets_at": 1_797_400_000},
                    {"window": "weekly", "percent": 18.0},
                ],
                "pack": {"percent": 3.0},
            }
        )
        assert kind == "shown"
        assert text.splitlines() == [
            "Usage limits:",
            "- 5-hour limit: 42.5% used, resets 2026-12-16 05:46 UTC",
            "- Weekly limit: 18% used",
            "- Add-on pack: 3% used",
        ]

    @pytest.mark.asyncio
    async def test_a_credit_reading_without_windows_reads_as_before(self):
        text, kind = await self._text({"credits_used": 10.0, "credits_plan": 100.0})
        assert (text, kind) == ("Credits: 10 of 100 used.", "shown")


def test_a_monthly_window_and_a_pack_keep_a_reset_weeks_ahead():
    reset = _NOW + 20 * 86_400
    out = window_fields(
        {
            contract.USAGE_WINDOWS_KEY: [
                {
                    contract.USAGE_WINDOW_TYPE_KEY: "MONTHLY",
                    contract.USAGE_WINDOW_PERCENT_KEY: 40,
                    contract.USAGE_WINDOW_RESET_KEY: reset,
                }
            ],
            contract.USAGE_PACK_KEY: {
                contract.USAGE_WINDOW_PERCENT_KEY: 3,
                contract.USAGE_WINDOW_RESET_KEY: reset,
            },
        },
        _NOW,
    )
    assert out["windows"] == [{"window": "monthly", "percent": 40.0, "resets_at": int(reset)}]
    assert out["pack"] == {"percent": 3.0, "resets_at": int(reset)}
