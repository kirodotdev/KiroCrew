"""``GET/PUT /api/apps/{name}/bot-memory``: the Bot memory the owner gives an app.

An installed App whose Crew API grant holds ``bots:chat`` starts its Bots' turns with
the grant's Bot memory setting (``local_authorization.memory_setting``). It is ``read``
unless the owner picks ``read_write`` on the install approval or on the App's page, and
the bot messaging routes serve an App only at ``read_write``
(``crew_api_bot_messaging_app``). Setting it back to ``read`` refuses them again.

The choice is kept with the owner's ticked Bots (``bot_grant_store``), so one made on
the install approval, before the App is turned on, is the one its grant is made with
(``crew_api_grant.after_enable``). A live grant takes a change at once.

Owner only, app tokens included: the path sits in the app's own namespace
(``token_auth_app_scope._app_owns_path``), so without the owner gate an app could
widen its own memory.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.apps.routes_bot_grants import _not_installed
from kiro_crew.apps.routes_lifecycle import _get_app_or_refuse
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")


def _store_bot_memory(name: str, memory: str, caller: str) -> str | None:
    """Store the choice, then give it to the App's live grant, if it has one."""
    from kiro_crew.apps.bot_grants import set_app_bot_memory
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard import local_authorization_installed as installed

    stored = set_app_bot_memory(name, memory)
    if stored is not None:
        installed.set_memory(
            local_authorization.gateway_local_authorization(), name, memory, caller=caller
        )
    return stored


async def handle_bot_memory(request: web.Request) -> web.Response:
    """GET ``{"memory": "read" | "read_write"}``; PUT the same body sets it."""
    name = request.match_info["name"]
    write = request.method == "PUT"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.local_authorization_installed import BOT_MEMORY_CHOICES

    denied = await require_owner_dashboard_request(
        request, "apps.bot_memory." + ("write" if write else "read")
    )
    if denied is not None:
        return denied
    if not await _get_app_or_refuse(name):
        return _not_installed(name)
    from kiro_crew.apps.bot_grants import read_app_bot_memory

    if not write:
        try:
            memory = await asyncio.to_thread(read_app_bot_memory, name)
        except (OSError, ValueError):
            logger.warning("could not read an app's Bot memory", exc_info=True)
            return web.json_response(
                {"error": "Bot memory could not be read", "code": "bot_memory_unreadable"},
                status=500,
            )
        return _not_installed(name) if memory is None else web.json_response({"memory": memory})
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    memory = body.get("memory") if isinstance(body, dict) else None
    if memory not in BOT_MEMORY_CHOICES:
        return web.json_response(
            {"error": "memory must be read or read_write", "code": "invalid_bot_memory"},
            status=400,
        )
    caller = str(request.get("user", "") or "dashboard")
    from kiro_crew.apps.manager import InstalledRecordShapeError, app_lifecycle_lock
    from kiro_crew.apps.routes_lifecycle import _record_damaged_refusal

    try:
        async with app_lifecycle_lock(name):
            stored = await asyncio.to_thread(_store_bot_memory, name, memory, caller)
    except InstalledRecordShapeError as exc:
        raise _record_damaged_refusal(name, exc) from None
    except (OSError, ValueError):
        logger.warning("could not save an app's Bot memory", exc_info=True)
        return web.json_response(
            {"error": "Bot memory was not saved", "code": "bot_memory_not_saved"}, status=500
        )
    if stored is None:
        return _not_installed(name)
    sel().log_api_access(
        caller=caller,
        operation="apps.bot_memory.write",
        outcome="success",
        resources=f"name={name!r} memory={memory}",
    )
    # A background Crew API turn the change narrowed ends now, not at its lease.
    from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns_after

    await stop_ended_grant_turns_after(request.app.get("state"), "app Bot memory", request)
    return web.json_response({"memory": memory})


__all__ = ["handle_bot_memory"]
