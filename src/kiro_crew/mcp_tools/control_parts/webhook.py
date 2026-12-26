"""``webhook_connection``: a session's webhook connections to its own chat.

A connection is a webhook token whose messages arrive in one chat. The session names no
chat: the caller is resolved strictly, its key goes on the wire, and the gateway binds,
lists, rotates and removes connections of that session alone
(``dashboard.handlers.webhook_connections``). This module only asks for the change over
the loopback API and words the answer; the limits are ``kiro_crew.webhook_connections``.

Create and rotate return the one copy of the token there is, so nothing here logs or
keeps an answer.

This module is an owner of :mod:`kiro_crew.mcp_tools.control`, which serves every
name here and stays the import path and the patch seam. It never imports the facade.
"""

from __future__ import annotations

import json
import shlex
from datetime import datetime, timezone
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.validation import WEBHOOK_CONNECTION_SCHEMA, validate_tool_args

_CONNECTIONS_PATH = "/api/webhook-connections"

_TOKEN_NOTE = (
    "The token is shown only this once. Hand it straight to the program that will call; do "
    "not write it to memory, a repository or a message. The url answers only on the computer "
    "Kiro Crew runs on. The text sent arrives in this chat as a message."
)
#: A send that failed after it left: the gateway may have acted, and its answer held the token.
_UNKNOWN_OUTCOME = {
    "create": (
        "\nThe connection may exist anyway: call action list, and remove one whose token you "
        "do not have before you create again."
    ),
    "rotate": "\nThe token may have changed anyway: rotate again to get one that works.",
}


def _connection_row(entry: dict[str, Any]) -> dict[str, Any]:
    """*entry* with its times as UTC text, which a model reads and compares safely."""
    row = dict(entry)
    for key in ("created_at", "expires_at", "last_used_at"):
        if isinstance(row.get(key), (int, float)):
            moment = datetime.fromtimestamp(row[key], timezone.utc)
            row[key] = moment.isoformat(timespec="seconds")
    return row


def _curl_line(url: str, token: str) -> str:
    header = shlex.quote(f"Authorization: Bearer {token}")
    return f"curl -sS {shlex.quote(url)} -H {header} -d 'the job finished: <what happened>'"


def webhook_connection(name: str, args: dict[str, Any]) -> str:
    given = {k: v for k, v in args.items() if v is not None} if isinstance(args, dict) else args
    args = validate_tool_args(given, WEBHOOK_CONNECTION_SCHEMA)
    action = args["action"]
    needed = {"create": "label", "rotate": "id", "remove": "id"}.get(action)
    if needed and not args.get(needed):
        return f"Error: {needed} is required for action {action}"
    sk, err = mcp_core.require_strict_session_key(
        "Refused (identity): this session's identity could not be verified strictly, so it "
        "cannot hold webhook connections. Subagents have no chat of their own -- use this "
        "from the parent session instead."
    )
    if err:
        return err
    if action == "list":
        answer = mcp_core._get(_CONNECTIONS_PATH, session_key=sk)
    else:
        fields, suffix = {
            "create": (("label", "instruction", "expires_in_hours"), ""),
            "rotate": (("id", "overlap_seconds"), "/rotate"),
            "remove": (("id",), "/remove"),
        }[action]
        body = {key: args[key] for key in fields if key in args}
        answer = mcp_core._post(_CONNECTIONS_PATH + suffix, body, session_key=sk)
    if answer.get("code") == "expired":
        return f"Refused (expired): {answer.get('error', '')}"
    if answer.get("error"):
        unknown = _UNKNOWN_OUTCOME.get(action, "") if answer.get("transport_error") else ""
        return f"Error: {answer['error']}{unknown}"
    if answer.get("ok") is False:
        return f"Refused ({answer.get('refused', 'unknown')}): {answer.get('reason', '')}".rstrip()
    if action == "remove":
        return f"Removed {args['id']}. Its token no longer works."
    if action == "list":
        rows = [_connection_row(row) for row in answer.get("connections") or []]
        if not rows:
            return "This session has no webhook connections."
        return json.dumps(
            {"url": answer.get("url", ""), "connections": rows}, indent=2, ensure_ascii=False
        )
    url, token = str(answer.get("url", "")), str(answer.get("token", ""))
    return json.dumps(
        {
            "url": url,
            "token": token,
            "curl": _curl_line(url, token),
            "note": _TOKEN_NOTE,
            "connection": _connection_row(answer.get("connection") or {}),
        },
        indent=2,
        ensure_ascii=False,
    )
