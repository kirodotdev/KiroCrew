"""A free trial nested in the plan's CREDIT entry is listed with the bonus grants.

GetUsageLimits nests grants under the CREDIT entry: the ``bonuses`` list and the
trial block ``freeTrialInfo``. ``kiro_usage_api``'s ``_limit_absent`` and
``_plan_without_limit`` read that trial block as part of the answer, so the
bonus grants ``kiro_usage_grants`` reads it too: the credit pill pools that list
into its readout, the Kiro Account panel lists it, and the run-out forecast stays
silent while a grant on it still holds credits. Each test reads the grants in
the mapped reading; an expiry is read against a manual clock on the grants module.
"""

from __future__ import annotations

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_grants as grants


def _answer(trial: object, *others: dict) -> dict:
    """A 50-credit plan with ``trial`` nested in its CREDIT entry, plus ``others``."""
    plan = {
        "resourceType": "CREDIT",
        "currentUsage": 3,
        "currentUsageWithPrecision": 3.25,
        "usageLimit": 50,
        "usageLimitWithPrecision": 50.0,
        "bonuses": [],
        "freeTrialInfo": trial,
    }
    return {"usageBreakdownList": [plan, *others], "nextDateReset": 1785000000}


def _trial_name() -> str:
    """The name a top-level ``FREE_TRIAL`` pool maps to; the nested trial shares it."""
    pool = {"resourceType": "FREE_TRIAL", "currentUsage": 1, "usageLimit": 2}
    return api._map_response(_answer(None, pool))["bonus_credits"][0]["name"]


def _trials(out: dict) -> list[dict]:
    return [g for g in out.get("bonus_credits", []) if g["name"] == _trial_name()]


def _windows_reading(data: dict) -> dict:
    """The balances of a usage-windows reading of ``data``."""
    breakdowns = data["usageBreakdownList"]
    return api._balance_fields(breakdowns, breakdowns[0], windows=True)


def test_a_running_trial_is_one_grant_beside_an_unchanged_plan(manual_clock, monkeypatch):
    manual_clock.install(monkeypatch, grants)
    trial = {
        "currentUsage": 120,
        "currentUsageWithPrecision": 120.5,
        "usageLimit": 500,
        "usageLimitWithPrecision": 500.0,
        "freeTrialStatus": "ACTIVE",
        "freeTrialExpiry": manual_clock.time() + 10.5 * 86400,
    }
    out = api._map_response(_answer(trial))
    assert out.get("bonus_credits") == [
        {"name": _trial_name(), "used": 120.5, "total": 500.0, "days_left": 10}
    ]
    assert (out.get("bonus_label"), out.get("bonus_used"), out.get("bonus_limit")) == (
        _trial_name(),
        120.5,
        500.0,
    )
    assert (out["credits_used"], out["credits_plan"], out["percentage"]) == (3.25, 50.0, 6.5)


def test_the_trial_shape_the_no_limit_reader_knows_is_one_grant():
    # The block ``TestPlanWithoutLimit`` nests in the CREDIT entry: no status, no expiry.
    out = api._map_response(_answer({"usageLimitWithPrecision": 50, "currentUsage": 0}))
    assert out.get("bonus_credits") == [{"name": _trial_name(), "used": 0.0, "total": 50.0}]


def test_an_ended_or_limitless_trial_adds_nothing():
    without = api._map_response(_answer(None))
    assert "bonus_credits" not in without
    for trial in (
        {"currentUsage": 500, "usageLimit": 500, "freeTrialStatus": "EXPIRED"},
        {"currentUsage": 0, "usageLimit": 0},
        {"currentUsage": "n/a", "usageLimit": 500},
        {"currentUsage": 1, "usageLimit": api._MAX_CREDITS + 1},
        {"currentUsage": 10**400, "usageLimit": 500},
        "not a block",
        [],
    ):
        assert api._map_response(_answer(trial)) == without, trial


def test_a_trial_follows_the_grants_nested_beside_it():
    data = _answer({"currentUsage": 10, "usageLimit": 500, "freeTrialStatus": "ACTIVE"})
    data["usageBreakdownList"][0]["bonuses"] = [
        {"displayName": "kiroween", "currentUsage": 1, "usageLimit": 100, "status": "ACTIVE"}
    ]
    out = api._map_response(data)
    assert [g["name"] for g in out.get("bonus_credits", [])] == ["kiroween", _trial_name()]
    assert out.get("bonus_label") == "kiroween"


def test_a_trial_sent_nested_and_as_its_own_pool_is_listed_once(manual_clock, monkeypatch):
    # The nested block's own figures and expiry stand for the trial; another
    # trial-like pool is a grant of its own.
    manual_clock.install(monkeypatch, grants)
    block = {
        "currentUsage": 120.5,
        "usageLimit": 500,
        "freeTrialExpiry": manual_clock.time() + 3.5 * 86400,
    }
    pool = {"resourceType": "FREE_TRIAL", "currentUsage": 100, "usageLimit": 400.0}
    other = {
        "resourceType": "TRIAL_EXTENSION",
        "title": "launch week",
        "currentUsage": 1,
        "usageLimit": 50,
    }
    out = api._map_response(_answer(block, pool, other))
    assert out.get("bonus_credits") == [
        {"name": _trial_name(), "used": 120.5, "total": 500.0, "days_left": 3},
        {"name": "launch week", "used": 1.0, "total": 50.0},
    ]


