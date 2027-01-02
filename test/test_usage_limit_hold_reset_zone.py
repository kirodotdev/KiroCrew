"""A held cron job's tab row and bell name the reset in the job's own zone.

``usage_limit_cron_hold.hold_for_usage_limit`` writes "Usage limit reached. The next
run starts after <time>." into the job's tab and rings "Scheduled jobs run again
after <time>." The spec reads every time a job shows in the job's own zone, not the
server's (``learn-cron-dashboard.md``, "Per-Job Timezone"). The run's own tab header
does that already (``CronJob._render_run_stamp``), and so does the job's schedule label.
A job that follows the host (``local``, the default) reads the host's clock.

The job's zones are test-owned fixed offsets the scheduler's ``ZoneInfo`` lookup
returns, so the test needs no tz database. One is chosen at run time so that it
differs from this host's offset at the reset, so on any host, Windows included, a
host-clock rendering prints another hour.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from usage_limit_fakes import kas_402_error

from kiro_crew import cron, usage_limit_pause
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.cron_service import schedule
from kiro_crew.usage_limit_cron_hold import hold_for_usage_limit

FIVE_HOUR_WITH_RESET = "Your 5-hour limit is reached. It resets in 2 hours."
_FMT = "%Y-%m-%d %H:%M %Z"
# Test-owned zones, 25 hours apart, so at least one differs from any host's offset.
_ZONES: dict[str, tzinfo] = {
    "Test/Plus14": timezone(timedelta(hours=14), "+14"),
    "Test/Minus11": timezone(timedelta(hours=-11), "-11"),
}


def _limit() -> AcpError:
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(kas_402_error(FIVE_HOUR_WITH_RESET), backend="kas")
    return excinfo.value


def _use_test_zones(monkeypatch) -> None:
    """Make the scheduler's ``ZoneInfo`` lookup answer the test zones."""
    real = schedule.ZoneInfo
    monkeypatch.setattr(schedule, "ZoneInfo", lambda key: _ZONES.get(key) or real(key))


def _other_zone(reset_at: float) -> str:
    """A test zone whose clock at *reset_at* differs from this host's."""
    host = datetime.fromtimestamp(reset_at).astimezone().utcoffset()
    for name, zone in _ZONES.items():
        if datetime.fromtimestamp(reset_at, zone).utcoffset() != host:
            return name
    raise AssertionError("unreachable: the two zones are 25 hours apart")


def _held(job: CronJob, exc: AcpError) -> tuple[str, str]:
    """Hold *job* through the real path; the tab row and the bell's body it wrote."""
    usage_limit_pause.reset_state()
    state = MagicMock()
    with patch("kiro_crew.dashboard.cron_run_ending.inject_cron_run_ending_to_dashboard") as tab:
        assert hold_for_usage_limit(job, exc, state) == exc.usage_limit_reset_at
    usage_limit_pause.reset_state()
    assert tab.call_count == 1 and state.notify.call_count == 1
    return tab.call_args.args[2], state.notify.call_args.args[2]


def _job(**kwargs: Any) -> CronJob:
    return CronJob(
        id="w",
        name="pr-watch",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr="0 * * * *"),
        **kwargs,
    )


def test_a_job_with_its_own_zone_reads_the_reset_in_that_zone(monkeypatch):
    _use_test_zones(monkeypatch)
    exc = _limit()
    zone = _other_zone(exc.usage_limit_reset_at)
    want = datetime.fromtimestamp(exc.usage_limit_reset_at, _ZONES[zone]).strftime(_FMT)
    row, bell = _held(_job(timezone=zone), exc)
    assert row == f"Usage limit reached. The next run starts after {want}."
    assert f"Scheduled jobs run again after {want}." in bell


def test_a_job_on_the_configured_zone_reads_the_reset_in_it(monkeypatch):
    _use_test_zones(monkeypatch)
    exc = _limit()
    zone = _other_zone(exc.usage_limit_reset_at)
    monkeypatch.setattr(cron, "published_config_timezone", lambda: zone)
    want = datetime.fromtimestamp(exc.usage_limit_reset_at, _ZONES[zone]).strftime(_FMT)
    row, bell = _held(_job(), exc)  # no zone of its own: the configured one
    assert row == f"Usage limit reached. The next run starts after {want}."
    assert f"Scheduled jobs run again after {want}." in bell


@pytest.mark.parametrize("own", ["local", ""])
def test_a_job_that_follows_the_host_reads_the_host_clock_as_before(monkeypatch, own):
    exc = _limit()
    monkeypatch.setattr(cron, "published_config_timezone", lambda: "")
    want = datetime.fromtimestamp(exc.usage_limit_reset_at).astimezone().strftime(_FMT)
    row, bell = _held(_job(timezone=own), exc)
    assert row == f"Usage limit reached. The next run starts after {want}."
    assert f"Scheduled jobs run again after {want}." in bell
