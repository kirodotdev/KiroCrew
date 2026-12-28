"""Which process listened on the unix socket a connection reached (``unix_listener.py``).

The diagnostics replies are built here byte by byte, and the kernel reads each step
takes are planted through the module's own seams, so the parser, the search for the
listening socket and the proof that a process holds it run on every OS. The reads
of real sockets and of this host's ``/proc`` run on Linux alone. A listener in a
user namespace of its own, and one whose pid number another process took, are in
``test_desktop_peer_real_userns.py``.
"""

from __future__ import annotations

import errno
import os
import socket
import struct
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import unix_listener as ul
from kiro_crew.platform_compat import UserNamespaceRelation
from kiro_crew.testing.wait import default_timeout

LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="sock_diag and /proc are Linux's")
#: The state a connected stream socket is in.
ESTABLISHED = 1
SEQ = 1


def _attr(kind: int, value: bytes) -> bytes:
    size = 4 + len(value)
    return struct.pack("=HH", size, kind) + value + b"\0" * (-size % 4)


def _msg(ino: int, state: int, *attrs: bytes, seq: int = SEQ, multi: bool = True) -> bytes:
    body = struct.pack("=BBBBIII", ul._AF_UNIX, socket.SOCK_STREAM, state, 0, ino, 0, 0)
    body += b"".join(attrs)
    flags = ul._NLM_F_MULTI if multi else 0
    return struct.pack("=IHHII", 16 + len(body), ul._SOCK_DIAG_BY_FAMILY, flags, seq, 0) + body


def _done(seq: int = SEQ) -> bytes:
    return struct.pack("=IHHII", 20, ul._NLMSG_DONE, ul._NLM_F_MULTI, seq, 0) + b"\0" * 4


def _error(code: int, seq: int = SEQ) -> bytes:
    return struct.pack("=IHHII", 20, ul._NLMSG_ERROR, 0, seq, 0) + struct.pack("=i", code)


def _name(raw: bytes) -> bytes:
    return _attr(ul._UNIX_DIAG_NAME, raw)


def _vfs(dev: int, ino: int) -> bytes:
    return _attr(ul._UNIX_DIAG_VFS, struct.pack("=II", ino, dev))


def _peer(ino: int) -> bytes:
    return _attr(ul._UNIX_DIAG_PEER, struct.pack("=I", ino))


def _icons(*inos: int) -> bytes:
    return _attr(ul._UNIX_DIAG_ICONS, b"".join(struct.pack("=I", i) for i in inos))


# ---------------------------------------------------------------------------
# The request and the reply
# ---------------------------------------------------------------------------


def test_a_request_asks_for_unix_sockets_by_inode_or_by_state() -> None:
    one = ul._request(SEQ, ino=42, show=ul._UDIAG_SHOW_PEER, states=ul._ALL_STATES, dump=False)
    size, kind, flags, seq, pid = struct.unpack_from("=IHHII", one)
    assert (size, kind, flags, seq, pid) == (len(one), ul._SOCK_DIAG_BY_FAMILY, 1, SEQ, 0)
    family, protocol, _pad, states, ino, show, c0, c1 = struct.unpack_from("=BBHIIIII", one, 16)
    assert (family, protocol, states, ino, show) == (
        ul._AF_UNIX,
        0,
        ul._ALL_STATES,
        42,
        ul._UDIAG_SHOW_PEER,
    )
    assert (c0, c1) == (ul._NO_COOKIE, ul._NO_COOKIE)
    dump = ul._request(SEQ, ino=0, show=ul._UDIAG_SHOW_ICONS, states=1 << 10, dump=True)
    assert struct.unpack_from("=H", dump, 6)[0] == ul._NLM_F_REQUEST | ul._NLM_F_DUMP
    assert struct.unpack_from("=I", dump, 20)[0] == 1 << ul._TCP_LISTEN


@LINUX_ONLY
def test_the_family_a_message_names_is_the_kernels_unix_family() -> None:
    assert ul._AF_UNIX == socket.AF_UNIX


