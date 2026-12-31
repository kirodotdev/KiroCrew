"""The Owner routes of a Bot's goals: ``/v1/crew/owner/bots/{slug}/goals`` and its writes.

Each route wraps the dashboard's own Goals-tab route the way ``GET /v1/crew/owner/bots``
wraps ``GET /api/members``: it serves the SAME handler as its ``/api/members/{slug}/goals``
twin, under the same path parameters, so a success body is the twin's body byte for byte
(the goal record with its key results and their readings). ``member`` stays where the
twin reads it, in the query or the JSON body. The dashboard's Goals tab calls these
behind the ``crew_api_data`` feature preview.

The twins are bound by the binder the ``/api`` routes use (``mcp_routes._deferred``), so
the goal handlers still load on first use, not at gateway boot.

A write records what its twin's write records: the Global memory line of the change-card
hook (``change_card_catalog.OWNER_TWIN_ROUTE_ALIASES``) and the SEL entry the ``/api``
audit middleware writes (:func:`_audited`).

Who may call: the machine owner alone. :func:`owner_route` refuses an app credential
``403 owner_only``, and each route then asks :func:`_host_owner_refusal`, so a Shared
Crew teammate, whom ``/api`` lets read a person-made Bot's goals, is ``403 owner_only``
too. Both refusals come before the handler runs, so a refused write writes nothing.
"""

from __future__ import annotations

import functools

from aiohttp import web

from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route

#: The writes the dashboard's SEL middleware records on ``/api/*`` (``sel_audit_middleware``).
_AUDITED_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})


async def _audited(request: web.Request, handler: Handler) -> web.StreamResponse:
    """*handler*'s answer, with the SEL record its ``/api`` twin's write gets.

    ``sel_audit_middleware`` records a mutating request only under ``/api/``, so a
    twin's write records the same entry here: the same actor label, operation and
    outcome, for this route's path.
    """
    from kiro_crew.dashboard.origin import is_proxied_request, mark_audit_claimed
    from kiro_crew.dashboard.server import audit_actor
    from kiro_crew.sel import sel

    mark_audit_claimed(request)
    actor = audit_actor(request, "dashboard_user")
    operation = f"{request.method} {request.path}"
    try:
        response = await handler(request)
    except Exception as exc:
        sel().log_api_access(
            caller=actor,
            forwarded=is_proxied_request(request),
            operation=operation,
            outcome="error",
            resources=request.path,
            error=str(exc)[:200],
        )
        raise
    sel().log_api_access(
        caller=actor,
        forwarded=is_proxied_request(request),
        operation=operation,
        outcome="ok" if response.status < 400 else "error",
        resources=request.path,
    )
    return response


def _host_owner_twin(handler: Handler, operation: str) -> Handler:
    """*handler*, served to the machine owner alone; a write is audited as on ``/api``."""

    @functools.wraps(handler)
    async def _served(request: web.Request) -> web.StreamResponse:
        if (denied := await _host_owner_refusal(request, operation)) is not None:
            return denied
        if request.method in _AUDITED_METHODS:
            return await _audited(request, handler)
        return await handler(request)

    return _served


def owner_goals_route(operation: str, handler_name: str) -> Handler:
    """The Owner twin of the Goals-tab route served by ``member_goals.<handler_name>``.

    The handler is bound by the binder its ``/api`` twin uses, read through the
    dashboard facade: outside ``server_runtime``, only the facade may import from it.
    """
    from kiro_crew.dashboard.server import _deferred

    return owner_route(
        _host_owner_twin(_deferred("member_goals", handler_name), operation), operation
    )
