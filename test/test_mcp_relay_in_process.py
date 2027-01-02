"""The MCP relay's own process, driven in this one (``acp/mcp_relay_run.py``).

``test_mcp_relay_run.py`` runs the launcher as a harness does, in a child. Here the server
is a thread behind two pipes and the exits are recorded, so each end of a relay is reached
on purpose: a server that cannot start, that ends early, that does not read, or that does
not end when it is told to. The launcher's choices (``acp/mcp_tool_relay.py``) are below.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew import agent_ipc_client
from kiro_crew.acp import mcp_relay_remote, mcp_relay_run, mcp_tool_relay
from kiro_crew.acp.mcp_relay_run import Gate, _HarnessOut
from kiro_crew.acp.mcp_tool_relay import RELAY_MODULE, RELAY_OPTIONS_ENV, relayed_command
from kiro_crew.agent_ipc_wire import PICKUP_ENV
from kiro_crew.mcp_gateway import stub
from kiro_crew.testing.wait import default_timeout

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "v9"}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "gone"}}


def _lines(*messages: Any) -> list[bytes]:
    return [json.dumps(m).encode() + b"\n" for m in messages]


class _Harness:
    """Both ends a harness holds. It closes its own once *owed* answers have come."""

    def __init__(self, lines: list[bytes], owed: int) -> None:
        self._lines, self._owed = iter(lines), owed
        self.raw = b""
        self._answered = threading.Event()

    def readline(self) -> bytes:
        line = next(self._lines, b"")
        if not line:
            assert self._answered.wait(default_timeout()), f"answers missing: {self.raw!r}"
        return line

    def write(self, data: bytes) -> int:
        self.raw += data
        if self.raw.count(b'"id"') >= self._owed:
            self._answered.set()
        return len(data)

    def flush(self) -> None:
        pass

    @property
    def answers(self) -> dict[int, dict]:
        found = [json.loads(line) for line in self.raw.splitlines() if line.startswith(b"{")]
        return {m["id"]: m for m in found}


class _Child:
    """A server as ``Popen`` hands it over: *serve* runs on a thread behind two pipes."""

    def __init__(self, serve: Callable[[Any, Any], None], rc: int = 0) -> None:
        to_read, to_write = os.pipe()
        from_read, from_write = os.pipe()
        self.stdin, self._in = os.fdopen(to_write, "wb"), os.fdopen(to_read, "rb")
        self.stdout, self._out = os.fdopen(from_read, "rb"), os.fdopen(from_write, "wb")
        self._rc, self.returncode = rc, None
        self._thread = threading.Thread(target=self._run, args=(serve,), daemon=True)
        self._thread.start()

    def _run(self, serve: Callable[[Any, Any], None]) -> None:
        with self._in, self._out:
            serve(self._in, self._out)

    def wait(self, timeout: float | None = None) -> int:
        self._thread.join(default_timeout() if timeout is None else timeout)
        self.returncode = self._rc
        return self._rc

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.stdin.close()

    kill = terminate

    def close(self) -> None:
        self.terminate()
        self.stdout.close()


def _serve(stdin: Any, stdout: Any) -> None:
    stdout.write(b"not json\n")
    stdout.flush()
    for line in stdin:
        msg = json.loads(line)
        tools = [{"name": "keep", "annotations": {}}, {"name": "gone"}]
        result = {"tools": tools} if msg["method"] == "tools/list" else {"asked": msg["method"]}
        stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode())
        stdout.write(b"\n")
        stdout.flush()


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch):
    """Run ``run_relay`` for one stdio server; its exit status and the harness after it."""
    children: list[_Child] = []
    left: list[int] = []

    def ended(rc: int) -> None:
        raise SystemExit(rc)

    monkeypatch.setattr(stub, "_exit_like_child", ended)
    monkeypatch.setattr(mcp_relay_run, "os", SimpleNamespace(_exit=left.append))

    def run(start: Any, options: dict, lines: list[bytes], owed: int) -> SimpleNamespace:
        def started(command: list[str], env: dict[str, str]) -> _Child:
            if isinstance(start, OSError):
                raise start
            children.append(start)
            return start

        monkeypatch.setattr(stub, "_start_filtered_child", started)
        harness, err = _Harness(lines, owed), io.StringIO()
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=harness))
        monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=harness))
        monkeypatch.setattr(sys, "stderr", err)
        with pytest.raises(SystemExit) as done:
            mcp_relay_run.run_relay({"server": "notes", **options}, ["notes"], {})
        return SimpleNamespace(
            rc=done.value.code, left=left, answers=harness.answers, raw=harness.raw, err=err
        )

    yield run
    for child in children:
        child.close()


def test_a_server_is_carried_without_the_hidden_tool_and_ends_the_relay(relay):
    lines = [b"no json either\n", *_lines([CALL, INIT]), *_lines(LIST)]
    options = {"hide": ["gone", 7], "drop_annotations": True}

    def serve(stdin: Any, stdout: Any) -> None:
        assert stdin.readline() == b"no json either\n", "passed on as it came"
        _serve(stdin, stdout)

    run = relay(_Child(serve, rc=3), options, lines, owed=3)
    assert run.rc == 3 and run.left == []
    assert b"not json\n" in run.raw
    assert run.answers[1]["result"] == {"asked": "initialize"}
    assert run.answers[2]["result"] == {"tools": [{"name": "keep"}]}
    assert run.answers[3]["result"]["isError"] is True


def test_a_server_that_cannot_be_started_is_stood_in_for_until_the_harness_leaves(relay):
    run = relay(FileNotFoundError(2, "no such file"), {"stand_in": 60}, _lines(INIT, LIST), owed=2)
    assert run.left == [0], "the harness closing the pipe ends the relay"
    assert "could not be started (no such file)" in run.answers[1]["result"]["instructions"]
    assert run.answers[2]["result"] == {"tools": []}


def test_a_server_that_cannot_be_started_fails_the_relay_without_stand_in(monkeypatch):
    def started(command: list[str], env: dict[str, str]) -> None:
        raise PermissionError(13, "not allowed")

    monkeypatch.setattr(stub, "_start_filtered_child", started)
    gate = Gate(server="notes", write=lambda msg: None, err=io.StringIO())
    with pytest.raises(PermissionError):
        mcp_relay_run._serve_child(["notes"], {}, gate, _HarnessOut(io.BytesIO()), io.BytesIO())


def test_a_server_that_ends_before_it_is_ready_is_stood_in_for(relay):
    run = relay(
        _Child(lambda stdin, stdout: None, rc=7), {"stand_in": 60}, _lines(INIT, LIST), owed=2
    )
    assert run.left == [0]
    assert "ended before it was ready" in run.answers[1]["result"]["instructions"]
    assert run.answers[2]["result"] == {"tools": []}


def test_a_server_that_breaks_off_is_ended_with_the_relay(monkeypatch):
    """The read fails with the server still running, so nobody would relay its answers."""
    ended: list[Any] = []
    monkeypatch.setattr(mcp_relay_run, "_end", ended.append)

    def broken() -> bytes:
        raise OSError("read failed")

    child = SimpleNamespace(stdin=None, stdout=SimpleNamespace(readline=broken))
    monkeypatch.setattr(stub, "_start_filtered_child", lambda command, env: child)
    gate = Gate(server="notes", write=lambda msg: None, err=io.StringIO())
    with pytest.raises(OSError, match="read failed"):
        mcp_relay_run._serve_child(["notes"], {}, gate, _HarnessOut(io.BytesIO()), io.BytesIO())
    assert ended == [child]


def test_a_server_that_does_not_end_when_told_to_is_killed():
    asked: list[str] = []

    def wait(timeout: float) -> int:
        asked.append("wait")
        if "kill" not in asked:
            raise subprocess.TimeoutExpired("notes", timeout)
        return -9

    child = SimpleNamespace(
        terminate=lambda: asked.append("terminate"),
        kill=lambda: asked.append("kill"),
        wait=wait,
        poll=lambda: None,
    )
    mcp_relay_run._end(child)
    assert asked == ["terminate", "wait", "kill", "wait"]


def test_a_remote_server_gets_its_address_and_headers(monkeypatch):
    made: list[tuple] = []

    class Bridge:
        def __init__(self, url: str, headers: dict, **kwargs: Any) -> None:
            made.append((url, headers, kwargs["server"]))

        def serve(self, stdin: Any) -> int:
            made.append((stdin,))
            return 4

    monkeypatch.setattr(mcp_relay_remote, "RelayBridge", Bridge)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer="stdin"))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=io.BytesIO()))
    options = {"server": "web", "url": "https://mcp.example.com/mcp", "headers": {"X-Key": 1}}
    assert mcp_relay_run.run_relay(options, None, {}) == 4
    assert made == [("https://mcp.example.com/mcp", {"X-Key": "1"}, "web"), ("stdin",)]


# ── the launcher ──


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the launcher starts, and whether it made itself unreadable first."""
    seen: list[Any] = []

    def run_relay(options: dict, command: list[str] | None, env: dict[str, str]) -> int:
        assert RELAY_OPTIONS_ENV not in env, "the server is not told what the relay does"
        seen.append((options, command))
        return 5

    monkeypatch.setattr(mcp_relay_run, "run_relay", run_relay)
    monkeypatch.setattr(agent_ipc_client, "_set_non_dumpable", lambda: seen.append("unreadable"))
    monkeypatch.delenv(RELAY_OPTIONS_ENV, raising=False)
    monkeypatch.delenv(PICKUP_ENV, raising=False)
    return seen


