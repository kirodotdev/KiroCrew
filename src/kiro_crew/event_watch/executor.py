"""The worker threads of the watches' blocking polls.

A poll can wait a minute and a half for a slow MCP server, so it runs here and takes no
worker from the pools the gateway's own work shares. As many workers as polls may run at
once (:data:`MAX_POLLS`): the scheduler admits no more.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import ParamSpec, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

MAX_POLLS = 4

_P = ParamSpec("_P")
_T = TypeVar("_T")

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def _executor() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_POLLS,
                    thread_name_prefix="mc-eventwatch",
                    # A poll that waits for a slow server must not hold the gateway's exit.
                    join_at_exit=False,
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def run_blocking(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """*func* on a watch worker, awaited."""
    call = _executor().submit(func, *args, **kwargs)
    return await asyncio.wrap_future(call)
