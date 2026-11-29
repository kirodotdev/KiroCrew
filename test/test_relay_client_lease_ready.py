"""A host connection that reaches ready is reported to the lease service at once.

The lease call before the dial says ``NOT_CONNECTED``, and teammates' Crew lists
read the control plane's copy, so without this the Crew reads as reconnecting
until the next renewal, about a minute later.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from relay_client_helpers import FakeCrew, FakeRelay, make_client
from test_relay_client_lease import FakeLeaseService, StepClock, answer, calls, make_source

from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio


async def test_ready_renews_at_once_and_only_while_the_last_call_said_not_connected(
    tmp_path: Path,
) -> None:
    async with FakeLeaseService() as lease:
        lease.queue(200, answer(0))
        lease.queue(200, answer(1))
        clock = StepClock()
        source = make_source(lease, tmp_path, clock)
        # Before any call there is no lease to report on.
        source.relay_ready()
        assert lease.requests == []
        up = {"now": False}
        source.track_relay(lambda: up["now"])
        try:
            await source.current()
            assert await clock.next_sleep() == answer(0)["renewInSeconds"]
            up["now"] = True
            source.relay_ready()
            # No wait runs out: the ready itself brings the call.
            await calls(lease, 2)
            assert await clock.next_sleep() == answer(1)["renewInSeconds"]
            # The last call said CONNECTED, so another ready sends nothing.
            source.relay_ready()
            assert len(lease.requests) == 2
        finally:
            await source.aclose()
    assert [r["body"]["relay"]["connectionStatus"] for r in lease.requests] == [
        "NOT_CONNECTED",
        "CONNECTED",
    ]


async def test_a_connection_ready_while_a_call_was_out_is_reported_after_it(
    tmp_path: Path,
) -> None:
    async with FakeLeaseService() as lease:
        lease.queue(200, answer(0))
        lease.queue(200, answer(1))
        source = make_source(lease, tmp_path, StepClock())
        # NOT_CONNECTED when the call's body is built, connected by its answer.
        reads = iter([False])
        source.track_relay(lambda: next(reads, True))
        try:
            await source.current()
            await calls(lease, 2)
        finally:
            await source.aclose()
    assert [r["body"]["relay"]["connectionStatus"] for r in lease.requests] == [
        "NOT_CONNECTED",
        "CONNECTED",
    ]


async def test_the_client_tells_its_source_when_a_connection_reaches_ready() -> None:
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, source, _ = make_client(relay, crew)
        await client.start()
        try:
            leg = await relay.next_leg()
            assert source.ready_reports == 0
            await leg.handshake()
            await async_wait_until(lambda: source.ready_reports == 1)
        finally:
            await client.stop()
