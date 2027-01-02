"""A turn waits briefly for the servers a gatewayd restart cut from its session (fabric-only).

With the fabric on the engine connects to gatewayd itself, so a daemon restart (it died, or a
change of its servers could not be made in place) closes the connects a starting session has
under way, and Crew asks for them again at once (``mcp_reattempt.reattempt_front_now``). A
session that starts while the daemon is away has its first connects still waiting for the
next one. A chat that is opened again in those seconds would send its turn first. Its model
still holds the tools it loaded earlier, calls one, and is told the tool is not connected. On
main the server is a stub that outlives the daemon and keeps the call until the next one
answers.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Collection
from typing import TYPE_CHECKING

from kiro_crew.acp.mcp_reattempt import reattempt_front_now
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.mcp_gateway.http_session import servers_cut_lately

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

logger = logging.getLogger(__name__)

#: Most a turn waits: a daemon restart (about 2 s) and the connect after it.
FRONT_HOLD_SECS = 5.0
#: How long after the daemon was stopped or replaced a connect still counts as one the
#: restart holds up. Longer than a turn waits, so it does not end a wait that began.
_CUT_SECS = 10.0
#: How often the wait looks for a connect that ended with no change to the report.
_LOOK_SECS = 0.25


def _asked(handle: AcpSessionHandle) -> Collection[tuple[str, str]]:
    """The ``(session, server)`` pairs of *handle*'s engine Crew asked to connect again."""
    return getattr(handle._runtime, "_mcp_reattempts", ())


def _held_up(handle: AcpSessionHandle) -> tuple[str, ...]:
    """The servers of *handle*'s session on gatewayd a restart cut, that may still come back.

    One at its first connect, or one Crew asked for again after its connect failed. With no
    restart that recent a server that only starts slowly is not waited for.
    """
    report = getattr(handle, "_mcp_report", None)
    if not isinstance(report, McpSessionReport):
        return ()
    states, session = report.not_ready(), handle._session_id
    waiting = {*states.get("connecting", ())}
    waiting.update(n for n in states.get("failed", ()) if (session, n) in _asked(handle))
    if not waiting:
        return ()
    return tuple(sorted(waiting & servers_cut_lately(handle._runtime, session, _CUT_SECS)))


def _ask_again(handle: AcpSessionHandle, first: set[str]) -> None:
    """Connect again those of *first*, at their first connect until now, that a restart cut.

    The frame with the failure is queued, and the turn reads it only once its request is
    out. It takes it for the old failure then, because a connect was asked for since.
    """
    lost = sorted(first.intersection(handle._mcp_report.not_ready().get("failed", ())))
    if lost:
        first.difference_update(lost)
        handle._mcp_reattempt_waiting.update(lost)
        reattempt_front_now(handle, lost)
        handle._sync_mcp_reattempting()


async def hold_front_reconnects(handle: AcpSessionHandle) -> None:
    """Before a turn's request is built: wait for those connects, :data:`FRONT_HOLD_SECS` at most.

    Called after the turn read the frames queued since the last one: a connect that failed
    in between is asked for again only when its failure is read there, and one that fails
    during the wait is asked for here (:func:`_ask_again`). A Stop ends the wait.
    Never fails the turn. Past the bound the turn goes out and its ``[MCP SERVERS]`` block
    lists the server as connecting, as before.
    """
    names = _held_up(handle)
    if not names:
        return
    report = handle._mcp_report
    moved = report.moved = report.moved or asyncio.Event()
    first = {name for name in names if (handle._session_id, name) not in _asked(handle)}
    began = time.monotonic()
    while names and not handle._cancelled:
        moved.clear()
        remaining = FRONT_HOLD_SECS - (time.monotonic() - began)
        if remaining <= 0:
            break
        try:
            await asyncio.wait_for(moved.wait(), timeout=min(remaining, _LOOK_SECS))
        except asyncio.TimeoutError:
            pass
        _ask_again(handle, first)
        names = _held_up(handle)
    logger.info(
        "Session %s held its turn %.1fs for MCP server(s) a gatewayd restart cut; %d not back",
        handle._session_id,
        time.monotonic() - began,
        len(names),
    )
