"""A wave the stuck-wave sweep closes still reports to the chat that spawned it.

A Bot spawns a three-member wave (``spawn_run`` with ``tasks=[...]``). One member's
POST is lost in transport, so the gateway never counts it, and the reaper's stuck-wave
sweep is the documented backstop that reconciles it after ``_WAVE_STUCK_SECS``: it
announces a synthetic "submission lost" member through the completion consumer, which
closes the wave and sends the parent the final digest.

The sweep names the parent from the wave's members still in ``_agents``. When none is
left there -- every counted member was refused at spawn (a refused member never
registers), or the person cleared the finished cards from the Subagents panel
(``DELETE /api/spawn/{id}``, ``settle_before_delete``) -- the synthetic member carries
no parent, and the final digest is routed to no session at all. The wave's own record
of its parent (``_batch_owner``, written by the gate for every counted submission) is
still there.

Driven through the real manager (its hold-deadline and stuck-wave sweeps, its
dismissal; the refused wave also through its spawn gate, while the cleared wave sets
the counters that gate leaves) and the gateway's real completion consumer. The count
is the digest injections the parent chat receives.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock, patch

import pytest
from idle_tab_drain_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _idle_tab_drains_head_as_turn,
    open_idle_tab,
)
from subagent_scale_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_subagent_managers,
    _make_orchestrator,
    _mock_ctx,
    _mock_dashboard_state,
    _mock_sessions,
)

from kiro_crew.subagent import (
    _WAVE_STUCK_SECS,
    DIGEST_HOLD_SECS,
    SubagentInfo,
    SubagentManager,
)
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

PARENT = "dashboard:main"
WAVE = "lostwave"


def _orchestrator():
    orch = _make_orchestrator()
    orch.sessions = _mock_sessions()
    orch.ctx_builder = MagicMock()
    orch.ctx_builder.hooks = MagicMock()
    orch.dashboard_state = _mock_dashboard_state()
    slot = MagicMock()
    open_idle_tab(slot)
    slot.mode = "chat"
    slot.running = False
    slot.task = None
    slot._subagent_deliveries_inflight = 0
    slot._subagents_inline_collected = set()
    orch.dashboard_state.get_slot = MagicMock(return_value=slot)
    return orch


def _gateway_on_done(orch):
    """The gateway's real completion consumer, as ``_init_subagents`` wires it."""
    with patch("kiro_crew.slack.handler.is_yolo_mode", return_value=False):
        with patch("kiro_crew.slack.gateway.SubagentManager") as mock_sm:
            mock_sm.return_value = MagicMock()
            orch._init_subagents()
            return mock_sm.call_args.kwargs["on_done"]


def _manager() -> SubagentManager:
    orch = _orchestrator()
    mgr = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx())
    mgr._on_done = _gateway_on_done(orch)
    orch.subagent_mgr = mgr
    orch.dashboard_state.subagents = mgr
    return mgr


async def _settle(mgr: SubagentManager) -> None:
    """Wait for every announce the manager started (a signal, not a clock)."""
    for _ in range(3):
        pending = [t for t in mgr._tasks.values() if not t.done()]
        if not pending:
            return
        await await_until(
            asyncio.gather(*pending, return_exceptions=True), what="the wave's announces"
        )


async def _stuck_sweep(mgr: SubagentManager) -> None:
    """The reaper's stuck-wave sweep, run once the wave made no progress for the window."""
    await mgr._sweep_stuck_waves_async(time.monotonic() + _WAVE_STUCK_SECS + 5)
    await _settle(mgr)


def _patches(injected: list[str]):
    async def _fake_run_chat(_state, _slot, text, *, _directive_user_origin, **_kw):
        injected.append(text)

    return (
        patch("kiro_crew.dashboard.chat_runner._run_chat", side_effect=_fake_run_chat),
        patch("kiro_crew.subagent_persistence.mark_delivered"),
        patch("kiro_crew.subagent.mark_delivered"),
        patch("kiro_crew.subagent.sel"),
    )


@pytest.mark.asyncio
async def test_a_refused_wave_with_a_lost_member_reports_to_its_chat():
    """Two members refused at spawn, the third lost in transport."""
    mgr = _manager()
    injected: list[str] = []
    p1, p2, p3, p4 = _patches(injected)
    try:
        with p1, p2, p3, p4:
            # Refused by the real spawn gate: counted as submitted, announced into the
            # wave (held for its digest), never registered.
            for _ in range(2):
                mgr.spawn("", parent_session_key=PARENT, batch_id=WAVE, batch_total=3)
            await _settle(mgr)
            assert mgr._batch_submitted[WAVE] == [2, 3]
            assert injected == [], "the refusals are held for the wave digest"
            assert not any(a.batch_id == WAVE for a in mgr._agents.values())

            await _stuck_sweep(mgr)
    finally:
        mgr._cancel_digest_hold_timers()
    assert len(injected) == 1, (
        f"the chat that spawned the wave received {len(injected)} digests after the "
        "stuck-wave sweep closed it: the final digest went to no session"
    )
    assert "wave finished" in injected[0] and "3 failed" in injected[0]


@pytest.mark.asyncio
async def test_a_wave_whose_finished_cards_were_cleared_reports_its_close_to_its_chat():
    """Two members finish, their partial digest goes out at the hold deadline, the
    person clears both cards, and the third member's POST was lost."""
    mgr = _manager()
    finished = []
    for i in range(2):
        info = SubagentInfo(
            id=f"m{i}", task=f"task {i}", parent_session_key=PARENT, batch_id=WAVE, batch_total=3
        )
        info.done = True
        info.result = f"result {i}"
        info.result_path = f"/work/m{i}/result.txt"
        mgr._agents[info.id] = info
        finished.append(info)
    # What the spawn gate's counting block leaves for two counted submissions
    # (``admission/gate.py``): the third never arrived.
    mgr._batch_submitted[WAVE] = [2, 3]
    mgr._batch_owner[WAVE] = ("", PARENT)
    mgr._batch_progress_ts[WAVE] = time.monotonic()
    injected: list[str] = []
    p1, p2, p3, p4 = _patches(injected)
    try:
        with p1, p2, p3, p4:
            for info in finished:
                await mgr._on_done(info)
            await mgr._sweep_digest_holds_async(time.monotonic() + DIGEST_HOLD_SECS + 5)
            await _settle(mgr)
            assert len(injected) == 1 and "2 of 3 delivered" in injected[0]
            for info in finished:
                assert await mgr.settle_before_delete(info.id) == "delivered"

            await _stuck_sweep(mgr)
    finally:
        mgr._cancel_digest_hold_timers()
    assert len(injected) == 2, (
        f"the chat received {len(injected)} digests: the wave's final digest, which "
        "names the lost member and ends the wave, went to no session"
    )
    assert "wave finished" in injected[1]
