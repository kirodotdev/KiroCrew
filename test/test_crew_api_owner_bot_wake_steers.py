# SPDX-License-Identifier: Apache-2.0
"""What someone typed into a program wake's turn is not lost with the turn.

The retry of a wake that failed is dropped, so nothing would answer a message its model had
taken in: it goes back in the queue as an unread one does, once, and runs as its sender's own
turn. Each message is sent and taken in through the chat's real code; the engine is a stub.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_owner_bot_wake import _drain, _ends, _record_the_drain

from kiro_crew import crew_pause
from kiro_crew.acp.types import MAX_STEERING_TEXT_CHARS
from kiro_crew.dashboard import chat_delivery, chat_runner
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard.session_control import containment_meta
from kiro_crew.dashboard.turn_dispatch import TURN_CUT
from kiro_crew.dashboard.waiting_on_you_events import SHOWN_ASKS_META_KEY

#: The data home, the route and a recorded dispatch, as the wake's own tests use them.
world = wake_tests.world

_OWNER: dict[str, Any] = {"user_origin": True, "owner_origin": True, "responsive": True}
_FILE = {"attachments": [{"name": "plan.txt", "path": "/tmp/plan.txt", "kind": "file"}]}

#: Who can type into the turn, and how that send is marked.
SENDERS: dict[str, dict[str, Any]] = {
    "owner": _OWNER,
    "owner-with-a-file": {**_OWNER, "attachments": _FILE},
    "teammate": {**_OWNER, "owner_origin": False, "author": {"id": "U_MATE", "name": "Mate"}},
    "channel": {"user_origin": True, "channel_origin": True},
    "app": {"app_actor": True, "app_label": "Chatter"},
    "other-bot": {"relay_meta": {"from": "tester"}},
    "cron": {"automation_origin": True, "wire_automation": True},
}


async def _begin(world: Any, ref: str = "a", turns: int = 1) -> Any:
    """A wake whose turn runs on an engine that takes what is typed into it."""
    await world.wake(ref)
    await world.started(turns)
    slot = world.slot
    slot._acp_client = SimpleNamespace(
        supports_steer=True, steer=AsyncMock(return_value=True), has_active_turn=lambda: True
    )
    return slot


async def _type(world: Any, text: str, sender: str = "owner", taken: bool = True) -> None:
    slot = world.slot
    outcome = await chat_delivery.steer_into_running_turn(
        world.state, slot, text, admission=containment_meta(world.state, slot), **SENDERS[sender]
    )
    assert outcome == chat_delivery.STEER_STEERED
    if taken:
        wire = slot._acp_client.steer.await_args.args[0]
        chat_runner._settle_consumed_steers(slot, wire, world.state)
        assert text not in slot._pending_steers


def _fail(world: Any, turn_id: str = "first") -> None:
    """The wake's turn *turn_id* fails and leaves its retry."""
    world.queue_a_continuation(turn_id=turn_id)
    world.end("failed", turn_id=turn_id)


def _queued(world: Any) -> list[str]:
    return [item["content"] for item in world.slot._queue]


def _shown(slot: Any, text: str) -> list[dict[str, Any]]:
    rows = [row for row in slot.messages if row.get("content") == text]
    return [row for row in rows if (row.get("meta") or {}).get("steerState") != "superseded"]


