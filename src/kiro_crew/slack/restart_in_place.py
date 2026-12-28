"""``/kirocrew restart`` for a gateway no generated service definition launched.

``_handle_restart`` ends the process only when the service manager is known to start it
again. Every other gateway replaces its own image through the restart that
``POST /api/restart`` starts, so it comes back whether or not anything supervises it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from kiro_crew.slack.events_queue import _spawn_tracked

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: How often the reporter looks whether the restart is still running.
_POLL_SECS = 0.25


async def start(state: DashboardState, respond: Callable) -> tuple[str, str] | None:
    """Start the in-place restart and return; ``(code, sentence)`` when it is refused.

    Forced, like the dashboard's Restart button: the owner typed the command. The
    restart runs in its own task and is not awaited here, because it waits for the
    inbound callbacks to drain and ``!restart`` is handled inside one.
    """
    from kiro_crew.dashboard.handlers.updates_apply import _start_gateway_restart

    answer = await _start_gateway_restart(state, force=True, join_running=True)
    if answer.status != 200:
        body = json.loads(answer.body) if isinstance(answer.body, bytes) else {}
        return (
            str(body.get("code") or "restart_refused"),
            str(body.get("error") or "The gateway could not restart."),
        )
    # No ``owner``: a joined dashboard restart that is not forced drains the gateway's
    # handler tasks, and would wait for the reporter that waits for it.
    _spawn_tracked(_report_unfinished(state, respond))
    return None


async def _report_unfinished(state: DashboardState, respond: Callable) -> None:
    """Tell the owner why the restart stopped. A restart that execs never gets here.

    Polls the running check itself: a restart joined from the overnight update or a
    bind refresh has no task on *state* to wait for.
    """
    from kiro_crew.dashboard.handlers.updates_apply import _restart_running

    while _restart_running(state):
        await asyncio.sleep(_POLL_SECS)
    refusal = state._gateway_restart_refusal
    if refusal is None:
        return
    try:
        await respond(f"⛔ {refusal}")
    except Exception:
        logger.debug("Restart refusal notification failed", exc_info=True)
