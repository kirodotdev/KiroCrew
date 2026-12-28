"""``GET/PUT /api/apps/{name}/bot-grants``: the Bots the owner ticked for an app.

Owner only, app tokens included: the path sits in the app's own namespace
(``token_auth_app_scope._app_owns_path``), so without the owner gate an app could
tick Bots for itself. ``apps.bot_grants`` says what the list grants.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.apps.bot_grant_store import MAX_BOT_GRANTS
from kiro_crew.apps.bot_grants import app_granted_bots, set_app_granted_bots
from kiro_crew.apps.routes_lifecycle import _get_app_or_refuse, _record_damaged_refusal
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")


def _not_installed(name: str) -> web.Response:
    return web.json_response(
        {"error": f"app {name!r} not installed", "code": "app_not_installed"}, status=404
    )


def _view(name: str) -> dict[str, object]:
    from kiro_crew.apps.crew_api_grant import bots_it_made
    from kiro_crew.apps.manager import _read_approved_grants, get_app_manifest
    from kiro_crew.apps.manifest_sections import BOT_GRANT_FAMILY

    manifest = get_app_manifest(name)
    declared = list(manifest.permissions.bots) if manifest else []
    # What the owner approved, whether or not the app is enabled right now: a disabled
    # app's card still shows its approvals, so it does not read as "not approved".
    # The ``bots`` family of the approved set, from the protected store; it fails closed.
    approved = (_read_approved_grants(name) or {}).get(BOT_GRANT_FAMILY, [])
    return {
        "bots": list(app_granted_bots(name)),
        # Names, not ids: the Bots its Crew API grant may use with no tick.
        "appCreatedBots": bots_it_made(name),
        "declaredScopes": declared,
        "scopes": sorted(s for s in declared if s in approved),
    }


async def handle_bot_grants(request: web.Request) -> web.Response:
    """GET reads the ticked list and the scopes; PUT ``{"bots": [slug, ...]}`` replaces the list."""
    name = request.match_info["name"]
    write = request.method == "PUT"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(
        request, "apps.bot_grants." + ("write" if write else "read")
    )
    if denied is not None:
        return denied
    if not write:
        if not await _get_app_or_refuse(name):
            return _not_installed(name)
        return web.json_response(await asyncio.to_thread(_view, name))
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    bots = body.get("bots") if isinstance(body, dict) else None
    if (
        not isinstance(bots, list)
        or len(bots) > MAX_BOT_GRANTS
        or not all(isinstance(b, str) for b in bots)
    ):
        return web.json_response(
            {
                "error": f"bots must be a list of at most {MAX_BOT_GRANTS} Bot ids",
                "code": "invalid_bot_grants",
            },
            status=400,
        )
    from kiro_crew import bot_chat_app_tools
    from kiro_crew.apps.manager import InstalledRecordShapeError, app_lifecycle_lock

    try:
        async with app_lifecycle_lock(name):
            stored = await asyncio.to_thread(set_app_granted_bots, name, bots)
    except InstalledRecordShapeError as exc:
        raise _record_damaged_refusal(name, exc) from None
    except (OSError, ValueError):
        logger.warning("could not save an app's ticked Bots", exc_info=True)
        return web.json_response(
            {"error": "Bot access was not saved", "code": "bot_grants_not_saved"}, status=500
        )
    if stored is None:
        return _not_installed(name)
    # A Bot ticked or unticked for an app offering tools gains or loses them on its
    # chat's next turn (``bot_chat_app_tools``).
    await bot_chat_app_tools.after_app_change(request.app.get("state"))
    sel().log_api_access(
        caller=str(request.get("user", "") or "dashboard"),
        operation="apps.bot_grants.write",
        outcome="success",
        resources=f"name={name!r} bots={len(stored)}",
    )
    # A background Crew API turn with a Bot just unticked ends now, not at its lease.
    from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns_after

    await stop_ended_grant_turns_after(request.app.get("state"), "app Bot access", request)
    return web.json_response(await asyncio.to_thread(_view, name))


__all__ = ["handle_bot_grants"]
