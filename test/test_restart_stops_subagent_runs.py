"""Each in-process restart stops the sub-agent runs once the sessions are closed.

``close_all()`` does not end a sub-agent run on its parent's shared runtime: the run's
turn holds a tenancy on that process, so the close's kill of it is refused
(``authorize_runtime_kill``), and the run would go on calling tools through the MCP
broker stop until the exec or exit. The dashboard restart (``_restart_gateway``) and
the Slack ``/kirocrew restart`` (``_handle_restart``) end such runs as the gateway's
shutdown does, with ``SubagentManager.cancel_all()``, after the sessions close and
before the broker stop and the exec or exit. A stop that never finishes is cut at its
bound, with a warning, so it cannot hold the restart.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard import chat as dashboard_chat
from kiro_crew.dashboard.handlers import updates
from kiro_crew.slack import events

#: How long a restart gets to reach its exec or exit.
_REACHES_END_SECS = 10.0
#: The ceiling on a restart with nothing held, which only a hang reaches.
_RESTART_HANG_SECS = 30.0


class _Restart:
    """The sessions, the sub-agent manager and the broker a restart ends, in call order."""

    def __init__(self, *, held: bool) -> None:
        self.order: list[str] = []
        self.held = held
        self.released = asyncio.Event()
        self.cut = asyncio.Event()
        self.slots: dict[str, SimpleNamespace] = {}

    async def close_all(self, *_args, **_kwargs) -> None:
        self.order.append("close_all")
        self.cut.set()

    async def cancel_all(self) -> None:
        self.order.append("cancel_all")
        if self.held:
            await self.released.wait()

    async def stop_broker(self) -> None:
        self.order.append("broker")

    def end(self, label: str) -> Callable[..., None]:
        return lambda *_args, **_kwargs: self.order.append(label)

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            _slots=self.slots,
            _gateway_restart_in_progress=False,
            push_update_progress=Mock(),
            sessions=SimpleNamespace(close_all=self.close_all),
            subagents=SimpleNamespace(cancel_all=self.cancel_all),
            _mcp_gateway_stop=self.stop_broker,
        )


def _dashboard_restart(restart: _Restart, monkeypatch) -> Awaitable[object]:
    monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(platform_compat, "execv_target_available", lambda _exe: True)
    monkeypatch.setattr(updates, "flush_breadcrumb_writes", lambda _timeout: None)
    monkeypatch.setattr(updates, "reexec_python_module", restart.end("exec"))
    return updates._restart_gateway(restart.state(), resolver=lambda: "/python")


def _slack_restart(restart: _Restart, monkeypatch) -> Awaitable[object]:
    monkeypatch.setattr(events, "is_owner", lambda _caller: True)
    monkeypatch.setattr(events, "sel", lambda: MagicMock())
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    monkeypatch.setattr("kiro_crew.cli.drain_log_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(platform_compat, "hard_exit", restart.end("exit"))
    state = restart.state()
    orch = SimpleNamespace(
        sessions=state.sessions, dashboard_state=state, subagent_mgr=state.subagents
    )
    return events._handle_restart(orch, "U1", "", AsyncMock())


@pytest.mark.parametrize(
    "run, order",
    [
        pytest.param(
            _dashboard_restart, ["close_all", "cancel_all", "broker", "exec"], id="dashboard"
        ),
        pytest.param(_slack_restart, ["close_all", "cancel_all", "exit"], id="slack"),
    ],
)
@pytest.mark.parametrize("held", [False, True], ids=["stops", "never-finishes"])
@pytest.mark.asyncio
async def test_a_restart_stops_the_sub_agent_runs_after_closing_the_sessions(
    run, order, held, monkeypatch, caplog
):
    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
    # A held stop never finishes, so any bound expires; a short one keeps it quick.
    monkeypatch.setattr("kiro_crew.gateway_shutdown_budget.GRACEFUL_SHUTDOWN_SECS", 0.2)
    caplog.set_level(logging.INFO)
    restart = _Restart(held=held)
    restarting = asyncio.ensure_future(run(restart, monkeypatch))
    try:
        done, _pending = await asyncio.wait({restarting}, timeout=_REACHES_END_SECS)
        assert restarting in done, f"the restart is still waiting: {restart.order}"
        restarting.result()
    finally:
        restart.released.set()
    assert restart.order == order
    messages = [record.getMessage() for record in caplog.records]
    if held:
        assert any(
            "stopping sub-agent runs did not finish" in message for message in messages
        ), messages
    else:
        assert any(message.startswith("Restart: sub-agent runs stopped in") for message in messages)


@pytest.mark.parametrize(
    "run, order",
    [
        pytest.param(
            _dashboard_restart,
            ["close_all", "save", "drain", "cancel_all", "broker", "exec"],
            id="dashboard",
        ),
        pytest.param(
            _slack_restart, ["close_all", "save", "drain", "cancel_all", "exit"], id="slack"
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_restart_drains_pending_worker_reports_after_the_cut_turns(run, order, monkeypatch):
    """Both in-place restarts skip the shutdown tail, so each drains the reports itself."""
    from kiro_crew.dashboard import mate_thread_wakes, restart_resume

    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
    monkeypatch.setattr(restart_resume, "record_running_slots", AsyncMock())
    restart = _Restart(held=False)

    async def cut_turn() -> None:
        # A turn close_all() cut: it records its save only after a few more loop
        # passes, so a drain that does not wait for it runs first.
        await restart.cut.wait()
        for _ in range(3):
            await asyncio.sleep(0)
        restart.order.append("save")

    turn = asyncio.ensure_future(cut_turn())
    restart.slots["chat"] = SimpleNamespace(task=turn)

    async def drain(_state: object) -> bool:
        restart.order.append("drain")
        return True

    monkeypatch.setattr(mate_thread_wakes, "drain_pending_writes", drain)
    try:
        # Nothing here is held, so the restart runs to its end on its own; the
        # bound only names a hang.
        await asyncio.wait_for(run(restart, monkeypatch), timeout=_RESTART_HANG_SECS)
    finally:
        turn.cancel()
    assert restart.order == order
