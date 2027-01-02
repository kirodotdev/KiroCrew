"""The one place a Shared Crew teammate is held to the owner-only rules.

:func:`teammate_rule_middleware` refuses a teammate's request for any action in
:data:`kiro_crew.shared_crew.teammate_rules.OWNER_RULES` before its handler runs, so a
route is covered by its row alone, whatever owner check its handler makes or lacks.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

__all__ = ["install", "teammate_rule_middleware"]

#: Answered by its handler: it tells a teammate's tab the Terminal is off, so the tab
#: hides it.
_TERMINAL_PROBE = ("GET", "/api/terminal/sessions")


@web.middleware
async def teammate_rule_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Answer 403 ``owner_only``, audited under the rule's action, or run *handler*."""
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate, owner_rule_of

    rule = owner_rule_of(request)
    if (
        rule is None
        or rule.held_in
        or (request.method, request.path) == _TERMINAL_PROBE
        or not is_shared_crew_teammate(request)
    ):
        return await handler(request)
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    refused = await require_owner_dashboard_request(request, rule.action)
    if refused is None:
        return await handler(request)
    from kiro_crew.dashboard import crew_api_errors

    if crew_api_errors.is_crew_api_path(request.path):
        return crew_api_errors.contract_error(
            refused.status,
            "owner_only",
            "Only the Crew's owner can do this.",
            crew_api_errors.request_id_for(request),
        )
    return refused


def install(app: web.Application) -> None:
    """Append the gate. Call it last: a change card's Undo names its Bot before it."""
    app.middlewares.append(teammate_rule_middleware)
