"""``python -m kirocrew_watch`` over stdio, as an MCP events client sees it.

The server runs as its own process, one per handshake: the 2026 and 2025 eras
cannot share a connection. Each case writes its JSON-RPC requests, closes
stdin and reads every answer, so nothing waits on a line that never comes. No
request reaches a provider: only discovery, the list and refused polls run.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: One worker runs both cases in turn, so the two server children never start at once.
pytestmark = pytest.mark.xdist_group("kirocrew_watch_stdio")

#: The ``src`` folder holding ``kirocrew_watch``.
SRC = Path(__file__).resolve().parents[1] / "src"
EVENTS = "io.modelcontextprotocol/events"
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {"extensions": {EVENTS: {}}},
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
}


def _exchange(
    tmp_path: Path, messages: list[dict[str, Any]], args: tuple[str, ...] = ("-m", "kirocrew_watch")
) -> dict[int, dict[str, Any]]:
    env = dict(os.environ, KIROCREW_HOME=str(tmp_path / "home"))
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(SRC), env.get("PYTHONPATH", "")) if p)
    wanted = {m["id"] for m in messages if "id" in m}
    proc = subprocess.Popen(
        [sys.executable, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(tmp_path),
    )
    lines: queue.Queue[str] = queue.Queue()
    reader = threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout or ()], daemon=True)
    reader.start()
    got: dict[int, dict[str, Any]] = {}
    try:
        assert proc.stdin is not None
        for m in messages:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
        proc.stdin.flush()
        # Stdin stays open until every answer is in: the server ends at EOF and
        # drops a request it has not answered yet.
        while not wanted <= set(got):
            answer = json.loads(lines.get(timeout=FALLBACK_TIMEOUT_SECS))
            if "id" in answer:
                got[answer["id"]] = answer
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
    return got


def _modern(n: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"id": n, "method": method, "params": {**params, "_meta": META}}


def test_a_modern_client_discovers_lists_and_is_refused_plainly(tmp_path: Path) -> None:
    got = _exchange(
        tmp_path,
        [
            _modern(1, "server/discover", {}),
            _modern(2, "events/list", {}),
            _modern(3, "events/poll", {"name": "site.changed", "arguments": {}, "cursor": None}),
            _modern(
                4,
                "events/poll",
                {"name": "pull_request.changed", "arguments": {"url": "nope"}, "cursor": None},
            ),
            _modern(
                5,
                "events/poll",
                {
                    "name": "pull_request.changed",
                    "arguments": {"url": "https://github.com/a/b/pull/1"},
                    "cursor": "garbage",
                },
            ),
        ],
    )
    assert EVENTS in got[1]["result"]["capabilities"]["extensions"]
    names = [e["name"] for e in got[2]["result"]["events"]]
    assert names == ["pull_request.changed", "pull_request.ended", "workflow_run.completed"]
    assert all("inputSchema" in e for e in got[2]["result"]["events"])
    assert got[3]["error"]["code"] == -32023
    assert got[3]["error"]["data"] == {"kind": "event"}
    assert got[4]["error"]["code"] == -32602
    assert got[5]["error"]["code"] == -32602


def test_a_client_on_the_initialize_handshake_can_list_and_poll(tmp_path: Path) -> None:
    got = _exchange(
        tmp_path,
        [
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            {"method": "notifications/initialized"},
            {"id": 2, "method": "events/list", "params": {}},
            {"id": 3, "method": "events/poll", "params": {"name": "workflow_run.completed"}},
        ],
    )
    assert "result" in got[1]
    assert len(got[2]["result"]["events"]) == 3
    assert got[3]["error"]["code"] == -32602
