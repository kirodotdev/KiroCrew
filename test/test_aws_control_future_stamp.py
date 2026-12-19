import datetime as dt
from unittest import mock

from kiro_crew.apps.builtins.aws_control.backend import backup


def test_future_last_run_stamp_does_not_withhold_the_nightly_forever():
    now = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)
    future = (now + dt.timedelta(days=400)).isoformat()
    with mock.patch.object(backup, "last_runs", return_value={"snapshot": {"at": future}}):
        assert backup._a_day_since_last_run("123456789012", "snapshot", now) is True
