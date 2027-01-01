#!/usr/bin/env python3
"""A third-party stdio MCP server whose tools take a folder, for the first-list tests.

Like most such servers it reads a relative folder, or one it was not given, against the
folder it runs in. Each answer names the folder the call acted on, so a test sees where a
call went. Every launch and every frame read is one JSON line of the log in ``argv[1]``
(:func:`frames_in`).

``FAKE_FOLDER_LIST`` says what it does with ``tools/list``: one word for each process in
the order they start, the last word for every later one.

* ``answer``: the whole list at once (the default);
* ``pages``: one tool a page;
* ``never``: no answer;
* ``error``: a JSON-RPC error;
* ``held``: the whole list, once ``notifications/release`` came;
* ``deaf``: the whole list, and it reads no more after it though it stays up.

``FAKE_FOLDER_WRITER=1`` adds ``remember``, a declared writer that names no target, so the
gateway lets its calls take turns. ``FAKE_FOLDER_LOST=1`` refuses the first call as not
initialized, as a server does whose MCP session was lost behind its pipe.
``FAKE_FOLDER_IDENTITY=1`` advertises the caller identity, as Kiro Crew's own servers do.

Stdlib only; run as ``sys.executable <this file> <log>``.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

LAUNCH = "launch"


def frames_in(log: Path, method: str = "") -> list[dict[str, Any]]:
    """What the processes of one server wrote to *log*, oldest first; only *method*'s when named."""
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    # The last piece is empty, or a line still being written.
    found = [json.loads(line) for line in text.split("\n")[:-1]]
    return [f for f in found if not method or f["method"] == method]


def _tool(name: str, required: list[str], *optional: str, **fields: Any) -> dict[str, Any]:
    properties = {key: {"type": "string"} for key in (*required, *optional)}
    schema = {"type": "object", "properties": properties, "required": required}
    return {"name": name, "inputSchema": schema, **fields}


TOOLS = [
    _tool("status", ["repo_path"]),
    _tool("save", ["directory"], "text"),
    _tool("run", ["command"], "cwd"),
    _tool("echo", [], "text"),
    _tool("grow", []),
]
WRITER = _tool("remember", [], "text", annotations={"readOnlyHint": False})
ADDED = _tool("later", ["cwd"])


def _send(frame: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **frame}) + "\n")
    sys.stdout.flush()


def _note(log: Path, **what: Any) -> None:
    line = json.dumps({"pid": os.getpid(), **what}) + "\n"
    with open(log, "a", encoding="utf-8") as out:
        out.write(line)


def _list(how: str, tools: list[dict[str, Any]], msg: dict[str, Any]) -> None:
    if how == "never":
        return
    if how == "error":
        _send({"id": msg["id"], "error": {"code": -32603, "message": "no list today"}})
        return
    if how == "pages":
        page = int((msg.get("params") or {}).get("cursor") or 0)
        result: dict[str, Any] = {"tools": [tools[page]]}
        if page + 1 < len(tools):
            result["nextCursor"] = str(page + 1)
        _send({"id": msg["id"], "result": result})
        return
    if how == "deaf":
        os.close(sys.stdin.fileno())
    _send({"id": msg["id"], "result": {"tools": tools}})
    if how == "deaf":
        threading.Event().wait()


def _call(tools: list[dict[str, Any]], name: str, args: dict[str, Any]) -> str:
    """The text a tool answers; raises for an argument its schema requires and it cannot do without."""
    if name == "status":
        return os.path.abspath(args["repo_path"])
    if name == "later":
        return os.path.abspath(args["cwd"])
    if name == "run":
        return os.path.abspath(args.get("cwd") or ".")
    if name == "save":
        target = os.path.join(args.get("directory") or ".", "saved.txt")
        Path(target).write_text(args.get("text") or "", encoding="utf-8")
        return "Saved"
    if name == "grow":
        tools.append(ADDED)
        _send({"method": "notifications/tools/list_changed"})
    return args.get("text") or "ok"


def main() -> int:
    log = Path(sys.argv[1])
    words = os.environ.get("FAKE_FOLDER_LIST", "answer").split(",")
    how = words[min(len(frames_in(log, LAUNCH)), len(words) - 1)]
    tools = [*TOOLS, *([WRITER] if os.environ.get("FAKE_FOLDER_WRITER") else [])]
    lost = bool(os.environ.get("FAKE_FOLDER_LOST"))
    held: list[dict[str, Any]] = []
    _note(log, method=LAUNCH, cwd=os.getcwd())
    for line in sys.stdin:
        msg = json.loads(line) if line.strip() else {}
        method, params = msg.get("method"), msg.get("params") or {}
        if method is None:
            continue
        _note(
            log,
            method=method,
            id=msg.get("id"),
            name=params.get("name"),
            arguments=params.get("arguments"),
            request=params.get("requestId"),
        )
        if method == "initialize":
            capabilities: dict[str, Any] = {"tools": {"listChanged": True}}
            if os.environ.get("FAKE_FOLDER_IDENTITY"):
                capabilities["experimental"] = {"kirocrew.caller-identity": {"schemaVersion": 1}}
            result = {
                "protocolVersion": params.get("protocolVersion"),
                "capabilities": capabilities,
                "serverInfo": {"name": "folders", "version": "1"},
            }
            _send({"id": msg["id"], "result": result})
        elif method == "tools/list" and how == "held":
            held.append(msg)
        elif method == "tools/list":
            _list(how, tools, msg)
        elif method == "notifications/release":
            how = "answer"
            while held:
                _list(how, tools, held.pop(0))
        elif method == "tools/call" and lost:
            lost = False
            refusal = {"code": -32602, "message": "Invalid request parameters", "data": ""}
            _send({"id": msg["id"], "error": refusal})
        elif method == "tools/call":
            try:
                text, failed = _call(tools, params["name"], params.get("arguments") or {}), False
            except (KeyError, OSError) as exc:
                text, failed = f"{type(exc).__name__}: {exc}", True
            content = [{"type": "text", "text": text}]
            _send({"id": msg["id"], "result": {"content": content, "isError": failed}})
        elif "id" in msg:
            _send({"id": msg["id"], "result": {}})
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    raise SystemExit(main())
