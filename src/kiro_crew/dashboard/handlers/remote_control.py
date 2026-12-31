"""``/api/remote-control``: the personal Remote Control setting, its notice, one-click off.

``GET`` reports what the setting asks for, whether this build locks it, whether
the relay is connected now, (``problem``) why config keeps it from starting,
(``stop_reason``) why the relay stopped, and (``restart_needed``) whether only a
restart connects it. ``cannot_host_yet`` is added when a personal Crew on only by
default cannot host yet, and ``edition_tunnel`` when an edition composed its own
tunnel, so the relay never runs here and no restart is offered.

``PUT {"enabled": false}`` is one-click off: it writes an explicit ``false`` (so it
stays off across a restart), answers, and then stops a running relay once the
relay's open requests (this one's answer included) are done, within
:data:`~kiro_crew.remote_control.guard.DRAIN_SECONDS`. Turning off never needs a
restart. The dashboard cannot turn Remote Control on: ``{"enabled": true}`` is
refused with 400 and writes nothing; that is the terminal command's job
(``kirocrew remote-control on``).

Both verbs are owner-only. ``PUT`` is also local-only: a request the Kiro relay
delivered, or one that arrived on the trusted-front port, is refused with 403
(``relay_remote_control_refused``) and audited, even from the owner, because a Crew
turned off from elsewhere can only be turned on again at its machine. ``GET`` still
answers there, with ``relayed: true``, so the card shows the state read-only.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from typing import Any

from aiohttp import web

from kiro_crew.config import live
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
from kiro_crew.dashboard.origin import is_trusted_front_request
from kiro_crew.remote_control import guard as guard_mod
from kiro_crew.remote_control import setting
from kiro_crew.sel import sel
from kiro_crew.tunnel import publish_disabled

logger = logging.getLogger(__name__)

_OPERATION = "remote_control"


async def _view(request: web.Request) -> dict[str, Any]:
    requested = await asyncio.to_thread(setting.requested)
    locked = setting.locked()
    # An edition with its own tunnel never runs the relay: no restart connects it.
    # A locked build already says so.
    edition = not locked and setting.edition_tunnel()
    # Why a requested relay refuses to start, so the card never asks for a restart.
    problem = (
        await asyncio.to_thread(setting.start_problem)
        if requested and not (locked or edition)
        else None
    )
    guard = guard_mod.current_guard()
    connected = connecting = cannot_host_yet = False
    stop_reason = endpoint_id = ""
    # No relay client in this gateway, and none refused at start: the relay was not
    # selected at boot, or the guard stopped it on an off. Only a restart starts one.
    waits = guard is None
    if guard is not None:
        try:
            connected = await guard.connected()
            connecting = not connected and await guard.connecting()
            stop_reason = guard.stop_reason()
            endpoint_id = guard.endpoint_id() if connected else ""
            # A relay client on changed lease settings that pass its check waits too:
            # they are restart-only. So does a start its lease settings refused, once
            # config names ones that pass. A start refused past them (a bind it cannot
            # reach) keeps its error and gets no offer: a restart meets it again.
            waits = await guard.waits_for_restart() or (
                not connected
                and guard.settings_moved()
                and (await guard.running() or guard.refused_on_settings())
            )
            # Someone who ran ``on``, and a team Crew, keep the not-connected line.
            cannot_host_yet = (
                not connected
                and guard.cannot_host_yet()
                and await asyncio.to_thread(setting.personal_by_default)
            )
        except Exception:  # noqa: BLE001 - a status read must not fail the page
            logger.debug("Remote Control connection probe failed", exc_info=True)
    # Config asks for the relay and nothing keeps it from starting (a lock, an
    # edition's own tunnel, a problem, or --no-tunnel, which no restart lifts).
    restart_needed = (
        waits and requested and not (locked or edition or problem or publish_disabled())
    )
    return {
        "requested": requested,
        # This build ignores the setting, so no restart connects (LTS tunnel lock).
        "locked": locked,
        # Connected to the relay, so other devices can reach this Crew. A client
        # that ended in error is not.
        "running": connected,
        # The relay's id for this endpoint, which a relay admin maps a channel to.
        **({"endpoint_id": endpoint_id} if endpoint_id else {}),
        **({"problem": problem} if problem else {}),
        # The relay stopped and does not retry: the Tunnel tile's error.
        **({"stop_reason": stop_reason} if stop_reason else {}),
        # Still starting (waiting for its first host token): it connects on its own,
        # unless a restart is needed to adopt a changed setting, which the card offers.
        "connecting": connecting and not restart_needed,
        # Turned on since this gateway started, off and on again, or a lease setting
        # changed since: only a restart connects it.
        "restart_needed": restart_needed,
        # A personal Crew on only by default that waits on its own sign-in or
        # account: nothing is connected, and the card says what it needs.
        **({"cannot_host_yet": True} if cannot_host_yet else {}),
        # An edition composed its own tunnel, not the relay: the card says this build
        # manages Remote Control, as on a locked build, and offers no restart.
        **({"edition_tunnel": True} if edition else {}),
        # Delivered by the Kiro relay or a trusted front: the card shows the state
        # but no Turn off.
        "relayed": _remote_reason(request) is not None,
    }


def _remote_reason(request: web.Request) -> str | None:
    """What delivered *request* from off this machine, ``None`` for a request at it."""
    if published_relay_caller(request) is not None:
        return "relay"
    if is_trusted_front_request(request):
        return "trusted-front"
    return None


async def api_remote_control_get(request: web.Request) -> web.Response:
    """GET /api/remote-control."""
    denied = await require_owner_dashboard_request(request, _OPERATION)
    if denied is not None:
        return denied
    return web.json_response(await _view(request))


def _audit(request: web.Request, outcome: str, resources: str) -> None:
    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation=_OPERATION,
        outcome=outcome,
        source="dashboard",
        resources=resources,
    )


async def api_remote_control_put(request: web.Request) -> web.Response:
    """PUT /api/remote-control ``{"enabled": false}``: one-click off, nothing else."""
    denied = await require_owner_dashboard_request(request, _OPERATION)
    if denied is not None:
        return denied
    remote = _remote_reason(request)
    if remote is not None:
        _audit(request, "denied", f"enabled=false reason={remote}")
        return web.json_response(
            {
                "error": "Remote Control can only be turned off on the machine running this Crew",
                "code": "relay_remote_control_refused",
            },
            status=403,
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    enabled = body.get("enabled") if isinstance(body, dict) else None
    if enabled is not False:
        return web.json_response(
            {
                "error": "the dashboard can only turn Remote Control off: send enabled=false",
                "code": "invalid_field_value",
            },
            status=400,
        )

    guard = guard_mod.current_guard()
    stopping = False
    # The base write can become visible before an overlay write finishes.
    # Reserve the stop before persistence yields, then drain only on success.
    with guard.reserve_stop() if guard is not None else nullcontext():
        await asyncio.to_thread(setting.turn_off)
        if guard is not None:
            await live.watch().refresh_now()
            guard.stop_after_drain()
            stopping = True
    _audit(request, "allowed", "enabled=false")

    if not stopping:
        return web.json_response(await _view(request))
    # The drain stops the relay within DRAIN_SECONDS, and this answer may be riding
    # it, so it waits on nothing the relay carries: the stored off, and the card
    # re-reads the live state with GET.
    return web.json_response(
        {
            "requested": await asyncio.to_thread(setting.requested),
            "locked": setting.locked(),
            # The stop is committed and bounded.
            "running": False,
            "relayed": False,
        }
    )
