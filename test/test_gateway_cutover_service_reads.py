"""The gateway cutover's shared service reads (``gateway_cutover.service``).

``_cached_gateway_start_id`` is the start identity a health read serves: one read in
flight, a finished read reused for ``_GATEWAY_START_ID_TTL``, a read that raises
answered as ``None``. ``_gateway_service_active`` shares one probe between concurrent
cache misses. A caller that is cancelled cancels neither, a read another event loop left
in flight is never joined, and the cutover's own read (``_gateway_start_id``) stays
uncached.

Every service read is a stub at the backend seam: no ``systemctl``, no sleeps. Slow
reads wait on an ``asyncio.Event`` the test sets after every caller has registered,
and the TTL moves on a ``ManualClock`` installed on ``service``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from unittest.mock import AsyncMock

import pytest

from kiro_crew.gateway_cutover import host_tools, service
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

#: Bound on every await the test itself unblocks, so a missed release fails by name.
_BOUND = 10.0
_CALLERS = 8


class _GatedBackend:
    """A service backend whose reads wait until the test sets ``release``."""

    def __init__(self, stamp: str = "stamp-1") -> None:
        self.stamp = stamp
        self.start_id_reads = 0
        self.active_probes = 0
        self.restarts = 0
        self.release = asyncio.Event()

    async def start_id(self) -> str:
        self.start_id_reads += 1
        await self.release.wait()
        return self.stamp

    async def main_pid(self) -> int:
        return os.getpid()

    async def active(self) -> bool:
        self.active_probes += 1
        await self.release.wait()
        return True

    async def restart_detached(self) -> tuple[bool, str]:
        self.restarts += 1
        return True, ""


class _Callers:
    """Counts callers that have entered the reader under test.

    The reader joins or starts the shared read before its first suspension, so
    ``entered == n`` seen from the test means all ``n`` callers have registered.
    """

    def __init__(self) -> None:
        self.entered = 0

    async def start_id(self) -> str | None:
        self.entered += 1
        return await service._cached_gateway_start_id()

    async def service_active(self) -> bool:
        self.entered += 1
        return await service._gateway_service_active()


async def _registered(callers: _Callers, count: int) -> None:
    await async_wait_until(
        lambda: callers.entered == count, describe=lambda: f"{callers.entered} entered"
    )


@pytest.mark.asyncio
async def test_concurrent_start_id_reads_share_one_identity_read(monkeypatch):
    backend = _GatedBackend("stamp-1")
    monkeypatch.setattr(service, "_gateway_backend", lambda: backend)
    callers = _Callers()

    tasks = [asyncio.ensure_future(callers.start_id()) for _ in range(_CALLERS)]
    await _registered(callers, _CALLERS)
    await until_parked(backend.release)
    assert backend.start_id_reads == 1

    backend.release.set()
    answers = await await_until(asyncio.gather(*tasks), what="every start id read answered")

    assert answers == ["stamp-1"] * _CALLERS
    assert backend.start_id_reads == 1


@pytest.mark.asyncio
async def test_a_finished_read_is_reused_for_the_ttl_then_read_again(monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, service)
    start_id = AsyncMock(side_effect=["stamp-1", "stamp-2"])
    monkeypatch.setattr(service, "_gateway_start_id", start_id)
    callers = _Callers()

    assert await callers.start_id() == "stamp-1"
    clock.advance(service._GATEWAY_START_ID_TTL / 2)
    assert await callers.start_id() == "stamp-1"
    assert start_id.await_count == 1

    clock.advance(service._GATEWAY_START_ID_TTL / 2)
    assert await callers.start_id() == "stamp-2"
    assert start_id.await_count == 2


@pytest.mark.asyncio
async def test_a_read_that_raises_answers_none_and_is_reused_for_the_ttl(monkeypatch, caplog):
    ManualClock().install(monkeypatch, service)
    start_id = AsyncMock(side_effect=RuntimeError("systemctl show timed out"))
    monkeypatch.setattr(service, "_gateway_start_id", start_id)
    callers = _Callers()

    with caplog.at_level(logging.DEBUG, logger=host_tools.logger.name):
        assert await callers.start_id() is None
    assert "start identity read failed" in caplog.text
    assert await callers.start_id() is None
    assert start_id.await_count == 1


@pytest.mark.asyncio
async def test_a_cancelled_caller_does_not_cancel_the_shared_read(monkeypatch):
    backend = _GatedBackend("stamp-1")
    monkeypatch.setattr(service, "_gateway_backend", lambda: backend)
    callers = _Callers()

    dropped = asyncio.ensure_future(callers.start_id())
    kept = asyncio.ensure_future(callers.start_id())
    await _registered(callers, 2)
    await until_parked(backend.release)
    dropped.cancel()
    await asyncio.wait([dropped], timeout=_BOUND)
    assert dropped.cancelled()

    backend.release.set()
    assert await await_until(kept, what="the kept start id read answered") == "stamp-1"
    assert backend.start_id_reads == 1


@pytest.mark.asyncio
async def test_concurrent_service_active_misses_share_one_probe(monkeypatch):
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_ACTIVE", None)
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_CHECK_AT", 0.0)
    backend = _GatedBackend()
    monkeypatch.setattr(service, "_gateway_backend", lambda: backend)
    callers = _Callers()

    tasks = [asyncio.ensure_future(callers.service_active()) for _ in range(_CALLERS)]
    await _registered(callers, _CALLERS)
    await until_parked(backend.release)
    assert backend.active_probes == 1

    backend.release.set()
    assert (
        await await_until(asyncio.gather(*tasks), what="every probe answered") == [True] * _CALLERS
    )
    assert backend.active_probes == 1
    assert service._GATEWAY_SERVICE_ACTIVE is True


@pytest.mark.asyncio
async def test_a_cancelled_service_check_does_not_cancel_the_shared_probe(monkeypatch):
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_ACTIVE", None)
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_CHECK_AT", 0.0)
    backend = _GatedBackend()
    monkeypatch.setattr(service, "_gateway_backend", lambda: backend)
    callers = _Callers()

    dropped = asyncio.ensure_future(callers.service_active())
    kept = asyncio.ensure_future(callers.service_active())
    await _registered(callers, 2)
    await until_parked(backend.release)
    dropped.cancel()
    await asyncio.wait([dropped], timeout=_BOUND)
    assert dropped.cancelled()

    backend.release.set()
    assert await await_until(kept, what="the kept service check answered") is True
    assert backend.active_probes == 1
    assert service._GATEWAY_SERVICE_ACTIVE is True


class _ForeignLoopTask:
    """An unfinished read that belongs to another event loop (a closed one)."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._loop.close()

    def done(self) -> bool:
        return False

    def get_loop(self) -> asyncio.AbstractEventLoop:
        return self._loop


