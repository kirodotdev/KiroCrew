"""The bill page must not serve last month's total as this month's.

The bill is cached for 24 hours. A copy fetched late on the last day of a month
is still inside that window on the first day of the next, so the console showed
the finished month's spend and projection under "this month" until the cache aged
out.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import types
from unittest import mock

import pytest
from aws_control_routes_helpers import (
    ACCOUNT,
    _consent_ok,
    _enabled_owner_env,
    _payload,
    _registered,
    _request,
)

from kiro_crew.apps.builtins.aws_control.backend import costs

LAST_DAY_NIGHT = "2026-11-30T23:00:00+00:00"
FIRST_DAY_MORNING = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)

NOVEMBER_BILL = {
    "account": ACCOUNT,
    "monthToDate": 312.4,
    "projected": 325.0,
    "currency": "USD",
    "byService": [{"service": "Amazon S3", "amount": 312.4}],
    "periodStart": "2026-11-01",
    "fetchedAt": LAST_DAY_NIGHT,
}

DECEMBER_BILL = {
    **NOVEMBER_BILL,
    "monthToDate": 4.2,
    "periodStart": "2026-12-01",
    "fetchedAt": "2026-12-01T01:00:00+00:00",
}

CE_AMOUNT = 0.5
CE_REPLY = json.dumps(
    {
        "ResultsByTime": [
            {
                "Groups": [
                    {
                        "Keys": ["Amazon S3"],
                        "Metrics": {"UnblendedCost": {"Amount": str(CE_AMOUNT)}},
                    }
                ]
            }
        ]
    }
)


def _clock_at(moment: dt.datetime):
    class _Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.replace(tzinfo=None) if tz is None else moment.astimezone(tz)

    return types.SimpleNamespace(
        datetime=_Frozen, date=dt.date, timedelta=dt.timedelta, timezone=dt.timezone
    )


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, _floor_monkeypatch):
    path = tmp_path / f"{ACCOUNT}.json"
    _floor_monkeypatch.setattr(costs, "_cache_path", lambda account: path)
    path.write_text(json.dumps(NOVEMBER_BILL), encoding="utf-8")
    _floor_monkeypatch.setattr(costs, "dt", _clock_at(FIRST_DAY_MORNING))


def _get_costs() -> dict:
    handlers = _registered()
    p1, p2, p3 = _enabled_owner_env()
    with p1, p2, p3, _consent_ok(), mock.patch.object(costs, "_checked", return_value=CE_REPLY):
        resp = asyncio.run(
            handlers[("GET", "/costs/{account}")](  # type: ignore[operator]
                _request("GET", f"/costs/{ACCOUNT}", match_info={"account": ACCOUNT})
            )
        )
    return _payload(resp)


def test_last_months_bill_is_refetched_on_the_first_day():
    body = _get_costs()
    assert body["monthToDate"] == CE_AMOUNT
    assert body["periodStart"] == FIRST_DAY_MORNING.date().replace(day=1).isoformat()


def test_a_bill_fetched_earlier_this_month_is_still_served_from_cache(monkeypatch):
    monkeypatch.setattr(
        costs, "dt", _clock_at(dt.datetime(2026, 12, 1, 22, 0, tzinfo=dt.timezone.utc))
    )
    costs._cache_path(ACCOUNT).write_text(json.dumps(DECEMBER_BILL), encoding="utf-8")
    body = _get_costs()
    assert body["fresh"] is True and body["monthToDate"] == DECEMBER_BILL["monthToDate"]


def test_a_bill_from_last_month_is_stale_for_is_fresh():
    assert costs.is_fresh(NOVEMBER_BILL) is False


def test_the_month_is_read_in_utc_not_in_the_stamp_offset():
    # 05:00 on the 1st at +10:00 is 19:00 UTC on the 30th: November's bill.
    assert costs.is_fresh({"fetchedAt": "2026-12-01T05:00:00+10:00"}) is False
    # 23:30 on the 30th at -05:00 is 04:30 UTC on the 1st: already December.
    assert costs.is_fresh({"fetchedAt": "2026-11-30T23:30:00-05:00"}) is True


def test_the_year_rollover_reads_the_same_way(monkeypatch):
    monkeypatch.setattr(
        costs, "dt", _clock_at(dt.datetime(2027, 1, 1, 10, 0, tzinfo=dt.timezone.utc))
    )
    assert costs.is_fresh({"fetchedAt": "2026-12-31T23:00:00+00:00"}) is False
    assert costs.is_fresh({"fetchedAt": "2027-01-01T01:00:00+00:00"}) is True


def test_a_fetch_that_straddles_the_month_turn_is_stamped_in_the_month_it_asked_for(monkeypatch):
    monkeypatch.setattr(
        costs, "dt", _clock_at(dt.datetime(2026, 11, 30, 23, 59, 50, tzinfo=dt.timezone.utc))
    )

    def _ce_answers_after_midnight(*_args, **_kwargs):
        monkeypatch.setattr(
            costs, "dt", _clock_at(dt.datetime(2026, 12, 1, 0, 0, 20, tzinfo=dt.timezone.utc))
        )
        return CE_REPLY

    with mock.patch.object(costs, "_checked", side_effect=_ce_answers_after_midnight):
        bill = costs.fetch_month_costs("default", "us-east-1", ACCOUNT)
    assert bill["periodStart"] == NOVEMBER_BILL["periodStart"]
    monkeypatch.setattr(costs, "dt", _clock_at(FIRST_DAY_MORNING))
    assert costs.is_fresh(bill) is False
