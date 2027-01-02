"""``sock_diag``, and the two Linux ``/proc/net/tcp`` lookups that ask it first."""

from __future__ import annotations

import ipaddress
import os
import socket
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import platform_compat, platform_compat_ports, sock_diag

linux_only = pytest.mark.skipif(
    not platform_compat.IS_LINUX, reason="NETLINK_SOCK_DIAG is Linux-only"
)


@pytest.fixture
def listener():
    """A real loopback LISTEN socket on an ephemeral port, closed after the test."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    try:
        yield sock.getsockname()[1], os.fstat(sock.fileno()).st_ino
    finally:
        sock.close()


@linux_only
def test_reports_a_real_loopback_listener_with_its_inode(listener):
    port, inode = listener
    rows = sock_diag.listen_sockets(port)
    if rows is None:
        pytest.skip("this kernel or sandbox refuses NETLINK_SOCK_DIAG")
    assert ("127.0.0.1", inode) in rows


@linux_only
def test_fast_path_and_the_proc_table_both_name_the_listener(listener):
    """The netlink answer and the ``/proc/net/tcp{,6}`` parse both carry its inode.

    ``/proc/self/..`` is the same directory as ``/proc`` but not equal to
    ``Path("/proc")``, so it takes the ``/proc`` read the fast path replaces.
    Membership, not equality: an unrelated host listener on the same port number
    in the other address family is in both answers too.
    """
    port, inode = listener
    fast = platform_compat_ports._linux_loopback_listener_inodes(port, Path("/proc"))
    slow = platform_compat_ports._linux_loopback_listener_inodes(port, Path("/proc/self/.."))
    assert str(inode) in fast
    assert str(inode) in slow


@linux_only
def test_this_process_owns_its_own_listener(listener):
    port, _inode = listener
    assert platform_compat.process_owns_loopback_listener(os.getpid(), port) is True


def _bound(family: int, address: str):
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((address, 0))
    except OSError as exc:
        sock.close()
        pytest.skip(f"cannot bind {address}: {exc}")
    sock.listen(1)
    return sock


@linux_only
@pytest.mark.parametrize(
    "family, address",
    [(socket.AF_INET, "127.0.0.2"), (socket.AF_INET6, "::1")],
    ids=["interface-address", "v6-loopback-only"],
)
@pytest.mark.parametrize("proc_root", [None, Path("/proc/self/..")], ids=["netlink", "proc"])
def test_a_gateway_bound_off_127_0_0_1_still_proves_its_port(family, address, proc_root):
    """A gateway on one interface address, or on ``::1`` alone, has no socket that
    answers 127.0.0.1. Boot's marker prune and sibling-port check read the proof as
    "that gateway is alive", so it must still hold for such a gateway."""
    from kiro_crew.cli_server import _gateway_owns_port

    sock = _bound(family, address)
    try:
        port = sock.getsockname()[1]
        assert platform_compat.process_owns_port_listener(os.getpid(), port, proc_root=proc_root)
        with (
            patch("kiro_crew.cli_server.run_marker.read_pid", return_value=os.getpid()),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
        ):
            assert _gateway_owns_port(port) is True
    finally:
        sock.close()


@linux_only
def test_another_pid_on_the_port_does_not_prove_it(listener):
    port, _inode = listener
    assert platform_compat.process_owns_port_listener(os.getppid(), port) is False


@linux_only
def test_falls_back_to_proc_when_netlink_is_refused(listener):
    port, inode = listener
    with patch.object(sock_diag.socket, "socket", side_effect=OSError("refused")):
        assert sock_diag.listen_sockets(port) is None
        found = platform_compat_ports._linux_loopback_listener_inodes(port, Path("/proc"))
    assert found is not None and str(inode) in found


class _TruncatedReply:
    """A netlink socket whose reply header claims more bytes than it carries."""

    def settimeout(self, _seconds):
        pass

    def sendall(self, _data):
        pass

    def recv(self, _size):
        return sock_diag._NLMSG_HEADER.pack(4096, sock_diag._SOCK_DIAG_BY_FAMILY, 0, 1, 0)

    def close(self):
        pass


def test_a_reply_that_does_not_parse_is_no_answer():
    with patch.object(sock_diag.socket, "socket", return_value=_TruncatedReply(), create=True):
        assert sock_diag.listen_sockets(6776) is None


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_an_impossible_port_is_no_answer(port):
    assert sock_diag.listen_sockets(port) is None


@pytest.mark.parametrize(
    ("family", "address", "text"),
    [
        (socket.AF_INET, "127.0.0.1", "127.0.0.1"),
        (socket.AF_INET6, "::", "::"),
        (socket.AF_INET6, "::ffff:127.0.0.1", "::ffff:127.0.0.1"),
    ],
)
def test_address_text_spells_a_mapped_address_the_same_on_every_python(family, address, text):
    raw = ipaddress.ip_address(address).packed.ljust(16, b"\0")
    assert sock_diag._address_text(family, raw) == text


@pytest.fixture
def connection():
    """Opens one loopback connection: its server end, its client end, the client socket."""
    opened: list[socket.socket] = []

    def connect(server_address: str = "127.0.0.1", client_address: str = "127.0.0.1"):
        def family(address: str) -> int:
            return socket.AF_INET6 if ":" in address else socket.AF_INET

        try:
            server = socket.socket(family(server_address), socket.SOCK_STREAM)
            opened.append(server)
            if server_address == "::":
                server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            server.bind((server_address, 0))
            server.listen(1)
            client = socket.socket(family(client_address), socket.SOCK_STREAM)
            opened.append(client)
            client.connect((client_address, server.getsockname()[1]))
        except OSError as exc:
            pytest.skip(f"no connection {client_address} to {server_address}: {exc}")
        accepted, _peer = server.accept()
        opened.append(accepted)
        return accepted.getsockname()[:2], accepted.getpeername()[:2], client

    yield connect
    for sock in opened:
        sock.close()


@linux_only
@pytest.mark.parametrize(
    "server_address, client_address",
    [
        ("127.0.0.1", "127.0.0.1"),
        ("::1", "::1"),
        ("::", "127.0.0.1"),
        ("::", "::1"),
        ("127.0.0.1", "::ffff:127.0.0.1"),
        ("::", "::ffff:127.0.0.1"),
    ],
)
def test_the_kernel_and_the_table_name_the_same_end_of_a_connection(
    connection, server_address, client_address
):
    server, client, sock = connection(server_address, client_address)
    me = frozenset({os.getpid()})
    with patch.object(sock_diag, "established_inode", return_value=None):
        assert platform_compat.get_tcp_peer_pids(server, client, me) == me
    if sock_diag.listen_sockets(server[1]) is None:
        pytest.skip("this kernel or sandbox refuses NETLINK_SOCK_DIAG")
    assert sock_diag.established_inode(client, server) == os.fstat(sock.fileno()).st_ino

    sock.close()
    assert sock_diag.established_inode(client, server) is None


@linux_only
def test_an_answer_from_the_kernel_spares_the_table(connection, monkeypatch):
    server, client, sock = connection()
    inode = os.fstat(sock.fileno()).st_ino
    monkeypatch.setattr(sock_diag, "established_inode", lambda *_ends: inode)
    read: list[str] = []
    real = Path.read_text
    monkeypatch.setattr(
        Path, "read_text", lambda self, *a, **k: read.append(str(self)) or real(self, *a, **k)
    )
    me = frozenset({os.getpid()})
    assert platform_compat.get_tcp_peer_pids(server, client, me) == me
    assert [path for path in read if path.startswith("/proc/net/")] == []


_LOCAL, _REMOTE = ("127.0.0.1", 40000), ("127.0.0.1", 7777)
_V4, _V6 = socket.AF_INET, socket.AF_INET6


def _row(local=_LOCAL, remote=_REMOTE, **changed) -> SimpleNamespace:
    """One socket of the kernel's table, with the fields in *changed* replaced."""
    row = {"family": _V4, "state": 1, "device": 0, "inode": 555}
    row |= {"source": local[0], "sport": local[1], "destination": remote[0], "dport": remote[1]}
    return SimpleNamespace(**(row | changed))


