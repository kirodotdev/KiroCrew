"""What the chats starting on one KAS engine still cost its thread, for the fabric's placement.

An engine rebuilds a session's whole tool list, its context estimate and its search index
each time one of the session's MCP servers connects, on the one thread every chat of the
engine shares. So a start costs in step with the servers it connects, and chats started
together on one engine do that work one after another. The lease table
(:mod:`kiro_crew.runtime_ownership_leases_fabric`) therefore bounds the SERVERS connecting on
an engine beside the starts (``START_BURST``), and how long slow ones keep the next start's waiting:
:meth:`StartLoad.takes`.

A start's servers count from its lease until the engine reported each one up, failed or
switched off (``McpSessionReport.still_starting``), which for a person's chat is after its
session is up: the start waits for Kiro Crew's own servers only. A server that hangs counts
as the one it is, for at most :data:`_LONGEST_SECS`. A start that failed, was cancelled or left
drops with its lease. Fabric-only: main's path never imports this module.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final

#: How many MCP servers may still be connecting on an engine for one more start to go there:
#: what a start waits behind, not what it brings. Measured (16 CPUs of a Linux host, KAS
#: 0.66.179, 28 user servers of 15 tools beside Kiro Crew's own): 33 rebuilds a chat, 4 to
#: 5 s of the engine's thread, so about 0.14 s a server, and 36 are about 5 s. Three starts
#: of 11 servers are fewer, so chats with up to 12 are bounded by ``START_BURST`` alone.
SERVERS_AHEAD: Final = 36

#: The longest a start's servers count. One still connecting by then hangs, and costs the
#: engine's thread nothing until it settles, so servers that never come up hold no place.
_LONGEST_SECS: Final = 120.0

#: How many MCP servers KAS connects at once for all the sessions of one process; the rest
#: wait in one queue (:mod:`kiro_crew.acp.mcp_connect_progress`).
_SLOTS: Final = 4

#: The longest a start may wait in that queue behind the servers of the starts before it, at
#: the speed they come up. ``SERVERS_AHEAD`` quick servers take about as long. Measured: 40
#: servers of 3 s each kept a chat opened 10 s later without its tools for 40 s, against 6 s
#: on an engine of its own.
_QUEUE_SECS: Final = 5.0

#: The same for a chat coming back from a dead engine. Its wave fills few engines, so it
#: waits longer than any other start before one more is opened for it.
_WAVE_QUEUE_SECS: Final = 10.0

#: The servers of the start being placed (:func:`arriving`); 0 when nobody counted them.
_ARRIVING: ContextVar[int] = ContextVar("engine_start_servers", default=0)


@contextlib.contextmanager
def arriving(servers: int) -> Iterator[None]:
    """Place the start inside with *servers* MCP servers to connect."""
    token = _ARRIVING.set(max(0, servers))
    try:
        yield
    finally:
        _ARRIVING.reset(token)


def arriving_servers() -> int:
    """How many servers the start being placed connects."""
    return _ARRIVING.get()


def fits(connecting: int) -> bool:
    """Whether the arriving start may begin where *connecting* servers are still connecting.
    One whose servers nobody counted is bounded by the start burst alone."""
    return not arriving_servers() or connecting <= SERVERS_AHEAD


@dataclass
class _Start:
    servers: int
    at: float
    #: Its session's ``McpSessionReport``, once the session is up.
    report: Any = None
    #: The servers it connects beside those its report declares.
    also: tuple[str, ...] = ()
    #: Waits for the report to say that none is connecting.
    watch: asyncio.Task[None] | None = None

    def connecting(self) -> int:
        if self.report is None:
            return self.servers
        names = dict.fromkeys((*self.report.declared, *self.also))
        return len(self.report.still_starting(tuple(names)))


@dataclass
class StartLoad:
    """One engine's starts whose servers are still connecting, by lease."""

    starts: dict[str, _Start] = field(default_factory=dict)
    #: When the queue the engine connects now began, and how many servers it has held.
    queue_since: float = 0.0
    queued: int = 0

    def add(self, lease: str, now: float) -> None:
        """*lease* was placed here: the arriving start's servers count from now."""
        if servers := arriving_servers():
            self.starts[lease] = _Start(servers, now)

    def session_up(
        self,
        lease: str,
        report: Any,
        settled: Callable[[], None],
        also: tuple[str, ...] = (),
        *,
        now: float,
    ) -> None:
        """*lease*'s session is up. Its servers still connecting keep counting by *report*,
        those it declares and *also*, and *settled* is called once none is; with no report they stop counting now.
        """
        start = self.starts.get(lease)
        if start is None:
            return
        ahead = self._in_queue()
        if ahead < _SLOTS:
            # A free slot: no queue stood here, so its speed is measured from now.
            self.queue_since, self.queued = now, ahead
        start.report, start.also = report, also
        if report is None or not start.connecting():
            self.drop(lease)
            return
        self.queued += start.connecting()
        start.watch = asyncio.get_running_loop().create_task(self._watch(lease, start, settled))

    async def _watch(self, lease: str, start: _Start, settled: Callable[[], None]) -> None:
        report = start.report
        assert report is not None
        moved = report.moved = report.moved or asyncio.Event()
        while start.connecting():
            # Nothing awaits between the reading and the wait, so no frame is missed.
            moved.clear()
            await moved.wait()
        if self.starts.get(lease) is start:
            del self.starts[lease]
            settled()

    def drop(self, lease: str) -> None:
        """*lease* ended, or connects nothing more."""
        start = self.starts.pop(lease, None)
        if start is not None and start.watch is not None:
            start.watch.cancel()

    def connecting(self, now: float) -> int:
        """How many servers are still connecting on this engine. A start older than
        :data:`_LONGEST_SECS` counts no more."""
        for lease in [k for k, s in self.starts.items() if now - s.at >= _LONGEST_SECS]:
            self.drop(lease)
        return sum(start.connecting() for start in self.starts.values())

    def _in_queue(self) -> int:
        """The servers still connecting of the sessions that are up."""
        return sum(s.connecting() for s in self.starts.values() if s.report is not None)

    def queue_secs(self, now: float) -> float:
        """How long the arriving start's servers wait for a slot, at the speed the ones ahead
        came up so far. None up yet: each of the :data:`_SLOTS` connecting takes longer than
        the time since."""
        ahead, left = self.connecting(now), self._in_queue()
        if left < _SLOTS:
            return 0.0
        each = (now - self.queue_since) / max(self.queued - left, _SLOTS)
        return each * (ahead - _SLOTS + 1)

    def takes(self, now: float) -> bool:
        """Whether the arriving start may begin here: :func:`fits`, and its servers get a
        slot within :data:`_QUEUE_SECS`."""
        if not fits(self.connecting(now)):
            return False
        return not arriving_servers() or self.queue_secs(now) <= _QUEUE_SECS

    def holds_up_a_wave(self, now: float) -> bool:
        """Whether slow servers keep the arriving start's own waiting here longer than
        :data:`_WAVE_QUEUE_SECS`. A chat with no server waits for none of them."""
        return arriving_servers() > 0 and self.queue_secs(now) > _WAVE_QUEUE_SECS
