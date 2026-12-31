"""A held wave result is released when its hold deadline passes, not a reaper tick later.

``DIGEST_HOLD_SECS`` is the longest a finished wave member's result may wait for its
digest chunk. The completion consumer (``_subagent_done``) holds the result and stamps
``_digest_held_at``; the hold-deadline sweep forces the partial digest out. The reaper
runs that sweep once every ``_REAPER_INTERVAL`` (60 s), so with no timer of its own a
held result waited for the deadline plus up to one reaper interval.

The hold is driven through the real closure and the release through the real sweep and
flush announce. No reaper loop runs here, so a flush can only come from the timer the
hold armed. The test records that timer when the loop schedules it and fires its
callback itself after setting the hold's stamp back by the deadline, so no test waits
out a real deadline.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_cron_thread_routing import _capture_subagent_done, _make_gateway

from kiro_crew import subagent as sa
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Close the durable task queue every manager here opens."""


_WAVE = "wave-1"
_PARENT = "dashboard:chat-7"


def _member(agent_id: str, *, done: bool) -> SubagentInfo:
    info = SubagentInfo(
        id=agent_id,
        task=f"task {agent_id}",
        parent_session_key=_PARENT,
        batch_id=_WAVE,
        batch_total=3,
    )
    info.done = done
    info.result = "finished" if done else ""
    return info


def _wave() -> tuple[SubagentManager, Callable[..., Any], list[SubagentInfo]]:
    """A manager wired to the real completion consumer, one member done and two running."""
    gateway = _make_gateway()
    gateway._batch_progress = {}
    done_cb = _capture_subagent_done(gateway)
    mgr = SubagentManager(sessions=MagicMock(), ctx_builder=None, on_done=done_cb)
    gateway.subagent_mgr = mgr
    members = [_member("m1", done=True), _member("m2", done=False), _member("m3", done=False)]
    for info in members:
        mgr._agents[info.id] = info
    return mgr, done_cb, members


def _record_timers(monkeypatch) -> list[tuple[float, Callable[[], None], asyncio.TimerHandle]]:
    """Record every ``call_later`` on the running loop; the real timer is still armed."""
    loop = asyncio.get_running_loop()
    real_call_later = loop.call_later
    armed: list[tuple[float, Callable[[], None], asyncio.TimerHandle]] = []

    def _call_later(delay: float, callback: Callable[..., None], *args: Any) -> asyncio.TimerHandle:
        handle = real_call_later(delay, callback, *args)
        armed.append((delay, lambda: callback(*args), handle))
        return handle

    monkeypatch.setattr(loop, "call_later", _call_later)
    return armed


_Armed = list[tuple[float, Callable[[], None], asyncio.TimerHandle]]


def _hold_timers(mgr: SubagentManager, armed: _Armed) -> _Armed:
    """The recorded timers that are the manager's pending hold timers."""
    return [entry for entry in armed if entry[2] in mgr._digest_hold_timers]


def _fire(timers: _Armed) -> None:
    """Run each timer's callback now, as the loop would at its ``when``."""
    for _delay, callback, handle in timers:
        handle.cancel()
        callback()


def _frozen_hold_clock(monkeypatch) -> ManualClock:
    """A frozen clock for the hold timer, one second past one whole hold.

    A stamp the test sets back by up to the whole hold stays positive, so the timer
    never reads it as a released hold. Whole seconds are exact floats, so a stamp set
    back by exactly the hold is exactly at its deadline.
    """
    clock = ManualClock(monotonic_start=sa.DIGEST_HOLD_SECS + 1.0)
    clock.install(monkeypatch, sa)
    return clock


def _record_flushes(monkeypatch, mgr: SubagentManager) -> list[SubagentInfo]:
    """Record what the sweep announces, with the wave still live."""
    announced: list[SubagentInfo] = []

    async def _record(info: SubagentInfo) -> None:
        announced.append(info)

    monkeypatch.setattr(mgr, "_on_done", _record)
    monkeypatch.setattr(mgr, "batch_members_pending_async", AsyncMock(return_value=True))
    monkeypatch.setattr(sa, "sel", MagicMock())
    return announced


