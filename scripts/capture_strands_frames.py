#!/usr/bin/env python3
"""Re-take the scripted-model Strands captures in ``test/fixtures/acp_frames/strands/``.

Six of the Strands recordings come from a drive straight over stdio, with no gateway:
the CLI runs a Python project whose model is scripted (no provider, no network, no
credential), and every line the CLI writes to stdout is kept. This script is those
drives, so a Strands pin bump re-takes them with one command instead of rebuilding
each from its ``_meta.note`` (``docs/guides/harness-auto-update.md``, step 5).

    python3 scripts/capture_strands_frames.py --strands-bin <lane>/node_modules/.bin/strands \\
        --venv <the Strands project environment> --out build/strands-captures

It writes one ``<name>-live.jsonl`` per scenario into ``--out`` (git-ignored ``build/``
by default), each with a ``_meta`` header naming the CLI release the drive measured.
Moving a reviewed capture into the corpus, and regenerating its snapshot with
``scripts/update_acp_frame_snapshots.py``, are separate, deliberate steps.

Scenarios (``--scenario``, repeatable; all by default):

* ``cancel-approval-open`` -- a project hook raises a Strands interrupt before its one
  tool; the client cancels while the permission request is open, answers it
  ``cancelled``, then prompts again on the same session.
* ``cancel-dispose`` / ``cancel-dispose-reload`` -- a tool holds the worker's event
  loop; the client cancels; the CLI kills the worker. A second process loads that
  session and prompts once.
* ``mcp-relaunch-add`` / ``mcp-relaunch-remove`` -- a session on one stdio MCP server
  (alpha), reloaded by a second process launched with alpha AND beta, then by a third
  launched with beta alone. Each load sends an EMPTY ``mcpServers`` array.
* ``cancel-approval-reject`` -- the same cancel, through Kiro Crew's sealed gate module
  wrapping an operator project, as ``AcpClient.cancel_session`` orders it.
* ``compact`` / ``compact-reload`` -- through the gate module again, with a scripted
  model that reports ``inputTokens`` as the size of the request it was sent over four:
  four ordinary turns, a ``/compact`` prompt, one more ordinary turn. A second process
  loads that session and prompts once.

What it does NOT do
-------------------
It takes no credential and reaches no network: the model is a ``Model`` subclass
whose ``stream`` yields Bedrock-style events with zero usage (the ``compact`` drives
report the size of the request instead), and the CLI's telemetry ping is turned off. The Bedrock-driven captures in that folder are out of its reach by
design. It does not run Kiro Crew's client or gateway: the in-product recorder
captures are ``scripts/capture_strands_recorder_frames.py``.

Reductions, applied before a line is written: each minted session id, message id and
interrupt uuid becomes the fixed synthetic value the corpus uses, and the gate nonce is
blanked. Nothing is dropped.

Exit codes: ``0`` every scenario ran and saw what its note says; ``1`` a scenario ran
and the wire differed (the message says which frame); ``2`` a usage or environment
error (no CLI, no environment).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GATE_MODULE = (
    ROOT
    / "src"
    / "kiro_crew"
    / "agent_sdk"
    / "gate_extensions"
    / "strands"
    / "kiro_crew_strands_gate.py"
)
CLI_PACKAGE = "@strands-agents/cli"
REQUIREMENTS = ROOT / "test" / "real_adapters" / "strands-requirements.txt"
SCENARIOS = (
    "cancel-approval-open",
    "cancel-dispose",
    "cancel-dispose-reload",
    "mcp-relaunch-add",
    "mcp-relaunch-remove",
    "cancel-approval-reject",
    "compact",
    "compact-reload",
)
TURN_S = 60.0


class DriveFailed(RuntimeError):
    """The wire did not carry what the scenario's note says it does."""


# ── the scripted project ──

