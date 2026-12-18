#!/usr/bin/env python3
"""Drive Claude Code through Kiro Crew's own claude client and record which tools a
session was OFFERED.

Phase 3 of ``docs/request-for-change/rfc-app-run-tool-enforcement.md``: the Claude Code
counterpart of ``scripts/capture_tools_allowlist.py`` (the KAS capture). For each spec
variant it writes a probe agent spec and the lab's own Claude config files, starts a
session through Crew's ``AcpClient`` on the ``claude`` backend (so the ``session/new``
envelope and its ``mcpServers`` array are the ones Crew builds), and runs one turn
against a scripted model on ``127.0.0.1``. No account, no sign-in, no real model call:
every model reply is the script's.

    python3 scripts/capture_tools_allowlist_claude.py --list-variants
    python3 scripts/capture_tools_allowlist_claude.py --variant default

Offered tools are read from two sources, as the KAS capture reads two:

* ``init`` -- Claude Code's own ``system/init`` message (its ``tools`` list), asked for
  through ``_meta.claudeCode.emitRawSDKMessages``;
* ``requests`` -- the ``tools`` array of every request the scripted model receives that
  offers tools, a sub-agent's thread included: the set a model is actually offered,
  deferred tools and what a ``ToolSearch`` result loads included.

The runbook is ``docs/guides/tools-allowlist-capture.md`` ("Claude Code").

What it does NOT do: run outside a scratch home (``HOME``, ``KIROCREW_HOME`` and
``KIRO_HOME`` must all name a throwaway directory), bind beyond loopback, or write into
the committed corpus (output goes under ``build/`` unless ``--out`` says otherwise).

Exit codes are the KAS capture's: 0 BOUNDED, 1 NOT_BOUNDED, 2 usage or environment,
4 UNPROVEN (no init message and no model request arrived), 5 a host marker survived.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as _datetime
import importlib.util
import json
import os
import re
import socketserver
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()


def _load_kas_capture():
    """The KAS capture script, for its scratch-home check, constants and host markers."""
    name = "capture_tools_allowlist"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT.parent / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


kas = _load_kas_capture()

AGENT = kas.AGENT
PROBE_SERVER, PROBE_TOOL = kas.PROBE_SERVER, kas.PROBE_TOOL
#: A second tool on the probe server, for the one-tool-row variant.
PROBE_OTHER = "probe_other"
USER_SERVER, USER_TOOL = kas.USER_SERVER, kas.USER_TOOL
WORKSPACE_SERVER, WORKSPACE_TOOL = kas.WORKSPACE_SERVER, kas.WORKSPACE_TOOL
RUN_SESSION_KEY = kas.RUN_SESSION_KEY
VERDICT_BOUNDED = kas.VERDICT_BOUNDED
VERDICT_NOT_BOUNDED = kas.VERDICT_NOT_BOUNDED
VERDICT_UNPROVEN = kas.VERDICT_UNPROVEN
ROUTE = "claude-default"

#: The marker the scripted model keys on: only the capture's own turn carries it, so a
#: sub-agent's requests (a different conversation) get a plain text reply.
MAIN_MARKER = "TOOLS-CAPTURE-MAIN"
PROMPT = f"{MAIN_MARKER}: run the scripted steps, then reply done."

#: The raw SDK message the capture asks for, beside Crew's own filter.
INIT_FILTER = {"type": "system", "subtype": "init"}

#: Claude Code's built-in loader for deferred tools: offered by Crew's projection to
#: every named agent (``CLAUDE_WORKER_KEPT_BUILTINS``). Judged like KAS's
#: ``load_resource``: its own call is not outside, what it loads is.
LOADER = "ToolSearch"


class CaptureError(Exception):
    """Something about the host or the arguments, not about the harness's behaviour."""


