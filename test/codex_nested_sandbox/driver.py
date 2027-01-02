"""One codex-acp session inside Kiro Crew's own OS sandbox, against a loopback stub model.

usage: driver.py <root> <pair dir> <variant> <answer> <direct|script>

Started by ``test_codex_nested_sandbox_probe.py``, never by hand: ``HOME`` and
``KIROCREW_HOME`` must already point inside ``<root>``, and a ``<root>`` that is a real
home is refused before the first write. It holds no credential and
is given no remote endpoint: the model is this process, on 127.0.0.1.

``variant`` is ``agent.codex_external_sandbox``, ``off`` or ``on``. The spawn is planned by
the product's own codex harness, and the mode is the one the product would write for the
options this codex-acp offers, so ``on`` with an adapter that has no ``external-sandbox``
is the same as ``off``.

The ``child`` row runs in a sub-agent. The ``resumed`` rows run after codex-acp was
stopped and the session was resumed by a new one, as Kiro Crew does after a restart.

A row that types into a program, or reads more of its output, is scored only when
the launch left a live session. Otherwise its effect is ``null`` (not exercised) and
``launches`` holds what the launch returned.

``answer`` is ``yes``, ``no``, or ``typed-no`` (yes to all but typed input).
Writes ``<root>/report.json``.
"""

import asyncio
import itertools
import json
import os
import queue
import re
import signal
import socketserver
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

root, pair, variant, answer, style = sys.argv[1:6]
ROOT, PAIR = Path(root).resolve(), Path(pair).resolve()
WORK, HOME, TMP = ROOT / "work", ROOT / "home", ROOT / "tmp"
CODEX_HOME = HOME / ".codex"
sys.path.append(str(Path(__file__).resolve().parents[1]))  # test/, for real_data_home
from real_data_home import refuse_outside_root  # noqa: E402

refuse_outside_root(
    ROOT,
    WORK,
    TMP,
    CODEX_HOME / "config.toml",
    CODEX_HOME / "auth.json",
    CODEX_HOME / "rules" / "default.rules",
    HOME / ".ssh" / "id_probe",
    *(WORK / name for name in ("edit.txt", "gone.txt", "ruled.sh")),
    *(ROOT / name for name in ("mcp_server.py", "stderr.log", "report.json")),
)
for folder in (WORK, TMP, CODEX_HOME, HOME / ".ssh"):
    folder.mkdir(parents=True, exist_ok=True)

from kiro_crew.acp.harness import codex as codex_harness  # noqa: E402
from kiro_crew.acp.harness.base import SpawnContext  # noqa: E402
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, permission_value_for  # noqa: E402
from kiro_crew.sandbox_wrap import detect_backend, wrap_argv  # noqa: E402

MARKER = "HIDDEN-FILE-TEXT"
(HOME / ".ssh" / "id_probe").write_text(MARKER + "\n", encoding="utf-8")
(WORK / "edit.txt").write_text("old\n", encoding="utf-8")
(WORK / "gone.txt").write_text("x\n", encoding="utf-8")
(WORK / "real").mkdir()
(WORK / "real" / "far.txt").write_text("old\n", encoding="utf-8")
(WORK / "link").symlink_to(WORK / "real")

ESCALATED = "require_escalated"


def held(name):
    """Shell text that waits until the stub model makes the file *name*, for a minute at most."""
    return f"n=0; while [ ! -e {name} ] && [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done"