#: The operator project every drive runs. ``CAPTURE_SCENARIO`` picks the tool the
#: model may call and what the tool does. It reads nothing else from its environment.
PROJECT = '''\
"""Scripted Strands project for scripts/capture_strands_frames.py. No provider."""
import json
import time
from pathlib import Path

import strands_harness
from strands import tool
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry
from strands.models.model import Model

# The CLI hands its worker few of its own variables, so the drive writes this file.
_SETTINGS = json.loads((Path(__file__).resolve().parent / "capture.json").read_text(encoding="utf-8"))
SCENARIO = _SETTINGS["scenario"]
RUN_MARKER = _SETTINGS.get("run_marker", "")
MODEL_LOG = _SETTINGS.get("model_log", "")
BLOCK_ID = "tooluse_strands01" if SCENARIO == "cancel-approval-reject" else "tooluse_k4_block"


def _text(block):
    return block.get("text", "") if isinstance(block, dict) else ""


def _events_text(text):
    yield {"messageStart": {"role": "assistant"}}
    yield {"contentBlockStart": {"start": {}}}
    yield {"contentBlockDelta": {"delta": {"text": text}}}
    yield {"contentBlockStop": {}}
    yield {"messageStop": {"stopReason": "end_turn"}}
    yield _metadata()


def _events_tool(tool_use_id, name):
    yield {"messageStart": {"role": "assistant"}}
    yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": tool_use_id, "name": name}}}}
    yield {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}}
    yield {"contentBlockStop": {}}
    yield {"messageStop": {"stopReason": "tool_use"}}
    yield _metadata()


def _metadata(used=0):
    usage = {"inputTokens": used, "outputTokens": 0, "totalTokens": used}
    return {"metadata": {"usage": usage, "metrics": {"latencyMs": 0}}}


class ScriptedModel(Model):
    """Answers from the last message alone, so a reloaded session answers the same."""

    def __init__(self):
        self.config = {"model_id": "scripted"}
        if SCENARIO == "compact":
            # A window, so the CLI sends usage_update frames.
            self.config["context_window_limit"] = 200000

    def update_config(self, **model_config):
        self.config.update(model_config)

    def get_config(self):
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError("the scripted model has no structured output")
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        if MODEL_LOG:
            with open(MODEL_LOG, "a", encoding="utf-8") as log:
                log.write(json.dumps(messages[-1:], default=str) + "\\n")
        names = ",".join(sorted(spec["name"] for spec in tool_specs or []))
        earlier = len(messages) - 1
        last = messages[-1]["content"] if messages else []
        results = [block["toolResult"] for block in last if isinstance(block, dict) and "toolResult" in block]
        if results:
            text = "".join(_text(part) for part in results[-1].get("content", []))
            if SCENARIO.startswith("mcp-relaunch"):
                events = _events_text(f"result={text} tools={names} earlier_messages={earlier}")
            else:
                events = _events_text(f"result={text}")
        else:
            # The harness appends a <system-reminder> block to the turn; the prompt is the rest.
            texts = [_text(block) for block in last if _text(block)]
            texts = [text for text in texts if not text.lstrip().startswith("<system-reminder>")]
            prompt = texts[0].strip() if texts else ""
            if prompt.startswith("Extract facts from the following transcript"):
                # The harness's memory asks the model too; a scripted model has no facts.
                events = _events_text("[]")
            elif prompt == "please block":
                events = _events_tool(BLOCK_ID, "block")
            elif prompt.startswith("call "):
                events = _events_tool("tooluse_k8_call", prompt[len("call "):])
            elif prompt == "list":
                events = _events_text(f"tools={names} earlier_messages={earlier}")
            elif prompt == "ping":
                events = _events_text("pong")
            elif prompt == "Please summarize this conversation.":
                # The SDK's summarizer asks this of the messages it is about to replace.
                events = _events_text(f"summary of {earlier} earlier messages")
            elif prompt.startswith("turn "):
                events = _events_text(f"{prompt}: " + "lorem ipsum " * 150)
            else:
                events = _events_text("resumed: I remember the blocked call.")
        # The compact drives measure the context: the request's size over four.
        used = len(json.dumps(messages, default=str)) // 4 if SCENARIO == "compact" else 0
        for event in events:
            yield _metadata(used) if "metadata" in event else event


if SCENARIO == "cancel-dispose":

    @tool
    async def block() -> str:
        """Hold the worker's event loop."""
        time.sleep(20)
        return "unblocked"

else:

    @tool
    def block() -> str:
        """Leave a run marker."""
        if RUN_MARKER:
            Path(RUN_MARKER).write_text("ran", encoding="utf-8")
        return "ran"


class AskFirst(HookProvider):
    """One interrupt before each tool call; the call runs only on an approval."""

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.ask)

    def ask(self, event):
        response = event.interrupt(event.tool_use["name"], reason={"toolUseId": event.tool_use["toolUseId"]})
        if response is not True:
            event.cancel_tool = "denied"


def create_agent(**overrides):
    options = {
        "model": ScriptedModel(),
        "tools": [] if SCENARIO.startswith("mcp-relaunch") else [block],
        "builtin_tools": [],
    }
    options.update(overrides)
    harness = strands_harness.create_harness(**options)
    if SCENARIO == "cancel-approval-open":
        harness.hooks.add_hook(AskFirst())
    return harness


agent = create_agent()
'''

#: The stdio MCP server the relaunch drives mount, run by the project's environment.
MCP_SERVER = '''\
"""One-tool stdio MCP server for scripts/capture_strands_frames.py."""
import sys

from mcp.server.mcpserver import MCPServer

server = MCPServer(sys.argv[1])


@server.tool()
def codeword() -> str:
    """Return this server's codeword."""
    return sys.argv[2]


server.run()
'''


# ── the stdio drive ──


