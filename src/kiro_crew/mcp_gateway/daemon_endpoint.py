"""The manager's view of the gateway daemon's endpoint: can it be bound, is it stale, is it up."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Optional

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import agent_socket, transport

# Polling interval while waiting for the socket.
_SOCKET_POLL_INTERVAL_SECS = 0.1


class SocketPathRefused(OSError):
    """Raised at the spawn point when gatewayd could not bind the socket path."""


def socket_path_refusal(socket_path: Path) -> Optional[str]:
    """Why gatewayd cannot bind *socket_path*, or ``None`` when it fits.

    On POSIX the daemon binds an AF_UNIX socket at exactly the ``--socket`` string the
    manager hands it, and ``sockaddr_un.sun_path`` holds that string plus its
    terminating NUL in ``agent_socket._SUN_PATH_MAX`` bytes (108 on Linux, 104 on macOS
    and the BSDs). For a longer path the daemon's bind raises ``AF_UNIX path too long``
    after the spawn, where the manager sees only an endpoint that never appears. So the
    path is measured in bytes and as given: ``bind`` is handed that string, never a
    resolved one. Windows binds a named pipe derived from the path, so nothing is
    measured there. A path the filesystem encoding cannot encode is not refused here:
    the spawn meets it as it would without this check.

    The socket is not moved somewhere shorter: it stays under the data home, inside the
    masks the sandbox puts on it, as the browser harness's socket does. The limit is read
    at call time, so a test can pin either platform's.
    """
    if platform_compat.IS_WINDOWS:
        return None
    try:
        length = len(os.fsencode(str(socket_path)))
    except UnicodeEncodeError:
        return None
    sun_path = agent_socket._SUN_PATH_MAX
    if length < sun_path:
        return None
    return (
        f"the gateway's socket path is too long to bind ({length} bytes, limit "
        f"{sun_path - 1}): {socket_path}. Starting without a shared broker; stubbed "
        "servers use per-session exec. Move the data home, or set mcp_gateway.socket_path, "
        "to a shorter path"
    )


async def _clear_stale_socket(socket_path: Path) -> None:
    """Remove an endpoint left behind by a prior crash.

    Delegates to :func:`transport.remove_stale`, which verifies the
    endpoint is not live before removing it (a live one means another
    daemon is bound; leaving it in place lets the bind fail with
    EADDRINUSE, which is the correct user-visible error) and offloads the
    blocking probe so the event loop is never stalled. A no-op on Windows,
    where a named pipe leaves nothing behind to clean up.
    """
    await transport.remove_stale(socket_path)


async def _wait_for_socket(path: Path, timeout: float) -> bool:
    """Poll until the endpoint is reachable, or the deadline passes.

    Reachability rather than a directory entry: a Windows named pipe has no
    filesystem presence, so ``transport.endpoint_exists`` probes it. The
    Windows probe blocks briefly, so it runs off the loop.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await asyncio.to_thread(transport.endpoint_exists, path):
            return True
        await asyncio.sleep(_SOCKET_POLL_INTERVAL_SECS)
    return await asyncio.to_thread(transport.endpoint_exists, path)
