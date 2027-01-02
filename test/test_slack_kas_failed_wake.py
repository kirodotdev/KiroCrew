"""A native Slack thread's job-end turn that failed is gone on from (``slack.failed_wake``)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from test_slack_kas_wake_turns import (  # noqa: F401 - fixtures
    _KEY,
    _SID,
    _Provider,
    _thread_text,
    _typed_turn_ran_it_unbound,
    wake,
)

from kiro_crew.acp.types import AcpPromptStats, TurnUsage
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import failed_wake, wake_turns
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_TOLD = [LLMEvent(kind="text_chunk", text="Both numbers: 1 and 2.")]
_DROP = ConnectionError("connection reset")


class _Failing(_Provider):
    """A job-end turn that ends with *stop*, then one entry of *answers* for each prompt."""

    def __init__(self, events: list[LLMEvent], *answers: Any, stop: str = "error") -> None:
        super().__init__(events)
        self.stop = stop
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.discarded = 0
        self.unattended: list[bool] = []
        self.before_send: Any = None
        self.usage: TurnUsage | None = None
        self.rewinds = True

    async def stream_unsolicited(self, timeout=None):
        async for event in super().stream_unsolicited(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason=self.stop, usage=self.usage)
            yield event

    async def stream(self, prompt, prompt_gate=None):
        if self.before_send is not None:
            self.before_send()
        prompt_gate()  # the transport asks right before it writes the prompt
        self.prompts.append(prompt)
        self.unattended.append(_KEY in bt.STORE.unattended_wake_keys())
        for item in self.answers.pop(0):
            if isinstance(item, Exception):
                raise item
            yield item
        yield LLMEvent(kind="complete", stop_reason="end_turn", usage=self.usage)

    async def discard_unanswered_prompt(self):
        self.discarded += 1
        if not self.rewinds:
            raise RuntimeError("not rewound")
        return True


class _Billed(_Failing):
    """Each prompt is billed 1 credit on stats of its own, as the session handle does."""

    last_prompt_stats = AcpPromptStats()

    async def stream(self, prompt, prompt_gate=None):
        self.last_prompt_stats = AcpPromptStats()
        self.last_prompt_stats.credits = 1.0
        self.last_prompt_stats.request_ids = (f"r{len(self.prompts)}",)
        async for event in super().stream(prompt, prompt_gate):
            yield event


@pytest.fixture
def thread(wake, monkeypatch):  # noqa: F811 - the fixture
    monkeypatch.setattr(bt, "STORE", bt.BackgroundTaskStore())
    monkeypatch.setattr(background_settle, "FAILED_WAKE_SETTLE_SECS", 0.0)
    for name in ("connection_retry_delay", "throttle_retry_delay"):
        monkeypatch.setattr(f"kiro_crew.llm_helpers.{name}", lambda attempt: 0.0)
    monkeypatch.setattr("kiro_crew.llm_helpers.connection_recovery_open", lambda *a: False)
    return wake


@pytest.mark.asyncio
async def test_a_failed_job_end_turn_is_gone_on_from_in_one_reply(thread):
    provider = _Failing([], _TOLD)
    w = thread.start(provider)
    await w.fire()
    assert provider.prompts == [background_settle.FAILED_WAKE_PROMPT]
    text = _thread_text(w.slack)
    assert "Both numbers" in text and "No response" not in text
    assert [row["content"] for row in w.log.rows] == ["Both numbers: 1 and 2."]
    assert w.sessions.failures == 0
    # That prompt is as unattended as the turn: the owner-data gate refuses it.
    assert provider.unattended == [True] and not bt.STORE.unattended_wake_keys()


@pytest.mark.asyncio
async def test_a_turn_that_ended_well_sends_nothing_unless_a_notice_is_owed(thread):
    provider = _Failing(_TOLD, stop="end_turn")
    await thread.start(provider).fire()
    assert provider.prompts == []

    held_job_notices.note_held(_SID, "n1", "job 1 ended", failed=True)
    held_job_notices.note_cleared(_SID, ["n1"])
    provider = _Failing(_TOLD, _TOLD, stop="end_turn")
    await thread.start(provider).fire()
    assert provider.prompts == [background_settle.FAILED_WAKE_PROMPT]


@pytest.mark.asyncio
async def test_a_short_cut_is_waited_out_and_the_refused_prompt_is_taken_back(thread):
    provider = _Failing([], [_DROP], [_DROP], _TOLD)
    w = thread.start(provider)
    await w.fire()
    assert provider.prompts == [background_settle.FAILED_WAKE_PROMPT] * 3
    assert provider.discarded == 2
    assert "Both numbers" in _thread_text(w.slack) and w.sessions.failures == 0


@pytest.mark.asyncio
async def test_a_cut_after_a_tool_ran_continues_once_instead_of_starting_over(thread):
    tool = LLMEvent(kind="tool_call", title="write", tool_call_id="t1")
    provider = _Failing([], [tool, _DROP], [_DROP])
    w = thread.start(provider)
    await w.fire()
    assert provider.prompts == [background_settle.FAILED_WAKE_PROMPT, _TRANSIENT_CONTINUE_MSG]
    assert provider.discarded == 0
    assert wake_turns._FAILED_REPLY in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_user_limit_the_gate_paces_after_a_tool_ran_continues_again(thread, monkeypatch):
    monkeypatch.setattr("kiro_crew.agent_sdk.request_limit.paces", lambda exc: exc is _DROP)
    tool = LLMEvent(kind="tool_call", title="write", tool_call_id="t1")
    provider = _Failing([], [tool, _DROP], [_DROP], _TOLD)
    w = thread.start(provider)
    await w.fire()
    assert provider.prompts == [
        background_settle.FAILED_WAKE_PROMPT,
        _TRANSIENT_CONTINUE_MSG,
        _TRANSIENT_CONTINUE_MSG,
    ]
    # The refused continue is taken back, so the model reads one.
    assert provider.discarded == 1
    assert "Both numbers" in _thread_text(w.slack)


@pytest.mark.parametrize("shown", [[], [LLMEvent(kind="text_chunk", text="Job 1 is ")]])
@pytest.mark.asyncio
async def test_spent_retries_are_said_in_the_thread_also_below_text_it_shows(thread, shown):
    provider = _Failing(shown, *([_DROP] for _ in range(4)))
    w = thread.start(provider)
    await w.fire()
    assert len(provider.prompts) == 4
    text = _thread_text(w.slack)
    assert wake_turns._FAILED_REPLY in text and "No response" not in text
    assert w.sessions.failures == 1


@pytest.mark.asyncio
async def test_a_stop_during_the_wait_sends_nothing(thread, monkeypatch):
    monkeypatch.setattr(background_settle, "FAILED_WAKE_SETTLE_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr("kiro_crew.slack.failed_wake._STOP_POLL_SECS", 0.0)
    provider = _Failing([], _TOLD)
    w = thread.start(provider)
    fired = asyncio.create_task(w.fire())
    await async_wait_until(bt.STORE.unattended_wake_keys)  # it waits before the prompt
    w.sessions.stops = 1
    await fired
    assert provider.prompts == [] and w.log.rows == []


@pytest.mark.asyncio
async def test_a_typed_prompt_right_behind_it_carries_the_news_instead(thread):
    provider = _Failing([], _TOLD)
    w = thread.start(provider)
    await w.sessions.permit.acquire()  # the typed turn holds the session
    assert await wake_turns.read_before_prompt(provider, _KEY) is False
    assert provider.prompts == []
    text = _thread_text(w.slack)
    assert "No response" not in text and wake_turns._FAILED_REPLY not in text
    assert w.log.rows == []


@pytest.mark.parametrize("moved", ["stop", "disconnect", "session"])
@pytest.mark.asyncio
async def test_a_change_right_before_the_write_sends_nothing_and_says_nothing(thread, moved):
    provider = _Failing([], _TOLD)
    w = thread.start(provider)

    def _change():
        if moved == "stop":
            w.sessions.stops = 1
        elif moved == "disconnect":
            w.sessions.paused = True
        else:
            w.sessions.provider = object()

    provider.before_send = _change
    await w.fire()
    text = _thread_text(w.slack)
    assert provider.prompts == [] and w.log.rows == [] and w.sessions.failures == 0
    assert wake_turns._FAILED_REPLY not in text and "No response" not in text


@pytest.mark.asyncio
async def test_a_channel_switched_off_during_the_wait_gets_no_prompt(thread, monkeypatch):
    provider = _Failing([], _TOLD)
    w = thread.start(provider)

    async def _held(_channel):
        return provider.read > 0

    monkeypatch.setattr(wake_turns, "hold_now", _held)
    await w.fire()
    assert provider.prompts == [] and w.log.rows == []


@pytest.mark.parametrize("shown", [[], [LLMEvent(kind="text_chunk", text="Job 1 is ")]])
@pytest.mark.asyncio
async def test_another_jobs_turn_that_started_meanwhile_is_read_first(thread, shown):
    class _Second(_Failing):
        async def stream_unsolicited(self, timeout=None):
            again = self.read > 0
            self.events, self.stop = (_TOLD, "end_turn") if again else (shown, "error")
            async for event in super().stream_unsolicited(timeout):
                self.pending = not again  # the next job ended while this one's turn failed
                yield event

    provider = _Second([])
    w = thread.start(provider)
    await w.fire()
    assert provider.read == 2 and provider.prompts == []
    rows = [row["content"] for row in w.log.rows]
    assert rows == [e.text.strip() for e in shown] + ["Both numbers: 1 and 2."]


@pytest.mark.asyncio
async def test_a_failed_turn_counts_once_with_the_usage_of_both(thread, monkeypatch):
    used: list[Any] = []
    monkeypatch.setattr(
        "kiro_crew.slack.handler.record_interaction_event",
        lambda *a, usage=None, **k: used.append(usage),
    )
    counted: list[str] = []
    monkeypatch.setattr(wake_turns, "_count_wake", counted.append)
    provider = _Failing([], _TOLD)
    provider.usage = TurnUsage(credits=1.0)
    await thread.start(provider).fire()
    assert counted == [_KEY]
    assert [usage.credits for usage in used] == [2.0]

    # Also when nothing of the prompt that goes on arrives.
    await thread.start(_Failing([], *([_DROP] for _ in range(4)))).fire()
    assert counted == [_KEY, _KEY]


@pytest.mark.asyncio
async def test_the_usage_counts_the_prompts_that_were_cut(thread, monkeypatch):
    """Each send starts new stats, so what a cut prompt was billed is added to the end's."""
    monkeypatch.setattr("kiro_crew.agent_sdk.request_limit.paces", lambda exc: exc is _DROP)
    used: list[Any] = []
    monkeypatch.setattr(
        "kiro_crew.slack.handler.record_interaction_event",
        lambda *a, usage=None, **k: used.append(usage),
    )

    tool = LLMEvent(kind="tool_call", title="write", tool_call_id="t1")
    provider = _Billed([], [tool, _DROP], [tool, _DROP], _TOLD)
    provider.usage = TurnUsage(credits=1.0, request_ids=("end",))
    await thread.start(provider).fire()
    # The job-end turn, two cut prompts and the one that ended it.
    assert [usage.credits for usage in used] == [4.0]
    assert set(used[0].request_ids) == {"end", "r0", "r1"}


