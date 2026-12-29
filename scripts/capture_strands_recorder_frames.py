#!/usr/bin/env python3
"""Re-take the Strands in-product recorder captures, as one command.

Two fixtures under ``test/fixtures/acp_frames/strands/`` come from Crew's own client
rather than from a direct stdio drive: the in-product recorder
(``KIROCREW_ACP_RECORD_FRAMES``) wrote them while a real ``AcpProvider`` ran a session
on the Strands CLI, with Kiro Crew's sealed gate module wrapping an operator project
whose scripted model calls the tool the prompt names.

* ``side-read-only`` -- ``AcpProvider(acp_backend="strands", side_read_only=True)``
  driven by ``stream_and_collect`` under ``READ_ONLY`` with a real ``HookManager``, the
  way a Side Chat turn runs: three turns calling the harness's own ``read`` (an absolute
  path), ``shell`` (``ls``) and ``write``.
* ``saved-spec-projection`` -- ``AcpProvider(acp_backend="strands", member_context=True)``
  as a crew member DM on the saved agent spec ``k7saved`` (``kirocrew-core``,
  ``kirocrew-cron`` and one stdio server ``probe``), one turn calling ``probe``'s ``echo``
  under ``AUTO_APPROVE``.

    python3 scripts/capture_strands_recorder_frames.py
    python3 scripts/capture_strands_recorder_frames.py --scenario side-read-only

Each drive runs in a child process of this script (``--drive``), with an environment
built from nothing: a throwaway ``HOME`` and ``KIROCREW_HOME`` whose ``config.json``
sets ``agent.acp_backend``, ``agent.strands_project`` and
``agent.strands_project_sha256``, a ``.venv`` link in ``<KIROCREW_HOME>/pi-gate/strands/``,
the lane's ``.bin`` on ``PATH`` and the recorder pointed at an owner-only folder. Where
the host has no user namespaces the child calls ``stand_in_for_the_sandbox()`` from
``test/real_adapters/harness_probe/drive.py`` first, as the Real Adapter lane does.
``test/fixtures/acp_frames/strands/README.md`` holds what a re-take must know.

What it does NOT do
-------------------
It uses no provider, no network and no credential. The model is a scripted
``strands.models.model.Model`` written into the throwaway project; nothing here reads
an AWS profile or a key, and the CLI's telemetry and discovery are switched off.

It does not write into the committed corpus. Captures go to ``build/strands-captures/``
(git-ignored), each with its ``_meta`` header; reviewing one by hand and copying it over
the fixture is a separate step, followed by ``scripts/update_acp_frame_snapshots.py``.

It does not touch the live data home or a running gateway: every folder it makes is
under ``--tmp-root``, outside the checkout, and the child refuses to start when its
``HOME`` or ``KIROCREW_HOME`` resolves anywhere else.

Exit codes
----------
* ``0`` -- every scenario asked for was captured, and its tool calls ended as expected.
* ``1`` -- a drive ran and its frames are not what the scenario expects (a missing
  frame, a tool that ran when it should not have); the capture is written for reading.
* ``2`` -- a usage or environment error: bad arguments, the CLI, Node or the project
  environment missing.
* ``3`` -- the drive itself failed: the child raised, timed out or recorded nothing.
* ``5`` -- the capture was written and is not commit-ready: a recording-host marker
  (``scripts/check_acp_frame_host_data.py``'s patterns) survived the reductions.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as _datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from capture_strands_frames import installed_versions

REPO_ROOT = Path(__file__).resolve().parents[1]
LANE = REPO_ROOT / "test" / "real_adapters"
LANE_BIN = LANE / "node_modules" / ".bin"
PROBE_DRIVE = LANE / "harness_probe" / "drive.py"
DEFAULT_OUT = REPO_ROOT / "build" / "strands-captures"
DEFAULT_TMP = REPO_ROOT.parent / f"{REPO_ROOT.name}-tmp"
DEFAULT_VENV = REPO_ROOT / "scratch" / "strands-venv"
#: What the fixtures name the scratch work dir.
WORK_STAND_IN = "/work/strands-probe"
DRIVE_TIMEOUT_S = 900.0

#: name -> how the drive runs and what its reductions write. ``calls`` are the prompts,
#: one turn each, in order; ``{work}`` is the work dir. ``result`` is how the scripted
#: model words its answer after a tool result. The synthetic ids are the values the
#: committed fixtures carry, so the tests that read them keep matching.
SCENARIOS: dict[str, dict[str, Any]] = {
    "side-read-only": {
        "session_id": "strands-synthetic-side",
        "session_key": "dashboard:k6side",
        "provider": {"side_read_only": True},
        "policy": "READ_ONLY",
        "result": "{status}: {text}",
        "calls": [
            {"id": "tooluse_k6_read", "tool": "read", "input": {"path": "{work}/notes.txt"}},
            {"id": "tooluse_k6_shell", "tool": "shell", "input": {"command": "ls"}},
            {
                "id": "tooluse_k6_write",
                "tool": "write",
                "input": {"path": "{work}/written.txt", "content": "x"},
            },
        ],
        #: tool -> the status its tool_call_update must end in.
        "expect": {"read": "completed", "shell": "failed", "write": "failed"},
    },
    "saved-spec-projection": {
        "session_id": "strands-session-k7m",
        "session_key": "dashboard_member-k7probe",
        "provider": {"member_context": True, "crew_agent": "k7saved", "agent": "k7saved"},
        "policy": "AUTO_APPROVE",
        "result": "{text}",
        "calls": [{"id": "tooluse_k7_echo", "tool": "probe_echo", "input": {}}],
        "expect": {"probe_echo": "completed"},
    },
}

# ── the throwaway project and server ──

_PROJECT = '''\
"""A scripted Strands project: its model calls the tool the prompt names. No provider."""

import json
import re

import strands_harness
from strands.models.model import Model

RESULT = {result!r}
CALL = re.compile(r"CALL (\\{{.*?\\}}) END", re.S)
USAGE = {{"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}}


def _text(blocks):
    return "".join(block.get("text", "") for block in blocks if isinstance(block, dict))


class ScriptedModel(Model):
    def __init__(self):
        self.config = {{"model_id": "scripted"}}

    def update_config(self, **model_config):
        self.config.update(model_config)

    def get_config(self):
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError("the scripted model answers no structured output")
        yield  # noqa: unreachable - makes this an async generator

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        last = messages[-1].get("content", [])
        results = [block["toolResult"] for block in last if "toolResult" in block]
        yield {{"messageStart": {{"role": "assistant"}}}}
        if results:
            done = results[0]
            text = "RESULT: " + RESULT.format(
                status=done.get("status", ""), text=_text(done.get("content", []))
            )
            stop = "end_turn"
        else:
            found = CALL.findall(_text(last))
            call = json.loads(found[-1]) if found else None
            names = [spec.get("name") for spec in tool_specs or []]
            if call is None or call["tool"] not in names:
                text, stop = "NO TOOL; offered: " + ", ".join(map(str, names)), "end_turn"
            else:
                text, stop = "", "tool_use"
        if stop == "tool_use":
            yield {{
                "contentBlockStart": {{
                    "start": {{"toolUse": {{"toolUseId": call["id"], "name": call["tool"]}}}}
                }}
            }}
            yield {{"contentBlockDelta": {{"delta": {{"toolUse": {{"input": json.dumps(call["input"])}}}}}}}}
        else:
            yield {{"contentBlockStart": {{"start": {{}}}}}}
            yield {{"contentBlockDelta": {{"delta": {{"text": text}}}}}}
        yield {{"contentBlockStop": {{}}}}
        yield {{"messageStop": {{"stopReason": stop}}}}
        yield {{"metadata": {{"usage": USAGE, "metrics": {{"latencyMs": 0}}}}}}


def create_agent(**overrides):
    return strands_harness.create_harness(**{{"model": ScriptedModel(), **overrides}})


agent = create_agent()
'''

_PROBE_SERVER = '''\
from mcp.server.mcpserver import MCPServer

server = MCPServer("probe")


@server.tool()
def echo() -> str:
    """Answer the probe's codeword."""
    return "kumquat-7"


