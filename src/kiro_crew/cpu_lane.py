"""Who gets the gateway's CPU first: a person's work before background work.

The gateway runs on one interpreter, so every session start and turn build shares
one lock (the GIL). With 100 workers starting, a person's question waited behind
all of them for its share (first token 29 s against 6 s alone). The heavy, bounded
phases of a start and a turn (the KAS session projection, the turn's context build)
therefore wait in a :class:`PriorityCountingSemaphore` before they run, and a waiter
whose work a person is waiting on is served first.

Whose work this is travels in :data:`PRIORITY`, a context variable: the turn sets it
from the turn's own ``StartPriority`` (``turn_admission``), a session open from the
start's (``session_parts.claims``), and anything else is background. It decides only
the ORDER of waiters; how many run at once is each semaphore's own width, so a
person never waits longer than before. A person's start build skips the start-build
lane entirely (:func:`to_thread`). Nothing imports this with the runtime fabric off:
no order and no start-build lane, as on main.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
import time
import weakref
from collections import deque
from typing import Any, Callable, Coroutine, Deque, Iterator, Literal, TypeVar

from kiro_crew.start_priority import StartPriority

_T = TypeVar("_T")

#: Whose work the running task does, for the order of every priority semaphore here.
PRIORITY: contextvars.ContextVar[StartPriority] = contextvars.ContextVar(
    "kirocrew_cpu_lane_priority", default=StartPriority.BACKGROUND
)
#: A start for a person about to type: a person's engine, queue order still PRIORITY's.
PERSON_PLACEMENT = contextvars.ContextVar("kirocrew_person_placement", default=False)

#: Session-start projections that may build at once (``to_thread``). Four keeps the
#: interpreter busy while one waits on a file read, and short enough that a person's
#: start is next in line within one build.
START_BUILD_WIDTH = 4


#: Whether the running task's class was set (:func:`set_priority`): a turn, a session
#: open, a batch start. A task nobody marked (an HTTP request from the person's own
#: browser) is not held back as background work (:class:`ThreadGate`).
_MARKED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "kirocrew_cpu_lane_marked", default=False
)


#: Whether the running task holds a :class:`ClaimPathLock`: its calls are not held.
_UNHELD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "kirocrew_cpu_lane_unheld", default=False
)


#: Whether a person's turn now waits for the running task's start (:func:`person_waits_on`).
_PERSON_WAITS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "kirocrew_cpu_lane_person_waits", default=False
)


#: The most one piece of background work (a session open, a turn, one start of a batch:
#: whatever one :func:`set_priority` marks, its child tasks included) is held in all. A
#: start makes 30 to 70 held calls one after another, and with dozens of people sending
#: there is always somebody's window open: each call then waited its full 2 s, and with 64
#: busy chats a cron's session took 180 s to open against 40 s on main.
THREAD_HOLD_TOTAL_SECS = 5.0


class _HoldBudget:
    """How long one piece of background work may still be held, over both gates."""

    __slots__ = ("left",)

    def __init__(self) -> None:
        self.left = THREAD_HOLD_TOTAL_SECS


_HOLD_BUDGET: contextvars.ContextVar[_HoldBudget | None] = contextvars.ContextVar(
    "kirocrew_cpu_lane_hold_budget", default=None
)


def _hold_spent() -> bool:
    budget = _HOLD_BUDGET.get()
    return budget is not None and budget.left <= 0


def _never_held() -> bool:
    """Whether neither gate here holds the running task's calls: a person's own work, a
    start for a person about to type or that a person already waits for, a holder of
    something a person's claim also takes, or work already held
    :data:`THREAD_HOLD_TOTAL_SECS` in all.

    A held call waits :data:`THREAD_HOLD_MAX_SECS` for that person's turn to pass, and a
    session start makes about thirty in a row: a message sent two seconds into its
    chat's own pre-warm waited 64 s for it, against 3.4 s on main.
    """
    return (
        PRIORITY.get() is StartPriority.FOREGROUND
        or PERSON_PLACEMENT.get()
        or _PERSON_WAITS.get()
        or _UNHELD.get()
        or _hold_spent()
    )


def person_waits_on(task: "asyncio.Task[Any] | None") -> None:
    """A person's turn waits for the background start *task* runs: hold its calls no
    more. The start keeps its place in every queue; a call held already goes at its bound."""
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.get_context().run(_PERSON_WAITS.set, True)


class ClaimPathLock(asyncio.Lock):
    """An :class:`asyncio.Lock` that a person's session claim also takes.

    While a task holds it, neither gate here holds that task's calls back. A
    background start that registers its session under the registry lock awaits
    thread calls inside it (the scratch-tree record, the start crumb); held at
    :class:`ThreadGate`, each one made the person's claim wait on the lock for up to
    :data:`THREAD_HOLD_MAX_SECS` (300 workers: two claims of
    3.9-4.1 s against 0.15 s alone). Only ``async with`` marks the holder.
    """

    def __init__(self) -> None:
        super().__init__()
        self._unheld: contextvars.Token[bool] | None = None

    async def __aenter__(self) -> None:
        await self.acquire()
        self._unheld = _UNHELD.set(True)

    async def __aexit__(self, *_exc: object) -> None:
        token, self._unheld = self._unheld, None
        try:
            if token is not None:
                _UNHELD.reset(token)
        finally:
            self.release()


def hold_unheld() -> contextvars.Token[bool]:
    """Mark the running task as holding something a person's build also takes (a
    reserved memory-admission slot): neither gate holds its calls until
    :func:`end_unheld`. Same rule as :class:`ClaimPathLock`."""
    return _UNHELD.set(True)


def end_unheld(token: contextvars.Token[bool] | None) -> None:
    """Undo :func:`hold_unheld`. From another context (a done callback) it does
    nothing: the mark lives in the holding task's own context."""
    if token is None:
        return
    try:
        _UNHELD.reset(token)
    except ValueError:
        pass


