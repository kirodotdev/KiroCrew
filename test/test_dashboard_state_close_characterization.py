from __future__ import annotations

import asyncio

import pytest

from kiro_crew.dashboard import websocket_hub
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.testing.wait import await_until


class _FlushTask:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    def cancel(self) -> None:
        self._events.append("flush.cancel")


class _Socket(dict):
    """An open socket: a mapping of flags plus ``closed``, hashed by identity."""

    __hash__ = object.__hash__

    def __init__(
        self, name: str, events: list[str], *, fail: bool = False, hang: bool = False
    ) -> None:
        super().__init__()
        self.name = name
        self.closed = False
        self.code: int | None = None
        self._events = events
        self._fail = fail
        self._hang = hang

    def __eq__(self, other: object) -> bool:
        return self is other

    async def close(self, *, code: int = 1000, message: bytes = b"") -> None:
        self._events.append(f"{self.name}.close")
        self.code = code
        if self._fail:
            raise ConnectionResetError(self.name)
        if self._hang:
            # A browser that never sends its close reply.
            await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_close_all_ws_cancels_flush_then_closes_and_clears_every_registry() -> None:
    events: list[str] = []
    first = _Socket("first", events, fail=True)
    second = _Socket("second", events)
    state = DashboardState.__new__(DashboardState)
    state._flush_task = _FlushTask(events)  # type: ignore[assignment]
    state._ws_clients = [first, second]  # type: ignore[list-item]
    state._owner_ws_clients = {first}  # type: ignore[assignment]
    state._ws_log_subscribers = {first, second}  # type: ignore[assignment]
    state._ws_subagent_subscribers = {second}  # type: ignore[assignment]

    await state.close_all_ws()

    assert events == ["flush.cancel", "first.close", "second.close"]
    assert state._flush_task is None
    assert state._ws_clients == []
    assert state._owner_ws_clients == set()
    assert state._ws_log_subscribers == set()
    assert state._ws_subagent_subscribers == set()


def _state_with(*sockets: _Socket, events: list[str]) -> DashboardState:
    state = DashboardState.__new__(DashboardState)
    state._flush_task = _FlushTask(events)  # type: ignore[assignment]
    state._ws_clients = list(sockets)  # type: ignore[arg-type]
    state._owner_ws_clients = set(sockets)  # type: ignore[assignment]
    state._ws_log_subscribers = set(sockets)  # type: ignore[assignment]
    state._ws_subagent_subscribers = set(sockets)  # type: ignore[assignment]
    return state


@pytest.mark.asyncio
async def test_the_stop_closes_every_socket_going_away_and_leaves_the_flush_loop() -> None:
    """1001, not 1000: the page reads 1000 as a proxy's quiet close and reconnects
    to the stopping gateway, and reads 1001 as an outage at once."""
    events: list[str] = []
    first = _Socket("first", events)
    second = _Socket("second", events)
    state = _state_with(first, second, events=events)
    flush = state._flush_task

    await state.close_ws_for_shutdown()

    assert (first.code, second.code) == (1001, 1001)
    assert events == ["first.close", "second.close"]
    assert state._flush_task is flush
    assert state._ws_clients == []
    assert state._owner_ws_clients == set()
    assert state._ws_log_subscribers == set()
    assert state._ws_subagent_subscribers == set()


@pytest.mark.asyncio
async def test_a_tab_that_never_answers_the_close_does_not_hold_the_stop(monkeypatch) -> None:
    """The stop closes the sockets before it saves the chats, so one browser that
    never sends its close reply must not spend that budget."""
    # The bound under test, not a wait: nothing asserts on elapsed time.
    monkeypatch.setattr(websocket_hub, "SHUTDOWN_WS_CLOSE_SECS", 0.01)  # flake-ok: a bound, no wait
    events: list[str] = []
    stuck = _Socket("stuck", events, hang=True)
    answers = _Socket("answers", events)
    state = _state_with(stuck, answers, events=events)

    await await_until(asyncio.ensure_future(state.close_ws_for_shutdown()), what="the stop")

    assert (stuck.code, answers.code) == (1001, 1001)
    assert state._ws_clients == []
