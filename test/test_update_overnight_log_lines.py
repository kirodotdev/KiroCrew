"""The overnight update's lines for a night it skips and for the zone it falls back to.

While a gateway runs its own night (Update overnight on, no desktop app hosting
it), a night whose window passed while the computer slept, and a wait that
follows the process's UTC offset because no zone loads, each leave one INFO line
in the gateway log at its default level (:mod:`kiro_crew.update_overnight`).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from kiro_crew import host_timezone, update_boot_apply, update_overnight

TOKYO = ZoneInfo("Asia/Tokyo")


def _ts(*args: int) -> float:
    return datetime(*args, tzinfo=TOKYO).timestamp()


@pytest.fixture
def default_gate(caplog):
    """The gateway log's default gate: ``kiro_crew`` at WARNING drops a plain INFO line."""
    caplog.set_level(logging.INFO)
    crew, own = logging.getLogger("kiro_crew"), update_overnight.logger
    saved = crew.level, own.level
    crew.setLevel(logging.WARNING)
    own.setLevel(logging.NOTSET)
    yield caplog
    crew.setLevel(saved[0])
    own.setLevel(saved[1])


@pytest.fixture
def clock(monkeypatch):
    """A wall clock the test sets; a sleep fails the test."""
    now = {"at": _ts(2026, 12, 9, 7, 0)}

    async def no_sleep(secs: float) -> None:
        raise AssertionError("this wait returns without sleeping")

    monkeypatch.setattr(update_overnight, "_wall", lambda: now["at"])
    monkeypatch.setattr(update_overnight, "_sleep", no_sleep)
    monkeypatch.setattr(update_overnight, "jitter_secs", lambda: 300.0)  # flake-ok: fixed, no wait
    monkeypatch.delenv(update_boot_apply.DESKTOP_HOSTED_ENV, raising=False)
    return now


def _lines(caplog, text: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


@pytest.mark.parametrize(
    "enabled, desktop, logged", [(True, False, True), (False, False, False), (True, True, False)]
)
def test_a_night_the_computer_slept_through_is_logged_where_this_gateway_runs_it(
    monkeypatch, default_gate, clock, enabled, desktop, logged
):
    monkeypatch.setattr(update_overnight, "overnight_zone", lambda: ("Asia/Tokyo", TOKYO))
    monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: enabled)
    if desktop:
        monkeypatch.setenv(update_boot_apply.DESKTOP_HOSTED_ENV, "1")
    anchor = _ts(2026, 12, 8, 23, 0)  # the wait began before midnight; the clock reads 07:00
    assert asyncio.run(update_overnight.sleep_until_next(600, anchor)) is None
    expected = (
        "Overnight update: the night of 2026-12-09 ended before the update could run "
        "(this computer may have been asleep, or its clock or time zone changed); "
        "the next night runs from 2026-12-10T00:05+09:00"
    )
    assert _lines(default_gate, "ended before the update could run") == (
        [expected] if logged else []
    )


def test_a_missed_night_names_the_night_still_open_as_the_next(monkeypatch, default_gate, clock):
    """Asleep from before one night to inside the next: the open night is the one named."""

    async def computer_sleeps(secs: float) -> None:
        clock["at"] = _ts(2026, 12, 10, 2, 0)  # inside the next night, past its 00:05 trigger

    monkeypatch.setattr(update_overnight, "overnight_zone", lambda: ("Asia/Tokyo", TOKYO))
    monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: True)
    monkeypatch.setattr(update_overnight, "_sleep", computer_sleeps)
    clock["at"] = anchor = _ts(2026, 12, 8, 23, 0)  # the wait begins before midnight
    assert asyncio.run(update_overnight.sleep_until_next(600, anchor)) is None
    assert _lines(default_gate, "ended before the update could run") == [
        "Overnight update: the night of 2026-12-09 ended before the update could run "
        "(this computer may have been asleep, or its clock or time zone changed); "
        "the next night runs from 2026-12-10T00:05+09:00"
    ]


@pytest.mark.parametrize(
    "host_zone, enabled, logged",
    [("", True, True), ("", False, False), ("Asia/Tokyo", True, False)],
)
def test_a_wait_that_follows_the_local_offset_says_so(
    monkeypatch, default_gate, clock, local_tz, host_zone, enabled, logged
):
    local_tz("Pacific/Kiritimati")  # UTC+14 all year, so the offset the line names is fixed
    monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: enabled)
    with (
        patch("kiro_crew.cron.published_config_timezone", return_value=""),
        patch("kiro_crew.host_timezone.published_host_timezone", return_value=host_zone),
    ):
        asyncio.run(update_overnight.sleep_until_next(0))
    expected = (
        "Overnight update: no usable time zone is configured or detected, so the night "
        "follows this computer's clock, now at UTC+14:00"
    )
    assert _lines(default_gate, "no usable time zone") == ([expected] if logged else [])


def test_a_wait_reads_the_host_zone_before_it_falls_back(monkeypatch, default_gate, clock):
    """At boot the published host zone is empty until the first read; the wait reads it first."""
    published = {"zone": ""}

    async def fresh_read() -> str:
        published["zone"] = "Asia/Tokyo"
        return published["zone"]

    monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: True)
    monkeypatch.setattr(host_timezone, "ensure_host_timezone", fresh_read)
    with (
        patch("kiro_crew.cron.published_config_timezone", return_value=""),
        patch(
            "kiro_crew.host_timezone.published_host_timezone",
            side_effect=lambda: published["zone"],
        ),
    ):
        asyncio.run(update_overnight.sleep_until_next(0))
    assert published["zone"] == "Asia/Tokyo"
    assert _lines(default_gate, "no usable time zone") == []
