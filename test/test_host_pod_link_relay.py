"""The browser forward of an app host pod passes on only its own link's requests.

What is pinned, against real loopback sockets: a connection whose request names the link
the forward was opened for reaches the lane's forward and its answer comes back; one that
names another host's link (a tab left open on it, with that host's pod cookie) is closed
before a byte of it reaches the lane; the next open of the same pod's port binds it again
after connections the relay carried; a link on port 80 passes as a browser names it, without
the port; and a head with no ``Host``, or with two, is no link's.
"""

from __future__ import annotations

import socket
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from host_pod_port_helpers import on_a_free_port

from kiro_crew.cloud import host_pod_link_relay as relay
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.cloud import ssm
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
    on_a_free_port(_two_hosts_on_one_port)


def _two_hosts_on_one_port(port: int) -> None:
    first, second = _RecordingLane(), _RecordingLane()
    forward, _local = tr.open_browser_forward(first, port, _link(port, "a"))
    first.received.clear()  # the open's name probe (``admitted_name``)
    try:
        assert _ask(port, _link(port, "a")) == _REPLY
    finally:
        tr.close_forward(forward)
    assert len(first.received) == 1 and b"Cookie: pod=secret" in first.received[0]
    # The same pod on another host takes the same port: host A's tab reaches nothing there.
    forward, _local = tr.open_browser_forward(second, port, _link(port, "b"))
    second.received.clear()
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


def test_a_link_on_port_80_passes_as_a_browser_names_it() -> None:
    """A browser sends ``Host`` without HTTP's default port, and the relay takes that name."""
    lane = _RecordingLane()
    upstream = lane.forward(80, local_port=0, ready_secs=0)
    up_port = lane.listeners[0].getsockname()[1]
    listener = relay.listen(socket.AF_INET, tr.LOOPBACK, 0)
    port = listener.getsockname()[1]
    held = relay.LinkRelay([listener], up_port, "kc-pod-80-a.localhost:80")
    try:
        assert _ask(port, "kc-pod-80-a.localhost") == _REPLY
        assert _ask(port, "kc-pod-80-a.localhost:80") == _REPLY
        assert _ask(port, "kc-pod-80-b.localhost") == b""
    finally:
        held.close()
        upstream.close()
    assert len(lane.received) == 2


def _get(port: int, host: str, target: str) -> bytes:
    """Send one GET of *target* naming *host*; return all that comes back."""
    with socket.create_connection((tr.LOOPBACK, port), timeout=default_timeout()) as sock:
        sock.sendall(f"GET {target} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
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


def test_the_link_carries_a_hand_over_target_and_only_the_relay_hands_the_token_on() -> None:
    """A browser on another computer opens the link on its own loopback: it sends only the
    hand-over target there, and the token goes out only from this machine's relay."""
    lane = _RecordingLane()

    def _case(port: int) -> None:
        forward, _local = tr.open_browser_forward(lane, port, _link(port, "a"))
        try:
            url = forward.link_url("tok-secret")
            assert url.startswith(f"http://{_link(port, 'a')}/?{relay.HAND_OVER_PARAM}=")
            assert "tok-secret" not in url
            target = url.split(_link(port, "a"), 1)[1]
            answer = _get(port, _link(port, "a"), target)
            assert answer.startswith(b"HTTP/1.1 303 ")
            assert b"\r\nLocation: /?token=tok-secret\r\n" in answer
            # The redirect is the relay's own answer: nothing of it went to the pod, which
            # got only the name probe of the open (``admitted_name``).
            assert [head.split(b" ", 2)[1] for head in lane.received] == [b"/api/version"]
            received = len(lane.received)
            assert _get(port, _link(port, "a"), "/?token=tok-secret") == _REPLY
            assert len(lane.received) == received + 1
            assert lane.received[-1].startswith(b"GET /?token=tok-secret ")
            # Another host's link, or a guessed target, gets no redirect.
            assert _get(port, _link(port, "b"), target) == b""
            assert _get(port, _link(port, "a"), f"/?{relay.HAND_OVER_PARAM}=x") == _REPLY
            # The hand-over is spent: its target opened again (history, the back button)
            # is passed to the pod, and no second redirect carries the token.
            assert _get(port, _link(port, "a"), target) == _REPLY
        finally:
            tr.close_forward(forward)

    on_a_free_port(_case)


class _Pod:
    """A pod gateway on a free port that answers every request with *reply*."""

    def __init__(self, reply: bytes) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind((tr.LOOPBACK, 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.heads: list[bytes] = []
        threading.Thread(target=self._serve, args=(reply,), daemon=True).start()

    def _serve(self, reply: bytes) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                got = b""
                while b"\r\n\r\n" not in got:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    got += chunk
                self.heads.append(got)
                conn.sendall(reply)


_REFUSED = (
    b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nContent-Length: 24\r\n"
    b"Connection: close\r\n\r\nHost header not allowed."
)


@pytest.mark.parametrize(
    ("reply", "untagged"),
    [(_REFUSED, True), (_REPLY, False), (b"HTTP/1.1 403 Forbidden\r\n\r\nno", False)],
)
def test_a_pod_that_refuses_the_tagged_name_is_opened_at_its_untagged_one(
    reply: bytes, untagged: bool
) -> None:
    """A pod of a commit before tagged links serves ``kc-pod-<port>.localhost`` alone;
    the probe says so, and no forward is opened for it."""
    pod = _Pod(reply)
    try:
        name = relay.admitted_name(pod.port, "kc-pod-6123-a1.localhost:6123")
    finally:
        pod.sock.close()
    assert name == ("kc-pod-6123.localhost:6123" if untagged else "kc-pod-6123-a1.localhost:6123")
    assert pod.heads and b"Host: kc-pod-6123-a1.localhost:6123\r\n" in pod.heads[0]
    # An untagged name is never asked about.
    assert (
        relay.admitted_name(pod.port, "kc-pod-6123.localhost:6123") == "kc-pod-6123.localhost:6123"
    )


def test_no_forward_listens_for_a_pod_that_serves_only_the_shared_name(monkeypatch) -> None:
    """The name every host's pod on the port shares, cookie included, is never served."""
    lane = _RecordingLane()
    monkeypatch.setattr(relay, "admitted_name", lambda _p, _h: "kc-pod-1.localhost:1")
    monkeypatch.setattr(relay, "LinkRelay", lambda *_a: pytest.fail("the relay must not start"))

    def _case(port: int) -> None:
        with pytest.raises(tr.LinkNameUnsupported):
            tr.open_browser_forward(lane, port, _link(port, "a"))
        assert ssm.port_is_free(port, tr.LOOPBACK)

    on_a_free_port(_case)
