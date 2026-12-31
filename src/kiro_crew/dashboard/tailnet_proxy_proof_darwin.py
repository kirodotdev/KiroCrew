"""macOS sources for the loopback proxy proof (:mod:`tailnet_proxy_proof`).

Linux names a loopback socket's owner from ``/proc/net/tcp``. macOS has no
``/proc``, but an unprivileged process can still learn the owner:

* ``netstat -anv -p tcp`` lists every ESTABLISHED socket with the pid that
  last used it, whoever that user is (``lsof`` shows an unprivileged caller
  only its own sockets, so it cannot see the daemon's);
* ``platform_compat`` reads that pid's effective uid and executable path, again
  for any user's process.

Nothing here is an identity decision: it only reports whether the client end of
a socket is held by a Tailscale daemon process, and as which uid. Every failure,
including a netstat layout this module does not recognise, answers ``None`` or an
empty set, so the proof fails closed. Blocking: callers run it on a worker thread.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess

from kiro_crew import platform_compat

__all__ = ["daemon_socket_uid", "daemon_uids", "layout_supported", "unsupported_daemon_running"]

_NETSTAT_TIMEOUT_SECS = 5.0

#: A row is ``proto rq sq local foreign (state)`` and four counters, then the
#: ``process:pid`` holder, then eight kernel columns (``state options gencnt flags
#: flags1 usecnt rtncnt fltrs``). The holder name is chosen by the process and may
#: hold spaces and colons, so it is read only as what sits between those fixed
#: counts, and its pid is the text after its last colon.
_HEAD_COLUMNS = 6
_COUNTER_COLUMNS = 4
_TAIL_COLUMNS = 8
_HEX = re.compile(r"[0-9a-fA-F]+")
_STATE = re.compile(r"[A-Z][A-Z0-9_]*")
_LAYOUT_MARK = "process:pid"
#: Executable names of the daemon: ``tailscaled``, and the standalone Tailscale app's
#: network extension, whose executable carries its bundle id. The desktop app, the CLI and
#: any directory named after Tailscale are not the daemon.
_UNSUPPORTED_DAEMON = re.compile(r"io\.tailscale\.ipn\.macos\.network-extension")
_DAEMON_EXECUTABLE = re.compile(r"tailscaled|io\.tailscale\.ipn\.macsys\.network-extension")


def _endpoint(text: str) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int] | None:
    """Parse netstat's ``<address>.<port>`` column, folding a mapped IPv4 address."""
    host, _, port = text.rpartition(".")
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        number = int(port)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip, number


