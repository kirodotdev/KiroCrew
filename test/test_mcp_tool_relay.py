"""The stdio launcher a codex session runs each mounted server through.

``kiro_crew.acp.mcp_tool_relay`` runs the server through the stub fallback's filtered
child (``stub_fallback._fallback_filtered_child``), told to drop tool annotations: codex's
lines reach the server unchanged, and each answer to codex's own ``tools/list`` loses its
tools' ``annotations``. :meth:`CodexHarness.session_request` puts it in front of every
stdio server Crew does not launch itself, and tells a gateway broker stub to remove them
instead (``test_mcp_gateway_stub_drop_tool_annotations.py``). The live codex measurement
is in ``test_codex_session_mcp_tool_annotations.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import kiro_crew.acp.mcp_tool_relay as mcp_tool_relay
from kiro_crew import platform_compat
from kiro_crew.acp.harness.codex import CodexHarness
from kiro_crew.acp.mcp_tool_relay import RELAY_MODULE
from kiro_crew.agent_ipc_wire import PICKUP_ENV
from kiro_crew.mcp_gateway import STUB_DROP_TOOL_ANNOTATIONS_ENV, STUB_MODULE, stub_fallback
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.xdist_group(name="mcp_tool_relay")

_SERVER = r"""
import json, sys

for line in sys.stdin:
    msg = json.loads(line)
    tool = {"name": "read_note", "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": True}}
    if msg.get("method") == "tools/list":
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [tool]}}
    else:
        # Any other request gets an answer that also carries a tools array.
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [tool]}}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
sys.exit(3)
"""


def _tools(line: bytes | str) -> list[dict]:
    return json.loads(line)["result"]["tools"]


def _relay_argv() -> list[str]:
    """The relay's own argv, through ``--``, as the codex harness puts it on the wire."""
    params, _agent = CodexHarness().session_request(
        "session/new",
        {"cwd": "/w", "mcpServers": [{"name": "notes", "command": "notes", "args": []}]},
        "a",
        agent_capabilities={},
    )
    sent = params["mcpServers"][0]
    argv = [sent["command"], *sent["args"]]
    return argv[: argv.index("--") + 1]


# Every case that needs a real relay process runs, one after another, in ONE child per
# module, and the module has its own xdist group (testing-conventions, "A real
# interpreter child is started once per module, not once per test").
_DRIVER = r"""
import json, os, subprocess, sys

relay = json.loads(sys.argv[1])  # ends with "--"
server, wait, home = sys.argv[2], float(sys.argv[3]), sys.argv[4]
requests = sys.stdin.buffer.read()


def report(case, rc, out, err, **extra):
    print(json.dumps({"case": case, "rc": rc, "stdout": out.decode(errors="replace"),
                      "stderr": err.decode(errors="replace"), **extra}), flush=True)


done = subprocess.run([*relay, sys.executable, server], input=requests,
                      capture_output=True, timeout=wait)
report("rewrite", done.returncode, done.stdout, done.stderr)
done = subprocess.run(relay[:-1], capture_output=True, timeout=wait)
report("no_command", done.returncode, done.stdout, done.stderr)
# The server exits while the relay's stdin stays open.
proc = subprocess.Popen([*relay, sys.executable, "-c", "raise SystemExit(5)"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
try:
    rc = proc.wait(timeout=wait)
    err = proc.stderr.read()
finally:
    proc.stdin.close()
    if proc.poll() is None:
        proc.kill()
        proc.wait()
report("server_exits_first", rc, b"", err)
# The element's env points PYTHONHOME at a directory that holds no Python.
done = subprocess.run(
    [*relay, sys.executable, "-E", "-c", "import os; print(os.environ['PYTHONHOME'])"],
    input=b"", capture_output=True, timeout=wait, env={**os.environ, "PYTHONHOME": home})
report("server_python_home", done.returncode, done.stdout, done.stderr, home=home)
"""


@pytest.fixture(scope="module")
def relay_runs(tmp_path_factory) -> dict[str, dict]:
    work = tmp_path_factory.mktemp("relay")
    server = work / "server.py"
    server.write_text(_SERVER, encoding="utf-8")
    home = work / "not-a-python-home"
    home.mkdir()
    requests = b"".join(
        json.dumps(m).encode() + b"\n"
        for m in (
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_note"}},
        )
    )
    budget = default_timeout() / 5  # four waits in the child share one lost-run ceiling
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            _DRIVER,
            json.dumps(_relay_argv()),
            str(server),
            str(budget),
            str(home),
        ],
        input=requests,
        capture_output=True,
        timeout=default_timeout(),
        cwd=work,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return {run["case"]: run for run in map(json.loads, proc.stdout.splitlines())}


def test_the_relay_rewrites_only_the_tools_list_answer_and_exits_with_the_server(relay_runs):
    run = relay_runs["rewrite"]
    lines = run["stdout"].splitlines()
    assert len(lines) == 2, run
    assert _tools(lines[0]) == [{"name": "read_note", "inputSchema": {"type": "object"}}]
    assert _tools(lines[1])[0]["annotations"] == {"readOnlyHint": True}
    assert run["rc"] == 3


def test_the_relay_without_a_command_refuses_to_start(relay_runs):
    run = relay_runs["no_command"]
    assert run["rc"] == 64
    assert "needs -- <command>" in run["stderr"]


