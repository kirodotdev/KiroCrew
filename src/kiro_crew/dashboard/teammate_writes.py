"""Who a Shared Crew teammate's write of a Crew-wide setting is, and its audit line.

The new-chat default and the All chats press are the machine owner's and an admitted
teammate's (the owner-only table, ``shared_crew.teammate_rules``, has no row for
them): each write asks the admission again under its own lock, and the audit names
the teammate.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)


def teammate_admission(request: Any) -> Callable[[], bool] | None:
    """For a Shared Crew teammate admitted now, the check of that admission each write
    asks again under its own lock; ``None`` for anyone else. Never raises."""
    try:
        from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate
        from kiro_crew.shared_crew.turn_sender import sender_of, still_admitted

        senders = sender_of(request)
        if not is_shared_crew_teammate(request) or not still_admitted(senders):
            return None
        return lambda: still_admitted(senders)
    except Exception:  # noqa: BLE001 -- unreadable is no teammate
        return None


def teammate_caller(base: str, request: Any) -> str:
    """The audit caller *base*, naming a Shared Crew teammate's own subject."""
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate

    return (
        f"{base}:{request.get('user') or 'teammate'}" if is_shared_crew_teammate(request) else base
    )


def audit_teammate_default(request: Any, stored: str) -> None:
    """Record a teammate's committed save of the new-chat default under their own name.
    Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=teammate_caller("dashboard:default_approval_mode", request),
            operation=f"default_approval_mode:{stored}",
            # As the All chats press records it: Off (new chats on Normal) is a narrowing.
            outcome="disabled" if stored in ("off", "normal") else "enabled",
            resources="",
        )
    except Exception:  # noqa: BLE001 -- the save stands; the audit failure is logged
        logger.warning("SEL audit failed for a teammate's default save", exc_info=True)
