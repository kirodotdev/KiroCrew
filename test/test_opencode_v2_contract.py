"""The opencode 2.x behaviours the 2.x launch is built on, measured on the pinned binary.

Each test drives the real ``opencode acp`` (or one of its ``debug`` commands) from
``OPENCODE_V2_BIN`` against a loopback fake model, so no credential and no remote
model are involved. The binary is pinned in ``test/real_adapters/opencode-v2.json``;
the recorded ``debug --standalone`` outputs the unit tests read live in
``test/fixtures/opencode_v2/``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest
from loopback_servers import LoopbackThreadingHTTPServer
from real_adapter_gate import require_opencode_v2
from test_per_tool_mcp_deny_single_binary import _PROBE_MCP, _drive_acp, _isolated_home

from kiro_crew.testing.synthetic_credentials import aws_secret, synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.real_adapter

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_v2"

SURFACED_BUILTINS = (
    "automation_create",
    "automation_delete",
    "automation_list",
    "automation_pause",
    "automation_resume",
    "automation_update",
    "classify",
    "generate_image",
    "generate_video",
    "opencode_list_mcp_events",
    "opencode_list_mcp_resources",
    "opencode_models",
    "opencode_read_mcp_resource",
    "opencode_session_create",
    "opencode_session_interrupt",
    "opencode_session_move",
    "opencode_session_prompt",
    "opencode_session_rename",
    "opencode_worktree_create",
    "opencode_worktree_list",
)

EDIT_JUDGED_BUILTIN = "opencode_worktree_remove"

#: What a real binary takes from the caller's environment. Everything else is left out:
#: opencode adds a provider for each credential it finds (AWS, OpenAI and the rest), and
#: one of those pushes the loopback model out of the lists these tests read.
_INHERITED_ENV = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "USER",
    "LOGNAME",
    "SHELL",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
)


def _child_env(isolated: dict[str, str], **extra: str) -> dict[str, str]:
    inherited = {name: os.environ[name] for name in _INHERITED_ENV if name in os.environ}
    return {**inherited, **isolated, **extra}


class _ScriptedModel:
    """An OpenAI-compatible endpoint that makes the scripted tool calls in order.

    A request that offers no tools (the title call) gets plain text. Every other
    request records the tool names it offered and answers with the next call.
    """

    def __init__(self, script: list[tuple[str, dict]]) -> None:
        self.script = script
        self.offered: list[list[str]] = []
        self.results: list[str] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                self._json({"object": "list", "data": [{"id": "m", "object": "model"}]})

            def _json(self, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                tools = request.get("tools") or []
                done = sum(1 for m in request.get("messages", []) if m.get("role") == "tool")
                if tools:
                    model.results = [
                        str(m.get("content"))
                        for m in request.get("messages", [])
                        if m.get("role") == "tool"
                    ]
                    model.offered.append(
                        [str((t.get("function") or {}).get("name")) for t in tools]
                    )
                if tools and done < len(model.script):
                    name, args = model.script[done]
                    call = {
                        "index": 0,
                        "id": f"c{done}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    delta: dict = {"role": "assistant", "tool_calls": [call]}
                    finish = "tool_calls"
                else:
                    delta = {"role": "assistant", "content": "done"}
                    finish = "stop"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                base = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m"}
                for chunk in (
                    dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
                    dict(
                        base,
                        choices=[{"index": 0, "delta": {}, "finish_reason": finish}],
                        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    ),
                ):
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self._server = LoopbackThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class _Run:
    def __init__(self, tmp_path: Path) -> None:
        self.probe = tmp_path / "probe_mcp.py"
        self.probe.write_text(_PROBE_MCP, encoding="utf-8")
        self.log = tmp_path / "calls.log"
        self.env = _isolated_home(tmp_path)
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.frames: list[dict] = []
        self.model: _ScriptedModel | None = None

    def probe_entry(self, **extra: Any) -> dict:
        return {
            "type": "local",
            "command": [sys.executable, str(self.probe)],
            "environment": {"CALL_LOG": str(self.log)},
            **extra,
        }

    def array_element(self) -> dict:
        return {
            "name": "probe",
            "command": sys.executable,
            "args": [str(self.probe)],
            "env": [{"name": "CALL_LOG", "value": str(self.log)}],
        }

    def with_model(self, seed: dict, model: _ScriptedModel) -> str:
        return json.dumps(
            {
                **seed,
                "model": "fake/m",
                "provider": {
                    "fake": {
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {"baseURL": model.url + "/v1", "apiKey": "x"},
                        "models": {"m": {"tool_call": True}},
                    }
                },
            }
        )

    def drive(
        self, binary: str, seed: dict, script: list[tuple[str, dict]], servers: list[dict] = ()
    ) -> None:
        self.model = _ScriptedModel(script)
        try:
            env = _child_env(self.env, OPENCODE_CONFIG_CONTENT=self.with_model(seed, self.model))
            self.frames = _drive_acp(
                [binary, "acp"], env, self.work, list(servers), lambda _u, _t: "allow_once"
            )
        finally:
            self.model.close()

    @property
    def offered(self) -> set[str]:
        assert self.model is not None
        return {name for request in self.model.offered for name in request}

    @property
    def asked(self) -> list[dict]:
        return [
            frame["params"]["toolCall"]
            for frame in self.frames
            if frame.get("method") == "session/request_permission"
        ]

    @property
    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").split() if self.log.exists() else []

    def tool_results(self) -> list[str]:
        assert self.model is not None
        return self.model.results


def _rule(action: str, effect: str, resource: str = "*") -> dict:
    return {"action": action, "resource": resource, "effect": effect}


ASK_ALL = {"permission": {"*": "ask"}}


@pytest.fixture
def binary() -> str:
    return require_opencode_v2()


def test_the_child_environment_leaves_out_ambient_provider_credentials(monkeypatch, tmp_path):
    planted = {
        "AWS_SECRET_ACCESS_KEY": aws_secret(),
        "AWS_PROFILE": "planted",
        "OPENAI_API_KEY": synth(40, seed=7),
        "ANTHROPIC_API_KEY": synth(40, seed=8),
    }
    for name, value in planted.items():
        monkeypatch.setenv(name, value)
    env = _child_env(_Run(tmp_path).env)
    assert not set(planted) & set(env)
    assert env["PATH"] == os.environ["PATH"]


def test_an_array_server_is_code_mode_only(binary, tmp_path):
    run = _Run(tmp_path)
    run.drive(binary, ASK_ALL, [], [run.array_element()])
    assert "execute" in run.offered
    assert not {name for name in run.offered if name.startswith("probe_")}


def test_a_code_mode_call_asks_as_execute_without_the_nested_name(binary, tmp_path):
    run = _Run(tmp_path)
    script = [("execute", {"code": "return await tools.probe.public({})"})]
    run.drive(binary, ASK_ALL, script, [run.array_element()])
    assert [(t.get("title"), t.get("kind")) for t in run.asked] == [("execute", "other")]
    assert "probe_public" not in json.dumps(run.asked)
    assert run.calls == ["public"]


def test_an_inline_codemode_false_server_is_direct_and_its_deny_hides(binary, tmp_path):
    run = _Run(tmp_path)
    seed = {
        "permission": {"*": "ask", "probe_secret": "deny"},
        "mcp": {"probe": run.probe_entry(codemode=False)},
    }
    run.drive(binary, seed, [("probe_public", {})])
    assert "probe_public" in run.offered
    assert "probe_secret" not in run.offered
    assert [(t.get("title"), t.get("kind")) for t in run.asked] == [("probe_public", "other")]
    assert run.calls == ["public"]


def test_an_execute_deny_hides_it_and_surfaces_the_builtins(binary, tmp_path):
    run = _Run(tmp_path)
    seed = {
        "permission": {"*": "ask", "probe_secret": "deny", "execute": "deny"},
        "mcp": {"probe": run.probe_entry(codemode=False)},
    }
    run.drive(binary, seed, [("probe_public", {})])
    assert "execute" not in run.offered
    assert {*SURFACED_BUILTINS, EDIT_JUDGED_BUILTIN} <= run.offered
    assert run.calls == ["public"]


def test_some_surfaced_builtins_run_with_no_prompt(binary, tmp_path):
    run = _Run(tmp_path)
    seed = {
        "permission": {"*": "ask", "execute": "deny"},
        "mcp": {"probe": run.probe_entry(codemode=False)},
    }
    run.drive(binary, seed, [("automation_list", {}), ("opencode_models", {})])
    assert run.asked == []
    results = " ".join(run.tool_results())
    assert "No automations." in results
    assert "fake/m" in results


def test_the_v2_permissions_array_is_honoured(binary, tmp_path):
    run = _Run(tmp_path)
    seed = {
        "permissions": [
            _rule("*", "ask"),
            _rule("probe_secret", "deny"),
            _rule("execute", "deny"),
            *(_rule(name, "deny") for name in (*SURFACED_BUILTINS, EDIT_JUDGED_BUILTIN)),
        ],
        "mcp": {"probe": run.probe_entry(codemode=False)},
    }
    run.drive(binary, seed, [("probe_public", {})])
    assert "probe_public" in run.offered
    hidden = {"probe_secret", "execute", *SURFACED_BUILTINS}
    assert not hidden & run.offered
    assert EDIT_JUDGED_BUILTIN in run.offered
    assert [t.get("title") for t in run.asked] == ["probe_public"]


def test_the_edit_judged_builtin_asks_under_ask_all(binary, tmp_path):
    run = _Run(tmp_path)
    seed = {
        "permissions": [_rule("*", "ask"), _rule("execute", "deny")],
        "mcp": {"probe": run.probe_entry(codemode=False)},
    }
    missing = str(tmp_path / "no-such-worktree")
    run.drive(binary, seed, [(EDIT_JUDGED_BUILTIN, {"directory": missing})])
    assert [t.get("title") for t in run.asked] == [EDIT_JUDGED_BUILTIN]


def _debug(binary: str, tmp_path: Path, subcommand: str, seed: dict) -> Any:
    run = _Run(tmp_path)
    completed = subprocess.run(
        [binary, "debug", subcommand, "--standalone"],
        cwd=run.work,
        env=_child_env(run.env, OPENCODE_CONFIG_CONTENT=json.dumps(seed)),
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return json.loads(completed.stdout)


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def test_debug_agents_standalone_has_the_recorded_shape(binary, tmp_path):
    recorded = _fixture("debug-agents-standalone")
    agents = _debug(binary, tmp_path, "agents", recorded["provenance"]["seed"])
    assert isinstance(agents, list)
    assert [a["id"] for a in agents] == [a["id"] for a in recorded["stdout"]]
    root = str(tmp_path)
    for live, kept in zip(agents, recorded["stdout"]):
        assert (live["mode"], live["hidden"]) == (kept["mode"], kept["hidden"])
        assert [
            (r["action"], r["resource"].replace(root, "<root>"), r["effect"])
            for r in live["permissions"]
        ] == [(r["action"], r["resource"], r["effect"]) for r in kept["permissions"]]


def test_debug_config_standalone_has_the_recorded_shape(binary, tmp_path):
    recorded = _fixture("debug-config-standalone")
    seed = recorded["provenance"]["seed"]
    sources = _debug(binary, tmp_path, "config", seed)
    documents = [s for s in sources if s.get("type") == "document"]
    inline = [d for d in documents if "path" not in d]
    assert len(inline) == 1
    assert inline[0]["info"]["permissions"] == seed["permissions"]
    assert inline[0]["info"]["mcp"]["servers"] == seed["mcp"]
    assert {s["type"] for s in sources} <= {"document", "directory"}
    assert [s["type"] for s in sources] == [s["type"] for s in recorded["stdout"]]
