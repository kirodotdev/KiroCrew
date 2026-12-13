"""A window capture that gives up at a deadline instead of waiting on a hung app.

A capture asks another program for pixels. On Windows ``PrintWindow`` asks the target
window to paint itself, so a window whose thread has stopped answering holds the call
for as long as it stays stuck, and nothing in the OS bounds that call. The image is
corroboration for a tree the walk already holds, so an observation must not wait on
it: :func:`run_bounded` runs the capture on a worker of this module's own pool and
waits at most :data:`CAPTURE_DEADLINE_SECS`. Past that the caller gets
:class:`CaptureTimedOut` and returns the tree with the capture-failed note.

A native call cannot be stopped once it has started, so the late capture keeps its
worker until the window answers. Its result is then disposed of and never used, and the
window is named in the log when it does. The capture holds the window's entry in
:mod:`stuck_windows` from submit until its call returns, and a capture given up at its
deadline marks that entry, so until it returns every new call into that window, a walk
and an action as well as another capture, is refused at once instead of starting a
call that would hang the same way. A model that retries a hung window therefore holds
one worker, not all of them, and other windows still capture.

The pool is apart from the dispatch pool. A stuck capture holds a capture worker,
never the dispatch worker the observation returns on, and a dispatch never waits on
a worker of its own pool, which would starve once every dispatch worker waited.
Its workers are left out of the interpreter's exit join, as the dispatch pool's are,
so a capture that never returns does not hold the process at exit.

Pure Python: nothing here is native, so the module imports and is tested on every
platform.
"""

from __future__ import annotations

import atexit
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Generic, TypeVar, cast

from kiro_crew.computer_use import stuck_windows
from kiro_crew.computer_use.dispatch_pool import MAX_DISPATCH_WORKERS
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: How long an observation waits for its capture. A healthy capture of a large window
#: returns well inside a second; a window that has not painted by this point is
#: treated as not answering. Short beside the shim's 90 s call timeout, so the model
#: gets its tree back long before the gateway reads as unreachable.
CAPTURE_DEADLINE_SECS = 5.0

#: One capture worker per dispatch worker, so every observation running at once can
#: capture at once.
MAX_CAPTURE_WORKERS = MAX_DISPATCH_WORKERS

#: The pool's thread names start with this, so a stack dump names the stuck capture.
THREAD_NAME_PREFIX = "mc-capture"

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


class CaptureTimedOut(Exception):
    """The capture missed its deadline, or the window's gate refused it."""


def _wait_done(key: int, done: threading.Event, timeout: float) -> bool:
    """Wait for the capture of window *key* to finish. The one wait on the deadline.

    A seam of its own so a test can decide, per window, when a deadline has passed
    without waiting on the clock.
    """
    return done.wait(timeout)


def capture_executor() -> ThreadPoolExecutor:
    """Return the capture pool, creating it on first use."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_CAPTURE_WORKERS,
                    thread_name_prefix=THREAD_NAME_PREFIX,
                    join_at_exit=False,
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


class _Job(Generic[_T]):
    """One capture, handed between the worker that runs it and the caller that waits.

    The lock decides who owns the result. If the worker finishes first, the caller
    takes the result. If the caller gives up first, the worker disposes of whatever
    the late call produced, because no one else will ever see it. The worker leaves
    the window's gate entry as soon as the call ends, on every path, a call that ends
    on something other than an ``Exception`` included.
    """

    def __init__(
        self,
        entry: stuck_windows.Entry,
        work: Callable[[], _T],
        dispose: Callable[[_T], None],
    ) -> None:
        self._entry = entry
        self._work = work
        self._dispose = dispose
        self._lock = threading.Lock()
        self._abandoned = False
        self.done = threading.Event()
        self.result: _T | None = None
        self.error: Exception | None = None

    def run(self) -> None:
        with self._lock:
            skip = self._abandoned
        result: _T | None = None
        error: Exception | None = None
        try:
            if not skip:
                try:
                    result = self._work()
                except Exception as exc:  # handed to the caller, which owns the handling
                    error = exc
        finally:
            # The native call has ended, or never started: the window takes calls again.
            stuck_windows.leave(self._entry)
        with self._lock:
            if not self._abandoned:
                self.result, self.error = result, error
                self.done.set()
                return
        # Given up on: the caller has already answered without this result.
        if not skip:
            logger.warning(
                "computer-use capture of window %#x returned after it was given up; "
                "its result was discarded and the window takes calls again",
                self._entry.key,
            )
        if result is not None:
            try:
                self._dispose(result)
            except Exception:
                logger.debug("disposing a late computer-use capture failed", exc_info=True)

    def abandon(self) -> bool:
        """Give the job up unless it has finished. True when it was given up."""
        with self._lock:
            if self.done.is_set():
                return False
            self._abandoned = True
            stuck_windows.give_up(self._entry)
            return True


def run_bounded(
    key: int,
    work: Callable[[], _T],
    dispose: Callable[[_T], None],
    *,
    deadline: float | None = None,
) -> _T:
    """Run *work* on the capture pool and return its result within *deadline* seconds.

    *key* names the window being captured. *dispose* frees a result that arrives after
    the caller gave up, and is never called on a result the caller received.

    Raises :class:`CaptureTimedOut` when the deadline passes first, or at once when
    window *key*'s gate refuses a new call (:func:`stuck_windows.enter`). An exception
    *work* raises in time is raised here, so the caller tells a failed capture from a
    slow one.
    """
    wait = CAPTURE_DEADLINE_SECS if deadline is None else deadline
    entry = stuck_windows.enter(key)
    if entry is None:
        logger.debug("computer-use capture of window %#x refused: it is not answering", key)
        raise CaptureTimedOut(f"window {key:#x} is not answering")
    job: _Job[_T] = _Job(entry, work, dispose)
    try:
        future = capture_executor().submit(job.run)
    except BaseException:
        stuck_windows.leave(entry)
        raise
    if not _wait_done(key, job.done, wait) and job.abandon():
        if future.cancel():
            # It never started, so no worker will ever leave the entry.
            stuck_windows.leave(entry)
        logger.warning(
            "computer-use capture of window %#x did not return within %.1fs; "
            "its worker is left to finish",
            key,
            wait,
        )
        raise CaptureTimedOut(f"the capture of window {key:#x} did not return within {wait:.1f}s")
    if job.error is not None:
        raise job.error
    return cast(_T, job.result)


__all__ = [
    "CAPTURE_DEADLINE_SECS",
    "MAX_CAPTURE_WORKERS",
    "THREAD_NAME_PREFIX",
    "CaptureTimedOut",
    "capture_executor",
    "run_bounded",
]
