"""Who may save the new-chat approval mode alone (``PUT /api/dashboard/config``).

The machine owner, and a Shared Crew teammate from a session they still have access
to: the request names that session (``slot``, Settings' ``?session=``), the gateway
checks it is one (``deny_override.teammate_in_session``), and the teammate is still
admitted (``turn_sender.still_admitted``). Their save is audited under their own name.
Anyone else, a teammate with no session or one whose access was revoked included, is
refused by the handler.
"""

from __future__ import annotations

from typing import Any

__all__ = ["audit_teammate_default", "teammate_default_writer"]


def teammate_default_writer(request: Any, body: dict) -> str:
    """The teammate saving the new-chat default from a session, or ``""``. Never raises."""
    try:
        from kiro_crew.dashboard.deny_override import teammate_in_session
        from kiro_crew.shared_crew.turn_sender import sender_of, still_admitted

        senders = sender_of(request)
        if not senders or not still_admitted(senders):
            return ""
        raw = body.get("slot")
        state = request.app.get("state")
        slot = state._slots.get(raw) if isinstance(raw, str) and raw and state else None
        return str(request.get("user") or senders[0]) if teammate_in_session(request, slot) else ""
    except Exception:  # noqa: BLE001 -- unreadable is no teammate's save
        return ""


def audit_teammate_default(writer: str, stored: str, body: dict) -> None:
    """Record a teammate's save of the new-chat default under their own name. Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"dashboard:default_approval_mode:{writer}",
            operation=f"default_approval_mode:{stored}",
            outcome="enabled",
            resources=str(body.get("slot") or ""),
        )
    except Exception:  # noqa: BLE001 -- the save stands; the audit failure is logged
        import logging

        logging.getLogger(__name__).warning("SEL audit failed for a teammate's default save")
