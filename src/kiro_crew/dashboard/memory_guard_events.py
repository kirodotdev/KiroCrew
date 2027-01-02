"""Wire the host memory guard to the dashboard (rfc-host-memory-guard.md §4.4).

Two seams: the resource-pressure notifier's guard trigger schedules a guard pass on
the session manager, and each tree the guard handles posts one notice in the chat
that started it and, after a stop by a bound worker, one ``question`` report on that
worker's item, which wakes its conductor through the ordinary report wake; after a
stop, the session whose own runtime ran the tree also gets a note for its model. A chat
with no dashboard tab that lives on a channel gets the notice in its channel
conversation.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any

from kiro_crew import (
    session_memory_guard,
    session_memory_guard_hold,
    session_memory_guard_oom,
    session_pressure_recycle,
)
from kiro_crew.dashboard.chat_compaction_notice import deliver_channel_text
from kiro_crew.dashboard.state import _displaying_slot
from kiro_crew.messaging.link import is_channel_session_key
from kiro_crew.resource_status import POSTURE_CRITICAL, POSTURE_TIGHT

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.state")


def _publish_guard_inputs(sessions: Any, status: Any) -> None:
    """Keep the guard's lines, and while memory is tight or critical its inputs, for
    the loop watchdog's off-loop step (``session_memory_guard_hold``). On the loop."""
    lines = (float(status.pressure_gb), float(status.critical_gb))
    tight = status.decision_posture in (POSTURE_TIGHT, POSTURE_CRITICAL)
    inputs = session_memory_guard_hold.inputs_of(sessions) if tight and lines[1] > 0 else None
    session_memory_guard_hold.publish(inputs, lines=lines)


def running_turn_keys(state: Any) -> frozenset[str]:
    """The session key of every running dashboard turn, published or not yet."""
    from kiro_crew.dashboard.chat_handlers import _cancel_target

    return frozenset(_cancel_target(s) for s in list(state._slots.values()) if s.running)


def notice_tab(state: Any, key: str) -> Any:
    """The open tab a notice of Kiro Crew's own stop goes to for session *key*, or None.

    The tab showing the session, which the key folded does not name for a result tab. A
    channel chat is read on its channel unless its own tab is open.
    """
    if not is_channel_session_key(key):
        return _displaying_slot(state, key)
    from kiro_crew.dashboard.chat_utils import dashboard_slot_key

    slot_key = dashboard_slot_key(key)
    return state.get_slot(slot_key) if slot_key else None


def wire_memory_guard(self: DashboardState) -> None:
    """Connect the notifier's guard trigger and the guard's notice seam."""
    sessions = self.sessions
    notifier = getattr(self, "resource_pressure_notifier", None)
    if notifier is not None:
        notifier.memory_guard = lambda status, psi, trigger: session_memory_guard.request(
            sessions, status, psi, trigger
        )
        notifier.kernel_oom = lambda kills, unnamed: session_memory_guard_oom.request(
            sessions, kills, unnamed
        )
        guard_state = getattr(sessions, "_memory_guard", None)
        if guard_state is not None:
            guard_state.fall_continues = notifier.fall_continues
        notifier.guard_inputs = lambda status: _publish_guard_inputs(sessions, status)
        notifier.pressure_recycle = lambda status, armed, stall, guard: (
            session_pressure_recycle.observe(
                sessions, status, armed=armed, stall=stall, guard=guard
            )
        )
    recycle = getattr(sessions, "_pressure_recycle", None)
    if recycle is not None:
        recycle.turn_keys = lambda: running_turn_keys(self)

    tasks: set[asyncio.Task[Any]] = set()

    def _spawn(coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def _notify_channel(key: str, message: str) -> None:
        from kiro_crew.dashboard.background_thread_stop import thread_ready

        try:
            await deliver_channel_text(
                self,
                key,
                message,
                tool_name="chat.memory_guard_notice",
                ready=thread_ready(self, key),
            )
        except Exception:
            logger.exception("Failed to deliver memory-guard notice to channel chat %s", key)

    def _on_memory_guard_stop(
        key: str, message: str, summary: str | None, item_id: str | None = None
    ) -> None:
        from kiro_crew import session_ledger
        from kiro_crew.dashboard.chat_utils import dashboard_slot_key

        # The ledger is keyed by the session, the notice by the tab showing it.
        slot_key = dashboard_slot_key(key)
        slot = notice_tab(self, key)
        if slot is not None:
            try:
                # Same delivery as the leftover-memory notice: a turn may be
                # streaming, so finalize its text so far as a segment first.
                cut = getattr(slot, "_steer_segment_cut", None)
                if callable(cut):
                    cut(interrupted=False)
                    self.broadcast_ws("chat_segment", {"slot": slot.key})
                slot.append(
                    "assistant",
                    message,
                    "msg msg-a",
                    meta={"kind": "compaction", "notice": "memory_guard"},
                )
            except Exception:
                logger.exception("Failed to append memory-guard notice to slot %s", slot.key)
        elif is_channel_session_key(key):
            _spawn(_notify_channel(key, message))
        if summary is None:
            return
        from kiro_crew.dashboard.memory_guard_report import record_guard_report

        _spawn(
            record_guard_report(
                self, session_ledger.ledger_key(slot_key or key), summary, expect_item=item_id
            )
        )

    def _binding(key: str) -> str | None:
        """The item *key* is bound to now, or None. BLOCKING: one file read."""
        from kiro_crew import session_ledger
        from kiro_crew.dashboard.chat_utils import dashboard_slot_key
        from kiro_crew.dashboard.memory_guard_report import bound_item

        return bound_item(session_ledger.ledger_key(dashboard_slot_key(key) or key))

    def _chat(key: str) -> str:
        from kiro_crew.dashboard.background_stop_notices import chat_key  # it imports this module

        try:
            return chat_key(self, key)
        except Exception:  # noqa: BLE001 -- the guard's pass goes on, and its stop is logged
            logger.warning("Memory guard: no chat could be looked up for %s", key, exc_info=True)
            return ""

    def _tell_model(key: str, acp_id: str, notice: str) -> None:
        from kiro_crew.dashboard.background_stop_notices import tell_model_guard_stop

        provider = sessions.get_provider(key)
        # The session may have been reset during the pass: its new model never ran the tree.
        if getattr(getattr(provider, "client", None), "session_id", None) == acp_id:
            _spawn(tell_model_guard_stop(provider, acp_id, notice))

    sessions.on_memory_guard_stop = _on_memory_guard_stop
    sessions.memory_guard_binding = _binding
    sessions.memory_guard_chat = _chat
    sessions.memory_guard_tell_model = _tell_model
