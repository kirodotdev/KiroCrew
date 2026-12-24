"""``server_secrets``: an agent manages the secrets its person keeps on their server.

A thin call to the gateway (``/api/connected-servers/chat-secrets``,
:mod:`kiro_crew.dashboard.handlers.connected_server_secrets`) for the strictly
verified calling session. The gateway signs in to the server as the person;
this process holds no sign-in, and no answer carries a secret's value.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.server_secrets import schemas  # noqa: F401

PATH = "/api/connected-servers/chat-secrets"
_REFUSAL = (
    "Refused: this session's identity could not be verified strictly, so it cannot "
    "manage secrets. Ask from the parent session instead."
)
_WHEN = "It applies to chats on the server's runners from their next message, this one included."


def server_secrets(name: str, args: dict[str, Any]) -> str:
    session, refusal = mcp_core.require_strict_session_key(_REFUSAL)
    if not session:
        return refusal
    body = {k: args[k] for k in ("action", "name", "kind", "fields", "server") if k in args}
    answer = mcp_core._post(PATH, body, session_key=session, timeout=60.0)
    if not isinstance(answer, dict) or "server" not in answer:
        why = answer.get("error") if isinstance(answer, dict) else None
        code = answer.get("code") if isinstance(answer, dict) else None
        return f"Error: {why or 'the gateway did not answer'}" + (f" ({code})" if code else "")
    if "secrets" not in answer:
        answer = {**answer, "note": _WHEN}
    return json.dumps(answer, ensure_ascii=False)


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {"server_secrets": server_secrets}
