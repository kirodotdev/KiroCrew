"""The deadline of the wait for a session's required MCP servers, which moves with a queue.

``session_handle_mcp.wait_mcp_ready`` holds one while it waits.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kiro_crew.acp import mcp_spawn_gate_read as gate_read
from kiro_crew.acp.mcp_connect_progress import McpConnectProgress
from kiro_crew.acp.mcp_session_report import KasMcpReadiness

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger, as every owner of its code logs.
logger = logging.getLogger("kiro_crew.acp.session_handle")

#: How far past its budget the managed-readiness barrier may wait while the
#: host's MCP connect queue keeps moving (:class:`_QueueWait`). Four times the
#: engine's default per-server connect timeout (60 s): enough for every connect
#: slot to turn over four times behind slow agent servers. Bounded so the
#: subagent startup watchdog (``subagent_parts.manager._startup_deadline``)
#: still outlives a start that spends its whole session/new budget plus this
#: wait, at the default and at the 900 s maximum budget alike.
QUEUE_EXTENSION_SECS = 240.0


@dataclass
class _QueueWait:
    """The barrier's deadline, which moves while a start queue ahead of it moves.

    KAS connects a process's MCP servers a few at a time and reports a queued
    server as ``connecting`` (see :mod:`kiro_crew.acp.mcp_connect_progress`), so
    a required server can sit in the queue past the plain budget while the
    servers ahead of it settle. At the deadline, :meth:`extend` grants one more
    *timeout* window when every pending server is ``connecting`` and the
    runtime's :attr:`McpConnectProgress.epoch` moved since the last grant, never
    past ``start + timeout + QUEUE_EXTENSION_SECS``. Without a runtime that
    tracks progress, nothing is ever extended.

    A required server that launches as a broker stub can also wait in the MCP
    gateway daemon's spawn gate, behind starts of other host processes that this
    runtime never sees settle. For such a session the gate's counts are read at
    :meth:`begin`, off the barrier's path and tried twice
    (:mod:`kiro_crew.acp.mcp_spawn_gate_read`), and once at each deadline where the
    epoch did not move: a ``granted`` count that rose since the last read, with
    starts still queued, extends the wait the same way under the same ceiling.
    A read that fails or answers nothing is no movement. Each read that answers
    also keeps where this session's pending servers stood in the gate's queue, for
    the timeout message.
    """

    progress: McpConnectProgress | None
    start: float
    timeout: float
    deadline: float
    ceiling: float
    epoch: int
    extended: bool = False
    #: The baseline gate read started at :meth:`begin`; None when no required
    #: server goes through the daemon.
    gate_baseline: asyncio.Task[gate_read.GateRead | None] | None = None
    #: ``granted`` at the last successful gate read.
    gate_granted: int | None = None
    #: ``queued`` at the last successful gate read, for the timeout message.
    gate_waiting: int = 0
    #: The session key and required servers the gate's ``waiting`` list is
    #: searched for.
    session_key: str = ""
    required: tuple[str, ...] = ()
    #: Where the last gate read placed each of this session's required servers,
    #: for the timeout message; cleared with ``gate_waiting``.
    gate_places: dict[str, gate_read.GateWaiter] = field(default_factory=dict)

    @classmethod
    def begin(
        cls,
        handle: AcpSessionHandle,
        start: float,
        timeout: float,
        required: tuple[str, ...] = (),
    ) -> _QueueWait:
        runtime = getattr(handle, "_runtime", None)
        progress = getattr(runtime, "mcp_connect_progress", None)
        if not isinstance(progress, McpConnectProgress):
            progress = None
        baseline = None
        if progress is not None and gate_read.through_gateway(handle, required):
            baseline = gate_read.start_baseline()
        return cls(
            progress=progress,
            start=start,
            timeout=timeout,
            deadline=start + timeout,
            ceiling=start + timeout + QUEUE_EXTENSION_SECS,
            epoch=progress.epoch if progress is not None else 0,
            gate_baseline=baseline,
            session_key=getattr(handle, "_session_key", "") or "",
            required=required,
        )

    @property
    def waited(self) -> float:
        """Seconds the barrier allowed, for the timeout message."""
        return self.timeout if not self.extended else float(round(self.deadline - self.start))

    async def _gate_moved(self) -> bool:
        """Whether the spawn gate granted a start since the last read and still has waiters."""
        if self.gate_baseline is None:
            return False
        if self.gate_granted is None:
            first = await self.gate_baseline
            if first is None:
                return False
            self._saw(first)
        previous = self.gate_granted
        read = await gate_read.read_spawn_gate()
        if read is None:
            # The timeout message names the gate's queue only from a read that saw it.
            self.gate_waiting = 0
            self.gate_places = {}
            return False
        self._saw(read)
        # A daemon restart starts its count over; only a rise is a grant.
        return previous is not None and read.granted > previous and read.queued > 0

    def _saw(self, read: gate_read.GateRead) -> None:
        """Keep what *read* says, for the next comparison and the timeout message."""
        self.gate_granted, self.gate_waiting = read.granted, read.queued
        self.gate_places = read.places(self.session_key, self.required)

    async def extend(self, readiness: KasMcpReadiness, now: float, session_id: str | None) -> bool:
        """Move the deadline if a queue moved; False when the start should fail."""
        if self.progress is None or not readiness.all_pending_connecting or now >= self.ceiling:
            return False
        if self.progress.epoch != self.epoch:
            self.epoch = self.progress.epoch
            queue = "the host's MCP connect queue"
        elif await self._gate_moved():
            queue = "the MCP gateway's spawn gate"
        else:
            return False
        self.deadline = min(now + self.timeout, self.ceiling)
        self.extended = True
        logger.info(
            "KAS managed MCP readiness on %s: %s still queued while %s moves; "
            "waiting until +%.0fs",
            session_id,
            ", ".join(readiness.pending_names),
            queue,
            self.deadline - self.start,
        )
        return True
