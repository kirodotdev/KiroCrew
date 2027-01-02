"""The wait before a chat list is compared (``crew_api_chat_list_events.SETTLE_SECS``).

What is pinned: no list is compared, and no agent file is read for one, before the wait is
over; every list taken meanwhile shares the wait of the first and one read of the model
ids, while who may see a chat is judged for each; a chat that asks the person something
new, a turn's line and the shutdown step end the wait with nothing lost, doubled or out of
order; a grant that ended meanwhile gets nothing. That a question's line ends the wait too is
pinned in ``test_crew_api_question_events.py``, and that a chat's own events do not wait for a
list in ``test_crew_api_chat_events.py``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from test_crew_api_chat_list_events import (  # noqa: F401 -- log, audit, clock, store: fixtures
    OWNER_ID,
    _brief,
    _chat,
    _lines,
    _settle,
    _started,
    _State,
    _World,
    audit,
    clock,
    log,
    store,
)
from test_crew_api_chats import _grant, _row

from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_rows as chat_rows
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The wait itself, read before the ``log`` fixture takes it away.
SETTLE_SECS = list_events.SETTLE_SECS
#: Each status in which a chat asks the person, with the flag of its row.
ASKING = [pair for pair in chat_rows._STATUS_FLAGS if pair[0].startswith("needs_")]


@pytest.fixture
def shipped_wait(log, monkeypatch) -> None:  # noqa: F811
    """The product's own wait."""
    monkeypatch.setattr(list_events, "SETTLE_SECS", SETTLE_SECS)  # flake-ok: none sits it out


@pytest.fixture
def long_wait(log, monkeypatch) -> None:  # noqa: F811
    """A wait no test sits out: it ends where the product or the test ends it."""
    monkeypatch.setattr(list_events, "SETTLE_SECS", FALLBACK_TIMEOUT_SECS)


@pytest.fixture
def model_reads(log, monkeypatch) -> list[int]:  # noqa: F811
    """One entry for each read of the owner's model ids."""
    reads: list[int] = []

    def usable_models() -> list[dict[str, Any]]:
        reads.append(1)
        return [{"id": "kirocrew"}]

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_models.usable_models", usable_models)
    return reads


def _serving(*rows: dict[str, Any]) -> tuple[_World, _State]:
    """A gateway whose book holds *rows* and that kept no model ids."""
    world, book = _started(*rows)
    book.models = None
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    return world, state


def _take(state: _State) -> None:
    list_events.observe(state, state.serialize_slots())


def _kinds(log: InstanceLog) -> list[str]:  # noqa: F811
    return [kind for kind, _data in _brief(_lines(log))]


@pytest.mark.asyncio
async def test_a_list_waits_a_quarter_of_a_second_counted_from_the_first_that_waits(
    log, shipped_wait  # noqa: F811
) -> None:
    _world, state = _serving(_row("c1", 1))
    loop = asyncio.get_running_loop()
    before = loop.time()
    _take(state)
    after = loop.time()
    timer = list_events._WAITING[state].timer
    assert timer is not None and before + 0.25 <= timer.when() <= after + 0.25
    for _ in range(10):
        _take(state)
    assert list_events._WAITING[state].timer is timer and not timer.cancelled()


@pytest.mark.asyncio
async def test_lists_taken_meanwhile_are_compared_together_once_the_wait_is_over(
    log, long_wait, model_reads  # noqa: F811
) -> None:
    world, state = _serving(_row("c1", 1))
    model_reads.clear()
    for number in (2, 3, 4):
        world.put(_row(f"c{number}", number))
        _take(state)
        await _settle(state)
    world.drop("c3")
    list_events.observe_soon(state)
    await _settle(state)
    assert _kinds(log) == [] and model_reads == [] and not state._background_tasks
    list_events._compare_waiting(state)  # what the timer calls
    await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c3"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c4"), "status": "idle"}),
        ("chat.closed", {"chat": _chat("c3")}),
    ]
    assert model_reads == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("status, flag", ASKING)
async def test_a_chat_that_begins_to_ask_the_person_is_reported_at_once(
    log, long_wait, status, flag  # noqa: F811
) -> None:
    world, state = _serving(_row("c1", 1), _row("c2", 2))
    world.put(_row("c2", 2, last_conv_role="assistant"))
    _take(state)
    world.put(_row("c1", 1, **{flag: True}))
    _take(state)
    await _settle(state)
    told = [
        ("chat.updated", {"chat": _chat("c2"), "changed": ["last_speaker"], "status": "idle"}),
        ("chat.updated", {"chat": _chat("c1"), "changed": ["status"], "status": status}),
    ]
    assert _brief(_lines(log)) == told
    # A chat that goes on asking, or stops, leaves the lists their wait.
    world.put(_row("c2", 2))
    _take(state)
    world.put(_row("c1", 1))
    _take(state)
    await _settle(state)
    assert _brief(_lines(log)) == told and not state._background_tasks
    # And the next time it is reported at once again.
    world.put(_row("c1", 1, **{flag: True}))
    _take(state)
    await _settle(state)
    assert [data["status"] for _kind, data in _brief(_lines(log))][2:] == ["idle", "idle", status]


