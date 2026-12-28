"""The one INFO line a ready session logs about how long its MCP servers took.

Split from :mod:`kiro_crew.acp.runtime_session_create`, which keeps the import path
its callers use (``runtime_session_load`` imports it from there).
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")


def _log_mcp_settle_times(runtime: AcpRuntime, session_id: str, sent_at: float) -> None:
    """Log, once the session is ready, how long its MCP servers took to report.

    One INFO line for every session with a report, even one where nothing reported:
    the time from the ``session/new`` request, or a resume's ``session/load`` or
    ``session/resume`` (*sent_at*, ``time.monotonic``), to the ready session;
    ``servers=``, how many servers finished initializing, up or failed
    (``McpSessionReport.settled_at``; not one that only asked for sign-in); how many
    declared ones are still starting (they may settle after this line); the five
    slowest, each to the frame that first reported it up or failed; ``crew=``, Kiro
    Crew's own servers the session was sent or declares; and ``not_ready=``, each of
    those in a ``McpSessionReport.not_ready`` state, with that state. Like the start's
    other structured lines it names no session.
    """
    report = runtime._mcp_reports().get(session_id)
    if report is None:
        return
    starting = report.still_starting(report.declared)
    slowest = sorted(report.settled_at.items(), key=lambda item: item[1], reverse=True)[:5]
    sent = {*report.configured, *report.declared}
    crew = [name for name in KIROCREW_BIN_MCP_SERVERS if name in sent]
    state_of = {name: state for state, names in report.not_ready().items() for name in names}
    logger.info(
        "acp_session_mcp_init ready_ms=%.0f servers=%d starting=%d slowest=%s"
        " crew=%s not_ready=%s",
        (time.monotonic() - sent_at) * 1000.0,
        len(report.settled_at),
        len(starting),
        ",".join(f"{name}:{(at - sent_at) * 1000.0:.0f}" for name, at in slowest),
        ",".join(crew),
        ",".join(f"{name}:{state_of[name]}" for name in crew if name in state_of),
    )
