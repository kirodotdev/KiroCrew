"""The startup restore of the saved chats, as one task beside the gateway that serves.

:func:`start` begins it. Two moments matter to the rest of the start:

* **The screen is back** (:func:`wait_for_screen`): the chats a page shows first have their
  slots. The gateway says ready then, and at most :data:`SCREEN_WAIT_S` after it asked: a
  slow disk does not keep a page from opening.
* **The restore is over** (:func:`wait_until_over`): every chat is back, and what the server
  runs after the last one (*after*, given to :func:`serving`) has started. Everything that
  works without a person starts behind this one barrier, so none of it meets a chat that has
  no slot yet.

Between the two, a job of the start that no person waits for begins once the start's own
passes are over (:func:`until_jobs_may_start`). Before that it would take CPU and disk from
the chats on screen, or from the passes every other chat waits for.

A restore can also end by failing, after its own tries, or by being stopped (:func:`stop`).
Neither opens the barrier. A gateway whose restore failed stops with
:data:`RESTORE_FAILED_EXIT_CODE`: running on without schedules and channels would look like
a gateway that works.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any, Literal, Protocol

from kiro_crew.dashboard import owed_tabs

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: How the restore ended.
Ended = Literal["done", "failed", "stopped"]
DONE: Ended = "done"
FAILED: Ended = "failed"
STOPPED: Ended = "stopped"

#: How long the start waits for the chats on screen before it says ready without them.
SCREEN_WAIT_S = 2.0
#: How long the jobs of the start are held at most (:func:`until_jobs_may_start`).
JOBS_HOLD_S = 5.0
#: How long one of the start's passes may take before the start goes on without it.
PASS_LIMIT_S = 120.0
#: How long a stop waits for the restore to let go of the chat it is building.
STOP_WAIT_S = 2.0
#: The exit status that has a service manager start the gateway again.
RESTORE_FAILED_EXIT_CODE = 1


class _StopSignal(Protocol):
    def is_set(self) -> bool: ...

    async def wait(self) -> object: ...


#: The restore itself: it calls what it is given once the screen is back.
Restore = Callable[[Callable[[], None]], Awaitable[None]]


class _TabRestore:
    """One gateway start's restore."""

    def __init__(self) -> None:
        self.task: asyncio.Task[None] | None = None
        self.screen = asyncio.Event()
        self.over = asyncio.Event()
        self.ended: Ended | None = None
        #: Every chat is back; *after* may still be missing (:func:`serving`).
        self.restored = False
        self.after: Callable[[], None] | None = None

    def end(self, how: Ended) -> None:
        self.ended = how
        self.after = None  # it holds the state
        self.screen.set()
        self.over.set()

    def let_go(self, task: asyncio.Task[None]) -> None:
        """Keep no task that is over: the frames of its error hold the state.

        The error is logged, and told by :func:`wait_until_over`.
        """
        self.task = None
        if not task.cancelled():
            task.exception()

    def finish(self) -> None:
        """Open the barrier, once every chat is back and the server says what follows."""
        if self.restored and self.after is not None and self.ended is None:
            self.after()
            self.end(DONE)

    async def run(self, restore: Restore) -> None:
        try:
            await restore(self.screen.set)
            self.screen.set()
            self.restored = True
            self.finish()
        except Exception:
            logger.error("The saved chats could not be restored", exc_info=True)
            self.end(FAILED)
            raise
        finally:
            if not self.restored and self.ended is None:
                self.end(STOPPED)


#: A record must hold nothing of its state once it is over, or neither is ever released.
_RUNS: weakref.WeakKeyDictionary[DashboardState, _TabRestore] = weakref.WeakKeyDictionary()
#: Set once the jobs of the start may begin. Apart from the restore: a job can ask before it.
_JOBS: weakref.WeakKeyDictionary[DashboardState, asyncio.Event] = weakref.WeakKeyDictionary()


def _restore_of(state: DashboardState | None) -> _TabRestore | None:
    if state is None:
        return None
    try:
        return _RUNS.get(state)
    except TypeError:  # a stand-in that cannot be a key restores nothing
        return None


