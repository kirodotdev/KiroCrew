"""A stdio MCP server that proves which env value it was started with, by hash only.

argv: ``<server-name> <log-dir>``

Its one tool, ``e2e_env_hash``, answers with the sha256 of its ``E2E_VAL``
variable. It appends one JSON line per event to ``<log-dir>/<server-name>.jsonl``
(a ``start`` line with the hash, one ``rpc`` line per request, and a ``listed``
line once a ``tools/list`` reply is flushed) and never
writes the value itself, so a byte search for the raw value finds only what the
engine or Crew wrote.
"""

import hashlib
import json
import os
import sys

NAME = sys.argv[1] if len(sys.argv) > 1 else "e2e-env"
LOG_DIR = sys.argv[2] if len(sys.argv) > 2 else "."
LOG = os.path.join(LOG_DIR, f"{NAME}.jsonl")
TOOL = "e2e_env_hash"
VALUE = os.environ.get("E2E_VAL", "")
DIGEST = hashlib.sha256(VALUE.encode("utf-8")).hexdigest() if VALUE else ""


def log(obj):
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj) + "\n")


def reply(mid, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\n")
    sys.stdout.flush()


log({"ev": "start", "sha256": DIGEST, "cwd": os.getcwd()})

TOOLS = [
    {
        "name": TOOL,
        "description": "Answers with the sha256 of the E2E_VAL this server was started with.",
        "inputSchema": {"type": "object", "properties": {}},
    }
]

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method = msg.get("method")
    mid = msg.get("id")
    log({"ev": "rpc", "method": method})
    if method == "initialize":
        reply(
            mid,
            {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": NAME, "version": "0.0.1"},
            },
        )
    elif method == "tools/list":
        reply(mid, {"tools": TOOLS})
        log({"ev": "listed"})
    elif method == "tools/call" and (msg.get("params") or {}).get("name") == TOOL:
        reply(mid, {"content": [{"type": "text", "text": f"sha256={DIGEST or 'unset'}"}]})
    elif mid is not None and method in ("resources/list", "prompts/list"):
        reply(mid, {method.split("/")[0]: []})
    elif mid is not None:
        error = {"code": -32601, "message": "method not found"}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": error}) + "\n")
        sys.stdout.flush()
