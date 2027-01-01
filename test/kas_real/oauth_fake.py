"""A loopback remote MCP server behind OAuth, with its own authorization server.

One server on ``127.0.0.1``, port the kernel picks. ``/mcp`` speaks MCP over
streamable HTTP (JSON replies only) and answers ``401`` with a
``resource_metadata`` pointer until a request carries the access token this run
issued. The authorization server lives on the same origin: its metadata, an
``/authorize`` that records the query and redirects straight back with a code (no
login page: the test plays the browser), and a ``/token`` that checks the code
and the PKCE verifier and issues the token.

Every request is recorded with the query or form fields the flow is judged on,
never a header value: ``bearer_ok`` says only whether the request carried the
issued token.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler
from typing import Any

from fake_service import _LoopbackServer

TOOL = "e2e_oauth_ping"
REPLY_TEXT = "pong from the signed-in server"


class OAuthFake:
    """``start()`` returns the origin; ``calls`` is what was asked of it."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.token = "e2e-access-" + secrets.token_hex(8)
        self._codes: dict[str, dict[str, str]] = {}
        self._lock = threading.Lock()
        self._server: _LoopbackServer | None = None
        self.origin = ""

    def _record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append(entry)

    def metadata(self) -> dict[str, Any]:
        return {
            "issuer": self.origin,
            "authorization_endpoint": self.origin + "/authorize",
            "token_endpoint": self.origin + "/token",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    def resource(self) -> dict[str, Any]:
        return {
            "resource": self.origin + "/mcp",
            "authorization_servers": [self.origin],
        }

    def authorize(self, query: dict[str, str]) -> str:
        """The redirect for an authorize request: back to its redirect_uri with a code."""
        code = secrets.token_hex(8)
        with self._lock:
            self._codes[code] = dict(query)
        target = query.get("redirect_uri", "")
        joiner = "&" if "?" in target else "?"
        params = {"code": code, "state": query.get("state", "")}
        return target + joiner + urllib.parse.urlencode(params)

    def exchange(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            asked = self._codes.pop(form.get("code", ""), None)
        if asked is None:
            return 400, {"error": "invalid_grant"}
        digest = hashlib.sha256(form.get("code_verifier", "").encode("utf-8")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        if challenge != asked.get("code_challenge") or form.get("redirect_uri") != asked.get(
            "redirect_uri"
        ):
            return 400, {"error": "invalid_grant"}
        return 200, {"access_token": self.token, "token_type": "Bearer", "expires_in": 3600}

    def rpc(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            return None
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "e2e-oauth", "version": "0.0.1"},
            }
        elif method == "tools/list":
            schema = {"type": "object", "properties": {}}
            result = {
                "tools": [{"name": TOOL, "description": "Answers pong.", "inputSchema": schema}]
            }
        elif method == "tools/call" and (msg.get("params") or {}).get("name") == TOOL:
            result = {"content": [{"type": "text", "text": REPLY_TEXT}]}
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "not found"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def start(self) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def _send(self, status: int, body: Any = None, headers: dict | None = None) -> None:
                data = b"" if body is None else json.dumps(body).encode("utf-8")
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                if body is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self) -> None:
                url = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                bearer_ok = self.headers.get("Authorization") == f"Bearer {fake.token}"
                entry: dict[str, Any] = {"method": self.command, "path": url.path}
                entry["bearer_ok"] = bearer_ok
                if url.path.startswith("/.well-known/oauth-protected-resource"):
                    entry["status"] = 200
                    fake._record(entry)
                    return self._send(200, fake.resource())
                if url.path.startswith("/.well-known/"):
                    entry["status"] = 200
                    fake._record(entry)
                    return self._send(200, fake.metadata())
                if url.path == "/authorize":
                    entry["query"] = dict(urllib.parse.parse_qsl(url.query))
                    entry["status"] = 302
                    fake._record(entry)
                    return self._send(302, None, {"Location": fake.authorize(entry["query"])})
                if url.path == "/token":
                    form = dict(urllib.parse.parse_qsl(raw.decode("utf-8")))
                    entry["form"] = {k: form.get(k) for k in ("grant_type", "client_id")}
                    status, body = fake.exchange(form)
                    entry["status"] = status
                    fake._record(entry)
                    return self._send(status, body)
                if url.path != "/mcp":
                    entry["status"] = 404
                    fake._record(entry)
                    return self._send(404, {"error": "not here"})
                if not bearer_ok:
                    meta = fake.origin + "/.well-known/oauth-protected-resource/mcp"
                    entry["status"] = 401
                    fake._record(entry)
                    challenge = f'Bearer resource_metadata="{meta}"'
                    return self._send(
                        401, {"error": "unauthorized"}, {"WWW-Authenticate": challenge}
                    )
                if self.command != "POST":
                    entry["status"] = 405
                    fake._record(entry)
                    return self._send(405, None)
                try:
                    msg = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    msg = {}
                entry["rpc"] = msg.get("method") if isinstance(msg, dict) else None
                answer = fake.rpc(msg) if isinstance(msg, dict) else None
                entry["status"] = 202 if answer is None else 200
                fake._record(entry)
                return self._send(202, None) if answer is None else self._send(200, answer)

            do_GET = do_POST = do_DELETE = _handle

        self._server = _LoopbackServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        host, port = self._server.server_address[:2]
        self.origin = f"http://{host}:{port}"
        return self.origin

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
