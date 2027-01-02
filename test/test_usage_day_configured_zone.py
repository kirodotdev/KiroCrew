"""Usage days are days in the configured ``timezone``, not in the gateway process's zone.

The spike notice tells once per day and the Daily History, the spend chart and
``kirocrew usage`` key credits by day. With the process on UTC and the setting at
``America/New_York``, a day cut at the process's midnight splits one New York day
in two after 19:00, so the notice fires a second time. Shards already on disk keep
the names the process zone gave them, so a row can sit in the shard of the day
before or after its own day, up to two days off between ``+14:00`` and ``-11:00``.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from kiro_crew import cli_commands_usage, usage_rows
from kiro_crew.config import loader_snapshots
from kiro_crew.dashboard.handlers import (
    member_usage,
    plan_credit_alerts,
    usage,
    usage_history,
    usage_sessions,
    usage_spend,
    usage_store,
    usage_wrapped,
)
from kiro_crew.testing.clock import ManualClock


def _at(zone: ZoneInfo, *parts: int) -> float:
    return datetime(*parts, tzinfo=zone).timestamp()


@pytest.fixture
def new_york() -> ZoneInfo:
    """New York's zone, looked up when a test runs rather than when the module is collected."""
    return ZoneInfo("America/New_York")


@pytest.fixture
def configure(_floor_monkeypatch):
    """``configure(name)``: the ``timezone`` setting, as a config load publishes it."""

    def _set(name: str) -> None:
        _floor_monkeypatch.setattr(loader_snapshots, "_CONFIG_TIMEZONE", name)

    return _set


@pytest.fixture
def clock(_floor_monkeypatch):
    """``clock(epoch)``: one frozen clock on every module that reads the time on these paths."""

    def _start(epoch: float) -> ManualClock:
        manual = ManualClock(epoch)
        modules = (usage_rows, usage_store, usage_spend, usage_history, plan_credit_alerts)
        for module in (*modules, cli_commands_usage):
            kinds = {"time": hasattr(module, "time"), "datetime": hasattr(module, "datetime")}
            if any(kinds.values()):
                manual.install(_floor_monkeypatch, module, **kinds)
        return manual

    return _start


def _write(epoch: float, credits: float, slot: str = "chat-1-1") -> None:
    """One row, stamped and filed the way ``persist_token_record`` does at *epoch*."""
    now = datetime.fromtimestamp(epoch).astimezone()
    record = {
        "_type": "tokens",
        "ts": now.isoformat(),
        "slot": slot,
        "model": "m",
        "credits": credits,
    }
    usage._write_token_record(record, now)


def _seed_new_york_week(new_york: ZoneInfo) -> None:
    for day in range(11, 18):
        _write(_at(new_york, 2026, 12, day, 12), 10)
    _write(_at(new_york, 2026, 12, 18, 14), 40)


