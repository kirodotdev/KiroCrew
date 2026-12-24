"""gatewayd's file descriptors on the loopback MCP front: one budget for all it holds.

Two things the front keeps hold descriptors: each HTTP connection (1) and each MCP
session's socket pair to the daemon's stub handler (2, for as long as the session is
kept). Counted apart, either could take the other's, and then the daemon's: its stub
connections, its backends' pipes and its logs. Shares of the soft limit:

* connections: at most a half (:func:`_connection_cap`);
* connections and pairs together: at most three quarters; the rest is the daemon's;
* a pair opens only while the two stay at five eighths, so an engine whose sessions are
  open can still connect to use them.

Each line leaves a sixteenth of the limit (an eighth of the connections) for a session a
person started, or a conductor's: a background one (a worker, a schedule) stops short of
it. A grant names whose session it is (``caller.origin``), so a background grant is
refused at its own line and keeps its stubs. A connection does not say whose it is until
its first request, so one accepted past the background line is noted and closed there when
that request is not a person's (:func:`turn_away_late`), as one past the cap is at once.

A pair is reserved in the step that opens it (:func:`open_pair`) and each end is given
back when its socket closes, or is collected unclosed, whichever path ended the session.
Where no limit can be read (unlimited, Windows, a failed read) pairs have no bound.

Split out of :mod:`kiro_crew.mcp_gateway.http_front`, which stays the import path
(``http_front._cap_connections``) and owns the state these read, looked up on that module
at call time so a test's patch there reaches this code.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
import time
import weakref
from typing import Any

from kiro_crew.mcp_caller import ORIGINS

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")

#: The connections the listener holds at once where no descriptor limit can be read.
_MIN_CONNECTIONS = 1024
#: The same on Windows, which has no such limit: half of its 16384 dynamic ports, one of
#: which each client's end of a loopback connection holds.
_WINDOWS_CONNECTIONS = 8192
#: Descriptors one session's pair holds.
_PAIR = 2
#: How long a session waits for a pair while none fits: under the 30 s an engine gives a
#: server to connect. Nothing says when one fits (the limit itself may be raised), so it looks.
ROOM_WAIT_SECS = 25.0
_ROOM_POLL_SECS = 0.25
#: The pair ends open now, in one cell.
_HELD = [0]
#: Connections accepted past the background line, until their first request.
_LATE: set[Any] = set()
_BACKGROUND_FULL = (
    "http MCP front refused a background session: its %d descriptors in use reach the share "
    "kept for people; raise ulimit -n"
)
_FULL = "http MCP front refused: its %d descriptors in use fill its budget; raise ulimit -n"


def _give_back() -> None:
    _HELD[0] -= 1


class _PairEnd(socket.socket):
    """One end of a session's pair: leaves the budget once, when closed or collected."""

    def __init__(self, raw: socket.socket) -> None:
        super().__init__(fileno=raw.detach())
        _HELD[0] += 1
        self._give_back = weakref.finalize(self, _give_back)

    def close(self) -> None:
        super().close()
        self._give_back()


def _soft_limit() -> int:
    """The soft descriptor limit, ``0`` where none can be read."""
    from kiro_crew import platform_compat

    try:
        return max(0, int(platform_compat.nofile_soft_limit()))
    except (OSError, ValueError, TypeError):
        return 0


