"""Shared folders on a connected Kiro Crew Server, managed from this computer.

A shared folder lives on the server's runner pool and is shared with people and
groups there (``kirocrew_server.api_folders``); these routes are how the sidebar's
The sidebar lists the folders shared with the person and a folder's
sessions, so they can open one (a chat bound to it with ``PUT
/api/chat/slots/{slot}/environment`` naming the folder and ``folderSession``).
Making, sharing and deleting one is the right-click Share of a sidebar folder or
a chat (:mod:`.connected_server_share`):

* ``GET /api/connected-servers/{server_id}/folders``: the folders you may open, and
  the pools you may make one on.
* ``GET /api/connected-servers/{server_id}/folders/{folder_id}/sessions``.

Owner-only and never through the relay, like every ``/api/connected-servers``
route (:func:`.connected_servers._gate`), and off in a build that locks ``tunnel``.
"""

from __future__ import annotations

import re

from aiohttp import web

from kiro_crew.dashboard.handlers.connected_server_harness_sign_ins import _signed_in
from kiro_crew.dashboard.handlers.connected_servers import _error, _ok, _refused

_FOLDER_RE = re.compile(r"f-[a-z2-7]{16}")


def _folder_id(request: web.Request) -> str:
    folder_id = request.match_info.get("folder_id", "")
    return folder_id if _FOLDER_RE.fullmatch(folder_id) else ""


async def api_folders_get(request: web.Request) -> web.Response:
    """GET: the folders you may open on the server, and the pools you may make one on."""
    from kiro_crew.connected_servers import client, folder_client, pool_client

    row, token, refused = await _signed_in(request, "connected_servers.folders.read")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    try:
        folders = await folder_client.list_folders(row["url"], token)
        pools = await pool_client.list_compute(row["url"], token)
    except client.ServerRefused as exc:
        return _refused(exc)
    return _ok(
        {
            "folders": folders,
            "pools": [{"id": p.get("id"), "name": p.get("name")} for p in pools],
        }
    )


async def api_folder_sessions_get(request: web.Request) -> web.Response:
    """GET: the folder's sessions, most recently active first."""
    from kiro_crew.connected_servers import client, folder_client

    row, token, refused = await _signed_in(request, "connected_servers.folders.read")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    folder_id = _folder_id(request)
    if not folder_id:
        return _error("No such folder.", "NOT_FOUND")
    try:
        sessions = await folder_client.list_sessions(row["url"], token, folder_id)
    except client.ServerRefused as exc:
        return _refused(exc)
    return _ok({"sessions": sessions})


def install(app: web.Application) -> None:
    base = "/api/connected-servers/{server_id}/folders"
    app.router.add_get(base, api_folders_get)
    app.router.add_get(base + "/{folder_id}/sessions", api_folder_sessions_get)


__all__ = [
    "api_folder_sessions_get",
    "api_folders_get",
    "install",
]