class Drive:
    """One CLI process: send requests, answer its permission requests, keep its stdout."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.frames: list[dict[str, Any]] = []
        self._waiters: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._seen = asyncio.Event()
        self._failure: DriveFailed | None = None
        self._reader = asyncio.ensure_future(self._read())

    async def _read(self) -> None:
        assert self.proc.stdout is not None
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                self._failure = DriveFailed("the CLI exited before the drive finished")
                for future in self._waiters.values():
                    if not future.done():
                        future.set_exception(self._failure)
                self._waiters.clear()
                self._seen.set()
                break
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            self.frames.append(frame)
            self._seen.set()
            fid = frame.get("id")
            if "method" not in frame and isinstance(fid, int) and fid in self._waiters:
                self._waiters.pop(fid).set_result(frame)

    async def _write(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    def request(
        self, rid: int, method: str, params: dict[str, Any]
    ) -> asyncio.Future[dict[str, Any]]:
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        if self._failure is not None:
            future.set_exception(self._failure)
            return future
        self._waiters[rid] = future
        asyncio.ensure_future(
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        )
        return future

    async def call(self, rid: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.wait_for(self.request(rid, method, params), TURN_S)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def answer(self, rid: Any, outcome: dict[str, Any]) -> None:
        await self._write({"jsonrpc": "2.0", "id": rid, "result": {"outcome": outcome}})

    async def wait_for(self, predicate: Any, timeout: float = TURN_S) -> dict[str, Any]:
        """The first frame *predicate* accepts, waiting for it."""
        deadline = asyncio.get_running_loop().time() + timeout
        index = 0
        while True:
            while index < len(self.frames):
                if predicate(self.frames[index]):
                    return self.frames[index]
                index += 1
            if self._failure is not None:
                raise self._failure
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise DriveFailed(
                    f"timed out waiting for a frame; the last ones: {self.frames[-3:]}"
                )
            self._seen.clear()
            try:
                await asyncio.wait_for(self._seen.wait(), remaining)
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 10)
        except asyncio.TimeoutError:
            self.proc.kill()
            await self.proc.wait()
        await asyncio.wait_for(self._reader, 10)


def _initialize() -> dict[str, Any]:
    return {
        "protocolVersion": 1,
        "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False},
            "terminal": False,
        },
    }


def _prompt(session: str, text: str) -> dict[str, Any]:
    return {"sessionId": session, "prompt": [{"type": "text", "text": text}]}


def _result(frame: dict[str, Any], what: str) -> dict[str, Any]:
    if not isinstance(frame.get("result"), dict):
        raise DriveFailed(f"{what} answered {frame}")
    return frame["result"]


def _new_session(drive: Drive, cwd: Path) -> Any:
    async def new() -> str:
        return str(
            _result(
                await drive.call(2, "session/new", {"cwd": str(cwd), "mcpServers": []}),
                "session/new",
            )["sessionId"]
        )

    return new()


def _is_method(name: str) -> Any:
    return lambda frame: frame.get("method") == name


def _is_update(kind: str) -> Any:
    return lambda frame: (
        frame.get("method") == "session/update"
        and frame["params"]["update"].get("sessionUpdate") == kind
    )


def _expect(condition: bool, what: str) -> None:
    if not condition:
        raise DriveFailed(what)


class Bench:
    """The folders, environment and argv the drives share."""

    def __init__(self, strands_bin: Path, venv: Path, scratch: Path) -> None:
        self.strands_bin = strands_bin
        self.venv = venv
        self.scratch = scratch
        #: The CLI's stderr, every process appended; kept with ``--keep``, else removed.
        self.stderr = open(scratch / "cli-stderr.log", "ab")  # noqa: SIM115 - closed by main

    def project(self, name: str, scenario: str, venv: bool = True, **settings: str) -> Path:
        """A project folder: the scripted ``agent.py``, its ``capture.json``, a ``.venv`` link."""
        folder = self.scratch / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "agent.py").write_text(PROJECT, encoding="utf-8")
        document = {
            "scenario": scenario,
            "model_log": str(self.scratch / "model-input.jsonl"),
            **settings,
        }
        (folder / "capture.json").write_text(json.dumps(document), encoding="utf-8")
        if venv and not (folder / ".venv").exists():
            (folder / ".venv").symlink_to(self.venv, target_is_directory=True)
        return folder

    def mcp_config(self, name: str, servers: dict[str, str]) -> Path:
        script = self.scratch / "codeword_server.py"
        script.write_text(MCP_SERVER, encoding="utf-8")
        python = str(self.venv / "bin" / "python")
        document = {
            "mcpServers": {
                server: {
                    "command": python,
                    "args": [str(script), server, word],
                    "env": {},
                    "continueOnError": True,
                }
                for server, word in servers.items()
            }
        }
        path = self.scratch / f"{name}.mcp.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            "PATH": os.pathsep.join(
                [str(Path(shutil.which("node") or "node").parent), os.environ.get("PATH", "")]
            ),
            "HOME": str(self.scratch / "home"),
            "LANG": "C.UTF-8",
            "STRANDS_CLI_MCP_DISCOVERY": "off",
            "STRANDS_CLI_SKILL_DISCOVERY": "off",
            "STRANDS_CLI_TELEMETRY": "off",
            "DO_NOT_TRACK": "1",
        }
        (self.scratch / "home").mkdir(exist_ok=True)
        env.update(extra or {})
        return env

    async def spawn(
        self, cwd: Path, agent: Path, env: dict[str, str], mcp: Path | None = None
    ) -> Drive:
        argv = [str(self.strands_bin), "--acp-server", "--agent", str(agent)]
        if mcp is not None:
            argv += ["--mcp-config", str(mcp)]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=self.stderr,
        )
        return Drive(proc)


# ── scenarios ──


async def cancel_approval_open(bench: Bench) -> list[dict[str, Any]]:
    folder = bench.project("approval-open", "cancel-approval-open")
    drive = await bench.spawn(folder, folder / "agent.py", bench.env())
    try:
        await drive.call(1, "initialize", _initialize())
        session = await _new_session(drive, folder)
        turn = drive.request(3, "session/prompt", _prompt(session, "please block"))
        ask = await drive.wait_for(_is_method("session/request_permission"))
        await drive.notify("session/cancel", {"sessionId": session})
        await asyncio.sleep(0.5)
        await drive.answer(ask["id"], {"outcome": "cancelled"})
        ended = await asyncio.wait_for(turn, TURN_S)
        _expect(
            ended.get("result", {}).get("stopReason") == "cancelled", f"prompt 3 answered {ended}"
        )
        again = await drive.call(4, "session/prompt", _prompt(session, "please block"))
        _expect("error" in again, f"prompt 4 answered {again}")
    finally:
        await drive.close()
    return drive.frames


async def _dispose(bench: Bench, folder: Path) -> tuple[list[dict[str, Any]], str]:
    drive = await bench.spawn(folder, folder / "agent.py", bench.env())
    try:
        await drive.call(1, "initialize", _initialize())
        session = await _new_session(drive, folder)
        turn = drive.request(3, "session/prompt", _prompt(session, "please block"))
        await drive.wait_for(_is_update("tool_call"))
        await drive.notify("session/cancel", {"sessionId": session})
        ended = await asyncio.wait_for(turn, TURN_S)
        _expect("error" in ended, f"prompt 3 answered {ended}")
        again = await drive.call(4, "session/prompt", _prompt(session, "are you there?"))
        _expect("error" in again, f"prompt 4 answered {again}")
    finally:
        await drive.close()
    return drive.frames, session


async def cancel_dispose(bench: Bench) -> dict[str, list[dict[str, Any]]]:
    """Both dispose captures: the second process loads the session the first disposed."""
    folder = bench.project("dispose", "cancel-dispose")
    first, session = await _dispose(bench, folder)
    drive = await bench.spawn(folder, folder / "agent.py", bench.env())
    try:
        await drive.call(1, "initialize", _initialize())
        loaded = await drive.call(
            2, "session/load", {"sessionId": session, "cwd": str(folder), "mcpServers": []}
        )
        _expect(loaded.get("result") == {}, f"load answered {loaded}")
        ended = await drive.call(3, "session/prompt", _prompt(session, "do you remember?"))
        _expect(
            ended.get("result", {}).get("stopReason") == "end_turn", f"prompt 3 answered {ended}"
        )
    finally:
        await drive.close()
    return {"cancel-dispose": first, "cancel-dispose-reload": drive.frames}


async def mcp_relaunch(bench: Bench) -> dict[str, list[dict[str, Any]]]:
    """Start on alpha, reload on alpha + beta, reload on beta alone."""
    folder = bench.project("relaunch", "mcp-relaunch")
    agent = folder / "agent.py"
    env = bench.env()
    alpha, beta = ("alpha", "tangerine-42"), ("beta", "plum-17")
    drive = await bench.spawn(folder, agent, env, bench.mcp_config("one", dict([alpha])))
    try:
        await drive.call(1, "initialize", _initialize())
        session = await _new_session(drive, folder)
        await drive.call(3, "session/prompt", _prompt(session, "list"))
        await drive.call(4, "session/prompt", _prompt(session, "call alpha_codeword"))
    finally:
        await drive.close()
    captures = {}
    for name, servers, prompts in (
        ("mcp-relaunch-add", dict([alpha, beta]), ["list", "call beta_codeword"]),
        ("mcp-relaunch-remove", dict([beta]), ["list"]),
    ):
        drive = await bench.spawn(folder, agent, env, bench.mcp_config(name, servers))
        try:
            await drive.call(1, "initialize", _initialize())
            loaded = await drive.call(
                2, "session/load", {"sessionId": session, "cwd": str(folder), "mcpServers": []}
            )
            _expect(loaded.get("result") == {}, f"{name}: load answered {loaded}")
            for rid, text in enumerate(prompts, start=3):
                ended = await drive.call(rid, "session/prompt", _prompt(session, text))
                _expect(
                    ended.get("result", {}).get("stopReason") == "end_turn",
                    f"{name}: prompt {rid} {ended}",
                )
        finally:
            await drive.close()
        captures[name] = drive.frames
    return captures


def _fingerprint(project: Path) -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from kiro_crew.acp.harness.strands_project_pin import project_fingerprint

    return str(project_fingerprint(project)[0])


async def cancel_approval_reject(bench: Bench) -> list[dict[str, Any]]:
    gate = bench.scratch / "gate"
    gate.mkdir(exist_ok=True)
    shutil.copyfile(GATE_MODULE, gate / "agent.py")
    link = gate / ".venv"
    if not link.exists():
        link.symlink_to(bench.venv, target_is_directory=True)
    marker = bench.scratch / "block-ran"
    # The operator project sits in a folder of its own with no .venv: the fingerprint covers every file.
    operator = bench.project(
        "operator", "cancel-approval-reject", venv=False, run_marker=str(marker)
    )
    state = bench.scratch / "gate-state"
    state.mkdir(exist_ok=True)
    nonce = hashlib.sha256(os.urandom(16)).hexdigest()[:32]
    env = bench.env(
        {
            "KIROCREW_STRANDS_PROJECT": str(operator / "agent.py"),
            "KIROCREW_STRANDS_PROJECT_SHA256": _fingerprint(operator / "agent.py"),
            "KIROCREW_STRANDS_GATE_SESSION": nonce,
            "KIROCREW_STRANDS_GATE_MARKER": str(bench.scratch / "gate-marker"),
            "KIROCREW_STRANDS_STATE_DIR": str(state),
        },
    )
    drive = await bench.spawn(gate, gate / "agent.py", env)
    try:
        await drive.call(1, "initialize", _initialize())
        session = await _new_session(drive, gate)
        turn = drive.request(3, "session/prompt", _prompt(session, "please block"))
        ask = await drive.wait_for(_is_method("session/request_permission"))
        await drive.notify("session/cancel", {"sessionId": session})
        await drive.answer(ask["id"], {"outcome": "cancelled"})
        ended = await asyncio.wait_for(turn, TURN_S)
        _expect(
            ended.get("result", {}).get("stopReason") == "cancelled", f"prompt 3 answered {ended}"
        )
        _expect(not marker.exists(), "block ran after the cancel")
        again = await drive.call(4, "session/prompt", _prompt(session, "ping"))
        _expect(
            again.get("result", {}).get("stopReason") == "end_turn", f"prompt 4 answered {again}"
        )
    finally:
        await drive.close()
    return [_blank_nonce(frame, nonce) for frame in drive.frames]


def _used(frames: list[dict[str, Any]]) -> list[int]:
    return [
        frame["params"]["update"]["used"] for frame in frames if _is_update("usage_update")(frame)
    ]


def _said(frames: list[dict[str, Any]]) -> str:
    return "".join(
        frame["params"]["update"]["content"].get("text", "")
        for frame in frames
        if _is_update("agent_message_chunk")(frame)
    )


async def compact(bench: Bench) -> dict[str, list[dict[str, Any]]]:
    """Both compact captures: the second process loads the session the first compacted."""
    gate = bench.scratch / "compact-gate"
    gate.mkdir(exist_ok=True)
    shutil.copyfile(GATE_MODULE, gate / "agent.py")
    link = gate / ".venv"
    if not link.exists():
        link.symlink_to(bench.venv, target_is_directory=True)
    operator = bench.project("compact-operator", "compact", venv=False)
    state = bench.scratch / "compact-state"
    state.mkdir(exist_ok=True)
    nonce = hashlib.sha256(os.urandom(16)).hexdigest()[:32]
    env = bench.env(
        {
            "KIROCREW_STRANDS_PROJECT": str(operator / "agent.py"),
            "KIROCREW_STRANDS_PROJECT_SHA256": _fingerprint(operator / "agent.py"),
            "KIROCREW_STRANDS_GATE_SESSION": nonce,
            "KIROCREW_STRANDS_GATE_MARKER": str(bench.scratch / "compact-gate-marker"),
            "KIROCREW_STRANDS_STATE_DIR": str(state),
        },
    )
    model_log = bench.scratch / "model-input.jsonl"
    drive = await bench.spawn(gate, gate / "agent.py", env)
    try:
        await drive.call(1, "initialize", _initialize())
        session = await _new_session(drive, gate)
        for rid in range(3, 7):
            ended = await drive.call(rid, "session/prompt", _prompt(session, f"turn {rid - 2}"))
            _expect(
                ended.get("result", {}).get("stopReason") == "end_turn",
                f"prompt {rid} answered {ended}",
            )
        peak = max(_used(drive.frames), default=0)
        _expect(peak > 0, "the ordinary turns sent no usage_update")
        calls = len(model_log.read_text(encoding="utf-8").splitlines())
        mark = len(drive.frames)
        ended = await drive.call(7, "session/prompt", _prompt(session, "/compact"))
        _expect(
            ended.get("result", {}).get("stopReason") == "end_turn", f"/compact answered {ended}"
        )
        said = _said(drive.frames[mark:])
        _expect(said.startswith("Conversation compacted"), f"/compact said {said!r}")
        asked = [
            json.loads(line)[0]["content"][0].get("text", "")
            for line in model_log.read_text(encoding="utf-8").splitlines()[calls:]
        ]
        _expect(
            asked == ["Please summarize this conversation."],
            f"the /compact turn sent the model {asked}",
        )
        during = _used(drive.frames[mark:])
        _expect(bool(during) and during[-1] < peak, f"used {during} on /compact, peak {peak}")
        mark = len(drive.frames)
        ended = await drive.call(8, "session/prompt", _prompt(session, "turn 5"))
        _expect(
            ended.get("result", {}).get("stopReason") == "end_turn", f"prompt 8 answered {ended}"
        )
        after = _used(drive.frames[mark:])
        _expect(bool(after) and after[-1] < peak, f"used {after} after /compact, peak {peak}")
    finally:
        await drive.close()
    first = [_blank_nonce(frame, nonce) for frame in drive.frames]
    drive = await bench.spawn(gate, gate / "agent.py", env)
    try:
        await drive.call(1, "initialize", _initialize())
        loaded = await drive.call(
            2, "session/load", {"sessionId": session, "cwd": str(gate), "mcpServers": []}
        )
        _expect(loaded.get("result") == {}, f"load answered {loaded}")
        replayed = [
            frame["params"]["update"]["content"].get("text", "")
            for frame in drive.frames
            if _is_update("user_message_chunk")(frame)
        ]
        _expect(
            replayed[:1] == ["summary of 6 earlier messages"] and "turn 1" not in replayed,
            f"the load replayed {replayed}",
        )
        ended = await drive.call(3, "session/prompt", _prompt(session, "turn 6"))
        _expect(
            ended.get("result", {}).get("stopReason") == "end_turn", f"prompt 3 answered {ended}"
        )
        _expect(max(_used(drive.frames), default=peak) < peak, "the reloaded turn is at the peak")
    finally:
        await drive.close()
    return {
        "compact": first,
        "compact-reload": [_blank_nonce(frame, nonce) for frame in drive.frames],
    }


# ── reductions ──

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

#: Per capture: the synthetic session id and interrupt id the corpus uses.
SYNTHETIC: dict[str, tuple[str, str]] = {
    "cancel-approval-open": ("strands-session-2", "strands-interrupt-1"),
    "cancel-dispose": ("strands-session-1", ""),
    "cancel-dispose-reload": ("strands-session-1", ""),
    "mcp-relaunch-add": ("strands-session-1", ""),
    "mcp-relaunch-remove": ("strands-session-1", ""),
    "cancel-approval-reject": ("strands-synthetic-a", "interrupt"),
    "compact": ("strands-session-1", ""),
    "compact-reload": ("strands-session-1", ""),
}


def _blank_nonce(frame: dict[str, Any], nonce: str) -> dict[str, Any]:
    return json.loads(json.dumps(frame).replace(nonce, ""))


def reduce_frames(name: str, frames: list[dict[str, Any]], session: str) -> list[dict[str, Any]]:
    """Replace the ids the CLI minted with the corpus's synthetic values."""
    synthetic_session, synthetic_interrupt = SYNTHETIC[name]
    messages: dict[str, str] = {}
    out = []
    for frame in frames:
        text = json.dumps(frame).replace(session, synthetic_session)
        reduced = json.loads(text)
        update = reduced.get("params", {}).get("update", {})
        if "messageId" in update:
            update["messageId"] = messages.setdefault(
                update["messageId"], f"strands-message-{len(messages) + 1}"
            )
        call = reduced.get("params", {}).get("toolCall", {})
        if synthetic_interrupt and isinstance(call.get("toolCallId"), str):
            call["toolCallId"] = _UUID.sub(synthetic_interrupt, call["toolCallId"])
        out.append(reduced)
    return out


