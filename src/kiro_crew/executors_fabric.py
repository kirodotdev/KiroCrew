"""The Runtime Fabric's half of ``kiro_crew.executors``: the wider embed and recall
pools, the CPU lane's thread gate on the loop's default executor, and the embed
admission that takes a background place first and keeps a waiter queued across
windows while the pool still serves.

The widths (``executors._FABRIC_EMBED_WORKERS``, :data:`EMBED_ADMISSION_WIDTH`): the embed and recall pools have eight threads at least, and
half the CPUs up to 32, because every workflow step builds its prompt there, and at eight
a run's steps queued for a build (a test host, 32 CPUs: 2.1 steps/s at eight, 2.45 at
sixteen, on the same eight engines). Each admission lets six memory (turn-context) or
recall builds run at once, below the pool: the builds are Python-paced file and database
reads that hand the interpreter lock back and forth, so 16 at once added no throughput and
took the lock from the event loop (2000 chats on a 32-core host: 105 of 130 threads busy,
the loop silent 22-25 s at a time until the stall watchdog ended the gateway).

Fabric-only: imported only from the switch-on branches of ``executors``. With the
runtime fabric off main's pools and admissions run (``asyncio.Semaphore``, one
``wait_for`` per acquire).
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Deque, TypeVar
from weakref import WeakKeyDictionary

from kiro_crew import cpu_lane, executors, turn_timing
from kiro_crew.embed_admission_wait import Admission, _log_timeout, acquire
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.enqueue_only_pool_fabric import GatedEnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import (
    _ADMISSION_BUSY,
    EmbedAdmissionTimeout,
    _AdmissionSlot,
    _loop_admission,
    _memory_admission,
)
from kiro_crew.start_priority import StartPriority

_T = TypeVar("_T")

#: How many memory or recall builds one admission lets run at once.
EMBED_ADMISSION_WIDTH = min(executors._FABRIC_EMBED_WORKERS, 6)
#: The per-loop admissions of ``executors.run_in_embed_pool``: as wide as that, and a
#: timed turn's call is timed in its pool thread.
_EMBED_ADMISSIONS = frozenset({"_kirocrew_memory_admission", "_kirocrew_recall_admission"})
#: The liveness pool's thread names; a consult on one may hand its thread back while
#: another thread walks the tree it needs (``fabric_liveness_proc.shared_tree_sample``).
LIVENESS_THREAD_PREFIX = "mc-liveness"


def configure_default_executor_on() -> None:
    """``executors.configure_default_executor`` with the switch on: background
    submissions also pass the CPU lane's thread gate (``cpu_lane.THREAD_GATE``)."""
    loop = asyncio.get_running_loop()
    pool = GatedEnqueueOnlyThreadPoolExecutor(
        max_workers=None, thread_name_prefix="mc-default", gate=cpu_lane.THREAD_GATE
    )
    loop.set_default_executor(pool)


def liveness_executor() -> ThreadPoolExecutor:
    """Return the pool the liveness oracle's consults run on, creating it on first use.

    Threads are named ``mc-liveness``, as many as ``subprocess_executor`` has. Its own
    pool, because the consults grow with the sessions that have a tool in flight and each
    walks a shared runtime's tree: on that pool they held all eight workers for half an
    hour (1 conductor and 1000 workers), and every claim, spawn and teardown queued behind
    them. The consults keep that capacity, and nothing else shares it.
    ``executors.shutdown_maintenance_executor`` ends it with the others.
    """
    if executors._liveness_pool is None:
        with executors._lock:
            if executors._liveness_pool is None:
                executors._liveness_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=executors._MAX_SUBPROCESS_WORKERS,
                    thread_name_prefix=LIVENESS_THREAD_PREFIX,
                )
                atexit.register(executors.shutdown_maintenance_executor)
    return executors._liveness_pool


#: How long a background build waits for its slot before one of them goes ahead of the
#: people in line. With 256 busy chats somebody always waits, and a scheduled job's first
#: prompt stood in line for 9 to 38 s.
BACKGROUND_TURN_SECS = 5.0


