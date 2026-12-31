"""Hooks Integration — wires the hooks system into the gateway lifecycle.

This module provides the glue functions that connect:
- RouteRegistry into the enable/disable flow
- LifecycleDispatcher into gateway startup/shutdown
- CronSDK cleanup into disable/uninstall

These functions are called from routes.py and server.py at the appropriate
lifecycle points. An app that declares no hooks is a no-op.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import math
import os
import re
import threading
from concurrent.futures import Executor, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.apps import boot_start, hook_load_backoff, protected_app_state
from kiro_crew.apps.backend import spawned_backend_names, stop_app_backend, wait_for_launches
from kiro_crew.apps.bridges import (
    deregister_app_crons_reporting_failures,
    disarm_app_crons_for_execution,
    pending_reload_cron_rollback,
    register_app_crons_with_service,
    retire_app_crons_for_reload,
)
from kiro_crew.apps.context import AppContext, build_app_context, http_app_for_manifest
from kiro_crew.apps.execution import (
    app_execution_denied,
    shipped_builtin_app_root,
)
from kiro_crew.apps.job_routes import register_job_routes
from kiro_crew.apps.job_sdk import forget_sdk, get_sdk, register_sdk
from kiro_crew.apps.lifecycle import LifecycleDispatcher, event_run_busy
from kiro_crew.apps.manager import (
    app_dir,
    app_lifecycle_lock,
    approved_manifest_permissions,
    get_app,
    list_apps,
)
from kiro_crew.apps.module_loader import clear_all_shutdown_callables
from kiro_crew.apps.route_registry import RouteRegistry
from kiro_crew.apps.sel_routes import register_sel_routes
from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard.token_auth import replace_legacy_app_secret
from kiro_crew.executors import subprocess_executor
from kiro_crew.pre_exec_stops import register_force_exit_stop
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

# Module-level singletons (initialized at gateway startup)
_route_registry: RouteRegistry | None = None
_lifecycle_dispatcher: LifecycleDispatcher | None = None

# Last hook-wiring health per app, for apps whose hooks did NOT come up clean.
# ``AppHealthStatus`` lives on the AppContext, which both wiring paths drop as
# soon as they finish, so the reason a hook failed had no reader on the startup
# path -- an app that failed to load was indistinguishable from one that was
# never installed. Published here so ``GET /api/apps`` can report it under the
# same ``hooks.health_status`` spelling the enable response already uses.
_hook_health: dict[str, dict[str, Any]] = {}

# The ONE source of truth for "which app's backend hooks does this gateway
# currently have loaded, and against what on-disk identity". Written by whichever
# path drives the lifecycle -- the dashboard enable/disable handlers, the boot
# startup pass, AND the out-of-process hook reconciler (apps/hook_reconcile.py)
# -- so none of them can desync from the others. The reconciler reads it to
# decide whether disk has drifted from what is loaded; because the dashboard
# handlers update it too, a dashboard-driven enable/disable leaves nothing for
# the reconciler to "re-fix", which is what stops it from double-running an
# app's on_startup/on_shutdown right after an in-process handler already did
# (see the design note on shared bookkeeping). An entry present = hooks loaded
# under that signature; absent = not loaded.
_loaded_hook_signatures: dict[str, tuple[Any, ...]] = {}

# Retained manifest of each loaded app, keyed by name, recorded alongside the
# signature. Its purpose is the uninstall case: once an app's files are gone from
# disk its on_shutdown cannot be resolved, so the reconciler falls back to this
# retained manifest to stop the code it actually loaded (see loaded_hook_manifest).
_loaded_hook_manifests: dict[str, dict[str, Any]] = {}


def hook_signature(app_info: dict[str, Any]) -> tuple[Any, ...]:
    """The hook-identity signature all lifecycle drivers agree on.

    Folds ONLY hook-relevant inputs so a metadata write that does not touch hook
    code never forces a reload: the app version, a digest of the declared hook
    source files' and every other ``.py`` file under their top-level package
    (path, mtime, size), the stored app secret's mtime (a reinstall
    rotates it, and the live module must pick up the new secret), and the
    approved events in ``approvedGrants`` (approving them changes what the hook context's
    event bus may publish, and the bus is built once per load). Deliberately
    EXCLUDES two things:

    * ``installed.json`` mtime -- a dashboard permissions/config edit rewrites
      that file without changing any hook, and reloading a healthy running app on
      such an edit would discard its in-flight hook state for nothing.
    * the ``enabled`` flag -- enablement is an ORTHOGONAL axis the reconciler
      already checks separately (it disables a loaded app that turned off and
      loads an enabled one), so folding it in here caused a spurious mismatch: a
      denied/disabled path records a signature computed from an ``enabled=False``
      copy, then the next poll (which re-reads ``enabled=True`` from disk) sees a
      different signature and runs a needless shutdown/startup cycle against the
      no-op it was promised. The signature answers "did the hook CODE change",
      not "is the app on".

    Blocking: it ``stat``s the declared hook files and the stored secret. On the
    gateway event loop (the dashboard enable/disable handlers, the boot pass) it
    must be reached via :func:`compute_hook_signature`, which offloads it; the
    reconcile loop runs it inside its own ``to_thread`` step. Kept here, beside
    the registry it feeds, so every driver computes the identical value.
    Import-light and defensive: unreadable files contribute their path alone (so
    a vanished/relocated hook still perturbs the digest), never an exception.
    """
    name = app_info.get("name", "")
    manifest = app_info.get("manifest", {}) or {}
    hooks = manifest.get("backend", {}).get("hooks", {}) or {}
    modules = {
        spec.split(":", 1)[0]
        for key in (
            "on_startup",
            "on_shutdown",
            "routes",
            "on_browser_media_ended",
            "on_session_title_ready",
            "on_schedule",
        )
        if (spec := hooks.get(key, ""))
        if spec.split(":", 1)[0]
    }
    root = app_dir(name)
    rels = sorted(
        {m.replace(".", "/") + ".py" for m in modules}
        | _package_sources(root, {p for m in modules if "." in m if (p := m.split(".", 1)[0])})
    )
    mask = (1 << 63) - 1
    digest = 0
    for rel in rels:
        try:
            st = (root / rel).stat()
            digest ^= hash((rel, st.st_mtime_ns, st.st_size)) & mask
        except OSError:
            digest ^= hash((rel, 0, 0)) & mask
    try:
        secret_mtime = protected_app_state.secret_path(name).stat().st_mtime_ns
    except (OSError, ValueError):
        secret_mtime = 0
    return (
        str(app_info.get("version", "")),
        digest,
        secret_mtime,
        # The approved event set the hook context's EventBus is built from: an
        # owner approving held-back events (``installed.json`` only, no code
        # change) must reload the hooks, or the bus keeps refusing them.
        _approved_events_marker(app_info),
    )


def _package_sources(root: Path, packages: set[str]) -> set[str]:
    """Every ``.py`` file under the app's hook packages, relative to ``root``.

    A hook module imports its siblings (``backend/hooks.py`` importing
    ``backend/jobs.py``), and an update copies files with their source mtimes, so
    an edit to such a sibling alone must still change the signature. Skips dot
    directories and vendored trees (:data:`_UNTRACKED_DIRS`), whose files are not
    the app's own code and would make every reconcile tick walk them.
    """
    rels: set[str] = set()
    for package in packages:
        for dirpath, dirnames, filenames in os.walk(root / package):
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and d not in _UNTRACKED_DIRS
            ]
            base = Path(dirpath).relative_to(root)
            rels.update((base / f).as_posix() for f in filenames if f.endswith(".py"))
    return rels


#: Directory names under a hook package that hold no app-authored code.
_UNTRACKED_DIRS = frozenset({"__pycache__", "node_modules", "site-packages"})


def _approved_events_marker(app_info: dict[str, Any]) -> tuple[str, ...] | None:
    """``None`` for a record without an approved set, else its events, sorted."""
    record = app_info.get("approvedGrants")
    if record is None:
        return None
    events = record.get("events") if isinstance(record, dict) else None
    return (
        tuple(sorted(e for e in events if isinstance(e, str))) if isinstance(events, list) else ()
    )


async def compute_hook_signature(app_info: dict[str, Any]) -> tuple[Any, ...]:
    """``hook_signature`` off the event loop.

    ``hook_signature`` stats files, so every caller that runs on the gateway
    event loop (the dashboard enable/disable handlers, the boot pass) must reach
    it through here -- a synchronous stat storm on a slow/network data home would
    otherwise stall the dashboard and the liveness heartbeat
    (no-blocking-call-on-event-loop).
    """
    return await asyncio.to_thread(hook_signature, app_info)


async def record_loaded_hook_signature(app_name: str, app_info: dict[str, Any]) -> None:
    """Mark an app's hooks loaded under its current on-disk signature.

    Called by every path that successfully wires an app's hooks -- the dashboard
    enable handler, the boot startup pass, and the reconciler -- so the shared
    registry reflects reality regardless of who did the loading. Async because it
    computes the signature off the event loop (see ``compute_hook_signature``).

    Also retains the loaded app's ``manifest`` (the hooks half is what matters):
    if the app is later UNINSTALLED between reconciler ticks, its files are gone
    and its ``on_shutdown`` cannot be resolved from disk -- yet a
    background task its ``on_startup`` spawned is still live in the gateway after
    uninstall removed execution trust. The reconciler uses this retained manifest
    to run ``on_shutdown`` against the code that was ACTUALLY loaded, so that
    residual third-party work is stopped rather than orphaned.
    """
    _loaded_hook_signatures[app_name] = await compute_hook_signature(app_info)
    _loaded_hook_manifests[app_name] = app_info.get("manifest", {}) or {}
    # Recorded hooks are not retried, so a backoff from an earlier failed load ends.
    hook_load_backoff.forget(app_name)


async def record_hook_antichurn_signature(app_name: str, app_info: dict[str, Any]) -> None:
    """Record ONLY the on-disk signature, with NO retained manifest.

    For a path that did NOT healthily load the app's hooks into the gateway but
    must still stop the out-of-process reconciler from re-running the whole
    enable path every tick -- specifically the execution-DENIED enable, where the
    gateway refuses to run the hooks at all. Recording the signature makes the
    reconciler see no drift (so it retries only when the on-disk hooks actually
    change, e.g. the admission grant is later added), while deliberately NOT
    retaining a manifest: nothing of the app's was ever started, so a later
    teardown must run NO ``on_shutdown`` for it. ``_disable_loaded`` treats the
    absent manifest as "no app code to stop" and skips app hooks -- without this
    split a denied app would look loaded and its shutdown-only code could execute
    on the next disable/uninstall (a shutdown-only execution vector).
    """
    _loaded_hook_signatures[app_name] = await compute_hook_signature(app_info)
    _loaded_hook_manifests.pop(app_name, None)
    hook_load_backoff.forget(app_name)


def clear_loaded_hook_signature(app_name: str) -> None:
    """Forget an app's loaded-hooks record (disable / teardown / uninstall)."""
    _loaded_hook_signatures.pop(app_name, None)
    _loaded_hook_manifests.pop(app_name, None)


