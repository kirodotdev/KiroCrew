"""Lifecycle Hook Dispatcher — invokes app Python hooks at gateway lifecycle events.

Hooks are loaded via the module_loader (same isolation as routes) and invoked
for one app at its start (``apps.boot_start``), its enable or its disable, and for every
enabled app, in reverse name order, at the gateway's stop.
"""

from __future__ import annotations

import asyncio
import contextvars
import importlib
import inspect
import logging
from concurrent.futures import Future
from functools import partial
from typing import Any, Callable, Collection

from kiro_crew import platform_compat
from kiro_crew.apps import hook_load_backoff
from kiro_crew.apps.context import AppContext, build_app_context, manifest_declares_routes
from kiro_crew.apps.execution import shipped_builtin_app_root
from kiro_crew.apps.job_sdk import get_sdk
from kiro_crew.apps.manager import app_dir, approved_manifest_permissions
from kiro_crew.apps.module_loader import (
    cache_http_app_grant,
    cache_shutdown_callable,
    cached_http_app_grant,
    import_off_loop,
    load_app_module,
    loaded_callable,
    resolve_loaded_callable,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: Per-hook wall-clock deadline (seconds) applied to async startup hooks.
#:
#: An ``on_startup`` hook awaiting a wedged resource would otherwise keep its app's
#: start from ever ending, and with it the lifecycle lock that start runs under: the
#: app could not be turned off or updated, and each run of its jobs would go on waiting.
#: Shutdown is deliberately different: teardown must not report trust revoked
#: while third-party hook code still retains its ``AppContext`` capabilities, so
#: an ``on_shutdown`` task is awaited to completion and never detached. The
#: startup deadline is generous because legitimate setup may do real work; it is
#: a safety net against a hang, not a performance budget. Synchronous hooks run
#: to completion before the dispatcher awaits, so this deadline governs async
#: startup hooks only.
_HOOK_TIMEOUT_SEC = 30.0

#: Slot-history persistence may consume half of the gateway's cooperative
#: shutdown deadline before app cleanup begins. Ownership checks therefore only
#: observe tasks that are already terminal; active startup work is skipped
#: fail-closed so shutdown hooks for unaffected apps retain the remaining budget.
_GATEWAY_STARTUP_CLEANUP_TIMEOUT_SEC = 0.0

# Async startup hook tasks are owned from creation, before the first await.
# Cancelling an asyncio wrapper is not proof that execution stopped: a coroutine
# awaiting ``asyncio.to_thread`` becomes terminal while its worker thread keeps
# running. Hold a strong reference keyed by owning app so every destructive
# boundary sees active work even before the readiness deadline. Successfully
# completed tasks are removed by their observer; timed-out tasks remain owned
# until actual completion (or become a fail-closed residual on cancellation).
_DETACHED_HOOK_TASKS: dict[str, set[asyncio.Task[Any]]] = {}

# Cancellation makes an asyncio task terminal but does not prove work delegated
# through ``asyncio.to_thread`` stopped. Once a startup hook is observed
# cancelled, preserve an app-scoped residual marker for the rest of the process:
# no independent worker handle exists from which true completion can be proven.
# Destructive lifecycle operations therefore fail closed instead of withdrawing
# trust or replacing files while that worker may still hold AppContext powers.
_DETACHED_HOOK_RESIDUALS: set[str] = set()

#: The last event started under each ``(app, run_key)`` (a hook job's id), with the
#: completion of its sync callable, independent of its cancellable asyncio waiter.
_EVENT_RUNS: dict[tuple[str, str], tuple[asyncio.Task[Any], Future[None] | None]] = {}


def event_run_busy(app_name: str, run_key: str) -> bool:
    """Whether the hook last started for ``(app_name, run_key)`` may still be running:
    its task, or the worker thread a sync hook runs in, which a cancel does not stop."""
    last = _EVENT_RUNS.get((app_name, run_key))
    if last is None:
        return False
    task, ended = last
    if task.done() and (ended is None or ended.done()):
        del _EVENT_RUNS[(app_name, run_key)]
        return False
    return True


def app_has_retained_startup(app_name: str) -> bool:
    """True if ``app_name`` still has a live or residual detached startup task.

    A degraded/timed-out ``on_startup`` spawns a detached task that keeps running
    even though the enable path leaves the loaded-signature record CLEARED (so the
    reconciler retries the wiring on recovery). That cleared record would drop the
    app out of the reconciler's teardown-candidate set, so a later CLI uninstall
    would never stop the still-running task. The reconciler therefore also treats
    an app that answers True here as teardown-visible: it runs the hooks-skipped
    teardown (route dereg + detached startup-task stop) rather than orphaning it.
    """
    if app_name in _DETACHED_HOOK_RESIDUALS:
        return True
    return any(not t.done() for t in _DETACHED_HOOK_TASKS.get(app_name, ()))


def apps_with_retained_startup() -> set[str]:
    """App names with a live or residual detached startup task.

    The reconciler unions this into its teardown-candidate set so a degraded app
    whose loaded-signature record was cleared is still examined (and torn down
    when it goes away). A superset is fine: the per-app re-read decides the action.
    """
    names = set(_DETACHED_HOOK_RESIDUALS)
    names.update(n for n, tasks in _DETACHED_HOOK_TASKS.items() if any(not t.done() for t in tasks))
    return names


def _mark_cancelled_startup_residual(app_name: str) -> None:
    """Record cancellation before releasing ownership of a startup task."""
    if app_name in _DETACHED_HOOK_RESIDUALS:
        return
    _DETACHED_HOOK_RESIDUALS.add(app_name)
    logger.error(
        "Lifecycle startup hook for app %s was cancelled; residual execution "
        "cannot be disproven",
        app_name,
    )


def _observe_detached_hook_task(
    app_name: str,
    observation: dict[str, bool],
    task: asyncio.Task[Any],
) -> None:
    """Observe terminal state without mistaking cancellation for completion."""
    try:
        task.result()
    except asyncio.CancelledError:
        # Set the residual marker BEFORE releasing the task reference so no
        # cleanup caller can observe a false ownership-free gap.
        _mark_cancelled_startup_residual(app_name)
    except Exception:
        # A pre-deadline failure is reported by the awaiting _invoke path. Once
        # readiness has moved on, this observer is the only remaining reporter.
        if observation["timed_out"]:
            logger.exception(
                "Lifecycle startup hook for app %s later failed after the deadline",
                app_name,
            )
    finally:
        owned = _DETACHED_HOOK_TASKS.get(app_name)
        if owned is not None:
            owned.discard(task)
            if not owned:
                _DETACHED_HOOK_TASKS.pop(app_name, None)


class LifecycleDispatcher:
    """Invokes app lifecycle hooks in deterministic order.

    Hooks are declared in ``backend.hooks.on_startup`` and
    ``backend.hooks.on_shutdown`` in the app manifest.
    """

    def __init__(
        self,
        *,
        cron_service: Any = None,
        broadcast_fn: Any = None,
        spawn_impl: Any = None,
        http_app: Any = None,
    ) -> None:
        self._cron_service = cron_service
        self._broadcast_fn = broadcast_fn
        self._spawn_impl = spawn_impl
        # Held for the same reason as the three handles above: every context this
        # dispatcher builds must look like the one the enable path built. A
        # shutdown context without the Application would hand ``on_shutdown`` a
        # ``None`` where its ``on_startup`` had the real object, so the hook whose
        # job is to stop the background work that startup began would return as if
        # there were nothing to stop -- and the work would outlive the disable.
        self._http_app = http_app

    async def dispatch_startup(self, enabled_apps: list[dict[str, Any]]) -> list[str]:
        """Call on_startup hooks for all enabled apps with hooks declared.

        Args:
            enabled_apps: List of app info dicts (from list_apps()).

        Returns:
            List of app names whose hooks were invoked successfully.
        """
        invoked: list[str] = []
        for app_info in sorted(enabled_apps, key=lambda a: a.get("name", "")):
            name = app_info.get("name", "")
            hook_path = self._get_hook(app_info, "on_startup")
            if not hook_path:
                continue
            ctx = await self._prepare_context(app_info, phase="startup")
            success = await self._invoke(name, hook_path, ctx, phase="startup")
            if success:
                invoked.append(name)
        return invoked

    async def dispatch_shutdown(
        self, enabled_apps: list[dict[str, Any]], skip: Collection[str] = ()
    ) -> list[str]:
        """Join startup ownership, then call shutdown hooks in reverse order.

        Every enabled app participates in one concurrent ownership sweep, even
        when it has no shutdown hook. Starting all waits before awaiting any one
        app keeps the sweep within a single gateway-shutdown deadline rather than
        multiplying that deadline by the number of apps. The hook of an app named in
        *skip* is not called.

        Returns list of app names whose hooks were invoked successfully.
        """
        ordered = sorted(enabled_apps, key=lambda a: a.get("name", ""), reverse=True)
        ownership = await asyncio.gather(
            *(
                self.stop_detached_startup_hooks(
                    app_info.get("name", ""),
                    bounded=True,
                    timeout=_GATEWAY_STARTUP_CLEANUP_TIMEOUT_SEC,
                )
                for app_info in ordered
            )
        )

        invoked: list[str] = []
        for app_info, startup_stopped in zip(ordered, ownership):
            name = app_info.get("name", "")
            hook_path = self._get_hook(app_info, "on_shutdown")
            if not startup_stopped:
                logger.error(
                    "Skipping shutdown hook for %s because retained startup "
                    "execution is still active",
                    name,
                )
                continue
            if not hook_path or name in skip:
                continue
            ctx = await self._prepare_context(app_info, phase="shutdown")
            success = await self._invoke(name, hook_path, ctx, phase="shutdown")
            if success:
                invoked.append(name)
        return invoked

    async def dispatch_enable(self, app_info: dict[str, Any]) -> bool:
        """Call on_startup hook for a single app being enabled.

        Returns True if hook was invoked successfully (or no hook declared).
        """
        name = app_info.get("name", "")
        hook_path = self._get_hook(app_info, "on_startup")
        if not hook_path:
            return True
        ctx = await self._prepare_context(app_info, phase="startup")
        return await self._invoke(name, hook_path, ctx, phase="startup")

    async def cache_shutdown_for(self, app_info: dict[str, Any]) -> None:
        """Resolve and cache an app's ``on_shutdown`` callable for later teardown.

        Called by the PRODUCTION load paths (``on_app_enable`` /
        ``on_gateway_startup``) right after a successful ``on_startup``. It snapshots
        the bound ``on_shutdown`` callable so a teardown after a CLI uninstall (files
        deleted, ``sys.modules`` entries unloaded) can still stop the background work
        ``on_startup`` spawned.

        Two cases, both without blocking the gateway event loop:

        * ``on_shutdown`` lives in a module startup ALREADY loaded (the common
          same-module case, or any already-imported module): resolve it purely from
          ``sys.modules`` via ``resolve_loaded_callable`` -- an in-memory ``getattr``,
          no disk load and no re-import (re-importing a same-module app would spawn a
          fresh module object and detach the running startup state).

        * ``on_shutdown`` lives in a SEPARATE module startup never imported: load it
          from disk, but OFF the loop via ``asyncio.to_thread`` so the file read +
          top-level module execution cannot freeze heartbeat/requests. This is what
          lets teardown stop such an app after its files are deleted; the in-memory
          resolve above is tried FIRST, so a same-module app never reaches this and is
          never re-imported.

        The cached callable is generation-tagged in ``module_loader`` and cleared on
        unload/teardown, so a stale generation is never used against newer code.
        Best-effort throughout: a miss only means that one hook may not run at
        teardown, so it must never fail the enable.
        """
        name = app_info.get("name", "")
        # Record the enable-time grant here as well as in the startup builder,
        # because an app may declare ``on_shutdown`` and NO ``on_startup``: no
        # startup context is built for it, yet its route handlers can have spawned
        # work its shutdown hook is meant to stop. Both writers derive the answer
        # from the same manifest through the same predicate, so they cannot
        # disagree; what this adds is coverage of the enable that builds no
        # startup context at all.
        cache_http_app_grant(name, manifest_declares_routes(app_info.get("manifest", {})))
        shutdown_path = self._get_hook(app_info, "on_shutdown")
        if not shutdown_path:
            return
        try:
            shutdown_func = resolve_loaded_callable(name, shutdown_path)
            if shutdown_func is None:
                # Separate module startup never imported: load it off the loop so a
                # third-party file read + module exec cannot block the gateway.
                shutdown_func = await asyncio.to_thread(self._resolve_hook, name, shutdown_path)
            if shutdown_func is not None:
                cache_shutdown_callable(name, shutdown_func)
        except Exception:
            logger.exception(
                "Could not cache on_shutdown for %s; teardown after uninstall may "
                "not run its shutdown hook",
                name,
            )

    async def dispatch_disable(self, app_info: dict[str, Any]) -> bool:
        """Call on_shutdown hook for a single app being disabled.

        Returns True if hook was invoked successfully (or no hook declared).
        """
        name = app_info.get("name", "")
        hook_path = self._get_hook(app_info, "on_shutdown")
        if not hook_path:
            return True
        ctx = await self._prepare_context(app_info, phase="shutdown")
        return await self._invoke(name, hook_path, ctx, phase="shutdown")

    @staticmethod
    def startup_hooks_running(app_name: str) -> bool:
        """Whether a retained startup hook of *app_name* may still be executing.

        A read, never a wait: the automatic app updater asks it to put an update
        off, where :meth:`stop_detached_startup_hooks` would hold the update
        until the hook settles. A residual marker counts as running, the same
        fail-closed reading that method gives it.
        """
        if app_name in _DETACHED_HOOK_RESIDUALS:
            return True
        return any(not task.done() for task in _DETACHED_HOOK_TASKS.get(app_name, ()))

    async def stop_detached_startup_hooks(
        self,
        app_name: str,
        *,
        bounded: bool = False,
        timeout: float | None = None,
    ) -> bool:
        """Wait for retained startup hooks before teardown succeeds.

        Ordinary disable waits until tracked code terminates, so it cannot return
        success with a live AppContext. Trust withdrawal uses ``bounded=True``:
        if execution does not settle by the deadline, ``False`` tells teardown to
        retain trust and return a retryable failure. ``timeout`` is a test seam and
        overrides the normal bounded deadline when supplied.

        Tasks are not cancelled here. Cancellation can make an asyncio wrapper
        awaiting ``to_thread`` look terminal while the worker still executes app
        code. A cancelled retained task therefore leaves a process-lifetime
        residual marker, and every later cleanup attempt fails closed because no
        independent worker handle exists to prove completion.
        """
        if app_name in _DETACHED_HOOK_RESIDUALS:
            logger.error(
                "App %s has residual startup-hook execution after cancellation",
                app_name,
            )
            return False

        tasks = tuple(_DETACHED_HOOK_TASKS.get(app_name, ()))
        if not tasks:
            return True

        wait_timeout: float | None
        if timeout is not None:
            wait_timeout = timeout
        elif bounded:
            wait_timeout = _HOOK_TIMEOUT_SEC
        else:
            wait_timeout = None
        done, pending = await asyncio.wait(tasks, timeout=wait_timeout)
        if done:
            # Do not rely on done-callback scheduling order: asyncio.wait may
            # resume before `_observe_detached_hook_task` runs.
            if any(task.cancelled() for task in done):
                _DETACHED_HOOK_RESIDUALS.add(app_name)
            await asyncio.gather(*done, return_exceptions=True)
        if app_name in _DETACHED_HOOK_RESIDUALS:
            logger.error(
                "App %s has residual startup-hook execution after cancellation",
                app_name,
            )
            return False
        if pending:
            logger.error(
                "App %s still has %d detached startup hook(s) after the cleanup wait",
                app_name,
                len(pending),
            )
            return False
        return True

    async def start_event(
        self,
        app_info: dict[str, Any],
        hook_name: str,
        event: dict[str, Any],
        *,
        offload_sync: bool = False,
        run_key: str = "",
    ) -> asyncio.Task[Any] | None:
        """Start the app's ``backend.hooks.<hook_name>`` with ``(ctx, event)``; its task.

        The caller holds the app's lifecycle lock, so a disable, uninstall or trust
        withdrawal either ran before this (the caller's checks refuse) or starts after
        it and finds the task: it is owned exactly like a retained startup hook
        (``_DETACHED_HOOK_TASKS``), so teardown waits for it before it succeeds. The
        callable comes from the module the app already loaded, so it sees the state
        its routes and startup built; a module nothing imported yet is loaded off the
        loop. ``None`` when no hook is declared or it could not be started.

        *offload_sync* runs a synchronous hook in a worker thread instead of on the
        loop, so a caller's timeout can end its wait (``finish_event``): a scheduled
        hook job's run passes it, with its job id as *run_key* (``event_run_busy``).
        """
        name = app_info.get("name", "")
        hook_path = self._get_hook(app_info, hook_name)
        if not name or not hook_path:
            return None
        try:
            ctx = await self._prepare_context(app_info, phase="event")
            # The job runners the app registered at startup live on the SDK its
            # load published; a fresh one would know none of its kinds.
            registered_jobs = get_sdk(name) if ctx.job is not None else None
            if registered_jobs is not None:
                ctx.job = registered_jobs
            loaded = loaded_callable(name, hook_path)
            func: Callable[..., Any] = (
                loaded
                if loaded is not None
                else await asyncio.to_thread(self._resolve_hook, name, hook_path)
            )
        except Exception:
            logger.exception("App event hook %s did not load for app %s", hook_path, name)
            self._audit_event(name, hook_name, hook_path, "failed")
            return None

        ended: Future[None] | None = (
            Future() if offload_sync and not inspect.iscoroutinefunction(func) else None
        )

        async def _run() -> None:
            if ended is not None:
                run = partial(contextvars.copy_context().run, func, ctx, dict(event))

                def call() -> Any:
                    # Claim the callable before entering app code. Cancellation can
                    # settle a queued call, but cannot settle one already running.
                    if not ended.set_running_or_notify_cancel():
                        return None
                    try:
                        return run()
                    finally:
                        ended.set_result(None)

                result = await asyncio.get_running_loop().run_in_executor(None, call)
            else:
                result = func(ctx, dict(event))
            if asyncio.iscoroutine(result):
                await result

        task = asyncio.ensure_future(_run())
        if ended is not None:
            task.add_done_callback(lambda _: ended.cancel())
        if run_key:
            _EVENT_RUNS[(name, run_key)] = (task, ended)

            def prune(_: asyncio.Future[Any]) -> None:
                event_run_busy(name, run_key)  # drops only a settled entry

            task.add_done_callback(prune)
            if ended is not None:
                asyncio.wrap_future(ended).add_done_callback(prune)
        _DETACHED_HOOK_TASKS.setdefault(name, set()).add(task)
        task.add_done_callback(partial(_observe_detached_hook_task, name, {"timed_out": False}))
        return task

    async def finish_event(
        self,
        app_name: str,
        hook_name: str,
        hook_path: str,
        task: asyncio.Task[Any],
        *,
        timeout: float | None = None,
    ) -> bool:
        """Wait for an event *task*; ``True`` when it succeeded.

        With no *timeout* it waits ``_HOOK_TIMEOUT_SEC`` and a task still running then
        is left to finish, still owned, so teardown keeps waiting for it. With a
        *timeout* (a scheduled hook job's ``timeout_secs``) the task is cancelled when
        it passes, and when this wait is itself cancelled, so no hook runs on past the
        run that waits for it. The cancelled task is a residual of its app for the rest
        of the process (``_observe_detached_hook_task``), as every cancelled hook is.
        """
        try:
            if timeout is None:
                done, _ = await asyncio.wait({task}, timeout=_HOOK_TIMEOUT_SEC)
            else:
                # A loop timer can expire during host sleep on Windows. Re-arm
                # for the remaining awake time without cancelling the hook.
                end = platform_compat.awake_now() + timeout
                remaining = timeout
                while True:
                    done, _ = await asyncio.wait({task}, timeout=remaining)
                    remaining = end - platform_compat.awake_now()
                    if done or remaining <= 0:
                        break
        except asyncio.CancelledError:
            if timeout is not None and task.cancel():
                _mark_cancelled_startup_residual(app_name)
            raise
        if task not in done:
            if timeout is not None and task.cancel():
                _mark_cancelled_startup_residual(app_name)
            outcome = "timeout"
        elif task.cancelled() or task.exception() is not None:
            if not task.cancelled():
                logger.error(
                    "App event hook %s failed for app %s",
                    hook_path,
                    app_name,
                    exc_info=task.exception(),
                )
            outcome = "failed"
        else:
            outcome = "ok"
        self._audit_event(app_name, hook_name, hook_path, outcome)
        return outcome == "ok"

    @staticmethod
    def _audit_event(app_name: str, hook_name: str, hook_path: str, outcome: str) -> None:
        sel().log_api_access(
            caller=f"app:{app_name}",
            operation="app_event_hook_invoke",
            outcome=outcome,
            resources=f"{hook_name}:{hook_path}",
        )

    def _get_hook(self, app_info: dict[str, Any], hook_name: str) -> str:
        """Extract a hook path from app info."""
        manifest = app_info.get("manifest", {})
        backend = manifest.get("backend", {})
        hooks = backend.get("hooks", {})
        return hooks.get(hook_name, "")

    @staticmethod
    def _resolve_hook(app_name: str, hook_path: str):
        """Resolve ``module.path:callable`` to a callable.

        Installed apps: file-path load from the data-home app dir via
        ``load_app_module`` (unchanged — same isolation as routes).

        BUILTIN apps ship no code in the data-home dir (registration writes
        only app.json/installed.json), so the hook must import from the
        package instead. A normal dotted import — NOT a file-path load — is
        load-bearing here: routes and hooks must share ONE module instance
        (an app's routes may read module state its on_startup hook created;
        a file-path load would create a parallel instance and the routes
        would always see the empty one). Builtin package names use
        underscores where app names use hyphens.
        """
        shipped_root = shipped_builtin_app_root(app_name)
        if shipped_root is not None:
            # The package DIRECTORY NAME comes from the resolved root, not from
            # the app name: `shipped_builtin_app_root` matches on the shipped
            # manifest's own `name` field after resolve(strict=True) +
            # containment, so it already handles the hyphen/underscore convention
            # and nothing here has to build a module name out of the input.
            dotted, _, callable_name = hook_path.partition(":")
            mod = importlib.import_module(f"kiro_crew.apps.builtins.{shipped_root.name}.{dotted}")
            func = getattr(mod, callable_name, None)
            if func is None:
                raise ImportError(
                    f"Hook callable {callable_name!r} not found in builtin "
                    f"module {shipped_root.name}.{dotted} (app={app_name})"
                )
            return func
        return load_app_module(app_name, app_dir(app_name), hook_path)

    async def _prepare_context(self, app_info: dict[str, Any], *, phase: str) -> AppContext:
        """Create the app's data dir off the loop, then build its context on it.

        The ``mkdir`` is blocking disk I/O and runs once per app per lifecycle
        event, so it takes a ``to_thread`` hop. The context is built back on
        the loop, which owns the ``AppContext`` it hands to the hook.
        """
        data_path = app_dir(app_info.get("name", "")) / "data"
        await asyncio.to_thread(data_path.mkdir, parents=True, exist_ok=True)
        return self._build_context(app_info, phase=phase)

    def _build_context(self, app_info: dict[str, Any], *, phase: str) -> AppContext:
        """Build an AppContext for the given app.

        ``phase`` is ``"startup"``, ``"shutdown"`` or ``"event"`` and is REQUIRED, because it
        decides where the ``http_app`` answer comes from. A startup context reads
        the manifest in front of it and records that answer; a shutdown context
        reuses the recorded one. Recomputing at teardown would read a manifest the
        app may have rewritten since, and an app that drops its ``routes`` hook
        while keeping ``on_shutdown`` would then be handed ``None`` in the hook
        documented to early-return on it -- leaving the worker its ``on_startup``
        spawned running past the disable. With no recorded answer (an app enabled
        by a path that did not go through the production wiring) the manifest is
        read as before, so the fallback is the pre-existing behaviour and never a
        silently withheld handle.
        """
        name = app_info.get("name", "")
        manifest = app_info.get("manifest", {})
        permissions = approved_manifest_permissions(app_info)
        # Created by ``_prepare_context`` off the loop before this runs.
        data_path = app_dir(name) / "data"

        if phase == "startup":
            granted = manifest_declares_routes(manifest)
            cache_http_app_grant(name, granted)
        else:
            # Shutdown and an event hook (:meth:`start_event`) reuse the answer the
            # running load recorded, so they see the handle its startup saw.
            cached = cached_http_app_grant(name)
            granted = manifest_declares_routes(manifest) if cached is None else cached

        return build_app_context(
            app_name=name,
            data_dir=data_path,
            permissions=permissions,
            cron_service=self._cron_service,
            broadcast_fn=self._broadcast_fn,
            spawn_impl=self._spawn_impl,
            app_config=manifest.get("extra", {}),
            # The same shared predicate the enable/boot builder uses, so a
            # shutdown context carries the handle exactly when the startup one did.
            http_app=self._http_app if granted else None,
            crewmate_host=self._http_app,
            turn_host=self._http_app,
        )

    @staticmethod
    def _startup_is_retained(app_name: str, hook_path: str, ctx: AppContext) -> bool:
        """Refuse a startup hook of *app_name* while one is retained; whether it was.

        The readiness deadline releases the caller while retaining the live task. A later
        enable/retry may hold the lifecycle lock correctly and still arrive after that
        release, so caller-side serialization alone cannot prevent duplicate startup work.
        Checked and registered without an intervening await: event-loop atomicity makes
        this the final admission point for boot, dashboard enable, and direct dispatcher
        callers.
        """
        owned = tuple(_DETACHED_HOOK_TASKS.get(app_name, ()))
        for owned_task in owned:
            if owned_task.cancelled():
                _mark_cancelled_startup_residual(app_name)
        if app_name not in _DETACHED_HOOK_RESIDUALS and all(task.done() for task in owned):
            return False
        detail = "retained startup hook is already active"
        logger.error(
            "Refusing duplicate lifecycle startup hook %s for app %s: %s",
            hook_path,
            app_name,
            detail,
        )
        ctx.health.mark_degraded(f"Lifecycle hook refused during startup: {hook_path}")
        sel().log_api_access(
            caller=f"app:{app_name}",
            operation="lifecycle_hook_invoke",
            outcome="failed",
            resources=hook_path,
            error=detail,
        )
        return True

    async def _invoke(self, app_name: str, hook_path: str, ctx: AppContext, *, phase: str) -> bool:
        """Import and call a hook via module_loader (same isolation as routes).

        ``phase`` is ``"startup"`` or ``"shutdown"``. Async startup hooks are
        bounded because one must not hold its app's lifecycle lock forever. Async
        shutdown hooks are instead awaited to completion: returning from trust
        revocation while an in-process task still owns ``AppContext`` capabilities
        would leave third-party code running after teardown reports success.

        Startup uses ``asyncio.wait`` rather than ``wait_for``: ``wait_for``
        cancels on expiry and then waits for cancellation to finish, so a hook
        that catches ``CancelledError`` can still hold its app's start forever.
        On expiry the dispatcher retains and observes the task in the background
        without cancelling it, records the timeout, and continues. Synchronous
        hooks return before the ``iscoroutine`` check and are unaffected.

        Returns True on success, False on failure.
        """

        try:
            if phase == "startup" and self._startup_is_retained(app_name, hook_path, ctx):
                return False

            # Through _resolve_hook, NOT load_app_module directly: for a shipped
            # builtin the latter does a file-path load and registers a SECOND
            # module object (`_kirocrew_app_<app>.<mod>`), so an on_startup hook
            # builds its runtime on a copy the app's routes never see — they keep
            # reading the empty original. _resolve_hook dotted-imports builtins
            # for exactly that reason and still file-path-loads third-party apps,
            # where the isolation is the point.
            #
            # SHUTDOWN resolves the ALREADY-LOADED module FIRST. on_shutdown must
            # stop the code that is actually running, which is the module the
            # gateway imported -- not whatever is on disk now. Disk and memory can
            # disagree two ways: a same-path v2 reinstall leaves v2 files on disk
            # while v1's background task is still live (a disk load would run v2's
            # on_shutdown and orphan v1), and a CLI uninstall deletes the files
            # entirely (a disk load raises). Resolving from sys.modules first
            # covers both; the disk loader is the fallback only when nothing is
            # loaded (e.g. a builtin, or an app whose module was never imported).
            # STARTUP never takes this path -- it must load fresh code from disk.
            func = None
            if phase == "shutdown":
                func = resolve_loaded_callable(app_name, hook_path)
            if func is None:
                if phase == "startup":
                    func = await import_off_loop(self._resolve_hook, app_name, hook_path)
                    # Asked again with no await left before the hook is owned.
                    if self._startup_is_retained(app_name, hook_path, ctx):
                        return False
                else:
                    func = self._resolve_hook(app_name, hook_path)
            if func is None:
                raise ImportError(f"hook {hook_path!r} did not resolve for app {app_name!r}")
            result = func(ctx)
            if asyncio.iscoroutine(result):
                task = asyncio.ensure_future(result)
                if phase == "startup":
                    observation = {"timed_out": False}
                    _DETACHED_HOOK_TASKS.setdefault(app_name, set()).add(task)
                    task.add_done_callback(
                        partial(
                            _observe_detached_hook_task,
                            app_name,
                            observation,
                        )
                    )
                    done, _pending = await asyncio.wait({task}, timeout=_HOOK_TIMEOUT_SEC)
                    if task not in done:
                        observation["timed_out"] = True
                        logger.error(
                            "Lifecycle hook %s for app %s timed out after %.0fs during %s; "
                            "task retained — continuing with remaining apps",
                            hook_path,
                            app_name,
                            _HOOK_TIMEOUT_SEC,
                            phase,
                        )
                        ctx.health.mark_degraded(
                            f"Lifecycle hook timed out during {phase}: {hook_path}"
                        )
                        sel().log_api_access(
                            caller=f"app:{app_name}",
                            operation="lifecycle_hook_invoke",
                            outcome="timeout",
                            resources=hook_path,
                        )
                        return False
                    if task.cancelled():
                        # The observer may not have run yet. Mark the residual
                        # synchronously so the caller cannot release its lifecycle
                        # lock through an ownership-free gap.
                        _mark_cancelled_startup_residual(app_name)
                        ctx.health.mark_degraded(
                            f"Lifecycle hook cancelled during {phase}: {hook_path}"
                        )
                        sel().log_api_access(
                            caller=f"app:{app_name}",
                            operation="lifecycle_hook_invoke",
                            outcome="failed",
                            resources=hook_path,
                        )
                        return False
                    # Retrieve a completed startup hook's result here so ordinary
                    # failures follow the shared exception path below.
                    task.result()
                else:
                    # A shutdown task still owns its AppContext capabilities.
                    # Teardown/trust revocation cannot complete while that code
                    # remains live, even if it ignores cancellation.
                    await task
            logger.info("Lifecycle hook %s succeeded for app %s", hook_path, app_name)
            sel().log_api_access(
                caller=f"app:{app_name}",
                operation="lifecycle_hook_invoke",
                outcome="ok",
                resources=hook_path,
            )
            return True
        except Exception as exc:
            # A startup that fails the same way as this app's last failed load was
            # logged with its traceback then; the hook reconciler retries it on a
            # backoff and logs one line per attempt, so the repeat stays quiet.
            if phase == "startup" and hook_load_backoff.repeats_last_error(app_name, exc):
                logger.debug(
                    "Lifecycle hook %s failed again for app %s during startup: %r",
                    hook_path,
                    app_name,
                    exc,
                )
            else:
                logger.exception(
                    "Lifecycle hook %s failed for app %s during %s", hook_path, app_name, phase
                )
            ctx.health.mark_degraded(f"Lifecycle hook failed: {hook_path}")
            sel().log_api_access(
                caller=f"app:{app_name}",
                operation="lifecycle_hook_invoke",
                outcome="failed",
                resources=hook_path,
            )
            return False