class PriorityAdmission(cpu_lane.PriorityCountingSemaphore, Admission):
    """Main's per-loop :class:`~kiro_crew.embed_admission_wait.Admission` (``workers``,
    ``waiting``, ``holders``, ``give_back``) served person first, its releases counted
    (:class:`cpu_lane.PriorityCountingSemaphore`'s ``acquire`` and ``release``).

    A background build in line for :data:`BACKGROUND_TURN_SECS` takes the next slot, ahead
    of the people waiting then. The next one does so only once all of those are served, so
    a person waits for one background build more at most, however many are late.
    """

    def __init__(self, workers: int) -> None:
        super().__init__(workers)
        self._clock = time.monotonic
        #: When each waiter joined the line.
        self._joined: WeakKeyDictionary[asyncio.Future[None], float] = WeakKeyDictionary()
        #: The last person in line when a background build last went ahead.
        self._passed: asyncio.Future[None] | None = None

    def _new_waiter(self) -> asyncio.Future[None]:
        waiter = super()._new_waiter()
        self._joined[waiter] = self._clock()
        return waiter

    def _serving_order(self) -> tuple[Deque[asyncio.Future[None]], Deque[asyncio.Future[None]]]:
        people = [waiter for waiter in self._fg if not waiter.done()]
        oldest = next((waiter for waiter in self._bg if not waiter.done()), None)
        if (
            not people
            or oldest is None
            or self._passed in people
            or self._clock() - self._joined[oldest] < BACKGROUND_TURN_SECS
        ):
            return super()._serving_order()
        self._passed = people[-1]
        return self._bg, self._fg


def new_loop_admission(
    loop: asyncio.AbstractEventLoop, admission_key: str, workers: int
) -> PriorityAdmission:
    """``executors._loop_admission``'s new admission with the switch on. It counts its
    releases, so a waiter can tell a busy pool that is still serving from one that is stuck
    (:func:`acquire_embed_admission_on`), and serves a person's turn build before background
    ones (``cpu_lane.PRIORITY``)."""
    if admission_key in _EMBED_ADMISSIONS:
        workers = EMBED_ADMISSION_WIDTH
    admission = PriorityAdmission(workers)
    setattr(loop, admission_key, admission)
    return admission


class AdmissionSlot(_AdmissionSlot):
    """Main's slot, plus the background place taken before it (``cpu_lane``), given
    back with it, and the person gates' hold lifted while the reserving task holds it
    (``cpu_lane.hold_unheld``): a person's build may be waiting for it."""

    def __init__(
        self, sem: Admission, token: object, leave: Callable[[], None] = lambda: None
    ) -> None:
        super().__init__(sem, token)
        self._leave = leave
        self._unheld: Any = cpu_lane.hold_unheld()

    def _end_unheld(self) -> None:
        token, self._unheld = self._unheld, None
        cpu_lane.end_unheld(token)

    def hand_off(self) -> None:
        super().hand_off()
        self._end_unheld()

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._sem.give_back(self._token)
            self._leave()
        if not self._handed_off:
            self._end_unheld()


def _free_slot(sem: Admission, holder: str) -> object | None:
    """Take a slot that is free and that nobody waits for, and return its token; ``None``
    when the caller has to wait.

    No task and no ``await``: each return to the event loop costs a person 10 to 30 ms while
    the gateway is busy. ``waiting`` counts a caller from the step it starts to wait in,
    before either queue holds it, so nobody takes a slot ahead of it.
    """
    if sem._value <= 0 or sem.waiting:
        return None
    sem._value -= 1
    token = object()
    sem.holders[token] = (time.monotonic(), holder)
    return token


async def acquire_embed_admission_on(timeout: float) -> _AdmissionSlot:
    """Reserve one memory embed-pool slot within *timeout* seconds, else raise.

    The bound a caller that cannot afford the pool's unbounded wait uses. It
    acquires the same per-loop semaphore :func:`run_in_embed_pool` waits on and
    returns an :class:`_AdmissionSlot` the caller passes as
    ``run_in_embed_pool(..., _admission_held=slot)`` so the build takes no SECOND
    slot. The slot is released ONCE -- by the build future's done-callback when
    the build was submitted (its worker thread can outlive a cancelled caller, so
    the slot must track the thread), otherwise by the caller on a cleanup path
    where no build was submitted, gated on ``not slot.handed_off`` so it never
    frees a slot a running build thread still holds. A saturated pool that never
    frees a slot raises :class:`EmbedAdmissionTimeout` rather than hanging -- and
    because this returns before the caller consumes any one-shot input, a timeout
    leaves nothing to restore. ``release`` is synchronous, so a caller can settle
    the slot from a suspension-free cleanup path.
    """

    sem = _memory_admission(asyncio.get_running_loop())
    leave = _no_place
    if cpu_lane.PRIORITY.get() is StartPriority.FOREGROUND:
        token = _free_slot(sem, "a reserved prompt build")
        if token is not None:
            return AdmissionSlot(sem, token)
    else:
        # The background place first, then the slot (see _run_admitted): a background
        # build waiting for a person to finish holds nothing that person's build needs.
        leave = await _background_place_task()
    # The deadline is for a pool that serves no one, not for a long queue: each
    # window in which some slot was released starts the next one. A burst of 512
    # chats queued long enough behind each other's builds that 54 turns failed with
    # nothing sent while the pool was working the whole time. The one acquire stays
    # queued across windows, so a waiter keeps its place.
    acquiring = asyncio.ensure_future(sem.acquire())
    seen = getattr(sem, "releases", None)
    started = time.monotonic()
    # Counted as a waiter, and a final timeout logged, as main's ``acquire`` does.
    sem.waiting += 1
    try:
        while True:
            done, _pending = await asyncio.wait({acquiring}, timeout=timeout)
            if done:
                acquiring.result()
                # The holder recorded as main's ``acquire`` records it.
                token = object()
                sem.holders[token] = (time.monotonic(), "a reserved prompt build")
                return AdmissionSlot(sem, token, leave)
            now = getattr(sem, "releases", None)
            if seen is None or now == seen:
                _log_timeout(sem, time.monotonic() - started)
                raise EmbedAdmissionTimeout(_ADMISSION_BUSY)
            seen = now
    except BaseException:
        if not acquiring.cancel() and acquiring.done() and not acquiring.cancelled():
            if acquiring.exception() is None:
                sem.release()
        leave()
        raise
    finally:
        sem.waiting -= 1


