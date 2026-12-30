"""The broker task that starts MCP event subscriptions and stops them with the broker."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.dashboard import mcp_event_holding, mcp_event_sink
from kiro_crew.events.api import Refused
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


class _Found:
    def __init__(self) -> None:
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1


def _orch() -> Any:
    ready = asyncio.Event()
    ready.set()
    return SimpleNamespace(
        _mcp_launch_approval_ready=ready,
        _background_tasks=set(),
        dashboard_state=SimpleNamespace(_mcp_events=None),
    )


def _start_with(monkeypatch: pytest.MonkeyPatch, outcome: Any, seen: list[Any]) -> None:
    outcomes = list(outcome) if isinstance(outcome, list) else [outcome]

    async def start(orch: Any, socket_path: Any, servers: Any, *, home: Path) -> Optional[_Found]:
        seen.append((socket_path(), servers(), home))
        outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is not None:
            orch.dashboard_state._mcp_events = outcome
        return outcome

    monkeypatch.setattr(mcp_event_sink, "start_mcp_events", start)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: Path("home-of-test"))


@pytest.mark.asyncio
async def test_events_start_with_the_broker_and_stop_with_its_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found, seen = _Found(), []
    _start_with(monkeypatch, found, seen)
    orch = _orch()
    manager = SimpleNamespace(socket_path=Path("gw.sock"))
    mcp_event_holding.hold_mcp_events(orch, manager, frozenset({"fake"}))
    task = orch._mcp_event_subscription_task
    assert task in orch._background_tasks
    await async_wait_until(lambda: orch.dashboard_state._mcp_events is found)
    assert seen == [(Path("gw.sock"), frozenset({"fake"}), Path("home-of-test"))]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    # Stopped with the broker: closed once, and unpublished.
    assert found.closed == 1 and orch.dashboard_state._mcp_events is None
    assert task not in orch._background_tasks


@pytest.mark.asyncio
async def test_a_server_added_to_the_running_broker_is_fronted_for_events_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Any] = []

    async def start(_orch: Any, _socket: Any, servers: Any, *, home: Path, owned: Any) -> None:
        asked.append(servers)

    monkeypatch.setattr(mcp_event_sink, "start_mcp_events", start)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: Path("home-of-test"))
    orch = _orch()
    orch._mcp_stub_servers_started = frozenset({"fake"})
    mcp_event_holding.hold_mcp_events(
        orch, SimpleNamespace(socket_path=None), frozenset({"fake"}), frozenset({"owned"})
    )
    await asyncio.wait_for(orch._mcp_event_subscription_task, FALLBACK_TIMEOUT_SECS)
    (servers,) = asked
    assert servers() == {"fake", "owned"}

    # ``mcp_broker._replace_mcp_targets`` adds one server and drops the other.
    orch._mcp_stub_servers_started = frozenset({"new"})

    assert servers() == {"new", "owned"}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [None, Refused("store_newer", "events store version 9")])
async def test_events_that_do_not_start_end_the_task_and_leave_the_broker(
    monkeypatch: pytest.MonkeyPatch, outcome: Any
) -> None:
    seen: list[Any] = []
    _start_with(monkeypatch, outcome, seen)
    orch = _orch()
    mcp_event_holding.hold_mcp_events(orch, SimpleNamespace(socket_path=None), frozenset())
    task = orch._mcp_event_subscription_task
    await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)
    assert seen and orch.dashboard_state._mcp_events is None


@pytest.mark.asyncio
async def test_a_busy_store_is_tried_again_while_the_broker_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3

    monkeypatch.setattr(mcp_event_holding, "START_RETRY_FIRST_SECS", 0.01)  # flake-ok: fast retry
    found, seen = _Found(), []
    _start_with(monkeypatch, [sqlite3.OperationalError("database is locked"), found], seen)
    orch = _orch()
    mcp_event_holding.hold_mcp_events(orch, SimpleNamespace(socket_path=None), frozenset())
    await async_wait_until(lambda: orch.dashboard_state._mcp_events is found)
    assert len(seen) == 2
    task = orch._mcp_event_subscription_task
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert found.closed == 1


@pytest.mark.asyncio
async def test_owned_servers_are_fronted_beside_the_stubs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    async def start(
        orch: Any, socket_path: Any, servers: Any, *, home: Path, owned: frozenset[str]
    ) -> _Found:
        seen.append((servers(), owned))
        found = _Found()
        orch.dashboard_state._mcp_events = found
        return found

    monkeypatch.setattr(mcp_event_sink, "start_mcp_events", start)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: Path("home-of-test"))
    orch = _orch()
    manager = SimpleNamespace(socket_path=Path("gw.sock"))
    mcp_event_holding.hold_mcp_events(
        orch, manager, frozenset({"fake"}), frozenset({"kirocrew-watch"})
    )
    await async_wait_until(lambda: bool(seen))
    assert seen == [(frozenset({"fake", "kirocrew-watch"}), frozenset({"kirocrew-watch"}))]
    task = orch._mcp_event_subscription_task
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
