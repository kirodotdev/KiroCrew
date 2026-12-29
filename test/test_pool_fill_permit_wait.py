"""A warm-pool refill that waited for its start permit starts nothing the pool would refuse.

The refill builds its provider, then waits for a BACKGROUND cold-start permit with
the fill lock released. A config apply in that wait can turn the pool off
(``session.pool_size`` 0) or swap the provider factory (a model, backend or MCP
change, or Reset sessions). The provider the refill holds then belongs to no pool:
starting it spawns a full agent process (and its MCP servers) that the enqueue
re-check discards right after. These tests count ``start()`` calls on such a
provider; the refill must not make any. The permit is held on a semaphore that
signals its queued waiter, so no clock is read.
"""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from session_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_config_dir,
    _make_manager,
    _make_provider,
)

from kiro_crew.start_priority import PrioritySemaphore, StartPriority
from kiro_crew.testing.wait import await_until


class _SignallingSemaphore(PrioritySemaphore):
    """A one-permit semaphore that sets ``queued_event`` when a waiter has to queue."""

    def __init__(self) -> None:
        super().__init__(1)
        self.queued_event = asyncio.Event()

    async def acquire(self, priority: StartPriority = StartPriority.BACKGROUND) -> bool:
        if self.locked(priority):
            self.queued_event.set()
        return await super().acquire(priority)


def _counting_factory(built: list) -> MagicMock:
    def factory(*_a, **_kw):
        p = _make_provider()
        built.append(p)
        return p

    return MagicMock(side_effect=factory)


@contextlib.asynccontextmanager
async def _fill_parked_on_the_permit(mgr):
    """Hold the only start permit, start a refill, and yield once it queues for it.

    Yields ``release`` (hands the permit on) and the refill task, and on the way
    out releases the permit and settles the task, whatever the test did.
    """
    sem = _SignallingSemaphore()
    mgr._start_sem = sem
    await sem.acquire(StartPriority.FOREGROUND)  # a person's cold start holds the permit
    held = [True]

    def release() -> None:
        if held:
            held.clear()
            sem.release(StartPriority.FOREGROUND)

    fill = asyncio.create_task(mgr._fill_warm_pool())
    try:
        await await_until(sem.queued_event, what="the refill queues for its start permit")
        yield release, fill
    finally:
        release()
        if not fill.done():
            fill.cancel()
        await asyncio.gather(fill, return_exceptions=True)


@pytest.mark.asyncio
async def test_pool_turned_off_during_the_permit_wait_starts_no_process():
    mgr, _ = _make_manager(pool_size=1)
    built: list = []
    mgr._provider_factory = _counting_factory(built)
    async with _fill_parked_on_the_permit(mgr) as (release, fill):
        # The person turns the pool off (what refresh_defaults installs for pool_size 0).
        async with mgr._pool_fill_lock:
            mgr._pool_size = 0
        release()
        await await_until(fill, what="the refill ends")

    assert len(built) == 1  # built before the wait, under the old shape
    started = sum(p.start.await_count for p in built)
    assert started == 0, f"refill started {started} process(es) after the pool was turned off"
    assert mgr._warm_pool.qsize() == 0


@pytest.mark.asyncio
async def test_factory_swapped_during_the_permit_wait_starts_only_the_new_factory():
    mgr, _ = _make_manager(pool_size=1)
    stale: list = []
    fresh: list = []
    mgr._provider_factory = _counting_factory(stale)
    async with _fill_parked_on_the_permit(mgr) as (release, fill):
        # A config apply rebuilds the factory while the refill waits for its permit.
        async with mgr._pool_fill_lock:
            mgr._provider_factory = _counting_factory(fresh)
        release()
        await await_until(fill, what="the refill ends")

    stale_starts = sum(p.start.await_count for p in stale)
    assert stale_starts == 0, f"refill started {stale_starts} retired-factory process(es)"
    # The pool still fills, from the factory in force.
    assert mgr._warm_pool.qsize() == 1
    assert mgr._warm_pool.get_nowait()[0] is fresh[0]
    assert len(fresh) == 1, "one fresh provider is built, on the iteration after the skip"
    assert sum(p.start.await_count for p in fresh) == 1


@pytest.mark.asyncio
async def test_a_pool_still_on_and_current_starts_after_the_permit_wait():
    mgr, _ = _make_manager(pool_size=1)
    built: list = []
    mgr._provider_factory = _counting_factory(built)
    async with _fill_parked_on_the_permit(mgr) as (release, fill):
        release()
        await await_until(fill, what="the refill ends")

    assert len(built) == 1
    assert built[0].start.await_count == 1
    assert mgr._warm_pool.qsize() == 1
    assert mgr._warm_pool.get_nowait()[0] is built[0]


@pytest.mark.asyncio
async def test_an_engine_started_across_a_credential_change_is_not_pooled():
    """A token changed while an engine starts: that engine is discarded, not enqueued."""
    mgr, _ = _make_manager(pool_size=1)
    built: list = []
    mgr._provider_factory = _counting_factory(built)
    started, go_on = asyncio.Event(), asyncio.Event()
    first = _make_provider()

    async def _slow_start() -> None:
        started.set()
        await go_on.wait()

    first.start = AsyncMock(side_effect=_slow_start)
    mgr._provider_factory.side_effect = [first, _make_provider()]
    fill = asyncio.create_task(mgr._fill_warm_pool())
    await await_until(started, what="the first engine starts")
    assert await mgr.retire_stale_credentials() == []
    go_on.set()
    await await_until(fill, what="the refill ends")

    assert first.shutdown.await_count == 1, "the engine started with the old token is discarded"
    assert mgr._warm_pool.qsize() == 1
    assert mgr._warm_pool.get_nowait()[0] is not first
