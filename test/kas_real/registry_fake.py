"""A loopback MCP registry: its catalog over HTTPS, and the servers it lists over HTTP.

The engine fetches a registry catalog only over ``https`` (with no auth header), so
the catalog listener speaks TLS with a self-signed certificate for ``127.0.0.1`` that
this run makes and the engine is told to trust (``NODE_EXTRA_CA_CERTS``). The
servers the catalog lists are remote MCP servers on a second, plain-HTTP loopback
listener, one path each (``/mcp/<name>``), which the engine accepts for loopback.
Both bind ``127.0.0.1`` on a port the kernel picks.

Each server answers MCP over streamable HTTP (JSON replies only) with one tool,
``<name with _>_ping``. Every request is recorded: path, JSON-RPC method, and
whether it carried Crew's session-token header (a catalog server must not get it).
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from fake_service import _LoopbackServer

from kiro_crew.kas_registry_loopback import TOKEN_HEADER

#: How long one catalog connection may take to finish its TLS handshake.
HANDSHAKE_S = 10.0


def tool_of(server: str) -> str:
    return server.replace("-", "_") + "_ping"


def reply_of(server: str) -> str:
    return f"pong from {server}"


def write_certificate(folder: Path) -> tuple[Path, Path]:
    """A throwaway self-signed certificate for IP 127.0.0.1: ``(cert.pem, key.pem)``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP384R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "kas e2e registry")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    folder.mkdir(parents=True, exist_ok=True)
    cert, key_file = folder / "registry-cert.pem", folder / "registry-key.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, key_file


def _rpc(server: str, msg: dict[str, Any]) -> dict[str, Any] | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": server, "version": "0.0.1"},
        }
    elif method == "tools/list":
        schema = {"type": "object", "properties": {}}
        tool = {"name": tool_of(server), "description": "Answers pong.", "inputSchema": schema}
        result = {"tools": [tool]}
    elif method == "tools/call" and (msg.get("params") or {}).get("name") == tool_of(server):
        result = {"content": [{"type": "text", "text": reply_of(server)}]}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "not found"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


class _TlsLoopbackServer(_LoopbackServer):
    """A loopback server whose connections speak TLS, each handshake bounded in its own thread."""

    def __init__(self, handler: type[BaseHTTPRequestHandler], context: ssl.SSLContext) -> None:
        self.context = context
        super().__init__(("127.0.0.1", 0), handler)

    def finish_request(self, request: Any, client_address: Any) -> None:
        request.settimeout(HANDSHAKE_S)
        try:
            conn = self.context.wrap_socket(request, server_side=True)
        except OSError:
            return
        conn.settimeout(None)
        try:
            super().finish_request(conn, client_address)
        finally:
            conn.close()


class RegistryFake:
    """``start(folder)`` binds both listeners; ``calls`` is what was asked of them."""

    def __init__(self, servers: list[str]) -> None:
        self.servers = list(servers)
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._listeners: list[_LoopbackServer] = []
        self.catalog_url = ""
        self.mcp_origin = ""
        self.cert = Path()

    def _record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append(entry)

    def listed_all(self) -> bool:
        """Whether every catalog server has sent its ``tools/list`` answer."""
        with self._lock:
            listed = {
                c.get("server")
                for c in self.calls
                if c.get("rpc") == "tools/list" and c.get("answered")
            }
        return listed >= set(self.servers)

    def catalog(self) -> dict[str, Any]:
        entries = []
        for name in self.servers:
            remote = {"type": "streamable-http", "url": f"{self.mcp_origin}/mcp/{name}"}
            server = {"name": name, "description": "KAS e2e catalog server.", "version": "1.0.0"}
            entries.append({"server": {**server, "remotes": [remote]}})
        return {"servers": entries}

    def _handler(self, kind: str) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def _send(self, status: int, body: Any = None) -> None:
                data = b"" if body is None else json.dumps(body).encode("utf-8")
                self.send_response(status)
                if body is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                entry: dict[str, Any] = {"kind": kind, "method": self.command, "path": self.path}
                entry["session_token_header"] = TOKEN_HEADER.lower() in {
                    h.lower() for h in self.headers.keys()
                }
                if kind == "catalog":
                    fake._record(entry)
                    if self.command == "GET" and self.path.split("?", 1)[0] == "/registry":
                        return self._send(200, fake.catalog())
                    return self._send(404, {"error": "not here"})
                name = self.path.split("?", 1)[0].removeprefix("/mcp/")
                if name not in fake.servers or self.command != "POST":
                    fake._record(entry)
                    return self._send(404 if name not in fake.servers else 405)
                try:
                    msg = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    msg = {}
                entry["server"] = name
                entry["rpc"] = msg.get("method") if isinstance(msg, dict) else None
                fake._record(entry)
                answer = _rpc(name, msg) if isinstance(msg, dict) else None
                if answer is None:
                    self._send(202)
                else:
                    self._send(200, answer)
                # Set once the answer is written, so a wait on it never runs ahead.
                entry["answered"] = True

            do_GET = do_POST = do_DELETE = _handle

        return Handler

    def start(self, folder: Path) -> None:
        self.cert, key = write_certificate(folder)
        mcp = _LoopbackServer(("127.0.0.1", 0), self._handler("mcp"))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, key)
        catalog = _TlsLoopbackServer(self._handler("catalog"), context)
        self._listeners = [mcp, catalog]
        for listener in self._listeners:
            threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.mcp_origin = "http://127.0.0.1:%d" % mcp.server_address[1]
        self.catalog_url = "https://127.0.0.1:%d/registry" % catalog.server_address[1]

    def stop(self) -> None:
        for listener in self._listeners:
            listener.shutdown()
            listener.server_close()
