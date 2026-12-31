"""A burst of single-note changes shares the notifications-file rewrites.

A day's clear sends one DELETE per note and a cron chat acks each unread result on
its own, so many rewrites queue on the lock at once. One that is still waiting when
another change arrives already covers it: its snapshot is taken once the lock is
held. Counts calls to the coordinator's rewrite, not file writes, so Windows counts
the same.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from kiro_crew.config import config_history
from kiro_crew.dashboard.state import DashboardState, _load_notifications
from kiro_crew.dashboard.state_parts.notification_log import _MAX_PERSISTED_NOTIFICATIONS
from kiro_crew.notifications import config_history_note
from kiro_crew.notifications.bus import NotificationPayload
from kiro_crew.testing.wait import (
    async_wait_until,
    await_until,
    default_timeout,
    finished,
    until_parked,
)

pytestmark = pytest.mark.asyncio

# Below the cap, at it, and past it, where the log trims the oldest notes first.
_SIZES = [
    _MAX_PERSISTED_NOTIFICATIONS // 4,
    _MAX_PERSISTED_NOTIFICATIONS,
    _MAX_PERSISTED_NOTIFICATIONS + 1,
]


def _make_state(monkeypatch, tmp_path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    # Deletes and acks name a note by its timestamp, so every seeded note gets its
    # own: a coarse host clock would stamp two pushes alike.
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ticks = itertools.count()
    clock = MagicMock()
    clock.now.side_effect = lambda tz=None: start + timedelta(seconds=next(ticks))
    monkeypatch.setattr("kiro_crew.notifications.bus.datetime", clock)
    return DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(),
        lessons=MagicMock(),
        start_time=0.0,
    )


async def _seed(state: DashboardState, pushed: int) -> list[str]:
    for i in range(pushed):
        state.notification_bus.push(
            NotificationPayload(
                source="system",
                channel="system.agent",
                title=f"run {i} finished",
                body="done",
            )
        )
        persist = state.last_notification_persist
        assert persist is not None
        assert await await_until(persist, what=f"note {i} was appended")
    return [note["ts"] for note in state._notification_log]


def _count_rewrites(state: DashboardState) -> list[int]:
    coordinator = state._notification_coordinator
    inner = coordinator._rewrite_all
    calls = [0]

    def counted(rows):
        calls[0] += 1
        return inner(rows)

    coordinator._rewrite_all = counted
    return calls


def _gate_first_rewrite(
    state: DashboardState,
) -> tuple[list[list[str]], asyncio.Event, threading.Event]:
    """Hold the first rewrite in the executor until released; record each write's rows."""
    coordinator = state._notification_coordinator
    inner = coordinator._rewrite_all
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    written: list[list[str]] = []

    def gated(rows):
        written.append([row["ts"] for row in rows])
        if len(written) == 1:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(default_timeout()), "the first rewrite was never released"
        return inner(rows)

    coordinator._rewrite_all = gated
    return written, entered, release


async def _release_and_settle(release: threading.Event, callers: list[asyncio.Task]) -> list:
    """Release the gate, then wait for every caller under the lost-run bound.

    A test body that failed has cancelled its callers first, so this returns at once
    instead of spending a second bound behind the one that expired.
    """
    release.set()
    return await finished(
        asyncio.gather(*callers, return_exceptions=True), what="every caller returned"
    )


@pytest.mark.parametrize("pushed", _SIZES)
async def test_a_burst_of_deletes_shares_its_rewrites(monkeypatch, tmp_path, pushed):
    state = _make_state(monkeypatch, tmp_path)
    held = await _seed(state, pushed)
    rewrites = _count_rewrites(state)

    removed = await finished(
        asyncio.gather(*(state.delete_notification(ts) for ts in held)),
        what="every delete returned",
    )

    assert all(removed)
    assert state._notification_log == []
    assert _load_notifications() == []
    assert rewrites[0] <= 2, (
        f"{len(held)} deletes in flight together rewrote the notifications file"
        f" {rewrites[0]} times; a rewrite still waiting for the lock covers every later one"
    )


@pytest.mark.parametrize("pushed", _SIZES)
async def test_a_burst_of_acks_shares_its_rewrites(monkeypatch, tmp_path, pushed):
    state = _make_state(monkeypatch, tmp_path)
    held = await _seed(state, pushed)
    rewrites = _count_rewrites(state)

    acked = await finished(
        asyncio.gather(*(state.ack_notification(ts) for ts in held)), what="every ack returned"
    )

    assert all(acked)
    on_disk = _load_notifications()
    assert [note["ts"] for note in on_disk] == held
    assert all(note.get("acked") for note in on_disk)
    assert rewrites[0] <= 2, (
        f"{len(held)} acks in flight together rewrote the notifications file"
        f" {rewrites[0]} times; a rewrite still waiting for the lock covers every later one"
    )


