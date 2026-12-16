"""Whether the person's browser may be attached at the debugging port its profile names.

The supervisor reads the port from the profile's ``DevToolsActivePort``
(``supervisor._devtools_ws_url``). On Linux the program holding that port is placed
by its user namespace (``platform_compat.user_namespace_relation``, which
:mod:`kiro_crew.computer_use.desktop_peer` also uses, with rules of its own): a holder
in the gateway's own namespace or outside it is attached, and so is one in a namespace
below it that maps more than one uid (a rootless container such as toolbox or
distrobox), which no namespace below the agent's one-uid sandbox can be.
A holder inside the agent's sandbox, one whose place cannot be read and a port that
accepts no connection are not attached. Off Linux nothing is read.
"""

from __future__ import annotations

import socket
from urllib.parse import urlsplit

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read

#: Why a port was not attached, as the supervisor's log line says it.
REFUSED_SANDBOXED = "it was started inside the agent's sandbox"
REFUSED_UNKNOWN = "where it was started could not be read"
REFUSED_UNREACHABLE = "it did not accept a connection"

#: The places of a holder that let it be attached. Not ``SAME_MAP``: a holder the
#: kernel will not open after the proof read its socket has no place to show.
_ATTACHED = frozenset(
    {platform_compat.UserNamespaceRelation.SAME, platform_compat.UserNamespaceRelation.OUTSIDE}
)

#: Bytes of one ``/proc/<pid>/uid_map`` read; the kernel caps a map at 340 lines.
_UID_MAP_BYTES = 16384


def listener_refusal(url: str, timeout: float) -> str:
    """Why the program listening at loopback debugging *url* must not be attached, or ``""``.

    Blocking: call it from a worker thread. The connection it opens to the port is
    closed before a byte is sent.
    """
    if not platform_compat.IS_LINUX:
        return ""
    # Imported here: the peer resolver's module pulls in the CLI server's.
    from kiro_crew.cli_server_peer import _connected_tcp_peer_pid

    port = urlsplit(url).port
    if port is None:
        return REFUSED_UNREACHABLE
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout)
    except OSError:
        return REFUSED_UNREACHABLE
    wide = False

    def holds(pid: int) -> bool:
        # Asked inside the pin: the holder is read through the socket, never the number.
        nonlocal wide
        if _connected_tcp_peer_pid(sock) != pid:
            return False
        wide = _maps_more_than_one_uid(pid)
        return True

    with sock:
        try:
            pid = _connected_tcp_peer_pid(sock)
        except OSError:  # the holder reset the connection before it could be read
            return REFUSED_UNREACHABLE
        if pid is None:
            return REFUSED_UNKNOWN
        relation = platform_compat.user_namespace_relation(pid, proof=holds)
    if relation in _ATTACHED:
        return ""
    if relation is platform_compat.UserNamespaceRelation.DESCENDANT:
        return "" if wide else REFUSED_SANDBOXED
    return REFUSED_UNKNOWN


def _maps_more_than_one_uid(pid: int) -> bool:
    """Whether process *pid*'s user namespace maps more than one uid."""
    try:
        with open(f"/proc/{pid}/uid_map", "rb") as handle:
            rows = bounded_read(handle, _UID_MAP_BYTES).splitlines()
    except OSError:
        return False
    fields = [row.split() for row in rows]
    return sum(int(f[2]) for f in fields if len(f) == 3 and f[2].isdigit()) > 1


__all__ = ["REFUSED_SANDBOXED", "REFUSED_UNKNOWN", "REFUSED_UNREACHABLE", "listener_refusal"]
