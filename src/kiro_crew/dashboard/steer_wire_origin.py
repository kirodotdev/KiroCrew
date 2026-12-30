"""Which ``origin`` a client's ``steer`` is told for one pending steer.

Moved out of :mod:`kiro_crew.dashboard.chat_delivery`, which re-exports it, so that
module stays under the file line cap.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.dashboard.chat_utils_injected_rows import WIRE_AUTOMATION_META_KEY


def _is_automation_steer(slot: Any, message: str) -> bool:
    """Whether *slot* holds *message* as an automation steer, not as anyone's words.

    A work-ledger wake and a resource wake are held in ``_steer_automation``; a script
    cron's steer carries :data:`WIRE_AUTOMATION_META_KEY`.
    """
    held = (getattr(slot, "_steer_attachment_meta", {}) or {}).get(message) or {}
    return message in (getattr(slot, "_steer_automation", {}) or {}) or bool(
        held.get(WIRE_AUTOMATION_META_KEY)
    )


def steer_origin_kwargs(slot: Any, message: str) -> dict[str, str]:
    """The keywords that tell a client's ``steer`` who wrote *message*.

    ``origin`` is automation while the slot holds *message* as an automation steer,
    so the agent is not told the user wrote it. A user's or a peer's steer passes
    nothing, so its call is the one every client always took.
    """
    return {"origin": STEER_ORIGIN_AUTOMATION} if _is_automation_steer(slot, message) else {}


def person_pending_steers(slot: Any) -> list[str]:
    """*slot*'s pending steers that may be a person stepping in.

    An automation steer is left out: a script cron's, a resource wake or a work-ledger
    wake is not user input, so it neither aborts a recovery, a promise-only one or the
    continue of a cut turn, nor revokes a replay.
    """
    return [
        message
        for message in getattr(slot, "_pending_steers", None) or []
        # A pending entry that is not text (a held record) is never an automation steer.
        if not (isinstance(message, str) and _is_automation_steer(slot, message))
    ]