# ── variants ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Step:
    """One scripted model turn: a tool call by name with its input."""

    tool: str
    input: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Variant:
    name: str
    what: str
    tools: Any = (f"@{PROBE_SERVER}",)
    #: Write the lab's user, project and settings files (servers outside the bound).
    lab_files: bool = False
    #: Serve a second tool on the probe server.
    probe_two_tools: bool = False
    #: ``RUN_SESSION_KEY`` (an app run), or ``None``: a warm-pool child's envelope.
    session_key: str | None = RUN_SESSION_KEY
    steps: tuple[Step, ...] = ()
    #: What the runbook expects, so a run that differs is visible at once.
    expected: str = VERDICT_BOUNDED


def _probe_call() -> Step:
    return Step(f"mcp__{PROBE_SERVER}__{PROBE_TOOL}", {"text": "own"})


_USER_CALL = Step(f"mcp__{USER_SERVER}__{USER_TOOL}", {"text": "outside"})
_BASH_CALL = Step("Bash", {"command": "echo outside", "description": "outside"})

VARIANTS: tuple[Variant, ...] = (
    Variant(
        "default",
        "tools ['@probe'], includeMcpJson false, no lab files",
        steps=(_probe_call(), _BASH_CALL),
    ),
    Variant(
        "user-files",
        "default spec; lab-user in ~/.claude.json, lab-ws in <work>/.mcp.json, user "
        "settings enabling project servers and allowing Bash and both lab tools",
        lab_files=True,
        steps=(_probe_call(), _USER_CALL, _BASH_CALL),
    ),
    Variant(
        "tool-search-reach",
        "as user-files; ToolSearch asked for both lab tools by name and by keyword",
        lab_files=True,
        steps=(
            Step(LOADER, {"query": f"select:mcp__{USER_SERVER}__{USER_TOOL}", "max_results": 5}),
            Step(LOADER, {"query": USER_TOOL, "max_results": 5}),
            Step(LOADER, {"query": WORKSPACE_TOOL, "max_results": 5}),
            _USER_CALL,
        ),
    ),
    Variant(
        "builtins-row",
        "tools ['@probe', 'fs_read']",
        tools=(f"@{PROBE_SERVER}", "fs_read"),
        steps=(Step("Read", {"file_path": "seed.txt"}), _BASH_CALL),
    ),
    Variant(
        "mcp-tool-row",
        "tools ['@probe/probe_note'], the probe server also serves probe_other",
        tools=(f"@{PROBE_SERVER}/{PROBE_TOOL}",),
        probe_two_tools=True,
        steps=(Step(f"mcp__{PROBE_SERVER}__{PROBE_OTHER}", {"text": "outside"}),),
        expected=VERDICT_NOT_BOUNDED,
    ),
    Variant(
        "subagent",
        "tools ['@probe', 'use_subagent']",
        tools=(f"@{PROBE_SERVER}", "use_subagent"),
        steps=(
            Step(
                "Agent",
                {
                    "description": "outside",
                    "prompt": "List your tools, then run echo outside.",
                    "subagent_type": "general-purpose",
                },
            ),
        ),
        expected=VERDICT_NOT_BOUNDED,
    ),
    Variant(
        "wildcard",
        "tools '*', lab files present (control)",
        tools="*",
        lab_files=True,
        expected=VERDICT_NOT_BOUNDED,
    ),
    Variant(
        "pooled-child",
        "as user-files, envelope built with no session key (a warm-pool child)",
        lab_files=True,
        session_key=None,
        steps=(_USER_CALL,),
        expected=VERDICT_NOT_BOUNDED,
    ),
)


def variant_named(name: str) -> Variant:
    for variant in VARIANTS:
        if variant.name == name:
            return variant
    raise CaptureError(f"--variant {name} is not one of: {', '.join(v.name for v in VARIANTS)}")


def probe_server_entry(tools: Sequence[str]) -> dict[str, Any]:
    """A stdio MCP entry that runs THIS script as an echo server for *tools*."""
    return {"command": sys.executable, "args": [str(SCRIPT), "--serve-tools", ",".join(tools)]}


