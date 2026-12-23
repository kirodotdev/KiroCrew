"""Whether a connected Kiro Crew Server may run your work on this computer.

A server's desktops' pool sends a chat or an agent's step to its person's own
connected desktop (:mod:`kiro_crew.connected_servers.desktop_runner`). It is on for
every connected server; these routes are the switch on that server's card:

* ``GET /api/connected-servers/{server_id}/desktop-runner``: ``{on, state,
  detail, name}``. ``state`` is ``off``, ``starting``, ``ready``, ``failed``,
  ``feature_off`` (Session Environments is off here) or ``signed_out``.
* ``PUT /api/connected-servers/{server_id}/desktop-runner`` ``{"on": bool}``:
  turn it on or off; off also removes this desktop on the server, which ends
  the work it holds there.

Owner-only and never through the relay, like every ``/api/connected-servers``
route (:func:`.connected_servers._gate`), and off in a build that locks ``tunnel``.
The service itself starts with the dashboard (:func:`install`).
"""

from __future__ import annotations

import contextlib
from typing import Any, Optional

from aiohttp import web

from kiro_crew.connected_servers.desktop_runner import DesktopRunners
from kiro_crew.dashboard.handlers.connected_servers import (
    _SERVER_ID_RE,
    _body,
    _error,
    _gate,
    _off_loop,
    _ok,
)

#: The desktop runners this dashboard serves, on the app so no module state outlives it.
DESKTOP_RUNNERS_KEY = web.AppKey("connected_server_desktop_runners", DesktopRunners)


def service(app: web.Application) -> Optional[DesktopRunners]:
    return app.get(DESKTOP_RUNNERS_KEY)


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


async def _view(request: web.Request, server_id: str) -> dict[str, Any]:
    from kiro_crew.connected_servers import desktop_runner

    on = await _off_loop(desktop_runner.is_on, server_id)
    runners = service(request.app)
    status = runners.status(server_id) if runners is not None else {"state": "off", "detail": ""}
    if on and status["state"] == "off":
        status = {"state": "starting", "detail": ""}
    return {"on": on, **status, "name": await _off_loop(desktop_runner.desktop_name)}


async def api_desktop_runner_get(request: web.Request) -> web.Response:
    """GET: whether this server may run your work here, and how that is going."""
    row, refused = await _row(request, "connected_servers.desktop_runner.read")
    if row is None:
        return refused
    return _ok(await _view(request, row["id"]))


async def api_desktop_runner_put(request: web.Request) -> web.Response:
    """PUT ``{on}``: let this server run your work here, or stop it."""
    from kiro_crew.connected_servers import desktop_runner

    row, refused = await _row(request, "connected_servers.desktop_runner.write")
    if row is None:
        return refused
    body = await _body(request)
    on = body.get("on")
    if not isinstance(on, bool):
        return _error("Send on: true or false.", "INVALID_REQUEST")
    try:
        await _off_loop(desktop_runner.set_on, row["id"], on)
    except OSError:
        return _error("The setting could not be saved.", "NOT_SAVED")
    runners = service(request.app)
    if runners is not None:
        runners.kick(row["id"])
        # Off takes effect before the answer: nothing new runs here after it.
        with contextlib.suppress(Exception):
            await runners.reconcile()
    return _ok(await _view(request, row["id"]))


async def leave(app: web.Application, server_id: str, url: str, member_token: str) -> None:
    """A server is being disconnected: stop running its work here and remove this desktop."""
    from kiro_crew.connected_servers import desktop_runner

    runners = service(app)
    if runners is not None:
        await runners.leave_server(server_id, url, member_token)
        return
    await _off_loop(desktop_runner.forget_registration, server_id)
    await _off_loop(desktop_runner.forget_setting, server_id)


def install(app: web.Application) -> None:
    runners = DesktopRunners()
    app[DESKTOP_RUNNERS_KEY] = runners
    path = "/api/connected-servers/{server_id}/desktop-runner"
    app.router.add_get(path, api_desktop_runner_get)
    app.router.add_put(path, api_desktop_runner_put)

    async def on_startup(_app: web.Application) -> None:
        from kiro_crew.edition_locks import local_enable_locked

        if not local_enable_locked("tunnel"):
            runners.begin()

    async def on_cleanup(_app: web.Application) -> None:
        await runners.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)


__all__ = [
    "DESKTOP_RUNNERS_KEY",
    "api_desktop_runner_get",
    "api_desktop_runner_put",
    "install",
    "leave",
]
