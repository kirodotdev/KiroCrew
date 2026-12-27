"""A stdio MCP server that offers one event type by push only (SEP-3415 ``events/stream``).

Run by ``fake_pool_mcp_server.py`` when ``FAKE_POOL_PUSH=1``, so the gateway tests start it
the way they start every fake backend. Occurrences come from ``FAKE_POOL_EVENTS_FILE``:
one JSON line each, ``{"eventId", "topic", "data"}``, appended by the test. The file
outlives every server process, so a cursor (the count of lines read, as text) means the
same position after a restart.

``events/stream {name, arguments: {topic}, cursor, heartbeatMs}`` answers
``notifications/events/active``, then one ``notifications/events/event`` per new line of
that topic, each with its own cursor, and a ``notifications/events/heartbeat`` whenever the
granted interval passes with nothing sent. A ``notifications/cancelled`` for the stream ends
it. Topic ``terminate`` is ended by the server at once (``terminated``, Forbidden); topic
``ended`` is refused as already ended. ``FAKE_PUSH_FRAME_LOG`` records every frame
written, so a test can check each against the official schema; ``FAKE_PUSH_OPEN_LOG``
records each stream's ``[topic, cursor]`` as it opens.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any

EVENT_NAME = "thing.happened"
EVENT_SCHEMA = {
    "type": "object",
    "properties": {"topic": {"type": "string", "minLength": 1}},
    "required": ["topic"],
    "additionalProperties": False,
}
PAYLOAD_SCHEMA = {"type": "object", "additionalProperties": True}
SUB = "io.modelcontextprotocol/subscriptionId"
#: How often a stream reads the events file again.
TICK_S = 0.02

_out = threading.Lock()
_cancelled: set[Any] = set()


def _write(frame: dict[str, Any]) -> None:
    line = json.dumps(frame)
    with _out:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        log = os.environ.get("FAKE_PUSH_FRAME_LOG", "")
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")


def _reply(msg: dict[str, Any], result: dict[str, Any]) -> None:
    _write({"jsonrpc": "2.0", "id": msg.get("id"), "result": result})


def _error(msg: dict[str, Any], code: int, message: str, data: Any = None) -> None:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    _write({"jsonrpc": "2.0", "id": msg.get("id"), "error": error})


def _lines(path: str) -> list[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as fh:
            return [json.loads(ln) for ln in fh.read().splitlines() if ln.strip()]
    except FileNotFoundError:
        return []


def _note(method: str, sub: Any, **params: Any) -> None:
    _write({"jsonrpc": "2.0", "method": method, "params": {**params, "_meta": {SUB: sub}}})


def _stream(msg: dict[str, Any], path: str) -> None:
    params = msg.get("params") or {}
    sub = msg.get("id")
    topic = (params.get("arguments") or {}).get("topic")
    cursor = params.get("cursor")
    lines = _lines(path)
    pos = int(cursor) if isinstance(cursor, str) and cursor.isdigit() else len(lines)
    asked = params.get("heartbeatMs")
    beat_ms = min(max(asked if isinstance(asked, int) else 30_000, 100), 60_000)
    if os.environ.get("FAKE_PUSH_HEARTBEAT_MS"):
        beat_ms = int(os.environ["FAKE_PUSH_HEARTBEAT_MS"])
    opened = os.environ.get("FAKE_PUSH_OPEN_LOG", "")
    if opened:
        with open(opened, "a", encoding="utf-8") as fh:
            fh.write(json.dumps([topic, cursor]) + "\n")
    _note("notifications/events/active", sub, cursor=str(pos), truncated=False, heartbeatMs=beat_ms)
    if topic == "terminate":
        _note(
            "notifications/events/terminated",
            sub,
            error={"code": -32024, "message": "Forbidden", "data": {"reason": "access revoked"}},
        )
        return
    quiet = time.monotonic()
    while sub not in _cancelled:
        lines = _lines(path)
        while pos < len(lines) and sub not in _cancelled:
            line = lines[pos]
            pos += 1
            if line.get("topic") == topic:
                _note(
                    "notifications/events/event",
                    sub,
                    eventId=line["eventId"],
                    name=EVENT_NAME,
                    timestamp="2026-12-26T00:00:00Z",
                    data=line.get("data", {}),
                    cursor=str(pos),
                )
                quiet = time.monotonic()
        if time.monotonic() - quiet >= beat_ms / 1000:
            _note("notifications/events/heartbeat", sub, cursor=str(pos))
            quiet = time.monotonic()
        time.sleep(TICK_S)  # flake-ok: a server process tailing a file; no signal crosses


def main() -> int:
    path = os.environ["FAKE_POOL_EVENTS_FILE"]
    for raw in sys.stdin:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            _reply(
                msg,
                {
                    "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                    "capabilities": {
                        "tools": {},
                        "extensions": {"io.modelcontextprotocol/events": {}},
                    },
                    "serverInfo": {"name": "fake-push", "version": "1"},
                },
            )
        elif method == "notifications/cancelled":
            _cancelled.add(params.get("requestId"))
        elif method in ("ping", "tools/list"):
            _reply(msg, {"tools": []} if method == "tools/list" else {})
        elif method == "events/list":
            entry = {
                "name": EVENT_NAME,
                "description": "Something happened to a topic.",
                "delivery": ["push"],
                "inputSchema": EVENT_SCHEMA,
                "payloadSchema": PAYLOAD_SCHEMA,
            }
            _reply(msg, {"resultType": "complete", "events": [entry]})
        elif method == "events/stream":
            if params.get("name") != EVENT_NAME:
                _error(msg, -32023, "NotFound", {"kind": "event"})
            elif (params.get("arguments") or {}).get("topic") == "ended":
                _error(msg, -32001, "that subject has already ended", {"reason": "already_ended"})
            else:
                threading.Thread(target=_stream, args=(msg, path), daemon=True).start()
        elif method is not None and "id" in msg:
            _error(msg, -32601, "Method not found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