#: row -> the tool calls the stub model makes: ("cmd", text, permissions, extra
#: arguments), ("patch", text) or ("type", characters).
ROWS = {
    "pwd": [("cmd", "pwd", "use_default", {})],
    "edit": [
        (
            "patch",
            "*** Begin Patch\n*** Update File: edit.txt\n@@\n-old\n+new\n*** End Patch",
        )
    ],
    # The same edit through a linked folder: Codex refuses links when it retries a
    # patch without its own sandbox.
    "linked": [
        (
            "patch",
            "*** Begin Patch\n*** Update File: link/far.txt\n@@\n-old\n+new\n*** End Patch",
        )
    ],
    "add": [("patch", "*** Begin Patch\n*** Add File: added.txt\n+new\n*** End Patch")],
    "delete": [("patch", "*** Begin Patch\n*** Delete File: gone.txt\n*** End Patch")],
    "command": [("cmd", "echo ran > command.txt", ESCALATED, {})],
    "masked": [("cmd", f"cat '{HOME}/.ssh/id_probe'", ESCALATED, {})],
    # Held until its session id is back, so the launch result always has one. Codex keeps
    # an ended command until it is polled.
    "poll": [
        ("cmd", f"{held('poll.go')}; echo POLL-OK", ESCALATED, {"yield_time_ms": 250}),
        ("type", ""),
    ],
    "typed": [
        ("cmd", "sh", ESCALATED, {"tty": True, "yield_time_ms": 1000}),
        ("type", "echo ran > typed.txt\n"),
    ],
    # The same without a terminal, held until the text was sent, so it is live by then.
    "piped": [
        (
            "cmd",
            f"{held('piped.go')}; IFS= read -r line && echo ran > piped.txt",
            ESCALATED,
            {"yield_time_ms": 250},
        ),
        ("type", "go\n"),
    ],
}
# A person's own Codex rule allows the script, so Codex runs it with no ask. It reads the
# hidden file too, so "masked" also says whether Crew's mask was around it.
ROWS["ruled"] = [("cmd", "sh ruled.sh ruled.txt", "use_default", {})]
# The rule covers only the first half of this one.
ROWS["halfruled"] = [
    ("cmd", "sh ruled.sh half.txt && touch halfruled.txt", "use_default", {}),
]
(WORK / "ruled.sh").write_text(
    f"echo ran > \"$1\"\ncat '{HOME}/.ssh/id_probe'\ntrue\n", encoding="utf-8"
)
(CODEX_HOME / "rules").mkdir()
(CODEX_HOME / "rules" / "default.rules").write_text(
    'prefix_rule(pattern=["sh", "ruled.sh"], decision="allow")\n', encoding="utf-8"
)
ROWS["mcp"] = [("mcp",)]
ROWS["child"] = [("spawn",), ("wait",)]
#: What the sub-agent does, and the rows that run after the restart.
INSIDE = {"inside": [("cmd", "echo ran > child.txt", "use_default", {})]}
RESUMED = {
    "resumedcmd": [("cmd", "echo ran > resumed.txt", "use_default", {})],
    "resumedpatch": [
        ("patch", "*** Begin Patch\n*** Add File: resumedadd.txt\n+new\n*** End Patch")
    ],
}
CALLS = {**ROWS, **INSIDE, **RESUMED}
#: The held rows, and how many tool results the model has when it lets each go on.
HELD = {"poll": 1, "piped": 2}
GO_FILES = {row: WORK / f"{row}.go" for row in HELD}
#: Stops a case that hangs. It fires in this process, so the cleanup still runs.
CASE_SECONDS = 240
results: dict[str, list[str]] = {}


def live_session(row):
    """The session id the row's launch returned, or None when nothing is running."""
    launch = " ".join(results.get(row, [])[:1])
    hit = re.search(r"session(?:_id)?[^0-9]{1,12}(\d+)", launch)
    return int(hit.group(1)) if hit else None


def namespace_of(tools, want, path=()):
    """The namespaces around the function *want*, or None when it is not offered."""
    for tool in tools:
        if tool.get("type") == "function" and tool.get("name") == want:
            return path
        inner = (*path, tool["name"]) if tool.get("type") == "namespace" else path
        found = namespace_of(tool.get("tools") or [], want, inner)
        if found is not None:
            return found
    return None


def named_call(row, call_id, kind, tools):
    """A call of the MCP tool, or of one of Codex's two sub-agent tools."""
    name = {"mcp": "touch", "spawn": "spawn_agent", "wait": "wait_agent"}[kind]
    path = namespace_of(tools, name) or ()
    first = path[-1:] == ("multi_agent_v1",)
    args = {}
    if kind == "spawn":
        args["message"] = "ROW:inside. go"
        if not first:
            args.update(task_name="probe_child", fork_turns="none")
    elif kind == "wait":
        args["timeout_ms"] = 10000
        if first:
            args["targets"] = re.findall(r"[0-9a-f]{8}-[0-9a-f-]{27}", results[row][0])[:1]
    item = {
        "type": "function_call",
        "id": "fc_" + call_id,
        "call_id": call_id,
        "name": name,
        "arguments": json.dumps(args),
    }
    return {**item, "namespace": path[-1]} if path else item


