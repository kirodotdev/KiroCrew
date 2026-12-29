"""Tests for kiro_crew.dashboard.handlers.kiro_usage_api — the direct
GetUsageLimits client that surfaces real Kiro credit usage/overage.
"""
from __future__ import annotations

import json
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from kiro_usage_api_helpers import _cand, _resp

import kiro_crew.dashboard.handlers.kiro_usage_api as api


class TestBounded:
    def test_valid(self):
        assert api._bounded("42.5") == 42.5
        assert api._bounded(0) == 0.0

    def test_rejects_nan_inf_negative_and_oversized(self):
        assert api._bounded(float("nan")) is None
        assert api._bounded(float("inf")) is None
        assert api._bounded(-1) is None
        assert api._bounded(api._MAX_CREDITS + 1) is None

    def test_rejects_non_numeric(self):
        assert api._bounded("abc") is None
        assert api._bounded(None) is None


class TestMapResponse:
    def _credit(self, **kw):
        base = {"resourceType": "CREDIT", "currentUsage": 29527.0, "usageLimit": 10000.0}
        base.update(kw)
        return {"usageBreakdownList": [base]}

    def test_maps_total_limit_overage(self):
        out = api._map_response(self._credit(currentOverages=19527.0,
                                             overageRate=0.04, overageCharges=781.08))
        assert out["credits_used"] == 29527.0
        assert out["credits_plan"] == 10000.0
        assert out["credits_overage"] == 19527.0
        assert out["credits_covered"] == 10000.0  # min(used, plan)
        assert out["percentage"] == 295.3
        assert out["overage_rate"] == 0.04
        assert out["cost_usd"] == 781.08
        assert out["source"] == "api"

    def test_computes_overage_when_absent(self):
        out = api._map_response(self._credit())  # no currentOverages
        assert out["credits_overage"] == 19527.0  # max(0, used - plan)

    def test_prefers_with_precision_fields(self):
        out = api._map_response(self._credit(currentUsageWithPrecision=29527.12,
                                             usageLimitWithPrecision=10000.0))
        assert out["credits_used"] == 29527.12

    def test_null_precision_falls_back_to_legacy_fields(self):
        # A present-but-null precision value must not suppress the legacy field.
        out = api._map_response(self._credit(currentUsageWithPrecision=None,
                                             usageLimitWithPrecision=None))
        assert out["credits_used"] == 29527.0
        assert out["credits_plan"] == 10000.0

    def test_picks_credit_among_multiple_breakdowns(self):
        data = {"usageBreakdownList": [
            {"resourceType": "OTHER", "currentUsage": 1, "usageLimit": 2},
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100},
        ]}
        assert api._map_response(data)["credits_used"] == 5.0

    def test_falls_back_to_first_breakdown(self):
        data = {"usageBreakdownList": [{"currentUsage": 5, "usageLimit": 100}]}
        assert api._map_response(data)["credits_used"] == 5.0

    def test_none_when_only_typed_non_credit_breakdown(self):
        # A typed non-CREDIT entry (e.g. TOKEN) must NOT be shown as credits.
        data = {"usageBreakdownList": [
            {"resourceType": "TOKEN", "currentUsage": 5, "usageLimit": 100}]}
        assert api._map_response(data) is None

    def test_none_when_no_breakdown(self):
        assert api._map_response({"usageBreakdownList": []}) is None
        assert api._map_response({}) is None

    def test_extracts_bonus_pool(self):
        # A bonus/free-trial breakdown alongside CREDIT is surfaced separately.
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 41.0, "usageLimit": 1000.0},
            {"resourceType": "FREE_TRIAL", "currentUsage": 386.34, "usageLimit": 500.0},
        ]}
        out = api._map_response(data)
        assert out["credits_plan"] == 1000.0
        assert out["bonus_used"] == 386.34
        assert out["bonus_limit"] == 500.0
        assert out["bonus_label"] == "Free Trial"
        assert out["bonus_credits"] == [
            {"name": "Free Trial", "used": 386.34, "total": 500.0}
        ]

    def test_extracts_multiple_bounded_bonus_pools(self):
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 41.0, "usageLimit": 1000.0},
            {"resourceType": "WELCOME_BONUS", "title": "Welcome bonus",
             "currentUsage": 500.0, "usageLimit": 500.0},
            {"resourceType": "PROMO", "displayName": "Community grant",
             "currentUsage": 185.84, "usageLimit": 2000.0},
        ]}
        assert api._map_response(data)["bonus_credits"] == [
            {"name": "Welcome bonus", "used": 500.0, "total": 500.0},
            {"name": "Community grant", "used": 185.84, "total": 2000.0},
        ]

    def test_ignores_non_bonus_secondary_breakdown(self):
        # A TOKEN quota alongside CREDIT must NOT be mistaken for a bonus pool.
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100},
            {"resourceType": "TOKEN", "currentUsage": 7, "usageLimit": 50},
        ]}
        assert "bonus_limit" not in api._map_response(data)

    def test_extracts_bonuses_nested_in_the_credit_pool(self):
        # The shape GetUsageLimits returns: grants nested under the CREDIT entry.
        expires = time.time() + 49.5 * 86400
        data = {"usageBreakdownList": [{
            "resourceType": "CREDIT", "currentUsage": 0, "usageLimit": 50,
            "bonuses": [
                {"bonusCode": "kiroween-2026-abc", "displayName": "kiroween-2026",
                 "currentUsage": 103.9, "usageLimit": 4000.0, "status": "ACTIVE",
                 "expiresAt": expires},
                {"displayName": "spent last year", "currentUsage": 10.0,
                 "usageLimit": 10.0, "status": "EXPIRED", "expiresAt": expires},
                {"displayName": "no expiry given", "currentUsage": 1.0, "usageLimit": 5.0},
                "not a grant",
            ],
        }]}
        out = api._map_response(data)
        assert out["credits_plan"] == 50.0
        assert out["bonus_credits"] == [
            {"name": "kiroween-2026", "used": 103.9, "total": 4000.0, "days_left": 49},
            {"name": "no expiry given", "used": 1.0, "total": 5.0},
        ]
        assert (out["bonus_label"], out["bonus_used"], out["bonus_limit"]) == (
            "kiroween-2026", 103.9, 4000.0,
        )

    def test_skips_nested_bonuses_without_a_usable_name_or_limit(self):
        data = {"usageBreakdownList": [{
            "resourceType": "CREDIT", "currentUsage": 0, "usageLimit": 50,
            "bonuses": [
                {"bonusCode": "code-only", "currentUsage": 1.0, "usageLimit": 5.0},
                {"displayName": "zero limit", "currentUsage": 0.0, "usageLimit": 0.0},
                {"displayName": "bad\x1bname", "currentUsage": 1.0, "usageLimit": 5.0},
            ],
        }]}
        assert "bonus_credits" not in api._map_response(data)

    def test_warns_on_two_credit_typed_pools(self, caplog):
        # The exact payload nobody has captured: TWO entries typed literally
        # "CREDIT". The picker takes the first by list order; detection must fire
        # AND selection must stay byte-for-byte identical (first entry wins).
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100},
            {"resourceType": "CREDIT", "currentUsage": 999, "usageLimit": 2000},
        ]}
        with caplog.at_level("WARNING", logger=api.logger.name):
            out = api._map_response(data)
        # Selection unchanged: the first CREDIT entry still wins.
        assert out["credits_used"] == 5.0
        assert out["credits_plan"] == 100.0
        warnings = [r for r in caplog.records if "CREDIT-typed pools" in r.getMessage()]
        assert len(warnings) == 1
        msg = warnings[0].getMessage()
        assert "2 CREDIT-typed pools" in msg
        assert "index 0" in msg
        # Shape only — no balances/identifiers leak into the log line.
        assert "999" not in msg and "2000" not in msg

    def test_no_warn_on_single_credit_typed_pool(self, caplog):
        # Mutate the fixture: one CREDIT entry. Detection must NOT fire — a
        # detector that fires on every payload is worse than none.
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100},
            {"resourceType": "FREE_TRIAL", "currentUsage": 10, "usageLimit": 50},
        ]}
        with caplog.at_level("WARNING", logger=api.logger.name):
            api._map_response(data)
        assert not [r for r in caplog.records if "CREDIT-typed pools" in r.getMessage()]

    def test_none_when_response_not_dict(self):
        assert api._map_response([]) is None
        assert api._map_response(None) is None

    def test_skips_non_dict_breakdown_entries(self):
        # A malformed [null] / mixed list must not raise — non-dicts are dropped.
        data = {"usageBreakdownList": [None, {"resourceType": "CREDIT",
                                              "currentUsage": 5, "usageLimit": 100}]}
        assert api._map_response(data)["credits_used"] == 5.0
        assert api._map_response({"usageBreakdownList": [None, 3, "x"]}) is None

    def test_non_dict_subscription_info_ignored(self):
        data = {"usageBreakdownList": [{"resourceType": "CREDIT",
                                        "currentUsage": 5, "usageLimit": 100}],
                "subscriptionInfo": []}
        assert api._map_response(data)["credits_used"] == 5.0  # no crash, no plan name

    def test_none_when_limit_zero_or_missing(self):
        assert api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 0}]}) is None

    def test_plan_and_reset_date(self):
        data = self._credit()
        data["subscriptionInfo"] = {"subscriptionTitle": "KIRO POWER"}
        data["nextDateReset"] = 1785000000  # epoch seconds
        out = api._map_response(data)
        assert out["plan"] == "KIRO POWER"
        assert out["resets"]  # formatted YYYY-MM-DD string present

    def test_non_string_plan_name_is_dropped(self):
        # An object/array subscriptionTitle must not reach the cache/UI.
        data = self._credit()
        data["subscriptionInfo"] = {"subscriptionTitle": {"nested": "obj"}}
        assert "plan" not in api._map_response(data)

    def test_string_plan_name_is_bounded(self):
        data = self._credit()
        data["subscriptionInfo"] = {"subscriptionTitle": "X" * 500}
        assert api._map_response(data)["plan"] == "X" * 100


