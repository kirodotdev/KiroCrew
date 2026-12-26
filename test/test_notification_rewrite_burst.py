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
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState, _load_notifications
from kiro_crew.dashboard.state_parts.notification_log import _MAX_PERSISTED_NOTIFICATIONS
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