def _entry(item: dict[str, Any]) -> dict[str, Any]:
    """A queue entry without what no two sends share: its ids, its row and when it was sent."""
    own = {"id", "ts", "_responsive_sent", "_responsive_row", "_responsive_row_pos"}
    meta = {
        k: v
        for k, v in item["meta"].items()
        if k not in ("steer_delivery_id", "requeued_steer_row_mid")
    }
    shown = meta.get(SHOWN_ASKS_META_KEY)
    if isinstance(shown, dict):
        meta[SHOWN_ASKS_META_KEY] = {k: v for k, v in shown.items() if k != "before"}
    return {**{k: v for k, v in item.items() if k not in own}, "meta": meta}


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", list(SENDERS))
async def test_it_goes_back_as_an_unread_one_does(world, sender) -> None:
    """The same text, files, sender and rights: the entry is the one an unread message gets."""
    slot = await _begin(world)
    await _type(world, "look here", sender, taken=False)
    chat_runner._requeue_unconsumed_steers(world.state, slot)
    (unread,) = slot._queue
    slot._queue.clear()

    await _type(world, "look here", sender)
    _fail(world)
    (back,) = slot._queue
    assert _entry(back) == _entry(unread)
    assert not back["meta"].get(chat_runner.STEER_POSSIBLY_DELIVERED_META)
    await world.over()
    assert _ends() == [("a", "failed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("early", [True, False], ids=["before-any-text", "after-some-text"])
async def test_the_chat_shows_it_once(world, monkeypatch, early) -> None:
    slot = await _begin(world)
    if not early:
        slot.append("assistant", "Reading the work.", "msg msg-a")
    await _type(world, "look here")
    (row,) = _shown(slot, "look here")
    _fail(world)
    (back,) = slot._queue
    assert back["meta"]["requeued_steer_row_mid"] == row["meta"]["mid"]
    started = _record_the_drain(world, monkeypatch)
    assert await _drain(world)
    assert len(started) == 1 and "look here" in started[0]
    assert len(_shown(slot, "look here")) == 1


@pytest.mark.asyncio
async def test_each_goes_back_once_and_in_order(world) -> None:
    """Two alike among them, and a last one the model had not taken in yet, which the
    chat puts back anyway."""
    slot = await _begin(world)
    slot.queue_append("sent to wait")
    for text in ("one", "same", "same", "two"):
        await _type(world, text)
    await _type(world, "unread", taken=False)
    _fail(world)
    assert _queued(world) == ["one", "same", "same", "two", "unread", "sent to wait"]
    rows = [item["meta"]["requeued_steer_row_mid"] for item in slot._queue[:5]]
    assert rows == [
        row["meta"]["mid"] for row in slot.messages if (row.get("meta") or {}).get("steerState")
    ]
    assert all(item["_directive_owner_origin"] for item in slot._queue[:5])
    # The turn's own hand-off comes next and finds nothing left to put back.
    chat_runner._requeue_unconsumed_steers(world.state, slot)
    assert len(slot._queue) == 6 and slot._pending_steers == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("end", "result"),
    [
        ("stop", "cancelled"),
        ("pause", "cancelled"),
        ("close", "failed"),
        ("time-limit", "incomplete"),
        ("no-retry", "failed"),
        ("completed", "completed"),
    ],
)
async def test_no_other_end_puts_it_back(world, monkeypatch, end, result) -> None:
    slot = await _begin(world)
    await _type(world, "look here")
    if end not in ("no-retry", "completed"):
        world.queue_a_continuation()
    if end in ("stop", "pause"):
        slot._stop_generation += 1
        monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: end == "pause")
    elif end == "close":
        world.state._slots.pop(slot.key)
    previous = TURN_CUT.get()
    TURN_CUT.set(lambda: end == "time-limit")
    try:
        reported = "completed" if end == "completed" else "failed"
        owner_wake.note_turn_end(world.state, slot, reported, actor="gateway", turn_id="first")
    finally:
        TURN_CUT.set(previous)
    assert slot._queue == [] and slot._pending_steers == []
    await world.over()
    assert _ends() == [("a", result)]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["completed", "incomplete"])
