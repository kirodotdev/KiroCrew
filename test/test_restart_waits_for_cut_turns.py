"""Every restart that closes the sessions waits for the dashboard turns it cut.

The dashboard restart
(``_restart_gateway``) and the Slack ``/kirocrew restart`` (``_handle_restart``)
save every chat slot, then ``close_all()`` the sessions, then exec or exit. A
dashboard turn that was mid-reply when its session closed saves the text its user
watched stream as it unwinds, after that first save. Each test here parks such a
turn mid-unwind and lets it save only once the restart waits on it, or has already
reached its exec or exit; the save must land first.
``test_slack_gateway.py::TestShutdown`` pins the same order for the graceful
shutdown.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard import chat as dashboard_chat
from kiro_crew.dashboard.handlers import updates
from kiro_crew.slack import events


class _CutTurn(asyncio.Future):
    """The task of a dashboard turn ``close_all()`` cut, still unwinding.

    Waiting on a future means registering a done callback on it, whether through
    ``asyncio.wait``, ``wait_for`` or a plain ``await``, so that registration is
    the moment the restart starts waiting for this turn.
    """

    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self.order = order
        self.waited_on = asyncio.Event()

    def add_done_callback(self, fn, *, context=None) -> None:
        if not self.waited_on.is_set():
            self.order.append("waits")
            self.waited_on.set()
        if context is None:
            super().add_done_callback(fn)
        else:
            super().add_done_callback(fn, context=context)


class _Restart:
    """One restart, the turn it cuts, and the order of what happens."""

    def __init__(self) -> None:
        self.order: list[str] = []
        self.turn = _CutTurn(self.order)
        self.state = SimpleNamespace(
            _slots={"s1": SimpleNamespace(task=self.turn)},
            _gateway_restart_in_progress=False,
            push_update_progress=Mock(),
            sessions=SimpleNamespace(close_all=self.close_all),
        )

    async def close_all(self, *_args, **_kwargs) -> None:
        self.order.append("close_all")

    def end(self, label: str) -> Callable[..., None]:
        return lambda *_a, **_k: self.order.append(label)


def _dashboard_restart(restart: _Restart, monkeypatch) -> Awaitable[object]:
    monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(platform_compat, "execv_target_available", lambda _exe: True)
    monkeypatch.setattr(updates, "flush_breadcrumb_writes", lambda _timeout: None)
    monkeypatch.setattr(updates, "reexec_python_module", restart.end("exec"))
    return updates._restart_gateway(restart.state, resolver=lambda: "/python")


def _slack_restart(restart: _Restart, monkeypatch) -> Awaitable[object]:
    monkeypatch.setattr(events, "is_owner", lambda _caller: True)
    monkeypatch.setattr(events, "sel", lambda: MagicMock())
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    monkeypatch.setattr("kiro_crew.cli.drain_log_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(platform_compat, "hard_exit", restart.end("exit"))
    orch = SimpleNamespace(sessions=restart.state.sessions, dashboard_state=restart.state)
    return events._handle_restart(orch, "U1", "", AsyncMock())


_RESTARTS = pytest.mark.parametrize(
    "run, ends_with",
    [
        pytest.param(_dashboard_restart, "exec", id="dashboard"),
        pytest.param(_slack_restart, "exit", id="slack"),
    ],
)


@pytest.fixture
def _first_save_skipped(monkeypatch):
    """The restarts' own save before close_all() is not what these tests watch."""
    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)


@_RESTARTS
@pytest.mark.asyncio
async def test_a_restart_waits_for_the_turn_it_cut_before_it_ends(
    run, ends_with, monkeypatch, _first_save_skipped
):
    monkeypatch.setattr(
        "kiro_crew.gateway_shutdown_budget.DASHBOARD_TURN_UNWIND_SECS", 5.0, raising=False
    )
    restart = _Restart()
    restarting = asyncio.ensure_future(run(restart, monkeypatch))
    waited_on = asyncio.ensure_future(restart.turn.waited_on.wait())
    try:
        await asyncio.wait_for(
            asyncio.wait({waited_on, restarting}, return_when=asyncio.FIRST_COMPLETED), 30
        )
        # The turn's partial-reply save, then its end.
        restart.order.append("saved")
        restart.turn.set_result(None)
        await asyncio.wait_for(restarting, timeout=30)
        assert restart.order == [
            "close_all",
            "waits",
            "saved",
            ends_with,
        ], f"the restart did not wait for the turn it cut: {restart.order}"
    finally:
        waited_on.cancel()
        restart.turn.cancel()
        await asyncio.wait_for(
            asyncio.gather(waited_on, restarting, return_exceptions=True), timeout=30
        )


