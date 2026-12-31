"""``Retry-After`` on a shared remote session: both RFC 9110 forms set the hold.

A server may send ``Retry-After`` as delta-seconds or as an HTTP-date. A date in
the future must hold sends until that moment, like the same number of seconds."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import format_datetime

from kiro_crew.mcp_gateway import remote_share

NOW = 1_800_000_000.0  # the wall clock the tests pin


def _date(offset_secs: float) -> str:
    return format_datetime(datetime.fromtimestamp(NOW + offset_secs, timezone.utc), usegmt=True)


def test_an_http_date_retry_after_counts_as_the_seconds_until_it(monkeypatch):
    monkeypatch.setattr(remote_share.time, "time", lambda: NOW)
    assert remote_share._retry_after_secs(_date(120)) == 120
    assert remote_share._retry_after_secs(_date(-30)) == 0, "a date already past is no wait"
    assert remote_share._retry_after_secs("Mon, 99 Foo 2025 07:28:00 GMT") == 0
    assert remote_share._retry_after_secs("60") == 60
    naive = _date(90).replace("GMT", "-0000")  # a UTC time with no zone named
    assert remote_share._retry_after_secs(naive) == 90


def test_an_http_date_retry_after_holds_sends_until_that_date(monkeypatch):
    monkeypatch.setattr(remote_share.time, "time", lambda: NOW)
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", None, None)
    share._clock = lambda: 1000.0
    share._limited(_date(300))
    assert share._not_before - 1000.0 == 300
