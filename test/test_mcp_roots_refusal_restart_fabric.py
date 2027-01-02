"""A roots refusal on a shared server, then a broker restart, from the worker's side.

Real stub processes, started with the command the rewriter's overlay names, and two real
daemons that hold the targets the rewriter gave them. Two chats share one server; the
server asks for its client's roots and is refused; the next restart withdraws it from
sharing. A call each chat makes across that restart is served once, from a backend of its
own, with the Runtime Fabric on. Off, it fails with "stopped being shared", as on main.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from test_stub_broker_reconnect import (
    _clean_env,
    _drive,
    _init_frame,
    _read_reply_id,
    _reap,
    _start_daemon,
    _stderr_line_with,
    _stop_daemon,
)

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import hazards, launch_approval
from kiro_crew.mcp_gateway.manager import BACKEND_WORK_DIR_ENV
from kiro_crew.mcp_gateway.rewriter import rewrite_agents
from kiro_crew.session_pid_sig import publish_session_pid

pytestmark = pytest.mark.xdist_group("mcp_gateway")

#: The rewrite here records its own approval, so the daemon enforces the real store.
ENFORCE_LAUNCH_APPROVAL = True

#: ``ask`` makes the server ask for roots and answers with what it was told; ``who``
#: answers with the backend's pid and logs the call. ``run`` keeps it out of folder scope.
_SERVER = """
import json, os, sys

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\\n")
    sys.stdout.flush()

asked_by = None
for line in sys.stdin:
    m = json.loads(line)
    method, i = m.get("method"), m.get("id")
    if method == "initialize":
        info = {"name": "roots", "version": "1"}
        version = m["params"]["protocolVersion"]
        send({"id": i, "result": {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": info}})
    elif method == "tools/call" and m["params"]["name"] == "ask":
        asked_by = i
        send({"id": "roots-1", "method": "roots/list"})
    elif method == "tools/call":
        with open(os.path.join(sys.argv[1], str(os.getpid())), "a", encoding="utf-8") as log:
            log.write(m["params"]["arguments"]["who"] + "\\n")
        send({"id": i, "result": {"content": [{"type": "text", "text": str(os.getpid())}]}})
    elif i == "roots-1":
        send({"id": asked_by, "result": {"content": [{"type": "text", "text": json.dumps(m.get("error"))}]}})
    elif method and i is not None:
        send({"id": i, "result": {}})
"""


@pytest.fixture(params=["on", "off"])
def fabric(request, monkeypatch) -> bool:
    if request.param == "on":
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    return request.param == "on"


def _call(req_id: int, name: str, **arguments: str) -> str:
    params = {"name": name, "arguments": arguments}
    frame = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}
    return json.dumps(frame) + "\n"


def _text(reply: dict[str, Any]) -> str:
    assert "result" in reply, reply
    return reply["result"]["content"][0]["text"]


@pytest.mark.asyncio
async def test_a_call_across_the_restart_that_withdraws_a_refused_server_is_served_once(
    tmp_path: Path, short_sock_dir, monkeypatch, fabric
) -> None:
    monkeypatch.setenv("KIROCREW_MCP_LOG", "debug")
    sock = Path(short_sock_dir) / "gw.sock"
    calls = tmp_path / "calls"  # a file for each backend: two may log at once
    calls.mkdir()
    script = tmp_path / "server.py"
    script.write_text(_SERVER, encoding="utf-8")
    agents, overlays, work_dir, home = (tmp_path / n for n in ("agents", "overlays", "wd", "home"))
    for folder in (agents, work_dir, home):
        folder.mkdir()
    monkeypatch.setenv(BACKEND_WORK_DIR_ENV, str(work_dir))
    launch = {"command": sys.executable, "args": [str(script), str(calls)]}
    spec = {"name": "probe", "mcpServers": {"srv": launch}, "tools": ["@srv"]}
    (agents / "probe.json").write_text(json.dumps(spec), encoding="utf-8")

    def rewrite() -> dict[str, Any]:
        """One gateway start: hand the daemon its targets, return the overlay's ``srv``."""
        for name in [n for n in os.environ if n.startswith("KIROCREW_MCP_TARGET_")]:
            monkeypatch.delenv(name)
        approvals = launch_approval.load_approvals()
        approvals.auto = True
        _results, targets = rewrite_agents(
            source_dir=agents,
            overlay_dir=overlays,
            socket_path=sock,
            work_dir=work_dir,
            stub_servers=frozenset({"srv"}),
            approvals=approvals,
        )
        launch_approval.save_pass(approvals)
        for name, value in targets.items():
            monkeypatch.setenv(name, value)
        overlay = json.loads((overlays / "probe.json").read_text(encoding="utf-8"))
        return overlay["mcpServers"]["srv"]

    entry = rewrite()
    assert entry["command"] != launch["command"] or entry["args"] != launch["args"]
    # A channel chat: the gateway answers no roots for one, so the server is refused.
    publish_session_pid(os.getpid(), "telegram:42")
    stop, daemon = await _start_daemon(sock, gw.env_target_resolver)
    stubs: list[asyncio.subprocess.Process] = []
    try:
        for _chat in ("a", "b"):
            stub = await asyncio.create_subprocess_exec(
                entry["command"],
                *entry["args"],
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(work_dir),
                env={**_clean_env(), **entry.get("env", {}), "KIROCREW_HOME": str(home)},
            )
            stubs.append(stub)
            assert "result" in await _drive(stub, _init_frame(1), 1)
        shared = {_text(await _drive(s, _call(2, "who", who="before"), 2)) for s in stubs}
        assert len(shared) == 1, "both chats use one backend"
        assert "2 stubs share this backend" in _text(await _drive(stubs[0], _call(3, "ask"), 3))

        # As the daemon's periodic sweep does: its flush at the stop runs in a thread.
        hazards.flush_sink()
        await _stop_daemon(stop, daemon)
        assert rewrite() == launch, "a new session runs its own copy"
        for who, stub in zip("ab", stubs):
            await asyncio.wait_for(_stderr_line_with(stub, "gateway not back yet"), 60)
            assert stub.stdin is not None
            stub.stdin.write(_call(4, "who", who=who).encode())
            await stub.stdin.drain()
        stop, daemon = await _start_daemon(sock, gw.env_target_resolver)
        replies = [await _read_reply_id(stub, 4) for stub in stubs]

        logged = [who for log in calls.iterdir() for who in log.read_text("utf-8").split()]
        assert logged.count("before") == 2
        served = [who for who in logged if who != "before"]
        if fabric:
            assert len({_text(r) for r in replies}) == 2, "each chat has a backend of its own"
            assert sorted(served) == ["a", "b"], "each call ran once"
        else:
            assert all("stopped being shared" in r["error"]["message"] for r in replies)
            assert served == []
    finally:
        await _reap(stubs)
        await _stop_daemon(stop, daemon)
