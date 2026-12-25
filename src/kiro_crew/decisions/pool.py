"""The worker pool for the decision seam's blocking calls.

Every decision runs a few short blocking calls before and after its model call:
the keystone consent read, the fleet-list check, the decision-log append and the
point's own small file reads. On the loop's default executor (``mc-default``)
they would queue behind every other ``to_thread`` caller in the gateway. On
this pool they queue only behind other decisions. With the default executor
saturated (64 jobs in flight), the gate's two pre-call hops took a median of
219 ms on the default executor and 0.34 ms on this pool. The pool does not
shorten a stall of the whole process (a long garbage-collection pass or a
CPU-bound thread holding the GIL): every thread waits through that.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import functools
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_T = TypeVar("_T")

#: Workers for the seam's blocking calls. A healthy call is sub-millisecond, so
#: this bounds how many can stall at once (a log append waits on its file lock,
#: a commit wait holds a worker for up to the gate's grace), not throughput.
MAX_DECISION_WORKERS = 8

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def decisions_executor() -> ThreadPoolExecutor:
    """Return the decision seam's pool, creating it on first use. Threads are ``mc-decide``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_DECISION_WORKERS,
                    thread_name_prefix="mc-decide",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def off_loop(func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """``asyncio.to_thread`` on :func:`decisions_executor` instead of the default pool.

    Carries the caller's context variables into the worker, as ``to_thread`` does.
    """
    loop = asyncio.get_running_loop()
    call = functools.partial(contextvars.copy_context().run, func, *args, **kwargs)
    pool = _pool
    if pool is None:
        # Building the pool starts its first worker and its grower, and a thread
        # start can take seconds on a host near its memory limit, so the first
        # hop in a process builds it on the default executor, once.
        pool = await loop.run_in_executor(None, decisions_executor)
    return await loop.run_in_executor(pool, call)
