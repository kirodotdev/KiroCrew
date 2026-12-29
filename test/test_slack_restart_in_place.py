"""Slack's ``/kirocrew restart`` on a gateway no generated service definition launched.

Exiting is a restart only when a service manager starts the process again. The
``INVOCATION_ID`` systemd sets and the pod marker pass to every descendant of a unit, so
a gateway started by hand from such a shell carries them with nothing to relaunch it. It
must re-exec itself in place, and never end its process.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from kiro_crew import platform_compat, restart_pending
from kiro_crew.dashboard import chat as dashboard_chat
from kiro_crew.dashboard.handlers import updates
from kiro_crew.slack import events, events_queue
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class _Gateway:
    """An orchestrator stand-in on the real handler and the real in-place restart."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.order: list[str] = []
        self.audit: list[tuple[str, str]] = []
        self.respond = AsyncMock(side_effect=lambda text, **_k: self.order.append(text))
        self.state = SimpleNamespace(
            _slots={},
            _gateway_restart_in_progress=False,
            _gateway_restart_task=None,
            _background_tasks=set(),
            _gateway_restart_refusal="An earlier restart's refusal",
            _update_progress=None,
            push_update_progress=self._progress,
            sessions=SimpleNamespace(close_all=self._close_all),
        )
        self.orch = SimpleNamespace(
            sessions=self.state.sessions, dashboard_state=self.state, _handler_tasks=set()
        )
        sel = MagicMock()
        sel.log_tool_invocation = lambda **row: self.audit.append(
            (row["outcome"], row["resources"])
        )
        monkeypatch.setattr(events, "sel", lambda: sel)
        monkeypatch.setattr(events, "is_owner", lambda _caller: True)
        monkeypatch.setattr(platform_compat, "hard_exit", lambda c: self.order.append(f"exit {c}"))
        monkeypatch.setattr("kiro_crew.cli.drain_log_queue_before_hard_exit", AsyncMock())
        monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: "/launcher")
        monkeypatch.setattr(updates, "flush_breadcrumb_writes", lambda _timeout: None)
        monkeypatch.setattr(
            updates, "reexec_launcher", Mock(side_effect=lambda *_a: self.order.append("exec"))
        )
        monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
        monkeypatch.delenv("KIROCREW_SERVICE_MANAGED", raising=False)

    def _progress(self, step: str, detail: str = "") -> None:
        self.state._update_progress = {"step": step, "detail": detail}

    async def _close_all(self, **_kwargs: object) -> None:
        self.order.append("close_all")

    async def restart(self) -> None:
        """The command, then every task it started."""

        async def run() -> None:
            await events._handle_restart(self.orch, "U1", "", self.respond)
            await self.settle()

        await asyncio.wait_for(run(), 30)

    async def settle(self) -> None:
        """Wait for the restart task and the reporter, which no restart drain may own."""
        loop = asyncio.get_running_loop()
        while tasks := {
            *self.state._background_tasks,
            *self.orch._handler_tasks,
            *(task for task in events_queue._bg_tasks if task.get_loop() is loop),
        }:
            await asyncio.wait(tasks)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    return _Gateway(monkeypatch)


_NOTICE = "♻️ Restarting gateway…"


