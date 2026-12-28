"""The first update in a quiet window wakes the session at once.

``resource_wakes.ResourceWakeDispatcher`` coalesces updates per (session,
server, URI). Pinned here: when no wake for a key went out within the last
window, the first update is delivered with no wait; updates that arrive inside
the window after that wake fold into one wake at ``last wake + window``; an
update after a quiet window goes out at once again; the daily budget still
pauses the subscription.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from test_mcp_resource_subscription_wake import (  # noqa: F401 -- fixtures ride along
    DAY,
    SERVER,
    SESSION,
    SLOT,
    SUB_ID,
    URI,
    _close_windows,
    _FakeClock,
    _ManualSleep,
    _no_active_service,
    _record,
    _service,
    _Turns,
    _updated,
    _wakes,
    state,
    turns,
)

from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.testing.wait import async_wait_until

T0 = datetime(2026, 10, 27, 12, 0, 0, tzinfo=timezone.utc)


class _RecordingSleep:
    """A sleep that returns at once and records what it was asked for."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, secs: float) -> None:
        self.calls.append(secs)


def _open_secs(sleep: _ManualSleep) -> list[float]:
    return [secs for secs, future in sleep.calls if not future.done()]


def _dispatcher(service: Any, wake_state: Any, sleep: Any, clock: _FakeClock) -> Any:
    return rw.ResourceWakeDispatcher(
        service, lambda: wake_state, today=lambda: rw.utc_day(clock()), sleep=sleep, now=clock
    )


@pytest.mark.asyncio
async def test_the_first_update_wakes_the_session_with_no_wait(
    tmp_path: Path, state: Any, turns: _Turns  # noqa: F811 -- the imported fixtures
) -> None:
    service = await _service(tmp_path, _record(day=DAY))
    state.get_or_create_slot(SLOT)
    sleep = _RecordingSleep()
    dispatcher = _dispatcher(service, state, sleep, _FakeClock(T0))

    dispatcher.handle(_updated())
    await async_wait_until(
        lambda: len(_wakes(turns.texts)) == 1,
        describe=lambda: f"{len(_wakes(turns.texts))} wakes delivered",
    )
    assert sleep.calls == [0.0], "the first update waited before its wake"
    await dispatcher.close()


@pytest.mark.asyncio
async def test_updates_inside_the_window_after_a_wake_fold_into_one_wake_at_its_end(
    tmp_path: Path, state: Any, turns: _Turns  # noqa: F811 -- the imported fixtures
) -> None:
    service = await _service(tmp_path, _record(day=DAY))
    state.get_or_create_slot(SLOT)
    sleep = _ManualSleep()
    clock = _FakeClock(T0)
    dispatcher = _dispatcher(service, state, sleep, clock)

    dispatcher.handle(_updated())
    await async_wait_until(lambda: sleep.waiting() == 1, describe=lambda: "no window opened")
    assert _open_secs(sleep) == [0.0]
    await _close_windows(dispatcher, sleep)
    assert len(_wakes(turns.texts)) == 1

    clock.now = T0 + timedelta(seconds=1)
    dispatcher.handle(_updated())
    (window,) = dispatcher.window_tasks()
    await async_wait_until(lambda: sleep.waiting() == 1, describe=lambda: "no window opened")
    # The next wake is due at the first wake + one window, not this update + one window.
    assert _open_secs(sleep) == [rw.COALESCE_WINDOW_SECS - 1.0]

    clock.now = T0 + timedelta(seconds=2)
    dispatcher.handle(_updated())
    assert dispatcher.window_tasks() == [window], "a second update opened a second window"
    assert len(_wakes(turns.texts)) == 1

    await _close_windows(dispatcher, sleep)
    assert len(_wakes(turns.texts)) == 2
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and meta.wakes == 2
    await dispatcher.close()


@pytest.mark.asyncio
async def test_an_update_after_a_quiet_window_wakes_the_session_at_once_again(
    tmp_path: Path, state: Any, turns: _Turns  # noqa: F811 -- the imported fixtures
) -> None:
    service = await _service(tmp_path, _record(day=DAY))
    state.get_or_create_slot(SLOT)
    sleep = _ManualSleep()
    clock = _FakeClock(T0)
    dispatcher = _dispatcher(service, state, sleep, clock)

    dispatcher.handle(_updated())
    await _close_windows(dispatcher, sleep)
    assert len(_wakes(turns.texts)) == 1

    clock.now = T0 + timedelta(seconds=rw.COALESCE_WINDOW_SECS)
    dispatcher.handle(_updated())
    await async_wait_until(lambda: sleep.waiting() == 1, describe=lambda: "no window opened")
    assert _open_secs(sleep) == [0.0]
    await _close_windows(dispatcher, sleep)
    assert len(_wakes(turns.texts)) == 2
    await dispatcher.close()


@pytest.mark.asyncio
async def test_the_daily_budget_still_pauses_after_a_leading_wake(
    tmp_path: Path,
    state: Any,  # noqa: F811 -- the imported fixture
    turns: _Turns,  # noqa: F811 -- the imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The owed wait is cut into WALL_CHECK_SECS stretches off Windows only.
    monkeypatch.setattr(rw, "IS_WINDOWS", False)
    service = await _service(tmp_path, _record(wakes=rw.WAKES_PER_DAY - 1, day=DAY))
    state.get_or_create_slot(SLOT)
    sleep = _ManualSleep()
    clock = _FakeClock(T0)
    dispatcher = _dispatcher(service, state, sleep, clock)

    dispatcher.handle(_updated())
    await _close_windows(dispatcher, sleep)
    assert len(_wakes(turns.texts)) == 1, "the last wake of the day was not delivered"

    clock.now = T0 + timedelta(seconds=1)
    dispatcher.handle(_updated())
    await _close_windows(dispatcher, sleep)
    assert len(_wakes(turns.texts)) == 1, "a wake past the daily budget went out"
    assert state.notify.call_count == 1
    assert "paused until the next UTC day" in state.notify.call_args.args[2]
    assert SUB_ID in state.notify.call_args.args[2]
    # Still owed until the next UTC day, in stretches of at most WALL_CHECK_SECS.
    assert len(dispatcher.window_tasks()) == 1
    await async_wait_until(lambda: sleep.waiting() == 1, describe=lambda: "no owed window")
    assert _open_secs(sleep) == [rw.WALL_CHECK_SECS]
    await dispatcher.close()