def _no_place() -> None:
    """The release of a background place nobody took: a person's build takes none."""


def _background_place_task() -> "asyncio.Task[Callable[[], None]]":
    """:func:`cpu_lane.background_place` as a task created in the current context."""
    return asyncio.ensure_future(cpu_lane.background_place())


async def run_admitted_on(
    executor_of: Callable[[], ThreadPoolExecutor],
    admission_key: str,
    workers: int,
    context: Any,
    call: Callable[[], _T],
    *,
    held: _AdmissionSlot | None = None,
    timeout: float | None = None,
) -> _T:
    """Submit *call* once this loop's per-pool admission has a free slot.

    The single admission path. An unreserved call (*held* is ``None``) acquires
    the per-loop semaphore keyed on *admission_key* and the build future's
    done-callback releases it. When *held* is an :class:`_AdmissionSlot` the
    caller already reserved a slot on this same per-loop semaphore (through
    :func:`acquire_embed_admission`), so this acquires NO new one: a pre-reserved
    slot just skips the acquire. On submit the slot's release is handed off to
    the build future's done-callback, which frees it when the thread finishes or
    the queued future is cancelled -- a submitted future cannot be cancelled once
    its thread starts, so the slot must track the THREAD. The reservation's owner
    then skips its own release (gated on ``not slot.handed_off``), so a cancelled
    caller never frees a slot a running build still holds. If submission never
    happens (an error before submit) an unreserved call releases the slot it took;
    a *held* slot is NOT handed off and stays with its owner's cleanup path.
    """
    loop = asyncio.get_running_loop()
    # A timed turn's build is timed in its thread (queued, running); else unchanged.
    timed = turn_timing.pool_call(call) if admission_key in _EMBED_ADMISSIONS else call
    leave_background = _no_place
    if held is None:
        admission = _loop_admission(loop, admission_key, workers)
        holder = getattr(call, "func", call)
        name = getattr(holder, "__qualname__", type(holder).__name__)
        token: object | None = None
        # Read from *context*, the caller's own: that is the priority it runs at.
        if context.get(cpu_lane.PRIORITY) is StartPriority.FOREGROUND:
            token = _free_slot(admission, name)
        else:
            # The background place first, then the slot: a person's build takes the same
            # slots, so a background build must never hold one while it waits for a
            # person to finish (cpu_lane).
            leave_background = await context.run(_background_place_task)
        if token is None:
            try:
                try:
                    token = await acquire(admission, name, timeout)
                except asyncio.TimeoutError as exc:
                    raise EmbedAdmissionTimeout(_ADMISSION_BUSY) from exc
            except BaseException:
                leave_background()
                raise
        # An unreserved call releases the per-loop semaphore it just acquired.
        release: Callable[[], None] = functools.partial(admission.give_back, token)
    else:
        # A pre-reserved slot already holds the semaphore and the place it took
        # before it (acquire_embed_admission); both are released once through the
        # slot's guard, handed to the build future below.
        release = held.release
    admission_release = release

    def release_all() -> None:
        leave_background()
        admission_release()

    try:
        future = executor_of().submit(context.run, timed)
    except BaseException:
        # Nothing was submitted. An unreserved call frees the slot it acquired;
        # a pre-reserved slot stays with its owner's cleanup path to release.
        leave_background()
        if held is None:
            admission_release()
        raise

    if held is not None:
        # The future now owns the held slot's release.
        held.hand_off()

    def finished(_future: object) -> None:
        try:
            loop.call_soon_threadsafe(release_all)
        except RuntimeError:
            # The owning loop has closed; no new task can await its admission.
            pass

    future.add_done_callback(finished)
    return await asyncio.wrap_future(future, loop=loop)
