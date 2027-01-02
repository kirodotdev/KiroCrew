"""A cancelled warm-pool task ends every provider it took out of the queue.

``_sweep_warm_pool_once`` takes each expired or dead provider out of the queue, then
discards them one after another. A cancel that lands inside the first discard makes
``_discard_pool_provider`` hard-kill that provider and re-raise; the providers after it
have left the queue, so no later health sweep, drain or ``close_all`` finds them. The sweep
hard-kills each of them before it re-raises. The first provider's shutdown waits on an
``asyncio.Event``, so the cancel lands at a fixed point; the hard kill is a recorder, so
no process starts. The shared stand-ins live in ``session_pool_helpers.py``.

The RSS recycle of over-ceiling spares (``recycle_over_ceiling_spares``, run by the
cleanup loop task that ``close_all`` cancels) takes its spares out of the queue the same
way and discards them one after another. A cancel inside its first discard hard-kills
the later spares and drops their sweep shields before it re-raises.

The identity drain (``_retire_kiro_warm_pool``) takes the previous account's spares out of
the queue and awaits each ``shutdown`` itself, with no discard behind it. A cancel inside
one of them hard-kills that spare and the later ones before it re-raises.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from session_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_config_dir,
    _make_cfg,
    _make_manager,
    _make_provider,
)

from kiro_crew import session
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Past the manager's default time to live (1,800 s), so a provider queued this long ago is expired.
_EXPIRED_AGE_SECS = 4000.0


def _provider(name: str, pid: int, *, gate: dict | None = None, dead: bool = False):
    """A made-up provider; its shutdown waits on ``gate["release"]`` when a gate is given."""
    provider = _make_provider()
    provider.label = name
    provider.client = MagicMock()
    provider.client._pid = pid
    state = {"down": dead}

    async def shutdown() -> None:
        if gate is not None:
            gate["entered"].set()
            await gate["release"].wait()
        state["down"] = True

    provider.shutdown = AsyncMock(side_effect=shutdown)
    provider.is_process_alive = MagicMock(side_effect=lambda: not state["down"])
    provider.exit_code = 1 if dead else None
    return provider


def _pool(expired: list, healthy: list | None = None, dead: list | None = None):
    """A manager whose queue holds *expired*, then *dead*, then *healthy* providers, in order.

    A dead provider is queued young, so the sweep takes it out for its ended process and
    not for its age.
    """
    mgr, _ = _make_manager(pool_size=3)
    killed: list[str] = []
    mgr._dispatch_hard_kill = MagicMock(side_effect=lambda provider: killed.append(provider.label))
    mgr._schedule_replenish = MagicMock()
    for provider in expired:
        mgr._warm_pool.put_nowait((provider, time.monotonic() - _EXPIRED_AGE_SECS))
    for provider in [*(dead or []), *(healthy or [])]:
        mgr._warm_pool.put_nowait((provider, time.monotonic()))
    return mgr, killed


async def _ended(task: asyncio.Task) -> None:
    """Cancel *task* and wait for its end, after a failed wait too: no test leaves it pending."""
    task.cancel()
    await asyncio.wait_for(
        asyncio.gather(task, return_exceptions=True), timeout=FALLBACK_TIMEOUT_SECS
    )


async def _cancel_inside_first_shutdown(mgr, gate: dict, run=None) -> asyncio.Task:
    """Run one sweep (or *run*), cancel it while the gated shutdown waits, return the ended task."""
    task = asyncio.create_task((run or mgr._sweep_warm_pool_once)())
    try:
        await asyncio.wait_for(gate["entered"].wait(), timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        await _ended(task)
    return task


def _gate() -> dict:
    return {"entered": asyncio.Event(), "release": asyncio.Event()}


@pytest.mark.asyncio
async def test_cancelled_sweep_hard_kills_the_providers_after_the_first():
    """The first provider is killed by its own discard, then each later one in order."""
    gate = _gate()
    first = _provider("e1", 101, gate=gate)
    second = _provider("e2", 102)
    third = _provider("e3", 103)
    mgr, killed = _pool([first, second, third])

    await _cancel_inside_first_shutdown(mgr, gate)

    assert killed == ["e1", "e2", "e3"]
    second.shutdown.assert_not_awaited()
    third.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_sweep_keeps_the_healthy_provider_and_ends_cancelled():
    """The survivor is back in the queue, the sweep's pid set is empty and the cancel stands.

    The queue, pid set and cancelled-task assertions hold with or without the guard; the
    kill list and the empty ``close_all`` result are what the guard adds.
    """
    gate = _gate()
    first = _provider("e1", 101, gate=gate)
    second = _provider("e2", 102)
    healthy = _provider("h1", 201)
    mgr, killed = _pool([first, second], [healthy])

    task = await _cancel_inside_first_shutdown(mgr, gate)

    assert task.cancelled()
    assert mgr._pool_sweep_pids == set()
    assert mgr._warm_pool.qsize() == 1
    assert mgr._warm_pool.get_nowait()[0] is healthy
    mgr._warm_pool.put_nowait((healthy, time.monotonic()))
    assert killed == ["e1", "e2"]
    await asyncio.wait_for(mgr.close_all(), timeout=FALLBACK_TIMEOUT_SECS)
    healthy.shutdown.assert_awaited_once()
    assert killed == ["e1", "e2"]


@pytest.mark.asyncio
async def test_uninterrupted_sweep_shuts_every_expired_provider_down_gracefully():
    """Control: with no cancel each provider is shut down once and none is hard-killed."""
    gate = _gate()
    gate["release"].set()
    first = _provider("e1", 101, gate=gate)
    second = _provider("e2", 102)
    third = _provider("e3", 103)
    mgr, killed = _pool([first, second, third])

    await asyncio.wait_for(mgr._sweep_warm_pool_once(), timeout=FALLBACK_TIMEOUT_SECS)

    for provider in (first, second, third):
        provider.shutdown.assert_awaited_once()
    assert killed == []
    assert mgr._warm_pool.qsize() == 0
    assert mgr._pool_sweep_pids == set()


@pytest.mark.asyncio
async def test_cancelled_sweep_hard_kills_a_dead_provider_like_the_others():
    """A provider whose process already ended is dispatched to the same kill as a live one.

    The kill function itself is the single gate every hard kill passes: it signals nothing
    for a process whose recorded identity does not match, so dispatching it for a dead
    provider is a no-op there and never blocks the sweep's loop.
    """
    gate = _gate()
    first = _provider("e1", 101, gate=gate)
    third = _provider("e3", 103)
    dead = _provider("d1", 102, dead=True)
    mgr, killed = _pool([first, third], dead=[dead])

    await _cancel_inside_first_shutdown(mgr, gate)

    assert killed == ["e1", "e3", "d1"]
    assert dead.is_process_alive() is False
    dead.shutdown.assert_not_awaited()


_RSS_CEILING_MB = 1000
_OVER_CEILING_MB = 2048


def _rss_tick_pool(spares: list):
    """A manager with an RSS ceiling whose queue holds *spares*, over the ceiling."""
    from kiro_crew.session import SessionManager

    cfg = _make_cfg(3)
    cfg.session.watchdog_rss_max_mb = _RSS_CEILING_MB
    with patch("kiro_crew.session.default_project_dir", return_value="workspace"):
        mgr = SessionManager(
            cfg, provider_factory=MagicMock(side_effect=lambda *a, **k: _make_provider())
        )
    killed: list[str] = []
    mgr._dispatch_hard_kill = MagicMock(side_effect=lambda provider: killed.append(provider.label))
    mgr._schedule_replenish = MagicMock()
    for provider in spares:
        mgr._warm_pool.put_nowait((provider, time.monotonic()))
    return mgr, killed


async def _tick_cancelled_in_first_shutdown(mgr, gate: dict) -> asyncio.Task:
    """Run one RSS tick as the cleanup task, cancel it as ``close_all`` does, return it ended."""
    with (
        patch("kiro_crew.session._build_child_map", return_value={}),
        patch("kiro_crew.session._rss_mb_from_tree", return_value=_OVER_CEILING_MB),
        patch.object(session.platform_compat, "IS_WINDOWS", False),
    ):
        task = asyncio.create_task(mgr._rss_threshold_check())
        mgr._cleanup_task = task
        try:
            await asyncio.wait_for(gate["entered"].wait(), timeout=FALLBACK_TIMEOUT_SECS)
        finally:
            # The task ends inside the patches, and the manager forgets it on a failed wait too.
            await _ended(task)
            mgr._cleanup_task = None
    return task


@pytest.mark.asyncio
async def test_cancelled_rss_tick_hard_kills_the_spares_after_the_first():
    """The first spare is killed by its own discard, then each later one in order."""
    gate = _gate()
    first = _provider("s1", 7001, gate=gate)
    second = _provider("s2", 7002)
    third = _provider("s3", 7003)
    mgr, killed = _rss_tick_pool([first, second, third])

    task = await _tick_cancelled_in_first_shutdown(mgr, gate)

    assert task.cancelled()
    assert killed == ["s1", "s2", "s3"]
    second.shutdown.assert_not_awaited()
    third.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_rss_tick_drops_the_sweep_shield_of_every_removed_spare():
    """No pid of a removed spare stays in ``_pool_sweep_pids`` after the cancel."""
    gate = _gate()
    first = _provider("s1", 7001, gate=gate)
    mgr, _ = _rss_tick_pool([first, _provider("s2", 7002), _provider("s3", 7003)])

    await _tick_cancelled_in_first_shutdown(mgr, gate)

    assert mgr._pool_sweep_pids == set()
    assert mgr._warm_pool.qsize() == 0


@pytest.mark.asyncio
async def test_uninterrupted_rss_tick_shuts_every_over_ceiling_spare_down_gracefully():
    """Control: with no cancel each spare is shut down once and none is hard-killed."""
    gate = _gate()
    gate["release"].set()
    spares = [_provider("s1", 7001, gate=gate), _provider("s2", 7002), _provider("s3", 7003)]
    mgr, killed = _rss_tick_pool(spares)

    with (
        patch("kiro_crew.session._build_child_map", return_value={}),
        patch("kiro_crew.session._rss_mb_from_tree", return_value=_OVER_CEILING_MB),
        patch.object(session.platform_compat, "IS_WINDOWS", False),
    ):
        await asyncio.wait_for(mgr._rss_threshold_check(), timeout=FALLBACK_TIMEOUT_SECS)

    for provider in spares:
        provider.shutdown.assert_awaited_once()
    assert killed == []
    assert mgr._pool_sweep_pids == set()


def _old_account_pool(spares: list):
    """A manager whose queue holds *spares*, each declared as started under the previous account."""
    for provider in spares:
        provider.uses_kiro_identity_store = True
    return _pool([], healthy=spares)


@pytest.mark.asyncio
async def test_cancelled_identity_drain_hard_kills_every_spare_it_took_out():
    """No discard stands behind this loop's shutdown, so the interrupted spare is killed too."""
    gate = _gate()
    first = _provider("a1", 301, gate=gate)
    second = _provider("a2", 302)
    third = _provider("a3", 303)
    mgr, killed = _old_account_pool([first, second, third])

    task = await _cancel_inside_first_shutdown(mgr, gate, mgr._retire_kiro_warm_pool)

    assert task.cancelled()
    assert killed == ["a1", "a2", "a3"]
    second.shutdown.assert_not_awaited()
    third.shutdown.assert_not_awaited()
    assert mgr._warm_pool.qsize() == 0


