"""A slot create that asks to open muted (``muted: true``): its birth write and audit rows.

Only an attested cron job may ask, and only for a slot it mints; the person mutes
every other tab from its own menu (``PATCH /api/chat/slots/{slot}/muted``). Each
decision is recorded as ``chat.slot_create_muted``, as that PATCH records
``chat.slot_muted``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.token_auth import request_origin
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

OPERATION = "chat.slot_create_muted"


def _log(
    request: web.Request, resource: str, outcome: str, error: str = "", caller: str = ""
) -> None:
    source, origin_caller = request_origin(request, what="muted slot create", log=logger)
    sel().log_api_access(
        caller=caller or origin_caller,
        operation=OPERATION,
        outcome=outcome,
        source=source,
        resources=resource,
        error=error,
    )


async def write_birth_line_unlisted(
    state: Any, slot: Any, persist: Callable[[Any, Any], Awaitable[bool]]
) -> bool:
    """Write *slot*'s birth line while the slot is out of ``state._slots``.

    No lookup can reach the newborn before its line commits. Its construction mark,
    which the caller holds, keeps the name reserved meanwhile, so a create of the
    same name is refused rather than minted. The slot is registered again before
    this returns, with no await in between, so the caller keeps it or retracts it.
    """
    state._slots.pop(slot.key, None)
    try:
        return bool(await persist(state, slot))
    finally:
        state._slots[slot.key] = slot


def muted_create_refusal(request: web.Request, name: str) -> web.Response:
    """The 403 for a caller that is not an attested cron job, audited as a denial."""
    _log(request, name, "denied", "only a cron job can open a session muted")
    return web.json_response(
        {"error": "only a cron job can open a session muted", "code": "muted_not_allowed"},
        status=403,
    )


def muted_create_recorded(request: web.Request, key: str, cron_creator: str) -> None:
    """Audit a cron's muted create, as that job, once its birth line has committed."""
    _log(request, key, "allowed", caller=cron_creator)


def muted_create_unpersisted(request: web.Request, key: str, cron_creator: str) -> web.Response:
    """The 503 for a muted create whose birth line did not commit, audited as that job."""
    _log(request, key, "error", "the new session's birth line did not commit", cron_creator)
    return web.json_response(
        {"error": "Could not save the new session. Try again.", "code": "muted_unpersisted"},
        status=503,
    )