@pytest.mark.asyncio
async def test_a_read_left_in_flight_on_another_loop_is_not_joined(monkeypatch):
    """A read another loop started cannot be awaited here, so each reader starts its own."""
    monkeypatch.setattr(service, "_GATEWAY_START_ID_CACHE", None)
    monkeypatch.setattr(service, "_GATEWAY_START_ID_INFLIGHT", _ForeignLoopTask())
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_INFLIGHT", _ForeignLoopTask())
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_ACTIVE", None)
    monkeypatch.setattr(service, "_GATEWAY_SERVICE_CHECK_AT", 0.0)
    backend = _GatedBackend("stamp-1")
    backend.release.set()
    monkeypatch.setattr(service, "_gateway_backend", lambda: backend)

    start_id = asyncio.ensure_future(service._cached_gateway_start_id())
    assert await await_until(start_id, what="the start identity read") == "stamp-1"
    active = asyncio.ensure_future(service._gateway_service_active())
    assert await await_until(active, what="the service-active probe") is True
    assert backend.start_id_reads == 1
    assert backend.active_probes == 1


@pytest.mark.asyncio
async def test_the_uncached_read_is_fresh_while_the_health_cache_holds_one(monkeypatch):
    """The cutover reads the identity it returns uncached, right before its bounce."""
    ManualClock().install(monkeypatch, service)
    backend = _GatedBackend("before-restart")
    backend.release.set()
    monkeypatch.setattr(service, "_gateway_backend", lambda: backend)

    assert await service._cached_gateway_start_id() == "before-restart"
    backend.stamp = "fresh"
    assert await service._gateway_start_id() == "fresh"

    assert backend.start_id_reads == 2
    # The health cache still holds its value: the uncached read did not go through it.
    assert await service._cached_gateway_start_id() == "before-restart"
