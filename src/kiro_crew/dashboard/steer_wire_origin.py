"""Which ``origin`` a client's ``steer`` is told for one pending steer.

Moved out of :mod:`kiro_crew.dashboard.chat_delivery`, which re-exports it, so that
module stays under the file line cap.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.dashboard.chat_utils_injected_rows import WIRE_AUTOMATION_META_KEY


def steer_origin_kwargs(slot: Any, message: str) -> dict[str, str]:
    """The keywords that tell a client's ``steer`` who wrote *message*.

    ``origin`` is automation while the slot holds *message* as an automation steer
    (a work-ledger wake, or a steer marked :data:`WIRE_AUTOMATION_META_KEY`, a
    script cron's), so the agent is not told the user wrote it. A user's or a
    peer's steer passes nothing, so its call is the one every client always took.
    """
    held = (getattr(slot, "_steer_attachment_meta", {}) or {}).get(message) or {}
    if message in getattr(slot, "_steer_automation", {}) or held.get(WIRE_AUTOMATION_META_KEY):
        return {"origin": STEER_ORIGIN_AUTOMATION}
    return {}


def person_pending_steers(slot: Any) -> list[str]:
    """*slot*'s pending steers that may be a person stepping in.

    A script cron's steer (marked :data:`WIRE_AUTOMATION_META_KEY`) is left out: like
    the cron card it would have been without ``steer``, it is not user input, so it
    neither aborts a promise-only recovery nor revokes a replay. Nor does a steered
    resource wake (a server's, not a person's).
    """
    from kiro_crew.dashboard.session_deliver import RESOURCE_STEER_IDENTITY

    held = getattr(slot, "_steer_attachment_meta", {}) or {}
    automation = getattr(slot, "_steer_automation", {}) or {}
    return [
        message
        for message in getattr(slot, "_pending_steers", None) or []
        if not (
            isinstance(message, str) and RESOURCE_STEER_IDENTITY in (automation.get(message) or {})
        )
        # A pending entry that is not text (a held record) is never a cron's steer.
        if not (
            isinstance(message, str) and (held.get(message) or {}).get(WIRE_AUTOMATION_META_KEY)
        )
    ]
