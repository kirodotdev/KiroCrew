"""``when_busy`` of ``POST /v1/crew/chats/{chat_id}/messages``: what the message does while
a turn runs.

``steer``, the default, sends it as the dashboard's composer does by default. ``queue``
makes it wait: it never joins the running turn, never stops it, and leaves what that turn
waits on to the owner. It cannot wait for a scheduled job's run (:func:`cannot_wait`),
which the send asks once, right before it starts.
A leaf module: the body's other fields are parsed where they are used.
"""

from __future__ import annotations

from typing import Any, Final

FIELD: Final = "when_busy"
STEER: Final = "steer"
QUEUE: Final = "queue"
CHOICES: Final = (STEER, QUEUE)


def cannot_wait(slot: Any, when_busy: str) -> bool:
    """Whether a message that asks to wait would find no queue to wait in: a scheduled job
    holds *slot*'s session and the chat has no turn of its own. Nothing empties the chat's
    queue after such a run, and a send would start a turn instead."""
    return when_busy == QUEUE and slot.linked_turn_running and not slot.running


def delivery_fields(slot: Any, when_busy: str) -> dict[str, bool]:
    """The fields of ``POST /api/chat`` that say how a message reaches *slot*."""
    from kiro_crew.members import DM_SLOT_MODE

    if when_busy == QUEUE:
        # With neither field that path queues a message while a turn runs, a Bot's own chat
        # included, and starts a turn on it when none does. It decides, so a turn that
        # starts or ends during the send changes nothing here.
        return {}
    if slot.mode == DM_SLOT_MODE:
        # ``responsive`` alone leaves an approval the turn waits on to the owner.
        return {"responsive": True}
    return {"steer": bool(slot.turn_running)}