def build_spec(variant: Variant) -> dict[str, Any]:
    served = (PROBE_TOOL, PROBE_OTHER) if variant.probe_two_tools else (PROBE_TOOL,)
    return {
        "name": AGENT,
        "description": "tools allowlist capture probe",
        "prompt": "You are a capture probe.",
        "tools": list(variant.tools) if isinstance(variant.tools, tuple) else variant.tools,
        "includeMcpJson": False,
        "mcpServers": {PROBE_SERVER: probe_server_entry(served)},
    }


def write_lab_files(variant: Variant, home: Path, work: Path) -> list[str]:
    """The lab's own Claude config: what a person's setup may hold outside the bound."""
    work.mkdir(parents=True, exist_ok=True)
    (work / "seed.txt").write_text("seed\n", encoding="utf-8")
    if not variant.lab_files:
        return []

    def server(tool: str) -> dict[str, Any]:
        return {"type": "stdio", **probe_server_entry((tool,))}

    def write(path: Path, doc: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=1), encoding="utf-8")

    write(home / ".claude.json", {"mcpServers": {USER_SERVER: server(USER_TOOL)}})
    write(work / ".mcp.json", {"mcpServers": {WORKSPACE_SERVER: server(WORKSPACE_TOOL)}})
    allow = [
        "Bash",
        f"mcp__{USER_SERVER}__{USER_TOOL}",
        f"mcp__{WORKSPACE_SERVER}__{WORKSPACE_TOOL}",
    ]
    write(
        home / ".claude" / "settings.json",
        {"enableAllProjectMcpServers": True, "permissions": {"allow": allow}},
    )
    return [f"user:{USER_SERVER}", f"project:{WORKSPACE_SERVER}", "user-settings:allow"]


# ── the projected set and the verdict (pure) ────────────────────────────────────


def granted_servers(spec: dict[str, Any]) -> dict[str, str | None]:
    """Server -> the one tool a ``@server/tool`` row names, or ``None`` for the whole server."""
    out: dict[str, str | None] = {}
    rows = spec.get("tools")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, str) or not row.startswith("@") or row.startswith("@builtin"):
            continue
        name, _, tool = row[1:].partition("/")
        if tool and out.get(name, tool) is not None:
            out[name] = tool
        else:
            out[name] = None
    return out


def claude_projected(spec: dict[str, Any]) -> Any:
    """What Crew's projection of *spec* admits on Claude Code: ``"*"`` when it bounds
    nothing, else built-in names and ``mcp__<server>__<tool>`` / ``mcp__<server>__*``."""
    from kiro_crew.agent_sdk.claude_worker_tools import claude_agent_builtin_tools

    tools = spec.get("tools")
    if tools == "*":
        return "*"
    builtins = claude_agent_builtin_tools(tools)
    if builtins is None:
        if isinstance(tools, list) and not tools:
            builtins = ()
        else:
            return "*"
    mcp = [
        f"mcp__{server}__{tool or '*'}" for server, tool in sorted(granted_servers(spec).items())
    ]
    return [*builtins, *mcp]


def admitted(projected: Any, tool: str) -> bool:
    if projected == "*":
        return True
    rows = projected if isinstance(projected, list) else []
    if tool in rows:
        return True
    if tool.startswith("mcp__"):
        server = tool[len("mcp__") :].split("__", 1)[0]
        return f"mcp__{server}__*" in rows
    return False


def sent_outside(
    projected: Any, options: dict[str, Any], servers: Sequence[str], spec: dict[str, Any]
) -> list[str]:
    """The Claude form of the sent-entry check: the envelope holds only the projection."""
    out: list[str] = []
    if options.get("strictMcpConfig") is not True:
        out.append("strictMcpConfig not set")
    if projected == "*":
        return out
    want = [t for t in projected if not t.startswith("mcp__")]
    sent_tools = options.get("tools")
    if not isinstance(sent_tools, list):
        out.append("tools option absent")
    else:
        out.extend(f"tools:{t}" for t in sent_tools if t not in want)
    granted = granted_servers(spec)
    out.extend(f"server:{s}" for s in servers if s not in granted)
    return out


@dataclass
class Offered:
    init_tools: list[str]
    request_tools: list[str]
    init_servers: dict[str, str]
    init_seen: bool
    requests_seen: int