def test_a_reply_gives_each_socket_with_its_attributes() -> None:
    data = _msg(7, ul._TCP_LISTEN, _name(b"/tmp/.X11-unix/X0"), _vfs(3, 99), _icons(11, 12))
    data += _msg(8, ESTABLISHED, _name(b"\0/tmp/dbus-x"), _peer(0))
    found, done = ul._parse(data, SEQ)
    assert not done
    assert found == [
        ul._Diag(7, ul._TCP_LISTEN, name=b"/tmp/.X11-unix/X0", vfs=(99, 3), icons=(11, 12)),
        ul._Diag(8, ESTABLISHED, name=b"\0/tmp/dbus-x", peer=0),
    ]
    assert ul._parse(_done(), SEQ) == ([], True)


def test_a_one_part_reply_ends_with_it() -> None:
    found, done = ul._parse(_msg(9, ESTABLISHED, _peer(5), multi=False), SEQ)
    assert (found, done) == ([ul._Diag(9, ESTABLISHED, peer=5)], True)


def test_the_kernels_error_is_raised_with_its_number() -> None:
    with pytest.raises(OSError) as raised:
        ul._parse(_error(-errno.ENOENT), SEQ)
    assert raised.value.errno == errno.ENOENT


@pytest.mark.parametrize(
    "data",
    [
        b"\0" * 8,
        struct.pack("=IHHII", 64, ul._SOCK_DIAG_BY_FAMILY, 2, SEQ, 0),
        _msg(1, ESTABLISHED, seq=SEQ + 1),
        struct.pack("=IHHII", 36, ul._SOCK_DIAG_BY_FAMILY, 2, SEQ, 0)
        + struct.pack("=BBBBIII", socket.AF_INET, 1, 1, 0, 1, 0, 0),
        _msg(1, ESTABLISHED, struct.pack("=HH", 2, ul._UNIX_DIAG_NAME)),
        _msg(1, ESTABLISHED, struct.pack("=HH", 40, ul._UNIX_DIAG_NAME)),
        _msg(1, ESTABLISHED, _attr(ul._UNIX_DIAG_VFS, b"\0" * 4)),
        _msg(1, ESTABLISHED, _attr(ul._UNIX_DIAG_PEER, b"\0" * 2)),
        _msg(1, ESTABLISHED, _attr(ul._UNIX_DIAG_ICONS, b"\0" * 6)),
        struct.pack("=IHHII", 18, ul._NLMSG_ERROR, 0, SEQ, 0) + b"\0\0",
    ],
    ids=[
        "short-header",
        "past-the-end",
        "another-request",
        "another-family",
        "short-attribute",
        "attribute-past-the-end",
        "short-vfs",
        "short-peer",
        "ragged-icons",
        "short-error",
    ],
)
def test_a_reply_that_does_not_parse_is_refused(data: bytes) -> None:
    with pytest.raises(ul._Malformed):
        ul._parse(data, SEQ)


class _Link:
    """A diagnostics socket that answers with the datagrams a test queues."""

    def __init__(self, replies: list[bytes | OSError]) -> None:
        self.replies = replies
        self.sent: list[tuple[bytes, Any]] = []
        self.timeout: float | None = None

    def __enter__(self) -> _Link:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def settimeout(self, value: float) -> None:
        self.timeout = value

    def sendto(self, data: bytes, address: Any) -> None:
        self.sent.append((data, address))

    def recv(self, size: int) -> bytes:
        assert size == ul._RECV_BYTES
        answer = self.replies.pop(0) if self.replies else b""
        if isinstance(answer, OSError):
            raise answer
        return answer


class _Sockets:
    """Stands in for the module's ``socket``: the families it reads, and :class:`_Link`."""

    SOCK_DGRAM = socket.SOCK_DGRAM

    def __init__(self, link: _Link, *, netlink: bool = True) -> None:
        self.link = link
        self.made: list[tuple[int, int, int]] = []
        if netlink:
            self.AF_NETLINK = 16

    def socket(self, family: int, kind: int, proto: int) -> _Link:
        self.made.append((family, kind, proto))
        return self.link


def _links(monkeypatch: pytest.MonkeyPatch, *replies: bytes | OSError) -> _Sockets:
    fake = _Sockets(_Link(list(replies)))
    monkeypatch.setattr(ul, "socket", fake)
    return fake


