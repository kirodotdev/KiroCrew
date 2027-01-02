"""Worker pools for the gateway's hourly scratch sweeps and its runtime-kill scratch reclaim.

Neither belongs on the loop's default executor, which interactive handlers and DNS
share: the hourly sweeps walk file trees for minutes and held default workers
(``loop_watchdog: default executor busy``).

Two pools, one job each, so a long job never queues a short one behind it:

* **sweep** (``mc-sweep``, 1 worker): the hourly wake's sweeps, one after another.
* **reclaim** (``mc-reclaim``, 1 worker): the single-tree scratch reclaim of a runtime
  kill, which must not wait out the hourly sweep.

Session listings run on ``chat_list_pool`` (``history_listing_async``) and the semantic
snapshot a consolidation pass reads on ``executors.memory_background_executor``.

A pool starts threads when built, which can take seconds on a host near its commit limit,
so event-loop code awaits the ``run_in_*`` helpers and never builds a pool inline. Each
pool is shut down at exit; the per-test reset (``test/conftest_resets_background_pools.py``)
shuts them down around every test.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import functools
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import subprocess_executor

__all__ = ["run_in_reclaim_pool", "run_in_sweep_pool"]

_T = TypeVar("_T")


class _LazyPool:
    """One named pool, built on first use and rebuilt after a shutdown."""

    def __init__(self, prefix: str, workers: int) -> None:
        self._prefix = prefix
        self._workers = workers
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._build: Future[ThreadPoolExecutor] | None = None
        atexit.register(self.shutdown)

    def get(self) -> ThreadPoolExecutor:
        """The pool, built if missing. Starts threads: not for the event loop."""
        pool = self._pool
        if pool is None:
            with self._lock:
                pool = self._pool
                if pool is None:
                    pool = self._pool = EnqueueOnlyThreadPoolExecutor(
                        max_workers=self._workers, thread_name_prefix=self._prefix
                    )
        return pool

    async def off_loop(self) -> ThreadPoolExecutor:
        """The pool, built on a :func:`subprocess_executor` worker if missing.

        Callers that arrive during the build share it, and the shield keeps it going when
        one of them is cancelled. A failed build raises to them all; the next call starts a
        new one.
        """
        while (pool := self._pool) is None:
            build = self._build
            if build is None or build.done():
                build = self._build = subprocess_executor().submit(self.get)
            await asyncio.shield(asyncio.wrap_future(build))
        return pool

    def shutdown(self) -> None:
        with self._lock:
            pool, self._pool, self._build = self._pool, None, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    async def run(self, func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
        """``asyncio.to_thread`` on this pool, with the caller's context variables."""
        pool = await self.off_loop()
        call = functools.partial(contextvars.copy_context().run, func, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(pool, call)


_sweep = _LazyPool("mc-sweep", 1)
_reclaim = _LazyPool("mc-reclaim", 1)


def _sweep_pool() -> _LazyPool:
    return _sweep


def _reclaim_pool() -> _LazyPool:
    return _reclaim


async def run_in_sweep_pool(func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Run one of the hourly wake's sweeps on ``mc-sweep``."""
    return await _sweep.run(func, *args, **kwargs)


async def run_in_reclaim_pool(func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Run a runtime kill's single-tree scratch reclaim on ``mc-reclaim``."""
    return await _reclaim.run(func, *args, **kwargs)


def _shutdown_background_pools() -> None:
    """Shut down every pool of this module. Idempotent; the next use builds a new one."""
    for lazy in (_sweep, _reclaim):
        lazy.shutdown()