def _message(kind: int, seq: int, body: bytes = b"", *, flags: int = 2, extra: int = 0) -> bytes:
    """A netlink message that claims to be *extra* bytes longer than it is."""
    size = sock_diag._NLMSG_HEADER.size + len(body) + extra
    return sock_diag._NLMSG_HEADER.pack(size, kind, flags, seq, 0) + body


def _listed(row: SimpleNamespace, seq: int = 1, **header) -> bytes:
    body = sock_diag._DIAG_MSG.pack(
        row.family,
        row.state,
        0,
        0,
        row.sport.to_bytes(2, "big"),
        row.dport.to_bytes(2, "big"),
        ipaddress.ip_address(row.source).packed,
        ipaddress.ip_address(row.destination).packed,
        row.device,
        *(0,) * 4,
        row.inode,
    )
    return _message(20, seq, body, **header)


class _Kernel:
    """A netlink socket of a kernel whose TCP table is *rows*.

    It lists every socket of the family, ports and states asked for. *spoil* maps the address family asked about and its
    replies to the replies given instead.
    """

    def __init__(self, rows, spoil=None):
        self.rows, self.spoil = rows, spoil
        self.replies: list = []
        self.asked: list[tuple[int, int]] = []
        self.timeout = None
        self.clock = 0.0

    def close(self):
        pass

    def monotonic(self) -> float:
        return self.clock

    def settimeout(self, seconds):
        if seconds < 0:
            raise ValueError("Timeout value out of range")
        self.timeout = seconds

    def sendall(self, request):
        _size, _kind, flags, seq, _pid, family, _tcp, _ext, states, *ports = struct.unpack_from(
            "=IHHII BBBxI 2s2s", request
        )
        sport, dport = (int.from_bytes(port, "big") for port in ports)
        rows = [
            row
            for row in self.rows
            if row.family == family
            and states >> row.state & 1
            and sport in (0, row.sport)
            and dport in (0, row.dport)
        ]
        assert flags == 0x301, "not a request for a listing"
        self.asked.append((sport, dport))
        self.replies = [b"".join(_listed(row, seq) for row in rows)] if rows else []
        self.replies.append(_message(3, seq, bytes(4)))
        if self.spoil is not None:
            self.replies = self.spoil(family, self.replies)

    def recv(self, _size):
        assert self.timeout is not None and self.timeout <= 1, "the wait has no bound"
        self.clock += 0.03
        reply = self.replies.pop(0) if self.replies else TimeoutError("timed out")
        if isinstance(reply, Exception):
            raise reply
        return reply


