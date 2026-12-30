"""A turn waits briefly for the servers a gatewayd restart cut from its session (fabric-only).

With the fabric on the engine connects to gatewayd itself, so a daemon restart (a server was
added or removed) closes the connects a starting session has under way, and Crew asks for
them again at once (``mcp_reattempt.reattempt_front_now``). A chat that is opened again in
that second would send its turn first. Its model still holds the tools it loaded earlier,
calls one, and is told the tool is not connected. On main the server is a stub that outlives
the daemon and keeps the call until the next one answers.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.acp.mcp_session_report import McpSessionReport

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

logger = logging.getLogger(__name__)

#: Most a turn waits: a daemon restart (about 2 s) and the connect after it.
FRONT_HOLD_SECS = 5.0
#: How often the wait looks for a connect that ended with no change to the report.
_LOOK_SECS = 0.25


def _reconnecting(handle: AcpSessionHandle) -> tuple[str, ...]:
    """The servers of *handle*'s session that are being connected again and are not back yet."""
    report = getattr(handle, "_mcp_report", None)
    under_way = getattr(report, "reconnecting", None)
    if not isinstance(report, McpSessionReport) or under_way is None:
        return ()
    states = report.not_ready()
    waiting = {*states.get("failed", ()), *states.get("connecting", ())}
    return tuple(sorted(name for name in waiting if under_way(name)))


async def hold_front_reconnects(handle: AcpSessionHandle) -> None:
    """Before a turn is sent: wait for those connects, :data:`FRONT_HOLD_SECS` at most.

    Never fails the turn. Past the bound the turn goes out and its ``[MCP SERVERS]`` block
    lists the server as connecting, as before. Reads no frame off the session's queue, like
    ``session_handle_mcp.hold_untold_first_turn``.
    """
    names = _reconnecting(handle)
    if not names:
        return
    report = handle._mcp_report
    moved = report.moved = report.moved or asyncio.Event()
    began = time.monotonic()
    while names:
        moved.clear()
        remaining = FRONT_HOLD_SECS - (time.monotonic() - began)
        if remaining <= 0:
            break
        try:
            await asyncio.wait_for(moved.wait(), timeout=min(remaining, _LOOK_SECS))
        except asyncio.TimeoutError:
            pass
        names = _reconnecting(handle)
    logger.info(
        "Session %s held its turn %.1fs for MCP server(s) a gatewayd restart cut; %d not back",
        handle._session_id,
        time.monotonic() - began,
        len(names),
    )
