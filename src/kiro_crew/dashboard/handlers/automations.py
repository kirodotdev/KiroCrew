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
from typing import Any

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


#: The live loop's fields the tab reads, named as the saved row names them.
_LIVE_LOOP_FIELDS = (
    "active",
    "stopped_reason",
    "approval_stalled",
    "waiting_on_person",
    "next_due_ts",
    "last_fire_ts",
)


def _autonudge_loaded(service: Any) -> dict[str, dict[str, Any]] | None:
    """The loops a running AutoNudge service accepted, by id; ``None`` when it
    does not run. Read on the event loop, which is the thread that changes them."""
    from kiro_crew.autonudge_service import event_bridge
    from kiro_crew.autonudge_service.model import is_structured_monitor_loop

    if not _autonudge_running(service):
        return None
    loaded = {}
    for loop in event_bridge.with_watches(service):
        fields = {name: getattr(loop, name) for name in _LIVE_LOOP_FIELDS}
        # As `/api/autonudge` reads it (`paused_for_approval`): a structured
        # monitor's tick never reads the flag and keeps firing, so it is no hold.
        fields["approval_stalled"] = bool(fields["approval_stalled"]) and not (
            is_structured_monitor_loop(loop)
        )
        loaded[loop.id] = fields
    return loaded


def _autonudge_jobs(service: Any) -> list[dict[str, Any]]:
    """The loops the AutoNudge service reads from another store (its bridges'), whether or
    not ``autonudge.json`` loaded: they run on their own store. One carried from a row of
    that file takes the row's place. Read on the event loop."""
    from kiro_crew.autonudge import bridged_loops

    if service is None:
        return []
    fields = ("id", "slot_key", "banner", *_LIVE_LOOP_FIELDS)
    jobs = []
    for loop in bridged_loops(service):
        job = {name: getattr(loop, name) for name in fields}
        monitor = getattr(loop, "monitor", None)
        if monitor is not None:
            # A watch (``event_bridge``) reads as a saved monitor row: its kind and target.
            job["monitor"] = {"kind": monitor.kind, "target": monitor.target}
        jobs.append(job)
    return jobs


def _autonudge_hidden(service: Any) -> list[str]:
    """The ids of the service's own rows no reader shows: one a loop job replaced, whose
    removal has not landed, or one carried to the schedule. Read on the event loop."""
    from kiro_crew.autonudge_service.schedule_bridge import hidden_own

    return hidden_own(service) if service is not None else []


def _heartbeat_running(state: object) -> bool:
    """Whether the heartbeat service runs: the gateway starts it only after memory
    preparation completes, and hands it to the dashboard then."""
    service = getattr(state, "heartbeat_svc", None)
    return bool(service is not None and getattr(service, "running", False))


def _subscriptions_running(service: object) -> bool:
    """Whether the subscription service holds the saved rows: started, and its
    startup read of the store succeeded, as the subscription routes require.
    A store repaired after a failed startup read is loaded only at restart."""
    return bool(
        service is not None
        and getattr(service, "started", False)
        and not getattr(service, "store_unreadable", True)
    )


def _snapshot(live: dict[str, Any]) -> dict:
    """Read every store in one worker-thread call, so the answer is one point in
    time. *live* is what the event loop read off the running services."""
    from kiro_crew.automations_inventory import collect
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.handlers import hooks, resource_subscriptions
    from kiro_crew.memory import workspace_dir

    return collect(
        data_home(),
        workspace_dir(),
        legacy_webhook_token=bool(hooks._legacy_hook_token()),
        subscriptions_running=_subscriptions_running(resource_subscriptions._service()),
        subscriptions_wakes_per_day=getattr(
            resource_subscriptions._service(), "wakes_per_day", None
        ),
        subscriptions_dormant=getattr(resource_subscriptions._service(), "dormant_reasons", dict)(),
        bot_names=_bot_names(),
        **live,
    )


async def api_automations(request: web.Request) -> web.Response:
    """GET /api/automations -- the rows, each store's state, and their total."""
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.edition_locks import preview_on
    from kiro_crew.sel import sel

    # The strict owner gate: an app token, even one granted this path, is not
    # the owner, and the inventory names every person's and app's triggers.
    denied = await require_owner_dashboard_request(request, "automations.read")
    if denied is not None:
        return denied
    if not await asyncio.to_thread(preview_on, PREVIEW):
        return web.json_response(
            {"error": "The Automations preview is off.", "code": "preview_off"},
            status=404,
        )
    from kiro_crew import autonudge

    state = request.app.get("state")
    nudges = autonudge.get_instance()
    live = {
        "cron_running": _cron_running(state),
        "autonudge_running": _autonudge_running(nudges),
        "autonudge_loaded": _autonudge_loaded(nudges),
        "autonudge_jobs": _autonudge_jobs(nudges),
        "autonudge_hidden": _autonudge_hidden(nudges),
        "heartbeat_running": _heartbeat_running(state),
    }
    payload = await asyncio.to_thread(_snapshot, live)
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
