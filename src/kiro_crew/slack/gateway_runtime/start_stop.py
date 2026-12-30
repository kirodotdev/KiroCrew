"""A stop that comes while the gateway still starts.

In a large home the start goes on for seconds after the listener accepts, with apps'
backends already running. A stop in that time (SIGTERM, Ctrl+C, ``POST /api/shutdown``)
sets the same event a stop of a running gateway does, but ``run`` waits for that event
only at a few places and otherwise finishes its step first. So ``run_gateway`` runs it
through :func:`run_until_stopped`, which cuts it where it stands and goes on to the
ordinary exit path. That path stops whatever there is: each service it stops may be
missing, and the server is taken from the start that did not return it.

The MCP broker also stops and starts again while the gateway runs;
:func:`_keep_mcp_handshakes` is what it keeps over that.

Orchestrator fields read: ``_dashboard_runner``, ``_listener``,
``_mcp_gateway_manager``, ``_start_can_be_cut``, ``_starting_server``.
Orchestrator fields written: ``_dashboard_port``, ``_dashboard_runner``,
``_start_can_be_cut``, ``_starting_server``, ``dashboard_state``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio

    from aiohttp import web

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.slack.gateway import (
        GatewayOrchestrator,
        logger,
        shutdown_event,
    )


async def run_until_stopped(self: GatewayOrchestrator) -> None:
    """Run the gateway, and end it at once when a stop comes while it starts.

    The cut is a cancel of ``run``, only while it says it can be cut: from the moment
    the signal handlers are in place, after an armed update was applied, until it waits
    for the stop itself. A step that absorbs the cancel gets another one.
    """
    running = asyncio.current_task()
    assert running is not None
    cut = False

    async def _cut_when_stopped() -> None:
        nonlocal cut
        await shutdown_event.wait()
        while self._start_can_be_cut:
            cut = True
            running.cancel()
            await asyncio.sleep(_CUT_AGAIN_SECS)

    watching = asyncio.create_task(_cut_when_stopped(), name="gateway-start-stop")
    try:
        await self.run()
        return
    except asyncio.CancelledError:
        if not cut:
            raise
        while running.cancelling():
            running.uncancel()
    finally:
        self._start_can_be_cut = False
        watching.cancel()
    logger.info("Stop asked for during the start; stopping what has started")
    self._take_starting_server()
    await self._shutdown_and_exit()


def _hold_starting_server(
    self: GatewayOrchestrator, runner: web.AppRunner, state: DashboardState, port: int
) -> None:
    """Keep the server that accepts connections now and whose start still goes on, and the
    *port* it is bound to: with ``--port auto`` only the listener knows it."""
    self._starting_server = (runner, state)
    self._dashboard_port = port


def _take_starting_server(self: GatewayOrchestrator) -> None:
    """Give the exit path the server of a start that was cut before it returned one."""
    if self._dashboard_runner is not None:
        return
    if self._listener is not None and self._starting_server is None:
        # A staged start's: it accepts connections, and nothing stands behind it yet.
        self._listener.stop_guards()
        self._dashboard_port = self._listener.served_port
        self._dashboard_runner = self._listener.runner
        return
    if self._starting_server is None:
        # Nothing was bound, so what the run directory holds for this port, its
        # credential included, is another gateway's: the exit must not clear it.
        self._dashboard_port = 0
        return
    self._dashboard_runner, self.dashboard_state = self._starting_server


async def _keep_mcp_handshakes(self: GatewayOrchestrator, *, restarting: bool) -> None:
    """Before a stop of the broker: keep each engine's handshake for the next, if one comes."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.slack import mcp_broker_fabric  # noqa: PLC0415 -- on only

        await mcp_broker_fabric.keep_handshakes(self._mcp_gateway_manager, restarting=restarting)


#: How long after a cut a start that still runs is cut again. Past every bounded wait
#: a start step makes while it cleans up after itself.
_CUT_AGAIN_SECS = 5.0
