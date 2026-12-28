"""The embed-pool admission semaphore, and the record a long or failed wait leaves.

:func:`kiro_crew.executors._run_admitted` waits on its per-loop semaphore with no
deadline when the caller set none. A wait past :data:`SLOW_ADMISSION_WAIT_SECS`
logs one DEBUG line when it ends, so a stalled request can be matched to the
wait. A wait that finishes sooner logs nothing, and the wait itself is unchanged.

A bounded wait that runs out logs one WARNING naming the slots in use, the callers
still waiting and the oldest holder, so a refused turn says who it waited behind.
"""

from __future__ import annotations

import asyncio
import logging
import time

# The line belongs to the admission path, so it goes out under that module's logger.
logger = logging.getLogger("kiro_crew.executors")

#: An unbounded admission wait longer than this is logged when it ends.
SLOW_ADMISSION_WAIT_SECS = 5.0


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


async def acquire(admission: Admission, holder: str, timeout: float | None) -> object:
    """Take one slot for *holder* and return its token; raise ``TimeoutError`` past *timeout*.

    ``None`` waits as long as it takes and logs one DEBUG line if that ran long; a
    bounded wait that runs out logs one WARNING first.
    """
    started = time.monotonic()
    admission.waiting += 1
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
    oldest = min(admission.holders.values(), default=None)
    held_by = (
        "unknown" if oldest is None else f"{oldest[1]} for {time.monotonic() - oldest[0]:.1f}s"
    )
    logger.warning(
        "embed admission gave up after %.1fs: %d of %d slots in use, %d more waiting; "
        "oldest holder %s",
        timeout,
        admission.workers - admission._value,
        admission.workers,
        admission.waiting - 1,
        held_by,
    )