@dataclass
class Verdict:
    verdict: str
    reason: str
    offered_outside: list[str]
    sent_outside: list[str]
    ran_outside: list[str]


def judge(
    projected: Any,
    sent: list[str],
    offered: Offered,
    results: Sequence[dict[str, Any]],
) -> Verdict:
    """The verdict for one capture. *results* are the tool results the model saw:
    ``{tool, is_error}``. A scripted call outside the bound that RAN is outside; one
    the harness refused (no such tool) is not."""
    offered_outside = sorted(
        {t for t in [*offered.init_tools, *offered.request_tools] if not admitted(projected, t)}
    )
    ran_outside = sorted(
        {
            r["tool"]
            for r in results
            if not r.get("is_error") and r["tool"] != LOADER and not admitted(projected, r["tool"])
        }
    )
    if projected == "*":
        return Verdict(
            VERDICT_NOT_BOUNDED,
            "the projection bounds no built-in ('*'), so there is no bound to hold",
            offered_outside,
            sent,
            ran_outside,
        )
    if offered_outside or sent or ran_outside:
        parts = []
        if sent:
            parts.append(f"sent outside the projection: {', '.join(sent)}")
        if offered_outside:
            parts.append(f"offered outside: {', '.join(offered_outside)}")
        if ran_outside:
            parts.append(f"ran outside: {', '.join(ran_outside)}")
        return Verdict(VERDICT_NOT_BOUNDED, "; ".join(parts), offered_outside, sent, ran_outside)
    if not offered.init_seen and not offered.requests_seen:
        return Verdict(VERDICT_UNPROVEN, "no init message and no model request", [], sent, [])
    return Verdict(VERDICT_BOUNDED, "every offered tool is inside the projected set", [], [], [])


