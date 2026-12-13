"""Which process listened on the unix socket a connection reached, and where it runs.

``SO_PEERCRED`` gives the listener's pid number as the kernel recorded it at
``listen()``. The kernel keeps reporting that number after the process has ended, and
once it has ended another process can be given the number. So the number alone does
not say which process a read of ``/proc/<pid>`` reaches, and
:func:`namespace_relation` reads the listener itself:

- where the kernel has ``SO_PEERPIDFD`` (Linux 6.5), the socket hands out a pidfd for
  the listener, and its user namespace is read pinned by that pidfd
  (``platform_compat.user_namespace_relation``). A listener that has ended reads as
  unknown, and so does a number another process has taken;
- on an older kernel, the process at the number must show that it is the listener:
  it holds the listening socket the connection reached, or a child of it in this
  process's own user namespace does. A launcher that hands its listening socket to
  the bus it starts and closes its own copy, as ``at-spi-bus-launcher`` does for
  dbus-broker, is the second case. The listening socket is found through the
  kernel's socket diagnostics (``NETLINK_SOCK_DIAG``), which report each socket's
  name with its length, never by parsing ``/proc/net/unix``, whose lines a name
  with a newline in it can add to. The kernel lists a process's descriptors only to
  a reader that may ptrace it, and makes those of one that is not dumpable root's,
  so a holder that is not dumpable, or whose namespace the kernel will not open,
  never shows that it holds the socket.

Every answer that cannot be proven is ``None``, which ``desktop_peer`` refuses. Linux
only: off Linux every function here answers ``None``.
"""

from __future__ import annotations

import functools
import os
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass

from kiro_crew import platform_compat
from kiro_crew.platform_compat import UserNamespaceRelation

#: ``NETLINK_SOCK_DIAG``, and its request type that names the socket family asked.
_NETLINK_SOCK_DIAG = 4
_SOCK_DIAG_BY_FAMILY = 20
#: The family a unix socket diagnostics message names: Linux's ``AF_UNIX``, a value of
#: the wire format like the rest, so a message is built and read the same on any host.
_AF_UNIX = 1
_NLM_F_REQUEST = 0x1
_NLM_F_MULTI = 0x2
_NLM_F_DUMP = 0x300
_NLMSG_ERROR = 2
_NLMSG_DONE = 3
#: What a unix socket diagnostics request asks to be shown, and the attributes shown.
_UDIAG_SHOW_NAME = 0x1
_UDIAG_SHOW_VFS = 0x2
_UDIAG_SHOW_PEER = 0x4
_UDIAG_SHOW_ICONS = 0x8
_UNIX_DIAG_NAME = 0
_UNIX_DIAG_VFS = 1
_UNIX_DIAG_PEER = 2
_UNIX_DIAG_ICONS = 3
#: The state a listening socket is in.
_TCP_LISTEN = 10
#: Every state, for a request that names one socket by its inode.
_ALL_STATES = 0xFFFFFFFF
#: The cookie that asks for no cookie check.
_NO_COOKIE = 0xFFFFFFFF
_NLMSGHDR = struct.Struct("=IHHII")
_UNIX_DIAG_REQ = struct.Struct("=BBHIIIII")
_UNIX_DIAG_MSG = struct.Struct("=BBBBIII")
_NLATTR = struct.Struct("=HH")
_U32 = struct.Struct("=I")
_VFS = struct.Struct("=II")

#: Seconds one diagnostics reply is waited for. The kernel answers from memory.
DIAG_TIMEOUT_SECS = 1.0
#: Bytes one diagnostics datagram is read with: more than a dump's page-sized parts.
_RECV_BYTES = 65536
#: Datagrams one reply is read in, at most. A dump of listening sockets past this
#: proves nothing.
MAX_DIAG_DATAGRAMS = 4096
#: Tries at finding the listening socket while the server accepts the connection:
#: before ``accept()`` the connection waits in the listener's queue, after it the
#: server's end has an inode of its own, and each read sees one or the other.
_FIND_TRIES = 3
#: Descriptors of one process read when looking for the listening socket, at most.
MAX_FDS_READ = 65536
#: Children of the process at the listener's number asked, at most.
MAX_CHILDREN_READ = 64


class _Malformed(Exception):
    """A diagnostics reply that does not parse."""


@dataclass(frozen=True)
class _Diag:
    """One socket as the diagnostics reply describes it."""

    ino: int
    state: int
    name: bytes | None = None
    vfs: tuple[int, int] | None = None
    peer: int | None = None
    icons: tuple[int, ...] = ()