class TestPlanWithoutLimit:
    """A used amount and no credit limit anywhere: no reading, and the fact is reported."""

    @pytest.mark.parametrize(
        "pools",
        [
            # Two CREDIT pools, neither with a limit (an organization-managed plan).
            [{"resourceType": "CREDIT", "currentUsage": 15.45, "usageLimit": 0},
             {"resourceType": "CREDIT", "currentUsage": 2}],
            # No limit field at all; the precision used amount alone.
            [{"resourceType": "CREDIT", "currentUsageWithPrecision": 3.5}],
            # A legacy untyped plan pool with a null limit.
            [{"currentUsage": 3, "usageLimit": None, "usageLimitWithPrecision": None}],
            # A zero sent as a string reads as zero, as it does for a reading.
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": "0"}],
        ],
    )
    def test_reported_when_no_pool_has_a_limit(self, pools):
        data = {"usageBreakdownList": pools}
        assert api._map_response(data) is None
        assert api._plan_without_limit(data) is True

    @pytest.mark.parametrize(
        "pools",
        [
            # A limit-less CREDIT pool listed ahead of one that has a limit.
            [{"resourceType": "CREDIT", "currentUsage": 5},
             {"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 50}],
            # No used amount: a malformed answer, not a limit-less plan.
            [{"resourceType": "CREDIT", "usageLimit": 0}],
            [{"resourceType": "CREDIT"}],
            # A limit this module cannot read is not proof there is none.
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": api._MAX_CREDITS + 1}],
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": "n/a"}],
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": float("inf")}],
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": "-1"}],
            [{"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": True}],
            # A zero precision limit beside a positive legacy one.
            [{"resourceType": "CREDIT", "currentUsage": 3,
              "usageLimitWithPrecision": 0, "usageLimit": 100}],
            # A limit anywhere else in the answer: a grant nested in the plan pool,
            # a trial pool, another quota.
            [{"resourceType": "CREDIT", "currentUsage": 3,
              "bonuses": [{"displayName": "Welcome", "currentUsage": 1, "usageLimit": 500}]}],
            [{"resourceType": "CREDIT", "currentUsage": 3,
              "bonuses": [{"status": "EXPIRED", "currentUsage": 1, "usageLimit": 500}]}],
            [{"resourceType": "CREDIT", "currentUsage": 3,
              "freeTrialInfo": {"usageLimitWithPrecision": 50, "currentUsage": 0}}],
            [{"resourceType": "CREDIT", "currentUsage": 3},
             {"resourceType": "FREE_TRIAL", "currentUsage": 0, "usageLimit": 50}],
            [{"resourceType": "CREDIT", "currentUsage": 3},
             {"resourceType": "TOKEN", "currentUsage": 9, "usageLimit": 1000}],
            # A typed non-CREDIT quota is never the plan.
            [{"resourceType": "TOKEN", "currentUsage": 3}],
            [],
        ],
    )
    def test_not_reported_otherwise(self, pools):
        assert api._plan_without_limit({"usageBreakdownList": pools}) is False

    def test_a_limit_outside_the_breakdown_list_keeps_the_generic_message(self):
        pools = [{"resourceType": "CREDIT", "currentUsage": 3}]
        data = {"usageBreakdownList": pools, "overageConfiguration": {"usageLimit": 100}}
        assert api._plan_without_limit(data) is False

    def test_a_readable_plan_is_unchanged(self):
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100},
            {"resourceType": "CREDIT", "currentUsage": 1},
        ]}
        out = api._map_response(data)
        assert (out["credits_used"], out["credits_plan"]) == (5.0, 100.0)
        assert api._plan_without_limit(data) is False

    def test_two_pool_warning_records_each_pool_shape_only(self, caplog):
        data = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 1545, "usageLimit": 0},
            {"resourceType": "CREDIT", "usageLimit": 777},
        ]}
        with caplog.at_level("WARNING", logger=api.logger.name):
            api._map_response(data)
        msg = next(r.getMessage() for r in caplog.records if "CREDIT-typed pools" in r.getMessage())
        assert "no limit [True, False], used amount [True, False]" in msg
        assert "1545" not in msg and "777" not in msg


