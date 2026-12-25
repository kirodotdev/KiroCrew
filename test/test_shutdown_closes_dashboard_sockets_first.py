"""The gateway's stop closes the dashboard sockets before its slow steps.

The page marks itself offline when its socket closes. Closed at the end of the
teardown, the page read "online" for up to the whole graceful budget while its
reads already failed, so the stop closes them first and the late
``close_all_ws()`` still runs where it always did.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_helpers import _make_orchestrator, _mock_dashboard_state

from kiro_crew.testing.wait import finished


@pytest.mark.asyncio
async def test_the_stop_closes_the_dashboard_sockets_before_its_slow_steps(monkeypatch):
    from kiro_crew.dashboard import restart_resume

    order: list[str] = []

    async def record_running_slots(_state, *, stop):
        order.append("record_running_slots")

    monkeypatch.setattr(restart_resume, "record_running_slots", record_running_slots)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat.save_all_slots_to_history",
        lambda _state: order.append("save_slots"),
    )
    orch = _make_orchestrator()
    state = _mock_dashboard_state()
    state.close_ws_for_shutdown = AsyncMock(side_effect=lambda: order.append("early_close"))
    state.close_all_ws = AsyncMock(side_effect=lambda: order.append("close_all_ws"))
    orch.dashboard_state = state
    orch._dashboard_runner = MagicMock()
    orch._dashboard_runner.cleanup = AsyncMock(side_effect=lambda: order.append("release"))
    # A run-marker clear still running, which ends only once the session close has begun.
    closing = asyncio.Event()
    orch.sessions = MagicMock(close_all=AsyncMock(side_effect=closing.set))

    async def _clear_marker():
        await closing.wait()
        order.append("marker_cleared")

    marker = orch._marker_write_task = asyncio.create_task(_clear_marker())
    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.shutdown = AsyncMock(side_effect=lambda: order.append("autonudge_drain"))
    orch.autonudge_svc.settle_admitted_writes = AsyncMock(return_value=0)
    orch.cron_svc = MagicMock()
    orch.cron_svc.stop = AsyncMock(side_effect=lambda: order.append("cron_stop"))

    try:
        await finished(orch._shutdown(), "the shutdown")
    finally:
        marker.cancel()
        await asyncio.gather(marker, return_exceptions=True)

    assert order[0] == "early_close", order
    assert order.index("early_close") < order.index("record_running_slots")
    assert order.index("early_close") < order.index("save_slots")
    assert order.index("early_close") < order.index("autonudge_drain")
    assert order.index("early_close") < order.index("cron_stop")
    # The late close still runs, after the cron stop, as before.
    assert order.index("cron_stop") < order.index("close_all_ws")
    # The listener is released only once this gateway's marker is gone.
    assert order.index("marker_cleared") < order.index("release")
    state.close_ws_for_shutdown.assert_awaited_once()