def test_the_spike_notice_fires_once_on_one_configured_day(
    local_tz, new_york, configure, clock
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    now = clock(_at(new_york, 2026, 12, 18, 14, 5))
    _seed_new_york_week(new_york)
    first = plan_credit_alerts._evaluate_spike(3.0)
    assert first is not None and "used 40 credits" in first

    _write(_at(new_york, 2026, 12, 18, 20), 50)
    now.advance(6 * 3600)
    assert plan_credit_alerts._evaluate_spike(3.0) is None
    days = usage_spend.daily_credits(9)
    assert days["2026-12-18"] == 90.0
    assert "2026-12-19" not in days


@pytest.mark.parametrize("setting", ["", "local"])
def test_with_no_zone_set_the_days_stay_the_process_zones(
    local_tz, new_york, configure, clock, setting
) -> None:
    local_tz("America/New_York")
    configure(setting)
    _seed_new_york_week(new_york)
    _write(_at(new_york, 2026, 12, 18, 20), 50)
    clock(_at(new_york, 2026, 12, 18, 20, 5))
    days = usage_spend.daily_credits(9)
    assert days["2026-12-18"] == 90.0 and "2026-12-19" not in days
    assert plan_credit_alerts._today() == "2026-12-18"


def test_the_cli_and_the_usage_tab_count_the_same_days(
    local_tz, new_york, configure, clock, capsys
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    _seed_new_york_week(new_york)
    _write(_at(new_york, 2026, 12, 18, 20), 50)
    clock(_at(new_york, 2026, 12, 18, 20, 5))
    cli_commands_usage._usage_report(
        argparse.Namespace(days=9, since=None, by=None, json=True, usage_view=None)
    )
    cli = {row["key"]: row["credits"] for row in json.loads(capsys.readouterr().out)["rows"]}
    tab = usage_spend.daily_credits(9)
    history = usage_history._parse_token_history()
    assert cli["2026-12-18"] == tab["2026-12-18"] == 90.0
    assert cli["2026-12-11"] == tab["2026-12-11"] == 10.0
    assert "2026-12-19" not in cli and "2026-12-19" not in tab
    assert [d["date"] for d in history["daily_history"]] == [f"2026-12-{d}" for d in range(11, 19)]


@pytest.mark.parametrize(
    ("process", "configured"),
    [("Pacific/Pago_Pago", "Pacific/Kiritimati"), ("Pacific/Kiritimati", "Pacific/Pago_Pago")],
)
def test_shards_named_in_the_old_zone_are_read_once_at_both_edges(
    local_tz, configure, clock, process, configured
) -> None:
    local_tz(process)
    zone = ZoneInfo(configured)
    # Written before the setting existed: each shard is named for the process's day,
    # up to two days off the configured day of the rows it holds.
    configure("")
    epochs = [_at(zone, 2026, 12, day, hour) for day in (10, 18) for hour in (0, 23)]
    for epoch in epochs:
        _write(epoch, 1)
    configure(configured)
    clock(_at(zone, 2026, 12, 18, 23, 30))

    days = usage_spend.daily_credits(9)
    assert days == {"2026-12-10": 2.0, "2026-12-18": 2.0}
    assert len(usage_spend.slot_turn_usage("chat-1-1", 9)) == 4
    # A fixed window reads the shards on both sides of its own days too.
    assert len(usage_spend.slot_turn_usage("chat-1-1", 1, until=_at(zone, 2026, 12, 11))) == 2
    assert len(usage_spend.slot_turn_usage("chat-1-1", 1, until=_at(zone, 2026, 12, 19))) == 2


@pytest.mark.parametrize(("day", "hour"), [(1, 23), (2, 0)])
def test_a_daylight_saving_day_keeps_its_own_rows(
    local_tz, new_york, configure, clock, day, hour
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    # New York's fall-back day is 25 hours long.
    _write(_at(new_york, 2026, 11, 1, 0, 30), 1)
    _write(_at(new_york, 2026, 11, day, hour, 30), 1)
    clock(_at(new_york, 2026, 11, 2, 12))
    days = usage_spend.daily_credits(3)
    assert days == ({"2026-11-01": 2.0} if day == 1 else {"2026-11-01": 1.0, "2026-11-02": 1.0})


def test_a_new_zone_setting_is_not_served_from_the_cached_days(
    local_tz, configure, clock, capsys
) -> None:
    local_tz("UTC")
    configure("")
    _write(_at(timezone.utc, 2026, 12, 18, 2), 5)
    clock(_at(timezone.utc, 2026, 12, 18, 12))
    args = argparse.Namespace(days=3, since=None, by=None, json=True, usage_view=None)
    cli_commands_usage._usage_report(args)
    before = {r["key"]: r["credits"] for r in json.loads(capsys.readouterr().out)["rows"]}
    assert before["2026-12-18"] == 5.0
    assert usage_history._parse_token_history()["daily_history"][0]["date"] == "2026-12-18"

    configure("America/New_York")
    cli_commands_usage._usage_report(args)
    after = {r["key"]: r["credits"] for r in json.loads(capsys.readouterr().out)["rows"]}
    assert after["2026-12-17"] == 5.0 and after["2026-12-18"] == 0.0
    assert usage_history._parse_token_history()["daily_history"][0]["date"] == "2026-12-17"


def test_wrapped_counts_a_row_filed_in_the_neighbouring_years_shard(
    local_tz, configure, clock
) -> None:
    local_tz("UTC")
    configure("")
    # 03:00 on New Year's Day in Tokyo, filed under the last UTC day of the old year.
    _write(_at(ZoneInfo("Asia/Tokyo"), 2026, 1, 1, 3), 7)
    configure("Asia/Tokyo")
    clock(_at(timezone.utc, 2026, 12, 18, 12))
    assert usage_wrapped.year_totals(2026)["turns"] == 1
    assert usage_wrapped.year_totals(2025)["turns"] == 0
    assert usage_wrapped._rows_totals(2026)["turns"] == 1


def test_a_row_filed_under_a_zone_since_unset_keeps_its_day(
    local_tz, new_york, configure, clock, capsys
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    # 20:00 in New York is the next UTC day, the first of the scan's window; the shard
    # carries the New York day before it.
    _write(_at(new_york, 2026, 11, 19, 20), 3)
    configure("local")
    clock(_at(timezone.utc, 2026, 12, 19, 12))
    days = usage_rows.WINDOW_DAYS
    args = argparse.Namespace(days=days, since=None, by=None, json=True, usage_view=None)
    cli_commands_usage._usage_report(args)
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert rows[0] == {
        "key": "2026-11-20",
        "credits": 3.0,
        "cost": None,
        "turns": 1,
        "tokens": None,
    }


def test_a_window_read_after_the_zone_is_unset_opens_the_old_zones_shards(
    local_tz, new_york, configure
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    # 20:00 in New York on the 17th is 01:00 UTC on the 18th, filed in the 17th's shard.
    _write(_at(new_york, 2026, 12, 17, 20), 3)
    configure("local")
    until = _at(timezone.utc, 2026, 12, 19)
    assert len(usage_spend.slot_turn_usage("chat-1-1", 1, until=until)) == 1


def test_a_zone_name_that_does_not_load_cuts_days_in_the_machines_zone(local_tz, configure) -> None:
    local_tz("Australia/Melbourne")
    configure("Australia/Melborne")
    # 23:30 UTC on the 17th is 10:30 on the 18th in Melbourne.
    moment = datetime(2026, 12, 17, 23, 30, tzinfo=timezone.utc)
    assert usage_store._shard_path_for(moment).name == "2026-12-18.jsonl"


def test_a_zone_name_that_does_not_load_is_looked_up_once(configure, monkeypatch) -> None:
    import zoneinfo

    lookups: list[str] = []

    def counted(name: str) -> ZoneInfo:
        lookups.append(name)
        return ZoneInfo(name)

    monkeypatch.setattr(zoneinfo, "ZoneInfo", counted)
    usage_rows._loaded_zone.cache_clear()
    configure("Europe/Nowhere")
    assert [usage_rows.usage_zone() for _ in range(3)] == [None, None, None]
    assert lookups == ["Europe/Nowhere"]


def test_a_row_the_cap_refuses_from_another_zones_shard_leaves_its_day_incomplete(
    local_tz, new_york, configure, clock, _floor_monkeypatch
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    # 20:00 in New York on the 23rd is 01:00 UTC on the 24th, filed in the 23rd's shard.
    _write(_at(new_york, 2026, 12, 23, 20), 1)
    configure("local")
    for hour in (3, 4):
        _write(_at(timezone.utc, 2026, 12, 24, hour), 1)
    clock(_at(timezone.utc, 2026, 12, 24, 12))
    _floor_monkeypatch.setattr(usage_rows, "MAX_ROWS", 2)
    scan = usage_rows._scan_rows(1, usage_store._shards_in_window)
    report = usage_rows.build_report(
        scan.rows, days=1, dropped=scan.dropped, complete_from=scan.complete_from
    )
    assert report["truncated"] is True


def test_an_unreadable_shard_from_another_zone_leaves_the_next_days_incomplete(
    local_tz, new_york, configure, clock, monkeypatch
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    # 20:00 in New York on the 23rd is 01:00 UTC on the 24th, filed in the 23rd's shard.
    _write(_at(new_york, 2026, 12, 23, 20), 1)
    configure("local")
    _write(_at(timezone.utc, 2026, 12, 22, 12), 1)
    for hour in (3, 4):
        _write(_at(timezone.utc, 2026, 12, 24, hour), 1)
    clock(_at(timezone.utc, 2026, 12, 24, 12))
    monkeypatch.setattr(usage_rows, "MAX_ROWS", 2)
    real_shard_rows = usage_rows._shard_rows

    def unreadable_23rd(path, budget, *rest):
        if path.stem == "2026-12-23":
            raise OSError("simulated unreadable shard")
        return real_shard_rows(path, budget, *rest)

    monkeypatch.setattr(usage_rows, "_shard_rows", unreadable_23rd)
    scan = usage_rows._scan_rows(3, usage_store._shards_in_window)
    assert scan.dropped == 1
    assert scan.complete_from is None


def test_the_bot_cards_today_starts_at_the_first_of_a_repeated_midnight(
    local_tz, configure
) -> None:
    local_tz("UTC")
    configure("Atlantic/Azores")
    azores = ZoneInfo("Atlantic/Azores")
    # The Azores clock goes back from 01:00 to 00:00 that night; this is the second 00:30.
    now = datetime(2026, 10, 25, 0, 30, tzinfo=azores, fold=1).timestamp()
    first_midnight = datetime(2026, 10, 25, tzinfo=azores, fold=0).timestamp()
    assert member_usage._period_start(1, now) == first_midnight


def test_a_kas_session_whose_only_row_is_past_the_window_counts_from_its_record(
    local_tz, configure, tmp_path, _floor_monkeypatch
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    cutoff = usage_sessions.time.time() - usage_store._SESSIONS_HISTORY_DAYS * 86400
    # A row a day before the window, in a shard the zone's margin opens.
    old = datetime.fromtimestamp(cutoff - 86400).astimezone()
    record = {"_type": "tokens", "ts": old.isoformat(), "slot": "chat-1-1", "credits": 1.0}
    record.update(harness="kas", acp_session_id="sess_a")
    usage._write_token_record(record, old)
    # The session's record, written inside the window.
    stamp = datetime.now(timezone.utc).isoformat()
    turn = [
        {"id": "u", "timestamp": stamp, "payload": {"type": "user", "content": "hi"}},
        {"id": "a", "timestamp": stamp, "payload": {"type": "assistant", "content": "ok"}},
    ]
    messages = tmp_path / "sessions" / "aaaa" / "sess_a" / "messages.jsonl"
    messages.parent.mkdir(parents=True)
    messages.write_text("".join(json.dumps(row) + "\n" for row in turn), encoding="utf-8")
    (tmp_path / "sessions" / "cli").mkdir()
    _floor_monkeypatch.setattr(usage, "_SESSIONS_DIR", tmp_path / "sessions" / "cli")
    assert usage._parse_sessions()["total_sessions"] == 1


def test_the_bot_cards_today_starts_at_the_configured_zones_midnight(
    local_tz, new_york, configure
) -> None:
    local_tz("UTC")
    configure("America/New_York")
    now = _at(new_york, 2026, 12, 18, 20)
    assert member_usage._period_start(1, now) == _at(new_york, 2026, 12, 18)
