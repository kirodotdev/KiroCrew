"""Start and stop MCP event subscriptions with the MCP broker.

Called from the broker's ready step only while ``mcp_gateway.event_subscriptions.enabled``
is on, so with the switch off nothing here is imported. The holders run on the broker's
daemon; they start once the gateway is ready, as resource holders do, and stop with the
broker's task.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


def hold_mcp_events(orch: Any, manager: Any, stubs: frozenset[str]) -> None:
    """Start *orch*'s MCP event source in the background, for the servers in *stubs*."""

    async def run() -> None:
        from kiro_crew.config.paths import data_home
        from kiro_crew.dashboard.mcp_event_sink import start_mcp_events

        ready = getattr(orch, "_mcp_launch_approval_ready", None)
        if ready is not None:
            await ready.wait()
        found = None
        try:
            found = await start_mcp_events(
                orch, lambda: manager.socket_path, lambda: stubs, home=data_home()
            )
            if found is not None:
                await asyncio.Event().wait()  # Held until the broker stops this task.
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one feature must not stop the broker
            logger.exception("mcp-gateway: MCP event subscriptions did not start")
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
