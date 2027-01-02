"""Linux ``NETLINK_SOCK_DIAG``: the kernel's TCP sockets, without ``/proc/net/tcp``.

Reading ``/proc/net/tcp`` walks every socket hash bucket, so it costs about 5 ms
on a busy host however few sockets it prints. A ``SOCK_DIAG_BY_FAMILY`` dump
with a LISTEN-only state mask returns the same rows in a fraction of a
millisecond. A dump of the ESTABLISHED sockets between two ports still walks the
buckets, but the kernel drops the other rows before anything is printed or parsed.
The answer covers this process's network namespace, which is the namespace
``/proc/net`` describes for it too.
"""

from __future__ import annotations

import ipaddress
import socket
import struct
import time
from typing import NamedTuple

_NETLINK_SOCK_DIAG = 4
_SOCK_DIAG_BY_FAMILY = 20
_NLM_F_REQUEST = 0x01
_NLM_F_DUMP = 0x300
_NLM_F_DUMP_INTR = 0x10
_NLMSG_ERROR = 2
_NLMSG_DONE = 3
_TCP_ESTABLISHED = 1
_TCP_LISTEN = 10
_NLMSG_HEADER = struct.Struct("=IHHII")
#: nlmsghdr, then inet_diag_req_v2: family, protocol, ext, pad, states, and an
#: inet_diag_sockid whose sport and dport (big-endian) filter when nonzero. A dump
#: does not filter by the 44 bytes after them: addresses, interface and cookie.
_DIAG_REQ = struct.Struct("=IHHII BBBxI 2s2s 44x")
_LISTEN_TIMEOUT_SECS = 1.0
#: The kernel lists inside the send and each receive, so this only bounds one that stalls.
_ESTABLISHED_TIMEOUT_SECS = 0.1
#: inet_diag_msg: family, state, timer, retrans, then inet_diag_sockid (sport and
#: dport big-endian, src[16], dst[16], ifindex, cookie[2]), then expires,
#: rqueue, wqueue, uid, inode.
_DIAG_MSG = struct.Struct("=BBBB 2s2s 16s16s I8x IIIII")


def _address_text(family: int, raw: bytes) -> str:
    """The address as text, an IPv4-mapped one always as ``::ffff:a.b.c.d``.

    ``str(IPv6Address)`` prints a mapped address in hex on Python before 3.13,
    so the mapped form is spelled out here rather than left to the version.
    """
    if family == socket.AF_INET:
        return str(ipaddress.IPv4Address(raw[:4]))
    address = ipaddress.IPv6Address(raw)
    if address.ipv4_mapped is not None:
        return f"::ffff:{address.ipv4_mapped}"
    return str(address)


class _Socket(NamedTuple):
    """One row of a dump. *device* is the interface the socket is bound to, or 0."""

    family: int
    state: int
    source: bytes
    sport: int
    destination: bytes
    dport: int
    device: int
    inode: int


def _tcp_sockets(state: int, timeout: float, sport: int = 0, dport: int = 0) -> list[_Socket]:
    """Every IPv4 and IPv6 TCP socket in *state*, of the given ports when nonzero.

    The whole list or an exception (``OSError``, ``ValueError``, ``struct.error``, or
    ``AttributeError`` where the OS has no netlink), never a part of it.
    """
    rows: list[_Socket] = []
    deadline = time.monotonic() + timeout
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, _NETLINK_SOCK_DIAG)
    try:
        for seq, family in enumerate((socket.AF_INET, socket.AF_INET6), start=1):
            sock.settimeout(deadline - time.monotonic())
            sock.sendall(
                _DIAG_REQ.pack(
                    _DIAG_REQ.size,
                    _SOCK_DIAG_BY_FAMILY,
                    _NLM_F_REQUEST | _NLM_F_DUMP,
                    seq,
                    0,
                    family,
                    socket.IPPROTO_TCP,
                    0,
                    1 << state,
                    sport.to_bytes(2, "big"),
                    dport.to_bytes(2, "big"),
                )
            )
            done = False
            while not done:
                # Past the deadline this is negative, which settimeout refuses.
                sock.settimeout(deadline - time.monotonic())
                data = sock.recv(1 << 16)
                if not data:
                    raise ValueError("empty reply")
                offset = 0
                while offset < len(data) and not done:
                    length, kind, flags, got_seq, _pid = _NLMSG_HEADER.unpack_from(data, offset)
                    if length < _NLMSG_HEADER.size or offset + length > len(data):
                        raise ValueError("a message is cut short")
                    if got_seq == seq:
                        if kind == _NLMSG_ERROR or flags & _NLM_F_DUMP_INTR:
                            raise ValueError("the kernel could not list every socket")
                        if kind == _NLMSG_DONE:
                            (error,) = struct.unpack_from("=i", data, offset + _NLMSG_HEADER.size)
                            if error:
                                raise ValueError("the kernel stopped listing early")
                            done = True
                        elif kind == _SOCK_DIAG_BY_FAMILY:
                            rows.append(_row(data[offset + _NLMSG_HEADER.size : offset + length]))
                    offset += (length + 3) & ~3
    finally:
        sock.close()
    return rows


def _row(body: bytes) -> _Socket:
    family, state, _t, _r, sport, dport, source, destination, device, *_rest, inode = (
        _DIAG_MSG.unpack_from(body)
    )
    width = {socket.AF_INET: 4, socket.AF_INET6: 16}.get(family, 0)
    return _Socket(
        family,
        state,
        source[:width],
        int.from_bytes(sport, "big"),
        destination[:width],
        int.from_bytes(dport, "big"),
        device,
        inode,
    )


def listen_sockets(port: int) -> list[tuple[str, int]] | None:
    """``(local address, inode)`` for every TCP LISTEN socket on *port*.

    IPv6 rows report their address as given (``::``, ``::ffff:127.0.0.1``).
    ``None`` when the kernel query cannot be made or its reply does not parse:
    the caller reads ``/proc/net/tcp`` instead, so this never decides alone.
    """
    if not 0 < port <= 65535:
        return None
    try:
        return [
            (_address_text(row.family, row.source), row.inode)
            for row in _tcp_sockets(_TCP_LISTEN, _LISTEN_TIMEOUT_SECS, sport=port)
            if row.state == _TCP_LISTEN and row.sport == port and row.inode
        ]
    except (AttributeError, OSError, struct.error, ValueError):
        return None


def _plain(address: str | bytes) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """*address*, an IPv4-mapped one as plain IPv4."""
    parsed = ipaddress.ip_address(address)
    return getattr(parsed, "ipv4_mapped", None) or parsed


def established_inode(local: tuple[str, int], remote: tuple[str, int]) -> int | None:
    """The inode of the only ESTABLISHED TCP socket from *local* to *remote*.

    An IPv4 address and its IPv4-mapped form are the same endpoint. More than one
    socket can have the same two ends, so this lists every socket between the two ports
    and answers only when exactly one has these ends, an inode and no bound device.
    ``None`` never means "no such connection": the caller reads ``/proc/net/tcp``.
    """
    try:
        ends = (_plain(local[0]), local[1], _plain(remote[0]), remote[1])
        found = [
            row
            for row in _tcp_sockets(
                _TCP_ESTABLISHED, _ESTABLISHED_TIMEOUT_SECS, local[1], remote[1]
            )
            if row.state == _TCP_ESTABLISHED
            and (_plain(row.source), row.sport, _plain(row.destination), row.dport) == ends
        ]
    except (AttributeError, OSError, OverflowError, struct.error, ValueError):
        return None
    if len(found) != 1 or found[0].device:
        return None
    return found[0].inode or None
