"""Run the two MCP subscription services as their switches say, with the broker.

``mcp_gateway.resource_subscriptions.enabled`` runs the resource subscription service
and ``mcp_gateway.event_subscriptions.enabled`` the MCP event source. The event source
runs on the broker's daemon alone. The resource service runs there too, and with no
broker up it still holds remote (url) subscriptions when ``remote_enabled`` is on
(:func:`start_remote_only_subscriptions`), until a ready broker's service replaces it.
The broker's ready step starts each whose switch is on in the config in force
(:func:`config_in_force`), and :func:`apply_switches`, the gateway's applier for
:data:`PATHS`, starts or stops one when its switch moves. A running resource service
takes a new ``wake_window_secs`` or ``wakes_per_day`` in place
(:func:`retime_resource_wakes`): an update already waiting out the old window fires on
that window. A new ``event_service`` or ``remote_enabled`` restarts it on the same
broker, or with none (:func:`restart_resource_subscriptions`, the ``mcp_subscriptions``
part).

The broker's ready step and its stop import it, and it imports nothing heavy at load:
each service's own module loads only once that service starts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover - typing only
    from pathlib import Path

    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mcp_gateway.manager import GatewayManager
    from kiro_crew.mcp_gateway.resource_subscriptions import (
        EventSink,
        ResourceSubscriptionService,
    )

logger = logging.getLogger(__name__)

RESOURCE_ENABLED = "mcp_gateway.resource_subscriptions.enabled"
WAKE_WINDOW = "mcp_gateway.resource_subscriptions.wake_window_secs"
WAKES_PER_DAY = "mcp_gateway.resource_subscriptions.wakes_per_day"
EVENTS_ENABLED = "mcp_gateway.event_subscriptions.enabled"
#: What the applier subscribes to.
PATHS = (RESOURCE_ENABLED, WAKE_WINDOW, WAKES_PER_DAY, EVENTS_ENABLED)

_SERVICE_MODULE = "kiro_crew.mcp_gateway.resource_subscriptions"


def config_in_force(orch: Any) -> "KiroCrewConfig":
    """The config the switches are read from: the watcher's snapshot, else the boot copy.

    The boot copy too when the snapshot holds its ``mcp_gateway`` section as defaults
    no read has replaced (it keeps the last section a read parsed otherwise): those
    defaults would turn off a service the owner turned on.
    """
    from kiro_crew.config import live
    from kiro_crew.config.resolution import degraded_now

    snap = live.snapshot()
    if snap is None or "mcp_gateway" in degraded_now(snap):
        return orch._cfg
    return snap


def _newest(cfg: "KiroCrewConfig") -> "KiroCrewConfig":
    """The watcher's snapshot when it holds a ``mcp_gateway`` section a read parsed, else *cfg*."""
    from kiro_crew.config import live
    from kiro_crew.config.resolution import degraded_now

    snap = live.snapshot()
    return cfg if snap is None or "mcp_gateway" in degraded_now(snap) else snap


def wake_timing(cfg: "KiroCrewConfig") -> tuple[float, int]:
    """``(window_secs, wakes_per_day)`` as *cfg* sets them, neither below 0."""
    subs = cfg.mcp_gateway.resource_subscriptions
    return max(0.0, float(subs.wake_window_secs)), max(0, int(subs.wakes_per_day))


def _running(task: "asyncio.Task[None] | None") -> bool:
    return task is not None and not task.done()


def resource_subscriptions_running(orch: Any) -> bool:
    """Whether *orch* holds a resource subscription service task now."""
    return _running(getattr(orch, "_mcp_resource_subscription_task", None))


def event_subscriptions_running(orch: Any) -> bool:
    """Whether *orch* holds an MCP event source task now."""
    return _running(getattr(orch, "_mcp_event_subscription_task", None))