def test_a_dump_is_read_across_datagrams_to_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _links(
        monkeypatch,
        _msg(1, ul._TCP_LISTEN, _icons(5)),
        _msg(2, ul._TCP_LISTEN) + _done(),
    )
    found = ul._ask(ino=0, show=ul._UDIAG_SHOW_ICONS, states=1 << ul._TCP_LISTEN, dump=True)
    assert found == [ul._Diag(1, ul._TCP_LISTEN, icons=(5,)), ul._Diag(2, ul._TCP_LISTEN)]
    assert fake.made == [(16, socket.SOCK_DGRAM, ul._NETLINK_SOCK_DIAG)]
    request = ul._request(
        SEQ, ino=0, show=ul._UDIAG_SHOW_ICONS, states=1 << ul._TCP_LISTEN, dump=True
    )
    assert fake.link.sent == [(request, (0, 0))]
    assert fake.link.timeout == ul.DIAG_TIMEOUT_SECS


def test_a_reply_that_never_ends_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ul, "MAX_DIAG_DATAGRAMS", 3)
    _links(monkeypatch, *[_msg(i, ul._TCP_LISTEN) for i in range(5)])
    assert ul._ask(ino=0, show=0, states=0, dump=True) is None


@pytest.mark.parametrize(
    "reply",
    [TimeoutError("no answer"), _error(-errno.EPERM), _msg(1, 1, seq=SEQ + 7)],
    ids=["timeout", "kernel-error", "malformed"],
)
def test_a_reply_that_fails_is_none(monkeypatch: pytest.MonkeyPatch, reply: Any) -> None:
    _links(monkeypatch, reply)
    assert ul._ask(ino=1, show=0, states=0, dump=False) is None


def test_a_platform_without_netlink_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Sockets(_Link([]), netlink=False)
    monkeypatch.setattr(ul, "socket", fake)
    assert ul._ask(ino=1, show=0, states=0, dump=False) is None
    assert fake.made == []


def test_one_socket_is_the_one_asked_for_or_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _links(monkeypatch, _msg(4, ESTABLISHED, _peer(9), multi=False))
    assert ul._one(4, ul._UDIAG_SHOW_PEER) == ul._Diag(4, ESTABLISHED, peer=9)
    _links(monkeypatch, _msg(5, ESTABLISHED, _peer(9), multi=False))
    assert ul._one(4, ul._UDIAG_SHOW_PEER) is None


# ---------------------------------------------------------------------------
# The listening socket a connection reached
# ---------------------------------------------------------------------------


@pytest.fixture
def own_fd() -> Iterator[int]:
    fd = os.open(os.devnull, os.O_RDONLY)
    try:
        yield fd
    finally:
        os.close(fd)


class _FdSock:
    def __init__(self, fd: int) -> None:
        self.fd = fd

    def fileno(self) -> int:
        return self.fd


