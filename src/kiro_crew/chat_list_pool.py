"""The worker pool behind the chat sidebar's reads of the session listing index.

Not :func:`kiro_crew.executors.discovery_executor`: those workers run the skill and
agent catalog scans, the agent spec refreshes and the per-turn agent warms, each
seconds to minutes on a large catalog or a busy host. A folder list or an
archived-session count reads the in-memory listing index (tens to hundreds of
milliseconds), and a person waits on it, so queued behind four such scans it
waited for them to end. Here these reads queue only among themselves.

A cold index build (the first listing after a start with no saved index) runs on
whichever worker asks first and can take tens of seconds on a large store; the
other worker keeps answering, and every later reader waits on the index's own
lock, not on a discovery scan.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.loop_lock import LoopBoundLock

#: Two: the reads are short, and one slow cold index build still leaves a worker free.
MAX_CHAT_LIST_WORKERS = 2

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()
# One pool build at a time on the loop, as for the skill list's pool.
_build_lock = LoopBoundLock()


def chat_list_executor() -> ThreadPoolExecutor:
    """Return the chat listing pool, creating it on first use. Threads are ``mc-chatlist``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_CHAT_LIST_WORKERS,
                    thread_name_prefix="mc-chatlist",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def chat_list_pool_off_loop() -> ThreadPoolExecutor:
    """Return the chat listing pool, building it off the loop when missing.

    Building it starts threads, which can take seconds on a busy host.
    """
    while (pool := _pool) is None:
        async with _build_lock:
            if _pool is None:
                await asyncio.to_thread(chat_list_executor)
    return pool
