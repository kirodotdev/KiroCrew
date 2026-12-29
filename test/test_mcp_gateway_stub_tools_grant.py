"""A stubbed server lists the tools the agent spec's ``tools`` grants, like a declared one.

``@server/tool`` in an agent spec's ``tools`` mounts that one tool of the server, and
``@server``, ``@server/*`` or ``*`` mount all of them
(``src/kiro_crew/docs/agent-spec-fields.md``, the ``tools`` row). A server the shared
MCP gateway stubs reaches the session as the stub, which bridges the pooled backend's
own answers; these tests pin that its ``tools/list`` answer holds to the same grant:
the rewriter tells a stub the tools it grants one at a time (``--granted-tools``) and
the stub narrows every ``tools/list`` answer it forwards to those names. A
whole-server grant, an answer to any other request and a grant the stub cannot read
all pass the server's own list through unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew import agent as agent_mod
from kiro_crew.mcp_gateway import rewriter, stub, stub_fallback
from kiro_crew.mcp_gateway.rewriter import _injectable_settings_servers, _rewrite_single_spec
from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV
from kiro_crew.mcp_gateway.stub import StubSession, run_bridge
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, wait_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_SRV_TOOLS = ["a", "b", "c"]


def _rewrite(
    spec: dict[str, Any], tmp_path: Path, *, stubbed: set[str], settings: dict | None = None
) -> dict[str, Any]:
    stub_servers = frozenset(stubbed)
    new_spec, _ = _rewrite_single_spec(
        spec,
        stubs_dir=tmp_path / "stubs",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=stub_servers,
        inject_servers=_injectable_settings_servers(settings or {}, stub_servers),
    )
    return new_spec["mcpServers"]


def _granted_flag(entry: dict[str, Any]) -> Optional[frozenset[str]]:
    """The tool names the stub launched by *entry* is told, read by its own parser."""
    assert entry[rewriter._WRAPPER_MARKER] is True
    flags = stub.read_stub_flags(entry["args"])
    assert flags is not None, "the stub's own parser must read the entry it was written"
    raw = getattr(flags, "granted_tools", None)
    return None if raw is None else frozenset(json.loads(raw))


def _own_server_spec(tools: Any) -> dict[str, Any]:
    return {
        "name": "agent-a",
        "mcpServers": {"srv": {"command": sys.executable, "args": ["srv.py", *_SRV_TOOLS]}},
        "tools": tools,
    }


@pytest.mark.parametrize(
    ("tools", "granted"),
    [
        (["@srv/a"], frozenset({"a"})),
        (["@srv/a", "@srv/c"], frozenset({"a", "c"})),
        (["@srv"], None),
        (["@srv/*"], None),
        (["*"], None),
        (["@srv", "@srv/a"], None),
    ],
    ids=["one-tool", "two-tools", "whole-server", "server-glob", "star", "whole-wins"],
)
def test_a_stub_is_told_only_the_tools_the_spec_grants_one_by_one(
    tmp_path: Path, tools: list[str], granted: Optional[frozenset[str]]
) -> None:
    servers = _rewrite(_own_server_spec(tools), tmp_path, stubbed={"srv"})
    assert _granted_flag(servers["srv"]) == granted


def test_a_settings_stub_reads_the_grant_under_its_own_name(tmp_path: Path) -> None:
    settings = {"mcpServers": {"beta-mcp": {"command": sys.executable, "args": ["-b"]}}}
    spec = {"name": "agent-a", "mcpServers": {}, "tools": ["@beta-mcp/x"]}
    servers = _rewrite(spec, tmp_path, stubbed={"beta-mcp"}, settings=settings)
    assert _granted_flag(servers["beta-mcp"]) == frozenset({"x"})


def test_crews_own_server_keeps_its_whole_list(tmp_path: Path) -> None:
    """A Crew server reads per-tool refs itself, under the managed tool policy."""
    managed = agent_mod.managed_mcp_spec_entry("kirocrew-core")
    assert managed is not None
    spec = {
        "name": "agent-a",
        "mcpServers": {"kirocrew-core": managed},
        "tools": ["@kirocrew-core/skill_search"],
    }
    servers = _rewrite(spec, tmp_path, stubbed={"kirocrew-core"})
    assert _granted_flag(servers["kirocrew-core"]) is None


def _grant_reader() -> Callable[..., Optional[frozenset[str]]]:
    reader = getattr(StubSession, "read_granted_tools", None)
    assert reader is not None, "the stub must read its --granted-tools flag"
    return reader


@pytest.mark.parametrize("raw", ["not json", "[]", '["a", 3]', '{"a": 1}', '[""]'])
def test_an_unreadable_grant_lists_everything_and_says_so(
    raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    read_granted_tools = _grant_reader()
    with caplog.at_level(logging.WARNING):
        assert read_granted_tools(raw, server="srv") is None
    assert "srv: --granted-tools is unreadable" in caplog.text


def test_a_readable_grant_and_an_absent_one(caplog: pytest.LogCaptureFixture) -> None:
    read_granted_tools = _grant_reader()
    with caplog.at_level(logging.WARNING):
        assert read_granted_tools('["a", "b"]', server="srv") == frozenset({"a", "b"})
        assert read_granted_tools(None, server="srv") is None
    assert "--granted-tools" not in caplog.text


def _request(method: str, req_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": method}


def _tools_answer(req_id: Any, names: list[str], **extra: Any) -> dict[str, Any]:
    tools = [{"name": n, "inputSchema": {"type": "object"}} for n in names]
    return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools, **extra}}


def _line(msg: dict[str, Any]) -> bytes:
    return (json.dumps(msg) + "\n").encode()


def _session(granted: Optional[frozenset[str]]) -> StubSession:
    """A stub session told *granted*, as ``--granted-tools`` tells it."""
    session = StubSession()
    session.granted_tools = granted
    return session


_LIST_CHANGED = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}


class _RecordingTransport(asyncio.Transport):
    def __init__(self) -> None:
        super().__init__()
        self.data = bytearray()

    def write(self, data: bytes) -> None:  # noqa: D102
        self.data.extend(data)

    def is_closing(self) -> bool:  # noqa: D102
        return False

    def close(self) -> None:  # noqa: D102
        pass


class _Gateway:
    """The stub->gateway half: answers each forwarded request with the next of *answers*.

    Each answer is a list of frames fed back in order, the first taking the
    request's id; the gateway hangs up after the last one.
    """

    def __init__(self, gw_reader: asyncio.StreamReader, answers: list[list[dict]]) -> None:
        self._mc_write_lock = asyncio.Lock()
        self._gw_reader = gw_reader
        self._answers = answers
        self.sent: list[bytes] = []

    def write(self, data: bytes) -> None:
        msg = json.loads(data)
        if "id" not in msg or "method" not in msg:
            return
        first, *rest = self._answers.pop(0)
        for frame in [{**first, "id": msg["id"]}, *rest]:
            raw = _line(frame)
            self.sent.append(raw)
            self._gw_reader.feed_data(raw)
        if not self._answers:
            self._gw_reader.feed_eof()

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


async def _bridge(
    session: StubSession, kiro_lines: list[dict], answers: list[list[dict]]
) -> tuple[bytes, list[bytes]]:
    """What kiro-cli reads back through the stub, and what the gateway wrote."""
    gw_reader = asyncio.StreamReader()
    stdin = asyncio.StreamReader()
    for msg in kiro_lines:
        stdin.feed_data(_line(msg))
    gateway = _Gateway(gw_reader, answers)
    transport = _RecordingTransport()
    stdout_reader = asyncio.StreamReader()
    stdout_writer = asyncio.StreamWriter(
        transport,
        asyncio.StreamReaderProtocol(stdout_reader),
        stdout_reader,
        asyncio.get_running_loop(),
    )
    bridge = asyncio.ensure_future(
        run_bridge(
            gw_reader,
            gateway,  # type: ignore[arg-type]
            asyncio.Event(),
            stdin=stdin,
            stdout_writer=stdout_writer,
            ping_interval=5.0,
            ping_max_misses=3,
            peer_supports_ping=False,
            session=session,
        )
    )
    try:
        await await_until(bridge, what="the bridge to end at the gateway's EOF")
    finally:
        bridge.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bridge
    return bytes(transport.data), gateway.sent


def _names(stdout: bytes) -> list[Any]:
    """Each answer's tool names in order, and each notification as it is."""
    frames = [json.loads(raw) for raw in stdout.splitlines() if raw]
    return [[t["name"] for t in f["result"]["tools"]] if "id" in f else f for f in frames]