class Kernel:
    """What the diagnostics say of each socket, as a test plants it per read."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, own: int) -> None:
        self.own = own
        #: Each read of the connection's own socket, in turn; the last one repeats.
        self.mine: list[ul._Diag | None] = []
        self.sockets: dict[int, ul._Diag] = {}
        self.listening: list[ul._Diag] | None = []
        self.dumps = 0
        monkeypatch.setattr(platform_compat, "IS_LINUX", True)
        monkeypatch.setattr(ul, "_one", self.one)
        monkeypatch.setattr(ul, "_listeners", self.listeners)

    def one(self, ino: int, show: int) -> ul._Diag | None:
        if ino == self.own:
            assert show == ul._UDIAG_SHOW_PEER
            return self.mine.pop(0) if len(self.mine) > 1 else self.mine[0]
        assert show == ul._UDIAG_SHOW_NAME | ul._UDIAG_SHOW_VFS
        return self.sockets.get(ino)

    def listeners(self, show: int) -> list[ul._Diag] | None:
        self.dumps += 1
        return self.listening

    def queued(self) -> ul._Diag:
        return ul._Diag(self.own, ESTABLISHED, peer=0)

    def accepted(self, served: int) -> ul._Diag:
        return ul._Diag(self.own, ESTABLISHED, peer=served)


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch, own_fd: int) -> Kernel:
    return Kernel(monkeypatch, os.fstat(own_fd).st_ino)


def test_a_connection_still_queued_names_the_listener_that_queues_it(
    kernel: Kernel, own_fd: int
) -> None:
    kernel.mine = [kernel.queued()]
    kernel.listening = [
        ul._Diag(70, ul._TCP_LISTEN, icons=(3, kernel.own)),
        ul._Diag(71, ul._TCP_LISTEN, icons=(4,)),
    ]
    assert ul.listening_inode(_FdSock(own_fd)) == 70  # type: ignore[arg-type]


def test_an_accepted_connection_names_the_listener_with_its_name_and_file(
    kernel: Kernel, own_fd: int
) -> None:
    kernel.mine = [kernel.accepted(50)]
    kernel.sockets[50] = ul._Diag(50, ESTABLISHED, name=b"/tmp/.X11-unix/X0", vfs=(9, 1))
    kernel.listening = [
        # The same path, bound again after the first file was unlinked.
        ul._Diag(70, ul._TCP_LISTEN, name=b"/tmp/.X11-unix/X0", vfs=(8, 1)),
        ul._Diag(71, ul._TCP_LISTEN, name=b"/tmp/.X11-unix/X0", vfs=(9, 1)),
        ul._Diag(72, ul._TCP_LISTEN, name=b"\0/tmp/.X11-unix/X0"),
    ]
    assert ul.listening_inode(_FdSock(own_fd)) == 71  # type: ignore[arg-type]


def test_a_connection_accepted_between_two_reads_is_read_again(kernel: Kernel, own_fd: int) -> None:
    kernel.mine = [kernel.queued(), kernel.accepted(50)]
    kernel.sockets[50] = ul._Diag(50, ESTABLISHED, name=b"\0bus")
    kernel.listening = [ul._Diag(72, ul._TCP_LISTEN, name=b"\0bus", icons=())]
    assert ul.listening_inode(_FdSock(own_fd)) == 72  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "case",
    [
        "no-reply",
        "not-connected",
        "queued-twice",
        "never-settles",
        "no-dump",
        "served-unnamed",
        "two-alike",
        "served-unknown",
    ],
)
def test_a_listener_the_kernel_does_not_name_once_is_none(
    kernel: Kernel, own_fd: int, case: str
) -> None:
    kernel.mine = [kernel.accepted(50)]
    kernel.sockets[50] = ul._Diag(50, ESTABLISHED, name=b"\0bus")
    kernel.listening = [ul._Diag(72, ul._TCP_LISTEN, name=b"\0bus")]
    if case == "no-reply":
        kernel.mine = [None]
    elif case == "not-connected":
        kernel.mine = [ul._Diag(kernel.own, 7)]
    elif case == "queued-twice":
        kernel.mine = [kernel.queued()]
        kernel.listening = [
            ul._Diag(70, ul._TCP_LISTEN, icons=(kernel.own,)),
            ul._Diag(71, ul._TCP_LISTEN, icons=(kernel.own,)),
        ]
    elif case == "never-settles":
        # Queued by no listener on every read: the server ended its end of it.
        kernel.mine = [kernel.queued()]
    elif case == "no-dump":
        kernel.listening = None
    elif case == "served-unnamed":
        kernel.sockets[50] = ul._Diag(50, ESTABLISHED)
    elif case == "two-alike":
        kernel.listening.append(ul._Diag(73, ul._TCP_LISTEN, name=b"\0bus"))
    else:
        del kernel.sockets[50]
    assert ul.listening_inode(_FdSock(own_fd)) is None  # type: ignore[arg-type]
    if case == "never-settles":
        assert kernel.dumps == ul._FIND_TRIES


def test_off_linux_no_listener_is_looked_for(monkeypatch: pytest.MonkeyPatch, own_fd: int) -> None:
    def unread(*_a: object) -> None:
        pytest.fail("a socket was read off Linux")

    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(ul, "_one", unread)
    monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", unread)
    assert ul.listening_inode(_FdSock(own_fd)) is None  # type: ignore[arg-type]
    assert ul.namespace_relation(_FdSock(own_fd), os.getpid()) is None  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# The process at the number holds the listening socket
# ---------------------------------------------------------------------------


class Holders:
    """Who holds which socket, each process's children, and each one's namespace."""

    LISTENING = 70

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.held: dict[int, set[int]] = {}
        self.children: dict[int, list[int]] = {}
        self.relations: dict[int, UserNamespaceRelation | None] = {}
        self.read: list[int] = []
        monkeypatch.setattr(ul, "_holds", self.holds)
        monkeypatch.setattr(ul, "_children", lambda pid: self.children.get(pid, []))
        monkeypatch.setattr(platform_compat, "user_namespace_relation", self.relation)

    def holds(self, listening: int, pid: int) -> bool:
        return listening in self.held.get(pid, set())

    def relation(self, pid: int, *, proof: Any = None, pidfd: Any = None) -> Any:
        """As the real read does: the proof decides inside the pin, then the namespace."""
        assert pidfd is None
        self.read.append(pid)
        if proof is not None and not proof(pid):
            return None
        return self.relations.get(pid, UserNamespaceRelation.SAME)


@pytest.fixture
def holders(monkeypatch: pytest.MonkeyPatch) -> Holders:
    return Holders(monkeypatch)


def test_the_process_that_holds_the_listening_socket_is_the_listener(holders: Holders) -> None:
    holders.held[10] = {Holders.LISTENING}
    assert ul._is_the_listener(Holders.LISTENING, 10)
    assert holders.read == []


def test_a_launcher_whose_child_in_this_namespace_holds_it_is_the_listener(
    holders: Holders,
) -> None:
    # at-spi-bus-launcher hands its listening socket to dbus-broker and closes its own.
    holders.children[10] = [11, 12]
    holders.held[12] = {Holders.LISTENING}
    assert ul._is_the_listener(Holders.LISTENING, 10)
    assert holders.read == [11, 12]


@pytest.mark.parametrize(
    "relation",
    [
        UserNamespaceRelation.DESCENDANT,
        UserNamespaceRelation.OUTSIDE,
        UserNamespaceRelation.SAME_MAP,
        None,
    ],
)
def test_a_child_outside_this_namespace_holding_it_proves_nothing(
    holders: Holders, relation: UserNamespaceRelation | None
) -> None:
    holders.children[10] = [11]
    holders.held[11] = {Holders.LISTENING}
    holders.relations[11] = relation
    assert not ul._is_the_listener(Holders.LISTENING, 10)


def test_a_process_that_took_the_number_holds_nothing_and_is_not_the_listener(
    holders: Holders,
) -> None:
    holders.children[10] = [11]
    holders.held[11] = {Holders.LISTENING + 1}
    assert not ul._is_the_listener(Holders.LISTENING, 10)


# ---------------------------------------------------------------------------
# The relation, read through the socket
# ---------------------------------------------------------------------------


class Reads:
    """The pidfd the socket gives and every relation read, as a test plants them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pidfd: int | None = -1
        self.listening: int | None = Holders.LISTENING
        self.asked: list[tuple[int, dict[str, Any]]] = []
        self.proven: list[tuple[int, int]] = []
        monkeypatch.setattr(platform_compat, "IS_LINUX", True)
        monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _s: self.pidfd)
        monkeypatch.setattr(ul, "listening_inode", lambda _s: self.listening)
        monkeypatch.setattr(platform_compat, "user_namespace_relation", self.relation)
        monkeypatch.setattr(ul, "_is_the_listener", self.is_the_listener)

    def relation(self, pid: int, **kw: Any) -> Any:
        self.asked.append((pid, kw))
        if "pidfd" in kw:
            os.fstat(kw["pidfd"])  # still open while it is read
        proof = kw.get("proof")
        if proof is not None and not proof(pid):
            return None
        return UserNamespaceRelation.DESCENDANT

    def is_the_listener(self, listening: int, pid: int) -> bool:
        self.proven.append((listening, pid))
        return True


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> Reads:
    return Reads(monkeypatch)