def loaded_hook_signature(app_name: str) -> tuple[Any, ...] | None:
    """The signature an app's hooks are currently loaded under, or None."""
    return _loaded_hook_signatures.get(app_name)


def loaded_hook_manifest(app_name: str) -> dict[str, Any] | None:
    """The manifest an app's currently-loaded hooks were wired from, or None.

    Retained at load time so an UNINSTALLED app -- whose files are gone from disk
    -- can still have its ``on_shutdown`` resolved and run against the code that
    was actually loaded, stopping residual third-party background work after
    uninstall removes execution trust.
    """
    return _loaded_hook_manifests.get(app_name)


def loaded_hook_apps() -> list[str]:
    """Every app name the gateway currently has hooks loaded for."""
    return list(_loaded_hook_signatures)


def manifest_declares_hooks(app_info: dict[str, Any]) -> bool:
    """Whether an app's manifest declares any backend hook."""
    return bool((app_info.get("manifest", {}) or {}).get("backend", {}).get("hooks", {}))


def hook_enable_denied(app_name: str) -> str | None:
    """Non-empty reason string when the gateway must NOT run this app's hooks.

    Wraps ``app_execution_denied`` with the same action/root the enable and boot
    paths use, so the reconciler asks the identical admission question they do.
    The reconciler re-checks this UNDER the per-app lifecycle lock immediately
    before an enable: a trust withdrawal clears the loaded-signature during its
    teardown, and without this re-check a lock-free reconciler could observe the
    still-``enabled`` metadata and re-run the app's startup hooks/routes after
    trust was revoked. Returning the reason here keeps that resurrection from
    happening.
    """
    return app_execution_denied(
        app_name,
        action="hook_reconcile_register",
        app_root=_app_hook_root(app_name),
        caller="gateway",
    )


def _publish_hook_health(app_name: str, ctx: AppContext) -> dict[str, Any] | None:
    """Record (or clear) one app's hook-wiring health and return the snapshot.

    Both wiring paths funnel through here so they cannot drift: whatever
    ``register_app_routes`` and the lifecycle dispatcher marked on the context is
    what an operator reads back. A healthy wire-up clears any earlier entry, so a
    fixed app stops reporting a stale failure after a re-enable.
    """
    if ctx.health.status == "healthy":
        _hook_health.pop(app_name, None)
        return None
    snapshot = ctx.health.to_dict()
    _hook_health[app_name] = snapshot
    return snapshot


def clear_hook_health(app_name: str) -> None:
    """Forget an app's recorded hook health (disable / teardown)."""
    _hook_health.pop(app_name, None)


def get_all_hook_health() -> dict[str, dict[str, Any]]:
    """Return every recorded non-healthy hook-wiring snapshot, by app name."""
    return {name: dict(snapshot) for name, snapshot in _hook_health.items()}


def init_hooks_system(
    app: web.Application,
    *,
    cron_service: Any = None,
    broadcast_fn: Any = None,
    spawn_impl: Any = None,
) -> None:
    """Initialize the hooks system at gateway startup.

    Called from server.py after all core routes are registered.
    """
    global _route_registry, _lifecycle_dispatcher

    # BEFORE the catch-all, not after: aiohttp matches in registration order, so
    # /api/apps/{app_name}/{path:.*} would otherwise swallow every _jobs request
    # and answer it from the app's own dispatch table.
    register_job_routes(app)
    register_sel_routes(app)

    _route_registry = RouteRegistry(app)
    _route_registry.ensure_catch_all()

    _lifecycle_dispatcher = LifecycleDispatcher(
        cron_service=cron_service,
        broadcast_fn=broadcast_fn,
        spawn_impl=spawn_impl,
        http_app=app,
    )

    logger.info("Hooks system initialized")


def get_route_registry() -> RouteRegistry | None:
    """Get the global RouteRegistry instance."""
    return _route_registry


def get_lifecycle_dispatcher() -> LifecycleDispatcher | None:
    """Get the global LifecycleDispatcher instance."""
    return _lifecycle_dispatcher


#: How long an app event waits for its app's lifecycle lock (held while the app is
#: being enabled, disabled, updated or uninstalled) before it is dropped.
_EVENT_ADMIT_TIMEOUT_SEC = 10.0


