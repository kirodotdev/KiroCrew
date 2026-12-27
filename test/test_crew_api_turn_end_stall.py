"""Turns that end while a write of the Crew API's event stream hangs.

A write holds ``RETENTION_LOCK`` until the disk answers. Here a thread holds that lock
instead, the loop's default executor has few threads, and more turns end than it has:
other work still gets a thread, the lines that wait are bounded, and a reader that
missed one is told to resync once the disk is back.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import test_crew_api_chat_turn_events as kit
import test_crew_api_chats as chats_kit
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from test_crew_api_chats import OWNER, _as_app, _grant, _list, _request, _row
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK
from kiro_crew.testing.wait import async_wait_until, await_until

audit, clock, store, log = kit.audit, kit.clock, kit.store, kit.log
world = chats_kit.world

#: The loop's default executor in these tests, and the turns that end: more than it has.
THREADS = 4
TURNS = 3 * THREADS


@pytest_asyncio.fixture
async def few_threads() -> AsyncIterator[None]:
    pool = ThreadPoolExecutor(max_workers=THREADS)
    asyncio.get_running_loop().set_default_executor(pool)
    yield
    pool.shutdown(wait=False)


@contextlib.contextmanager
def _held(lock: Any) -> Iterator[None]:
    """*lock* held by another thread, as a write that hangs holds it."""
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with lock:
            locked.set()
            release.wait()

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert locked.wait(10)
        yield
    finally:
        release.set()
        holder.join(10)


def _end_turns(state: Any, turns: range) -> list[Any]:
    return [
        turn_events.publish_chat_turn_end(state, state.slot, turn, "completed") for turn in turns
    ]


async def _settle() -> None:
    while turn_events._PENDING_WRITES:
        await await_until(asyncio.gather(*turn_events._PENDING_WRITES))
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("row", ["listed", "unreadable"])
@pytest.mark.parametrize("held", ["stream", "grants"])
async def test_turns_that_end_while_a_lock_is_held_leave_threads_for_other_work(
    log, store, clock, few_threads, held, row
) -> None:
    _grant(store, clock)
    state: Any = kit._State(_row("c1", 1) if row == "listed" else KeyError("row"))
    with _held(RETENTION_LOCK if held == "stream" else la._LOCK):
        _end_turns(state, range(1, TURNS + 1))
        # Each task ran up to the lock it waits for before this one asks for a thread.
        await asyncio.sleep(0)
        other = asyncio.get_running_loop().run_in_executor(None, lambda: "answered")
        assert await await_until(other) == "answered"
    await _settle()


@pytest.mark.asyncio
async def test_a_stall_below_the_bound_loses_no_line(log, store, clock, few_threads) -> None:
    grant = _grant(store, clock)["grant_id"]
    state: Any = kit._State(_row("c1", 1))
    with _held(RETENTION_LOCK):
        _end_turns(state, range(1, TURNS + 1))
    await _settle()
    for key in (OWNER_STREAM, grant):
        assert [line["data"]["turn"] for line in kit._lines(log, key)] == [*range(1, TURNS + 1)]


@pytest.mark.asyncio
async def test_past_the_bound_ends_are_dropped_and_every_reader_resyncs_once(
    log, store, clock, few_threads, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(list_events, "QUEUE_MAX", 5)
    grant = _grant(store, clock)["grant_id"]
    state: Any = kit._State(_row("c1", 1))
    _end_turns(state, range(1, 2))
    await _settle()
    cursors = {key: log.events_after(key, None, 0)["latest_seq"] for key in (OWNER_STREAM, grant)}

    with _held(RETENTION_LOCK):
        tasks = _end_turns(state, range(2, 40))
        assert [task is not None for task in tasks] == [True] * 5 + [False] * 33
        # The lines up to the bound, and the one mark after them.
        assert len(turn_events._PENDING_WRITES) == 6
    await _settle()
    assert [r.getMessage() for r in caplog.records if "queue overflow" in r.getMessage()] == [
        "Crew API chat turn event queue overflow: events are dropped"
    ]
    for key, cursor in cursors.items():
        with pytest.raises(Resync):
            log.events_after(key, cursor, 100)

    # The reader reads the chat list again and goes on from the newest number.
    cursors = {key: log.events_after(key, None, 0)["latest_seq"] for key in cursors}
    _end_turns(state, range(40, 42))
    await _settle()
    for key, cursor in cursors.items():
        page = log.events_after(key, cursor, 100)["events"]
        assert [line["data"]["turn"] for line in page] == [40, 41]


@pytest.mark.asyncio
async def test_the_other_lines_of_a_turn_count_too(log, store, monkeypatch) -> None:
    monkeypatch.setattr(list_events, "QUEUE_MAX", 4)
    written: list[int | None] = []
    monkeypatch.setattr(list_events, "_turn", lambda *args: written.append(args[-1]))
    state: Any = kit._State(_row("c1", 1))
    list_events.serve(state)
    stalled = asyncio.Event()
    list_events._chain(state, stalled.wait, on_loop=True)
    for turn in range(1, 9):
        list_events.publish_turn_started(state, state.slot, turn)
        _end_turns(state, range(turn, turn + 1))
    # The stalled write, four lines (turn 1's three and turn 2's start) and the mark.
    assert len(turn_events._PENDING_WRITES) == 1 + 4 + 1
    stalled.set()
    await _settle()
    assert written == [1, None, 2]
    assert not list_events.turn_lines(state).dropped


@pytest.mark.asyncio
async def test_who_receives_a_line_is_judged_while_the_write_before_it_hangs(
    log, store, clock, few_threads, monkeypatch
) -> None:
    paused = _grant(store, clock)["grant_id"]
    active = _grant(store, clock)["grant_id"]
    revoked = _grant(store, clock)["grant_id"]
    store.update(paused, pause=True, bots=None, caller=OWNER)
    judged: list[Any] = []
    recipients = turn_events._recipients

    def recorded(*args: Any) -> Any:
        judged.append(recipients(*args))
        return judged[-1]

    monkeypatch.setattr(turn_events, "_recipients", recorded)
    state: Any = kit._State(_row("c1", 1))
    with _held(RETENTION_LOCK):
        _end_turns(state, range(1, TURNS + 1))
        await async_wait_until(lambda: len(judged) == TURNS)
        # The owner changes who may list the chat after the turns ended.
        store.resume(paused, caller=OWNER)
        store.update(active, pause=True, bots=None, caller=OWNER)
        store.revoke_grant(revoked, caller=OWNER)
    await _settle()
    assert kit._lines(log, paused) == []
    assert len(kit._lines(log, active)) == TURNS
    assert kit._files(log, revoked) == []


@pytest.mark.asyncio
async def test_a_revoke_or_a_hidden_chat_before_the_write_shows_no_reader_more(
    log, store, clock, few_threads, monkeypatch
) -> None:
    """Two turns end, then the owner revokes one grant and hides the chat, all while the
    write hangs. The revoked grant is left no file. The other readers get the turns that
    ended while the chat was listed, and none that ended after it was hidden."""
    revoked = _grant(store, clock)["grant_id"]
    kept = _grant(store, clock)["grant_id"]
    judged: list[list[str]] = []
    readers = store.chat_list_readers

    def recorded() -> list[str]:
        judged.append(readers())
        return judged[-1]

    monkeypatch.setattr(store, "chat_list_readers", recorded)
    state: Any = kit._State(_row("c1", 1))
    with _held(RETENTION_LOCK):
        _end_turns(state, range(1, 3))
        await async_wait_until(lambda: len(judged) == 2)
        assert all(revoked in grants for grants in judged)
        assert store.revoke_grant(revoked, caller=OWNER)
        state._row = _row("c1", 1, memory_mode="incognito")
        _end_turns(state, range(3, 5))
    await _settle()
    assert kit._files(log, revoked) == []
    for key in (OWNER_STREAM, kept):
        assert [line["data"]["turn"] for line in kit._lines(log, key)] == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["connected", "away", "new"])
async def test_a_reader_whose_turn_end_was_dropped_learns_that_the_turn_is_over(
    log, store, clock, world, few_threads, monkeypatch, reader
) -> None:
    """*connected* holds a stream open through the stall, *away* comes back after it with
    the cursor it had, and *new* first connects after it."""
    monkeypatch.setattr(list_events, "QUEUE_MAX", 2)
    tokens = _grant(store, clock)
    grant = tokens["grant_id"]
    state: Any = kit._State(_row("c1", 1))
    _end_turns(state, range(1, 2))
    await _settle()
    world.rows[0]["running"] = True

    async def status() -> str:
        code, body, _ = await _list(_as_app(_request(world), store, tokens))
        assert code == 200
        [chat] = [row for row in body["data"] if row["id"] == kit._chat_id(_row("c1", 1))]
        return chat["status"]

    assert await status() == "running"
    cursor = log.events_after(grant, None, 0)["latest_seq"]
    stream = events._instance_stream(SimpleNamespace(instance=log), grant, None)
    if reader == "connected":
        assert stream.read(grant, cursor, 10)["events"] == []

    with _held(RETENTION_LOCK):
        assert _end_turns(state, range(2, 6))[-1] is None
        world.rows[0]["running"] = False
    await _settle()

    if reader != "new":
        if reader == "away":
            stream = events._instance_stream(SimpleNamespace(instance=log), grant, None)
        with pytest.raises(Resync) as resync:
            stream.read(grant, cursor, 10)
        cursor = resync.value.latest_seq
    else:
        # A reader with no cursor starts at the newest number and reads the chat list.
        stream = events._instance_stream(SimpleNamespace(instance=log), grant, None)
        cursor = stream.read(grant, None, 10)["latest_seq"]
    assert await status() == "idle"
    # From there it misses nothing.
    _end_turns(state, range(6, 7))
    await _settle()
    assert [line["data"]["turn"] for line in stream.read(grant, cursor, 10)["events"]] == [6]


@pytest.mark.asyncio
async def test_grants_skipped_during_a_stall_resync_once_their_record_reads_again(
    log, store, clock, few_threads, monkeypatch
) -> None:
    grant = _grant(store, clock)["grant_id"]
    state: Any = kit._State(_row("c1", 1))
    asked = threading.Event()

    def unreadable() -> list[str]:
        asked.set()
        raise ValueError("record")

    with _held(RETENTION_LOCK):
        with monkeypatch.context() as patch:
            patch.setattr(store, "chat_list_readers", unreadable)
            _end_turns(state, range(1, 2))
            await async_wait_until(asked.is_set)
    await _settle()
    assert [line["data"]["turn"] for line in kit._lines(log)] == [1]
    with pytest.raises(Resync):
        kit._instance_read(log, grant, 0)


@pytest.mark.asyncio
async def test_a_stop_during_a_full_stall_leaves_every_reader_to_resync(
    log, store, clock, few_threads, monkeypatch
) -> None:
    monkeypatch.setattr(list_events, "QUEUE_MAX", 2)
    monkeypatch.setattr(turn_events, "DRAIN_TIMEOUT_SECS", 0)
    grant = _grant(store, clock)["grant_id"]
    turn_events._open_streams()
    state: Any = kit._State(_row("c1", 1))
    with _held(RETENTION_LOCK):
        _end_turns(state, range(1, TURNS + 1))
        await await_until(asyncio.create_task(events.close_event_waits(kit._shutdown_app(log))))
        for key in (OWNER_STREAM, grant):
            assert log._open_path(key).exists()
    await _settle()
    after = kit._next_gateway(log)
    for key in (OWNER_STREAM, grant):
        with pytest.raises(Resync):
            after.events_after(key, 0, 10)