@_RESTARTS
@pytest.mark.asyncio
async def test_a_planned_restart_records_the_chats_it_cuts_before_close_all(
    run, ends_with, monkeypatch, _first_save_skipped
):
    """Only the slot with a turn in flight; the idle one is left to its owner."""
    from kiro_crew.dashboard import restart_resume

    monkeypatch.setattr(
        "kiro_crew.gateway_shutdown_budget.DASHBOARD_TURN_UNWIND_SECS", 0.2, raising=False
    )
    restart = _Restart()
    restart.state._slots["s1"]._turn_in_flight_generation = 3
    restart.state._slots["idle"] = SimpleNamespace(task=None, _turn_in_flight_generation=0)
    monkeypatch.setattr(
        restart_resume, "write_intent", lambda names: restart.order.append(f"record {names}")
    )
    try:
        await asyncio.wait_for(run(restart, monkeypatch), timeout=30)
        assert restart.order[:2] == ["record ['s1']", "close_all"], restart.order
        assert restart.order[-1] == ends_with, restart.order
    finally:
        restart.turn.cancel()


@_RESTARTS
@pytest.mark.asyncio
async def test_a_restart_never_cancels_or_outwaits_a_hung_turn(
    run, ends_with, monkeypatch, _first_save_skipped
):
    monkeypatch.setattr(
        "kiro_crew.gateway_shutdown_budget.DASHBOARD_TURN_UNWIND_SECS", 0.2, raising=False
    )
    restart = _Restart()
    try:
        await asyncio.wait_for(run(restart, monkeypatch), timeout=30)
        assert restart.order[0] == "close_all", restart.order
        assert restart.order[-1] == ends_with, restart.order
        assert not restart.turn.done(), "a hung turn must be left to the exit, not cancelled"
    finally:
        restart.turn.cancel()


def _marks_saved(restart: _Restart) -> Callable[[object], Awaitable[None]]:
    """Stands in for ``save_at_exit``; any later turn of the loop shows in the order."""

    async def _save(state: object) -> None:
        assert state is restart.state
        restart.order.append("marks saved")
        asyncio.get_running_loop().call_soon(restart.order.append, "the loop ran")

    return _save


@_RESTARTS
@pytest.mark.asyncio
async def test_a_restart_saves_who_wrote_in_each_chat_with_nothing_after_it(
    run, ends_with, monkeypatch, _first_save_skipped
):
    """A turn that opened after the save would come back as if nobody had written it."""
    from kiro_crew.dashboard import kept_wake_marks

    restart = _Restart()
    restart.turn.set_result(None)
    monkeypatch.setattr(kept_wake_marks, "save_at_exit", _marks_saved(restart))
    await asyncio.wait_for(run(restart, monkeypatch), timeout=30)
    assert restart.order[restart.order.index("marks saved") + 1] == ends_with, restart.order


@pytest.mark.asyncio
async def test_a_refused_exec_takes_the_saved_marks_back(monkeypatch, _first_save_skipped):
    """The loop runs again until the process exits, so a mark could change after the save."""
    from kiro_crew.dashboard import kept_wake_marks

    restart = _Restart()
    restart.turn.set_result(None)
    monkeypatch.setattr(kept_wake_marks, "save_at_exit", _marks_saved(restart))

    async def _withdraw() -> None:
        restart.order.append("marks taken back")

    async def _exit(_target) -> None:
        restart.order.append("exit")

    monkeypatch.setattr(kept_wake_marks, "withdraw", _withdraw)
    monkeypatch.setattr(updates, "exit_after_failed_restart_exec", _exit)

    def _refuse(*_a, **_k) -> None:
        raise OSError("exec format error")

    restarting = _dashboard_restart(restart, monkeypatch)
    monkeypatch.setattr(updates, "reexec_python_module", _refuse)
    await asyncio.wait_for(restarting, timeout=30)
    left = [step for step in restart.order if step != "the loop ran"]
    assert left[-3:] == ["marks saved", "marks taken back", "exit"], restart.order
