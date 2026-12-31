"""The app hears that a routine that works in apps is due soon, which makes it load the panel.

The job store and its schedule are real; the clock that ``desktop_routine`` reads is a stand-in.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.cron import CronService
from kiro_crew.dashboard import desktop_routine as routine


@pytest.mark.parametrize(
    ("wait", "routine_", "enabled", "due"),
    [
        (routine.READY_SECS - 5, True, True, True),
        (routine.READY_SECS + 60, True, True, False),
        (routine.READY_SECS - 5, False, True, False),
        (routine.READY_SECS - 5, True, False, False),
    ],
)
def test_the_app_is_told_of_a_routine_that_is_due_soon(
    tmp_path, wait: float, routine_: bool, enabled: bool, due: bool
) -> None:
    crons = CronService(tmp_path)
    kwargs = {"at_ts": time.time() + wait, "works_in_apps": routine_, "enabled": enabled}
    crons.add_job("r", "Tidy up.", **kwargs)
    assert routine.due_soon(SimpleNamespace(crons=crons)) is due
    assert routine.due_soon(SimpleNamespace(crons=None)) is False


def test_the_app_is_told_of_the_last_seconds_before_a_day_that_the_routine_skips(
    tmp_path, monkeypatch
) -> None:
    crons = CronService(tmp_path)
    at = datetime(2030, 5, 1, 23, 59, 55, tzinfo=timezone.utc).timestamp()
    kwargs: dict[str, Any] = {"at_ts": at, "timezone": "UTC", "skip_dates": ["2030-05-02"]}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: at - 45))
    assert routine.due_soon(SimpleNamespace(crons=crons)) is True


def test_the_app_is_not_told_of_a_day_that_the_routine_skips(tmp_path) -> None:
    crons = CronService(tmp_path)
    at = datetime.now(timezone.utc) + timedelta(seconds=routine.READY_SECS - 5)
    kwargs: dict[str, Any] = {"at_ts": at.timestamp(), "timezone": "UTC", "works_in_apps": True}
    job = crons.add_job("r", "Tidy up.", **kwargs)
    assert routine.due_soon(SimpleNamespace(crons=crons)) is True
    crons.update_job(job.id, skip_dates=[at.strftime("%Y-%m-%d")])
    assert routine.due_soon(SimpleNamespace(crons=crons)) is False


@pytest.mark.parametrize(
    ("clock", "due"), [("09:00:00", False), ("20:00:10", True), ("23:55:00", True)]
)
def test_a_one_time_routine_on_a_skipped_day_is_due_at_midnight_only_when_it_still_runs_then(
    tmp_path, monkeypatch, clock: str, due: bool
) -> None:
    crons = CronService(tmp_path)
    at = datetime.fromisoformat(f"2030-05-01T{clock}+00:00").timestamp()
    kwargs: dict[str, Any] = {"at_ts": at, "timezone": "UTC", "skip_dates": ["2030-05-01"]}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    assert routine.WAIT_SECS == 4 * 3600
    late = datetime(2030, 5, 1, 23, 59, 20, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: late))
    assert routine.due_soon(SimpleNamespace(crons=crons)) is due


def test_a_yearly_routine_with_skipped_days_is_asked_about_without_a_warning(
    tmp_path, monkeypatch, caplog
) -> None:
    crons = CronService(tmp_path)
    skipped = ["2031-01-01", "2032-01-01"]
    kwargs: dict[str, Any] = {"cron_expr": "0 9 1 1 *", "timezone": "UTC", "skip_dates": skipped}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    now = datetime(2030, 5, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: now))
    caplog.clear()
    for _ in range(3):
        assert routine.due_soon(SimpleNamespace(crons=crons)) is False
    assert not [record for record in caplog.records if record.name == "kiro_crew.cron"]


@pytest.mark.parametrize(
    ("clock", "due"),
    [
        ("2026-03-08T01:58:30-05:00", False),
        ("2026-03-08T03:28:30-04:00", True),
        ("2026-03-09T02:27:30-04:00", False),
        ("2026-03-09T02:28:30-04:00", True),
    ],
)
def test_the_app_is_told_when_the_scheduler_will_run_it_also_as_the_clock_changes(
    tmp_path, monkeypatch, clock: str, due: bool
) -> None:
    # There is no 02:30 on the 8th: the scheduler runs it at 03:30, in the new time.
    crons = CronService(tmp_path)
    kwargs: dict[str, Any] = {"cron_expr": "30 2 * * *", "timezone": "America/Toronto"}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    at = datetime.fromisoformat(clock).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: at))
    assert routine.due_soon(SimpleNamespace(crons=crons)) is due
