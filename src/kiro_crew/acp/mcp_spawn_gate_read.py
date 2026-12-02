"""What the KAS readiness barrier reads of the MCP gateway daemon's spawn gate.

A required server that launches as a broker stub waits in the daemon's spawn gate
before its first ``initialize``, and the host reports it ``connecting`` the whole
time. The barrier (``session_handle_mcp._QueueWait``) reads the gate's ``granted``
and ``queued`` counts here, off the daemon's existing ``stats`` reply, to tell a
gate that is still granting from one that is stuck.

The manager is the one the gateway's broker publishes
(``mcp_gateway.live_manager``), which exists on every gateway that runs a broker,
whatever else is configured. Every failure reads as None, which the barrier takes
as "no movement".
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.live_manager import live_manager

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger, which the barrier this serves logs under.
logger = logging.getLogger("kiro_crew.acp.session_handle")

#: Gate reads still running, held so the loop cannot collect one mid-flight; each
#: removes itself when it finishes, which it does within its own bound.
_GATE_READS: set[asyncio.Task[tuple[int, int] | None]] = set()  # process-cache-ok: self-emptying


def through_gateway(handle: AcpSessionHandle, required: tuple[str, ...]) -> bool:
    """Whether a required server launches as a broker stub, so the daemon's spawn
    gate stands between it and its first ``initialize``."""
    launches = getattr(handle, "_mcp_launches", None)
    if not isinstance(launches, Mapping):
        return False
    return any(STUB_MODULE in argv for name in required for argv in launches.get(name, ()))


async def spawn_gate_counts() -> tuple[int, int] | None:
    """``(granted, queued)`` from the daemon's spawn gate, or None.

    None, never raising, when no broker is running in this process, when the
    reply is empty, malformed or later than the manager's own ``stats`` bound,
    or on any error.
    """
    try:
        manager = live_manager()
        if manager is None:
            return None
        # Deferred: a process with no gateway never imports the manager.
        from kiro_crew.mcp_gateway.manager import _PING_TIMEOUT_SECS

        snap = await asyncio.wait_for(manager.stats(), _PING_TIMEOUT_SECS)
        admission = snap.get("admission") if isinstance(snap, dict) else None
        gate = admission.get("spawn_gate") if isinstance(admission, dict) else None
        if not isinstance(gate, dict):
            return None
        granted, queued = gate.get("granted"), gate.get("queued")
        if type(granted) is not int or type(queued) is not int:
            return None
        return granted, queued
    except Exception:
        logger.debug("MCP gateway spawn gate unreadable for the readiness barrier", exc_info=True)
        return None


async def _baseline() -> tuple[int, int] | None:
    """The first read, tried once more when it answers nothing.

    A busy gate is when the first read is most likely to miss the ``stats``
    bound, and a wait with no baseline can never see movement: the one deadline
    read has nothing to compare with, and without an extension no later deadline
    comes. The second try runs at once, still in the background, long before the
    first deadline.
    """
    first = await spawn_gate_counts()
    return first if first is not None else await spawn_gate_counts()


def start_baseline() -> asyncio.Task[tuple[int, int] | None]:
    """Start the baseline read in the background and return its task."""
    task = asyncio.ensure_future(_baseline())
    _GATE_READS.add(task)
    task.add_done_callback(_GATE_READS.discard)
    return task