def start_resource_subscriptions(
    orch: Any,
    socket_path: "Callable[[], Path | None]",
    cfg: "KiroCrewConfig",
    *,
    remote_only: bool = False,
    pending: "frozenset[str] | set[str]" = frozenset(),
) -> None:
    """Start the resource subscription service on *socket_path*'s broker, in the background.

    Its holders restore once the gateway is ready (``_mcp_launch_approval_ready``),
    after the dashboard's open-tab restore, so the startup closure check reads a final
    ``open_slots_restored``. On a gateway with no dashboard restore, or with an
    unknowable open-tab registry, that flag stays False and every dashboard key is
    kept: absence is never closure. The window, the daily limit and the Event service
    route (``event_service``) are *cfg*'s; ``remote_enabled`` is read as the service
    starts. A change to either of those two restarts the service
    (:func:`restart_resource_subscriptions`).

    *socket_path* answers ``None`` when no stdio server is routed: with *remote_only*
    the service holds remote (url) subscriptions alone, and *pending* names the routed
    stdio servers a broker may still serve, whose refusals are retryable. A remote-only
    service already running keeps serving until this one replaces it.
    """
    ready = getattr(orch, "_mcp_launch_approval_ready", None)
    if ready is None:
        ready = asyncio.Event()
        orch._mcp_launch_approval_ready = ready
    window_secs, wakes_per_day = wake_timing(cfg)
    via_events = bool(cfg.mcp_gateway.resource_subscriptions.event_service)
    spawn_wait_secs = cfg.mcp_gateway.spawn_queue_wait_secs
    replaced = (
        getattr(orch, "_mcp_resource_subscription_task", None)
        if getattr(orch, "_mcp_subscriptions_remote_only", False)
        else None
    )
    orch._mcp_subscriptions_remote_only = False
    # The service's events become session wakes. Every sink built here is listed, so a
    # new window or limit reaches each, and each closes when the service stops.
    sinks: list[Any] = []
    orch._mcp_resource_wake_sinks = sinks
    orch._mcp_resource_wake_timing = (window_secs, wakes_per_day)

    async def run() -> None:
        if replaced is not None:
            replaced.cancel()
            # Consumes the old task's cancellation only: one of this task (a
            # shutdown) still propagates.
            await asyncio.gather(replaced, return_exceptions=True)
            from kiro_crew.mcp_gateway.resource_subscriptions import stop_active_service

            await stop_active_service()
        await ready.wait()
        from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher
        from kiro_crew.mcp_gateway.resource_subscriptions import start_active_service

        def wake_sink(service: "ResourceSubscriptionService") -> "EventSink":
            window, limit = orch._mcp_resource_wake_timing
            service.wakes_per_day = limit
            dispatcher = ResourceWakeDispatcher(
                service,
                lambda: orch.dashboard_state,
                window_secs=window,
                wakes_per_day=limit,
            )
            sinks.append(dispatcher)
            return dispatcher.handle

        sink_factory: Any = wake_sink
        if via_events:
            from kiro_crew.dashboard.resource_event_sink import through_events

            # Wakes go to the chat's durable inbox through the Event service.
            sink_factory = await through_events(
                orch, wake_sink, sinks, window_secs=window_secs, wakes_per_day=wakes_per_day
            )

        async def session_is_closed(session_key: str) -> bool:
            from kiro_crew.dashboard.session_owners import session_closure_recorded

            return await session_closure_recorded(
                orch.dashboard_state,
                session_key,
                f"resource subscription restore for {session_key}",
            )

        async def remote_entry(session_key: str, server: str) -> Any:
            from kiro_crew.mcp_gateway.resource_holder_http import (
                SessionNotLive,
                entry_for_provider,
            )

            state = orch.dashboard_state
            sessions = getattr(state, "sessions", None)
            provider = sessions.get_provider(session_key) if sessions is not None else None
            if provider is None:
                # Open but not running (idle, evicted), or gone: not "no entry".
                raise SessionNotLive(session_key)
            return await asyncio.to_thread(entry_for_provider, provider, server, session_key)

        try:
            await start_active_service(
                socket_path,
                lambda: config_in_force(orch).mcp_gateway.resource_subscriptions,
                sink_factory,
                session_is_closed=session_is_closed,
                backends_shared=lambda: config_in_force(orch).mcp_gateway.enabled,
                backend_spawn_wait_secs=spawn_wait_secs,
                remote_entry=remote_entry,
                remote_only=remote_only,
                pending_stdio=pending,
            )
            # A window or limit set while the service started reaches every sink it built.
            retime_resource_wakes(orch, *orch._mcp_resource_wake_timing)
            # The remote event holders read "on" through the running service: a switch
            # that started it reached them before it ran, so they follow it now.
            try:
                await _follow_remote_events(orch)
            except Exception:  # noqa: BLE001 - the service runs; the next switch retries
                logger.warning("mcp-gateway: remote event holders did not follow the start")
            # Held until the broker, the switch or a broker's service stops this task.
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("mcp-gateway: resource subscriptions did not start")
        finally:
            for sink in sinks:
                await sink.close()

    task = asyncio.create_task(run(), name="mcp-resource-subscriptions-start")
    orch._mcp_resource_subscription_task = task
    orch._background_tasks.add(task)
    task.add_done_callback(orch._background_tasks.discard)


