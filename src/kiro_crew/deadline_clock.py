"""One shared clock for the gateway's timers (routing part ``scheduler``).

A :class:`DeadlineClock` keeps a heap of ``(due, seq, schedule_id)`` deadlines and
runs ONE asyncio task that wakes for the earliest one. When a deadline comes due
the clock emits exactly one thing, ``event_core.due(schedule_id, occurrence)``, to
the ``event_core.DueSink`` it was given; it knows nothing else about who scheduled
it. Scheduling an id again replaces its deadline. ``occurrence`` is the wall-clock
time the deadline fell due.

The gateway builds one clock with a :class:`DueFanout` sink at boot and injects it
into the cron, heartbeat and AutoNudge services (``routing_boot.deadline_clock``);
each registers a receiver for its own schedule ids. Nothing here is a module
singleton, and this module imports no service, session, dashboard, mate, Bot or
watch code (``test/test_event_core_boundaries.py``).

Every emit is wrapped, so a sink or receiver that raises is logged and the
other deadlines still fire, and a run task that raises anyway is started again.

Time comes from two injectable sources, defaulting to what the services read
today and looked up at call time: ``now()`` (``time.time``) and ``sleep(secs)``
(``asyncio.sleep``). The clock waits for its earliest deadline through
``sleep``, raced against a changed-event so a new schedule still wakes it, and
counts a finished ``sleep(secs)`` as *secs* elapsed even when ``now()`` stands
still. So a test that freezes ``time.time`` and patches ``asyncio.sleep`` drives
the clock exactly as it drives the service's own sleep, and a wall clock stepped
back never holds a deadline back. A wall clock stepped forward makes the due
deadlines fire at the next wake. The run loop yields with a bare coroutine
``yield``, never ``asyncio.sleep(0)``, so a patched no-op sleep cannot starve the
loop. The clock caps one sleep at ``max_nap`` and then reads the wall clock, so a
deadline given a ``wall_due`` also fires once the wall clock reaches it.

:meth:`DeadlineClock.sleep` is the one exception to "emit only due": it parks the
calling task on a future the clock resolves, for AutoNudge's per-loop timer tasks,
whose cancellation policy depends on ``Task.cancel()``.

Each service reads ``routing_core.mode("scheduler")`` ONCE in its ``start()``
(:func:`mode_at_start`): ``on`` with a running injected clock puts its timer on the
clock; ``shadow`` keeps today's timer and only :meth:`DeadlineClock.note` s the
deadline it would have registered; ``off``, or ``on`` with no running clock, is
today's code. A flip applies at the service's next start. Spec:
``docs/system-specs/modules/monitor-architecture.md`` (Shared deadline clock).
"""

from __future__ import annotations

import asyncio
import heapq
import inspect
import itertools
import logging
import math
import time
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass

from kiro_crew.event_core import DueSink, Event, due

logger = logging.getLogger("kiro_crew.deadline_clock")

#: The longest the clock waits before it reads the wall clock again.
DEFAULT_MAX_NAP_SECS = 60.0


class DueFanout:
    """A ``DueSink`` that hands each due event to the receiver of its schedule id
    (``Event.resource_id``).

    A receiver runs on the clock's task and must not block: it starts its own task
    for the work.
    """

    def __init__(self) -> None:
        self._receivers: dict[str, Callable[[Event], None]] = {}

    def register(self, schedule_id: str, receiver: Callable[[Event], None]) -> None:
        self._receivers[schedule_id] = receiver

    def unregister(self, schedule_id: str) -> None:
        self._receivers.pop(schedule_id, None)

    def __call__(self, event: Event) -> None:
        receiver = self._receivers.get(event.resource_id)
        if receiver is None:
            logger.debug("Deadline clock: %s came due with no receiver", event.resource_id)
            return
        receiver(event)


@dataclass
class _Entry:
    seq: int
    due: float  # on the monotonic clock
    wall_due: float | None
    # Set for a :meth:`DeadlineClock.sleep` entry, which resolves it instead of
    # emitting a due event; a replacing schedule cancels it.
    sleeper: asyncio.Future[None] | None = None


