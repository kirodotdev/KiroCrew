"""A Stop pressed while a stalled tool or a stale turn is being cut must not re-run the turn.

The session watchdog ends a turn whose tool stalled with ``error: tool stall`` (or
``stale_recover`` when the stalled prompt's cancel went unanswered) only after it has
cancelled the session, cleaned the shell tree and waited the cancel grace: up to about
23 s in which the chat shows a stuck tool, which is when a person presses Stop. The
stop-reason recovery then queues a continue-nudge at the head of the queue, so the
stopped turn runs again once the Stop settles. The generic ``error:`` arm beside them
skips its re-queue when a Stop was pressed (#48592), as the process-death handler does.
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

from kiro_crew.acp.types import STOP_REASON_STALE_RECOVER, STOP_REASON_TOOL_STALL
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import await_until


def _events(slot, reason: str, *, stop: bool, resolved: bool = False, emitted: bool = True):
    """A turn that streamed (or not), had Stop pressed (or not), then ended on *reason*."""

    async def events():
        if emitted:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")
        if stop:
            slot._stopping = True
            if resolved:
                # The Stop finished before the watchdog's terminal reached the turn.
                slot._stopping = False
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason=reason,
            title="npm run dev",
            text="verdict=dead; idle_secs=300; processes_terminated=1; ",
        )

    return events


def _recovery_entries(slot) -> list:
    return [item for item in slot._queue if isinstance(item, dict)]


@pytest.mark.asyncio
@pytest.mark.parametrize("emitted", [True, False], ids=["after-text", "before-text"])
@pytest.mark.parametrize("resolved", [False, True], ids=["stop-live", "stop-resolved"])
async def test_a_tool_stall_after_a_stop_queues_no_recovery(chats, model, resolved, emitted):
    parent = chats.parent

    await _run_turn(
        chats.state,
        parent,
        "run the dev server",
        events=_events(
            parent, STOP_REASON_TOOL_STALL, stop=True, resolved=resolved, emitted=emitted
        ),
    )

    assert _recovery_entries(parent) == [], "the stopped turn was queued to run again"
    assert parent._tool_stall_retries == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("resolved", [False, True], ids=["stop-live", "stop-resolved"])
async def test_a_stale_turn_that_streamed_after_a_stop_queues_no_recovery(chats, model, resolved):
    parent = chats.parent

    await _run_turn(
        chats.state,
        parent,
        "run the dev server",
        events=_events(parent, STOP_REASON_STALE_RECOVER, stop=True, resolved=resolved),
    )

    assert _recovery_entries(parent) == [], "the stopped turn was queued to run again"
    assert parent._stale_recovery_retries == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [STOP_REASON_TOOL_STALL, STOP_REASON_STALE_RECOVER])
async def test_a_stall_without_a_stop_still_recovers(chats, model, reason):
    """Negative control: the gate is the Stop, not the stop reason."""
    parent = chats.parent

    await _run_turn(
        chats.state, parent, "run the dev server", events=_events(parent, reason, stop=False)
    )

    assert len(_recovery_entries(parent)) == 1


@pytest.mark.asyncio
async def test_the_stopped_stalled_turn_does_not_run_again_when_the_queue_drains(chats, model):
    from kiro_crew.dashboard import chat_runner

    parent = chats.parent
    prompts = await _run_turn(
        chats.state,
        parent,
        "run the dev server",
        events=_events(parent, STOP_REASON_TOOL_STALL, stop=True, resolved=True),
    )

    started = await chat_runner._start_next_queued_turn(chats.state, parent)
    if started:
        await await_until(asyncio.gather(parent.task, return_exceptions=True), what="the re-run")

    assert not started
    assert len(prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [True, False], ids=["stopped", "not-stopped"])
@pytest.mark.parametrize("reason", [STOP_REASON_TOOL_STALL, STOP_REASON_STALE_RECOVER])
async def test_the_turn_metric_counts_a_stopped_stall_as_not_recovered(
    chats, model, monkeypatch, reason, stop
):
    """A stall that is not re-driven in place is a fault, not a recovery."""
    from kiro_crew.dashboard import chat_runner

    exhausted: list[bool] = []
    monkeypatch.setattr(
        chat_runner,
        "_emit_turn_metric",
        lambda *args, **kwargs: exhausted.append(kwargs["exhausted"]),
    )
    parent = chats.parent

    await _run_turn(
        chats.state, parent, "run the dev server", events=_events(parent, reason, stop=stop)
    )

    assert exhausted == [stop]