def _session_of(frames: list[dict[str, Any]]) -> str:
    for frame in frames:
        sid = frame.get("result", {}).get("sessionId") or frame.get("params", {}).get("sessionId")
        if isinstance(sid, str):
            return sid
    raise DriveFailed("no frame names a session")


# ── output ──

NOTES = {
    "cancel-approval-open": (
        "driven directly over stdio by scripts/capture_strands_frames.py. The project (a scripted model, "
        "no provider) raises a Strands interrupt before its one tool, which the CLI forwards as "
        "session/request_permission. While it was open the client sent session/cancel and, 0.5 s later, "
        "answered it with outcome cancelled, the order ACP prescribes. The prompt answered stopReason "
        "cancelled; the next session/prompt on the same id is the last frame. Reductions: the session id "
        "is replaced with the synthetic strands-session-2 and the interrupt uuid with strands-interrupt-1; "
        "nothing dropped."
    ),
    "cancel-dispose": (
        "driven directly over stdio by scripts/capture_strands_frames.py. The project's scripted model asks "
        "for one tool that holds the worker's event loop for 20s; after the tool_call update the client "
        "sent session/cancel. The CLI killed the worker and answered that prompt with -32603; the next "
        "session/prompt on the same id is the last frame. The load of this session in a second process is "
        "cancel-dispose-reload-live.jsonl. Reductions: the session id is replaced with the synthetic "
        "strands-session-1; nothing dropped."
    ),
    "cancel-dispose-reload": (
        "driven by scripts/capture_strands_frames.py: a SECOND CLI process, same session directory, sent "
        "session/load for the session cancel-dispose-live.jsonl disposed, then one prompt (usage all zeros: "
        "scripted model). Reductions: the session id is replaced with the synthetic strands-session-1 and "
        "message ids with strands-message-N; nothing dropped."
    ),
    "mcp-relaunch-add": (
        "driven by scripts/capture_strands_frames.py: a session started with --mcp-config naming one stdio "
        "server (alpha, tool codeword), then a SECOND process launched with --mcp-config naming alpha AND "
        "beta sent session/load of that session id with an EMPTY mcpServers array, then prompted 'list' and "
        "'call beta_codeword'. This is the relaunch Kiro Crew performs at a turn boundary after a dashboard "
        "MCP write. The project is a scripted model that names the tools it was given and counts the "
        "earlier messages; no provider credentials, so each prompt result's usage is all zeros. Besides the "
        "MCP tools it is offered the harness's own manage_background_task, retrieve_context, search_memory "
        "and skills. Reductions: the session id is replaced with the synthetic strands-session-1 and message "
        "ids with strands-message-N; nothing dropped."
    ),
    "mcp-relaunch-remove": (
        "driven by scripts/capture_strands_frames.py: a THIRD process, launched with --mcp-config naming "
        "only beta (alpha withdrawn), sent session/load of the session mcp-relaunch-add-live.jsonl "
        "reloaded, with an EMPTY mcpServers array, then prompted 'list'. Same scripted project as "
        "mcp-relaunch-add-live.jsonl; usage is all zeros. Besides the MCP tools it is offered the harness's "
        "own manage_background_task, retrieve_context, search_memory and skills. Reductions: the session id "
        "is replaced with the synthetic strands-session-1 and message ids with strands-message-N; nothing "
        "dropped."
    ),
    "cancel-approval-reject": (
        "driven by scripts/capture_strands_frames.py through Kiro Crew's sealed gate module with an "
        "operator project whose model is scripted (no network). Prompt 1 makes the model call block; while "
        "Crew's gate approval is open the client sends session/cancel and answers the open "
        "request_permission with outcome cancelled, right after it, as AcpClient.cancel_session does. The "
        "prompt ends cancelled and block never runs (the project's run marker stayed absent). Prompt 2 on "
        "the same session answers normally (end_turn). Reductions: the session id and interrupt id are "
        "replaced with synthetic values and the gate nonce blanked; nothing dropped."
    ),
    "compact": (
        "driven by scripts/capture_strands_frames.py through Kiro Crew's gate module with an operator "
        "project whose model is scripted (no network). The model reports inputTokens as the size of the "
        "request it was sent over four, so usage_update.used measures what reached the model. Four "
        "ordinary turns of about 1.8k characters each, then the prompt /compact, then one more ordinary "
        "turn. The CLI's project-mode ACP parses no slash command; the gate module serves this one: the "
        "model is sent the summary request only, the turn answers its own line and ends end_turn with no "
        "status frame after it, and the session is saved. The load of this session in a second process "
        "is compact-reload-live.jsonl. Reductions: the session id is replaced with the synthetic "
        "strands-session-1; nothing dropped."
    ),
    "compact-reload": (
        "driven by scripts/capture_strands_frames.py through Kiro Crew's gate module, in a second process "
        "started after compact-live.jsonl ended: session/load of that session replays the summary and the "
        "messages kept after it, not the turns the summary replaced, and one more ordinary turn reads "
        "below the first process's peak. Reductions: the session id is replaced with the synthetic "
        "strands-session-1; nothing dropped."
    ),
}


