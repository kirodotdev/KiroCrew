"""Restarting every session so it picks up a configuration change.

:func:`_reset_all_sessions` reloads the provider factory, drains every active session and the
warm pool, and shuts each provider down off the request with a bounded wait
(:data:`_SHUTDOWN_TIMEOUT_SECS`) and a force-kill fallback; ``POST /api/sessions/restart``
syncs discovered MCP servers, restarts the MCP gateway broker (a running one, or one that
failed to start; :func:`_restart_mcp_broker`) and then runs it. The computer-use and
MCP-sync routes call it too, through the facade. New restart steps go here.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING, Any

from aiohttp import web

# circular import: handlers/__init__.py imports this family through the facade while
# the package is still initialising, so a `from ... import` of individual names would
# fail mid-cycle. `import ... as` binds via sys.modules and defers attribute access to
# call time, which also keeps tests' patches of ``handlers.<name>`` effective.
import kiro_crew.dashboard.handlers as _h
from kiro_crew.dashboard.handlers._shared import guard_owner_surface_routes
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.executors import subprocess_executor
from kiro_crew.mcp_discovery import sync_discovered_servers
from kiro_crew.runtime_ownership import release_session_lease

if TYPE_CHECKING:
    # The facade keeps this import: no owner may import the provider layer (the
    # agent-sdk boundary), so an annotation reads the name from there.
    from kiro_crew.dashboard.handlers.sessions import LLMProvider

# The family logs under the facade's name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


_SHUTDOWN_TIMEOUT_SECS = 10


async def _reset_all_sessions(request: web.Request, *, wait: bool = False) -> int:
    """Reset sessions through the same path used by in-process config changes."""
    return await reset_sessions(request.app["state"], wait=wait)


async def reset_sessions(state: DashboardState, *, wait: bool = False) -> int:
    """Reset all active sessions so they pick up config changes.

    Reloads provider factory (handles provider switch ACP→CC or vice versa),
    shuts down all active sessions AND drains the warm pool (pre-spawned
    processes loaded the old MCP config at spawn time).
    New sessions cold-start on next message.
    Returns the number of sessions reset.
    """
    sessions = state.sessions
    # Counted before the reload: the reload itself retires every idle session, so a
    # count read after it names only the busy ones it defers.
    count = sessions.count

    # Reload factory so provider switch takes effect immediately. A session a
    # turn holds (a cron run, a chat reply) is reset when that turn ends, so a
    # settings change never cuts work in flight.
    await sessions.reload_provider_factory(defer_busy=True)

    # Pop all active sessions
    providers: list[LLMProvider] = []
    if sessions.count > 0:
        providers = await sessions.drain_all_providers(keep_busy=True)

    # Drain warm pool — pre-spawned processes have stale MCP config
    pool_providers = await sessions.drain_warm_pool()
    providers.extend(pool_providers)

    if count > 0 or pool_providers:
        logger.info(
            "Reset %d session(s) + %d pool process(es) after config change",
            count,
            len(pool_providers),
        )

    state.broadcast_ws("sessions_restarting", {"status": "restarting"})

    async def _background_restart() -> None:
        if providers:

            async def _safe_shutdown(p: LLMProvider) -> None:
                _timeout = _SHUTDOWN_TIMEOUT_SECS
                try:
                    await asyncio.wait_for(p.shutdown(), timeout=_timeout)
                except asyncio.TimeoutError:
                    logger.warning(
                        "Session shutdown hung past %.1fs; forcing kill",
                        _timeout,
                    )
                    # The timeout cancelled ``shutdown`` mid-flight, so it may not
                    # have reached its own release. Release here before the kill --
                    # idempotent, so a shutdown that did get that far costs
                    # nothing, and without it the gate refuses the very kill this
                    # arm exists to perform and the hung tree leaks.
                    await release_session_lease(p)
                    try:
                        # The kill signals the provider's whole process group and
                        # then waits out a bounded SIGTERM grace, so it blocks for
                        # as long as that grace -- never inline on the event loop
                        # (AUTOSDE: no-blocking-call-on-event-loop), which is what
                        # every other caller of it already avoids. Awaited so the
                        # tree is reaped before ``start_pool`` below spawns its
                        # replacements, and concurrent across the ``gather``, so N
                        # hung providers cost one grace rather than N in series.
                        await asyncio.get_running_loop().run_in_executor(
                            subprocess_executor(), _h._sync_kill_provider, p
                        )
                    except RuntimeError:
                        # The executor is already shut down -- a gateway teardown
                        # racing this restart. Run the kill on a plain daemon
                        # thread instead: still off the loop, and far better than
                        # skipping it, which is what leaks the tree.
                        threading.Thread(
                            target=_h._sync_kill_provider, args=(p,), daemon=True
                        ).start()
                    except Exception:
                        logger.exception("Force-kill fallback also failed for %r", p)
                except Exception:
                    pass

            await asyncio.gather(*[_safe_shutdown(p) for p in providers])

        sessions._pool_started = False
        await sessions.start_pool(blocking=False)
        logger.info("Background session restarted")
        state.push_refresh("agents")
        state.push_slots_update()
        state.broadcast_ws("sessions_restarting", {"status": "ready"})

    task = asyncio.create_task(_background_restart())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    if wait:
        # The caller answers a person once the relaunch is done; shielded so a
        # dropped request never cancels the relaunch itself.
        await asyncio.shield(task)

    return count


async def _restart_mcp_broker(request: web.Request) -> tuple[bool | None, list[str]]:
    """Restart the shared MCP broker so its servers start from the saved settings.

    A routed server's launch and env are fixed when the broker starts: the
    rewriter writes the overlays and env sidecars and hands gatewayd its targets
    then. Without this, a shared server keeps its old env, and so does every
    chat it serves. The restart runs the same stop-then-start as the sharing
    switch, on the set the broker already serves, and the new daemon spawns
    each backend on its first use. That pass records each changed launch it
    admits, as any broker start does; one it refuses is listed for review under
    MCP Servers > Sharing. Only the owner's dashboard restarts it, as the
    sharing switch requires: an app token or an internal caller relaunches the
    chats and leaves the broker alone. Unlike the session reset, this does cut
    work in flight: a busy chat's open call to a shared server fails, and its
    stub reconnects to the new daemon for the next call (the confirm already
    says a reply in progress stops).

    A broker that failed to start (``_mcp_gateway_down``: shared servers are
    served and no manager is up, whether its start is retried or the rewriter
    gave up) runs the same apply, so the press tries it again and reports it
    down until a start succeeds.

    Returns ``(restarted, unconfirmed)``: ``restarted`` is ``None`` when no
    shared server is served (or no broker can run here) or the caller is not
    the owner's dashboard, else whether the new daemon is running and answers a
    ping; ``unconfirmed`` names the shared servers when it is not, since none
    of them can be confirmed. A backend is not spawned here: one whose saved
    launch fails reports on its first tool call, as at any broker start.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_utils import run_to_completion
    from kiro_crew.dashboard.handlers.mcp import _MCP_GATEWAY_APPLY_LOCK  # circular import
    from kiro_crew.dashboard.handlers.source_providers import (  # circular import
        is_owner_dashboard_request,
    )

    state = request.app["state"]
    apply: Any = getattr(state, "_mcp_gateway_apply", None)
    up = getattr(state, "_mcp_gateway_manager", None) is not None
    # A broker that failed to start is restarted too: the apply replaces it.
    down = getattr(state, "_mcp_gateway_down", False) is True
    if apply is None or not (up or down):
        return None, []
    if not is_owner_dashboard_request(request):
        return None, []
    names: list[str] = []

    async def _apply() -> bool:
        async with _MCP_GATEWAY_APPLY_LOCK:
            # Read under the lock: the same config the apply then loads.
            cfg = (await asyncio.to_thread(KiroCrewConfig.load)).mcp_gateway
            # The apply logs its stop as a sharing change; say what asked for it.
            logger.info("Apply & Restart: restarting the MCP gateway broker")
            names.extend(sorted(cfg.stub_servers))
            result = await apply(cfg.enabled)
        return bool(result.get("running") and result.get("ping_ok"))

    try:
        # A cancelled request must not leave the broker stopped mid-restart.
        if await run_to_completion(_apply()):
            return True, []
    except Exception:
        # A config that does not load leaves the broker as it was, unconfirmed.
        logger.warning("MCP gateway broker restart failed", exc_info=True)
    return False, names


