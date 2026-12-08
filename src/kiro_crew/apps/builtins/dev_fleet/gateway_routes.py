"""Dev Fleet's in-gateway routes: a pod's dashboard token and the release worktree.

Why these run in the GATEWAY process and not in the Dev Fleet backend
=====================================================================

Each needs something only the gateway has. The backend is sandboxed, and so is
everything it spawns: a nested sandbox is denied by design, so its ``npm ci`` / build
children run inside the SAME namespace, and any credential the backend holds is
theirs as well (they can read ``/proc/<pid>/environ`` and every file in it). So both
routes run here, authorised by the OWNER'S OWN REQUEST and refused for every app
principal, Dev Fleet's own token included.

Routes, both under ``/api/apps/dev-fleet/`` (the in-gateway namespace; the sandboxed
backend is reverse-proxied at ``/apps/dev-fleet/api/``):

``POST pod-token``
    Mint a pod's 2h dashboard token for the fleet's Open button. The pod certifies
    only a caller in the gateway's own namespaces, so a mint from the sandboxed
    backend is always refused (``member_owner_token_refused``).
``POST create-release-worktree``
    Check out the newest stable tag at the strict tier with credentials
    bind-masked, which only a gateway-driven spawn gets.

The live-target cutover, the pointer state and the removal leases are core's
generic routes under ``/api/gateway/live-target``
(:mod:`kiro_crew.dashboard.handlers.gateway_cutover`), and the restart is the dashboard's own ``POST /api/restart``: the page calls them
through the exact ``permissions.api`` entries its manifest declares, and the backend
reaches the pointer and the lease routes with its app token
(:mod:`~kiro_crew.apps.builtins.dev_fleet.pointer_broker`).

Registered at gateway startup by the ``BUILTIN_NAMES`` loop in
``dashboard/routes/system.py`` (``_mod.register_routes(app)``), so every handler
checks the app's enabled state itself, like every other builtin.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.apps.builtins.dev_fleet import pod_trust, repository, runtime
from kiro_crew.apps.manager import is_app_enabled
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)
from kiro_crew.sel import sel

logger = logging.getLogger("kirocrew.app.dev-fleet.gateway")

APP_NAME = "dev-fleet"
API_PREFIX = f"/api/apps/{APP_NAME}"

_Handler = Callable[[web.Request], Awaitable[web.Response]]


def _caller(request: web.Request) -> str:
    return str(request.get("app") or request.get("user") or request.remote or "unknown")


def _deny(
    request: web.Request, operation: str, error: str, *, status: int, code: str = "forbidden"
) -> web.Response:
    sel().log_api_access(
        caller=_caller(request),
        operation=operation,
        outcome="denied",
        source="dev_fleet_gateway",
        resources=request.path,
        error=error,
    )
    return web.json_response({"ok": False, "code": code, "error": error}, status=status)


def _require_enabled(handler: _Handler) -> _Handler:
    """Same shape as every other builtin: a disabled app has no live routes.

    ``is_app_enabled`` is a synchronous ``installed.json`` read, so it runs off the
    loop (``asyncio.to_thread``), as the sibling builtins do — a data home on a slow
    filesystem must not stall every other request behind an enablement check.
    """

    async def _wrapped(request: web.Request) -> web.Response:
        if not await asyncio.to_thread(is_app_enabled, APP_NAME):
            # The same audited refusal every other denial on these routes takes: a
            # request that reaches a registered route while the app is disabled is a
            # refused access, and the SEL record is what says so afterwards.
            return _deny(
                request,
                "dev_fleet_gateway_route_disabled",
                "app not enabled",
                status=404,
                code="app_not_enabled",
            )
        return await handler(request)

    _wrapped.__name__ = handler.__name__
    return _wrapped


def _require_owner_human(operation: str) -> Callable[[_Handler], _Handler]:
    """The write gate: the dashboard OWNER, on a request that is not an app's.

    ``request["app"]`` is set by the token middleware on every authenticated path
    (``""`` for a dashboard user, the app name for an app token). It is checked
    FIRST and separately from the owner check, so the refusal names the actual
    reason: an app token — Dev Fleet's own included — must never mint a pod token or
    drive a strict checkout, because that token is readable by every build child in
    the backend's namespace.
    """

    def _decorate(handler: _Handler) -> _Handler:
        async def _wrapped(request: web.Request) -> web.Response:
            if request.get("app"):
                return _deny(
                    request,
                    operation,
                    "this is a dashboard-owner action; an app token cannot perform it",
                    status=403,
                )
            refused = await require_owner_dashboard_request(request, operation)
            if refused is not None:
                return refused
            return await handler(request)

        _wrapped.__name__ = handler.__name__
        return _wrapped

    return _decorate


async def _ensure_repo() -> web.Response | None:
    """Run Dev Fleet's main-checkout discovery once in this process.

    Both routes resolve a worktree against the discovered set, which the backend
    resolves at ITS startup; the gateway resolves it lazily here, on first use, so a
    host that never opens Dev Fleet pays nothing.
    """
    try:
        await repository.ensure_main_repo_discovered()
    except Exception as exc:  # noqa: BLE001 — discovery must surface, not 500
        logger.warning("dev-fleet: main checkout discovery failed: %s", exc)
        return web.json_response(
            {
                "ok": False,
                "code": "repo_not_configured",
                "error": f"Dev Fleet main checkout unavailable: {runtime._redact(str(exc))}",
            },
            status=409,
        )
    return None


#: Same bound ``agent_pod_api`` applies to a pod name from a caller.
_MAX_POD_NAME_LEN = 200


@_require_enabled
@_require_owner_human("dev_fleet_pod_token")
async def handle_pod_token(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-token — body ``{name}``; answers ``{ok, token, url}``.

    Mints a pod's 2h dashboard token for the fleet row's Open button. It runs here
    because the pod's ``/api/token/local`` certifies only a caller sharing the pod
    gateway's user + mount namespaces, and the sandboxed backend does not, so a mint
    from there is always refused (``member_owner_token_refused``).

    OWNER-ONLY and refused for every app principal, Dev Fleet's own included: that
    token is readable by every build child in the backend's namespace, and a pod
    runs outside the sandbox, so a backend-token mint would hand a build child a
    credential for code it cannot otherwise reach.
    """
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    name = body.get("name")
    if not isinstance(name, str) or not name or "\x00" in name or len(name) > _MAX_POD_NAME_LEN:
        return web.json_response(
            {
                "ok": False,
                "code": "invalid_name",
                "error": f"'name' must be a non-empty string of at most "
                f"{_MAX_POD_NAME_LEN} characters without NUL bytes",
            },
            status=400,
        )
    refused = await _ensure_repo()
    if refused is not None:
        return refused
    # Imported on first use, as ``agent_pod_api`` does: ``worktree_ops`` pulls in the
    # frontend build, dependency sync and sandbox layers, which every gateway would
    # otherwise pay for at startup for an app that is off by default.
    from kiro_crew.apps.builtins.dev_fleet import worktree_ops

    try:
        result = await worktree_ops._pod_token(name)
    except repository.RepoUnavailable as exc:
        return web.json_response(
            {
                "ok": False,
                "code": "repo_not_configured",
                "error": f"Dev Fleet main checkout unavailable: {runtime._redact(str(exc))}",
            },
            status=409,
        )
    # ``_audit`` records the outcome and the redacted error only, never the token.
    _audit(request, "dev_fleet_pod_token", result, target=name)
    return web.json_response(result)