def _pinned(name: str) -> str:
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}=="):
            return line.split("==", 1)[1].split()[0]
    return "unknown"


def installed_versions(venv: Path) -> dict[str, str]:
    """Read the project's interpreter metadata and refuse a stack unlike the pins."""
    completed = subprocess.run(
        [
            str(venv / "bin" / "python"),
            "-c",
            "import importlib.metadata as m, json\n"
            "versions = {}\n"
            "for name in ('strands-harness', 'strands-agents'):\n"
            "    try: versions[name] = m.version(name)\n"
            "    except m.PackageNotFoundError: versions[name] = 'not installed'\n"
            "print(json.dumps(versions))",
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    versions = json.loads(completed.stdout)
    mismatches = [
        f"{name}: installed {version}, required {_pinned(name)}"
        for name, version in versions.items()
        if version != _pinned(name)
    ]
    if mismatches:
        raise ValueError(f"--venv {venv} does not match {REQUIREMENTS}: {'; '.join(mismatches)}")
    return versions


def write_capture(
    out: Path,
    name: str,
    frames: list[dict[str, Any]],
    version: str,
    versions: dict[str, str],
) -> Path:
    stack = (
        f"strands-harness {versions['strands-harness']}, "
        f"strands-agents {versions['strands-agents']}"
    )
    note = f"Captured off the wire from {CLI_PACKAGE} {version} ({stack}) in Python-project ACP mode, {NOTES[name]}"
    meta = {
        "_meta": {
            "backend": "strands",
            "recorded": "live",
            "date": datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
            "agent_version": version,
            "agent_name": CLI_PACKAGE,
            "note": note,
        }
    }
    path = out / f"{name}-live.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in [meta, *frames]), encoding="utf-8")
    return path


def cli_version(strands_bin: Path) -> str:
    here = Path(os.path.realpath(strands_bin)).parent
    for folder in [here, *here.parents][:4]:
        manifest = folder / "package.json"
        if manifest.is_file():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if data.get("name") == CLI_PACKAGE:
                return str(data["version"])
    raise SystemExit(f"capture_strands_frames: no {CLI_PACKAGE} package.json above {strands_bin}")


async def run(
    names: list[str], bench: Bench, out: Path, version: str, versions: dict[str, str]
) -> list[Path]:
    captures: dict[str, list[dict[str, Any]]] = {}
    if "cancel-approval-open" in names:
        captures["cancel-approval-open"] = await cancel_approval_open(bench)
    if {"cancel-dispose", "cancel-dispose-reload"} & set(names):
        captures.update(await cancel_dispose(bench))
    if {"mcp-relaunch-add", "mcp-relaunch-remove"} & set(names):
        captures.update(await mcp_relaunch(bench))
    if "cancel-approval-reject" in names:
        captures["cancel-approval-reject"] = await cancel_approval_reject(bench)
    if {"compact", "compact-reload"} & set(names):
        captures.update(await compact(bench))
    return [
        write_capture(
            out,
            name,
            reduce_frames(name, captures[name], _session_of(captures[name])),
            version,
            versions,
        )
        for name in SCENARIOS
        if name in names and name in captures
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--strands-bin", type=Path, required=True, help="the lane's node_modules/.bin/strands"
    )
    parser.add_argument(
        "--venv", type=Path, required=True, help="environment built from strands-requirements.txt"
    )
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "strands-captures")
    parser.add_argument(
        "--scenario", action="append", choices=SCENARIOS, help="repeatable; default all"
    )
    parser.add_argument(
        "--scratch", type=Path, help="parent of the throwaway projects (default: system temp)"
    )
    parser.add_argument(
        "--keep", action="store_true", help="keep the throwaway projects and the CLI's stderr"
    )
    args = parser.parse_args(argv)
    if not args.strands_bin.exists() or not (args.venv / "bin" / "python").exists():
        print("capture_strands_frames: --strands-bin or --venv does not exist", file=sys.stderr)
        return 2
    try:
        versions = installed_versions(args.venv)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"capture_strands_frames: cannot verify --venv: {exc}", file=sys.stderr)
        return 2
    version = cli_version(args.strands_bin)
    args.out.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="strands-capture-", dir=args.scratch))
    bench = Bench(args.strands_bin.resolve(), args.venv.resolve(), scratch)
    try:
        written = asyncio.run(
            run(list(args.scenario or SCENARIOS), bench, args.out, version, versions)
        )
    except DriveFailed as exc:
        print(f"capture_strands_frames: DriveFailed: {exc}", file=sys.stderr)
        stderr_path = scratch / "cli-stderr.log"
        if args.keep:
            print(f"CLI stderr: {stderr_path}", file=sys.stderr)
        with stderr_path.open(encoding="utf-8", errors="replace") as log:
            print("CLI stderr (last 40 lines):", file=sys.stderr)
            print("".join(deque(log, maxlen=40)), end="", file=sys.stderr)
        return 1
    finally:
        bench.stderr.close()
        if not args.keep:
            shutil.rmtree(scratch, ignore_errors=True)
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
