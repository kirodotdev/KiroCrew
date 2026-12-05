"""A credit-sharing (pooled) account shows its own usage, never the pool's.

The answers below follow the shape the usage service returns for a credit-sharing
seat, with made-up values: the user's own share is the CREDIT breakdown tagged
``dimensionType: NON_POOLED``; its ``usageLimit`` is the personal limit an
administrator set, or a very large value when no personal limit is set, which is
never shown as a cap. A live pooled capture has not been taken yet.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from session_usage_helpers import _api_result, _mock_proc, _reset_usage_globals

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.sessions as sessions_mod
from kiro_crew.dashboard.handlers import plan_credit_alerts
from kiro_crew.dashboard.handlers.sessions_parts.usage_scrape import (
    _normalize_text_usage,
    _parse_usage,
)

pytestmark = pytest.mark.usefixtures("no_ambient_kiro_api_key")

_RESET_EPOCH = 1796083200.0


def _own(used: float, limit: float | None) -> dict:
    """The user's own CREDIT breakdown in a credit-sharing answer."""
    entry: dict[str, object] = {
        "resourceType": "CREDIT",
        "dimensionType": "NON_POOLED",
        "displayName": "Credit",
        "currentUsage": int(used),
        "currentUsageWithPrecision": used,
        "currentOverages": 0,
        "overageCharges": 0.0,
        "currency": "USD",
        "nextDateReset": _RESET_EPOCH,
    }
    if limit is not None:
        entry["usageLimit"] = int(limit)
        entry["usageLimitWithPrecision"] = limit
    return entry


def _pool(used: float, limit: float) -> dict:
    """The organization's shared pool breakdown."""
    return {
        "resourceType": "CREDIT",
        "dimensionType": "POOLED",
        "currentUsageWithPrecision": used,
        "usageLimitWithPrecision": limit,
        "currentUsage": int(used),
        "usageLimit": int(limit),
    }


def _answer(*breakdowns: dict, seat: bool = True) -> dict:
    data: dict[str, object] = {
        "nextDateReset": _RESET_EPOCH,
        "usageBreakdownList": list(breakdowns),
        "userInfo": {"email": "user@example.com", "userId": "d-0000000000.example"},
    }
    if seat:
        data["subscriptionInfo"] = {
            "type": "CREDIT_POOL",
            "subscriptionTitle": "KIRO CREDIT POOLING",
            "overageCapability": "OVERAGE_INCAPABLE",
            "upgradeCapability": "UPGRADE_INCAPABLE",
            "subscriptionManagementTarget": "MANAGE",
        }
    return data