def run_unheld(write: Callable[[], None]) -> "asyncio.Future[None]":
    """Run *write* on the loop's default pool, held at no gate here, whoever's work asks:
    an audit row names the time it is written at."""
    context = contextvars.copy_context()
    context.run(_UNHELD.set, True)
    return context.run(asyncio.get_running_loop().run_in_executor, None, write)


def set_priority(priority: StartPriority) -> None:
    """Mark the running task's work as *priority* for the rest of the task."""
    PRIORITY.set(priority)
    _MARKED.set(True)
    _HOLD_BUDGET.set(_HoldBudget())


def outliving_task(coro: Coroutine[Any, Any, _T]) -> "asyncio.Task[_T]":
    """Start *coro* as a task that outlives the work starting it and serves others: the
    context is the caller's, with no class marked (:data:`_MARKED`).

    A task copies its creator's context, so an engine's reader started by a pre-warm
    stayed marked background for the engine's life. Every call it made for the chats
    that joined later then waited :data:`THREAD_HOLD_MAX_SECS` at :class:`ThreadGate`
    for the very person's turn it was serving: six secret-store reads, 13 s in one
    ``session/load``. The caller keeps its own mark.
    """
    context = contextvars.copy_context()
    context.run(_MARKED.set, False)
    return asyncio.get_running_loop().create_task(coro, context=context)


def embed_priority() -> int:
    """The embed queue's priority for this task's turn: a person's (or a conductor's,
    ``session_parts.claims``) first, any other turn's after it, bulk work after both."""
    from kiro_crew.embeddings_settings import PRIORITY_INTERACTIVE, PRIORITY_NORMAL

    if PRIORITY.get() is StartPriority.FOREGROUND:
        return PRIORITY_INTERACTIVE
    return PRIORITY_NORMAL


class PriorityCountingSemaphore(asyncio.Semaphore):
    """An :class:`asyncio.Semaphore` whose waiters are served person first.

    ``acquire`` reads :data:`PRIORITY`; ``release`` needs no priority, so a release
    from another context (a worker thread's done callback) stays correct. FIFO within
    each class. ``releases`` counts releases, so a waiter can tell a busy pool that is
    still serving from a stuck one. A freed permit is handed straight to the waiter it
    wakes, so a newcomer cannot take it first.
    """

    def __init__(self, value: int = 1) -> None:
        self._fg: Deque[asyncio.Future[None]] = deque()
        self._bg: Deque[asyncio.Future[None]] = deque()
        super().__init__(value)  # sets ``_value``: the free permits, as asyncio spells it
        self.releases = 0

    @property  # type: ignore[override]
    def _waiters(self) -> list[asyncio.Future[None]]:
        """Every parked waiter, person first: what asyncio's readers count."""
        return [*self._fg, *self._bg]

    @_waiters.setter
    def _waiters(self, _value: object) -> None:
        """asyncio's own initialiser assigns it; the two queues above stand for it."""

    def locked(self) -> bool:
        return self._value <= 0

    def _new_waiter(self) -> asyncio.Future[None]:
        return asyncio.get_running_loop().create_future()

    async def acquire(self) -> Literal[True]:
        if self._value > 0 and not self._fg and not self._bg:
            self._value -= 1
            return True
        waiter = self._new_waiter()
        queue = self._fg if PRIORITY.get() is StartPriority.FOREGROUND else self._bg
        queue.append(waiter)
        try:
            await waiter
        except BaseException:
            if waiter.cancelled() or not waiter.done():
                if waiter in queue:
                    queue.remove(waiter)
            else:
                self.release()  # granted, then cancelled before it resumed
            raise
        return True

    def _serving_order(self) -> tuple[Deque[asyncio.Future[None]], Deque[asyncio.Future[None]]]:
        """The queues the next freed permit looks in, first to last."""
        return self._fg, self._bg

    def release(self) -> None:
        self.releases += 1
        for queue in self._serving_order():
            while queue:
                waiter = queue.popleft()
                if not waiter.done():
                    waiter.set_result(None)
                    return
        self._value += 1


#: New background builds that may start while a person waits on a turn's claim and
#: prompt build (counted from ``_turn_admit`` to ``prompt_built`` in ``_run_chat``).
#: Every runnable thread takes an equal share of the interpreter lock, so any
#: background build beside the person's slows it: at width 2 on each gate, beside
#: 300 starting workers, a person's new-chat claim took 0.6-1.1 s
#: and its prompt build 0.3-0.7 s, against 0.15 s and 0.05 s alone. None start in
#: that window; builds already running finish, and a held thread call still goes at
#: :data:`THREAD_HOLD_MAX_SECS`.
BACKGROUND_WIDTH_UNDER_PERSON = 0


class _BackgroundGate:
    """Holds new background builds to :data:`BACKGROUND_WIDTH_UNDER_PERSON` while a
    person's turn runs (:func:`person_turn_started`). One per event loop; read and
    written on that loop only."""

    def __init__(self) -> None:
        self.people = 0
        self.running = 0
        #: A person's own turns between their admission and their stream's first event.
        self.framing: weakref.WeakSet[Any] = weakref.WeakSet()
        self._waiters: Deque[asyncio.Future[None]] = deque()

    def _admits(self) -> bool:
        return self.people <= 0 or self.running < BACKGROUND_WIDTH_UNDER_PERSON

    async def enter(self) -> bool:
        """Take a background place; ``False`` for a build that is never held
        (:func:`_never_held`), which takes none.

        Never waits past :data:`THREAD_HOLD_MAX_SECS`, as a held thread call does: a
        build a person's own work ends up waiting on is late, never stuck.
        """
        if _never_held():
            return False
        loop, budget = asyncio.get_running_loop(), _HOLD_BUDGET.get()
        began = loop.time()
        deadline = began + THREAD_HOLD_MAX_SECS
        while not self._admits():
            left = deadline - loop.time()
            if left <= 0:
                break
            await self.changed(left)
        if budget is not None:
            budget.left -= loop.time() - began
        self.running += 1
        return True

    def leave(self) -> None:
        self.running = max(0, self.running - 1)
        self._wake()

    async def changed(self, secs: float, *also: asyncio.Future[Any]) -> None:
        """Wait until something counted here ends or one of *also* is done, *secs* at most."""
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await asyncio.wait({waiter, *also}, timeout=secs, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    def _wake(self) -> None:
        # Each woken waiter re-checks the width, so waking all is correct; it is
        # bounded by the background builds queued, a few dozen at most.
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)


_BACKGROUND_GATE_KEY = "_kirocrew_background_gate"


def _background_gate() -> _BackgroundGate:
    loop = asyncio.get_running_loop()
    gate = getattr(loop, _BACKGROUND_GATE_KEY, None)
    if gate is None:
        gate = _BackgroundGate()
        setattr(loop, _BACKGROUND_GATE_KEY, gate)
    return gate


#: The longest a background call waits in :class:`ThreadGate` before it runs anyway:
#: so a call a person's own work ends up waiting on is late, never stuck.
THREAD_HOLD_MAX_SECS = 2.0


class ThreadGate:
    """The thread-pool side of :class:`_BackgroundGate`, for the loop's default executor.

    Beside 300 dispatched workers the gateway's pool threads held 58% of its
    interpreter lock and a person's new chat took 2.5-11 s against 0.3 s alone. While
    a person's (or a conductor's) turn runs, a background call starts only while
    fewer than :data:`BACKGROUND_WIDTH_UNDER_PERSON` background calls run; the rest
    wait in order (:meth:`admit`), none refused, none past
    :data:`THREAD_HOLD_MAX_SECS`. A held call holds no pool thread. Thread-safe:
    calls are submitted and finish on any thread.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.people = 0
        self.running = 0
        self._held: Deque[tuple[float, Callable[[], bool], _HoldBudget | None]] = deque()
        self._timer: threading.Timer | asyncio.TimerHandle | None = None
        self._timer_due = 0.0

    def background_now(self) -> bool:
        """Whether a call submitted now is background work: marked as a class
        (:func:`set_priority`) and one that may be held (:func:`_never_held`), read in
        the submitting task's context. An unmarked task (a request from the person's
        own browser) is never held."""
        return _MARKED.get() and not _never_held()

    def person_started(self) -> None:
        with self._lock:
            self.people += 1

    def person_ended(self) -> None:
        with self._lock:
            self.people = max(0, self.people - 1)
        self._release()

    def admit(self, start: Callable[[], bool]) -> None:
        """Run *start* (which queues one background call) now, or once a place frees.

        *start* answers ``False`` when it queued nothing (its call was cancelled while
        held), and that call takes no place.
        """
        with self._lock:
            if self.people > 0 and (self.running >= BACKGROUND_WIDTH_UNDER_PERSON or self._held):
                self._held.append((time.monotonic(), start, _HOLD_BUDGET.get()))
                self._arm_locked()
                return
            self.running += 1
        self._start(start)
        self._release()

    def _start(self, start: Callable[[], bool]) -> None:
        if not start():
            with self._lock:
                self.running = max(0, self.running - 1)

    def done(self) -> None:
        """One background call admitted here finished."""
        with self._lock:
            self.running = max(0, self.running - 1)
        self._release()

    def release_all(self) -> None:
        """Start every held call now (a pool shutting down runs what it took)."""
        with self._lock:
            held, self._held = list(self._held), deque()
            self.running += len(held)
        for _at, start, _budget in held:
            self._start(start)

    def _arm_locked(self) -> None:
        # One timer at a time: it lets the oldest held call go at its bound even when
        # no running call finishes before then. On a loop it is the loop's own, since
        # starting a thread waits for it to run. One a second past due died with its loop.
        now = time.monotonic()
        if not self._held or (self._timer is not None and now < self._timer_due + 1.0):
            return
        wait = max(0.0, self._held[0][0] + THREAD_HOLD_MAX_SECS - now)
        self._timer_due = now + wait
        try:
            self._timer = asyncio.get_running_loop().call_later(wait, self._on_timer)
        except RuntimeError:  # no loop runs on this thread
            timer = self._timer = threading.Timer(wait, self._on_timer)
            timer.daemon = True
            timer.start()

    def _on_timer(self) -> None:
        with self._lock:
            self._timer = None
        self._release()
        with self._lock:
            self._arm_locked()

    def _release(self) -> None:
        while True:
            with self._lock:
                if not self._held:
                    return
                at, start, budget = self._held[0]
                waited = time.monotonic() - at
                if (
                    self.people > 0
                    and self.running >= BACKGROUND_WIDTH_UNDER_PERSON
                    and waited < THREAD_HOLD_MAX_SECS
                ):
                    return
                self._held.popleft()
                if budget is not None:
                    budget.left -= waited
                self.running += 1
            self._start(start)


#: The gate the gateway's default executor uses (``executors.configure_default_executor``).
THREAD_GATE = ThreadGate()


def person_turn_started() -> None:
    """A person's turn began on this loop. Pair it with one :func:`person_turn_ended`."""
    _background_gate().people += 1
    THREAD_GATE.person_started()


def person_turn_ended() -> None:
    gate = _background_gate()
    gate.people = max(0, gate.people - 1)
    gate._wake()
    THREAD_GATE.person_ended()


#: The turns counted by :func:`person_turn_begin`, so a turn is counted once and its
#: end uncounts only what it counted.
_PERSON_TURNS: "weakref.WeakSet[Any]" = weakref.WeakSet()


_now = time.monotonic


def person_turn_begin(turn: Any) -> None:
    """Count *turn* as a person's turn on this loop, once."""
    if turn not in _PERSON_TURNS:
        person_turn_started()
        _PERSON_TURNS.add(turn)


def person_turn_end(turn: Any) -> None:
    """Uncount *turn* if :func:`person_turn_begin` counted it."""
    if turn in _PERSON_TURNS:
        _PERSON_TURNS.discard(turn)
        person_turn_ended()


