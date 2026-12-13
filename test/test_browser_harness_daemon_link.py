"""The daemon's one websocket to the relay closing (a 1011 keepalive ping timeout
after a long idle) ends the session: the supervisor reads disconnected, and the next
op starts a fresh session once instead of driving the dead link.

The relay is real, over an in-memory upstream; the daemon is a stand-in that stays
alive, as the real one does after its CDP client closed.
"""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import pytest
import pytest_asyncio

from kiro_crew.browser_harness import discover, supervisor
from kiro_crew.browser_harness.relay import CdpRelay
from kiro_crew.browser_harness.supervisor import HarnessHandle, HarnessSupervisor
from kiro_crew.testing.wait import async_wait_until


class _Upstream:
    """A browser that answers every command with an empty result."""

    def __init__(self) -> None:
        self._replies: asyncio.Queue[str | None] = asyncio.Queue()

    async def send(self, raw: str) -> None:
        await self._replies.put(json.dumps({"id": json.loads(raw)["id"], "result": {}}))

    async def messages(self) -> AsyncIterator[str]:
        while (raw := await self._replies.get()) is not None:
            yield raw

    async def close(self) -> None:
        await self._replies.put(None)


class _Proc:
    returncode: int | None = None


@pytest_asyncio.fixture
async def relay() -> AsyncIterator[CdpRelay]:
    r = CdpRelay()
    await r.start(_Upstream())
    try:
        yield r
    finally:
        await r.close()


def _connected(tmp_path: Path, relay: CdpRelay) -> tuple[HarnessSupervisor, HarnessHandle]:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    choice = discover.BrowserChoice("kiro_chromium", None, True, None)  # type: ignore[arg-type]
    handle = HarnessHandle(choice, relay, _Proc(), None, None)  # type: ignore[arg-type]
    relay.on_clients_gone = functools.partial(sup._on_daemon_link_lost, relay)
    sup._handle = handle
    sup._set(supervisor.CONNECTED, "")
    return sup, handle


async def _lose_link(session: aiohttp.ClientSession, relay: CdpRelay) -> None:
    ws = await session.ws_connect(relay.ws_url)
    await async_wait_until(lambda: relay.client_count == 1)
    await ws.close(code=aiohttp.WSCloseCode.INTERNAL_ERROR, message=b"keepalive ping timeout")
    await async_wait_until(lambda: relay.client_count == 0)


@pytest.mark.asyncio
async def test_a_lost_daemon_link_disconnects_and_the_next_op_starts_once(
    tmp_path: Path, relay: CdpRelay
) -> None:
    sup, handle = _connected(tmp_path, relay)
    async with aiohttp.ClientSession() as session:
        await _lose_link(session, relay)
    await async_wait_until(lambda: not sup.connected)
    assert sup._connection == supervisor.DISCONNECTED
    assert sup._detail == supervisor.DAEMON_LINK_LOST_DETAIL
    starts: list[HarnessHandle] = []
    fresh = HarnessHandle(handle.choice, CdpRelay(), _Proc(), None, None)  # type: ignore[arg-type]

    async def _teardown() -> None:
        sup._handle = None

    async def _start() -> HarnessHandle:
        starts.append(fresh)
        if len(starts) > 1:
            raise supervisor.BrowserUnavailable("the start failed")
        sup._handle = fresh
        sup._set(supervisor.CONNECTED, "")
        return fresh

    sup._teardown = _teardown  # type: ignore[method-assign]
    sup._start = _start  # type: ignore[method-assign]
    assert await sup.ensure() is fresh
    assert await sup.ensure() is fresh
    assert len(starts) == 1 and sup._connection == supervisor.CONNECTED
    # A start that fails is tried once per op, never in a loop.
    fresh.daemon_link_lost = True
    for attempt in (2, 3):
        with pytest.raises(supervisor.BrowserUnavailable):
            await sup.ensure()
        assert len(starts) == attempt


@pytest.mark.asyncio
async def test_a_daemon_that_connects_again_keeps_its_session(
    tmp_path: Path, relay: CdpRelay
) -> None:
    sup, handle = _connected(tmp_path, relay)
    async with aiohttp.ClientSession() as session:
        await _lose_link(session, relay)
        await async_wait_until(lambda: handle.daemon_link_lost)
        ws = await session.ws_connect(relay.ws_url)
        await async_wait_until(lambda: relay.client_count == 1)
        assert sup.connected
        assert await sup.ensure() is handle
        assert not handle.daemon_link_lost and sup._connection == supervisor.CONNECTED
        await ws.close()


@pytest.mark.asyncio
async def test_a_link_lost_on_another_relay_or_by_a_relay_close_changes_nothing(
    tmp_path: Path, relay: CdpRelay
) -> None:
    sup, handle = _connected(tmp_path, relay)
    await sup._on_daemon_link_lost(CdpRelay())
    assert sup.connected and not handle.daemon_link_lost
    async with aiohttp.ClientSession() as session:
        ws = await session.ws_connect(relay.ws_url)
        await async_wait_until(lambda: relay.client_count == 1)
        await relay.close()
        await ws.close()
    assert not handle.daemon_link_lost and sup._connection == supervisor.CONNECTED
