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
    Mint a pod's 2h dashboard token for the fleet's Open button, through the
    gateway's ``ctx.pods.mint_token``, for the machine owner alone. The pod certifies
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
    The backend's pod reads and its pinned stops (``pod_cli.relayable``), for Dev
    Fleet's own app token: they start nothing and return no credential, and a pod's
    log is redacted before it is answered. A stop runs
    only for this fleet's own worktree record of the pod's name, against that
    record's path, and a log read only for a pod name such a record names
    (``403 not_this_fleets_worktree`` otherwise).

The live-target cutover, the pointer state and the removal leases are Kiro Crew's own
routes under ``/api/gateway/live-target`` (App Kit seam level 34), and the restart is
its ``POST /api/restart``: the page calls them through the exact ``permissions.api``
entries ``app.json`` declares, and the backend reaches the pointer and the lease
routes with its app token (``pointer_broker.py``).

Served through ``backend.hooks.routes`` (``gateway_hooks.py``), so every handler
checks the app's enabled state itself, like every other built-in did. The enabled
state, the owner gate and the audit rows are the app context's (``_host``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.apps.builtins.dev_fleet import (
    agent_pod_api,
    pod_cli,
    pod_trust,
    pods_seam,
    repository,
    runtime,
)
from kiro_crew.apps.builtins.dev_fleet._host import audit, is_enabled, require_owner
from kiro_crew.dashboard.handlers._shared import read_bounded_json

logger = logging.getLogger("kirocrew.app.dev-fleet.gateway")

APP_NAME = "dev-fleet"
API_PREFIX = f"/api/apps/{APP_NAME}"

_Handler = Callable[[web.Request], Awaitable[web.Response]]

#: What an app token is told: these routes are the dashboard owner's alone.
_APP_TOKEN_REFUSAL = "this is a dashboard-owner action; an app token cannot perform it"


def _deny(
    request: web.Request, operation: str, error: str, *, status: int, code: str = "forbidden"
) -> web.Response:
    audit(operation, "denied", resources=request.path, error=error)
    return web.json_response({"ok": False, "code": code, "error": error}, status=status)


def _require_enabled(handler: _Handler) -> _Handler:
    """Same shape as every other builtin: a disabled app has no live routes.

    ``is_enabled`` is a synchronous ``installed.json`` read, so it runs off the
    loop (``asyncio.to_thread``), as the sibling builtins do — a data home on a slow
    filesystem must not stall every other request behind an enablement check.
    """

    async def _wrapped(request: web.Request) -> web.Response:
        if not await asyncio.to_thread(is_enabled):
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

    The context's ``require_owner`` decides, and audits the denial: it admits the
    dashboard owner and refuses every app token, Dev Fleet's own included. An app
    token must never mint a pod token or drive a strict checkout, because that token
    is readable by every build child in the backend's namespace. ``request["app"]``,
    which the token middleware sets on every authenticated path (``""`` for a
    dashboard user, the app name for an app token), only picks the wording of the
    refusal, so an app token is told the actual reason.
    """

    def _decorate(handler: _Handler) -> _Handler:
        async def _wrapped(request: web.Request) -> web.Response:
            refused = await require_owner(request, operation)
            if refused is None:
                return await handler(request)
            if request.get("app"):
                return web.json_response(
                    {"ok": False, "code": "forbidden", "error": _APP_TOKEN_REFUSAL}, status=403
                )
            return refused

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

    Mints a pod's 2h dashboard token for the fleet row's Open button, through
    ``ctx.pods.mint_token`` (``worktree_ops._pod_token``). It runs here because the
    pod's ``/api/token/local`` certifies only a caller sharing the pod gateway's user +
    mount namespaces, and the sandboxed backend does not, so a mint from there is
    always refused (``member_owner_token_refused``).

    OWNER-ONLY and refused for every app principal, Dev Fleet's own included: that
    token is readable by every build child in the backend's namespace, and a pod
    runs outside the sandbox, so a backend-token mint would hand a build child a
    credential for code it cannot otherwise reach. The seam gates the request again
    and mints for the machine owner alone, so a Shared Crew member who is not the host
    owner is refused too. A refusal of the seam answers with the status
    :mod:`pods_seam` gives its code.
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
        result = await worktree_ops._pod_token(name, request)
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
    _audit("dev_fleet_pod_token", result, target=name)
    code = result.get("refused")
    if not result.get("ok") and isinstance(code, str):
        return web.json_response(
            {"ok": False, "code": code, "error": str(result.get("error") or "")},
            status=pods_seam.status(code),
        )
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
            "dev_fleet_create_release_worktree",
            {"error": "cancelled before a result was returned; the worktree may exist"},
            target=release_worktree.WORKTREE_NAME,
            outcome="cancelled",
        )
        raise
    _audit("dev_fleet_create_release_worktree", result, target=str(result.get("ref", "")))
    if result.get("ok"):
        return web.json_response(result)
    status = 503 if result.get("code") in _CREATE_WORKTREE_503_CODES else 409
    return web.json_response(
        {"ok": False, "code": result.get("code"), "error": result.get("error")}, status=status
    )


async def _page_pod_action(
    request: web.Request, respond: Callable[[dict[str, Any]], Awaitable[web.Response]]
) -> web.Response:
    """One fleet-row pod action: body ``{name}``, answered by ``agent_pod_api``'s verb.

    The same verb the agent pod tools run, so a click and a tool call start, restart or
    stop a pod the same way, under the same per-name lock and checkout guard.
    """
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return web.json_response(
            {"ok": False, "code": "invalid_body", "error": "body must be a JSON object"},
            status=400,
        )
    return await respond({"worktree": body.get("name")})


@agent_pod_api._require_enabled
@_require_owner_human("dev_fleet_page_pod_up")
async def handle_page_pod_up(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-up — the fleet row's Up, for the dashboard owner.

    Runs here, not in the sandboxed backend: a pod is a user service, and Kiro Crew's
    sandbox does not let a sandboxed process reach the user service manager. Owner
    only, like the pod token: a pod runs its checkout's code outside the sandbox.
    """
    return await _page_pod_action(request, agent_pod_api.pod_up_response)