@pytest.mark.asyncio
async def test_a_reply_another_jobs_turn_ends_keeps_the_usage_of_its_cut_prompt(
    thread, monkeypatch
):
    ends: list[TurnUsage] = []
    events = failed_wake.events

    async def _seen(*args):
        async for event in events(*args):
            if event.kind == "complete":
                ends.append(event.usage)
            yield event

    monkeypatch.setattr(failed_wake, "events", _seen)

    class _Overtaken(_Billed):
        async def stream(self, prompt, prompt_gate=None):
            self.pending = True  # another job ends while this prompt runs
            async for event in super().stream(prompt, prompt_gate):
                yield event

        async def stream_unsolicited(self, timeout=None):
            if self.read:
                self.events, self.stop = _TOLD, "end_turn"
            async for event in super().stream_unsolicited(timeout):
                yield event

    provider = _Overtaken([], [LLMEvent(kind="text_chunk", text="Job 1 is "), _DROP])
    provider.usage = TurnUsage(credits=1.0, request_ids=("end",))
    await thread.start(provider).fire()
    assert len(provider.prompts) == 1 and provider.read == 2
    # The first reply is the failed turn and the prompt that was cut after it.
    assert [end.credits for end in ends] == [2.0, 1.0]
    assert set(ends[0].request_ids) == {"end", "r0"}


