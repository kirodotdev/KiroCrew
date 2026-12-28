"""``POST /api/app-tools/call`` -- hand one app agent tool call to the app that declares it.

An app may declare MCP tools in its manifest (``agentTools``) and serve them from its
own process (``apps/app_agent_tools.py`` says which apps are read, and that a
third-party app's tool counts only once the owner approved it). The ``kirocrew-core``
MCP server lists those tools and posts each call here; this handler is where the call
is decided:

1. MACHINE-only. The route is in ``_STRICT_INTERNAL_API_PATHS`` and the handler
   re-asserts ``request["internal_auth"] is True``, because a ``local_only=False``
   deployment reclassifies strict paths as mixed.
2. The app is the one whose manifest declares ``tool``, never a name in the request, so
   a call can reach only the declaring app, and only through its declared route.
3. The arguments must already be exactly what the declared schema's validation returns
   (the MCP server ran the same check), so an argument the declaration does not allow
   never reaches the app, and the bytes forwarded are the bytes checked.
4. The app must be enabled.
5. A tool declared ``strictSession`` must arrive with an ``X-Session-Key``: the MCP
   server sends the strictly resolved key for one and posts nothing without it, so a
   call without the header did not come through that gate.
6. A third-party app's tool is refused to a session that ANOTHER app owns (403
   ``cross_app``): a scoped app agent's deny universe names only shipped tools, so the
   gateway holds that line. ``token_auth`` names the app that owns the calling
   session (``request["app"]``). With no owning app the call is the person's and is
   served, except from a dashboard slot that is gone (403 ``caller_unattributable``),
   whose app cannot be known any more.

Then the call goes where the app's code runs, through the dispatcher that already
serves that app, so no new trust path exists: the app's own gateway route when it
registered one at the declared route through the route registry
(``/api/apps/<app>/<route>``), else its backend process through the signed reverse
proxy (``/apps/<app>/api/<route>``, principal ``agent-tool``). An app that has a
backend process AND gateway routes thereby serves a tool that needs the gateway's host
namespaces (the systemd user bus, a mint a sandboxed process is refused) from the
gateway, as the core tool it replaces did. Both
forward the body this request already holds (the proxy is handed the bytes read here); the app's answer is relayed unchanged, and
the MCP server redacts and caps it.

Body: ``{"tool": str, "arguments": object}``. Refusals: 403 ``loopback_only``,
``app_not_enabled``, ``session_required``, ``cross_app``, ``caller_unattributable`` and
``awaiting_approval`` (a tool an update added or changed, which the owner has not
approved: told only to a session no other app owns), 404 ``unknown_tool``, 400
``invalid_json`` and ``invalid_arguments``.

``GET /api/app-tools/list`` answers the approved third-party tools (``{"tools": [row]}``,
``app_agent_tools.tool_row``), so the ``kirocrew-core`` server can list them without
reading the owner's approvals, which the session sandbox masks. A name it does not find
there is posted here, and this handler alone says whether it is held. Same trust class:
strict internal, and the handler re-asserts ``internal_auth``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import web

from kiro_crew.apps import app_agent_tools
from kiro_crew.apps.app_frame import process_backed
from kiro_crew.apps.boot_start import is_starting, start_or_refuse
from kiro_crew.apps.manager import get_app_manifest, is_app_enabled
from kiro_crew.sel import sel
from kiro_crew.validation_parts.field_engine import ValidationError, validate_tool_args

logger = logging.getLogger(__name__)


def _audit(outcome: str, resource: str, error: str = "") -> None:
    try:
        sel().log_api_access(
            caller="kirocrew-core",
            operation="app_agent_tool_call",
            outcome=outcome,
            source="app_routes",
            resources=resource,
            error=error,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.debug("app agent tool audit failed", exc_info=True)


def _refuse(status: int, code: str, error: str, resource: str) -> web.Response:
    _audit("denied", resource, error)
    return web.json_response({"code": code, "error": error}, status=status)


def _resolve(name: str) -> tuple[app_agent_tools.DeclaredTool | None, bool, bool]:
    """``(tool, enabled, process_backed)``, read off the event loop."""
    tool = app_agent_tools.declared_tool(name)
    if tool is None:
        return None, False, False
    manifest = get_app_manifest(tool.app)
    return tool, is_app_enabled(tool.app), manifest is not None and process_backed(manifest)


def _cross_app_refusal(
    request: web.Request, tool: app_agent_tools.DeclaredTool, resource: str
) -> web.Response | None:
    """403 when a session another app owns calls *tool*, or names a slot that is gone."""
    calling_app = request.get("app") or ""
    if not calling_app:
        from kiro_crew.dashboard.token_auth_callers import refuse_unattributable_caller

        return refuse_unattributable_caller(
            request.app.get("state"), request, "app_agent_tool_call"
        )
    if calling_app != tool.app:
        # The signed proxy refuses a cross-app call on its own, but the route registry
        # does not, so the refusal is made here for both.
        return _refuse(
            403,
            "cross_app",
            f"a session app {calling_app!r} owns may not call app {tool.app!r}",
            resource,
        )
    return None


async def _admitted(
    request: web.Request, name: str, args: dict[str, Any]
) -> tuple[app_agent_tools.DeclaredTool, bool] | web.Response:
    """``(tool, process_backed)`` for a call that may go on, else its refusal."""
    tool, enabled, backed = await asyncio.to_thread(_resolve, name)
    if tool is None:
        return await _unknown_or_held(request, name)
    resource = f"{tool.app}:{name}"
    try:
        cleaned = validate_tool_args(
            json.loads(json.dumps(args)), app_agent_tools.build_tool_schema(tool)
        )
    except ValidationError as exc:
        return _refuse(400, "invalid_arguments", f"{exc.field}: {exc.message}", resource)
    if cleaned != args:
        return _refuse(400, "invalid_arguments", "arguments are not in validated form", resource)
    if not enabled:
        return _refuse(403, "app_not_enabled", f"app {tool.app!r} is not enabled", resource)
    if tool.third_party:
        refusal = _cross_app_refusal(request, tool, resource)
        if refusal is not None:
            return refusal
    if tool.decl.strict_session and not request.headers.get("X-Session-Key", "").strip():
        return _refuse(
            403, "session_required", f"{name!r} needs the calling session's key", resource
        )
    return tool, backed


def _third_party_rows() -> list[dict[str, Any]]:
    return [app_agent_tools.tool_row(t) for t in app_agent_tools.third_party_tools()]


def _held(name: str) -> tuple[str, str, bool] | None:
    """``(app, label, enabled)`` of the app whose tool *name* waits for approval, read off the loop."""
    from kiro_crew.dashboard.app_scope_refusal import app_label

    tool = next((t for t in app_agent_tools.held_tools() if t.name == name), None)
    if tool is None:
        return None
    manifest = get_app_manifest(tool.app)
    label = app_label(tool.app, getattr(manifest, "displayName", None))
    return tool.app, label, is_app_enabled(tool.app)


async def api_app_agent_tool_list(request: web.Request) -> web.StreamResponse:
    """GET /api/app-tools/list -- the approved third-party tools; see the module docstring."""
    if request.get("internal_auth") is not True:
        return _refuse(403, "loopback_only", "internal-secret authentication required", "")
    return web.json_response({"tools": await asyncio.to_thread(_third_party_rows)})


async def _unknown_or_held(request: web.Request, name: str) -> web.Response:
    """403 for a held tool told only to its app's session or the person's (not a gone
    slot's, whose app cannot be known), else the 404 a name no app declares gets."""
    from kiro_crew.dashboard.token_auth_callers import caller_names_a_missing_slot

    held = await asyncio.to_thread(_held, name)
    calling_app = request.get("app") or ""
    if (
        held is None
        or (calling_app and calling_app != held[0])
        or (
            not calling_app
            and caller_names_a_missing_slot(
                getattr(request.app.get("state"), "_slots", None),
                request.headers.get("X-Session-Key", ""),
            )
        )
    ):
        return _refuse(404, "unknown_tool", f"no app tool {name!r} is available here", name)
    from kiro_crew.dashboard.app_scope_refusal import held_tool_refusal

    app, label, enabled = held
    return _refuse(
        403,
        "awaiting_approval",
        held_tool_refusal(app, label, name, enabled=enabled),
        f"{app}:{name}",
    )


async def api_app_agent_tool_call(request: web.Request) -> web.StreamResponse:
    """POST /api/app-tools/call -- see the module docstring."""
    if request.get("internal_auth") is not True:
        return _refuse(403, "loopback_only", "internal-secret authentication required", "")
    try:
        body: Any = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict) or set(body) != {"tool", "arguments"}:
        return _refuse(400, "invalid_json", "body must be {tool, arguments}", "")
    name, args = body["tool"], body["arguments"]
    if not isinstance(name, str) or not isinstance(args, dict):
        return _refuse(400, "invalid_json", "tool must be a string, arguments an object", "")
    admitted = await _admitted(request, name, args)
    if not isinstance(admitted, web.Response) and is_starting(admitted[0].app, backend=False):
        # Whether the app answers in the gateway or in its own process is known once it has
        # started, so an admitted call starts it and waits. Then admitted again: the app can
        # be disabled, or an approval withdrawn, meanwhile.
        if (starting := await start_or_refuse(admitted[0].app, backend=False)) is not None:
            return starting
        admitted = await _admitted(request, name, args)
    if isinstance(admitted, web.Response):
        return admitted
    tool, backed = admitted
    resource = f"{tool.app}:{name}"
    _audit("granted", resource)
    from kiro_crew.apps.hooks_integration import get_route_registry

    registry = get_route_registry()
    in_gateway = registry is not None and registry.serves(tool.app, "POST", tool.route)
    if backed and not in_gateway:
        from kiro_crew.apps import routes as app_routes

        request.match_info["name"] = tool.app
        request.match_info["path"] = tool.route
        # The body was read above, so the proxy is handed the same bytes: it would
        # otherwise see a payload at EOF and forward none.
        return await app_routes.handle_app_api_proxy(request, read_body=await request.read())
    if registry is None:
        return _refuse(503, "app_routes_unavailable", "app routes are not served here", resource)
    # The registry's own dispatch, never the router: only a route the app registered
    # can answer, never a core route under /api/apps/<app>/.
    request.match_info["app_name"] = tool.app
    request.match_info["path"] = tool.route
    return await registry.dispatch(request)
