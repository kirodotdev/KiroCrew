"""A clock time, URL scheme or port in a closing promise is not a lead-in colon.

The deferred follow-up and work-in-progress detectors skip a claim followed by
"colon + content" in the same sentence ("I'll give you a summary: the build
passed"): the colon introduced what was promised. They tested ``:\\s*\\S``, which
also matches the colon in "15:00", "http://" and "localhost:8080", so "I'll check
back at 15:00." reads as a delivered summary and the turn ends with a promise
nothing will keep and no notice. Each runner case counts the notices for one turn.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_deferred_followup_notice import TestRunnerNotice as _RunnerHarness

from kiro_crew.dashboard import chat_utils

#: Closing promises that name a time, a URL or a port, as replies do.
TIMED_PROMISES = (
    "I'll check back at 15:00.",
    "I'll report back by 17:30 UTC once the nightly run finishes.",
    "I'll report back when http://localhost:8080/health turns green.",
    "I'll report back when http://[::1]:8080/health turns green.",
    "The canary is rolling out. I'll post an update around 9:45.",
)

#: Closing progress claims that name a time or a port.
TIMED_PROGRESS = (
    "I'm still checking the logs since 10:30",
    "I'm still running the load test against localhost:8080",
)

#: Real lead-ins: the colon introduces content delivered in the same reply.
LEAD_INS = (
    "I'll give you a summary: the build passed and all twelve tests passed.",
    "I'll report back: CI is green on the new head.",
    "I'll give you the **summary:** the build passed.",
)

_PROGRESS_NOTICE_HEAD = "ℹ️ This turn ended after the model said work was still in progress."


@pytest.mark.parametrize("text", TIMED_PROMISES)
def test_a_clock_time_or_url_keeps_the_promise(text: str) -> None:
    assert chat_utils.has_deferred_followup_promise(text)


@pytest.mark.parametrize("text", TIMED_PROGRESS)
def test_a_clock_time_or_port_keeps_the_progress_claim(text: str) -> None:
    assert chat_utils.has_unfinished_progress_claim(text)


@pytest.mark.parametrize("text", LEAD_INS)
def test_a_real_lead_in_still_delivers_the_promise(text: str) -> None:
    assert not chat_utils.has_deferred_followup_promise(text)


#: Not a closing promise to keep: a lead-in whose content starts with a number,
#: a lead-in to a time, and plain statements that name a time or a URL.
NOT_PROMISES = (
    "I'll give you the summary: 3 tests failed and 9 passed.",
    "I'll send you the status: 15:00 run passed, 16:00 run passed.",
    "The standup moved to 15:00.",
    "The health check at http://localhost:8080/health is green.",
    "I checked the logs at 10:30 and they are clean.",
)


@pytest.mark.parametrize("text", NOT_PROMISES)
def test_a_time_or_url_alone_does_not_make_a_promise(text: str) -> None:
    assert not chat_utils.has_deferred_followup_promise(text)
    assert not chat_utils.has_unfinished_progress_claim(text)


def test_a_progress_lead_in_still_delivers_the_claim() -> None:
    assert not chat_utils.has_unfinished_progress_claim("I'm still checking: the logs look clean")


class TestRunnerCountsNotices:
    """One turn through the runner (the deferred follow-up suite's harness): count
    the notices it appends."""

    _harness = _RunnerHarness()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", TIMED_PROMISES)
    async def test_unbacked_timed_promise_gets_one_notice(self, tmp_path: Path, text: str) -> None:
        slot = await self._harness._run(tmp_path, text, "shell")
        notices = self._harness._notices(slot)
        assert notices.count(chat_utils.DEFERRED_FOLLOWUP_NOTICE) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", TIMED_PROGRESS)
    async def test_timed_progress_claim_gets_one_notice(self, tmp_path: Path, text: str) -> None:
        slot = await self._harness._run(tmp_path, text, "shell")
        notices = [n for n in self._harness._notices(slot) if n.startswith(_PROGRESS_NOTICE_HEAD)]
        assert len(notices) == 1
