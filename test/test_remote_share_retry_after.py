"""``Retry-After`` on a shared remote session: both RFC 9110 forms set the hold.

A server may send ``Retry-After`` as delta-seconds or as an HTTP-date. A date is
measured from the response's own ``Date``, so the gateway's clock does not change
the wait; with no ``Date`` the local clock is the reference."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import format_datetime

import pytest

from kiro_crew.mcp_gateway import remote_share

SENT = 1_800_000_000.0  # the server's Date on the 429


def _date(at: float) -> str:
    return format_datetime(datetime.fromtimestamp(at, timezone.utc), usegmt=True)


def test_an_http_date_retry_after_counts_from_the_servers_own_date():
    date = _date(SENT)
    assert remote_share._retry_after_secs(_date(SENT + 120), date) == 120
    assert remote_share._retry_after_secs(_date(SENT - 30), date) == 0, "a past date: no wait"
    assert remote_share._retry_after_secs("Mon, 99 Foo 2025 07:28:00 GMT", date) == 0
    assert remote_share._retry_after_secs("60", date) == 60
    naive = _date(SENT + 90).replace("GMT", "-0000")  # a UTC time with no zone named
    assert remote_share._retry_after_secs(naive, date) == 90


@pytest.mark.parametrize("date", [None, "junk"])
def test_without_a_date_header_the_local_clock_is_the_reference(date):
    """Bounded by the clock read before and after the call, so a pause cannot fail it."""
    until = int(time.time()) + 600  # an HTTP-date has whole seconds
    before = time.time()
    secs = remote_share._retry_after_secs(_date(until), date)
    after = time.time()
    assert until - after <= secs <= until - before


def test_an_http_date_retry_after_holds_sends_until_that_date(monkeypatch):
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", None, None)
    share._clock = lambda: 1000.0
    share._limited(_date(SENT + 300), _date(SENT))
    assert share._not_before - 1000.0 == 300
