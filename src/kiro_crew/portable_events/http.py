"""The provider as an HTTP service on loopback, and its client.

``python -m kiro_crew.portable_events.http --db FILE --tokens FILE [--port N]``

The tokens file maps a bearer token to an account, and only that map picks the
account. For another machine, forward a port over SSH or put an HTTPS proxy in front.
"""

from __future__ import annotations

import argparse
import http.client
import inspect
import json
import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .api import Fault, Port
from .store import SqliteStore

logger = logging.getLogger(__name__)

_MAX_IN = 1 << 18
_MAX_OUT = 8 << 20
_TOKEN = re.compile(r"[!-~]{32,4096}")
_METHODS = {
    name: inspect.signature(method)
    for name, method in vars(Port).items()
    if inspect.isfunction(method) and not name.startswith("_")
}


def unique_keys(items: list[tuple[str, object]]) -> dict:
    """An ``object_pairs_hook`` that refuses an object with a key twice."""
    found = dict(items)
    if len(found) != len(items):
        raise ValueError("a key appears twice")
    return found


def _encode(value: Any) -> bytes:
    return json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()


def read_tokens(path: Path) -> dict[str, str]:
    """The tokens file, or ``ValueError`` that names no token."""
    tokens = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if (
        not isinstance(tokens, dict)
        or not tokens
        or not all(_TOKEN.fullmatch(t) and isinstance(a, str) for t, a in tokens.items())
    ):
        raise ValueError("expected {token: account}, each token 32 or more visible characters")
    return tokens


class _Server(ThreadingHTTPServer):
    # The default of 5 resets connections when many clients call at once.
    request_queue_size = 128


def serve(port: int, store: SqliteStore, tokens: dict[str, str]) -> ThreadingHTTPServer:
    """The service on loopback *port* (0 picks one), not yet running."""
    accounts = {"Bearer " + token: store.for_account(name) for token, name in tokens.items()}

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format: str, *args: object) -> None:
            pass  # A path or a header may hold a secret.

        def _reply(self, status: int, data: dict) -> None:
            body = _encode(data)
            if len(body) >= _MAX_OUT:
                status, body = 413, _encode({"error": "too_large"})
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            given = self.headers.get_all("Authorization", [])
            account = accounts.get(given[0]) if len(given) == 1 else None
            if account is None:
                return self._reply(401, {"error": "unauthorized"})
            name = self.path.removeprefix("/v1/")
            if name not in _METHODS or self.path != "/v1/" + name:
                return self._reply(404, {"error": "invalid"})
            lengths = self.headers.get_all("Content-Length", [])
            if (
                "Transfer-Encoding" in self.headers
                or self.headers.get_content_type() != "application/json"
                or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
            ):
                return self._reply(400, {"error": "invalid"})
            if int(lengths[0]) > _MAX_IN:
                return self._reply(413, {"error": "too_large"})
            try:
                args = json.loads(
                    self.rfile.read(int(lengths[0])).decode("utf-8"), object_pairs_hook=unique_keys
                )
                _METHODS[name].bind(None, **args)
            except (TypeError, ValueError, RecursionError):
                return self._reply(400, {"error": "invalid"})
            try:
                result = getattr(account, name)(**args)
            except Fault as exc:
                return self._reply(400, {"error": exc.code})
            except Exception as exc:  # noqa: BLE001 - the caller tries again
                logger.error("inbox service: %s failed: %s: %s", name, type(exc).__name__, exc)
                return self._reply(503, {"error": "unavailable"})
            self._reply(200, {"result": result})

    return _Server(("127.0.0.1", port), Handler)


class Remote:
    """:class:`.api.Port` over HTTP: one request per call, no redirect followed."""

    def __init__(self, url: str, token: str, timeout: float = 5) -> None:
        parsed = urlsplit(url)
        loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback))
            or not _TOKEN.fullmatch(token)
        ):
            raise ValueError("expected an https or loopback URL and a token of 32 or more")
        self._conn = (
            http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        )
        self._at = (parsed.hostname, parsed.port)
        self._path = parsed.path.rstrip("/") + "/v1/"
        self._headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        self._timeout = timeout

    def _call(self, name: str, **args: Any) -> Any:
        try:
            body = _encode(args)
            # Refuses what JSON would change on the way, such as a key that is no string.
            same = json.loads(body) == args
        except (ValueError, TypeError, RecursionError) as exc:
            raise Fault("invalid") from exc
        if not same:
            raise Fault("invalid")
        if len(body) > _MAX_IN:
            raise Fault("too_large")
        conn = self._conn(*self._at, timeout=self._timeout)
        try:
            conn.request("POST", self._path + name, body, self._headers)
            response = conn.getresponse()
            payload = response.read(_MAX_OUT)
            if response.status not in (200, 400, 401, 413) or len(payload) == _MAX_OUT:
                raise Fault("unavailable")
            data = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_keys)
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise Fault("unavailable") from exc
        finally:
            conn.close()
        if isinstance(data, dict):
            if response.status == 200 and "result" in data:
                return data["result"]
            if response.status != 200 and isinstance(data.get("error"), str):
                raise Fault(data["error"])
        # A proxy's own page: whether the call was done is not known.
        raise Fault("unavailable")

    def ensure(self, *, key: str) -> dict:
        return self._call("ensure", key=key)

    def send(self, *, address: str, event: dict) -> dict:
        result = self._call("send", address=address, event=event)
        if not isinstance(result, dict) or not isinstance(result.get("delivery_id"), str):
            raise Fault("unavailable")
        return result

    def claim(self, *, address: str, lease_seconds: int = 60) -> dict | None:
        return self._call("claim", address=address, lease_seconds=lease_seconds)

    def ack(self, *, delivery_id: str, lease: str) -> None:
        self._call("ack", delivery_id=delivery_id, lease=lease)

    def release(self, *, delivery_id: str, lease: str, reason: str, failed: bool = False) -> None:
        self._call("release", delivery_id=delivery_id, lease=lease, reason=reason, failed=failed)

    def park(self, *, delivery_id: str, lease: str, reason: str) -> None:
        self._call("park", delivery_id=delivery_id, lease=lease, reason=reason)

    def requeue(self, *, delivery_id: str) -> None:
        self._call("requeue", delivery_id=delivery_id)

    def backlog(self) -> dict:
        return self._call("backlog")


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve inboxes on loopback")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--tokens", required=True, type=Path)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        server = serve(args.port, SqliteStore(args.db), read_tokens(args.tokens))
    except (OSError, OverflowError, ValueError, RecursionError) as exc:
        parser.error(f"check the port, the database and the tokens file ({type(exc).__name__})")
    except Fault as exc:
        parser.error(exc.code)
    with server:
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
