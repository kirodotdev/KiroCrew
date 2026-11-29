"""Which process owns the client end of a loopback TCP connection.

The registry loopback site (:mod:`kiro_crew.dashboard.registry_loopback_site`)
authenticates a caller by process, not by a secret: the catalog entry it is
reached through is shared by every user of the account and may carry no
credential, and the engine strips the client's own headers. So the site asks
the kernel which process holds the socket whose local port is the connection's
peer port, and accepts only one of the engine pids it was handed.

Only the *candidates* are examined, never every process on the machine, and
only an exact pid match counts: a child of the engine (a shell tool, a plugin)
has a pid of its own and is refused. The candidates are engine pids, which
:func:`engine_pid` finds below the pid the gateway recorded at spawn.

* Linux: ``/proc/net/tcp`` names the socket inode, the candidate's
  ``/proc/<pid>/fd`` links name its holder.
* macOS: ``lsof`` (shipped with the OS) restricted to the candidates.
* Windows: ``GetExtendedTcpTable`` (``TCP_TABLE_OWNER_PID_ALL``) gives the owning
  pid of every IPv4 connection.

IPv4 only: the site binds ``127.0.0.1`` and the catalog names that address.
Any failure answers None, which the site reads as "refuse".
"""

from __future__ import annotations

import logging
import os
import socket
import struct
import subprocess
import sys
from collections.abc import Iterable

from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)

_LOOPBACK_HEX = "0100007F"  # 127.0.0.1 as /proc/net/tcp prints it (little-endian)

#: The executable a KAS engine runs under: Crew's bundle and kiro-cli both start it on node.
ENGINE_EXE_NAMES = frozenset({"node"})
#: Processes :func:`engine_pid` reads before it gives up. Only launchers and their
#: helpers sit above an engine: 8 where kiro-cli is itself two shims and a sandbox.
_ENGINE_WALK_CAP = 64


def engine_pid(recorded: int) -> int:
    """The engine process of the runtime the gateway started as pid *recorded*.

    *recorded* is the engine only when nothing sits in between. Under Crew's
    Linux sandbox launcher it is the launcher, which forks and waits; on the
    kiro-cli relay it is kiro-cli; a host's own kiro-cli shims add more. The
    engine is the one ``node`` process below those. The walk goes down from
    *recorded* and stops at every ``node`` process, so it never reads anything
    an engine started, whatever that calls itself.

    Answers *recorded* unless exactly one is found: no engine below it, two
    side by side, or a host that will not list another process's children or
    executable (Windows; a Linux kernel without the per-task ``children``
    files). The site then serves *recorded* alone, so a runtime whose engine is
    a child there stays refused.
    """
    from kiro_crew import platform_compat  # noqa: PLC0415

    # shortcut: Windows has no child list or executable path here, so the relay
    # stays refused there; read both from a Toolhelp snapshot when it is needed.
    engines: list[int] = []
    queue = [recorded]
    read = 0
    while queue and read < _ENGINE_WALK_CAP:
        read += 1
        pid = queue.pop()
        exe = platform_compat.process_executable_path(pid) or ""
        if os.path.basename(exe) in ENGINE_EXE_NAMES:
            engines.append(pid)
        else:
            queue += platform_compat._direct_child_pids_for_identity_walk(pid, None) or ()
    return engines[0] if not queue and len(engines) == 1 else recorded


def peer_pid(server_port: int, peer_port: int, candidates: Iterable[int]) -> int | None:
    """The candidate pid that owns ``127.0.0.1:<peer_port> -> 127.0.0.1:<server_port>``."""
    wanted = frozenset(int(p) for p in candidates if p)
    if not wanted:
        return None
    try:
        if sys.platform.startswith("linux"):
            return _linux(server_port, peer_port, wanted)
        if sys.platform == "darwin":
            return _darwin(server_port, peer_port, wanted)
        if os.name == "nt":
            return _windows(server_port, peer_port, wanted)
    except Exception as exc:  # noqa: BLE001 - attestation fails closed
        logger.warning("loopback peer lookup failed (%s); refusing", type(exc).__name__)
        return None
    logger.warning("loopback peer lookup is not implemented on %s; refusing", sys.platform)
    return None


# ── Linux ──