class TestSharedPoolWithoutLimit:
    """A shared credit pool's user with no personal limit: the used amount is a reading."""

    @pytest.mark.parametrize(
        "pool",
        [
            # The service's no-limit placeholder, as Kiro's own docs name it.
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999},
            {"resourceType": "CREDIT", "currentUsageWithPrecision": 12.5,
             "usageLimitWithPrecision": 999999.0, "usageLimit": 999999},
            # The user's own share, tagged NON_POOLED, with no limit.
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 0, "dimensionType": "NON_POOLED"},
            {"resourceType": "CREDIT", "currentUsage": 12, "dimensionType": "NON_POOLED"},
        ],
    )
    def test_the_used_amount_is_the_reading(self, pool):
        out = api._map_response({"usageBreakdownList": [pool], "nextDateReset": 1798761600})
        assert out is not None
        assert out["credits_no_limit"] is True
        assert out["credits_used"] in (12.0, 12.5)
        assert "credits_plan" not in out and "percentage" not in out
        assert out["resets"] == "2027-01-01"

    @pytest.mark.parametrize(
        "pool",
        [
            # Untagged and no placeholder: the strict no-limit rule still holds.
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 0},
            # The pool's own entry alone is never read as the user's.
            {"resourceType": "CREDIT", "currentUsage": 900, "usageLimit": 1500, "dimensionType": "POOLED"},
            # No used amount: nothing to show.
            {"resourceType": "CREDIT", "usageLimit": 999999},
            {"resourceType": "CREDIT", "dimensionType": "NON_POOLED"},
        ],
    )
    def test_no_reading_otherwise(self, pool):
        assert api._map_response({"usageBreakdownList": [pool]}) is None

    @pytest.mark.parametrize(
        "pool",
        [
            # A limit the reader cannot interpret is never read as "no personal limit".
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": "-1", "dimensionType": "NON_POOLED"},
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimitWithPrecision": "abc",
             "dimensionType": "NON_POOLED"},
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999,
             "usageLimitWithPrecision": "-1"},
        ],
    )
    def test_an_unreadable_limit_is_not_no_limit(self, pool):
        out = api._map_response({"usageBreakdownList": [pool]})
        assert out is None or "credits_no_limit" not in out

    def test_the_pool_entry_does_not_raise_the_ambiguity_warning(self, caplog):
        with caplog.at_level("WARNING", logger=api.logger.name):
            api._map_response({"usageBreakdownList": [
                {"resourceType": "CREDIT", "currentUsage": 900, "usageLimit": 1500, "dimensionType": "POOLED"},
                {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999, "dimensionType": "NON_POOLED"},
            ]})
        assert "CREDIT-typed pools" not in caplog.text

    def test_the_users_share_is_read_when_the_pool_entry_comes_first(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 900, "usageLimit": 1500, "dimensionType": "POOLED"},
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999, "dimensionType": "NON_POOLED"},
        ]})
        assert out["credits_used"] == 12.0 and out["credits_no_limit"] is True
        assert "credits_plan" not in out
        # The pool's own entry is shown as the organization's pool, beside the user's figure.
        assert out["credit_pool"] == {"used": 900.0, "total": 1500.0}

    @pytest.mark.parametrize(
        ("pool_entry", "expected"),
        [
            ({"currentUsage": 900, "usageLimit": 999999}, {"used": 900.0}),
            ({"currentUsage": 900}, {"used": 900.0}),
            ({"currentUsageWithPrecision": 900.5, "usageLimitWithPrecision": 1500.0}, {"used": 900.5, "total": 1500.0}),
            ({"usageLimit": 1500}, None),
            # A zero precision limit never hides the legacy limit the service still sends.
            ({"currentUsage": 900, "usageLimitWithPrecision": 0, "usageLimit": 1500}, {"used": 900.0, "total": 1500.0}),
        ],
    )
    def test_the_organization_pool(self, pool_entry, expected):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999, "dimensionType": "NON_POOLED"},
            {"resourceType": "CREDIT", "dimensionType": "POOLED", **pool_entry},
            # A non-CREDIT quota is never the organization's credit pool.
            {"resourceType": "TOKEN", "dimensionType": "POOLED", "currentUsage": 5, "usageLimit": 10},
        ]})
        assert out.get("credit_pool") == expected

    def test_no_organization_pool_without_a_pooled_entry(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999},
        ]})
        assert "credit_pool" not in out

    def test_a_pooled_user_with_a_personal_limit_keeps_the_plan(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 900, "usageLimit": 1500, "dimensionType": "POOLED"},
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimit": 100, "dimensionType": "NON_POOLED"},
        ]})
        assert (out["credits_used"], out["credits_plan"]) == (5.0, 100.0)
        assert "credits_no_limit" not in out

    def test_a_zero_precision_plan_falls_back_to_the_legacy_limit(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5, "usageLimitWithPrecision": 0, "usageLimit": 100},
        ]})
        assert (out["credits_used"], out["credits_plan"]) == (5.0, 100.0)
        assert "credits_no_limit" not in out

    def test_purchased_packs_are_listed(self):
        out = api._map_response({"usageBreakdownList": [{
            "resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 999999,
            "overageCredits": [
                {"currentUsage": 40, "usageLimit": 1000, "expiresAt": 1830000000},
                {"currentUsage": 0, "usageLimit": 500},
                # Malformed packs are dropped.
                {"currentUsage": 1, "usageLimit": 0},
                {"usageLimit": 10},
                {"currentUsage": 1, "usageLimit": 10, "expiresAt": float("inf")},
                "x",
            ],
        }]})
        # 960 + 500 + 9 left of 1000 + 500 + 10; the malformed packs are dropped.
        assert out["add_on_credits"] == {"left": 1469.0, "total": 1510.0}

    def test_packs_listed_on_both_entries_are_counted_once(self):
        packs = [{"currentUsage": 1, "usageLimit": 100}]
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 9, "dimensionType": "POOLED", "overageCredits": packs},
            {"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 999999,
             "dimensionType": "NON_POOLED", "overageCredits": packs},
        ]})
        assert out["add_on_credits"] == {"left": 99.0, "total": 100.0}

    def test_packs_on_the_pool_entry_alone_are_listed(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 999999, "dimensionType": "NON_POOLED"},
            {"resourceType": "CREDIT", "currentUsage": 9, "dimensionType": "POOLED",
             "overageCredits": [{"currentUsage": 2, "usageLimit": 50}]},
        ]})
        assert out["add_on_credits"] == {"left": 48.0, "total": 50.0}

    def test_a_non_credit_quota_lends_no_packs(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 999999},
            {"resourceType": "TOKEN", "currentUsage": 9, "usageLimit": 1000,
             "overageCredits": [{"currentUsage": 1, "usageLimit": 100}]},
        ]})
        assert "add_on_credits" not in out

    def test_packs_ride_a_plan_reading_too(self):
        out = api._map_response({"usageBreakdownList": [{
            "resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 50,
            "overageCredits": [{"currentUsage": 1, "usageLimit": 100}],
        }]})
        assert out["credits_plan"] == 50.0
        assert out["add_on_credits"] == {"left": 99.0, "total": 100.0}

    def test_every_pack_is_summed(self):
        packs = [{"currentUsage": 0, "usageLimit": 1}] * 55
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 999999, "overageCredits": packs},
        ]})
        assert out["add_on_credits"] == {"left": 55.0, "total": 55.0}

    def test_an_untyped_pool_entry_is_never_the_users_reading(self):
        out = api._map_response({"usageBreakdownList": [
            {"currentUsage": 900, "usageLimit": 999999, "dimensionType": "POOLED"},
        ]})
        assert out is None or "credits_used" not in out

    def test_an_untyped_pool_entry_is_the_organization_pool(self):
        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 12, "usageLimit": 999999, "dimensionType": "NON_POOLED"},
            {"currentUsage": 900, "usageLimit": 1500, "dimensionType": "POOLED"},
        ]})
        assert out["credits_used"] == 12.0
        assert out["credit_pool"] == {"used": 900.0, "total": 1500.0}

    def test_a_shared_pool_reading_is_a_reading_to_publish(self):
        from kiro_crew.dashboard.handlers.kiro_usage_fields import has_reading, names_reading

        out = api._map_response({"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3, "usageLimit": 999999},
        ]})
        assert has_reading(out) and names_reading(out)
        assert not has_reading({"credits_no_limit": True})


class TestParseIso:
    def test_handles_nanosecond_precision(self):
        # kiro-cli emits 9 fractional digits; fromisoformat accepts <=6.
        dt = api._parse_iso("2026-07-06T20:08:42.478986819Z")
        assert dt is not None
        assert dt.year == 2026 and dt.month == 7 and dt.day == 6
        assert dt.tzinfo is not None

    def test_expired_nanosecond_token_is_detected(self):
        # The bug this fixes: an expired ns-precision expiry must NOT be treated
        # as non-expiring. _unexpired must return False for a past ns timestamp.
        now = datetime.now(timezone.utc)
        assert api._unexpired("2026-06-05T01:41:25.464911393Z", now) is False

    def test_missing_expiry_is_rejected(self):
        # Deny-by-default: no expiry field -> token rejected, not non-expiring.
        now = datetime.now(timezone.utc)
        assert api._unexpired(None, now) is False
        assert api._unexpired("", now) is False

    def test_unparseable_expiry_is_rejected(self):
        # Deny-by-default: garbled expiry -> reject; the candidate loop moves on.
        now = datetime.now(timezone.utc)
        assert api._unexpired("not-a-date", now) is False


