"""``hooks.fail_closed_unattended``: the opt-in that marks two more turn types unattended.

A cron or heartbeat turn passes ``stream_and_collect(unattended=True)``, so its
tool-call gate runs under ``hooks.unattended_turn`` and a governance evaluation that
raises refuses its call instead of allowing it (the governance spec lists every turn
judged that way). A native workflow step (``workflows.agent_exec``,
``workflows.agent_pool``) and a sub-agent's report injected into a parent's session
that no dashboard tab shows (``slack.gateway_runtime.runtime_charge``) also run with
nobody approving their calls, but pass ``unattended=True`` only while this switch is
on. Off by default, which keeps their calls judged as an attended turn's. A report
routed to an open tab is a turn of that chat and is judged as one.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.config import KiroCrewConfig, load_memo

logger = logging.getLogger(__name__)


def _enabled(config: KiroCrewConfig) -> bool:
    hooks = config.hooks if isinstance(config.hooks, dict) else {}
    return hooks.get("fail_closed_unattended") is True


def fail_closed_unattended() -> bool:
    """Whether ``hooks.fail_closed_unattended`` is the JSON boolean ``true`` now.

    Read on each turn, so a saved change applies to the next one. Off when the config
    cannot be read. Blocking on a config-cache miss: call it through ``asyncio.to_thread``.
    """
    try:
        return load_memo.memoized("hooks.fail_closed_unattended", KiroCrewConfig.load, _enabled)
    except Exception:
        logger.debug("hooks.fail_closed_unattended unreadable; off", exc_info=True)
        return False


async def unattended_kwargs() -> dict[str, Any]:
    """The ``stream_and_collect`` keyword a workflow step or report turn adds.

    ``{"unattended": True}`` while ``hooks.fail_closed_unattended`` is on, else ``{}``,
    which leaves the call exactly as it was.
    """
    return {"unattended": True} if await asyncio.to_thread(fail_closed_unattended) else {}
