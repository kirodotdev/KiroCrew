"""A thread pool of the app's own whose ``submit`` never waits on a thread start (seam level 68).

An app backend that runs blocking calls (a ``git`` or service-manager command, a slow disk
read) from the gateway's event loop hands them to a thread pool through
``loop.run_in_executor``. The stdlib ``ThreadPoolExecutor.submit`` holds
``concurrent.futures.thread._global_shutdown_lock``, one lock for every pool in the
process, while it starts a worker, and ``Thread.start()`` waits for the new thread to run.
On a Windows host near its commit limit that start takes seconds, so the loop's own
``submit`` waits on the lock long enough for the loop-stall watchdog to exit the gateway.

:func:`blocking_pool` builds a new ``kiro_crew.enqueue_only_pool.EnqueueOnlyThreadPoolExecutor``,
the class behind the loop's default executor and every pool ``kiro_crew.executors``
builds, looked up at call time: its ``submit`` takes only the pool's own lock and starts
no thread, and a grower thread of the pool starts the workers. The pool is the caller's
own. Each call builds a new one, never one of the gateway's shared pools, so while the
process runs a wedged call takes up only the caller's workers, and the caller shuts it
down. At interpreter exit it is not set apart: the exit waits for every call still
running, as it does for the gateway's own pools of this class (:func:`blocking_pool`).
It adds no reach: it runs the caller's own callables in the caller's own process.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from kiro_crew import enqueue_only_pool

__all__ = ["blocking_pool"]

#: The most workers one pool may have: the stdlib's own ceiling for a pool sized by
#: default (``min(32, os.cpu_count() + 4)``), so an app's pool is never larger than the
#: loop's default executor can be.
_MAX_WORKERS = 32

#: The longest thread name prefix, so the pool's threads stay readable in a stack dump.
_MAX_PREFIX_CHARS = 64


def blocking_pool(max_workers: int, thread_name_prefix: str) -> ThreadPoolExecutor:
    """A new thread pool of the caller's own, whose ``submit`` only enqueues (seam level 68).

    ``kiro_crew.enqueue_only_pool.EnqueueOnlyThreadPoolExecutor``, looked up at call time,
    with at most *max_workers* threads named ``<thread_name_prefix>_<n>``. It is a
    ``concurrent.futures.ThreadPoolExecutor``: pass it to ``loop.run_in_executor``. Never
    make it a loop's default executor: an in-process app runs on the gateway's loop, and
    once the app shuts the pool down every ``asyncio.to_thread`` call and DNS lookup of
    the gateway would be refused. Its ``submit`` never takes the stdlib's
    process-wide shutdown lock and never starts a thread: building the pool starts its
    first worker and its grower thread on the calling thread, and the grower starts the
    rest, so build the pool once (at load) and submit to it from the event loop.

    Each call builds a new pool, never one of the gateway's own, and the caller owns it:
    shut it down when the app stops (``pool.shutdown(wait=False, cancel_futures=True)``
    in ``on_shutdown``): a call already running finishes and one still queued is
    cancelled, and with ``cancel_futures=False`` the queued calls run first. Shutting down
    without ``wait`` does not let the process exit past a running call: at interpreter
    exit ``enqueue_only_pool``'s exit hook runs the queued calls of a pool still open and
    waits for every call still running, in a pool already shut down too. That is how the
    gateway's own pools of this class and the stdlib's behave, so a call that never
    returns holds the exit: give each blocking call a timeout of its own.

    *max_workers* is an ``int`` from 1 to 32, and *thread_name_prefix* a non-empty
    printable ``str`` of at most 64 characters; anything else raises ``TypeError`` (the
    wrong type, a ``bool`` included) or ``ValueError`` before a thread starts.
    """
    if isinstance(max_workers, bool) or not isinstance(max_workers, int):
        raise TypeError(f"max_workers must be an int, not {type(max_workers).__name__}")
    if not 1 <= max_workers <= _MAX_WORKERS:
        raise ValueError(f"max_workers must be from 1 to {_MAX_WORKERS}, not {max_workers}")
    if not isinstance(thread_name_prefix, str):
        raise TypeError(
            f"thread_name_prefix must be a str, not {type(thread_name_prefix).__name__}"
        )
    if (
        not thread_name_prefix
        or len(thread_name_prefix) > _MAX_PREFIX_CHARS
        or not thread_name_prefix.isprintable()
    ):
        raise ValueError(
            f"thread_name_prefix must be 1 to {_MAX_PREFIX_CHARS} printable characters"
        )
    return enqueue_only_pool.EnqueueOnlyThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix=thread_name_prefix
    )
