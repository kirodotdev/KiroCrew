"""``GET /api/computer-use/desktop-agent/settings-window``: System Settings' frame, on macOS.

The macOS app's permission guide sits under System Settings' window while the person
turns a Privacy & Security switch on, and follows it. While the guide shows, the app
polls this route; it answers ``{"frame": {"x", "y", "width", "height"}}`` for System
Settings' largest on-screen layer-0 window, in top-left screen points, or
``{"frame": null}`` when there is none. A window list that could not be read answers
503 ``frame_unreadable``, never a null frame: the guide closes on a null frame, and a
read that failed says nothing about System Settings.

The read (:mod:`kiro_crew.computer_use.settings_window_macos`) takes window bounds,
layers and owner pids only: never a window name, the accessibility tree or pixels, and
it sends no input. It fails closed: the route has the desktop agent's gate (the machine
owner's own dashboard session, 404 off macOS) and answers a null frame unless the
Computer Use keystone is on. Its ``RouteAccess`` is ``desktop_agent.settings_window``,
tier ``unstable``. A Shared Crew teammate is refused by the desktop agent's path prefix
in ``shared_crew.teammate_access``.
"""

from __future__ import annotations

import logging

from aiohttp import web

from kiro_crew.dashboard.handlers.computer_use_desktop_agent import _error, _gate

logger = logging.getLogger(__name__)

OP_SETTINGS_WINDOW = "desktop_agent.settings_window"

#: The refusal code for a window list that could not be read.
FRAME_UNREADABLE = "frame_unreadable"

#: :func:`settings_window_answer`'s answer when the list could not be read.
_UNREAD: "tuple[bool, dict[str, int] | None]" = (False, None)


async def api_desktop_agent_settings_window(request: web.Request) -> web.Response:
    """GET .../settings-window: System Settings' window frame, a null frame, or 503.

    Not audited when it answers: it is polled four times a second and moves nothing,
    and a refusal is audited by the gate.
    """
    agent, refused = await _gate(request, OP_SETTINGS_WINDOW)
    if refused is not None or agent is None:
        return refused if refused is not None else _error("not_found", 404)
    from kiro_crew.computer_use.dispatch_pool import run_dispatch

    # The gateway stopping before the read ran is no read either.
    answered, frame = await run_dispatch(settings_window_answer, lambda: _UNREAD)
    if not answered:
        return _error(FRAME_UNREADABLE, 503)
    return web.json_response({"frame": frame})


def settings_window_answer() -> "tuple[bool, dict[str, int] | None]":
    """BLOCKING. ``(answered, frame)`` for the route. Never raises.

    ``(True, None)`` while the keystone is off or unreadable, and when the list holds
    no System Settings window; ``(True, frame)`` when it holds one; ``(False, None)``
    when the window list could not be read.
    """
    try:
        from kiro_crew.computer_use import enable_state

        on = enable_state.is_enabled(enable_state.load_state())
    except Exception:
        logger.debug("Computer Use keystone unreadable", exc_info=True)
        on = False
    if not on:
        return True, None
    try:
        from kiro_crew.computer_use import settings_window_macos

        frame = settings_window_macos.settings_window_frame()
    except Exception:
        logger.debug("System Settings window read failed", exc_info=True)
        return _UNREAD
    return True, None if frame is None else frame.as_payload()