@agent_pod_api._require_enabled
@_require_owner_human("dev_fleet_page_pod_restart")
async def handle_page_pod_restart(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-restart — the fleet row's Restart, for the owner.

    Not the agent tool's verb: on Windows that refuses, and the button keeps its
    down-then-up there (``agent_pod_api.page_pod_restart_response``).
    """
    return await _page_pod_action(request, agent_pod_api.page_pod_restart_response)


@agent_pod_api._require_enabled
@_require_owner_human("dev_fleet_page_pod_down")
async def handle_page_pod_down(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-down — the fleet row's Down, for the owner."""
    return await _page_pod_action(request, agent_pod_api.pod_down_response)


#: What a pod-relay caller is told for a call the relay does not run.
_NOT_RELAYABLE = "not a relayable pod call"


def _not_relayable() -> web.Response:
    audit("dev_fleet_pod_relay", "denied", error=_NOT_RELAYABLE)
    return web.json_response(
        {"ok": False, "code": "not_relayable", "error": _NOT_RELAYABLE}, status=400
    )


def _same_path(a: str, b: str) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


async def _fleet_record_stop(
    request: web.Request, args: list[str]
) -> tuple[list[str] | None, web.Response | None]:
    """A relayed ``down`` bound to this fleet's own worktree record, or the refusal.

    *args* is a call ``pod_cli.relayable`` admits: ``down <name> --json
    --expect-checkout <path> [--expect-missing]``. The caller's checkout path is a
    selector, never the authority: the gateway resolves the pod name against its own
    repository's worktree records (``repository._find_retained_worktree_path``, the
    lookup Stop makes for a worktree whose files are gone: every record but the
    primary checkout's, a removed checkout's record included), and the stop then runs
    against THAT record's path, not the caller's. So the stop reaches only a pod of
    this fleet's own worktree of that name, whatever path the caller names, and a link
    retargeted after this check is never read again. A path with a NUL byte is in no
    record and can be in no argv, so that call is not relayable.
    """
    name, checkout = args[1], args[4]
    if "\x00" in checkout:
        return None, _not_relayable()
    recorded = await _fleet_record_path(name)
    if recorded is None or not await asyncio.to_thread(_same_path, recorded, checkout):
        return None, _not_this_fleets_worktree(request)
    return [*args[:4], recorded, *args[5:]], None


async def _fleet_record_path(name: str) -> str | None:
    """The path of this fleet's own worktree record of pod *name*, or ``None``.

    The lookup Stop makes for a worktree whose files are gone
    (``repository._find_retained_worktree_path``): every record but the primary
    checkout's counts, and an ambiguous name matches none. A host with no usable
    checkout has no record.
    """
    try:
        recorded, _err = await repository._find_retained_worktree_path(name)
    except repository.RepoUnavailable:
        return None
    return recorded


def _not_this_fleets_worktree(request: web.Request) -> web.Response:
    return _deny(
        request,
        "dev_fleet_pod_relay",
        "the checkout is not this fleet's worktree of that name",
        status=403,
        code="not_this_fleets_worktree",
    )


@_require_enabled
async def handle_pod_relay(request: web.Request) -> web.Response:
    """POST /api/apps/dev-fleet/pod-relay — run one relayable pod CLI call here.

    Body ``{args, timeout}``; answers ``{rc, stdout, stderr}``. The sandboxed backend's
    pod reads and its pinned stops (``pod_cli.relayable``: ``ls``, ``status``,
    ``logs``, and ``down`` with ``--expect-checkout``) need the user service manager,
    which Kiro Crew's sandbox keeps from sandboxed processes, so the backend asks the
    gateway to run them. Admits Dev Fleet's own app token and the dashboard owner.
    Nothing it runs starts a pod or hands back a credential, which is why the app
    token, readable by the backend's build children, may call it: a pod's log can
    hold one, so a ``logs`` answer is redacted here (:func:`_redacted_logs`) before it
    leaves the gateway, as the page shows it. A pod start stays the owner's own
    request (:func:`handle_page_pod_up`). A stop runs only for this fleet's own
    worktree record of the pod's name, against that record's path, and any other stop
    is refused 403 ``not_this_fleets_worktree`` (:func:`_fleet_record_stop`). A log
    read runs only for a pod name such a record names, as the page's own read is held
    to this repository's worktree of that name, and any other is refused the same
    way. A host with no usable checkout answers ``ls`` and ``status`` 409
    ``repo_unavailable`` with the sentence pod-up gives
    (``agent_pod_api.repo_unavailable``); it has no record to stop or read a log of.
    """
    if request.get("app") != APP_NAME:
        refused = await require_owner(request, "dev_fleet_pod_relay")
        if refused is not None:
            return refused
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    args = body.get("args") if isinstance(body, dict) else None
    timeout = body.get("timeout") if isinstance(body, dict) else None
    if not pod_cli.relayable(args, timeout):
        return _not_relayable()
    refusal = await _ensure_repo()
    if refusal is not None:
        return refusal
    assert isinstance(args, list) and isinstance(timeout, int)
    if args[0] == "down":
        bound, refusal = await _fleet_record_stop(request, args)
        if refusal is not None:
            return refusal
        assert bound is not None
        args = bound
    elif args[0] == "logs" and await _fleet_record_path(args[1]) is None:
        return _not_this_fleets_worktree(request)
    try:
        rc, stdout, stderr = await pod_cli.spawn_here(args, timeout=timeout)
    except repository.RepoUnavailable as exc:
        # spawn_here reads the checkout (its cwd) before it runs anything.
        return agent_pod_api.repo_unavailable(str(exc))
    if args[0] == "logs":
        stdout, stderr = _redacted_logs(stdout), runtime._redact(stderr)
    audit(
        "dev_fleet_pod_relay",
        "success" if rc == 0 else "failure",
        resources=runtime._redact(" ".join(args[:2])),
    )
    return web.json_response({"rc": rc, "stdout": stdout, "stderr": stderr})


def _redacted_logs(stdout: str) -> str:
    """``pod logs --json``'s answer with its log redacted, or the whole text redacted.

    The log is the one field that carries a pod's output, so it is redacted in place
    and the answer keeps its shape for the backend's parse. Output of any other shape
    is redacted whole, and the backend refuses it as it would refuse it unredacted.
    """
    try:
        doc = json.loads(stdout)
    except ValueError:
        return runtime._redact(stdout)
    if not (isinstance(doc, dict) and isinstance(doc.get("log"), str)):
        return runtime._redact(stdout)
    return json.dumps({**doc, "log": runtime._redact(doc["log"])})


def _audit(
    operation: str,
    result: dict[str, Any],
    *,
    target: str,
    outcome: str | None = None,
) -> None:
    """One SEL record per mutation, mirroring the backend's ``_audited`` decorator.

    ``outcome`` replaces the success/denied reading of ``result`` for a request that
    ended without one (``cancelled``). The row is the context's (``_host.audit``),
    attributed ``app:dev-fleet``; it never raises.
    """
    ok = bool(result.get("ok"))
    audit(
        operation,
        outcome or ("success" if ok else "denied"),
        resources=runtime._redact(target) if target else "",
        error="" if ok else runtime._redact(str(result.get("error") or "")),
    )


def register_routes(app: web.Application) -> None:
    """Register this app's in-gateway routes (``_mod.register_routes(app)`` contract)."""
    # Runs each time the gateway wires Dev Fleet's hooks. On a host with no pod trust
    # record yet it writes the empty one, so no discovered checkout is trusted until the
    # owner registers one.
    pod_trust.mark_fresh_baseline()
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
