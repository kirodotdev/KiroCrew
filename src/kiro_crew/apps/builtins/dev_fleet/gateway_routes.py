"""Dev Fleet's in-gateway routes: a pod's dashboard token and the release worktree.

Why these run in the GATEWAY process and not in the Dev Fleet backend
=====================================================================

Each needs something only the gateway has. The backend is sandboxed, and so is
everything it spawns: a nested sandbox is denied by design, so its ``npm ci`` / build
children run inside the SAME namespace, and any credential the backend holds is
theirs as well (they can read ``/proc/<pid>/environ`` and every file in it). So both
routes run here, authorised by the OWNER'S OWN REQUEST and refused for every app
principal, Dev Fleet's own token included.

Routes, all under ``/api/apps/dev-fleet/`` (the in-gateway namespace; the sandboxed
backend is reverse-proxied at ``/apps/dev-fleet/api/``):

``POST pod-token``
    Mint a pod's 2h dashboard token for the fleet's Open button. The pod certifies
    only a caller in the gateway's own namespaces, so a mint from the sandboxed
    backend is always refused (``member_owner_token_refused``).
``POST create-release-worktree``
    Check out the newest stable tag at the strict tier with credentials
    bind-masked, which only a gateway-driven spawn gets.
``POST pod-up``, ``pod-restart``, ``pod-down``
    The fleet row's pod buttons, for the machine owner alone. A pod is a user
    service, and Kiro Crew's sandbox does not let a sandboxed process reach the user
    service manager, so the backend cannot start or stop one.
``POST pod-relay``
    The backend's service-manager reads and its pinned teardowns
    (:mod:`~kiro_crew.apps.builtins.dev_fleet.service_manager`), for Dev Fleet's own
    app token: they start nothing and return no credential.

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
import functools
import logging
import os
from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.apps.builtins.dev_fleet import (
    agent_pod_api,
    pod_trust,
    repository,
    runtime,
    service_manager,
)
from kiro_crew.apps.manager import is_app_enabled
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.route_access import UNSTABLE, RouteAccess
from kiro_crew.executors import subprocess_executor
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


async def _page_pod_action(request: web.Request, operation: str, action_name: str) -> web.Response:
    """One fleet-row pod button: body ``{name}``, answered as the backend's route did.

    Runs ``worktree_ops.<action_name>``, the call the agent pod tools make, under the
    same worktree lock, checkout guard and start reservation, and answers its
    ``{ok, error, ...}`` result as the page reads it. Gated on Dev Fleet's host-exec
    grant as well, as the agent pod tools are: a pod runs outside the sandbox.
    """
    refusal = await agent_pod_api.enabled_refusal()
    if refusal is not None:
        return refusal
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    name = body.get("name") if isinstance(body, dict) else None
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
    # Imported on first use, as ``handle_pod_token`` does.
    from kiro_crew.apps.builtins.dev_fleet import worktree_ops

    action = getattr(worktree_ops, action_name)
    result = await agent_pod_api._run_op(functools.partial(action, name))
    if result.get("repo_unavailable"):
        return web.json_response(
            {
                "ok": False,
                "code": "repo_not_configured",
                "error": "Dev Fleet main checkout unavailable: "
                f"{runtime._redact(str(result.get('error') or ''))}",
            },
            status=409,
        )
    _audit(request, operation, result, target=name)
    # The page's Up and Restart never hand back the pod's dashboard token: the Open
    # button gets it from ``pod-token``, whose credential-path refusal (relayed
    # callers, teammates) these routes are not on. The agent tools' answer keeps it.
    for key in _POD_TOKEN_FIELDS:
        result.pop(key, None)
    return web.json_response(result)


#: The fields a pod start's handle carries for its dashboard token.
_POD_TOKEN_FIELDS = ("token", "url", "link_ttl_secs", "session_ttl_secs")


@_require_enabled
@_require_owner_human("dev_fleet_page_pod_up")
async def handle_page_pod_up(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-up — the fleet row's Up, for the dashboard owner.

    Runs here, not in the sandboxed backend: a pod is a user service, and Kiro Crew's
    sandbox does not let a sandboxed process reach the user service manager. Owner
    only, like the pod token: a pod runs its checkout's code outside the sandbox.
    """
    return await _page_pod_action(request, "dev_fleet_pod_up", "_pod_up")


