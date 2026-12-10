"""``POST /api/apps/{name}/connections/{slug}/call``: an app's call to an approved Connection tool.

A JSON object ``{"tool": ..., "arguments": {...}}`` in, the tool's ``CallToolResult``
out (``apps/connection_calls.py``). The callers are the Kiro calls route's, admitted
by the same function (``routes_kiro.kiro_caller``):

* **the app's backend**: an app token whose verified claim is exactly ``{name}``,
  authenticated as a token and not through the internal secret, which a process in
  an agent sandbox can read;
* **the host owner**: the machine owner's own dashboard session, which is how the
  app's page calls it. A Shared Crew teammate is not admitted: the call spends the
  owner's sign-in.

Every other caller gets 403 ``forbidden`` and nothing is sent. The path sits in the
app's own namespace (``token_auth_app_scope._app_owns_path``), so the app declares no
``permissions.api`` entry for it; ``connections`` is a core segment of that namespace
(``manifest.CORE_APP_ROUTE_SEGMENTS``).

:func:`connection_consent_refusal` keeps the approval itself to the host owner, for
the same reason (``POST /api/apps/{name}/enable``).
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.apps import connection_call_grants
from kiro_crew.apps.app_call_plumbing import error_response, read_body
from kiro_crew.apps.connection_calls import (
    ConnectionCallError,
    audit_connection_call,
    call_connection_tool,
    parse_call_body,
)
from kiro_crew.apps.routes_kiro import _is_host_owner, kiro_caller


def connection_consent_refusal(
    request: web.Request, grants_consent: dict[str, list[str]] | None
) -> web.Response | None:
    """The refusal when anyone but the host owner approves Connection calls; else None.

    The calls spend the host owner's Crew-held sign-in, so a Shared Crew teammate, who
    passes the dashboard's owner gate, may not choose them.
    """
    family = connection_call_grants.GRANT_FAMILY
    if not grants_consent or not grants_consent.get(family):
        return None
    if _is_host_owner(request):
        return None
    app = request.match_info.get("name", "")
    for item in grants_consent[family][: connection_call_grants.MAX_ENTRIES]:
        slug, _, tool = str(item).partition("/")
        audit_connection_call(app, slug, tool, "approval", "denied", "not the host owner")
    return web.json_response(
        {
            "error": "Only the owner can approve Connection calls: they use the owner's sign-in.",
            "code": "owner_only",
        },
        status=403,
    )


async def handle_connection_call(request: web.Request) -> web.Response:
    """Call one approved Connection tool for the app the path names."""
    name = request.match_info["name"]
    slug = request.match_info["slug"]
    caller = kiro_caller(request, name)
    if caller is None:
        audit_connection_call(name, slug, "", "refused", "denied", "forbidden")
        return error_response(
            ConnectionCallError(
                403,
                "forbidden",
                "Only this app's own token or the owner may call its Connection tools.",
            )
        )
    try:
        tool, arguments = parse_call_body(await read_body(request, ConnectionCallError))
        result = await call_connection_tool(name, slug, tool, arguments, caller=caller)
    except ConnectionCallError as exc:
        return error_response(exc)
    return web.json_response(result)


def register_connection_call_routes(app: web.Application) -> None:
    """Mount the route; called before the app route registry's catch-all."""
    app.router.add_post("/api/apps/{name}/connections/{slug}/call", handle_connection_call)


__all__ = [
    "connection_consent_refusal",
    "handle_connection_call",
    "register_connection_call_routes",
]
