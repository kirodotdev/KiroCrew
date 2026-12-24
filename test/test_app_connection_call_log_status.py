"""The per-call gateway log names the HTTP status the vendor last answered.

A failed request is the case that matters: a vendor rate limit (429) or outage (503)
must read differently in the log from a call that got no HTTP answer at all.
"""

from __future__ import annotations

import logging
import re

import pytest
from test_app_connection_calls import FakeMcp, FakeSeams, _call, approved, mcp  # noqa: F401

from kiro_crew.apps import connection_calls as calls

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("approved")]


def _logged_status(caplog: pytest.LogCaptureFixture) -> str:
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == calls.logger.name and r.getMessage().startswith("connection call:")
    ]
    assert len(lines) == 1, lines
    found = re.search(r" status=(\S+) ", lines[0])
    assert found is not None, lines[0]
    return found.group(1)


@pytest.fixture
def log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger=calls.logger.name)
    return caplog


async def test_a_success_logs_the_answers_status(
    mcp: tuple[FakeMcp, FakeSeams], log: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    await _call()
    assert _logged_status(log) == "200"


@pytest.mark.parametrize(
    ("method", "status"),
    [
        ("tools/call", 503),
        ("tools/call", 429),
        ("tools/list", 500),
        ("initialize", 429),
        ("notifications/initialized", 500),
    ],
)
async def test_a_vendor_http_error_logs_its_status(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
    log: pytest.LogCaptureFixture,
    method: str,
    status: int,
) -> None:
    fake, _seams = mcp
    fake.status_for = {method: status}
    with pytest.raises(calls.ConnectionCallError):
        await _call()
    assert _logged_status(log) == str(status)


async def test_an_mcp_error_logs_the_http_status_it_came_with(
    mcp: tuple[FakeMcp, FakeSeams], log: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.error = {"code": -32000, "message": "failed"}
    with pytest.raises(calls.ConnectionCallError):
        await _call()
    assert _logged_status(log) == "200"


async def test_a_401_then_a_renewed_sign_in_that_works_logs_200(
    mcp: tuple[FakeMcp, FakeSeams], log: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.unauthorized = 1
    await _call()
    assert _logged_status(log) == "200"


async def test_a_renewed_sign_in_refused_again_logs_401(
    mcp: tuple[FakeMcp, FakeSeams], log: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.unauthorized = 2
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_sign_in_required"
    assert _logged_status(log) == "401"


async def test_a_request_with_no_answer_logs_no_status(
    mcp: tuple[FakeMcp, FakeSeams], log: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    # The earlier requests were answered 200; the dropped one is what the line names.
    fake, _seams = mcp
    fake.drop = "tools/call"
    with pytest.raises(calls.ConnectionCallError):
        await _call()
    assert _logged_status(log) == "-"
