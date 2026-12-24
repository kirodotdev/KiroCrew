"""The gateway's stop ends the apps' backends before it closes the HTTP listener.

A routed backend that ends on SIGTERM first posts its queued audit rows to the gateway's
``_sel`` route. The runner's own cleanup closes the listener before it runs the cleanup hooks
that stop the backends, so the rows had nowhere to go. The stop runs the apps' shutdown first.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_helpers import _make_orchestrator, _mock_dashboard_state


@pytest.mark.asyncio
async def test_the_apps_are_stopped_before_the_listener_is_closed(monkeypatch):
    from kiro_crew.dashboard import restart_resume

    order: list[str] = []

    async def record_running_slots(_state, *, stop):
        return None

    monkeypatch.setattr(restart_resume, "record_running_slots", record_running_slots)
    monkeypatch.setattr("kiro_crew.dashboard.chat.save_all_slots_to_history", lambda _s: None)
    orch = _make_orchestrator()
    state = _mock_dashboard_state()
    state.close_ws_for_shutdown = AsyncMock()
    state.close_all_ws = AsyncMock()
    state._app_shutdown_before_close = AsyncMock(side_effect=lambda: order.append("apps_stopped"))
    orch.dashboard_state = state
    orch._dashboard_runner = MagicMock()
    orch._dashboard_runner.cleanup = AsyncMock(side_effect=lambda: order.append("listener_closed"))
    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.shutdown = AsyncMock()
    orch.autonudge_svc.settle_admitted_writes = AsyncMock(return_value=0)
    orch.cron_svc = MagicMock()
    orch.cron_svc.stop = AsyncMock()

    await orch._shutdown()

    assert order == ["apps_stopped", "listener_closed"], order


@pytest.mark.asyncio
async def test_the_listener_still_closes_when_the_app_stop_raises(monkeypatch):
    from kiro_crew.dashboard import restart_resume

    async def record_running_slots(_state, *, stop):
        return None

    monkeypatch.setattr(restart_resume, "record_running_slots", record_running_slots)
    monkeypatch.setattr("kiro_crew.dashboard.chat.save_all_slots_to_history", lambda _s: None)
    orch = _make_orchestrator()
    state = _mock_dashboard_state()
    state.close_ws_for_shutdown = AsyncMock()
    state.close_all_ws = AsyncMock()
    state._app_shutdown_before_close = AsyncMock(side_effect=RuntimeError("hook failed"))
    orch.dashboard_state = state
    orch._dashboard_runner = MagicMock()
    orch._dashboard_runner.cleanup = AsyncMock()
    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.shutdown = AsyncMock()
    orch.autonudge_svc.settle_admitted_writes = AsyncMock(return_value=0)
    orch.cron_svc = MagicMock()
    orch.cron_svc.stop = AsyncMock()

    await orch._shutdown()

    orch._dashboard_runner.cleanup.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_stop_that_outlasts_the_bound_is_not_cancelled_or_run_twice():
    """The listener closes after the bound, and the cleanup hook waits for the same task."""
    import asyncio

    from kiro_crew.dashboard.server_runtime.app_platform import _once

    release = asyncio.Event()
    runs: list[str] = []

    async def sweep() -> None:
        runs.append("started")
        await release.wait()
        runs.append("finished")

    start = _once(sweep)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(start()), timeout=0.05)  # the pre-close wait
    assert runs == ["started"], "the sweep was cancelled by the bound"

    cleanup_hook = asyncio.ensure_future(asyncio.shield(start()))  # the runner's cleanup hook
    release.set()
    await cleanup_hook

    assert runs == ["started", "finished"], runs  # one run, not two
