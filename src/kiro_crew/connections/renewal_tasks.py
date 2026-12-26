"""Work that must reach its vault write even when the caller leaves.

A provider spends a single-use refresh token when it answers, so a renewal cut
between that answer and the vault commit loses the sign-in. :func:`run_to_end` runs
such work as its own task: a cancelled caller stops waiting, the work goes on.
:func:`drain_renewals` is the bounded wait an exit makes for what is still running; it
admits no new work first, and :func:`reopen_renewals` admits it again when a restart is
called off.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The longest an exit waits for renewals in flight. Below ``GRACEFUL_SHUTDOWN_SECS``.
RENEWAL_DRAIN_SECS = 9.0

#: Strong references: the loop keeps only weak ones, and a caller may have left.
_running: set[asyncio.Task[Any]] = set()

#: What is about to end the process, ``"restart"`` or ``"exit"``: work started while it
#: holds either could be cut half way.
_closed_by: set[str] = set()


async def run_to_end(
    work: Coroutine[Any, Any, _T], ended: Callable[[], object] | None = None
) -> _T:
    """Await *work* in its own task, which a cancelled caller does not cancel.

    *ended* is called once the task is over, however it ends. Once :func:`drain_renewals`
    closed admission the work does not start: ``gateway_restarting``, to be tried again.
    """
    if _closed_by:
        from kiro_crew.connections.crew_oauth import CrewOAuthError  # circular import

        work.close()
        if ended is not None:
            ended()
        raise CrewOAuthError("gateway_restarting")
    task = asyncio.get_running_loop().create_task(work)
    _running.add(task)

    def _over(done: asyncio.Task[Any]) -> None:
        _running.discard(done)
        if ended is not None:
            ended()
        if not done.cancelled():
            done.exception()  # read here: nobody else does once the caller has left

    task.add_done_callback(_over)
    return await asyncio.shield(task)


def close_renewals(by: str = "exit") -> None:
    """Admit no new work from now on; *by* names what is about to end the process.

    An exit calls this before its graceful stop, so a renewal cannot start during that
    stop and then find the drain's budget already spent.
    """
    _closed_by.add(by)


async def drain_renewals(timeout: float = RENEWAL_DRAIN_SECS, *, by: str = "exit") -> None:
    """Admit no new work, then wait at most *timeout* s for what still runs.

    Closed before the look at what runs, also when nothing does, so no work starts
    between that look and the end of the process. *by* names what ends it.
    """
    close_renewals(by)
    if not _running:
        return
    _, late = await asyncio.wait(set(_running), timeout=max(0.0, timeout))
    if late:
        logger.warning("%d sign-in renewal(s) still running at exit", len(late))


def reopen_renewals() -> None:
    """Admit work again: the restart that drained was called off.

    An exit that drained too keeps it closed: a restart it cut short ends here as well.
    """
    _closed_by.discard("restart")
