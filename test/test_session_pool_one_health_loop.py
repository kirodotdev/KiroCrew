"""The warm pool runs one health loop across repeated pool starts.

A "Reset sessions" starts the pool twice: ``reload_provider_factory`` cancels the
health loop it finds and calls ``start_pool(blocking=False)``, and the restart then
resets ``_pool_started`` and calls ``start_pool(blocking=False)`` again without a
cancel. Every start that finds a live health loop keeps it, so one loop sweeps the
queue and ``_pool_health_task`` names it. A loop is counted by its coroutine, the
way ``asyncio.all_tasks`` shows it; the shared stand-ins live in
``session_pool_helpers.py``.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from session_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_config_dir,
    _make_cfg,
    _make_manager,
    _make_provider,
)

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


def _is_health_loop(task: asyncio.Task) -> bool:
    return "_pool_health_loop" in getattr(task.get_coro(), "__qualname__", "")


def _health_loops(mgr) -> list[asyncio.Task]:
    return [t for t in mgr._background_tasks if _is_health_loop(t) and not t.done()]


def _manager(pool_size: int = 2):
    mgr, factory = _make_manager(pool_size=pool_size)
    # A backend whose background session waits for its first use, so a start
    # spawns only the pool's providers.
    mgr._bg_backend_supports_runtime = MagicMock(return_value=True)
    mgr._ensure_background = AsyncMock()
    return mgr, factory


async def _settle(mgr) -> None:
    """Wait until every start and fill task has ended; health loops keep running."""
    while True:
        rest = [t for t in mgr._background_tasks if not _is_health_loop(t) and not t.done()]
        if not rest:
            return
        await asyncio.wait_for(
            asyncio.gather(*rest, return_exceptions=True), timeout=FALLBACK_TIMEOUT_SECS
        )


async def _reload(mgr) -> None:
    """``reload_provider_factory`` on a made-up config of the same pool shape."""
    with patch("kiro_crew.session.KiroCrewConfig.load") as load:
        cfg = _make_cfg(pool_size=mgr._pool_size)
        cfg.create_provider_factory = MagicMock(return_value=mgr._provider_factory)
        cfg.agent.provider = "acp"
        load.return_value = cfg
        await mgr.reload_provider_factory(defer_busy=True)


async def _restart_tail(mgr) -> None:
    """The two statements the "Reset sessions" restart runs after the reload."""
    mgr._pool_started = False
    await mgr.start_pool(blocking=False)


async def _reset_sessions(mgr) -> None:
    await _reload(mgr)
    await _settle(mgr)
    await _restart_tail(mgr)
    await _settle(mgr)


async def _close(mgr) -> None:
    await asyncio.wait_for(mgr.close_all(), timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_reset_sessions_leaves_one_health_loop():
    mgr, _ = _manager()
    try:
        await mgr.start_pool(blocking=False)
        await _settle(mgr)
        assert len(_health_loops(mgr)) == 1

        await _reset_sessions(mgr)

        assert _health_loops(mgr) == [mgr._pool_health_task]
        assert mgr._warm_pool.qsize() == 2
    finally:
        await _close(mgr)


@pytest.mark.asyncio
async def test_three_resets_in_a_row_leave_one_health_loop():
    mgr, _ = _manager()
    try:
        await mgr.start_pool(blocking=False)
        await _settle(mgr)
        counts = []
        for _ in range(3):
            await _reset_sessions(mgr)
            counts.append(len(_health_loops(mgr)))
        assert counts == [1, 1, 1]
        assert _health_loops(mgr) == [mgr._pool_health_task]
    finally:
        await _close(mgr)


@pytest.mark.asyncio
async def test_starts_whose_fills_overlap_leave_one_health_loop():
    """The second start runs while the first is still inside its fill.

    No health loop exists yet when the second start runs, so the reload's cancel
    finds nothing; the second start makes the loop, and the first start keeps it
    when its fill ends.
    """
    mgr, _ = _manager()
    entered = asyncio.Event()
    go = asyncio.Event()
    first = [True]

    def factory(*args, **kwargs):
        provider = _make_provider()
        if first:
            first.clear()

            async def held_start() -> None:
                entered.set()
                await go.wait()

            provider.start = AsyncMock(side_effect=held_start)
        return provider

    mgr._provider_factory = MagicMock(side_effect=factory)
    try:
        await _reload(mgr)
        await async_wait_until(
            entered.is_set, describe=lambda: "the first start never reached its provider start"
        )
        await _restart_tail(mgr)
        await async_wait_until(
            lambda: len(_health_loops(mgr)) == 1,
            describe=lambda: "the second start never made its health loop",
        )
        second_starts_loop = mgr._pool_health_task
        go.set()
        await _settle(mgr)

        assert _health_loops(mgr) == [second_starts_loop]
        assert mgr._pool_health_task is second_starts_loop
    finally:
        go.set()
        await _close(mgr)


@pytest.mark.asyncio
async def test_blocking_start_after_close_starts_no_health_loop():
    """``close_all`` is the final drain: a blocking start after it fills nothing."""
    mgr, factory = _manager()
    try:
        await mgr.start_pool(blocking=False)
        await _settle(mgr)
        boot_loop = mgr._pool_health_task
        await _close(mgr)
        assert boot_loop.done()
        made_before = factory.call_count

        mgr._pool_started = False
        await mgr.start_pool()
        await _settle(mgr)

        assert _health_loops(mgr) == []
        assert mgr._pool_health_task is boot_loop
        assert factory.call_count == made_before
    finally:
        await _close(mgr)


@pytest.mark.asyncio
async def test_blocking_start_that_overlaps_close_starts_no_fill_or_health_loop():
    """The close lands while a blocking start awaits its background session.

    The blocking start runs in its caller's task, which ``close_all`` does not
    cancel, so the start must see the close itself once its awaits return.
    """
    mgr, factory = _manager()
    mgr._bg_backend_supports_runtime = MagicMock(return_value=False)
    entered = asyncio.Event()
    go = asyncio.Event()

    async def held_background() -> None:
        entered.set()
        await go.wait()

    mgr._ensure_background = AsyncMock(side_effect=held_background)
    starting = asyncio.create_task(mgr.start_pool())
    try:
        await async_wait_until(
            entered.is_set, describe=lambda: "the start never reached its background session"
        )
        await _close(mgr)
        go.set()
        await asyncio.wait_for(starting, timeout=FALLBACK_TIMEOUT_SECS)

        assert mgr._background_tasks == set()
        assert mgr._pool_health_task is None
        assert factory.call_count == 0
        assert mgr._warm_pool.qsize() == 0
    finally:
        go.set()
        await asyncio.gather(starting, return_exceptions=True)
        await _close(mgr)


@pytest.mark.asyncio
async def test_kept_health_loop_replaces_an_expired_spare():
    mgr, factory = _manager(pool_size=1)
    # Interval zero: each loop yields once, then waits for the test's tick.
    mgr._POOL_HEALTH_INTERVAL = 0
    real_sweep = mgr._sweep_warm_pool_once
    tick = asyncio.Event()
    sweepers: list[asyncio.Task] = []

    async def sweep_on_tick() -> None:
        await tick.wait()
        tick.clear()
        sweepers.append(asyncio.current_task())
        await real_sweep()

    mgr._sweep_warm_pool_once = sweep_on_tick
    try:
        await mgr.start_pool(blocking=False)
        await _settle(mgr)
        await _reset_sessions(mgr)
        kept = mgr._pool_health_task
        assert _health_loops(mgr) == [kept]

        spare, _ = mgr._warm_pool.get_nowait()
        # Queued twice the pool's TTL ago, so the next sweep expires it.
        mgr._warm_pool.put_nowait((spare, time.monotonic() - 2 * mgr._pool_ttl_secs))
        made_before = factory.call_count
        tick.set()
        await async_wait_until(
            lambda: spare.shutdown.await_count == 1
            and factory.call_count == made_before + 1
            and mgr._warm_pool.qsize() == 1,
            describe=lambda: (
                f"shutdowns={spare.shutdown.await_count} made={factory.call_count - made_before}"
                f" queued={mgr._warm_pool.qsize()}"
            ),
        )
        await _settle(mgr)

        assert sweepers == [kept]
        assert _health_loops(mgr) == [kept]
    finally:
        tick.set()
        await _close(mgr)