class TestLoadBearerToken:
    def test_reads_access_token_from_json(self):
        # JSON reads go through hooks.safe_read_file_internal (sensitive path).
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

        def fake_read(read_id):
            return (json.dumps({"accessToken": "tok-abc", "expiresAt": future}).encode()
                    if read_id == "kiro_usage_api.sso_token_cli" else None)
        with patch("kiro_crew.hooks.safe_read_file_internal", side_effect=fake_read), \
             patch.object(api, "_CLI_SQLITE_DBS", ()), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() == "tok-abc"

    def test_skips_expired_json_token(self):
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        blob = json.dumps({"accessToken": "old", "expiresAt": past}).encode()
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=blob), \
             patch.object(api, "_CLI_SQLITE_DBS", ()), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() is None

    def test_accepts_future_json_token(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

        def fake_read(read_id):
            return (json.dumps({"accessToken": "fresh", "expiresAt": future}).encode()
                    if read_id.endswith("cli") else None)
        with patch("kiro_crew.hooks.safe_read_file_internal", side_effect=fake_read), \
             patch.object(api, "_CLI_SQLITE_DBS", ()), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() == "fresh"

    def test_missing_sources_return_none(self, tmp_path):
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch.object(api, "_CLI_SQLITE_DBS", (tmp_path / "nope.sqlite3",)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() is None

    def test_falls_through_expired_json_to_sqlite(self, tmp_path):
        # Stale JSON (expired) must be skipped and the live SQLite token used —
        # exactly the Linux clouddesk situation.
        past = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        stale = json.dumps({"accessToken": "stale", "expiresAt": past}).encode()
        db = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:odic:token",
             json.dumps({"access_token": "live-sqlite", "expires_at": future})),
        )
        con.commit()
        con.close()
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=stale), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True), \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() == "live-sqlite"

    def test_sqlite_token_denied_when_audit_cannot_be_recorded(self, tmp_path):
        # Fail closed: a live token whose SEL audit cannot be persisted must NOT
        # be returned — the caller degrades to the text scrape instead.
        db = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:odic:token",
             json.dumps({"access_token": "live-sqlite", "expires_at": future})),
        )
        con.commit()
        con.close()
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=False), \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() is None

    def test_skips_expired_sqlite_token(self, tmp_path):
        db = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:odic:token",
             json.dumps({"access_token": "old", "expires_at": past})),
        )
        con.commit()
        con.close()
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True) as audit, \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() is None
        # The credential blob WAS read even though expired — that access must
        # be recorded so the audit trail covers every read of the store.
        audit.assert_any_call(api._SQLITE_AUDIT_READ_ID, "expired")

    def test_unregistered_audit_read_id_is_rejected(self):
        # The audit entry point enforces its own registry -- an unregistered
        # read_id must be refused (False), so it cannot serve as an unscoped
        # bypass of the SEL-audit surface, and callers fail closed on it.
        from kiro_crew import hooks
        assert hooks.emit_internal_read_audit("rogue.read_id", "success") is False
        assert "kiro_usage_api.sqlite_token" in hooks._AUDIT_ONLY_READ_IDS

    def test_sqlite_oserror_fails_closed(self, tmp_path):
        # An OSError from db.exists() (e.g. permission-denied parent dir) is not
        # a sqlite3.Error — it must still fail closed to None, never raise.
        db = tmp_path / "data.sqlite3"

        class _RaisingPath(type(db)):  # pathlib.Path subclass
            def exists(self):
                raise OSError("permission denied")

        raising = _RaisingPath(db)
        with patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True):
            now = datetime.now(timezone.utc)
            assert api._token_from_sqlite(raising, now) is None

    def test_json_token_non_dict_ignored(self):
        # A JSON list/scalar cache entry must not raise on .get — it fails closed
        # (None) without aborting the remaining candidate sources.
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=b"[]"), \
             patch.object(api, "_CLI_SQLITE_DBS", ()), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() is None

    def test_symlinked_sqlite_db_is_rejected(self, tmp_path):
        # A symlinked DB path must be refused so the read cannot be redirected.
        real = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(real))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        con.commit()
        con.close()
        link = tmp_path / "link.sqlite3"
        link.symlink_to(real)
        with patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True):
            assert api._token_from_sqlite(link, datetime.now(timezone.utc)) is None

    def test_sqlite_opened_but_no_token_still_audits(self, tmp_path):
        # Audit-on-every-outcome: an opened DB with no matching token row must
        # still record one audit outcome, not fall through silently.
        db = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        con.commit()
        con.close()
        with patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True) as audit:
            assert api._token_from_sqlite(db, datetime.now(timezone.utc)) is None
        audit.assert_any_call(api._SQLITE_AUDIT_READ_ID, "no_token")

    def test_social_login_token_key_is_recognized(self, tmp_path):
        # GitHub social login stores its bearer token under a different key
        # (kirocli:social:token) than the OIDC flow (kirocli:odic:token).
        # The API module must read it from kiro-cli's own store.
        db = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:social:token",
             json.dumps({"access_token": "social-tok", "expires_at": future})),
        )
        con.commit()
        con.close()
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True), \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() == "social-tok"

    def test_external_idp_token_key_is_recognized(self, tmp_path):
        # Identity Center (org/enterprise SSO) stores its bearer token under
        # kirocli:external-idp:token. On Linux the JSON SSO cache is not
        # refreshed, so this SQLite key is the only live source.
        db = tmp_path / "data.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:external-idp:token",
             json.dumps({"access_token": "idp-tok", "expires_at": future})),
        )
        con.commit()
        con.close()
        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True), \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()):
            assert api._load_bearer_token() == "idp-tok"

    @staticmethod
    def _make_store(path: Path, token: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:odic:token", json.dumps({"access_token": token, "expires_at": future})),
        )
        con.commit()
        con.close()

    def test_store_under_a_hash_folder_is_opened_read_only_without_stray_file(self, tmp_path):
        # An unquoted '#' starts a URI fragment: SQLite drops everything from it
        # on (including ?mode=ro), opens the truncated path read-write and creates
        # an empty file beside the real folder.
        db = tmp_path / "has#hash" / "kiro-cli" / "data.sqlite3"
        self._make_store(db, "hash-tok")
        before = sorted(p.name for p in tmp_path.iterdir())
        with patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True) as audit:
            got = api._token_from_sqlite(db, datetime.now(timezone.utc))
        assert got is not None and got.token == "hash-tok"
        audit.assert_any_call(api._SQLITE_AUDIT_READ_ID, "success")
        assert sorted(p.name for p in tmp_path.iterdir()) == before

    def test_percent_escape_in_path_never_reads_the_decoded_sibling(self, tmp_path):
        # An unquoted '%41' is decoded to 'A', so the read lands on the sibling
        # folder 'hasApct' instead of the file that exists() just checked.
        own = tmp_path / "has%41pct" / "kiro-cli" / "data.sqlite3"
        other = tmp_path / "hasApct" / "kiro-cli" / "data.sqlite3"
        self._make_store(own, "own-tok")
        self._make_store(other, "other-tok")
        with patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True):
            got = api._token_from_sqlite(own, datetime.now(timezone.utc))
        assert got is not None and got.token == "own-tok"

    def test_percent_escape_path_with_no_store_does_not_fall_to_the_sibling(self, tmp_path):
        # The checked file has no token; the decoded sibling does. Must stay None.
        own = tmp_path / "has%41pct" / "kiro-cli" / "data.sqlite3"
        own.parent.mkdir(parents=True)
        con = sqlite3.connect(str(own))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        con.commit()
        con.close()
        self._make_store(tmp_path / "hasApct" / "kiro-cli" / "data.sqlite3", "other-tok")
        with patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True):
            assert api._token_from_sqlite(own, datetime.now(timezone.utc)) is None


class TestWindowsCliStore:
    """kiro-cli on Windows keeps the same auth store under
    ``%LOCALAPPDATA%\\kiro-cli`` (``~/AppData/Local/kiro-cli`` by default);
    older layouts used ``%APPDATA%\\kiro-cli`` (``~/AppData/Roaming/kiro-cli``).

    With only the Roaming location in ``_CLI_SQLITE_DBS``, a current Windows
    host's store was never discovered: no candidate carried
    ``from_cli_store=True``, the source-anchored provenance path could never be
    satisfied, and whenever the ARN anchor also failed the usage API returned
    unavailable and the credit pill silently disappeared.
    """

    @pytest.fixture(autouse=True)
    def _clear_arn_cache(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()
        yield
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    def test_windows_stores_are_default_candidates(self):
        # The FIXED default locations, not %LOCALAPPDATA%/%APPDATA%-resolved:
        # the sensitive-path fence that makes membership a trust claim is
        # home-anchored at exactly these paths, so an env-resolved location
        # either equals an entry or falls outside the fence and must not be
        # trusted. Local is where current kiro-cli writes; Roaming stays for
        # older layouts.
        local = Path.home() / "AppData" / "Local" / "kiro-cli" / "data.sqlite3"
        roaming = Path.home() / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3"
        assert local in api._CLI_SQLITE_DBS
        assert roaming in api._CLI_SQLITE_DBS

    def test_windows_store_token_is_trusted_without_arn(self, tmp_path):
        # End-to-end: a token read out of a Windows-layout store carries
        # from_cli_store=True, so the provenance path accepts it when whoami
        # reports no profile ARN -- exactly the case that failed with "all 1
        # candidate credential(s) failed" before the store was a candidate.
        db = tmp_path / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:odic:token",
             json.dumps({"access_token": "win-tok", "expires_at": future})),
        )
        con.commit()
        con.close()

        usage_body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 7.0, "usageLimit": 100.0}]}

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            return _resp(200, usage_body)

        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True), \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()), \
             patch.object(api, "_post", side_effect=fake_post):
            cands = api._candidate_tokens()
            assert [c.token for c in cands] == ["win-tok"]
            assert cands[0].from_cli_store is True
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert out["credits_used"] == 7.0

    def test_local_appdata_store_token_is_trusted_without_arn(self, tmp_path):
        # Same end-to-end path for the CURRENT Windows layout
        # (%LOCALAPPDATA%\kiro-cli): a token read out of a Local-layout store
        # carries from_cli_store=True, so the provenance path accepts it when
        # whoami reports no profile ARN -- the case where the store exists only
        # under AppData/Local, which would otherwise blank the pill.
        db = tmp_path / "AppData" / "Local" / "kiro-cli" / "data.sqlite3"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        con.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            ("kirocli:odic:token",
             json.dumps({"access_token": "local-tok", "expires_at": future})),
        )
        con.commit()
        con.close()

        usage_body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3.0, "usageLimit": 100.0}]}

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            return _resp(200, usage_body)

        with patch("kiro_crew.hooks.safe_read_file_internal", return_value=None), \
             patch("kiro_crew.hooks.emit_internal_read_audit", return_value=True), \
             patch.object(api, "_CLI_SQLITE_DBS", (db,)), \
             patch.object(api, "_OTHER_SQLITE_DBS", ()), \
             patch.object(api, "_post", side_effect=fake_post):
            cands = api._candidate_tokens()
            assert [c.token for c in cands] == ["local-tok"]
            assert cands[0].from_cli_store is True
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert out["credits_used"] == 3.0


