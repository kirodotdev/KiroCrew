"""What the chats starting on one KAS engine still cost its thread, for the fabric's placement.

An engine rebuilds a session's whole tool list, its context estimate and its search index
each time one of the session's MCP servers connects, on the one thread every chat of the
engine shares. So a start costs in step with the servers it connects, and chats started
together on one engine do that work one after another. The lease table
(:mod:`kiro_crew.runtime_ownership_leases_fabric`) therefore bounds the SERVERS connecting on
an engine beside the starts (``START_BURST``), how long slow ones keep the next start's waiting,
and the places web servers ask for there: :meth:`StartLoad.takes`.

A start's servers count from its lease until the engine reported each one up, failed or
switched off (``McpSessionReport.still_starting``), which for a person's chat is after its
session is up: the start waits for Kiro Crew's own servers only. A server that hangs counts
as the one it is, for at most :data:`_LONGEST_SECS`, but the place of a web server for as long
as KAS keeps it. A start that failed, was cancelled or left drops with its lease. Fabric-only:
main's path never imports this module.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Collection, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final

#: How many MCP servers may still be connecting on an engine for one more start to go there:
#: what a start waits behind, not what it brings. Measured (16 CPUs of a Linux host, KAS
#: 0.66.179, 28 user servers of 15 tools beside Kiro Crew's own): 33 rebuilds a chat, 4 to
#: 5 s of the engine's thread, so about 0.14 s a server, and 36 are about 5 s. Three starts
#: of 11 servers are fewer, so chats with up to 12 are bounded by ``START_BURST`` alone.
SERVERS_AHEAD: Final = 36

#: The longest a start's servers count as work for the engine's thread. One still connecting by
#: then hangs, and costs it nothing until it settles.
_LONGEST_SECS: Final = 120.0

#: How many MCP servers KAS connects at once for all the sessions of one process; the rest
#: wait in one queue (:mod:`kiro_crew.acp.mcp_connect_progress`).
_SLOTS: Final = 4

#: The same for web servers, which KAS (0.66.179, 0.66.202) queues apart from the servers it
#: starts itself.
WEB_SLOTS: Final = 16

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
#: The names of the web servers among them.
_ARRIVING_WEB: ContextVar[frozenset[str]] = ContextVar("engine_start_web", default=frozenset())


@contextlib.contextmanager
def arriving(servers: int, web: frozenset[str] = frozenset()) -> Iterator[None]:
    """Place the start inside with *servers* MCP servers to connect, *web* the web ones."""
    token, web_token = _ARRIVING.set(max(0, servers)), _ARRIVING_WEB.set(web)
    try:
        yield
    finally:
        _ARRIVING.reset(token)
        _ARRIVING_WEB.reset(web_token)


def arriving_servers() -> int:
    """How many servers the start being placed connects."""
    return _ARRIVING.get()


def arriving_web() -> int:
    """How many of them are web servers."""
    return len(_ARRIVING_WEB.get())


def fits(connecting: int, web: int) -> bool:
    """Whether the arriving start may begin where *connecting* servers are still connecting and
    web servers ask for *web* of KAS's :data:`WEB_SLOTS` places.

    One that accepts the connection and never answers keeps its place until KAS gives it up
    (300 s), so a start goes only where one is free for Kiro Crew's own servers, which are web
    servers too and which every start waits for. What the start brings counts for the next one
    alone, so chats that start together can take the last place; their sub-agents and steps then
    start elsewhere (``fabric_session_verdict.ride_refusal``). A start whose servers nobody
    counted is bounded by those places and the start burst alone."""
    return web < WEB_SLOTS and (not arriving_servers() or connecting <= SERVERS_AHEAD)


@dataclass
class _Start:
    servers: int
    at: float
    #: The names of the web servers among them.
    web: frozenset[str]
    #: Its session's ``McpSessionReport``, once the session is up.
    report: Any = None
    #: The servers it connects beside those its report declares.
    also: tuple[str, ...] = ()
    #: Waits for the report to say that none is connecting.
    watch: asyncio.Task[None] | None = None

    def connecting(self, *, web: bool = True) -> int:
        """How many of them still connect; *web* False: of those outside the web queue."""
        if self.report is None:
            return self.servers - (0 if web else len(self.web))
        names = dict.fromkeys((*self.report.declared, *self.also))
        return len(self.report.still_starting(tuple(names if web else names.keys() - self.web)))


@dataclass
class StartLoad:
    """One engine's starts whose servers are still connecting, by lease."""

    starts: dict[str, _Start] = field(default_factory=dict)
    #: When the queue the engine connects now began, and how many servers it has held.
    queue_since: float = 0.0
    queued: int = 0
    #: The engine, whose sessions' MCP reports say what KAS connects now, and the names of its
    #: chats' web servers.
    runtime: Any = None
    web: set[str] = field(default_factory=set)

    def add(self, lease: str, now: float) -> None:
        """*lease* was placed here: the arriving start's servers count from now."""
        if servers := arriving_servers():
            self.starts[lease] = _Start(servers, now, _ARRIVING_WEB.get())
            self.web |= _ARRIVING_WEB.get()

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
        if start.watch is not None:  # loaded again: its new report counts alone
            start.watch.cancel()
        ahead = self._in_queue()
        if ahead < _SLOTS:
            # A free slot: no queue stood here, so its speed is measured from now.
            self.queue_since, self.queued = now, ahead
        start.report, start.also = report, also
        if report is None or not start.connecting():
            self.drop(lease)
            return
        self.queued += start.connecting(web=False)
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

    def connecting(self, now: float, *, web: bool = True) -> int:
        """How many servers are still connecting on this engine. A start older than
        :data:`_LONGEST_SECS` counts no more. *web*: :meth:`_Start.connecting`."""
        for lease in [k for k, s in self.starts.items() if now - s.at >= _LONGEST_SECS]:
            self.drop(lease)
        return sum(start.connecting(web=web) for start in self.starts.values())

    def web_places(
        self, now: float, *, waited: float = 0.0, but: Any = None, beside: Collection[str] = ()
    ) -> int:
        """How many of KAS's :data:`WEB_SLOTS` places web servers ask for here: each one of a
        start, or of a chat loaded again, whose session is not up yet; each one KAS lists as
        connecting in a session, also long after its start, when its chat asks for a failed one
        again (a session that just came up counts in both for a moment); and each of the arriving
        start's that another chat here still waits for, since it may hang. Sub-agents and steps
        on their chat's engine use its connections (``kas_mcp_session_scope``), which KAS makes
        once for each folder, so a server they all wait for is one.

        *waited*: only the servers of sessions that began as long ago, which are not about to
        come up. *but*: the report of the session that is loaded again, left out. *beside*: the
        leases whose start is left out."""
        from kiro_crew.agent_sdk.kas_mcp_sessions import scope_owner

        reports = (getattr(self.runtime, "_session_mcp_reports", None) or {}).items()
        # By session id, as ``mcp_gateway.http_session.note_http_session`` keeps them.
        handles = getattr(self.runtime, "__dict__", {}).get("_http_session_handles") or {}
        chats: dict[Any, set[str]] = {}
        for session, report in reports:
            if report is not but and now - report.began_at >= waited:
                handle = handles.get(session)
                chat = (scope_owner(handle._session_key), handle._bound_cwd) if handle else session
                chats.setdefault(chat, set()).update(self.web & report._host_pending)
        asked: list[Any] = list(chats.values())
        again = _ARRIVING_WEB.get() & set().union(*asked)
        if not waited:
            new = [s for k, s in self.starts.items() if s.report is None and k not in beside]
            asked += [start.web for start in new]
        return sum(map(len, asked)) + len(again)

    def _in_queue(self) -> int:
        """The servers still connecting, but for web ones, of the sessions that are up."""
        return sum(s.connecting(web=False) for s in self.starts.values() if s.report is not None)

    def queue_secs(self, now: float) -> float:
        """How long the arriving start's servers wait for a slot, at the speed the ones ahead
        came up so far. None up yet: each of the :data:`_SLOTS` connecting takes longer than
        the time since. Web servers wait in a queue of their own (:data:`WEB_SLOTS`)."""
        ahead, left = self.connecting(now, web=False), self._in_queue()
        if left < _SLOTS:
            return 0.0
        each = (now - self.queue_since) / max(self.queued - left, _SLOTS)
        return each * (ahead - _SLOTS + 1)

    def takes(self, now: float) -> bool:
        """Whether the arriving start may begin here: :func:`fits`, and its servers get a
        slot within :data:`_QUEUE_SECS`."""
        if not fits(self.connecting(now), self.web_places(now)):
            return False
        return not arriving_servers() or self.queue_secs(now) <= _QUEUE_SECS

    def holds_up_a_wave(self, now: float) -> bool:
        """Whether slow servers keep the arriving start's own waiting here longer than
        :data:`_WAVE_QUEUE_SECS`, or web servers that do not come up hold every place. A chat
        with no server waits for none of them."""
        if not arriving_servers():
            return False
        if self.web_places(now, waited=_QUEUE_SECS) >= WEB_SLOTS:
            return True
        return self.queue_secs(now) > _WAVE_QUEUE_SECS