def _connection_cap() -> int:
    """Connections the listener holds at once: half the descriptor limit.

    The floor applies only where no limit reads; a small limit gives half of it, never
    below 1.
    """
    from kiro_crew import platform_compat

    soft = _soft_limit()
    if soft > 0:
        return max(1, soft // 2)
    return _WINDOWS_CONNECTIONS if platform_compat.IS_WINDOWS else _MIN_CONNECTIONS


def _connections() -> int:
    from kiro_crew.mcp_gateway import http_front as front

    server = getattr(front._STATE.get("runner"), "server", None)
    return len(getattr(server, "_connections", ()))


def room_for_pairs(count: int, background: bool = False) -> bool:
    """Whether *count* more sessions' pairs fit the budget now. Reserves nothing.

    A *background* session's stop a sixteenth of the limit sooner.
    """
    soft = _soft_limit()
    line = soft * 9 // 16 if background else soft * 5 // 8
    return soft <= 0 or _connections() + _HELD[0] + _PAIR * count <= line


def is_background(grant: Any) -> bool:
    """Whether no person waits on *grant*'s session: neither theirs nor a conductor's."""
    return getattr(getattr(grant, "caller", None), "origin", "") not in ORIGINS


def turn_away_late(request: Any, grant: Any) -> None:
    """Close *request*'s connection if it came past the background line and is not a person's.

    Judged once, at the connection's first request: from there it is that session's.
    """
    handler = getattr(request, "protocol", None)
    if handler is None or handler not in _LATE:
        return
    _LATE.discard(handler)
    if not is_background(grant):
        return
    from aiohttp import web

    _warn(_BACKGROUND_FULL, _connections() + _HELD[0])
    if request.transport is not None:
        request.transport.close()
    raise web.HTTPServiceUnavailable()


def open_pair(background: bool = False) -> tuple[socket.socket, socket.socket]:
    """A session's socket pair, counted from here to each end's close.

    ``OSError`` when the budget has no room, sooner for a *background* session
    (:func:`room_for_pairs`): the caller answers as for a session that
    could not open. The check and the open are one step on the loop.
    """
    if not room_for_pairs(1, background):
        _warn(_BACKGROUND_FULL if background else _FULL, _connections() + _HELD[0])
        raise OSError(errno.EMFILE, "the http MCP front's descriptor budget is used up")
    mine, theirs = socket.socketpair()
    return _PairEnd(mine), _PairEnd(theirs)


async def pair_when_room(
    ended: asyncio.Event, background: bool = False
) -> tuple[socket.socket, socket.socket]:
    """:func:`open_pair`, waiting up to :data:`ROOM_WAIT_SECS` for descriptors to come free.

    An engine whose ``initialize`` is refused does not ask for that server again in the
    chat, so a shortage that passes must not cost the chat its server. *ended* is the
    session's own close, which ends the wait.
    """
    from kiro_crew.mcp_gateway import http_front as front

    by = time.monotonic() + ROOM_WAIT_SECS
    while True:
        try:
            return front.open_pair(background)
        except OSError as exc:
            if exc.errno not in (errno.EMFILE, errno.ENFILE) or time.monotonic() >= by:
                raise
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(ended.wait(), _ROOM_POLL_SECS)
            raise ConnectionError("the MCP session is closed")


def _warn(line: str, value: int) -> None:
    from kiro_crew.mcp_gateway import http_front as front

    if time.monotonic() - front._STATE.get("cap_warned", -60.0) >= 60:  # one a minute
        front._STATE["cap_warned"] = time.monotonic()
        logger.warning(line, value)


def _cap_connections(server: Any) -> None:
    """Close at once each connection *server* accepts past its cap or the shared budget.

    Wraps the aiohttp ``web.Server``'s own connection hook, which every connection
    of this runner passes through. The header-read bound is the dashboard's own
    (``dashboard.slowloris``), on the same runner.
    """
    from kiro_crew.mcp_gateway import http_front as front

    made = server.connection_made
    cap = front._connection_cap()
    soft = _soft_limit()

    def connection_made(handler: Any, transport: Any) -> None:
        made(handler, transport)
        held = len(server._connections)
        if held > cap:
            _warn("http MCP cap of %d connections: refused; raise ulimit -n", cap)
        elif soft > 0 and held + _HELD[0] > max(1, soft * 3 // 4):
            _warn(_FULL, held + _HELD[0])
        else:
            _LATE.intersection_update(server._connections)
            if held > cap - cap // 8 or (soft > 0 and held + _HELD[0] > soft * 11 // 16):
                _LATE.add(handler)
            return
        transport.close()

    server.connection_made = connection_made
