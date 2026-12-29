"""The gateway's live-target routes, under ``/api/gateway/live-target``.

The cutover (:mod:`kiro_crew.gateway_cutover`) points the gateway at another checkout
of its own repository and restarts it into it. These routes are how a page and an app
backend reach it; none names an app, so any app can use them, and none of them is the
restart on its own: the restart is a step of the cutover, under its lock.

``POST /api/gateway/live-target/cutover``
    The cutover, staged cancel and undo: body ``{path, dry_run?, expected_staged?,
    undo?}``, answered with the cutover's own result (``ok``, ``code``, ``error``,
    ``plan``, ``start_id``...). The machine owner's alone: the shared owner gate
    (``require_owner_dashboard_request``) with this path in
    ``teammate_access.is_owner_only_for_teammates``, so a Shared Crew teammate, an app
    token, an internal-secret caller and every other session is refused 403, each
    refusal written as the owner gate's own denial row. An app's page calls it with
    the owner's session, through an exact ``permissions.api`` entry it declares.
``POST /api/gateway/live-target/restore``
    The way back from a cutover: body ``{dry_run?}``. Clears the pointer and the
    service definition a cutover staged and restarts into the build the installer put
    on the host (``gateway_cutover.restore_installed``). The same owner-only gate, audit
    row and single-flight lock as the cutover: it is a cutover to "no live target".
``GET /api/gateway/live-target``
    The pointer state, ``{ok, live, staged, staged_cancel_available, previous,
    live_verified, pinned, restore_restart_pending, restorable, service}``: which checkout
    is live,
    which is staged, the undo target, whether the pointer names any checkout
    (``pinned``), whether a restore is waiting on a manual restart, whether Restore
    installed build has anything to clear (``restorable``), and the gateway as a service (``gateway_service_facts.facts``:
    ``{manager, active, start_id, reason, manual_restart_command}``). Paths, the
    service facts and the generic restart command only, no secret.
``POST`` / ``PUT`` / ``DELETE /api/gateway/live-target/removal-lease``
    A removal lease, held by a process across ``git worktree remove`` so a cutover
    cannot land mid-removal: ``POST {path}`` takes one and answers its capability
    (``{ok, granted, token}``), ``PUT {token}`` renews it (``{ok, renewed}``),
    ``DELETE {token}`` releases it. A lease only delays a cutover, and lapses unless
    renewed.

The pointer and lease routes admit only an app token whose app holds the approved
exact entry for that route (``=/api/gateway/live-target``,
``=/api/gateway/live-target/removal-lease``), its owner's enable recorded
(``core_route_grants.app_holds_exact_entry``). The token middleware has already
admitted the token through an approved entry that matches the path, and a broader
one (``/api``, ``/api/*``) matches too, so each route asks for the exact entry itself.
A dashboard session, a teammate and an internal caller are refused. Every refusal is
written to the security event log, and so is every accepted call.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)
from kiro_crew.platform.context import redact_log_via_context
from kiro_crew.security import redact
from kiro_crew.sel import sel

# The cutover, its lease registry and the grant read are imported where a request
# needs them: these routes are registered on every gateway, and a gateway that never
# serves one pays nothing for the service-manager layer at boot.

logger = logging.getLogger(__name__)

POINTER_PATH = "/api/gateway/live-target"
CUTOVER_PATH = f"{POINTER_PATH}/cutover"
RESTORE_PATH = f"{POINTER_PATH}/restore"
LEASE_PATH = f"{POINTER_PATH}/removal-lease"

CUTOVER_OPERATION = "gateway.live_target.cutover"
RESTORE_OPERATION = "gateway.live_target.restore"
POINTER_OPERATION = "gateway.live_target.read"
LEASE_OPERATION = "gateway.live_target.removal_lease"

#: The most characters a lease path or token may hold.
_MAX_LEASE_FIELD = 4096

#: The most bytes a request body may hold, read before it is decoded. The largest
#: legitimate body is the cutover's: two paths of up to ``_MAX_LEASE_FIELD`` characters,
#: JSON-escaped, and two flags; a lease body is one such field.
_MAX_BODY_BYTES = 32 * 1024


def _caller(request: web.Request) -> str:
    return str(request.get("app") or request.get("user") or request.remote or "unknown")


def _audit(
    request: web.Request, operation: str, outcome: str, *, resources: str = "", error: str = ""
) -> None:
    """One security event log row; a failed write never changes the answer."""
    try:
        sel().log_api_access(
            caller=_caller(request),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources or request.path,
            error=error,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def _refuse(
    request: web.Request, operation: str, code: str, error: str, *, status: int
) -> web.Response:
    _audit(request, operation, "denied", error=error)
    return web.json_response({"ok": False, "code": code, "error": error}, status=status)


async def _exact_app_refusal(
    request: web.Request, operation: str, path: str
) -> web.Response | None:
    """``None`` for an app token whose app holds ``=<path>``, else the audited 403."""
    app = request.get("app")
    if not isinstance(app, str) or not app:
        return _refuse(
            request,
            operation,
            "app_token_required",
            "this route answers an app's own token only",
            status=403,
        )
    from kiro_crew.apps.core_route_grants import app_holds_exact_entry

    try:
        held = await asyncio.to_thread(app_holds_exact_entry, app, path)
    except Exception:  # noqa: BLE001 - a grant that cannot be read holds nothing
        logger.warning("could not read %s's exact entry for %s", app, path, exc_info=True)
        held = False
    if not held:
        return _refuse(
            request,
            operation,
            "exact_entry_required",
            f"app {app!r} does not hold the approved permissions.api entry '={path}'",
            status=403,
        )
    return None


def _bad_request(request: web.Request, operation: str, code: str, error: str) -> web.Response:
    return _refuse(request, operation, code, error, status=400)


async def api_gateway_cutover(request: web.Request) -> web.Response:
    """POST /api/gateway/live-target/cutover — body ``{path, dry_run?, expected_staged?, undo?}``."""
    refused = await require_owner_dashboard_request(request, CUTOVER_OPERATION)
    if refused is not None:
        return refused
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None:
        _audit(request, CUTOVER_OPERATION, "denied", error="the request body is not a JSON object")
        return err
    assert body is not None
    path = body.get("path")
    if not isinstance(path, str) or not path:
        return _bad_request(
            request, CUTOVER_OPERATION, "invalid_path", "'path' must be a non-empty string"
        )
    dry_run = body.get("dry_run")
    if dry_run is not None and not isinstance(dry_run, bool):
        return _bad_request(
            request, CUTOVER_OPERATION, "invalid_dry_run", "dry_run must be a boolean"
        )
    undo = body.get("undo")
    if undo is not None and not isinstance(undo, bool):
        return _bad_request(request, CUTOVER_OPERATION, "invalid_undo", "undo must be a boolean")
    expected_staged = body.get("expected_staged")
    if expected_staged is not None and (
        not isinstance(expected_staged, str) or not expected_staged or "\x00" in expected_staged
    ):
        return _bad_request(
            request,
            CUTOVER_OPERATION,
            "invalid_expected_staged",
            "expected_staged must be a non-empty string without NUL bytes",
        )
    if undo is True and expected_staged is not None:
        return _bad_request(
            request,
            CUTOVER_OPERATION,
            "undo_conflicts_with_expected_staged",
            "undo and expected_staged are mutually exclusive",
        )
    result = await run_cutover(
        path,
        dry_run=dry_run is True,
        expected_staged=expected_staged,
        undo=undo is True,
        caller=_caller(request),
    )
    return web.json_response(result)


async def run_cutover(
    path: str,
    *,
    dry_run: bool,
    expected_staged: str | None,
    undo: bool,
    caller: str,
    actor_words: str = "",
) -> dict:
    """Run the cutover and write its audit row: the route's, and an owner action's.

    *caller* is the row's caller; *actor_words* (an owner action's ``via= session= app=
    tool=``) end its resources.
    """
    from kiro_crew.gateway_cutover import cutover, target

    # Read before the cutover, which can hand this process to its restart: the row names
    # the repository the target belongs to (its git common directory), not just the path.
    repository = await target.repository_of(path)
    result = await cutover.make_live(path, dry_run, expected_staged=expected_staged, undo=undo)
    ok = bool(result.get("ok"))
    # A dry run changes nothing, so its row says it planned rather than succeeded.
    outcome = ("planned" if dry_run else "success") if ok else "denied"
    # A gate-side audit line: the context's redactor, so a loaded companion's pass runs too.
    resources = redact_log_via_context(f"{path} repository={repository or 'unknown'}")
    try:
        sel().log_api_access(
            caller=caller,
            operation=CUTOVER_OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=f"{resources} {actor_words}".rstrip(),
            error=(
                ""
                if ok
                else redact_log_via_context(f"{result.get('code', '')}: {result.get('error', '')}")
            ),
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for %s failed", CUTOVER_OPERATION, exc_info=True)
    return result


async def api_gateway_restore(request: web.Request) -> web.Response:
    """POST /api/gateway/live-target/restore — body ``{dry_run?}``."""
    refused = await require_owner_dashboard_request(request, RESTORE_OPERATION)
    if refused is not None:
        return refused
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None:
        _audit(request, RESTORE_OPERATION, "denied", error="the request body is not a JSON object")
        return err
    assert body is not None
    dry_run = body.get("dry_run")
    if dry_run is not None and not isinstance(dry_run, bool):
        return _bad_request(
            request, RESTORE_OPERATION, "invalid_dry_run", "dry_run must be a boolean"
        )
    from kiro_crew.gateway_cutover import restore_installed

    result = await restore_installed._restore_installed(dry_run is True)
    ok = bool(result.get("ok"))
    outcome = ("planned" if dry_run is True else "success") if ok else "denied"
    _audit(
        request,
        RESTORE_OPERATION,
        outcome,
        error="" if ok else redact(f"{result.get('code', '')}: {result.get('error', '')}"),
    )
    return web.json_response(result)


async def api_gateway_live_target(request: web.Request) -> web.Response:
    """GET /api/gateway/live-target — the pointer state and the service facts.

    ``?fresh=1`` skips the pointer caches only. The service facts are always the
    cached ones, so no caller can make a read spawn more than their caches do.
    """
    refused = await _exact_app_refusal(request, POINTER_OPERATION, POINTER_PATH)
    if refused is not None:
        return refused
    from kiro_crew import gateway_service_facts
    from kiro_crew.gateway_cutover import cutover

    fresh = request.query.get("fresh", "") in ("1", "true", "yes")
    state = await cutover.pointer_state(fresh=fresh)
    service = await gateway_service_facts.facts()
    _audit(request, POINTER_OPERATION, "read")
    return web.json_response(
        {
            "ok": True,
            "live": state.live,
            "staged": state.staged,
            "staged_cancel_available": state.staged_cancel_available,
            "previous": state.previous,
            "live_verified": state.live_verified,
            "pinned": state.pinned,
            "restore_restart_pending": state.restore_restart_pending,
            "restorable": state.restorable,
            "service": service,
        }
    )


async def _lease_field(request: web.Request, key: str) -> tuple[str | None, web.Response | None]:
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None:
        _audit(request, LEASE_OPERATION, "denied", error="the request body is not a JSON object")
        return None, err
    assert body is not None
    value = body.get(key)
    if not isinstance(value, str) or not value or "\x00" in value or len(value) > _MAX_LEASE_FIELD:
        return None, _bad_request(
            request,
            LEASE_OPERATION,
            f"invalid_{key}",
            f"'{key}' must be a non-empty string without NUL bytes",
        )
    return value, None


async def api_gateway_removal_lease_take(request: web.Request) -> web.Response:
    """POST /api/gateway/live-target/removal-lease — ``{path}``; ``{ok, granted, token}``.

    Refused (``granted: false``, a normal answer) while a cutover is in flight or has
    committed, while a start from that checkout runs here, and at the cap on
    outstanding leases. The token is the capability that renews or releases it.
    """
    refused = await _exact_app_refusal(request, LEASE_OPERATION, LEASE_PATH)
    if refused is not None:
        return refused
    path, err = await _lease_field(request, "path")
    if err is not None:
        return err
    assert path is not None
    from kiro_crew.gateway_cutover import cutover

    token = cutover.acquire_removal_lease(path)
    _audit(
        request,
        LEASE_OPERATION,
        "granted" if token is not None else "refused",
        resources=redact(path),
    )
    return web.json_response({"ok": True, "granted": token is not None, "token": token})


async def api_gateway_removal_lease_renew(request: web.Request) -> web.Response:
    """PUT /api/gateway/live-target/removal-lease — ``{token}``; ``{ok, renewed}``.

    ``renewed: false`` once the lease is gone (it lapsed, or the gateway restarted):
    the holder must not start a removal it has not started.
    """
    refused = await _exact_app_refusal(request, LEASE_OPERATION, LEASE_PATH)
    if refused is not None:
        return refused
    token, err = await _lease_field(request, "token")
    if err is not None:
        return err
    assert token is not None
    from kiro_crew.gateway_cutover import leases

    renewed = leases.renew_removal_lease(token)
    # The token is the capability: never written to the log.
    _audit(request, LEASE_OPERATION, "renewed" if renewed else "lapsed")
    return web.json_response({"ok": True, "renewed": renewed})


async def api_gateway_removal_lease_release(request: web.Request) -> web.Response:
    """DELETE /api/gateway/live-target/removal-lease — ``{token}``. Idempotent; a token
    that names no lease is a no-op, never a way to find one."""
    refused = await _exact_app_refusal(request, LEASE_OPERATION, LEASE_PATH)
    if refused is not None:
        return refused
    token, err = await _lease_field(request, "token")
    if err is not None:
        return err
    assert token is not None
    from kiro_crew.gateway_cutover import leases

    leases.release_removal_lease(token)
    _audit(request, LEASE_OPERATION, "released")
    return web.json_response({"ok": True})


def register(app: web.Application) -> None:
    """Register the live-target routes."""
    app.router.add_post(CUTOVER_PATH, api_gateway_cutover)
    app.router.add_post(RESTORE_PATH, api_gateway_restore)
    app.router.add_get(POINTER_PATH, api_gateway_live_target)
    app.router.add_post(LEASE_PATH, api_gateway_removal_lease_take)
    app.router.add_put(LEASE_PATH, api_gateway_removal_lease_renew)
    app.router.add_delete(LEASE_PATH, api_gateway_removal_lease_release)


__all__ = (
    "CUTOVER_PATH",
    "LEASE_PATH",
    "POINTER_PATH",
    "RESTORE_PATH",
    "api_gateway_cutover",
    "api_gateway_live_target",
    "api_gateway_removal_lease_release",
    "api_gateway_removal_lease_renew",
    "api_gateway_removal_lease_take",
    "api_gateway_restore",
    "register",
)
