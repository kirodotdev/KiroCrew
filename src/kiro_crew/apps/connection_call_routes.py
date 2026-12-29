"""``POST /api/apps/{name}/connections/{slug}/call``: an app's call to an approved Connection tool.

``{"tool": "<name>", "arguments": {...}}`` in, the tool's ``CallToolResult`` out as
JSON (``apps/connection_calls.py``). One caller is admitted: the app's backend with an
app token whose verified claim is exactly ``{name}`` (``apps/app_call_callers.py``),
not through the internal secret. The host owner's dashboard session is not admitted
either: an app's own page runs in that session, so admitting it would let one app's
page call another app's approved tools under that app's name.

Every other caller gets 403 ``forbidden`` and nothing is sent. The path sits in the
app's own namespace (``token_auth_app_scope._app_owns_path``), so the app declares no
``permissions.api`` entry for it; ``connections`` is a core segment of that namespace
(``manifest.CORE_APP_ROUTE_SEGMENTS``).
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.apps.app_call_callers import app_call_caller, is_host_owner
from kiro_crew.apps.connection_call_grants import (
    GRANT_FAMILY,
    MAX_CONNECTIONS,
    MAX_TOOLS_PER_CONNECTION,
)
from kiro_crew.apps.connection_calls import (
    MAX_REQUEST_BYTES,
    ConnectionCallError,
    audit_connection_call,
    call_connection_tool,
    call_deadline,
    parse_call_body,
    time_left,
)

_READ_CHUNK = 64 * 1024


def connection_call_consent_refusal(
    request: web.Request, grants_consent: dict[str, list[str]] | None
) -> web.Response | None:
    """The refusal when anyone but the host owner approves Connection tools; else None.

    The calls spend the host owner's sign-in, so a Shared Crew teammate, who passes
    the dashboard's owner gate, may not choose them (``POST .../enable``).
    """
    if not grants_consent or not grants_consent.get(GRANT_FAMILY):
        return None
    if is_host_owner(request):
        return None
    app = request.match_info.get("name", "")
    for value in grants_consent[GRANT_FAMILY][: MAX_CONNECTIONS * MAX_TOOLS_PER_CONNECTION]:
        slug, _, tool = str(value).partition("/")
        audit_connection_call(app, slug, tool, "approval", "denied", "not the host owner")
    return web.json_response(
        {
            "error": "Only the owner can approve Connection tools: they run with the owner's sign-in.",
            "code": "owner_only",
        },
        status=403,
    )


def _error(exc: ConnectionCallError) -> web.Response:
    return web.json_response(
        {"error": exc.message, "code": exc.code, "upstream": exc.upstream},
        status=exc.status,
        headers={"Retry-After": "1"} if exc.status == 429 else None,
    )


async def _read_body(request: web.Request) -> bytes:
    """The whole body, read until it ends; past :data:`MAX_REQUEST_BYTES` it is refused."""
    raw = bytearray()
    while chunk := await request.content.read(_READ_CHUNK):
        raw += chunk
        if len(raw) > MAX_REQUEST_BYTES:
            raise ConnectionCallError(413, "body_too_large", "The request is too large.")
    return bytes(raw)


async def _read_body_in_time(request: web.Request, deadline: float) -> bytes:
    """The body, or 504 when it has not ended by *deadline*: nothing was sent to the vendor."""
    try:
        return await asyncio.wait_for(_read_body(request), timeout=time_left(deadline))
    except asyncio.TimeoutError:
        raise ConnectionCallError(
            504, "connection_unreachable", "The request body did not arrive in time."
        ) from None


async def handle_connection_call(request: web.Request) -> web.Response:
    """Call one approved Connection tool for the app the path names.

    One deadline runs from here: the body's upload and the call share it.
    """
    deadline = call_deadline()
    name = request.match_info["name"]
    slug = request.match_info["slug"]
    caller = app_call_caller(request, name)
    if caller != "backend":
        audit_connection_call(name, slug, "", caller or "refused", "denied", "forbidden")
        return _error(
            ConnectionCallError(
                403, "forbidden", "Only this app's own token may call its Connection tools."
            )
        )
    try:
        if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
            raise ConnectionCallError(413, "body_too_large", "The request is too large.")
        tool, arguments = parse_call_body(await _read_body_in_time(request, deadline))
    except ConnectionCallError as exc:
        # A body refused before the call path still writes its one row: the code
        # only, never the body, and no tool name, since none was validated.
        audit_connection_call(name, slug, "", caller, "denied", exc.code)
        return _error(exc)
    try:
        result = await call_connection_tool(
            name, slug, tool, arguments, caller=caller, deadline=deadline
        )
    except ConnectionCallError as exc:
        return _error(exc)
    return web.json_response(result)


def register_connection_call_routes(app: web.Application) -> None:
    """Mount the route; called before the app route registry's catch-all."""
    app.router.add_post("/api/apps/{name}/connections/{slug}/call", handle_connection_call)


__all__ = [
    "connection_call_consent_refusal",
    "handle_connection_call",
    "register_connection_call_routes",
]