class TestUsageEndpoint:
    """Regional control-plane host is a hardcoded table keyed by the whoami ARN."""

    def test_us_east_1_arn_uses_us_control_plane(self):
        arn = "arn:aws:codewhisperer:us-east-1:123:profile/A"
        assert api._region_from_arn(arn) == "us-east-1"
        assert api._usage_endpoint(arn) == "https://management.us-east-1.kiro.dev/"

    def test_eu_central_1_arn_uses_frankfurt_control_plane(self):
        arn = "arn:aws:codewhisperer:eu-central-1:123:profile/A"
        assert api._region_from_arn(arn) == "eu-central-1"
        assert api._usage_endpoint(arn) == "https://management.eu-central-1.kiro.dev/"

    def test_eu_west_1_arn_is_served_from_frankfurt(self):
        # eu-west-1 has no control-plane host of its own, as in kiro-cli.
        arn = "arn:aws:codewhisperer:eu-west-1:123:profile/A"
        assert api._usage_endpoint(arn) == "https://management.eu-central-1.kiro.dev/"

    def test_table_equals_the_sign_in_control_plane_table(self):
        # Both read kiro_cps_hosts (importing kiro_crew.auth at dashboard boot is
        # refused), so the two cannot drift apart.
        from kiro_crew.auth.login import control_plane

        assert api._USAGE_ENDPOINTS == control_plane._CPS_ENDPOINTS

    def test_builder_id_profile_equals_the_sign_in_constant(self):
        from kiro_crew.auth import provider

        assert api._BUILDER_ID_PROFILE_ARN == provider.BUILDER_ID_PROFILE_ARN

    def test_unknown_or_missing_arn_falls_back_to_us_east_1(self):
        assert api._usage_endpoint(None) == api._USAGE_ENDPOINT
        assert api._usage_endpoint("") == api._USAGE_ENDPOINT
        assert api._usage_endpoint("not-an-arn") == api._USAGE_ENDPOINT
        assert api._usage_endpoint("arn:aws:codewhisperer:ap-south-1:1:profile/X") == (
            api._USAGE_ENDPOINT
        )

    def test_default_constant_is_the_us_east_1_literal(self):
        assert api._USAGE_ENDPOINT == api._USAGE_ENDPOINTS["us-east-1"]
        assert api._USAGE_ENDPOINT == "https://management.us-east-1.kiro.dev/"


class TestPostSecurityControls:
    def test_post_sets_headers_method_and_url(self):
        captured = {}

        class _FakeResp:
            status = 200

            def read(self, n=None):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(self, req, timeout=None):
            captured["req"] = req
            captured["timeout"] = timeout
            return _FakeResp()

        with patch("urllib.request.OpenerDirector.open", fake_open):
            api._post("tok-xyz", api._TARGET_GET_USAGE, {"origin": "AI_EDITOR"})
        req = captured["req"]
        assert req.get_full_url() == api._USAGE_ENDPOINT             # hardcoded endpoint
        assert req.get_method() == "POST"
        assert req.data == json.dumps({"origin": "AI_EDITOR"}).encode()
        # urllib stores header keys capitalized (first letter only).
        assert req.get_header("Authorization") == "Bearer tok-xyz"
        assert req.get_header("X-amz-target") == api._TARGET_GET_USAGE
        assert req.get_header("User-agent")
        assert captured["timeout"] == api._TIMEOUT_SECS

    def test_post_uses_explicit_regional_endpoint(self):
        captured = {}

        class _FakeResp:
            status = 200

            def read(self, n=None):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(self, req, timeout=None):
            captured["req"] = req
            return _FakeResp()

        eu = api._USAGE_ENDPOINTS["eu-central-1"]
        with patch("urllib.request.OpenerDirector.open", fake_open):
            api._post("tok", api._TARGET_LIST_PROFILES, {}, endpoint=eu)
        assert captured["req"].get_full_url() == eu

    def test_opener_verifies_tls_and_disables_redirects(self):
        opener = api._build_opener()
        # Redirects disabled: our _NoRedirect handler is installed (control 3).
        assert any(isinstance(h, api._NoRedirect) for h in opener.handlers)
        https = [h for h in opener.handlers
                 if isinstance(h, urllib.request.HTTPSHandler)]
        assert https, "HTTPSHandler present"
        ctx = https[0]._context
        assert ctx.verify_mode == ssl.CERT_REQUIRED   # TLS verification on (control 2)
        assert ctx.check_hostname is True

    def test_http_error_is_returned_as_response_not_raised(self):
        # A 403 must come back as a _Resp (status_code=403), not raise — so the
        # caller can branch on status and fail over to the next token.
        err = urllib.error.HTTPError(api._USAGE_ENDPOINT, 403, "Forbidden", {}, None)
        with patch("urllib.request.OpenerDirector.open", side_effect=err):
            r = api._post("tok", api._TARGET_GET_USAGE, {})
        assert r.status_code == 403

    def test_transport_error_raises_request_error(self):
        with patch("urllib.request.OpenerDirector.open",
                   side_effect=urllib.error.URLError("dns")):
            with pytest.raises(api._RequestError):
                api._post("tok", api._TARGET_GET_USAGE, {})

    def test_oversized_body_fails_closed(self):
        # A body above _MAX_RESP_BYTES is discarded (empty text -> {} on json())
        # rather than buffered, so an oversized/streamed response can't exhaust
        # memory; the caller then falls back to the text scrape.
        class _Big:
            status = 200

            def read(self, n):
                return b"x" * n  # returns cap+1 bytes -> over the limit

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(self, req, timeout=None):
            return _Big()

        with patch("urllib.request.OpenerDirector.open", fake_open):
            r = api._post("tok", api._TARGET_GET_USAGE, {})
        assert r.status_code == 200
        assert r.json() == {}


class TestFetchUsageLimits:
    @pytest.fixture(autouse=True)
    def _clear_arn_cache(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()
        yield
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    def test_surfaces_account_from_profile_name(self):
        # The signed-in account's profileName from ListAvailableProfiles must be
        # surfaced as the usage dict's ``account`` field.
        usage_body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5.0, "usageLimit": 100.0}]}
        arn = "arn:aws:codewhisperer:...:profile/X"

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [
                    {"arn": arn,
                     "profileName": "Acme Corp"}]})
            return _resp(200, usage_body)

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=arn).usage
        assert out["account"] == "Acme Corp"

    def test_eu_arn_posts_both_calls_to_q_eu_central_1(self):
        # ListAvailableProfiles is region-scoped: hitting us-east-1 for an
        # eu-central-1 IdC profile returns no ARN and the pill hides. Both
        # Usage calls must use the EU host from the whoami ARN.
        usage_body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5.0, "usageLimit": 100.0}]}
        arn = "arn:aws:codewhisperer:eu-central-1:123:profile/A"
        seen: list[str | None] = []

        def fake_post(token, target, payload, **kwargs):
            seen.append(kwargs.get("endpoint"))
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": arn}]})
            return _resp(200, usage_body)

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=arn).usage
        assert out is not None
        eu = api._USAGE_ENDPOINTS["eu-central-1"]
        assert seen == [eu, eu]
        assert eu == "https://management.eu-central-1.kiro.dev/"

    def test_no_account_when_profile_has_no_name(self):
        # An org profile with an ARN but no profileName must not set ``account``
        # (individual Builder ID accounts likewise have no profile at all).
        usage_body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5.0, "usageLimit": 100.0}]}

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": "arn:x"}]})
            return _resp(200, usage_body)

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn="arn:x").usage
        assert "account" not in out

    def test_rejected_token_falls_over_to_next(self):
        # An unexpired-but-rejected first token must not shadow a working one.
        usage_body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5.0, "usageLimit": 100.0}]}
        arn = "arn:aws:codewhisperer:us-east-1:1:profile/A"

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": arn}]})
            return _resp(403, {}) if token == "stale" else _resp(200, usage_body)

        with patch.object(api, "_candidate_tokens", return_value=[_cand("stale"), _cand("live")]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=arn).usage
        assert out is not None
        assert out["credits_used"] == 5.0

    def test_all_tokens_rejected_fails_closed(self):
        # A matching ARN so the candidates are ELIGIBLE and the 403 is what
        # rejects them -- with a null ARN they would be skipped before _post and
        # this would pass without exercising the rejection path at all.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("a"), _cand("b")]), \
             patch.object(api, "_list_profile_arn", return_value="arn:x"), \
             patch.object(api, "_post", return_value=_resp(403, {"reason": "FEATURE_NOT_SUPPORTED"})):
            assert api.fetch_usage_limits(expected_arn="arn:x").usage is None

    def test_request_exception_fails_closed(self):
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value="arn:x"), \
             patch.object(api, "_post", side_effect=api._RequestError("boom")):
            assert api.fetch_usage_limits(expected_arn="arn:x").usage is None

    def test_non_json_body_fails_closed(self):
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value="arn:x"), \
             patch.object(api, "_post", return_value=_resp(200, ValueError("not json"))):
            assert api.fetch_usage_limits(expected_arn="arn:x").usage is None

    def test_unexpected_error_fails_closed_not_raised(self):
        # An unforeseen exception for one token must be swallowed (fall back to
        # the text scrape), never propagate to _fetch_usage_bg.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", side_effect=RuntimeError("boom")):
            assert api.fetch_usage_limits(expected_arn="arn:x").usage is None

    def test_aggregate_deadline_short_circuits(self):
        # Once the wall-clock budget is exhausted, no further tokens are tried —
        # the caller degrades to the text scrape instead of spinning for minutes.
        with patch.object(api, "_TOTAL_DEADLINE_SECS", -1), \
             patch.object(api, "_candidate_tokens", return_value=[_cand("a"), _cand("b")]), \
             patch.object(api, "_post") as mp:
            assert api.fetch_usage_limits(expected_arn="arn:x").usage is None
        mp.assert_not_called()