def _request(seq: int, *, ino: int, show: int, states: int, dump: bool) -> bytes:
    body = _UNIX_DIAG_REQ.pack(_AF_UNIX, 0, 0, states, ino, show, _NO_COOKIE, _NO_COOKIE)
    flags = _NLM_F_REQUEST | (_NLM_F_DUMP if dump else 0)
    return _NLMSGHDR.pack(_NLMSGHDR.size + len(body), _SOCK_DIAG_BY_FAMILY, flags, seq, 0) + body


def _align(size: int) -> int:
    return (size + 3) & ~3


def _attributes(diag: _Diag, data: bytes) -> _Diag:
    """*diag* with the attributes in *data* added."""
    name, vfs, peer, icons = diag.name, diag.vfs, diag.peer, diag.icons
    at = 0
    while at < len(data):
        if len(data) - at < _NLATTR.size:
            raise _Malformed
        size, kind = _NLATTR.unpack_from(data, at)
        if size < _NLATTR.size or at + size > len(data):
            raise _Malformed
        value = data[at + _NLATTR.size : at + size]
        if kind == _UNIX_DIAG_NAME:
            name = bytes(value)
        elif kind == _UNIX_DIAG_VFS:
            if len(value) != _VFS.size:
                raise _Malformed
            vfs = _VFS.unpack(value)
        elif kind == _UNIX_DIAG_PEER:
            if len(value) != _U32.size:
                raise _Malformed
            (peer,) = _U32.unpack(value)
        elif kind == _UNIX_DIAG_ICONS:
            if len(value) % _U32.size:
                raise _Malformed
            icons = tuple(_U32.unpack_from(value, i)[0] for i in range(0, len(value), _U32.size))
        at += _align(size)
    return _Diag(diag.ino, diag.state, name=name, vfs=vfs, peer=peer, icons=icons)


def _parse(data: bytes, seq: int) -> tuple[list[_Diag], bool]:
    """The sockets one datagram describes, and whether the reply ends with it.

    Raises :class:`_Malformed` for a reply that does not parse, and ``OSError`` for
    the error the kernel answered with.
    """
    found: list[_Diag] = []
    at = 0
    while at < len(data):
        if len(data) - at < _NLMSGHDR.size:
            raise _Malformed
        size, kind, flags, got_seq, _pid = _NLMSGHDR.unpack_from(data, at)
        if size < _NLMSGHDR.size or at + size > len(data) or got_seq != seq:
            raise _Malformed
        body = data[at + _NLMSGHDR.size : at + size]
        if kind == _NLMSG_DONE:
            return found, True
        if kind == _NLMSG_ERROR:
            if len(body) < 4:
                raise _Malformed
            (code,) = struct.unpack_from("=i", body)
            raise OSError(-code, os.strerror(-code) if code < 0 else "diagnostics error")
        if kind != _SOCK_DIAG_BY_FAMILY or len(body) < _UNIX_DIAG_MSG.size:
            raise _Malformed
        family, _type, state, _pad, ino, _c0, _c1 = _UNIX_DIAG_MSG.unpack_from(body)
        if family != _AF_UNIX:
            raise _Malformed
        found.append(_attributes(_Diag(ino, state), body[_UNIX_DIAG_MSG.size :]))
        if not flags & _NLM_F_MULTI:  # a reply of one part ends with it
            return found, True
        at += _align(size)
    return found, False


def _ask(*, ino: int, show: int, states: int, dump: bool) -> list[_Diag] | None:
    """The sockets a diagnostics request describes, or ``None`` when it cannot be had."""
    family = getattr(socket, "AF_NETLINK", None)
    if family is None:
        return None
    seq = 1
    try:
        with socket.socket(family, socket.SOCK_DGRAM, _NETLINK_SOCK_DIAG) as link:
            link.settimeout(DIAG_TIMEOUT_SECS)
            link.sendto(_request(seq, ino=ino, show=show, states=states, dump=dump), (0, 0))
            found: list[_Diag] = []
            for _ in range(MAX_DIAG_DATAGRAMS):
                part, done = _parse(link.recv(_RECV_BYTES), seq)
                found.extend(part)
                if done:
                    return found
    except (OSError, _Malformed):
        return None
    return None


def _one(ino: int, show: int) -> _Diag | None:
    """The socket of inode *ino* as the kernel describes it, or ``None``."""
    found = _ask(ino=ino, show=show, states=_ALL_STATES, dump=False)
    if not found or len(found) != 1 or found[0].ino != ino:
        return None
    return found[0]


def _listeners(show: int) -> list[_Diag] | None:
    return _ask(ino=0, show=show, states=1 << _TCP_LISTEN, dump=True)


