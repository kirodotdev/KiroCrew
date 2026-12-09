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

from kiro_crew.apps import connection_call_grants, connection_calls
from kiro_crew.apps.connection_calls import (
    ConnectionCallError,
    audit_connection_call,
    call_connection_tool,
    parse_call_body,
)
from kiro_crew.apps.routes_kiro import _is_host_owner, kiro_caller

_CONNECTION_READ_CHUNK = 64 * 1024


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


def _connection_error(exc: ConnectionCallError) -> web.Response:
    return web.json_response(
        {"error": exc.message, "code": exc.code, "upstream": exc.upstream},
        status=exc.status,
        headers={"Retry-After": "1"} if exc.status == 429 else None,
    )


async def _read_connection_body(request: web.Request) -> bytes:
    """The whole body, read until it ends; past ``MAX_REQUEST_BYTES`` it is refused."""
    raw = bytearray()
    while chunk := await request.content.read(_CONNECTION_READ_CHUNK):
        raw += chunk
        if len(raw) > connection_calls.MAX_REQUEST_BYTES:
            raise ConnectionCallError(413, "body_too_large", "The request is too large.")
    return bytes(raw)


async def handle_connection_call(request: web.Request) -> web.Response:
    """Call one approved Connection tool for the app the path names."""
    name = request.match_info["name"]
    slug = request.match_info["slug"]
    caller = kiro_caller(request, name)
    if caller is None:
        audit_connection_call(name, slug, "", "refused", "denied", "forbidden")
        return _connection_error(
            ConnectionCallError(
                403,
                "forbidden",
                "Only this app's own token or the owner may call its Connection tools.",
            )
        )
    limit = connection_calls.MAX_REQUEST_BYTES
    if request.content_length is not None and request.content_length > limit:
        return _connection_error(
            ConnectionCallError(413, "body_too_large", "The request is too large.")
        )
    try:
        tool, arguments = parse_call_body(await _read_connection_body(request))
        result = await call_connection_tool(name, slug, tool, arguments, caller=caller)
    except ConnectionCallError as exc:
        return _connection_error(exc)
    return web.json_response(result)


def register_connection_call_routes(app: web.Application) -> None:
    """Mount the route; called before the app route registry's catch-all."""
    app.router.add_post("/api/apps/{name}/connections/{slug}/call", handle_connection_call)


__all__ = [
    "connection_consent_refusal",
    "handle_connection_call",
    "register_connection_call_routes",
]
