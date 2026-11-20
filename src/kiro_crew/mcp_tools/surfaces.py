"""``kirocrew-core`` surface tools: read the caller's surface and show status on it.

The tools never name a surface. The gateway's ``/api/surface/agent`` routes act on the
surface the calling conversation works on (its conductor or one of its threads), so
the session key sent is the strict one -- the identity the gateway can attest -- and
a session without one is refused here rather than sent under a guessed identity.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.surfaces import schemas  # noqa: F401
from kiro_crew.validation import (
    SURFACE_STATE_SCHEMA,
    SURFACE_STATUS_CLEAR_SCHEMA,
    SURFACE_STATUS_SET_SCHEMA,
    validate_tool_args,
)

_NO_IDENTITY = (
    "Error: this session has no verified identity, so it cannot act on a surface. "
    "Surface tools work only in a Kiro Crew conversation started for a surface."
)


def _refusal(d: dict[str, Any]) -> str:
    if d.get("code") == "not_on_surface":
        return (
            "Error: this conversation is not working on a surface. Surface tools work "
            "only in a surface's conductor conversation or one of its threads."
        )
    return f"Error: {d['error']}" + (f" ({d['code']})" if d.get("code") else "")


def _render(d: dict[str, Any]) -> str:
    return json.dumps(
        {k: d[k] for k in ("role", "thread", "surface") if k in d}, ensure_ascii=False
    )


def surface_state(name: str, args: dict[str, Any]) -> str:
    validate_tool_args(args, SURFACE_STATE_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    d = mcp_core._get("/api/surface/agent/state", session_key=sk)
    return _refusal(d) if d.get("error") else _render(d)


def surface_status_set(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SURFACE_STATUS_SET_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    body = {k: args[k] for k in ("anchor", "state", "label") if k in args}
    d = mcp_core._post("/api/surface/agent/status", body, session_key=sk)
    if d.get("error"):
        return _refusal(d) + "\nNo status was shown; do not say it was."
    return f"Status {args['state']!r} is now shown on that spot."


def surface_status_clear(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SURFACE_STATUS_CLEAR_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    d = mcp_core._post(
        "/api/surface/agent/status/clear", {"anchor": args["anchor"]}, session_key=sk
    )
    if d.get("error"):
        return _refusal(d)
    return "The status on that spot is cleared."


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "surface_state": surface_state,
    "surface_status_set": surface_status_set,
    "surface_status_clear": surface_status_clear,
}
