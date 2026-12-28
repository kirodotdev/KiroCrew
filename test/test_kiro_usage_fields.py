"""Usage windows on a GetUsageLimits answer (``kiro_usage_fields``).

The windows are read from the plan pool's ``usageWindows`` (the
``usageBreakdownList`` entry the credit reading comes from). An answer without them
maps to exactly the monthly reading it always did. An answer with them gains Kiro
Crew's own ``windows`` and drops the monthly credit fields, and one with windows but
no credit limit is a reading of those windows instead of "a plan with no credit
limit". The wire names are read from the contract module.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from kiro_usage_api_helpers import _resp
from session_usage_helpers import _IDENTITY_A, _IDENTITY_B

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_fields as fields
import kiro_crew.dashboard.handlers.kiro_usage_grants as grants
import kiro_crew.dashboard.handlers.sessions as sessions_mod
import kiro_crew.usage_limit_contract as contract
from kiro_crew import usage_limit_pause
from kiro_crew.dashboard import kas_local_commands
from kiro_crew.dashboard.handlers.kiro_usage_fields import (
    has_reading,
    names_reading,
    window_fields,
    window_lines,
)
from kiro_crew.testing.clock import ManualClock

_RESET = 1_797_400_000.0
_NOW = _RESET - 3_600

#: The monthly fields a reading with windows never carries.
_MONTHLY = {
    "credits_used",
    "credits_plan",
    "credits_overage",
    "credits_covered",
    "credits_no_limit",
    "percentage",
    "resets",
}


def _windows() -> list[dict[str, object]]:
    return [
        {
            contract.WINDOW_NAME_KEY: "5-hour limit",
            contract.WINDOW_PERCENT_KEY: 42.46,
            contract.WINDOW_RESET_KEY: _RESET,
        },
        # Not started: no reset, so it reads 0% whatever the percent says.
        {contract.WINDOW_NAME_KEY: "Weekly limit", contract.WINDOW_PERCENT_KEY: 18},
    ]


#: What :func:`_windows` publishes.
_PUBLISHED = [
    {"name": "5-hour limit", "percent": 42.5, "resets_at": int(_RESET)},
    {"name": "Weekly limit", "percent": 0.0},
]


def _credit(*, windows: object = None, **over: object) -> dict[str, object]:
    pool: dict[str, object] = {"resourceType": "CREDIT", "currentUsage": 636, "usageLimit": 2_000}
    pool.update(over)
    if windows is not None:
        pool[contract.USAGE_WINDOWS_KEY] = windows
    return {
        "usageBreakdownList": [pool],
        "subscriptionInfo": {"subscriptionTitle": "KIRO PRO+"},
        "nextDateReset": _RESET,
    }


@pytest.fixture(autouse=True)
def _pinned(_floor_monkeypatch):
    """The clock pinned at ``_NOW`` and a fresh pause rule."""
    _floor_monkeypatch.setattr(fields, "_now", lambda: _NOW)
    usage_limit_pause.reset_state()
    yield
    usage_limit_pause.reset_state()


def _read(monkeypatch, body: object, *, token_type: str = "") -> api.UsageResult | None:
    monkeypatch.setattr(api, "_post", lambda *a, **k: _resp(200, body))
    return api._get_usage(
        "tok", None, name_anchor=None, endpoint="https://x", token_type=token_type
    ).result


@pytest.mark.parametrize("windows", [None, [], "nope", [{"displayName": ""}]])
def test_an_answer_without_a_window_to_draw_reads_monthly(monkeypatch, windows):
    result = _read(monkeypatch, _credit(windows=windows))
    assert result is not None and result.usage is not None
    assert result.usage == _read(monkeypatch, _credit()).usage
    assert "windows" not in result.usage
    assert result.usage["credits_used"] == 636.0 and result.usage["credits_plan"] == 2_000.0


@pytest.mark.parametrize("token_type", ["", api.TOKEN_TYPE_API_KEY])
def test_a_credit_answer_with_windows_drops_the_monthly_fields(monkeypatch, token_type):
    result = _read(monkeypatch, _credit(windows=_windows()), token_type=token_type)
    assert result is not None and result.usage is not None
    usage = result.usage
    assert usage["windows"] == _PUBLISHED
    assert not _MONTHLY & set(usage)
    assert usage["plan"] == "KIRO PRO+" and usage["source"] == "api"
    assert has_reading(usage)


@pytest.mark.parametrize("limit", [None, 0])
def test_a_percent_only_answer_is_a_reading_not_a_plan_with_no_limit(monkeypatch, limit):
    result = _read(monkeypatch, _credit(windows=_windows(), usageLimit=limit))
    assert result is not None and result.plan_without_limit is False
    usage = result.usage
    assert usage is not None and has_reading(usage)
    assert not _MONTHLY & set(usage)
    assert usage["plan"] == "KIRO PRO+" and usage["source"] == "api"
    assert usage["windows"] == _PUBLISHED


def test_a_windows_reading_with_no_monthly_limit_keeps_its_balances(monkeypatch):
    body = _credit(
        windows=_windows(),
        usageLimit=None,
        currency="USD",
        bonuses=[
            {
                "displayName": "Welcome bonus",
                "currentUsage": 5,
                "usageLimit": 50,
                "usedAmount": 0.5,
                "limitAmount": 5.0,
            }
        ],
        addOnMetadata={"addOnTotalUsage": 100, "addOnTotalLimit": 400},
    )
    result = _read(monkeypatch, body)
    assert result is not None and result.usage is not None
    usage = result.usage
    assert usage["windows"] == _PUBLISHED and not _MONTHLY & set(usage)
    assert usage["bonus_credits"][0]["name"] == "Welcome bonus"
    assert usage["bonus_credits"][0]["used_amount"] == 0.5 and usage["currency"] == "USD"
    assert usage["add_on_credits"] == {"left": 300.0, "total": 400.0}


@pytest.mark.parametrize(
    ("says", "offers"),
    [
        ({}, {}),
        (
            {"upgradeCapability": "UPGRADE_CAPABLE", "overageCapability": "OVERAGE_CAPABLE"},
            {"can_upgrade": True, "can_buy_add_ons": True},
        ),
        (
            {"upgradeCapability": "UPGRADE_INCAPABLE", "overageCapability": "OVERAGE_CAPABLE"},
            {"can_buy_add_ons": True},
        ),
        ({"upgradeCapability": True, "overageCapability": ["OVERAGE_CAPABLE"]}, {}),
    ],
)
def test_a_windows_reading_carries_only_what_the_plan_says_it_allows(monkeypatch, says, offers):
    body = _credit(windows=_windows())
    body["subscriptionInfo"].update(says)
    usage = _read(monkeypatch, body).usage
    assert {k: v for k, v in usage.items() if k.startswith("can_")} == offers


def test_a_monthly_reading_carries_no_plan_options(monkeypatch):
    body = _credit()
    body["subscriptionInfo"].update({"upgradeCapability": "UPGRADE_CAPABLE"})
    assert "can_upgrade" not in _read(monkeypatch, body).usage


def test_windows_outside_the_plan_pool_are_not_read(monkeypatch):
    body = {**_credit(), contract.USAGE_WINDOWS_KEY: _windows()}
    result = _read(monkeypatch, body)
    assert result is not None and result.usage is not None
    assert "windows" not in result.usage


def test_window_fields_rounds_and_omits_a_missing_reset():
    windows = [
        contract.UsageWindowReading("5-hour limit", 42.46, _RESET + 0.7),
        contract.UsageWindowReading("Weekly limit", 0.0),
    ]
    assert window_fields(windows) == [
        {"name": "5-hour limit", "percent": 42.5, "resets_at": int(_RESET) + 1},
        {"name": "Weekly limit", "percent": 0.0},
    ]
    assert window_fields([]) == []


def test_a_window_short_of_the_limit_is_never_published_as_spent():
    near = [
        {
            contract.WINDOW_NAME_KEY: "Weekly limit",
            contract.WINDOW_PERCENT_KEY: 99.96,
            contract.WINDOW_RESET_KEY: _RESET,
        },
        {
            contract.WINDOW_NAME_KEY: "5-hour limit",
            contract.WINDOW_PERCENT_KEY: 100.0,
            contract.WINDOW_RESET_KEY: _RESET,
        },
    ]
    readings = contract.usage_windows_of({contract.USAGE_WINDOWS_KEY: near}, _NOW) or []
    assert [w["percent"] for w in window_fields(readings)] == [99.9, 100.0]


def test_only_a_published_reading_tells_the_pause_rule_its_windows():
    pool = _credit(windows=_windows())["usageBreakdownList"][0]
    seen: list[list[contract.UsageWindowReading]] = []
    with patch.object(usage_limit_pause, "note_usage_windows", lambda w: seen.append(list(w))):
        reading = fields.with_windows({"credits_plan": 1.0}, _credit(), pool)
        assert seen == []  # mapping a reading has no side effect
        sessions_mod._publish_usage(reading)
    assert [(w.name, w.percent, w.reset_at) for w in seen[0]] == [
        ("5-hour limit", 42.5, float(int(_RESET))),
        ("Weekly limit", 0.0, None),
    ]


def test_with_windows_and_no_credit_reading_makes_the_windows_the_reading():
    data = _credit()
    pool = _credit(windows=_windows())["usageBreakdownList"][0]
    assert fields.with_windows(None, data, pool) == {
        "source": "api",
        "plan": "KIRO PRO+",
        "windows": _PUBLISHED,
    }
    assert fields.with_windows(None, data, None) is None


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"credits_plan": 100.0}, True),
        ({"credits_plan": 0.0}, True),
        ({"credits_no_limit": True, "credits_used": 3.0}, True),
        ({"credits_no_limit": True}, False),
        ({"windows": [{"name": "Weekly limit", "percent": 1.0}]}, True),
        ({"windows": []}, False),
        ({"available": False, "reason": "plan_without_limit"}, False),
        ({}, False),
        (None, False),
        ([{"credits_plan": 1.0}], False),
    ],
)
def test_has_reading_and_names_reading(usage, expected):
    assert has_reading(usage) is expected
    assert names_reading(usage) is expected


class TestWindowLines:
    def test_one_line_per_window_in_order(self):
        usage = {"windows": [*_PUBLISHED, {"name": "Monthly limit", "percent": 100}]}
        assert window_lines(usage) == [
            "- 5-hour limit: 42.5% used, resets 2026-12-16 05:46 UTC",
            "- Weekly limit: 0% used, starts with your next request",
            "- Monthly limit: 100% used, starts with your next request",
        ]

    @pytest.mark.parametrize(
        "windows",
        [
            None,
            "nope",
            [],
            ["junk", {"percent": 1.0}, {"name": "x"}, {"name": "x", "percent": True}],
            [{"name": 5, "percent": 1.0}, {"name": "x", "percent": "1"}],
        ],
    )
    def test_nothing_it_cannot_read(self, windows):
        assert window_lines({"windows": windows}) == []

    def test_an_unreadable_reset_reads_as_not_started(self):
        usage = {"windows": [{"name": "Weekly limit", "percent": 5, "resets_at": "soon"}]}
        assert window_lines(usage) == ["- Weekly limit: 5% used, starts with your next request"]


class TestAWindowsOnlyReadingIsKeptLikeACreditReading:
    """The usage cache keeps, preserves and attributes a windows-only reading as it does a credit one."""

    @pytest.fixture(autouse=True)
    def _restore(self):
        orig = sessions_mod._usage_cache
        yield
        sessions_mod._usage_cache = orig

    _READING = {
        "windows": [{"name": "Weekly limit", "percent": 18.0}],
        "source": "api",
        **_IDENTITY_A,
    }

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

    @pytest.mark.asyncio
    async def test_it_is_foreign_to_another_sign_in(self):
        with patch.object(sessions_mod, "_vault_fingerprint", AsyncMock(return_value="fp-b")):
            assert await sessions_mod._cached_reading_is_foreign(self._READING, "fp-a") is True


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
        text, kind = await self._text({"windows": _PUBLISHED})
        assert kind == "shown"
        assert text.splitlines() == [
            "Usage limits:",
            "- 5-hour limit: 42.5% used, resets 2026-12-16 05:46 UTC",
            "- Weekly limit: 0% used, starts with your next request",
        ]

    @pytest.mark.asyncio
    async def test_a_windows_reading_keeps_the_packs_and_the_shared_pool(self):
        served = {
            "windows": _PUBLISHED[:1],
            "add_on_credits": {"left": 300.0, "total": 400.0},
            "credit_pool": {"used": 900.0, "total": 1500.0},
        }
        lines = (await self._text(served))[0].splitlines()
        assert lines[2] == "- Additional credits: 300 left of 400"
        assert lines[3].startswith("- Organization")
        money = {
            **served,
            "add_on_credits": {
                **served["add_on_credits"],
                "used_amount": 100.0,
                "limit_amount": 400.0,
            },
            "currency": "USD",
        }
        assert (await self._text(money))[0].splitlines()[2] == (
            "- Additional credits: 100 of 400 USD used"
        )

    @pytest.mark.asyncio
    async def test_a_windows_reading_lists_its_bonuses(self):
        served = {
            "windows": _PUBLISHED[:1],
            "currency": "USD",
            "bonus_credits": [
                {"name": "Welcome bonus", "used": 5.0, "total": 50.0},
                {
                    "name": "Promo",
                    "used": 1.0,
                    "total": 10.0,
                    "used_amount": 0.5,
                    "limit_amount": 5.0,
                },
            ],
        }
        lines = (await self._text(served))[0].splitlines()
        assert lines[2:4] == [
            "- Welcome bonus: 5 of 50 credits used",
            "- Promo: 0.50 of 5 USD used",
        ]

    @pytest.mark.asyncio
    async def test_a_window_whose_reset_passed_reads_as_not_started(self):
        spent = [{"name": "5-hour limit", "percent": 100.0, "resets_at": int(_NOW) - 60}]
        lines = (await self._text({"windows": spent}))[0].splitlines()
        assert lines[1] == "- 5-hour limit: 0% used, starts with your next request"

    @pytest.mark.asyncio
    async def test_a_credit_reading_without_windows_reads_as_before(self):
        text, kind = await self._text({"credits_used": 10.0, "credits_plan": 100.0})
        assert (text, kind) == ("Credits: 10 of 100 used.", "shown")


def _grant(used, total, *, name=None, at=None):
    """A bonus or pack entry with these amounts, and a name and an expiry when given."""
    entry = {"currentUsage": used, "usageLimit": total}
    if name is not None:
        entry["displayName"] = name
    if at is not None:
        entry["expiresAt"] = at
    return entry


class TestMoneyAmounts:
    """Bonus and add-on money (``kiro_usage_grants._amounts``) in the pool's ``currency``."""

    @staticmethod
    def _body(*, currency: object = "USD", meta: object = None, bonus: object = None) -> dict:
        body = _credit(windows=_windows())
        pool = body["usageBreakdownList"][0]
        if currency is not None:
            pool[contract.CURRENCY_KEY] = currency
        pool[contract.ADD_ON_METADATA_KEY] = (
            {
                contract.ADD_ON_TOTAL_USED_KEY: 150,
                contract.ADD_ON_TOTAL_LIMIT_KEY: 500,
                contract.ADD_ON_TOTAL_USED_AMOUNT_KEY: 6,
                contract.ADD_ON_TOTAL_LIMIT_AMOUNT_KEY: 20,
            }
            if meta is None
            else meta
        )
        pool["bonuses"] = [
            {
                "displayName": "Welcome bonus",
                "currentUsage": 25,
                "usageLimit": 100,
                contract.USED_AMOUNT_KEY: 1,
                contract.LIMIT_AMOUNT_KEY: 4,
                **(bonus or {}),
            }
        ]
        return body

    def test_amounts_ride_the_bonus_and_the_add_on_totals(self, monkeypatch):
        usage = _read(monkeypatch, self._body()).usage
        assert usage["currency"] == "USD"
        assert usage["add_on_credits"] == {
            "left": 350.0,
            "total": 500.0,
            "used_amount": 6.0,
            "limit_amount": 20.0,
        }
        assert usage["bonus_credits"] == [
            {
                "name": "Welcome bonus",
                "used": 25.0,
                "total": 100.0,
                "used_amount": 1.0,
                "limit_amount": 4.0,
            }
        ]

    def test_the_currency_is_upper_cased(self, monkeypatch):
        assert _read(monkeypatch, self._body(currency="usd")).usage["currency"] == "USD"

    @pytest.mark.parametrize("currency", [None, "", "US", "DOLLARS", 840, "U$D"])
    def test_without_a_valid_currency_the_amounts_are_dropped(self, monkeypatch, currency):
        usage = _read(monkeypatch, self._body(currency=currency)).usage
        assert "currency" not in usage
        assert usage["add_on_credits"] == {"left": 350.0, "total": 500.0}
        assert usage["bonus_credits"][0] == {"name": "Welcome bonus", "used": 25.0, "total": 100.0}

    def test_no_amount_means_no_currency(self, monkeypatch):
        body = self._body(
            meta={contract.ADD_ON_TOTAL_USED_KEY: 150, contract.ADD_ON_TOTAL_LIMIT_KEY: 500},
            bonus={contract.LIMIT_AMOUNT_KEY: None},
        )
        usage = _read(monkeypatch, body).usage
        assert "currency" not in usage
        assert usage["add_on_credits"] == {"left": 350.0, "total": 500.0}
        assert "used_amount" not in usage["bonus_credits"][0]

    @pytest.mark.parametrize("limit_amount", [0, -1, "x"])
    def test_an_amount_needs_a_limit_above_zero(self, monkeypatch, limit_amount):
        body = self._body(bonus={contract.LIMIT_AMOUNT_KEY: limit_amount})
        usage = _read(monkeypatch, body).usage
        assert "used_amount" not in usage["bonus_credits"][0]
        assert usage["add_on_credits"]["used_amount"] == 6.0

    def test_the_listed_packs_ride_beside_the_totals(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        body = self._body()
        body["usageBreakdownList"][0][contract.ADD_ON_METADATA_KEY][contract.ADD_ONS_KEY] = [
            {
                "currentUsage": 150,
                "usageLimit": 250,
                "expiresAt": _NOW + 30 * 86_400,
                contract.USED_AMOUNT_KEY: 6,
                contract.LIMIT_AMOUNT_KEY: 10,
            },
            {"currentUsage": 0, "usageLimit": 250},
            {"currentUsage": 1, "usageLimit": 0},
            "nope",
        ]
        add_on = _read(monkeypatch, body).usage["add_on_credits"]
        assert add_on["packs"] == [
            {
                "used": 150.0,
                "total": 250.0,
                "days_left": 30,
                "used_amount": 6.0,
                "limit_amount": 10.0,
            },
            {"used": 0.0, "total": 250.0},
        ]
        assert (add_on["left"], add_on["total"]) == (350.0, 500.0)

    def test_packs_listed_as_overage_credits_are_listed_too(self, monkeypatch):
        body = self._body(meta="nope")
        body["usageBreakdownList"][0]["overageCredits"] = [
            {"currentUsage": 40, "usageLimit": 100},
            {"currentUsage": 1, "usageLimit": 0},
            *({"currentUsage": 0, "usageLimit": 10} for _ in range(6)),
        ]
        add_on = _read(monkeypatch, body).usage["add_on_credits"]
        assert (add_on["left"], add_on["total"]) == (120.0, 160.0)
        assert add_on["packs"] == [
            {"used": 40.0, "total": 100.0},
            *[{"used": 0.0, "total": 10.0}] * 4,
        ]

    @pytest.mark.parametrize("source", ["overageCredits", contract.ADD_ONS_KEY])
    def test_the_pack_in_use_is_listed_however_late_it_comes(self, monkeypatch, source):
        packs = [{"currentUsage": 10, "usageLimit": 10} for _ in range(5)]
        packs.append({"currentUsage": 2, "usageLimit": 10})
        body = self._body(meta="nope")
        entry = body["usageBreakdownList"][0]
        if source == contract.ADD_ONS_KEY:
            entry[contract.ADD_ON_METADATA_KEY] = {
                contract.ADD_ON_TOTAL_USED_KEY: 52,
                contract.ADD_ON_TOTAL_LIMIT_KEY: 60,
                contract.ADD_ONS_KEY: packs,
            }
        else:
            entry[source] = packs
        add_on = _read(monkeypatch, body).usage["add_on_credits"]
        assert (add_on["left"], add_on["total"]) == (8.0, 60.0)
        assert add_on["packs"] == [
            {"used": 2.0, "total": 10.0},
            *[{"used": 10.0, "total": 10.0}] * 4,
        ]

    def test_packs_are_listed_in_the_order_they_are_used(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        body = self._body(meta="nope")
        body["usageBreakdownList"][0]["overageCredits"] = [
            {
                "currentUsage": used,
                "usageLimit": 10,
                **({"expiresAt": _NOW + days * 86_400} if days else {}),
            }
            for used, days in [(10, 1), (0, 300), (0, 200), (0, None), (4, 90)]
        ]
        packs = _read(monkeypatch, body).usage["add_on_credits"]["packs"]
        assert [(p["used"], p.get("days_left")) for p in packs] == [
            (4.0, 90),
            (0.0, 200),
            (0.0, 300),
            (0.0, None),
            (10.0, 1),
        ]

    def _with_expired(self, *, live: bool, windows: bool = True):
        """A body whose bonus and first pack ran out of time with credits unused."""
        body = self._body(meta="nope", bonus={"status": None, "expiresAt": _NOW - 3600})
        entry = body["usageBreakdownList"][0]
        entry["overageCredits"] = [{"currentUsage": 0, "usageLimit": 70, "expiresAt": _NOW - 3600}]
        if live:
            entry["overageCredits"].append({"currentUsage": 4, "usageLimit": 10})
            entry["overageCredits"].append(
                {"currentUsage": 0, "usageLimit": 5, "expiresAt": _NOW + 3600}
            )
        if not windows:
            del entry[contract.USAGE_WINDOWS_KEY]
        return body

    def test_expired_credits_are_not_left_to_use(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        usage = _read(monkeypatch, self._with_expired(live=False)).usage
        assert "windows" in usage
        assert "add_on_credits" not in usage
        assert "bonus_credits" not in usage
        assert usage["extra_credits"] == []

    def test_every_balance_of_a_windows_reading_is_its_own(self, monkeypatch):
        body = self._body()
        entry = body["usageBreakdownList"][0]
        body["usageBreakdownList"].append({**entry, "dimensionType": "POOLED"})
        balances = api._balance_fields(body["usageBreakdownList"], entry, windows=True)
        assert set(balances) == set(fields._BALANCE_FIELDS)
        reading = fields.with_windows({**balances, "source": "api"}, body, entry, {})
        assert set(reading) == {"source", "windows"}

    def test_the_sum_counts_the_packs_that_have_not_expired(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        usage = _read(monkeypatch, self._with_expired(live=True)).usage
        assert usage["add_on_credits"] == {
            "left": 11.0,
            "total": 15.0,
            "packs": [
                {"used": 4.0, "total": 10.0},
                {"used": 0.0, "total": 5.0, "days_left": 0},
            ],
        }

    def _extra(self, monkeypatch, *, bonuses=(), packs=(), meta="nope"):
        """``extra_credits`` of a windows reading with these grants."""
        ManualClock(start=_NOW).install(monkeypatch, grants)
        body = self._body(meta=meta)
        body["usageBreakdownList"][0]["bonuses"] = list(bonuses)
        body["usageBreakdownList"][0]["overageCredits"] = list(packs)
        return _read(monkeypatch, body).usage["extra_credits"]

    @pytest.mark.parametrize(
        "bonuses",
        [
            pytest.param([_grant(1, 5)], id="one with no name to show"),
            pytest.param(
                [_grant(5, 5, name="Used")] * 40 + [_grant(1, 5, name="Late")],
                id="past the row cap",
            ),
        ],
    )
    def test_a_bonus_pays_whether_or_not_it_has_a_row(self, monkeypatch, bonuses):
        assert self._extra(monkeypatch, bonuses=bonuses) == [{"kind": "bonus"}]

    def test_a_bonus_pool_beside_the_plan_pays_without_a_row(self, monkeypatch):
        pool = {**_grant(1, 5), "resourceType": "BONUS", "title": "two\nlines"}
        body = self._body(meta="nope", bonus={"status": "EXPIRED"})
        body["usageBreakdownList"].append(pool)
        usage = _read(monkeypatch, body).usage
        assert "bonus_credits" not in usage
        assert usage["extra_credits"] == [{"kind": "bonus"}]

    def test_bonus_credits_pay_before_add_on_credits(self, monkeypatch):
        extra = self._extra(monkeypatch, bonuses=[_grant(0, 5)], packs=[_grant(0, 5)])
        assert extra == [{"kind": "bonus"}, {"kind": "add_on"}]

    def test_a_part_of_a_second_never_moves_a_time_earlier(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        body = self._body(meta="nope")
        entry = body["usageBreakdownList"][0]
        entry[contract.USAGE_WINDOWS_KEY][0][contract.WINDOW_RESET_KEY] = _NOW + 60.5
        entry["overageCredits"] = [_grant(0, 5, at=_NOW + 90.5)]
        usage = _read(monkeypatch, body).usage
        assert usage["windows"][0]["resets_at"] == _NOW + 61
        assert usage["extra_credits"][-1] == {"kind": "add_on", "until": _NOW + 91}

    def test_used_up_credits_do_not_pay(self, monkeypatch):
        assert self._extra(monkeypatch, bonuses=[_grant(5, 5)], packs=[_grant(6, 5)]) == []

    @pytest.mark.parametrize(
        ("more", "until"),
        [
            pytest.param([], {"until": int(_NOW + 3600)}, id="the last unused one"),
            # One that does not say when it expires is not known to stop.
            pytest.param([_grant(1, 5, at="soon")], {}, id="one does not say"),
        ],
    )
    def test_a_kind_pays_until_the_last_of_its_unused_credits_expires(
        self, monkeypatch, more, until
    ):
        packs = [_grant(0, 5, at=_NOW + 60), _grant(1, 5, at=_NOW + 3600)]
        packs += [_grant(5, 5, at=_NOW + 7200), *more]
        assert self._extra(monkeypatch, packs=packs) == [{"kind": "add_on", **until}]

    @pytest.mark.parametrize(
        ("used", "total", "listed", "extra"),
        [
            pytest.param(
                1, 10, [(1, 10, 60)], [{"kind": "add_on", "until": int(_NOW + 60)}], id="lists all"
            ),
            pytest.param(
                55,
                60,
                [(10, 10, 90), (10, 10, 91), (10, 10, 92), (10, 10, 93), (5, 10, 60)],
                [{"kind": "add_on", "until": int(_NOW + 60)}],
                id="leaves out a used-up pack",
            ),
            pytest.param(
                1, 20, [(1, 10, 60)], [{"kind": "add_on"}], id="leaves out unused credits"
            ),
            pytest.param(1, 10, [], [{"kind": "add_on"}], id="lists none"),
            pytest.param(
                59.99, 60, [(10, 10, 60)] * 5, [{"kind": "add_on"}], id="leaves out a hundredth"
            ),
            pytest.param(
                0.3,
                0.6,
                [(0.1, 0.2, 60)] * 3,
                [{"kind": "add_on", "until": int(_NOW + 60)}],
                id="fractions",
            ),
            pytest.param(5, 10, [(5, 10, -60)], [], id="its unused credits have expired"),
            pytest.param(10, 10, [(9, 10, 60)], [], id="says none are left"),
        ],
    )
    def test_the_services_total_pays_until_the_packs_that_hold_it_expire(
        self, monkeypatch, used, total, listed, extra
    ):
        meta = {
            contract.ADD_ON_TOTAL_USED_KEY: used,
            contract.ADD_ON_TOTAL_LIMIT_KEY: total,
            contract.ADD_ONS_KEY: [_grant(u, t, at=_NOW + secs) for u, t, secs in listed],
        }
        assert self._extra(monkeypatch, meta=meta) == extra

    @pytest.mark.parametrize("money", [True, False], ids=["with money", "one without money"])
    def test_a_service_total_leaves_out_the_packs_that_have_expired(self, monkeypatch, money):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        amounts = {contract.USED_AMOUNT_KEY: 1, contract.LIMIT_AMOUNT_KEY: 4}
        meta = {
            contract.ADD_ON_TOTAL_USED_KEY: 21,
            contract.ADD_ON_TOTAL_LIMIT_KEY: 90,
            contract.ADD_ON_TOTAL_USED_AMOUNT_KEY: 2,
            contract.ADD_ON_TOTAL_LIMIT_AMOUNT_KEY: 9,
            contract.ADD_ONS_KEY: [
                {**_grant(20, 70, at=_NOW - 60), **(amounts if money else {})},
                _grant(1, 20, at=_NOW + 3600),
            ],
        }
        usage = _read(monkeypatch, self._body(meta=meta)).usage
        assert usage["add_on_credits"] == {
            "left": 19.0,
            "total": 20.0,
            **({"used_amount": 1.0, "limit_amount": 5.0} if money else {}),
            "packs": [{"used": 1.0, "total": 20.0, "days_left": 0}],
        }

    def test_a_monthly_reading_still_counts_every_grant_the_service_lists(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        usage = _read(monkeypatch, self._with_expired(live=True, windows=False)).usage
        assert usage["add_on_credits"] == {"left": 81.0, "total": 85.0}
        assert "extra_credits" not in usage
        assert [grant["name"] for grant in usage["bonus_credits"]] == ["Welcome bonus"]

    def test_the_soonest_to_expire_is_listed_when_packs_expire_on_one_day(self, monkeypatch):
        ManualClock(start=_NOW).install(monkeypatch, grants)
        body = self._body(meta="nope")
        body["usageBreakdownList"][0]["overageCredits"] = [
            {"currentUsage": 0, "usageLimit": 10, "expiresAt": _NOW + hours * 3600}
            for hours in (20, 21, 22, 23, 19)
        ] + [
            {"currentUsage": 0, "usageLimit": 70, "expiresAt": _NOW - 3600},
            {"currentUsage": 0, "usageLimit": 60, "expiresAt": "soon"},
            {"currentUsage": 0, "usageLimit": 50, "expiresAt": _NOW + 2 * 3600},
        ]
        packs = _read(monkeypatch, body).usage["add_on_credits"]["packs"]
        # An expiry that has passed or cannot be read never comes before a real one.
        assert packs == [
            {"used": 0.0, "total": 50.0, "days_left": 0},
            *[{"used": 0.0, "total": 10.0, "days_left": 0}] * 4,
        ]

    def test_a_monthly_reading_names_no_currency_for_the_packs_it_does_not_list(self, monkeypatch):
        pack = {
            "currentUsage": 150,
            "usageLimit": 500,
            contract.USED_AMOUNT_KEY: 6,
            contract.LIMIT_AMOUNT_KEY: 10,
        }
        meta = {
            contract.ADD_ON_TOTAL_USED_KEY: 150,
            contract.ADD_ON_TOTAL_LIMIT_KEY: 500,
            contract.ADD_ONS_KEY: [pack],
        }
        body = self._body(meta=meta, bonus={contract.USED_AMOUNT_KEY: None})
        assert _read(monkeypatch, body).usage["currency"] == "USD"
        del body["usageBreakdownList"][0][contract.USAGE_WINDOWS_KEY]
        assert "currency" not in _read(monkeypatch, body).usage

    def test_a_monthly_reading_lists_no_packs(self, monkeypatch):
        body = self._body(
            meta={
                contract.ADD_ON_TOTAL_USED_KEY: 150,
                contract.ADD_ON_TOTAL_LIMIT_KEY: 500,
                contract.ADD_ONS_KEY: [{"currentUsage": 150, "usageLimit": 500}],
            }
        )
        listed = _read(monkeypatch, body).usage["add_on_credits"]
        del body["usageBreakdownList"][0][contract.USAGE_WINDOWS_KEY]
        monthly = _read(monkeypatch, body).usage["add_on_credits"]
        assert "packs" in listed
        assert monthly == {"left": 350.0, "total": 500.0}

    @pytest.mark.parametrize(("currency", "money"), [("USD", True), ("U$D", False)])
    def test_money_on_the_listed_packs_alone_follows_the_currency(
        self, monkeypatch, currency, money
    ):
        pack = {
            "currentUsage": 150,
            "usageLimit": 250,
            contract.USED_AMOUNT_KEY: 6,
            contract.LIMIT_AMOUNT_KEY: 10,
        }
        meta = {
            contract.ADD_ON_TOTAL_USED_KEY: 150,
            contract.ADD_ON_TOTAL_LIMIT_KEY: 500,
            contract.ADD_ONS_KEY: [pack],
        }
        bonus = {contract.USED_AMOUNT_KEY: None}
        usage = _read(monkeypatch, self._body(currency=currency, meta=meta, bonus=bonus)).usage
        assert ("currency" in usage) is money
        assert ("used_amount" in usage["add_on_credits"]["packs"][0]) is money

    def test_the_add_on_totals_win_over_the_listed_packs(self, monkeypatch):
        body = self._body()
        body["usageBreakdownList"][0]["overageCredits"] = [{"currentUsage": 1, "usageLimit": 9}]
        assert _read(monkeypatch, body).usage["add_on_credits"]["total"] == 500.0

    @pytest.mark.parametrize(
        "meta",
        [
            "nope",
            {contract.ADD_ON_TOTAL_USED_KEY: 1},
            {contract.ADD_ON_TOTAL_USED_KEY: 1, contract.ADD_ON_TOTAL_LIMIT_KEY: 0},
        ],
    )
    def test_unreadable_totals_fall_back_to_the_listed_packs(self, monkeypatch, meta):
        body = self._body(meta=meta)
        body["usageBreakdownList"][0]["overageCredits"] = [{"currentUsage": 1, "usageLimit": 9}]
        assert _read(monkeypatch, body).usage["add_on_credits"] == {
            "left": 8.0,
            "total": 9.0,
            "packs": [{"used": 1.0, "total": 9.0}],
        }

    def test_spent_totals_leave_nothing(self, monkeypatch):
        meta = {contract.ADD_ON_TOTAL_USED_KEY: 900, contract.ADD_ON_TOTAL_LIMIT_KEY: 500}
        assert _read(monkeypatch, self._body(meta=meta)).usage["add_on_credits"] == {
            "left": 0.0,
            "total": 500.0,
        }
