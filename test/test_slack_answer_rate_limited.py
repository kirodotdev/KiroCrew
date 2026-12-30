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
from test_slack_kas_wake_turns import _KEY, _Provider, wake  # noqa: F401 - a fixture
from test_slack_transport_dispatch_turn_outcomes import (
    _answer_events,
    _run_verdict_turn,
    _VerdictSessions,
)

from conftest import MockSlackClient
from kiro_crew.agent_sdk.background_tasks import note_slack_binding
from kiro_crew.cron_service.claims import RUN_CLAIM, _RunClaim
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import no_stream_reply, retry
from kiro_crew.slack.handler import handle_message

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

ANSWER = "the answer is 42"

#: Where the fake clock of ``waits`` starts.
_CLOCK_START = 1000.0
#: On that clock: a run deadline that a 30 s wait would reach.
_NEAR_DEADLINE = _CLOCK_START + 35.0


def _rate_limited(retry_after: str = "2") -> SlackApiError:
    resp = MagicMock()
    resp.status_code = 429
    resp.headers = {"Retry-After": retry_after}
    return SlackApiError(message="ratelimited", response=resp)


@pytest.fixture
def waits(monkeypatch):
    """The seconds each wait slept, on a clock that only those waits move."""
    asked: list[float] = []
    real_sleep = asyncio.sleep

    class _Clock:
        @staticmethod
        def awake_now() -> float:
            return _CLOCK_START + sum(asked)

    class _Asyncio:
        @staticmethod
        async def sleep(secs: float) -> None:
            asked.append(secs)
            await real_sleep(0)

    monkeypatch.setattr(retry, "platform_compat", _Clock, raising=False)
    for module in (retry, no_stream_reply):
        monkeypatch.setattr(module, "asyncio", _Asyncio)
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

    assert waits == [1.0] * int(retry.ANSWER_PATIENCE_SECS), "never a retry with no pause"


@pytest.mark.asyncio
async def test_a_slow_refusal_counts_against_the_patience(waits):
    async def _post() -> str:
        waits.append(20.0)  # the request itself took this long
        raise _rate_limited("5")

    with pytest.raises(SlackApiError):
        await retry.post_answer(_post)

    assert waits.count(20.0) == 3, "60 s after the first send no new wait starts"


@pytest.fixture
def run_deadline():
    """Runs a call inside a cron run whose deadline is *left* seconds away."""

    async def _call(left: float, send: str, post):
        previous = RUN_CLAIM.get()
        deadline = _CLOCK_START + left
        claim = _RunClaim("scheduled", 0.0, deadline_awake=deadline)  # flake-ok: the fake clock
        RUN_CLAIM.set(("j1", claim))
        try:
            return await getattr(retry, send)(post)
        finally:
            RUN_CLAIM.set(previous)

    return _call


@pytest.mark.asyncio
@pytest.mark.parametrize("send", ["post_answer", "post_after_rate_limit"])
async def test_a_wait_never_reaches_the_deadline_of_its_cron_run(waits, run_deadline, send):
    post = AsyncMock(side_effect=[_rate_limited("30"), "ts-1"])

    with pytest.raises(SlackApiError):
        await run_deadline(35.0, send, post)

    assert post.await_count == 1 and waits == []


@pytest.mark.parametrize("refused", ["first part", "later part"])
def test_a_finished_cron_run_near_its_deadline_keeps_its_result(waits, refused):
    """No time left to wait: the run ends well with the delivery warning, not a timeout."""
    gw = _make_gateway()
    limited = _rate_limited("30")
    gw.slack.post_blocks = AsyncMock(side_effect=limited if refused == "first part" else ["ts-1"])
    gw.slack.post_message = AsyncMock(side_effect=limited)
    gw.sessions.set_thread = AsyncMock()
    gw.sessions.set_channel = AsyncMock()
    job = _make_job()
    previous = RUN_CLAIM.get()
    claim = _RunClaim("scheduled", 0.0, deadline_awake=_NEAR_DEADLINE)  # flake-ok: the fake clock
    RUN_CLAIM.set((job.id, claim))
    try:
        result = _run_callback(gw, job, stream_result="finished work " * 400)
    finally:
        RUN_CLAIM.set(previous)

    assert waits == []
    assert "finished work" in result and job.last_status != "error"
    notes = [c.args[2] for c in gw.dashboard_state.notify.call_args_list]
    assert any("Job completed but Slack delivery failed" in n for n in notes)


@pytest.mark.asyncio
@pytest.mark.parametrize("send", ["post_answer", "post_after_rate_limit"])
@pytest.mark.parametrize("left", [300.0, -5.0], ids=["time left", "the run is over"])
async def test_a_wait_that_fits_its_cron_run_is_taken(waits, run_deadline, send, left):
    post = AsyncMock(side_effect=[_rate_limited("30"), "ts-1"])

    assert await run_deadline(left, send, post) == "ts-1"
    assert waits == [30.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("placeholder", [True, False], ids=["edited in", "posted"])
async def test_a_stop_during_the_wait_ends_a_background_wakes_answer(
    wake, waits, placeholder  # noqa: F811 - the fixture imported above
):
    """`!stop` pressed while Slack refuses the reply a job's end started: no later send."""
    note_slack_binding(_KEY, bound=False)  # as the thread's typed turn records
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text=ANSWER)]))
    real_post, real_update = w.slack.post_message, w.slack.update_message
    refused: list[str] = []

    def _refuse(text: str) -> None:
        if text == ANSWER:
            w.sessions.stops += 1
        refused.append(text)
        raise _rate_limited()

    async def _post(channel, text, thread_ts=None):
        if refused and refused[-1] == ANSWER or placeholder:
            return await real_post(channel, text, thread_ts)
        _refuse(text)

    async def _update(channel, ts, text="", blocks=None):
        if ANSWER in text and ANSWER not in refused:
            _refuse(text)
        return await real_update(channel, ts, text, blocks)

    w.slack.post_message, w.slack.update_message = _post, _update
    await w.fire()

    sent = [kw.get("text") or "" for name, kw in w.slack.actions if name in ("post", "update")]
    assert refused[-1] == ANSWER and waits == [2.0]
    assert not any(ANSWER in t or "Something went wrong" in t for t in sent)
    assert w.log.rows == [] and w.sessions.failures == 0
    assert w.sessions.permit.locked() is False
    if placeholder:
        assert any(name == "delete" for name, _ in w.slack.actions), "no reply is left thinking"
