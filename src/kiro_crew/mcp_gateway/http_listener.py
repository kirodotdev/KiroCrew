"""The loopback MCP front's listening socket, held by the gateway for its whole life.

A KAS session is handed ``http://127.0.0.1:<port>/mcp/<server>`` and a token once.
Were the port ever free (gatewayd exiting, or restarting), another OS user of the
machine could bind it, read the token from the engine's next request and answer the
engine's MCP calls itself. So the token is only ever honoured on a listener that has
been ours without a gap since it was minted: the gateway binds the socket here, hands
it to every gatewayd it spawns (``pass_fds``, its number on ``--http-listen-fd``),
and keeps its own copy open, so the port stays bound while no daemon runs. A gatewayd
handed no socket runs no front at all, and its sessions keep their stubs.

The socket carries neither ``SO_REUSEADDR`` nor ``SO_REUSEPORT``, so while it is open
no other socket can bind ``127.0.0.1:<port>``: on Linux a bind to an address and port
a listening socket holds fails with ``EADDRINUSE`` whatever the newcomer sets, and
``SO_REUSEPORT`` sharing needs both sockets to set it under the same user; on macOS
binding the same address and port needs ``SO_REUSEPORT`` on both. While no daemon
accepts, the kernel completes up to ``listen()``'s backlog of handshakes on it and
holds them; past that, new connection attempts wait in the client's SYN retries. The
new daemon accepts what was held.

Linux and macOS only (:data:`SUPPORTED`): Windows has no descriptor passing to a child
here, so there the front is not used and every server keeps its stub, as on main.
"""

from __future__ import annotations

import errno
import socket
from typing import Optional

from kiro_crew.platform_compat_native import IS_LINUX, IS_MACOS

#: The platforms whose sessions may be served over the front. Positive: a platform
#: not named here keeps its stubs.
SUPPORTED: bool = IS_LINUX or IS_MACOS
#: The argv flag that names the handed socket's descriptor in gatewayd.
FD_FLAG = "--http-listen-fd"
LOOPBACK = "127.0.0.1"
#: Handshakes the kernel holds while no daemon accepts (capped by somaxconn).
_BACKLOG = 4096


class _Held:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.port = int(sock.getsockname()[1])
        #: The gatewayd pid this gateway spawned serving this socket, 0 before one.
        self.daemon_pid = 0


#: gatewayd socket path -> the listener this gateway holds for it.
_HELD: dict[str, _Held] = {}


def bind_listener() -> socket.socket:
    """A fresh ``127.0.0.1`` listening socket on a kernel-chosen port, no reuse options."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((LOOPBACK, 0))
        sock.listen(_BACKLOG)
    except OSError:
        sock.close()
        raise
    return sock


def spawn_args(socket_path: str) -> tuple[list[str], tuple[int, ...]]:
    """``(argv to add, fds to pass)`` for spawning gatewayd on *socket_path*.

    Binds the listener the first time; empty on a platform not :data:`SUPPORTED`,
    with the Runtime Fabric off (no front, main's command line), or when the bind
    fails (that daemon then runs no front).
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not SUPPORTED or not runtime_fabric_on():
        return [], ()
    held = _HELD.get(socket_path)
    if held is None:
        try:
            held = _HELD[socket_path] = _Held(bind_listener())
        except OSError:
            return [], ()
    fd = held.sock.fileno()
    return [FD_FLAG, str(fd)], (fd,)


def note_spawned(socket_path: str, daemon_pid: int) -> None:
    """Record that *daemon_pid* was spawned serving this gateway's socket."""
    held = _HELD.get(socket_path)
    if held is not None:
        held.daemon_pid = int(daemon_pid)


def held_port(socket_path: str) -> int:
    """The port of the listener held for *socket_path*, or 0 when none is held."""
    held = _HELD.get(socket_path)
    return held.port if held is not None else 0


def serving_daemon(socket_path: str) -> int:
    """The pid of the gatewayd spawned with the held socket, or 0."""
    held = _HELD.get(socket_path)
    return held.daemon_pid if held is not None else 0


def adopt_handed(fd: int) -> Optional[socket.socket]:
    """The listening socket gatewayd was handed as *fd*, or ``None`` when it is not one.

    Only a TCP socket listening on ``127.0.0.1`` is taken (bound there, where the kernel
    cannot say whether it listens: macOS). A socket that fails the checks is closed; an fd
    that is not a socket is refused and left as it is. Either way no front runs.
    """
    if fd < 0:
        return None
    try:
        sock = socket.socket(fileno=fd)
    except OSError:
        return None
    try:
        try:
            listening = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        except OSError as exc:
            # macOS refuses the option. The fence is the three checks below; the front's
            # start listens on the socket, and nothing is accepted here.
            if exc.errno != errno.ENOPROTOOPT:
                raise
            listening = 1
        ok = (
            sock.family == socket.AF_INET
            and sock.type == socket.SOCK_STREAM
            and sock.getsockname()[0] == LOOPBACK
            and bool(listening)
        )
    except OSError:
        ok = False
    if not ok:
        sock.close()
        return None
    # ``pass_fds`` made it inheritable in this process; no child of gatewayd (a
    # backend is third-party code) may get a listener it could accept on.
    sock.set_inheritable(False)
    return sock
