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

Reads stuck in the kernel can hold every worker here too, so a read awaited before a
chat start goes through :func:`read_on_claim_pool`, which waits at most a budget and
tells a read that never got a worker from one that ran and gave no answer.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

#: Workers for the reads; each is one short /proc or profile read, so a few
#: cover the claims, or in gatewayd the registrations, of many sessions starting at once.
MAX_CLAIM_WORKERS = 4

_T = TypeVar("_T")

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


class ClaimReadTimeout(TimeoutError):
    """A read on the claim pool gave no answer within its budget.

    *started* says whether a worker ran it. A read that never left the queue says
    nothing about what it reads; one that ran and gave no answer is stuck itself.
    """

    def __init__(self, started: bool) -> None:
        super().__init__(
            "the read ran and gave no answer" if started else "no claim-pool worker took the read"
        )
        self.started = started


async def read_on_claim_pool(timeout: float, fn: Callable[..., _T], *args: Any) -> _T:
    """Run *fn* on the claim pool and wait at most *timeout* seconds for its answer.

    Past the budget a read no worker has started is cancelled, so it never runs
    behind the reads that hold the pool, and :class:`ClaimReadTimeout` is raised.
    The pool's build counts against the same budget. A build the host refuses raises
    as it does from :func:`warm_claim_pool`, and *fn*'s own exception propagates.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        pool = await asyncio.wait_for(warm_claim_pool(), timeout)
    except asyncio.TimeoutError:
        raise ClaimReadTimeout(started=False) from None
    future = pool.submit(fn, *args)
    waiter = asyncio.wrap_future(future)
    try:
        done, _ = await asyncio.wait({waiter}, timeout=max(0.0, deadline - loop.time()))
    except BaseException:
        future.cancel()
        waiter.cancel()
        raise
    if waiter in done:
        return waiter.result()
    if future.cancel():
        raise ClaimReadTimeout(started=False)
    waiter.cancel()
    if future.done():
        return future.result()
    raise ClaimReadTimeout(started=True)
