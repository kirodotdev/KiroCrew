"""Two notes pushed inside one host clock tick each keep their own ``ts``.

``NotificationBus.push`` stamps ``ts``, the note's store id: the bell's delete, ack
and unack routes, the ``notification_dismiss`` frame and the open tab's
``addNotification`` all name a note by it. Windows' system clock (Python 3.12, the
version the Windows build ships) advances once per timer tick, about 15.6 ms, so a
producer that delivers several notes in one loop (``deliver_app_update_notes``, one
note per app with an update) stamps them alike. The clock is frozen here, so the
collision is reproduced the same way on every OS.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState, _load_notifications
from kiro_crew.notifications import bus
from kiro_crew.notifications.bus import NotificationPayload
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio

_TICK = datetime(2026, 12, 7, 20, 0, 0, tzinfo=timezone.utc)


def _make_state(monkeypatch, tmp_path, clock: ManualClock | None = None) -> DashboardState:
    """A dashboard state whose bus reads ``clock``, frozen at ``_TICK`` by default."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    (clock or ManualClock(_TICK.timestamp())).install(monkeypatch, bus, time=False, datetime=True)
    return DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(),
        lessons=MagicMock(),
        start_time=0.0,
    )


async def _push(state: DashboardState, title: str) -> dict:
    note = state.notification_bus.push(
        NotificationPayload(source="system", channel="system.apps", title=title, body="1.2.0")
    )
    persist = state.last_notification_persist
    assert persist is not None
    assert await await_until(persist, what=f"{title!r} was appended")
    return note


@pytest.mark.parametrize("burst", [2, 5, 50])
async def test_notes_pushed_in_one_tick_get_distinct_ids(monkeypatch, tmp_path, burst):
    state = _make_state(monkeypatch, tmp_path)
    notes = [await _push(state, f"app-{i} has an update") for i in range(burst)]

    ids = [note["ts"] for note in notes]
    assert len(set(ids)) == burst, (
        f"{burst} notes pushed inside one clock tick got {len(set(ids))} distinct ts"
        f" ({ids[0]!r}); ts is the id every delete, ack and dismiss frame names"
    )
    assert ids == sorted(ids), "a later note must not sort before an earlier one"


async def test_deleting_one_note_of_a_tick_keeps_the_other(monkeypatch, tmp_path):
    state = _make_state(monkeypatch, tmp_path)
    first = await _push(state, "alpha has an update")
    await _push(state, "beta has an update")

    assert await state.delete_notification(first["ts"])

    titles = [note["title"] for note in state._notification_log]
    assert titles == ["beta has an update"], (
        f"deleting 'alpha has an update' from the bell left {titles}; the other note"
        " pushed in the same clock tick was deleted with it"
    )
    assert [note["title"] for note in _load_notifications()] == ["beta has an update"]


async def test_acking_the_second_note_of_a_tick_marks_that_note(monkeypatch, tmp_path):
    state = _make_state(monkeypatch, tmp_path)
    await _push(state, "alpha has an update")
    second = await _push(state, "beta has an update")

    assert await state.ack_notification(second["ts"])

    read = {note["title"]: bool(note.get("acked")) for note in state._notification_log}
    assert read == {"alpha has an update": False, "beta has an update": True}, (
        f"marking 'beta has an update' read left {read}; the ack landed on the"
        " note pushed before it in the same clock tick"
    )


async def test_a_clock_that_moves_less_than_the_burst_does_not_reuse_an_id(monkeypatch, tmp_path):
    clock = ManualClock(_TICK.timestamp())
    state = _make_state(monkeypatch, tmp_path, clock)

    ids = [(await _push(state, "app-0 has an update"))["ts"]]
    ids.append((await _push(state, "app-1 has an update"))["ts"])
    clock.advance(1e-6)
    ids.append((await _push(state, "app-2 has an update"))["ts"])

    assert len(set(ids)) == 3, f"three pushes got {ids}; the third reused the second's id"
    assert ids == sorted(ids)


async def test_a_clock_that_steps_back_is_stamped_as_it_reads(monkeypatch, tmp_path):
    clock = ManualClock(_TICK.timestamp())
    state = _make_state(monkeypatch, tmp_path, clock)
    first = await _push(state, "app-0 has an update")
    # A time correction: the bus's clock now reads five minutes earlier.
    corrected = ManualClock(clock.time() - timedelta(minutes=5).total_seconds())
    monkeypatch.setattr(bus, "datetime", corrected.as_datetime_class())
    second = await _push(state, "app-1 has an update")

    read = [clock.now(timezone.utc).isoformat(), corrected.now(timezone.utc).isoformat()]
    assert [first["ts"], second["ts"]] == read
