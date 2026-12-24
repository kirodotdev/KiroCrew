"""The app platform's boot work in ``start_dashboard``.

Warming the PreToolUse gate's builtin app names and the materialized-agent snapshot,
and starting the app backends (whose boot pass also reconciles each admitted enabled
app's resources), in one wave, with the App SDK gateway hooks system.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        _RESTART_STEADY_INTERVAL,
        DashboardState,
        cautious_boot,
        init_hook_reconciler,
        init_hooks_system,
        logger,
        on_gateway_shutdown,
        on_gateway_startup,
        refresh_materialized_agents,
        revive_lost_app_backends,
        shutdown_event,
        start_enabled_app_backends,
        stop_hook_reconciler,
        subprocess_executor,
    )


async def _warm_builtin_app_names() -> None:
    """Warm the PreToolUse gate's first-party (builtin) app sets on the executor.

    The discovery walk touches the filesystem and must not run on the event loop.
    The gate's app-own-server auto-approve then does a pure in-memory membership
    test with zero I/O; an empty set (should this fail) fails closed (owns-server
    calls prompt). ``publish_gate_app_trust`` does the work, and the gateway runs it
    again after every app lifecycle or trust change, so this is only the first fill.
    """
    from kiro_crew.apps.builtin_adoption_gate import publish_gate_app_trust

    await asyncio.get_running_loop().run_in_executor(subprocess_executor(), publish_gate_app_trust)


async def _warm_materialized_agents() -> None:
    """Prime the materialized-agent snapshot on the executor. The resolver's read
    path does zero filesystem work, so this boot scan (plus the one
    `_register_agents` does after it writes) is what keeps the snapshot current
    without ever scanning on the event loop.
    """
    try:
        await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), refresh_materialized_agents
        )
    except Exception:  # noqa: BLE001 — a warm failure only costs one fallback
        logger.debug("Failed to warm materialized agent names", exc_info=True)


def _once(run: Callable[[], Awaitable[None]]) -> Callable[[], asyncio.Future[None]]:
    """A starter that runs *run* as one task, however many times it is called."""
    box: list[asyncio.Future[None]] = []

    def start() -> asyncio.Future[None]:
        if not box:
            box.append(asyncio.ensure_future(run()))
        return box[0]

    return start


async def _start_app_backends(app: web.Application, state: DashboardState) -> None:
    """Start the enabled apps' backends and wire the App SDK gateway hooks system.

    Runs after the dashboard port is reserved, so every backend is spawned with the
    reserved socket's own name as its origin evidence, and before
    ``runner.setup()``, so an app's startup hooks find its backend running.
    """
    # Start backends for enabled apps on the subprocess_executor bulkhead:
    # the startup stale-reap shells out to `ps` per orphan and may SIGTERM→
    # sleep→SIGKILL for seconds, and start_app_backend blocks on a survival
    # poll — all wedge-prone blocking work that would freeze this event loop
    # if run inline. subprocess_executor (not the default to_thread pool)
    # isolates it so a hung `ps` cannot starve asyncio's default executor
    # (the RFC's bulkhead intent).
    await cautious_boot.pause_before("app backends")
    started_apps = await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), start_enabled_app_backends
    )
    if started_apps:
        logger.info("Started %d app backend(s): %s", len(started_apps), ", ".join(started_apps))

    # Both adapters are shared with the enable path (apps/routes_enable.py) so the two
    # entry points cannot drift into giving an app different capabilities.
    from kiro_crew.apps.event_bus import build_broadcast_fn
    from kiro_crew.apps.spawn_sdk import build_spawn_impl

    _app_event_broadcast = build_broadcast_fn(state.broadcast_ws)
    _app_spawn = build_spawn_impl(state.subagents)

    # Initialize App SDK Gateway Hooks system
    init_hooks_system(
        app,
        cron_service=state.crons,
        broadcast_fn=_app_event_broadcast,
        spawn_impl=_app_spawn,
    )

    async def _hooks_startup(app_: web.Application) -> None:
        # Wire app admission without opening its store before the listener binds.
        from kiro_crew.shared_crew.wiring import install

        install(state)
        await on_gateway_startup(
            cron_service=state.crons,
            broadcast_fn=_app_event_broadcast,
            spawn_impl=_app_spawn,
        )
        # App dev-mode live reload: watch dev-flagged apps' ui/ dirs and
        # broadcast app_reload WS events on change (see apps/dev_mode.py).
        from kiro_crew.apps.dev_mode import init_dev_mode_watcher

        await init_dev_mode_watcher(state.broadcast_ws)

        # App hook reconciler: the CLI (`kirocrew app enable/disable/install/
        # uninstall`) mutates apps on disk in a DIFFERENT process and never
        # notifies this gateway, so without reconciliation a CLI reinstall leaves
        # the old backend.hooks module live, its on_startup task running, and its
        # .app_secret stale. This poll reloads changed hooks in-process — the same
        # "CLI writes disk, gateway reconciles" contract already used for crons
        # and UI files. Started AFTER on_gateway_startup so the boot pass has
        # already recorded its loaded-hook signatures in the shared registry and
        # the reconciler's first tick sees no drift. Synchronous + IO-free, so it
        # adds nothing before the dashboard socket binds.
        init_hook_reconciler(
            cron_service=state.crons,
            broadcast_fn=_app_event_broadcast,
            spawn_impl=_app_spawn,
        )

    app.on_startup.append(_hooks_startup)

    async def _run_app_shutdown() -> None:
        # Stop the background pollers BEFORE the gateway hook shutdown sweep.
        # The reconciler and the dev-mode watcher can each LOAD/START app hooks
        # on a tick; if either is still live while on_gateway_shutdown() tears
        # hooks down, a poll landing mid-sweep could re-import a module or spawn
        # an on_startup task AFTER it was torn down, so that app's code would
        # survive an in-process gateway restart. Cancelling them first also stops
        # their module-global tasks from leaking stale gateway service handles /
        # a stale broadcast_ws across the restart. Await cancellation so neither
        # can fire one more tick during the sweep.
        from kiro_crew.apps.dev_mode import stop_dev_mode_watcher

        # on_gateway_shutdown() is the sweep that actually tears down app
        # backends; it MUST run even if stopping a poller hangs (its bounded
        # drain can burn its budget) or raises, otherwise a spawned app backend
        # survives gateway exit. Stop the pollers first (preserving the
        # no-tick-during-sweep ordering) but never let a stop failure abort the
        # sweep: catch and log it, then always run on_gateway_shutdown.
        try:
            await stop_dev_mode_watcher()
            await stop_hook_reconciler()
        except Exception:
            logger.exception(
                "Error stopping background pollers on shutdown; proceeding to the "
                "gateway hook shutdown sweep so app backends are torn down"
            )
        try:
            await on_gateway_shutdown()
        except Exception:  # noqa: BLE001 — one cleanup hook must not suppress later hooks
            logger.exception("Gateway hook shutdown sweep failed")

    # One shutdown task, shared: the gateway's stop starts it BEFORE it closes the listener,
    # so a routed backend's SIGTERM drain can still post its queued audit rows, and waits a
    # bounded time for it. The cleanup hook awaits the same task, so a sweep that outlasts
    # that wait is neither cancelled nor run again (each app's hook runs once per stop).
    _shutdown_once = _once(_run_app_shutdown)

    async def _hooks_shutdown(app_: web.Application) -> None:
        await asyncio.shield(_shutdown_once())

    state._app_shutdown_before_close = _shutdown_once
    app.on_cleanup.append(_hooks_shutdown)


def _kick_default_app_installs(state: DashboardState) -> None:
    """Install the edition's default registry apps as a tracked background task.

    Kicked after the listener serves, like ``_kick_crewmate_prune``: an install
    clones and builds, so it must never sit between the bind and
    ``KIROCREW_READY``. Nothing waits on it. The public edition declares no
    defaults, so there the pass reads one empty list and returns.
    """
    from kiro_crew.apps.default_installs import reconcile_default_installs

    # No catch here: the pass handles every failure itself and re-raises only
    # ``PlatformCompositionError``, which must surface rather than degrade.
    task = asyncio.create_task(reconcile_default_installs())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _apply_builtin_adoptions(app: web.Application) -> None:
    """Swap staged former built-ins onto their own repository, BEFORE any route exists.

    Network-free (the fetch happened in an earlier run's background staging), and
    awaited before ``_register_mcp_routes``, ``register_all`` and
    ``register_builtin_apps``: a released wheel copy then never registers a route,
    and on Windows its store is never open while the tree is swapped. Then stores
    on *app* the packages ``routes.system.register`` skips, read off the event
    loop because the read walks the shipped manifests and the app records.
    """
    from kiro_crew.apps.builtin_adoption import apply_builtin_adoptions, released_builtin_packages
    from kiro_crew.apps.builtins import BUILTIN_NAMES
    from kiro_crew.dashboard.routes.system import RELEASED_BUILTIN_PACKAGES

    # No catch: the pass handles each app's failure itself and re-raises only
    # ``PlatformCompositionError`` and cancellation.
    outcomes = await apply_builtin_adoptions()
    if outcomes:
        logger.info("Built-in adoption: %s", outcomes)
    app[RELEASED_BUILTIN_PACKAGES] = await asyncio.to_thread(
        released_builtin_packages, BUILTIN_NAMES
    )


def _kick_builtin_adoption_staging(state: DashboardState) -> None:
    """Fetch pinned former built-ins in the background, after the listener serves.

    Never mutates an app record; the swap happens at the next boot. Nothing
    waits on it, and it returns at once when nothing is pinned.
    """
    from kiro_crew.apps.builtin_adoption import stage_builtin_adoptions
    from kiro_crew.apps.builtin_adoption_pins import adoption_pin_names

    if not adoption_pin_names():
        return
    task = asyncio.create_task(stage_builtin_adoptions())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_interrupted_update_sweep(state: DashboardState) -> None:
    """Sweep what a killed app update left beside the app, after the listener serves.

    A tracked background task (``manager.sweep_interrupted_updates``): it lists the
    apps directory and may delete whole retired trees, so it never runs before the
    bind. Nothing waits on it; each app is swept under its lifecycle lock.

    Then, with every tree back in place, the installed Apps' Crew API grants get what
    an uninstall, a disable or an update could not write
    (``crew_api_grant.reconcile_after_listen``, which only takes access away), and the apps an older build installed get the
    copy of their UI scripts the UI route serves (``protected_app_ui``), once per
    data home; a script read before this finishes takes the same copy itself.
    """
    from kiro_crew.apps import protected_app_ui
    from kiro_crew.apps.crew_api_grant import reconcile_after_listen
    from kiro_crew.apps.manager import apps_dir, sweep_interrupted_updates

    async def _sweep_then_capture() -> None:
        await sweep_interrupted_updates()
        await reconcile_after_listen()
        await asyncio.to_thread(protected_app_ui.capture_existing, apps_dir())

    task = asyncio.create_task(_sweep_then_capture())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_app_backend_backstop(state: DashboardState) -> None:
    """Run the app-backend backstop sweep on the restart cadence until gateway shutdown.

    A tracked background task, after the bind: boot's spawn pass has run, so the first
    sweep only sees what that pass and every later lifecycle path left untracked. The
    sweep spawns, so it runs on the subprocess executor like the boot pass.
    """

    async def _backstop() -> None:
        while not shutdown_event.is_set():
            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=_RESTART_STEADY_INTERVAL)
                return
            except asyncio.TimeoutError:
                pass
            try:
                await asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(), revive_lost_app_backends
                )
            except Exception:  # noqa: BLE001 — a dead backstop is the gap it exists to bound
                logger.warning("App backend backstop sweep failed", exc_info=True)

    task = asyncio.create_task(_backstop())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
