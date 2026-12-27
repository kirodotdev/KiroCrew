"""The browser end of an app host pod's forward: it passes on only its own link's requests.

A pod of one name has the same port on every host (``pod/runtime_ports.py``), and the
browser forward (``host_pod_transport.open_browser_forward``) is on that port here. A tab
still open on an earlier host's link (``kc-pod-<port>-<old job>.localhost:<port>``) would
otherwise send that host's pod cookie to whichever host's pod the port reaches now. So
:class:`LinkRelay` listens at the pod's port on ``127.0.0.1`` and ``[::1]``, reads each
connection's first request head, and connects it to the lane's forward only when that head
carries exactly one ``Host`` and it is the link name the forward was opened for (on port 80
also without its port, as a browser sends HTTP's default port). Any other connection is
closed before a byte of it goes upstream.

The pod's sign-in token never goes into the link itself (:meth:`LinkRelay.hand_over`). The
link carries a one-time hand-over target, and the relay answers a request for it with a
redirect to the token's URL. A browser on another computer, whose link reaches that
computer's own loopback, then sends that computer only the hand-over target, which is
worth nothing anywhere but here.
"""

from __future__ import annotations

import secrets
import socket
import sys
import threading
from collections.abc import Iterable
from typing import Optional

#: The most bytes of a request head the relay reads before it decides.
HEAD_BYTES = 16384
#: The most seconds a connection may take to send its request head.
HEAD_SECS = 10.0
#: How often an accept loop looks whether its relay was closed.
_ACCEPT_POLL_SECS = 0.5
_LOOPBACK = "127.0.0.1"
#: The query parameter a hand-over target carries.
HAND_OVER_PARAM = "kc_open"


def request_target(head: bytes) -> bytes:
    """The target of request *head*'s ``GET`` line, or ``b""`` for any other method."""
    parts = head.split(b"\r\n", 1)[0].split(b" ")
    return parts[1] if len(parts) == 3 and parts[0] == b"GET" else b""


#: The most bytes of a pod's answer :func:`admitted_name` reads.
_PROBE_BYTES = 4096
#: What a pod's gateway answers a ``Host`` it does not serve.
_HOST_REFUSED = b"Host header not allowed"


def admitted_name(upstream_port: int, host: str) -> str:
    """*host*, or its untagged name when the pod behind *upstream_port* refuses the tag
    (``open_browser_forward`` then opens nothing).

    A pod of a commit before tagged links existed serves only ``kc-pod-<port>.localhost``
    and answers a tagged ``Host`` ``403 Host header not allowed``, so its link would never
    open. Asked once, through the forward, before the relay is made. Any other answer, or
    none within :data:`HEAD_SECS`, keeps the tag.
    """
    from kiro_crew.dashboard.urls import untagged_pod_link_origin

    untagged = untagged_pod_link_origin(f"http://{host}")
    if not untagged:
        return host
    got = b""
    try:
        with socket.create_connection((_LOOPBACK, upstream_port), HEAD_SECS) as sock:
            sock.settimeout(HEAD_SECS)
            sock.sendall(
                f"GET /api/version HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
            )
            while len(got) < _PROBE_BYTES:
                chunk = sock.recv(_PROBE_BYTES - len(got))
                if not chunk:
                    break
                got += chunk
    except OSError:
        pass
    if got.split(b" ", 2)[1:2] == [b"403"] and _HOST_REFUSED in got:
        return untagged.split("://", 1)[1]
    return host