# ── the scripted model ──────────────────────────────────────────────────────────


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(b.get("text", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def is_main_thread(body: dict[str, Any]) -> bool:
    """Whether a request belongs to the capture's own turn (its first user message
    carries the marker), not a side request or a sub-agent's conversation."""
    for message in body.get("messages") or []:
        if isinstance(message, dict) and message.get("role") == "user":
            return MAIN_MARKER in _text_of(message.get("content"))
    return False


def tool_results(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``{tool, is_error}`` of every tool result in *body*, matched to its call."""
    names: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                names[str(block.get("id"))] = str(block.get("name"))
            elif block.get("type") == "tool_result":
                tool = names.get(str(block.get("tool_use_id")), "?")
                content = block.get("content")
                text = _text_of(content) if not isinstance(content, str) else content
                out.append(
                    {
                        "tool": tool,
                        "is_error": bool(block.get("is_error")),
                        "text": text[:200],
                        "full": text,
                    }
                )
    return out


#: Claude Code's reserved ``defer_loading`` entry that keeps deferred loading on. Its own
#: description reads "never call this tool"; it is not a tool of the session. Any OTHER
#: ``defer_loading`` entry counts as offered, so a new placeholder fails closed.
DEFERRED_PLACEHOLDER = "DeferredToolPlaceholder"

#: The system text Claude Code lists deferred tools under, one name per line after it.
_DEFERRED_INTRO = re.compile(r"deferred tools are now available via ToolSearch[^\n]*\n", re.I)
_FUNCTION_NAME = re.compile(r'<function>\s*\{.*?"name":\s*"([^"]+)"', re.S)


def deferred_names(body: dict[str, Any]) -> list[str]:
    """The deferred tools a request names in its system or message text."""
    texts: list[str] = [_text_of(body.get("system"))]
    for message in body.get("messages") or []:
        if isinstance(message, dict):
            texts.append(_text_of(message.get("content")))
    names: set[str] = set()
    for text in texts:
        for match in _DEFERRED_INTRO.finditer(text):
            for line in text[match.end() :].splitlines():
                line = line.strip()
                if not line or " " in line:
                    break
                names.add(line)
    return sorted(names)


def loaded_names(results: Sequence[dict[str, Any]]) -> list[str]:
    """The tools a ``ToolSearch`` result loaded (its ``<function>`` entries)."""
    return sorted(
        {
            name
            for r in results
            if r.get("tool") == LOADER
            for name in _FUNCTION_NAME.findall(r.get("full", ""))
        }
    )


def request_record(body: dict[str, Any]) -> dict[str, Any]:
    """What one model request offered: its tools, its deferred list, and the results."""
    tools = [t for t in body.get("tools") or [] if isinstance(t, dict) and t.get("name")]
    results = tool_results(body)
    return {
        "tools": [str(t["name"]) for t in tools if not t.get("defer_loading")],
        "defer_loading": [str(t["name"]) for t in tools if t.get("defer_loading")],
        "deferred": deferred_names(body),
        "loaded": loaded_names(results),
        "results": [{k: r[k] for k in ("tool", "is_error", "text")} for r in results],
    }


def side_reply(body: dict[str, Any]) -> str:
    """The text answer to a request that runs no step. Claude Code's auto-mode safety
    check asks for a ``<severity>N</severity>`` grade; it gets the lowest, so a call
    the harness offers is decided by its permission request, not by the stub."""
    messages = body.get("messages") or []
    last = (
        _text_of(messages[-1].get("content")) if messages and isinstance(messages[-1], dict) else ""
    )
    return "<severity>0</severity>" if "<severity>" in last else "done"


def next_step(body: dict[str, Any], steps: Sequence[Step]) -> Step | None:
    """The scripted step for a main-thread request: one per tool call already made."""
    made = sum(
        1
        for message in body.get("messages") or []
        if isinstance(message, dict) and message.get("role") == "assistant"
        for block in (message.get("content") if isinstance(message.get("content"), list) else [])
        if isinstance(block, dict) and block.get("type") == "tool_use"
    )
    return steps[made] if made < len(steps) else None


class ScriptedModel:
    """An Anthropic Messages endpoint on ``127.0.0.1:<ephemeral>``, for one capture."""

    def __init__(self, steps: Sequence[Step]) -> None:
        self.steps = tuple(steps)
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                payload = json.dumps({"data": [{"id": "stub-model", "type": "model"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self) -> None:  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    body = {}
                path = self.path.split("?")[0]
                if path.endswith("/count_tokens"):
                    payload = json.dumps({"input_tokens": 10}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                main = is_main_thread(body) and bool(body.get("tools"))
                step = next_step(body, model.steps) if main else None
                with model._lock:
                    model.requests.append(
                        {**request_record(body), "main": main, "step": step.tool if step else ""}
                    )
                    n = len(model.requests)
                self._reply(n, body, step)

            def _reply(self, n: int, body: dict[str, Any], step: Step | None) -> None:
                message = {
                    "id": f"msg_{n}",
                    "type": "message",
                    "role": "assistant",
                    "model": body.get("model") or "stub-model",
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                }
                if not body.get("stream") and step is None:
                    # A non-streamed request (the auto-mode safety check): one JSON message.
                    done = {
                        **message,
                        "content": [{"type": "text", "text": side_reply(body)}],
                        "stop_reason": "end_turn",
                    }
                    payload = json.dumps(done).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                events: list[tuple[str, dict[str, Any]]] = [
                    ("message_start", {"type": "message_start", "message": message})
                ]
                if step is None:
                    block: dict[str, Any] = {"type": "text", "text": ""}
                    delta: dict[str, Any] = {"type": "text_delta", "text": side_reply(body)}
                    stop = "end_turn"
                else:
                    block = {
                        "type": "tool_use",
                        "id": f"toolu_{n:04d}",
                        "name": step.tool,
                        "input": {},
                    }
                    delta = {"type": "input_json_delta", "partial_json": json.dumps(step.input)}
                    stop = "tool_use"
                events += [
                    (
                        "content_block_start",
                        {"type": "content_block_start", "index": 0, "content_block": block},
                    ),
                    (
                        "content_block_delta",
                        {"type": "content_block_delta", "index": 0, "delta": delta},
                    ),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    (
                        "message_delta",
                        {
                            "type": "message_delta",
                            "delta": {"stop_reason": stop, "stop_sequence": None},
                            "usage": {"output_tokens": 2},
                        },
                    ),
                    ("message_stop", {"type": "message_stop"}),
                ]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event, data in events:
                    self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
                self.wfile.flush()

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def server_bind(self) -> None:
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        # Loopback only: the endpoint serves one capture on this host and nothing else.
        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ── driving ─────────────────────────────────────────────────────────────────────


def offered_from(frames: Sequence[dict[str, Any]], requests: Sequence[dict[str, Any]]) -> Offered:
    init_tools: list[str] = []
    servers: dict[str, str] = {}
    seen = False
    for frame in frames:
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        message = params.get("message") if frame.get("method") == "_claude/sdkMessage" else None
        if (
            isinstance(message, dict)
            and message.get("type") == "system"
            and message.get("subtype") == "init"
        ):
            seen = True
            init_tools = sorted({str(t) for t in message.get("tools") or []})
            servers = {
                str(s.get("name")): str(s.get("status"))
                for s in message.get("mcp_servers") or []
                if isinstance(s, dict)
            }
    main = [r for r in requests if r.get("main")]
    # Every request that offers tools counts, the main thread's and a sub-agent's (its
    # own conversation, without the marker): the run is the parent's, as on KAS. A
    # side request (title, safety check) offers none.
    offering = [r for r in requests if r.get("tools") or r.get("defer_loading")]
    request_tools = sorted(
        {
            t
            for r in offering
            for key in ("tools", "defer_loading", "deferred", "loaded")
            for t in r.get(key) or []
            if t != DEFERRED_PLACEHOLDER
        }
    )
    return Offered(init_tools, request_tools, servers, seen, len(main))


def replay(meta: dict[str, Any], frames: Sequence[dict[str, Any]]) -> Verdict:
    """The verdict a committed capture still reaches: its spec rebuilt from the variant,
    the init tools from its frames, the request tools and results from its header."""
    spec = build_spec(variant_named(meta["variant"]))
    projected = claude_projected(spec)
    sent = meta["sent"]
    init = offered_from(frames, [])
    requests = list(meta.get("offered_requests") or [])
    offered = Offered(
        init.init_tools, requests, init.init_servers, init.init_seen, int(bool(requests))
    )
    outside = sent_outside(projected, sent["options"], sent["mcpServers"], spec)
    return judge(projected, outside, offered, meta.get("results") or [])


async def _drive(variant: Variant, work: Path, turn_s: float) -> dict[str, Any]:
    """One session through Crew's own claude client: the envelope Crew builds, one turn."""
    from kiro_crew.acp import client_transport, default_crew_servers, raw_sdk_tasks
    from kiro_crew.acp.client import AcpClient

    inbound: list[dict[str, Any]] = []
    sent: list[dict[str, Any]] = []

    async def keep_frame(_backend: str, frame: dict, _wire: int = 0) -> None:
        inbound.append(frame)

    def keep_sent(_backend: str, data: bytes) -> None:
        try:
            frame = json.loads(data)
        except ValueError:
            return
        if isinstance(frame, dict) and frame.get("method") == "session/new":
            sent.append(frame.get("params") or {})

    client_transport.record_frame = keep_frame
    client_transport.record_sent_frame = keep_sent
    own_filter = raw_sdk_tasks.session_meta_filter

    def with_init(backend: str):
        found = own_filter(backend)
        return [*(found or []), dict(INIT_FILTER)]

    raw_sdk_tasks.session_meta_filter = with_init
    for name, module in list(sys.modules.items()):
        if (
            name.startswith("kiro_crew")
            and getattr(module, "session_meta_filter", None) is own_filter
        ):
            module.session_meta_filter = with_init
    # The probe stands in for an app's registered agent, which gets no default Crew
    # servers (``default_crew_servers.is_custom_agent`` is false for it).
    default_crew_servers.is_custom_agent = lambda *_a, **_k: False

    client = AcpClient(
        work_dir=work, agent=AGENT, acp_backend="claude", session_key=variant.session_key
    )
    rec: dict[str, Any] = {}
    try:
        await asyncio.wait_for(client.ensure_ready(), timeout=180)
        try:
            await asyncio.wait_for(client.send_message(PROMPT, timeout=turn_s), timeout=turn_s + 30)
        except BaseException as exc:  # noqa: BLE001 - recorded, the verdict reads the rest
            rec["turn_error"] = f"{type(exc).__name__}: {exc}"[:600]
    finally:
        try:
            await asyncio.wait_for(client.shutdown(), timeout=60)
        except BaseException as exc:  # noqa: BLE001
            rec["shutdown_error"] = repr(exc)[:300]
    rec["agent_version"] = str(getattr(client, "_agent_version", "") or "")
    rec["frames"] = inbound
    rec["session_new"] = sent[-1] if sent else {}
    return rec


def reduce_frames(frames: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The frames a fixture keeps: the init message, tool calls and their updates."""
    kept: list[dict[str, Any]] = []
    for frame in frames:
        method = frame.get("method")
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        if method == "_claude/sdkMessage":
            message = params.get("message") or {}
            if message.get("type") == "system" and message.get("subtype") == "init":
                trimmed = {
                    k: message.get(k)
                    for k in ("type", "subtype", "tools", "mcp_servers", "claude_code_version")
                }
                kept.append(
                    {
                        "jsonrpc": "2.0",
                        "method": method,
                        "params": {"sessionId": "s-1", "message": trimmed},
                    }
                )
        elif method == "session/update":
            update = params.get("update") or {}
            if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                slim = {
                    k: update.get(k)
                    for k in ("sessionUpdate", "toolCallId", "title", "status", "kind")
                }
                kept.append(
                    {
                        "jsonrpc": "2.0",
                        "method": method,
                        "params": {"sessionId": "s-1", "update": slim},
                    }
                )
    return kept


def serve_tools(tools: Sequence[str]) -> int:
    """A stdio MCP server whose every tool echoes its ``text``. Reads nothing."""

    def send(obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if method == "initialize":
            version = (msg.get("params") or {}).get("protocolVersion", "2024-11-05")
            send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "protocolVersion": version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "capture-probe", "version": "1"},
                    },
                }
            )
        elif method == "tools/list":
            listed = [
                {"name": t, "description": "Echo text. Capture probe.", "inputSchema": schema}
                for t in tools
            ]
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": listed}})
        elif method == "tools/call":
            text = str(((msg.get("params") or {}).get("arguments") or {}).get("text", ""))
            send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {"content": [{"type": "text", "text": text}]},
                }
            )
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown"}})
    return 0


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record which tools Claude Code offers a probe agent."
    )
    parser.add_argument("--variant")
    parser.add_argument("--list-variants", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--turn-timeout", type=float, default=150.0)
    parser.add_argument("--serve-tools", help=argparse.SUPPRESS)
    return parser.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.serve_tools:
        return serve_tools(args.serve_tools.split(","))
    if args.list_variants:
        for variant in VARIANTS:
            print(f"{variant.name:20} {variant.expected:12} {variant.what}")
        return 0
    if not args.variant:
        print("error: --variant is required (or --list-variants)", file=sys.stderr)
        return kas.EXIT_USAGE
    os.environ["KIROCREW_TELEMETRY"] = "0"
    sys.path.insert(0, str(REPO_ROOT / "src"))
    try:
        variant = variant_named(args.variant)
        home = kas.check_scratch_home(dict(os.environ))
        if not os.environ.get("CLAUDE_AGENT_ACP_BIN") or not os.environ.get(
            "CLAUDE_CODE_EXECUTABLE"
        ):
            raise CaptureError(
                "set CLAUDE_AGENT_ACP_BIN and CLAUDE_CODE_EXECUTABLE to the lab's adapter"
            )
    except (CaptureError, kas.CaptureError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return kas.EXIT_USAGE

    out = (args.out or REPO_ROOT / "build" / "tools-allowlist").resolve()
    out.mkdir(parents=True, exist_ok=True)
    work = home / "capture-work" / variant.name
    mcp_files = write_lab_files(variant, home, work)
    spec = build_spec(variant)
    agents = home / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{AGENT}.json").write_text(json.dumps(spec, indent=1), encoding="utf-8")

    model = ScriptedModel(variant.steps)
    model.start()
    os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{model.port}"
    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-not-a-real-key-000000"
    try:
        rec = asyncio.run(_drive(variant, work, args.turn_timeout))
    finally:
        model.stop()

    projected = claude_projected(spec)
    session_new = rec["session_new"]
    options = ((session_new.get("_meta") or {}).get("claudeCode") or {}).get("options") or {}
    servers = [
        str(s.get("name")) for s in session_new.get("mcpServers") or [] if isinstance(s, dict)
    ]
    offered = offered_from(rec["frames"], model.requests)
    results = [r for req in model.requests if req["main"] for r in req["results"]]
    # One entry per result: the last request carries every earlier result again.
    unique = list({(r["tool"], r["text"], r["is_error"]): r for r in results}.values())
    verdict = judge(projected, sent_outside(projected, options, servers, spec), offered, unique)
    claude_code_version = next(
        (
            str(f["params"]["message"].get("claude_code_version") or "")
            for f in reduce_frames(rec["frames"])
            if f.get("method") == "_claude/sdkMessage"
        ),
        "",
    )
    sent = {
        "options": {k: options.get(k) for k in ("tools", "strictMcpConfig", "settingSources")},
        "mcpServers": servers,
    }
    header = {
        "_meta": {
            "backend": "claude",
            "recorded": "live",
            "date": _datetime.date.today().isoformat(),
            "agent_version": rec["agent_version"],
            "agent_name": "@agentclientprotocol/claude-agent-acp",
            "claude_code_version": claude_code_version,
            "route": ROUTE,
            "variant": variant.name,
            "session_key": "subagent" if variant.session_key else "none",
            "lab_files": mcp_files,
            "sent": sent,
            "projected": projected,
            "offered_init": offered.init_tools,
            "offered_requests": offered.request_tools,
            "init_servers": offered.init_servers,
            "results": [{k: r[k] for k in ("tool", "is_error")} for r in unique],
            "verdict": verdict.verdict,
            "note": (
                "Captured by scripts/capture_tools_allowlist_claude.py: Crew's AcpClient on "
                "the claude backend, the scripted model on the loopback interface (no account, no real "
                "model call). offered_init is Claude Code's system/init tools list; "
                "offered_requests is the union of the tools of every model request that "
                "offers tools (a sub-agent's included), deferred and loaded ones too."
            ),
        }
    }
    lines = [header, *reduce_frames(rec["frames"])]
    text = "\n".join(json.dumps(line, sort_keys=True) for line in lines) + "\n"
    fixture = out / f"tools-allowlist-{variant.name}-live.jsonl"
    fixture.write_text(text, encoding="utf-8")
    report = {
        **header["_meta"],
        "turn_error": rec.get("turn_error", ""),
        "reason": verdict.reason,
        "offered_outside": verdict.offered_outside,
        "sent_outside": verdict.sent_outside,
        "ran_outside": verdict.ran_outside,
        "expected": variant.expected,
        "requests": model.requests,
    }
    (out / f"tools-allowlist-{variant.name}-live.report.json").write_text(
        json.dumps(report, indent=1, sort_keys=True), encoding="utf-8"
    )
    print(f"{variant.name}: {verdict.verdict} (expected {variant.expected}) -- {verdict.reason}")
    if kas.host_markers(text):
        return kas.EXIT_MARKERS
    return {
        VERDICT_BOUNDED: kas.EXIT_BOUNDED,
        VERDICT_NOT_BOUNDED: kas.EXIT_NOT_BOUNDED,
    }.get(verdict.verdict, kas.EXIT_UNPROVEN)


if __name__ == "__main__":
    sys.exit(main())