def _asked(monkeypatch, rows, spoil=None) -> _Kernel:
    kernel = _Kernel(rows, spoil)
    monkeypatch.setattr(sock_diag.socket, "AF_NETLINK", 16, raising=False)
    monkeypatch.setattr(sock_diag.socket, "socket", lambda *_args: kernel)
    monkeypatch.setattr(sock_diag, "time", kernel, raising=False)
    return kernel


def test_a_listener_check_asks_only_for_its_port(monkeypatch):
    rows = [_row(state=10, sport=port, inode=port) for port in (7777, 8888)]
    kernel = _asked(monkeypatch, rows)
    assert sock_diag.listen_sockets(7777) == [("127.0.0.1", 7777)]
    assert kernel.asked == [(7777, 0), (7777, 0)]


def _table_text(rows) -> str:
    """*rows* as ``/proc/net/tcp`` prints them."""

    def end(address: str, port: int) -> str:
        raw = ipaddress.ip_address(address).packed
        words = (raw[at : at + 4] for at in range(0, len(raw), 4))
        text = "".join(f"{int.from_bytes(word, sys.byteorder):08X}" for word in words)
        return f"{text}:{port:04X}"

    return "header\n" + "".join(
        f"0: {end(row.source, row.sport)} {end(row.destination, row.dport)} {row.state:02X}"
        f" 0:0 00:0 0 0 0 {row.inode}\n"
        for row in rows
    )


_MAPPED = {"family": _V6, "source": "::ffff:127.0.0.1", "destination": "::ffff:127.0.0.1"}

#: Kernel tables that list one pair of endpoints, each as the changes to its rows, and
#: whether the kernel's listing alone names the socket. The inode is which of two sockets.
_TABLES = {
    "one connection": ([{}], True),
    "one IPv4-mapped connection": ([_MAPPED], True),
    "nothing": ([], False),
    "two with the same ends": ([{}, {"inode": 1}], False),
    "a second one bound to a device": ([{}, {"device": 7, "inode": 1}], False),
    "only one bound to a device": ([{"device": 7}], False),
    "a second one in IPv4-mapped form": ([{}, _MAPPED | {"inode": 1}], False),
    "a second one without an inode": ([{}, {"inode": None}], False),
    "a closed one with the same ends": ([{"state": 6, "inode": None}, {}], True),
    "another address on the same ports": ([{"source": "127.0.0.2", "inode": 1}, {}], True),
}


@linux_only
@pytest.mark.parametrize("name", _TABLES)
def test_the_kernels_listing_is_never_surer_than_the_table(monkeypatch, connection, name):
    """Two sockets with the same two ends name nobody, whichever way they are read."""
    changes, named = _TABLES[name]
    held = [os.fstat(connection()[2].fileno()).st_ino for _ in range(2)]
    rows = [_row(**change) for change in changes]
    for row in rows:
        row.inode = 0 if row.inode is None else held[row.inode == 1]
    tables = {
        "/proc/net/tcp": _table_text(row for row in rows if row.family == _V4),
        "/proc/net/tcp6": _table_text(row for row in rows if row.family == _V6),
    }
    real = Path.read_text
    monkeypatch.setattr(
        Path, "read_text", lambda self, *a, **k: tables.get(str(self)) or real(self, *a, **k)
    )
    me = frozenset({os.getpid()})
    with patch.object(sock_diag, "established_inode", return_value=None):
        by_table = platform_compat.get_tcp_peer_pids(_REMOTE, _LOCAL, me)

    _asked(monkeypatch, rows)
    assert platform_compat.get_tcp_peer_pids(_REMOTE, _LOCAL, me) == by_table
    assert sock_diag.established_inode(_LOCAL, _REMOTE) == (held[0] if named else None)


