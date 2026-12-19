"""The runtime fabric's half of resuming a chat from History
(:mod:`kiro_crew.dashboard.chat_api.resume`), loaded only with the switch on. It
lives outside ``chat_api``: that package's owners run on the chat handlers' globals
and main's composition tests read every module in it.

With the switch on, the creator reopening a chat stamps it live again, and the
resume's off-loop hop also drops a work grant no open item of the chat holds. With
the switch off main's resume does neither.
"""

from __future__ import annotations

import asyncio
from typing import Any


def restamp(slot: Any, request: Any) -> None:
    """Its creator reopening it, by the auth middleware's actor, shares its process again."""
    from kiro_crew.shared_crew.attribution import restamp_live_creator
    from kiro_crew.shared_crew.identity import actor_of

    restamp_live_creator(slot, actor_of(request))


async def restore_hop(meta: dict, name: str, history_key: Any) -> tuple[Any, Any, Any]:
    """Main's restore reads in one off-loop hop that also drops a closed grant."""
    from kiro_crew.apps.hidden_sessions import resume_keeps_mode
    from kiro_crew.dashboard.chat_handlers import (
        _has_validated_effort_marker,
        _load_restore_cfg,
    )
    from kiro_crew.dashboard.handlers.work_grant_mcp import drop_closed_grant

    _prefetched_effort = meta.get("reasoning_effort")
    restore_cfg, effort_marker, keeps_mode, _dropped = await asyncio.to_thread(
        lambda: (
            _load_restore_cfg(),
            _has_validated_effort_marker(_prefetched_effort),
            resume_keeps_mode(meta.get("mode")),
            drop_closed_grant(name, history_key),
        )
    )
    return restore_cfg, effort_marker, keeps_mode
