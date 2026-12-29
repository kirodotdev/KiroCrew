"""The fake ACP backend's ``[[MCP_CALL:<json>]]``: a real ``tools/call`` on a declared server.

In-process, with a tiny stdio server written to ``tmp_path`` and the sandbox wrap stubbed to
a plain launch, so every branch of ``_call_declared_tool`` and ``_emit_mcp_call`` runs
without a gateway.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.testing import fake_acp_backend as fake

# Each case starts its own interpreter child: one worker runs them one after another.
pytestmark = pytest.mark.xdist_group("fake_acp_mcp_call")

#: Answers ``initialize`` and ``tools/call`` the way the test asks through its argv.
_SERVER = """
import json, sys
mode = sys.argv[1]
for line in sys.stdin:
    frame = json.loads(line)
    if frame.get("id") == 1:
        if mode == "close":
            sys.exit(0)
        print("not json", flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}), flush=True)
    elif frame.get("id") == 2:
        if mode == "error":
            answer = {"jsonrpc": "2.0", "id": 2, "error": {"message": "no such tool"}}
        else:
            text = frame["params"]["name"] + " " + json.dumps(frame["params"]["arguments"])
            content = [{"type": "text", "text": text}, "not a block"]
            answer = {"jsonrpc": "2.0", "id": 2, "result": {"content": content}}
        print(json.dumps(answer), flush=True)
"""


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import kiro_crew.sandbox_rlimit as rlimit
    import kiro_crew.sandbox_spawn as spawn

    script = tmp_path / "server.py"
    script.write_text(_SERVER, encoding="utf-8")
    monkeypatch.setattr(spawn, "sandboxed_spawn_argv", lambda argv, env=None: (argv, env, None))
    monkeypatch.setattr(rlimit, "popen_limited", subprocess.Popen)
    monkeypatch.setattr(fake, "_SESSIONS", {})
    monkeypatch.setattr(fake, "_SESSION_AGENTS", {})
    return script


def _declare(script: Path, mode: str, *, in_block: bool = False) -> None:
    entry: dict[str, Any] = {"command": sys.executable, "args": [str(script), mode]}
    if in_block:
        fake._SESSIONS["s1"] = ([], "")
        fake._SESSION_AGENTS["s1"] = [
            {"id": "a", "mcpServers": {"srv": {**entry, "env": {"X_BLOCK": "1"}}}}
        ]
    else:
        fake._SESSIONS["s1"] = (
            [{"name": "srv", **entry, "env": [{"name": "X", "value": "1"}]}],
            "",
        )


def _call() -> str:
    return fake._call_declared_tool("s1", "srv", "monitor_watch", {"deliver": "events"})


@pytest.mark.parametrize("in_block", [False, True])
def test_the_tool_is_really_called_on_the_declared_server(server: Path, in_block: bool) -> None:
    _declare(server, "ok", in_block=in_block)
    assert _call() == 'monitor_watch {"deliver": "events"}'


def test_an_error_answer_is_the_result(server: Path) -> None:
    _declare(server, "error")
    assert _call() == "Error: no such tool"


def test_a_server_that_closes_first_is_said(server: Path) -> None:
    _declare(server, "close")
    assert "closed before it answered" in _call()


def test_a_call_past_its_time_is_said(server: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fake, "MCP_CALL_WAIT_SECS", 0.0)
    _declare(server, "ok")
    assert "did not answer in time" in _call()


def test_a_server_that_is_not_stdio_is_said(server: Path) -> None:
    fake._SESSIONS["s1"] = ([{"name": "srv", "type": "http", "url": "http://x"}], "")
    assert "is not a stdio server" in _call()
    assert "is not a stdio server" in fake._call_declared_tool("s1", "missing", "t", {})


def test_no_sandbox_starts_nothing(server: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.sandbox_spawn as spawn

    def refuse(argv: Any, env: Any = None) -> Any:
        raise RuntimeError("no backend")

    monkeypatch.setattr(spawn, "sandboxed_spawn_argv", refuse)
    _declare(server, "ok")
    assert "has no sandbox to start in" in _call()


def test_a_failed_start_removes_the_sandbox_profile(
    server: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.sandbox_rlimit as rlimit
    import kiro_crew.sandbox_spawn as spawn

    profile = tmp_path / "profile"
    profile.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        spawn, "sandboxed_spawn_argv", lambda argv, env=None: (argv, env, str(profile))
    )

    def fail(*args: Any, **kw: Any) -> Any:
        raise OSError("cannot start")

    monkeypatch.setattr(rlimit, "popen_limited", fail)
    _declare(server, "ok")
    assert "did not start" in _call()
    assert not profile.exists()


def test_a_finished_call_removes_the_sandbox_profile(
    server: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.sandbox_spawn as spawn

    profile = tmp_path / "profile"
    profile.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        spawn, "sandboxed_spawn_argv", lambda argv, env=None: (argv, env, str(profile))
    )
    _declare(server, "ok")
    assert _call().startswith("monitor_watch")
    assert not profile.exists()


def _updates(buf: io.StringIO) -> list[dict[str, Any]]:
    frames = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
    return [f["params"]["update"] for f in frames if f.get("method") == "session/update"]


def test_a_prompt_line_emits_the_call_and_its_result(
    server: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = io.StringIO()
    monkeypatch.setattr(fake.sys, "stdout", buf)
    _declare(server, "ok")
    spec = json.dumps({"server": "srv", "tool": "monitor_watch", "arguments": {"a": 1}})
    fake._emit_mcp_call("s1", spec)
    call, done = _updates(buf)
    assert call["sessionUpdate"] == "tool_call"
    assert call["_meta"] == {"kiro": {"mcpServerName": "srv", "toolName": "monitor_watch"}}
    assert call["rawInput"] == {"a": 1}
    assert done["status"] == "completed"
    assert done["content"][0]["content"]["text"] == 'monitor_watch {"a": 1}'


@pytest.mark.parametrize("spec", ["not json", json.dumps({"tool": "t"})])
def test_a_malformed_line_emits_nothing(monkeypatch: pytest.MonkeyPatch, spec: str) -> None:
    buf = io.StringIO()
    monkeypatch.setattr(fake.sys, "stdout", buf)
    fake._emit_mcp_call("s1", spec)
    assert _updates(buf) == []


def test_the_prompt_trigger_reaches_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(fake, "_emit_mcp_call", lambda sid, spec: called.append(spec))
    monkeypatch.setattr(fake.sys, "stdout", io.StringIO())
    monkeypatch.setattr(fake, "_SESSIONS", {"s1": ([], "")})
    spec = '{"server": "srv", "tool": "t", "arguments": {}}'
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "session/prompt",
            "params": {
                "sessionId": "s1",
                "prompt": [{"type": "text", "text": f"[[MCP_CALL:{spec}]]\nwatch it"}],
            },
        }
    )
    assert called == [spec]
