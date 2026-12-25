"""Whether a display or bus another process names may be used: never one the sandbox started.

**Who runs the backend.** Every computer-use call an agent makes runs in the gateway
process. The MCP server the agent talks to only forwards the call to the gateway
(``mcp_computer``), whose handler runs ``tools.dispatch_tool`` on computer use's own
dispatch threads (``dashboard.handlers.computer_use``, ``dispatch_pool``). The
``kirocrew computer`` command runs the same dispatch in its own process
(``computer_use.cli``).

**What is ours.** The user namespace of the process running the backend. The agent's
sandbox is a user namespace that the sandbox launcher creates below the gateway's,
mapping the one uid (``sandbox_launcher_program``), so a process the agent starts
there runs as the gateway's uid in a namespace nested under the gateway's. The
command, run by the agent inside its sandbox, takes the sandbox's namespace as its
own; a server it adopts there is one the agent could already reach.

**The rule.** A server is reached over a unix socket, and the kernel recorded the
credentials of the process that listened on it (``SO_PEERCRED``):

- a listener of another uid is used: the sandbox maps no other uid, and the
  connection's own checks (``x11_wire``, ``dbus_client``) decide which other uids are
  kept;
- a listener of this uid is used when its user namespace is ours or lies outside ours
  (an ancestor, or another branch), and refused when it is nested below ours;
- a listener whose namespace cannot be placed, one that has ended, and one that cannot
  be told from another process now holding its pid number are refused. The pid
  number outlives the listener, so the listener is read through the socket itself
  (``unix_listener.namespace_relation``), never by the number alone.

The kernel opens another process's namespace only for a caller allowed to ptrace it.
An unprivileged process is allowed for a dumpable process of its uid in its own
namespace that holds no capability it lacks, and for any process of its uid whose
memory belongs to a namespace its uid made below its own, so a process the sandbox
runs, whose exec there put its memory in the sandbox's namespace, is read and placed
by its parents. Where the kernel refuses the open, the listener's uid map places it
(``platform_compat.user_namespace_relation``): one that reads as ours is a listener in
ours that is not dumpable or holds capabilities this process lacks, such as a
compositor installed with ``cap_sys_nice``, and one of every uid is the initial
namespace as a backend inside a rootless container that shares the host's desktop
(toolbox, distrobox) sees the host's servers. Both are used; every other map is
refused, since a refusal alone does not say the namespace is not below ours. Two
shapes read wrongly, as one in ours: where a backend's own namespace maps one uid to
itself, as the sandbox maps it, a listener below it that maps the uid the same way;
and a listener in a namespace below ours whose map a writer holding ``CAP_SETUID``
over ours copied from ours, a writer that could as well start a server of this uid in
ours. On a kernel without ``SO_PEERPIDFD`` a listener the kernel will not open cannot
show it holds the socket (``unix_listener``), so there one placed by its map is
refused unless a child of it in our namespace that the kernel does open holds the
socket, as the X server a compositor hands its Xwayland socket to with ``-listenfd``
does.

A refusal is a reason phrase the caller logs or puts in its error, and the caller
skips that display or bus as it skips one that does not answer. Nothing is sent to a
refused server: the check runs on the connected socket before its first byte, in
``x11_wire.connect_socket`` for an X server's abstract name, in ``dbus_client.connect``
for a bus, and here for a probe. Off Linux nothing is checked and every function here
answers ``""``: no other platform has these namespaces.
"""

from __future__ import annotations

import os
import socket
import time
from collections.abc import Callable

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.computer_use import unix_listener
from kiro_crew.computer_use import x11_wire as xw

#: Bytes of one ``/proc/<pid>/comm`` read: the kernel's 15-character name and a newline.
MAX_COMM_BYTES = 64

#: Why a server was not used, as a caller's debug line says it.
REFUSED_SANDBOXED = "it was started inside the agent's sandbox"
REFUSED_UNKNOWN = "where it was started could not be read"
REFUSED_UNREACHABLE = "it did not accept a connection"

#: The places of a listener of this uid that let it be used: ours, outside ours, and
#: unopened with a uid map as ours. Each is named, so a new place is refused until
#: it is added here.
_USED = frozenset(
    {
        platform_compat.UserNamespaceRelation.SAME,
        platform_compat.UserNamespaceRelation.OUTSIDE,
        platform_compat.UserNamespaceRelation.SAME_MAP,
    }
)


def _applies() -> bool:
    """Whether this platform has the user namespaces the rule reads."""
    return platform_compat.IS_LINUX


