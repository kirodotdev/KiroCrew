"""The provider as an HTTP service on loopback, and its client.

``python -m kiro_crew.portable_events.http --db FILE --tokens FILE [--port N]``

The tokens file maps a bearer token to an account, and only that map picks the
account. For another machine, forward a port over SSH or put an HTTPS proxy in front.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import inspect
import io
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .api import Fault, Port
from .store import _CURSOR, CHAT_INBOXES_MAX, SqliteStore, _event_json, _text

logger = logging.getLogger(__name__)

_MAX_IN = 1 << 18
_MAX_OUT = 8 << 20
#: Connections served at once, a thread each. The next ones wait in the listen queue.
_CONNECTIONS_MAX = 64
#: How long a caller may take to send its call, and to take each of the two parts of the
#: answer: 30 s in all, so slow ones cannot hold the connections for longer.
_CALL_SECS = 20.0
_ANSWER_SECS = 5.0
_TOKEN = re.compile(r"[!-~]{32,4096}")
_CODE = re.compile(r"[a-z_]{1,32}")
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


def _place(cursor: str | None) -> tuple[str, int]:
    """Where a backlog cursor points, in the order of the pages."""
    if cursor is None:
        return "", 0
    found = _CURSOR.fullmatch(cursor)
    if not found:
        raise Fault("unavailable")
    return found[1], int(found[2])


def _kept(row: Any, *names: str) -> None:
    """The caller keeps these texts of an answer, so they get the limits a local store has."""
    try:
        for name in names:
            _text(row[name])
    except (Fault, KeyError, TypeError) as exc:
        raise Fault("unavailable") from exc


class _Timed(io.RawIOBase):
    """What a caller sends, until one time for all of it. A limit on each read alone
    would let a caller that sends a byte now and then stay for ever."""

    def __init__(self, connection: socket.socket, until: float) -> None:
        self._connection = connection
        self._until = until

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        self._connection.settimeout(0.5)
        while time.monotonic() <= self._until:
            with contextlib.suppress(TimeoutError):
                return self._connection.recv_into(buffer)
        raise TimeoutError


class _Server(ThreadingHTTPServer):
    # The default of 5 resets connections when many clients call at once.
    request_queue_size = 128

    def __init__(self, *args: Any) -> None:
        self._free = threading.BoundedSemaphore(_CONNECTIONS_MAX)
        super().__init__(*args)

    def process_request(self, request: Any, client_address: Any) -> None:
        self._free.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._free.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A caller that hung up. The default prints a traceback for each.
        logger.debug("inbox service: a connection failed", exc_info=True)


def serve(
    port: int, store: SqliteStore, tokens: dict[str, str], wakes: Sequence[str] = ()
) -> ThreadingHTTPServer:
    """The service on loopback *port* (0 picks one), not yet running. The accounts *wakes*
    are those of gateways that keep the wakes of their chats here."""
    accounts = {
        "Bearer " + token: store.for_account(name, own_chats=name in wakes)
        for token, name in tokens.items()
    }

    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.rfile.close()
            until = time.monotonic() + _CALL_SECS
            self.rfile = io.BufferedReader(_Timed(self.connection, until))

        def log_message(self, format: str, *args: object) -> None:
            pass  # A path or a header may hold a secret.

        def _reply(self, status: int, data: dict) -> None:
            self.connection.settimeout(_ANSWER_SECS)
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
                body = self.rfile.read(int(lengths[0]))
                if len(body) != int(lengths[0]):
                    raise ValueError("cut off")
                args = json.loads(body.decode("utf-8"), object_pairs_hook=unique_keys)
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
            error = data.get("error")
            # The caller logs it, so only what can be a code of the contract.
            if response.status != 200 and isinstance(error, str) and _CODE.fullmatch(error):
                raise Fault(error)
        # A proxy's own page: whether the call was done is not known.
        raise Fault("unavailable")

    def ensure(self, *, key: str) -> dict:
        box = self._call("ensure", key=key)
        _kept(box, "address")
        return box

    def send(self, *, address: str, event: dict, at: float | None = None) -> dict:
        # A service that knows no times refuses *at*, and still takes a plain event.
        timed = {} if at is None else {"at": at}
        result = self._call("send", address=address, event=event, **timed)
        if not isinstance(result, dict) or not isinstance(result.get("delivery_id"), str):
            raise Fault("unavailable")
        return result

    def timers(self, *, address: str, after: str | None = None) -> dict:
        page = self._call("timers", address=address, after=after)
        try:
            cursor = page["next"]
            if cursor is not None and int(cursor) <= int(after or 0):
                raise Fault("unavailable")
            for row in page["timers"]:
                _kept(row, "delivery_id")
                _event_json(row["event"])
                if type(row["due"]) not in (int, float):
                    raise Fault("unavailable")
        except (Fault, KeyError, TypeError, ValueError) as exc:
            raise Fault("unavailable") from exc
        return page

    def cancel(self, *, delivery_id: str) -> None:
        self._call("cancel", delivery_id=delivery_id)

    def claim(self, *, address: str, lease_seconds: int = 60) -> dict | None:
        row = self._call("claim", address=address, lease_seconds=lease_seconds)
        if row is None:
            return None
        try:
            _kept(row, "delivery_id", "lease", "sender")
            _event_json(row["event"])
            if type(row["attempt"]) is not int:
                raise Fault("invalid")
            # Absent from a service of the first release.
            if type(row.setdefault("due", None)) not in (int, float, type(None)):
                raise Fault("invalid")
        except (Fault, KeyError, TypeError) as exc:
            raise Fault("unavailable") from exc
        return row

    def ack(self, *, delivery_id: str, lease: str) -> None:
        self._call("ack", delivery_id=delivery_id, lease=lease)

    def release(
        self, *, delivery_id: str, lease: str, reason: str, failed: bool = False, later: float = 0
    ) -> None:
        put_off = {"later": later} if later else {}
        self._call(
            "release", delivery_id=delivery_id, lease=lease, reason=reason, failed=failed, **put_off
        )

    def park(self, *, delivery_id: str, lease: str, reason: str) -> None:
        self._call("park", delivery_id=delivery_id, lease=lease, reason=reason)

    def requeue(self, *, delivery_id: str) -> None:
        self._call("requeue", delivery_id=delivery_id)

    def backlog(self, *, address: str | None = None, after: str | None = None) -> dict:
        page = self._call("backlog", address=address, after=after)
        try:
            cursor = page["next"]
            # Each page must go further, or a caller that follows them never ends.
            if cursor is not None and _place(cursor) <= _place(after):
                raise Fault("unavailable")
            for box in page["inboxes"]:
                _kept(box, "address", "key")
        except (KeyError, TypeError) as exc:
            raise Fault("unavailable") from exc
        return page


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve inboxes on loopback")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--tokens", required=True, type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument(
        "--wakes-account",
        action="append",
        default=[],
        help=f"an account whose Crew keeps its chats' wakes here: {CHAT_INBOXES_MAX} inboxes",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        tokens = read_tokens(args.tokens)
        server = serve(args.port, SqliteStore(args.db), tokens, args.wakes_account)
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