async def test_a_change_after_the_snapshot_gets_a_rewrite_of_its_own(monkeypatch, tmp_path):
    state = _make_state(monkeypatch, tmp_path)
    held = await _seed(state, 10)
    written, entered, release = _gate_first_rewrite(state)
    callers: list[asyncio.Task] = []
    try:
        callers.append(asyncio.create_task(state.delete_notification(held[0])))
        await await_until(entered, what="the first rewrite took its snapshot")
        callers.append(asyncio.create_task(state.delete_notification(held[1])))
        await until_parked(state._notification_coordinator._rewrite_lock())
    except BaseException:
        for caller in callers:
            caller.cancel()
        raise
    finally:
        settled = await _release_and_settle(release, callers)

    assert settled == [True, True]
    assert written == [held[1:], held[2:]]
    assert [note["ts"] for note in _load_notifications()] == held[2:]


async def test_the_last_of_two_changes_to_one_note_is_the_one_made(monkeypatch, tmp_path):
    state = _make_state(monkeypatch, tmp_path)
    held = await _seed(state, 3)
    frames: list[tuple[str, str]] = []
    monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: frames.append((kind, data["ts"])))
    rewrites = _count_rewrites(state)

    changed = await finished(
        asyncio.gather(
            state.ack_notification(held[0]),
            state.unack_notification(held[0]),
            state.delete_notification(held[1]),
            # A note on its way out is not brought back by a later mark.
            state.ack_notification(held[1]),
            state.ack_notification(held[2]),
        ),
        what="every change returned",
    )

    assert all(changed)
    assert rewrites[0] == 1
    expected = [(held[0], False), (held[2], True)]
    assert [(n["ts"], n.get("acked")) for n in state._notification_log] == expected
    assert [(n["ts"], n.get("acked")) for n in _load_notifications()] == expected
    assert frames == [
        ("notification_unack", held[0]),
        ("notification_dismiss", held[1]),
        ("notification_ack", held[2]),
    ]


async def test_a_cancelled_caller_does_not_drop_the_rewrite_others_joined(monkeypatch, tmp_path):
    state = _make_state(monkeypatch, tmp_path)
    held = await _seed(state, 10)
    written, entered, release = _gate_first_rewrite(state)
    callers: list[asyncio.Task] = []
    try:
        callers.append(asyncio.create_task(state.delete_notification(held[0])))
        await await_until(entered, what="the blocking rewrite took its snapshot")
        callers.append(asyncio.create_task(state.delete_notification(held[1])))
        await until_parked(state._notification_coordinator._rewrite_lock())
        callers.append(asyncio.create_task(state.delete_notification(held[2])))
        await async_wait_until(
            lambda: held[2] in state._notification_coordinator._queued_rewrite[1]
        )
        callers[1].cancel()
    except BaseException:
        for caller in callers:
            caller.cancel()
        raise
    finally:
        settled = await _release_and_settle(release, callers)

    blocked, started, joined = settled
    assert isinstance(started, asyncio.CancelledError)
    assert blocked is True and joined is True
    assert written == [held[1:], held[3:]]
    assert [note["ts"] for note in _load_notifications()] == held[3:]


# ── the config-history note is stored read and resolved together ──


async def _open_history_note(state: DashboardState, monkeypatch) -> dict:
    """Raise the note, then let a copy be kept again, so the next sync resolves it."""
    config_history.note_failure(OSError(28, "No space left on device"))
    await config_history_note.publish(state)
    [note] = [n for n in state._notification_log if config_history_note.NOTE_KEY in n]
    monkeypatch.setattr(config_history, "_failure", None)
    monkeypatch.setattr(config_history, "_writes_land", True)
    return note


def _history_rows(state: DashboardState) -> list[tuple[bool, bool]]:
    """Record, as each write happens, the note's (read, resolved) in the log it stores."""
    coordinator = state._notification_coordinator
    inner = coordinator._rewrite_all
    stored: list[tuple[bool, bool]] = []

    def recorded(rows):
        key = config_history_note.NOTE_KEY
        for row in json.loads(json.dumps(rows)):
            if key in row:
                stored.append((bool(row.get("acked")), row[key]["resolved"]))
        return inner(rows)

    coordinator._rewrite_all = recorded
    return stored


