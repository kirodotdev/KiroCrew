"""A relay move keeps the uptime and shows in the gateway log at its default level.

A make-before-break move leaves no gap, so ``connected_at`` stays where the first
connection set it. Each move writes one INFO line past the WARNING gate
``agent.log_level`` leaves by default, and a drain the relay ends with 1012 while
relayed HTTP requests are still open says how many it cut, at WARNING.
"""

from __future__ import annotations

import itertools
import logging
import types
from typing import Iterator, List, Tuple

import pytest
from relay_client_helpers import (
    FakeCrew,
    FakeRelay,
    make_client,
    ready_frame,
    stop,
    valid_message,
)

from kiro_crew.relay_client.client import STATE_CONNECTED
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio


class _GatewayLog(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.NOTSET)
        self.lines: List[Tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == "kiro_crew.relay_client.client":
            self.lines.append((record.levelno, record.getMessage()))


@pytest.fixture
def wall_clock(monkeypatch) -> None:
    """A wall clock that moves on every read, so a reset ``connected_at`` always differs."""
    ticks = itertools.count(1000)
    fake = types.SimpleNamespace(time=lambda: float(next(ticks)))
    monkeypatch.setattr("kiro_crew.relay_client.client.time", fake)


@pytest.fixture
def gateway_log() -> Iterator[_GatewayLog]:
    """The ``kiro_crew`` logger at its default WARNING gate, with a handler on it."""
    crew = logging.getLogger("kiro_crew")
    handler, level = _GatewayLog(), crew.level
    crew.addHandler(handler)
    crew.setLevel(logging.WARNING)
    try:
        yield handler
    finally:
        crew.removeHandler(handler)
        crew.setLevel(level)


async def test_a_move_keeps_the_uptime_and_writes_one_line_at_the_default_level(
    gateway_log, wall_clock
) -> None:
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, _, ingress = make_client(relay, crew)
        await client.start()
        try:
            old = await relay.next_leg()
            await old.handshake()
            await async_wait_until(lambda: client.state == STATE_CONNECTED)
            connected_at = client.snapshot()["connected_at"]
            assert connected_at

            await old.send(valid_message("frames/reconnect", 1))
            new = await relay.next_leg()
            await new.handshake()
            await async_wait_until(lambda: client.moves == 1)
            assert await old.wait_closed() == 1000

            assert client.snapshot()["connected_at"] == connected_at
            moved = [m for lv, m in gateway_log.lines if lv == logging.INFO]
            assert moved == [
                "relay connection moved (max-age); 1 moves since the relay client started"
            ]
        finally:
            crew.release.set()
            await stop(client, ingress)


async def test_a_redial_after_a_drop_starts_the_uptime_again(wall_clock) -> None:
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, _, ingress = make_client(relay, crew)
        await client.start()
        try:
            first = await relay.next_leg()
            await first.handshake()
            await async_wait_until(lambda: client.state == STATE_CONNECTED)
            connected_at = client.snapshot()["connected_at"]
            await first.close(1001)
            second = await relay.next_leg()
            await second.handshake()
            await async_wait_until(lambda: relay.dials == 2 and client.state == STATE_CONNECTED)
            assert client.snapshot()["connected_at"] > connected_at
            assert client.moves == 0
        finally:
            crew.release.set()
            await stop(client, ingress)


async def test_a_1012_that_ends_a_drain_logs_how_many_requests_it_cut(gateway_log) -> None:
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, _, ingress = make_client(relay, crew)
        await client.start()
        try:
            old = await relay.next_leg()
            await old.handshake()
            await async_wait_until(lambda: client.state == STATE_CONNECTED)
            head = valid_message("frames/request", path="/slow", query="", headers={})
            await old.send(head)
            await old.send({"type": "request-end", "id": head["id"]})
            await async_wait_until(lambda: crew.seen)

            await old.send(valid_message("frames/reconnect", 1))
            new = await relay.next_leg()
            await new.handshake()
            await async_wait_until(lambda: client._draining is not None)
            await old.close(1012)
            await async_wait_until(lambda: client._draining is None and not client._background)

            warnings = [m for lv, m in gateway_log.lines if lv == logging.WARNING]
            assert warnings == [
                "relay move: the relay ended the old connection (1012) with 1 relayed "
                "HTTP requests still open; they were cut"
            ]
        finally:
            crew.release.set()
            await stop(client, ingress)


async def test_a_move_whose_old_connection_ended_first_starts_the_uptime_again(
    wall_clock,
) -> None:
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, _, ingress = make_client(relay, crew)
        await client.start()
        try:
            old = await relay.next_leg()
            await old.handshake()
            await async_wait_until(lambda: client.state == STATE_CONNECTED)
            connected_at = client.snapshot()["connected_at"]
            (old_conn,) = client._live

            await old.send(valid_message("frames/reconnect", 1))
            new = await relay.next_leg()
            await new.recv_type("hello")
            # The relay ends the old connection before the replacement is ready:
            # nothing served the endpoint in between.
            await old.close(1012)
            await async_wait_until(lambda: not old_conn.serving)
            await new.send(ready_frame())
            await async_wait_until(lambda: client.moves == 1)

            assert client.snapshot()["connected_at"] > connected_at
        finally:
            crew.release.set()
            await stop(client, ingress)