def _redirect(location: bytes) -> bytes:
    return (
        b"HTTP/1.1 303 See Other\r\nLocation: " + location + b"\r\nCache-Control: no-store\r\n"
        b"Referrer-Policy: no-referrer\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    )


def request_host(head: bytes) -> Optional[bytes]:
    """The one ``Host`` value of request *head*, lowercased; ``None`` for none or several."""
    lines = head.split(b"\r\n\r\n", 1)[0].split(b"\r\n")[1:]
    found = [line[5:].strip().lower() for line in lines if line[:5].lower() == b"host:"]
    return found[0] if len(found) == 1 else None


def listen(family: int, host: str, port: int) -> socket.socket:
    """A socket listening on *host*:*port*; ``OSError`` when the address is taken.

    The port is bound again by the next open of the pod while connections the relay ended
    are still in ``TIME_WAIT``, so it is ``SO_REUSEADDR`` (which binds no socket beside a
    listening one) on POSIX, and ``SO_EXCLUSIVEADDRUSE`` where it exists (Windows), where
    ``SO_REUSEADDR`` would let another program bind beside it.
    """
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
        sock.listen(16)
    except BaseException:
        sock.close()
        raise
    return sock


def _end(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    sock.close()


def _pump(src: socket.socket, dst: socket.socket) -> None:
    """Copy *src* to *dst* until *src* ends, then end *dst*'s writing side."""
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class LinkRelay:
    """Connects each connection to *listeners* whose request head names *host* to
    ``127.0.0.1:<upstream_port>``, and closes every other one."""

    def __init__(self, listeners: Iterable[socket.socket], upstream_port: int, host: str):
        self._listeners = list(listeners)
        self._upstream_port = upstream_port
        name = host.lower().encode("ascii")
        self._hosts = {name, name[: -len(b":80")]} if name.endswith(b":80") else {name}
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._open: set[socket.socket] = set()
        self._hand_over: Optional[tuple[bytes, bytes]] = None
        for sock in self._listeners:
            sock.settimeout(_ACCEPT_POLL_SECS)
            threading.Thread(target=self._accept, args=(sock,), daemon=True).start()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self) -> None:
        """Stop listening and end every connection it carries. Safe to repeat."""
        with self._lock:
            self._closed.set()
            socks = self._listeners + list(self._open)
            self._listeners, self._open = [], set()
        for sock in socks:
            _end(sock)

    def hand_over(self, location: str) -> str:
        """Arm a new hand-over target and return it; a ``GET`` of it is sent to *location*.

        *location* is a path on the link (the pod's sign-in URL). The target replaces any
        earlier one and works for the relay's life, as the token's URL would.
        """
        target = f"/?{HAND_OVER_PARAM}={secrets.token_urlsafe(32)}"
        with self._lock:
            self._hand_over = (target.encode("ascii"), location.encode("ascii"))
        return target

    def _track(self, sock: socket.socket) -> bool:
        with self._lock:
            if not self._closed.is_set():
                self._open.add(sock)
                return True
        return False

    def _accept(self, listener: socket.socket) -> None:
        while not self._closed.is_set():
            try:
                conn, _addr = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        upstream: Optional[socket.socket] = None
        try:
            if not self._track(conn):
                return
            conn.settimeout(HEAD_SECS)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(HEAD_BYTES - len(head)) if len(head) < HEAD_BYTES else b""
                if not chunk:
                    return
                head += chunk
            if request_host(head) not in self._hosts:
                return
            # Matched and spent in one step: the redirect carries the token, so a target
            # opened again (history, the back button) is passed to the pod like any other.
            with self._lock:
                armed = self._hand_over
                spent = armed is not None and secrets.compare_digest(request_target(head), armed[0])
                if spent:
                    self._hand_over = None
            if armed is not None and spent:
                conn.sendall(_redirect(armed[1]))
                return
            upstream = socket.create_connection((_LOOPBACK, self._upstream_port), HEAD_SECS)
            if not self._track(upstream):
                return
            conn.settimeout(None)
            upstream.settimeout(None)
            upstream.sendall(head)
            back = threading.Thread(target=_pump, args=(upstream, conn), daemon=True)
            back.start()
            _pump(conn, upstream)
            back.join()
        except OSError:
            pass
        finally:
            for sock in (conn, upstream):
                if sock is not None:
                    with self._lock:
                        self._open.discard(sock)
                    _end(sock)


__all__ = [
    "HAND_OVER_PARAM",
    "admitted_name",
    "HEAD_BYTES",
    "HEAD_SECS",
    "LinkRelay",
    "listen",
    "request_host",
    "request_target",
]