def _netstat() -> list[str] | None:
    """The ``netstat -anv -p tcp`` lines, or ``None`` when it cannot run.

    netstat prints a holder name byte for byte, line breaks included, so the
    output is split on ``\\n`` alone: ``str.splitlines`` would also cut a row at
    the vertical tab, form feed, ``\\x1c``-``\\x1e``, U+0085 and U+2028 a name
    can hold.
    """
    binary = platform_compat.trusted_system_bin("netstat")
    if binary is None:
        return None
    try:
        out = subprocess.run(
            [binary, "-anv", "-p", "tcp"],
            capture_output=True,
            timeout=_NETSTAT_TIMEOUT_SECS,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return out.decode("utf-8", errors="replace").split("\n")


def _opens_row(line: str) -> tuple[str, str, str] | None:
    """``(local, foreign, state)`` when *line* starts with a complete row prefix.

    The kernel prints these columns before the holder name, so a name cut at a line
    break leaves them on its first line and never in a continuation: the
    continuation holds only the rest of the name and the columns after it.
    """
    cols = line.split()
    if len(cols) < _HEAD_COLUMNS + _COUNTER_COLUMNS:
        return None
    if cols[0] not in ("tcp4", "tcp6", "tcp46") or not _STATE.fullmatch(cols[5]):
        return None
    if not (cols[1].isdigit() and cols[2].isdigit()):
        return None
    if not all(c.isdigit() for c in cols[_HEAD_COLUMNS : _HEAD_COLUMNS + _COUNTER_COLUMNS]):
        return None
    return cols[3], cols[4], cols[5]


def _parse_row(line: str) -> tuple[str, str, str, int] | None:
    """``(local, foreign, state, holder pid)`` of a socket row, or ``None``."""
    opening = _opens_row(line)
    cols = line.split()
    if opening is None or len(cols) < _HEAD_COLUMNS + _COUNTER_COLUMNS + 1 + _TAIL_COLUMNS:
        return None
    tail = cols[-_TAIL_COLUMNS:]
    if not all(_HEX.fullmatch(c) for c in tail):
        return None
    holder = " ".join(cols[_HEAD_COLUMNS + _COUNTER_COLUMNS : -_TAIL_COLUMNS])
    pid = holder.rpartition(":")[2]
    if ":" not in holder or not pid.isdigit():
        return None
    return (*opening, int(pid))


def _table(lines: list[str]) -> list[tuple[str, str, str, int | None]] | None:
    """Read socket rows; a row whose line is cut keeps its endpoints but loses its pid.

    The process:pid header must precede the first row. A line break in a holder
    name splits its row in two: the first line still opens with the kernel's
    columns and becomes a row with no pid, and each continuation line, which holds
    only the rest of the name and the kernel's trailing columns, clears the pid of
    the row it continues. A first half that parses on its own is cleared by its
    continuation too, so a name cannot supply a pid. A continuation before any row
    makes the table unreadable. Forging a row takes about 45 bytes of name, more
    than a holder name can hold, and the lookup needs exactly one matching row, so a
    continuation cannot pass for the row it continues.
    """
    rows: list[tuple[str, str, str, int | None]] = []
    known = False
    for line in lines:
        if not line.strip():
            continue
        if not rows and line.startswith("Active Internet connections"):
            continue
        if not rows and line.startswith("Proto"):
            known = known or _LAYOUT_MARK in line
            continue
        row = _parse_row(line)
        if row is not None:
            rows.append(row)
        elif (opening := _opens_row(line)) is not None:
            rows.append((*opening, None))
        elif rows:
            rows[-1] = (*rows[-1][:3], None)
        else:
            return None
    return rows if known else None


def _socket_owner_pid(peer: tuple[str, int], local: tuple[str, int]) -> int | None:
    """The pid holding the client socket ``peer -> local``, or ``None``.

    Only one matching ESTABLISHED row with an intact holder proves a pid.
    """
    want_peer = _endpoint(f"{peer[0]}.{peer[1]}")
    want_local = _endpoint(f"{local[0]}.{local[1]}")
    lines = _netstat()
    rows = None if lines is None else _table(lines)
    if want_peer is None or want_local is None or rows is None:
        return None
    pids = [
        pid
        for row_local, row_foreign, state, pid in rows
        if state == "ESTABLISHED"
        and _endpoint(row_local) == want_peer
        and _endpoint(row_foreign) == want_local
    ]
    return pids[0] if len(pids) == 1 else None


def layout_supported() -> bool:
    """Whether this macOS prints the netstat table the proof can read."""
    lines = _netstat()
    return lines is not None and _table(lines) is not None


def _names_daemon(path: str | None) -> bool:
    return path is not None and _DAEMON_EXECUTABLE.fullmatch(path.rpartition("/")[2]) is not None


def daemon_socket_uid(peer: tuple[str, int], local: tuple[str, int]) -> int | None:
    """The uid of the Tailscale daemon process holding the socket ``peer -> local``.

    ``None`` when no process holds it, or the holder's executable does not name
    Tailscale: another process running as the same uid is not the daemon.
    """
    pid = _socket_owner_pid(peer, local)
    if pid is None:
        return None
    path = platform_compat.darwin_process_path(pid)
    if not _names_daemon(path):
        return None
    # The pid and socket survive an exec. Reject a path change across the uid read.
    uid = platform_compat.darwin_uid_for_pid(pid)
    return uid if platform_compat.darwin_process_path(pid) == path else None


def daemon_uids(trusted: set[int | None]) -> frozenset[int]:
    """Uids in *trusted* under which a Tailscale daemon process runs.

    Any user can name a process after Tailscale, so only the trusted uids
    (root and the gateway's own) are reported.
    """
    uids: set[int] = set()
    for pid in _pids():
        uid = platform_compat.darwin_uid_for_pid(pid)
        if uid is None or uid in uids or uid not in trusted:
            continue
        if _names_daemon(platform_compat.darwin_process_path(pid)):
            uids.add(uid)
    return frozenset(uids)


def unsupported_daemon_running() -> bool:
    """Whether the App Store build's network extension is running.

    Its daemon is one the proof does not name, so a Mac with only that build is
    unprovable rather than missing a daemon. The desktop app and the CLI do not
    count: they run without any daemon. A diagnostic, never an identity.
    """
    for pid in _pids():
        path = platform_compat.darwin_process_path(pid)
        if path is not None and _UNSUPPORTED_DAEMON.fullmatch(path.rpartition("/")[2]):
            return True
    return False


def _pids() -> list[int]:
    members = platform_compat._darwin_kinfo_members(platform_compat._DARWIN_KERN_PROC_ALL, 0)
    return [member.pid for member in members or []]