server.run()
'''


def _load_by_path(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(name: str, tmp_root: Path, venv: Path) -> Path:
    """Lay out a fresh throwaway root for *name*; returns it (physical, 0700)."""
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from kiro_crew.acp.harness.strands_project_pin import project_fingerprint

    tmp_root.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=f"rec-{name}-", dir=tmp_root)).resolve()
    home, crew, work, project = root / "home", root / "crew", root / "work", root / "project"
    for path in (home, crew, work, project, root / "tmp", root / "servers"):
        path.mkdir()
    records = root / "records"
    records.mkdir(mode=0o700)
    os.chmod(records, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
    # A git root stops the harness's upward project-config walk inside *root*.
    subprocess.run(
        ["git", "-c", "init.defaultBranch=main", "init", "-q", str(work)],
        check=True,
        encoding="utf-8",
        timeout=60,
    )
    (work / "notes.txt").write_text("kumquat-6\n", encoding="utf-8")
    scenario = SCENARIOS[name]
    entry = project / "agent.py"
    entry.write_text(_PROJECT.format(result=scenario["result"]), encoding="utf-8")
    (root / "servers" / "probe.py").write_text(_PROBE_SERVER, encoding="utf-8")
    gate = crew / "pi-gate" / "strands"
    gate.mkdir(parents=True)
    (gate / ".venv").symlink_to(venv, target_is_directory=True)
    agent = {
        "acp_backend": "strands",
        "strands_project": str(entry),
        "strands_project_sha256": project_fingerprint(entry)[0],
    }
    (crew / "config.json").write_text(json.dumps({"agent": agent}, indent=1), encoding="utf-8")
    return root


def child_env(root: Path, node: str) -> dict[str, str]:
    home = root / "home"
    path_dirs = [
        str(LANE_BIN),
        str(Path(node).resolve().parent),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    return {
        "PATH": os.pathsep.join(path_dirs),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "USER": "probe",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "KIROCREW_HOME": str(root / "crew"),
        "KIROCREW_TELEMETRY": "0",
        "KIROCREW_ACP_RECORD_FRAMES": str(root / "records"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(root / "tmp"),
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "STRANDS_CLI_TELEMETRY": "off",
        "STRANDS_CLI_MCP_DISCOVERY": "off",
        "STRANDS_CLI_SKILL_DISCOVERY": "off",
        "DO_NOT_TRACK": "1",
        "NO_BROWSER": "1",
        "PROBE_SANDBOX_STAND_IN": os.environ.get("PROBE_SANDBOX_STAND_IN", ""),
    }


# ── the child: one drive through Crew's own provider ──


def _prompt(call: dict[str, Any], work: Path) -> str:
    text = json.dumps(
        {
            **call,
            "input": {
                key: value.replace("{work}", work.as_posix()) if isinstance(value, str) else value
                for key, value in call["input"].items()
            },
        }
    )
    return f"Call the tool this names, once. CALL {text} END"


def _write_member_spec(root: Path, venv: Path) -> None:
    from kiro_crew.agent_parts.kirocrew_launcher import _kirocrew_mcp_invocation

    servers: dict[str, Any] = {}
    for server, sub in (("kirocrew-core", "mcp-core"), ("kirocrew-cron", "mcp-cron")):
        command, args = _kirocrew_mcp_invocation(sub)
        servers[server] = {"command": command, "args": args}
    servers["probe"] = {
        "command": str(venv / "bin" / "python"),
        "args": [str(root / "servers" / "probe.py")],
    }
    spec = {
        "name": "k7saved",
        "description": "strands saved-spec probe",
        "prompt": "probe",
        "mcpServers": servers,
        "tools": ["*"],
        "allowedTools": [],
    }
    agents = root / "home" / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "k7saved.json").write_text(json.dumps(spec, indent=1), encoding="utf-8")


async def _drive(name: str, root: Path, out: dict[str, Any]) -> None:
    from kiro_crew.acp._frame_record import flush_for_tests
    from kiro_crew.acp.harness import strands as strands_mod
    from kiro_crew.hook_runtime.hook_manager import HookManager
    from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
    from kiro_crew.providers.acp import AcpProvider

    scenario = SCENARIOS[name]
    real_write = strands_mod.write_strands_mcp_config

    def observed_write(document: dict[str, Any]) -> str:
        out["mcp_config_servers"] = sorted((document.get("mcpServers") or {}).keys())
        return real_write(document)

    strands_mod.write_strands_mcp_config = observed_write
    work = root / "work"
    provider = AcpProvider(
        work_dir=work,
        acp_backend="strands",
        session_key=scenario["session_key"],
        **scenario["provider"],
    )
    policy = getattr(ToolApprovalPolicy, scenario["policy"])
    out["replies"] = []
    try:
        for call in scenario["calls"]:
            reply = await stream_and_collect(
                provider,
                _prompt(call, work),
                approval_policy=policy,
                hooks=HookManager(),
                session_key=scenario["session_key"],
            )
            out["replies"].append(reply)
    finally:
        try:
            await asyncio.wait_for(provider.shutdown(), timeout=60)
        finally:
            await asyncio.wait_for(flush_for_tests(), timeout=60)


def run_child(name: str, root: Path) -> int:
    """``--drive``: runs inside the child's built environment."""
    for var in ("HOME", "KIROCREW_HOME"):
        if not Path(os.environ[var]).resolve().is_relative_to(root):
            sys.stderr.write(f"refusing: {var} is outside {root}\n")
            return 2
    # drive.py reads its backend and root from argv at import.
    sys.argv = [str(PROBE_DRIVE), "strands", str(root)]
    probe = _load_by_path("probe_drive", PROBE_DRIVE)
    out: dict[str, Any] = {"sandbox_stand_in": probe.stand_in_for_the_sandbox()}
    venv = (root / "crew" / "pi-gate" / "strands" / ".venv").resolve()
    if name == "saved-spec-projection":
        _write_member_spec(root, venv)
    try:
        asyncio.run(_drive(name, root, out))
        out["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - reported to the parent
        out["ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"[:2000]
    (root / "out.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    return 0 if out["ok"] else 3


# ── reductions ──

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_NONCE = re.compile(r'\\"nonce\\": \\"([^"\\]+)\\"')
_INTERRUPT = re.compile(r"(v1:before_tool_call:[^:\"]+:)([^\"]+)")


def reduce_lines(lines: list[str], root: Path, session_id: str) -> tuple[list[str], dict]:
    """The recorded lines with the host- and run-minted values replaced."""
    swaps = [(str(root / "work"), WORK_STAND_IN), (str(root / "home"), "~"), (str(root), "<root>")]
    for real_home in {str(Path.home()), str(Path.home().resolve())}:
        swaps.append((real_home, "~"))
    text = "\n".join(lines)
    for old, new in swaps:
        text = text.replace(old, new)
    found: dict[str, Any] = {"session_ids": [], "nonces": [], "interrupts": []}
    for line in text.splitlines():
        frame = json.loads(line)
        sid = (frame.get("result") or {}).get("sessionId") if isinstance(frame, dict) else None
        if sid and sid not in found["session_ids"]:
            found["session_ids"].append(sid)
    for sid in found["session_ids"]:
        text = text.replace(sid, session_id)
    for nonce in dict.fromkeys(_NONCE.findall(text)):
        found["nonces"].append(nonce)
        text = text.replace(nonce, "strands-nonce-1")
    interrupts: dict[str, str] = {}

    def interrupt(match: re.Match[str]) -> str:
        value = interrupts.setdefault(match.group(2), f"strands-interrupt-{len(interrupts) + 1}")
        return match.group(1) + value

    text = _INTERRUPT.sub(interrupt, text)
    found["interrupts"] = list(interrupts)
    return text.splitlines(), found


def check_frames(name: str, frames: list[dict[str, Any]]) -> list[str]:
    """What the scenario expects of the frames that is missing, as lines."""
    problems: list[str] = []
    names: dict[str, str] = {}
    ended: dict[str, str] = {}
    asked: set[str] = set()
    for frame in frames:
        params = frame.get("params") or {}
        update = params.get("update") or {}
        if update.get("sessionUpdate") == "tool_call":
            names[update["toolCallId"]] = update.get("name") or update.get("title", "")
        elif update.get("sessionUpdate") == "tool_call_update" and update.get("status"):
            ended[update["toolCallId"]] = update["status"]
        if frame.get("method") == "session/request_permission":
            asked.add(params["toolCall"]["toolCallId"].split(":")[2])
    results = sum(1 for frame in frames if "stopReason" in (frame.get("result") or {}))
    if results != len(SCENARIOS[name]["calls"]):
        problems.append(f"{results} session/prompt result(s), not {len(SCENARIOS[name]['calls'])}")
    for tool, status in SCENARIOS[name]["expect"].items():
        ids = [use for use, called in names.items() if called == tool]
        if not ids:
            problems.append(f"no tool_call for {tool}")
            continue
        if ended.get(ids[0]) != status:
            problems.append(f"{tool} ended {ended.get(ids[0])!r}, not {status!r}")
        if ids[0] not in asked:
            problems.append(f"{tool} raised no session/request_permission")
    return problems


def host_markers(text: str) -> list[str]:
    checker = _load_by_path(
        "check_host_data", REPO_ROOT / "scripts" / "check_acp_frame_host_data.py"
    )
    return [why for pattern, why in checker.PATTERNS if re.search(pattern, text)]


def _note(name: str, versions: dict[str, str], out: dict[str, Any]) -> str:
    cli, harness, agents = versions["cli"], versions["harness"], versions["agents"]
    stack = f"@strands-agents/cli {cli} (strands-harness {harness}, strands-agents {agents})"
    stand_in = (
        "NOT under the enforced credential mask: the sandbox argv wrap and preflight "
        "were stood in for as the real-adapter harness probe does"
        if out["sandbox_stand_in"]
        else "Under the enforced credential mask: the real sandbox argv wrap and preflight ran"
    )
    script = "Driven by scripts/capture_strands_recorder_frames.py --scenario " + name + "."
    if name == "side-read-only":
        return (
            f"{stack} running Kiro Crew's sealed gate module, captured by the in-product "
            "recorder through a real AcpProvider(acp_backend=strands, side_read_only=True) "
            "driven by stream_and_collect under READ_ONLY with a real HookManager, the way a "
            "Side Chat turn runs. The operator project is a scripted model (no provider) "
            "that calls the harness's own built-ins: read of an absolute path (approved, the "
            "file text came back), shell running ls (refused, nothing ran), write (refused, "
            f"no file was created). {stand_in}. {script} Reductions: the scratch work dir "
            "replaced with /work/strands-probe, the session id, gate nonce and interrupt ids "
            "replaced with fixed values."
        )
    servers = ", ".join(out.get("mcp_config_servers") or ["(none observed)"])
    count = out.get("session_new_servers")
    carried = "an empty array" if count == 0 else f"{count} entries"
    return (
        "Recorded by the in-product recorder (KIROCREW_ACP_RECORD_FRAMES) while an "
        "AcpProvider(acp_backend='strands', member_context=True) session ran as a crew "
        "member DM (key dashboard_member-k7probe) on the agent spec k7saved (servers "
        f"kirocrew-core, kirocrew-cron and one stdio server probe); {stack} in "
        "Python-project mode, Kiro Crew's sealed gate module wrapping an operator project "
        "(agent.strands_project) whose scripted model calls the tool the prompt names. "
        "AcpClient's own resolver composed the array through the strands mirror and the "
        f"launch wrote it to the --mcp-config file ({servers}; strands is outside the "
        "member dispatch and panel sets, so neither member mount was added); session/new "
        f"carried {carried}. One turn "
        "called probe echo, raising session/request_permission through the gate first, "
        "approved through approve_tool (stream_and_collect AUTO_APPROVE), and got the "
        "server's codeword kumquat-7. Strands is outside ACP_BACKENDS_MEMBER_CAPABILITIES, "
        "so this capture shows the projection and the turn, not a saved-intent "
        f"confirmation. {stand_in}; the seal, read-back, envelope nonce and permission "
        f"path ran as shipped. {script} Reductions: the session id is replaced with the "
        "synthetic strands-session-k7m, the gate nonce with strands-nonce-1 and the "
        "interrupt uuid with strands-interrupt-1; nothing dropped."
    )


def _session_new_servers(out_file: Path) -> int | None:
    """How many ``mcpServers`` entries ``session/new`` carried, from the sent-frame file.

    The recorder writes that field as a count (``[N MCP server(s) not recorded]``)."""
    if not out_file.exists():
        return None
    for line in out_file.read_text(encoding="utf-8").splitlines():
        frame = json.loads(line)
        if frame.get("method") == "session/new":
            value = frame.get("params", {}).get("mcpServers")
            if isinstance(value, list):
                return len(value)
            digits = re.match(r"\[(\d+) ", str(value))
            return int(digits.group(1)) if digits else None
    return None


def capture(name: str, args: argparse.Namespace, node: str) -> int:
    root = prepare(name, args.tmp_root, args.venv)
    print(f"[{name}] root {root}")
    try:
        try:
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--drive", name, str(root)],
                env=child_env(root, node),
                cwd=str(root / "work"),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=DRIVE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            print(f"[{name}] the drive did not end within {DRIVE_TIMEOUT_S:.0f}s", file=sys.stderr)
            return 3
        (root / "child.log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
        out_file = root / "out.json"
        out = json.loads(out_file.read_text(encoding="utf-8")) if out_file.exists() else {}
        recorded = root / "records" / "strands.jsonl"
        if not out.get("ok") or not recorded.exists():
            print(f"[{name}] drive failed: {out.get('error', completed.stderr[-2000:])}")
            return 3
        out["session_new_servers"] = _session_new_servers(root / "records" / "strands.out.jsonl")
        raw = [line for line in recorded.read_text(encoding="utf-8").splitlines() if line.strip()]
        lines, found = reduce_lines(raw, root, SCENARIOS[name]["session_id"])
        frames = [json.loads(line) for line in lines]
        init = next((f["result"] for f in frames if "agentInfo" in (f.get("result") or {})), {})
        versions = {
            "cli": init.get("agentInfo", {}).get("version", "?"),
            "harness": args.versions["strands-harness"],
            "agents": args.versions["strands-agents"],
        }
        meta = {
            "_meta": {
                "backend": "strands",
                "recorded": "live",
                "date": _datetime.datetime.now(_datetime.timezone.utc).date().isoformat(),
                "agent_version": versions["cli"],
                "agent_name": init.get("agentInfo", {}).get("name", "@strands-agents/cli"),
                "note": _note(name, versions, out),
            }
        }
        args.out_dir.mkdir(parents=True, exist_ok=True)
        target = args.out_dir / f"{name}-live.jsonl"
        body = "\n".join([json.dumps(meta)] + lines) + "\n"
        target.write_text(body, encoding="utf-8")
        print(f"[{name}] wrote {target} ({len(frames)} frames; replies {out.get('replies')})")
        print(f"[{name}] reduced: {json.dumps({k: len(v) for k, v in found.items()})}")
        problems = check_frames(name, frames)
        for problem in problems:
            print(f"[{name}] NOT AS EXPECTED: {problem}")
        markers = host_markers(body)
        for why in markers:
            print(f"[{name}] host marker left: {why}")
        return 1 if problems else (5 if markers else 0)
    finally:
        if not args.keep_root:
            shutil.rmtree(root, ignore_errors=True)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--scenario", choices=[*SCENARIOS, "all"], default="all")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--tmp-root", type=Path, default=DEFAULT_TMP, help="outside the checkout")
    parser.add_argument(
        "--venv",
        type=Path,
        default=Path(os.environ.get("STRANDS_PROBE_VENV") or DEFAULT_VENV),
        help="the project environment built from test/real_adapters/strands-requirements.txt",
    )
    parser.add_argument("--node", default=shutil.which("node") or "", help="Node 22.12 or newer")
    parser.add_argument("--keep-root", action="store_true", help="keep the throwaway root")
    parser.add_argument("--drive", nargs=2, metavar=("SCENARIO", "ROOT"), help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.drive:
        return run_child(args.drive[0], Path(args.drive[1]).resolve())
    args.tmp_root = args.tmp_root.resolve()
    args.venv = args.venv.resolve()
    if args.tmp_root.is_relative_to(REPO_ROOT):
        print(f"--tmp-root {args.tmp_root} is inside the checkout", file=sys.stderr)
        return 2
    missing = [
        what
        for what, path in (
            ("the Strands CLI (npm ci in test/real_adapters)", LANE_BIN / "strands"),
            ("the project environment (--venv)", args.venv / "bin" / "python"),
            ("node (--node)", Path(args.node) if args.node else None),
        )
        if path is None or not path.exists()
    ]
    if missing:
        print("missing: " + "; ".join(missing), file=sys.stderr)
        return 2
    try:
        args.versions = installed_versions(args.venv)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"capture_strands_recorder_frames: cannot verify --venv: {exc}", file=sys.stderr)
        return 2
    names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    codes = [capture(name, args, args.node) for name in names]
    # The worst outcome wins: a failed drive, then frames not as expected, then a marker.
    return next((code for code in (3, 1, 5) if code in codes), 0)


if __name__ == "__main__":
    sys.exit(main())
