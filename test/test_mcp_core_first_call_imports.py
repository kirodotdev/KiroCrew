"""What ``mcp-core`` has loaded once it has booted and answered its first tool calls.

A chat's core server boots on its first call and then lives as long as the chat, so
every module that boot and those calls import is held once per chat for its whole life.
Some large graphs only one kind of call needs stay out until that call: the
consolidator and the LLM turn helpers (the ``kiro_crew.history`` facade serves them on
first use), the channel runtime (the containment gate every call passes reads its verb
list from the leaf ``kiro_crew.channel_dispatch_verbs``), the AutoNudge stack
(``kiro_crew.mcp_core`` serves its binding-key helpers on first use), and the skill
runtime with the cron service behind it (``kiro_crew.mcp_core`` serves ``SkillsLoader``
on first use).

The check runs the server's real entry in a fresh interpreter, lets it boot, sends it
the calls a chat's core server answers first (``resource_status``, ``spawn_list``,
``memory_recall``), and reads the modules loaded then. A later import that pulls one of
these graphs back on that path fails here instead of silently costing every chat.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import subprocess
import sys
import threading
from collections.abc import Iterator

import pytest
from test_mcp_slim_entry import _child_env

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Keep interpreter cold starts on one worker.
pytestmark = pytest.mark.xdist_group(name="mcp_core_first_call_imports")

#: Never loaded by core's boot and its first calls. Each is the root of a graph only
#: another kind of call needs.
FORBIDDEN_AFTER_THE_FIRST_CALLS = (
    "kiro_crew.autonudge",
    "kiro_crew.channel",
    "kiro_crew.history_consolidation",
    "kiro_crew.llm_helpers",
    "kiro_crew.skills",
)

#: Loaded by then, so the check is not blind: the handlers and the history facade.
LOADED_AFTER_THE_FIRST_CALLS = (
    "kiro_crew.channel_dispatch_verbs",
    "kiro_crew.history",
    "kiro_crew.mcp_core",
)

CALLS = (
    ("resource_status", {}),
    ("spawn_list", {}),
    ("memory_recall", {"query": "what did we decide"}),
)

_MARK = "MODULES-AFTER-CALLS "

#: Boots the server's entry on a stdin holding ``initialize`` (the answer before the
#: handlers), then calls the tools in-process as the stdio loop would and prints what is
#: loaded.
_PROBE = f"""
import io, json, os, sys
from kiro_crew import mcp_entry

read_fd, write_fd = os.pipe()
os.write(write_fd, sys.argv[1].encode("utf-8"))
os.close(write_fd)
sys.stdin = io.TextIOWrapper(io.open(read_fd, "rb"))
server = mcp_entry.slim_server(["mcp-core"])
assert server is not None, "mcp-core did not boot as a slim server"
import gc
booted_gc = {{"enabled": gc.isenabled(), "frozen": gc.get_freeze_count(), "threshold": gc.get_threshold()}}
from kiro_crew import mcp_core

replies = {{name: mcp_core._call_tool(name, args) for name, args in json.loads(sys.argv[2])}}
sys.stdout.flush()
sys.stderr.write({_MARK!r} + json.dumps({{"modules": sorted(sys.modules), "replies": replies, "gc": booted_gc}}) + "\\n")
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


@pytest.fixture(scope="module")
def after_calls(tmp_path_factory: pytest.TempPathFactory, gateway_port: int) -> dict:
    tmp_path = tmp_path_factory.mktemp("core")
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, _REQUESTS, json.dumps(CALLS)],
        env=_child_env(
            tmp_path,
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_PORT=str(gateway_port),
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


def test_each_first_call_got_an_answer(after_calls: dict) -> None:
    replies = after_calls["replies"]
    assert set(replies) == {name for name, _args in CALLS}
    for name, reply in replies.items():
        assert isinstance(reply, str) and reply, name
        assert not reply.startswith("Error: Unknown tool"), (name, reply[:200])


def test_the_check_sees_the_handlers_loaded(after_calls: dict) -> None:
    loaded = set(after_calls["modules"])
    assert [name for name in LOADED_AFTER_THE_FIRST_CALLS if name not in loaded] == []


def test_boot_ends_with_gc_on_and_its_heap_frozen(after_calls: dict) -> None:
    """``mcp_entry._boot`` freezes what boot built, so no full pass walks it again."""
    booted = after_calls["gc"]
    assert booted["enabled"] is True
    assert booted["frozen"] > 10_000  # the boot heap (about 135,000 objects on Linux)
    assert booted["threshold"][2] == 1


def test_no_forbidden_graph_loads_by_the_first_calls(after_calls: dict) -> None:
    loaded = set(after_calls["modules"])
    assert [name for name in FORBIDDEN_AFTER_THE_FIRST_CALLS if name in loaded] == []
