"""The worker pools behind the dashboard's skill list (``GET /api/skills``).

Not :func:`kiro_crew.executors.discovery_executor`: one build walks every skill
root and matches every agent mapping, and on a gateway whose threads keep the GIL
busy it can run for minutes. Four such builds would hold every discovery worker,
and the agent catalog, the agent folder checks and the other short discovery
reads would wait behind them. Here the builds queue among themselves.

The check that settles a read's key gets a pool of its own: queued behind
builds, a reader would wait for one to end before it could join the build of its
key that is already under way, and then build again.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import _MAX_DISCOVERY_WORKERS
from kiro_crew.loop_lock import LoopBoundLock

#: Builds that may run at once: as many as on the discovery pool, so the builds of
#: different projects still run side by side. The key checks have as many.
MAX_SKILL_LIST_WORKERS = _MAX_DISCOVERY_WORKERS

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_key_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()
# One pool build at a time on the loop: a reader that comes during a build waits here,
# not on a default-executor worker of its own held on _pool_lock.
_build_lock = LoopBoundLock()


def skill_list_executor() -> ThreadPoolExecutor:
    """Return the skill list's pool, creating it on first use. Threads are ``mc-skilllist``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_SKILL_LIST_WORKERS,
                    thread_name_prefix="mc-skilllist",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


def skill_key_executor() -> ThreadPoolExecutor:
    """Return the key check's pool, creating it on first use. Threads are ``mc-skillkey``."""
    global _key_pool
    if _key_pool is None:
        with _pool_lock:
            if _key_pool is None:
                _key_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_SKILL_LIST_WORKERS,
                    thread_name_prefix="mc-skillkey",
                )
                atexit.register(_key_pool.shutdown, wait=False, cancel_futures=True)
    return _key_pool


async def skill_list_pool_off_loop() -> ThreadPoolExecutor:
    """Return the skill list pool, building it on the loop's default executor when missing."""
    while (pool := _pool) is None:
        async with _build_lock:
            if _pool is None:
                await asyncio.to_thread(skill_list_executor)
    return pool


async def skill_key_pool_off_loop() -> ThreadPoolExecutor:
    """Return the key check pool, building it on the loop's default executor when missing."""
    while (pool := _key_pool) is None:
        async with _build_lock:
            if _key_pool is None:
                await asyncio.to_thread(skill_key_executor)
    return pool
