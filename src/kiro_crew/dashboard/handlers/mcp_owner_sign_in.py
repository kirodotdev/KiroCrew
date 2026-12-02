"""The owner's confirmation that a remote MCP server may sign in from the dashboard.

The MCP Servers table offers its in-place Sign in only on a server the sealed
owner record names at its current URL (:mod:`kiro_crew.connections.owner_servers`).
The custom-server add and edit routes write that record; a server that arrived
another way (a Kiro Power, a hand edit of ``mcp.json``) has none and is left to
the chat sign-in alone. This route lets the owner write the same record for such
a server from the table, after the table has shown them its name and URL.

The record keeps its meaning: only an owner dashboard request writes it, and
only for the URL the owner was shown. The body names that URL and the route
refuses it unless it is still the URL the main agent spec starts, so an entry
an agent re-pointed between the view and the click is not recorded.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: SEL operation label, also the owner gate's label.
OPERATION = "mcp_owner_sign_in"


def _error(message: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _recorded(name: str, url: str) -> bool:
    """Whether the sealed owner record now names *name* at *url*. Blocking."""
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.owner_servers import is_owner_server

    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- an unreadable record proves nothing
        return False
    return is_owner_server(config, name, {"url": url})


async def api_mcp_owner_sign_in(request: web.Request) -> web.Response:
    """POST /api/mcp/owner-sign-in ``{"server": name, "url": url}``: allow its dashboard sign-in.

    Owner-only. 400 for a malformed body, 404 when ``server`` is not a remote
    server the main agent spec starts and the dashboard sign-in can serve, 409
    when its URL is no longer ``url`` (``url_changed``) or the entry carries
    headers of its own (``own_headers``, which sign in by themselves), and 500
    when the record could not be written. 200 ``{"ok": true, "server": name}``
    once the record names the server at ``url``; the table's Sign in then mints
    for it as for a server the owner added from the dashboard.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.connections import _signable_spec_entry
    from kiro_crew.dashboard.handlers.mcp import _get_mcp_lock
    from kiro_crew.dashboard.handlers.mcp_custom import _record_owner_servers

    denied = await require_owner_dashboard_request(request, OPERATION)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- a malformed body is a client error
        return _error("body must be JSON", "invalid_json", 400)
    if not isinstance(body, dict):
        return _error("body must be an object", "body_not_object", 400)
    name, url = body.get("server"), body.get("url")
    if not isinstance(name, str) or not name or not isinstance(url, str) or not url:
        return _error("server and url are required", "invalid_request_body", 400)

    def _audit(outcome: str) -> None:
        sel().log_api_access(
            caller="dashboard",
            operation=OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=name[:128],
        )

    # Held so a dashboard edit of the server cannot land between the url check
    # and the record write.
    async with _get_mcp_lock():
        found = await asyncio.to_thread(_signable_spec_entry, name, operation=OPERATION)
        if found is None:
            _audit("denied")
            return _error("unknown server", "unknown_server", 404)
        current, entry = found
        if current != url:
            _audit("denied")
            return _error("the server's url changed; reload the list", "url_changed", 409)
        if entry.get("headers"):
            _audit("denied")
            return _error("the server sends headers of its own", "own_headers", 409)
        await _record_owner_servers({name: {"url": url}})
    if not await asyncio.to_thread(_recorded, name, url):
        _audit("error")
        return _error("could not record the server", "not_recorded", 500)
    _audit("ok")
    return web.json_response({"ok": True, "server": name})
