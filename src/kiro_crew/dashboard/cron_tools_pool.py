"""The thread pool ``POST /api/crons/tools`` runs each cron tool call on.

A call waits, from its worker thread, for work it hands to the route's event loop:
the chat folder checks, the folder-store hold and the tab move
(:mod:`kiro_crew.mcp_cron_chat_folder`). That loop work runs jobs on the loop's
default executor itself (the tab move's slot save, the folder store's confirmed
write). A call parked on a default-executor worker could therefore hold the last
worker that work needs, and enough concurrent calls would wait on each other
forever. On its own pool, a wait for the loop never holds a worker the loop's own
work needs.
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import CronQueueTimeout, run_in_cron_pool, subprocess_executor

_T = TypeVar("_T")

#: Agent-paced, and a healthy call takes milliseconds; the cron store serializes
#: the writes, so more workers would only queue on its lock. Bounded because a
#: started call cannot be cancelled: a wedged one keeps its worker.
_MAX_CRON_TOOLS_WORKERS = 4

#: How long a call may wait for a free worker, the first call's build of the pool
#: included; it bounds only that wait.
#: The cron tool server's request to the route waits 30 s
#: (``mcp_core_parts.gateway._post``), and before the route submits a call its
#: store read can wait up to the store's 10 s lock budget (``cron_service.store``),
#: so on that path a call that never got a worker is answered, and dropped, before
#: its caller gives up on it and it runs late.
_CRON_TOOL_CALL_START_SECS = 15.0

_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()

#: The worker's thread name and ``time.monotonic()`` start of each running call.
_running: dict[int, tuple[str, float]] = {}  # process-cache-ok: a call removes its row when it ends
_running_lock = threading.Lock()

logger = logging.getLogger(__name__)


def _busy_workers() -> str:
    """``mc-crontools_0 for 312s, ...``: what each worker runs, oldest first."""
    now = time.monotonic()
    with _running_lock:
        rows = sorted(_running.values(), key=lambda row: row[1])
    return ", ".join(f"{name} for {now - since:.0f}s" for name, since in rows) or "none"


def cron_tools_executor() -> ThreadPoolExecutor:
    """Return the process-wide cron tool call pool, creating it on first use.

    Threads are named ``mc-crontools``. Kept off the loop's default executor
    because a call waits on loop work that runs default-executor jobs (see the
    module docstring). Enqueue-only: the loop submits here. Building it starts
    threads, so the loop never does that itself (:func:`run_cron_tool_call`).
    """
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_CRON_TOOLS_WORKERS, thread_name_prefix="mc-crontools"
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def run_cron_tool_call(call: Callable[[], _T]) -> _T:
    """Await *call* on :func:`cron_tools_executor`, in a copy of the caller's context.

    The copy is what ``asyncio.to_thread`` gives a call: it reads the request's
    context variables, and what it sets stays out of the caller's context.

    A call that has no worker after :data:`_CRON_TOOL_CALL_START_SECS` is
    dropped before it starts and raises :class:`~kiro_crew.executors.CronQueueTimeout`,
    logged with what each worker runs. A call that has started is awaited to its
    end, since it cannot be cancelled (:func:`~kiro_crew.executors.run_in_cron_pool`'s
    two phases).
    """

    def _tracked() -> _T:
        ident = threading.get_ident()
        with _running_lock:
            _running[ident] = (threading.current_thread().name, time.monotonic())
        try:
            return call()
        finally:
            with _running_lock:
                _running.pop(ident, None)

    loop = asyncio.get_running_loop()
    asked_at, pool = loop.time(), _pool
    try:
        if pool is None:
            # Not on the default executor: other work may fill it (see the module docstring).
            # Chosen: first calls that come together each hold one of the eight workers until
            # the pool is there. It happens once per process, and the loop goes on meanwhile.
            build = loop.run_in_executor(subprocess_executor(), cron_tools_executor)
            try:
                pool = await asyncio.wait_for(build, _CRON_TOOL_CALL_START_SECS)
            except asyncio.TimeoutError as exc:
                raise CronQueueTimeout(loop.time() - asked_at) from exc
        return await run_in_cron_pool(
            functools.partial(copy_context().run, _tracked),
            timeout=None,
            queue_timeout=_CRON_TOOL_CALL_START_SECS - (loop.time() - asked_at),
            executor=pool,
        )
    except CronQueueTimeout as exc:
        # The whole wait: ``run_in_cron_pool`` counts only from the built pool on.
        late = CronQueueTimeout(loop.time() - asked_at)
        logger.warning(
            "A cron tool call got no worker within %.0fs and was not run: the pool is "
            "not built yet, or every cron tool worker is busy (%s).",
            late.waited,
            _busy_workers(),
        )
        raise late from exc
