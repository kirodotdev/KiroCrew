"""A loopback stand-in for the services the KAS engine calls, for one test run.

The engine speaks AWS JSON 1.0 to them: every call is ``POST /`` with the operation
named after the last dot of the ``x-amz-target`` header, a JSON body, and a JSON
reply, except the prompt call, whose reply body is a stream of event-stream frames
(``eventstream.py``). One server answers the runtime address and the control-plane
address alike; the wrapper launcher points both flags at it.

Every request is recorded (method, path, operation, body, and whether it carried
the placeholder bearer, never the header itself), in memory and as one JSON line in
``calls.jsonl``, so a test reads exactly what the engine sent. An operation this
fake does not know is answered 404 and recorded, which is how a pin bump that adds
a REQUIRED call shows up: the run fails and the call is in the record by name.

Binds ``127.0.0.1`` on a port the kernel picks. Nothing here holds a credential: the
engine is handed a placeholder token, and any bearer is accepted.
"""

from __future__ import annotations

import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import eventstream


class _LoopbackServer(ThreadingHTTPServer):
    """Binds without looking up a host name, which can stall for a long time on macOS."""

    daemon_threads = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


PLACEHOLDER_TOKEN = "e2e-placeholder-token"
MODEL_ID = "e2e-model"
#: The reply a prompt call gets once the test's script is used up (a side call such
#: as a summary): a short answer that ends its turn.
DEFAULT_TURN: list[tuple[str, dict[str, Any]]] = [
    ("assistantResponseEvent", {"content": "ok"}),
    ("metadataEvent", {"stopReason": "END_TURN"}),
]

PROMPT_OPERATION = "GenerateAssistantResponse"
STREAM_CONTENT_TYPE = "application/octet-stream"
#: Answers a prompt call from its request body; ``None`` leaves it to the script.
Responder = Callable[[Any], "list[tuple[str, dict[str, Any]]] | None"]

#: Plain JSON answers, by operation. Only what one plain turn needs; everything
#: else is a 404 the record names.
JSON_ANSWERS: dict[str, dict[str, Any]] = {
    "ListAvailableModels": {
        "models": [{"modelId": MODEL_ID, "modelName": "E2E"}],
        "defaultModel": {"modelId": MODEL_ID},
    },
    "GetFeatureConfiguration": {"configuration": {}},
    "GetUsageLimits": {"userInfo": {"userId": "e2e-user"}},
    "GetEffectiveEnterpriseManagementResourceWithToken": {
        "enterpriseManagementStatus": "NOT_ELIGIBLE"
    },
}


#: Calls the pinned engine makes in one plain turn that this fake leaves at 404,
#: by exact operation or ``METHOD path``: the turn completes without them, as the
#: real-engine run measured. Anything else answered 404 is NEW and turns the test red.
KNOWN_404 = frozenset(
    {
        "GetUserPreference",
        "InvokeMCP",
        "POST /service/KiroWebBearerService/operation/GetUserSettings",
        "POST /service/KiroWebBearerService/operation/GetResolvedConfigManifest",
    }
)


class FakeService:
    """One loopback server and what it saw. ``start()`` returns the base url."""

    def __init__(
        self,
        record_dir: Path,
        turns: list[list[tuple[str, dict[str, Any]]]],
        responder: Responder | None = None,
        watch: bytes = b"",
        answers: dict[str, dict[str, Any]] | None = None,
    ):
        self.record_file = Path(record_dir) / "calls.jsonl"
        self._turns = list(turns)
        self._responder = responder
        #: Bytes no request may carry; each record keeps only whether its request did.
        self._watch = watch
        #: A scenario's own JSON answers, over :data:`JSON_ANSWERS`.
        self._answers = {**JSON_ANSWERS, **(answers or {})}
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None

    def _record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append(entry)
            with self.record_file.open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry) + "\n")

    def _next_turn(self, body: Any) -> list[tuple[str, dict[str, Any]]]:
        if self._responder is not None:
            events = self._responder(body)
            if events is not None:
                return events
        with self._lock:
            return self._turns.pop(0) if self._turns else DEFAULT_TURN

    def answer(self, operation: str, body: Any = None) -> tuple[int, str, bytes]:
        """``(status, content type, body)`` for *operation*, given the request *body*."""
        if operation == PROMPT_OPERATION:
            # The engine decodes this answer as frames whatever its content type
            # says (it reads the type only on its MCP stream), so a neutral one.
            events = self._next_turn(body)
            return 200, STREAM_CONTENT_TYPE, eventstream.stream(events)
        known = self._answers.get(operation)
        if known is None:
            body = {"__type": "UnknownOperationException", "message": operation}
            return 404, "application/x-amz-json-1.0", json.dumps(body).encode("utf-8")
        return 200, "application/x-amz-json-1.0", json.dumps(known).encode("utf-8")

    def start(self) -> str:
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:  # the record is the log
                return

            def _reply(self, status: int, content_type: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body: Any = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    body = {"undecoded_bytes": len(raw)}
                target = self.headers.get("x-amz-target") or ""
                operation = target.rsplit(".", 1)[-1] if target else ""
                bearer = self.headers.get("Authorization") or ""
                entry = {
                    "method": self.command,
                    "path": self.path,
                    "operation": operation,
                    "placeholder_bearer": bearer == f"Bearer {PLACEHOLDER_TOKEN}",
                    "body": body,
                }
                if service._watch:
                    whole = self.requestline.encode("utf-8") + bytes(self.headers) + raw
                    entry["carries_watch"] = service._watch in whole
                if self.command == "POST" and operation:
                    status, content_type, reply = service.answer(operation, body)
                else:
                    status, content_type, reply = 404, "text/plain", b"not here"
                entry["status"] = status
                service._record(entry)
                self._reply(status, content_type, reply)

            # Every method the engine could send is recorded, so none can reach
            # the fake without the unexpected-call and bearer checks seeing it.
            do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = do_OPTIONS = _handle

        self._server = _LoopbackServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def operations(self) -> list[str]:
        """Each recorded call's operation (or ``METHOD path`` for a non-RPC call)."""
        with self._lock:
            return [c["operation"] or f"{c['method']} {c['path']}" for c in self.calls]

    def unknown(self) -> list[str]:
        """Every recorded call this fake answered 404, in order."""
        with self._lock:
            return [
                (
                    c["operation"]
                    if c["method"] == "POST" and c["operation"]
                    else f"{c['method']} {c['path']}"
                )
                for c in self.calls
                if c["status"] == 404
            ]

    def unexpected(self) -> list[str]:
        """The 404s that are not in :data:`KNOWN_404`: a call this fake has not met."""
        return [name for name in self.unknown() if name not in KNOWN_404]