def start(state: DashboardState, restore: Restore) -> asyncio.Task[None]:
    """Begin *restore* as a tracked task. The task raises what *restore* raises."""
    run = _RUNS[state] = _TabRestore()
    run.task = task = asyncio.create_task(run.run(restore), name="tab-restore")
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    task.add_done_callback(run.let_go)
    return task


async def wait_for_screen(state: DashboardState) -> None:
    """Wait for the chats on screen, at most :data:`SCREEN_WAIT_S`."""
    run = _RUNS[state]
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(run.screen.wait(), SCREEN_WAIT_S)


def let_jobs_start(state: DashboardState) -> bool:
    """What waits in :func:`until_jobs_may_start` goes on. True the first time."""
    jobs = _JOBS.setdefault(state, asyncio.Event())
    first = not jobs.is_set()
    jobs.set()
    return first


async def until_jobs_may_start(state: DashboardState) -> None:
    """For a job of the start that no person waits for: return once it takes nothing from the
    chats on screen, or after :data:`JOBS_HOLD_S`. At once when no restore fills *state*, and
    once it has ended."""
    if not owed_tabs.over(state):
        with contextlib.suppress(asyncio.TimeoutError):
            jobs = _JOBS.setdefault(state, asyncio.Event())
            await asyncio.wait_for(jobs.wait(), JOBS_HOLD_S)


async def run_pass(state: DashboardState, what: str, work: Coroutine[Any, Any, None]) -> None:
    """Run one of the start's passes, for :data:`PASS_LIMIT_S` at most. Raises what it raises.

    A pass that reads a file which never answers would hold every chat that waits for it. The
    start goes on without the pass then, as it does without one that fails: each is safe to
    run again at the next start.
    """
    task = asyncio.create_task(work, name=f"start-pass: {what}")
    # Held: one that is given up on ends when its file answers.
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    try:
        await asyncio.wait({task}, timeout=PASS_LIMIT_S)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if task.done():
        task.result()
        return
    logger.error(
        "The start goes on without this step, which has not ended within %.0fs: %s",
        PASS_LIMIT_S,
        what,
    )


def serving(state: DashboardState, after: Callable[[], None]) -> None:
    """The server is ready: call *after* once every chat is back, or now when they are.

    Never called for a restore that failed or was stopped.
    """
    run = _RUNS[state]
    if run.ended is None:
        run.after = after
        run.finish()


async def wait_until_over(state: DashboardState | None, stop: _StopSignal) -> Ended:
    """Wait for the end of *state*'s restore, or for *stop*, and say how it ended.

    At once :data:`DONE` for a gateway that restores no chats. A restore that an in-app
    restart stopped (:func:`stop`) ends no wait: that restart ends the process itself, and
    whoever waits here must neither go on nor shut down beside it.
    """
    run = _restore_of(state)
    if run is None:
        return DONE
    ends = [asyncio.ensure_future(run.over.wait()), asyncio.ensure_future(stop.wait())]
    try:
        await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for end in ends:
            end.cancel()
    if stop.is_set():
        return STOPPED
    if run.ended is None or run.ended == STOPPED:
        await stop.wait()
        return STOPPED
    return run.ended


async def stop(state: DashboardState | None) -> None:
    """End a restore that still runs, before a stop or a restart saves the open chats.

    Its unbuilt chats stay owed and in the open-tab registry (``owed_tabs.abort``), so the
    next start brings them back. Returns within :data:`STOP_WAIT_S`. Never raises.
    """
    run = _restore_of(state)
    if run is None or run.task is None or run.task.done():
        return
    run.task.cancel()
    await asyncio.wait({run.task}, timeout=STOP_WAIT_S)


def failed_exit_code(state: DashboardState | None) -> int:
    """:data:`RESTORE_FAILED_EXIT_CODE` once the restore failed for good, else 0."""
    run = _restore_of(state)
    return RESTORE_FAILED_EXIT_CODE if run is not None and run.ended == FAILED else 0
