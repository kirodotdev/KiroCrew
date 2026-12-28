"""The gateway's hand-out listener: one owner-only Unix socket, one route.

A listener of its own, not a route of the dashboard API: its caller is a
``credential_process`` the session's shell starts, which holds no gateway secret
and must not be given one. It serves a request that carries a live hand-out
bearer and nothing else (``handout.hand_out``). The socket sits under the
gateway's runtime directory, which no sandbox tier masks, with mode ``0600``; a
peer that is not this user is refused before a byte is read.

One line of JSON in, one line of JSON out, then the connection closes. POSIX
only: no masked child exists on Windows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAX_REQUEST_BYTES = 4096
_READ_TIMEOUT_SECS = 5.0

_server: asyncio.AbstractServer | None = None
_path = ""
#: The gateway's dashboard state, which says what a sub-agent or a step follows.
_dashboard: Any = None


def socket_path(port: int) -> Path:
    """Where the listener of the gateway bound on *port* listens."""
    from kiro_crew.mcp_gateway.rewriter_overlay import runtime_dir

    return runtime_dir() / f"aws-handout-{int(port)}.sock"


def current_socket_path() -> str:
    """The socket this gateway listens on, or ``""`` when it does not listen."""
    return _path if _server is not None else ""


def _answer(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    from kiro_crew.aws_vend import handout
    from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self, get_peer_pid

    try:
        if check_peer_is_self(writer) is not PeerCredResult.MATCH:
            writer.write(_answer({"ok": False, "error": "refused"}))
            return
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=_READ_TIMEOUT_SECS)
            request = json.loads(line)
        except (
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            ValueError,
        ):
            request = None
        if not isinstance(request, dict):
            writer.write(_answer({"ok": False, "error": "bad request"}))
            return
        # The peer's pid is the kernel's, read off the connection; the request
        # cannot state it.
        answer = await handout.hand_out(
            request.get("bearer"),
            request.get("profile") or "",
            get_peer_pid(writer),
            dashboard=_dashboard,
        )
        writer.write(_answer(answer))
        del answer
    except Exception as exc:  # noqa: BLE001 -- one connection never takes the listener down
        # The type only: an exception text here could carry what a provider printed.
        logger.warning("aws hand-out: request failed (%s)", type(exc).__name__)
        try:
            writer.write(_answer({"ok": False, "error": "the gateway could not answer"}))
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        writer.close()


def _prepare(path: Path) -> None:
    from kiro_crew import platform_compat

    platform_compat.make_owner_only_dir(path.parent)
    if path.is_socket() or path.is_symlink():
        path.unlink()


async def start(port: int, dashboard: Any = None) -> Path | None:
    """Bind the listener for the gateway bound on *port*, whose dashboard state is
    *dashboard*. ``None`` when it cannot.

    Without it no spawn is wired for a hand-out, so a session keeps today's
    behaviour; the gateway starts either way.
    """
    global _server, _path, _dashboard
    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway.socketsec import chmod_socket_0600

    if platform_compat.IS_WINDOWS or not port or _server is not None:
        return None
    try:
        path = socket_path(port)
        await asyncio.to_thread(_prepare, path)
        # Before the bind, for :func:`stop`: the gateway's start can be cut in either
        # wait below.
        _path = str(path)
        # The owner-only parent directory is the access boundary from the first
        # instant; the mode change right after the bind is defence in depth.
        server = await asyncio.start_unix_server(_serve, path=str(path), limit=_MAX_REQUEST_BYTES)
        _server, _dashboard = server, dashboard
        await asyncio.to_thread(chmod_socket_0600, path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("aws hand-out listener unavailable (%s)", exc)
        await stop()
        return None
    logger.info("aws hand-out listener on %s", path)
    return path


async def stop() -> None:
    """Close the listener, remove its socket and forget every confirm."""
    global _server, _path, _dashboard
    from kiro_crew.aws_vend import state

    server, path = _server, _path
    _server, _path, _dashboard = None, "", None
    state.reset()
    if server is not None:
        server.close()
        try:
            await server.wait_closed()
        except Exception:  # noqa: BLE001 -- shutdown must not fail on this
            logger.debug("aws hand-out listener close failed", exc_info=True)
    try:
        if path and Path(path).is_socket():
            os.unlink(path)
    except OSError:
        pass
