"""Dismissing a wave's finished cards keeps their digest hold deadline.

A finished wave member's result is held for the wave digest, and the hold-deadline
sweep forces a partial digest once the oldest hold is ``DIGEST_HOLD_SECS`` old. A panel
dismissal (``settle_before_delete``, the ``DELETE /api/spawn/{id}`` path) pops a
finished member from ``_agents``; its hold must still count, or after "Dismiss done"
the parent hears nothing until the slowest member ends.

The members are held by the gateway's real completion consumer and dismissed by the real
``settle_before_delete``; the sweep and its flush announce are the real ones. The hold
stamps are set back by the deadline instead of waiting it out.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_cron_thread_routing import _capture_subagent_done, _make_gateway

from kiro_crew import subagent as sa
from kiro_crew import subagent_persistence
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Close the durable task queue every manager here opens."""


@pytest.fixture(autouse=True)
def _deadline_and_dismissal(monkeypatch):
    """A deadline no test waits out, no crew log, and a dismissal record that lands."""
    monkeypatch.setattr(sa, "DIGEST_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setenv("KIROCREW_CREW_LOG", "0")
    monkeypatch.setattr(
        sa,
        "record_panel_dismissal_outcome",
        lambda agent_id: subagent_persistence.DISMISSAL_RECORDED,
    )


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


async def _held_wave() -> tuple[SubagentManager, list[SubagentInfo]]:
    """Three members: the first two finished and held by the real consumer, one running."""
    gateway = _make_gateway()
    gateway._batch_progress = {}
    done_cb: Callable[..., Any] = _capture_subagent_done(gateway)
    mgr = SubagentManager(sessions=MagicMock(), ctx_builder=None, on_done=done_cb)
    gateway.subagent_mgr = mgr
    members = [_member("m1", done=True), _member("m2", done=True), _member("m3", done=False)]
    for info in members:
        mgr._agents[info.id] = info
    for info in members[:2]:
        await done_cb(info)
        assert info._digest_held_at > 0.0, f"the consumer did not hold {info.id}"
    mgr._cancel_digest_hold_timers()  # the sweep below is run by hand
    return mgr, members


def _record_flushes(monkeypatch, mgr: SubagentManager) -> list[SubagentInfo]:
    """Record what the sweep announces, with the wave still live."""
    announced: list[SubagentInfo] = []

    async def _record(info: SubagentInfo) -> None:
        announced.append(info)

    monkeypatch.setattr(mgr, "_on_done", _record)
    monkeypatch.setattr(mgr, "batch_members_pending_async", AsyncMock(return_value=True))
    monkeypatch.setattr(sa, "sel", MagicMock())
    return announced


def _age(members: list[SubagentInfo]) -> None:
    for info in members:
        info._digest_held_at -= sa.DIGEST_HOLD_SECS


async def _dismiss(mgr: SubagentManager, members: list[SubagentInfo]) -> None:
    for info in members:
        assert await mgr.settle_before_delete(info.id) == "delivered"
        assert info.id not in mgr._agents


@pytest.mark.parametrize("dismissed", [True, False], ids=["dismissed", "left-alone"])
@pytest.mark.asyncio
async def test_held_results_reach_the_parent_at_the_hold_deadline(monkeypatch, dismissed):
    mgr, members = await _held_wave()
    if dismissed:
        await _dismiss(mgr, members[:2])
    announced = _record_flushes(monkeypatch, mgr)
    _age(members[:2])

    await mgr._sweep_digest_holds_async(time.monotonic())

    await async_wait_until(
        lambda: any(info._digest_flush_only for info in announced),
        describe=lambda: f"the hold deadline forced no flush; announced={announced}",
    )
    flushes = [info for info in announced if info._digest_flush_only]
    assert [(f.batch_id, f.parent_session_key, f.batch_total) for f in flushes] == [
        (_WAVE, _PARENT, 3)
    ]
    await asyncio.wait_for(asyncio.gather(*mgr._tasks.values()), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_dismissed_hold_leaves_once_its_chunk_fired(monkeypatch):
    """The chunk clears the hold stamp; the next sweep drops the member and forces nothing."""
    mgr, members = await _held_wave()
    await _dismiss(mgr, members[:2])
    assert set(mgr._dismissed_digest_holds) == {"m1", "m2"}
    announced = _record_flushes(monkeypatch, mgr)
    for info in members[:2]:
        info._digest_held_at = 0.0  # what the firing chunk does to each member it carries

    await mgr._sweep_digest_holds_async(time.monotonic() + sa.DIGEST_HOLD_SECS)

    assert mgr._dismissed_digest_holds == {}
    assert announced == []


@pytest.mark.asyncio
async def test_a_teardown_cancelled_dismissed_hold_forces_nothing(monkeypatch):
    """Its parent ended, so there is no one to flush to: the same rule as a live record."""
    mgr, members = await _held_wave()
    await _dismiss(mgr, members[:2])
    announced = _record_flushes(monkeypatch, mgr)
    for info in members[:2]:
        mgr._teardown_cancelled_ids.add(info.id)
    _age(members[:2])

    await mgr._sweep_digest_holds_async(time.monotonic())

    assert mgr._dismissed_digest_holds == {}
    assert announced == []


@pytest.mark.asyncio
async def test_finalize_batch_drops_the_wave_dismissed_holds():
    mgr, members = await _held_wave()
    await _dismiss(mgr, members[:2])
    other = _member("o1", done=True)
    other.batch_id = "wave-2"
    other._digest_held_at = time.monotonic()
    mgr._dismissed_digest_holds[other.id] = other

    mgr.finalize_batch(_WAVE)

    assert set(mgr._dismissed_digest_holds) == {"o1"}


@pytest.mark.asyncio
async def test_a_dismissed_member_that_was_not_held_is_not_kept():
    """A finished member the consumer did not hold has no deadline to keep."""
    mgr, members = await _held_wave()
    members[0]._digest_held_at = 0.0

    await _dismiss(mgr, members[:1])

    assert mgr._dismissed_digest_holds == {}
