"""The worker pool for the ``/api/system`` metrics collection.

``api_system`` runs ``_collect_system_metrics`` here, not on
:func:`kiro_crew.executors.subprocess_executor`. That pool also runs every
subprocess spawn and PTY teardown, which get slow on a busy host, and on Linux the
collection only reads ``/proc``, so it would wait in that queue for nothing. On
macOS the collection runs ``sysctl``, ``vm_stat``, ``ps``, ``pgrep`` and ``netstat``,
and a slow one then holds only this pool, never a spawn or a PTY teardown.

One worker is enough: ``_metrics_lock`` lets one collection run at a time.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def _build() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix="mc-sysmetrics",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def system_metrics_executor() -> ThreadPoolExecutor:
    """Return the pool. Its one thread is named ``mc-sysmetrics``.

    The first call builds it on a worker of the loop's default executor, because
    building starts its threads, and a thread start can take seconds on a Windows host
    near its commit limit. Every later call returns it without leaving the loop.
    """
    pool = _pool
    if pool is not None:
        return pool
    return await asyncio.to_thread(_build)
