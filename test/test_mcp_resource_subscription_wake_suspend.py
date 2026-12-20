"""An owed resource wake arrives soon after a host resume, not a whole delay later.

``resource_wakes.ResourceWakeDispatcher`` keeps the wake of a spent daily budget owed
until the next UTC day. The loop's sleep counts awake time only on Linux and macOS,
so the delay is slept in stretches of at most ``WALL_CHECK_SECS``, each ending on a
look at the wall clock. Pinned here: after a host suspend across the UTC midnight the
wake is delivered within one stretch of the resume and charges the new day, even when
the suspend falls before the delay's task first runs; an awake
host gets it exactly at the midnight; the stretches add up to the delay on a clock
that stands still or steps back; Windows keeps one sleep; a close during a stretch
sends nothing. Every wait goes through the dispatcher's own ``sleep`` seam.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from test_mcp_resource_subscription_wake import (  # noqa: F401 -- fixtures ride along
    DAY,
    SERVER,
    SESSION,
    SLOT,
    URI,
    _FakeClock,
    _no_active_service,
    _record,
    _service,
    _Turns,
    _updated,
)

from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.dashboard.state import WEBHOOK_WAKE_PREFIX
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.testing.wait import async_wait_until

#: The longest stretch of an owed delay; the module constant of the same value is
#: compared with it once, in the Windows test.
STRETCH_SECS = 60.0
START = datetime(2026, 10, 27, 20, 0, 0, tzinfo=timezone.utc)
RESET = datetime(2026, 10, 28, 0, 0, 0, tzinfo=timezone.utc)
NEW_DAY = "2026-10-28"
#: Awake seconds from the end of the 60 s window (20:01) to the reset.
DELAY_SECS = 14340.0
#: More sleeps than any case here makes: a loop that reaches it does not end.
RUNAWAY_SLEEPS = 1000
#: One stretch fewer than the delay holds when it is cut into whole stretches.
WHOLE_STRETCHES = 239


@pytest.fixture(autouse=True)
def _posix_sleeps(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every case takes the stretched path; the Windows case selects its own."""
    _floor_monkeypatch.setattr(rw, "IS_WINDOWS", False)


@pytest.fixture
def wake_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.notify = MagicMock()
    return st


