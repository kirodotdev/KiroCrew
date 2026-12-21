"""KAS background jobs in a native Slack thread: how a stopped wake turn leaves its reply.

Split from ``test_slack_kas_wake_turns.py``, whose fixtures and helpers these reuse.
"""

from __future__ import annotations

import asyncio

import pytest
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from test_slack_kas_wake_turns import (  # noqa: F401 -- fixtures register by import
    _THREAD,
    _Provider,
    _thread_text,
    _typed_turn_ran_it_unbound,
    wake,
)

from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import handler, wake_turns
from kiro_crew.slack.agent_sessions import fence
from kiro_crew.testing.wait import async_wait_until


def _stop_at(w, provider, text, before=None):
    """`!stop` lands just before the chunk *text*; *before* runs ahead of each chunk."""
    real = provider.stream_unsolicited

    async def _stopped(timeout=None):
        async for event in real(timeout):
            if before is not None:
                before(event)
            if event.text == text:
                w.sessions.stops += 1
            yield event

    provider.stream_unsolicited = _stopped


def _reply_ts(slack) -> str:
    return next(
        a[1]["ts"] for a in slack.actions if a[0] == "post" and a[1]["text"] == handler._THINKING
    )


@pytest.mark.asyncio
async def test_a_stopped_posted_reply_drops_its_cursor_and_placeholder(wake):  # noqa: F811
    provider = _Provider(
        [
            LLMEvent(kind="text_chunk", text="first words"),
            LLMEvent(kind="text_chunk", text="after the stop"),
        ]
    )
    w = wake.start(provider)  # Slack refuses the stream: the reply is a posted message
    _stop_at(w, provider, "after the stop")  # after the first chunk was shown
    await w.fire()
    posted = {a[1]["text"]: a[1]["ts"] for a in w.slack.actions if a[0] == "post"}
    reply = posted[handler._THINKING]
    edits = [a[1]["text"] for a in w.slack.actions if a[0] == "update" and a[1]["ts"] == reply]
    assert edits[-1] == "first words"  # sealed where it stood, the cursor gone
    deleted = {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}
    assert posted[handler._THINKING_PLACEHOLDER] in deleted and reply not in deleted
    assert "after the stop" not in _thread_text(w.slack)
    assert w.log.rows == []


@pytest.mark.asyncio
async def test_a_stopped_reply_stays_at_the_last_edit_a_native_stop_let_through(wake):  # noqa: F811
    provider = _Provider(
        [
            LLMEvent(kind="text_chunk", text="first words"),
            LLMEvent(kind="text_chunk", text=" muted words"),
            LLMEvent(kind="text_chunk", text="after the stop"),
        ]
    )
    w = wake.start(provider)

    def _native_stop(event):
        if event.text == " muted words":
            # Slack's Stop mutes the turn first: the real client drops the next edit.
            scope = fence.current_scope()
            assert scope is not None
            scope.messages.add(_reply_ts(w.slack))
            fence.mute_turns("C1", _THREAD)

    _stop_at(w, provider, "after the stop", before=_native_stop)
    await w.fire()
    reply = _reply_ts(w.slack)
    edits = [a[1]["text"] for a in w.slack.actions if a[0] == "update" and a[1]["ts"] == reply]
    assert edits[-1] == "first words"  # the dropped edit's text never reached the thread


@pytest.mark.asyncio
async def test_a_stopped_reply_that_showed_only_its_placeholder_goes(wake):  # noqa: F811
    provider = _Provider(
        [
            LLMEvent(kind="text_chunk", text="muted words"),
            LLMEvent(kind="text_chunk", text="after the stop"),
        ]
    )
    w = wake.start(provider)
    real_post = w.slack.post_message

    async def _post_then_native_stop(channel, text, *args, **kwargs):
        ts = await real_post(channel, text, *args, **kwargs)
        if text == handler._THINKING:
            # Slack's Stop lands once the reply is up: the real client drops its edits.
            scope = fence.current_scope()
            assert scope is not None
            scope.messages.add(ts)
            fence.mute_turns("C1", _THREAD)
        return ts

    w.slack.post_message = _post_then_native_stop
    _stop_at(w, provider, "after the stop")
    await w.fire()
    posted = {a[1]["text"]: a[1]["ts"] for a in w.slack.actions if a[0] == "post"}
    deleted = {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}
    assert {posted[handler._THINKING], posted[handler._THINKING_PLACEHOLDER]} <= deleted
    assert w.log.rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("chunks", [["lost words"], ["first words", " lost words"]])