@pytest.mark.asyncio
async def test_a_held_result_is_released_at_its_deadline_without_a_reaper_tick(monkeypatch):
    monkeypatch.setattr(sa, "DIGEST_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    mgr, done_cb, members = _wave()
    finished = members[0]
    armed = _record_timers(monkeypatch)

    await done_cb(finished)
    assert finished._digest_held, "the closure did not hold the finished member"
    timers = _hold_timers(mgr, armed)
    assert len(timers) == 1, "holding a result armed no timer for its deadline"
    assert timers[0][0] >= sa.DIGEST_HOLD_SECS - 1.0, "the timer is not armed at the deadline"

    announced = _record_flushes(monkeypatch, mgr)
    clock = _frozen_hold_clock(monkeypatch)
    finished._digest_held_at = clock.monotonic() - sa.DIGEST_HOLD_SECS
    _fire(timers)

    await async_wait_until(
        lambda: any(info._digest_flush_only for info in announced),
        describe=lambda: f"the deadline timer forced no flush; announced={announced}",
    )
    flushes = [info for info in announced if info._digest_flush_only]
    assert [(f.batch_id, f.parent_session_key) for f in flushes] == [(_WAVE, _PARENT)]
    assert not mgr._digest_hold_timers, "a fired timer stayed tracked"
    await asyncio.wait_for(asyncio.gather(*mgr._tasks.values()), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_timer_that_fires_before_the_deadline_re_arms_for_the_rest(monkeypatch):
    """A loop may run a timer up to one clock tick early (15.6 ms on Windows).

    The sweep would find the hold still young and force nothing, so the timer has to
    re-arm for the rest of the hold instead of leaving the result to the reaper.
    The timer reads a frozen clock and the hold's stamp is set from it, so the hold
    is exactly ``short`` from its deadline when the early timer fires.
    """
    monkeypatch.setattr(sa, "DIGEST_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    mgr, done_cb, members = _wave()
    finished = members[0]
    armed = _record_timers(monkeypatch)
    await done_cb(finished)
    early = _hold_timers(mgr, armed)
    assert len(early) == 1

    announced = _record_flushes(monkeypatch, mgr)
    clock = _frozen_hold_clock(monkeypatch)
    short = 1.0
    finished._digest_held_at = clock.monotonic() - (sa.DIGEST_HOLD_SECS - short)
    _fire(early)
    rearmed = _hold_timers(mgr, armed)
    assert len(rearmed) == 1, "a timer that fired before the deadline did not re-arm"
    assert 0 < rearmed[0][0] <= short + 1.0, "the re-arm is not for the rest of the hold"
    assert announced == [], "a sweep ran before the deadline"

    finished._digest_held_at -= short
    _fire(rearmed)
    await async_wait_until(
        lambda: any(info._digest_flush_only for info in announced),
        describe=lambda: f"the re-armed timer forced no flush; announced={announced}",
    )
    assert not mgr._digest_hold_timers
    await asyncio.wait_for(asyncio.gather(*mgr._tasks.values()), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_wave_that_closes_before_the_deadline_forces_no_flush(monkeypatch):
    """Control: a hold the wave-close digest already released sweeps nothing."""
    monkeypatch.setattr(sa, "DIGEST_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    mgr, done_cb, members = _wave()
    sweep = AsyncMock()
    forced = MagicMock()
    monkeypatch.setattr(mgr, "_sweep_digest_holds_async", sweep)
    monkeypatch.setattr(mgr, "force_digest_flush", forced)
    armed = _record_timers(monkeypatch)

    await done_cb(members[0])
    assert members[0]._digest_held, "the closure did not hold the first finished member"
    for info in members[1:]:
        info.done = True
        info.result = "finished"
        await done_cb(info)
    assert all(info._digest_held_at == 0.0 for info in members)
    timers = _hold_timers(mgr, armed)
    # Every member but the one that closed the wave was held, and each hold arms one timer.
    assert len(timers) == len(members) - 1, [repr(h) for _d, _c, h in timers]
    _fire(timers)

    assert not mgr._digest_hold_timers
    assert sweep.await_count == 0
    forced.assert_not_called()


@pytest.mark.asyncio
async def test_a_disabled_deadline_arms_nothing(monkeypatch):
    """Control: with the deadline turned off (0), holding a result schedules no sweep."""
    monkeypatch.setattr(sa, "DIGEST_HOLD_SECS", 0)
    mgr, done_cb, members = _wave()
    sweep = AsyncMock()
    monkeypatch.setattr(mgr, "_sweep_digest_holds_async", sweep)

    await done_cb(members[0])
    assert members[0]._digest_held
    assert not mgr._digest_hold_timers
    assert sweep.await_count == 0


@pytest.mark.asyncio
async def test_shutdown_cancels_a_pending_hold_timer(monkeypatch):
    """``cancel_all`` cancels a hold timer that has not fired yet."""
    monkeypatch.setattr(sa, "DIGEST_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    mgr, done_cb, members = _wave()

    await done_cb(members[0])
    assert members[0]._digest_held
    timers = list(mgr._digest_hold_timers)
    assert len(timers) == 1

    await mgr.cancel_all()
    assert timers[0].cancelled()
    assert not mgr._digest_hold_timers