class _Host:
    """A host with a wall clock and an awake clock, which a suspend moves apart.

    The dispatcher's ``sleep``, ``now`` and ``today`` seams read it. A sleep ends
    once the awake clock reaches its end, as the loop's own clock does, so a
    suspend moves the wall clock and leaves every pending sleep where it was.
    """

    def __init__(self, wall: datetime) -> None:
        self.wall = wall
        self.skew = timedelta(0)
        self.awake = 0.0
        self.requests: list[float] = []
        self.delivered_at: list[datetime] = []
        self.delivered_awake: list[float] = []
        self.texts: list[str] = []
        self._waiters: list[tuple[float, asyncio.Future[None]]] = []

    def now(self) -> datetime:
        return self.wall + self.skew

    def today(self) -> str:
        return rw.utc_day(self.wall)

    async def sleep(self, secs: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.requests.append(secs)
        self._waiters.append((self.awake + secs, future))
        await future

    def suspend(self, secs: float) -> None:
        """The lid is closed: the wall clock moves and the awake clock does not."""
        self.wall += timedelta(seconds=secs)

    def progress(self) -> tuple[int, int]:
        return (len(self.requests), len(self.delivered_at))

    async def stay_awake(self, secs: float) -> None:
        """Run *secs* awake: both clocks move and each sleep that comes due ends."""
        target = self.awake + secs
        while True:
            due = sorted(
                (w for w in self._waiters if not w[1].done() and w[0] <= target),
                key=lambda w: w[0],
            )
            if not due:
                break
            assert len(self.requests) < RUNAWAY_SLEEPS, "the dispatcher keeps requesting sleeps"
            at, future = due[0]
            self.wall += timedelta(seconds=at - self.awake)
            self.awake = at
            before = self.progress()
            future.set_result(None)
            await async_wait_until(
                lambda: self.progress() != before,
                describe=lambda: f"no new sleep or wake after a sleep ended: {self.requests[-3:]}",
            )
        self.wall += timedelta(seconds=target - self.awake)
        self.awake = target

    @property
    def stretches(self) -> list[float]:
        """Every sleep after the coalescing window's own."""
        return self.requests[1:]


class _HostTurns(_Turns):
    """Stands in for the model turn and notes the host's clocks at each wake."""

    def __init__(self, host: _Host) -> None:
        super().__init__()
        self.host = host

    def run_chat(self, _state: Any, _slot: Any, text: str, **kwargs: Any) -> MagicMock:
        if text.startswith(WEBHOOK_WAKE_PREFIX):
            self.host.delivered_at.append(self.host.wall)
            self.host.delivered_awake.append(self.host.awake)
            self.host.texts.append(text)
        return super().run_chat(_state, _slot, text, **kwargs)


@dataclass
class _World:
    host: _Host
    dispatcher: rw.ResourceWakeDispatcher
    service: rs.ResourceSubscriptionService

    def wakes_charged(self) -> tuple[str, int]:
        meta = self.service.subscription(SESSION, SERVER, URI)
        assert meta is not None
        return (meta.wake_day, meta.wakes)


@asynccontextmanager
async def _spent_budget(tmp_path: Path, wake_state: Any, **seams: Any) -> AsyncIterator[_World]:
    """A dispatcher on a host at 20:00 whose subscription has used its day's wakes.

    *seams* replace the host's own ``sleep``, ``now`` or ``today`` for the dispatcher.
    """
    host = _Host(START)
    turns = _HostTurns(host)
    rs._UNRETIRED.clear()
    with (
        patch("kiro_crew.dashboard.chat_runner._run_chat", turns.run_chat),
        patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", return_value=MagicMock()),
    ):
        service = await _service(tmp_path, _record(wakes=rw.WAKES_PER_DAY, day=DAY))
        wake_state.get_or_create_slot(SLOT)
        seams = {"today": host.today, "sleep": host.sleep, "now": host.now, **seams}
        dispatcher = rw.ResourceWakeDispatcher(service, lambda: wake_state, **seams)
        try:
            yield _World(host, dispatcher, service)
        finally:
            await dispatcher.close()


async def _until_the_delay_is_armed(world: _World) -> None:
    """One update at 20:00, the window closes, and the spent budget owes the wake."""
    world.dispatcher.handle(_updated())
    await async_wait_until(
        lambda: world.host.requests == [rw.COALESCE_WINDOW_SECS],
        describe=lambda: f"window sleep not requested: {world.host.requests}",
    )
    await world.host.stay_awake(rw.COALESCE_WINDOW_SECS)
    assert world.host.requests[0] == rw.COALESCE_WINDOW_SECS and len(world.host.requests) == 2
    assert world.host.delivered_at == []


@pytest.mark.asyncio
@pytest.mark.parametrize("suspend_secs", [3600.0, 4 * 3600.0, 10 * 3600.0])
async def test_an_owed_wake_arrives_within_one_stretch_of_a_resume_past_the_midnight(
    tmp_path: Path, wake_state: Any, suspend_secs: float
) -> None:
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        await host.stay_awake(3540.0)  # awake until 21:00
        host.suspend(suspend_secs)
        resumed = host.wall
        await host.stay_awake(8 * 3600.0)

        assert len(host.delivered_at) == 1
        late_bound = max(RESET, resumed) + timedelta(seconds=STRETCH_SECS)
        assert RESET <= host.delivered_at[0] <= late_bound


@pytest.mark.asyncio
async def test_a_suspend_before_the_owed_delay_starts_keeps_the_midnight_deadline(
    tmp_path: Path, wake_state: Any
) -> None:
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        report = world.dispatcher._report_budget_pause

        async def suspend_then_report(*args: Any) -> None:
            # The lid closes after the delay is measured, before its task first runs.
            host.suspend(11 * 3600.0)
            await report(*args)

        world.dispatcher._report_budget_pause = suspend_then_report  # type: ignore[method-assign]
        world.dispatcher.handle(_updated())
        await async_wait_until(
            lambda: host.requests == [rw.COALESCE_WINDOW_SECS],
            describe=lambda: f"window sleep not requested: {host.requests}",
        )
        resumed = START + timedelta(seconds=rw.COALESCE_WINDOW_SECS + 11 * 3600.0)
        await host.stay_awake(rw.COALESCE_WINDOW_SECS)
        await host.stay_awake(8 * 3600.0)

        assert len(host.delivered_at) == 1
        assert resumed <= host.delivered_at[0] <= resumed + timedelta(seconds=STRETCH_SECS)
        assert world.wakes_charged() == (NEW_DAY, 1)


@pytest.mark.asyncio
async def test_the_wake_after_a_suspend_charges_the_new_day_and_says_it_may_have_changed(
    tmp_path: Path, wake_state: Any
) -> None:
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        await host.stay_awake(3540.0)
        host.suspend(10 * 3600.0)
        await host.stay_awake(8 * 3600.0)

        assert world.wakes_charged() == (NEW_DAY, 1)
        (text,) = host.texts
        assert f"- {rw.KIND_MAY_HAVE_CHANGED}" in text.split("\n")


@pytest.mark.asyncio
async def test_a_host_awake_all_night_gets_the_wake_at_the_midnight_in_whole_stretches(
    tmp_path: Path, wake_state: Any
) -> None:
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        await host.stay_awake(8 * 3600.0)

        assert host.delivered_at == [RESET]
        assert max(host.stretches) <= STRETCH_SECS
        assert sum(host.stretches) == DELAY_SECS
        assert len(host.stretches) == WHOLE_STRETCHES


class _Immediate:
    """A sleep that ends at once, records each request and stops a runaway loop."""

    LIMIT = 500

    def __init__(self) -> None:
        self.calls: list[float] = []
        self.runaway = False
        self._never = asyncio.Event()

    async def __call__(self, secs: float) -> None:
        self.calls.append(secs)
        if len(self.calls) > self.LIMIT:
            self.runaway = True
            await self._never.wait()
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("delay_secs", "expected"),
    [
        (30.0, [30.0]),
        (STRETCH_SECS, [STRETCH_SECS]),
        (150.0, [STRETCH_SECS, STRETCH_SECS, 30.0]),
    ],
    ids=["under-one-stretch", "exactly-one-stretch", "two-and-a-half-stretches"],
)
async def test_a_clock_that_stands_still_ends_the_delay_by_its_stretches_adding_up(
    tmp_path: Path, wake_state: Any, delay_secs: float, expected: list[float]
) -> None:
    sleeper = _Immediate()
    still = _FakeClock(RESET - timedelta(seconds=delay_secs))

    def today() -> str:
        return NEW_DAY if len(sleeper.calls) > len(expected) else DAY

    async with _spent_budget(tmp_path, wake_state, sleep=sleeper, now=still, today=today) as world:
        world.dispatcher.handle(_updated())
        await async_wait_until(
            lambda: world.host.delivered_at or sleeper.runaway,
            describe=lambda: f"no wake after sleeps {sleeper.calls[-3:]}",
        )

        assert not sleeper.runaway
        assert sleeper.calls == [rw.COALESCE_WINDOW_SECS, *expected]
        assert len(world.host.delivered_at) == 1


