"""The app platform's boot work in ``start_dashboard``.

Before the whole application answers: warming the PreToolUse gate's builtin app names and the
materialized-agent snapshot, retiring the records of built-ins that moved into core,
settling what each enabled app may do (``_settle_apps``) and wiring the App SDK gateway
hooks system. After it: letting the enabled apps start (``_kick_app_start``) and the
background passes over them.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        _RESTART_STEADY_INTERVAL,
        DashboardState,
        await_crewmate_prune_settled,
        boot_start,
        cautious_boot,
        cleanup_migrated_builtin,
        init_hook_reconciler,
        init_hooks_system,
        logger,
        on_gateway_shutdown,
        on_gateway_startup,
        refresh_materialized_agents,
        register_pre_exec_stop,
        revive_lost_app_backends,
        shutdown_event,
        start_enabled_app_backends,
        stop_hook_reconciler,
        subprocess_executor,
        vet_enabled_apps,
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

    ``start_dashboard`` runs it beside route registration, once the start's agent
    specs are settled and adoption is done, and awaits it before
    ``_settle_apps``: nothing between the two writes a spec folder.
    """
    try:
        await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), refresh_materialized_agents
        )
    except Exception:  # noqa: BLE001 — a warm failure only costs one fallback
        logger.debug("Failed to warm materialized agent names", exc_info=True)


async def _retire_migrated_builtins() -> None:
    """Retire the records of built-ins whose function moved into core, once each.

    Idempotent, and off the loop: it reads and moves files under the data dir, and a
    wedged one must not block the start. One that fails is logged and tried next start.
    """
    from kiro_crew.apps.builtins import _MIGRATED_BUILTINS

    def _run() -> None:
        for name in _MIGRATED_BUILTINS:
            try:
                result = cleanup_migrated_builtin(name)
                if not result.ok:
                    logger.warning("migrated builtin cleanup failed for %s: %s", name, result.error)
                elif result.message and "cleaned up" in result.message:
                    logger.info("migrated builtin cleanup: %s: %s", name, result.message)
            except Exception:  # noqa: BLE001 -- one app's failure must not stop the start
                logger.debug("migrated builtin cleanup skipped for %s", name)

    await asyncio.to_thread(_run)


def _app_hook_services(state: DashboardState) -> dict[str, Any]:
    """The gateway services an app's hook context is built from.

    Both adapters are shared with the enable path (apps/routes_enable.py) so the two
    entry points cannot drift into giving an app different capabilities.
    """
    from kiro_crew.apps.event_bus import build_broadcast_fn
    from kiro_crew.apps.spawn_sdk import build_spawn_impl

    return {
        "cron_service": state.crons,
        "broadcast_fn": build_broadcast_fn(state.broadcast_ws),
        "spawn_impl": build_spawn_impl(state.subagents),
    }


