"""A stop that comes while the gateway still starts ends it at once, and in order.

``GatewayOrchestrator.run_until_stopped`` cuts ``run`` where it stands and goes on to the
ordinary exit path, which must find the server the cut start did not return.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from typing import Any

import pytest
from slack_gateway_helpers import _make_orchestrator

from kiro_crew import (
    platform_compat,
    session,
    shutdown_event,
    update_boot_apply,
    workspace_boot_wait,
)
from kiro_crew.config import loosening_provenance
from kiro_crew.dashboard import server
from kiro_crew.slack import gateway
from kiro_crew.testing.wait import finished


@pytest.fixture(autouse=True)
def _no_stop_left_behind() -> Any:
    shutdown_event.clear()
    yield
    shutdown_event.clear()


class _Start:
    """An orchestrator whose ``run`` and exit are the test's; ``log`` holds what happened."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, run: Any) -> None:
        self.orch = _make_orchestrator(test_mode=True)
        self.log: list[Any] = []

        async def _run() -> None:
            self.orch._dashboard_port = 5476
            self.orch._start_can_be_cut = True
            try:
                await run(self)
            except asyncio.CancelledError:
                self.log.append("cut")
                raise

        async def _exit(*_a: Any) -> None:
            assert self.orch._start_can_be_cut is False, "the exit itself is never cut"
            self.log.append("exit")

        monkeypatch.setattr(self.orch, "run", _run)
        monkeypatch.setattr(self.orch, "_shutdown_and_exit", _exit)

    async def until_stopped(self) -> None:
        await finished(self.orch.run_until_stopped(), "the gateway")


async def _restores_for_ever(start: _Start) -> None:
    asyncio.get_running_loop().call_soon(shutdown_event.set)
    await asyncio.get_running_loop().create_future()


@pytest.mark.asyncio
async def test_a_stop_cuts_the_start_and_takes_the_exit_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = _Start(monkeypatch, _restores_for_ever)
    await start.until_stopped()
    assert start.log == ["cut", "exit"]
    task = asyncio.current_task()
    assert task is not None and task.cancelling() == 0, "the exit path can await"


@pytest.mark.asyncio
async def test_the_exit_gets_the_server_whose_start_was_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its cleanup hooks stop the apps, and its chats are saved. The port is the bound one,
    which with ``--port auto`` nobody knows before the listener accepts: the exit withdraws
    the credential of that port."""
    runner, state = SimpleNamespace(), SimpleNamespace()

    async def _serves(start: _Start) -> None:
        start.orch._dashboard_port = 0
        start.orch._hold_starting_server(runner, state, 51234)
        await _restores_for_ever(start)

    start = _Start(monkeypatch, _serves)
    await start.until_stopped()
    assert (start.orch._dashboard_runner, start.orch.dashboard_state) == (runner, state)
    assert start.orch._dashboard_port == 51234


@pytest.mark.asyncio
async def test_a_start_that_bound_nothing_leaves_the_ports_credentials_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """They are another gateway's: this one can be waiting for the port that one serves."""
    start = _Start(monkeypatch, _restores_for_ever)
    await start.until_stopped()
    assert start.orch._dashboard_port == 0
    assert start.orch.dashboard_state is None


@pytest.mark.asyncio
async def test_a_step_that_absorbs_the_cut_gets_another(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "_CUT_AGAIN_SECS", 0)

    async def _absorbs(start: _Start) -> None:
        shutdown_event.set()
        for _ in range(2):
            try:
                await asyncio.get_running_loop().create_future()
            except asyncio.CancelledError:
                start.log.append("absorbed")
        await asyncio.get_running_loop().create_future()

    start = _Start(monkeypatch, _absorbs)
    await start.until_stopped()
    assert start.log == ["absorbed", "absorbed", "cut", "exit"]


