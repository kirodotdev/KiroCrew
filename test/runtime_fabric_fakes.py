"""Stand-ins the runtime fabric's tests share: a hand-moved clock and a live engine process.

Plain module, never collected. Each is the least the code under test asks of the real one.
"""

from __future__ import annotations

import itertools

from kiro_crew.testing.ids import UNALLOCATABLE_PID


class Clock:
    """A clock passed in as a callable; it moves only when a test sets :attr:`now`."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class LiveRuntime:
    """What the lease table probes of an engine: a pid no process has, and that it is alive."""

    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


def runtime_spawner(runtime: type = LiveRuntime):
    """An ``acquire`` spawn callback handing back a new *runtime* each time."""
    counter = itertools.count(1)

    async def spawn():
        return runtime(next(counter))

    return spawn