def start_remote_only_subscriptions(
    orch: Any, cfg: "KiroCrewConfig", pending: "frozenset[str] | set[str]" = frozenset()
) -> None:
    """With no broker to start, still hold remote (url) subscriptions when *cfg* turns
    them on: they need no stdio backend, so no broker socket. *pending*: the routed
    stdio servers a broker may still serve (a start retried), whose refusals are
    retryable."""
    subs = cfg.mcp_gateway.resource_subscriptions
    if not (subs.enabled and subs.remote_enabled):
        return
    # One set, shared with the remote-only service, so a later call updates the
    # names a service already running reads (it is not restarted for them).
    shared: set[str] = vars(orch).setdefault("_mcp_pending_stdio", set())
    shared.clear()
    shared.update(pending)
    if getattr(orch, "_mcp_resource_subscription_task", None) is not None:
        return  # one service per process: a broker's, or this one already
    start_resource_subscriptions(orch, lambda: None, cfg, remote_only=True, pending=shared)
    orch._mcp_subscriptions_remote_only = True


def _pending_stdio(orch: Any) -> frozenset[str]:
    """The routed stdio servers the last remote-only start named as still pending."""
    return frozenset(getattr(orch, "_mcp_pending_stdio", ()))


async def stop_resource_subscriptions(orch: Any) -> None:
    """Stop *orch*'s resource subscription service and its holders. The store stays,
    so the subscriptions it holds are resumed when the service starts again."""
    orch._mcp_subscriptions_remote_only = False
    task = getattr(orch, "_mcp_resource_subscription_task", None)
    orch._mcp_resource_subscription_task = None
    orch._mcp_resource_wake_sinks = ()
    if task is None:
        return
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task
    from kiro_crew.mcp_gateway.resource_subscriptions import stop_active_service

    try:
        await stop_active_service()
    except Exception:
        logger.exception("mcp-gateway: resource subscription holders did not stop cleanly")


async def _follow_remote_events(orch: Any) -> None:
    """Have a running MCP source's remote event holders follow the resource switches
    (``remote_enabled`` turned off stops their streams now). Nothing is imported for it:
    with no source module loaded, no source runs."""
    sink = sys.modules.get("kiro_crew.dashboard.mcp_event_sink")
    if sink is not None:
        await sink.refresh_remote_events(orch)


async def restart_resource_subscriptions(orch: Any, cfg: "KiroCrewConfig") -> bool:
    """The ``mcp_subscriptions`` part's restart (:func:`_restart_resource_subscriptions`),
    then the remote event holders follow the switches it read."""
    try:
        return await _restart_resource_subscriptions(orch, cfg)
    finally:
        await _follow_remote_events(orch)


async def _restart_resource_subscriptions(orch: Any, cfg: "KiroCrewConfig") -> bool:
    """Run the resource subscription service on the settings in force, stopping the one held first.

    Those are the watcher's when it has a snapshot, read again once the old service
    stopped, else *cfg*.

    The ``mcp_subscriptions`` part's restart. Its store stays, so every subscription
    it holds resumes on the new service. With a broker up the service runs on its
    daemon; with none it runs for remote subscriptions alone, when *cfg* turns them on
    (:func:`start_remote_only_subscriptions`). With the switch off nothing starts: the
    switch's applier starts it. Returns whether a service was started.
    """
    if not _newest(cfg).mcp_gateway.resource_subscriptions.enabled:
        return False
    manager = getattr(orch, "_mcp_gateway_manager", None)
    if getattr(orch, "_mcp_resource_subscription_task", None) is not None:
        await stop_resource_subscriptions(orch)
    # Read again after that wait: a save since this restart was queued (a lower wake
    # limit, say) is what the new service starts on.
    cfg = _newest(cfg)
    if not cfg.mcp_gateway.resource_subscriptions.enabled:
        return False
    if manager is not None:
        start_resource_subscriptions(orch, lambda: manager.socket_path, cfg)
    else:
        start_remote_only_subscriptions(orch, cfg, _pending_stdio(orch))
        if getattr(orch, "_mcp_resource_subscription_task", None) is None:
            return False
    logger.info("mcp-gateway: resource subscription settings changed; service restarted")
    return True


