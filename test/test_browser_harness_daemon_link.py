"""The daemon's one websocket to the relay closing (a 1011 keepalive ping timeout
after a long idle) ends the session: the supervisor reads disconnected, logs one
WARNING saying why and when, and the next op starts a fresh session once instead of
driving the dead link.

The relay is real, over an in-memory upstream; the daemon is a stand-in that stays
alive, as the real one does after its CDP client closed.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError

from kiro_crew.browser_harness import discover, supervisor
from kiro_crew.browser_harness.relay import CdpRelay
from kiro_crew.browser_harness.supervisor import HarnessHandle, HarnessSupervisor
from kiro_crew.testing.wait import async_wait_until

#: A hang ceiling only: every wait below awaits a signal.
_WAIT = 30.0


class _Upstream:
    """A browser that answers every command with an empty result, or holds one send
    while ``hold`` is set."""

    def __init__(self) -> None:
        self._replies: asyncio.Queue[str | None] = asyncio.Queue()
        self.hold = False
        self.held = asyncio.Event()
        self.release = asyncio.Event()

    async def send(self, raw: str) -> None:
        if self.hold:
            self.held.set()
            await self.release.wait()
        await self._replies.put(json.dumps({"id": json.loads(raw)["id"], "result": {}}))

    async def messages(self) -> AsyncIterator[str]:
        while (raw := await self._replies.get()) is not None:
            yield raw

    async def close(self) -> None:
        self.release.set()
        await self._replies.put(None)


class _Proc:
    returncode: int | None = None


@pytest.fixture
def upstream() -> _Upstream:
    return _Upstream()


@pytest_asyncio.fixture
async def relay(upstream: _Upstream) -> AsyncIterator[CdpRelay]:
    r = CdpRelay()
    await r.start(upstream)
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


def _lost_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == supervisor.__name__
        and r.levelno == logging.WARNING
        and "CDP connection closed" in r.getMessage()
    ]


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
async def test_a_lost_daemon_link_logs_one_warning_with_its_close_code_and_timing(
    tmp_path: Path, relay: CdpRelay, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=supervisor.__name__)
    sup, handle = _connected(tmp_path, relay)
    async with aiohttp.ClientSession() as session:
        await _lose_link(session, relay)
    await async_wait_until(lambda: handle.daemon_link_lost)
    # A second report of the same loss adds no line.
    await sup._on_daemon_link_lost(relay, None, "")
    [line] = _lost_lines(caplog)
    assert re.fullmatch(
        r"browser: the Harness daemon's CDP connection closed \(code 1011 \(keepalive ping"
        r" timeout\)\); last successful browser call: none; browser up \d+s; the next"
        r" browser call restarts it",
        line,
    ), line


@pytest.mark.asyncio
async def test_the_warning_counts_from_the_last_successful_helper_call(
    tmp_path: Path,
    relay: CdpRelay,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger=supervisor.__name__)
    sup, handle = _connected(tmp_path, relay)
    handle.worker = _Proc()  # type: ignore[assignment]
    replies = [{"ok": False, "error": "element not found"}, {"ok": True, "result": "ok"}]

    async def _reply(proc: Any, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        return replies.pop(0)

    monkeypatch.setattr(supervisor, "_worker_request", _reply)
    with pytest.raises(supervisor.HelperError):
        await sup.call("page_info")
    assert handle.last_ok_at is None
    assert await sup.call("page_info") == "ok"
    assert handle.last_ok_at is not None
    await sup._on_daemon_link_lost(relay, None, "")
    [line] = _lost_lines(caplog)
    assert re.search(r"closed \(no close frame\); last successful browser call: \d+s ago;", line)


@pytest.mark.asyncio
async def test_a_client_whose_pings_go_unanswered_reports_its_close_code_and_reason(
    upstream: _Upstream, relay: CdpRelay
) -> None:
    reports: list[tuple[int | None, str]] = []
    reported = asyncio.Event()

    async def _gone(code: int | None, reason: str) -> None:
        reports.append((code, reason))
        reported.set()

    relay.on_clients_gone = _gone
    async with connect(
        # flake-ok: the keepalive timeout is the signal awaited; the parked loop answers no ping
        relay.ws_url,
        ping_interval=0.05,
        ping_timeout=0.25,
        close_timeout=0.25,
    ) as ws:
        # The forward parks on the upstream, so the relay stops reading this client and
        # its pings go unanswered, as they do while the gateway is paused.
        upstream.hold = True
        await ws.send(json.dumps({"id": 1, "method": "Page.navigate", "params": {}}))
        await asyncio.wait_for(upstream.held.wait(), _WAIT)
        with pytest.raises(ConnectionClosedError):
            await asyncio.wait_for(ws.recv(), _WAIT)
    assert reports == []
    upstream.release.set()
    await asyncio.wait_for(reported.wait(), _WAIT)
    assert reports == [(1011, "keepalive ping timeout")]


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
    tmp_path: Path, relay: CdpRelay, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=supervisor.__name__)
    sup, handle = _connected(tmp_path, relay)
    await sup._on_daemon_link_lost(CdpRelay(), 1011, "keepalive ping timeout")
    assert sup.connected and not handle.daemon_link_lost
    async with aiohttp.ClientSession() as session:
        ws = await session.ws_connect(relay.ws_url)
        await async_wait_until(lambda: relay.client_count == 1)
        await relay.close()
        await ws.close()
    assert not handle.daemon_link_lost and sup._connection == supervisor.CONNECTED
    assert _lost_lines(caplog) == []
