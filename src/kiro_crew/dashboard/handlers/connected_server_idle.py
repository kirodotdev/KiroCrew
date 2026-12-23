"""How soon a connected Kiro Crew Server hands back a runner once work stops.

One field on each server's card in Settings (:mod:`kiro_crew.connected_servers.idle`):

* ``GET /api/connected-servers/{server_id}/idle``: ``{minutes, server_minutes}``.
  ``minutes`` is what this person asked for, 0 for the server's own;
  ``server_minutes`` is the longest the server keeps an idle runner on the
  choices it offers them (0 is never released for idling), or ``null`` when the
  server could not be asked.
* ``PUT /api/connected-servers/{server_id}/idle`` ``{"minutes": int}``: 0 to
  :data:`~kiro_crew.config.sections_connected_servers.MAX_IDLE_MINUTES`; 0 leaves
  it to the server. Applies to the chats that ask for a runner from then on.

Owner-only and never through the relay, like every ``/api/connected-servers``
route (:func:`.connected_servers._gate`).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from aiohttp import web

from kiro_crew.config.sections_connected_servers import MAX_IDLE_MINUTES
from kiro_crew.dashboard.handlers.connected_servers import (
    _SERVER_ID_RE,
    _body,
    _error,
    _gate,
    _off_loop,
    _ok,
)

logger = logging.getLogger(__name__)


async def _row(request: web.Request, operation: str) -> tuple[Optional[dict[str, Any]], Any]:
    denied = await _gate(request, operation)
    if denied is not None:
        return None, denied
    from kiro_crew.connected_servers import store

    server_id = request.match_info.get("server_id", "")
    row = await _off_loop(store.server, server_id) if _SERVER_ID_RE.fullmatch(server_id) else None
    if row is None:
        return None, _error("No such server.", "NOT_FOUND")
    return dict(row), None


async def _server_minutes(row: dict[str, Any]) -> Optional[int]:
    """The longest idle release among the shared choices the server offers; ``None`` unknown."""
    from kiro_crew.connected_servers import pool_client, store

    conn = await _off_loop(store.connection, row["id"])
    if conn is None:
        return None
    try:
        pools = await pool_client.list_compute(row["url"], conn.token)
    except Exception as exc:  # noqa: BLE001 - the field still works without the server's figure
        logger.info("Kiro Crew Servers: idle limit unread for %s: %s", row["id"], exc)
        return None
    figures = [
        p["idle_minutes"]
        for p in pools
        if p.get("desktop") is not True
        and isinstance(p.get("idle_minutes"), int)
        and not isinstance(p.get("idle_minutes"), bool)
    ]
    if not figures:
        return None
    # A choice that never releases for idling (0) outlasts every other.
    return 0 if 0 in figures else max(figures)


async def _view(row: dict[str, Any]) -> dict[str, Any]:
    from kiro_crew.connected_servers import idle

    return {
        "minutes": await _off_loop(idle.minutes, row["id"]),
        "server_minutes": await _server_minutes(row),
    }


async def api_idle_get(request: web.Request) -> web.Response:
    """GET: the minutes asked for here, and the server's own limit."""
    row, refused = await _row(request, "connected_servers.idle.read")
    if row is None:
        return refused
    return _ok(await _view(row))


async def api_idle_put(request: web.Request) -> web.Response:
    """PUT ``{minutes}``: hand this server's runners back sooner, or leave it to the server."""
    from kiro_crew.connected_servers import idle

    row, refused = await _row(request, "connected_servers.idle.write")
    if row is None:
        return refused
    body = await _body(request)
    minutes = body.get("minutes")
    if (
        not isinstance(minutes, int)
        or isinstance(minutes, bool)
        or not 0 <= minutes <= MAX_IDLE_MINUTES
    ):
        return _error(f"Send minutes from 0 to {MAX_IDLE_MINUTES}.", "INVALID_REQUEST")
    try:
        await _off_loop(idle.set_minutes, row["id"], minutes)
    except OSError:
        return _error("The setting could not be saved.", "NOT_SAVED")
    return _ok(await _view(row))


def install(app: web.Application) -> None:
    path = "/api/connected-servers/{server_id}/idle"
    app.router.add_get(path, api_idle_get)
    app.router.add_put(path, api_idle_put)


__all__ = ["api_idle_get", "api_idle_put", "install"]
