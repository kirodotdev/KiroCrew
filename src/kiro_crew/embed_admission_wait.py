"""The embed-pool admission semaphore, and the record a long or failed wait leaves.

:func:`kiro_crew.executors._run_admitted` waits on its per-loop semaphore with no
deadline when the caller set none. A wait past :data:`SLOW_ADMISSION_WAIT_SECS`
logs one DEBUG line when it ends, so a stalled request can be matched to the
wait. A wait that finishes sooner logs nothing, and the wait itself is unchanged.

A bounded wait that runs out logs one WARNING naming the slots in use, the callers
still waiting and the oldest holder, so a refused turn says who it waited behind.
An unbounded wait given a notice time keeps its one place in the queue: from then on
it logs the same facts as a WARNING that it is still waiting, repeated while it waits.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

# The line belongs to the admission path, so it goes out under that module's logger.
logger = logging.getLogger("kiro_crew.executors")

#: An unbounded admission wait longer than this is logged when it ends.
SLOW_ADMISSION_WAIT_SECS = 5.0
#: How often a wait past its notice time logs that it is still waiting.
STILL_WAITING_LOG_SECS = 60.0


class Admission(asyncio.Semaphore):
    """A per-loop admission semaphore that records who holds each slot it granted."""

    def __init__(self, workers: int) -> None:
        super().__init__(workers)
        self.workers = workers
        self.waiting = 0
        #: One entry per slot granted through :func:`acquire`: (monotonic start, holder).
        self.holders: dict[object, tuple[float, str]] = {}

    def give_back(self, token: object) -> None:
        """Release *token*'s slot."""
        self.holders.pop(token, None)
        self.release()


async def acquire(
    admission: Admission,
    holder: str,
    timeout: float | None,
    *,
    notice_after: float | None = None,
    on_notice: Callable[[], None] | None = None,
) -> object:
    """Take one slot for *holder* and return its token; raise ``TimeoutError`` past *timeout*.

    ``None`` waits as long as it takes and logs one DEBUG line if that ran long; a
    bounded wait that runs out logs one WARNING first. An unbounded wait still
    waiting *notice_after* seconds in calls *on_notice* once and logs a WARNING,
    repeated every :data:`STILL_WAITING_LOG_SECS`; it stays one acquire, so it
    keeps its place in the queue.
    """
    started = time.monotonic()
    admission.waiting += 1
    loop = asyncio.get_running_loop()
    timer: asyncio.TimerHandle | None = None

    def _still_waiting(first: bool) -> None:
        nonlocal timer
        timer = loop.call_later(STILL_WAITING_LOG_SECS, _still_waiting, False)
        logger.warning(
            "embed admission still waiting after %.1fs: %s",
            time.monotonic() - started,
            _pool_state(admission),
        )
        if first and on_notice is not None:
            on_notice()

    if timeout is None and notice_after is not None:
        timer = loop.call_later(notice_after, _still_waiting, True)
    try:
        if timeout is None:
            await admission.acquire()
        else:
            await asyncio.wait_for(admission.acquire(), timeout=timeout)
    except asyncio.TimeoutError:
        _log_timeout(admission, timeout)
        raise
    finally:
        admission.waiting -= 1
        if timer is not None:
            timer.cancel()
    now = time.monotonic()
    if timeout is None and now - started > SLOW_ADMISSION_WAIT_SECS:
        logger.debug(
            "embed admission waited %.1fs; budget=none workers=%d",
            now - started,
            admission.workers,
        )
    token = object()
    admission.holders[token] = (now, holder)
    return token


def _log_timeout(admission: Admission, timeout: float | None) -> None:
    logger.warning("embed admission gave up after %.1fs: %s", timeout, _pool_state(admission))


def _pool_state(admission: Admission) -> str:
    """The slots in use, the other callers waiting and the oldest holder, for one waiter."""
    oldest = min(admission.holders.values(), default=None)
    held_by = (
        "unknown" if oldest is None else f"{oldest[1]} for {time.monotonic() - oldest[0]:.1f}s"
    )
    return (
        f"{admission.workers - admission._value} of {admission.workers} slots in use, "
        f"{admission.waiting - 1} more waiting; oldest holder {held_by}"
    )
