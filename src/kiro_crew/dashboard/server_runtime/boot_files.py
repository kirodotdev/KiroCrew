"""The data-home files a dashboard start reads or installs before it serves.

What the first page needs from disk, read together, and the deploy skills. Both
entrypoints run the reads; only ``start_dashboard`` installs the skills.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import DashboardState, _register_deploy_skills, logger


async def _load_dashboard_records(state: DashboardState) -> None:
    """Read the voice settings, folders, cron folders, pins and tags, side by side.

    Each reads its own file and fills its own fields, so none waits for another. All are
    in before the caller goes on to bind: a request never sees a list still loading. Each
    keeps its own error handling, and one that raises (a pins or tags file that cannot
    be read) stops the start.

    In worker threads, because a large file, or the ``save_tags`` that ``load_tags``
    does for a status back-fill, must not hold the event loop.
    """
    # Voice settings live in slack/handler's module state and are otherwise
    # loaded only on the Slack startup path (set_orch_cfg): without this a
    # dashboard-only gateway (no Slack tokens) resets TTS to defaults on
    # every restart (see load_voice_reply_config).
    from kiro_crew.slack.handler import load_voice_reply_config

    await asyncio.gather(
        *(
            asyncio.to_thread(load)
            for load in (
                load_voice_reply_config,
                state.load_folders,
                state.load_cron_folders,
                state.load_chat_pins,
                state.load_tags,
            )
        )
    )


async def _install_deploy_skills() -> None:
    """Put the core deploy skills in ``<home>/skills/`` so the agent can load them.

    A copy that already matches this build is left alone. A failure is logged and the
    start goes on: the gateway works without these skills, and the next start tries
    again. In a worker thread, because it reads and copies directory trees.
    """
    try:
        await asyncio.to_thread(_register_deploy_skills)
    except OSError:
        logger.warning("The deploy skills could not be installed", exc_info=True)