@pytest.mark.asyncio
async def test_a_stub_lists_only_the_granted_tool() -> None:
    stdout, _ = await _bridge(
        _session(frozenset({"a"})),
        [_request("tools/list", 1)],
        [[_tools_answer(None, _SRV_TOOLS)]],
    )
    assert _names(stdout) == [["a"]]


@pytest.mark.asyncio
async def test_a_refresh_after_list_changed_is_narrowed_the_same_way() -> None:
    """kiro-cli answers ``notifications/tools/list_changed`` with a fresh ``tools/list``."""
    stdout, _ = await _bridge(
        _session(frozenset({"a"})),
        [_request("tools/list", 1), _request("tools/list", 2)],
        [
            [_tools_answer(None, _SRV_TOOLS), _LIST_CHANGED],
            [_tools_answer(None, ["a", "b", "c", "d"])],
        ],
    )
    assert _names(stdout) == [["a"], _LIST_CHANGED, ["a"]]


@pytest.mark.asyncio
async def test_two_servers_sharing_a_tool_name_each_list_their_own_grant(
    tmp_path: Path,
) -> None:
    """``srv1`` and ``srv2`` both publish ``invoke_agent``; only ``srv2``'s is granted."""
    spec = {
        "name": "agent-a",
        "mcpServers": {
            "srv1": {"command": sys.executable, "args": ["srv.py", "foo", "invoke_agent"]},
            "srv2": {"command": sys.executable, "args": ["srv.py", "invoke_agent"]},
        },
        "tools": ["@srv1/foo", "@srv2/invoke_agent"],
    }
    servers = _rewrite(spec, tmp_path, stubbed={"srv1", "srv2"})
    srv1, _ = await _bridge(
        _session(_granted_flag(servers["srv1"])),
        [_request("tools/list", 1)],
        [[_tools_answer(None, ["foo", "invoke_agent"])]],
    )
    srv2, _ = await _bridge(
        _session(_granted_flag(servers["srv2"])),
        [_request("tools/list", 1)],
        [[_tools_answer(None, ["invoke_agent"])]],
    )
    assert (_names(srv1), _names(srv2)) == ([["foo"]], [["invoke_agent"]])


@pytest.mark.asyncio
async def test_the_narrowed_answer_keeps_every_other_field() -> None:
    answer = _tools_answer(None, _SRV_TOOLS, nextCursor="page-2")
    stdout, _ = await _bridge(
        _session(frozenset({"a"})), [_request("tools/list", "t-1")], [[answer]]
    )
    first = answer["result"]["tools"][0]
    assert json.loads(stdout) == {
        **answer,
        "id": "t-1",
        "result": {**answer["result"], "tools": [first]},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", [{}, {"x": 1, "listChanged": False}])
async def test_the_client_is_told_the_tool_list_can_change(tools: dict) -> None:
    """The gateway sends ``tools/list_changed`` itself, and a client drops it from a
    server that did not declare it. A reconnect compares the server's own words."""
    result = {"serverInfo": {"name": "s"}, "capabilities": {"tools": tools}}
    session = _session(None)
    stdout, _ = await _bridge(
        session, [_request("initialize", 1)], [[{"jsonrpc": "2.0", "id": None, "result": result}]]
    )
    told = json.loads(stdout)["result"]
    assert told == {**result, "capabilities": {"tools": {**tools, "listChanged": True}}}
    assert session.init_result == result


@pytest.mark.asyncio
async def test_a_server_without_tools_is_not_said_to_have_a_list() -> None:
    answer = {"jsonrpc": "2.0", "id": None, "result": {"capabilities": {"prompts": {}}}}
    stdout, sent = await _bridge(_session(None), [_request("initialize", 1)], [[answer]])
    assert stdout == b"".join(sent)


@pytest.mark.asyncio
async def test_a_whole_server_stub_forwards_the_answer_byte_for_byte() -> None:
    stdout, sent = await _bridge(
        _session(None), [_request("tools/list", 1)], [[_tools_answer(None, _SRV_TOOLS)]]
    )
    assert stdout == b"".join(sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        {"jsonrpc": "2.0", "id": None, "result": {"content": [{"type": "text", "text": "b"}]}},
        {"jsonrpc": "2.0", "id": None, "result": {"tools": "not a list"}},
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "busy"}},
    ],
    ids=["other-request", "odd-shape", "error"],
)
async def test_only_a_tools_list_answer_is_narrowed(answer: dict[str, Any]) -> None:
    method = "tools/call" if "content" in answer.get("result", {}) else "tools/list"
    stdout, sent = await _bridge(_session(frozenset({"a"})), [_request(method, 7)], [[answer]])
    assert stdout == b"".join(sent)


_SRV_SCRIPT = """
import json, sys

tools = sys.argv[1:]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "srv", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": t, "inputSchema": {"type": "object"}} for t in tools]}
    else:
        result = {"content": [{"type": "text", "text": "ran " + msg["params"]["name"]}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
"""


@pytest.mark.parametrize(
    ("tools", "listed"),
    [(["@srv/a"], ["a"]), (["@srv"], _SRV_TOOLS)],
    ids=["one-tool", "whole-server"],
)
def test_a_per_chat_stub_runs_the_server_here_and_lists_the_same_grant(
    tmp_path: Path, tools: list[str], listed: list[str]
) -> None:
    """A confined session's stub runs the server itself; the list still holds to ``tools``."""
    script = tmp_path / "srv_mcp.py"
    script.write_text(_SRV_SCRIPT, encoding="utf-8")
    spec = {
        "name": "agent-a",
        "mcpServers": {"srv": {"command": sys.executable, "args": [str(script), *_SRV_TOOLS]}},
        "tools": tools,
    }
    entry = _rewrite(spec, tmp_path, stubbed={"srv"})["srv"]
    kiro_lines = [
        {**_request("initialize", 0), "params": {"protocolVersion": "2025-06-18"}},
        _request("tools/list", 1),
        {**_request("tools/call", 2), "params": {"name": "a", "arguments": {}}},
    ]
    env = {**os.environ, PER_CHAT_ENV: "1", "KIROCREW_HOME": str(tmp_path / "home")}
    done = subprocess.run(
        [entry["command"], *entry["args"]],
        input=b"".join(_line(msg) for msg in kiro_lines),
        capture_output=True,
        env=env,
        cwd=tmp_path,
        # Half the suite's 120 s per-test timeout, so a hung child fails here by name.
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    answers = {f["id"]: f["result"] for f in map(json.loads, done.stdout.splitlines())}
    assert done.returncode == 0, done.stderr.decode(errors="replace")
    assert [t["name"] for t in answers[1]["tools"]] == listed
    assert answers[2]["content"] == [{"type": "text", "text": "ran a"}]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX branch; Windows binds the child")
def test_the_relay_run_in_this_process_lists_the_grant_and_passes_the_rest_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same relay, called here over pipes, with stop signals recorded, not installed."""
    import signal

    script = tmp_path / "srv_mcp.py"
    script.write_text(_SRV_SCRIPT, encoding="utf-8")
    kiro_r, kiro_w = os.pipe()
    out_r, out_w = os.pipe()
    stops = ("SIGTERM", "SIGINT", "SIGHUP")
    handlers: dict[int, Any] = {}
    fake_signal = SimpleNamespace(
        **{n: getattr(signal, n) for n in (*stops, "SIG_DFL")}, signal=handlers.__setitem__
    )
    # Through the facade: more than one stub owner binds ``signal``.
    monkeypatch.setattr(stub, "signal", fake_signal)
    fds = {0: kiro_r, 1: out_w}
    monkeypatch.setattr(stub_fallback, "_inherited_std_fd", lambda _s, fd: fds.get(fd, fd))
    monkeypatch.setattr(stub_fallback.os, "_exit", sys.exit)
    kiro_lines = [
        {**_request("initialize", 0), "params": {"protocolVersion": "2025-06-18"}},
        _request("tools/list", 1),
        {**_request("tools/call", 2), "params": {"name": "a", "arguments": {}}},
    ]
    os.write(kiro_w, b"".join(_line(msg) for msg in kiro_lines))
    os.close(kiro_w)
    try:
        with pytest.raises(SystemExit) as ended:
            stub_fallback._fallback_filtered_child(
                [sys.executable, str(script), *_SRV_TOOLS], dict(os.environ), frozenset({"a"})
            )
    finally:
        os.close(kiro_r)
        os.close(out_w)
    with open(out_r, "rb") as out:
        answers = {f["id"]: f["result"] for f in map(json.loads, out.read().splitlines())}
    assert ended.value.code == 0
    assert [t["name"] for t in answers[1]["tools"]] == ["a"]
    assert answers[2]["content"] == [{"type": "text", "text": "ran a"}]
    assert sorted(handlers) == sorted(getattr(signal, n) for n in stops)


def _read_lines(stream: Any, count: int, timeout: float = 60) -> list[bytes]:
    """*count* lines off *stream*, failing by name when they do not come within *timeout*."""
    lines: list[bytes] = []

    def _read() -> None:
        for _ in range(count):
            lines.append(stream.readline())

    reader = threading.Thread(target=_read, name="stub-answers", daemon=True)
    reader.start()
    reader.join(timeout)
    assert not reader.is_alive(), f"the stub sent {len(lines)} of {count} lines in {timeout} s"
    return lines


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals; Windows binds the child")
def test_a_stop_signal_to_a_stub_running_the_server_reaches_the_server(tmp_path: Path) -> None:
    """SIGTERM to the stub stops the server it keeps as a child, as it stopped an exec'd one."""
    import signal

    script = tmp_path / "srv_mcp.py"
    pid_file = tmp_path / "srv.pid"
    prelude = (
        "import os, pathlib, sys\npathlib.Path(sys.argv.pop(1)).write_text(str(os.getpid()))\n"
    )
    # A server that outlives its stdin: only the signal can stop it.
    script.write_text(prelude + _SRV_SCRIPT + "import time\ntime.sleep(600)\n", encoding="utf-8")
    spec = {
        "name": "agent-a",
        "mcpServers": {
            "srv": {
                "command": sys.executable,
                "args": [str(script), str(pid_file), *_SRV_TOOLS],
            }
        },
        "tools": ["@srv/a"],
    }
    entry = _rewrite(spec, tmp_path, stubbed={"srv"})["srv"]
    env = {**os.environ, PER_CHAT_ENV: "1", "KIROCREW_HOME": str(tmp_path / "home")}
    with unblocked_signals():
        proc = subprocess.Popen(
            [entry["command"], *entry["args"]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=tmp_path,
        )
    server_gone = False
    try:
        assert proc.stdin is not None and proc.stdout is not None
        init = {**_request("initialize", 0), "params": {"protocolVersion": "2025-06-18"}}
        proc.stdin.write(_line(init) + _line(_request("tools/list", 1)))
        proc.stdin.flush()
        answers = {f["id"]: f["result"] for f in map(json.loads, _read_lines(proc.stdout, 2))}
        assert [t["name"] for t in answers[1]["tools"]] == ["a"]
        server_pid = int(pid_file.read_text(encoding="utf-8"))
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == -signal.SIGTERM
        wait_until(lambda: not _running(server_pid), timeout=FALLBACK_TIMEOUT_SECS)
        server_gone = True
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        with contextlib.suppress(OSError, ValueError):
            orphan = int(pid_file.read_text(encoding="utf-8"))
            if not server_gone and _running(orphan):
                os.kill(orphan, signal.SIGKILL)
