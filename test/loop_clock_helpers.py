"""A virtual clock for tests that drive the phase reaction ladder.

A dedicated ``*_helpers.py`` imported by bare name, per the repo convention
(see ``mcp_merge_helpers``): no ``test_*`` module imports another.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import Any, Generator


class FakeClock:
    """Wraps the event loop to provide instant time advancement.

    Intercepts ``loop.call_later`` so that scheduled callbacks are tracked
    with their target fire-time.  ``advance(dt)`` moves the virtual clock
    forward and fires all callbacks whose deadline has been reached, then
    yields to the event loop so coroutines can process the results.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._now = loop.time()
        self._orig_call_later = loop.call_later
        self._orig_time = loop.time
        loop.time = self._time  # type: ignore[assignment]
        loop.call_later = self._call_later  # type: ignore[assignment]
        self._scheduled: list[tuple[float, asyncio.TimerHandle]] = []

    def _time(self) -> float:
        return self._now

    def _call_later(
        self, delay: float, callback: Any, *args: Any, **kw: Any
    ) -> asyncio.TimerHandle:
        handle = self._loop.call_at(self._now + delay, callback, *args, **kw)
        self._scheduled.append((self._now + delay, handle))
        return handle

    async def advance(self, seconds: float) -> None:
        """Advance the virtual clock by *seconds* and fire due callbacks."""
        target = self._now + seconds
        while True:
            due = [(t, h) for t, h in self._scheduled if t <= target and not h.cancelled()]
            if not due:
                break
            due.sort(key=lambda x: x[0])
            t, h = due[0]
            self._scheduled.remove((t, h))
            self._now = t
            h._run()
            # Cancel AFTER running: ``loop.time`` is frozen at the virtual now,
            # so the real loop would also see this handle as due and run the
            # callback a second time, which turns one scheduled fire into two.
            h.cancel()
            await asyncio.sleep(0)
        self._now = target
        await asyncio.sleep(0)

    @property
    def armed(self) -> int:
        """Scheduled callbacks still due to fire (a cancelled handle is not).

        Lets a test assert that a teardown left NO timer on the loop, which is
        not the same as asserting that no further edit reached the channel.
        """
        return sum(1 for _, handle in self._scheduled if not handle.cancelled())

    def restore(self) -> None:
        self._loop.call_later = self._orig_call_later  # type: ignore[assignment]
        self._loop.time = self._orig_time  # type: ignore[assignment]


@contextmanager
def fake_clock() -> Generator[FakeClock, None, None]:
    """Context manager that installs a FakeClock on the running loop."""
    loop = asyncio.get_running_loop()
    fc = FakeClock(loop)
    try:
        yield fc
    finally:
        fc.restore()
