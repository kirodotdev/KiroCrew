"""A run is a Dashboard card's when the turn its call's frames belong to is a card's.

The router decides once per turn of a chat's session, at the turn's first frame,
whether it is a card's turn: a prompt's turn by the card mark when Kiro Agent
reports that prompt stored (``user_message_id_assigned``), and a turn Kiro Agent
starts on its own (``turn_start`` with no prompt) by whether a card run's end or
note woke it. Every frame up to that turn's ``turn_end`` is that turn's, so a
Stop that ends the card's turn before the call's frames are read, or the turn
that reads a stopped card run's end starting a run at once, still stops the run.
"""

from __future__ import annotations

import pytest
from kas_workflow_helpers import FakeRuntime
from test_kas_workflows_card_turn_run import (
    _RUN_START,
    _cancels,
    _router,
    _run_workflow_begun,
    _run_workflow_called,
    _step_asks,
)
from test_kas_workflows_step_gate import _sent

from kiro_crew.dashboard import card_send
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio


def _info(sink, kind: str, **extra) -> None:
    """A ``session_info_update`` of *kind* on chat-1's session."""
    update = {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **extra}}}
    sink.on_watched_notification("session/update", {"sessionId": "acp-parent", "update": update})


def _prompt_stored(sink) -> None:
    _info(sink, "user_message_id_assigned", userMessageId="m-1")


def _run_starts(sink) -> None:
    """Chat-1's model calls run_workflow, which starts run w0."""
    _run_workflow_begun(sink)
    _run_workflow_called(sink)
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))


async def test_a_card_turn_stopped_before_its_run_start_is_read_still_stops_the_run():
    # Given: a card's turn on chat-1 whose prompt Kiro Agent reported stored
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1"):
        _prompt_stored(sink)
        _info(sink, "turn_start")

    # When: a Stop ended the card's turn before the run_workflow call's frames are read
    _run_starts(sink)
    await _step_asks(router, rt, sink)

    # Then: the run is stopped and its step refused
    assert (_cancels(rt), _sent(rt)) == ([wire.METHOD_CANCEL], ["no"])


async def test_the_turn_reading_a_stopped_card_runs_end_cannot_start_a_run():
    # Given: chat-1's card run w-card, stopped, whose end Kiro Agent wakes chat-1 for;
    # the observe turn took its token but has not entered the card mark yet
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    started: list[str] = []
    router.set_turn_starter(lambda _key, message: started.append(message) or True)
    card_run = {**_RUN_START, "workflowId": "w-card"}
    with card_send.card_turn("dashboard:chat-1"):
        sink.on_notification(wire.NOTIFY_RUN_START, card_run)
    end = {"workflowId": "w-card", "status": "aborted", "parentSessionId": "acp-parent"}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, {**end, "finalState": {}})
    await async_wait_until(lambda: started)
    assert router.take_observe("chat-1", router.observe_token(started[0])) == "acp-parent"

    # When: Kiro Agent's own turn starts and its model starts run w0 at once
    _info(sink, "turn_start")
    _run_starts(sink)
    await _step_asks(router, rt, sink)

    # Then: w0 is stopped too and its step refused
    assert (_cancels(rt), _sent(rt)) == ([wire.METHOD_CANCEL, wire.METHOD_CANCEL], ["no"])


async def test_a_persons_prompt_after_a_card_runs_end_starts_a_run_that_runs():
    # Given: a stopped card run's end read on chat-1, then the person's own prompt
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    card_run = {**_RUN_START, "workflowId": "w-card"}
    with card_send.card_turn("dashboard:chat-1"):
        sink.on_notification(wire.NOTIFY_RUN_START, card_run)
    end = {"workflowId": "w-card", "status": "aborted", "parentSessionId": "acp-parent"}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, {**end, "finalState": {}})
    _prompt_stored(sink)
    _info(sink, "turn_start")

    # When: the person's turn starts run w0
    _run_starts(sink)
    await _step_asks(router, rt, sink)

    # Then: only the card run was stopped, and chat-1's Trust approves w0's step
    assert (_cancels(rt), _sent(rt)) == ([wire.METHOD_CANCEL], ["yes"])


async def test_kiro_agents_own_turn_for_a_persons_run_starts_a_run_that_runs():
    # Given: Kiro Agent's own turn on chat-1 that no card run's end or note woke
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    _info(sink, "turn_start")

    # When: that turn's model starts run w0
    _run_starts(sink)
    await _step_asks(router, rt, sink)

    # Then: nothing stops it
    assert (_cancels(rt), _sent(rt)) == ([], ["yes"])


async def test_a_replayed_boundary_decides_nothing():
    # Given: a card's turn loading chat-1's session, whose replay holds a past prompt
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1"):
        _info(sink, "user_message_id_assigned", userMessageId="m-0", replay=True)

    # When: after the card's turn, a person's turn of Kiro Agent starts run w0
    _info(sink, "turn_start")
    _run_starts(sink)
    await _step_asks(router, rt, sink)

    # Then: the replayed frame did not make that turn a card's
    assert (_cancels(rt), _sent(rt)) == ([], ["yes"])
