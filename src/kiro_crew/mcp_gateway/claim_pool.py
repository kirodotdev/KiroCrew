"""The worker pool for the reads a claim and an agent binding make before they send,
and for the ones gatewayd makes to identify a registering stub.

A claim frame carries the runtime's start token and a binding its confinement
tier, and both are read off the event loop because a ``/proc`` read can wedge on
a D-state target. They run here, not on :func:`kiro_crew.executors.subprocess_executor`:
that pool serves teardown that can block on a wedged kernel resource (PTY closes,
``ps``/``pgrep`` spawns, process-tree kills), and a claim queued behind its busy
workers spent its whole time budget waiting, so the session's stubs were left
unclaimed and its strict Kiro Crew tools refused writes. gatewayd's own peer walk
and start-token snapshot share that pool with its backend kills, so a stub that
registered while the kills held every worker waited for them before it had an
identity.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

#: Workers for the reads; each is one short /proc or profile read, so a few
#: cover the claims, or in gatewayd the registrations, of many sessions starting at once.
MAX_CLAIM_WORKERS = 4

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def claim_executor() -> ThreadPoolExecutor:
    """Return the pool, creating it on first use. Threads are named ``mc-claim``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_CLAIM_WORKERS,
                    thread_name_prefix="mc-claim",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def warm_claim_pool() -> ThreadPoolExecutor:
    """Return :func:`claim_executor`, building the pool on a worker thread on first use.

    Building the pool starts its first worker and its grower thread on the building
    thread, and a Windows host near its commit limit can take seconds over each start.
    A coroutine awaits this instead of calling :func:`claim_executor`, so the event loop
    never waits on that build. A refused thread start raises here, as it does from
    :func:`claim_executor`.
    """
    pool = _pool
    if pool is not None:
        return pool
    return await asyncio.to_thread(claim_executor)
