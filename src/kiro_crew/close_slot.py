"""The shutdown slot a session's teardown holds.

``close_all`` shuts sessions down a few at a time inside one short deadline, because
each teardown queues blocking process maintenance. A teardown that only waits for its
process to exit holds up the sessions behind it, so it gives the slot back for the wait.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from contextvars import ContextVar

#: The bounded shutdown's slots, set in the task of each session it is closing.
CLOSE_SLOTS: ContextVar[asyncio.Semaphore | None] = ContextVar("close_slots", default=None)


async def wait_outside_slot(waiting: Awaitable[None]) -> None:
    """Await *waiting* with this task's shutdown slot free; without a slot, just await.

    A cancellation leaves the slot free: the deadline that cancels has ended the
    admission of further sessions, and what is left to do must not queue again.
    """
    slots = CLOSE_SLOTS.get()
    if slots is not None:
        slots.release()
    await waiting
    if slots is not None:
        await slots.acquire()
