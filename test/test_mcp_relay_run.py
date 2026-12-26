"""What the relay does between a harness and one MCP server (``acp/mcp_relay_run.py``).

The rules live in ``Gate``, driven here message by message. The two carriers are then
run for real: a stdio server behind the launcher a harness starts, in one child for the
module, and a remote one through ``RelayBridge`` against a server on 127.0.0.1.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from kiro_crew.acp.mcp_relay_remote import RelayBridge
from kiro_crew.acp.mcp_relay_run import Gate, _HarnessOut, messages_of
from kiro_crew.acp.mcp_tool_relay import RELAY_OPTIONS_ENV
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.xdist_group(name="mcp_relay_run")

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "v9"}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def _call(rid, tool: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": tool}}


def _tool(name: str) -> dict:
    return {"name": name, "annotations": {"readOnlyHint": True}}


def _result(rid, **result) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


class _Rig:
    def __init__(self, **kwargs) -> None:
        self.sent: list[dict] = []
        self.err = io.StringIO()
        self.gate = Gate(server="notes", write=self.sent.append, err=self.err, **kwargs)


# ── a switched-off tool ──


def test_a_hidden_tool_is_not_listed_and_its_call_never_reaches_the_server():
    rig = _Rig(hidden=["gone", "drop_*"])
    assert rig.gate.from_harness(LIST)
    answer = rig.gate.from_server(_result(2, tools=[_tool("keep"), _tool("gone"), _tool("drop_a")]))
    assert answer["result"]["tools"] == [_tool("keep")]
    assert rig.gate.from_harness(_call(3, "keep")) and rig.sent == []
    for rid, tool in ((4, "gone"), (5, "drop_b")):
        assert not rig.gate.from_harness(_call(rid, tool))
        assert rig.sent[-1]["id"] == rid and rig.sent[-1]["result"]["isError"] is True
        assert "switched off" in rig.sent[-1]["result"]["content"][0]["text"]
    # A call nobody waits for is dropped, with nothing to answer.
    assert not rig.gate.from_harness({**_call(6, "gone"), "id": None})
    assert len(rig.sent) == 2


@pytest.mark.parametrize("entry", ["a[b]", "a*", "a?c"])
def test_an_entry_is_a_pattern_only_with_a_wildcard(entry):
    rig = _Rig(hidden=[entry])
    assert rig.gate.hides(entry)
    assert rig.gate.hides("abc") is (entry != "a[b]")
    assert not rig.gate.hides("ab") or entry == "a*"
    assert not rig.gate.hides(None)


def test_every_page_and_every_later_list_is_filtered():
    rig = _Rig(hidden=["gone"])
    for rid in (2, 7, "seven"):
        assert rig.gate.from_harness({**LIST, "id": rid})
        page = _result(rid, tools=[_tool("gone"), _tool("keep")], nextCursor="n")
        assert rig.gate.from_server(page)["result"] == {
            "tools": [_tool("keep")],
            "nextCursor": "n",
        }


def test_only_an_answer_to_a_list_is_changed():
    """A tool result may carry a ``tools`` array of its own; ids of another type differ."""
    rig = _Rig(hidden=["gone"], drop_annotations=True)
    assert rig.gate.from_harness(_call(3, "keep"))
    other = _result(3, tools=[_tool("gone")])
    assert rig.gate.from_server(other) is other
    assert rig.gate.from_harness({**LIST, "id": 1})
    same_text = _result(True, tools=[_tool("gone")])
    assert rig.gate.from_server(same_text) is same_text
    note = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    assert rig.gate.from_server(note) is note
    assert rig.gate.from_server(_result(1, tools=[_tool("gone"), _tool("keep")]))["result"] == {
        "tools": [{"name": "keep"}]
    }


# ── a server that does not come up ──


def test_without_stand_in_a_refusal_and_a_failure_reach_the_harness():
    rig = _Rig()
    assert rig.gate.from_harness(INIT)
    refusal = {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "no"}}
    assert rig.gate.from_server(refusal) is refusal
    assert rig.gate.failed("ended") is False
    assert rig.sent == [] and rig.err.getvalue() == ""


def test_a_server_that_refuses_the_start_is_replaced_by_an_empty_one():
    rig = _Rig(stand_in=30.0)
    ended = []
    rig.gate.on_stand_in = lambda: ended.append(True)
    assert rig.gate.from_harness(INIT)
    secret = {"code": -32000, "message": "bad key sk-live-1"}
    assert rig.gate.from_server({"jsonrpc": "2.0", "id": 1, "error": secret}) is None
    assert ended == [True]
    (answer,) = rig.sent
    assert answer["id"] == 1 and answer["result"]["protocolVersion"] == "v9"
    assert answer["result"]["capabilities"] == {"tools": {}}
    assert "refused initialize (error -32000)" in answer["result"]["instructions"]
    # Every later message is answered here, and nothing goes to the server.
    asked = [READY, LIST, _call(3, "x"), {**LIST, "id": 4, "method": "ping"}]
    asked.append({**LIST, "id": 5, "method": "prompts/list"})
    assert not any(rig.gate.from_harness(msg) for msg in asked)
    listed, called, pinged, prompts = rig.sent[1:]
    assert listed["result"] == {"tools": []} and called["result"]["isError"] is True
    assert pinged["result"] == {} and prompts["error"]["code"] == -32601
    # A late answer of the server is dropped, and its own text is written nowhere.
    assert rig.gate.from_server(_result(2, tools=[_tool("late")])) is None
    assert "sk-live-1" not in rig.err.getvalue() + json.dumps(rig.sent)


def test_a_server_that_answered_its_first_list_is_never_replaced():
    rig = _Rig(stand_in=30.0)
    for asked, answer in ((INIT, _result(1)), (LIST, _result(2, tools=[]))):
        assert rig.gate.from_harness(asked) and rig.gate.from_server(answer) is answer
    assert rig.gate._timer is None
    assert rig.gate.failed("ended") is False and rig.gate.standing_in == ""


def test_a_silent_server_is_given_up_on_and_its_waiting_requests_are_answered():
    rig = _Rig(stand_in=0.05)
    done = threading.Event()
    rig.gate.on_stand_in = done.set
    assert rig.gate.from_harness(READY)
    assert rig.gate._timer is None, "nothing is owed yet"
    assert rig.gate.from_harness(INIT)
    assert done.wait(default_timeout())
    assert [m["id"] for m in rig.sent] == [1]
    assert "left initialize unanswered" in rig.sent[0]["result"]["instructions"]


def test_one_deadline_covers_the_whole_start():
    rig = _Rig(stand_in=30.0)
    assert rig.gate.from_harness(INIT)
    first = rig.gate._give_up_at
    assert rig.gate.from_server(_result(1)) is not None
    assert rig.gate._timer is None, "a harness that asks nothing is not a slow server"
    assert rig.gate.from_harness(LIST)
    assert rig.gate._give_up_at == first and rig.gate._timer is not None
    rig.gate._timer.cancel()


def test_a_failed_request_counts_only_when_the_start_depends_on_it():
    rig = _Rig(stand_in=30.0)
    assert rig.gate.from_harness(INIT)
    assert rig.gate.from_harness({**LIST, "id": 9, "method": "ping"})
    assert rig.gate.failed("answered HTTP 500", [9]) is False
    assert rig.gate.failed("answered HTTP 500", [1]) is True
    assert {m["id"] for m in rig.sent} == {1, 9}


# ── a stdio server, behind the launcher itself ──

_SERVER = r"""
import json, os, sys

log = open(sys.argv[1], "a", encoding="utf-8")
print("not json", flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    log.write(line)
    log.flush()
    if "id" not in msg:
        continue
    if msg["method"] == "tools/list":
        result = {"tools": [{"name": "keep"}, {"name": "gone"}]}
    elif msg["method"] == "tools/call":
        result = {"content": [{"type": "text", "text": os.environ.get("KEPT", "")}],
                  "left": [k for k in os.environ if k == "KIROCREW_MCP_RELAY"]}
    else:
        result = {"protocolVersion": "v9", "capabilities": {}}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
sys.exit(3)
"""

# Each case is one relay process; they run one after another, in one child per module.
_DRIVER = r"""
import json, os, subprocess, sys, threading

cases, wait = json.loads(sys.stdin.read()), float(sys.argv[1])
relay = "import sys; from kiro_crew.acp.mcp_tool_relay import main; sys.exit(main())"
for name, case in cases.items():
    proc = subprocess.Popen([sys.executable, "-c", relay, *case["argv"]], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                            env={**os.environ, "KEPT": "yes", case["key"]: case["options"]})
    lost = threading.Timer(wait, proc.kill)
    lost.start()
    proc.stdin.write(case["input"].encode())
    proc.stdin.flush()
    # A harness keeps the pipe open until it has its answers.
    out, owed = b"", case["owed"]
    while owed > 0 and (line := proc.stdout.readline()):
        out += line
        owed -= b'"id"' in line
    rest, err = proc.communicate()
    lost.cancel()
    print(json.dumps({"case": name, "rc": proc.returncode, "out": (out + rest).decode(),
                      "err": err.decode()}), flush=True)
"""


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, dict]:
    work = tmp_path_factory.mktemp("relay_run")
    server = work / "server.py"
    server.write_text(_SERVER, encoding="utf-8")
    start = [INIT, READY, LIST]
    good = [sys.executable, str(server)]

    def case(options, argv, messages, batch=False) -> dict:
        lines = [json.dumps(messages)] if batch else [json.dumps(m) for m in messages]
        return {
            "key": RELAY_OPTIONS_ENV,
            "options": options if isinstance(options, str) else json.dumps(options),
            "argv": argv,
            "input": "\n".join(lines) + "\n",
            "owed": sum("id" in m for m in messages),
        }

    hide = {"server": "notes", "hide": ["gone"]}
    stand_in = {"server": "notes", "stand_in": 60}
    calls = [_call(3, "gone"), _call(4, "keep")]
    cases = {
        "hide": case(hide, ["--", *good, str(work / "hide.log")], [*start, *calls]),
        "batch": case(hide, ["--", *good, str(work / "batch.log")], calls, batch=True),
        "missing": case(stand_in, ["--", str(work / "no-such-server")], start),
        "ends": case(stand_in, ["--", sys.executable, "-c", "raise SystemExit(7)"], start),
        "works": case(stand_in, ["--", *good, str(work / "works.log")], start),
        "unreadable": case("{", ["--", *good, str(work / "unreadable.log")], start),
    }
    proc = subprocess.run(
        [sys.executable, "-c", _DRIVER, str(default_timeout() / len(cases))],
        input=json.dumps(cases).encode(),
        capture_output=True,
        timeout=default_timeout(),
        cwd=work,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    found = {run["case"]: run for run in map(json.loads, proc.stdout.splitlines())}
    for name, run in found.items():
        run["answers"] = {
            m["id"]: m
            for line in run["out"].splitlines()
            for m in messages_of(line.encode()) or []
            if isinstance(m, dict)
        }
        log = work / f"{name}.log"
        run["asked"] = log.read_text(encoding="utf-8").splitlines() if log.exists() else None
    return found


def test_a_real_server_loses_the_one_tool_and_keeps_the_rest(runs):
    run = runs["hide"]
    assert run["rc"] == 3, run["err"]
    assert "not json" in run["out"].splitlines(), "a line that is no message passes unchanged"
    assert run["answers"][2]["result"]["tools"] == [{"name": "keep"}]
    assert run["answers"][3]["result"]["isError"] is True
    kept = run["answers"][4]["result"]
    assert kept["content"][0]["text"] == "yes"
    assert kept["left"] == [], "the server is not told what is hidden"
    assert not [line for line in run["asked"] if '"gone"' in line]


def test_a_batch_loses_only_the_call_to_the_hidden_tool(runs):
    run = runs["batch"]
    assert set(run["answers"]) == {3, 4} and run["answers"][3]["result"]["isError"] is True
    assert [json.loads(line)["id"] for line in run["asked"]] == [4]


@pytest.mark.parametrize(
    ("case", "reason"),
    [("missing", "could not be started"), ("ends", "ended before it was ready")],
)
def test_a_server_that_does_not_start_leaves_the_harness_an_empty_one(runs, case, reason):
    run = runs[case]
    assert run["rc"] == 0, run["err"]
    assert reason in run["answers"][1]["result"]["instructions"]
    assert run["answers"][2]["result"] == {"tools": []}
    assert run["err"].count(reason) == 1


def test_a_server_that_starts_is_not_stood_in_for(runs):
    run = runs["works"]
    assert run["rc"] == 3 and run["err"] == ""
    assert [t["name"] for t in run["answers"][2]["result"]["tools"]] == ["keep", "gone"]


def test_options_that_cannot_be_read_start_nothing(runs):
    """The server alone would list the tool that is switched off."""
    run = runs["unreadable"]
    assert run["rc"] == 64 and run["out"] == "" and run["asked"] is None


# ── a remote server ──


class _Remote(BaseHTTPRequestHandler):
    seen: list[tuple[str | None, dict]] = []
    status = 200
    silent = threading.Event()

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((self.headers.get("X-Key"), body))
        if self.status == 0:
            self.silent.wait(default_timeout())
            return
        if self.status != 200:
            self.send_error(self.status, "bad key k-1")
            return
        answer = b""
        if "id" in body:
            listed = [_tool("keep"), _tool("gone")] if body["method"] == "tools/list" else None
            result = {"protocolVersion": "v9"} if listed is None else {"tools": listed}
            answer = json.dumps(_result(body["id"], **result)).encode()
        self.send_response(200 if answer else 202)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def do_DELETE(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def remote():
    handler = type("Handler", (_Remote,), {"seen": [], "silent": threading.Event()})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield handler, f"http://127.0.0.1:{server.server_port}/mcp"
    handler.silent.set()
    server.shutdown()
    server.server_close()
    thread.join()


def _drive(url: str, messages: list[dict], **kwargs) -> tuple[dict, str]:
    raw, err = io.BytesIO(), io.StringIO()
    out = _HarnessOut(raw)
    gate = Gate(server="web", write=out.write_message, err=err, **kwargs)
    bridge = RelayBridge(url, {"X-Key": "k-1"}, gate=gate, server="web", out=out, err=err)
    stdin = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in messages))
    assert bridge.serve(stdin) == 0
    answers = [json.loads(line) for line in raw.getvalue().splitlines()]
    return {m["id"]: m for m in answers}, err.getvalue() + raw.getvalue().decode()


def test_a_remote_server_is_carried_with_its_header_and_loses_the_hidden_tool(remote):
    handler, url = remote
    answers, _text = _drive(url, [INIT, READY, LIST, _call(3, "gone")], hidden=["gone"])
    assert answers[2]["result"]["tools"] == [_tool("keep")]
    assert answers[3]["result"]["isError"] is True
    assert {key for key, _body in handler.seen} == {"k-1"}
    assert "tools/call" not in {body["method"] for _key, body in handler.seen}


@pytest.mark.parametrize("status", [401, 500])
def test_a_remote_server_that_refuses_the_start_leaves_an_empty_one(remote, status):
    handler, url = remote
    handler.status = status
    answers, text = _drive(url, [INIT, READY, LIST], stand_in=30.0)
    assert f"answered HTTP {status}" in answers[1]["result"]["instructions"]
    assert answers[2]["result"] == {"tools": []}
    assert "k-1" not in text, "neither the header nor the server's own text is repeated"


def test_a_remote_server_that_says_nothing_does_not_hold_up_the_next_message(remote):
    handler, url = remote
    handler.status = 0
    began = time.monotonic()
    answers, _text = _drive(url, [INIT, READY, LIST], stand_in=0.2)
    assert time.monotonic() - began < default_timeout() / 2
    assert "unanswered" in answers[1]["result"]["instructions"]
    assert answers[2]["result"] == {"tools": []}


def test_without_stand_in_a_refusal_is_the_harness_to_read(remote):
    handler, url = remote
    handler.status = 500
    answers, _text = _drive(url, [INIT])
    assert "answered HTTP 500" in answers[1]["error"]["message"]
