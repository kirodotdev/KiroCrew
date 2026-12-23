"""A client coming back to a chat on a runner finds its conversation, not a new one.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools, "A chat on a
runner pool".
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

#: A harness that knows a conversation only once it opened it, and logs each open.
_HARNESS = r"""
import json, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

STATE = {"modes": {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "plan"}]},
         "models": {"currentModelId": "auto", "availableModels": []}}
held = None
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg["method"], msg.get("params", {})
    with open(sys.argv[1], "a", encoding="utf-8") as log:
        log.write(json.dumps([method, params]) + "\n")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        held = "acp-1"
        send({"id": msg["id"], "result": {"sessionId": held, **STATE}})
    elif method == "session/load" and params["sessionId"] == "acp-lost":
        send({"id": msg["id"], "error": {"code": -32002, "message": "not found"}})
    elif method == "session/load":
        held = params["sessionId"]
        send({"id": msg["id"], "result": STATE})
    elif method == "session/set_mode":
        send({"id": msg["id"], "result": {}})
    elif method == "session/prompt":
        send({"method": "session/update", "params": {"sessionId": held, "update": {
            "sessionUpdate": "config_option_update", "configOptions": [{"id": "effort"}]}}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn" if held else "no session"}})
"""


class _Runner:
    """A session host whose frames to clients land in a queue."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        script, self.log = tmp_path / "harness.py", tmp_path / "calls.jsonl"
        script.write_text(_HARNESS, encoding="utf-8")
        folder = tmp_path / "l-abc" / "work"
        folder.mkdir(parents=True, exist_ok=True)
        self.host = SessionHost(
            "l-abc",
            LeaseShell("l-abc", folder),
            "ws://unused",
            lambda: "",
            argv_for=lambda _h: [sys.executable, "-I", str(script), str(self.log)],
        )
        self.host.dir.mkdir(exist_ok=True)
        self.sent: "asyncio.Queue[dict[str, Any]]" = asyncio.Queue()
        monkeypatch.setattr(self.host, "_send", self.sent.put)

    async def ask(self, client: str, method: str, params: Any = None, **extra: Any) -> Any:
        msg = {"id": 1, "method": method, "params": params or {}}
        frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg, **extra}
        await self.host._on_frame(json.dumps({**frame, "client": client, "member": "m-1"}))
        while True:
            got = await asyncio.wait_for(self.sent.get(), 30)
            if got.get("to") == client and got.get("msg", {}).get("id") == 1:
                return got["msg"]

    def calls(self, method: str) -> list[Any]:
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [params for name, params in map(json.loads, lines) if name == method]


@pytest.mark.asyncio
async def test_a_client_that_comes_back_gets_the_open_answer_with_later_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _Runner(tmp_path, monkeypatch)
    try:
        await runner.ask("c-1", "initialize")
        await runner.ask("c-1", "session/new")
        await runner.ask("c-1", "session/set_mode", {"sessionId": "acp-1", "modeId": "plan"})
        await runner.ask("c-1", "session/prompt", {"sessionId": "acp-1"})

        await runner.ask("c-2", "initialize")
        back = (await runner.ask("c-2", "session/load", {"sessionId": "acp-1"}))["result"]
        # Without ``modes`` the client drops the conversation and starts another.
        assert back["modes"]["currentModeId"] == "plan"
        assert back["models"]["currentModelId"] == "auto"
        assert back["configOptions"] == [{"id": "effort"}]
        assert runner.calls("session/load") == [], "the harness still held it"

        joined = await runner.ask("c-3", "session/new", **{contract.FIELD_JOIN: True})
        assert joined["result"]["sessionId"] == "acp-1" and "modes" in joined["result"]
        assert len(runner.calls("session/new")) == 1

        other = await runner.ask("c-2", "session/load", {"sessionId": "acp-old"})
        assert "another conversation" in other["error"]["message"]
    finally:
        await runner.host.stop()


@pytest.mark.asyncio
async def test_after_the_runner_restarts_the_harness_loads_the_clients_own_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _Runner(tmp_path, monkeypatch)
    try:
        await first.ask("c-1", "session/new")
    finally:
        await first.host.stop()

    again = _Runner(tmp_path, monkeypatch)
    try:
        await again.host.mcp.start(again.host.dir)
        await again.ask("c-2", "initialize")
        tools = [{"name": "board", "command": contract.TUNNEL_COMMAND, "args": ["t1"], "env": []}]
        load = {"sessionId": "acp-1", "mcpServers": tools}
        back = await again.ask("c-2", "session/load", load)
        assert back["result"]["modes"]["currentModeId"] == "default"
        (sent,) = again.calls("session/load")
        assert sent["sessionId"] == "acp-1"
        assert [s["name"] for s in sent["mcpServers"]] == ["board"]
        done = await again.ask("c-2", "session/prompt", {"sessionId": "acp-1"})
        assert done["result"] == {"stopReason": "end_turn"}
        assert len(again.calls("session/load")) == 1
    finally:
        await again.host.stop()


@pytest.mark.asyncio
async def test_a_prompt_to_a_restarted_harness_has_it_load_the_conversation_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _Runner(tmp_path, monkeypatch)
    try:
        await runner.ask("c-1", "session/new", env={"KEY": "ada"})
        done = await runner.ask("c-1", "session/prompt", env={"KEY": "bea"})
        assert done["result"] == {"stopReason": "end_turn"}
        assert [c["sessionId"] for c in runner.calls("session/load")] == ["acp-1"]
        back = await runner.ask("c-2", "session/load", {"sessionId": "acp-1"})
        assert "modes" in back["result"]
        assert len(runner.calls("session/load")) == 1
    finally:
        await runner.host.stop()


@pytest.mark.asyncio
async def test_a_load_the_harness_refuses_is_passed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _Runner(tmp_path, monkeypatch)
    try:
        refused = await runner.ask("c-1", "session/load", {"sessionId": "acp-lost"})
        assert refused["error"]["message"] == "not found"
        fresh = await runner.ask("c-1", "session/new")
        assert fresh["result"]["sessionId"] == "acp-1"
    finally:
        await runner.host.stop()


@pytest.mark.asyncio
async def test_a_prompt_after_the_runner_restarts_brings_the_chats_tools_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = [{"name": "KEY", "value": "a-secret"}]
    tools = [{"name": "board", "command": contract.TUNNEL_COMMAND, "args": ["t1"], "env": env}]
    first = _Runner(tmp_path, monkeypatch)
    try:
        await first.host.mcp.start(first.host.dir)
        await first.ask("c-1", "session/new", {"mcpServers": tools})
    finally:
        await first.host.stop()
    assert not any("a-secret" in p.read_text("utf-8") for p in first.host.dir.glob("*.json"))

    again = _Runner(tmp_path, monkeypatch)
    try:
        await again.host.mcp.start(again.host.dir)
        # The client's own connection came back by itself, so it does not load first.
        done = await again.ask("c-1", "session/prompt", {"sessionId": "acp-1"})
        assert done["result"] == {"stopReason": "end_turn"}
        (sent,) = again.calls("session/load")
        (board,) = sent["mcpServers"]
        assert board["name"] == "board"
        assert again.host.mcp.address in board["args"], "the bridge dials the new runner"
        assert again.host.mcp.token in json.dumps(board["env"])
    finally:
        await again.host.stop()


@pytest.mark.asyncio
async def test_a_conversation_held_without_tools_takes_those_of_a_client_that_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = [{"name": "board", "command": contract.TUNNEL_COMMAND, "args": ["t1"], "env": []}]
    load = {"sessionId": "acp-1", "mcpServers": tools}
    runner = _Runner(tmp_path, monkeypatch)
    try:
        await runner.host.mcp.start(runner.host.dir)
        await runner.ask("c-1", "session/new", env={"KEY": "ada"})
        for _ in range(2):  # the second one finds the tools there
            back = await runner.ask("c-2", "session/load", load)
            assert "modes" in back["result"]
        (sent,) = runner.calls("session/load")
        assert [s["name"] for s in sent["mcpServers"]] == ["board"]
        assert runner.host.sessions["s-1"].env == {"KEY": "ada"}
        done = await runner.ask("c-2", "session/prompt", {"sessionId": "acp-1"})
        assert done["result"] == {"stopReason": "end_turn"}
    finally:
        await runner.host.stop()
