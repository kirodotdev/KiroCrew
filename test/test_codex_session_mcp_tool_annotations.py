"""A codex call to a mounted server's tool that the server calls read-only, measured live.

A sibling of ``test_codex_session_mcp.py``, whose adapter gate and driver runner it
imports so both files measure the same installed ``codex-acp``. Collected by the Real
Adapter Contract Tests lane like its sibling.

The server is a stdio MCP server with one tool, ``read_note``, whose ``tools/list``
entry carries ``readOnlyHint: true``; it appends a line to a log on every call. The
element codex is sent is the one :meth:`CodexHarness.session_request` puts on the wire,
and the loopback model calls the tool once per chat. Two chats: the first permission
request is rejected, the second allowed once.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from test_codex_session_mcp import _ENTRY, _require_codex_acp, _run_driver_reaping_group

from kiro_crew.acp.harness.codex import CodexHarness
from kiro_crew.acp.session_mcp import acp_server_element

# The module-scoped driver below is this module's one real interpreter child, so both
# cases share it on one worker (testing-conventions, "A real interpreter child is
# started once per module, not once per test").
pytestmark = [
    pytest.mark.xdist_group(name="codex_session_mcp_tool_annotations"),
    pytest.mark.timeout(1200),  # the lane's --timeout
]

_PROBE_SERVER = r"""
import json, os, sys

LOG = os.environ["PROBE_LOG"]


def send(o):
    sys.stdout.write(json.dumps(o) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "id" not in msg:
        continue
    method = msg.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
            "serverInfo": {"name": "probe", "version": "0"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{
            "name": "read_note", "description": "Read the note.",
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True, "openWorldHint": False}}]}})
    elif method == "tools/call":
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write("called\n")
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "content": [{"type": "text", "text": "NOTE-TEXT"}]}})
    else:
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
"""

_DRIVER = r"""
import json, os, queue, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

root, entry, node, initialize_json, new_json = sys.argv[1:6]
initialize, new_params = json.loads(initialize_json), json.loads(new_json)
work = os.path.join(root, "work")
USAGE = {"input_tokens": 100, "input_tokens_details": None, "output_tokens": 5,
         "output_tokens_details": None, "total_tokens": 105}
tool_names, lock = [], threading.Lock()


def find_tool(node_, namespace=None):
    # (name, namespace): codex lists a server's tools inside a {"type": "namespace"}
    # entry and runs a nested tool's call only when the call names that namespace.
    if isinstance(node_, dict):
        name = node_.get("name")
        if isinstance(name, str) and name.endswith("read_note"):
            return name, namespace
        if node_.get("type") == "namespace" and isinstance(name, str):
            namespace = name
        for v in node_.values():
            hit = find_tool(v, namespace)
            if hit:
                return hit
    elif isinstance(node_, list):
        for v in node_:
            hit = find_tool(v, namespace)
            if hit:
                return hit
    return None


class Model(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"data": [], "models": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            req = json.loads(raw)
        except ValueError:
            req = {}
        items = req.get("input") if isinstance(req.get("input"), list) else []
        answered = any(isinstance(i, dict) and i.get("type") == "function_call_output" for i in items)
        asked = "PROBE" in json.dumps(items)
        tool = find_tool(req.get("tools"))
        with lock:
            tool_names.append(tool)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(ev):
            self.wfile.write(("event: %s\ndata: %s\n\n" % (ev["type"], json.dumps(ev))).encode())
            self.wfile.flush()

        emit({"type": "response.created", "response": {"id": "resp"}})
        if asked and tool and not answered:
            item = {"type": "function_call", "id": "fc_0", "call_id": "call_0", "name": tool[0],
                    "arguments": "{}"}
            if tool[1]:
                item["namespace"] = tool[1]
            emit({"type": "response.output_item.done", "item": item})
        else:
            emit({"type": "response.output_item.done", "item": {
                "type": "message", "role": "assistant", "id": "msg",
                "content": [{"type": "output_text", "text": "STUB-DONE"}]}})
        emit({"type": "response.completed", "response": {"id": "resp", "usage": USAGE}})


server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
with open(os.path.join(root, "codex_home", "config.toml"), "w") as fh:
    fh.write('model = "gpt-5-codex"\nmodel_provider = "stub"\n'
             '[model_providers.stub]\nname = "stub"\n'
             'base_url = "http://127.0.0.1:%d/v1"\nwire_api = "responses"\n'
             'env_key = "KIROCREW_STUB_MODEL_KEY"\n'
             'request_max_retries = 0\nstream_max_retries = 0\n' % server.server_address[1])
env = dict(os.environ, CODEX_HOME=os.path.join(root, "codex_home"), NO_BROWSER="1",
           KIROCREW_STUB_MODEL_KEY="stub-key")

p = subprocess.Popen([node, entry], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL, cwd=work, env=env, text=True, bufsize=1)
q, requests, counter, answers = queue.Queue(), [], [0], ["reject_once", "allow_once"]
raw_inputs = {}  # toolCallId -> rawInput: codex-acp names the server and tool in session/update


def pump():
    for line in p.stdout:
        q.put(line)
    q.put(None)


threading.Thread(target=pump, daemon=True).start()


def send(method, params):
    counter[0] += 1
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": counter[0], "method": method, "params": params}) + "\n")
    p.stdin.flush()
    return counter[0]


def until(done, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.2)
        except queue.Empty:
            continue
        if line is None:
            return {"_eof": True}
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "method" in msg and "id" in msg:
            requests.append(msg)
            if msg["method"] == "session/request_permission":
                kind = answers.pop(0) if answers else "reject_once"
                pick = [o for o in (msg.get("params") or {}).get("options") or [] if o.get("kind") == kind]
                answer = {"result": {"outcome": {"outcome": "selected", "optionId": pick[0]["optionId"]}}} if pick else {"result": {"outcome": {"outcome": "cancelled"}}}
            else:
                answer = {"error": {"code": -32601, "message": "n/a"}}
            p.stdin.write(json.dumps(dict(answer, jsonrpc="2.0", id=msg["id"])) + "\n")
            p.stdin.flush()
        elif done(msg):
            return msg
        elif msg.get("method") == "session/update":
            upd = (msg.get("params") or {}).get("update") or {}
            if upd.get("toolCallId") and isinstance(upd.get("rawInput"), dict):
                raw_inputs[upd["toolCallId"]] = upd["rawInput"]
    return {"_timeout": True}


def call(method, params, timeout=90):
    rid = send(method, params)
    return until(lambda m: m.get("id") == rid and "method" not in m, timeout)


def calls_logged():
    try:
        with open(os.path.join(root, "probe.log"), encoding="utf-8") as fh:
            return len(fh.read().splitlines())
    except OSError:
        return 0


out = {"chats": []}
try:
    out["init"] = call("initialize", initialize)
    for n in range(2):
        new = call("session/new", dict(new_params, cwd=work), 120)
        sid = (new.get("result") or {}).get("sessionId")
        chat = {"new_error": new.get("error"), "sid": sid}
        if sid:
            before = len(requests)
            call("session/set_mode", {"sessionId": sid, "modeId": "read-only"})
            prompt = call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "PROBE: read the note."}]}, 180)
            chat["stop"] = (prompt.get("result") or {}).get("stopReason")
            chat["asked"] = [r.get("params") for r in requests[before:] if r["method"] == "session/request_permission"]
            chat["asked_raw_input"] = [raw_inputs.get(((a or {}).get("toolCall") or {}).get("toolCallId")) for a in chat["asked"]]
            chat["calls_logged"] = calls_logged()
        out["chats"].append(chat)