def socket_refusal(sock: socket.socket, *, uid: int | None) -> str:
    """Why the listener at the other end of the connected unix socket *sock* must not
    be used, or ``""``.

    *uid* is the uid the backend runs as, this process's when ``None``. A socket the
    kernel gives no credentials for is refused.
    """
    if not _applies():
        return ""
    if uid is None:
        uid = platform_compat.effective_uid()
    credentials = platform_compat.unix_socket_peer_credentials(sock)
    if credentials is None or uid is None:
        return REFUSED_UNKNOWN
    pid, peer_uid = credentials
    if peer_uid != uid:
        return ""
    relation = unix_listener.namespace_relation(sock, pid)
    if relation is platform_compat.UserNamespaceRelation.DESCENDANT:
        return REFUSED_SANDBOXED
    if relation in _USED:
        return ""
    return REFUSED_UNKNOWN


def x_display_refusal(
    number: int,
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    socket_dir: str = xw.X11_UNIX_DIR,
) -> str:
    """Why the X server of local display ``:number`` must not be used, or ``""``.

    Its socket is reached as the session reaches it (``x11_wire.connect_socket``, which
    judges an abstract listener itself and passes over a refused one to the path) and
    closed before a byte is sent; the socket it reached, the path's too, is judged
    here. A display that accepts no connection by *deadline* is refused too: a
    server that could not be checked is not used.
    """
    if not _applies():
        return ""
    try:
        sock = xw.connect_socket(
            xw.parse_display(f":{number}"), deadline=deadline, clock=clock, socket_dir=socket_dir
        )
    except xw.X11RefusedSocket as exc:
        return exc.reason
    except xw.X11Error:
        return REFUSED_UNREACHABLE
    with sock:
        return socket_refusal(sock, uid=uid)


def wayland_display_refusal(
    path: str,
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Why the Wayland compositor listening at socket *path* must not be used, or ``""``.

    The socket is connected and closed before a byte is sent. A socket that accepts
    no connection by *deadline* is refused, as :func:`x_display_refusal` refuses one.
    """
    if not _applies():
        return ""
    sock = _connected(path, deadline=deadline, clock=clock)
    if sock is None:
        return REFUSED_UNREACHABLE
    with sock:
        return socket_refusal(sock, uid=uid)


def wayland_compositor(
    path: str, *, deadline: float, clock: Callable[[], float] = time.monotonic
) -> str:
    """The program name of the compositor listening at Wayland socket *path*, or ``""``.

    It is the kernel's name for the listener (``/proc/<pid>/comm``: the base name of
    the file it runs, cut at 15 characters), which the kernel shows for a compositor
    whose executable link it hides, read inside the pin that places the listener
    through the socket itself (``unix_listener.namespace_relation``), so never by the
    pid number alone. ``""`` when nothing accepts a connection by *deadline*, when
    the listener's place is not one this module uses, and when the name cannot be
    read in that pin. The socket is closed before a byte is sent.
    """
    if not _applies():
        return ""
    sock = _connected(path, deadline=deadline, clock=clock)
    if sock is None:
        return ""
    name = ""

    def read(pid: int) -> bool:
        # Asked once the listener is proven: the name never decides its place.
        nonlocal name
        name = _program_name(pid)
        return True

    with sock:
        credentials = platform_compat.unix_socket_peer_credentials(sock)
        if credentials is None:
            return ""
        relation = unix_listener.namespace_relation(sock, credentials[0], inside=read)
    return name if relation in _USED else ""


def _connected(path: str, *, deadline: float, clock: Callable[[], float]) -> socket.socket | None:
    """A socket connected to the absolute *path* by *deadline*, or ``None``, which a
    platform with no local sockets always gives. The caller closes it."""
    family = getattr(socket, "AF_UNIX", None)
    remaining = deadline - clock()
    if family is None or remaining <= 0 or not os.path.isabs(path):
        return None
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(remaining)
        sock.connect(path)
    except OSError:
        sock.close()
        return None
    return sock


def _program_name(pid: int) -> str:
    """The kernel's name for process *pid*, or ``""`` when it cannot be read."""
    try:
        with open(f"/proc/{pid}/comm", "rb") as handle:
            raw = bounded_read(handle, MAX_COMM_BYTES)
    except OSError:
        return ""
    return raw.rstrip(b"\n").decode("utf-8", "backslashreplace")


__all__ = [
    "MAX_COMM_BYTES",
    "REFUSED_SANDBOXED",
    "REFUSED_UNKNOWN",
    "REFUSED_UNREACHABLE",
    "socket_refusal",
    "wayland_compositor",
    "wayland_display_refusal",
    "x_display_refusal",
]
