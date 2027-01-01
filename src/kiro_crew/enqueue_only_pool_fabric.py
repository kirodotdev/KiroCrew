"""The Runtime Fabric's gated pool: main's :class:`EnqueueOnlyThreadPoolExecutor`
whose background calls wait at a ``cpu_lane.ThreadGate`` for a place while a
person's turn runs (the loop's default executor only, ``executors_fabric``). In a gateway
that rests, one worker takes the calls of its polls one after another (:class:`_Round`).

Fabric-only: built only on the switch-on path. With the runtime fabric off the
loop's default executor is main's pool, with no gate.
"""

from __future__ import annotations

import asyncio
import collections
import queue
import threading
from concurrent.futures import Future
from typing import Any, Callable, TypeVar

from kiro_crew import enqueue_only_pool, poll_clock_fabric
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_T = TypeVar("_T")

#: The longest the interpreter's exit waits for calls on their way from the gate to the
#: queue: its hook stops the workers itself, and must not hang on a thread that died.
_HANDOFF_WAIT_SECS = 5.0

#: The longest a call of a round waits for the calls ahead of it and for its answer.
_ROUND_SECS = 1.0


class _Round:
    """The calls of the polls that wake at one tick (``poll_clock_fabric``).

    One worker takes them one after another, and the event loop gets their answers together:
    a worker for each would wake as many threads, and the loop once more for each answer. A
    call that blocks keeps the others for :data:`_ROUND_SECS`. Then they get workers of
    their own, and the answers there are go out.
    """

    def __init__(self, pool: GatedEnqueueOnlyThreadPoolExecutor) -> None:
        self._pool = pool
        self._loop = asyncio.get_running_loop()
        self.calls: collections.deque[tuple[Future[Any], Any, Any, Any]] = collections.deque()
        self._answers: collections.deque[tuple[Callable[[Any], None], Any]] = collections.deque()
        #: It takes no further call. Under the pool's ``_shutdown_lock``, like :attr:`calls`.
        self.over = False
        self._late = self._loop.call_later(_ROUND_SECS, self._part)

    def run(self) -> None:
        while True:
            with self._pool._shutdown_lock:
                if not self.calls:
                    self.over = True
                    break
                future, fn, args, kwargs = self.calls.popleft()
            if future.set_running_or_notify_cancel():
                try:
                    self._answers.append((future.set_result, fn(*args, **kwargs)))
                except BaseException as exc:  # noqa: B036 - delivered to the caller
                    self._answers.append((future.set_exception, exc))
        self._loop.call_soon_threadsafe(self._end)

    def _end(self) -> None:
        self._late.cancel()
        self._answer()

    def _part(self) -> None:
        with self._pool._shutdown_lock:
            self.over = True
            while self.calls and not self._pool._shutdown:  # no worker takes one behind a stop
                self._pool._queue_locked(*self.calls.popleft())
        self._answer()

    def _answer(self) -> None:
        while self._answers:
            settle, outcome = self._answers.popleft()
            settle(outcome)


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
        self._round: _Round | None = None
        super().__init__(max_workers, thread_name_prefix, join_at_exit=join_at_exit)
        self._handed = threading.Condition(self._shutdown_lock)

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> Future[_T]:
        future: Future[_T] = Future()
        with self._shutdown_lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if enqueue_only_pool._exiting:
                raise RuntimeError("cannot schedule new futures after interpreter shutdown")
            if poll_clock_fabric.resting_poll():  # nobody's turn runs: nothing waits at the gate
                if self._round is None or self._round.over:
                    self._round = _Round(self)
                    self._queue_locked(Future(), self._round.run, (), {})
                self._round.calls.append((future, fn, args, kwargs))
                return future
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
                while self._round is not None and self._round.calls:
                    dropped.append(self._round.calls.popleft()[0])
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