def _instead(**changed):
    """The listing holds this connection with *changed* fields, not the one asked for."""
    return lambda ends, seq, _whole: [
        _listed(_row(*ends, **changed), seq),
        _message(3, seq, bytes(4)),
    ]


#: Each way the listing can fail: from the two ends asked about, the request's number and
#: the whole replies, the replies given instead.
_NO_ANSWER = {
    "other source address": _instead(source="127.0.0.2"),
    "other source port": _instead(sport=1),
    "other destination address": _instead(destination="127.0.0.2"),
    "other destination port": _instead(dport=1),
    "not established": _instead(state=8),
    "no inode": _instead(inode=0),
    "bound to a device": _instead(device=7),
    "unknown address family": _instead(family=1),
    "an error message": lambda _ends, seq, _whole: [_message(2, seq, bytes(4))],
    "an error after the row": lambda _ends, seq, whole: [
        whole[0],
        _message(2, seq, bytes(4)),
        whole[1],
    ],
    "another request's answer": lambda ends, seq, _whole: [
        _listed(_row(*ends), seq + 7),
        _message(3, seq, bytes(4)),
    ],
    "table changed while it was listed": lambda ends, seq, _whole: [
        _listed(_row(*ends), seq, flags=0x12),
        _message(3, seq, bytes(4)),
    ],
    "table changed at the end": lambda _ends, seq, whole: [
        whole[0],
        _message(3, seq, bytes(4), flags=0x12),
    ],
    "ended early with an error": lambda _ends, seq, whole: [
        whole[0],
        _message(3, seq, b"\xff" * 4),
    ],
    "never finished": lambda _ends, _seq, whole: whole[:1],
    "longer than what came": lambda ends, seq, whole: [_listed(_row(*ends), seq, extra=8)]
    + whole[1:],
    "a row cut short": lambda _ends, seq, whole: [whole[0] + _message(20, seq, bytes(8))]
    + whole[1:],
    "cut short": lambda _ends, _seq, whole: [whole[0][:-4], *whole[1:]],
    "a header cut short": lambda _ends, _seq, whole: [whole[0] + bytes(8), *whole[1:]],
    "empty after the row": lambda _ends, _seq, whole: [whole[0], b"", whole[1]],
    "late": lambda _ends, _seq, _whole: [],
    "not permitted": lambda _ends, _seq, _whole: [PermissionError("refused")],
}


def _spoiled(monkeypatch, failure: str, local, remote) -> None:
    """The kernel lists the connection, but its IPv4 listing fails as *failure* says."""

    def spoil(family, replies):
        if family != _V4:
            return replies
        seq = sock_diag._NLMSG_HEADER.unpack_from(replies[0])[3]
        return _NO_ANSWER[failure]((local, remote), seq, replies)

    _asked(monkeypatch, [_row(local, remote)], spoil)


@pytest.mark.parametrize("failure", _NO_ANSWER)
def test_any_other_answer_is_no_answer(monkeypatch, failure):
    _spoiled(monkeypatch, failure, _LOCAL, _REMOTE)
    assert sock_diag.established_inode(_LOCAL, _REMOTE) is None


@pytest.mark.parametrize("late", ["never", "after the time limit"])
def test_one_address_family_without_an_answer_is_no_answer(monkeypatch, late):
    """The IPv4 listing is whole and names one socket, but IPv6 could hold a second."""

    def spoil(family, replies):
        if family == _V4:
            return replies
        return [] if late == "never" else [_listed(_row(sport=1), seq=2)] * 9 + replies

    _asked(monkeypatch, [_row()], spoil)
    assert sock_diag.established_inode(_LOCAL, _REMOTE) is None


@linux_only
@pytest.mark.parametrize("failure", [*_NO_ANSWER, "no netlink socket", "no netlink on this OS"])
def test_without_an_answer_the_table_names_the_owner(monkeypatch, connection, failure):
    server, client, _sock = connection()
    if failure == "no netlink socket":
        refused = OSError("address family not supported")
        monkeypatch.setattr(sock_diag.socket, "socket", MagicMock(side_effect=refused))
    elif failure == "no netlink on this OS":
        monkeypatch.delattr(sock_diag.socket, "AF_NETLINK")
    else:
        _spoiled(monkeypatch, failure, client, server)
    assert sock_diag.established_inode(client, server) is None
    me = frozenset({os.getpid()})
    assert platform_compat.get_tcp_peer_pids(server, client, me) == me
