"""The runtime fabric's half of resuming a chat from History
(:mod:`kiro_crew.dashboard.chat_api.resume`), loaded only with the switch on. It
lives outside ``chat_api``: that package's owners run on the chat handlers' globals
and main's composition tests read every module in it.

With the switch on, the resume's off-loop hop also drops a work grant no open item
of the chat holds. A kept sub-agent's grant came from its parent (``spawn_continue``), not
from a work item, so it stays. With the switch off main's resume does not.
"""

from __future__ import annotations

import asyncio
from typing import Any


async def restore_hop(meta: dict, name: str, history_key: Any) -> tuple[Any, Any, Any]:
    """Main's restore reads in one off-loop hop that also drops a closed grant."""
    from kiro_crew.apps.hidden_sessions import resume_keeps_mode
    from kiro_crew.dashboard.chat_handlers import (
        _has_validated_effort_marker,
        _load_restore_cfg,
    )
    from kiro_crew.dashboard.handlers.work_grant_mcp import drop_closed_grant
    from kiro_crew.subagent_persistence import subagent_id_from_conversation_key

    kept_run = isinstance(history_key, str) and subagent_id_from_conversation_key(history_key)
    _prefetched_effort = meta.get("reasoning_effort")
    restore_cfg, effort_marker, keeps_mode, _dropped = await asyncio.to_thread(
        lambda: (
            _load_restore_cfg(),
            _has_validated_effort_marker(_prefetched_effort),
            resume_keeps_mode(meta.get("mode")),
            None if kept_run else drop_closed_grant(name, history_key),
        )
    )
    return restore_cfg, effort_marker, keeps_mode