@pytest.mark.asyncio
async def test_a_wall_clock_stepped_back_never_lengthens_the_wait(
    tmp_path: Path, wake_state: Any
) -> None:
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        armed_at = host.awake
        await host.stay_awake(3540.0)
        host.skew = timedelta(hours=-1)  # the dispatcher's clock now runs an hour behind
        await host.stay_awake(8 * 3600.0)

        assert host.delivered_at == [RESET]
        assert host.delivered_awake == [armed_at + DELAY_SECS]
        assert max(host.stretches) <= STRETCH_SECS
        assert sum(host.stretches) == DELAY_SECS


@pytest.mark.asyncio
async def test_windows_keeps_one_sleep_for_the_whole_delay(
    tmp_path: Path, wake_state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rw, "IS_WINDOWS", True)
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        await host.stay_awake(8 * 3600.0)

        assert host.requests == [rw.COALESCE_WINDOW_SECS, DELAY_SECS]
        assert host.delivered_at == [RESET]
    assert rw.WALL_CHECK_SECS == STRETCH_SECS


@pytest.mark.asyncio
async def test_closing_during_a_stretch_sends_no_wake_and_logs_no_error(
    tmp_path: Path, wake_state: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR, logger=rw.__name__)
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        await host.stay_awake(3 * STRETCH_SECS)
        sleeps_before = len(host.requests)
        await world.dispatcher.close()
        host.suspend(10 * 3600.0)
        await host.stay_awake(8 * 3600.0)

        assert host.delivered_at == []
        assert len(host.requests) == sleeps_before
        assert world.wakes_charged() == (DAY, rw.WAKES_PER_DAY)
    assert [r for r in caplog.records if r.name == rw.__name__] == []


@pytest.mark.asyncio
async def test_an_update_on_the_new_day_folds_into_the_owed_wake(
    tmp_path: Path, wake_state: Any
) -> None:
    async with _spent_budget(tmp_path, wake_state) as world:
        host = world.host
        await _until_the_delay_is_armed(world)
        await host.stay_awake(3540.0)
        host.suspend(10 * 3600.0)
        windows, sleeps = len(world.dispatcher.window_tasks()), len(host.requests)

        world.dispatcher.handle(_updated())

        assert (len(world.dispatcher.window_tasks()), len(host.requests)) == (windows, sleeps)
        await host.stay_awake(8 * 3600.0)
        assert len(host.delivered_at) == 1
        assert world.wakes_charged() == (NEW_DAY, 1)