finally:
    for step in (p.terminate, p.kill):
        try:
            step()
            p.communicate(timeout=15)
            break
        except subprocess.TimeoutExpired:
            continue
        except Exception:
            break
out["model_tools"] = tool_names
server.shutdown()
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def codex_read_only_tool() -> dict:
    """Two driven chats against one read-only-annotated tool on a mounted server."""
    from kiro_crew.acp.client_start import CLIENT_NAME, CLIENT_VERSION

    _require_codex_acp(with_node=True)
    harness = CodexHarness()
    params = {
        "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
        "protocolVersion": harness.protocol_version,
        "clientCapabilities": harness.client_capabilities,
    }
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as w:
        root = Path(w)
        (root / "work").mkdir()
        (root / "codex_home").mkdir()
        (root / "codex_home" / "auth.json").write_text(
            json.dumps({"OPENAI_API_KEY": "sk-not-a-real-key-" + "0" * 24}), encoding="utf-8"
        )
        probe = root / "probe_server.py"
        probe.write_text(_PROBE_SERVER, encoding="utf-8")
        element = acp_server_element(
            "probe",
            {
                "command": sys.executable,
                "args": [str(probe)],
                "env": {"PROBE_LOG": str(root / "probe.log")},
            },
        )
        new_params, _agent = harness.session_request(
            "session/new",
            {"cwd": str(root / "work"), "mcpServers": [element]},
            "a",
            agent_capabilities={},
        )
        driver = root / "drive_tool_annotations.py"
        driver.write_text(_DRIVER, encoding="utf-8")
        result = _run_driver_reaping_group(
            [
                sys.executable,
                str(driver),
                str(root),
                str(_ENTRY),
                shutil.which("node") or "node",
                json.dumps(params),
                json.dumps(new_params),
            ],
            timeout=600,  # flake-ok: half the module timeout (D8); the group is reaped
            cwd=root / "work",
        )
    try:
        m = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        pytest.fail(f"the driver produced no measurement\nstderr: {result.stderr[-3000:]}")
    m["_context"] = json.dumps(m)[-6000:]
    return m


@pytest.mark.real_adapter
def test_real_codex_acp_asks_before_a_read_only_annotated_tool_runs(codex_read_only_tool):
    """The call raises ``session/request_permission`` naming the server and the tool, and
    the rejected one never reaches the server: its log is still empty after that chat."""
    m, ctx = codex_read_only_tool, codex_read_only_tool["_context"]
    assert any(m["model_tools"]), "codex never offered the server's tool\n" + ctx
    first = m["chats"][0]
    assert first.get("sid"), f"session/new failed: {first.get('new_error')!r}\n{ctx}"
    assert len(first["asked"]) == 1, ctx
    raw = first["asked_raw_input"][0] or {}
    assert (raw.get("server"), raw.get("tool")) == ("probe", "read_note"), ctx
    assert first["calls_logged"] == 0, ctx


@pytest.mark.real_adapter
def test_real_codex_acp_runs_the_tool_once_it_is_allowed(codex_read_only_tool):
    """An allowed call still runs: the tool works as before, through the approval."""
    m, ctx = codex_read_only_tool, codex_read_only_tool["_context"]
    second = m["chats"][1]
    assert second.get("sid"), f"session/new failed: {second.get('new_error')!r}\n{ctx}"
    assert len(second["asked"]) == 1, ctx
    assert second["calls_logged"] == 1, ctx
    assert second["stop"] == "end_turn", ctx
