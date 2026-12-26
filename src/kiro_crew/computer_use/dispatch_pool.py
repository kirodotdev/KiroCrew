"""The worker pool every computer-use dispatch runs on.

A dispatch calls into another program: an accessibility walk, a UIA pattern call, a
window capture. Python cannot cancel such a call once it has started, so a target
that stops answering holds its worker until it answers again. A dialog opened inside
a UIA ``Invoke`` holds it until someone closes the dialog, which on an unattended run
may be never.

The pool is its own, not :func:`kiro_crew.executors.subprocess_executor`. That pool
also runs the gateway's teardown: the last save of open chats, the audit and log
flushes before exit, and every process kill on Windows. Wedged computer-use calls
there would hold the workers teardown needs. Here they hold only computer use's own
workers, and later computer-use calls queue behind them.

Its workers are left out of the interpreter's exit join (``join_at_exit=False``), so a
process whose computer-use call never returns still exits. Its exit handler cancels
the queued calls and waits for none.

Every call site goes through :func:`run_dispatch`, so a gateway that begins to stop
starts no queued call. A stop waits for the dashboard's in-flight requests, and a
call queued behind four stuck ones would start its own wait once they return, so the
stop would run out its whole budget and cut the queued callers off with no answer.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

from kiro_crew import shutdown_event
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_T = TypeVar("_T")

#: At most this many computer-use calls run at once: the concurrency the spec's
#: Threading section proved with four accessibility walks on worker threads.
MAX_DISPATCH_WORKERS = 4

#: The pool's thread names start with this, so a stack dump names computer use.
THREAD_NAME_PREFIX = "mc-computer"


class _Skipped:
    """What a queued call answers when its worker took it after the stop began."""


_SKIPPED = _Skipped()

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def dispatch_executor() -> ThreadPoolExecutor:
    """Return the computer-use dispatch pool, creating it on first use."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_DISPATCH_WORKERS,
                    thread_name_prefix=THREAD_NAME_PREFIX,
                    join_at_exit=False,
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def run_dispatch(call: Callable[[], _T], refuse: Callable[[], _T]) -> _T:
    """Run the blocking *call* on the pool, or answer *refuse()* once Kiro Crew is stopping.

    The stop is the process-wide ``kiro_crew.shutdown_event``, which every path into
    the gateway's graceful shutdown sets first. A call made after it is set, and a
    call still queued when it is set, never starts: each gets *refuse()* at once, so
    *call* reaches no driver. A call already running cannot be cancelled, so it is
    left to finish and its own answer is returned. A caller cancelled while its call
    is still queued drops the call, as ``run_in_executor`` does.

    The worker checks the stop again right before it starts *call*: a worker can take a
    queued call after the stop is set and before the event loop gets to cancel it, and
    that call is refused as well.

    *refuse* runs on the event loop, so it must not block.
    """
    if shutdown_event.is_set():
        return refuse()

    def unless_stopping() -> _T | _Skipped:
        # ``is_set`` reads a plain flag on a thread with no event loop, and ``set``
        # writes that flag first.
        if shutdown_event.is_set():
            return _SKIPPED
        return call()

    pending = dispatch_executor().submit(unless_stopping)
    answer = asyncio.wrap_future(pending)
    stopping = asyncio.ensure_future(shutdown_event.wait())
    try:
        await asyncio.wait((answer, stopping), return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        answer.cancel()
        raise
    finally:
        stopping.cancel()
    # ``cancel`` fails on a call a worker has taken, and that call is left to finish.
    if not answer.done() and pending.cancel():
        return refuse()
    result = await answer
    if isinstance(result, _Skipped):
        return refuse()
    return result


__all__ = ["MAX_DISPATCH_WORKERS", "THREAD_NAME_PREFIX", "dispatch_executor", "run_dispatch"]
