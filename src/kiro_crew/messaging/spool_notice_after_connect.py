"""Run the inbound-spool notice pass again once a channel's connection is up.

The boot pass (``channel_boot``) runs right after the channels start, but a
channel whose start only BEGINS connecting (WhatsApp, WeCom) cannot send yet,
so every notice it owes fails and is kept for a next start that repeats the
same order. :class:`NoticeAfterConnect` gives such a channel one more pass on
its first connection after the transports started, and keeps owing it until a
pass has run with the connection up the whole time: a drop while the pass runs
may have failed its sends, so the next connection runs it again. Once one such
pass has finished, a reconnect runs nothing, so a sender is not noticed again
on every reconnect, unless another pass (the update resume's, or one another
channel's connection scheduled) ran or was running while the connection was
down: its sends on this channel may have failed, so that reconnect owes the
pass again.

No pass is scheduled while the channels are still starting (the boot pass runs
after it), while the gateway is stopping (``_shutdown`` has already cancelled
the pass, and turn admission closes only later in the drain), or while turn
admission is closed for an update pause (the update resume runs its own pass on
reopening). Every method runs on the gateway's loop, where the pass is
scheduled; a channel whose client reports from another thread hops first.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from kiro_crew import shutdown_event


class _NoticeHost(Protocol):
    """The orchestrator members the pass bookkeeping reads.

    Typed here so this layer imports no channel package for the orchestrator.
    """

    _channel_transports_started: bool
    _inbound_replay_task: "asyncio.Task[None] | None"
    sessions: Any

    def _schedule_inbound_replay(self) -> None: ...


class NoticeAfterConnect:
    """One channel client's owed post-connect notice pass."""

    def __init__(self, orch: _NoticeHost) -> None:
        self._orch = orch
        self._connected = False
        self._pass: asyncio.Task[None] | None = None
        self._dropped_during_pass = False
        self._done = False
        # The orchestrator's pass when the connection last dropped with the debt
        # paid, if that pass had ended; a running one is not kept, since its
        # sends may fail from the drop on.
        self._ended_at_drop: asyncio.Task[None] | None = None

    def connected(self) -> None:
        was_down = not self._connected
        self._connected = True
        if self._done and was_down and self._orch._inbound_replay_task is not self._ended_at_drop:
            self._done = False  # a pass ran, or was running, while this was down
        if self._done or self._pass is not None or not self._may_notice():
            return
        self._dropped_during_pass = False
        self._orch._schedule_inbound_replay()
        task = self._orch._inbound_replay_task
        if task is None:
            return
        self._pass = task
        task.add_done_callback(self._settled)

    def disconnected(self) -> None:
        if self._connected and self._done:
            # Read on the drop itself, not on each failed retry after it, so a
            # pass that ends between two retries still reads as one it missed.
            # shortcut: a pass that ended before the client reported the drop
            # reads as one this connection saw, though a dead connection may
            # have failed its sends; owing the entries a pass kept for this
            # channel would close that.
            task = self._orch._inbound_replay_task
            self._ended_at_drop = task if task is not None and task.done() else None
        self._connected = False
        if self._pass is not None:
            self._dropped_during_pass = True

    def _settled(self, _task: "asyncio.Task[None]") -> None:
        self._pass = None
        if not self._dropped_during_pass:
            self._done = True
        elif self._connected:
            # The connection dropped and came back while the pass ran; that
            # reconnect found the pass in flight, so it is run again here.
            self.connected()

    def _may_notice(self) -> bool:
        orch = self._orch
        return (
            orch._channel_transports_started
            and not shutdown_event.is_set()
            and getattr(orch.sessions, "admission_closed", False) is not True
        )
