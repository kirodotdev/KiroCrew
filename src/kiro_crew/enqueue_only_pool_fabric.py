"""The Runtime Fabric's gated pool: main's :class:`EnqueueOnlyThreadPoolExecutor`
whose background calls wait at a ``cpu_lane.ThreadGate`` for a place while a
person's turn runs (the loop's default executor only, ``executors_fabric``).

Fabric-only: built only on the switch-on path. With the runtime fabric off the
loop's default executor is main's pool, with no gate.
"""

from __future__ import annotations

import queue
from concurrent.futures import Future
from typing import Any, Callable, TypeVar

from kiro_crew import enqueue_only_pool
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_T = TypeVar("_T")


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
        super().__init__(
            max_workers=max_workers,
            thread_name_prefix=thread_name_prefix,
            join_at_exit=join_at_exit,
        )

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> Future[_T]:
        future: Future[_T] = Future()
        with self._shutdown_lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if enqueue_only_pool._exiting:
                raise RuntimeError("cannot schedule new futures after interpreter shutdown")
            gate = self._gate
            if gate is None or not gate.background_now():
                self._work_queue.put((future, fn, args, kwargs, enqueue_only_pool._monotonic()))
                gate = None
        if gate is None:
            self._wake_a_worker()
            return future

        def start() -> bool:
            if future.done():  # cancelled while it waited for a place
                return False
            future.add_done_callback(lambda _f: gate.done())
            self._work_queue.put((future, fn, args, kwargs, enqueue_only_pool._monotonic()))
            self._wake_a_worker()
            return True

        gate.admit(start)
        return future

    def _wake_a_worker(self) -> None:
        if not self._idle_semaphore.acquire(timeout=0):
            self._wanted.release()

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
        if self._gate is not None:
            # A call held for a place still runs: queue it ahead of the stop.
            self._gate.release_all()
        with self._shutdown_lock:
            self._work_queue.put(None)
        self._wanted.release()
        if wait:
            self._grower.join()
            for worker in list(self._threads):
                worker.join()
