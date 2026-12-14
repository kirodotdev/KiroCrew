"""What the KAS readiness barrier reads of the MCP gateway daemon's spawn gate.

A required server that launches as a broker stub waits in the daemon's spawn gate
before its first ``initialize``, and the host reports it ``connecting`` the whole
time. The barrier (``session_handle_mcp._QueueWait``) reads the gate's ``granted``
and ``queued`` counts here, off the daemon's existing ``stats`` reply, to tell a
gate that is still granting from one that is stuck. The same reply lists the
front of the gate's queue (``waiting``), each waiter tagged with its server's name
and a digest of its session key (``hashing.queue_session_digest``), so the
barrier's timeout can name where each of its own servers stood.

The manager is the one the gateway's broker publishes
(``mcp_gateway.live_manager``), which exists on every gateway that runs a broker,
whatever else is configured. Every failure reads as None, which the barrier takes
as "no movement".
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.hashing import queue_session_digest
from kiro_crew.mcp_gateway.live_manager import live_manager

if TYPE_CHECKING:
    from kiro_crew.acp.mcp_session_report import KasMcpReadiness
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger, which the barrier this serves logs under.
logger = logging.getLogger("kiro_crew.acp.session_handle")

#: Gate reads still running, held so the loop cannot collect one mid-flight; each
#: removes itself when it finishes, which it does within its own bound.
_GATE_READS: set[asyncio.Task[GateRead | None]] = set()  # process-cache-ok: self-emptying


@dataclass(frozen=True)
class GateWaiter:
    """One entry of the gate's ``waiting`` list."""

    position: int
    waited_secs: float
    server: str
    session: str


@dataclass(frozen=True)
class GateRead:
    """What one read of the daemon's spawn gate saw.

    ``waiting`` is the front of the queue in serve order; empty from a daemon
    that does not list it, and without any entry the reader could not parse.
    """

    granted: int
    queued: int
    waiting: tuple[GateWaiter, ...] = ()

    def places(self, session_key: str, servers: tuple[str, ...]) -> dict[str, GateWaiter]:
        """Where each of *servers* queued for *session_key* stood, by server name.

        A server not in the list (it holds a permit, it is past the list's cap,
        or its stub registered no session) is absent. A server queued more than
        once (one server started with several env variants) keeps its first place.
        """
        digest = queue_session_digest(session_key)
        if not digest:
            return {}
        wanted = set(servers)
        found: dict[str, GateWaiter] = {}
        for waiter in self.waiting:
            if waiter.session == digest and waiter.server in wanted:
                found.setdefault(waiter.server, waiter)
        return found


def through_gateway(handle: AcpSessionHandle, required: tuple[str, ...]) -> bool:
    """Whether a required server launches as a broker stub, so the daemon's spawn
    gate stands between it and its first ``initialize``. With the Runtime Fabric on,
    also one served on Crew's HTTP front, which opens it through the daemon's stub
    handler."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.http_session import served_on_front  # noqa: PLC0415

        token = getattr(handle, "stub_session_token", "") or ""
        if any(served_on_front(token, name) for name in required):
            return True
    launches = getattr(handle, "_mcp_launches", None)
    if not isinstance(launches, Mapping):
        return False
    return any(STUB_MODULE in argv for name in required for argv in launches.get(name, ()))


async def read_spawn_gate() -> GateRead | None:
    """What the daemon's spawn gate reports, or None.

    None, never raising, when no broker is running in this process, when the
    reply is empty, malformed or later than the manager's own ``stats`` bound,
    or on any error. A malformed ``waiting`` list costs only its own entries:
    the counts are what the barrier's extension decides on.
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
        return GateRead(granted, queued, _waiters(gate.get("waiting")))
    except Exception:
        logger.debug("MCP gateway spawn gate unreadable for the readiness barrier", exc_info=True)
        return None


def _waiters(raw: Any) -> tuple[GateWaiter, ...]:
    """The well-formed entries of a ``waiting`` list, in its order."""
    if not isinstance(raw, list):
        return ()
    out = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        position, waited = entry.get("position"), entry.get("waited_secs")
        server, session = entry.get("server"), entry.get("session")
        if (
            type(position) is not int
            or position < 1
            or isinstance(waited, bool)
            or not isinstance(waited, (int, float))
            or not isinstance(server, str)
            or not isinstance(session, str)
        ):
            continue
        out.append(GateWaiter(position, float(waited), server, session))
    return tuple(out)


def waiting_detail(
    readiness: KasMcpReadiness, places: Mapping[str, GateWaiter], queued: int
) -> str:
    """:attr:`KasMcpReadiness.pending`, naming each server *places* found in the gate.

    Only a server the host reports as ``connecting`` is renamed: that is the state
    a server queued at the gate is in. Every other server keeps its own words.
    """
    return ", ".join(
        f"{name}: "
        + (
            f"waiting for a spawn permit (position {places[name].position} of "
            f"{queued}, {places[name].waited_secs:.0f}s)"
            if name in places and readiness.states.get(name) == "connecting"
            else readiness.pending_state(name)
        )
        for name in readiness.pending_names
    )


async def _baseline() -> GateRead | None:
    """The first read, tried once more when it answers nothing.

    A busy gate is when the first read is most likely to miss the ``stats``
    bound, and a wait with no baseline can never see movement: the one deadline
    read has nothing to compare with, and without an extension no later deadline
    comes. The second try runs at once, still in the background, long before the
    first deadline.
    """
    first = await read_spawn_gate()
    return first if first is not None else await read_spawn_gate()


def start_baseline() -> asyncio.Task[GateRead | None]:
    """Start the baseline read in the background and return its task."""
    task = asyncio.ensure_future(_baseline())
    _GATE_READS.add(task)
    task.add_done_callback(_GATE_READS.discard)
    return task
