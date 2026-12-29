"""An app or automation send that asks to wait while a person drafts in the session.

``POST /api/chat`` with ``"hold_for_draft": true`` is answered ``409
owner_drafting`` with ``retry_after`` (seconds, also the ``Retry-After`` header)
while a person has an open draft in that session's composer, and goes through
as usual otherwise. Nothing is accepted or queued by the refusal. A send without
the field, and every send a person makes, is never held.

The draft signal is the presence channel's content-free open/empty flag
(:meth:`~kiro_crew.shared_crew.presence.PresenceRegistry.draft_open_seconds`);
``GET /api/chat/slots`` shows it per session as ``owner_drafting``.
"""

from __future__ import annotations

import math
from typing import Any

from aiohttp import web

#: The request field an app send sets to be held while a draft is open.
HOLD_FIELD = "hold_for_draft"
#: The refusal code of a held send.
CODE_OWNER_DRAFTING = "owner_drafting"
#: The longest retry hint, so a caller re-checks soon after the person sends.
MAX_RETRY_AFTER_SECONDS = 5


def draft_open_seconds(state: Any, session_key: str) -> float:
    """Seconds until the session's newest open draft lapses unrenewed, or 0 for none."""
    registry = getattr(state, "_shared_crew_presence", None)
    if registry is None or not session_key:
        return 0.0
    slots = getattr(state, "_slots", None)
    if isinstance(slots, dict) and session_key not in slots:
        return 0.0
    return float(registry.draft_open_seconds(session_key))


def owner_drafting(state: Any, session_key: str) -> bool:
    """Whether a person has an open draft in *session_key*'s composer."""
    return draft_open_seconds(state, session_key) > 0


def retry_after_seconds(open_for: float) -> int:
    """The retry hint for a draft that lapses in *open_for* seconds: 1..max."""
    return max(1, min(MAX_RETRY_AFTER_SECONDS, math.ceil(open_for)))


def field_error(body: dict) -> web.Response | None:
    """The 400 for a :data:`HOLD_FIELD` that is present and not a boolean, else None."""
    if HOLD_FIELD not in body or isinstance(body[HOLD_FIELD], bool):
        return None
    return web.json_response(
        {"error": f"{HOLD_FIELD} must be a boolean", "code": "invalid_hold_for_draft"},
        status=400,
    )


def hold_answer(state: Any, session_key: str, body: dict, person_send: bool) -> web.Response | None:
    """The 409 for a send that must wait for a draft, or None to send it.

    Only a send that set :data:`HOLD_FIELD` to ``true`` and is not a person's
    is held; :func:`field_error` has already refused any other value.
    """
    if body.get(HOLD_FIELD) is not True or person_send:
        return None
    open_for = draft_open_seconds(state, session_key)
    if open_for <= 0:
        return None
    retry = retry_after_seconds(open_for)
    return web.json_response(
        {
            "error": "a person is drafting in this session",
            "code": CODE_OWNER_DRAFTING,
            "session_key": session_key,
            "retry_after": retry,
        },
        status=409,
        headers={"Retry-After": str(retry)},
    )


__all__ = [
    "CODE_OWNER_DRAFTING",
    "HOLD_FIELD",
    "MAX_RETRY_AFTER_SECONDS",
    "draft_open_seconds",
    "field_error",
    "hold_answer",
    "owner_drafting",
    "retry_after_seconds",
]
