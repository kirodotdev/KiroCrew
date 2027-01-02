"""The worker pool for ``GET /api/spawn/session-memory``'s caller check and host sample.

``dashboard.handlers.session_memory_scope`` runs both here. Not
:func:`kiro_crew.executors.subprocess_executor` or the default executor: on a busy
host spawns and PTY teardowns hold every worker of the first, and
``asyncio.to_thread`` work fills the second, for longer than the 8 s
``resource_status`` waits for this route. Both reads take well under a second.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import subprocess_executor

#: The route takes one host sample at a time behind its lock, so a sample never holds
#: more than one worker and the other keeps serving callers' checks.
MAX_MEMORY_SCOPE_WORKERS = 2

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()
_build: Future[ThreadPoolExecutor] | None = None  # process-cache-ok: one build, no test data


def memory_scope_executor() -> ThreadPoolExecutor:
    """Return the route's pool, creating it on first use. Threads are ``mc-memscope``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_MEMORY_SCOPE_WORKERS,
                    thread_name_prefix="mc-memscope",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def memory_scope_executor_off_loop() -> ThreadPoolExecutor:
    """Return the route's pool, built off the event loop if missing: the build starts threads.

    The one build borrows a :func:`subprocess_executor` worker, as
    ``executors.channel_settings_pool_off_loop`` does. Callers that arrive during it
    share it, and the shield keeps it going when one of them is cancelled. A failed
    build raises to them all, and the next call starts a new one.
    """
    global _build
    while (pool := _pool) is None:
        build = _build
        if build is None or build.done():
            build = subprocess_executor().submit(memory_scope_executor)
            _build = build
        await asyncio.shield(asyncio.wrap_future(build))
    return pool