def test_with_the_kernels_pidfd_the_listener_is_read_pinned_by_it(reads: Reads) -> None:
    reads.pidfd = os.open(os.devnull, os.O_RDONLY)
    relation = ul.namespace_relation(object(), 300)  # type: ignore[arg-type]
    assert relation is UserNamespaceRelation.DESCENDANT
    assert reads.asked == [(300, {"pidfd": reads.pidfd, "proof": None})]
    assert reads.proven == []
    with pytest.raises(OSError):
        os.fstat(reads.pidfd)


def test_without_it_the_process_at_the_number_must_hold_the_listening_socket(
    reads: Reads,
) -> None:
    relation = ul.namespace_relation(object(), 300)  # type: ignore[arg-type]
    assert relation is UserNamespaceRelation.DESCENDANT
    ((pid, kw),) = reads.asked
    assert pid == 300 and set(kw) == {"proof"}
    assert reads.proven == [(Holders.LISTENING, 300)]


@pytest.mark.parametrize("kernel", ["peer-pidfd", "no-peer-pidfd"])
@pytest.mark.parametrize("read", [True, False], ids=["read", "unread"])
def test_a_read_inside_the_pin_is_asked_once_the_listener_is_proven(
    reads: Reads, kernel: str, read: bool
) -> None:
    if kernel == "peer-pidfd":
        reads.pidfd = os.open(os.devnull, os.O_RDONLY)
    asked: list[tuple[int, int]] = []

    def inside(pid: int) -> bool:
        asked.append((pid, len(reads.proven)))
        return read

    relation = ul.namespace_relation(object(), 300, inside=inside)  # type: ignore[arg-type]
    assert relation is (UserNamespaceRelation.DESCENDANT if read else None)
    # Without the kernel's pidfd the process is shown to hold the socket first.
    assert asked == [(300, 0 if kernel == "peer-pidfd" else 1)]


