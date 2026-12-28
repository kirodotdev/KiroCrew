"""A process restart never replaces the image in the middle of an unattended app update.

The dashboard restart and the Slack ``/restart`` command skip
``exit_path._shutdown``'s app-update drain, so each waits the budget shutdown gives
an update, holds the loop off new ones, and is refused when the update still applies
at the deadline. The in-flight census leaves an applying update out, because that
wait is what keeps a restart off it.
"""

from __future__ import annotations

import os
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from slack_gateway_helpers import _restore_update_check_cache  # noqa: F401
from slack_gateway_helpers import _make_orchestrator

from kiro_crew import platform_compat
from kiro_crew.apps import auto_update
from kiro_crew.dashboard.handlers import updates


def _executable(tmp_path) -> str:
    """A real native executable, so the restart paths' interpreter guard passes."""
    source = next(
        (c for c in ("/bin/true", "/usr/bin/true", "/bin/cat") if os.path.exists(c)),
        None,
    )
    if source is None:  # pragma: no cover - a POSIX host without any of these
        pytest.skip("no native binary available to copy")
    target = tmp_path / "python"
    shutil.copyfile(source, target)
    platform_compat.chmod_safe(target, 0o700)
    return str(target)


class TestTheCensus:
    def test_an_app_update_mid_apply_is_left_to_the_restarts_own_wait(self):
        orch = _make_orchestrator()
        orch.dashboard_state = None
        orch._session_tasks = {}
        auto_update._APPLYING.add("my-app")
        assert orch._in_flight_work_counts() == (0, 0)


def _dashboard_state() -> SimpleNamespace:
    return SimpleNamespace(
        _gateway_restart_in_progress=False,
        push_update_progress=Mock(),
        sessions=SimpleNamespace(close_all=AsyncMock()),
    )


class TestTheDashboardRestart:
    @pytest.mark.asyncio
    async def test_it_waits_for_an_app_update_and_never_cancels_it(self, monkeypatch, tmp_path):
        order: list[str] = []
        auto_update._APPLYING.add("my-app")

        async def _settle(timeout):
            order.append(f"settle:{timeout}")
            auto_update._APPLYING.discard("my-app")
            # The hold the real settle takes before it waits.
            auto_update._RESTART_HOLD["holders"] += 1
            return True

        monkeypatch.setattr(auto_update, "settle_for_restart", _settle)
        monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
        monkeypatch.setattr(updates, "reexec_launcher", Mock())
        monkeypatch.setattr(updates, "reexec_python_module", lambda *_a, **_k: order.append("exec"))
        state = _dashboard_state()
        state.sessions.close_all.side_effect = lambda: order.append("close_all")

        assert await updates._restart_gateway(state, resolver=lambda: _executable(tmp_path))

        from kiro_crew.gateway_shutdown_budget import UPDATE_INSTALLER_STOP_SECS

        assert order == [f"settle:{UPDATE_INSTALLER_STOP_SECS}", "close_all", "exec"]
        # The stand-in exec returned, so the restart ended and let the loop go.
        assert auto_update.restart_hold_reason() == ""

    @pytest.mark.asyncio
    async def test_the_slack_restart_waits_for_it_before_closing_sessions(self, monkeypatch):
        from kiro_crew.gateway_shutdown_budget import UPDATE_INSTALLER_STOP_SECS
        from kiro_crew.slack.events import _handle_restart
        from kiro_crew.slack.handler import set_owner_id

        order: list[str] = []

        async def _settle(timeout):
            order.append(f"settle:{timeout}")
            return True

        monkeypatch.setattr(auto_update, "settle_for_restart", _settle)
        monkeypatch.setattr("kiro_crew.slack.events.sel", lambda: MagicMock())
        monkeypatch.setattr(
            "kiro_crew.sel.flush_audit_queue_before_hard_exit", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(
            "kiro_crew.cli.drain_log_queue_before_hard_exit", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(platform_compat, "hard_exit", lambda code: order.append(f"exit:{code}"))
        monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
        set_owner_id("U_OWNER")
        orch = MagicMock()
        orch.dashboard_state = None
        orch.subagent_mgr = None
        orch.sessions = MagicMock()
        orch.sessions.close_all = AsyncMock(side_effect=lambda **_k: order.append("close_all"))

        await _handle_restart(orch, "U_OWNER", "", AsyncMock())

        assert order == [f"settle:{UPDATE_INSTALLER_STOP_SECS}", "close_all", "exit:1"]

    @pytest.mark.asyncio
    async def test_an_update_still_applying_at_the_deadline_refuses_the_restart(
        self, monkeypatch, tmp_path
    ):
        # The exec would end the copy with the old installed.json moved aside.
        auto_update._APPLYING.add("my-app")

        async def _settle(timeout):
            auto_update._RESTART_HOLD["holders"] += 1
            return False

        monkeypatch.setattr(auto_update, "settle_for_restart", _settle)
        monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
        execs = Mock()
        monkeypatch.setattr(updates, "reexec_launcher", execs)
        monkeypatch.setattr(updates, "reexec_python_module", execs)
        state = _dashboard_state()

        assert not await updates._restart_gateway(state, resolver=lambda: _executable(tmp_path))

        execs.assert_not_called()
        state.sessions.close_all.assert_not_awaited()
        state.push_update_progress.assert_called_with("error", auto_update.RESTART_REFUSED_DETAIL)
        # The refused restart gives its hold back, so the update loop goes on.
        assert auto_update.restart_hold_reason() == ""
        assert not state._gateway_restart_in_progress

    @pytest.mark.asyncio
    async def test_the_slack_restart_is_refused_the_same_way(self, monkeypatch):
        from kiro_crew.slack.events import _handle_restart
        from kiro_crew.slack.handler import set_owner_id

        order: list[str] = []

        async def _settle(timeout):
            auto_update._RESTART_HOLD["holders"] += 1
            return False

        monkeypatch.setattr(auto_update, "settle_for_restart", _settle)
        monkeypatch.setattr("kiro_crew.slack.events.sel", lambda: MagicMock())
        monkeypatch.setattr(platform_compat, "hard_exit", lambda code: order.append(f"exit:{code}"))
        monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
        set_owner_id("U_OWNER")
        orch = MagicMock()
        orch.dashboard_state = None
        orch.sessions = MagicMock()
        orch.sessions.close_all = AsyncMock(side_effect=lambda **_k: order.append("close_all"))
        respond = AsyncMock()

        await _handle_restart(orch, "U_OWNER", "", respond)

        assert order == []
        respond.assert_awaited_with(f"⛔ {auto_update.RESTART_REFUSED_DETAIL}")
        assert auto_update.restart_hold_reason() == ""

    @pytest.mark.asyncio
    async def test_a_refused_restart_takes_no_hold(self, monkeypatch, tmp_path):
        settle = AsyncMock(return_value=True)
        monkeypatch.setattr(auto_update, "settle_for_restart", settle)
        monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
        state = _dashboard_state()

        assert not await updates._restart_gateway(state, resolver=lambda: str(tmp_path / "gone"))

        settle.assert_not_awaited()
        assert auto_update.restart_hold_reason() == ""
