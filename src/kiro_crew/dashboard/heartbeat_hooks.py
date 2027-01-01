"""What runs once a Heartbeat's wake gate has passed (:mod:`.heartbeat_gate`).

:func:`goal_reminder.fire` awaits :func:`after_gate` once per Heartbeat fire that found
something changed, before it builds the wake's prompt. It is the Bot recommendations'
call point; today it does nothing. A raise is logged and ignored by the caller, so a
fault here never stops the wake, and what it does must not go into the wake's prompt
text. It is awaited, so keep it short or start a task and return.
"""

from __future__ import annotations

from typing import Any


async def after_gate(
    state: Any,
    *,
    slug: str,
    member: str,
    slot_key: str,
    rec: dict[str, Any],
    changes: tuple[str, ...],
) -> None:
    """Called when Bot *member*'s (*slug*) Heartbeat gate passed. Does nothing.

    *slot_key* is the Bot's thread, *rec* its goal record as the gate read it, and
    *changes* the names of the parts that changed (``heartbeat_gate.PARTS``, or
    ``heartbeat_gate.FIRST`` when nothing was stored to compare with).
    """
    return None
