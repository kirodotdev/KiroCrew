"""The slot lookup and app-isolation check the /side route handlers run.

``dashboard/handlers/side.py`` stays the import path: it binds both names from here,
and every /side handler calls ``_check_slot_ownership`` before it reads or changes
the sidecar. ``_resolve_side_queue_slot`` is the shared entry of the two side-queue
mutation endpoints. Neither logs nor reads a module-level name a test patches.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.dashboard.slot_ownership import deny_app_slot_access, slot_not_found
from kiro_crew.dashboard.state import DashboardState


def _check_slot_ownership(
    request: web.Request,
    slot,
    operation: str,
) -> web.Response | None:
    """The uniform app-isolation 404 if the request app can't access ``slot``, else None.

    App Kit §5.2: dashboard users (empty ``request_app``) can access everything.
    The auth gate is upstream in ``token_auth_middleware`` and the per-slot
    checkpoint (``slot_ownership_middleware``) has already made this decision for
    every /side route; this re-applies the same shared decision at the handler.
    """
    return deny_app_slot_access(request.get("app", ""), slot, slot.key, operation)


def _resolve_side_queue_slot(
    request: web.Request, operation: str
) -> tuple[Any, web.Response | None]:
    """Shared lookup for the side-queue mutation endpoints.

    Returns ``(slot, None)`` on success or ``(None, response)`` to send.
    """
    state: DashboardState = request.app["state"]
    slot = state._slots.get(request.match_info["slot"])
    if not slot:
        return None, slot_not_found()
    own = _check_slot_ownership(request, slot, operation)
    if own is not None:
        return None, own
    if slot._side is None or not slot._side.open:
        return None, web.json_response(
            {"error": "side conversation is not open", "code": "side_not_open"},
            status=409,
        )
    return slot, None
