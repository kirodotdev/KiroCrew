"""What a session start and the boot MCP probe wait for while apps start.

An app's HTTP MCP server is written to the agent config when its backend answers, and a
session reads that config once. A session started a moment after the gateway opened must
therefore not start before the app's server is written, or given up on.
"""

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from app_boot_helpers import current, nothing, row

from kiro_crew import shutdown_event
from kiro_crew.apps import boot_start, starting_servers
from kiro_crew.apps.backend_runtime import tracking
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

APP = "notes"


class _Clock:
    """The clock ``boot_start`` measures the hold with. It moves when the test says so."""

    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(boot_start, "time", clock)
    return clock


@pytest.fixture
def asks(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Every answer a held start got, so a test can tell it is still being held."""
    seen: list[bool] = []
    hold_while = starting_servers.hold_while

    def _hold(pending: Any) -> None:
        def _asked() -> bool:
            seen.append(pending())
            return seen[-1]

        hold_while(_asked)

    monkeypatch.setattr(starting_servers, "hold_while", _hold)
    monkeypatch.setattr(starting_servers, "_POLL_SECS", 0)
    return seen


async def _still_held(asks: list[bool]) -> None:
    before = len(asks)
    await async_wait_until(lambda: len(asks) > before + 1)
    assert asks[-1] is True


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> tracking.AppProcess:
    """The app's spawned backend, whose first health verdict is still to come."""
    ap = tracking.AppProcess(app_name=APP, port=9100)
    monkeypatch.setitem(tracking._processes, APP, ap)
    return ap


_OWN_SERVER = {
    "backend": {"entryPoint": "server.py"},
    "mcpServers": {"api": {"url": "http://localhost:9100/mcp"}},
}


async def _armed(*, spawned: bool = True) -> boot_start.AppStart:
    boot_start.arm([row(APP, **_OWN_SERVER), row("other")])
    start = current()
    if spawned:
        start._spawned.add(APP)
    return start


@pytest.mark.asyncio
async def test_a_session_start_waits_for_a_starting_app_s_mcp_server(
    clock: _Clock, asks: list[bool], record: tracking.AppProcess
) -> None:
    from kiro_crew.providers import acp_lifecycle

    class _ReadsTheConfig(Exception):
        """The start went on to its first step that reads or writes a config file."""

    provider = SimpleNamespace(
        memory_mode="persistent",
        _client=SimpleNamespace(),
        essential_delivery=MagicMock(),
        _disposable_work_dir=False,
        _clear_default_overlay_entry=AsyncMock(side_effect=_ReadsTheConfig),
    )
    await _armed()
    session = asyncio.create_task(acp_lifecycle.start(provider))  # type: ignore[arg-type]
    await _still_held(asks)
    provider._clear_default_overlay_entry.assert_not_awaited()
    record.mcp_healthy = True
    with pytest.raises(_ReadsTheConfig):
        await await_until(session)


@pytest.mark.asyncio
async def test_the_boot_mcp_probe_includes_a_starting_app_s_server(
    clock: _Clock,
    asks: list[bool],
    record: tracking.AppProcess,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import mcp_discovery
    from kiro_crew.dashboard.handlers import mcp

    probe_all = AsyncMock(return_value=[])
    monkeypatch.setattr(mcp_discovery, "probe_all", probe_all)
    await _armed()
    probe = asyncio.create_task(mcp._run_mcp_probe(None))
    await _still_held(asks)
    probe_all.assert_not_awaited()
    record.mcp_healthy = True
    await await_until(probe)
    probe_all.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_stop_ends_the_held_probe_with_no_server_started(
    clock: _Clock,
    asks: list[bool],
    record: tracking.AppProcess,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import mcp_discovery
    from kiro_crew.dashboard.handlers import mcp

    probe_all = AsyncMock(return_value=[])
    monkeypatch.setattr(mcp_discovery, "probe_all", probe_all)
    await _armed()
    probe = asyncio.create_task(mcp._run_mcp_probe(None))
    await _still_held(asks)
    try:
        shutdown_event.set()
        boot_start.request_stop()
        await await_until(probe)
    finally:
        shutdown_event.clear()
    probe_all.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_hold_ends_when_the_backend_is_given_up_on(
    clock: _Clock, record: tracking.AppProcess
) -> None:
    start = await _armed(spawned=False)
    assert start.servers_pending(), "its spawn is not settled yet"
    start._spawned.add(APP)
    assert start.servers_pending(), "its first health verdict is not in yet"
    record.mcp_healthy = False
    assert not start.servers_pending(), "it never answered, so its server is written off"


@pytest.mark.asyncio
async def test_an_app_that_was_not_spawned_holds_nothing(clock: _Clock) -> None:
    """Refused at its vet, or its spawn failed: there is no backend to wait for."""
    start = await _armed()
    assert APP not in tracking._processes
    assert not start.servers_pending()


@pytest.mark.asyncio
async def test_the_hold_is_bounded(clock: _Clock, record: tracking.AppProcess) -> None:
    """A backend that installs its dependencies first can take minutes. The bound counts
    from the start of the apps, so it is not paid again by each session. That start comes
    behind the chats on screen: when a silent disk keeps it back, nobody's first message
    waits for it either."""
    start = await _armed()
    clock.now = math.nextafter(clock.now + boot_start.START_WAIT_SECS, 0)
    assert start.servers_pending()
    clock.now += 1
    assert not start.servers_pending()

    boot_start.begin(nothing, nothing)
    clock.now = math.nextafter(clock.now + boot_start.START_WAIT_SECS, 0)
    assert start.servers_pending()
    clock.now += 1
    assert not start.servers_pending()
    await boot_start.stop()


@pytest.mark.asyncio
async def test_a_session_held_on_its_own_loop_leaves_the_gateway_stoppable(
    clock: _Clock, asks: list[bool], record: tracking.AppProcess
) -> None:
    """A worker thread starts a session on a loop of its own (the pull request watchers
    do). The gateway's main task waits for the stop signal on another loop, and must
    still get it."""
    await _armed()
    loop = asyncio.get_running_loop()
    gateway = asyncio.create_task(shutdown_event.wait())
    await async_wait_until(lambda: shutdown_event._loop is loop)
    await until_parked(shutdown_event._event)
    session = asyncio.create_task(
        asyncio.to_thread(asyncio.run, starting_servers.wait_for_starting_app_servers())
    )
    await _still_held(asks)
    record.mcp_healthy = True
    await await_until(session)
    try:
        shutdown_event.set()
        assert await await_until(gateway) is True
    finally:
        shutdown_event.clear()


@pytest.mark.asyncio
async def test_nothing_is_held_when_no_app_serves_mcp(clock: _Clock) -> None:
    boot_start.arm([row(APP)])
    assert starting_servers._pending is starting_servers._none_pending


@pytest.mark.asyncio
async def test_a_stop_releases_the_held_starts(clock: _Clock, record: tracking.AppProcess) -> None:
    await _armed()
    held = asyncio.create_task(starting_servers.wait_for_starting_app_servers())
    await asyncio.sleep(0)
    assert not held.done()
    await boot_start.stop()
    await await_until(held)


def test_only_a_server_on_the_app_s_own_backend_is_waited_for() -> None:
    """The others are registered by the vet, before the accept: a command the harness
    launches, a remote endpoint, and the fixed address of a backend the gateway does not
    run. An app without servers has nothing to register."""
    own = {"api": {"type": "http", "url": "http://localhost:9100/mcp"}}
    backend = {"entryPoint": "server.py"}
    rows = [
        {"name": "own", "manifest": {"backend": backend, "mcpServers": own}},
        {"name": "self-managed", "manifest": {"mcpServers": own}},
        {
            "name": "remote",
            "manifest": {
                "backend": backend,
                "mcpServers": {"api": {"url": "https://mcp.example.com/mcp"}},
            },
        },
        {
            "name": "command",
            "manifest": {"backend": backend, "mcpServers": {"tool": {"command": "python3"}}},
        },
        {"name": "none", "manifest": {"backend": backend}},
        {"name": "no-manifest"},
    ]
    assert boot_start.serving_mcp(rows) == ["own"]