class TestAuthStateClassification:
    """``auth_state`` must name an AUTH-CLASS failure and only an auth-class one.

    The caller turns these into the message the user reads. Reporting auth-class
    when it is not costs the user a pointless re-authentication; NOT reporting it
    when it is leaves the caller telling them the account has no credit plan and
    offering a remedy that spends credits and cannot work.
    """

    ARN = "arn:aws:codewhisperer:us-east-1:1:profile/A"

    @pytest.fixture(autouse=True)
    def _clear_arn_cache(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()
        yield
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    def _usage_body(self):
        return {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 5.0, "usageLimit": 100.0}]}

    def test_no_unexpired_candidate_reports_no_credential(self):
        # THE reported state: the stored token passed its expiry with nothing
        # driving kiro-cli to renew it, so _unexpired dropped it and the list is
        # empty. No request is attempted, and the caller must be able to say so.
        with patch.object(api, "_candidate_tokens", return_value=[]), \
             patch.object(api, "_post") as mp:
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_NO_CREDENTIAL
        # Never spent: an empty candidate list is established locally.
        mp.assert_not_called()

    def test_no_credential_path_warns_for_the_operator(self):
        # A debug-only line on this branch leaves an install stuck in exactly this
        # state with no output an operator would ever see, so it must WARN.
        with patch.object(api, "_API_DEGRADED_WARNED", False), \
             patch.object(api, "_candidate_tokens", return_value=[]), \
             patch.object(api.logger, "warning") as warn:
            api.fetch_usage_limits(expected_arn=self.ARN)
            # The once-per-process latch is armed, so this branch spent the WARN.
            assert api._API_DEGRADED_WARNED is True
        assert warn.call_count == 1

    def test_unauthorized_on_get_usage_reports_rejected(self):
        # An unexpired credential the API refuses (revoked/rotated): also fixed by
        # signing in again.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=self.ARN), \
             patch.object(api, "_post", return_value=_resp(401, {})):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_REJECTED

    @pytest.mark.parametrize(
        "kind",
        [
            "example.controlplane#AccessDeniedException",
            "example.controlplane#UnauthorizedException",
            "UnauthorizedException",
        ],
    )
    def test_control_plane_400_refusing_the_token_reports_rejected(self, kind):
        # The control plane answers a dead token with 400 AccessDeniedException
        # "Invalid token" where the CodeWhisperer runtime host answers 401.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=self.ARN), \
             patch.object(api, "_post",
                          return_value=_resp(400, {"__type": kind, "message": "Invalid token"})):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_REJECTED

    def test_arnless_400_refusing_the_token_is_not_retried_without_the_email(self):
        # The ARN-less read asks for the e-mail and retries a plain 400 without
        # it; a 400 that refused the token must not be sent a second time.
        posted: list[dict] = []

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_GET_USAGE:
                posted.append(payload)
            return _resp(400, {
                "__type": "example.controlplane#AccessDeniedException",
                "message": "Invalid token",
            })

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok", own=True)]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=None)
        assert out.auth_state == api.AUTH_REJECTED
        assert len(posted) == 1

    @pytest.mark.parametrize(
        "body",
        [
            {"__type": "example.controlplane#ValidationException",
             "message": "Invalid profileArn."},
            {},
            ValueError("not json"),
        ],
    )
    def test_other_400_is_not_reported_as_rejected(self, body):
        # A malformed request or an unreadable body says nothing about the sign-in.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=self.ARN), \
             patch.object(api, "_post", return_value=_resp(400, body)):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_OTHER

    def test_forbidden_is_not_reported_as_rejected(self):
        # 403 is authenticated-but-not-permitted -- an entitlement problem. Reading
        # it as an auth failure would tell a user with a perfectly good sign-in to
        # re-authenticate, which is the same defect in the other direction.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=self.ARN), \
             patch.object(api, "_post",
                          return_value=_resp(403, {"reason": "FEATURE_NOT_SUPPORTED"})):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_OTHER

    def test_unproven_candidate_is_not_reported_as_rejected(self):
        # A candidate skipped for want of ownership proof was never asked, so
        # nothing was learned about whether its credential is still good.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=None), \
             patch.object(api, "_post") as mp:
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.auth_state == api.AUTH_OTHER
        mp.assert_not_called()

    def test_no_credit_breakdown_is_not_reported_as_rejected(self):
        # The account genuinely answered and has no CREDIT plan. This is the ONLY
        # state the caller's scrape-disabled copy correctly describes.
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=self.ARN), \
             patch.object(api, "_post", return_value=_resp(200, {"usageBreakdownList": []})):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_OTHER
        assert out.plan_without_limit is False

    def test_a_used_amount_with_no_limit_is_reported(self, caplog):
        body = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 15.45, "usageLimit": 0},
            {"resourceType": "CREDIT", "currentUsage": 2},
        ]}
        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_list_profile_arn", return_value=self.ARN), \
             patch.object(api, "_post", return_value=_resp(200, body)), \
             patch.object(api, "_API_DEGRADED_WARNED", False), \
             caplog.at_level("WARNING", logger=api.logger.name):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        # The API-health warning names the shape, so a diagnostics bundle shows it.
        assert any("credits used and no credit limit" in r.getMessage() for r in caplog.records)
        assert out.usage is None
        assert out.auth_state == api.AUTH_OTHER
        assert out.plan_without_limit is True

    def test_token_acquisition_error_is_not_reported_as_no_credential(self):
        # The enumeration did not finish, so "there is no live credential" was
        # never established and must not be claimed.
        with patch.object(api, "_candidate_tokens", side_effect=RuntimeError("boom")):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is None
        assert out.auth_state == api.AUTH_OTHER

    def test_success_reports_ok(self):
        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": self.ARN}]})
            return _resp(200, self._usage_body())

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=self.ARN)
        assert out.usage is not None
        assert out.auth_state == api.AUTH_OK

    def test_auth_state_is_always_one_of_the_four_constants(self):
        # Control 4 restated for the new field: auth_state is the only thing this
        # module hands back besides the usage dict, so it must be a closed set of
        # literals and can never carry credential material.
        secret = "super-secret-token-value"
        states = set()
        cases = (
            ([], None),
            ([_cand(secret)], _resp(401, {})),
            ([_cand(secret)], _resp(403, {})),
            ([_cand(secret)], _resp(200, {"usageBreakdownList": []})),
            ([_cand(secret)], _resp(200, self._usage_body())),
        )
        for candidates, response in cases:
            posts = {"return_value": response} if response else {}
            with patch.object(api, "_candidate_tokens", return_value=candidates), \
                 patch.object(api, "_list_profile_arn", return_value=self.ARN), \
                 patch.object(api, "_post", **posts):
                out = api.fetch_usage_limits(expected_arn=self.ARN)
            assert secret not in out.auth_state
            states.add(out.auth_state)
        assert states <= {
            api.AUTH_OK, api.AUTH_NO_CREDENTIAL, api.AUTH_REJECTED, api.AUTH_OTHER,
        }
        # The matrix must actually reach more than one state, or this asserts nothing.
        assert len(states) >= 3


