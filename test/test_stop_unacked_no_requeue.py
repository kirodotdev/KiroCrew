"""A Stop whose cancel the backend never acknowledged must not re-run the stopped turn.

The shared runtime ends a turn whose ``session/cancel`` got no ack with the synthetic
terminal ``error: cancel unacked``. The generic ``error:`` arm of the stop-reason
recovery re-queues the turn's message for a lost connection, as the process-death
handler does, and that handler skips the re-queue when a Stop was pressed.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_merge_back_helpers import (  # noqa: F401
    _run_turn,
    audit_fixture,
    chats_fixture,
    model_fixture,
)

from kiro_crew.acp.types import STOP_REASON_CANCEL_UNACKED
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import await_until


def _events_after_stop(slot, *, resolved: bool, emitted: bool = True):
    """A turn whose Stop was pressed while it ran and whose cancel was never acked."""

    async def events():
        if emitted:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")
        slot._stopping = True
        if resolved:
            # The Stop finished (a reset) before the terminal reached the turn.
            slot._stopping = False
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCEL_UNACKED)

    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("emitted", [True, False], ids=["after-text", "before-text"])
@pytest.mark.parametrize("resolved", [False, True], ids=["stop-live", "stop-resolved"])
async def test_an_unacked_cancel_after_a_stop_queues_no_recovery(chats, model, resolved, emitted):
    parent = chats.parent

    await _run_turn(
        chats.state,
        parent,
        "continue",
        events=_events_after_stop(parent, resolved=resolved, emitted=emitted),
    )

    assert parent._queue == []


@pytest.mark.asyncio
async def test_an_unacked_cancel_without_a_stop_still_recovers(chats, model):
    """Negative control: the gate is the Stop, not the stop reason."""
    parent = chats.parent

    async def events():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCEL_UNACKED)

    await _run_turn(chats.state, parent, "continue", events=events)

    assert len(parent._queue) == 1


@pytest.mark.asyncio
async def test_the_stopped_turn_does_not_run_again_when_the_queue_drains(chats, model):
    from kiro_crew.dashboard import chat_runner

    parent = chats.parent
    prompts = await _run_turn(
        chats.state, parent, "continue", events=_events_after_stop(parent, resolved=True)
    )

    started = await chat_runner._start_next_queued_turn(chats.state, parent)
    if started:
        await await_until(asyncio.gather(parent.task, return_exceptions=True), what="the re-run")

    assert not started
    assert len(prompts) == 1