@_require_enabled
@_require_owner_human("dev_fleet_page_pod_restart")
async def handle_page_pod_restart(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-restart — the fleet row's Restart, for the owner."""
    return await _page_pod_action(request, "dev_fleet_pod_restart", "_pod_restart")


@_require_enabled
@_require_owner_human("dev_fleet_page_pod_down")
async def handle_page_pod_down(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-down — the fleet row's Down, for the owner."""
    return await _page_pod_action(request, "dev_fleet_pod_down", "_pod_down")


def _same_path(a: str, b: str) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


async def _reclaim_checkout(
    request: web.Request, args: object
) -> tuple[str | None, web.Response | None]:
    """The gateway's own checkout for a relayed teardown, or the refusal.

    The caller's checkout path is a selector, never the authority: the gateway
    resolves the pod name against its own repository's worktree records (a removed
    checkout's record included), and the teardown then runs against THAT record's
    path, not the caller's. So the app token cannot stop another repository's pod by
    naming its pinned checkout, nor by a link it retargets after this check.
    ``(None, None)`` leaves a malformed body to ``service_manager.run_relayed``.
    """
    name = args.get("name") if isinstance(args, dict) else None
    checkout = args.get("expected_checkout") if isinstance(args, dict) else None
    if not isinstance(name, str) or not isinstance(checkout, str) or "\x00" in checkout:
        return None, None
    refused = await _ensure_repo()
    if refused is not None:
        return None, refused
    try:
        recorded, _err = await repository._find_retained_worktree_path(name)
    except repository.RepoUnavailable:
        recorded = None
    if recorded is None or not await asyncio.to_thread(_same_path, recorded, checkout):
        return None, _deny(
            request,
            "dev_fleet_pod_relay",
            "the checkout is not this fleet's worktree of that name",
            status=403,
            code="not_this_fleets_worktree",
        )
    return recorded, None


@_require_enabled
async def handle_pod_relay(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-relay — run one relayed service-manager call here.

    Body ``{op, args}``; answers ``{ok, value}`` or ``{ok: false, error_type, error}``
    (:func:`service_manager.run_relayed`). The sandboxed backend's pod reads and its
    pinned teardowns need the user service manager, which Kiro Crew's sandbox keeps
    from sandboxed processes, so the backend asks the gateway to run them. Admits Dev
    Fleet's own app token and the dashboard owner. Nothing it runs starts a pod or
    hands back a credential, which is why the app token, readable by the backend's
    build children, may call it; a pod start stays the owner's own request
    (:func:`handle_page_pod_up`).
    """
    if request.get("app") != APP_NAME:
        refused = await require_owner_dashboard_request(request, "dev_fleet_pod_relay")
        if refused is not None:
            return refused
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    op = body.get("op") if isinstance(body, dict) else None
    args = body.get("args") if isinstance(body, dict) else None
    if op == "reclaim":
        recorded, refused = await _reclaim_checkout(request, args)
        if refused is not None:
            return refused
        if recorded is not None and isinstance(args, dict):
            args = {**args, "expected_checkout": recorded}
    cfg = await asyncio.to_thread(runtime._load_cfg)
    if cfg is None:
        return web.json_response(
            {
                "ok": False,
                "code": "pod_config_unavailable",
                "error": "the gateway cannot load the pod configuration",
            },
            status=409,
        )
    try:
        answer = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), service_manager.run_relayed, op, args, cfg
        )
    except service_manager.RelayRefused as exc:
        return _deny(request, "dev_fleet_pod_relay", str(exc), status=400, code="not_relayable")
    if op == "reclaim":
        # The one relayed call that changes anything: a pod stopped and its HOME
        # reclaimed for the checkout the caller removes. Reads are not logged, as the
        # backend's own reads were not: the fleet view polls them.
        target = args.get("name") if isinstance(args, dict) else ""
        value = answer.get("value")
        outcome = value[0] if answer.get("ok") and isinstance(value, list) else "failed"
        _audit(
            request,
            "dev_fleet_pod_reclaim",
            {"ok": outcome == "reclaimed", "error": answer.get("error") or outcome},
            target=str(target or ""),
        )
    return web.json_response(answer)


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


#: The labels of the routes below that the gateway's route table does not hold
#: (``route_access.builtin_labels``): the fleet row's pod buttons, the machine owner's
#: alone, and the pod relay, the sandboxed backend's pod reads and pinned teardown.
ROUTE_ACCESS = {
    ("POST", f"{API_PREFIX}/pod-up"): RouteAccess("dev_fleet.pod.start", UNSTABLE),
    ("POST", f"{API_PREFIX}/pod-restart"): RouteAccess("dev_fleet.pod.restart", UNSTABLE),
    ("POST", f"{API_PREFIX}/pod-down"): RouteAccess("dev_fleet.pod.stop", UNSTABLE),
    ("POST", f"{API_PREFIX}/pod-relay"): RouteAccess("dev_fleet.pod.relay", UNSTABLE),
}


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
    app.router.add_post(f"{API_PREFIX}/pod-up", handle_page_pod_up)
    app.router.add_post(f"{API_PREFIX}/pod-restart", handle_page_pod_restart)
    app.router.add_post(f"{API_PREFIX}/pod-down", handle_page_pod_down)
    app.router.add_post(f"{API_PREFIX}/pod-relay", handle_pod_relay)


__all__ = (
    "API_PREFIX",
    "APP_NAME",
    "handle_create_release_worktree",
    "handle_page_pod_down",
    "handle_page_pod_restart",
    "handle_page_pod_up",
    "handle_pod_relay",
    "handle_pod_token",
    "register_routes",
)
