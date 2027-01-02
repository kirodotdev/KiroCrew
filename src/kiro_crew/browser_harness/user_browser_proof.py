"""Whether the person's browser may be attached at the debugging port its profile names.

The supervisor reads the port from the profile's ``DevToolsActivePort``
(``supervisor._devtools_ws_url``). On Linux the program holding that port is placed
by its user namespace (``platform_compat.user_namespace_relation``, which
:mod:`kiro_crew.computer_use.desktop_peer` also uses, with rules of its own): a holder
in the gateway's own namespace or outside it is attached, and so is one in a namespace
below it that maps more than one uid (a rootless container such as toolbox or
distrobox), which no namespace below the agent's one-uid sandbox can be.
A holder inside the agent's sandbox, one whose place cannot be read and a port that
accepts no connection are not attached.

On macOS the code signature of the running holder decides (:data:`_SIGNED`, asked by
:mod:`.running_signature`): who signed it and as what, wherever it runs from and whatever it is
called. A browser that stays open over its own update is then still that browser.

On Windows the program file decides: the holder must run one of the files where discovery looks
for that browser (:func:`.discover.windows_programs`), by the kernel's record of what it runs. Any
of them will do, since one profile serves every copy of a browser.

On both, another program and one that cannot be read are not attached.
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.browser_harness import discover, running_signature

logger = logging.getLogger(__name__)

#: Why a port was not attached, as the supervisor's log line says it.
REFUSED_SANDBOXED = "it was started inside the agent's sandbox"
REFUSED_UNKNOWN = "where it was started could not be read"
REFUSED_UNREACHABLE = "it did not accept a connection"
REFUSED_UNREAD = "the program that holds it could not be read"
REFUSED_OTHER_PROGRAM = "another program holds it"

#: The places of a holder that let it be attached. Not ``SAME_MAP``: a holder the
#: kernel will not open after the proof read its socket has no place to show.
_ATTACHED = frozenset(
    {platform_compat.UserNamespaceRelation.SAME, platform_compat.UserNamespaceRelation.OUTSIDE}
)

#: Bytes of one ``/proc/<pid>/uid_map`` read; the kernel caps a map at 340 lines.
_UID_MAP_BYTES = 16384

#: What each browser is signed as on macOS: its name for the system, and its maker's team.
_SIGNED = {
    kind: f'anchor apple generic and identifier "{name}" and certificate leaf[subject.OU] = "{team}"'
    for kind, name, team in (
        ("user_chrome", "com.google.Chrome", "EQHXZ8M8AV"),
        ("edge", "com.microsoft.edgemac", "UBF8T346G9"),
    )
}

#: How long the port may take to accept the connection its holder is read through.
_CONNECT_SECS = 0.5
_LOOPBACK = "127.0.0.1"


def listener_refusal(url: str, kind: discover.BrowserKind) -> str:
    """Why the program listening at loopback debugging *url* must not be attached as the
    person's browser *kind*, or ``""``.

    Blocking: call it from a worker thread. The connection it opens to the port is
    closed before a byte is sent, so :func:`peer_check` asks again of the one that is used.
    """
    try:
        with socket.create_connection((_LOOPBACK, urlsplit(url).port or 0), _CONNECT_SECS) as sock:
            why = _holder_refusal(sock, kind)
    except OSError:
        why = REFUSED_UNREACHABLE
    _audit(kind, why, "port")
    return why


def not_attached(name: str, why: str, page: str) -> tuple[str, str]:
    """What the status line and the failed start say of browser *name* that is not attached:
    its port failed the check for the reason *why*, or there is none (``""``), in which case
    the person is sent to *page*, the browser's own remote-debugging page."""
    if why:
        detail = f"{name}'s debugging port is not used: {why}"
        return detail, f"{detail}. Quit {name}, open it again, then try again"
    return f"turn on {name}'s remote debugging", (
        f"{name} is not accepting debugging connections: open {page} "
        "and turn on 'Allow remote debugging', then try again"
    )


def peer_check(kind: discover.BrowserKind) -> Callable[[Any], str] | None:
    """What says why the program at the other end of a connected socket is not the person's
    browser *kind* (``""``: it is), for the relay to ask of its own connection before it sends
    a command. ``None`` for a browser that Kiro starts itself. Blocking when called."""
    if kind == "kiro_chromium":
        return None

    def check(sock: Any) -> str:
        why = _holder_refusal(sock, kind) if sock is not None else REFUSED_UNREACHABLE
        _audit(kind, why, "connection")
        return why

    return check


def _holder_refusal(sock: Any, kind: discover.BrowserKind) -> str:
    # Imported here: the peer resolver's module pulls in the CLI server's.
    from kiro_crew.cli_server_peer import _connected_tcp_peer_pid

    wide = False

    def holds(pid: int) -> bool:
        # Asked inside the pin: the holder is read through the socket, never the number.
        nonlocal wide
        if _connected_tcp_peer_pid(sock) != pid:
            return False
        wide = _maps_more_than_one_uid(pid)
        return True

    try:
        pid = _connected_tcp_peer_pid(sock)
        if not platform_compat.IS_LINUX:
            expected = _runs(pid, kind) if pid is not None else None
            # Asked again: the number still names the program at the other end.
            if expected is None or _connected_tcp_peer_pid(sock) != pid:
                return REFUSED_UNREAD
            return "" if expected else REFUSED_OTHER_PROGRAM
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


def _audit(kind: str, why: str, asked: str) -> None:
    """One SEL row per decision: the browser, what was *asked* about (the ``port`` before the
    browser is asked to connect, or the relay's own ``connection``) and the reason, never the
    debugging address."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway",
            operation="browser_harness.user_browser_attach",
            outcome="denied" if why else "allowed",
            source="browser_api",
            resources=f"browser={kind} check={asked}" + (f" reason={why}" if why else ""),
        )
    except Exception:  # noqa: BLE001 - an audit failure never stops the browser
        logger.warning("browser: SEL write for the browser attach failed", exc_info=True)


def _runs(pid: int, kind: discover.BrowserKind) -> bool | None:
    """Whether process *pid* runs the browser *kind*, by what the macOS or Windows kernel
    records of it; ``None`` where that cannot be read."""
    if platform_compat.IS_MACOS:
        return running_signature.runs_as(pid, _SIGNED[kind])
    start = platform_compat.get_process_start_id(pid)
    image = platform_compat.windows_process_image_path(pid, start) if start else None
    if image is None:
        return None
    for program in discover.windows_programs(kind):
        try:
            if os.path.samefile(image, program):
                return True
        except OSError:
            continue
    return False


def _maps_more_than_one_uid(pid: int) -> bool:
    """Whether process *pid*'s user namespace maps more than one uid."""
    try:
        with open(f"/proc/{pid}/uid_map", "rb") as handle:
            rows = bounded_read(handle, _UID_MAP_BYTES).splitlines()
    except OSError:
        return False
    fields = [row.split() for row in rows]
    return sum(int(f[2]) for f in fields if len(f) == 3 and f[2].isdigit()) > 1


__all__ = [
    "REFUSED_OTHER_PROGRAM",
    "REFUSED_SANDBOXED",
    "REFUSED_UNKNOWN",
    "REFUSED_UNREACHABLE",
    "REFUSED_UNREAD",
    "listener_refusal",
    "not_attached",
    "peer_check",
]
