"""``search_chat_history``'s ``after`` / ``before`` days are days in the person's zone.

The agent is told "today" in the configured zone (the ``[CURRENT DATE]`` line), so
``after=<today>`` has to start at that zone's midnight. A day cut at UTC midnight
drops the first hours of a day east of UTC and keeps the last hours of the day before
it west of UTC. The zones below cross a daylight-saving change on both sides, a
half-hour zone and a zone with none.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest

from kiro_crew import host_timezone, mcp_core
from kiro_crew.history import ConversationLog


def _utc(*parts: int) -> float:
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def zone(monkeypatch):
    """``zone(config, host)``: the configured zone and the zone of the machine.

    The suite's ``_undetected_host_timezone`` guard freezes the host zone back to
    undetected before each test.
    """

    def _set(config: str, host: str = "UTC") -> None:
        monkeypatch.setattr("kiro_crew.cron.published_config_timezone", lambda: config)
        host_timezone.freeze_host_timezone(host)
        host_timezone.reset_host_timezone()

    return _set


@pytest.mark.parametrize(
    ("config", "day", "midnight_utc"),
    [
        # Melbourne: 03:00 AEDT becomes 02:00 AEST on 5 Apr, 02:00 AEST becomes 03:00 AEDT on 4 Oct.
        ("Australia/Melbourne", "2026-04-04", (2026, 4, 3, 13)),
        ("Australia/Melbourne", "2026-04-05", (2026, 4, 4, 13)),
        ("Australia/Melbourne", "2026-04-06", (2026, 4, 5, 14)),
        ("Australia/Melbourne", "2026-10-04", (2026, 10, 3, 14)),
        ("Australia/Melbourne", "2026-10-05", (2026, 10, 4, 13)),
        ("Australia/Melbourne", "2026-12-06", (2026, 12, 5, 13)),
        # New York: 02:00 becomes 03:00 on 8 Mar, 02:00 becomes 01:00 on 1 Nov.
        ("America/New_York", "2026-03-08", (2026, 3, 8, 5)),
        ("America/New_York", "2026-03-09", (2026, 3, 9, 4)),
        ("America/New_York", "2026-11-01", (2026, 11, 1, 4)),
        ("America/New_York", "2026-11-02", (2026, 11, 2, 5)),
        # No daylight saving, whole and half hour offsets.
        ("Asia/Tokyo", "2026-12-06", (2026, 12, 5, 15)),
        ("Asia/Kolkata", "2026-12-06", (2026, 12, 5, 18, 30)),
        # Lord Howe moves by half an hour: +11:00 until 5 Apr 2026, +10:30 after.
        ("Australia/Lord_Howe", "2026-04-04", (2026, 4, 3, 13)),
        ("Australia/Lord_Howe", "2026-04-06", (2026, 4, 5, 13, 30)),
        # The far ends: +14:00, and -03:30 in Newfoundland's winter.
        ("Pacific/Kiritimati", "2026-12-06", (2026, 12, 5, 10)),
        ("America/St_Johns", "2026-12-06", (2026, 12, 6, 3, 30)),
        # Control: UTC is unchanged.
        ("UTC", "2026-12-06", (2026, 12, 6, 0)),
    ],
)
def test_a_day_starts_at_the_configured_zones_midnight(zone, config, day, midnight_utc) -> None:
    zone(config)
    assert mcp_core._parse_iso_date_epoch(day) == _utc(*midnight_utc)


def test_an_unset_zone_follows_the_host(zone) -> None:
    zone("", host="Australia/Melbourne")
    assert mcp_core._parse_iso_date_epoch("2026-12-06") == _utc(2026, 12, 5, 13)


def test_a_zone_that_cannot_be_read_is_utc(zone) -> None:
    zone("", host="")
    assert mcp_core._parse_iso_date_epoch("2026-12-06") == _utc(2026, 12, 6, 0)


def _seed(home, key: str, modified: float) -> None:
    sessions = home / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    ConversationLog(base_dir=sessions).append(key, "user", "the redis timeout setting")
    path = next(sessions.glob(f"{key}*.jsonl"))
    os.utime(path, (modified, modified))


def test_the_morning_of_today_is_found_by_after_today(tmp_path, monkeypatch, zone) -> None:
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    zone("Australia/Melbourne")
    # 08:00 AEDT on Sunday 6 Dec 2026, which is 21:00 on Saturday 5 Dec in UTC.
    _seed(tmp_path, "dashboard_chat-morning", _utc(2026, 12, 5, 21))
    out = mcp_core._call_tool_inner(
        "search_chat_history", {"query": "redis", "after": "2026-12-06"}
    )
    assert "dashboard_chat-morning" in out


def test_before_today_leaves_out_the_morning_of_today(tmp_path, monkeypatch, zone) -> None:
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    zone("Australia/Melbourne")
    _seed(tmp_path, "dashboard_chat-morning", _utc(2026, 12, 5, 21))
    _seed(tmp_path, "dashboard_chat-last-night", _utc(2026, 12, 5, 11))
    out = mcp_core._call_tool_inner(
        "search_chat_history", {"query": "redis", "before": "2026-12-06"}
    )
    assert "dashboard_chat-last-night" in out
    assert "dashboard_chat-morning" not in out
