"""A hostile ``Retry-After`` / ``X-RateLimit-Reset`` value never escapes as a ValueError."""

from __future__ import annotations

import email.message
import urllib.error

import pytest

from kiro_crew.skill_providers._http import FetchError, _http_failure


def _error(**headers: str) -> urllib.error.HTTPError:
    msg = email.message.Message()
    for name, value in headers.items():
        msg[name.replace("_", "-")] = value
    return urllib.error.HTTPError("https://x.example/", 429, "Too Many", msg, None)


@pytest.mark.parametrize("value", ["\u00b2", "9" * 5000])
@pytest.mark.parametrize("header", ["Retry_After", "X_RateLimit_Reset"])
def test_non_ascii_or_huge_digits_drop_the_reset_time(header, value):
    failure = _http_failure(_error(**{header: value}))
    assert isinstance(failure, FetchError)
    assert failure.rate_limited is True
    assert failure.reset_at is None
