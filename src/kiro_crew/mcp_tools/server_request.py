"""``request_server``: a session asks the user to add, change or remove an MCP server.

Agents cannot write the MCP config files, so this is how one asks. A server for
the agent's own template names the server and where it comes from and carries no
launch line; a server on the MCP page (``source`` ``custom``, or ``action``
``change`` / ``remove``) carries its whole entry, which the card shows in full
(``dashboard.handlers.request_server_page``). It never carries a session or a
template. The gateway resolves the calling session from its
attested key (``POST /api/cards/agent/request-server``), works out the agent
template that session runs on, builds the server entry from a server this
gateway already runs or an MCP source's install plan, and raises a
``template.mcp_server`` change card in the caller's own chat. Nothing changes
until the user presses the card. Stateless: the outcome reaches the agent on its
next turn, as every card outcome does.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.server_request import (  # noqa: F401
    _DESCRIPTION,
    schemas,
)

REQUEST_SERVER_PATH = "/api/cards/agent/request-server"
REQUEST_HOOK_PATH = "/api/cards/agent/request-hook"


def _lost_reply(result: dict[str, Any]) -> str:
    """A reply lost after the request may have reached the gateway: the card can be shown.

    A plain error, or "No card was shown", would make the agent ask again and give
    the user a second card for the same ask.
    """
    return (
        f"Error: {result.get('error')}. The outcome is unknown: the card may be in this "
        "chat. Look at this chat for the card before you ask again; if it is there, do "
        "not propose it again."
    )


def request_server(name: str, args: dict[str, Any]) -> str:
    session, refusal = mcp_core.require_strict_session_key(
        "Error: request_server needs an identified session"
    )
    if not session:
        return refusal
    keys = (
        "action",
        "server",
        "source",
        "registry_id",
        "entry",
        "uses_chat_folder",
        "target",
        "reason",
    )
    body = {k: args[k] for k in keys if k in args}
    result = mcp_core._post(REQUEST_SERVER_PATH, body, session_key=session)
    if not isinstance(result, dict):
        return "Error: unexpected gateway answer"
    if result.get("transport_error"):
        return _lost_reply(result)
    if result.get("error"):
        code = result.get("code")
        return f"Error: {result['error']}" + (f" ({code})" if code else "")
    card = {
        k: result[k]
        for k in ("id", "status", "title", "risk", "scope", "delivered_clients", "shown_in_channel")
        if k in result
    }
    return json.dumps({"card": card}, ensure_ascii=False)


def propose_hook(name: str, args: dict[str, Any]) -> str:
    session, refusal = mcp_core.require_strict_session_key(
        "Error: propose_hook needs an identified session"
    )
    if not session:
        return refusal
    keys = ("name", "does", "matcher", "command", "block_message", "reason")
    body = {k: args[k] for k in keys if k in args}
    result = mcp_core._post(REQUEST_HOOK_PATH, body, session_key=session)
    if not isinstance(result, dict):
        return "Error: unexpected gateway answer"
    if result.get("transport_error"):
        return _lost_reply(result)
    if result.get("error"):
        code = result.get("code")
        return f"Error: {result['error']}" + (f" ({code})" if code else "") + "\nNo card was shown."
    card = {k: result[k] for k in ("id", "status", "title", "risk") if k in result}
    if result.get("shown_in_channel"):
        from kiro_crew.card_channel_words import card_place

        # Posted where the owner's own channel message asked: applied there as it
        # stands, since only the dashboard's card changes where the hook runs.
        next_text = (
            f"The card is {card_place(result)}. The user applies it here as it stands, "
            "or picks where the hook runs in the dashboard first; refer to the card once "
            "and end your turn."
        )
    else:
        next_text = (
            "The card is in this chat. The user picks where the hook runs and presses "
            "Create; refer to the card once and end your turn."
        )
    return json.dumps({"card": card, "next": next_text}, ensure_ascii=False)


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "request_server": request_server,
    "propose_hook": propose_hook,
}
