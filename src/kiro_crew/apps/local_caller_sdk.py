"""``ctx.is_local_internal_caller``: the token middleware's own internal-caller verdict.

Some app routes are for a local Kiro Crew process, never a person: the routes an
agent's tools reach through the gateway's MCP servers, which hold the gateway's
internal secret. The token middleware admits such a caller on a strict internal path
(loopback or the dashboard's unix socket, plus a valid ``X-Internal-Secret`` or an
agent-socket capability) and records the grant as ``request["internal_auth"] = True``.
Being on that path proves nothing by itself: with the header absent the middleware
falls through to cookie auth, and a ``local_only=False`` deployment reads every strict
path as mixed, so a dashboard session or an app token can arrive at the same handler.
A route that starts a process or deletes data therefore asks again, at the handler.

This is that question, with the middleware's own two halves in its order: the
transport is local (the dashboard's unix socket, whose ``request.remote`` is empty, or
a loopback peer), and the middleware itself verified the caller (``internal_auth`` is
the literal ``True``). Both are read from what the gateway recorded on the request, so
neither is a header the caller sets: ``X-Internal-Secret`` is never read here, and a
claim the middleware did not write is no claim. Only an in-process route's handler
holds that request; a spawned backend sees the reverse proxy's request instead, so the
backend SDK has no such name.

Every refusal writes one Security Event Log denial as operation
``<app>.local_internal_caller``, the app half taken from the caller's context, naming
the path and why: the row a route's own refusal would otherwise have to write. A
request that cannot be read is refused too. Seam level 31.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The ``error`` of the denial for a request whose transport is not local.
NOT_LOCAL = "non-local caller"
#: The ``error`` of the denial for a local request the middleware did not verify.
NOT_VERIFIED = "internal secret required"
#: The ``error`` of the denial for a request this could not read.
UNREADABLE = "request unreadable"


def _audit_denial(operation: str, path: str, error: str) -> None:
    """One denial row; best effort, so the refusal stands without it."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="anonymous",
            operation=operation,
            outcome="denied",
            source="app_sdk",
            resources=path,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the refusal must survive audit unavailability
        logger.debug("local internal caller denial audit failed", exc_info=True)


def is_local_internal_caller(app_name: str, request: Any) -> bool:
    """Whether the gateway verified *request* as a local Kiro Crew process, for *app_name*.

    Reached only through ``AppContext.is_local_internal_caller``, which passes its own
    name, so the denial rows name the calling app.
    """
    operation = f"{app_name}.local_internal_caller"
    path = ""
    try:
        path = str(getattr(request, "path", "") or "")
        from kiro_crew.dashboard.origin import is_loopback, request_is_unix_socket

        local = request_is_unix_socket(request) or is_loopback(request.remote or "")
        verified = request.get("internal_auth") is True
    except Exception:  # noqa: BLE001 - an unreadable request is no verified caller
        logger.debug("local internal caller check could not read the request", exc_info=True)
        _audit_denial(operation, path, UNREADABLE)
        return False
    if not local:
        _audit_denial(operation, path, NOT_LOCAL)
        return False
    if not verified:
        _audit_denial(operation, path, NOT_VERIFIED)
        return False
    return True
