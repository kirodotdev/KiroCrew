"""The gateway's cron service gets its refresh callback when the dashboard state exists.

The gateway creates the cron service before it starts the dashboard, so there is no
state to push to where the service is created. The start that creates the state hands
the service its callback; without it a store another process wrote (``kirocrew cron
add``) reloads on the timer tick and no open Schedule page is told.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from test_slack_gateway_more_coverage import _mock_dashboard_state, _prepared_orchestrator

from kiro_crew.cron import CronService
from kiro_crew.slack import gateway as gw


def _gateway_with_a_real_cron_service(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(gw, "LessonStore", MagicMock())
    orch = _prepared_orchestrator()
    orch.cron_svc = CronService(base_dir=tmp_path)
    orch.dashboard_state = None  # as it is when the cron service is created
    return orch


def _another_process_adds_a_job(tmp_path) -> None:
    CronService(base_dir=tmp_path).add_job(name="cli-job", message="say hi", every_secs=3600)


@pytest.mark.asyncio
async def test_the_dashboard_start_wires_the_cron_refresh(tmp_path, monkeypatch):
    orch = _gateway_with_a_real_cron_service(tmp_path, monkeypatch)
    orch._no_dashboard = False
    state = _mock_dashboard_state()
    monkeypatch.setattr(gw, "start_dashboard", AsyncMock(return_value=(MagicMock(), state)))

    await orch._init_dashboard()
    _another_process_adds_a_job(tmp_path)
    orch.cron_svc._tick_scan_locked()

    state.push_refresh.assert_called_once_with("crons")
