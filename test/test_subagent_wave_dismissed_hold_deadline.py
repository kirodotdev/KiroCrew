"""A wave member's held result keeps its hold deadline after its card is dismissed.

Two of a wave's three members finish while the third still runs. The gateway holds
both results for the wave digest, and the hold-deadline sweep is what releases them
after ``DIGEST_HOLD_SECS`` instead of making the parent wait for the straggler. The
person then clears the two finished cards (the Activity panel's "dismiss done", which is
``DELETE /api/spawn/{id}`` per card, ``settle_before_delete``). That pops the records
from ``_agents``, and the sweep must still find their holds: ``_agents`` membership is
operator-mutable, which is why the wave's reports-in-flight hold lives in a
manager-level registry and not on the agent records.

Driven through the gateway's real completion consumer and the real manager's sweep;
the count is the digest injections the parent receives.
"""

from __future__ import annotations

import asyncio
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

from kiro_crew.platform_compat import awake_now
from kiro_crew.subagent import DIGEST_HOLD_SECS, SubagentInfo, SubagentManager
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


def _member(i: int, *, done: bool) -> SubagentInfo:
    info = SubagentInfo(
        id=f"d{i}",
        task=f"task {i}",
        parent_session_key="dashboard:main",
        batch_id="dismissed",
        batch_total=3,
    )
    info.done = done
    if done:
        info.result = f"result {i}"
        info.result_path = f"/work/d{i}/result.txt"
    return info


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


async def _digests_at_hold_deadline(*, dismiss: bool, parent_ended: bool = False) -> list[str]:
    """Hold two finished members of a three-member wave, optionally dismiss their
    cards and end their parent, run the hold-deadline sweep past the deadline, and
    return the digests the parent received."""
    orch = _orchestrator()
    # One real manager: it is the gateway's subagent manager AND runs the sweep.
    mgr = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx())
    mgr._on_done = _gateway_on_done(orch)
    orch.subagent_mgr = mgr
    orch.dashboard_state.subagents = mgr

    finished = [_member(0, done=True), _member(1, done=True)]
    straggler = _member(2, done=False)  # still running: the wave stays open
    for m in (*finished, straggler):
        mgr._agents[m.id] = m

    injected: list[str] = []

    async def _fake_run_chat(_state, _slot, text, *, _directive_user_origin, **_kw):
        injected.append(text)

    try:
        with (
            patch("kiro_crew.dashboard.chat_runner._run_chat", side_effect=_fake_run_chat),
            patch("kiro_crew.subagent_persistence.mark_delivered"),
            patch("kiro_crew.subagent.mark_delivered"),
            patch("kiro_crew.subagent.sel"),
        ):
            for m in finished:
                await mgr._on_done(m)
            assert injected == [], "the two results are held for the digest"
            assert all(m._digest_held_at > 0 for m in finished)

            if dismiss:
                # The person clears the two finished cards while the straggler runs.
                for m in finished:
                    assert await mgr.settle_before_delete(m.id) == "delivered"
                assert set(mgr._agents) == {straggler.id}

            if parent_ended:
                # The parent-end teardown takes its synchronous snapshot first.
                mgr.snapshot_teardown_children(straggler.parent_session_key)

            # The hold deadline passes: run the sweep the timer and the reaper run,
            # then wait for every announce it started (a signal, not a clock).
            await mgr._sweep_digest_holds_async(awake_now() + DIGEST_HOLD_SECS + 5)
            pending = list(mgr._tasks.values())
            if pending:
                await await_until(
                    asyncio.gather(*pending, return_exceptions=True),
                    what="the hold-deadline announces",
                )
    finally:
        mgr._cancel_digest_hold_timers()
    return injected


@pytest.mark.asyncio
async def test_held_results_reach_the_parent_at_the_hold_deadline():
    """Control: with the cards left alone, the sweep forces the partial digest."""
    injected = await _digests_at_hold_deadline(dismiss=False)
    assert len(injected) == 1
    assert "2 of 3 delivered, 1 still running" in injected[0]


@pytest.mark.asyncio
async def test_dismissed_held_results_still_reach_the_parent_at_the_hold_deadline():
    injected = await _digests_at_hold_deadline(dismiss=True)
    assert len(injected) == 1, (
        f"the parent received {len(injected)} digests at the hold deadline: the "
        "dismissed members' held results wait for the straggler instead"
    )
    assert "/work/d0/result.txt" in injected[0] and "/work/d1/result.txt" in injected[0]
    assert "2 of 3 delivered, 1 still running" in injected[0]


@pytest.mark.asyncio
async def test_a_dismissed_held_result_does_not_reach_a_parent_that_ended():
    """The teardown gates a dismissed held member too: no flush into a retired parent."""
    injected = await _digests_at_hold_deadline(dismiss=True, parent_ended=True)
    assert injected == [], "a dismissed held result was flushed into a parent that ended"