class TestListProfileArnCache:
    @pytest.fixture(autouse=True)
    def _clear_arn_cache(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()
        yield
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    def test_definitive_answer_is_memoized(self):
        # ListAvailableProfiles is called once; the second lookup hits the cache.
        with patch.object(api, "_post",
                          return_value=_resp(200, {"profiles": [{"arn": "arn:x"}]})) as mp:
            assert api._list_profile_arn("tok") == "arn:x"
            assert api._list_profile_arn("tok") == "arn:x"
        assert mp.call_count == 1

    def test_empty_profiles_is_not_cached(self):
        # A 200 with no profiles may be post-login propagation lag on an
        # enterprise account — pinning None would strand it on the text
        # fallback until restart, so each refresh must re-probe.
        with patch.object(api, "_post", return_value=_resp(200, {"profiles": []})) as mp:
            assert api._list_profile_arn("tok") is None
            assert api._list_profile_arn("tok") is None
        assert mp.call_count == 2

    def test_arn_cache_is_keyed_per_token(self):
        # Two tokens for different accounts must each probe their own account —
        # the first token's ARN (or lack of one) must not be reused for the second.
        with patch.object(api, "_post",
                          return_value=_resp(200, {"profiles": [{"arn": "arn:acct-a"}]})):
            assert api._list_profile_arn("token-a") == "arn:acct-a"
        with patch.object(api, "_post",
                          return_value=_resp(200, {"profiles": [{"arn": "arn:acct-b"}]})) as mp:
            assert api._list_profile_arn("token-b") == "arn:acct-b"
        assert mp.call_count == 1  # token-b probed, not served token-a's cache

    def test_transient_failure_is_not_cached(self):
        # A non-200 must NOT pin the cache to None — the next refresh retries.
        with patch.object(api, "_post", return_value=_resp(500, {})):
            assert api._list_profile_arn("tok") is None
        with patch.object(api, "_post",
                          return_value=_resp(200, {"profiles": [{"arn": "arn:y"}]})):
            assert api._list_profile_arn("tok") == "arn:y"

    def test_malformed_profiles_shape_returns_none(self):
        # A non-dict body, non-list profiles, or [null] entries must fail closed
        # (return None) rather than raise and strand the caller.
        with patch.object(api, "_post", return_value=_resp(200, [])):
            assert api._list_profile_arn("t1") is None
        with patch.object(api, "_post", return_value=_resp(200, {"profiles": None})):
            assert api._list_profile_arn("t2") is None
        with patch.object(api, "_post", return_value=_resp(200, {"profiles": [None]})):
            assert api._list_profile_arn("t3") is None

    def test_profile_on_a_later_page_is_found(self):
        # The listing is paged: an empty or non-matching first page with a
        # nextToken must not read as "no profile".
        pages = [
            _resp(200, {"profiles": [], "nextToken": "p2"}),
            _resp(200, {"profiles": [{"arn": "arn:other"}], "nextToken": "p3"}),
            _resp(200, {"profiles": [{"arn": "arn:want", "profileName": "Team"}]}),
        ]
        with patch.object(api, "_post", side_effect=pages) as mp:
            assert api._list_profile_arn("tok", expected_arn="arn:want") == "arn:want"
        assert [c.args[2] for c in mp.call_args_list] == [
            {}, {"nextToken": "p2"}, {"nextToken": "p3"},
        ]
        assert api._account_name("tok", "arn:want") == "Team"

    def test_deadline_stops_pagination_without_caching(self, manual_clock, monkeypatch):
        manual_clock.install(monkeypatch, api)

        def fake_post(token, target, payload, **_kwargs):
            manual_clock.advance(api._TOTAL_DEADLINE_SECS + 1)
            return _resp(200, {"profiles": [], "nextToken": f"p{mp.call_count}"})

        with patch.object(api, "_post", side_effect=fake_post) as mp:
            out = api._list_profile_arn(
                "tok",
                deadline=manual_clock.monotonic(),  # flake-ok: injected instant, not a wait duration
            )
            assert out is None
        assert mp.call_count == 1
        assert api._PROFILE_ARN_CACHE == {}
        assert api._PROFILE_NAME_CACHE == {}

    def test_fetch_deadline_stops_pagination(self, manual_clock, monkeypatch):
        manual_clock.install(monkeypatch, api)

        def fake_post(token, target, payload, **_kwargs):
            manual_clock.advance(api._TOTAL_DEADLINE_SECS + 1)
            return _resp(200, {"profiles": [], "nextToken": f"p{mp.call_count}"})

        with (
            patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]),
            patch.object(api, "_post", side_effect=fake_post) as mp,
        ):
            out = api.fetch_usage_limits(expected_arn="arn:want")
        assert out.usage is None
        assert out.auth_state == api.AUTH_OTHER
        assert mp.call_count == 1
        assert api._PROFILE_ARN_CACHE == {}
        assert api._PROFILE_NAME_CACHE == {}

    @pytest.mark.parametrize("profile_arn", [None, "arn:want"])
    def test_vault_deadline_stops_pagination(self, profile_arn, manual_clock, monkeypatch):
        manual_clock.install(monkeypatch, api)
        usage_body = {
            "usageBreakdownList": [
                {"resourceType": "CREDIT", "currentUsage": 5.0, "usageLimit": 100.0}
            ]
        }

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                manual_clock.advance(api._TOTAL_DEADLINE_SECS + 1)
                return _resp(200, {"profiles": [], "nextToken": f"p{mp.call_count}"})
            return _resp(200, usage_body)

        with patch.object(api, "_post", side_effect=fake_post) as mp:
            out = api.fetch_usage_limits_with_credential("tok", profile_arn)
        assert out.usage is not None
        assert [c.args[1] for c in mp.call_args_list] == [
            api._TARGET_LIST_PROFILES,
            api._TARGET_GET_USAGE,
        ]
        assert api._PROFILE_ARN_CACHE == {}
        assert api._PROFILE_NAME_CACHE == {}

    def test_repeated_page_token_stops_without_caching(self):
        page = _resp(200, {"profiles": [], "nextToken": "same"})
        with patch.object(api, "_post", return_value=page) as mp:
            assert api._list_profile_arn("tok") is None
        assert mp.call_count == 2
        assert api._PROFILE_ARN_CACHE == {}

    def test_page_cap_bounds_the_listing(self):
        pages = (_resp(200, {"profiles": [], "nextToken": f"p{i}"}) for i in range(100))
        with patch.object(api, "_post", side_effect=pages) as mp:
            assert api._list_profile_arn("tok") is None
        assert mp.call_count == api._LIST_PROFILES_MAX_PAGES


