"""The Runtime Fabric's ``crew_work`` coalescing (``CrewLogPublisher``). Loads only on.

Main sends a conductor row its ``crew_work`` patch on every board move. With the fabric
on, the board moves on every worker report, so a per-move patch would grow with the
report rate; each row gets at most one patch per window, carrying the newest summary.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

#: One conductor row's ``crew_work`` patch goes out at most once per this window.
CREW_WORK_COALESCE_SECONDS: Final[float] = 1.0


class CrewWorkCoalescer:
    """The rows owed a ``crew_work`` patch at the end of the window. On the loop only."""

    def __init__(self, publisher: Any) -> None:
        self._publisher = publisher
        self.owed: set[str] = set()
        self.armed = False

    def schedule(self, slot: str) -> None:
        """Owe *slot* its patch at the end of the current window."""
        self.owed.add(slot)
        loop = self._publisher._loop
        if self.armed or loop is None:
            return
        self.armed = True
        loop.call_later(CREW_WORK_COALESCE_SECONDS, self.flush)

    def flush(self) -> None:
        """Send every owed row its ``crew_work`` patch."""
        self.armed = False
        owed, self.owed = self.owed, set()
        for slot in sorted(owed):
            self._publisher._push_crew_work(slot)

    def rearm(self, loop: "asyncio.AbstractEventLoop") -> None:
        """A window armed on a retiring loop never fires: arm it again on *loop*."""
        self.armed = False
        if self.owed:
            self.armed = True
            loop.call_later(CREW_WORK_COALESCE_SECONDS, self.flush)


def coalescer(publisher: Any) -> CrewWorkCoalescer:
    """*publisher*'s coalescer, made on its first use with the fabric on."""
    found = publisher.__dict__.get("_crew_work_coalescer")
    if found is None:
        found = publisher.__dict__["_crew_work_coalescer"] = CrewWorkCoalescer(publisher)
    return found
