"""A cron job's next run steps over a skipped date whole.

``compute_next_run_ts`` advances a cron schedule past its ``skip_dates``. Read slot by
slot, that advance costs every slot of every skipped date: 1,440 a date for a job that
runs each minute. The shipped walk goes on from a skipped date's last second instead, so
it reads one slot a skipped date.

These tests hold it to the slot-by-slot walk's answer on every generated case, so the
cheaper walk is never a different run. The cases start on the eve of a clock change, in
zones whose clocks change at 02:00, at midnight, into midnight and by half an hour, and
in two zones with no clock change. The slot-by-slot walk only ever sees the short runs of
skipped dates built here.
"""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from croniter import croniter

import kiro_crew.cron as cron
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.cron_service import schedule

_ZONES = (
    "UTC",
    "America/New_York",
    "Europe/Berlin",
    "Australia/Lord_Howe",
    "Africa/Cairo",
    "America/Havana",
    "America/Nuuk",
    "Asia/Kolkata",
)
#: Local dates whose next date one of the zones above changes its clock on.
_EVES = (
    date(2026, 3, 7),
    date(2026, 3, 28),
    date(2026, 4, 4),
    date(2026, 4, 23),
    date(2026, 10, 3),
    date(2026, 10, 24),
    date(2026, 10, 29),
    date(2026, 10, 31),
)
#: The eves a job that runs each minute is walked from: its slot-by-slot walk is the long one.
_MINUTE_EVES = (_EVES[0], _EVES[3], _EVES[6], _EVES[7])
#: Which dates are skipped, as days after the eve.
_RUNS = ((0,), (1,), (0, 1), (0, 1, 2))
_EVERY_MINUTE = "* * * * *"
_COARSER = (
    "*/7 * * * *",
    "30 2 * * *",
    "0 0 * * *",
    "15 9 * * 1-5",
    "45 22,23 * * *",
    "*/30 * * * 6",
)


def _job(expr: str, zone: str, skips: list[str]) -> CronJob:
    return CronJob(
        id="j",
        name="n",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr=expr),
        timezone=zone,
        skip_dates=skips,
        created_ts=0.0,
        last_run_ts=None,
    )


def _late_on(eve: date, zone: str) -> float:
    """22:17:40 on *eve* in *zone*, as an epoch."""
    return datetime(eve.year, eve.month, eve.day, 22, 17, 40, tzinfo=ZoneInfo(zone)).timestamp()


def _skipped(eve: date, run: tuple[int, ...]) -> list[str]:
    return [(eve + timedelta(days=days)).isoformat() for days in run]


def _slot_by_slot(expr: str, zone: str, now: float, skips: list[str]) -> float:
    """The next run found by reading every slot: the walk the day step replaces."""
    tz = ZoneInfo(zone)
    walk = croniter(expr, datetime.fromtimestamp(now, tz).replace(tzinfo=None))
    while True:
        slot = schedule._next_wall_clock_ts(walk, tz, now)
        if datetime.fromtimestamp(slot, tz).strftime("%Y-%m-%d") not in skips:
            return slot


def _cases() -> list[tuple[str, str, date, tuple[int, ...]]]:
    cases = list(itertools.product(_COARSER, _ZONES, _EVES, _RUNS))
    cases += itertools.product((_EVERY_MINUTE,), _ZONES, _MINUTE_EVES, _RUNS[:3])
    return cases


def test_the_day_step_names_the_run_a_slot_by_slot_walk_names() -> None:
    different = []
    cases = _cases()
    for expr, zone, eve, run in cases:
        now, skips = _late_on(eve, zone), _skipped(eve, run)
        shipped = cron.compute_next_run_ts(_job(expr, zone, skips), now)
        if shipped != _slot_by_slot(expr, zone, now, skips):
            different.append((expr, zone, eve.isoformat(), run, shipped))
    assert len(cases) == 1632
    assert different == []


def test_a_slot_the_clock_jumps_over_into_the_next_date_is_still_a_run() -> None:
    """In America/Nuuk the clock goes from 23:00 on 28 March 2026 to 00:00 on the 29th,
    so the 28th ends at 22:59:59 and its 23:45 slot falls at 00:45 on the 29th. With the
    28th skipped that slot is the next run: the walk does not step over it."""
    zone, eve = "America/Nuuk", _EVES[1]
    now = _late_on(eve, zone)

    shipped = cron.compute_next_run_ts(_job("45 22,23 * * *", zone, [eve.isoformat()]), now)

    assert shipped == datetime(2026, 3, 29, 0, 45, tzinfo=ZoneInfo(zone)).timestamp()


