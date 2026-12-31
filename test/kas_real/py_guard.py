"""The driver process's own loopback-only rule, the Python half of ``loopback_only.cjs``.

Crew's side of a run (the ACP client, its token answer, anything it reads on the
way) must reach nothing but loopback either. ``install(log)`` replaces the socket
calls that open a connection or resolve a name: a non-loopback target is refused
before any packet, and one JSON line is appended to *log*. The test fails when
that file holds anything.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
from pathlib import Path
from typing import Any

LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1", ""})


def is_loopback(host: Any) -> bool:
    if host is None:
        return True
    name = host.decode() if isinstance(host, bytes) else str(host)
    name = name.strip("[]").lower()
    if name in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def install(log: Path) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def note(kind: str, host: Any, port: Any) -> None:
        with Path(log).open("a", encoding="utf-8") as out:
            out.write(
                json.dumps({"kind": kind, "host": str(host), "port": port, "pid": os.getpid()})
            )
            out.write("\n")

    def refused(host: Any) -> OSError:
        return ConnectionRefusedError(f"kas-e2e: network outside loopback refused ({host})")

    def _target(sock: socket.socket, address: Any) -> tuple[Any, Any] | None:
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return None  # a unix socket path
        return address[0], address[1]

    def connect(self: socket.socket, address: Any) -> None:
        where = _target(self, address)
        if where and not is_loopback(where[0]):
            note("tcp", *where)
            raise refused(where[0])
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        where = _target(self, address)
        if where and not is_loopback(where[0]):
            note("tcp", *where)
            raise refused(where[0])
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if not is_loopback(host):
            note("dns", host, port)
            raise socket.gaierror(socket.EAI_NONAME, f"kas-e2e: lookup outside loopback ({host})")
        return real_getaddrinfo(host, port, *args, **kwargs)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
    socket.getaddrinfo = getaddrinfo