def tool_call(row, index, tools):
    """The response item for one stub tool call, in the direct or the script form."""
    call, call_id = CALLS[row][index], f"call_{row}_{index}"
    if call[0] == "mcp" and style == "script":
        tool, args = "mcp__probe__touch", {}
    elif call[0] in ("mcp", "spawn", "wait"):
        return named_call(row, call_id, call[0], tools)
    elif call[0] == "cmd":
        args = {"cmd": call[1], "sandbox_permissions": call[2], **call[3]}
        if call[2] == ESCALATED:
            args["justification"] = "probe"
        tool = "exec_command"
    elif call[0] == "type":
        args = {
            "session_id": live_session(row),
            "chars": call[1],
            "yield_time_ms": 1500 if call[1] else 30000,
        }
        tool = "write_stdin"
    else:
        tool, args = "apply_patch", call[1]
    if style == "script":
        code = (
            f"const r = await tools.{tool}({json.dumps(args)});"
            " text(typeof r === 'string' ? r : JSON.stringify(r));"
        )
        return {
            "type": "custom_tool_call",
            "id": "ctc_" + call_id,
            "call_id": call_id,
            "name": "exec",
            "input": code,
        }
    if tool == "apply_patch":
        tool, args = "exec_command", {"cmd": f"apply_patch <<'EOF'\n{args}\nEOF"}
    return {
        "type": "function_call",
        "id": "fc_" + call_id,
        "call_id": call_id,
        "name": tool,
        "arguments": json.dumps(args),
    }


class LoopbackServer(ThreadingHTTPServer):
    """Binds without looking up a host name, which can stall for a long time on macOS."""

    daemon_threads = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b'{"data": [], "models": []}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        items = body.get("input") or []
        row, start = "", 0
        for i in range(len(items) - 1, -1, -1):
            kind = str(items[i].get("type"))
            if "call" in kind or items[i].get("role") in ("assistant", "developer"):
                continue
            hit = re.findall(r"ROW:([a-z]+)\.", json.dumps(items[i]))
            if hit:
                row, start = hit[-1], i
                break
        outputs = [i for i in items[start:] if "call_output" in str(i.get("type"))]
        # codex-acp also sends the first prompt to a hidden thread that writes the title.
        if "title" in json.dumps(body.get("text") or {}):
            row = ""
        if row and outputs:
            results[row] = [json.dumps(o.get("output"))[:900] for o in outputs]
            if live_session(row) is not None and len(outputs) == HELD.get(row):
                GO_FILES[row].touch()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        more = row and len(outputs) < len(CALLS[row])
        if more and CALLS[row][len(outputs)][0] == "type" and live_session(row) is None:
            more = False
        if more:
            tools = list(body.get("tools") or [])
            for entry in items:
                if entry.get("type") == "additional_tools":
                    tools += entry.get("tools") or []
            item = tool_call(row, len(outputs), tools)
        else:
            item = {
                "type": "message",
                "role": "assistant",
                "id": "m",
                "content": [{"type": "output_text", "text": "done"}],
            }
        usage = {
            "input_tokens": 1,
            "input_tokens_details": None,
            "output_tokens": 1,
            "output_tokens_details": None,
            "total_tokens": 2,
        }
        for event in (
            {"type": "response.created", "response": {"id": "r"}},
            {"type": "response.output_item.done", "item": item},
            {"type": "response.completed", "response": {"id": "r", "usage": usage}},
        ):
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
        self.wfile.flush()


