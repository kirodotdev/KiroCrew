"""Park an open chat with one request, with the Runtime Fabric on.

A load connects Kiro Crew's own MCP servers first when the engine resumes the session in the
start agent (:mod:`kiro_crew.acp.kas_start_agent`). A stored session is parked there with a
load and a close of its own (``runtime_session_load._park_in_start_agent``). A session whose
MCP set is sent again is still open, so one ``session/set_mode`` parks it, and the new set
costs the chat one close and one load.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.acp.kas_start_agent import START_AGENT_ID
from kiro_crew.acp.mcp_start_wait import person_waits
from kiro_crew.acp.runtime_session_registry import _TERMINATE_TIMEOUT
from kiro_crew.acp.types import METHOD_SET_MODE
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger("kiro_crew.acp.session_provider")


async def park_before_close(
    runtime: Any, session_id: str, sent: str, composed: str, start_priority: StartPriority
) -> bool:
    """Switch the open *session_id* to the start agent; whether its next load resumes there.

    Only for a turn a person waits on, and only when two sets register that agent: *sent*,
    the digest of the one the session runs (the engine answers a switch to an agent it does
    not know with success and runs its own ``vibe``), and *composed*, that of the load. A
    session this leaves as it was is parked by its load, as a re-open is.
    """
    if not person_waits(start_priority):
        return False
    if not (getattr(sent, "start_agent", False) and getattr(composed, "start_agent", False)):
        return False
    try:
        await runtime._send_and_await(
            METHOD_SET_MODE,
            {"sessionId": session_id, "modeId": START_AGENT_ID},
            timeout=_TERMINATE_TIMEOUT,
        )
    except asyncio.CancelledError:
        # The close still follows: a turn the engine starts itself would run with no tool.
        await runtime.evict_session(session_id)
        raise
    except Exception:
        logger.warning(
            "session %s: not switched to the start agent before its close; its load parks it",
            session_id,
            exc_info=True,
        )
        return False
    return True


__all__ = ["park_before_close"]
