"""The browser forward of an app host pod passes on only its own link's requests.

What is pinned, against real loopback sockets: a connection whose request names the link
the forward was opened for reaches the lane's forward and its answer comes back; one that
names another host's link (a tab left open on it, with that host's pod cookie) is closed
before a byte of it reaches the lane; the next open of the same pod's port binds it again
after connections the relay carried; and a head with no ``Host``, or with two, is no link's.
"""

from __future__ import annotations

import socket
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.cloud import host_pod_link_relay as relay
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.testing.wait import default_timeout

_REPLY = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"


class _RecordingLane:
    """A lane whose forward answers every request with :data:`_REPLY` and keeps the bytes."""

    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.listeners: list[socket.socket] = []

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> Any:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind((tr.LOOPBACK, local_port))
        sock.listen(4)
        self.listeners.append(sock)
        threading.Thread(target=self._serve, args=(sock,), daemon=True).start()
        return SimpleNamespace(local_port=local_port, alive=lambda: True, close=sock.close)

    def _serve(self, sock: socket.socket) -> None:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                got = b""
                while b"\r\n\r\n" not in got:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    got += chunk
                self.received.append(got)
                conn.sendall(_REPLY)


def _link(port: int, tag: str) -> str:
    return f"kc-pod-{port}-{tag}.localhost:{port}"


def _ask(port: int, host: str) -> bytes:
    """Send one GET naming *host* with a cookie; return all that comes back."""
    with socket.create_connection((tr.LOOPBACK, port), timeout=default_timeout()) as sock:
        sock.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\nCookie: pod=secret\r\n\r\n".encode())
        got = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except ConnectionResetError:
                break
            if not chunk:
                break
            got += chunk
    return got


def test_a_tab_on_another_hosts_link_reaches_no_pod_through_the_forward() -> None:
    port = tr.free_loopback_port()
    first, second = _RecordingLane(), _RecordingLane()
    forward, _local = tr.open_browser_forward(first, port, _link(port, "a"))
    try:
        assert _ask(port, _link(port, "a")) == _REPLY
    finally:
        tr.close_forward(forward)
    assert len(first.received) == 1 and b"Cookie: pod=secret" in first.received[0]
    # The same pod on another host takes the same port: host A's tab reaches nothing there.
    forward, _local = tr.open_browser_forward(second, port, _link(port, "b"))
    try:
        assert _ask(port, _link(port, "a")) == b""
        assert _ask(port, _link(port, "b").upper()) == _REPLY
    finally:
        tr.close_forward(forward)
    assert len(second.received) == 1 and _link(port, "b").upper().encode() in second.received[0]


@pytest.mark.parametrize(
    ("head", "host"),
    [
        (b"GET / HTTP/1.1\r\nHost: a.localhost:1\r\n\r\n", b"a.localhost:1"),
        (b"GET / HTTP/1.1\r\nhOsT:  A.localhost:1 \r\nX: y\r\n\r\nbody", b"a.localhost:1"),
        (b"GET / HTTP/1.1\r\nX-Host: a.localhost:1\r\n\r\n", None),
        (b"GET / HTTP/1.1\r\nHost: a.localhost:1\r\nHost: b.localhost:1\r\n\r\n", None),
        (b"GET / HTTP/1.1\r\n\r\nHost: a.localhost:1\r\n\r\n", None),
    ],
)
def test_only_one_host_header_names_a_link(head: bytes, host: Any) -> None:
    assert relay.request_host(head) == host