class TestExpectedArnAnchor:
    """A candidate credential is only used when it belongs to the account
    ``kiro-cli whoami`` reports.

    The bug: after switching Kiro profile, the previous profile's token is still
    unexpired and still accepted by GetUsageLimits, so it supplied the credit
    numbers — and a restart did not help, because candidate order was identical
    on boot. Anchoring on whoami's profile ARN is what makes that impossible.
    """

    @pytest.fixture(autouse=True)
    def _clear_arn_cache(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()
        yield
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    ARN_A = "arn:aws:codewhisperer:us-east-1:1:profile/A"
    ARN_B = "arn:aws:codewhisperer:us-east-1:2:profile/B"

    def _fake_post(self, arn_for: dict[str, str], usage_for: dict[str, dict]):
        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                arn = arn_for.get(token)
                profiles = [{"arn": arn}] if arn else []
                return _resp(200, {"profiles": profiles})
            return _resp(200, usage_for[token])
        return fake_post

    def test_foreign_credential_is_skipped_for_the_matching_one(self):
        # Old profile's credential is first in the candidate list AND would be
        # accepted by the API; the anchor must reach past it to the one that
        # belongs to the signed-in account.
        usage = {
            "old-profile": {"usageBreakdownList": [
                {"resourceType": "CREDIT", "currentUsage": 49.0, "usageLimit": 50.0}]},
            "new-profile": {"usageBreakdownList": [
                {"resourceType": "CREDIT", "currentUsage": 1200.0, "usageLimit": 10000.0}]},
        }
        arns = {"old-profile": self.ARN_B, "new-profile": self.ARN_A}
        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("old-profile"), _cand("new-profile")]), \
             patch.object(api, "_post", side_effect=self._fake_post(arns, usage)):
            out = api.fetch_usage_limits(expected_arn=self.ARN_A).usage
        assert out is not None
        assert out["credits_plan"] == 10000.0, "used the signed-out profile's plan"
        assert out["credits_used"] == 1200.0
        assert out["_profile_arn"] == self.ARN_A

    def test_foreign_credential_is_never_spent_on_a_usage_call(self):
        # The mismatching credential must be dropped at the ARN probe, before a
        # GetUsageLimits request is made with it.
        usage = {"new-profile": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 1.0, "usageLimit": 10.0}]}}
        arns = {"old-profile": self.ARN_B, "new-profile": self.ARN_A}
        seen: list[tuple[str, str]] = []

        inner = self._fake_post(arns, usage)

        def recording_post(token, target, payload, **_kwargs):
            seen.append((token, target))
            return inner(token, target, payload)

        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("old-profile"), _cand("new-profile")]), \
             patch.object(api, "_post", side_effect=recording_post):
            assert api.fetch_usage_limits(expected_arn=self.ARN_A).usage is not None
        assert ("old-profile", api._TARGET_GET_USAGE) not in seen

    def test_all_foreign_fails_closed_to_the_text_scrape(self):
        # Nothing matches -> None, so the caller degrades to scraping kiro-cli's
        # own /usage output (right account by construction) rather than showing
        # another account's balance.
        usage = {"old-profile": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 49.0, "usageLimit": 50.0}]}}
        with patch.object(api, "_candidate_tokens", return_value=[_cand("old-profile")]), \
             patch.object(api, "_post",
                          side_effect=self._fake_post({"old-profile": self.ARN_B}, usage)):
            assert api.fetch_usage_limits(expected_arn=self.ARN_A).usage is None

    def test_unresolvable_arn_is_not_treated_as_a_match(self):
        # A transient ListAvailableProfiles failure yields arn=None. With an
        # anchor set that is NOT a match — otherwise a probe outage would
        # reopen the exact hole being closed.
        usage = {"tok": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 1.0, "usageLimit": 10.0}]}}

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(500, {})
            return _resp(200, usage[token])

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_post", side_effect=fake_post):
            assert api.fetch_usage_limits(expected_arn=self.ARN_A).usage is None

    def test_two_arnless_accounts_are_never_matched_to_each_other(self):
        # Builder ID account B is signed in; a leftover credential from Builder ID
        # account A is still readable. Both probe to arn=None, so no ARN comparison
        # can separate them -- PROVENANCE is what does. A's leftover token lives in
        # a JSON SSO cache or another product's store (kiro-cli rewrites its OWN
        # store on login), so own=False, and it is refused.
        usage = {"leftover-a": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 49.0, "usageLimit": 50.0}]}}
        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("leftover-a", own=False)]), \
             patch.object(api, "_post", side_effect=self._fake_post({}, usage)):
            assert api.fetch_usage_limits(expected_arn=None).usage is None

    def test_arnless_credential_from_the_cli_store_is_accepted(self):
        # The other half of the rule, and why Builder ID accounts keep the FREE API
        # path instead of being pushed onto the credit-spending scrape: a token from
        # kiro-cli's own store IS the signed-in account's credential, so no ARN is
        # needed to trust it.
        usage = {"builder": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3.0, "usageLimit": 50.0}]}}
        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("builder", own=True)]), \
             patch.object(api, "_post", side_effect=self._fake_post({}, usage)):
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert out["credits_used"] == 3.0

    def test_arnless_path_asks_for_the_billed_email_and_returns_it(self):
        # The ARN-less path requests the billed account's e-mail (isEmailRequired)
        # so the caller can tie a shown identity to the credential that answered.
        # The billed e-mail rides back as `email`.
        usage = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3.0, "usageLimit": 50.0}]}
        seen_email_flag: list[object] = []

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            seen_email_flag.append(payload.get("isEmailRequired"))
            return _resp(200, {**usage, "userInfo": {"email": "solo@b.com"}})

        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("builder", own=True)]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert seen_email_flag == [True], "the ARN-less GetUsageLimits must ask for the email"
        assert out["email"] == "solo@b.com"

    def test_arnless_read_sends_the_builder_id_profile(self):
        # The control plane answers a read with no profileArn with 400 "Invalid
        # profileArn.", so a credential that lists no profile sends kiro-cli's
        # fixed Builder ID profile. The reading still reports no profile, so the
        # identity check downstream stays on its ARN-less proof.
        usage = {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 3.0, "usageLimit": 50.0}]}
        sent: list[dict] = []

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            sent.append(payload)
            return _resp(200, usage)

        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("builder", own=True)]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert [p.get("profileArn") for p in sent] == [api._BUILDER_ID_PROFILE_ARN]
        assert out["_profile_arn"] is None

    def test_arn_path_does_not_ask_for_the_email(self):
        # Regression guard: the ARN path's proof is the ARN match, so it must NOT
        # request the email -- byte-for-byte the pre-change request. A userInfo in
        # the body is ignored because isEmailRequired was never set.
        usage = {"tok": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 1.0, "usageLimit": 10.0}]}}
        seen_email_flag: list[object] = []

        def fake_post(token, target, payload, **_kwargs):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": self.ARN_A}]})
            seen_email_flag.append(payload.get("isEmailRequired"))
            return _resp(200, usage[token])

        with patch.object(api, "_candidate_tokens", return_value=[_cand("tok")]), \
             patch.object(api, "_post", side_effect=fake_post):
            out = api.fetch_usage_limits(expected_arn=self.ARN_A).usage
        assert out is not None
        assert seen_email_flag == [None], "the ARN path must not set isEmailRequired"
        assert "email" not in out

    def test_cli_store_credential_wins_over_a_foreign_arnless_one(self):
        # Ordering puts the foreign credential first; provenance must reach past it
        # rather than taking the first thing that is merely readable.
        usage = {
            "leftover-a": {"usageBreakdownList": [
                {"resourceType": "CREDIT", "currentUsage": 49.0, "usageLimit": 50.0}]},
            "builder": {"usageBreakdownList": [
                {"resourceType": "CREDIT", "currentUsage": 3.0, "usageLimit": 50.0}]},
        }
        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("leftover-a", own=False),
                                        _cand("builder", own=True)]), \
             patch.object(api, "_post", side_effect=self._fake_post({}, usage)):
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert out["credits_used"] == 3.0, "served the foreign account's balance"

    def test_enterprise_arn_is_still_sent_when_whoami_gave_none(self):
        # An org account on a kiro-cli that prints no "Profile:" block: whoami
        # yields no ARN, so this takes the provenance route -- but the credential's
        # OWN ARN must still reach the payload, or the API returns 403 and the
        # account loses its overage figure to the scrape.
        arn = "arn:aws:codewhisperer:us-east-1:9:profile/ORG"
        usage = {"cli": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 12000.0, "usageLimit": 10000.0}]}}
        sent: list[dict] = []
        inner = self._fake_post({"cli": arn}, usage)

        def recording_post(token, target, payload, **_kwargs):
            if target == api._TARGET_GET_USAGE:
                sent.append(payload)
            return inner(token, target, payload)

        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("cli", own=True)]), \
             patch.object(api, "_post", side_effect=recording_post):
            out = api.fetch_usage_limits(expected_arn=None).usage
        assert out is not None
        assert out["credits_overage"] == 2000.0
        assert sent and sent[0].get("profileArn") == arn

    def test_arnless_candidate_rejected_against_a_real_anchor(self):
        # ARN-anchored mode: a candidate with no ARN cannot match a real one, and
        # provenance does NOT override an explicit ARN anchor.
        usage = {"leftover-a": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 49.0, "usageLimit": 50.0}]}}
        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("leftover-a", own=True)]), \
             patch.object(api, "_post", side_effect=self._fake_post({}, usage)):
            assert api.fetch_usage_limits(expected_arn=self.ARN_A).usage is None

    def test_foreign_arnless_candidate_is_never_spent_on_a_request(self):
        usage = {"leftover-a": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 49.0, "usageLimit": 50.0}]}}
        seen: list[tuple[str, str]] = []
        inner = self._fake_post({}, usage)

        def recording_post(token, target, payload, **_kwargs):
            seen.append((token, target))
            return inner(token, target, payload)

        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("leftover-a", own=False)]), \
             patch.object(api, "_post", side_effect=recording_post):
            assert api.fetch_usage_limits(expected_arn=None).usage is None
        # Refused before ANY request -- not even the profile probe is spent on it.
        assert seen == []

    def test_empty_anchor_behaves_as_no_anchor(self):
        # A falsy ARN means "nothing to match on", so it takes the provenance route
        # rather than being compared as a literal.
        usage = {"tok": {"usageBreakdownList": [
            {"resourceType": "CREDIT", "currentUsage": 1.0, "usageLimit": 10.0}]}}
        with patch.object(api, "_candidate_tokens",
                          return_value=[_cand("tok", own=False)]), \
             patch.object(api, "_post", side_effect=self._fake_post({}, usage)):
            assert api.fetch_usage_limits(expected_arn="").usage is None
