"""The gateway legs of the desktop agent's drawing tools, on macOS.

Two MCP-only machine routes (``_STRICT_INTERNAL_API_PATHS``), bound through
``mcp_routes._deferred``:

* ``POST /api/desktop-agent-screen/draw``: the arguments of ``screen_draw``;
* ``POST /api/desktop-agent-screen/clear``: ``{}``.

The caller is checked as for the session tools (``desktop_agent_sessions_routes``): the
internal authority, a session key the transport attests, and that key a desktop agent
chat's own; anyone else gets 403, off macOS 404, and 409 while the Ask Kiro Crew feature
preview is off. A session a Slack shared user drives is refused by path
(``dashboard/shared_turn.py``).

A draw also waits for the person: while they paused or stopped the run, or once it has
ended, it draws nothing, on the latch ``open_in_app`` waits on. A clear always works. What
may be drawn, and what takes it down, is :mod:`kiro_crew.computer_use.desktop_agent.drawing`.
A whole call that draws nothing answers 409 ``not_drawn`` with the reason. The audit names
the call and its outcome, never a text that was drawn.
"""

from __future__ import annotations

from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.desktop_agent_sessions import DASHBOARD_PREFIX
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as sessions_routes
from kiro_crew.dashboard.handlers._shared import read_bounded_json

ROUTE_PREFIX: Final = "/api/desktop-agent-screen"
DRAW_PATH: Final = f"{ROUTE_PREFIX}/draw"
CLEAR_PATH: Final = f"{ROUTE_PREFIX}/clear"
OP_DRAW: Final = "desktop_agent.screen_draw"
OP_CLEAR: Final = "desktop_agent.screen_clear"
#: 24 items of 200 points each, written out in full, and their texts.
MAX_BODY_BYTES: Final = 256 * 1024


async def api_desktop_agent_screen_draw(request: web.Request) -> web.Response:
    """POST .../draw: ``{"ok", "drawn", "on_screen", "seconds", "display", ...}``."""
    from kiro_crew.computer_use.desktop_agent import drawing, open_refusal

    # Before the first wait, so an action, a clear or a Stop that comes while this one reads
    # ends it, and a run resumed meanwhile is not taken for its own.
    call = drawing.shared().begin()
    slot, refused = await sessions_routes._desktop_caller(request, OP_DRAW, resources=ROUTE_PREFIX)
    if refused is not None:
        return refused
    body, error = await read_bounded_json(request, max_bytes=MAX_BODY_BYTES)
    if error is not None:
        return error
    assert body is not None  # read_bounded_json answers an error for anything else
    try:
        asked = drawing.read_request(body)
    except drawing.DrawRefused as exc:
        return sessions_routes._refuse("invalid_drawing", 400, str(exc))
    state, caller = request.app["state"], str(slot.key)
    session_key = f"{DASHBOARD_PREFIX}{caller}"
    try:
        answer = await drawing.shared().draw(
            asked,
            session_key=session_key,
            call=call,
            allowed=lambda: _may_draw(state, slot),
            refusal=lambda: open_refusal(session_key, call.run),
            near_pid=_near_pid(request),
        )
    except drawing.DrawRefused as exc:
        _audit(caller, OP_DRAW, "denied", "not_drawn")
        return sessions_routes._refuse("not_drawn", 409, str(exc))
    drew = answer["drawn"] > 0
    _audit(caller, OP_DRAW, "allowed" if drew else "denied", "" if drew else "not_drawn")
    return web.json_response({"ok": True, **answer})


async def api_desktop_agent_screen_clear(request: web.Request) -> web.Response:
    """POST .../clear: ``{"ok", "cleared"}``, how many items were on the screen;
    409 ``not_cleared`` when they may still be there."""
    from kiro_crew.computer_use.desktop_agent import drawing

    slot, refused = await sessions_routes._desktop_caller(request, OP_CLEAR, resources=ROUTE_PREFIX)
    if refused is not None:
        return refused
    drawn = drawing.made()
    try:
        cleared = await drawn.clear(f"{DASHBOARD_PREFIX}{slot.key}") if drawn is not None else 0
    except drawing.DrawRefused as exc:
        _audit(str(slot.key), OP_CLEAR, "denied", "not_cleared")
        return sessions_routes._refuse("not_cleared", 409, str(exc))
    _audit(str(slot.key), OP_CLEAR, "allowed")
    return web.json_response({"ok": True, "cleared": cleared})


def _audit(caller: str, operation: str, outcome: str, error: str = "") -> None:
    sessions_routes._audit(caller, operation, outcome, error, resources=ROUTE_PREFIX)


def _may_draw(state: Any, slot: Any) -> bool:
    """BLOCKING. Whether *slot*'s drawing may be on the screen: Computer Use and the feature
    preview are on, and the chat is still open and runs on this computer. A switch that cannot
    be read is off."""
    from kiro_crew.computer_use import enable_state
    from kiro_crew.session_environment import remote_workspace_for

    if remote_workspace_for(f"{DASHBOARD_PREFIX}{slot.key}") is not None:
        return False
    try:
        on = enable_state.is_enabled(enable_state.load_state())
    except Exception:
        return False
    return on and panel.preview_on() and state.get_slot(slot.key) is slot


def _near_pid(request: web.Request) -> int:
    """The app the person asks about: the one the run last acted on, else the front one."""
    agent = panel.desktop_agent_for(request.app)
    if agent is None:
        return 0
    return agent.hold.snapshot().target_pid or (agent.front.pid if agent.front else 0)


__all__ = [
    "CLEAR_PATH",
    "DRAW_PATH",
    "api_desktop_agent_screen_clear",
    "api_desktop_agent_screen_draw",
]