def retime_resource_wakes(orch: Any, window_secs: float, wakes_per_day: int) -> None:
    """Give the running resource service's sinks and the service a new window and limit."""
    orch._mcp_resource_wake_timing = (window_secs, wakes_per_day)
    for sink in tuple(getattr(orch, "_mcp_resource_wake_sinks", ())):
        sink.set_timing(window_secs, wakes_per_day)
    module = sys.modules.get(_SERVICE_MODULE)
    service = module.active_service() if module is not None else None
    if service is not None:
        service.wakes_per_day = wakes_per_day


def start_event_subscriptions(orch: Any, manager: "GatewayManager") -> None:
    """Start the MCP event source on *manager*'s daemon for the broker's stubbed servers
    and the servers the gateway owns and offers."""
    from kiro_crew.dashboard.mcp_event_holding import hold_mcp_events

    hold_mcp_events(
        orch,
        manager,
        frozenset(getattr(orch, "_mcp_broker_stubs", frozenset())),
        getattr(orch, "_mcp_owned_servers", frozenset()),
    )


async def stop_event_subscriptions(orch: Any) -> None:
    """Stop *orch*'s MCP event source; its holders close in the task's own finally."""
    task = getattr(orch, "_mcp_event_subscription_task", None)
    orch._mcp_event_subscription_task = None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def start_with_broker(orch: Any, manager: "GatewayManager") -> None:
    """The broker's ready step: start each service whose switch is on."""
    cfg = config_in_force(orch)
    if cfg.mcp_gateway.resource_subscriptions.enabled:
        start_resource_subscriptions(orch, lambda: manager.socket_path, cfg)
    # Read leniently: a section built by hand (an older caller, a test double) has none.
    if getattr(getattr(cfg.mcp_gateway, "event_subscriptions", None), "enabled", False) is True:
        start_event_subscriptions(orch, manager)


def decline_discarded(change: "ConfigChange") -> None:
    """Raise :class:`ConfigDeferred` for :data:`PATHS` when ``mcp_gateway`` was discarded."""
    from kiro_crew.config.live import ConfigDeferred
    from kiro_crew.config.resolution import degraded_now

    if "mcp_gateway" in degraded_now(change.new):
        raise ConfigDeferred(p for pre in PATHS for p in change.under(pre))


async def apply_switches(orch: Any, change: "ConfigChange") -> None:
    """Bring the two services to what *change* sets.

    With no broker up, the resource switch starts the remote-only service (when
    ``remote_enabled`` is on) or stops whichever runs, and the event switch waits for
    the next broker's ready step, which reads it. A discarded ``mcp_gateway`` section
    is not adopted: what runs keeps running and the paths are retried once the
    document reads whole.
    """
    decline_discarded(change)
    manager = getattr(orch, "_mcp_gateway_manager", None)
    cfg = change.new
    resource_on = bool(cfg.mcp_gateway.resource_subscriptions.enabled)
    running = resource_subscriptions_running(orch)
    if change.touched(RESOURCE_ENABLED) and resource_on and not running:
        if manager is not None:
            start_resource_subscriptions(orch, lambda: manager.socket_path, cfg)
        else:
            start_remote_only_subscriptions(orch, cfg, _pending_stdio(orch))
        if resource_subscriptions_running(orch):
            logger.info("mcp-gateway: resource subscriptions turned on; starting the service")
    elif change.touched(RESOURCE_ENABLED) and not resource_on and running:
        await stop_resource_subscriptions(orch)
        logger.info("mcp-gateway: resource subscriptions turned off; service stopped")
    elif running and change.touched(WAKE_WINDOW, WAKES_PER_DAY):
        retime_resource_wakes(orch, *wake_timing(cfg))
    await _follow_remote_events(orch)
    if manager is None or not change.touched(EVENTS_ENABLED):
        return
    events_on = getattr(cfg.mcp_gateway.event_subscriptions, "enabled", False) is True
    if events_on and not event_subscriptions_running(orch):
        start_event_subscriptions(orch, manager)
        logger.info("mcp-gateway: MCP event subscriptions turned on; starting the source")
    elif not events_on and event_subscriptions_running(orch):
        await stop_event_subscriptions(orch)
        logger.info("mcp-gateway: MCP event subscriptions turned off; source stopped")