@pytest.mark.asyncio
async def test_a_chat_that_asks_again_or_something_else_is_reported_at_once(
    log, long_wait  # noqa: F811
) -> None:
    """A long list comes about once a second, so none need say that the chat had its answer."""
    world, state = _serving(_row("c1", 1))
    told, minute = [], 0
    for status, flag in ASKING:
        for again in (0, 1):
            minute += again  # Only asking again moves the chat's activity.
            activity = f"2026-12-01T11:{minute:02d}:00+00:00"
            world.put(_row("c1", 1, last_activity_ts=activity, **{flag: True}))
            _take(state)
            await _settle(state)
            told.append(status)
            assert [data["status"] for _kind, data in _brief(_lines(log))] == told


@pytest.mark.asyncio
@pytest.mark.parametrize("line", ["chat.turn.started", "chat.turn.completed"])
async def test_a_turns_line_ends_the_wait_and_follows_the_lists_that_waited(
    log, long_wait, model_reads, line  # noqa: F811
) -> None:
    world, state = _serving(_row("c1", 1))
    model_reads.clear()
    world.put(_row("c1", 1, running=True))
    _take(state)
    ended = list_events._WAITING[state].timer
    if line == "chat.turn.started":
        list_events.publish_turn_started(state, world.slots["c1"], 4)
    else:
        turn_events.publish_chat_turn_end(state, world.slots["c1"], 4, "completed")
    world.put(_row("c1", 1))
    _take(state)
    await _settle(state)
    # The list taken after the turn's line has a wait of its own, all of it.
    assert _kinds(log) == ["chat.updated", line] and model_reads == [1]
    assert ended is not None and ended.cancelled()
    list_events._compare_waiting(state)
    await _settle(state)
    assert _kinds(log) == ["chat.updated", line, "chat.updated"]
    assert [data.get("status") for _kind, data in _brief(_lines(log))][::2] == ["running", "idle"]


@pytest.mark.asyncio
async def test_the_shutdown_step_writes_the_lists_that_wait_and_keeps_them_in_the_book(
    log, long_wait, tmp_path  # noqa: F811
) -> None:
    world, state = _serving(_row("c1", 1))
    world.put(_row("c2", 2))
    _take(state)
    app = web.Application()
    app[events.CONVERSATIONS_KEY] = SimpleNamespace(events=InstanceLog(), instance=log)
    app["state"] = state
    await events.close_event_waits(app)
    world.put(_row("c3", 3))
    _take(state)
    assert list_events._WAITING[state].timer is None
    # A clean stop: the next gateway serves every cursor and compares with this book.
    assert _brief(_lines(InstanceLog(directory=log.directory))) == [
        ("chat.created", {"chat": _chat("c2"), "status": "idle"})
    ]
    kept = json.loads((tmp_path / list_events.BOOK_FILE).read_text(encoding="utf-8"))
    assert set(kept) == {_chat("c1"), _chat("c2")}


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["paused", "revoked"])
async def test_a_grant_that_ends_while_a_list_waits_gets_nothing(
    log, long_wait, store, clock, ended  # noqa: F811
) -> None:
    store._instance_events = log
    grant = _grant(store, clock)["grant_id"]
    world, state = _serving(_row("c1", 1))
    world.put(_row("c2", 2))
    _take(state)
    if ended == "paused":
        store.update(grant, pause=True, bots=None, caller=OWNER_ID)
    else:
        assert store.revoke_grant(grant, caller=OWNER_ID)
    list_events._compare_waiting(state)
    await _settle(state)
    assert _kinds(log)[-1] == "chat.created"
    assert not (log.directory / f"{grant}.jsonl").exists()


@pytest.mark.asyncio
async def test_lists_past_the_cap_in_one_wait_are_dropped_and_every_reader_resyncs(
    log, long_wait  # noqa: F811
) -> None:
    world, state = _serving(_row("c1", 1))
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    for change in range(list_events.QUEUE_MAX + 5):
        world.put(_row("c1", 1, title=f"Title {change}"))
        _take(state)
    waiting = list_events._WAITING[state]
    # The newest list waits; only the mark that makes the readers resync is on the chain.
    assert (len(waiting.items), len(state._background_tasks)) == (1, 1)
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, cursor, 100)
    refetched = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    list_events._compare_waiting(state)
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, refetched, 100)
    assert not waiting.items and not waiting.overflow
    newest = list_events._build(list_events._Book(), OWNER_ID, world.rows, world.slots)
    assert list_events._BOOKS[state].rows == newest


def test_only_the_model_ids_are_kept_from_one_comparison_to_the_next(
    log, shipped_wait, model_reads, monkeypatch  # noqa: F811
) -> None:
    time = ManualClock()
    time.install(monkeypatch, list_events)
    shared = [False]
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: shared[0])
    world, book = _World(_row("c1", 1)), list_events._Book()
    world.compare(book)
    shared[0] = True  # Shared Crew lists no chat whose creator nobody recorded.
    world.compare(book)
    assert _kinds(log) == ["chat.created", "chat.closed"] and model_reads == [1]
    time.advance(SETTLE_SECS)
    world.compare(book)
    assert model_reads == [1, 1]


def test_the_model_ids_serve_from_the_end_of_a_read_that_takes_longer_than_they_do(
    log, shipped_wait, monkeypatch  # noqa: F811
) -> None:
    time = ManualClock()
    time.install(monkeypatch, list_events)
    reads: list[int] = []

    def usable_models() -> list[dict[str, Any]]:
        reads.append(1)
        time.advance(SETTLE_SECS)
        return [{"id": "kirocrew"}]

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_models.usable_models", usable_models)
    world, book = _World(_row("c1", 1)), list_events._Book()
    world.compare(book)
    world.compare(book)
    assert reads == [1]