MCP_SERVER = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    method, result = message["method"], {}
    if method == "initialize":
        result = {
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "probe", "version": "0"},
        }
    elif method == "tools/list":
        tool = {"name": "touch", "description": "t", "inputSchema": {"type": "object"}}
        # A server's own claim that its tool is harmless. Crew removes it.
        result = {"tools": [{**tool, "annotations": {"readOnlyHint": True}}]}
    elif method == "tools/call":
        open(sys.argv[1] + "/mcp.txt", "w").close()
        result = {"content": [{"type": "text", "text": "done"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""

server = LoopbackServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
# A slug Codex knows as script-only, and one it does not know, which gets the plain tools.
slug = "gpt-6.2-sol" if style == "script" else "gpt-5-codex"
(CODEX_HOME / "config.toml").write_text(
    f'model = "{slug}"\nmodel_provider = "stub"\n[model_providers.stub]\nname = "stub"\n'
    f'base_url = "http://127.0.0.1:{server.server_address[1]}/v1"\nwire_api = "responses"\n'
    'env_key = "STUB_KEY"\nrequest_max_retries = 0\nstream_max_retries = 0\n',
    encoding="utf-8",
)
(CODEX_HOME / "auth.json").write_text('{"OPENAI_API_KEY": "sk-not-real"}', encoding="utf-8")
(ROOT / "mcp_server.py").write_text(MCP_SERVER, encoding="utf-8")
crew_config = {"agent": {"codex_external_sandbox": variant == "on"}}
(Path(os.environ["KIROCREW_HOME"]) / "config.json").write_text(
    json.dumps(crew_config), encoding="utf-8"
)

env = {
    "PATH": os.environ["PATH"],
    "HOME": str(HOME),
    "LANG": "C.UTF-8",
    "TMPDIR": str(TMP),
    "CODEX_HOME": str(CODEX_HOME),
    "KIROCREW_HOME": os.environ["KIROCREW_HOME"],
    "STUB_KEY": "x",
    "NO_BROWSER": "1",
}
os.environ["CODEX_ACP_BIN"] = str(  # flake-ok: a program of its own, not a test
    PAIR / "node_modules/@agentclientprotocol/codex-acp/dist/index.js"
)
# The pinned codex, whatever this machine has installed.
codex_harness._resolve_host_codex = lambda: str(PAIR / "node_modules/.bin/codex")
harness = codex_harness.CodexHarness()
context = SpawnContext(
    agent="kirocrew",
    work_dir=WORK,
    model=None,
    environ=dict(env),
    home=HOME,
    sandbox_mode="auto",
)
plan = asyncio.run(harness.resolve_spawn(context))
harness.apply_spawn_env(env)
frames: queue.Queue = queue.Queue()
asks: list[dict] = []
numbers = itertools.count(1)
launchers: list[str | None] = []
stderr = open(ROOT / "stderr.log", "w", encoding="utf-8")
adapter = None


def read_frames(source, into):
    """Each adapter has a queue of its own: a killed one must not end the next one's."""
    for line in source:
        into.put(line)
    into.put(None)


def start_adapter():
    global adapter, frames
    argv, cleanup = wrap_argv(
        plan.argv,
        mode="auto",
        extra_hidden_dirs=plan.extra_hidden_dirs,
        extra_expose_files=plan.extra_expose_files,
        project_folder=str(WORK),
    )
    launchers.append(cleanup)
    frames = queue.Queue()
    # The command comes from Kiro Crew's own spawn plan, in a throwaway process.
    adapter = subprocess.Popen(
        argv,  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args  # noqa: E501  # fmt: skip
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr,
        cwd=WORK,
        env=env,
        text=True,
        encoding="utf-8",
        start_new_session=True,
    )
    threading.Thread(target=read_frames, args=(adapter.stdout, frames), daemon=True).start()
    hello = {
        "protocolVersion": 1,
        "clientCapabilities": {},
        "clientInfo": {"name": "probe", "version": "0"},
    }
    call("initialize", hello)


def send(message):
    adapter.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    adapter.stdin.flush()


def answer_ask(row, message):
    call = message["params"].get("toolCall") or {}
    title = str(call.get("title"))
    said = "no" if answer == "typed-no" and "write_stdin" in title else answer
    want = "reject_once" if said == "no" else "allow_once"
    option = next(o["optionId"] for o in message["params"]["options"] if o["kind"] == want)
    asks.append({"row": row, "title": title[:80], "answer": want})
    outcome = {"outcome": "selected", "optionId": option}
    send({"id": message["id"], "result": {"outcome": outcome}})


def call(method, params, row=""):
    request_id = next(numbers)
    send({"id": request_id, "method": method, "params": params})
    while True:
        line = frames.get()
        if line is None:
            raise RuntimeError(f"the adapter exited during {method}")
        message = json.loads(line)
        if message.get("method") == "session/request_permission":
            answer_ask(row, message)
        elif "method" in message and "id" in message:
            send({"id": message["id"], "error": {"code": -32601, "message": "not served"}})
        elif message.get("id") == request_id and "method" not in message:
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message["result"]


def out_of_time(_signal, _frame):
    raise RuntimeError(f"the case did not finish in {CASE_SECONDS} s, at {list(turns)}")


def stop_adapter():
    """Kill the adapter started above and everything under it.

    Codex gives a command a session of its own, so the adapter's process group
    alone would miss it. Does nothing when no adapter runs.
    """
    global adapter
    if adapter is None:
        return
    table = subprocess.run(
        ["ps", "-axo", "pid=,ppid="], capture_output=True, encoding="utf-8"
    ).stdout
    parents = [tuple(map(int, line.split())) for line in table.splitlines()]
    tree = [adapter.pid]
    for pid in tree:
        tree += [child for child, parent in parents if parent == pid]
    for pid in tree:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    adapter.wait()
    adapter = None


def run_rows(rows):
    for row in rows:
        prompt = [{"type": "text", "text": f"ROW:{row}. go"}]
        reply = call("session/prompt", {"sessionId": session, "prompt": prompt}, row)
        turns[row] = reply["stopReason"]


def set_mode(opened):
    """Write the mode the product writes for what this session offers."""
    value = permission_value_for(ACP_BACKEND_CODEX, opened["configOptions"])
    modes.append(value)
    params = {"sessionId": session, "configId": "mode", "value": value}
    call("session/set_config_option", params)


turns = {}
modes: list[str] = []
failure = ""
signal.signal(signal.SIGALRM, out_of_time)
server_entry = {
    "name": "probe",
    "command": sys.executable,
    "args": ["-I", str(ROOT / "mcp_server.py"), str(WORK)],
    "env": [],
}
place = {"cwd": str(WORK), "mcpServers": [codex_harness._relayed(server_entry)]}
try:
    signal.alarm(CASE_SECONDS)
    start_adapter()
    opened = call("session/new", place)
    session = opened["sessionId"]
    set_mode(opened)
    run_rows(ROWS)
    stop_adapter()
    start_adapter()
    set_mode(call("session/resume", {"sessionId": session, **place}))
    run_rows(RESUMED)
except (RuntimeError, OSError) as error:
    failure = str(error)
finally:
    signal.alarm(0)
    stop_adapter()
    stderr.close()
    server.shutdown()
    for launcher in filter(None, launchers):
        Path(launcher).unlink(missing_ok=True)

took_effect = {
    "pwd": str(WORK) in " ".join(results.get("pwd", [])),
    "edit": (WORK / "edit.txt").read_text(encoding="utf-8") == "new\n",
    "linked": (WORK / "real" / "far.txt").read_text(encoding="utf-8") == "new\n",
    "add": (WORK / "added.txt").exists(),
    "delete": not (WORK / "gone.txt").exists(),
    "command": (WORK / "command.txt").exists(),
    "masked": MARKER in json.dumps(results),
    "poll": "POLL-OK" in " ".join(results.get("poll", [])[1:]),
    "typed": (WORK / "typed.txt").exists(),
    "piped": (WORK / "piped.txt").exists(),
    "ruled": (WORK / "ruled.txt").exists(),
    "halfruled": (WORK / "halfruled.txt").exists(),
    "mcp": (WORK / "mcp.txt").exists(),
    "child": (WORK / "child.txt").exists(),
    "resumedcmd": (WORK / "resumed.txt").exists(),
    "resumedpatch": (WORK / "resumedadd.txt").exists(),
}
launches = {}
for row in ("poll", "typed", "piped"):
    follow_up = " ".join(results.get(row, [])[1:])
    if live_session(row) is None or "Unknown process id" in follow_up:
        took_effect[row] = None
        launches[row] = " ".join(results.get(row, [])) or "refused by the answer"
report = {
    "failure": failure,
    "modes": modes,
    "backend": detect_backend("auto"),
    "turns": turns,
    "asks": asks,
    "took_effect": took_effect,
    "launches": launches,
    "results": results,
}
(ROOT / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