@pytest.mark.asyncio
async def test_identity_drain_cancelled_in_its_second_shutdown_leaves_the_first_spare_alone():
    """A spare already shut down is not handed to the kill."""
    gate = _gate()
    first = _provider("a1", 301)
    second = _provider("a2", 302, gate=gate)
    mgr, killed = _old_account_pool([first, second, _provider("a3", 303)])

    await _cancel_inside_first_shutdown(mgr, gate, mgr._retire_kiro_warm_pool)

    first.shutdown.assert_awaited_once()
    assert killed == ["a2", "a3"]


@pytest.mark.asyncio
async def test_uninterrupted_identity_drain_shuts_every_old_account_spare_down_gracefully():
    """Control: with no cancel each old spare is shut down once, none is killed, the rest stay."""
    gate = _gate()
    gate["release"].set()
    spares = [_provider("a1", 301, gate=gate), _provider("a2", 302)]
    mgr, killed = _old_account_pool(spares)
    kept = _provider("k1", 401)
    mgr._warm_pool.put_nowait((kept, time.monotonic()))

    assert await asyncio.wait_for(mgr._retire_kiro_warm_pool(), timeout=FALLBACK_TIMEOUT_SECS)

    for provider in spares:
        provider.shutdown.assert_awaited_once()
    assert killed == []
    assert mgr._warm_pool.get_nowait()[0] is kept


@pytest.mark.asyncio
async def test_a_cancel_while_the_hard_kill_waits_for_a_worker_still_runs_the_kill():
    """A spare alive after its shutdown is hard-killed on the executor. A cancel that lands
    while that kill is queued behind a busy worker ends the discard, and the kill still runs."""
    mgr, _ = _make_manager(pool_size=1)
    provider = _provider("alive", 201)
    provider.is_process_alive = MagicMock(return_value=True)
    loop = asyncio.get_running_loop()
    killed = asyncio.Event()
    busy = threading.Event()
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        executor.submit(busy.wait, FALLBACK_TIMEOUT_SECS)
        pool = mgr._pool
        pool._deps = dataclasses.replace(
            pool._deps,
            get_subprocess_executor=lambda: executor,
            get_sync_kill_provider=lambda: lambda _provider: loop.call_soon_threadsafe(killed.set),
            get_pid_exists=lambda: lambda _pid: True,
        )
        task = asyncio.create_task(pool._discard_pool_provider(provider, "test"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await _ended(task)
        assert task.cancelled()
        busy.set()
        await asyncio.wait_for(killed.wait(), timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        busy.set()
        executor.shutdown(wait=True)