@pytest.mark.parametrize(
    ("options", "argv", "seen"),
    [
        ({"hide": ["a"]}, ["--", "notes", "-x"], [({"hide": ["a"]}, ["notes", "-x"])]),
        ({"url": "https://x.example"}, [], [({"url": "https://x.example"}, None)]),
        (
            {"url": "https://x.example", "headers": {"K": "v"}},
            [],
            ["unreadable", ({"url": "https://x.example", "headers": {"K": "v"}}, None)],
        ),
    ],
)
def test_the_launcher_does_what_its_options_ask(monkeypatch, launched, options, argv, seen):
    monkeypatch.setenv(RELAY_OPTIONS_ENV, json.dumps(options))
    assert mcp_tool_relay.main(argv) == 5
    assert launched == seen


@pytest.mark.parametrize("raw", ["{", "[]"])
def test_the_launcher_starts_nothing_with_options_it_cannot_read(
    monkeypatch, launched, capsys, raw
):
    monkeypatch.setenv(RELAY_OPTIONS_ENV, raw)
    assert mcp_tool_relay.main(["--", "notes"]) == 64
    assert launched == [] and "cannot read its options" in capsys.readouterr().err


def test_the_launcher_needs_a_server(monkeypatch, launched, capsys):
    monkeypatch.setattr(sys, "argv", ["relay"])
    assert mcp_tool_relay.main() == 64
    assert launched == [] and "needs -- <command>" in capsys.readouterr().err


def test_a_harness_that_stops_reading_is_no_failed_start(monkeypatch, launched):
    def closed(*args: Any, **kwargs: Any) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(stub, "_fallback_filtered_child", closed)
    with pytest.raises(BrokenPipeError):
        mcp_tool_relay.main(["--", "notes"])


@pytest.mark.parametrize(
    ("element", "command"),
    [
        ({"args": ["-m", RELAY_MODULE, "--", "npx", "notes"]}, "npx"),
        ({"args": ["-m", RELAY_MODULE]}, ""),
        ({"args": ["-m", "other", "--", "npx"]}, ""),
        ({"url": "https://x.example"}, ""),
    ],
)
def test_the_servers_own_command_is_read_back_from_a_relayed_element(element, command):
    assert relayed_command(element) == command