#: Result ``code``s that are a 503 (no OS sandbox backend, so a step did not run)
#: rather than a 409 the caller can act on. The action answers ``sandbox_unavailable``
#: whichever step met the missing backend -- a network read, the fetch or a strict
#: local step. Everything else it emits -- unpublished, unresolved, path_exists,
#: name_taken, bad_dest, filter_declared, partial_clone, fetch_failed, provenance_mismatch,
#: git_failed -- is a 409: a state the operator can change (publish a release, remove
#: the tree, hydrate the clone) rather than a failure of this request's own machinery.
_CREATE_WORKTREE_503_CODES = frozenset({"sandbox_unavailable"})


@_require_enabled
@_require_owner_human("dev_fleet_create_release_worktree")
async def handle_create_release_worktree(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/create-release-worktree — no body.

    Create ``release-channel-stable`` as a sibling worktree detached at the newest
    stable release the remote advertises. OWNER-ONLY and refused for every app
    principal, Dev Fleet's own included: the checkout reads the repository's own
    ``.git/config`` and follows ``include.path``, so it must run at the strict tier
    with credentials bind-masked, which only a gateway-driven spawn gets -- a
    ``mode="strict"`` spawn from inside the sandboxed backend is a nested passthrough
    that masks no files. An app token is readable by every build child in that
    backend's namespace, so it must never drive this.

    The server resolves the tag, its advertised commit, and the destination path
    itself -- the request carries nothing an attacker could steer.
    """
    refused = await _ensure_repo()
    if refused is not None:
        return refused
    # Imported on first use, like ``handle_pod_token``: ``release_worktree`` pulls in
    # the dashboard checkout helpers and the sandbox layer, which a gateway running an
    # app that is off by default should not pay for at startup.
    from kiro_crew.apps.builtins.dev_fleet import release_worktree

    try:
        result = await release_worktree.create_release_worktree()
    except repository.RepoUnavailable as exc:
        return web.json_response(
            {
                "ok": False,
                "code": "repo_not_configured",
                "error": f"Dev Fleet main checkout unavailable: {runtime._redact(str(exc))}",
            },
            status=409,
        )
    except asyncio.CancelledError:
        # A gateway restart or shutdown cancels this handler, and the checkout settles
        # before the cancellation lands (`_run_uninterruptible`), so the tree can exist
        # with no reply sent. The request is recorded before the cancellation propagates.
        _audit(
            request,
            "dev_fleet_create_release_worktree",
            {"error": "cancelled before a result was returned; the worktree may exist"},
            target=release_worktree.WORKTREE_NAME,
            outcome="cancelled",
        )
        raise
    _audit(request, "dev_fleet_create_release_worktree", result, target=str(result.get("ref", "")))
    if result.get("ok"):
        return web.json_response(result)
    status = 503 if result.get("code") in _CREATE_WORKTREE_503_CODES else 409
    return web.json_response(
        {"ok": False, "code": result.get("code"), "error": result.get("error")}, status=status
    )


def _audit(
    request: web.Request,
    operation: str,
    result: dict[str, Any],
    *,
    target: str,
    outcome: str | None = None,
) -> None:
    """One SEL record per mutation, mirroring the backend's ``_audited`` decorator.

    ``outcome`` replaces the success/denied reading of ``result`` for a request that
    ended without one (``cancelled``).
    """
    ok = bool(result.get("ok"))
    try:
        sel().log_api_access(
            caller=_caller(request),
            operation=operation,
            outcome=outcome or ("success" if ok else "denied"),
            source="dev_fleet_gateway",
            resources=runtime._redact(target) if target else "",
            error="" if ok else runtime._redact(str(result.get("error") or "")),
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


#: The startup adoption task, held so it is not collected while it runs.
_ADOPT_TASKS: set[asyncio.Task] = set()


async def _adopt_pod_trust_baseline(app: web.Application) -> None:
    """``on_startup``: run :func:`pod_trust.adopt_existing` without holding up boot."""
    task = asyncio.get_running_loop().create_task(pod_trust.adopt_existing())
    _ADOPT_TASKS.add(task)
    task.add_done_callback(_ADOPT_TASKS.discard)


def register_routes(app: web.Application) -> None:
    """Register this app's in-gateway routes (``_mod.register_routes(app)`` contract)."""
    # Runs at every gateway start, before Dev Fleet can be turned on in this process:
    # the empty pod trust record it leaves is how a later first enable is told apart
    # from an upgrade. An upgraded host records its checkout once the gateway serves,
    # so a dashboard Up (run in the sandboxed backend, which cannot write the record)
    # finds it without an agent pod call first.
    pod_trust.mark_fresh_baseline()
    app.on_startup.append(_adopt_pod_trust_baseline)
    app.router.add_post(f"{API_PREFIX}/pod-token", handle_pod_token)
    app.router.add_post(f"{API_PREFIX}/create-release-worktree", handle_create_release_worktree)


__all__ = (
    "API_PREFIX",
    "APP_NAME",
    "handle_create_release_worktree",
    "handle_pod_token",
    "register_routes",
)
