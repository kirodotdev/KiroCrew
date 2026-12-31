"""The desktop agent's drawing tools: ``screen_draw`` and ``screen_clear``.

Thin calls, as :mod:`.desktop_sessions`: the strictly verified session key and the
arguments go to the gateway, which checks the caller, judges every item and draws
(``dashboard.handlers.desktop_agent_screen_routes``). A fault answers a clear error and
never raises.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Final

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.desktop_screen import (  # noqa: F401
    CLEAR_TOOL,
    DRAW_TOOL,
    schemas,
)

#: Literals, so the call site scan resolves each one.
DRAW_ROUTE: Final = "/api/desktop-agent-screen/draw"
CLEAR_ROUTE: Final = "/api/desktop-agent-screen/clear"
CLEAR_ITEMS_ROUTE: Final = "/api/desktop-agent-screen/clear-items"

_UNVERIFIED: Final = "Error: this session's identity could not be verified, so {what}."
#: It may have been done before the answer was lost, so this claims neither.
_UNKNOWN: Final = (
    "Error: the gateway did not answer, so it is not known whether the screen changed. "
    "Clear it, and draw again."
)


def _read(d: Any, what: str) -> tuple[dict[str, Any], str]:
    """The gateway's answer *d*, or the error text."""
    if isinstance(d, dict) and d.get("ok") is True:
        d.pop("ok")
        return d, ""
    if not isinstance(d, dict) or d.get("transport_error"):
        return {}, _UNKNOWN
    return {}, f"Error: {what}: {d.get('error') or 'the gateway refused it'}"


def screen_draw(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(_UNVERIFIED.format(what="nothing was drawn"))
    if err:
        return err
    d = mcp_core._post(DRAW_ROUTE, args, session_key=sk, timeout=30)
    answer, error = _read(d, "nothing was drawn")
    return error or json.dumps(answer, ensure_ascii=False)


def screen_clear(name: str, args: dict[str, Any]) -> str:
    what = "the screen was not cleared"
    sk, err = mcp_core.require_strict_session_key(_UNVERIFIED.format(what=what))
    if err:
        return err
    if "ids" in args:
        d = mcp_core._post(CLEAR_ITEMS_ROUTE, args, session_key=sk, timeout=30)
    else:
        d = mcp_core._post(CLEAR_ROUTE, {}, session_key=sk, timeout=30)
    answer, error = _read(d, what)
    if error:
        return error
    cleared = answer.get("cleared")
    if "ids" in args:
        return f"{cleared} of those items cleared; the rest of your drawing stays."
    return "Your drawing is off the screen." if cleared else "You had nothing on the screen."


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    DRAW_TOOL: screen_draw,
    CLEAR_TOOL: screen_clear,
}
