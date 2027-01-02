"""The gateway's post-bind warm-ups that run only with the runtime fabric on.

``server_runtime.maintenance._kick_tab_index_warm`` reads the switch and imports this
module only in its on branch. It lives outside ``server_runtime``, whose every module
is an owner the server facade composes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.dashboard.server import DashboardState

#: The gateway server's logger, as the line had in ``maintenance``.
logger = logging.getLogger("kiro_crew.dashboard.server")


def kick_tab_index_warm(state: DashboardState) -> None:
    """Build the transcript tab-id index once, post-bind, in a worker thread.

    The first chained read after a restart otherwise builds it, under the log's lock,
    reading every transcript's metadata line: in a burst of chat starts that read is
    what every chained read waits behind (100 chats on a test host: one
    cold build of 29 s). Built here, the burst finds the stamps memoised and a later
    rebuild only stats.
    """
    log = getattr(state, "conversation_log", None)
    projection = getattr(log, "_read_projection", None)
    if projection is None:
        return
    from kiro_crew.dashboard import tab_restore  # noqa: PLC0415
    from kiro_crew.history_projection_reads_fabric import warm_tab_id_index  # noqa: PLC0415

    async def _tab_index_warm() -> None:
        # Not beside the read of the chats on screen, which it would slow down.
        await tab_restore.until_jobs_may_start(state)
        try:
            await asyncio.to_thread(warm_tab_id_index, projection)
        except Exception:  # noqa: BLE001 -- a cold index is only slower
            logger.warning("Transcript tab index warm failed", exc_info=True)

    task = asyncio.create_task(_tab_index_warm())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def kick_tool_lists_warm(state: DashboardState, agent_cfg: Any) -> None:
    """Make the tool lists chats share an engine by, post-bind, once the chats on screen
    are back (``kas_engine_native.warm_tool_lists``)."""
    from kiro_crew.agent_sdk.kas_engine_native import warm_tool_lists  # noqa: PLC0415
    from kiro_crew.apps.starting_servers import wait_for_starting_app_servers  # noqa: PLC0415
    from kiro_crew.dashboard import tab_restore  # noqa: PLC0415

    async def _tool_lists_warm() -> None:
        await tab_restore.until_jobs_may_start(state)
        await wait_for_starting_app_servers()  # a session's list holds them, and waits too
        await warm_tool_lists(agent_cfg)

    task = asyncio.create_task(_tool_lists_warm())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