async def _settle_apps(app: web.Application, state: DashboardState) -> None:
    """Decide what every app may do and wire the hooks system, BEFORE the gateway answers.

    Each enabled app is owed its start from here on (``apps.boot_start``), and
    :func:`_kick_app_start` lets them start once the whole application answers. The
    listener of a staged start accepts earlier, and leaves everything that reaches an
    app to that moment.
    Everything that withdraws something happens here: a denied app's agents, skills and
    MCP servers are off disk, and no orphaned backend is left, before any request,
    session or cron can meet them. Starting an app is what waits.

    Runs after the dashboard port is reserved and exported, so every backend is spawned
    with the reserved socket's own name as its origin evidence.
    """
    # On the subprocess_executor bulkhead: the stale-reap shells out to `ps` per orphan
    # and may SIGTERM→sleep→SIGKILL for seconds, which would freeze this event loop if
    # run inline. subprocess_executor (not the default to_thread pool) isolates it so a
    # hung `ps` cannot starve asyncio's default executor (the RFC's bulkhead intent).
    apps = await asyncio.get_running_loop().run_in_executor(subprocess_executor(), vet_enabled_apps)
    # With agent.apps_ui_protected_copy on, the dashboard runs the gateway's own copy of an
    # app's UI scripts with the owner's session. The copy of an app an older build installed
    # is taken from the app's folder, once. A session can write that folder, so the copy is
    # taken before the accept, and not later. One file check once it is done. The one start
    # after such an upgrade reads each app's scripts, 8 MiB a file at most: 1.8 s for 150
    # apps with a script of that size (Linux). It waits START_LOCK_WAIT_SECS at most for
    # locks another process holds. A copy that cannot be taken leaves its scripts unserved,
    # and never stops the start.
    from kiro_crew.apps import protected_app_ui
    from kiro_crew.apps.manager import apps_dir

    try:
        await asyncio.to_thread(
            protected_app_ui.capture_existing,
            apps_dir(),
            lock_wait=protected_app_ui.START_LOCK_WAIT_SECS,
        )
    except Exception:  # noqa: BLE001 -- the copy protects one route, not the start
        logger.warning("Could not keep copies of the installed apps' UI scripts", exc_info=True)
    boot_start.arm(apps)

    # Initialize App SDK Gateway Hooks system
    services = _app_hook_services(state)
    init_hooks_system(app, **services)

    async def _hooks_startup(app_: web.Application) -> None:
        # Wire app admission without opening its store before the listener binds.
        from kiro_crew.shared_crew.wiring import install

        install(state)
        # App dev-mode live reload: watch dev-flagged apps' ui/ dirs and
        # broadcast app_reload WS events on change (see apps/dev_mode.py). Its first
        # step settles which app may serve its UI from outside its folder, in a record
        # the Linux sandbox seals only once the file exists, so it runs before any
        # session can start and an error in it stops the start.
        from kiro_crew.apps.dev_mode import init_dev_mode_watcher

        await init_dev_mode_watcher(state.broadcast_ws)

        # App hook reconciler: the CLI (`kirocrew app enable/disable/install/
        # uninstall`) mutates apps on disk in a DIFFERENT process and never
        # notifies this gateway, so without reconciliation a CLI reinstall leaves
        # the old backend.hooks module live, its on_startup task running, and its
        # .app_secret stale. This poll reloads changed hooks in-process — the same
        # "CLI writes disk, gateway reconciles" contract already used for crons
        # and UI files. Its first step publishes the apps' frame origins for the
        # dashboard CSP, which a page loaded right after the accept needs. It leaves an
        # app that is still owed its start alone (``boot_start``). Synchronous + IO-free,
        # so it adds nothing before the dashboard socket accepts.
        init_hook_reconciler(**services)

    app.on_startup.append(_hooks_startup)

    async def _stop_app_start(app_: web.Application) -> None:
        # Before the web server waits for its requests in flight: one that waits for a
        # starting app, or for the lifecycle lock its start holds, would otherwise use up
        # the graceful shutdown and leave none for the cleanup hook below. The gateway's
        # stop runs _run_app_shutdown first, which asks for the same.
        boot_start.request_stop()

    app.on_shutdown.append(_stop_app_start)
    # An in-place restart runs neither hook. Registered before the whole application
    # answers, so no restart request can come first.
    unregister_stop = register_pre_exec_stop("App start", boot_start.stop_before_exec)

    async def _run_app_shutdown() -> None:
        # First wait for each start still in progress to be over: it loads hooks, and it
        # holds the lifecycle lock the reconciler's final pass takes.
        # Then stop the background pollers BEFORE the gateway hook shutdown sweep.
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
            await boot_start.stop()
            unregister_stop()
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
    from kiro_crew.dashboard.shared_task import once

    _shutdown_once = once(_run_app_shutdown)

    async def _hooks_shutdown(app_: web.Application) -> None:
        await asyncio.shield(_shutdown_once())

    state._app_shutdown_before_close = _shutdown_once
    app.on_cleanup.append(_hooks_shutdown)


