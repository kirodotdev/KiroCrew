"""With the Runtime Fabric on, a burst of turns over many chats loses no event of the Crew
API's chat list.

The bursts run over a writer that is held, so every line waits, and are read back from a
real instance log.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_chat_list_edits_fabric import kit  # noqa: F401 -- a fixture
from test_crew_api_chat_list_events import (  # noqa: F401 -- log is a fixture
    _chat,
    _settle,
    _started,
    _State,
    log,
)
from test_crew_api_chats import _row

from kiro_crew import fabric_slots_push
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_list_fabric as fabric
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _fleet(count: int) -> tuple[_State, list[str]]:
    """A state with *count* open chats every reader has been told."""
    keys = [f"chat-{n}" for n in range(count)]
    world, book = _started(*(_row(key, 1) for key in keys))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    return state, keys


def _stall(state: Any) -> asyncio.Event:
    """Hold *state*'s writer as a disk that does not answer does, until the event is set."""
    back = asyncio.Event()
    list_events._chain(state, back.wait, on_loop=True)
    return back


def _start(state: Any, key: str, turn: int = 1) -> None:
    list_events.publish_turn_started(state, state._slots[key], turn)


def _end(state: Any, key: str, turn: int = 1) -> bool:
    """End the turn; whether its line has a place."""
    slot = state._slots[key]
    return turn_events.publish_chat_turn_end(state, slot, turn, "completed") is not None


def _told(log: Any) -> dict[str, list[str]]:  # noqa: F811 -- the fixture's value
    """What the owner's reader is told of each chat, in order. Raises ``Resync`` when a
    line was lost."""
    told: dict[str, list[str]] = {}
    seq = 0
    while lines := log.events_after(OWNER_STREAM, seq, 1000)["events"]:
        for line in lines:
            told.setdefault(line["data"]["chat"], []).append(line["type"])
        seq = lines[-1]["seq"]
    return told


STARTED, ENDED = "chat.turn.started", "chat.turn.completed"


@pytest.fixture
def four_places(monkeypatch) -> None:
    """Four places for each open chat, so a few lines fill them."""
    monkeypatch.setattr(list_events, "QUEUE_MAX", 4)
    monkeypatch.setattr(fabric, "SHARED_BY", 1)


@pytest.mark.asyncio
async def test_a_burst_over_many_chats_loses_no_start_and_no_end(log) -> None:  # noqa: F811
    """Every chat has the places of two turns, as ``SHARED_BY`` says."""
    state, keys = _fleet(100)
    back = _stall(state)
    for turn in (1, 2):
        for key in keys:
            _start(state, key, turn)
        assert all([_end(state, key, turn) for key in keys])
    back.set()
    await _settle(state)
    assert _told(log) == {_chat(key): [STARTED, ENDED] * 2 for key in keys}


@pytest.mark.asyncio
async def test_a_few_chats_have_mains_places_all_the_same(log) -> None:  # noqa: F811
    state, (key, _other) = _fleet(2)
    back = _stall(state)
    turns = range(1, list_events.QUEUE_MAX // 3 + 1)  # three lines a turn
    assert all([_start(state, key, turn) or _end(state, key, turn) for turn in turns])
    back.set()
    await _settle(state)
    assert _told(log) == {_chat(key): [STARTED, ENDED] * len(turns)}


@pytest.mark.asyncio
async def test_a_chat_that_closes_leaves_its_place_to_the_lines_that_wait(
    log, four_places  # noqa: F811
) -> None:
    state, keys = _fleet(6)
    back = _stall(state)
    for key in keys:
        _start(state, key)
        assert _end(state, key), f"{key}'s end has no place"
        state.world.drop(key)
    back.set()
    await _settle(state)
    assert _told(log) == {_chat(key): [STARTED, ENDED] for key in keys}


@pytest.mark.asyncio
async def test_the_lines_that_wait_are_bounded_by_the_chats_that_were_open(
    log, four_places, caplog  # noqa: F811
) -> None:
    state, keys = _fleet(3)
    back = _stall(state)
    taken = [_start(state, keys[0], turn) or _end(state, keys[0], turn) for turn in range(1, 9)]
    # Three lines a turn, four places a chat: one chat may use the places of the others.
    assert taken == [True] * 4 + [False] * 4
    assert list_events.turn_lines(state).queued == 12
    back.set()
    await _settle(state)
    assert caplog.text.count("Crew API chat turn event queue overflow") == 1
    with pytest.raises(Resync):
        _told(log)

    # With the writer back the places are those of the chats open now.
    for key in keys[1:]:
        state.world.drop(key)
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    back = _stall(state)
    taken = [_start(state, keys[0], turn) or _end(state, keys[0], turn) for turn in range(9, 12)]
    assert taken == [True, False, False]
    back.set()
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, cursor, 100)


@pytest.mark.asyncio
async def test_after_a_drop_no_line_is_taken_until_none_waits(
    log, four_places  # noqa: F811
) -> None:
    """One mark is behind the lines that waited at the first drop. A line taken after it, and
    a second drop, would be a loss no reader is told of."""
    state, keys = _fleet(2)
    first = _stall(state)
    _start(state, keys[0])
    assert _end(state, keys[0])
    second = _stall(state)
    taken = [_start(state, keys[1], turn) or _end(state, keys[1], turn) for turn in range(1, 4)]
    assert taken == [True, False, False]
    first.set()
    lines = list_events.turn_lines(state)
    await async_wait_until(lambda: lines.queued < 8, describe=lambda: lines.queued)
    assert lines.queued and not _end(state, keys[0], 2)
    second.set()
    await _settle(state)
    with pytest.raises(Resync):
        _told(log)
    assert _end(state, keys[0], 3)
    await _settle(state)


@pytest.mark.asyncio
async def test_a_burst_of_workers_that_are_named_end_and_close_tells_everything(
    kit, four_places, monkeypatch  # noqa: F811
) -> None:
    """The list grows past the length its edits are told by row from, and gets short again,
    while the writer stands still."""
    monkeypatch.setattr(fabric_slots_push, "_SLICED_PASS_MIN_ROWS", 10)
    workers = [f"worker-{n}" for n in range(20)]
    back = _stall(kit.state)
    for key in workers:
        kit.open(key)
        kit.rename(key, f"The task of {key}")
        await asyncio.sleep(0)  # flake-ok: one edit a loop step; what it queues waits
        _start(kit.state, key)
    for key in workers:
        assert _end(kit.state, key)
        kit.close(key)
        await asyncio.sleep(0)  # flake-ok: one edit a loop step; what it queues waits
    back.set()
    told: dict[str, list[str]] = {}
    for kind, data in await kit.told():
        told.setdefault(data["chat"], []).append(kind)
    assert told == {_chat(key): ["chat.created", STARTED, ENDED, "chat.closed"] for key in workers}


@pytest.mark.asyncio
async def test_off_the_lines_of_all_chats_share_one_bound(
    log, four_places, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    state, keys = _fleet(3)
    back = _stall(state)
    for key in keys:
        _start(state, key)
    assert [_end(state, key) for key in keys] == [False, False, False]
    assert list_events.turn_lines(state).queued == 4
    back.set()
    await _settle(state)