async def test_a_stopped_reply_whose_edit_raised_is_left_as_it_stands(wake, chunks):  # noqa: F811
    provider = _Provider([LLMEvent(kind="text_chunk", text=t) for t in [*chunks, "after the stop"]])
    w = wake.start(provider)
    real_update = w.slack.update_message

    async def _raised_on_the_reply(channel, ts, text="", *args, **kwargs):
        if ts == _reply_ts(w.slack) and "lost words" in text:
            # Slack may have applied it: the connection dropped before its answer.
            raise RuntimeError("Server disconnected")
        return await real_update(channel, ts, text, *args, **kwargs)

    w.slack.update_message = _raised_on_the_reply
    _stop_at(w, provider, "after the stop")
    await w.fire()
    posted = {a[1]["text"]: a[1]["ts"] for a in w.slack.actions if a[0] == "post"}
    reply = posted[handler._THINKING]
    edits = [a[1]["text"] for a in w.slack.actions if a[0] == "update" and a[1]["ts"] == reply]
    assert edits == [c + handler._CURSOR for c in chunks[:-1]]  # no seal write over it
    deleted = {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}
    assert posted[handler._THINKING_PLACEHOLDER] in deleted and reply not in deleted
    assert w.log.rows == []


@pytest.mark.asyncio
async def test_a_wake_cancelled_after_its_answer_landed_keeps_it(wake, monkeypatch):  # noqa: F811
    provider = _Provider(
        [
            LLMEvent(kind="thinking_chunk", text="weighing the build log"),
            LLMEvent(kind="text_chunk", text="The answer."),
        ]
    )
    w = wake.start(provider)
    real_update = w.slack.update_message
    posted: dict[str, str] = {}

    async def _answer_then_cancel(channel, ts, text="", *args, **kwargs):
        posted.update({a[1]["text"]: a[1]["ts"] for a in w.slack.actions if a[0] == "post"})
        await real_update(channel, ts, text, *args, **kwargs)
        if ts == posted.get(handler._THINKING_PLACEHOLDER):
            # A shutdown lands once the answer and its reasoning are in the thread.
            asyncio.current_task().cancel()

    w.slack.update_message = _answer_then_cancel
    cleaned: list[bool] = []
    real_cleanup = wake_turns._cleanup_cancelled

    async def _cleanup(turn):
        await real_cleanup(turn)
        cleaned.append(True)

    monkeypatch.setattr(wake_turns, "_cleanup_cancelled", _cleanup)
    await w.fire()
    await async_wait_until(lambda: cleaned)
    reply, thinking = posted[handler._THINKING], posted[handler._THINKING_PLACEHOLDER]
    edits = [a[1]["text"] for a in w.slack.actions if a[0] == "update" and a[1]["ts"] == reply]
    assert edits == ["The answer." + handler._CURSOR, "The answer."]  # no seal write after
    deleted = {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}
    assert reply not in deleted and thinking not in deleted


@pytest.mark.asyncio
async def test_a_wake_cancelled_mid_edit_leaves_the_reply(wake, monkeypatch):  # noqa: F811
    provider = _Provider(
        [
            LLMEvent(kind="text_chunk", text="first words"),
            LLMEvent(kind="text_chunk", text=" lost words"),
            LLMEvent(kind="text_chunk", text="after the cancel"),
        ]
    )
    w = wake.start(provider)
    real_update = w.slack.update_message

    async def _applied_then_cancelled(channel, ts, text="", *args, **kwargs):
        await real_update(channel, ts, text, *args, **kwargs)
        if ts == _reply_ts(w.slack) and "lost words" in text:
            # Slack applied the edit; a shutdown cancels the wake before its answer.
            raise asyncio.CancelledError

    w.slack.update_message = _applied_then_cancelled
    cleaned: list[bool] = []
    real_cleanup = wake_turns._cleanup_cancelled

    async def _cleanup(turn):
        await real_cleanup(turn)
        cleaned.append(True)

    monkeypatch.setattr(wake_turns, "_cleanup_cancelled", _cleanup)
    await w.fire()
    await async_wait_until(lambda: cleaned)
    posted = {a[1]["text"]: a[1]["ts"] for a in w.slack.actions if a[0] == "post"}
    reply = posted[handler._THINKING]
    edits = [a[1]["text"] for a in w.slack.actions if a[0] == "update" and a[1]["ts"] == reply]
    assert edits == ["first words" + handler._CURSOR, "first words lost words" + handler._CURSOR]
    deleted = {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}
    assert posted[handler._THINKING_PLACEHOLDER] in deleted and reply not in deleted
    assert "after the cancel" not in _thread_text(w.slack)
