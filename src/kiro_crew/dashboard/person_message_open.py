"""Whether a session still holds a message the person typed into it and nobody finished.

A conductor closes a worker as soon as it accepts the worker's task. A close cancels the
running turn and drops the queue, so a message the person typed into the worker just
before that would be lost with no word to anyone (``session_control.close_target``).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard.chat_delivery import queue_entry_is_user_origin


def person_message_waiting(slot: Any) -> bool:
    """Whether a message the person typed waits in *slot*'s queue, or is a steer the
    running turn has not taken in yet."""
    return any(queue_entry_is_user_origin(entry) for entry in slot._queue) or any(
        slot._steer_user_origin.get(steer) for steer in slot._pending_steers
    )


def person_message_running(slot: Any) -> bool:
    """Whether *slot*'s running turn answers the person, or took a message of theirs in."""
    return bool(slot.turn_running and slot._turn_person_asked)