@pytest.mark.parametrize(
    "inherited",
    [
        pytest.param({}, id="plain-shell"),
        pytest.param({"INVOCATION_ID": "unit"}, id="shell-under-a-unit"),
        pytest.param({"INVOCATION_ID": "unit", "KIROCREW_POD": "1"}, id="shell-under-a-pod"),
    ],
)
@pytest.mark.asyncio
async def test_a_gateway_nothing_relaunches_restarts_in_place(
    inherited: dict[str, str], gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("INVOCATION_ID", "KIROCREW_POD"):
        monkeypatch.delenv(name, raising=False)
    for name, value in inherited.items():
        monkeypatch.setenv(name, value)

    await gateway.restart()

    assert gateway.order == [_NOTICE, "close_all", "exec"]
    assert gateway.audit == [("approved", "user=U1")]
    assert not restart_pending.held()


@pytest.mark.asyncio
async def test_a_managed_service_still_exits_for_its_manager(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The marker is out of the environment once the dashboard starts; the kept copy counts."""
    from kiro_crew.config.loader import launched_as_managed_service

    monkeypatch.setattr(
        platform_compat, "kept_for_reexec", lambda: {"KIROCREW_SERVICE_MANAGED": "1"}
    )
    assert launched_as_managed_service()

    await gateway.restart()

    assert gateway.order == [_NOTICE, "close_all", "exit 1"]


@pytest.mark.asyncio
async def test_a_restart_with_nothing_to_exec_is_refused_and_keeps_serving(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> str:
        raise ValueError("not executable")

    monkeypatch.setattr(updates, "resolve_restart_launcher", broken)

    await gateway.restart()

    assert gateway.order == [_NOTICE, "⛔ Cannot restart: invalid gateway launcher path"]
    assert gateway.audit == [
        ("approved", "user=U1"),
        ("denied", "user=U1,reason=restart_launcher_invalid"),
    ]
    assert not restart_pending.held()


@pytest.mark.asyncio
async def test_a_restart_refused_after_it_started_tells_the_owner_why(gateway: _Gateway) -> None:
    """The admission drain refuses after the command returned, so the reply comes later."""
    refusal = SimpleNamespace(admitted=False, reason="callbacks_not_drained", detail=lambda: "Busy")
    gateway.state._restart_admission = AsyncMock(return_value=refusal)

    await gateway.restart()

    gateway.state._restart_admission.assert_awaited_once_with(force=True)
    assert gateway.order == [_NOTICE, "⛔ Busy"]


@pytest.mark.asyncio
async def test_joining_a_dashboard_restart_does_not_hold_up_its_drain(gateway: _Gateway) -> None:
    """A restart that is not forced drains the handler tasks; the reporter is not one."""
    orch = gateway.orch
    orch.sessions = None
    orch._live_update_handler_tasks = lambda: GatewayOrchestrator._live_update_handler_tasks(orch)

    async def admit(*, force: bool) -> SimpleNamespace:
        drained = await GatewayOrchestrator._drain_update_callback_work(
            orch, timeout=FALLBACK_TIMEOUT_SECS, include_turns=not force
        )
        return SimpleNamespace(admitted=drained, reason="drain", detail=lambda: "Not drained")

    gateway.state._restart_admission = admit
    answer = await updates._start_gateway_restart(gateway.state, force=False)
    assert answer.status == 200

    await gateway.restart()

    assert gateway.order == [_NOTICE, "close_all", "exec"]


@pytest.mark.asyncio
async def test_a_restart_that_raises_tells_the_owner_it_failed(gateway: _Gateway) -> None:
    gateway.state._restart_admission = AsyncMock(side_effect=RuntimeError("boom"))

    await gateway.restart()

    assert gateway.order == [_NOTICE, "⛔ Restart failed — check logs"]


@pytest.mark.parametrize(
    "progress",
    [
        pytest.param({"step": "failed", "detail": "Update cancelled by user"}, id="overwritten"),
        pytest.param(None, id="cleared"),
    ],
)
@pytest.mark.asyncio
async def test_an_update_cancel_does_not_hide_the_refusal_of_a_joined_restart(
    progress: dict[str, str] | None, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The overnight update calls ``_restart_gateway`` directly, with no task on the state.

    ``POST /api/update/cancel`` writes the shared update progress before the reporter's
    next look, so the reporter must not read the reason from there.
    """
    from kiro_crew.apps import auto_update

    settling, give_up = asyncio.Event(), asyncio.Event()

    async def settle(_timeout: float) -> bool:
        settling.set()
        await give_up.wait()
        return False

    monkeypatch.setattr(auto_update, "settle_for_restart", settle)
    night = asyncio.create_task(
        updates._restart_gateway(gateway.state, force=True, admission_held=True)
    )
    await settling.wait()

    await events._handle_restart(gateway.orch, "U1", "", gateway.respond)
    assert gateway.order == [_NOTICE]
    give_up.set()
    assert await night is False
    gateway.state._update_progress = progress
    await asyncio.wait_for(gateway.settle(), 30)

    assert gateway.order == [_NOTICE, f"⛔ {auto_update.RESTART_REFUSED_DETAIL}"]


@pytest.mark.parametrize("refused_by", ["overlap", "launcher"])
@pytest.mark.asyncio
async def test_a_refusal_the_request_did_not_meet_is_recorded(
    refused_by: str, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both checks run again once the restart holds its claim."""
    if refused_by == "overlap":
        monkeypatch.setattr(restart_pending, "refusal", lambda: ("busy", "A removal is running"))
        expected = "A removal is running"
    else:
        monkeypatch.setattr(updates, "resolve_restart_launcher", Mock(side_effect=ValueError))
        expected = "Cannot restart: invalid gateway launcher path"

    assert await updates._restart_gateway(gateway.state) is False

    assert gateway.state._gateway_restart_refusal == expected
    assert gateway.state._update_progress == {"step": "error", "detail": expected}