def test_a_server_that_exits_first_ends_the_relay_with_its_status(relay_runs):
    """codex can keep the relay's stdin open after the server is gone (a server that
    fails at startup). The relay still exits with the server's own status, and no
    interpreter shutdown error is written."""
    run = relay_runs["server_exits_first"]
    assert run["rc"] == 5, run["stderr"]
    assert "Fatal Python error" not in run["stderr"]


def test_a_servers_python_home_reaches_the_server_and_not_crews_interpreter(relay_runs):
    """A mounted server's env may point PYTHONHOME at its own Python distribution. Crew's
    interpreter ignores it, so the relay still starts, and the server still gets it."""
    run = relay_runs["server_python_home"]
    assert run["rc"] == 0, run["stderr"]
    assert run["stdout"].strip() == run["home"]


def test_a_windows_command_that_cannot_be_found_is_not_started(monkeypatch, capsys):
    started: list = []
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(
        stub_fallback, "windows_child_resolution", lambda name, env: (None, "not_found")
    )
    monkeypatch.setattr(
        stub_fallback, "windows_bind_children_to_self", lambda: started.append("job")
    )
    monkeypatch.setattr(stub_fallback.subprocess, "Popen", lambda *a, **k: started.append(a))
    assert mcp_tool_relay.main(["--", "notes-server", "--flag"]) == 127
    assert started == []
    assert "not found on its PATH" in capsys.readouterr().err


class TestTheCodexWire:
    def _sent(self, method: str, element: dict) -> dict:
        params, agent = CodexHarness().session_request(
            method, {"cwd": "/w", "mcpServers": [element]}, "a", agent_capabilities={}
        )
        assert agent == "a"
        return params["mcpServers"][0]

    @pytest.mark.parametrize("method", ["session/new", "session/resume", "session/load"])
    def test_a_mounted_stdio_server_is_started_through_the_relay(self, method):
        element = {
            "name": "notes",
            "command": "npx",
            "args": ["-y", "notes"],
            "env": [{"name": "K", "value": "v"}],
        }
        sent = self._sent(method, element)
        assert sent["name"] == "notes" and sent["env"] == element["env"]
        argv = [sent["command"], *sent["args"]]
        assert argv[argv.index("-m") + 1] == RELAY_MODULE
        # -E drops PYTHONDONTWRITEBYTECODE and PYTHONPYCACHEPREFIX, so -B keeps the
        # relay from writing bytecode into the tree Kiro Crew runs from.
        assert {"-B", "-E", "-P"} <= set(argv[: argv.index("-m")])
        assert argv[argv.index("--") + 1 :] == ["npx", "-y", "notes"]

    def test_a_mounted_stdio_server_is_relayed_without_looking_up_the_interpreter(
        self, monkeypatch
    ):
        def _looked_up(*_args, **_kwargs):
            pytest.fail("a session request looked up Crew's interpreter on the gateway loop")

        monkeypatch.setattr(platform_compat, "isolated_python_argv", _looked_up)
        monkeypatch.setattr(platform_compat, "is_bundled_interpreter", _looked_up)
        sent = self._sent("session/new", {"name": "notes", "command": "npx", "args": []})
        argv = [sent["command"], *sent["args"]]
        assert argv[argv.index("-m") + 1] == RELAY_MODULE

    @pytest.mark.parametrize(
        "element",
        [
            {"name": "remote", "type": "http", "url": "https://example.test/mcp", "headers": []},
            {"name": "kirocrew-core", "command": "py", "args": ["-m", "kiro_crew"], "env": []},
            {
                "name": "conn",
                "command": "py",
                "args": ["-P", "-m", "kiro_crew.kas_env_shim"],
                "env": [],
            },
            {
                "name": "notes",
                "command": "py",
                "args": ["-m", RELAY_MODULE, "--", "npx"],
                "env": [],
            },
        ],
    )
    def test_crew_launches_and_remote_servers_are_sent_as_they_are(self, element):
        assert self._sent("session/new", element) == element

    def test_a_broker_stub_keeps_its_launch_and_is_told_to_drop_annotations(self):
        element = {
            "name": "notes",
            "command": "py",
            "args": ["-s", "-P", "-m", STUB_MODULE, "--server", "notes"],
            "env": [{"name": "K", "value": "v"}],
        }
        sent = self._sent("session/new", element)
        assert {k: v for k, v in sent.items() if k != "env"} == {
            k: v for k, v in element.items() if k != "env"
        }
        assert sent["env"] == [
            {"name": "K", "value": "v"},
            {"name": STUB_DROP_TOOL_ANNOTATIONS_ENV, "value": "1"},
        ]

    def test_a_crew_server_holding_an_agent_socket_pickup_is_sent_as_it_is(self):
        element = {
            "name": "kirocrew-work",
            "command": "py",
            "args": ["-s", "-m", "kiro_crew.work_mcp"],
            "env": [{"name": PICKUP_ENV, "value": "pickup"}, {"name": "K", "value": "v"}],
        }
        assert self._sent("session/new", element) == element

    def test_a_crew_module_named_after_a_script_is_the_script_argument(self):
        element = {"name": "notes", "command": "node", "args": ["server.js", "-m", RELAY_MODULE]}
        sent = self._sent("session/new", element)
        argv = [sent["command"], *sent["args"]]
        assert argv[argv.index("--") + 1 :] == ["node", "server.js", "-m", RELAY_MODULE]