def _on_disk(ts: str) -> tuple[bool, bool]:
    [row] = [row for row in _load_notifications() if row["ts"] == ts]
    return bool(row.get("acked")), row[config_history_note.NOTE_KEY]["resolved"]


@pytest.mark.parametrize("ahead", ["running", "waiting"])
async def test_no_stored_log_holds_the_note_half_resolved(monkeypatch, tmp_path, ahead):
    """Another note's change is being written, or waits for the lock ahead of the sync's ack."""
    state = _make_state(monkeypatch, tmp_path)
    others = await _seed(state, 2)
    note = await _open_history_note(state, monkeypatch)
    stored = _history_rows(state)
    _written, entered, release = _gate_first_rewrite(state)
    lock = state._notification_coordinator._rewrite_lock()
    callers: list[asyncio.Task] = []
    try:
        callers.append(asyncio.create_task(state.ack_notification(others[0])))
        await await_until(entered, what="the other note's write is running")
        if ahead == "waiting":
            # Not a rewrite the sync's ack can join: it takes its own snapshot of the log.
            callers.append(
                asyncio.create_task(
                    state.clear_visible_notifications(lambda n: n["ts"] != others[1])
                )
            )
            await until_parked(lock)
        callers.append(asyncio.create_task(config_history_note.publish(state)))
        await until_parked(lock, count=2 if ahead == "waiting" else 1)
    except BaseException:
        for caller in callers:
            caller.cancel()
        raise
    finally:
        settled = await _release_and_settle(release, callers)

    assert not [r for r in settled if isinstance(r, BaseException)], settled
    # A gateway that stops after any one write finds the note unread and open, or read and
    # resolved: never resolved but unread, which no later sync would read.
    assert set(stored) <= {(False, False), (True, True)}, stored
    assert stored[-1] == (True, True)
    assert _on_disk(note["ts"]) == (True, True)
    assert (note["acked"], note[config_history_note.NOTE_KEY]["resolved"]) == (True, True)


@pytest.mark.parametrize("read", [False, True], ids=["unread", "read by the owner"])
async def test_a_failed_write_leaves_the_note_open_and_the_next_sync_saves_it(
    monkeypatch, tmp_path, read
):
    state = _make_state(monkeypatch, tmp_path)
    note = await _open_history_note(state, monkeypatch)
    if read:
        assert await state.ack_notification(note["ts"])
    coordinator = state._notification_coordinator
    inner = coordinator._rewrite_all
    coordinator._rewrite_all = lambda rows: False
    await config_history_note.publish(state)
    key = config_history_note.NOTE_KEY
    assert (bool(note.get("acked")), note[key]["resolved"]) == (read, False)
    assert _on_disk(note["ts"]) == (read, False)

    coordinator._rewrite_all = inner
    await config_history_note.publish(state)
    # Also a note the owner already read gets its record saved.
    assert _on_disk(note["ts"]) == (True, True)
    assert (note["acked"], note[key]["resolved"]) == (True, True)


@pytest.mark.parametrize("read", [True, False], ids=["ack", "unack"])
async def test_the_owners_click_that_joins_the_sync_keeps_resolved(monkeypatch, tmp_path, read):
    state = _make_state(monkeypatch, tmp_path)
    others = await _seed(state, 1)
    note = await _open_history_note(state, monkeypatch)
    _written, entered, release = _gate_first_rewrite(state)
    coordinator = state._notification_coordinator

    def queued() -> dict:
        return coordinator._queued_rewrite[1] if coordinator._queued_rewrite else {}

    callers: list[asyncio.Task] = []
    try:
        callers.append(asyncio.create_task(state.ack_notification(others[0])))
        await await_until(entered, what="the other note's write is running")
        callers.append(asyncio.create_task(config_history_note.publish(state)))
        await async_wait_until(lambda: queued().get(note["ts"]) is not None)
        click = state.ack_notification if read else state.unack_notification
        callers.append(asyncio.create_task(click(note["ts"])))
        await async_wait_until(lambda: queued()[note["ts"]]["acked"] is read)
    except BaseException:
        for caller in callers:
            caller.cancel()
        raise
    finally:
        settled = await _release_and_settle(release, callers)

    assert settled == [True, None, True]
    assert _on_disk(note["ts"]) == (read, True)
    assert (note["acked"], note[config_history_note.NOTE_KEY]["resolved"]) == (read, True)
