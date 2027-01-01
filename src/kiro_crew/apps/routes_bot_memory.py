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
from typing import Any

from aiohttp import web

from kiro_crew.apps.routes_bot_grants import _not_installed
from kiro_crew.apps.routes_lifecycle import _get_app_or_refuse
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")


def _bot_memory_now(name: str) -> str | None:
    """The Bot memory that holds for *name* now: its live grant's when it has one that
    holds ``bots:chat``, which is what the routes enforce, else the stored choice its
    grant will be made with; ``None`` when it is not installed."""
    from kiro_crew.apps.bot_grants import read_app_bot_memory
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard import local_authorization_installed as installed

    live = installed.memory_of(local_authorization.gateway_local_authorization(), name)
    return live if live is not None else read_app_bot_memory(name)


def _set_live_grant(name: str, memory: str, caller: str) -> str | None:
    """Give the choice to the App's live grant; its id when the grant holds ``bots:chat``
    and either setting was ``read_write`` while *memory* is ``read`` (a narrowing, also
    one an earlier failed write left half done), so its running turns must end."""
    from kiro_crew.apps.bot_grants import read_app_bot_memory
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard import local_authorization_installed as installed

    store = local_authorization.gateway_local_authorization()
    before = {installed.memory_of(store, name), _stored_or_none(read_app_bot_memory, name)}
    grant_id = installed.set_memory(store, name, memory, caller=caller)
    return grant_id if memory == "read" and "read_write" in before else None


def _stored_or_none(read: Any, name: str) -> str | None:
    try:
        return read(name)
    except (OSError, ValueError):
        return None


def _store_choice(name: str, memory: str) -> str | None:
    from kiro_crew.apps.bot_grants import set_app_bot_memory

    return set_app_bot_memory(name, memory)


async def _store_bot_memory(
    request: web.Request, name: str, memory: str, caller: str
) -> str | None:
    """Store the choice, in the order that never leaves more access than the owner chose
    or than was reported: a narrowing goes to the live grant first, ends the grant's
    running turns, then reaches the stored choice; a widening goes to the stored choice
    first, then to the live grant. A narrowing an earlier failed write left half done is
    finished, its turns ended too. Returns the stored choice, None if not installed."""
    if memory == "read":
        narrowed = await asyncio.to_thread(_set_live_grant, name, memory, caller)
        if narrowed is not None:
            # A turn started under read_write keeps its memory-writing session.
            await _stop_narrowed_turns(request, narrowed)
        return await asyncio.to_thread(_store_choice, name, memory)
    from kiro_crew.apps.bot_grants import read_app_bot_memory

    previous = await asyncio.to_thread(_stored_or_none, read_app_bot_memory, name)
    stored = await asyncio.to_thread(_store_choice, name, memory)
    if stored is not None:
        try:
            await asyncio.to_thread(_set_live_grant, name, memory, caller)
        except (OSError, ValueError):
            # Reported as not saved, so the next enable must not take it either.
            await asyncio.to_thread(_store_choice, name, previous or "read")
            raise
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
    if not write:
        try:
            memory = await asyncio.to_thread(_bot_memory_now, name)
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
            stored = await _store_bot_memory(request, name, memory, caller)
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
    return web.json_response({"memory": memory})


async def _stop_narrowed_turns(request: web.Request, grant_id: str) -> None:
    from kiro_crew.dashboard.crew_api_response_cancel import stop_turns_of_grant

    try:
        await stop_turns_of_grant(request, grant_id)
    except Exception:  # noqa: BLE001 - the change is stored; a turn's lease still ends it
        logger.warning("could not stop the turns of an app's narrowed grant", exc_info=True)


__all__ = ["handle_bot_memory"]