async def test_a_turn_that_did_not_fail_has_answered_what_it_took(world, first) -> None:
    """Its continuation fails later: the message is not sent to the model again."""
    slot = await _begin(world)
    await _type(world, "in the first")
    world.drop(world.continue_after(first))
    _fail(world, turn_id="second")
    assert _queued(world) == [] and slot._pending_steers == []
    (row,) = _shown(slot, "in the first")
    assert row["meta"]["steerState"] == chat_delivery.STEER_STATE_CONSUMED
    await world.over()
    assert _ends() == [("a", "failed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["completed", "incomplete"])
async def test_a_continuation_that_fails_puts_back_its_own(world, first) -> None:
    """A message typed into the owner's own turn between the two is that turn's."""
    slot = await _begin(world)
    await _type(world, "in the first")
    more = world.continue_after(first)
    await _type(world, "in the owner's")
    owner_wake.note_turn_end(world.state, slot, "completed", actor="user", turn_id="owners")
    world.drop(more)
    await _type(world, "in the second")
    await _type(world, "in the second too")
    _fail(world, turn_id="second")
    assert _queued(world) == ["in the second", "in the second too"]
    await world.over()
    assert _ends() == [("a", "failed")]


async def _refused(world: Any, text: str) -> None:
    """The chat does not send *text* into the turn: its caller queues it."""
    slot, calls = world.slot, world.slot._acp_client.steer.await_count
    outcome = await chat_delivery.steer_into_running_turn(
        world.state, slot, text, admission=containment_meta(world.state, slot), **_OWNER
    )
    assert outcome == chat_delivery.STEER_UNAVAILABLE
    assert slot._acp_client.steer.await_count == calls and slot._pending_steers == []


@pytest.mark.asyncio
async def test_a_long_turn_keeps_no_more_than_a_turn_may_have_pending(world) -> None:
    """Taken in one at a time, so none is pending when the next is typed. The one past the
    limit waits in the queue, behind those put back, and the next turn has room again."""
    slot = await _begin(world)
    texts = [f"message {n}" for n in range(chat_delivery.MAX_PENDING_STEERS)]
    for text in texts:
        await _type(world, text)
    await _refused(world, "one more")
    slot.queue_append("one more")
    world.drop(world.continue_after("completed"))
    await _type(world, "in the second")
    _fail(world, turn_id="second")
    assert _queued(world) == ["in the second", "one more"]


@pytest.mark.asyncio
async def test_a_full_turn_that_fails_puts_every_message_back(world) -> None:
    slot = await _begin(world)
    texts = [f"message {n}" for n in range(chat_delivery.MAX_PENDING_STEERS)]
    for text in texts:
        await _type(world, text)
    await _refused(world, "one more")
    slot.queue_append("one more")
    _fail(world)
    assert _queued(world) == [*texts, "one more"]


@pytest.mark.asyncio
async def test_a_message_longer_than_a_steer_may_be_is_queued(world) -> None:
    """Only a wake keeps what its turn took in, so only its turn refuses one."""
    slot = await _begin(world)
    await _refused(world, "x" * (MAX_STEERING_TEXT_CHARS + 1))
    await _type(world, "x" * MAX_STEERING_TEXT_CHARS)
    world.end("completed")
    await world.over()
    world.busy()
    await _type(world, "y" * (MAX_STEERING_TEXT_CHARS + 1))
    assert slot._acp_client.steer.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["completed", "failed"])
async def test_its_own_turn_is_no_wakes(world, result) -> None:
    """How it ends is in no ref, and when it fails its retry stays, as for any message."""
    slot = await _begin(world)
    await _type(world, "look here")
    _fail(world)
    await world.over()
    assert _queued(world) == ["look here"]
    slot._queue.clear()
    world.busy()
    if result == "failed":
        world.queue_a_continuation("owners", actor="user")
    owner_wake.note_turn_end(world.state, slot, result, actor="user", turn_id="owners")
    assert _queued(world) == (["again"] if result == "failed" else [])
    slot._queue.clear()
    slot.task.set_result(None)
    slot.task = None
    assert _ends() == [("a", "failed")]
    await _begin(world, "b", turns=2)
    world.end("completed", turn_id="next")
    await world.over()
    assert _ends() == [("a", "failed"), ("b", "completed")]