class TestPooledAnswer:
    def test_no_personal_limit_shows_used_and_reset_only(self):
        out = api._map_response(_answer(_own(15.45, api.NO_PERSONAL_LIMIT)))
        assert out == {
            "credits_used": 15.45,
            "pooled": True,
            "source": "api",
            "plan": "KIRO CREDIT POOLING",
            "resets": "2026-12-01",
        }
        assert api.has_reading(out)

    def test_a_personal_limit_is_the_reading_limit(self):
        out = api._map_response(_answer(_own(50.0, 200.0)))
        assert out is not None
        assert (out["credits_used"], out["credits_plan"], out["percentage"]) == (50.0, 200.0, 25.0)
        assert out["pooled"] is True
        assert out["credits_overage"] == 0.0

    @pytest.mark.parametrize("limit", [None, 0.0, api.NO_PERSONAL_LIMIT, 999_999.5, 1_000_000.0])
    def test_no_personal_limit_is_never_shown_as_a_cap(self, limit):
        # Missing, zero, or the very large value the service sends when no
        # personal limit is set: only the used amount is shown.
        out = api._map_response(_answer(_own(3.0, limit)))
        assert out is not None and "credits_plan" not in out
        assert out["credits_used"] == 3.0

    def test_the_pool_total_is_never_read_as_the_users(self):
        # An answer that lists the pool ahead of the user's own share: the pool's
        # numbers are the organization's, not this user's.
        out = api._map_response(_answer(_pool(4000.0, 8500.0), _own(53.0, None)))
        assert out is not None
        assert out["credits_used"] == 53.0 and "credits_plan" not in out

    def test_recognised_from_the_pool_tag_without_the_seat_type(self):
        out = api._map_response(_answer(_pool(4000.0, 8500.0), _own(10.0, 200.0), seat=False))
        assert out is not None and out["pooled"] is True and out["credits_plan"] == 200.0

    @pytest.mark.parametrize(
        "breakdowns",
        [
            # The seat says pooled, but no breakdown is the user's own.
            [_pool(4000.0, 8500.0)],
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 100}],
            # Two "own" shares: nothing says which is this user's.
            [_own(1.0, None), _own(2.0, None)],
            # An own share with no readable used amount.
            [{"resourceType": "CREDIT", "dimensionType": "NON_POOLED", "usageLimit": 100}],
        ],
    )
    def test_no_figure_without_exactly_one_own_share(self, breakdowns):
        data = _answer(*breakdowns)
        assert api._map_response(data) is None
        # Not the "no credit limit" notice either: that one describes a plan.
        assert api._plan_without_limit(data) is False

    def test_an_untagged_answer_reads_as_before(self):
        data = _answer({"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100}, seat=False)
        out = api._map_response(data)
        assert out is not None and "pooled" not in out and out["credits_plan"] == 100.0
        # A NON_POOLED tag alone (no pool, no seat type) does not make an answer pooled.
        tagged = _answer(_own(5.0, 100.0), seat=False)
        assert "pooled" not in api._map_response(tagged)

    @pytest.mark.parametrize(
        "usage, expected",
        [
            ({"credits_plan": 10.0}, True),
            ({"pooled": True, "credits_used": 1.5}, True),
            ({"pooled": True}, False),
            ({"pooled": True, "credits_used": True}, False),
            ({"credits_used": 1.5}, False),
            ({"available": False}, False),
            (None, False),
        ],
    )
    def test_has_reading(self, usage, expected):
        assert api.has_reading(usage) is expected


class TestPooledScrape:
    """The `/usage` scrape, the only source for an API-key sign-in."""

    HEADER = "Estimated Usage | resets on 2026-12-01 | KIRO CREDIT POOLING\n"

    def _read(self, body: str) -> dict:
        return _normalize_text_usage(_parse_usage(self.HEADER + body))

    def test_no_personal_limit_leaves_the_used_amount(self):
        out = self._read("Credits (15.45 of 999999 covered in plan), 0.0%\n")
        assert out["credits_used"] == 15.45 and out["pooled"] is True
        assert "credits_plan" not in out and out["resets"] == "2026-12-01"
        assert api.has_reading(out)

    def test_a_line_with_no_limit(self):
        out = self._read("Credits (15.45 used)\n")
        assert (out["credits_used"], out["pooled"]) == (15.45, True)
        assert "pooled_used" not in out

    @pytest.mark.parametrize("limit", ["1000000", "0"])
    def test_a_huge_or_zero_limit_is_never_shown_as_a_cap(self, limit):
        out = self._read(f"Credits (15.45 of {limit} covered in plan), 0.0%\n")
        assert out["credits_used"] == 15.45 and "credits_plan" not in out

    def test_several_credit_lines_give_no_figure(self):
        # The organization's pool listed above the user's own share.
        out = self._read("Credits (4000.00 of 8500 covered in plan), 47.1%\nCredits (15.45 used)\n")
        assert not api.has_reading(out) and "credits_plan" not in out

    def test_a_personal_limit(self):
        out = self._read("Credits (50.00 of 200 covered in plan), 25.0%\n")
        assert (out["credits_used"], out["credits_plan"], out["pooled"]) == (50.0, 200.0, True)

    def test_another_plan_is_unchanged(self):
        out = _normalize_text_usage(
            _parse_usage(
                "Estimated Usage | resets on 2026-12-01 | KIRO POWER\n"
                "Credits (302.50 of 10000 covered in plan), 3.0%\n"
            )
        )
        assert out["credits_plan"] == 10000.0 and "pooled" not in out
        # A "(X used)" line is a pooled seat's only.
        bare = _normalize_text_usage(
            _parse_usage("Estimated Usage | resets on 2026-12-01 | KIRO POWER\nCredits (3 used)\n")
        )
        assert not api.has_reading(bare)


class TestPooledReadingIsPublished:
    ARN = "arn:aws:codewhisperer:us-east-1:000000000000:profile/EXAMPLE"

    @pytest.fixture(autouse=True)
    def _reset(self):
        _reset_usage_globals()
        yield
        _reset_usage_globals()

    @pytest.mark.asyncio
    async def test_api_reading_without_a_limit_is_published(self):
        reading = {
            **api._map_response(_answer(_own(15.45, api.NO_PERSONAL_LIMIT))),
            "_profile_arn": self.ARN,
        }
        whoami = AsyncMock(return_value={"email": "user@example.com", "_profile_arn": self.ARN})
        with (
            patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", return_value="/bin/kiro"),
            patch.object(sessions_mod, "wrap_argv", lambda argv, **k: (list(argv), None)),
            patch.object(sessions_mod, "_fetch_whoami", whoami),
            patch.object(
                sessions_mod.kiro_usage_api, "fetch_usage_limits", return_value=_api_result(reading)
            ),
        ):
            await sessions_mod._fetch_usage_bg()
        cache = sessions_mod._usage_cache
        assert (cache["credits_used"], cache["pooled"], cache["email"]) == (
            15.45,
            True,
            "user@example.com",
        )
        assert "credits_plan" not in cache and "_profile_arn" not in cache

    @pytest.mark.asyncio
    async def test_api_key_scrape_publishes_the_pooled_reading(self):
        stdout = (TestPooledScrape.HEADER + "Credits (7.25 used)\n").encode()
        whoami = AsyncMock(return_value={"account_type": "ApiKey"})
        with (
            patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", return_value="/bin/kiro"),
            patch.object(sessions_mod, "wrap_argv", lambda argv, **k: (list(argv), None)),
            patch.object(sessions_mod, "_fetch_whoami", whoami),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_mock_proc(stdout))),
        ):
            await sessions_mod._fetch_usage_bg()
        cache = sessions_mod._usage_cache
        assert (cache.get("credits_used"), cache.get("pooled")) == (7.25, True)


