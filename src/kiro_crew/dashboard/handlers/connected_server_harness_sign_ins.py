"""Your harness sign-ins on a connected Kiro Crew Server, set up from this computer.

A chat placed on a server's runner pool runs its agent on the runner, signed in
as the person with the sign-in they keep on that server for the chat's harness
(``kirocrew_server.harness_sign_ins``). These routes are how this computer sets it
up, right after connecting the server or later from Settings:

* ``GET /api/connected-servers/{server_id}/harness-sign-ins``: what the server holds
  (names and hints, never a value), the variables each harness signs in with (the
  server's list and this build's), and for each harness the variables this
  computer has a value for (what Settings > Agent Harness keeps for it, a secret
  of that name in this gateway's vault, or the gateway's environment). Never a
  value.
* ``PUT /api/connected-servers/{server_id}/harness-sign-ins/{harness}``
  ``{"fromThisComputer": true}`` sends this computer's sign-in for that harness
  (what *Enable* sends), or ``{"env": {NAME: value}}`` typed values. Either way the
  values go only to that server, over its own sign-in.
* ``DELETE /api/connected-servers/{server_id}/harness-sign-ins/{harness}``.
* ``GET /api/connected-servers/{server_id}/pools``: the server's runner pools the
  person may use, as the composer's picker lists them, for the Session
  Environments tab. ``{"pools": [], "off": true}`` while runner pools are off.

Owner-only and never through the relay, like every ``/api/connected-servers``
route (:func:`.connected_servers._gate`), and off in a build that locks ``tunnel``.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from aiohttp import web

from kiro_crew.dashboard.handlers.connected_servers import (
    _SERVER_ID_RE,
    _body,
    _error,
    _gate,
    _off_loop,
    _ok,
    _refused,
)

_HARNESS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")


async def _signed_in(
    request: web.Request, operation: str
) -> tuple[Optional[dict[str, Any]], str, Optional[web.Response]]:
    """``(server row, member token, None)``, or ``(None, "", refusal)``."""
    denied = await _gate(request, operation)
    if denied is not None:
        return None, "", denied
    from kiro_crew.connected_servers import store

    server_id = request.match_info.get("server_id", "")
    row = await _off_loop(store.server, server_id) if _SERVER_ID_RE.fullmatch(server_id) else None
    if row is None:
        return None, "", _error("No such server.", "NOT_FOUND")
    conn = await _off_loop(store.connection, server_id)
    if conn is None:
        return None, "", _error("Connect to this server again.", "SIGNED_OUT")
    return dict(row), conn.token, None


def _harness(request: web.Request) -> Optional[str]:
    harness = request.match_info.get("harness", "")
    return harness if _HARNESS_RE.fullmatch(harness) else None


async def api_harness_sign_ins_get(request: web.Request) -> web.Response:
    """GET: the sign-ins the server keeps for you, by name, and what this computer could send."""
    from kiro_crew.connected_servers import client, harness_sign_ins

    row, token, refused = await _signed_in(request, "connected_servers.harness_sign_ins.read")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    try:
        kept = await harness_sign_ins.read_sign_ins(row["url"], token)
    except client.ServerRefused as exc:
        return _refused(exc)
    suggested = harness_sign_ins.sign_in_names(kept["suggested"])
    local = await _off_loop(harness_sign_ins.local_names, suggested)
    return _ok({**kept, "suggested": suggested, "onThisComputer": local})


async def api_harness_sign_ins_put(request: web.Request) -> web.Response:
    """PUT: keep a sign-in for one harness on the server, typed or from this computer."""
    from kiro_crew.connected_servers import client, harness_sign_ins

    row, token, refused = await _signed_in(request, "connected_servers.harness_sign_ins.write")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    harness = _harness(request)
    if harness is None:
        return _error("Name a harness such as kiro or claude.", "INVALID_REQUEST")
    body = await _body(request)
    try:
        if body.get("fromThisComputer") is True:
            kept = await harness_sign_ins.read_sign_ins(row["url"], token)
            names = harness_sign_ins.sign_in_names(kept["suggested"]).get(harness)
            if names is None:
                return _error(f"No sign-in is known for {harness}.", "INVALID_REQUEST")
            env = await _off_loop(harness_sign_ins.local_env, harness, names)
            if not env:
                return _error(f"{harness} is not set up on this computer.", "NOTHING_LOCAL", 409)
        else:
            raw = body.get("env")
            if not isinstance(raw, dict) or not raw:
                return _error("Send env, or fromThisComputer.", "INVALID_REQUEST")
            if not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
                return _error("Each variable is a name and a text value.", "INVALID_REQUEST")
            env = dict(raw)
        stored = await harness_sign_ins.set_sign_in(row["url"], token, harness, env)
    except client.ServerRefused as exc:
        return _refused(exc)
    return _ok({"harness": stored})


async def api_harness_sign_ins_delete(request: web.Request) -> web.Response:
    """DELETE: stop keeping a sign-in for one harness on the server."""
    from kiro_crew.connected_servers import client, harness_sign_ins

    row, token, refused = await _signed_in(request, "connected_servers.harness_sign_ins.write")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    harness = _harness(request)
    if harness is None:
        return _error("Name a harness such as kiro or claude.", "INVALID_REQUEST")
    try:
        await harness_sign_ins.remove_sign_in(row["url"], token, harness)
    except client.ServerRefused as exc:
        return _refused(exc)
    return _ok({"removed": True})


async def api_server_pools(request: web.Request) -> web.Response:
    """GET: the server's runner pools this person may use, read live."""
    import asyncio

    from kiro_crew.connected_servers import client, pool_choices
    from kiro_crew.connected_servers.flag import runner_pools_enabled

    row, _token, refused = await _signed_in(request, "connected_servers.pools.read")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    if not await asyncio.to_thread(runner_pools_enabled):
        return _ok({"pools": [], "off": True})
    try:
        pools = await pool_choices.server_pool_rows(row)
    except client.ServerRefused as exc:
        return _refused(exc)
    except (asyncio.TimeoutError, OSError):
        return _error(f"Can't reach {row['name']} right now.", "UNREACHABLE")
    return _ok({"pools": pools, "off": False})


def install(app: web.Application) -> None:
    app.router.add_get("/api/connected-servers/{server_id}/pools", api_server_pools)
    base = "/api/connected-servers/{server_id}/harness-sign-ins"
    app.router.add_get(base, api_harness_sign_ins_get)
    app.router.add_put(base + "/{harness}", api_harness_sign_ins_put)
    app.router.add_delete(base + "/{harness}", api_harness_sign_ins_delete)


__all__ = [
    "api_harness_sign_ins_delete",
    "api_harness_sign_ins_get",
    "api_harness_sign_ins_put",
    "api_server_pools",
    "install",
]
