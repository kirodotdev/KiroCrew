"""What a Kiro or DeepSeek chat tells its runner, so that its asks are decided there as here.

With this computer off, the chat's own Kiro Crew on the runner answers what the agent
asks (``kirocrew_server.sandboxes.session_attach``). It has the governance files
(``connected_servers.runner_crew.policy_files``) and the chat's approval mode. This adds
the agent's own rules, and says none when something here would have had a say that the
runner cannot give it: the ask then waits for this computer.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Rules larger than this are not sent with every message.
MAX_RULES_BYTES = 512 * 1024


async def chat_rules(slot: Any, provider: Any, session_key: str) -> Optional[dict[str, Any]]:
    """``contract.CREW_RULES`` of the chat ``slot``; ``None`` leaves its asks waiting."""
    from kiro_crew.agent_sdk.joined_session_rules import agent_rules

    rules = agent_rules(provider, slot.agent or "")
    if rules is None:
        return None
    kept_here = await asyncio.to_thread(_decided_here, slot, provider, rules["agent"], session_key)
    if kept_here:
        logger.info("runner chat %s: its asks wait for this computer (%s)", slot.key, kept_here)
        return None
    size = await asyncio.to_thread(lambda: len(json.dumps(rules)))
    return rules if size <= MAX_RULES_BYTES else None


def _decided_here(slot: Any, provider: Any, agent: str, session_key: str) -> str:
    """What of the person's own only this computer can apply; ``""`` for nothing.

    Read again with every message. Whatever cannot be read counts as set.
    """
    from kiro_crew.agent_sdk.live_pre_tool_matchers import live_pre_tool_matchers
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform.governance import _operator_tool_lists
    from kiro_crew.platform.governance_profiles import resolve_task_bound_profile

    try:
        if getattr(slot, "_app", ""):
            return "it belongs to an app, which may have a profile"
        if any(patterns is None or patterns for patterns in _operator_tool_lists()):
            return "tools that always ask or are always refused"
        if (KiroCrewConfig.load().hooks or {}).get("batch_write_guard_commands"):
            return "write commands of the batch guard"
        if resolve_task_bound_profile(slot.agent or agent) is not None:
            return "a governance profile bound to its agent"
        if live_pre_tool_matchers(provider, agent, session_key):
            return "a PreToolUse hook"
    except Exception:  # noqa: BLE001 -- unread counts as set, see above
        logger.warning("could not read what decides a runner chat's asks here", exc_info=True)
        return "unread settings"
    return ""


__all__ = ["MAX_RULES_BYTES", "chat_rules"]
