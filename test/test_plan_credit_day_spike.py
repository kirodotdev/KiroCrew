"""Plan-credit day-spike notice (``telemetry.day_spike_factor``, 0 = off): the pure rule, the
setting, ``enabled()``, the stored day beside ``"accounts"``, and the refresh's failure paths."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.config.loader_builders import _build_telemetry_config
from kiro_crew.dashboard.handlers import plan_credit_alerts
from kiro_crew.dashboard.handlers import usage as usage_mod

TODAY = "2026-12-03"
PRIOR = {"2026-12-02": 10.0, "2026-12-01": 10.0, "2026-11-30": 10.0}


def _decide(days, *, factor=3.0, told=""):
    return plan_credit_alerts.decide_spike({**days, TODAY: 40.0}, TODAY, factor, told)


class TestDecideSpike:
    def test_tells_once_and_stores_the_day(self):
        text, day = _decide(PRIOR)
        assert text == "Today you have used 40 credits, 4.0 times your recent daily average of 10."
        assert day == TODAY
        assert _decide(PRIOR, told=day) == (None, TODAY)
        assert _decide(PRIOR, told="2026-12-02")[0] == text

    def test_fewer_than_three_baseline_days_says_nothing(self):
        two = {"2026-12-02": 10.0, "2026-12-01": 10.0}
        assert _decide(two, told="old") == (None, "old")
        assert _decide({**PRIOR, "2026-11-30": 0.0}) == (None, "")

    def test_under_the_floor_says_nothing(self):
        days = {"2026-12-02": 0.5, "2026-12-01": 0.5, "2026-11-30": 0.5, TODAY: 4.0}
        assert plan_credit_alerts.decide_spike(days, TODAY, 3.0, "") == (None, "")

    def test_below_the_factor_says_nothing_and_equal_tells(self):
        assert _decide(PRIOR, factor=4.1) == (None, "")
        assert _decide(PRIOR, factor=4.0)[0] is not None

    def test_only_the_seven_days_before_today_count(self):
        old = {"2026-11-25": 1000.0, "2026-11-24": 1000.0, "2026-11-23": 1000.0}
        assert _decide({**PRIOR, **old})[0] is not None
        recent = {f"2026-11-{d}": 20.0 for d in (27, 28, 29)}  # with PRIOR, six days averaging 15
        text, _ = _decide({**PRIOR, **recent}, factor=2.5)
        assert text is not None and "average of 15." in text

    @pytest.mark.parametrize("factor", [0, -1.0, float("nan")])
    def test_a_factor_that_is_not_positive_says_nothing(self, factor):
        assert _decide(PRIOR, factor=factor) == (None, "")

    def test_a_day_that_is_not_a_date_says_nothing(self):
        assert plan_credit_alerts.decide_spike(PRIOR, "today", 3.0, "") == (None, "")


class TestSetting:
    def test_default_is_zero_which_is_off(self):
        assert _build_telemetry_config({}).day_spike_factor == 0

    @pytest.mark.parametrize(
        "value", ["abc", None, True, [3], {"a": 3}, -2, float("nan"), float("inf")]
    )
    def test_a_value_that_is_not_a_positive_number_reads_as_zero(self, value):
        assert _build_telemetry_config({"day_spike_factor": value}).day_spike_factor == 0

    def test_a_positive_number_is_kept(self):
        assert _build_telemetry_config({"day_spike_factor": 2.5}).day_spike_factor == 2.5


@pytest.fixture
def _spike(tmp_path):
    """The record under ``tmp_path``; ``cfg(pcts, factor)`` patches the setting."""

    def _cfg(pcts, factor):
        cfg = SimpleNamespace(
            telemetry=SimpleNamespace(plan_alert_pcts=pcts, day_spike_factor=factor)
        )
        return patch.object(plan_credit_alerts.KiroCrewConfig, "load", return_value=cfg)

    with (
        patch.object(plan_credit_alerts, "config_dir", lambda: tmp_path),
        patch.object(plan_credit_alerts, "_today", lambda: TODAY),
    ):
        yield _cfg, tmp_path


def _daily():
    return patch.object(
        plan_credit_alerts, "daily_credits", MagicMock(return_value=PRIOR | {TODAY: 40.0})
    )


def _record(path):
    return json.loads((path / plan_credit_alerts.STATE_FILE).read_text(encoding="utf-8"))


def _usage(used):
    return {
        "credits_used": used,
        "credits_plan": 100.0,
        "resets": "2026-12-31",
        "email": "a@example.com",
    }


class TestEnabled:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pcts", "factor", "on"), [([], 3.0, True), ([], 0, False), ([50.0], 0, True)]
    )
    async def test_on_with_a_percentage_or_a_factor(self, _spike, pcts, factor, on):
        cfg, _ = _spike
        with cfg(pcts, factor):
            assert await plan_credit_alerts.enabled() is on


class TestNotify:
    @pytest.mark.asyncio
    async def test_a_spike_is_told_once_a_day(self, _spike):
        cfg, path = _spike
        bus = MagicMock()
        state = SimpleNamespace(notification_bus=bus)
        with cfg([], 3.0), _daily():
            await plan_credit_alerts.notify_if_crossed(state, {})
            await plan_credit_alerts.notify_if_crossed(state, {})
        bus.push.assert_called_once()
        payload = bus.push.call_args.args[0]
        assert payload.channel == "system.agent"
        assert payload.group_key == plan_credit_alerts.GROUP_KEY
        assert "4.0 times" in payload.body and _record(path)["spike_day"] == TODAY

    @pytest.mark.asyncio
    async def test_factor_zero_never_reads_the_daily_credits(self, _spike):
        cfg, path = _spike
        state = SimpleNamespace(notification_bus=MagicMock())
        with cfg([50.0], 0), _daily() as daily:
            await plan_credit_alerts.notify_if_crossed(state, _usage(60))
        daily.assert_not_called()
        assert "spike_day" not in _record(path)

    @pytest.mark.asyncio
    async def test_an_old_record_loads_and_both_paths_keep_each_others_entries(self, _spike):
        cfg, path = _spike
        old = {"accounts": {"k": {"account": "k", "period": "p", "told": [50.0]}}}
        (path / plan_credit_alerts.STATE_FILE).write_text(json.dumps(old), encoding="utf-8")
        bus = MagicMock()
        with cfg([50.0], 3.0), _daily():
            state = SimpleNamespace(notification_bus=bus)
            await plan_credit_alerts.notify_if_crossed(state, _usage(60))
        assert bus.push.call_count == 2
        stored = _record(path)
        assert stored["spike_day"] == TODAY and stored["accounts"]["k"] == old["accounts"]["k"]
        assert [e["told"] for k, e in stored["accounts"].items() if k != "k"] == [[50.0]]
        with cfg([50.0, 80.0], 3.0), _daily():  # a new percentage after the spike was told
            await plan_credit_alerts.notify_if_crossed(state, _usage(85))
        assert bus.push.call_count == 3 and _record(path)["spike_day"] == TODAY

    @pytest.mark.asyncio
    async def test_a_failing_daily_read_skips_only_the_spike_check(self, _spike):
        cfg, path = _spike
        bus = MagicMock()
        boom = patch.object(
            plan_credit_alerts, "daily_credits", MagicMock(side_effect=OSError("gone"))
        )
        with cfg([50.0], 3.0), boom:
            await plan_credit_alerts.notify_if_crossed(
                SimpleNamespace(notification_bus=bus), _usage(60)
            )
        bus.push.assert_called_once()
        assert "spike_day" not in _record(path)


_DST_NOW = 1_794_198_600.0  # 23:30 EST on 11-08; the clocks went back on 11-01 (25 hours)


class _DstTime:
    time = staticmethod(lambda: _DST_NOW)

    def __getattr__(self, name):
        return getattr(time, name)


class _DstDatetime(datetime):
    now = classmethod(lambda cls, tz=None: datetime.fromtimestamp(_DST_NOW, tz))


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="shifting the local zone needs tzset")
@pytest.mark.asyncio
async def test_the_first_baseline_day_still_counts_after_the_clocks_go_back(
    _spike, monkeypatch, tmp_path
):
    """The 00:15 EDT row on 11-01 counts; 8 x 24 hours back from now would start at 00:30."""
    cfg, _ = _spike
    shard_dir = tmp_path / "usage" / "tokens"
    shard_dir.mkdir(parents=True)
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shard_dir)
    monkeypatch.setattr(usage_mod, "time", _DstTime())
    monkeypatch.setattr(usage_mod, "datetime", _DstDatetime)
    bus = MagicMock()
    try:
        with monkeypatch.context() as mp:
            mp.setenv("TZ", "EST5EDT,M3.2.0,M11.1.0")
            time.tzset()
            for stamp, credits in (
                ("2026-11-01T04:15:00", 10.0),  # 00:15 EDT
                ("2026-11-02T17:00:00", 10.0),
                ("2026-11-03T17:00:00", 10.0),
                ("2026-11-08T17:00:00", 40.0),
            ):
                at = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
                row = {"_type": "tokens", "ts": at.isoformat(), "credits": credits}
                day = usage_mod._parse_row_day(row["ts"], None)
                (shard_dir / f"{day}.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
            with cfg([], 3.0), patch.object(plan_credit_alerts, "_today", lambda: "2026-11-08"):
                await plan_credit_alerts.notify_if_crossed(
                    SimpleNamespace(notification_bus=bus), {}
                )
    finally:
        time.tzset()
    bus.push.assert_called_once()
    assert bus.push.call_args.args[0].body == (
        "Today you have used 40 credits, 4.0 times your recent daily average of 10."
    )