@pytest.mark.parametrize("expr", [_EVERY_MINUTE, "*/5 * * * *", "0 9 * * *"])
def test_a_skipped_date_costs_one_slot_whatever_the_granularity(
    monkeypatch: pytest.MonkeyPatch, expr: str
) -> None:
    eve, zone = _EVES[0], "America/New_York"
    now, skips = _late_on(eve, zone), _skipped(eve, tuple(range(30)))
    read = []
    real = schedule._next_wall_clock_ts

    def counting(walk: croniter, tz: ZoneInfo, base: float) -> float:
        read.append(1)
        return real(walk, tz, base)

    monkeypatch.setattr(schedule, "_next_wall_clock_ts", counting)
    shipped = cron.compute_next_run_ts(_job(expr, zone, skips), now)

    assert len(read) <= len(skips) + 1
    monkeypatch.setattr(schedule, "_next_wall_clock_ts", real)
    assert shipped == _slot_by_slot(expr, zone, now, skips)


def test_a_skipped_date_is_stepped_over_before_the_host_zone_repeat_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slot on a skipped date is no run whatever else holds for it, so the walk steps
    over the date without asking whether the slot repeats the last run in a new host
    zone. Here every slot of a skipped date would be such a repeat: each date still
    costs one slot, and only the slot that can run is asked."""
    eve, zone = _EVES[0], "UTC"
    now, skips = _late_on(eve, zone), _skipped(eve, (0, 1, 2))
    read, asked = [], []
    real = schedule._next_wall_clock_ts

    def counting(walk: croniter, tz: ZoneInfo, base: float) -> float:
        read.append(1)
        return real(walk, tz, base)

    def on_a_skipped_date(job: CronJob, slot: datetime) -> bool:
        asked.append(slot.date().isoformat())
        return asked[-1] in skips

    monkeypatch.setattr(schedule, "_next_wall_clock_ts", counting)
    monkeypatch.setattr(schedule, "_already_ran_by_wall_clock", on_a_skipped_date)
    shipped = cron.compute_next_run_ts(_job(_EVERY_MINUTE, zone, skips), now)

    first_open = eve + timedelta(days=3)
    assert shipped == datetime(2026, 3, 10, 0, 0, tzinfo=ZoneInfo(zone)).timestamp()
    assert len(read) == len(skips) + 1
    assert asked == [first_open.isoformat()]


def test_a_job_with_no_skipped_dates_is_not_held_to_the_horizon() -> None:
    """The horizon bounds the walk past skipped dates only: a schedule whose next slot
    lies years ahead keeps it when the job skips no date."""
    zone = "UTC"
    now = datetime(2028, 3, 1, 12, 0, tzinfo=ZoneInfo(zone)).timestamp()

    shipped = cron.compute_next_run_ts(_job("0 0 29 2 *", zone, []), now)

    assert shipped == datetime(2032, 2, 29, 0, 0, tzinfo=ZoneInfo(zone)).timestamp()


def test_the_iteration_ceiling_does_not_end_a_walk_of_a_few_skipped_dates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three skipped dates hold 4,320 slots of a job that runs each minute. With the
    ceiling set under that, the walk still names the first run after them: it reads
    four slots, not one a minute."""
    eve, zone = _EVES[0], "UTC"
    now, skips = _late_on(eve, zone), _skipped(eve, (0, 1, 2))
    monkeypatch.setattr(schedule, "_MAX_SKIP_DATE_LOOKAHEAD", 2000)

    shipped = cron.compute_next_run_ts(_job(_EVERY_MINUTE, zone, skips), now)

    assert shipped == datetime(2026, 3, 10, 0, 0, tzinfo=ZoneInfo(zone)).timestamp()


def test_skipped_dates_past_the_horizon_end_the_walk_at_the_horizon(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With every date to the horizon skipped there is no next run, and the walk says
    the horizon ended it: the ceiling, set under two dates of slots, is not reached."""
    eve, zone = _EVES[0], "UTC"
    dates_to_horizon = schedule._MAX_SKIP_DATE_HORIZON_SECS // (24 * 3600)
    now, skips = _late_on(eve, zone), _skipped(eve, tuple(range(dates_to_horizon + 2)))
    monkeypatch.setattr(schedule, "_MAX_SKIP_DATE_LOOKAHEAD", 2000)

    with caplog.at_level("WARNING", logger=schedule.logger.name):
        shipped = cron.compute_next_run_ts(_job(_EVERY_MINUTE, zone, skips), now)

    assert shipped is None
    said = [record.getMessage() for record in caplog.records]
    assert [line for line in said if "horizon" in line] == [
        "No valid next run within ~2y horizon for job j (all dates skipped)"
    ]
    assert not [line for line in said if "safety cap" in line]