@pytest.mark.asyncio
async def test_a_prompt_the_session_may_still_hold_is_not_sent_again(thread):
    provider = _Failing([], [_DROP], _TOLD)
    provider.rewinds = False
    w = thread.start(provider)
    await w.fire()
    assert len(provider.prompts) == 1
    assert wake_turns._FAILED_REPLY in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_retry_waits_as_long_as_the_provider_asked(thread, monkeypatch):
    asked: list[tuple[BaseException, float]] = []

    def _floor(exc, delay, *, slot_key):
        asked.append((exc, delay))
        return delay

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._shared_dependency_delay", _floor)
    await thread.start(_Failing([], [_DROP], _TOLD)).fire()
    assert asked == [(_DROP, 0.0)]


@pytest.mark.asyncio
async def test_a_reply_of_tool_cards_alone_still_says_the_turn_failed(thread):
    tool = LLMEvent(kind="tool_call", title="write", tool_call_id="t1")
    provider = _Failing([tool], *([_DROP] for _ in range(4)))
    w = thread.start(provider)
    w.slack._stream_enabled = True
    await w.fire()
    streamed = "".join(a[1]["text"] for a in w.slack.actions if a[0] == "append_stream")
    assert wake_turns._FAILED_REPLY in streamed


@pytest.mark.asyncio
async def test_a_failed_turn_before_a_typed_prompt_leaves_no_open_message(thread, monkeypatch):
    monkeypatch.setattr(KiroCrewConfig, "slack_show_thinking", lambda *_: True)
    tool = LLMEvent(kind="tool_call", title="write", tool_call_id="t1")
    provider = _Failing([tool], _TOLD)
    w = thread.start(provider)
    w.slack._stream_enabled = True
    await w.sessions.permit.acquire()
    assert await wake_turns.read_before_prompt(provider, _KEY) is False
    kinds = [a[0] for a in w.slack.actions]
    assert kinds.count("start_stream") == kinds.count("stop_stream") == 1
    posted = {a[1]["ts"] for a in w.slack.actions if a[0] in ("post", "blocks")}
    assert len(posted) == 2  # the reasoning placeholder and the Working block
    assert posted == {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}


def test_the_record_of_a_prompt_that_goes_on_is_not_evicted(monkeypatch):
    store = bt.BackgroundTaskStore()
    monkeypatch.setattr(bt, "MAX_SESSIONS", 2)
    store.bind(_SID, _KEY, lambda *_: None)
    store.note_wake_prompt(_SID, True)
    for n in range(4):
        store.bind(f"other-{n}", f"dashboard:{n}", lambda *_: None)
    assert _KEY in store.unattended_wake_keys()
