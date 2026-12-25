"""A thread pool whose ``submit`` never waits on another thread's ``Thread.start()``.

CPython's ``ThreadPoolExecutor.submit`` holds ``concurrent.futures.thread.
_global_shutdown_lock`` -- one lock for every pool in the process -- while it starts
a worker, and ``Thread.start()`` waits for the new thread to run. On a Windows host
near its commit limit that start takes seconds, so every other thread's ``submit``
waits on the lock, the event loop's included, long enough for the loop-stall
watchdog to exit the gateway. An idle worker does not help, because the lock is
taken before the stdlib looks for one.

:class:`EnqueueOnlyThreadPoolExecutor` takes only its own lock in ``submit`` and
starts no thread there. Building a pool starts its first worker and then its grower
thread, both on the building thread, so a pool always has a worker, and a start the
host refuses raises to the builder as the stdlib's first ``submit`` raised it to its
caller. The grower starts the rest, so a slow start delays only work still waiting
for a new worker, while the running workers keep taking work. It backs the loop's
default executor, the off-loop spawn pool, every thread pool ``kiro_crew.executors``
builds and each pool an app builds through the backend SDK's ``blocking_pool``.

It subclasses ``ThreadPoolExecutor`` because ``loop.set_default_executor`` accepts
nothing else, and keeps the parent's ``_work_queue`` so readers of its depth
(``turn_timing``, ``cron_queue_depth``) still see the backlog. It runs none of the
parent's thread code. Its threads are daemons, and a pool dropped without a shutdown
stops them the way the stdlib's do, through a weak reference. A call queued before
``shutdown()`` still runs, and ``shutdown(wait=True)`` returns once it has. At
interpreter exit the pools' work is joined as the stdlib joins its own: one hook,
registered where the stdlib registers its own, makes every pool refuse new work from
then on, as the stdlib's do, shuts each pool registered by then down behind its queued
work and waits for every worker recorded by then, including those of a pool already
shut down without ``wait`` and dropped. A pool built with ``join_at_exit=False`` refuses
new work then too, but is left out of that join: its work can wait on another
program that may never answer, and its daemon workers end with the interpreter.

Each queued call carries the time it was submitted. A call that waited
:data:`_SLOW_WAIT_SECS` or longer for a worker is logged once it returns, with its
wait and run times, so a slow route can be told apart as a full pool or slow work;
at most one such line per pool per :data:`_SLOW_WAIT_LOG_EVERY_SECS`. That line names
the call that waited; :meth:`EnqueueOnlyThreadPoolExecutor.describe_running` names the
calls that hold the workers meanwhile.
"""

from __future__ import annotations

import contextvars
import functools
import logging
import os
import queue
import sys
import threading
import time
import types
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, ParamSpec, TypeVar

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


#: Most lines of work :meth:`EnqueueOnlyThreadPoolExecutor.describe_running` names.
_DESCRIBE_MAX_CALLS = 8
#: Most Kiro Crew frames each of those lines names: different work can stop in one helper.
_DESCRIBE_MAX_FRAMES = 4
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__)) + os.sep


def _where(frame: types.FrameType | None) -> tuple[tuple[tuple[str, str], ...], str]:
    """The innermost Kiro Crew frames, outermost first, else the one innermost frame.

    Returned twice: as ``(file, function)`` pairs to group calls by, and as the
    ``file:line function > ...`` text to print.
    """
    chain: list[tuple[str, int, str]] = []
    innermost = frame
    while frame is not None and len(chain) < _DESCRIBE_MAX_FRAMES:
        path = frame.f_code.co_filename
        if path.startswith(_PACKAGE_DIR) and path != __file__:
            file = path[len(_PACKAGE_DIR) :].replace(os.sep, "/")
            chain.append((file, frame.f_lineno, frame.f_code.co_name))
        frame = frame.f_back
    if not chain and innermost is not None:
        file = os.path.basename(innermost.f_code.co_filename)
        chain.append((file, innermost.f_lineno, innermost.f_code.co_name))
    chain.reverse()
    text = " > ".join(f"{file}:{line} {function}" for file, line, function in chain)
    return tuple((file, function) for file, _, function in chain), text or "?"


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
        # Each busy worker's call and start time, by thread id; the worker writes its own.
        self._running: dict[int, tuple[Any, float]] = {}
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

    def describe_running(self) -> str:
        """The calls holding this pool's workers now, longest first, for a log line.

        Names and code positions only, never an argument: a call's arguments can
        hold a credential.
        """
        # Read between two looks at the records: a worker that changed calls meanwhile
        # keeps its first call's name, and no lines, as they could be the next call's.
        running = self._running.copy()
        frames = sys._current_frames()
        now = _monotonic()
        # Same call in the same functions is one entry, whatever line each thread is on:
        # a full pool is often one route. The longest-running call's lines are printed.
        held: dict[tuple[str, tuple[tuple[str, str], ...]], list[tuple[float, str]]] = {}
        for ident, record in running.items():
            fn, started = record
            same_call = self._running.get(ident) is record
            functions, where = _where(frames.get(ident) if same_call else None)
            held.setdefault((_callable_name(fn), functions), []).append((now - started, where))
        longest_first = sorted(
            ((name, len(calls), *max(calls)) for (name, _), calls in held.items()),
            key=lambda entry: -entry[2],
        )
        parts = [
            f"{count}x {name} at {where} ({age:.0f}s)"
            for name, count, age, where in longest_first[:_DESCRIBE_MAX_CALLS]
        ]
        if len(longest_first) > _DESCRIBE_MAX_CALLS:
            parts.append(f"and {len(longest_first) - _DESCRIBE_MAX_CALLS} more")
        return (
            f"{len(running)} of {self._max_workers} workers busy, "
            f"{self._work_queue.qsize()} calls queued: {'; '.join(parts) or 'none'}"
        )

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._shutdown_lock:
            self._shutdown = True
            if cancel_futures:
                while True:
                    try:
                        item = self._work_queue.get_nowait()
                    except queue.Empty:
                        break
                    if item is not None:
                        item[0].cancel()
            self._work_queue.put(None)
        self._wanted.release()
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
        args=(
            pool._work_queue,
            pool._idle_semaphore,
            pool._slow_waits,
            pool._shutdown_lock,
            pool._running,
        ),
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
    running: dict[int, tuple[Any, float]],
) -> None:
    ident = threading.get_ident()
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
            running[ident] = (fn, started)
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: B036 - delivered to the caller
                ended = _monotonic()
                running.pop(ident, None)
                future.set_exception(exc)
            else:
                ended = _monotonic()
                running.pop(ident, None)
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
