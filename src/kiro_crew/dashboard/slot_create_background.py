"""A slot create that asks to open in the background (``background: true``): its audit rows.

Only an attested cron job may ask, and only for a slot it mints, as with ``muted``
(``slot_create_mute``); a background slot is muted too and shares that birth write.
Each decision is recorded as ``chat.slot_create_background``. The allowed row names
the job and the slot key, which is how a person finds a background session to
debug it (``background_slots``).
"""

from __future__ import annotations

import logging

from aiohttp import web

from kiro_crew.dashboard.token_auth import request_origin
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

OPERATION = "chat.slot_create_background"
_ONLY_CRON = "only a cron job can open a session in the background"


def _log(
    request: web.Request, resource: str, outcome: str, error: str = "", caller: str = ""
) -> None:
    source, origin_caller = request_origin(request, what="background slot create", log=logger)
    sel().log_api_access(
        caller=caller or origin_caller,
        operation=OPERATION,
        outcome=outcome,
        source=source,
        resources=resource,
        error=error,
    )


def invalid_background() -> web.Response:
    """The 400 for a ``background`` that is not a boolean."""
    return web.json_response(
        {"error": "background must be a boolean", "code": "invalid_background"}, status=400
    )


def background_create_refusal(request: web.Request, name: str) -> web.Response:
    """The 403 for a caller that is not an attested cron job, audited as a denial."""
    _log(request, name, "denied", _ONLY_CRON)
    return web.json_response({"error": _ONLY_CRON, "code": "background_not_allowed"}, status=403)


def background_create_recorded(request: web.Request, key: str, cron_creator: str) -> None:
    """Audit a cron's background create, as that job, once its birth line has committed."""
    _log(request, key, "allowed", caller=cron_creator)


def background_create_unpersisted(
    request: web.Request, key: str, cron_creator: str
) -> web.Response:
    """The 503 for a background create whose birth line did not commit, audited as that job."""
    _log(request, key, "error", "the new session's birth line did not commit", cron_creator)
    return web.json_response(
        {"error": "Could not save the new session. Try again.", "code": "background_unpersisted"},
        status=503,
    )
