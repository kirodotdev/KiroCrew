"""An answer Slack refuses with a 429 reaches the reader once, with no error behind it.

Slack limits ``chat.startStream`` and ``chat.postMessage`` apart, so both can refuse in
the same moment: the reply then has neither a stream nor a placeholder, and its one
direct post is refused too. These drive a whole turn on both Slack paths, and a
scheduled result, against a client that answers 429 a set number of times.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_handler_helpers import FakeProvider
from slack_sdk.errors import SlackApiError
from slack_transport_dispatch_helpers import RecordingSlackClient, ScriptedProvider
from test_cron_slack_delivery import _make_gateway, _make_job, _run_callback
from test_slack_handler_turn_outcomes import _TrackNativeSessions
from test_slack_transport_dispatch_turn_outcomes import (
    _answer_events,
    _run_verdict_turn,
    _VerdictSessions,
)

from conftest import MockSlackClient
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import no_stream_reply, retry
from kiro_crew.slack.handler import handle_message

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

ANSWER = "the answer is 42"


def _rate_limited(retry_after: str = "2") -> SlackApiError:
    resp = MagicMock()
    resp.status_code = 429
    resp.headers = {"Retry-After": retry_after}
    return SlackApiError(message="ratelimited", response=resp)


@pytest.fixture
def waits(monkeypatch):
    """The ``Retry-After`` seconds each wait asked for; no clock is read."""
    asked: list[float] = []

    async def _wait(exc: BaseException) -> float:
        asked.append(retry._retry_after_secs(exc) or 0.0)
        return asked[-1]

    monkeypatch.setattr(no_stream_reply, "_wait_retry_after", _wait)
    return asked


class _LimitedSlack(RecordingSlackClient):
    """Refuses every stream, and the first *refusals* posts with a 429."""

    def __init__(self, refusals: int, *, streams: bool = False) -> None:
        super().__init__()
        self.stream_disabled = not streams
        self.refusals = refusals
        self.landed: list[str] = []

    def _post(self, text: str) -> None:
        if self.refusals > 0:
            self.refusals -= 1
            raise _rate_limited()
        self.landed.append(text)

    async def post_message(self, channel, text, thread_ts=None) -> str:
        self._post(text)
        return await super().post_message(channel, text, thread_ts)

    async def post_blocks(self, channel, blocks, text, thread_ts=None) -> str:
        self._post(text)
        return await super().post_blocks(channel, blocks, text, thread_ts)


@pytest.mark.parametrize("refusals", [2, 3, 6])
def test_an_answer_refused_with_its_stream_and_placeholder_lands_once(monkeypatch, waits, refusals):
    slack = _LimitedSlack(refusals)
    sessions = _VerdictSessions(ScriptedProvider(_answer_events(ANSWER)))

    _run_verdict_turn(monkeypatch, slack, sessions)

    assert [t for t in slack.landed if ANSWER in t] == [ANSWER]
    assert not any("Something went wrong" in t for t in slack.landed)
    assert sessions.calls == {"success": 1, "failure": 0}
    # The placeholder was the first refusal; each later one is waited out.
    assert waits == [2.0] * (refusals - 1)


def test_the_choices_of_an_answer_wait_out_a_429(monkeypatch, waits):
    slack = _LimitedSlack(3, streams=True)
    sessions = _VerdictSessions(ScriptedProvider(_answer_events(f"{ANSWER} [OPTIONS: a | b]")))

    _run_verdict_turn(monkeypatch, slack, sessions)

    blocks = [kw for name, kw in slack.transcript if name == "post_blocks"]
    assert len(blocks) == 1, "the buttons are posted, not their plain-text stand-in"
    assert not any("Something went wrong" in t or "*Options:*" in t for t in slack.landed)
    assert sessions.calls == {"success": 1, "failure": 0}


def test_an_answer_refused_past_the_patience_fails_the_turn(monkeypatch, waits):
    slack = _LimitedSlack(10_000)
    sessions = _VerdictSessions(ScriptedProvider(_answer_events(ANSWER)))

    _run_verdict_turn(monkeypatch, slack, sessions)

    assert slack.landed == []
    assert sessions.calls == {"success": 0, "failure": 1}
    # The answer's waits, then the error text's one.
    assert sum(waits) == retry.ANSWER_PATIENCE_SECS + 2.0


def test_the_native_turn_waits_out_a_429_on_its_direct_answer(waits):
    class _Slack(MockSlackClient):
        refusals = 3

        async def post_message(self, channel, text, thread_ts=None):
            if self.refusals > 0:
                self.refusals -= 1
                raise _rate_limited()
            return await super().post_message(channel, text, thread_ts)

    slack = _Slack()
    sessions = _TrackNativeSessions(FakeProvider([LLMEvent(kind="text_chunk", text=ANSWER)]))

    asyncio.run(handle_message(slack, sessions, "C1", "q?", None, "msg1", "U1"))

    posted = [kw["text"] for name, kw in slack.actions if name == "post"]
    assert [t for t in posted if ANSWER in t] == [ANSWER]
    assert not any("Something went wrong" in t for t in posted)
    assert sessions.calls == {"success": 1, "failure": 0}


def test_a_scheduled_result_waits_out_a_429(waits):
    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(side_effect=[_rate_limited(), _rate_limited(), "ts-1"])
    gw.sessions.set_thread = AsyncMock()
    gw.sessions.set_channel = AsyncMock()
    job = _make_job()

    _run_callback(gw, job)

    assert gw.slack.post_blocks.await_count == 3
    assert waits == [2.0, 2.0]
    assert job.last_posted_hash, "a delivered result is on record"
    notes = [c.args[2] for c in gw.dashboard_state.notify.call_args_list]
    assert not any("Slack delivery failed" in n for n in notes)


@pytest.mark.asyncio
async def test_a_post_that_may_have_landed_is_never_sent_again(waits):
    post = AsyncMock(side_effect=TimeoutError())

    with pytest.raises(TimeoutError):
        await retry.post_answer(post)

    assert post.await_count == 1 and waits == []


@pytest.mark.asyncio
async def test_a_retry_after_of_zero_still_ends(waits):
    post = AsyncMock(side_effect=_rate_limited("0"))

    with pytest.raises(SlackApiError):
        await retry.post_answer(post)

    assert post.await_count == retry.ANSWER_PATIENCE_SECS + 1