async def dispatch_app_event(
    app_name: str,
    hook_name: str,
    event: dict[str, Any],
    *,
    timeout: float | None = None,
    run_key: str = "",
) -> bool:
    """Hand *event* to *app_name*'s ``backend.hooks.<hook_name>``; ``True`` when it ran.

    *timeout* is a scheduled hook job's ``timeout_secs``: the hook gets that long, a
    sync one in a worker thread, and is cancelled past it (``finish_event``). Without
    it the hook runs as every other app event does, waited for 30 seconds. *run_key*
    names the run for ``lifecycle.event_run_busy``.

    Only to an app whose hooks this gateway has loaded, that is still enabled and
    still allowed to execute: a disabled, uninstalled or untrusted app gets nothing.
    The checks and the start run under the app's lifecycle lock, the lock disable,
    uninstall and trust withdrawal hold around their teardown, and the started hook
    is owned like a retained startup hook, so that teardown waits for it. An event
    that cannot take the lock within ``_EVENT_ADMIT_TIMEOUT_SEC`` is dropped. An event for
    an app that has not started since the gateway did starts it, and waits as long as that
    takes: nobody sends it again.
    """
    if not await boot_start.bring_up(app_name, math.inf, backend=False):
        return False
    dispatcher = _lifecycle_dispatcher
    if dispatcher is None or app_name not in _loaded_hook_signatures:
        return False
    lock = app_lifecycle_lock(app_name)
    try:
        await asyncio.wait_for(lock.acquire(), _EVENT_ADMIT_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        return False
    try:
        if app_name not in _loaded_hook_signatures:
            return False
        if await asyncio.to_thread(hook_enable_denied, app_name):
            return False
        app_info = await asyncio.to_thread(get_app, app_name)
        if not app_info or not app_info.get("enabled"):
            return False
        task = await dispatcher.start_event(
            app_info, hook_name, event, offload_sync=timeout is not None, run_key=run_key
        )
    finally:
        lock.release()
    if task is None:
        return False
    hook_path = dispatcher._get_hook(app_info, hook_name)
    if timeout is None:
        return await dispatcher.finish_event(app_name, hook_name, hook_path, task)
    return await dispatcher.finish_event(app_name, hook_name, hook_path, task, timeout=timeout)


#: A hook job's failed run, in its history and its failure alert.
SCHEDULE_HOOK_FAILED = (
    "The app's on_schedule hook did not finish: it raised, ran past timeout_secs and was "
    "cancelled, or the app is not enabled, trusted or loaded. The gateway log says which."
)


SCHEDULE_HOOK_STILL_RUNNING = (
    "The app's on_schedule hook from this job's last run is still running, so this run "
    "did not call it."
)


async def run_schedule_hook(app_name: str, job: Any, event: dict[str, Any]) -> str:
    """Run *app_name*'s ``on_schedule`` hook for hook *job*'s run; ``""`` or why it failed.

    The hook gets ``job.timeout_secs`` (60 by default, 1-600) and is cancelled past it
    (:func:`dispatch_app_event`). Only the app that owns the job: *app_name* is read
    from the job's ``created_by``, which the host stamped.
    """
    from kiro_crew.cron_service.model import APP_SCHEDULE_HOOK, HOOK_JOB_DEFAULT_TIMEOUT_SECS

    if not app_name or job.hook != APP_SCHEDULE_HOOK:
        return SCHEDULE_HOOK_FAILED
    if event_run_busy(app_name, job.id):
        # A sync hook past its timeout runs on in its thread: never two at once.
        return SCHEDULE_HOOK_STILL_RUNNING
    timeout = int(job.timeout_secs or HOOK_JOB_DEFAULT_TIMEOUT_SECS)
    if await dispatch_app_event(
        app_name, APP_SCHEDULE_HOOK, event, timeout=timeout, run_key=job.id
    ):
        return ""
    return SCHEDULE_HOOK_FAILED


async def stop_retained_startup_hooks(app_name: str, *, bounded: bool) -> bool:
    """Wait for retained startup execution, failing closed on ownership errors."""
    if _lifecycle_dispatcher is None:
        return True
    try:
        return await _lifecycle_dispatcher.stop_detached_startup_hooks(app_name, bounded=bounded)
    except Exception:  # noqa: BLE001 - destructive lifecycle work must fail closed
        logger.exception("Could not verify detached startup-hook cleanup for %s", app_name)
        return False


def _app_hook_root(app_name: str) -> Path:
    """Return the immutable shipped root when one owns this app name."""
    return shipped_builtin_app_root(app_name) or app_dir(app_name)


def _build_app_context_from_info(
    app_info: dict[str, Any],
    cron_service: Any = None,
    broadcast_fn: Any = None,
    spawn_impl: Any = None,
) -> Any:
    """Build an AppContext from app info dict — shared helper for consistent context."""
    name = app_info.get("name", "")
    manifest = app_info.get("manifest", {})
    permissions = approved_manifest_permissions(app_info)
    # Created by ``_prepare_app_context_from_info`` off the loop before this runs.
    data_path = app_dir(name) / "data"

    # Only an app that declares a ``routes`` hook is handed the gateway's
    # Application, and only because it already has it: the registry dispatches
    # the real ``web.Request`` into that app's handlers, so ``request.app`` is
    # this same object on every call. Reading it from the registry rather than a
    # parameter keeps the two in step by construction -- the object an app can
    # reach through its requests is the object it is given here, or nothing.
    #
    # The gate itself lives in ``http_app_for_manifest`` and is shared with the
    # lifecycle dispatcher's builder, so a startup context and a shutdown context
    # for the same app cannot disagree about whether the handle is present.
    http_app = http_app_for_manifest(
        manifest, _route_registry.http_app if _route_registry else None
    )
    ctx = build_app_context(
        app_name=name,
        data_dir=data_path,
        permissions=permissions,
        cron_service=cron_service,
        broadcast_fn=broadcast_fn,
        spawn_impl=spawn_impl,
        app_config=manifest.get("extra", {}),
        http_app=http_app,
        crewmate_host=_route_registry.http_app if _route_registry else None,
        turn_host=_route_registry.http_app if _route_registry else None,
    )
    # The shared _jobs routes are mounted once for every app and resolve the app
    # from the URL, so they need a name -> SDK lookup. Publishing happens here,
    # in the gateway wiring, rather than inside build_app_context, so building a
    # context in a test does not put an SDK behind the live routes.
    if ctx.job is not None:
        register_sdk(ctx.job)
    return ctx


def _prepare_hook_load(app_name: str) -> None:
    """The blocking setup a hook load needs: the app's data dir, and its secret moved.

    An app installed before the secret left its folder still has the old file there,
    and only a backend spawn moved it. An app whose backend runs only in this process
    never spawns one, so its load moves it: the gateway stores a new secret and removes
    the file, as the spawn does. The hooks need no secret (``AppContext.app_token``),
    and the old value is refused already.
    """
    (app_dir(app_name) / "data").mkdir(parents=True, exist_ok=True)
    replace_legacy_app_secret(app_name)


async def _prepare_app_context_from_info(
    app_info: dict[str, Any],
    cron_service: Any = None,
    broadcast_fn: Any = None,
    spawn_impl: Any = None,
) -> Any:
    """Prepare the app on disk off the loop (:func:`_prepare_hook_load`), then build its context.

    The setup is blocking disk I/O on the enable and boot paths, so it takes a
    ``to_thread`` hop; the context is built back on the loop that owns it.
    """
    await asyncio.to_thread(_prepare_hook_load, app_info.get("name", ""))
    return _build_app_context_from_info(app_info, cron_service, broadcast_fn, spawn_impl)


async def on_app_enable(
    app_name: str,
    app_info: dict[str, Any],
    *,
    cron_service: Any = None,
    broadcast_fn: Any = None,
    spawn_impl: Any = None,
) -> dict[str, Any]:
    """Called after an app is enabled — register routes and invoke startup hook.

    Returns dict with hook results to include in the enable response.
    """
    result: dict[str, Any] = {}
    # What follows is the app's start, so the gateway's own start owes it none.
    boot_start.note_handled(app_name)
    # Off-loop: a granted app's admission reads its installed row (``get_app``).
    denied = await asyncio.to_thread(
        app_execution_denied,
        app_name,
        action="hook_enable_register",
        app_root=_app_hook_root(app_name),
        caller="gateway",
    )
    if denied:
        logger.warning(
            "App %s: skipping enable-time hooks and crons: %s",
            app_name,
            denied,
        )
        if cron_service is not None:
            await disarm_app_crons_for_execution(app_name, cron_service)
        if _route_registry:
            _route_registry.deregister_app_routes(app_name)
        # Record the on-disk signature even though nothing was loaded: an
        # execution-denied app is enabled with hooks the gateway will not run, so
        # WITHOUT this the reconciler would see no record every tick and re-run
        # on_app_enable forever (a cron-store mutation + SEL audit write + route
        # dereg each time) for an app that can never load. Record the SIGNATURE
        # ONLY (no manifest): the reconciler then retries only when the on-disk
        # hooks change (e.g. the admission grant is later added and a
        # reinstall/enable bumps the signature), and because no manifest is
        # retained a later disable/uninstall runs NO ``on_shutdown`` for this app
        # -- nothing of its was ever started, so recording a full loaded record
        # here would be a shutdown-only code-execution vector.
        await record_hook_antichurn_signature(app_name, app_info)
        return result

    manifest = app_info.get("manifest", {})
    backend = manifest.get("backend", {})
    hooks = backend.get("hooks", {})

    # A failed reload whose cron removal hit a busy store left this app's kept
    # jobs owed for removal. Settle that before registering, or the reconciler's
    # next tick removes the jobs this enable just kept and, seeing the hooks
    # loaded, never registers them again. Still busy: enable nothing and leave
    # the signature unrecorded, so the reconciler retries the whole enable.
    if app_name in pending_reload_cron_rollback and cron_service is not None:
        try:
            await deregister_app_crons_reporting_failures(app_name, cron_service)
        except Exception as exc:
            logger.warning("App %s: owed cron removal still pending: %s", app_name, exc)
            result["cron_registration"] = "deferred: owed cron removal did not complete"
            return result

    # Promote app-declared crons into the running scheduler.
    try:
        # register_app_crons_with_service is async: it awaits the async CronSDK
        # mutation API, which offloads each bounded store-lock spin (whose
        # contention spin does time.sleep) to a worker thread. Awaiting it here
        # never parks the gateway loop, and timer arming is owned by CronService
        # (no caller-side re-arm needed).
        refused: list[str] = []
        registered = await register_app_crons_with_service(app_name, cron_service, refused)
        if registered:
            result["crons_registered"] = registered
        if refused:
            result["crons_refused"] = refused
        sel().log_api_access(
            caller="gateway",
            operation="app_crons_register",
            outcome="completed",
            resources=f"app={app_name} crons={registered}",
        )
    except Exception as exc:
        logger.warning("Cron registration failed for %s: %s", app_name, exc)
        sel().log_api_access(
            caller="gateway",
            operation="app_crons_register",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )

    if not hooks:
        return result

    # From here its code runs, so a stop owes it its ``on_shutdown``.
    boot_start.note_began(app_name)
    sel().log_api_access(
        caller="gateway",
        operation="app_hooks_enable",
        outcome="started",
        resources=app_name,
    )

    # Build AppContext for this app (shared helper ensures consistency)
    ctx = await _prepare_app_context_from_info(app_info, cron_service, broadcast_fn, spawn_impl)

    # Register routes if declared
    routes_hook = hooks.get("routes", "")
    wiring_ok = True
    if routes_hook and _route_registry:
        app_root = _app_hook_root(app_name)
        registered = await _route_registry.register_app_routes(app_name, app_root, routes_hook, ctx)
        if registered:
            result["hooks_routes"] = registered
        wiring_ok = ctx.health.status == "healthy"

    # Invoke on_startup hook if declared
    startup_hook = hooks.get("on_startup", "")
    if startup_hook and _lifecycle_dispatcher:
        success = await _lifecycle_dispatcher._invoke(app_name, startup_hook, ctx, phase="startup")
        result["hooks_startup"] = "ok" if success else "failed"
        wiring_ok = wiring_ok and success

    # Reconcile this app's job records now that its startup hook has registered
    # the runners, as a gateway start does for each app (``on_gateway_startup``):
    # reconciliation is only decidable once the runners are known, since "no runner
    # for this kind" is one of the two outcomes it reports. Without this a record left
    # non-terminal by a previous process stayed that way until the next restart,
    # and `list_active` kept reporting work that had already stopped, which is the
    # exact symptom this SDK exists to remove.
    #
    # Scoped to the hooks path on purpose: an app with no backend hooks returned
    # above, and it can register no runners, so there is nothing here to decide
    # against.
    if getattr(ctx, "job", None) is not None:
        try:
            flipped = await asyncio.to_thread(ctx.job.reconcile)
            if flipped:
                result["job_reconcile"] = f"resolved {flipped} interrupted run(s)"
        except Exception as exc:  # noqa: BLE001 - enable must not fail on this
            logger.warning(
                "App %s: job reconciliation after enable did not complete: %s", app_name, exc
            )
            result["job_reconcile"] = "failed: stale run records may remain"

    # Report health status
    health_snapshot = _publish_hook_health(app_name, ctx)
    if health_snapshot:
        result["health_status"] = health_snapshot

    # Shared source of truth: record that this app's hooks are now loaded under
    # its current on-disk signature, so the out-of-process reconciler sees no
    # drift for an enable THIS handler just performed and does not re-run the
    # startup hook on its next tick.
    #
    # Record ONLY when the wiring came up: routes registered without a failure
    # mark and ``on_startup`` returned normally. A route or startup hook that
    # failed to import (or a detached/timed-out ``on_startup``) must stay
    # UN-recorded so the reconciler re-attempts it (on its next tick, then on the
    # backoff ``hook_load_backoff`` keeps) and picks the app up once a transient
    # failure clears -- the poll-retry-after-recovery the reconciler exists to
    # provide. Freezing a degraded import as the current
    # loaded state would strand it until its code changed. A prior record is
    # cleared on failure for the same reason.
    #
    # Gated on ``wiring_ok``, not on the published health: an ``on_startup`` that
    # succeeds but calls ``ctx.health.mark_degraded`` itself (the App Kit docs
    # tell apps to do that and keep serving) is wired fine. Treating it as a
    # failure tore it down and re-enabled it on every tick, cutting off its own
    # routes mid-request. Its degraded snapshot is still published above.
    # shortcut: a ``routes`` function that itself calls ``mark_degraded`` still
    # counts as a wiring failure; split the marks by source if an app needs that.
    if wiring_ok:
        # Cache the declared on_shutdown callable now (files still present) so a
        # later CLI uninstall can stop background work this app spawned -- even a
        # ROUTES-ONLY app with no on_startup, and even when on_shutdown lives in a
        # separate module. Done on healthy wiring independently of on_startup
        # presence/success (dispatcher no-ops when no on_shutdown is declared).
        if _lifecycle_dispatcher:
            await _lifecycle_dispatcher.cache_shutdown_for(app_info)
        await record_loaded_hook_signature(app_name, app_info)
    else:
        # Degraded wiring (e.g. a route import failed) that nonetheless ran a
        # successful ``on_startup`` -- or a route hook -- may have spawned a
        # background child that OUTLIVES the startup call (the wrapper returns, the
        # child keeps running). Clearing the signature alone arms a reconciler
        # RE-RUN, so ``on_startup`` fires again and a fresh child stacks on the
        # live one every poll until exhaustion. So run the app's SHUTDOWN lifecycle
        # first -- ``on_shutdown`` is what actually stops such a spawned child --
        # and also settle any detached startup hooks. Clear the signature (arming a
        # retry) ONLY when BOTH confirm clean. If either is unconfirmed the child
        # may be live, so RETAIN the loaded signature instead: a retained record
        # keeps the reconciler from re-running and duplicating. Best-effort: a
        # failure here must not turn a degraded enable into a crash.
        shutdown_ok = False
        stopped = False
        try:
            if _lifecycle_dispatcher:
                shutdown_ok = await _lifecycle_dispatcher.dispatch_disable(app_info)
            stopped = await stop_app_startup_hooks(app_name, bounded=True)
        except Exception:  # noqa: BLE001 - teardown must not fail the enable
            logger.exception(
                "App %s: running the shutdown lifecycle before degraded-retry clear "
                "failed; retaining the loaded signature so the reconciler does not "
                "re-run and stack a duplicate worker",
                app_name,
            )
        if shutdown_ok and stopped:
            clear_loaded_hook_signature(app_name)
        else:
            # Teardown did not confirm the spawned work stopped: keep the loaded
            # record so the poll does not spawn another. record is the retain (it
            # also carries the manifest the retained-startup teardown path needs).
            await record_loaded_hook_signature(app_name, app_info)

    sel().log_api_access(
        caller="gateway",
        operation="app_hooks_enable",
        outcome="completed",
        resources=app_name,
    )
    return result


async def stop_app_startup_hooks(app_name: str, *, bounded: bool = False) -> bool:
    """Prove retained startup ownership clear before teardown mutates state."""
    if not _lifecycle_dispatcher:
        return True
    return await _lifecycle_dispatcher.stop_detached_startup_hooks(app_name, bounded=bounded)


#: The ``cron_cleanup`` note ``_cleanup_app_crons`` writes when it removed jobs.
#: Its only other note starts with ``failed:``, so a reader classifying the field
#: asks :func:`is_cron_cleanup_removed_note` rather than copying this shape.
_CRON_CLEANUP_REMOVED_NOTE = re.compile(r"removed [1-9][0-9]* job\(s\)")


def _cron_cleanup_removed_note(removed: int) -> str:
    return f"removed {removed} job(s)"


def is_cron_cleanup_removed_note(value: str) -> bool:
    """True for the exact note a successful cron cleanup wrote, nothing wider."""
    return _CRON_CLEANUP_REMOVED_NOTE.fullmatch(value) is not None


#: The ``job_cleanup`` note ``_cleanup_app_jobs`` writes when it removed run
#: records and left nothing behind. Its other notes start with ``partial:`` or
#: ``failed:``; a reader asks :func:`is_job_cleanup_removed_note` for this one.
_JOB_CLEANUP_REMOVED_NOTE = re.compile(r"removed [1-9][0-9]* run record\(s\)")


def _job_cleanup_removed_note(removed: int) -> str:
    return f"removed {removed} run record(s)"


def is_job_cleanup_removed_note(value: str) -> bool:
    """True for the exact note a clean job cleanup wrote, nothing wider."""
    return _JOB_CLEANUP_REMOVED_NOTE.fullmatch(value) is not None


async def _cleanup_app_crons(
    app_name: str, result: dict[str, Any], *, keep_manifest_crons: bool = False
) -> None:
    """Remove the cron jobs this app owns, keyed off the running cron SERVICE
    rather than the manifest's ``cron`` grant -- a revoked grant must not make
    the jobs it authorized unreachable. Owner-scoped. A STORE failure is
    REPORTED rather than crashing the disable; an unexpected one propagates,
    exactly as an error outside ``OSError`` does on the jobs path.

    ``keep_manifest_crons`` is for a code reload of a still-enabled app: the
    jobs its current manifest declares stay (see
    :func:`~kiro_crew.apps.bridges_crons.retire_app_crons_for_reload`).
    """
    # The cron service is the lifecycle dispatcher's; no service, no jobs.
    if not _lifecycle_dispatcher or not _lifecycle_dispatcher._cron_service:
        return
    # The bridges helper owns the removal, its logging and its SEL audit, and
    # raises both store classes so the note below can name which one happened.
    try:
        if keep_manifest_crons:
            removed = await retire_app_crons_for_reload(
                app_name, _lifecycle_dispatcher._cron_service
            )
        else:
            removed = await deregister_app_crons_reporting_failures(
                app_name, _lifecycle_dispatcher._cron_service
            )
    except CronStoreUnreadable:
        # Reported rather than retried: an unreadable store does not heal on
        # its own, and crashing the disable is the one outcome forbidden here.
        result["cron_cleanup"] = "failed: cron store unreadable — jobs may still be enabled"
        return
    except CronStoreBusy:
        result["cron_cleanup"] = "failed: cron store busy — jobs may still be enabled"
        return
    if removed:
        result["cron_cleanup"] = _cron_cleanup_removed_note(removed)


async def _cleanup_app_jobs(app_name: str, result: dict[str, Any]) -> None:
    """Stop and drop an app's durable job runs, mirroring the cron contract:
    idempotent, and a failure is REPORTED rather than crashing the disable.

    Signalling is all the SDK can do about the WORK -- a runner that never polls
    its handle within the deadline is reported -- and the RECORDS stay deleted:
    the SDK marks every live handle discarded under the same lock its guarded
    writer takes, so a worker returning mid-cleanup cannot write its record back,
    and a partial delete is reported rather than read as clean.

    Keyed off the REGISTRY, not the manifest grant. Gating this on
    ``permissions.get("jobs")`` meant revoking the grant and then disabling took
    the one path that skips it entirely: the SDK stays registered from the enable
    that DID have the grant, its workers keep executing, and the lookup entry is
    dropped afterwards -- so nothing can ever reach them again. The grant governs
    whether an app may START jobs; whether it HAS any running is a fact about the
    registry, and that is what teardown has to ask.

    A separate function so that grant-independence is testable on its own; it was
    unreachable while the logic sat inline behind the condition it must ignore.
    """
    job_sdk = get_sdk(app_name)
    if job_sdk is None:
        return
    try:
        cleanup = await job_sdk.remove_all_async()
        if not cleanup.is_clean:
            # Reported, not swallowed: a cleanup that left records behind OR left
            # app code executing must not read as clean.
            parts = []
            if cleanup.failed:
                parts.append(f"{cleanup.failed} run record(s) remain")
            if cleanup.still_running:
                parts.append(f"{cleanup.still_running} worker(s) still running")
            result["job_cleanup"] = f"partial: removed {cleanup.removed}, " + "; ".join(parts)
            sel().log_api_access(
                caller="gateway",
                operation="jobs.deregister",
                outcome="partial",
                resources=(
                    f"app={app_name} removed={cleanup.removed} "
                    f"failed={cleanup.failed} running={cleanup.still_running}"
                ),
            )
        elif cleanup.removed:
            result["job_cleanup"] = _job_cleanup_removed_note(cleanup.removed)
    except OSError as exc:
        logger.warning("App %s: job cleanup could not complete on disable: %s", app_name, exc)
        result["job_cleanup"] = "failed: run records may remain"
        sel().log_api_access(
            caller="gateway",
            operation="jobs.deregister",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )


async def on_app_disable(
    app_name: str,
    app_info: dict[str, Any],
    *,
    run_app_hooks: bool = True,
    bounded_startup_cleanup: bool = False,
    startup_stopped: bool | None = None,
    keep_manifest_crons: bool = False,
) -> dict[str, Any]:
    """Called before an app is disabled — deregister routes and invoke shutdown hook.

    It also stops the app's long-lived sandboxed children in this process, after its
    own ``on_shutdown`` and before its routes and modules go, so no teardown that
    unloads the app's code leaves them running: the dashboard's, uninstall's and the
    hook reconciler's (a reload, a denied reinstall, an outside disable). A tree that
    does not confirm its stop is reported as ``sandboxed_children: "failed: ..."``.

    ``keep_manifest_crons=True`` is for a teardown that an enable of the same
    app follows at once (a code reload): the cron jobs its current manifest
    declares keep their id, run history and enabled state instead of being
    removed and recreated. Every other teardown removes all of the app's jobs.

    ``run_app_hooks=False`` skips the app's OWN ``on_shutdown`` hook while still
    doing everything the GATEWAY owns (route deregistration, cron cleanup). The
    caller passes it when there is no reason to believe the app is running: its
    shutdown hook is third-party code, and *starting* that code as part of
    withdrawing its permission to run would turn the security operation into an
    execution vector. Nothing that STOPS something is ever skipped by this flag. An
    app this gateway has not started since it came up (``boot_start.never_began``) is
    treated so whatever the caller passes, and is not started any more.

    ``bounded_startup_cleanup`` distinguishes trust withdrawal from ordinary
    disable. Ordinary disable waits until an owned detached startup task exits;
    trust withdrawal stays bounded and reports residual execution as a hard
    failure so the grant remains in place for a retry. Shared teardown passes a
    pre-established ``startup_stopped`` result so this function cannot repeat the
    ownership wait after other teardown work has begun.
    """
    result: dict[str, Any] = {}
    run_app_hooks = run_app_hooks and not boot_start.never_began(app_name)
    boot_start.note_handled(app_name)
    manifest = app_info.get("manifest", {})
    backend = manifest.get("backend", {})
    hooks = backend.get("hooks", {})

    # A startup hook may have been detached after its readiness deadline. It is
    # still third-party code with a live AppContext, so disable/revocation must
    # stop it even if the current manifest does not declare hooks. A resistant
    # task becomes a hard teardown failure; callers keep trust in place rather
    # than falsely claiming all app code stopped.
    if startup_stopped is None:
        startup_stopped = await stop_app_startup_hooks(app_name, bounded=bounded_startup_cleanup)
    if not startup_stopped:
        result["startup_cleanup"] = (
            "failed: detached startup hook is still running; teardown not started"
        )
        return result

    if hooks:
        sel().log_api_access(
            caller="gateway",
            operation="app_hooks_disable",
            outcome="started",
            resources=app_name,
        )

    # Invoke on_shutdown only after retained startup ownership is proven clear.
    # Trust withdrawal must stay bounded and must never overlap partially
    # initialized startup state with an unbounded third-party shutdown hook.
    shutdown_hook = hooks.get("on_shutdown", "")
    if shutdown_hook and _lifecycle_dispatcher and run_app_hooks and startup_stopped:
        success = await _lifecycle_dispatcher._invoke(
            app_name,
            shutdown_hook,
            await _lifecycle_dispatcher._prepare_context(app_info, phase="shutdown"),
            phase="shutdown",
        )
        result["hooks_shutdown"] = "ok" if success else "failed"

    # The app's own shutdown code had its chance to stop its children; what is left is
    # third-party code still running, ended here before the modules unload.
    from kiro_crew.apps.teardown import stop_sandboxed_children

    if (children_note := await stop_sandboxed_children(app_name)) is not None:
        result["sandboxed_children"] = f"failed: {children_note}"

    # Deregister routes
    if _route_registry:
        _route_registry.deregister_app_routes(app_name)

    # A disabled app has no live hooks, so a recorded failure would linger as a
    # stale claim about an app that is not wired up at all. Nor is there a load
    # to retry, so a backoff from a failed one ends too.
    clear_hook_health(app_name)
    hook_load_backoff.forget(app_name)

    # Shared source of truth: the app's hooks are now torn down, so drop its
    # loaded-signature record. Reached only past the startup-ownership guard
    # above, so a teardown that did NOT settle (retained startup task) leaves the
    # record in place and the reconciler keeps retrying rather than treating the
    # app as unloaded.
    clear_loaded_hook_signature(app_name)

    # Clean up cron jobs owned by this app. Keyed off the running cron
    # service, not the manifest grant -- see _cleanup_app_crons.
    await _cleanup_app_crons(app_name, result, keep_manifest_crons=keep_manifest_crons)

    # Stop and drop this app's durable job runs. Keyed off the registry, not
    # the manifest grant -- see _cleanup_app_jobs for why that distinction is
    # load-bearing on a revoked grant.
    await _cleanup_app_jobs(app_name, result)

    # Drop the lookup entry unconditionally, for the same reason the cleanup
    # above ignores the grant: a revoked capability must not survive in the
    # registry, and a conditional forget would leave the SDK published for the
    # rest of the gateway's life. The route guard re-reads the manifest so it
    # would refuse anyway, but the registry must not disagree with it.
    forget_sdk(app_name)

    return result


async def _start_app_hooks(
    name: str,
    app_info: dict[str, Any],
    *,
    cron_service: Any,
    broadcast_fn: Any,
    spawn_impl: Any,
) -> None:
    """Load one enabled app at gateway start: its crons, routes and startup hook.

    A single AppContext serves both routes and the startup hook, so a health change the
    startup hook makes is visible to route handlers (and vice versa), matching the
    on_app_enable approach.
    """
    from kiro_crew.apps.backend_runtime.restart import boot_refusal

    # Off-loop: a granted app's admission reads its installed row (``get_app``).
    denied = await asyncio.to_thread(
        app_execution_denied,
        name,
        action="hook_boot_register",
        app_root=_app_hook_root(name),
        caller="gateway",
    )
    if denied:
        logger.warning(
            "Startup: skipping hooks and crons for denied app %s: %s",
            name,
            denied,
        )
        if cron_service is not None:
            try:
                await disarm_app_crons_for_execution(name, cron_service)
            except (CronStoreUnreadable, CronStoreBusy, OSError) as exc:
                # The gateway's boot reconcile already disarmed this app's
                # jobs, or failed on the same store and left the scheduler
                # unarmed.
                logger.warning(
                    "Startup: could not disarm crons for denied app %s (%s)",
                    name,
                    type(exc).__name__,
                )
        if _route_registry:
            _route_registry.deregister_app_routes(name)
        # Same anti-churn record as on_app_enable's denied path: a hook-
        # declaring app the gateway refuses to run must be recorded so the
        # reconciler does not re-attempt it every tick. Record the SIGNATURE
        # ONLY (no manifest) so a later teardown runs no on_shutdown for an
        # app that never started (shutdown-only execution vector). Hookless
        # denied apps need no record (the reconciler ignores them).
        if manifest_declares_hooks(app_info):
            await record_hook_antichurn_signature(name, app_info)
        return

    # What the start of its backend asks. Nothing of the app is removed: its jobs stay and
    # are refused when they fire (``mcp_cron_vet._vet_app_owner_enabled``), and with
    # nothing recorded the hook reconciler asks again and loads it once it is admitted.
    excluded = await asyncio.to_thread(boot_refusal, name)
    if excluded:
        logger.warning("Startup: hooks and crons of app %s not loaded: %s", name, excluded)
        sel().log_api_access(
            caller="gateway",
            operation="app_hooks_boot",
            outcome="denied",
            resources=f"app={name}",
            error=excluded,
        )
        return

    # Reconcile app-declared crons into the running scheduler.
    if cron_service is not None:
        try:
            # Async register: awaits the CronSDK mutation API (bounded
            # store-lock spin offloaded to a worker thread), so the gateway
            # loop is never parked; timer arming is owned by CronService.
            registered = await register_app_crons_with_service(
                name, cron_service, create_folders=False
            )
            if registered:
                logger.info(
                    "Startup: registered %d cron(s) for app %s: %s",
                    len(registered),
                    name,
                    ", ".join(registered),
                )
            sel().log_api_access(
                caller="gateway",
                operation="app_crons_register",
                outcome="completed",
                resources=f"app={name} crons={registered}",
            )
        except Exception as exc:
            logger.exception("Startup: cron registration failed for %s", name)
            sel().log_api_access(
                caller="gateway",
                operation="app_crons_register",
                outcome="failed",
                resources=name,
                error=str(exc),
            )

    manifest = app_info.get("manifest", {})
    hooks = manifest.get("backend", {}).get("hooks", {})
    if not hooks:
        return

    ctx = await _prepare_app_context_from_info(app_info, cron_service, broadcast_fn, spawn_impl)

    # Register routes (if declared)
    routes_hook = hooks.get("routes", "")
    boot_wiring_ok = True
    if routes_hook and _route_registry:
        await _route_registry.register_app_routes(name, _app_hook_root(name), routes_hook, ctx)
        boot_wiring_ok = ctx.health.status == "healthy"

    # Invoke on_startup hook (if declared)
    startup_hook = hooks.get("on_startup", "")
    if startup_hook and _lifecycle_dispatcher:
        success = await _lifecycle_dispatcher._invoke(name, startup_hook, ctx, phase="startup")
        if success:
            logger.info("Startup hook invoked for: %s", name)
        boot_wiring_ok = boot_wiring_ok and success

    # Same publication as on_app_enable: the reason a hook failed must outlive
    # the context, or boot is the one path where it is collected and dropped.
    # No log line here on purpose: every site that marks the context degraded
    # already logs at ERROR itself (route_registry.py:142,151,159 and
    # lifecycle.py:352,396, plus the cancelled site via
    # _mark_cancelled_startup_residual at lifecycle.py:66), so an aggregate
    # would only re-log them, and only ever for this one caller.
    _publish_hook_health(name, ctx)

    # Shared source of truth: record what boot loaded so the out-of-process
    # reconciler starts already agreeing with the gateway and does not
    # reimport every app on its first tick. Recorded for any hook-declaring
    # app that got this far (a hookless one has already returned),
    # covering routes-only apps as well as those with on_startup -- but ONLY
    # when the wiring came up (same rule as ``on_app_enable``: an app that
    # marks itself degraded from a successful ``on_startup`` is still wired).
    # A boot-time import failure stays un-recorded so the reconciler
    # re-attempts it and picks the app up once a transient failure clears,
    # rather than freezing the degraded state as current.
    if boot_wiring_ok:
        # Cache the declared on_shutdown regardless of on_startup (routes-only
        # apps included; dispatcher no-ops when none is declared), so a later
        # CLI uninstall can stop background work this app spawned.
        if _lifecycle_dispatcher:
            await _lifecycle_dispatcher.cache_shutdown_for(app_info)
        await record_loaded_hook_signature(name, app_info)


async def on_gateway_startup(
    app_name: str,
    *,
    cron_service: Any = None,
    broadcast_fn: Any = None,
    spawn_impl: Any = None,
) -> None:
    """Load *app_name* when its start comes: its crons and routes, then its on_startup.

    Order matches on_app_enable. ``apps.boot_start`` calls this under the app's lifecycle
    lock, once its backend spawn is settled and at any time after the listener accepts, so
    the app is loaded as it is now: a CLI in another process holds no lock here. A failure
    is the caller's to log; nothing is recorded for the app then, so the hook reconciler
    tries it again.
    """
    if not _lifecycle_dispatcher:
        return
    app_info = await asyncio.to_thread(get_app, app_name)
    if not app_info or not app_info.get("enabled"):
        logger.info("Startup: %s is no longer enabled; not loaded", app_name)
        return
    await _start_app_hooks(
        app_name,
        app_info,
        cron_service=cron_service,
        broadcast_fn=broadcast_fn,
        spawn_impl=spawn_impl,
    )
    # AFTER its hooks, deliberately: only now has the app registered its runners, so a run
    # whose kind has none can be told apart from an app that has not loaded yet. It
    # resolves runs that a previous gateway process left mid-flight: a run must never be
    # left `running` forever, and must never silently vanish.
    sdk = get_sdk(app_name)
    if sdk is None:
        return
    try:
        interrupted = await asyncio.to_thread(sdk.reconcile)
        if interrupted:
            logger.info("Startup: %s: resolved %d interrupted job run(s)", app_name, interrupted)
            sel().log_api_access(
                caller="gateway",
                operation="jobs.reconcile",
                outcome="completed",
                resources=f"app={app_name} interrupted={interrupted}",
            )
    except Exception as exc:  # noqa: BLE001 - the app is loaded, whatever its run store says
        logger.exception("Startup: job reconciliation failed for %s", app_name)
        sel().log_api_access(
            caller="gateway",
            operation="jobs.reconcile",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )


#: One shared deadline for the whole backend-stop sweep at gateway shutdown.
#: The sweep runs inside the gateway's cooperative shutdown, which
#: ``GRACEFUL_SHUTDOWN_SECS`` caps at 10s before the supervisor force-exits;
#: each individual stop can spend up to the 5s SIGTERM grace before its SIGKILL
#: escalation, so the stops run concurrently and this bound keeps the sweep as
#: a whole from consuming the budget the rest of cleanup still needs. The
#: sandboxed-child sweep runs beside it and is cut at the same bound.
_BACKEND_STOP_BUDGET_SECS = 6.0


def _apps_never_loaded(enabled: list[dict[str, Any]]) -> list[str]:
    """The apps of *enabled* that declare an ``on_shutdown`` hook and that this gateway has
    not loaded."""
    names = []
    for app_info in enabled:
        backend = (app_info.get("manifest") or {}).get("backend") or {}
        name = app_info.get("name", "")
        if (backend.get("hooks") or {}).get("on_shutdown") and loaded_hook_manifest(name) is None:
            names.append(name)
    return names


async def on_gateway_shutdown() -> None:
    """Called during gateway shutdown — invoke on_shutdown hooks for enabled
    apps, then stop the backend processes this gateway spawned.

    The backend stop is the load-bearing half. Spawned backends are child
    processes of the gateway: without an explicit stop they reparent to PID 1
    when the gateway exits and keep listening on their ports, so anything
    probing those ports reads a stopped gateway as "connected". The next boot
    reaps them only lazily (``_reap_stale_app_backends``), which does not help
    a gateway that stays down. Hooks run FIRST so an app's ``on_shutdown``
    still has its own backend alive.

    Stop targets come from the runtime tracking table
    (:func:`spawned_backend_names`), never from persisted ``enabled`` metadata:
    the metadata filter is wrong in both directions here (it would signal an
    ADOPTED externally-managed backend whose contract is to survive gateway
    exit, and it would miss a still-running child whose app was disabled
    cross-process, metadata-only). It also keeps :func:`stop_app_backend` — and
    its pidfile-record erasure — away from apps with nothing running, so a
    retained prior-generation orphan record stays recoverable by the next
    boot's stale-reap.
    """
    from kiro_crew.apps.backend_runtime.restart import boot_refusal

    try:
        # list_apps() walks the apps dir (two file reads per app) — off the
        # loop. Inside the try: the sweep in the finally block must run even
        # when this walk raises, or a filesystem failure during shutdown would
        # skip stopping the backends this gateway spawned.
        installed = await asyncio.to_thread(list_apps)
        # An app that had not started when the stop came has run no code in this process,
        # so it has nothing to shut down and its hook must not be what starts it.
        enabled = [
            a for a in installed if a.get("enabled") and not boot_start.never_began(a["name"])
        ]

        if _lifecycle_dispatcher and enabled:
            # An app that was never loaded because the host's policy excludes it has
            # nothing to stop, so none of its code runs here either.
            excluded = [
                name
                for name in _apps_never_loaded(enabled)
                if await asyncio.to_thread(boot_refusal, name)
            ]
            invoked = await _lifecycle_dispatcher.dispatch_shutdown(enabled, skip=excluded)
            if invoked:
                logger.info("Shutdown hooks invoked for: %s", ", ".join(invoked))
    finally:
        # The sweep MUST run even when hook dispatch hangs or raises: hooks are
        # third-party code, and dispatch awaits an invoked on_shutdown hook to
        # completion — so a wedged hook would hold this coroutine until the
        # gateway's graceful-shutdown deadline CANCELS it right here. Running
        # the sweep from the finally block means that cancellation still stops
        # the spawned backends (a task may keep awaiting during cleanup after
        # a single cancel request), instead of force-exiting with every one of
        # them orphaned — the exact defect this function exists to fix. The
        # sandboxed-child sweep runs beside it under the same bound, so the two
        # together take no more of the graceful budget than the backend sweep.
        backends, _ = await asyncio.gather(
            _stop_spawned_backends(), _stop_sandboxed_children(), return_exceptions=True
        )
        if isinstance(backends, BaseException):
            raise backends

    # Shutdown hooks have run (they needed the cached on_shutdown callables while
    # the cache was still valid) and backends are stopped. Drop the whole shutdown
    # cache now: this sweep does not go through per-app unload_app_modules, so
    # without this a callable captured this generation would survive into an
    # in-process gateway restart and be selected to stop a NEWLY loaded worker.
    clear_all_shutdown_callables()


async def _stop_sandboxed_children() -> None:
    """Stop every long-lived sandboxed child an in-process app started here.

    ``stop_all_children`` asks every tree to end before it waits on any, so a stop
    ends each through its own SIGTERM grace. The wait for them to confirm is cut at
    ``_BACKEND_STOP_BUDGET_SECS``: one child's grace may be 30s, and the graceful
    shutdown has 10s for everything. A tree still ending at the cut ends with this
    process anyway (``apps/backend_sdk/children.py``: the supervisor's control pipe on
    Linux, the Job's last handle on Windows). The wait is shielded, so the cut releases
    shutdown without cancelling it. Never raises: shutdown goes on.
    """
    try:
        from kiro_crew.apps.sandboxed_child_host import stop_all_children

        await asyncio.wait_for(asyncio.shield(stop_all_children()), _BACKEND_STOP_BUDGET_SECS)
    except asyncio.TimeoutError:
        logger.warning(
            "sandboxed children did not confirm their stop within %.0fs at gateway "
            "shutdown; they end with this process",
            _BACKEND_STOP_BUDGET_SECS,
        )
    except Exception:  # noqa: BLE001 - shutdown must still finish
        logger.warning("stopping sandboxed children at shutdown failed", exc_info=True)


async def _stop_spawned_backends() -> None:
    """Stop every backend this gateway spawned, concurrently, under one budget.

    Deliberately NOT gated on ``_lifecycle_dispatcher`` or on the enabled list:
    backends are started by the boot path independently of the hooks system, so
    neither absence may leave them orphaned. The tracking-table read takes the
    module lock — off the loop like every other blocking step.
    """
    names = await asyncio.to_thread(_backends_to_stop)
    if names:
        await _stop_backends(names, subprocess_executor())


def _backends_to_stop() -> list[str]:
    """The tracked backends, read once no spawn has an untracked child. Blocking.

    A spawn publishes its record a moment after it launches the child. Read earlier, that
    child would be on nobody's list and outlive the gateway with no pidfile row to find
    it by.
    """
    launching = wait_for_launches(boot_start.LAUNCH_SETTLE_SECS)
    if launching:
        logger.warning(
            "app backends still being launched at gateway shutdown: %s", ", ".join(launching)
        )
    return spawned_backend_names()


#: Every backend stop a shutdown sweep has handed to a worker and that has not
#: returned yet, with its app name, whichever sweep started it. A stop drops the
#: backend's tracking and pidfile records before it signals, so once it runs,
#: only this table still knows the stop is unfinished: the exit sweep waits on it
#: before the hard exit. Added on the loop, dropped from the worker thread that
#: finishes the stop. Each also carries whether it is on the shared subprocess
#: pool, which may never start it: the only stops a sweep may cancel and replace. A stop on an exit sweep's
#: own pool starts at once and is never cancelled, so a sweep waiting on it never
#: ends its wait on a cancellation while the live stop runs elsewhere.
_unfinished_stops: dict[concurrent.futures.Future[bool], tuple[str, bool]] = {}
#: Re-entrant: cancelling a queued stop under it runs ``_forget_stop`` at once.
_unfinished_stops_lock = threading.RLock()


def _submit_stop(
    executor: Executor, name: str, *, own_pool: bool = False
) -> concurrent.futures.Future[bool]:
    """Start *name*'s stop, or hand back the one another sweep already started.

    A second stop of a backend finds it untracked and returns at once, so a sweep
    waiting on that one would not wait for the stop that signalled it. An exit
    sweep (*own_pool*, a worker per backend) cancels and replaces a stop still
    queued on the shared pool, which has signalled nothing and may never leave a
    saturated pool; every other stop it finds is shared. Submitted and recorded
    under one hold of the lock: the stop can drop the backend's tracking as soon
    as it runs, and a sweep that then finds it in neither place would leave it
    unwaited.
    """
    with _unfinished_stops_lock:
        for running, (owner, shared) in list(_unfinished_stops.items()):
            if owner != name or running.done():
                continue
            # ``cancel`` succeeds only on a stop no worker has picked up yet.
            if not (own_pool and shared and running.cancel()):
                return running
        future = executor.submit(stop_app_backend, name)
        _unfinished_stops[future] = (name, not own_pool)
    future.add_done_callback(_forget_stop)
    return future


def _forget_stop(future: concurrent.futures.Future[bool]) -> None:
    with _unfinished_stops_lock:
        _unfinished_stops.pop(future, None)


async def _stop_backends(names: list[str], executor: Executor) -> None:
    """Stop each of *names* on *executor*, concurrently, under one budget."""
    # Each stop signals a process group and waits on it — blocking syscalls,
    # so offloaded to the subprocess executor. All stops start CONCURRENTLY
    # under ONE shared deadline: awaiting them serially would multiply the
    # per-app SIGTERM grace by the number of apps and blow the gateway's
    # cooperative shutdown budget, so the supervisor's force-exit would orphan
    # every backend the sweep had not reached yet.
    await _await_stops([(name, _submit_stop(executor, name)) for name in names])


async def _await_stops(stops: list[tuple[str, concurrent.futures.Future[bool]]]) -> None:
    """Await *stops* (``(app name, future)``) under one budget, then log each result."""
    names = [name for name, _ in stops]
    gathered = asyncio.gather(
        *(asyncio.wrap_future(future) for _, future in stops), return_exceptions=True
    )
    try:
        # The gather is SHIELDED so a deadline overrun (or a cancellation of
        # this coroutine) releases the caller WITHOUT cancelling the stops.
        # The executor is shared with the rest of shutdown, so a stop can
        # still be QUEUED when the deadline fires — cancelling it then would
        # drop it before stop_app_backend ever ran, and that backend would
        # never be signalled at all. A running stop's thread cannot be
        # interrupted anyway; the shield extends the same guarantee to the
        # queued ones, which keep running in the background.
        results = await asyncio.wait_for(
            asyncio.shield(gathered),
            timeout=_BACKEND_STOP_BUDGET_SECS,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "app backend stop sweep did not finish within %.0fs at gateway "
            "shutdown; unfinished stops continue in the background: %s",
            _BACKEND_STOP_BUDGET_SECS,
            ", ".join(names),
        )
        return
    for name, result in zip(names, results):
        if isinstance(result, BaseException):
            logger.warning(
                "stopping backend for app %r on gateway shutdown failed: %s",
                name,
                result,
            )
        elif result:
            logger.info("Stopped app backend on gateway shutdown: %s", name)


async def stop_spawned_backends_at_exit() -> None:
    """Finish every backend stop before the process exits, under one budget.

    The gateway's exit path calls this after the graceful shutdown, whether that
    finished or ran out of time. :func:`on_gateway_shutdown` is a dashboard cleanup
    hook, and the web server runs its cleanup hooks only after its in-flight
    requests have drained. A request that outlives the graceful budget (an open
    ``/api/logs`` stream waits up to 30s between entries) means the budget cuts the
    shutdown before any cleanup hook runs. The hard exit that follows would then
    leave every spawned backend, with its sandbox wrapper, running under PID 1 and
    still holding its port.

    A stop drops the tracking and pidfile records before it signals, then waits up
    to 5s before its SIGKILL escalation, and the hard exit ends any stop still in
    that wait, or still queued, leaving a backend nothing records. So this awaits
    two kinds of stop together. A stop the cleanup hook started and that is
    already running is awaited where it runs. One still queued is cancelled: it
    has not dropped its records, so its backend is still tracked. Every backend
    still tracked is then stopped on its own worker, rather than a slot in the
    shared subprocess pool, so every SIGTERM goes out at once. With nothing
    running and nothing tracked, it returns at once.
    """
    # The tracked backends first, then the unfinished stops: a stop that drops a
    # backend's tracking was recorded before it could run (``_submit_stop``), so a
    # backend another sweep is stopping meanwhile is in one list or the other.
    names = await asyncio.to_thread(_backends_to_stop)
    with _unfinished_stops_lock:
        unfinished = list(_unfinished_stops.items())
        # ``cancel`` succeeds only on a stop no worker has picked up yet, and such
        # a stop has not dropped its backend's tracking, so ``names`` holds it.
        # Only a shared-pool stop: another exit sweep's own stop starts at once.
        stops = [
            (name, future)
            for future, (name, shared) in unfinished
            if not (shared and future.cancel())
        ]
    if not names:
        if stops:
            await _await_stops(stops)
        return
    pool = ThreadPoolExecutor(max_workers=len(names), thread_name_prefix="mc-exit-backend-stop")
    try:
        await _await_stops(
            stops + [(name, _submit_stop(pool, name, own_pool=True)) for name in names]
        )
    finally:
        pool.shutdown(wait=False)


def stop_spawned_backends_blocking() -> None:
    """:func:`stop_spawned_backends_at_exit` for the second signal's force exit.

    That exit runs on a thread of its own and ends in a hard exit, which would
    leave every backend still tracked running under PID 1. The sweep stops each
    backend on a worker of its own and only waits for them, so it needs no
    particular loop and runs on a fresh one here. Bounded by the sweep's budget.
    """
    asyncio.run(stop_spawned_backends_at_exit())


# Imported with the dashboard, which is what spawns backends, so registered then.
register_force_exit_stop("App backends", stop_spawned_backends_blocking)
