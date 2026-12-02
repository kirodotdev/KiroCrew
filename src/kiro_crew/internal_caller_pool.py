"""The worker pool for the host check on internal API calls.

``token_auth_sessionless`` and ``sandboxed_internal_caller`` ask, call by call,
whether an internal-secret caller runs on the host. Over loopback TCP that check
reads every process's descriptors, which takes seconds on a host with thousands
of processes. It runs here, not on :func:`kiro_crew.executors.local_auth_executor`,
so a burst of internal calls cannot queue the ``/api/token/local`` mint behind it.
"""

from __future__ import annotations

import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

#: Workers for the check; log mode in ``token_auth_sessionless`` runs at most this many.
MAX_INTERNAL_CALLER_WORKERS = 2

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def internal_caller_executor() -> ThreadPoolExecutor:
    """Return the pool, creating it on first use. Threads are named ``mc-callercheck``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_INTERNAL_CALLER_WORKERS,
                    thread_name_prefix="mc-callercheck",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool
