"""Starts that no person waits on take turns with the steps they run on worker threads.

Starting a session is some forty short steps on the default thread pool, and most of a
step is many small file calls. One Python process runs one thread at a time, and each
file call hands the interpreter to any other thread that waits for it. Sixteen starts
side by side therefore spend a third of the gateway's one core on handing over, and
everything else the gateway does waits in the same line. Here the steps take turns: a
step begins when the one before it has ended, first come, first served, so the same work
costs less CPU and every start, chat and page is served sooner.

That holds while the steps compute. On a slow disk they mostly wait, and then one at a
time would be slower. So :class:`StartLanePool` looks at the lane every :data:`LOOK_SECS`
while a step waits in the line or two run side by side. With CPU time to spare it doubles
the steps that may run at once for a line that waits, up to the pool's workers, and without
it halves them again, down to one. A lane with nothing to look at is back to one at a time,
so one wave's slow files do not decide how the next one runs.

:func:`starting` marks the task that starts a session, and :func:`started` ends the mark
when its prompt goes out. Three starts are marked: a sub-agent's, a chat turn that starts
in the background (``start_priority``: a worker's order, for one) and the request an agent
opens a worker with. A chat turn that starts in the foreground never waits in the line.
:class:`StartLanePool` is the loop's default executor: a call the loop submits under an
open mark takes its turn, and every other call runs as it always does. A step that waits
holds no worker thread, so a full line takes none from the other calls.
A task the start created keeps the mark in its context, so the mark carries whether the
start is still going, and a reader loop that outlives it takes no turns.

A turn is no lock to rely on, and nothing may depend on holding it. Whatever the CPU does,
at the next look a step that has run for :data:`TURN_SECS` gives up its turn and runs on
beside the next one, and a step that has waited for :data:`WAIT_SECS` begins. So two steps
that need each other, one inside the other included, slow down and never stop, and a step
with a time limit of its own loses little of it to the line.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Any, ParamSpec, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: One call as the pool queues it: its future, the callable, its arguments, when it came.
_Call = tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any], float]

#: How long one step keeps its turn. The longest step that only computes (building a
#: session's agents from its files) takes about a tenth of a second on a slow laptop.
TURN_SECS = 0.25
#: How long one step waits in the line.
WAIT_SECS = 1.0
#: How often a lane at work is looked at. Six ticks of the coarsest CPU clock (Windows).
LOOK_SECS = 0.1
#: The share of one core from which the gateway has no CPU time to spare.
BUSY_SHARE = 0.8

# Read through the module, so a test can say how busy the process is.
_cpu_time = time.process_time


class _Start:
    """One session's start; *going* until its prompt goes out."""

    __slots__ = ("going",)

    def __init__(self) -> None:
        self.going = True


_START: ContextVar[_Start | None] = ContextVar("session_start", default=None)


@contextmanager
def starting() -> Iterator[None]:
    """The block in which the current task starts a session, until :func:`started`."""
    start = _Start()
    token = _START.set(start)
    try:
        yield
    finally:
        start.going = False
        _START.reset(token)


def started() -> None:
    """End the current task's start: its prompt goes out next. Outside one, nothing."""
    start = _START.get()
    if start is not None:
        start.going = False


def _loop_of_a_start() -> asyncio.AbstractEventLoop | None:
    """The running loop when its current task is starting a session, else ``None``."""
    start = _START.get()
    if start is None or not start.going:
        return None
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None  # no loop here, so none to look at the line


class StartLanePool(EnqueueOnlyThreadPoolExecutor):
    """The default executor: the steps of marked starts take turns on it."""

    def __init__(self, max_workers: int | None = None, thread_name_prefix: str = "") -> None:
        # Ahead of the parent, whose threads can already run when it returns.
        self._lane = Lock()
        self._line: deque[_Call] = deque()
        self._turns: dict[Future[Any], float] = {}  # the steps that hold one, since when
        self._width = 1  # how many may
        self._looked: tuple[float, float] | None = None  # time and CPU time; None: no look due
        self._closed = False
        super().__init__(max_workers=max_workers, thread_name_prefix=thread_name_prefix)

    def submit(self, fn: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> Future[_T]:
        loop = _loop_of_a_start()
        if loop is None:
            return super().submit(fn, *args, **kwargs)
        step: Future[_T] = Future()
        # Whatever ends the step ends its turn: its return, its error or its cancellation.
        step.add_done_callback(self._end)
        with self._lane:
            if not self._closed:
                self._line.append((step, fn, args, kwargs, time.monotonic()))
                self._follow()
                if self._looked is None:
                    self._look_later(loop)
                return step
        return super().submit(fn, *args, **kwargs)  # shut down: this raises what submit raises

    def _follow(self) -> None:
        """Begin the steps at the head of the line that have a free turn or waited long.

        Under the lane's lock, as is :meth:`_look_later`.
        """
        now = time.monotonic()
        while self._line:
            call = self._line[0]
            step, since = call[0], call[-1]
            if len(self._turns) >= self._width and since + WAIT_SECS > now:
                return
            self._line.popleft()
            if not step.cancelled():
                self._turns[step] = now
                self._give_to_a_worker(call)

    def _give_to_a_worker(self, call: _Call) -> None:
        """Queue *call* as the parent's ``submit`` does. It was accepted when it joined the
        line, so a shutdown since then does not refuse it. Its wait for a worker, which the
        pool reports when it is long, begins here."""
        with self._shutdown_lock:
            self._work_queue.put((*call[:-1], time.monotonic()))
            idle_worker = self._idle_semaphore.acquire(timeout=0)
        if not idle_worker:
            self._wanted.release()

    def _end(self, step: Future[Any]) -> None:
        """*step* is over. One that gave up its turn before does not move the line."""
        with self._lane:
            if self._turns.pop(step, None) is not None:
                self._follow()

    def _look_later(self, loop: asyncio.AbstractEventLoop) -> None:
        """Have the lane looked at in :data:`LOOK_SECS` while a step waits in the line, or two
        run side by side: then it may have to get narrower with nobody in the line. Else
        the steps that come next are measured anew, from one at a time."""
        if self._line or len(self._turns) > 1:
            self._looked = (time.monotonic(), _cpu_time())
            loop.call_later(LOOK_SECS, self._look, loop)
        else:
            self._looked, self._width = None, 1

    def _look(self, loop: asyncio.AbstractEventLoop) -> None:
        """Set how many steps run at once, and take the turn of each that has had it long."""
        with self._lane:
            assert self._looked is not None
            (since, cpu), now = self._looked, time.monotonic()
            if _cpu_time() - cpu >= BUSY_SHARE * (now - since):
                self._width = max(1, self._width // 2)
            elif self._line:
                self._width = min(2 * self._width, self._max_workers)
            for step, begun in list(self._turns.items()):
                if not step.running():
                    # It waits for a worker, as the next step would: its turn has not begun.
                    self._turns[step] = now
                elif begun + TURN_SECS <= now:
                    del self._turns[step]
            self._follow()
            self._look_later(loop)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        # A call made before the shutdown runs, or is cancelled, as any queued call is.
        with self._lane:
            self._closed = True
            line, self._line = self._line, deque()
            if not cancel_futures:
                for call in line:
                    self._give_to_a_worker(call)
        if cancel_futures:
            for call in line:
                call[0].cancel()
        super().shutdown(wait=wait, cancel_futures=cancel_futures)