class DeadlineClock:
    """One asyncio task that emits due events for keyed deadlines on injectable clocks."""

    def __init__(
        self,
        sink: DueSink,
        *,
        now: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[object]] | None = None,
        wall: Callable[[], float] | None = None,
        max_nap: float = DEFAULT_MAX_NAP_SECS,
    ) -> None:
        self.sink = sink
        # Looked up at call time, so a test that patches ``time.time`` or
        # ``asyncio.sleep`` drives the clock as it drives the service's own wait.
        self._now = now or (lambda: time.time())
        self._sleep = sleep or (lambda secs: asyncio.sleep(secs))
        self._wall = wall or (lambda: time.time())
        # Added to ``now()`` so a finished sleep always counts as the time it slept:
        # a frozen or stepped-back ``now()`` never holds a deadline back.
        self._skew = 0.0
        self._max_nap = max_nap
        self._seq = itertools.count()
        self._heap: list[tuple[float, int, str]] = []
        self._entries: dict[str, _Entry] = {}
        self._notes: dict[str, float] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._changed: asyncio.Event | None = None
        self._stopping = False
        #: Counters for debugging and tests.
        self.fired = 0
        self.errors = 0
        self.restarts = 0
        self.notes = 0

    # ── Scheduling ──

    def schedule(self, schedule_id: str, delay: float, *, wall_due: float | None = None) -> None:
        """Emit ``due(schedule_id, occurrence)`` after *delay* seconds (or at *wall_due*).

        Replaces *schedule_id*'s deadline. Loop-only: called from another thread
        while the clock is bound to a loop, the call is handed to that loop with
        ``call_soon_threadsafe``.
        """
        if self._hop(self.schedule, schedule_id, delay, wall_due=wall_due):
            return
        self._put(schedule_id, delay, wall_due)

    def cancel(self, schedule_id: str) -> None:
        """Drop *schedule_id*'s deadline, if any (loop-only, as :meth:`schedule`)."""
        if self._hop(self.cancel, schedule_id):
            return
        entry = self._entries.pop(schedule_id, None)
        if entry is not None and entry.sleeper is not None and not entry.sleeper.done():
            entry.sleeper.cancel()

    async def sleep(self, schedule_id: str, delay: float, *, wall_due: float | None = None) -> None:
        """Park the calling task for *delay* seconds (or until *wall_due*).

        Cancelling the task removes the id. A schedule that replaces the id while
        this waits cancels the wait: the newer deadline owns the id.
        """
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = self._put(schedule_id, delay, wall_due, sleeper=fut)
        try:
            await fut
        finally:
            if self._entries.get(schedule_id) is entry:
                del self._entries[schedule_id]

    def note(self, schedule_id: str, delay: float) -> None:
        """Shadow: record the deadline *schedule_id* would have had. Never fires or raises."""
        try:
            self._notes[schedule_id] = self._current() + max(0.0, delay)
            self.notes += 1
            logger.debug("Deadline clock (shadow): %s due in %.1fs", schedule_id, delay)
        except Exception:  # noqa: BLE001 -- shadow must never reach the code it watches
            logger.debug("Deadline clock: shadow note failed", exc_info=True)

    def drop_note(self, schedule_id: str) -> None:
        """Shadow: forget *schedule_id*'s recorded deadline. Never raises."""
        self._notes.pop(schedule_id, None)

    def pending(self) -> list[tuple[str, float]]:
        """``(schedule_id, seconds until due)`` for every live deadline, earliest first."""
        now = self._current()
        return sorted(((k, e.due - now) for k, e in self._entries.items()), key=lambda r: r[1])

    def shadow_pending(self) -> list[tuple[str, float]]:
        """``(schedule_id, seconds until due)`` for every shadow note, earliest first."""
        now = self._current()
        return sorted(((k, due - now) for k, due in self._notes.items()), key=lambda r: r[1])

    # ── Running ──

    @property
    def running(self) -> bool:
        """True while the run task is live on an open loop."""
        return (
            self._task is not None
            and not self._task.done()
            and self._loop is not None
            and not self._loop.is_closed()
        )

    def runs_here(self) -> bool:
        """True when the clock runs on the loop this call is made on."""
        try:
            return self.running and asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    def start(self) -> None:
        """Start the run task on the running loop (idempotent there).

        A clock bound to another loop (a closed one) is rebound, and that loop's
        deadlines are dropped with it.
        """
        loop = asyncio.get_running_loop()
        if self.running and self._loop is loop:
            return
        if self._loop is not loop:
            self._heap.clear()
            self._entries.clear()
            self._notes.clear()
        self._loop = loop
        self._changed = asyncio.Event()
        self._stopping = False
        self._spawn()

    async def run(self) -> None:
        """Emit due deadlines until :meth:`stop`; the run task's body."""
        changed = self._changed
        assert changed is not None, "start() binds the clock before run()"
        while not self._stopping:
            changed.clear()
            self.fire_due()
            # Not ``asyncio.sleep(0)``: a test may have patched it to return at once.
            await _Yield()
            if changed.is_set():
                continue
            timeout = self._next_timeout()
            if timeout is None:
                await changed.wait()
            else:
                await self._wait(timeout, changed)

    async def _wait(self, secs: float, changed: asyncio.Event) -> None:
        """Wait *secs* through the injected sleep, or until a schedule changes.

        A sleep that finished counts as *secs* elapsed whatever ``now()`` reads
        (``_skew``); one a change cut short counts the loop time it took. A sleep
        that raised hands its error to the parked sleeps it was waiting for, as the
        service's own sleep would have raised it into them.
        """
        loop = asyncio.get_running_loop()
        start, started = self._current(), loop.time()
        slept = asyncio.ensure_future(self._call_sleep(secs))
        woke = asyncio.ensure_future(changed.wait())
        try:
            await asyncio.wait({slept, woke}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ended = slept.done()  # by itself, before the cancels below
            for fut in (slept, woke):
                if not fut.done():
                    fut.cancel()
        finished = ended and not slept.cancelled() and slept.exception() is None
        if ended and not finished:
            self._fail_sleepers(start + secs, slept)
        credit = max(secs if finished else 0.0, loop.time() - started)
        behind = start + credit - self._current()
        if behind > 0:
            self._skew += behind

    async def _call_sleep(self, secs: float) -> None:
        result = self._sleep(secs)
        if inspect.isawaitable(result):
            await result

    def _fail_sleepers(self, until: float, slept: asyncio.Future[None]) -> None:
        """Raise a failed sleep's error into the parked sleeps due by *until*."""
        for key, entry in list(self._entries.items()):
            sleeper = entry.sleeper
            if sleeper is None or sleeper.done() or entry.due > until:
                continue
            del self._entries[key]
            if slept.cancelled():
                sleeper.cancel()
            else:
                error = slept.exception()
                assert error is not None
                sleeper.set_exception(error)

    async def stop(self) -> None:
        """Stop the run task and drop every deadline; parked sleeps are cancelled."""
        self._stopping = True
        task, self._task = self._task, None
        for entry in list(self._entries.values()):
            if entry.sleeper is not None and not entry.sleeper.done():
                entry.sleeper.cancel()
        self._entries.clear()
        self._heap.clear()
        self._notes.clear()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def fire_due(self) -> int:
        """Emit every deadline due now; returns how many. A test helper as well.

        A test advances its injected clocks and calls this to run what is due
        with no real wait.
        """
        ran = 0
        now = self._current()
        wall = self._wall()
        # A wall-due entry is not ordered by the heap: move it to the head once due.
        for key, entry in list(self._entries.items()):
            if entry.wall_due is not None and wall >= entry.wall_due and entry.due > now:
                entry.due = now
                heapq.heappush(self._heap, (now, entry.seq, key))
        while self._heap and self._heap[0][0] <= now:
            _due, seq, key = heapq.heappop(self._heap)
            live = self._entries.get(key)
            if live is None or live.seq != seq or live.due > now:
                continue  # replaced, cancelled or moved: lazy deletion
            entry = live
            del self._entries[key]
            ran += 1
            self.fired += 1
            if entry.sleeper is not None:
                if not entry.sleeper.done():
                    entry.sleeper.set_result(None)
                continue
            self._emit(key, wall)
        return ran

    # ── Internals ──

    def _emit(self, schedule_id: str, occurrence: float) -> None:
        try:
            self.sink(due(schedule_id, occurrence))
        except Exception:  # noqa: BLE001 -- one bad receiver must not stop the others
            self.errors += 1
            logger.exception("Deadline clock: due(%s) failed", schedule_id)

    def _put(
        self,
        schedule_id: str,
        delay: float,
        wall_due: float | None,
        *,
        sleeper: asyncio.Future[None] | None = None,
    ) -> _Entry:
        old = self._entries.get(schedule_id)
        if old is not None and old.sleeper is not None and not old.sleeper.done():
            old.sleeper.cancel()
        due = self._current() + max(0.0, delay)
        wall = None if wall_due is None or math.isinf(wall_due) else wall_due
        entry = _Entry(next(self._seq), due, wall, sleeper)
        self._entries[schedule_id] = entry
        heapq.heappush(self._heap, (due, entry.seq, schedule_id))
        if self._changed is not None:
            self._changed.set()
        return entry

    def _hop(self, method: Callable[..., None], *args: object, **kwargs: object) -> bool:
        """Hand an off-loop call to the bound loop; True when it was handed over."""
        bound = self._loop
        if bound is None or bound.is_closed():
            return False
        try:
            current: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is bound:
            return False
        bound.call_soon_threadsafe(lambda: method(*args, **kwargs))
        return True

    def _next_timeout(self) -> float | None:
        if not self._entries:
            return None
        head = min(entry.due for entry in self._entries.values())
        return max(0.0, min(head - self._current(), self._max_nap))

    def _current(self) -> float:
        return self._now() + self._skew

    def _spawn(self) -> None:
        task = asyncio.get_running_loop().create_task(self.run(), name="deadline-clock")
        task.add_done_callback(self._on_run_done)
        self._task = task

    def _on_run_done(self, task: asyncio.Task[None]) -> None:
        if task is not self._task or self._stopping or task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        self.restarts += 1
        logger.error("Deadline clock: run task failed; starting it again", exc_info=exc)
        loop = self._loop
        if loop is not None and not loop.is_closed():
            # shortcut: no backoff; a run body that raised on every pass would spin.
            # Its body is a heap walk with every emit already wrapped.
            loop.call_soon(self._restart)

    def _restart(self) -> None:
        if not self._stopping and not self.running:
            self._spawn()


class _Yield:
    """Awaiting one gives the loop one turn (what ``asyncio.sleep(0)`` does), patch-proof."""

    def __await__(self) -> Generator[None, None, None]:
        yield


def mode_at_start(clock: DeadlineClock | None, service: str) -> str:
    """The ``scheduler`` mode a service starting now runs in, read once.

    ``on`` needs *clock* running on this loop: with none injected, or one not
    started, the service keeps its own timer and this answers ``off``. ``shadow``
    needs only an injected clock to note on. Never raises: any fault answers ``off``.
    """
    try:
        from kiro_crew import routing_core

        current = routing_core.mode("scheduler")
        if current == "off" or clock is None:
            return "off"
        if current == "on" and not clock.runs_here():
            logger.warning(
                "Deadline clock: scheduler is on but no clock runs here; %s keeps its own timer",
                service,
            )
            return "off"
        return current
    except Exception:  # noqa: BLE001 -- a broken clock keeps today's timers
        logger.warning("Deadline clock: %s keeps its own timer", service, exc_info=True)
        return "off"