def person_frame_open(turn: Any) -> None:
    """A person's own turn waits on its first frame: sliced slot-list passes wait for it
    (:func:`person_frame_wait`)."""
    _background_gate().framing.add(turn)


def person_frame_close(turn: Any) -> None:
    """*turn*'s first frame went out, or it ended without one. Only a turn the window
    held wakes the waiters: every stream event of every turn closes."""
    gate = _background_gate()
    if turn in gate.framing:
        gate.framing.discard(turn)
        gate._wake()


#: Seconds the current round of each sliced slot-list pass (its task) has waited.
_FRAME_HELD: "weakref.WeakKeyDictionary[Any, float]" = weakref.WeakKeyDictionary()


async def person_frame_wait(*, step: bool = True) -> None:
    """Yield once, then wait while a person's turn waits on its first frame, at most
    :data:`THREAD_HOLD_MAX_SECS` in all per round of the calling task (one list sent).
    ``step=False`` starts a round: no yield, a fresh budget. A pass's
    slices between a person's dispatch and first frame put a 50-step message 200 ms
    behind alone."""
    gate, task = _background_gate(), asyncio.current_task()
    if step:
        await asyncio.sleep(0)
    else:
        _FRAME_HELD.pop(task, None)
    while gate.framing and (left := THREAD_HOLD_MAX_SECS - _FRAME_HELD.get(task, 0.0)) > 0:
        at = _now()
        await gate.changed(left)
        _FRAME_HELD[task] = _FRAME_HELD.get(task, 0.0) + _now() - at


class _Turn:
    """A turn with no object of its own to count by (a channel message)."""


def person_unanswered() -> bool:
    """Whether a person waits for a first word: their own turn has had no stream event, or
    a channel message's prompt is not built. A conductor's turn counts at the gates above
    and not here: nobody waits for its first word."""
    return bool(_background_gate().framing) or any(isinstance(t, _Turn) for t in _PERSON_TURNS)


async def window_change(secs: float, *also: asyncio.Future[Any]) -> None:
    """Wait until :func:`person_unanswered` may have changed or one of *also* is done,
    *secs* at most."""
    await _background_gate().changed(secs, *also)


#: The turn :func:`person_turn` counts in this context, for :func:`end_person_window`.
_CHANNEL_TURN: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "cpu_lane_channel_turn", default=None
)


@contextlib.contextmanager
def person_turn() -> Iterator[None]:
    """Run the block as a person's turn: its builds go first, background ones narrow
    until :func:`end_person_window` or the block's end, whichever comes first."""
    set_priority(StartPriority.FOREGROUND)
    turn = _Turn()
    person_turn_begin(turn)
    token = _CHANNEL_TURN.set(turn)
    try:
        yield
    finally:
        _CHANNEL_TURN.reset(token)
        person_turn_end(turn)


def end_person_window() -> None:
    """End :func:`person_turn`'s count once the prompt is built, as a dashboard turn's
    ends at ``prompt_built``: the work the turn starts while it streams is not held."""
    turn = _CHANNEL_TURN.get()
    if turn is not None:
        person_turn_end(turn)


async def background_place() -> Callable[[], None]:
    """Wait for a background place when this build is background; return its release.

    A person's build returns a no-op at once. The release is idempotent and must run
    on this loop.
    """
    gate = _background_gate()
    if not await gate.enter():
        return lambda: None
    released = [False]

    def release() -> None:
        if not released[0]:
            released[0] = True
            gate.leave()

    return release


_START_BUILD_KEY = "_kirocrew_start_build_lane"


def _start_build_lane() -> PriorityCountingSemaphore:
    loop = asyncio.get_running_loop()
    lane = getattr(loop, _START_BUILD_KEY, None)
    if lane is None:
        lane = PriorityCountingSemaphore(START_BUILD_WIDTH)
        setattr(loop, _START_BUILD_KEY, lane)
    return lane


async def to_thread(func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """:func:`asyncio.to_thread`, entered through the start-build lane at :data:`PRIORITY`.

    A person's start does not wait in the lane at all: the lane bounds how many
    background builds share the interpreter with it, so it gets a share of one in
    ``START_BUILD_WIDTH + 1`` instead of one in every start in flight.
    """
    if PRIORITY.get() is StartPriority.FOREGROUND:
        return await asyncio.to_thread(func, *args, **kwargs)
    lane = _start_build_lane()
    await lane.acquire()
    try:
        leave = await background_place()
        try:
            return await asyncio.to_thread(func, *args, **kwargs)
        finally:
            leave()
    finally:
        lane.release()