def listening_inode(sock: socket.socket) -> int | None:
    """The inode of the listening socket the connected unix socket *sock* reached.

    Before the server accepts the connection, the listener's queue names it. After,
    the server's end of it shares the listener's name and, for a socket file, the
    file's identity, which no other listening socket has at once. ``None`` when the
    kernel does not say, or says two.
    """
    if not platform_compat.IS_LINUX:
        return None
    try:
        own = os.fstat(sock.fileno()).st_ino
    except (OSError, ValueError):
        return None
    for _ in range(_FIND_TRIES):
        mine = _one(own, _UDIAG_SHOW_PEER)
        if mine is None or mine.peer is None:
            return None
        if mine.peer == 0:
            # Not accepted yet: it waits in exactly one listener's queue.
            queued = _listeners(_UDIAG_SHOW_ICONS)
            if queued is None:
                return None
            holding = [d.ino for d in queued if own in d.icons]
            if len(holding) == 1:
                return holding[0]
            if holding:
                return None
            continue
        served = _one(mine.peer, _UDIAG_SHOW_NAME | _UDIAG_SHOW_VFS)
        listening = _listeners(_UDIAG_SHOW_NAME | _UDIAG_SHOW_VFS)
        if served is None or not served.name or listening is None:
            return None
        named = [
            d.ino
            for d in listening
            if d.state == _TCP_LISTEN and d.name == served.name and d.vfs == served.vfs
        ]
        return named[0] if len(named) == 1 else None
    return None


def _holds(listening: int, pid: int) -> bool:
    """Whether process *pid* has the socket of inode *listening* open."""
    wanted = f"socket:[{listening}]"
    try:
        with os.scandir(f"/proc/{pid}/fd") as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_FDS_READ:
                    return False
                try:
                    if os.readlink(entry.path) == wanted:
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _children(pid: int) -> list[int]:
    """The children of process *pid*, by every one of its threads, at most a few."""
    found: list[int] = []
    try:
        with os.scandir(f"/proc/{pid}/task") as threads:
            for thread in threads:
                try:
                    with open(os.path.join(thread.path, "children"), "rb") as fh:
                        words = fh.read(1 << 16).split()
                except OSError:
                    continue
                for word in words:
                    if word.isdigit():
                        found.append(int(word))
                    if len(found) >= MAX_CHILDREN_READ:
                        return found
    except OSError:
        return found
    return found


def _is_the_listener(listening: int, pid: int) -> bool:
    """Whether process *pid* holds the listening socket, or a child of it in this
    namespace does. A child is read pinned, its descriptors before its namespace, so
    one that moved into a namespace below ours before it got the socket reads so."""
    if _holds(listening, pid):
        return True
    held = functools.partial(_holds, listening)
    for child in _children(pid):
        relation = platform_compat.user_namespace_relation(child, proof=held)
        if relation is UserNamespaceRelation.SAME:
            return True
    return False


def namespace_relation(
    sock: socket.socket, pid: int, *, inside: Callable[[int], bool] | None = None
) -> UserNamespaceRelation | None:
    """Where the process that listened on *sock*'s other end runs, against this process.

    *pid* is that listener's number from ``SO_PEERCRED`` on *sock*. ``None`` when the
    listener cannot be told from whichever process holds the number now, and for
    every read ``platform_compat.user_namespace_relation`` answers ``None`` for.
    *inside*, when given, is asked with *pid* inside the same pin, once the process
    there is shown to be the listener; ``False`` reads as ``None``. What it reads is
    the listener's only when the answer is not ``None``.
    """
    if not platform_compat.IS_LINUX:
        return None
    pidfd = platform_compat.unix_socket_peer_pidfd(sock)
    if pidfd is None:
        return None
    if pidfd >= 0:
        try:
            return platform_compat.user_namespace_relation(pid, pidfd=pidfd, proof=inside)
        finally:
            os.close(pidfd)
    listening = listening_inode(sock)
    if listening is None:
        return None
    proof = functools.partial(_is_the_listener, listening)
    if inside is not None:
        proof = functools.partial(_both, proof, inside)
    return platform_compat.user_namespace_relation(pid, proof=proof)


def _both(first: Callable[[int], bool], then: Callable[[int], bool], pid: int) -> bool:
    """*first* of *pid*, and only when it holds, *then* of it."""
    return first(pid) and then(pid)


__all__ = [
    "DIAG_TIMEOUT_SECS",
    "MAX_CHILDREN_READ",
    "MAX_DIAG_DATAGRAMS",
    "MAX_FDS_READ",
    "listening_inode",
    "namespace_relation",
]
