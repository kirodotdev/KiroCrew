"""Shared set-up for the loopback MCP front's tests: a held listener and a front on it.

The gateway holds the listening socket (``http_listener``) and hands gatewayd a copy;
here the test process plays both, with a ``dup`` standing for the handed copy.
"""

from __future__ import annotations

import asyncio
import os
import socket
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pytest

from kiro_crew.mcp_gateway import http_front, http_listener, http_rule

#: A second front on one held listener is a gatewayd restart on the socket the gateway
#: handed it. Only Linux and macOS hand one (``http_listener.spawn_args``); elsewhere no
#: front ever starts, and a ``dup`` of a listener a stopped front served is no socket.
needs_listener_handoff = pytest.mark.skipif(
    not http_listener.SUPPORTED,
    reason="the listener handoff is Linux/macOS only (http_listener.spawn_args hands none)",
)


def hold(socket_path: str, daemon_pid: int = 0) -> socket.socket:
    """Bind and hold the gateway's listener for *socket_path*, as ``spawn_args`` does."""
    sock = http_listener.bind_listener()
    held = http_listener._Held(sock)
    held.daemon_pid = daemon_pid or os.getpid()
    http_listener._HELD[socket_path] = held
    return sock


async def start_front(
    serve: Any,
    socket_path: str = "/sock",
    backend_up: Optional[Callable[[dict[str, Any]], bool]] = None,
    *,
    regrant_pending: bool = False,
) -> int:
    """Start the front on a copy of the listener held for *socket_path* (held now if none).

    The gateway ends a started front's re-grant window once it has granted its live
    sessions again; here that is at once, unless *regrant_pending* keeps it open.
    """
    held = http_listener._HELD.get(socket_path)
    sock = held.sock if held is not None else hold(socket_path)
    port = await http_front.start(serve, sock.dup(), backend_up)
    if not regrant_pending:
        http_front._STATE["regrant_done"] = True
    return port


def script_stands_for_crew(patch: pytest.MonkeyPatch) -> None:
    """Let a test's own script under a Crew name pass as Kiro Crew's server.

    gatewayd judges a server on the front by its launch (``http_front_probes._own_servers``,
    ``test_mcp_http_front_attested.py``), and a script fails that.
    """

    async def by_name(built: dict[str, Any]) -> frozenset[str]:
        return frozenset(built) & http_rule.CREW_NAMES

    patch.setattr(http_front, "_own_servers", by_name)


def release() -> None:
    """Close every held listener."""
    for held in http_listener._HELD.values():
        held.sock.close()
    http_listener._HELD.clear()


async def name_no_rule(stub_session_token: str, session_id: str = "kas-session") -> None:
    """Name "no organization sandbox rule in force" for a granted session, as a gateway does.

    The engine's governance frame says so before it answers ``session/new``, the start
    binds the session to its grant (``http_rule.bind``), and the gateway sends gatewayd
    the ``http_rule`` frame over the control socket; this waits until it lands.
    """
    runtime = SimpleNamespace()
    frame = {"sessionId": session_id, "isEnterprise": False}
    http_rule.note_frame(runtime, http_rule.GOVERNANCE, frame)
    http_rule.bind(runtime, session_id, stub_session_token)
    await asyncio.gather(*list(http_rule._SENDS))
