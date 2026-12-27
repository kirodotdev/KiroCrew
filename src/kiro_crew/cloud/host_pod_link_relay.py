"""The browser end of an app host pod's forward: it passes on only its own link's requests.

A pod of one name has the same port on every host (``pod/runtime_ports.py``), and the
browser forward (``host_pod_transport.open_browser_forward``) is on that port here. A tab
still open on an earlier host's link (``kc-pod-<port>-<old job>.localhost:<port>``) would
otherwise send that host's pod cookie to whichever host's pod the port reaches now. So
:class:`LinkRelay` listens at the pod's port on ``127.0.0.1`` and ``[::1]``, reads each
connection's first request head, and connects it to the lane's forward only when that head
carries exactly one ``Host`` and it is the link name the forward was opened for. Any other
connection is closed before a byte of it goes upstream.
"""

from __future__ import annotations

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
        self._host = host.lower().encode("ascii")
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._open: set[socket.socket] = set()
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
            if request_host(head) != self._host:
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


__all__ = ["HEAD_BYTES", "HEAD_SECS", "LinkRelay", "listen", "request_host"]
