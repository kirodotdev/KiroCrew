"""GET /api/automations: every trigger store's rows, read-only.

The Automations tab of Customize (Feature Preview ``automations``) reads this one route.
It answers what :func:`kiro_crew.automations_inventory.collect` reads, off the event
loop, and writes nothing: the page's Open links go to the pages that already
control each row. Owner-only, like ``GET /api/webhooks``, because it names every
person's and app's schedules on this gateway.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

logger = logging.getLogger(__name__)

#: The Feature Preview the page and this route sit behind, default off.
PREVIEW = "automations"


def _bot_names() -> dict[str, str]:
    """Each Bot's slug to its roster name, as ``GET /api/members`` pairs them."""
    from kiro_crew import members as members_mod
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    names: dict[str, str] = {}
    for name in cfg.agents:
        try:
            names.setdefault(members_mod.member_slug(name, cfg), name)
        except members_mod.MemberSlugError:
            continue
    return names


def _cron_running(state: object) -> bool:
    """The cron service's own ``status()["running"]``: its timer loop runs from
    ``start()`` until ``stop()``, and a gateway started with ``--no-crons`` never
    starts it."""
    crons = getattr(state, "crons", None)
    return bool(crons is not None and crons.status().get("running"))


def _autonudge_running(service: object) -> bool:
    """Whether AutoNudge will fire the saved loops: a service exists and its
    store load was not refused (a refused load arms and fires nothing)."""
    return bool(service is not None and not getattr(service, "load_refused", True))


def _subscriptions_running(service: object) -> bool:
    """Whether the subscription service holds the saved rows: started, and its
    startup read of the store succeeded, as the subscription routes require.
    A store repaired after a failed startup read is loaded only at restart."""
    return bool(
        service is not None
        and getattr(service, "started", False)
        and not getattr(service, "store_unreadable", True)
    )


def _snapshot(cron_running: bool) -> dict:
    """Read every store in one worker-thread call, so the answer is one point in time."""
    from kiro_crew import autonudge
    from kiro_crew.automations_inventory import collect
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.handlers import resource_subscriptions
    from kiro_crew.dashboard.handlers.hooks_webhook_intake import _legacy_hook_token
    from kiro_crew.memory import workspace_dir

    return collect(
        data_home(),
        workspace_dir(),
        legacy_webhook_token=bool(_legacy_hook_token()),
        cron_running=cron_running,
        autonudge_running=_autonudge_running(autonudge.get_instance()),
        subscriptions_running=_subscriptions_running(resource_subscriptions._service()),
        bot_names=_bot_names(),
    )


async def api_automations(request: web.Request) -> web.Response:
    """GET /api/automations -- the rows, each store's state, and their total."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller
    from kiro_crew.edition_locks import preview_on
    from kiro_crew.sel import sel

    denied = await require_owner_for_dashboard_caller(request, "automations.read")
    if denied is not None:
        return denied
    if not await asyncio.to_thread(preview_on, PREVIEW):
        return web.json_response(
            {"error": "The Automations preview is off.", "code": "preview_off"},
            status=404,
        )
    cron_running = _cron_running(request.app.get("state"))
    payload = await asyncio.to_thread(_snapshot, cron_running)
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="automations.read",
        outcome="success",
        source="dashboard",
        resources=f"rows={payload['total']}",
    )
    return web.json_response(payload)


def register(app: web.Application) -> None:
    """Register the Automations route on *app*."""
    app.router.add_get("/api/automations", api_automations)