def test_a_trial_pool_still_counts_when_the_nested_block_holds_no_grant():
    pool = {"resourceType": "FREE_TRIAL", "currentUsage": 386.34, "usageLimit": 500.0}
    data = _answer({"currentUsage": 0, "usageLimit": 0}, pool)
    assert api._map_response(data)["bonus_credits"] == [
        {"name": _trial_name(), "used": 386.34, "total": 500.0}
    ]


def test_a_trial_has_its_own_row_past_a_full_bonus_list():
    data = _answer({"currentUsage": 10, "usageLimit": 500})
    bonuses = [
        {"displayName": f"grant {i}", "currentUsage": 1, "usageLimit": 5}
        for i in range(grants._MAX_BONUS_GRANTS)
    ]
    data["usageBreakdownList"][0]["bonuses"] = bonuses
    rows = api._map_response(data)["bonus_credits"]
    # Every bonus the cut keeps is still listed: the trial takes the place of none of them.
    assert [g["name"] for g in rows[:-1]] == [f"grant {i}" for i in range(grants._MAX_BONUS_GRANTS)]
    assert _trials({"bonus_credits": rows}) == [
        {"name": _trial_name(), "used": 10.0, "total": 500.0}
    ]
    # A 33rd nested bonus and a bonus pool on top stay past the cut, the trial kept.
    bonuses.append(dict(bonuses[0]))
    data["usageBreakdownList"].append(
        {"resourceType": "BONUS", "title": "promo", "currentUsage": 1, "usageLimit": 9}
    )
    assert api._map_response(data)["bonus_credits"] == rows


def test_a_trial_past_its_expiry_adds_nothing(manual_clock, monkeypatch):
    manual_clock.install(monkeypatch, grants)
    without = api._map_response(_answer(None))
    # A top-level pool carrying the same ended trial brings none of its credits back.
    pool = {"resourceType": "FREE_TRIAL", "currentUsage": 100, "usageLimit": 400.0}
    for expiry in (manual_clock.time(), manual_clock.time() - 86400):
        trial = {"currentUsage": 10, "usageLimit": 500, "freeTrialExpiry": expiry}
        assert api._map_response(_answer(trial)) == without, expiry
        assert api._map_response(_answer(trial, pool)) == without, expiry
    ended = {"currentUsage": 10, "usageLimit": 500, "freeTrialStatus": "EXPIRED"}
    assert api._map_response(_answer(ended, pool)) == without
    # No expiry, or one that is not a valid time, keeps the trial.
    for expiry in (None, "soon", 0):
        trial = {"currentUsage": 10, "usageLimit": 500, "freeTrialExpiry": expiry}
        assert _trials(api._map_response(_answer(trial))), expiry


def test_a_windows_reading_counts_the_trial_only_while_it_runs(manual_clock, monkeypatch):
    manual_clock.install(monkeypatch, grants)
    pool = {"resourceType": "FREE_TRIAL", "currentUsage": 100, "usageLimit": 400.0}
    ends = manual_clock.time() + 86400
    running = _windows_reading(
        _answer({"currentUsage": 10, "usageLimit": 500, "freeTrialExpiry": ends}, pool)
    )
    assert running["bonus_credits"] == [
        {"name": _trial_name(), "used": 10.0, "total": 500.0, "days_left": 1}
    ]
    assert running["extra_credits"] == [{"kind": "bonus", "until": ends}]
    for never in (None, 0, "0", -5):
        reading = _windows_reading(
            _answer({"currentUsage": 10, "usageLimit": 500, "freeTrialExpiry": never})
        )
        assert reading["extra_credits"] == [{"kind": "bonus"}], never
    ended = {"currentUsage": 10, "usageLimit": 500, "freeTrialExpiry": manual_clock.time()}
    assert _windows_reading(_answer(ended, pool)) == _windows_reading(_answer(None))


def test_the_no_limit_placeholder_is_never_a_grant_total():
    # The service's 999999 "no personal limit" stand-in, read per field as the plan reads it.
    unset = {"usageLimit": 999999, "usageLimitWithPrecision": 999999.0}
    assert set(unset.values()) == {api._NO_LIMIT_PLACEHOLDER}
    without = api._map_response(_answer(None))
    assert api._map_response(_answer({"currentUsage": 1, **unset})) == without
    data = _answer(None, {"resourceType": "BONUS", "title": "promo", "currentUsage": 1, **unset})
    data["usageBreakdownList"][0]["bonuses"] = [{"displayName": "gift", "currentUsage": 1, **unset}]
    assert api._map_response(data) == without
    for block, total in (
        ({"usageLimitWithPrecision": 999999.0, "usageLimit": 500}, 500.0),
        ({"usageLimitWithPrecision": 0, "usageLimit": 500}, 500.0),
        ({"usageLimit": 1_000_000}, 1_000_000.0),
    ):
        rows = api._map_response(_answer({"currentUsage": 1, **block}))["bonus_credits"]
        assert rows == [{"name": _trial_name(), "used": 1.0, "total": total}], block
    data = _answer(None)
    gift = {"displayName": "gift", "currentUsage": 1, "usageLimitWithPrecision": 0, "usageLimit": 9}
    data["usageBreakdownList"][0]["bonuses"] = [gift]
    assert api._map_response(data)["bonus_credits"] == [{"name": "gift", "used": 1.0, "total": 9.0}]
