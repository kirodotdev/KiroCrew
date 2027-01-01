"""The desktop agent's session tools: ``sessions_overview``, ``sessions_find``, ``open_in_app``.

Thin calls. Each handler sends the strictly verified calling session's key to its
gateway route, which checks that the caller is a desktop agent chat, reads the person's
sessions and answers (``dashboard.handlers.desktop_agent_sessions_routes``). Nothing
here judges a session. A fault answers a clear error and never raises.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable
from typing import Any, Final

from kiro_crew import mcp_core
from kiro_crew.mcp_reply_limit import limited, page_limit
from kiro_crew.mcp_tools.catalog.desktop_sessions import (  # noqa: F401
    FIND_TOOL,
    NO_TITLE_WORDS,
    OPEN_TOOL,
    OVERVIEW_TOOL,
    QUERY_MIN_CHARS,
    TARGET_MAX_CHARS,
    schemas,
)

#: The gateway routes, all under the strict-internal ``/api/desktop-agent-sessions``.
#: Literals, so the call site scan resolves each one.
OVERVIEW_ROUTE: Final = "/api/desktop-agent-sessions/overview"
FIND_ROUTE: Final = "/api/desktop-agent-sessions/find"
OPEN_ROUTE: Final = "/api/desktop-agent-sessions/open"

#: The open waits for the panel; the gateway gives up first.
_OPEN_TIMEOUT_S: Final = 15

#: The window may have moved before the answer was lost, so this claims neither.
_OPEN_UNKNOWN: Final = (
    "Error: Kiro Crew did not say whether it showed it. Ask the person to look at its window "
    "before you try again."
)

_UNVERIFIED = "Error: this session's identity could not be verified, so {what}."


def _verified(what: str) -> tuple[str, str]:
    return mcp_core.require_strict_session_key(_UNVERIFIED.format(what=what))


def _refusal(d: Any, what: str) -> str:
    """The error text for a gateway answer that is not a success."""
    if not isinstance(d, dict):
        return f"Error: the gateway did not answer, so {what}."
    reason = d.get("error") or "the gateway refused it"
    return f"Error: {what}: {reason}"


def sessions_overview(name: str, args: dict[str, Any]) -> str:
    sk, err = _verified("the sessions were not read")
    if err:
        return err
    # Whole rows are left out by the gateway, which knows them, when the engine takes less.
    room = f"?{urllib.parse.urlencode({'room': page_limit()})}" if limited() else ""
    d = mcp_core._get(f"{OVERVIEW_ROUTE}{room}", session_key=sk, timeout=30)
    if not isinstance(d, dict) or d.get("ok") is not True:
        return _refusal(d, "the sessions could not be read")
    d.pop("ok", None)
    return json.dumps(d, ensure_ascii=False)


def sessions_find(name: str, args: dict[str, Any]) -> str:
    query = args.get("query")
    if not isinstance(query, str) or len(query.strip()) < QUERY_MIN_CHARS:
        return "Error: query must name what the person remembers."
    query = query.strip()
    sk, err = _verified("no session was searched")
    if err:
        return err
    path = f"{FIND_ROUTE}?{urllib.parse.urlencode({'q': query})}"
    d = mcp_core._get(path, session_key=sk, timeout=30)
    if not isinstance(d, dict) or d.get("ok") is not True:
        return _refusal(d, "the sessions could not be searched")
    d.pop("ok", None)
    return json.dumps(d, ensure_ascii=False)


def open_in_app(name: str, args: dict[str, Any]) -> str:
    target = args.get("target")
    if not isinstance(target, str) or not target.strip() or len(target) > TARGET_MAX_CHARS:
        return "Error: target must be the `target` of a session or `location:<id>`."
    sk, err = _verified("nothing was opened")
    if err:
        return err
    d = mcp_core._post(
        OPEN_ROUTE, {"target": target.strip()}, session_key=sk, timeout=_OPEN_TIMEOUT_S
    )
    if not isinstance(d, dict) or d.get("transport_error") or d.get("code") == "panel_unanswered":
        return _OPEN_UNKNOWN
    if d.get("ok") is not True:
        return _refusal(d, "it was not opened")
    title = str(d.get("title") or "").strip()
    shown = f'"{title}"' if title else NO_TITLE_WORDS
    # Asked, not opened: a page with unsaved work there may keep the window.
    return f"Asked Kiro Crew to show {shown}."


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    OVERVIEW_TOOL: sessions_overview,
    FIND_TOOL: sessions_find,
    OPEN_TOOL: open_in_app,
}
