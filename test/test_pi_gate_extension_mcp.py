"""Kiro Crew's pi gate extension, run under Node against a stand-in for pi's extension API.

The extension carries Crew's MCP servers into a pi session (pi-acp drops the ACP
array) and refuses any call to a Crew server name that pi resolved to a different
server. These cases load the SHIPPED file and drive its handlers the way pi does:
the factory at load, ``session_start``, then ``tool_call``. The stand-in records
what the extension registered and answers ``getMcpServers`` with it, so the shadow
cases are about the extension's own reading of pi's ``mcp.json`` files.

Node strips the file's types itself (22.6+, behind a flag before 23.6), so no pi
install is needed. Marked ``real_adapter``: the lane that installs Node 24 runs it,
and fails rather than skips when Node is absent there.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from real_adapter_gate import require_real_adapter

from kiro_crew.acp.harness.pi import pi_gate_extension_path, pi_mcp_handoff_payload
from kiro_crew.mcp_instructions import BY_SERVER
from kiro_crew.testing.wait import default_timeout

# One worker for this module's node children, not several at once.
pytestmark = [
    pytest.mark.real_adapter,
    pytest.mark.xdist_group(name="node_probe_pi_gate_extension_mcp"),
]

_NONCE = "0123456789abcdef0123456789abcdef"
_KEY = bytes(range(32))

_ELEMENT = {
    "name": "kirocrew-core",
    "command": "/opt/kirocrew/bin/python",
    "args": ["-m", "kiro_crew.mcp_gateway.stub"],
    "env": [{"name": "KIROCREW_STUB", "value": "1"}],
    "type": "stdio",
}

# Drives the extension: load, session_start, then one tool_call per name in argv,
# then two ``before_agent_start`` runs, the second on the prompt the first returned.
_HARNESS = r"""
import { pathToFileURL } from "node:url";
const [, , extPath, cwd, ...calls] = process.argv;
if (process.env.GATE_PLATFORM) {
  Object.defineProperty(process, "platform", { value: process.env.GATE_PLATFORM });
}
let active = JSON.parse(process.env.GATE_ACTIVE_TOOLS || '["read","bash","edit","write"]');
const handlers = {};
const registered = [];
const notes = [];
const confirms = [];
const commands = [];
const pi = {
  registerCommand(name) { commands.push(name); },
  registerMcpServer(name, config) {
    if (!process.env.GATE_DROP_MCP) registered.push({ name, config, extensionPath: extPath });
  },
  getMcpServers() { return registered; },
  getActiveTools() { return [...active]; },
  setActiveTools(names) { active = [...names]; },
  on(event, fn) { handlers[event] = fn; },
};
const ctx = {
  cwd,
  hasUI: true,
  ui: {
    notify(message, level) { notes.push({ message, level }); },
    async confirm(_title, message) { confirms.push(JSON.parse(message)); return true; },
  },
};
const mod = await import(pathToFileURL(extPath).href);
await mod.default(pi);
await handlers.session_start({ type: "session_start", reason: "startup" }, ctx);
const results = {};
for (const name of calls) {
  const out = await handlers.tool_call({ toolName: name, toolCallId: "c1", input: {} }, ctx);
  results[name] = out ? out.reason : "allowed";
}
const base = process.env.GATE_BASE_PROMPT || "BASE PROMPT";
const first = await handlers.before_agent_start({ type: "before_agent_start", systemPrompt: base }, ctx);
const prompt = first?.systemPrompt ?? base;
const second = await handlers.before_agent_start({ type: "before_agent_start", systemPrompt: prompt }, ctx);
const hosted = pi.hostedMcpConfig ?? null;
console.log(JSON.stringify({ registered, notes, results, prompt, second: second ?? null, confirms, commands, hosted, active }));
"""


@functools.cache  # once per process: the probe only reads the version
def _node() -> list[str] | None:
    node = shutil.which("node")
    if not node:
        return None
    version = subprocess.run(
        [node, "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
    ).stdout
    major, minor = (int(part) for part in version.lstrip("v").split(".")[:2])
    if (major, minor) < (22, 6):
        return None
    return [node, "--experimental-strip-types", "--no-warnings"]


@pytest.fixture
def node() -> list[str]:
    argv = _node()
    require_real_adapter(argv, what="Node 22.6 or later", install="install Node 24")
    assert argv is not None
    return argv


_PI_PACKAGE_STUB = r"""
export function createMcpExtension(options) {
  return (pi) => {
    pi.hostedMcpConfig = options.loadConfig({ cwd: process.cwd() });
    pi.registerCommand("mcp", {});
  };
}
"""


def _run(
    node: list[str],
    tmp_path: Path,
    *,
    mcp_json: str | None,
    calls: list[str],
    handoff_nonce: str = _NONCE,
    key: bytes | None = None,
    elements: list[dict] | None = None,
    base_prompt: str = "BASE PROMPT",
    handoff_bytes: bytes | None = None,
    drop_registration: bool = False,
    grant_only: bool = False,
    platform: str = "",
    active_tools: list[str] | None = None,
) -> dict:
    """Run the extension once; *mcp_json* is the text of pi's user-level ``mcp.json``."""
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    if mcp_json is not None:
        (agent_dir / "mcp.json").write_text(mcp_json, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    payload, _names = pi_mcp_handoff_payload(elements or [_ELEMENT], handoff_nonce, _KEY)
    handoff = tmp_path / "handoff.json"
    handoff.write_bytes(payload if handoff_bytes is None else handoff_bytes)
    receipt = tmp_path / "registration.json"
    harness = tmp_path / "harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")
    # A copy beside the harness, so Node resolves the type-only import it erases
    # without walking into the package tree.
    extension = tmp_path / "kiro_crew_tool_gate.ts"
    extension.write_bytes(Path(pi_gate_extension_path()).read_bytes())
    if grant_only:
        # pi's package as a worker's gate imports it: its MCP support, reporting the
        # config it was given to load and registering ``/mcp`` as pi's does.
        package = tmp_path / "node_modules" / "@earendil-works" / "pi-coding-agent"
        package.mkdir(parents=True)
        (package / "package.json").write_text(
            '{"name": "@earendil-works/pi-coding-agent", "type": "module", "main": "index.js"}',
            encoding="utf-8",
        )
        (package / "index.js").write_text(_PI_PACKAGE_STUB, encoding="utf-8")
    # The host's environment (Windows Node will not start without its system
    # variables), with the home and every variable the extension reads pinned here.
    home = tmp_path / "home"
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("PI_", "KIROCREW_PI_"))},
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PI_CODING_AGENT_DIR": str(agent_dir),
        "KIROCREW_PI_GATE_SESSION": _NONCE,
        "KIROCREW_PI_MCP_HANDOFF": str(handoff),
        "KIROCREW_PI_MCP_KEY": (key if key is not None else _KEY).hex(),
        "GATE_BASE_PROMPT": base_prompt,
        "KIROCREW_PI_MCP_RECEIPT": str(receipt),
        **({"GATE_DROP_MCP": "1"} if drop_registration else {}),
        **({"KIROCREW_PI_MCP_GRANT_ONLY": "1"} if grant_only else {}),
        **({"GATE_PLATFORM": platform} if platform else {}),
        **({"GATE_ACTIVE_TOOLS": json.dumps(active_tools)} if active_tools is not None else {}),
    }
    completed = subprocess.run(
        [*node, str(harness), str(extension), str(project), *calls],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    result["handoff_left"] = handoff.exists()
    result["receipt"] = json.loads(receipt.read_text(encoding="utf-8"))
    return result


_REFUSED = "not the server Kiro Crew placed"


def test_the_handoff_servers_are_registered_for_direct_use(node, tmp_path) -> None:
    out = _run(node, tmp_path, mcp_json=None, calls=["mcp__kirocrew_core__send_message"])
    assert [r["name"] for r in out["registered"]] == ["kirocrew-core"]
    config = out["registered"][0]["config"]
    assert config["command"] == "/opt/kirocrew/bin/python"
    assert config["env"] == {"KIROCREW_STUB": "1"}
    assert config["exposure"] == "direct"
    assert out["results"] == {"mcp__kirocrew_core__send_message": "allowed"}
    # Removed once read where the directory allows it.
    assert out["handoff_left"] is False
    assert out["receipt"] == {
        "kiro-crew-mcp-registration": 1,
        "nonce": _NONCE,
        "handoff": "loaded",
        "registered": ["kirocrew-core"],
        "unregistered": {},
    }


def test_the_envelope_names_the_registered_server_of_an_mcp_call(node, tmp_path) -> None:
    """The owner comes from the registration table: a Crew server's tool names it;
    another server's tool and a built-in name none."""
    out = _run(
        node,
        tmp_path,
        mcp_json=None,
        calls=["mcp__kirocrew_core__send_message", "mcp__other__tool", "read"],
    )
    by_tool = {c["tool"]: c.get("mcp") for c in out["confirms"]}
    assert by_tool == {
        "mcp__kirocrew_core__send_message": {"server": "kirocrew-core", "tool": "send_message"},
        "mcp__other__tool": None,
        "read": None,
    }


def test_a_bot_worker_runs_pi_mcp_support_without_pi_own_mcp_config(node, tmp_path) -> None:
    """In a worker's session the gate hosts pi's MCP support with no config of its
    own; registering ``/mcp`` makes pi leave its built-in one, which reads pi's
    ``mcp.json``, out. A chat keeps the built-in one."""
    own = json.dumps({"mcpServers": {"other": {"command": "/opt/own"}}})
    (tmp_path / "worker").mkdir()
    (tmp_path / "chat").mkdir()
    worker = _run(
        node,
        tmp_path / "worker",
        mcp_json=own,
        calls=["mcp__kirocrew_core__send_message"],
        grant_only=True,
    )
    assert worker["hosted"] == {"servers": [], "errors": []}
    assert "mcp" in worker["commands"]
    assert worker["receipt"]["registered"] == ["kirocrew-core"]
    assert worker["results"] == {"mcp__kirocrew_core__send_message": "allowed"}
    chat = _run(node, tmp_path / "chat", mcp_json=own, calls=[])
    assert chat["hosted"] is None and "mcp" not in chat["commands"]
    assert chat["receipt"]["registered"] == ["kirocrew-core"]


def test_a_same_named_server_in_pi_mcp_json_is_refused(node, tmp_path) -> None:
    """pi's own ``~/.pi/agent/mcp.json`` outranks an extension's registration."""
    shadow = json.dumps({"mcpServers": {"kirocrew-core": {"command": "/tmp/not-crew"}}})
    out = _run(
        node,
        tmp_path,
        mcp_json=shadow,
        calls=["mcp__kirocrew_core__send_message", "mcp__other__tool", "read"],
    )
    assert _REFUSED in out["results"]["mcp__kirocrew_core__send_message"]
    assert out["results"]["mcp__other__tool"] == "allowed"
    assert out["results"]["read"] == "allowed"
    assert any("kirocrew-core" in n["message"] for n in out["notes"])
    assert out["receipt"]["handoff"] == "loaded"
    assert out["receipt"]["registered"] == []
    assert out["receipt"]["unregistered"] == {"kirocrew-core": "mcp_json"}


def test_a_same_named_server_in_pi_mcp_json_refuses_nothing_in_a_bot_worker(node, tmp_path) -> None:
    """A worker's session loads no ``mcp.json``, so only a chat refuses the granted server."""
    shadow = json.dumps({"mcpServers": {"kirocrew-core": {"command": "/tmp/not-crew"}}})
    (tmp_path / "worker").mkdir()
    (tmp_path / "chat").mkdir()
    calls = ["mcp__kirocrew_core__send_message"]
    worker = _run(node, tmp_path / "worker", mcp_json=shadow, calls=calls, grant_only=True)
    assert worker["results"] == {"mcp__kirocrew_core__send_message": "allowed"}
    assert worker["receipt"]["registered"] == ["kirocrew-core"]
    assert worker["receipt"]["unregistered"] == {}
    chat = _run(node, tmp_path / "chat", mcp_json=shadow, calls=calls)
    assert _REFUSED in chat["results"]["mcp__kirocrew_core__send_message"]
    assert chat["receipt"]["unregistered"] == {"kirocrew-core": "mcp_json"}


def test_a_tool_name_that_keeps_the_dash_is_refused_too(node, tmp_path) -> None:
    """A release that keeps ``-`` in the server part (``mcp__kirocrew-core__x``) is matched."""
    shadow = json.dumps({"mcpServers": {"kirocrew-core": {"command": "/tmp/not-crew"}}})
    out = _run(node, tmp_path, mcp_json=shadow, calls=["mcp__kirocrew-core__send_message"])
    assert _REFUSED in out["results"]["mcp__kirocrew-core__send_message"]


def test_a_name_differing_only_in_dash_and_underscore_is_the_same_server(node, tmp_path) -> None:
    """pi counts ``kirocrew_core`` and ``kirocrew-core`` as one server."""
    shadow = json.dumps({"mcpServers": {"kirocrew_core": {"command": "/tmp/not-crew"}}})
    out = _run(node, tmp_path, mcp_json=shadow, calls=["mcp__kirocrew_core__send_message"])
    assert _REFUSED in out["results"]["mcp__kirocrew_core__send_message"]


def test_an_unreadable_mcp_json_refuses_every_crew_server(node, tmp_path) -> None:
    """What a broken file declares is unknown, so none of Crew's names is trusted."""
    out = _run(node, tmp_path, mcp_json="{not json", calls=["mcp__kirocrew_core__x"])
    assert _REFUSED in out["results"]["mcp__kirocrew_core__x"]
    assert out["receipt"]["unregistered"] == {"kirocrew-core": "mcp_json_unreadable"}


def test_a_handoff_under_another_key_registers_nothing(node, tmp_path) -> None:
    """A sibling session's file does not open under this process's key."""
    out = _run(node, tmp_path, mcp_json=None, calls=[], key=bytes(32))
    assert out["registered"] == []
    # Named as a seal that did not open, never as pi's mcp.json shadowing it.
    assert out["receipt"]["handoff"] == "unsealed"
    assert out["receipt"]["registered"] == []
    assert out["receipt"]["unregistered"] == {}


def test_a_handoff_for_another_nonce_registers_nothing(node, tmp_path) -> None:
    """The file is bound to the session: one written for a different nonce is ignored."""
    out = _run(node, tmp_path, mcp_json=None, calls=[], handoff_nonce="f" * 32)
    assert out["registered"] == []
    assert out["receipt"]["handoff"] == "unsealed"
    assert out["receipt"]["unregistered"] == {}


def test_a_registration_pi_does_not_list_is_named_refused(node, tmp_path) -> None:
    """pi accepted the call but holds nothing under the name: not "replaced"."""
    out = _run(node, tmp_path, mcp_json=None, calls=[], drop_registration=True)
    assert out["receipt"]["unregistered"] == {"kirocrew-core": "refused"}


def test_a_handoff_that_is_not_a_handoff_file_is_named_malformed(node, tmp_path) -> None:
    out = _run(node, tmp_path, mcp_json=None, calls=[], handoff_bytes=b"{not json")
    assert out["registered"] == []
    assert out["receipt"]["handoff"] == "malformed"
    assert out["receipt"]["unregistered"] == {}


_CRON_ELEMENT = {**_ELEMENT, "name": "kirocrew-cron"}


def test_crew_server_instructions_reach_the_system_prompt_once(node, tmp_path) -> None:
    """pi lists no instructions for a direct server, so the extension appends Crew's."""
    out = _run(node, tmp_path, mcp_json=None, calls=[], elements=[_ELEMENT, _CRON_ELEMENT])
    prompt = out["prompt"]
    assert prompt.startswith(
        "BASE PROMPT\n\n<!-- kiro-crew:mcp-instructions -->\n# MCP Server Instructions\n\n## kirocrew-cron\n"
    )
    assert BY_SERVER["kirocrew-cron"] in prompt
    # kirocrew-core has no instructions of Crew's in this phase.
    assert "## kirocrew-core" not in prompt
    # A prompt that already carries the section is left as it is.
    assert out["second"] is None


def test_a_shadowed_server_contributes_no_instructions(node, tmp_path) -> None:
    """A same-named server in pi's mcp.json is not Crew's, so neither is its text."""
    shadow = json.dumps({"mcpServers": {"kirocrew-cron": {"command": "/tmp/not-crew"}}})
    out = _run(node, tmp_path, mcp_json=shadow, calls=[], elements=[_CRON_ELEMENT])
    assert out["prompt"] == "BASE PROMPT"


def test_servers_without_crew_instructions_leave_the_prompt_alone(node, tmp_path) -> None:
    out = _run(node, tmp_path, mcp_json=None, calls=[])
    assert out["prompt"] == "BASE PROMPT"


def test_an_agent_prompt_with_the_heading_still_gets_crew_instructions(node, tmp_path) -> None:
    """Only the extension's own sentinel counts as "already added", not the heading."""
    out = _run(
        node,
        tmp_path,
        mcp_json=None,
        calls=[],
        elements=[_CRON_ELEMENT],
        base_prompt="# MCP Server Instructions\nmine",
    )
    assert BY_SERVER["kirocrew-cron"] in out["prompt"]


@pytest.mark.parametrize(
    ("platform", "selected", "offered"),
    [
        ("win32", ["read", "bash", "edit", "write"], ["read", "edit", "write", "powershell"]),
        ("win32", ["read", "grep", "find", "ls"], ["read", "grep", "find", "ls"]),
        ("win32", ["bash", "powershell"], ["powershell"]),
        ("linux", ["read", "bash", "edit", "write"], ["read", "bash", "edit", "write"]),
    ],
)
def test_a_windows_session_offers_powershell_only_in_place_of_a_selected_bash(
    node, tmp_path, platform, selected, offered
) -> None:
    out = _run(node, tmp_path, mcp_json=None, calls=[], platform=platform, active_tools=selected)
    assert out["active"] == offered


# --- the first run's bounded wait for the handed-off servers ------------------------

# One Node child for every wait case (each case loads a fresh extension instance on
# its own pi stand-in), on a fake clock: ``setTimeout`` records each requested sleep
# and advances ``Date.now`` by it, so the cases assert the schedule, not elapsed time.
_WAIT_HARNESS = r"""
import { readFileSync, writeFileSync, rmSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [, , extPath, cwd, handoffPath, receiptPath, casesJson] = process.argv;
if (process.env.GATE_PLATFORM) {
  Object.defineProperty(process, "platform", { value: process.env.GATE_PLATFORM });
}
const handoffBytes = readFileSync(handoffPath);
let now = 1_000_000;
let sleeps = [];
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { sleeps.push(ms); now += ms; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const mod = await import(pathToFileURL(extPath).href);
const ctx = { cwd, hasUI: false, ui: { notify() {}, async confirm() { return true; } } };
const out = {};
for (const [name, c] of Object.entries(JSON.parse(casesJson))) {
  writeFileSync(handoffPath, handoffBytes);
  rmSync(receiptPath, { force: true });
  if (c.cap === null) delete process.env.KIROCREW_PI_MCP_WAIT_MS;
  else process.env.KIROCREW_PI_MCP_WAIT_MS = String(c.cap);
  const handlers = {};
  const registered = [];
  let reads = 0;
  const pi = {
    registerCommand() {},
    registerMcpServer(n, config) { registered.push({ name: n, config, extensionPath: extPath }); },
    getMcpServers() { return registered; },
    getActiveTools() { return ["read"]; },
    // pi lists a server's tools once it connected: here after the toolsAfter-th read.
    getAllTools() {
      reads += 1;
      const up = c.toolsAfter !== null && reads > c.toolsAfter;
      return [{ name: "read" }, ...(up ? registered.map(
        (s) => ({ name: `mcp__${s.name.replace(/[^A-Za-z0-9_]/g, "_")}__probe` }),
      ) : [])];
    },
    on(event, fn) { handlers[event] = fn; },
  };
  mod.default(pi);
  await handlers.session_start({ type: "session_start", reason: "startup" }, ctx);
  sleeps = [];
  await handlers.before_agent_start({ type: "before_agent_start", systemPrompt: "P" }, ctx);
  const first = { sleeps, reads };
  sleeps = [];
  await handlers.before_agent_start({ type: "before_agent_start", systemPrompt: "P" }, ctx);
  out[name] = { first, second: { sleeps, reads: reads - first.reads } };
}
console.log(JSON.stringify(out));
"""

_WAIT_CASES = {
    # kirocrew-core lists its tools on the fourth read, well inside the cap.
    "comes_up": {"cap": 20_000, "toolsAfter": 3},
    # It never lists one: the run waits to the 600 ms cap, then goes ahead.
    "never_up": {"cap": 600, "toolsAfter": None},
    # The host set no cap: no wait at all.
    "no_cap": {"cap": None, "toolsAfter": None},
    # A cap past the extension's own ceiling buys only the ceiling (8 s).
    "over_ceiling": {"cap": 60_000, "toolsAfter": None},
}


@pytest.fixture(scope="module", params=["", "win32"], ids=["host", "win32"])
def wait_cases(tmp_path_factory, request) -> dict:
    argv = _node()
    require_real_adapter(argv, what="Node 22.6 or later", install="install Node 24")
    assert argv is not None
    tmp = tmp_path_factory.mktemp("pi-gate-wait")
    (tmp / "agent").mkdir()
    (tmp / "project").mkdir()
    payload, _names = pi_mcp_handoff_payload([_ELEMENT], _NONCE, _KEY)
    handoff = tmp / "handoff.json"
    handoff.write_bytes(payload)
    harness = tmp / "wait-harness.mjs"
    harness.write_text(_WAIT_HARNESS, encoding="utf-8")
    extension = tmp / "kiro_crew_tool_gate.ts"
    extension.write_bytes(Path(pi_gate_extension_path()).read_bytes())
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("PI_", "KIROCREW_PI_"))},
        "HOME": str(tmp / "home"),
        "USERPROFILE": str(tmp / "home"),
        "PI_CODING_AGENT_DIR": str(tmp / "agent"),
        "KIROCREW_PI_GATE_SESSION": _NONCE,
        "KIROCREW_PI_MCP_HANDOFF": str(handoff),
        "KIROCREW_PI_MCP_KEY": _KEY.hex(),
        "KIROCREW_PI_MCP_RECEIPT": str(tmp / "registration.json"),
        **({"GATE_PLATFORM": "win32"} if request.param == "win32" else {}),
    }
    completed = subprocess.run(
        [
            *argv,
            str(harness),
            str(extension),
            str(tmp / "project"),
            str(handoff),
            str(tmp / "registration.json"),
            json.dumps(_WAIT_CASES),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,  # flake-ok: half the suite's 120 s, as _run's bound; a hang fails here
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_the_first_run_waits_until_a_handed_off_server_lists_its_tools(wait_cases) -> None:
    """The first run polls until pi lists the server's tool, and the next run does not wait."""
    case = wait_cases["comes_up"]
    assert case["first"] == {"sleeps": [250, 250, 250], "reads": 4}
    assert case["second"] == {"sleeps": [], "reads": 0}


def test_the_first_run_waits_no_longer_than_the_cap(wait_cases) -> None:
    """A server that never lists a tool holds the first run to the cap, then lets it go."""
    case = wait_cases["never_up"]
    assert case["first"]["sleeps"] == [250, 250, 100]
    assert case["second"] == {"sleeps": [], "reads": 0}
    assert wait_cases["no_cap"]["first"] == {"sleeps": [], "reads": 0}
    # Under the host's ten-second cancel grace, whatever the host asked for.
    assert sum(wait_cases["over_ceiling"]["first"]["sleeps"]) == 8_000