@pytest.mark.asyncio
async def test_a_stop_right_before_the_start_can_be_cut_ends_it_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A staged start hears of a stop before the gateway handles one itself. Who waits for the
    stop looks once whether the start can be cut, so one that comes a moment too early is
    ``run``'s own to see."""
    orch = _make_orchestrator(test_mode=True)
    runner = SimpleNamespace()
    orch._listener = SimpleNamespace(
        gateway_stops_itself=False, stop_guards=lambda: None, served_port=51234, runner=runner
    )
    ended: list[Any] = []

    async def _nothing() -> None:
        return None

    async def _stopped_meanwhile() -> None:
        shutdown_event.set()
        for _turn in range(5):  # the one look is over in the first of these
            await asyncio.sleep(0)

    async def _exit() -> None:
        ended.append((orch._dashboard_runner, orch._dashboard_port))

    monkeypatch.setattr(workspace_boot_wait, "wait_for_saved_workspace", _nothing)
    monkeypatch.setattr(loosening_provenance, "prime_host_verdict", lambda: None)
    monkeypatch.setattr(platform_compat, "raise_nofile_soft_limit", lambda _limit: None)
    monkeypatch.setattr(update_boot_apply, "settle_last_update", _stopped_meanwhile)
    monkeypatch.setattr(orch, "_install_shutdown_signal_handlers", lambda: None)
    monkeypatch.setattr(orch, "_shutdown_and_exit", _exit)
    monkeypatch.setattr(
        session, "cleanup_orphaned_sessions", lambda **_how: pytest.fail("the start went on")
    )
    await finished(orch.run_until_stopped(), "the gateway")
    assert ended == [(runner, 51234)]


@pytest.mark.asyncio
async def test_a_running_gateway_ends_through_its_own_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _serves(start: _Start) -> None:
        start.orch._start_can_be_cut = False
        asyncio.get_running_loop().call_soon(shutdown_event.set)
        await shutdown_event.wait()
        await asyncio.sleep(0)
        await start.orch._shutdown_and_exit()

    start = _Start(monkeypatch, _serves)
    await start.until_stopped()
    assert start.log == ["exit"]


@pytest.mark.asyncio
async def test_a_cancel_that_is_no_stop_goes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    begun = asyncio.Event()

    async def _waits(_start: _Start) -> None:
        begun.set()
        await asyncio.get_running_loop().create_future()

    start = _Start(monkeypatch, _waits)
    task = asyncio.create_task(start.orch.run_until_stopped())
    await finished(begun.wait(), "the start")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled gateway")
    assert start.log == ["cut"]


@pytest.mark.asyncio
async def test_a_start_that_refuses_keeps_its_exit_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _refuses(_start: _Start) -> None:
        raise SystemExit(3)

    start = _Start(monkeypatch, _refuses)
    with pytest.raises(SystemExit) as refused:
        await start.orch.run_until_stopped()
    assert refused.value.code == 3
    assert start.log == []


def test_the_handlers_are_in_place_before_a_start_step_leaves_a_process_behind() -> None:
    """The armed update takes SIGTERM for itself while it applies, so not before it."""
    run = inspect.getsource(gateway.GatewayOrchestrator.run)
    installed = run.index("self._install_shutdown_signal_handlers()")
    assert run.index("await apply_armed_update_at_boot()") < installed
    assert installed < run.index("self._start_can_be_cut = True") < run.index("_init_services()")
    assert run.count("self._install_shutdown_signal_handlers()") == 1
    assert "run_until_stopped()" in inspect.getsource(gateway.run_gateway)


def test_the_start_hands_its_server_over_before_the_first_app_can_run() -> None:
    """The apps start with the restore's passes (``start_around_tabs``), and the exit path
    stops both through the server it was handed."""
    dashboard = inspect.getsource(server.start_dashboard)
    handed = dashboard.index("on_serving(runner, state, _served_port)")
    assert dashboard.index("boot_tabs.kick(state)") < handed
    assert handed < dashboard.index("tab_restore.start(")
    assert "_kick_app_start(" not in dashboard
    assert "_kick_app_start(state" in inspect.getsource(server._start_beside_tabs)
    wired = inspect.getsource(gateway.GatewayOrchestrator._init_dashboard)
    assert "on_serving=self._hold_starting_server" in wired
    assert "restore_in_background=True" in wired