@pytest.mark.parametrize("case", ["no-pidfd", "no-listening-socket"])
def test_a_listener_that_cannot_be_told_from_the_number_is_none(reads: Reads, case: str) -> None:
    if case == "no-pidfd":
        reads.pidfd = None
    else:
        reads.listening = None
    assert ul.namespace_relation(object(), 300) is None  # type: ignore[arg-type]
    assert reads.asked == []


# ---------------------------------------------------------------------------
# Real sockets of this process
# ---------------------------------------------------------------------------


@pytest.fixture
def short_dir(short_sock_dir: Path) -> str:
    """A directory whose socket paths fit ``sun_path`` on any runner."""
    return str(short_sock_dir)


def _listen(address: str) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(address)
    server.listen(4)
    return server


def _inode(sock: socket.socket) -> int:
    return os.fstat(sock.fileno()).st_ino


@LINUX_ONLY
@pytest.mark.parametrize("kind", ["path", "abstract"])
def test_a_real_connection_names_its_listener_queued_and_accepted(
    short_dir: str, kind: str
) -> None:
    address = os.path.join(short_dir, "s")
    if kind == "abstract":
        address = "\0" + address
    with _listen(address) as server, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(address)
        assert ul.listening_inode(client) == _inode(server)
        conn, _ = server.accept()
        with conn:
            assert ul.listening_inode(client) == _inode(server)
        # The server ended its end: no listener is named for it.
        assert ul.listening_inode(client) is None


@LINUX_ONLY
def test_a_path_bound_again_names_the_listener_each_connection_reached(short_dir: str) -> None:
    path = os.path.join(short_dir, "s")
    with _listen(path) as first, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as early:
        early.connect(path)
        reached_first, _ = first.accept()
        os.unlink(path)
        with _listen(path) as second, socket.socket(socket.AF_UNIX) as late, reached_first:
            late.connect(path)
            reached_second, _ = second.accept()
            with reached_second:
                assert ul.listening_inode(early) == _inode(first)
                assert ul.listening_inode(late) == _inode(second)


@LINUX_ONLY
def test_this_process_holds_its_own_listening_socket(short_dir: str) -> None:
    with _listen(os.path.join(short_dir, "s")) as server:
        assert ul._holds(_inode(server), os.getpid())
        assert not ul._holds(_inode(server) + 1, os.getpid())


@LINUX_ONLY
def test_a_child_holding_the_listening_socket_proves_this_process_its_listener(
    short_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As ``at-spi-bus-launcher`` does for dbus-broker: the socket handed to a child in
    this namespace, and the launcher's own copy closed."""
    monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    path = os.path.join(short_dir, "s")
    server = _listen(path)
    listening = _inode(server)
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
        pass_fds=[server.fileno()],
    )
    try:
        server.close()
        if not os.path.exists(f"/proc/{os.getpid()}/task/{os.getpid()}/children"):
            pytest.skip("this kernel does not list a process's children")
        assert child.pid in ul._children(os.getpid())
        assert not ul._holds(listening, os.getpid())
        assert ul._holds(listening, child.pid)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(path)
            assert ul.namespace_relation(client, os.getpid()) is UserNamespaceRelation.SAME
    finally:
        assert child.stdin is not None
        child.stdin.close()
        child.wait(timeout=default_timeout())
    # Once the child has ended nobody holds it, and the number proves nothing.
    assert not ul._is_the_listener(listening, os.getpid())
