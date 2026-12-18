"""A thread pool of the caller's own whose ``submit`` never waits on a thread start.

Ported from Kiro Crew's ``kiro_crew.enqueue_only_pool`` (``EnqueueOnlyThreadPoolExecutor``)
and the backend SDK's ``blocking_pool``. Standard library only.

CPython's ``ThreadPoolExecutor.submit`` holds ``concurrent.futures.thread.
_global_shutdown_lock``, one lock for every pool in the process, while it starts a
worker, and ``Thread.start()`` waits for the new thread to run. On a Windows host near
its commit limit that start takes seconds, so an event loop's own ``submit`` waits on
the lock. :class:`EnqueueOnlyThreadPoolExecutor` takes only its own lock in ``submit``
and starts no thread there: building a pool starts its first worker and a grower
thread on the building thread, and the grower starts the rest. Its threads are
daemons; at interpreter exit the work of every pool built with ``join_at_exit`` (the
default) is joined as the stdlib joins its own, and from then on every pool refuses new
work. A call that waited a second or more for a worker is logged once it returns, at
most once a minute per pool.
"""

from __future__ import annotations

import contextvars
import functools
import logging
import queue
import threading
import time
import types
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, ParamSpec, TypeVar

__all__ = ["EnqueueOnlyThreadPoolExecutor", "blocking_pool"]

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_T = TypeVar("_T")

# For the exit hook: every live pool, and every worker a pool started with its queue,
# kept apart from the pool as the stdlib's ``_threads_queues`` keeps its own.
_registry_lock = threading.Lock()
_pools: weakref.WeakSet[EnqueueOnlyThreadPoolExecutor] = weakref.WeakSet()
_workers: weakref.WeakKeyDictionary[threading.Thread, queue.SimpleQueue[Any]] = (
    weakref.WeakKeyDictionary()
)
# Set when the exit hook starts: from then on every pool refuses new work, as the
# stdlib's pools refuse it after interpreter shutdown.
_exiting = False

# A healthy queue wait is milliseconds, so one of a second or more is the signal.
_SLOW_WAIT_SECS = 1.0
_SLOW_WAIT_LOG_EVERY_SECS = 60.0
# Read through the module, so a test can drive the clock without a sleep.
_monotonic = time.monotonic


def _callable_name(fn: object) -> str:
    """The dotted name of *fn*, from attributes alone: a ``repr`` could show arguments."""
    for _ in range(8):
        if not isinstance(fn, functools.partial):
            break
        # ``asyncio.to_thread`` submits ``partial(context.run, func, ...)``: name func.
        if isinstance(getattr(fn.func, "__self__", None), contextvars.Context) and fn.args:
            fn = fn.args[0]
        else:
            fn = fn.func
    name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None)
    if not isinstance(name, str):
        name = type(fn).__qualname__
    module = getattr(fn, "__module__", None)
    if not isinstance(module, str):
        owner = getattr(fn, "__self__", None)
        if isinstance(owner, types.ModuleType):
            module = owner.__name__
        elif owner is not None:
            module = type(owner).__module__
    return f"{module}.{name}" if isinstance(module, str) else name


class _SlowWaitLog:
    """One pool's record of calls that waited long for a worker, one line per interval."""

    def __init__(self, pool_name: str) -> None:
        self._pool_name = pool_name
        self._lock = threading.Lock()
        self._last_line: float | None = None
        self._suppressed = 0

    def note(self, fn: object, queued: float, started: float, ended: float) -> None:
        wait = started - queued
        if wait < _SLOW_WAIT_SECS:
            return
        with self._lock:
            if self._last_line is not None and ended - self._last_line < _SLOW_WAIT_LOG_EVERY_SECS:
                self._suppressed += 1
                return
            self._last_line = ended
            suppressed, self._suppressed = self._suppressed, 0
        logger.warning(
            "pool queue wait: pool=%s fn=%s wait_ms=%d run_ms=%d suppressed=%d",
            self._pool_name,
            _callable_name(fn),
            int(wait * 1000),
            int((ended - started) * 1000),
            suppressed,
        )