class TestPooledWording:
    @pytest.mark.asyncio
    async def test_chat_usage_without_a_limit(self, monkeypatch):
        from kiro_crew.dashboard import kas_local_commands

        reading = {"credits_used": 15.45, "pooled": True, "resets": "2026-12-01"}
        monkeypatch.setattr(
            sessions_mod, "cached_usage_for_current_signin", AsyncMock(return_value=reading)
        )
        text, outcome = await kas_local_commands._inspect_usage_text()
        assert outcome == "shown"
        assert text.startswith(
            "Credits: 15.45 used this billing cycle from your organization's shared"
        )
        assert "No personal limit is set for you." in text and "- Resets: 2026-12-01" in text

    @pytest.mark.asyncio
    async def test_chat_usage_with_a_limit(self, monkeypatch):
        from kiro_crew.dashboard import kas_local_commands

        reading = {
            "credits_used": 50.0,
            "credits_plan": 200.0,
            "percentage": 25.0,
            "pooled": True,
            "plan": "KIRO CREDIT POOLING",
        }
        monkeypatch.setattr(
            sessions_mod, "cached_usage_for_current_signin", AsyncMock(return_value=reading)
        )
        text, _ = await kas_local_commands._inspect_usage_text()
        assert text.startswith(
            "Credits: 50 of your 200-credit limit used (25%) from your organization's"
        )

    def test_alert_names_the_personal_limit(self):
        usage = {
            "credits_used": 160.0,
            "credits_plan": 200.0,
            "pooled": True,
            "resets": "2026-12-01",
        }
        text, _ = plan_credit_alerts.decide(usage, [75.0], {}, account="acct")
        assert text is not None and "of your credit limit (160 of 200)" in text
