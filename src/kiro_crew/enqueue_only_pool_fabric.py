"""The Runtime Fabric's gated pool: main's :class:`EnqueueOnlyThreadPoolExecutor`
whose background calls wait at a ``cpu_lane.ThreadGate`` for a place while a
person's turn runs (the loop's default executor only, ``executors_fabric``).

Fabric-only: built only on the switch-on path. With the runtime fabric off the
loop's default executor is main's pool, with no gate.
"""

from __future__ import annotations

import queue
import threading
from concurrent.futures import Future
from typing import Any, Callable, TypeVar

from kiro_crew import enqueue_only_pool
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_T = TypeVar("_T")

#: The longest the interpreter's exit waits for calls on their way from the gate to the
#: queue: its hook stops the workers itself, and must not hang on a thread that died.
_HANDOFF_WAIT_SECS = 5.0


class GatedEnqueueOnlyThreadPoolExecutor(EnqueueOnlyThreadPoolExecutor):
    """Main's pool, with *gate* (a ``cpu_lane.ThreadGate``) in front of the queue."""

    def __init__(
        self,
        max_workers: int | None = None,
        thread_name_prefix: str = "",
        gate: Any = None,
        *,
        join_at_exit: bool = True,
    ) -> None:
        #: ``cpu_lane.ThreadGate`` or ``None``: background calls wait there for a place
        #: while a person's turn runs.
        self._gate = gate
        #: Calls taken for the gate and not queued yet.
        self._handing = 0
        #: ``shutdown`` ran: whoever brings ``_handing`` to zero queues the stop.
        self._stop_due = False
        #: ``shutdown(cancel_futures=True)`` ran: a held call is cancelled, not queued.
        self._cancelling = False
        super().__init__(max_workers, thread_name_prefix, join_at_exit=join_at_exit)
        self._handed = threading.Condition(self._shutdown_lock)

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> Future[_T]:
        future: Future[_T] = Future()
        with self._shutdown_lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if enqueue_only_pool._exiting:
                raise RuntimeError("cannot schedule new futures after interpreter shutdown")
            gate = self._gate
            if gate is None or not gate.background_now():
                self._queue_locked(future, fn, args, kwargs)
                return future
            self._handing += 1

        def start() -> bool:
            with self._handed:
                self._handing -= 1
                gone = future.done()  # cancelled while it waited for a place
                if not gone and not self._cancelling:
                    self._queue_locked(future, fn, args, kwargs)
                dropped = gone or self._cancelling
                self._stop_locked()
            if dropped:
                future.cancel()
                return False
            future.add_done_callback(lambda _f: gate.done())
            return True

        try:
            gate.admit(start)
        finally:
            if self._shutdown:  # held after ``shutdown`` emptied the gate
                gate.release_all()
        return future

    def _queue_locked(self, future: Future[Any], fn: Any, args: Any, kwargs: Any) -> None:
        """Queue one call and wake or ask for a worker. Under ``_shutdown_lock``, which the
        workers mark themselves idle under, so each token taken has a worker behind it."""
        self._work_queue.put((future, fn, args, kwargs, enqueue_only_pool._monotonic()))
        if not self._idle_semaphore.acquire(timeout=0):
            self._wanted.release()

    def _stop_locked(self) -> None:
        """Queue the workers' stop once, behind every call this pool took."""
        if self._stop_due and self._handing == 0:
            self._stop_due = False
            self._work_queue.put(None)
            self._handed.notify_all()

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._shutdown_lock:
            self._shutdown = True
            self._cancelling = cancel_futures
            dropped = []
            if cancel_futures:
                while True:
                    try:
                        item = self._work_queue.get_nowait()
                    except queue.Empty:
                        break
                    if item is not None:
                        dropped.append(item[0])
        for future in dropped:  # off the lock: a cancel starts the next held call
            future.cancel()
        if self._gate is not None:
            # A call held for a place still runs (unless cancelled): queued ahead of the stop.
            self._gate.release_all()
        with self._handed:
            # A call another thread took from the gate goes first: it queues the stop then.
            self._stop_due = True
            self._stop_locked()
            if enqueue_only_pool._exiting:
                self._handed.wait_for(lambda: self._handing == 0, _HANDOFF_WAIT_SECS)
        self._wanted.release()
        if wait:
            self._grower.join()
            for worker in list(self._threads):
                worker.join()
