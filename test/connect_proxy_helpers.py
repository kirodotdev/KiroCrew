"""A small HTTP proxy and TLS origin on loopback for tests of requests sent through a proxy.

:class:`ConnectProxy` answers ``CONNECT``. It keeps what it was asked for and connects every
tunnel to one origin, so a test names any host without DNS and without leaving loopback.
:func:`write_certificate` makes the certificate the origin shows for those names.
"""

from __future__ import annotations

import base64
import datetime
import ipaddress
import re
import select
import socket
import ssl
import threading
from contextlib import suppress
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from kiro_crew import _ssl_compat


def write_certificate(path: Path, hosts: list[str]) -> Path:
    """A self-signed certificate for *hosts* (names and addresses) and its key, in one file."""
    key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"proxy test {path.stem}")])
    names: list[x509.GeneralName] = []
    for host in hosts:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            names.append(x509.DNSName(host))
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def _read_head(conn: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        more = conn.recv(65536)
        if not more:
            return data
        data += more
    return data


def _host_of(head: bytes) -> str:
    lines = head.decode("latin-1").split("\r\n")
    return next((x[5:].strip() for x in lines if x.lower().startswith("host:")), "")


def _tls(certificate: Path, names: list[str | None]) -> ssl.SSLContext:
    """A server context with *certificate* that adds each server name it is asked for to *names*."""
    # Not ssl.SSLContext: on Windows and macOS that can be a client-only class.
    context = _ssl_compat.server_context()
    context.load_cert_chain(certificate)
    context.sni_callback = lambda _sock, name, _context: names.append(name)
    return context


class _Server:
    """One daemon thread for each connection on a free loopback port, until ``close``."""

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        self._open: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            self._open.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with suppress(OSError), conn:
            self.handle(conn)

    def handle(self, conn: socket.socket) -> None:
        raise NotImplementedError

    def close(self) -> None:
        for sock in (self._listener, *self._open):
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class Origin(_Server):
    """Answers each ``https`` request with ``answers[path]``, else 200 and its ``Host``.

    ``names`` lists the server name (SNI) of each connection.
    """

    def __init__(self, certificate: Path, answers: dict[str, bytes] | None = None) -> None:
        self.answers = answers or {}
        self.hosts: list[str] = []
        self.names: list[str | None] = []
        self._context = _tls(certificate, self.names)
        super().__init__()

    def handle(self, conn: socket.socket) -> None:
        with self._context.wrap_socket(conn, server_side=True) as secure:
            self._open.append(secure)
            self._answer(secure)

    def _answer(self, conn: socket.socket) -> None:
        head = _read_head(conn)
        if not head:
            return
        # A close with a part of the request unread resets the connection under the answer.
        fields, _, body = head.partition(b"\r\n\r\n")
        length = re.search(rb"(?i)\r\ncontent-length: *(\d+)", fields)
        left = int(length[1]) - len(body) if length else 0
        while left > 0 and (more := conn.recv(left)):
            left -= len(more)
        host = _host_of(head)
        self.hosts.append(host)
        path = head.decode("latin-1").split(" ")[1]
        body = host.encode()
        plain = (
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body
        )
        conn.sendall(self.answers.get(path, plain))


class ConnectProxy(_Server):
    """Tunnels every ``CONNECT`` to *origin_port*; ``asked`` lists the targets in order.

    ``named`` lists the ``Host`` of each. A target in *unreachable* gets a 502. With a
    *certificate* the proxy itself speaks TLS: ``names`` lists the server name (SNI) of each
    connection, and ``ended`` is set once one is over.
    """

    def __init__(
        self,
        origin_port: int,
        *,
        user: str = "",
        password: str = "",
        unreachable: tuple[str, ...] = (),
        certificate: Path | None = None,
    ) -> None:
        self.asked: list[str] = []
        self.named: list[str] = []
        self._unreachable = unreachable
        self.names: list[str | None] = []
        self.ended = threading.Event()
        self._context = _tls(certificate, self.names) if certificate else None
        self._origin_port = origin_port
        self._wanted = ""
        if user:
            token = base64.b64encode(f"{user}:{password}".encode("latin-1")).decode()
            self._wanted = f"proxy-authorization: basic {token}".lower()
        super().__init__()

    def handle(self, conn: socket.socket) -> None:
        if self._context is None:
            self._tunnel(conn)
            return
        try:
            with self._context.wrap_socket(conn, server_side=True) as secure:
                self._open.append(secure)
                self._tunnel(secure)
        finally:
            self.ended.set()

    def _tunnel(self, conn: socket.socket) -> None:
        head = _read_head(conn)
        if not head:
            return
        method, _, rest = head.decode("latin-1").partition(" ")
        assert method == "CONNECT", "only an https url goes through the proxy"
        target = rest.split(" ")[0]
        self.asked.append(target)
        self.named.append(_host_of(head))
        if target in self._unreachable:
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        if self._wanted and self._wanted not in head.decode("latin-1").lower():
            conn.sendall(
                b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic\r\n"
                b"Connection: close\r\nContent-Length: 0\r\n\r\n"
            )
            return
        with socket.create_connection(("127.0.0.1", self._origin_port)) as upstream:
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            _copy_both_ways(conn, upstream)


def _copy_both_ways(one: socket.socket, other: socket.socket) -> None:
    """Until both sides have ended. One thread, since a TLS socket must not be shared by two."""
    reading = {one: other, other: one}
    while reading:
        ready = [s for s in reading if isinstance(s, ssl.SSLSocket) and s.pending()]
        for source in ready or select.select(list(reading), [], [])[0]:
            target = reading[source]
            try:
                data = source.recv(65536)
                if data:
                    target.sendall(data)
                    continue
            except OSError:
                pass
            del reading[source]
            with suppress(OSError):
                target.shutdown(socket.SHUT_WR)
