"""Which ``kiro_crew.security`` gates a helper server has loaded after its first calls.

Every chat runs its own helper servers, and each holds ``kiro_crew.security`` for its
whole life: the platform layer imports it at boot. The package serves its submodules on
first use, so a server whose calls never run a command gate never loads the gate's
graph. Loading them all at import cost about 1 MB RSS per server.

The check runs each server's real entry in a fresh interpreter, lets it boot, sends it
the calls a chat makes first, and reads the modules loaded then. A later eager import
that pulls the gates back on that path fails here instead of silently costing every chat.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_mcp_slim_entry import _child_env

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Keep interpreter cold starts on one worker.
pytestmark = pytest.mark.xdist_group(name="security_first_call_imports")

#: Never loaded by these servers' boot and first calls: the argv floor (and the git, ssh
#: and self-protection owners it loads), the argv rules, the inline-payload reader, the
#: rm floor and the shared helpers. Only a command gate reads them.
FORBIDDEN_AFTER_THE_FIRST_CALLS = (
    "kiro_crew.security.argv_floor",
    "kiro_crew.security.argv_rules",
    "kiro_crew.security.helpers",
    "kiro_crew.security.inline_payload",
    "kiro_crew.security.rm_floor",
)

#: server -> the calls a chat sends it first.
CALLS = {
    "mcp-core": (
        ("resource_status", {}),
        ("spawn_list", {}),
        ("memory_recall", {"query": "what did we decide"}),
    ),
    "mcp-cron": (("cron_list", {}),),
    "mcp-dashboard": (("chat_folder_tree", {}),),
    "mcp-guide": (("find_ui", {"query": "where is the model setting"}),),
}

_MARK = "MODULES-AFTER-CALLS "

#: Boots the server's entry on a stdin holding ``initialize`` and ``tools/list`` (the
#: answers before the handlers), then calls the tools in-process as the stdio loop
#: would and prints what is loaded.
_PROBE = f"""
import importlib, io, json, os, sys
from kiro_crew import mcp_entry

command = sys.argv[1]
read_fd, write_fd = os.pipe()
os.write(write_fd, sys.argv[2].encode("utf-8"))
os.close(write_fd)
sys.stdin = io.TextIOWrapper(io.open(read_fd, "rb"))
assert mcp_entry.slim_server([command]) is not None, command
handlers = importlib.import_module(mcp_entry.SLIM_SERVERS[command][0])
replies = {{name: handlers._call_tool(name, args) for name, args in json.loads(sys.argv[3])}}
sys.stdout.flush()
sys.stderr.write({_MARK!r} + json.dumps({{"modules": sorted(sys.modules), "replies": replies}}) + "\\n")
"""

_REQUESTS = "".join(
    json.dumps(frame) + "\n"
    for frame in (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "first-call", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
)


class _Gateway(http.server.BaseHTTPRequestHandler):
    """Answers every gateway read and write the calls make with an empty object."""

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer  # noqa: N815 - the handler protocol's names

    def log_message(self, *_args: object) -> None:
        pass


class _LoopbackServer(http.server.ThreadingHTTPServer):
    """Binds without ``HTTPServer.server_bind``'s host-name lookup, which can stall."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)


@pytest.fixture(scope="module")
def gateway_port() -> Iterator[int]:
    server = _LoopbackServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=FALLBACK_TIMEOUT_SECS)


def _after_calls(command: str, tmp_path: Path, port: int) -> dict:
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, command, _REQUESTS, json.dumps(CALLS[command])],
        env=_child_env(
            tmp_path,
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_PORT=str(port),
            KIROCREW_SESSION_KEY="dashboard:first-call",
        ),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    return json.loads(marked[-1][len(_MARK) :])


@pytest.mark.parametrize("command", sorted(CALLS))
def test_no_command_gate_loads_by_the_first_calls(
    command: str, tmp_path: Path, gateway_port: int
) -> None:
    after = _after_calls(command, tmp_path, gateway_port)
    assert set(after["replies"]) == {name for name, _args in CALLS[command]}
    for name, reply in after["replies"].items():
        assert isinstance(reply, str) and reply, name
        assert not reply.startswith("Error: Unknown tool"), (name, reply[:200])
    loaded = set(after["modules"])
    # Not blind: the package itself is loaded by then.
    assert "kiro_crew.security" in loaded
    assert [name for name in FORBIDDEN_AFTER_THE_FIRST_CALLS if name in loaded] == []