class EnqueueOnlyThreadPoolExecutor(ThreadPoolExecutor):
    """A ``ThreadPoolExecutor`` whose ``submit`` only enqueues the call."""

    # The parent's attributes, holding this pool's own items: ``(future, fn, args,
    # kwargs, submitted_at)`` calls and the ``None`` stop, and the pool's workers.
    _work_queue: queue.SimpleQueue[Any]
    _threads: set[threading.Thread]

    def __init__(
        self,
        max_workers: int | None = None,
        thread_name_prefix: str = "",
        *,
        join_at_exit: bool = True,
    ) -> None:
        super().__init__(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self._join_at_exit = join_at_exit
        # One release per worker the grower should try to start.
        self._wanted = threading.Semaphore(0)
        self._slow_waits = _SlowWaitLog(self._thread_name_prefix or "")
        _start_worker(self)  # a refused start raises here, before anything else runs
        stop = functools.partial(_stop_threads, self._work_queue, self._wanted)
        try:
            self._grower = threading.Thread(
                target=_grow,
                args=(weakref.ref(self, stop), self._wanted),
                name=f"{self._thread_name_prefix}_grow",
                daemon=True,
            )
            self._grower.start()
        except BaseException:
            self._work_queue.put(None)  # stop the worker started above
            raise
        if join_at_exit:
            with _registry_lock:
                _pools.add(self)

    def submit(self, fn: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> Future[_T]:
        future: Future[_T] = Future()
        with self._shutdown_lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if _exiting:
                raise RuntimeError("cannot schedule new futures after interpreter shutdown")
            self._work_queue.put((future, fn, args, kwargs, _monotonic()))
            # Under the lock the workers mark themselves idle under, so each token
            # taken here has a worker behind it.
            idle_worker = self._idle_semaphore.acquire(timeout=0)
        if not idle_worker:
            self._wanted.release()
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        # Whole queue items, kept until the lock is released: dropping one under it could
        # run a finalizer of its arguments that submits, and wait on this lock forever.
        detached: list[Any] = []
        with self._shutdown_lock:
            self._shutdown = True
            if cancel_futures:
                while True:
                    try:
                        item = self._work_queue.get_nowait()
                    except queue.Empty:
                        break
                    if item is not None:
                        detached.append(item)
            self._work_queue.put(None)
        self._wanted.release()
        # Cancelled outside the lock: ``cancel`` runs the future's done callbacks inline,
        # and one that submits takes this lock, so it is refused instead of waiting on it.
        # ``set_running_or_notify_cancel`` then wakes ``wait`` and ``as_completed``, as a
        # worker reaching the item would have.
        for queued in detached:
            if queued[0].cancel():
                queued[0].set_running_or_notify_cancel()
        detached.clear()  # the calls' arguments go here, with no lock held
        if wait:
            # Only the grower adds workers after the first, and it stops once it has
            # seen the shutdown, so after it the set holds every worker that will run.
            self._grower.join()
            for worker in list(self._threads):
                worker.join()


def _join_at_exit() -> None:
    """Finish every pool's queued and running work before the interpreter exits."""
    global _exiting
    with _registry_lock:
        _exiting = True
        pools = list(_pools)
    for pool in pools:
        pool.shutdown(wait=False)
    # A grower can be inside a worker start; once the growers stop, the registry
    # holds every worker that will run.
    for pool in pools:
        pool._grower.join()
    with _registry_lock:
        workers = list(_workers.items())
    # A stop behind each queue's work, as the stdlib's hook puts one: it also stops the
    # idle workers of a pool built between the two snapshots, which takes no work.
    for _worker, queued in workers:
        queued.put(None)
    for worker, _queued in workers:
        worker.join()


# The stdlib's own pools join their workers through this same private hook, run
# before the non-daemon threads are joined and before ``atexit``.
threading._register_atexit(_join_at_exit)  # type: ignore[attr-defined]


def _stop_threads(work: queue.SimpleQueue[Any], wanted: threading.Semaphore, _ref: object) -> None:
    """Stop a dropped pool's threads: one ``None`` stops every worker, as at shutdown."""
    work.put(None)
    wanted.release()


def _start_worker(pool: EnqueueOnlyThreadPoolExecutor) -> None:
    worker = threading.Thread(
        target=_work,
        args=(pool._work_queue, pool._idle_semaphore, pool._slow_waits, pool._shutdown_lock),
        name=f"{pool._thread_name_prefix}_{len(pool._threads)}",
        daemon=True,
    )
    worker.start()
    pool._threads.add(worker)
    if pool._join_at_exit:
        with _registry_lock:
            _workers[worker] = pool._work_queue


def _grow(
    pool_ref: weakref.ref[EnqueueOnlyThreadPoolExecutor], wanted: threading.Semaphore
) -> None:
    """Start the pool's workers past its first, up to its cap, off every caller's thread."""
    while True:
        wanted.acquire()
        pool = pool_ref()
        if pool is None or pool._shutdown:
            return
        if len(pool._threads) < pool._max_workers:
            try:
                # The slow call: it delays only work waiting for this worker.
                _start_worker(pool)
            except Exception as exc:  # noqa: BLE001 - RuntimeError or MemoryError
                # No thread can start now (thread or commit exhaustion): the running
                # workers keep taking the queue, and the next submit asks again.
                logger.warning("%s could not start a worker: %s", pool._thread_name_prefix, exc)
        del pool


def _work(
    work: queue.SimpleQueue[Any],
    idle: threading.Semaphore,
    slow_waits: _SlowWaitLog,
    submit_lock: threading.Lock,
) -> None:
    while True:
        with submit_lock:
            try:
                item = work.get_nowait()
                waiting = False
            except queue.Empty:
                # Idle only while nothing is queued, as the stdlib's worker counts it, and
                # under submit's lock, so no call is queued between the check and the token.
                idle.release()
                waiting = True
        if waiting:
            item = work.get()
        if item is None:
            work.put(None)  # pass the stop on to the next worker
            return
        future, fn, args, kwargs, queued = item
        del item
        if future.set_running_or_notify_cancel():
            started = _monotonic()
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: B036 - delivered to the caller
                ended = _monotonic()
                future.set_exception(exc)
            else:
                ended = _monotonic()
                future.set_result(result)
                del result
            # After the caller has its outcome, so the line never delays it.
            try:
                slow_waits.note(fn, queued, started, ended)
            except Exception:  # noqa: BLE001 - a record must never stop the worker
                logger.debug("pool queue wait record failed", exc_info=True)
        # Drop the call before waiting for the next one, so nothing it returned or
        # raised stays reachable from an idle worker.
        del future, fn, args, kwargs


#: The most workers one pool may have: the stdlib's own ceiling for a pool sized by
#: default (``min(32, os.cpu_count() + 4)``).
_MAX_WORKERS = 32

#: The longest thread name prefix, so the pool's threads stay readable in a stack dump.
_MAX_PREFIX_CHARS = 64


def blocking_pool(max_workers: int, thread_name_prefix: str) -> ThreadPoolExecutor:
    """A NEW thread pool of the caller's own whose ``submit`` only enqueues.

    Pass it to ``loop.run_in_executor``. Never make it a loop's default executor. Build
    it once (at load), submit to it from the event loop, and shut it down when the app
    stops (``pool.shutdown(wait=False, cancel_futures=True)``): a running call finishes,
    a queued one is cancelled. At interpreter exit the queued calls of a pool still open
    run, and every running call is waited for, so give each blocking call its own
    timeout.

    *max_workers* is an ``int`` from 1 to 32 and *thread_name_prefix* a non-empty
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
    return EnqueueOnlyThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix=thread_name_prefix
    )
