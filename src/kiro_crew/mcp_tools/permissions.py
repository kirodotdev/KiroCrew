"""The ``permissions`` tool: ask for a card that changes a Slack shared person's role or lines.

A thin call to the gateway. The handler decides nothing and stores nothing: it sends
the arguments, for the strictly verified calling session, to
``/api/slack/permissions``. The gateway answers a card request only for a session
whose running turn the owner's own Slack message opened
(``slack.permission_cards.answer``), and only the owner's press on that card stores
anything. Every other caller reads one fixed sentence.

The reply is text for the agent to say. Asked for a name, it gives no Slack id: the
gateway resolves the name. The list shows a mention only for a person with no stored name.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.permissions import (  # noqa: F401
    NOT_OWNER_TURN_TEXT,
    TOOL_NAME,
    _somebody_is_listed,
    schemas,
)

_TIMEOUT_S = 60.0
_FIELDS = ("action", "person", "role", "line", "replaces", "covered_by", "items")


def permissions(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key("")
    if err or not sk:
        # A caller that cannot be named strictly (a sub-agent) is not the owner's turn.
        return NOT_OWNER_TURN_TEXT
    body = {field: args[field] for field in _FIELDS if args.get(field) is not None}
    d = mcp_core._post("/api/slack/permissions", body, session_key=sk, timeout=_TIMEOUT_S)
    if isinstance(d, dict) and isinstance(d.get("text"), str):
        return d["text"]
    return "The gateway did not answer. Nothing was changed."


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    TOOL_NAME: permissions,
}
