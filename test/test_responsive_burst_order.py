"""A Bot chat burst reaches the model in the order the person sent it.

A send that arrives while the turn compacts waits in the queue, its row written
where it was sent. A later send steers into the same turn once the compaction
ends. When that turn ends without taking the steer, the teardown puts the steer
back at the head of the queue, ahead of the send that waited before it. The two
then drain as one merged turn (``dequeue_waiting_run``): the merged prompt and
the turn's anchor row follow the person's send order.
"""

from __future__ import annotations

import asyncio

import pytest
from test_responsive_chat import fixture as responsive_fixture  # noqa: F401  (registers it)
from test_responsive_steer_first import _Clock, _drain_once, _send, _steerable

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import responsive_chat as rc

FIRST = "What is the status of the deploy?"
SECOND = "Never mind the deploy, roll it back instead."


@pytest.fixture
def env(responsive_fixture):  # noqa: F811  (the shared fixture, by its imported name)
    return responsive_fixture


@pytest.fixture
def clock(monkeypatch):
    gate = _Clock()
    monkeypatch.setattr(rc, "_grace_sleep", gate)
    return gate


def _hold_compaction(state, slot, how, on):
    if how == "crew":
        state.sessions.is_compacting = lambda key: on
    else:
        rc.turn_state(slot).harness_compacting = on


async def _end_turn_without_taking_the_steer(state, slot):
    """What ``_end_turn_tail`` and ``_hand_off_queue`` do before the drain."""
    turn = rc.turn_state(slot)
    grace = turn.grace
    turn.owner = None
    turn.cancel_grace()
    if grace is not None:
        await asyncio.wait_for(asyncio.gather(grace, return_exceptions=True), timeout=30)
    chat_runner._requeue_unconsumed_steers(state, slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["crew", "harness"])
async def test_a_waiting_send_and_a_later_requeued_steer_drain_in_send_order(
    env, clock, monkeypatch, how
):
    state, slot, request, *_ = env
    _steerable(slot)
    _hold_compaction(state, slot, how, True)
    first = await _send(request, slot, FIRST, "send-1")
    assert first["responsive"] == "compacting"
    _hold_compaction(state, slot, how, False)
    second = await _send(request, slot, SECOND, "send-2")
    assert second["responsive"] == "steered"
    await _end_turn_without_taking_the_steer(state, slot)

    received = await _drain_once(state, slot, monkeypatch)

    users = [r["content"] for r in slot.messages if r["role"] == "user"]
    assert users[-2:] == [FIRST, SECOND], users
    assert len(received) == 1
    message, kwargs = received[0]
    assert (
        message == f"[2 queued messages merged]\n\n{FIRST}\n\n{SECOND}"
    ), "the merged prompt puts the later message first: " + repr(message)
    anchor = kwargs["_current_message"]
    assert (
        anchor is not None and anchor["content"] == SECOND
    ), "the turn anchors on the earlier send's row, not the last one sent: " + repr(
        anchor and anchor["content"]
    )
    assert slot._queue == []
    assert sum(r.get("content") == SECOND for r in slot.messages) == 1
    assert sum(r.get("content") == FIRST for r in slot.messages) == 1


@pytest.mark.asyncio
async def test_two_waiting_sends_keep_their_order(env, clock, monkeypatch):
    """The ordinary burst (both queued behind the turn) is already in send order."""
    state, slot, request, *_ = env
    _steerable(slot)
    state.sessions.is_compacting = lambda key: True
    await _send(request, slot, FIRST, "send-1")
    await _send(request, slot, SECOND, "send-2")
    state.sessions.is_compacting = lambda key: False
    await _end_turn_without_taking_the_steer(state, slot)
    received = await _drain_once(state, slot, monkeypatch)
    assert [m for m, _ in received] == [f"[2 queued messages merged]\n\n{FIRST}\n\n{SECOND}"]
    assert received[0][1]["_current_message"]["content"] == SECOND


@pytest.mark.asyncio
async def test_a_steer_still_in_flight_when_a_later_send_waits_stays_first(env, clock, monkeypatch):
    """A steer's row is written once its request returns, so a send that waited
    meanwhile has its row above the steer's. It was still sent after the steer,
    and drains after it."""
    state, slot, request, *_ = env
    _steerable(slot)
    reached, answer = asyncio.Event(), asyncio.Event()

    async def steer(message):
        reached.set()
        await asyncio.wait_for(answer.wait(), timeout=30)
        return True

    slot._acp_client.steer = steer
    first = asyncio.create_task(_send(request, slot, FIRST, "send-1"))
    await asyncio.wait_for(reached.wait(), timeout=30)
    state.sessions.is_compacting = lambda key: True
    second = await _send(request, slot, SECOND, "send-2")
    assert second["responsive"] == "compacting"
    state.sessions.is_compacting = lambda key: False
    answer.set()
    assert (await first)["responsive"] == "steered"
    users = [r["content"] for r in slot.messages if r["role"] == "user"]
    assert users[-2:] == [SECOND, FIRST], users
    await _end_turn_without_taking_the_steer(state, slot)
    received = await _drain_once(state, slot, monkeypatch)
    assert [m for m, _ in received] == [f"[2 queued messages merged]\n\n{FIRST}\n\n{SECOND}"]
    assert received[0][1]["_current_message"]["content"] == SECOND
