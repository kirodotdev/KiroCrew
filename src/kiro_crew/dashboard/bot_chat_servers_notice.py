"""The one line a chat gives when it starts none of the MCP servers added to its Bot.

A dashboard chat that runs a Bot outside its own thread starts those servers behind the
``bot_chat_own_servers`` preview (``kiro_crew.bot_chat_own_servers``), or none of them.
Turn admission calls :func:`surface_servers_notice` on every turn of such a chat; it
appends a ``notice`` row with the reason, worded by the dashboard from its
``gateway_notice`` token, once per chat and reason (``session_notice_marks``). With the
preview off, or a Bot that adds no server, it says nothing.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew import bot_chat_own_servers as own
from kiro_crew.dashboard import gateway_notice as gn

logger = logging.getLogger(__name__)

#: ``meta.kind`` of the notice row.
BOT_CHAT_SERVERS_NOTICE_KIND = "bot_chat_servers"

_TOKENS = {
    own.WHY_HARNESS: gn.GATEWAY_NOTICE_BOT_CHAT_SERVERS_HARNESS,
    own.WHY_LIMITS: gn.GATEWAY_NOTICE_BOT_CHAT_SERVERS_LIMITS,
    own.WHY_UNCONFIRMED: gn.GATEWAY_NOTICE_BOT_CHAT_SERVERS_UNCONFIRMED,
    own.WHY_UNREADABLE: gn.GATEWAY_NOTICE_BOT_CHAT_SERVERS_UNREADABLE,
}


def _notice(session_key: str, backend: str) -> tuple[str, dict[str, object]] | None:
    """``(English text, row meta)`` of the line *session_key* owes, else ``None``. Blocking."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.member_harness_notice import harness_name
    from kiro_crew.dashboard.member_rebind_notice import bot_name
    from kiro_crew.execution_context import read_session_execution

    found = own.started(session_key)
    if not own.carries_limits(backend) and found.why != own.WHY_HARNESS:
        found = own.note_harness(session_key)
    why = found.why
    if not why:
        return None
    bot = bot_name(KiroCrewConfig.load(), read_session_execution(session_key)) or "This Bot"
    args = {"bot": bot}
    if why == own.WHY_HARNESS:
        args["harness"] = harness_name(backend)
    text = f"ℹ {bot}'s MCP servers are not in this chat: {own.WHY_TEXT[why]}."
    meta = {
        "kind": BOT_CHAT_SERVERS_NOTICE_KIND,
        **gn.gateway_notice_meta(_TOKENS[why], **args),
    }
    return text, meta


async def surface_servers_notice(state: Any, slot: Any, session_key: str, client: Any) -> bool:
    """Tell the user once why *session_key* starts none of its Bot's servers.

    *client* is the session's live provider. Returns whether a line was given. Never
    raises: a notice that fails leaves the turn as it was.
    """
    if not own.applies(session_key):
        return False
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new
    from kiro_crew.dashboard.state import append_and_surface

    try:
        found = await asyncio.to_thread(_notice, session_key, capabilities_of(client).backend)
        if found is None or not _session_notice_is_new(slot, found[0]):
            return False
        append_and_surface(state, slot, "notice", found[0], "msg msg-info", meta=found[1])
        return True
    except Exception:  # noqa: BLE001 - an informational notice must never fail a turn
        logger.warning("servers notice for %s could not be given", session_key, exc_info=True)
        return False
