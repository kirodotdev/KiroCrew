"""One INFO line for each ``/api/ws`` socket's open and its close.

The dashboard shows "Gateway offline - reconnecting" when its ``/api/ws`` socket
closes. These lines are what a user's attached log says about that close: which
socket (``id``), who ended it (``side``), the close code and how long it was open.

``side`` is ``peer`` (the client sent a close frame), ``heartbeat`` (no PONG in
the window), ``server`` (the gateway dropped it: a tab that stopped reading or
would not take a send, or a revoked person's tab), ``shutdown`` (the gateway is
stopping), or ``exception <class>`` when an exception ended the socket's read or
its handler. A line carries the socket's id, its app name, the close code, its
age and the sockets still open: never the request's token, its query string or
an app secret.

A gateway restart reconnects every tab at once, so the open and close lines share
one budget of :data:`LINES_PER_MINUTE`; the next line past it is one summary line,
and the rest of that minute writes nothing.

The ``kiro_crew`` logger is the gateway log's one level gate, and ``agent.log_level``
leaves it at WARNING by default, which drops every INFO line. The user these lines
are for runs at that default, so they are written while the gate is at WARNING or
below; an operator who sets it above WARNING silences them with the rest.
"""

from __future__ import annotations

import logging
import time

from aiohttp import WSCloseCode, web

logger = logging.getLogger(__name__)

#: The socket's key for the side that ended it, written where the gateway ends one.
CLOSE_SIDE_KEY = "_close_side"

#: Open and close lines written in one minute before the rest of it is dropped.
LINES_PER_MINUTE = 20

_OPENED_AT_KEY = "_opened_at"
_SENT_CODE_KEY = "_close_code_sent"

_WINDOW_S = 60.0
_window_start = float("-inf")
_window_lines = 0


def _log(msg: str, *args: object) -> None:
    global _window_start, _window_lines
    now = time.monotonic()
    if now - _window_start >= _WINDOW_S:
        _window_start, _window_lines = now, 0
    _window_lines += 1
    if _window_lines <= LINES_PER_MINUTE:
        _write(msg, *args)
    elif _window_lines == LINES_PER_MINUTE + 1:
        _write(
            "ws: over %d /api/ws open and close lines this minute; the rest are not logged",
            LINES_PER_MINUTE,
        )


def _write(msg: str, *args: object) -> None:
    """Write one INFO line while the level gate is at WARNING or below."""
    if logger.isEnabledFor(logging.WARNING) and logger.manager.disable < logging.INFO:
        # ``Logger.info`` would drop it at the default gate; ``handle`` skips only
        # that level test, so the logger's filters and handlers still apply.
        logger.handle(logger.makeRecord(logger.name, logging.INFO, __file__, 0, msg, args, None))


def _client(ws: web.WebSocketResponse) -> str:
    return ws.get("_app") or "dashboard"


async def close_from_server(ws: web.WebSocketResponse, code: int, message: bytes) -> None:
    """Close *ws* from the gateway's side; its close line names ``server`` and *code*.

    aiohttp records 1000 for a close sent while the handler waits in ``receive()``,
    whatever code went out, so the line takes the code from here.
    """
    ws[CLOSE_SIDE_KEY] = "server"
    ws[_SENT_CODE_KEY] = code
    await ws.close(code=code, message=message)


def note_exception(ws: web.WebSocketResponse, exc: BaseException) -> None:
    """Record that *exc* ended *ws*, unless the side that ended it is already known."""
    if ws.get(CLOSE_SIDE_KEY) is None:
        ws[CLOSE_SIDE_KEY] = f"exception {type(exc).__name__}"


def log_open(ws: web.WebSocketResponse, sockets: int) -> None:
    """Log that *ws* is registered; *sockets* is how many are open with it."""
    ws[_OPENED_AT_KEY] = time.monotonic()
    _log("ws: /api/ws open id=%x client=%s sockets=%d", id(ws), _client(ws), sockets)


def log_close(ws: web.WebSocketResponse, sockets: int, *, shutting_down: bool) -> None:
    """Log that *ws* closed; *sockets* are still open."""
    # Runs in the handler's ``finally``: a line that cannot be built must not
    # replace the exception the handler is ending with.
    try:
        side = "shutdown" if shutting_down else ws.get(CLOSE_SIDE_KEY)
        if side is None:
            exc = ws.exception()
            side = "peer" if exc is None else f"exception {type(exc).__name__}"
        code = ws.get(_SENT_CODE_KEY, ws.close_code)
        _log(
            "ws: /api/ws close id=%x client=%s code=%s side=%s age=%.1fs sockets=%d",
            id(ws),
            _client(ws),
            # A socket the gateway aborted exchanged no close frame, so aiohttp
            # holds no code; RFC 6455 names that 1006, as the browser reports it.
            int(WSCloseCode.ABNORMAL_CLOSURE) if code is None else code,
            side,
            time.monotonic() - ws[_OPENED_AT_KEY],
            sockets,
        )
    except Exception:
        logger.debug("ws: close line for /api/ws not written", exc_info=True)
