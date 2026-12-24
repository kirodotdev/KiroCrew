"""A thread's answer reaches the coroutine that awaits it behind the calls it queued.

``await asyncio.to_thread(f)`` and ``await loop.run_in_executor(pool, f)`` are read here
as one fixed order: what ``f``'s thread queued on the loop with ``call_soon_threadsafe``
runs first, and so does a task started before the await; then the coroutine resumes. A
give-up hook handed to the loop during ``TaskStore.run``, for one, has run by the time
its caller continues.

CPython 3.13.12 and 3.14.3 changed that as a side effect of gh-105836. When the thread
has already ended by the time the loop starts to watch it, its answer is set on the spot:
the await does not yield, and the coroutine runs ahead of those calls and tasks. That
is a race the thread rarely wins, so the order fails now and then. :class:`QueuedThreadAnswers`
hands such an answer over through the loop's queue instead, where it lands behind them.
A loop on an interpreter without the change never has a finished answer to hand over.
"""

from __future__ import annotations

import asyncio
from typing import Any


def _hand_over(answer: asyncio.Future[Any], queued: asyncio.Future[Any]) -> None:
    """Copy finished *answer* to *queued*, unless its waiter was cancelled meanwhile."""
    if answer.cancelled():
        queued.cancel()
        return
    # Read even for a cancelled waiter, or asyncio logs the error as never retrieved.
    error = answer.exception()
    if queued.done():
        return
    if error is not None:
        queued.set_exception(error)
    else:
        queued.set_result(answer.result())


def through_the_queue(
    loop: asyncio.AbstractEventLoop, answer: asyncio.Future[Any]
) -> asyncio.Future[Any]:
    """*answer*, or a future that takes its outcome from *loop*'s queue if it has one already."""
    if not answer.done():
        return answer
    queued: asyncio.Future[Any] = loop.create_future()
    loop.call_soon(_hand_over, answer, queued)
    return queued


class QueuedThreadAnswers(asyncio.BaseEventLoop):
    """A loop mixin whose ``run_in_executor`` always answers through the loop's queue."""

    def run_in_executor(  # type: ignore[override]
        self, executor: Any, func: Any, *args: Any
    ) -> asyncio.Future[Any]:
        return through_the_queue(self, super().run_in_executor(executor, func, *args))
