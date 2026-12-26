"""After-ready work that nobody waits for, held until the first page has gone quiet.

A start answers its first page while the gateway still owes a list of repairs and
warm-ups, and each of them takes CPU and disk the page needs. The jobs named in
:data:`ORDER` therefore wait here and run one at a time: from :data:`AFTER_CLIENT_SECS`
after the first dashboard socket connected, or :data:`NO_CLIENT_SECS` when no page opened.
:data:`ALL_STARTED_SECS` ends the queue: whatever still waits starts at once, so a page that
is never quiet, a job that never ends and a gateway nobody opens all leave every job started.
Each time counts from :func:`start`, once the last saved chat is back.

Not here, because something waits for them: the MCP overlay apply (resumed and
background chats), the MCP probe (the healthy-boot marker), the engine install and what a
page's own reads build.

:func:`run_when_quiet` is what a job's owner calls. It holds the job only for a gateway
that is not ready yet, that is held (:func:`hold`) or whose queue still runs; for any other
state (a gateway up for a minute, a stand-in in a test) the job starts at once.

:func:`when_idle` is for work with an order and a pace of its own (the apps nobody asked
for). It waits for the same quiet moment and then runs beside the queue, so neither holds
the other back.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

SEARCH_WARM_UP = "search warm-up"
MEMBER_LOGS = "member log reconcile"
KNOWLEDGE_SWEEP = "knowledge orphan sweep"
OWNER_ONLY_SWEEP = "owner-only mode sweep"
BROWSER_WARM_UP = "browser warm-up"
#: The jobs, soonest wanted first: search is what a person uses next to the list.
ORDER = (SEARCH_WARM_UP, MEMBER_LOGS, KNOWLEDGE_SWEEP, OWNER_ONLY_SWEEP, BROWSER_WARM_UP)

#: From the first page's socket, or from the start of the queue when that came later, to the
#: first job.
AFTER_CLIENT_SECS = 3.0
#: To the first job when no page connects.
NO_CLIENT_SECS = 15.0
#: To the work of :func:`when_idle` when no page connects.
IDLE_NO_CLIENT_SECS = 5.0
#: To when every job has started.
ALL_STARTED_SECS = 60.0

_Job = Callable[[], Awaitable[None]]
_Sleep = Callable[[float], Awaitable[None]]


class _Turn:
    """One held job: ``go`` lets it start, ``ended`` says its task is over."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.go = asyncio.Event()
        self.ended = asyncio.Event()


class QuietQueue:
    """The held jobs of one gateway start."""

    def __init__(self) -> None:
        self._held: list[_Turn] = []
        self._arrived = asyncio.Event()
        self._client = asyncio.Event()
        self._over = False

    def note_client(self) -> None:
        """A page's socket connected."""
        self._client.set()

    def take_turn(self, name: str) -> _Turn | None:
        """A turn for the job *name*, or None when the queue is over and it runs at once."""
        if self._over:
            return None
        turn = _Turn(name)
        self._held.append(turn)
        self._arrived.set()
        return turn

    async def run(self, sleep: _Sleep = asyncio.sleep) -> None:
        """Release the held jobs, one at a time from the quiet moment, all at the cap.

        Called once (:func:`start`). Cancelled, it releases nothing more.
        """
        cap = asyncio.ensure_future(sleep(ALL_STARTED_SECS))
        waiting: asyncio.Future[Any] = asyncio.ensure_future(
            self.until_quiet(NO_CLIENT_SECS, sleep)
        )
        try:
            await asyncio.wait({cap, waiting}, return_when=asyncio.FIRST_COMPLETED)
            while not cap.done():
                self._arrived.clear()
                if self._held:
                    waiting = asyncio.ensure_future(self._release_next().wait())
                else:
                    waiting = asyncio.ensure_future(self._arrived.wait())
                await asyncio.wait({cap, waiting}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cap.cancel()
            waiting.cancel()
        self._over = True
        while self._held:
            self._release_next()

    def _release_next(self) -> asyncio.Event:
        """Let the first held job of :data:`ORDER` start; what is set when it is over."""
        turn = min(self._held, key=lambda held: ORDER.index(held.name))
        self._held.remove(turn)
        turn.go.set()
        return turn.ended

    async def until_quiet(self, no_client_secs: float, sleep: _Sleep = asyncio.sleep) -> None:
        """Return once the first page has loaded, or after *no_client_secs* without one."""
        client = asyncio.ensure_future(self._client.wait())
        alone = asyncio.ensure_future(sleep(no_client_secs))
        try:
            await asyncio.wait({client, alone}, return_when=asyncio.FIRST_COMPLETED)
            if client.done():
                await sleep(AFTER_CLIENT_SECS)
        finally:
            client.cancel()
            alone.cancel()


#: The queue of each gateway that is starting or in its first minute.
_QUEUES: weakref.WeakKeyDictionary[DashboardState, QuietQueue] = weakref.WeakKeyDictionary()


def _queue_of(state: DashboardState) -> QuietQueue | None:
    try:
        return _QUEUES.get(state)
    except TypeError:  # a stand-in that cannot be a key has no queue
        return None


async def _in_turn(turn: _Turn | None, name: str, job: _Job) -> None:
    if turn is not None:
        await turn.go.wait()
    loop = asyncio.get_running_loop()
    started = loop.time()
    await job()
    logger.info("After-ready %s took %.1f s", name, loop.time() - started)


def _track(state: DashboardState, coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
    task = asyncio.create_task(coro, name=name)
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return task


def run_when_quiet(state: DashboardState, name: str, job: _Job) -> asyncio.Task[None]:
    """Run *job*, one of :data:`ORDER`, in its turn; the tracked task that carries it."""
    queue = _queue_of(state)
    if queue is None and getattr(state, "ready", None) is False:
        # Asked for before ready: held until :func:`start`.
        queue = _QUEUES[state] = QuietQueue()
    turn = None if queue is None else queue.take_turn(name)
    task = _track(state, _in_turn(turn, name, job), name)
    if turn is not None:
        task.add_done_callback(lambda _task: turn.ended.set())
    return task


def hold(state: DashboardState) -> QuietQueue:
    """Keep every job waiting until :func:`start`, also once the gateway is ready."""
    queue = _queue_of(state)
    if queue is None:
        queue = _QUEUES[state] = QuietQueue()
    return queue


def start(state: DashboardState) -> None:
    """The gateway is ready and its saved chats are back: time the held jobs from now."""
    queue = hold(state)
    if state.dashboard_user_ws_count() > 0:
        queue.note_client()
    _track(state, queue.run(), "after-ready quiet queue")


def when_idle(state: DashboardState, name: str, job: _Job) -> asyncio.Task[None]:
    """Run *job* once the start's own work for the page is over; the tracked task.

    That is once every saved chat is back and the first page has loaded, or no page came.
    A gateway that stops before then never runs it.
    """

    async def _run() -> None:
        from kiro_crew import shutdown_event
        from kiro_crew.dashboard import tab_restore

        if await tab_restore.wait_until_over(state, shutdown_event) != tab_restore.DONE:
            return
        await hold(state).until_quiet(IDLE_NO_CLIENT_SECS)
        await job()

    return _track(state, _run(), name)


def note_client(state: DashboardState) -> None:
    """A dashboard page's socket connected; it counts from the first one."""
    queue = _queue_of(state)
    if queue is not None:
        queue.note_client()