def _kick_app_start(state: DashboardState) -> None:
    """Let the enabled apps start, once the gateway answers: those somebody needs, then the rest.

    ``apps.boot_start`` says which one starts when. The apps the first chat has tools or
    its memory from are asked for here. The apps nobody asks for wait until the start's
    own work for the page is over. Nothing on the readiness path waits for any of them.
    """

    from kiro_crew.apps.manager import get_app
    from kiro_crew.dashboard import quiet_queue
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    # A pool of its own, while apps still start: an app can install its dependencies for
    # minutes, and a person's enable and the stop of a backend need the subprocess
    # executor's workers.
    pool = EnqueueOnlyThreadPoolExecutor(
        max_workers=boot_start.MOST_AT_ONCE, thread_name_prefix="app-start"
    )

    def _spawn_blocking(name: str) -> None:
        # The app as it is now: a CLI in another process holds no lock here.
        app_info = get_app(name)
        if app_info and app_info.get("enabled"):
            start_enabled_app_backends([app_info], stopping=boot_start.stopping)

    async def _spawn(name: str) -> None:
        await asyncio.get_running_loop().run_in_executor(pool, _spawn_blocking, name)

    async def _load(name: str) -> None:
        # A startup hook can bind a Bot to a session, which the prune must judge first.
        await await_crewmate_prune_settled(state, before="app startup hooks")
        # Its ``on_startup`` runs on this loop, and may block it.
        watchdog = getattr(state, "_loop_watchdog", None)
        with contextlib.nullcontext() if watchdog is None else watchdog.while_an_app_starts():
            await on_gateway_startup(name, **_app_hook_services(state))

    boot_start.begin(_spawn, _load)

    async def _for_the_first_chat() -> None:
        from kiro_crew.memory_provider.resolver import provider_app

        await cautious_boot.pause_before("app backends")
        boot_start.ask(await asyncio.to_thread(provider_app))
        boot_start.start_serving()

    first = asyncio.create_task(_for_the_first_chat(), name="apps-for-the-first-chat")
    state._background_tasks.add(first)
    first.add_done_callback(state._background_tasks.discard)

    def _person_is_served() -> bool:
        """Whether a session starts or a turn runs, here or on a channel."""
        try:
            return bool(state.running_session_keys()) or state.sessions.any_active_turn()
        except Exception:  # noqa: BLE001 - an app start that cannot tell goes on
            logger.debug("Could not read what the sessions are doing", exc_info=True)
            return False

    async def _the_rest() -> None:
        await asyncio.wait({first})
        await boot_start.start_the_rest(_person_is_served)
        await boot_start.wait_until_all_started()
        pool.shutdown(wait=False)

    quiet_queue.when_idle(state, "app starts", _the_rest)


def _kick_default_app_installs(state: DashboardState) -> None:
    """Install the edition's default registry apps as a tracked background task.

    The task is there when the gateway says ready, for an edition that waits for it, and
    does nothing until the jobs of the start may begin: an install clones and builds, so it
    must never sit between the bind and ``KIROCREW_READY``. Nothing here waits on it. The
    public edition declares no defaults, so there the pass reads one empty list and returns.
    """
    from kiro_crew.apps.default_installs import reconcile_default_installs
    from kiro_crew.dashboard import tab_restore

    # No catch here: the pass handles every failure itself and re-raises only
    # ``PlatformCompositionError``, which must surface rather than degrade.
    task = asyncio.create_task(
        reconcile_default_installs(functools.partial(tab_restore.until_jobs_may_start, state))
    )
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

    An app whose wheel copy is gone is swapped in as soon as it is fetched; any other
    at the next boot. Nothing waits on it, and it returns at once when nothing is pinned.
    """
    from kiro_crew.apps.builtin_adoption import stage_builtin_adoptions
    from kiro_crew.apps.builtin_adoption_pins import adoption_pin_names

    if not adoption_pin_names():
        return
    task = asyncio.create_task(stage_builtin_adoptions(state=state))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_interrupted_update_sweep(state: DashboardState) -> None:
    """Sweep what a killed app update left beside the app, after the listener serves.

    A tracked background task (``manager.sweep_interrupted_updates``): it lists the
    apps directory and may delete whole retired trees, so it never runs before the
    bind. Nothing waits on it; each app is swept under its lifecycle lock.

    Then, once every app has started, the installed Apps' Crew API grants get what an
    uninstall, a disable or an update could not write
    (``crew_api_grant.reconcile_after_listen``, which only takes access away). Until then
    such a grant is refused on read.
    """
    from kiro_crew.apps.crew_api_grant import reconcile_after_listen
    from kiro_crew.apps.manager import sweep_interrupted_updates

    async def _sweep_then_reconcile() -> None:
        await sweep_interrupted_updates()
        await reconcile_after_listen()

    task = asyncio.create_task(_sweep_then_reconcile())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_app_backend_backstop(state: DashboardState) -> None:
    """Run the app-backend backstop sweep on the restart cadence until gateway shutdown.

    A tracked background task, after the bind. The first sweep is one interval away, so
    it sees what the apps' own starts and every later lifecycle path left untracked. The
    sweep spawns, so it runs on the subprocess executor.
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