async def api_sessions_restart(request: web.Request) -> web.Response:
    """POST /api/sessions/restart — reset all kiro-cli sessions.

    Forces fresh context injection on the next message. Use after editing
    memory, lessons, or skills to pick up changes immediately.

    Also syncs MCP servers from mcp.json → kirocrew.json so newly
    installed servers (e.g. via AIM) are picked up on restart, and restarts
    the MCP gateway broker (a running one, or one that failed to start) so
    shared servers start from that config.
    """
    # Sync MCP servers before restarting so new installs take effect.
    # Run in thread — the sync does blocking file I/O. Cap at 30s so a hung
    # rebuild doesn't stall the restart. sync_discovered_servers serializes
    # against the /api/mcp/sync handler's run of the same sequence.
    synced = 0
    sync_ok = True
    try:
        to_sync = await asyncio.wait_for(asyncio.to_thread(sync_discovered_servers), timeout=30)
        synced = len(to_sync)
    except Exception:
        # The restart still proceeds (it applies whatever IS on disk), but the
        # response says the reconcile failed rather than reporting a success
        # the on-disk config does not back.
        sync_ok = False
        logger.warning("MCP server sync failed before restart", exc_info=True)
    # The broker restarts before the sessions reset, so each relaunched chat
    # attaches to backends started from the synced config.
    broker_restarted, not_restarted = await _restart_mcp_broker(request)
    # Answers once the relaunch is done, so the page's "restarted" is true then.
    count = await _reset_all_sessions(request, wait=True)
    return web.json_response(
        {
            "ok": True,
            "sessions_reset": count,
            "mcp_synced": synced,
            "mcp_sync_ok": sync_ok,
            "mcp_broker_restarted": broker_restarted,
            "mcp_not_restarted": not_restarted,
        }
    )


# Every ``api_session*`` handler is an owner surface, so a private member's
# internal call is refused before it runs (audit label = handler name).
# Restarting every session is the owner's call, so a non-owner dashboard session
# is refused too; an app token and an internal caller stay under their own controls.
guard_owner_surface_routes(
    globals(),
    prefix="api_session",
    member_scoped=frozenset(),
    dashboard_owner_only=True,
)
