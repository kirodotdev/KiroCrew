"""Start and stop MCP event subscriptions with the MCP broker.

Called by :mod:`kiro_crew.dashboard.mcp_subscription_switches` while
``mcp_gateway.event_subscriptions.enabled`` is on: at the broker's ready step, and when the
switch turns on. With it off nothing here is imported. The holders run on the broker's
daemon; they start once the gateway is ready, as resource holders do, and stop with the
task, which the broker's stop or the switch turned off cancels.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


#: How soon a start that failed on a passing fault is tried again, and the longest wait.
START_RETRY_FIRST_SECS = 5.0
START_RETRY_MAX_SECS = 300.0


def _passing() -> bool:
    """Whether the start's failure (the one being handled) may pass: a store that is busy,
    or a disk that answers later. A store written by a newer build never passes."""
    import sys

    exc = sys.exc_info()[1]
    if type(exc).__name__ == "OperationalError":  # The stdlib's or pysqlite3's driver.
        return "locked" in str(exc) or "busy" in str(exc)
    return isinstance(exc, (OSError, TimeoutError))


def hold_mcp_events(
    orch: Any, manager: Any, stubs: frozenset[str], owned: frozenset[str] = frozenset()
) -> None:
    """Start *orch*'s MCP event source in the background, for the servers in *stubs* and
    the servers the gateway owns and offers (*owned*, ``mcp_gateway.owned_targets``).

    The routed set is read from *orch* at each question: it changes while the broker runs
    (``mcp_broker._replace_mcp_targets``)."""

    def servers() -> frozenset[str]:
        return frozenset(getattr(orch, "_mcp_stub_servers_started", stubs)) | frozenset(owned)

    async def run() -> None:
        from kiro_crew.config.paths import data_home
        from kiro_crew.dashboard.mcp_event_sink import start_mcp_events

        ready = getattr(orch, "_mcp_launch_approval_ready", None)
        if ready is not None:
            await ready.wait()
        found = None
        delay = START_RETRY_FIRST_SECS
        try:
            while found is None:
                try:
                    found = await start_mcp_events(
                        orch,
                        lambda: manager.socket_path,
                        servers,
                        home=data_home(),
                        **({"owned": frozenset(owned)} if owned else {}),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - one feature must not stop the broker
                    # A busy store passes: tried again while the broker runs. A store this
                    # build cannot read stays off.
                    if not _passing():
                        logger.exception("mcp-gateway: MCP event subscriptions did not start")
                        return
                    logger.warning(
                        "mcp-gateway: MCP event subscriptions did not start yet; again in %.0fs",
                        delay,
                        exc_info=True,
                    )
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, START_RETRY_MAX_SECS)
                    continue
                if found is None:
                    return  # Off (no usable wake store): nothing to hold.
            await asyncio.Event().wait()  # Held until the broker stops this task.
        finally:
            if found is not None:
                state = orch.dashboard_state
                if state is not None and getattr(state, "_mcp_events", None) is found:
                    state._mcp_events = None
                await found.close()

    task = asyncio.create_task(run(), name="mcp-event-subscriptions")
    orch._mcp_event_subscription_task = task
    orch._background_tasks.add(task)
    task.add_done_callback(orch._background_tasks.discard)
