"""Move a chat that runs MCP stubs to the loopback front, once, before one of its turns.

Fabric-only. A chat that started while gatewayd, or a shared backend, was down runs one
stub process per server for its whole life (``mcp_gateway.http_session.kept_stubs``). At
the start of a later turn gatewayd is asked whether it would serve those servers now. If
so the provider is marked and main's re-injection, which the caller runs next, closes the
session and loads the same id with the servers on the front, replaying its history. That
load is sent only when it carries another set, so a backend that went down meanwhile
costs nothing.

Once per chat, and never where it could cost work: not at the first turn after a start,
which a person already waited on; not with a sub-agent, a background command, a loop or a
completion event of the chat live; not on a surface that does not run a turn again whose
session was lost (``engine_native_leave._must_stay``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.acp.engine_native_leave import _must_stay
from kiro_crew.mcp_gateway import http_session

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider

logger = logging.getLogger("kiro_crew.acp.session_provider")

#: The chats already moved, or marked to be, oldest first.
_MOVED: dict[str, None] = {}
_MOVED_MAX = 4096


async def upgrade_at_turn(self: AcpSessionProvider) -> None:
    """Mark *self*'s session for a re-send when its stubs could leave now."""
    key = getattr(self, "_session_key", "") or ""
    token = getattr(getattr(self, "_handle", None), "stub_session_token", "") or ""
    kept = http_session.kept_stubs(token) if token else None
    if kept is None or not key or key in _MOVED:
        return
    first, kept.turned = not kept.turned, True
    if first or getattr(self, "_mcp_reinject_pending", False):
        return  # a pending re-send asks for a grant of its own
    ready = await http_session.ready_on_front(kept)
    if not ready or await _must_stay(key):
        return
    _MOVED[key] = None
    if len(_MOVED) > _MOVED_MAX:
        del _MOVED[next(iter(_MOVED))]
    logger.info(
        "session %s: gatewayd serves %s now; moving it off %d stub(s) before this turn",
        self._handle.session_id,
        ", ".join(sorted(ready)),
        len(kept.servers),
    )
    self.mark_mcp_config_changed()