def inode_from_proc_net_tcp(text: str, server_port: int, peer_port: int) -> str | None:
    """The inode of the client socket in a ``/proc/net/tcp`` dump, else None."""
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 10:
            continue
        local_addr, local_port = parts[1].split(":")
        remote_addr, remote_port = parts[2].split(":")
        if (
            int(local_port, 16) == peer_port
            and int(remote_port, 16) == server_port
            and local_addr.upper() == _LOOPBACK_HEX
            and remote_addr.upper() == _LOOPBACK_HEX
        ):
            return parts[9]
    return None


def _linux(server_port: int, peer_port: int, wanted: frozenset[int]) -> int | None:
    with open("/proc/net/tcp", encoding="ascii") as fh:
        inode = inode_from_proc_net_tcp(fh.read(), server_port, peer_port)
    if not inode or inode == "0":
        return None
    target = f"socket:[{inode}]"
    for pid in wanted:
        fd_dir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f"{fd_dir}/{fd}") == target:
                    return pid
            except OSError:
                continue
    return None


# ── macOS ──


def pid_from_lsof(output: str, server_port: int, peer_port: int) -> int | None:
    """The pid of ``lsof -F pn`` output whose name is exactly the client socket."""
    wanted_name = f"127.0.0.1:{peer_port}->127.0.0.1:{server_port}"
    pid: int | None = None
    for line in output.splitlines():
        if line.startswith("p"):
            try:
                pid = int(line[1:])
            except ValueError:
                pid = None
        elif line.startswith("n") and line[1:] == wanted_name and pid is not None:
            return pid
    return None


def _darwin(server_port: int, peer_port: int, wanted: frozenset[int]) -> int | None:
    # shortcut: lsof costs a process spawn per request, off the event loop (the
    # site runs this lookup in the subprocess executor); move to libproc
    # (proc_pidfdinfo PROC_PIDFDSOCKETINFO) if that shows up in call times.
    from kiro_crew import platform_compat  # noqa: PLC0415

    # From the system directories, never PATH: an entry the agent can write would
    # otherwise choose what answers here.
    lsof = platform_compat.trusted_system_bin("lsof")
    if lsof is None:
        return None
    out = subprocess.run(
        [
            lsof,
            "-nP",
            "-a",
            "-p",
            ",".join(str(p) for p in sorted(wanted)),
            f"-iTCP@127.0.0.1:{peer_port}",
            "-F",
            "pn",
        ],
        capture_output=True,
        timeout=5,
        check=False,
        **UTF8_TEXT,
    ).stdout
    found = pid_from_lsof(out, server_port, peer_port)
    return found if found in wanted else None


# ── Windows ──

_ROW = struct.Struct("<6I")  # state, localAddr, localPort, remoteAddr, remotePort, owningPid
_LOOPBACK_DWORD = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]


def pid_from_tcp_table(buf: bytes, server_port: int, peer_port: int) -> int | None:
    """The owning pid in a ``MIB_TCPTABLE_OWNER_PID`` buffer, else None."""
    (count,) = struct.unpack_from("<I", buf, 0)
    for i in range(count):
        _state, laddr, lport, raddr, rport, pid = _ROW.unpack_from(buf, 4 + i * _ROW.size)
        if (
            socket.ntohs(lport & 0xFFFF) == peer_port
            and socket.ntohs(rport & 0xFFFF) == server_port
            and laddr == _LOOPBACK_DWORD
            and raddr == _LOOPBACK_DWORD
        ):
            return pid
    return None


def _windows(server_port: int, peer_port: int, wanted: frozenset[int]) -> int | None:
    import ctypes  # noqa: PLC0415

    get_table = ctypes.windll.iphlpapi.GetExtendedTcpTable  # type: ignore[attr-defined]
    size = ctypes.c_ulong(0)
    af_inet, table_owner_pid_all = 2, 5
    get_table(None, ctypes.byref(size), False, af_inet, table_owner_pid_all, 0)
    buf = ctypes.create_string_buffer(size.value)
    if get_table(buf, ctypes.byref(size), False, af_inet, table_owner_pid_all, 0) != 0:
        return None
    found = pid_from_tcp_table(buf.raw, server_port, peer_port)
    return found if found in wanted else None
