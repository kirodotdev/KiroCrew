"""The owner pauses, narrows and resumes a grant made through local authorization.

Handlers for ``PATCH /v1/crew/owner/grants/{grant_id}`` and
``POST /v1/crew/owner/grants/{grant_id}/resume``. They are served only through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route`, and each first requires the
host owner as the other grant routes do (``crew_api_grant_requests``): a Shared Crew
teammate and an app credential cannot pause, narrow or resume any grant, the app's
own included.

The update takes ``status: paused``, ``bots`` and ``entitlements``, each of which may
only take something away, and ``rate_limit_per_minute``, the grant's requests a minute
from 1 to ``crew_api_auth.REQUESTS_PER_MINUTE``, the number a grant gets until the owner
lowers it, so even setting it back gives no more than the consent did. An installed
App's grant takes only ``status`` and ``rate_limit_per_minute``: its Bots follow the
App's page, and a resume of one paused because the App is off is 409. The other fields of the contract's
``UpdateGrantRequest`` are not served, and a body with any of them is 422 with nothing
changed. A pause is written and synced first, then the grant's running turns are
stopped as a revoke stops them, with no lock of the grant record held; while it lasts
``crew_api_auth`` refuses the grant's credential ``grant_paused``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import remote_woken
from kiro_crew.dashboard.crew_api_grant_requests import (
    _UNAVAILABLE,
    _error,
    _grant,
    _host_owner_refusal,
    _json_body,
)
from kiro_crew.dashboard.crew_api_response_cancel import (
    stop_ended_grant_turns_after,
    stop_turns_if_ended,
    stop_turns_of_grant,
)
from kiro_crew.dashboard.local_authorization_damaged import GrantDamaged

logger = logging.getLogger(__name__)

UPDATE_OPERATION: Final = "crew_api.grants.update"
RESUME_OPERATION: Final = "crew_api.grants.resume"
#: The ``UpdateGrantRequest`` fields this gateway serves.
SERVED_FIELDS: Final = frozenset(
    {"status", "bots", "entitlements", la.RATE_LIMIT, "workspace_roots"}
)
#: The ones the contract defines that are not served yet: each answers 422.
NOT_SERVED_FIELDS: Final = frozenset({"quota", "wake_limits", "monitor", "notify_per_hour"})

#: The 409 a resume gets for an installed App's grant paused because the App is off.
APP_OFF: Final = la.PAUSED_BY_APP_OFF

_NOT_FOUND = (404, "not_found", "no such grant, or it has been revoked or has expired")


def _read_update(
    body: Any,
) -> tuple[bool, list[str] | None, list[str] | None, int | None, list[str] | None] | web.Response:
    """``(pause, bots, entitlements, rate limit, work folders)`` from an update's body, or the 400 or
    422 that refuses it."""
    if not isinstance(body, dict) or not body:
        return _error(400, "invalid_request", "the body must be an object with a field")
    unknown = set(body) - SERVED_FIELDS - NOT_SERVED_FIELDS
    if unknown:
        return _error(400, "invalid_request", f"unknown field: {sorted(unknown)[0]}")
    unserved = set(body) & NOT_SERVED_FIELDS
    if unserved:
        return _error(
            422,
            "capability_unavailable",
            f"{sorted(unserved)[0]} is not served yet; the grant was not changed",
        )
    if "status" in body and body["status"] != la.PAUSED:
        return _error(
            400, "invalid_request", "status can only be paused; resume with POST .../resume"
        )
    bots: list[str] | None = None
    if "bots" in body:
        given = body["bots"]
        ids = given.get("ids") if isinstance(given, dict) and set(given) == {"ids"} else None
        if not (isinstance(ids, list) and all(isinstance(b, str) for b in ids)):
            return _error(400, "invalid_request", "bots must be an object with a list of ids")
        try:
            la.validate_bots(ids)
        except la.AuthError as exc:
            return _error(400, exc.error, exc.description)
        bots = ids
    entitlements: list[str] | None = None
    if "entitlements" in body:
        given = body["entitlements"]
        if not (isinstance(given, list) and all(isinstance(e, str) for e in given)):
            return _error(400, "invalid_request", "entitlements must be a list of strings")
        entitlements = given
    rate: int | None = None
    if la.RATE_LIMIT in body:
        given = body[la.RATE_LIMIT]
        # JSON Schema's integer type accepts 3.0; store it as the int the grant reads.
        rate = int(given) if isinstance(given, float) and given.is_integer() else given
        most = crew_api_auth.REQUESTS_PER_MINUTE
        if isinstance(rate, bool) or not isinstance(rate, int) or not 1 <= rate <= most:
            return _error(
                400, "invalid_request", f"{la.RATE_LIMIT} must be a whole number from 1 to {most}"
            )
    roots: list[str] | None = None
    if "workspace_roots" in body:
        given = body["workspace_roots"]
        if not (isinstance(given, list) and all(isinstance(r, str) for r in given)):
            return _error(400, "invalid_request", "workspace_roots must be a list of strings")
        roots = given
    return "status" in body, bots, entitlements, rate, roots


def _unavailable(exc: Exception) -> tuple[int, str, str]:
    """The 503 of a change that failed; for a damaged grant it says what the owner can do."""
    status, code, message = _UNAVAILABLE
    return status, code, str(exc) if isinstance(exc, GrantDamaged) else message


async def update_grant(request: web.Request) -> web.Response:
    """Pause a grant, drop some of its Bots or entitlements, or set its requests a
    minute. Raising anything past what the consent gave is refused."""
    if (denied := await _host_owner_refusal(request, UPDATE_OPERATION)) is not None:
        return denied
    body, too_large = await _json_body(request)
    if too_large is not None:
        return too_large
    read = _read_update(body)
    if isinstance(read, web.Response):
        return read
    pause, bots, entitlements, rate, roots = read
    grant_id = request.match_info["grant_id"]
    # Token auth set this subject; _host_owner_refusal proved it is the host owner's.
    subject = str(request["user"])
    try:
        changed = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().update(
                grant_id,
                pause=pause,
                bots=bots,
                entitlements=entitlements,
                rate_limit=rate,
                workspace_roots=roots,
                caller=subject,
            )
        )
    except la.EntitlementsNotHeld:
        return _error(
            422,
            "entitlement_not_held",
            "entitlements can only be removed; adding one needs a new consent",
        )
    except la.BotsNotHeld:
        return _error(
            403, "insufficient_scope", "bots can only be removed; adding one needs a new consent"
        )
    except la.RootsNotHeld:
        return _error(
            403,
            "insufficient_scope",
            "workspace_roots can only be removed; adding one needs a new consent",
        )
    except la.InstalledGrantField:
        return _error(
            422,
            "capability_unavailable",
            "an installed App's Bots, entitlements and work folder follow the App; the grant was "
            "not changed",
        )
    except la.RemoteGrantField:
        return _error(
            422,
            "capability_unavailable",
            "an owner_remote grant takes no bots, entitlements or workspace_roots; it was not "
            "changed. Pause or revoke it to stop it",
        )
    except Exception as exc:
        # The record cannot be read or written, or the audit row failed. A pause that
        # failed after its write is on record, and asking again would not be a new one.
        if pause:
            await stop_turns_if_ended(request, grant_id)
        return _error(*_unavailable(exc))
    if changed is None:
        return _error(*_NOT_FOUND)
    view, newly_paused = changed
    if newly_paused:
        # The pause is written and the record's lock let go; a turn the grant starts
        # from here finds no Bot it may run (``bots_a_turn_may_run``).
        try:
            remote_woken.grant_ended(request.app.get("state"), grant_id, remote_woken.PAUSED)
            await stop_turns_of_grant(request, grant_id)
        except Exception:  # noqa: BLE001 - the pause itself has been written and audited
            logger.warning("could not stop the turns of a paused local grant", exc_info=True)
    elif bots is not None or roots is not None:
        # A background turn with a Bot or in a folder the grant just lost ends now, not
        # at its lease.
        await stop_ended_grant_turns_after(request.app.get("state"), "grant update", request)
    return web.json_response(_grant(view))


async def resume_grant(request: web.Request) -> web.Response:
    """A paused grant goes back to active; an active one is answered as it is."""
    if (denied := await _host_owner_refusal(request, RESUME_OPERATION)) is not None:
        return denied
    grant_id = request.match_info["grant_id"]
    subject = str(request["user"])
    try:
        await asyncio.to_thread(remote_woken.keep_end, grant_id)
        view = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().resume(grant_id, caller=subject)
        )
    except la.PausedByAppOff:
        return _error(409, APP_OFF, "the App is turned off; turn it on to resume its grant")
    except Exception as exc:
        return _error(*_unavailable(exc))
    if view is None:
        return _error(*_NOT_FOUND)
    return web.json_response(_grant(view))
