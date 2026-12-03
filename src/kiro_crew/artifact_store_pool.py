"""The worker pool for the artifact routes' store reads and writes.

``dashboard.handlers.artifacts_parts.route_plumbing`` hands each blocking store call
(a small read, or a write with its ``os.fsync`` / ``os.replace``) to this pool. Not
:func:`kiro_crew.executors.subprocess_executor`: spawns and PTY teardowns can hold
every worker of that pool for minutes on a busy host, and an ``/api/artifacts/{slug}``
read queued behind them outlives the caller's timeout.
"""

from __future__ import annotations

import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

#: Workers for the store calls, which several tabs and agents issue at once.
MAX_ARTIFACT_STORE_WORKERS = 4

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def artifact_store_executor() -> ThreadPoolExecutor:
    """Return the artifact store's pool, creating it on first use. Threads are ``mc-artifacts``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_ARTIFACT_STORE_WORKERS,
                    thread_name_prefix="mc-artifacts",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool
