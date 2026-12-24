"""A runner chat's tools when a program between the agent and its computer fails.

``test_kirocrew_server_runner_tools`` carries a call end to end. Here each of the three
programs on that way loses its other side: the bridge the harness starts
(:mod:`.session_mcp_bridge`), the computer's own servers (:mod:`.runner_mcp_tunnel`)
and the tools that reach the computer on request (:mod:`.computer_tools`). A call that
cannot be carried is answered or its server ended; none is left waiting.
"""

from __future__ import annotations

import io
import json
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Optional

import pytest

from kiro_crew.connected_servers import computer_tools, runner_mcp_tunnel
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers import session_mcp_bridge
from kiro_crew.connected_servers.runner_mcp_tunnel import PIPE_RESET, PipeMcpTunnel
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, wait_until

# -- the bridge a harness starts ------------------------------------------------------------


class _Host:
    """A listener on loopback that answers each connection with ``serve``."""

    def __init__(self, serve: Callable[[Any, Any], None]) -> None:
        self.hellos: list[dict[str, Any]] = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.address = f"tcp:127.0.0.1:{self.sock.getsockname()[1]}"
        self._serve = serve
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn, conn.makefile("rwb") as stream:
            line = stream.readline()
            if line:
                self.hellos.append(json.loads(line))
                self._serve(stream, self.hellos[-1])


@pytest.fixture
def host() -> Iterator[Callable[..., _Host]]:
    made: list[_Host] = []

    def make(serve: Callable[[Any, Any], None]) -> _Host:
        made.append(_Host(serve))
        return made[-1]

    yield make
    for one in made:
        one.sock.close()


def _closed_port() -> str:
    with socket.create_server(("127.0.0.1", 0)) as sock:
        return f"tcp:127.0.0.1:{sock.getsockname()[1]}"


def _bridge(monkeypatch: pytest.MonkeyPatch, folder: Path, address: str, *extra: str) -> Any:
    """Run the bridge in this process, its stdin a file; ``(code, what it printed)``."""
    given = folder / "stdin"
    given.write_bytes(b'{"id": 1}\n')
    out = io.BytesIO()
    with open(given, "rb") as stdin:
        monkeypatch.setattr(session_mcp_bridge.sys, "stdin", stdin)
        monkeypatch.setattr(session_mcp_bridge.sys, "stdout", SimpleNamespace(buffer=out))
        argv = ["--connect", address, "--session", "s-1", "--server", "m-1", *extra]
        return session_mcp_bridge.main(argv), out.getvalue()


def test_a_bridge_carries_what_the_host_says_until_the_host_ends(
    host: Callable[..., _Host], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def serve(stream: Any, _hello: Any) -> None:
        stream.write(b"got " + stream.readline())
        stream.flush()

    made = host(serve)
    key = tmp_path / "key"
    key.write_text("file-key\n", encoding="ascii")
    monkeypatch.setenv(session_mcp_bridge.TOKEN_ENV, "env-key")
    assert _bridge(monkeypatch, tmp_path, made.address) == (0, b'got {"id": 1}\n')
    _bridge(monkeypatch, tmp_path, made.address, "--token-file", str(key))
    assert [h["token"] for h in made.hellos] == ["env-key", "file-key"]
    assert made.hellos[0]["session"] == "s-1" and made.hellos[0]["server"] == "m-1"


def test_a_bridge_whose_host_is_gone_ends_and_says_why(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _bridge(monkeypatch, tmp_path, _closed_port()) == (75, b"")
    assert "the session host is not reachable" in capsys.readouterr().err


@pytest.mark.parametrize("address", ["tcp:10.0.0.5:22", "http://127.0.0.1", ""])
def test_a_bridge_dials_only_this_machine(address: str) -> None:
    # The lease's key is the first thing it sends.
    with pytest.raises(SystemExit):
        session_mcp_bridge.connect(address)


# -- the servers on the person's computer ---------------------------------------------------

#: Answers each line with its text, or as the line says.
_SERVER = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg["method"] == "die":
        sys.exit(1)
    size = {"huge": 2000, "endless": 200_000}.get(msg["method"], 1)
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": "x" * size}), flush=True)
"""


class _Up:
    """What the tunnel sent up to the runner."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def __call__(self, frame: dict[str, Any]) -> None:
        self.frames.append(frame)

    def ops(self, channel: str) -> list[str]:
        return [f["op"] for f in self.frames if f["channel"] == channel]


def _tunnel(folder: Path, command: Optional[str] = None) -> tuple[PipeMcpTunnel, _Up, str]:
    path = folder / "server.py"
    path.write_text(_SERVER, encoding="utf-8")
    up = _Up()
    tunnel = PipeMcpTunnel(up)
    entry = {"name": "notes", "command": command or sys.executable, "args": ["-I", str(path)]}
    line = {"method": "session/new", "params": {"mcpServers": [entry]}}
    sent = json.loads(tunnel.rewrite_line(json.dumps(line).encode()))
    [placeholder] = sent["params"]["mcpServers"]
    assert placeholder["command"] == contract.TUNNEL_COMMAND
    return tunnel, up, placeholder["args"][0]


def _open(channel: str, server: str, name: str = "notes") -> dict[str, Any]:
    return {"op": contract.MCP_OPEN, "channel": channel, "server": server, "name": name}


def _data(channel: str, method: str) -> dict[str, Any]:
    line = json.dumps({"jsonrpc": "2.0", "id": 7, "method": method})
    return {"op": contract.MCP_DATA, "channel": channel, "line": line}


@pytest.mark.asyncio
async def test_a_server_that_crashes_closes_its_channel_and_can_be_opened_again(
    tmp_path: Path,
) -> None:
    tunnel, up, server = _tunnel(tmp_path)
    try:
        await tunnel.on_frame(_open("c-1", server))
        await tunnel.on_frame(_data("c-1", "die"))
        await async_wait_until(lambda: up.ops("c-1") == ["close"])
        # A line for the server that is gone is dropped, not an error.
        await tunnel.on_frame(_data("c-1", "echo"))
        await tunnel.on_frame(_open("c-1", server))
        await tunnel.on_frame(_data("c-1", "echo"))
        await async_wait_until(lambda: up.ops("c-1") == ["close", "data"])
    finally:
        await tunnel.close()


@pytest.mark.asyncio
async def test_a_server_that_cannot_start_or_is_not_known_is_closed_at_once(
    tmp_path: Path,
) -> None:
    tunnel, up, server = _tunnel(tmp_path, command=str(tmp_path / "missing"))
    try:
        await tunnel.on_frame(_open("c-1", server))
        await tunnel.on_frame(_open("c-2", "m-unknown", "other"))
        assert up.ops("c-1") == up.ops("c-2") == ["close"]
    finally:
        await tunnel.close()


@pytest.mark.asyncio
async def test_a_restarted_computer_finds_a_server_by_its_name(tmp_path: Path) -> None:
    """The runner asks with the id of an entry that changed since (a new token, say)."""
    tunnel, up, _server = _tunnel(tmp_path)
    try:
        await tunnel.on_frame(_open("c-1", "m-from-before"))
        await tunnel.on_frame(_data("c-1", "echo"))
        await async_wait_until(lambda: up.ops("c-1") == ["data"])
    finally:
        await tunnel.close()


@pytest.mark.asyncio
async def test_a_new_leg_to_the_runner_ends_the_servers_of_the_old_one(tmp_path: Path) -> None:
    tunnel, up, server = _tunnel(tmp_path)
    try:
        for channel in ("c-1", "c-2"):
            await tunnel.on_frame(_open(channel, server))
        procs = list(tunnel._procs.values())
        await tunnel.on_frame({"op": PIPE_RESET})
        assert tunnel._procs == {} and all(p.returncode is not None for p in procs)
        await tunnel.on_frame(_open("c-3", server))
        await tunnel.on_frame({"op": contract.MCP_CLOSE, "channel": "c-3"})
        assert tunnel._procs == {}
    finally:
        await tunnel.close()


@pytest.mark.asyncio
async def test_an_answer_too_large_to_carry_is_an_error_not_a_silence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_mcp_tunnel, "_MAX_UP_LINE", 1000)
    monkeypatch.setattr(runner_mcp_tunnel, "_LINE_LIMIT", 8000)
    tunnel, up, server = _tunnel(tmp_path)
    try:
        await tunnel.on_frame(_open("c-1", server))
        await tunnel.on_frame(_data("c-1", "huge"))
        await async_wait_until(lambda: up.frames)
        answer = json.loads(up.frames[0]["line"])
        assert answer["id"] == 7 and "too large" in answer["error"]["message"]
        # The server goes on: the next call is answered.
        await tunnel.on_frame(_data("c-1", "echo"))
        await async_wait_until(lambda: len(up.frames) == 2)
        assert json.loads(up.frames[1]["line"])["result"] == "x"
        # Past what can be read at all, its channel ends, so the call is answered too.
        await tunnel.on_frame(_data("c-1", "endless"))
        await async_wait_until(lambda: up.ops("c-1") == ["data", "data", "close"])
    finally:
        await tunnel.close()


# -- the tools that reach the computer on request -------------------------------------------


def _computer(address: str, **options: Any) -> computer_tools.Computer:
    return computer_tools.Computer(address, "s-1", {"kirocrew-core": "m-1"}, "key", **options)


def _answering(result: Callable[[dict[str, Any]], Any]) -> Callable[[Any, Any], None]:
    def serve(stream: Any, _hello: Any) -> None:
        for line in stream:
            msg = json.loads(line)
            if "id" not in msg:
                continue
            answer = {"result": {}} if msg["method"] == "initialize" else result(msg)
            if answer is None:
                return
            note = {"jsonrpc": "2.0", "method": "notifications/progress"}
            for out in (note, {"id": 999, "result": {}}, {**answer, "id": msg["id"]}):
                stream.write(json.dumps(out).encode() + b"\n")
            stream.flush()

    return serve


def _tool_call(computer: computer_tools.Computer, **arguments: Any) -> dict[str, Any]:
    params = {"name": computer_tools.CALL_TOOL, "arguments": arguments}
    reply = computer_tools.answer(computer, {"id": 5, "method": "tools/call", "params": params})
    assert reply is not None and reply["id"] == 5
    return dict(reply["result"])


def test_a_call_reaches_the_named_server_and_its_answer_comes_back(
    host: Callable[..., _Host],
) -> None:
    made = host(_answering(lambda m: {"result": {"content": [], "asked": m["params"]}}))
    notes: list[Any] = []
    computer = _computer(made.address, notice=notes.append)
    result = _tool_call(computer, server="kirocrew-core", tool="t", arguments={"a": 1})
    assert result["asked"] == {"name": "t", "arguments": {"a": 1}}
    assert made.hellos == [
        {"token": "key", "session": "s-1", "server": "m-1", "name": "kirocrew-core"}
    ]
    assert notes and notes[-1]["method"] == "notifications/progress"
    computer.close()


def test_a_computer_that_is_not_connected_is_said_to_the_agent() -> None:
    result = _tool_call(_computer(_closed_port()), server="kirocrew-core", tool="t")
    assert result["isError"] is True and "not reachable" in result["content"][0]["text"]
    result = _tool_call(_computer(_closed_port()), server="other", tool="t")
    assert "no tool server 'other'" in result["content"][0]["text"]


def test_a_call_cut_off_half_way_fails_and_the_next_one_dials_again(
    host: Callable[..., _Host],
) -> None:
    answers: list[Any] = [None, {"result": {"content": []}}]
    made = host(_answering(lambda _m: answers.pop(0)))
    computer = _computer(made.address)
    cut = _tool_call(computer, server="kirocrew-core", tool="t")
    assert cut["isError"] is True and "cut off" in cut["content"][0]["text"]
    assert _tool_call(computer, server="kirocrew-core", tool="t") == {"content": []}
    assert len(made.hellos) == 2
    computer.close()


def test_an_error_from_the_computer_is_the_tools_error(host: Callable[..., _Host]) -> None:
    refusal = {"error": {"message": "the computer this chat was started from is not connected"}}
    made = host(_answering(lambda _m: refusal))
    computer = _computer(made.address)
    params = {"name": computer_tools.LIST_TOOL, "arguments": {}}
    reply = computer_tools.answer(computer, {"id": 1, "method": "tools/call", "params": params})
    assert reply is not None and reply["result"]["isError"] is True
    assert "not connected" in reply["result"]["content"][0]["text"]
    computer.close()


def test_it_answers_every_request_and_no_notification() -> None:
    computer = _computer(_closed_port())

    def ask(method: str, **more: Any) -> Any:
        return computer_tools.answer(computer, {"method": method, **more})

    assert ask("notifications/initialized") is None
    assert ask("ping", id=1) == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert ask("initialize", id=2)["result"]["protocolVersion"] == computer_tools.PROTOCOL
    assert len(ask("tools/list", id=3)["result"]["tools"]) == 2
    assert ask("resources/list", id=4)["error"]["code"] == -32601
    unknown = ask("tools/call", id=5, params={"name": "nope"})["result"]
    assert unknown["isError"] is True


class _Beside:
    """``computer_tools.Beside`` around a stand-in server, its stdio the test's."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path, address: str) -> None:
        path = folder / "here.py"
        path.write_text(
            "import json, sys\nfor line in sys.stdin:\n"
            "    print(json.dumps({'id': json.loads(line)['id'], 'result': 'here'}), flush=True)\n",
            encoding="utf-8",
        )
        self.out = io.BytesIO()
        self._read, self._write = socket.socketpair()
        stdin = SimpleNamespace(buffer=self._read.makefile("rb"))
        monkeypatch.setattr(computer_tools.sys, "stdin", stdin)
        monkeypatch.setattr(
            computer_tools.sys,
            "stdout",
            SimpleNamespace(buffer=SimpleNamespace(write=self.out.write, flush=lambda: None)),
        )
        beside = computer_tools.Beside(
            [sys.executable, "-I", str(path)],
            "kirocrew-core",
            lambda **options: _computer(address, **options),
        )
        self.codes: list[int] = []
        self._thread = threading.Thread(target=lambda: self.codes.append(beside.run()), daemon=True)
        self._thread.start()

    def say(self, msg: dict[str, Any]) -> None:
        self._write.sendall(json.dumps(msg).encode() + b"\n")

    def answer(self, n: int) -> Any:
        def found() -> list[Any]:
            lines = self.out.getvalue().split(b"\n")[:-1]
            return [m["result"] for m in map(json.loads, lines) if m.get("id") == n]

        wait_until(found)
        return found()[0]

    def end(self) -> int:
        self._write.close()
        self._thread.join(FALLBACK_TIMEOUT_SECS)
        self._read.close()
        return self.codes[0]


def _call(n: int, name: str, **arguments: Any) -> dict[str, Any]:
    return {"id": n, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def test_with_the_computer_off_its_calls_run_here_and_a_copy_of_the_sandbox_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    beside = _Beside(monkeypatch, tmp_path, _closed_port())
    persons = sorted(computer_tools.PERSON_TOOLS)[0]
    beside.say(_call(1, "session_create"))
    beside.say(_call(2, persons))
    beside.say(_call(3, "session_create", fork_sandbox=True))
    assert beside.answer(1) == beside.answer(2) == "here"
    # A copy is made by the computer alone: run here, it would start an empty sandbox.
    assert beside.answer(3)["isError"] is True
    assert beside.end() == 0


def test_with_the_computer_on_its_calls_go_there(
    host: Callable[..., _Host], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    made = host(_answering(lambda _m: {"result": {"content": [{"type": "text", "text": "pc"}]}}))
    beside = _Beside(monkeypatch, tmp_path, made.address)
    persons = sorted(computer_tools.PERSON_TOOLS)[0]
    beside.say(_call(1, persons))
    beside.say(_call(2, "session_create", fork_sandbox=True))
    assert [c["text"] for c in beside.answer(1)["content"]] == ["pc"]
    # The new session lives on the computer, so the agent is told how to reach it.
    assert [c["text"] for c in beside.answer(2)["content"]] == ["pc", computer_tools.FORK_NOTE]
    assert beside.end() == 0


def test_a_cancelled_call_does_not_wait_for_the_person(
    host: Callable[..., _Host], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = threading.Event()

    def never(_msg: dict[str, Any]) -> Any:
        asked.set()
        hold.wait(FALLBACK_TIMEOUT_SECS)
        return None

    hold = threading.Event()
    made = host(_answering(never))
    beside = _Beside(monkeypatch, tmp_path, made.address)
    try:
        beside.say(_call(1, sorted(computer_tools.PERSON_TOOLS)[0]))
        assert asked.wait(FALLBACK_TIMEOUT_SECS)
        cancel = {"method": "notifications/cancelled", "params": {"requestId": 1}, "id": 0}
        beside.say(cancel)
        assert beside.answer(1)["isError"] is True
        assert beside.end() == 0
    finally:
        hold.set()
