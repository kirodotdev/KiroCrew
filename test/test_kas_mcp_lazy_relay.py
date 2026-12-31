"""The lazy launcher's relay, run in this process against an in-memory server.

The launcher's end-to-end tests start it as ``python -I -S kas_mcp_lazy.py``,
a child coverage cannot see. These drive :class:`kas_mcp_lazy.LazyServer`
itself: the server process is replaced by an object that answers JSON-RPC lines
the way an MCP server does, so every relay rule (handshake replay, lists served
from memory, idle stop, restart, the session's open stream) is asserted on what
the launcher writes to each side.
"""

from __future__ import annotations

import io
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from kiro_crew import kas_mcp_lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "k"}},
}
_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def _line(obj: Any) -> bytes:
    return json.dumps(obj).encode("utf-8")


def _request(req_id: Any, method: str, params: Any = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _call(req_id: Any, name: str) -> dict[str, Any]:
    return _request(req_id, "tools/call", {"name": name, "arguments": {}})


class _FakeServer:
    """Answers the launcher's lines like an MCP server, and keeps what it was sent."""

    def __init__(self, tools: list[str]) -> None:
        self.tools = list(tools)
        self.received: list[Any] = []
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.code = 0
        self.ended = threading.Event()
        self.broken = False
        self.silent: set[str] = set()
        self.failing: set[str] = set()
        #: What the handshake answer declares, when a test says.
        self.capabilities: dict[str, Any] | None = None

    def handle(self, raw: bytes) -> None:
        if self.broken:
            raise OSError("broken pipe")
        try:
            msg = json.loads(raw)
        except ValueError:
            msg = None
        if not isinstance(msg, dict):
            self.received.append(raw)
            return
        self.received.append(msg)
        method, req_id = msg.get("method"), msg.get("id")
        if method is None or method in self.silent:
            return
        if method in self.failing:
            self.reply({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "no"}})
            return
        if method == "subscriptions/listen":
            self.reply({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged"})
            return
        if "id" not in msg:
            return
        result: Any
        if method == "tools/list":
            result = {"tools": [{"name": t} for t in self.tools]}
        elif method == "tools/call":
            name = msg["params"]["name"]
            if name not in self.tools:
                self.reply(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": f"Unknown tool {name}"},
                    }
                )
                return
            result = {"content": [{"type": "text", "text": name}]}
        else:
            result = {"answered": method}
            if self.capabilities is not None and method in kas_mcp_lazy._HANDSHAKES:
                result["capabilities"] = self.capabilities
        self.reply({"jsonrpc": "2.0", "id": req_id, "result": result})

    def reply(self, obj: Any) -> None:
        self.lines.put(_line(obj) + b"\n")

    def end(self, code: int | None = None) -> None:
        if code is not None:
            self.code = code
        self.ended.set()
        self.lines.put(b"")

    def methods(self) -> list[Any]:
        return [m.get("method") for m in self.received if isinstance(m, dict)]


class _Stdin:
    def __init__(self, server: _FakeServer) -> None:
        self.server = server

    def write(self, data: bytes) -> None:
        self.server.handle(data.rstrip(b"\n"))

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.server.end()


class _Stdout:
    def __init__(self, server: _FakeServer) -> None:
        self.server = server

    def readline(self) -> bytes:
        return self.server.lines.get()


class _Proc:
    #: Below 2, so the launcher's process-group signal is never sent.
    pid = 0

    def __init__(self, server: _FakeServer) -> None:
        self.server = server
        self.stdin = _Stdin(server)
        self.stdout = _Stdout(server)

    def wait(self, timeout: float | None = None) -> int:
        if not self.server.ended.wait(60.0 if timeout is None else timeout):
            raise subprocess.TimeoutExpired("fake", timeout or 0)
        return self.server.code


class _Out:
    """The launcher's stdout to KAS."""

    def __init__(self) -> None:
        self.raw: list[bytes] = []
        self.broken = False

    def write(self, data: bytes) -> None:
        if self.broken:
            raise OSError("closed")
        self.raw.append(data)

    def flush(self) -> None:
        return None

    def messages(self) -> list[Any]:
        found = []
        for raw in list(self.raw):
            try:
                found.append(json.loads(raw))
            except ValueError:
                found.append(raw)
        return found

    def find(self, req_id: Any) -> dict[str, Any] | None:
        for msg in self.messages():
            if isinstance(msg, dict) and msg.get("id") == req_id and "method" not in msg:
                return msg
        return None

    def notes(self, method: str) -> list[Any]:
        return [m for m in self.messages() if isinstance(m, dict) and m.get("method") == method]


class _Asker:
    def __init__(self) -> None:
        self.opened = 0
        self.closed = 0

    def open(self, on_ask: Any) -> None:
        self.opened += 1
        self.on_ask = on_ask

    def close(self) -> None:
        self.closed += 1


class _Relay:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path | None = None,
        tools: tuple[str, ...] = ("count",),
        idle: float = 0.0,
        recheck: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
        capabilities: dict[str, Any] | None = None,
        slots: kas_mcp_lazy._StartSlots | None = None,
    ) -> None:
        self.servers: list[_FakeServer] = []
        self.tools = list(tools)
        self.refuse = False
        #: Methods each new server leaves unanswered, or answers with an error.
        self.silent: set[str] = set()
        self.failing: set[str] = set()
        relay = self

        class _FakeBackend(kas_mcp_lazy._Backend):
            def __init__(
                self, argv: list[str], slot: int | None = None, taskkill: str | None = None
            ) -> None:
                if relay.refuse:
                    raise OSError("no such server")
                self.taskkill = taskkill
                self.slot = slot
                server = _FakeServer(relay.tools)
                server.silent |= relay.silent
                server.failing |= relay.failing
                server.capabilities = capabilities
                relay.servers.append(server)
                self.proc = _Proc(server)  # type: ignore[assignment]
                self.stopping = False
                self.stopped = threading.Event()
                self.write_broken = False
                self._write_lock = threading.Lock()
                self._writes = queue.SimpleQueue()
                self._writer = None
                self._queued = 0
                self.replayed_listen = False
                self.ready = threading.Event()
                self.ready_ok = False

        monkeypatch.setattr(kas_mcp_lazy, "_Backend", _FakeBackend)
        self.exits: list[int] = []

        caller = threading.current_thread()

        def _exit(code: int) -> None:
            # The test's own thread unwinds as the real exit would; the relay's
            # pump thread returns right after the call, so it only records it.
            self.exits.append(code)
            if threading.current_thread() is caller:
                raise SystemExit(code)

        monkeypatch.setattr(kas_mcp_lazy.os, "_exit", _exit)
        self.out = _Out()
        self.asker = _Asker()
        cache = kas_mcp_lazy._DiskCache(str(tmp_path) if tmp_path else None, "k1")
        self.lazy = kas_mcp_lazy.LazyServer(
            ["srv"],
            idle,
            self.out,
            cache=cache,
            recheck_secs=recheck,
            asker=self.asker,  # type: ignore[arg-type]
            clock=clock,
            slots=slots,
        )

    def send(self, obj: Any) -> None:
        self.lazy.from_client(obj if isinstance(obj, bytes) else _line(obj))

    def answer(self, req_id: Any) -> dict[str, Any]:
        found = wait_until(lambda: self.out.find(req_id), describe=self.out.messages)
        assert found is not None
        return found

    def server(self, index: int = -1) -> _FakeServer:
        return self.servers[index]

    def open(self) -> None:
        """The session's handshake and its ``initialized`` notification."""
        self.send(_INIT)
        assert self.answer(1)["result"]["answered"] == "initialize"
        self.send(_INITIALIZED)

    def idle_stop(self) -> None:
        """Run one step of the idle watch, the session quiet for longer than ``--idle``."""
        backend = self.lazy.backend
        assert backend is not None
        wait_until(lambda: not self.lazy.owed, describe=lambda: self.lazy.owed)
        self.lazy.watch_step()
        assert self.lazy.backend is None
        assert backend.proc.server.ended.is_set()  # type: ignore[attr-defined]

    def close(self) -> None:
        self.lazy.finish(0)


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    made = _Relay(monkeypatch, tmp_path)
    yield made
    made.close()


def test_the_handshake_is_relayed_and_written_to_the_cache(relay: _Relay, tmp_path: Path) -> None:
    relay.open()
    expected = ["initialize", "notifications/initialized"]
    wait_until(lambda: relay.server().methods() == expected, describe=relay.server().methods)
    assert relay.asker.opened == 1
    record = json.loads((tmp_path / "k1.json").read_text())
    assert record["init"]["result"] == kas_mcp_lazy.digest({"answered": "initialize"})
    assert record["init"]["key"] == kas_mcp_lazy.list_key("initialize", _INIT["params"])


def test_a_list_is_recorded_and_answered_from_memory_once_the_server_stops(
    relay: _Relay, tmp_path: Path
) -> None:
    relay.open()
    relay.send(_request(2, "tools/list", {"_meta": {"x": 1}}))
    assert relay.answer(2)["result"] == {"tools": [{"name": "count"}]}
    record = json.loads((tmp_path / "k1.json").read_text())
    assert list(record["lists"].values()) == [{"tools": [{"name": "count"}]}]

    relay.idle_stop()
    assert relay.asker.closed >= 1
    # Only ``_meta`` differs, so the recorded answer is the same request's.
    relay.send(_request(3, "tools/list", {"_meta": {"y": 2}}))
    assert relay.answer(3)["result"] == {"tools": [{"name": "count"}]}
    assert len(relay.servers) == 1


def test_a_call_after_an_idle_stop_restarts_the_server_with_the_handshake_replayed(
    relay: _Relay,
) -> None:
    relay.open()
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    relay.send(_request(3, "logging/setLevel", {"level": "debug"}))
    assert relay.answer(3)["result"] == {"answered": "logging/setLevel"}
    relay.idle_stop()

    relay.tools = ["count", "new"]
    relay.send(_call(4, "count"))
    assert relay.answer(4)["result"]["content"][0]["text"] == "count"
    second = relay.server()
    wait_until(lambda: second.methods().count("tools/list") == 1, describe=second.methods)
    assert second.methods() == [
        "initialize",
        "notifications/initialized",
        "logging/setLevel",
        "tools/call",
        "tools/list",
    ]
    replay = second.received[0]
    assert str(replay["id"]).startswith("kirocrew-lazy-")
    # The replayed answers stay inside the launcher; the changed list is announced.
    changed = wait_until(lambda: relay.out.notes("notifications/tools/list_changed"))
    assert len(changed) == 1
    assert not [m for m in relay.out.messages() if str(m.get("id", "")).startswith("kirocrew")]
    assert relay.lazy.pinned
    assert not relay.lazy.idle_stop_due(float("inf"))


def test_ping_and_set_level_are_answered_here_while_no_server_runs(relay: _Relay) -> None:
    relay.open()
    relay.idle_stop()
    relay.send(_request(5, "ping"))
    relay.send(_request(6, "logging/setLevel", {"level": "info"}))
    assert relay.answer(5)["result"] == {}
    assert relay.answer(6)["result"] == {}
    assert len(relay.servers) == 1
    assert relay.lazy.log_level == "info"

    relay.send(_call(7, "count"))
    relay.answer(7)
    second = relay.server()
    level = [m for m in second.received if m.get("method") == "logging/setLevel"]
    assert level[0]["params"] == {"level": "info"}
    relay.send(_request(8, "ping"))
    assert relay.answer(8)["result"] == {"answered": "ping"}


def test_the_listen_stream_is_replayed_and_its_second_ack_is_held_back(relay: _Relay) -> None:
    relay.open()
    relay.send(_request(9, "subscriptions/listen"))
    wait_until(lambda: relay.out.notes("notifications/subscriptions/acknowledged"))
    assert relay.lazy.listen is not None
    relay.idle_stop()

    relay.send(_call(10, "count"))
    relay.answer(10)
    second = relay.server()
    assert "subscriptions/listen" in second.methods()
    wait_until(lambda: not relay.lazy.backend.replayed_listen)  # type: ignore[union-attr]
    assert len(relay.out.notes("notifications/subscriptions/acknowledged")) == 1

    # The server ends the stream by answering it: the launcher stops replaying it.
    second.reply({"jsonrpc": "2.0", "id": 9, "result": {}})
    assert relay.answer(9)["result"] == {}
    assert relay.lazy.listen is None


def test_a_listen_with_no_server_starts_one_and_is_sent_to_it(relay: _Relay) -> None:
    relay.send(_request(1, "subscriptions/listen"))
    server = relay.server()
    wait_until(lambda: "subscriptions/listen" in server.methods(), describe=server.methods)
    assert relay.lazy.listen == (_line(_request(1, "subscriptions/listen")), "1")


def test_a_server_request_is_answered_only_with_the_id_it_asked(relay: _Relay) -> None:
    relay.open()
    server = relay.server()
    server.reply({"jsonrpc": "2.0", "id": "s1", "method": "sampling/createMessage"})
    wait_until(lambda: relay.out.notes("sampling/createMessage"))
    assert relay.lazy.asked == {'"s1"'}
    assert not relay.lazy.idle_stop_due(float("inf"))

    relay.send({"jsonrpc": "2.0", "id": "s2", "result": {}})
    relay.send({"jsonrpc": "2.0", "id": "s1", "result": {"ok": True}})

    def answers() -> list[Any]:
        return [m for m in server.received if m.get("method") is None and "id" in m]

    wait_until(answers, describe=answers)
    assert answers() == [{"jsonrpc": "2.0", "id": "s1", "result": {"ok": True}}]
    assert relay.lazy.asked == set()


def test_a_list_changed_note_asks_only_the_lists_it_names_again(relay: _Relay) -> None:
    relay.open()
    relay.send(_request(2, "resources/list"))
    relay.send(_request(3, "resources/templates/list"))
    relay.send(_request(4, "tools/list"))
    relay.answer(4)
    assert len(relay.lazy.lists) == 3
    relay.server().reply({"jsonrpc": "2.0", "method": "notifications/resources/list_changed"})
    wait_until(lambda: relay.out.notes("notifications/resources/list_changed"))
    server = relay.server()
    wait_until(lambda: server.methods().count("resources/templates/list") == 2)
    wait_until(lambda: not relay.lazy.owed, describe=lambda: relay.lazy.owed)
    assert server.methods().count("resources/list") == 2
    assert server.methods().count("tools/list") == 1

    relay.idle_stop()
    relay.send(_request(5, "resources/list"))
    assert relay.answer(5)["result"] == {"answered": "resources/list"}
    assert len(relay.servers) == 1  # from memory: the answer is the one after the change


def test_an_unknown_tool_answer_asks_the_lists_again(relay: _Relay) -> None:
    relay.open()
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    server = relay.server()
    server.tools.append("fresh")
    relay.send(_call(3, "missing"))
    assert "Unknown tool" in relay.answer(3)["error"]["message"]
    wait_until(lambda: relay.out.notes("notifications/tools/list_changed"))
    assert relay.lazy.lists[kas_mcp_lazy.list_key("tools/list", None)] == {
        "tools": [{"name": "count"}, {"name": "fresh"}]
    }


def test_an_unchanged_recheck_announces_nothing(relay: _Relay) -> None:
    relay.open()
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    relay.send(_call(3, "missing"))
    relay.answer(3)
    server = relay.server()
    wait_until(lambda: server.methods().count("tools/list") == 2, describe=server.methods)
    wait_until(lambda: not relay.lazy.owed, describe=lambda: relay.lazy.owed)
    assert relay.out.notes("notifications/tools/list_changed") == []


def test_a_server_that_exits_on_its_own_ends_the_launcher_with_its_status(
    relay: _Relay,
) -> None:
    relay.open()
    relay.server().end(3)
    wait_until(lambda: relay.exits, describe=lambda: relay.exits)
    assert relay.exits == [3]
    assert relay.lazy.exit_code == 3
    assert relay.lazy.done.is_set()


@pytest.mark.skipif(os.name == "nt", reason="no exit code names a signal on Windows")
def test_a_server_killed_by_a_signal_ends_the_launcher_with_128_plus_the_signal(
    relay: _Relay,
) -> None:
    relay.open()
    relay.server().end(-9)
    wait_until(lambda: relay.exits, describe=lambda: relay.exits)
    assert relay.exits == [137]


def test_a_restart_that_fails_answers_the_request_with_an_error(
    relay: _Relay, capsys: pytest.CaptureFixture[str]
) -> None:
    relay.open()
    relay.idle_stop()
    relay.refuse = True
    relay.send(_call(4, "count"))
    assert relay.answer(4)["error"]["message"] == "the MCP server did not start again"
    assert "did not start again: no such server" in capsys.readouterr().err


def test_a_first_start_that_fails_ends_the_launcher_with_127(
    relay: _Relay, capsys: pytest.CaptureFixture[str]
) -> None:
    relay.refuse = True
    with pytest.raises(SystemExit):
        relay.send(_INIT)
    assert relay.exits == [127]
    assert relay.lazy.exit_code == 127
    assert "did not start: no such server" in capsys.readouterr().err
    assert relay.answer(1)["error"]["message"].endswith(" no such server")


def test_a_replayed_handshake_that_fails_answers_the_call_with_an_error(relay: _Relay) -> None:
    relay.open()
    relay.idle_stop()
    relay.failing.add("initialize")
    relay.send(_call(4, "count"))
    assert relay.answer(4)["error"]["message"] == "the MCP server did not start again"


def test_a_call_after_a_refused_replayed_handshake_starts_a_new_server(relay: _Relay) -> None:
    relay.open()
    relay.idle_stop()
    relay.failing.add("initialize")
    relay.send(_call(4, "count"))
    assert "error" in relay.answer(4)
    refused = relay.server()

    relay.failing.clear()
    relay.send(_call(5, "count"))
    assert relay.answer(5)["result"]["content"][0]["text"] == "count"
    assert relay.server() is not refused
    assert "tools/call" not in refused.methods()
    wait_until(
        lambda: len(relay.lazy.running) == 1, describe=lambda: relay.lazy.running
    )  # the refused process was stopped
    assert relay.exits == []


def test_a_server_that_stops_reading_gets_an_error_answer(relay: _Relay) -> None:
    relay.open()
    relay.server().broken = True
    relay.send(_call(2, "count"))
    assert relay.answer(2)["error"]["message"] == "the MCP server is not accepting requests"
    assert "2" not in relay.lazy.owed


def test_lines_that_are_not_json_objects_pass_through(relay: _Relay) -> None:
    relay.send(b"not json")
    assert relay.servers == []
    relay.open()
    relay.send(b"[1, 2]")
    wait_until(lambda: b"[1, 2]" in relay.server().received, describe=relay.server().methods)
    relay.server().reply("plain")
    relay.server().lines.put(b"not json either\n")
    wait_until(lambda: b"not json either\n" in relay.out.raw, describe=lambda: relay.out.raw)
    assert b'"plain"\n' in relay.out.raw


def test_a_notification_waits_for_the_handshake_answer(relay: _Relay) -> None:
    relay.silent.add("initialize")
    relay.send(_INIT)
    relay.send(_INITIALIZED)
    server = relay.server()
    wait_until(server.methods, describe=server.methods)
    assert server.methods() == ["initialize"]
    assert relay.lazy.initialized_seen

    server.reply({"jsonrpc": "2.0", "id": 1, "result": {}})
    relay.answer(1)
    wait_until(lambda: relay.lazy.backend.ready.is_set())  # type: ignore[union-attr]
    relay.send({"jsonrpc": "2.0", "method": "notifications/cancelled"})
    wait_until(lambda: len(server.methods()) == 2, describe=server.methods)
    assert server.methods() == ["initialize", "notifications/cancelled"]


def test_a_session_with_no_handshake_starts_its_server_on_the_first_request(
    relay: _Relay,
) -> None:
    relay.send(_request(1, "subscriptions/listen"))
    relay.send(_call(2, "count"))
    assert relay.answer(2)["result"]["content"][0]["text"] == "count"
    server = relay.server()
    assert server.methods() == ["subscriptions/listen", "tools/call"]
    assert relay.asker.opened == 1


def test_a_stateless_server_is_asked_its_lists_again_with_the_session_envelope(
    relay: _Relay,
) -> None:
    meta = {"io.modelcontextprotocol/clientInfo": {"name": "k"}}
    relay.send(_request(1, "server/discover", {"_meta": meta}))
    assert relay.answer(1)["result"] == {"answered": "server/discover"}
    relay.send(_request(2, "tools/list", {"_meta": meta}))
    relay.answer(2)
    relay.idle_stop()

    relay.send(_call(3, "count"))
    relay.answer(3)
    second = relay.server()
    wait_until(lambda: "tools/list" in second.methods(), describe=second.methods)
    assert second.methods()[0] == "server/discover"
    asked = [m for m in second.received if m.get("method") == "tools/list"][0]
    assert asked["params"] == {"_meta": meta}


def test_a_list_served_from_memory_after_the_recheck_time_warms_the_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    made = _Relay(monkeypatch, tmp_path, recheck=0.0)
    try:
        made.open()
        made.send(_request(2, "tools/list"))
        made.answer(2)
        made.idle_stop()
        made.tools = ["count", "late"]
        made.send(_request(3, "tools/list"))
        assert made.answer(3)["result"] == {"tools": [{"name": "count"}]}
        wait_until(lambda: len(made.servers) == 2, describe=lambda: made.servers)
        second = made.server()
        wait_until(lambda: "tools/list" in second.methods(), describe=second.methods)
        changed = wait_until(lambda: made.out.notes("notifications/tools/list_changed"))
        assert len(changed) == 1
    finally:
        made.close()


def test_a_warm_start_after_the_launcher_finished_starts_nothing(relay: _Relay) -> None:
    relay.lazy.finish(0)
    relay.lazy._warm()
    assert relay.servers == []


def test_the_idle_watch_asks_a_pinned_server_its_lists_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    made = _Relay(monkeypatch, tmp_path, recheck=0.0)
    try:
        made.open()
        made.send(_request(2, "tools/list"))
        made.answer(2)
        made.send(_call(3, "count"))
        made.answer(3)
        server = made.server()
        before = server.methods().count("tools/list")
        made.lazy.watch_step()
        assert made.lazy.backend is not None
        wait_until(lambda: server.methods().count("tools/list") == before + 1)
    finally:
        made.close()


def test_a_session_start_ask_waits_for_the_lists_asked_again(relay: _Relay) -> None:
    assert relay.lazy.answer_ask() is False
    relay.open()
    assert relay.lazy.answer_ask() is False  # no list recorded yet
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    relay.server().tools.append("now")
    assert relay.lazy.answer_ask() is True
    assert relay.lazy.lists[kas_mcp_lazy.list_key("tools/list", None)]["tools"][-1] == {
        "name": "now"
    }


def test_a_refresh_answered_with_an_error_keeps_the_recorded_list(relay: _Relay) -> None:
    relay.open()
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    server = relay.server()
    server.failing.add("tools/list")
    server.tools.append("never")
    assert relay.lazy.answer_ask() is False  # the session start asks another launcher
    assert relay.lazy.lists[kas_mcp_lazy.list_key("tools/list", None)] == {
        "tools": [{"name": "count"}]
    }


def test_a_closed_output_ends_the_launcher(relay: _Relay) -> None:
    relay.open()
    relay.out.broken = True
    relay.send(_request(2, "ping"))
    wait_until(lambda: relay.lazy.done.is_set())
    assert relay.lazy.exit_code == 0
    assert relay.lazy.backend is None


def test_run_reads_lines_until_stdin_ends(relay: _Relay, monkeypatch) -> None:
    # The lines are read to the last one, however late the relay's thread is scheduled.
    monkeypatch.setattr(kas_mcp_lazy, "_STOP_GRACE_SECS", default_timeout())
    stdin = io.BytesIO(_line(_INIT) + b"\n\n" + _line(_request(2, "ping")) + b"\n")
    assert relay.lazy.run(stdin) == 0
    assert relay.answer(1)["result"] == {"answered": "initialize"}
    assert relay.servers[0].ended.is_set()


def test_run_stops_reading_once_the_launcher_is_done(relay: _Relay) -> None:
    relay.lazy.done.set()
    relay.lazy.exit_code = 4
    assert relay.lazy.run(io.BytesIO(_line(_INIT) + b"\n")) == 4
    assert relay.servers == []


def test_the_same_handshake_answer_is_not_written_twice(relay: _Relay, tmp_path: Path) -> None:
    relay.lazy._record(None, {"a": 1})  # no handshake yet: nothing to key it by
    assert not (tmp_path / "k1.json").exists()
    relay.open()
    path = tmp_path / "k1.json"
    path.write_text("{}")
    relay.lazy._record(None, {"answered": "initialize"})
    assert path.read_text() == "{}"
    relay.lazy._record("tools/list\0null", {"tools": []})
    assert json.loads(path.read_text())["lists"] == {"tools/list\0null": {"tools": []}}
    path.write_text("{}")
    relay.lazy._record("tools/list\0null", {"tools": []})
    assert path.read_text() == "{}"


class _OpenStdin:
    """The engine's end of stdin: lines as they are sent, end of file at :meth:`close`."""

    def __init__(self) -> None:
        self.lines: queue.Queue[bytes] = queue.Queue()

    def send(self, obj: Any) -> None:
        self.lines.put(_line(obj) + b"\n")

    def close(self) -> None:
        self.lines.put(b"")

    def readline(self) -> bytes:
        return self.lines.get(timeout=FALLBACK_TIMEOUT_SECS)


def test_a_server_that_pings_during_a_replayed_handshake_gets_its_answer(relay: _Relay) -> None:
    """The call that restarted the server waits for that handshake, and what follows it
    keeps its place; only the reply goes ahead."""
    relay.open()
    relay.idle_stop()
    relay.silent = {"initialize"}
    stdin = _OpenStdin()
    running = threading.Thread(target=relay.lazy.run, args=(stdin,), daemon=True)
    running.start()
    stdin.send(_call(5, "count"))
    wait_until(lambda: len(relay.servers) == 2 and "initialize" in relay.server().methods())
    server = relay.server()
    stdin.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
    server.reply(_request("s1", "ping"))
    wait_until(
        lambda: any(m.get("method") == "ping" for m in relay.out.messages()),
        describe=relay.out.messages,
    )
    pong = {"jsonrpc": "2.0", "id": "s1", "result": {}}
    stdin.send(pong)
    wait_until(lambda: pong in server.received, describe=lambda: server.received)
    assert "tools/call" not in server.methods()

    replay = next(m for m in server.received if m.get("method") == "initialize")
    server.reply({"jsonrpc": "2.0", "id": replay["id"], "result": {}})
    assert "result" in relay.answer(5)
    wait_until(lambda: "notifications/roots/list_changed" in server.methods())
    order = [m for m in server.methods() if m in ("tools/call", "notifications/roots/list_changed")]
    assert order == ["tools/call", "notifications/roots/list_changed"]
    stdin.close()
    running.join(FALLBACK_TIMEOUT_SECS)
    assert not running.is_alive()


def test_a_line_read_after_the_launcher_ends_starts_no_server(relay: _Relay) -> None:
    relay.open()
    relay.lazy.finish(0)
    relay.send(_call(5, "a"))
    assert len(relay.servers) == 1


def test_an_error_on_the_relay_thread_ends_the_launcher(relay: _Relay, monkeypatch) -> None:
    def _broken(_line: bytes) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(relay.lazy, "from_client", _broken)
    monkeypatch.setattr(kas_mcp_lazy.sys, "excepthook", lambda *_a: None)
    lines = kas_mcp_lazy._Lines()
    lines.put(b"{}")
    with pytest.raises(SystemExit):
        relay.lazy._relay_lines(lines)
    assert relay.exits == [1]


@pytest.mark.parametrize("restart", ["list", "call"])
def test_a_client_with_no_handshake_gets_a_changed_list_after_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, restart: str
) -> None:
    """The restarted server is asked the list with the request's own envelope."""
    made = _Relay(monkeypatch, tmp_path, recheck=0.0)
    meta = {"clientInfo": {"name": "k"}}
    try:
        made.send(_request(1, "tools/list", {"_meta": meta}))
        made.answer(1)
        made.idle_stop()
        made.tools = ["count", "late"]
        if restart == "list":
            made.send(_request(2, "tools/list", {"_meta": meta}))
        else:
            made.send(_request(2, "tools/call", {"name": "count", "_meta": meta}))
        made.answer(2)
        wait_until(lambda: made.out.notes("notifications/tools/list_changed"))
        asked = [m for m in made.server().received if m.get("method") == "tools/list"]
        assert [m["params"] for m in asked] == [{"_meta": meta}]
        made.send(_request(3, "tools/list", {"_meta": meta}))
        assert [t["name"] for t in made.answer(3)["result"]["tools"]] == ["count", "late"]
    finally:
        made.close()


def test_a_request_the_server_cancels_does_not_keep_it_running(relay: _Relay) -> None:
    relay.open()
    server = relay.server()
    server.reply(_request("s1", "roots/list"))
    wait_until(lambda: relay.lazy.asked == {'"s1"'}, describe=lambda: relay.lazy.asked)
    server.reply(
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "s1"}}
    )
    wait_until(lambda: not relay.lazy.asked, describe=lambda: relay.lazy.asked)
    relay.idle_stop()


def test_a_request_the_client_cancels_does_not_keep_the_server_running(relay: _Relay) -> None:
    relay.silent = {"resources/list"}
    relay.open()
    relay.send(_request(2, "resources/list"))
    assert relay.lazy.owed
    relay.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
    assert not relay.lazy.owed
    relay.idle_stop()


def test_a_cancel_that_names_the_handshake_leaves_it_owed(relay: _Relay) -> None:
    relay.silent = {"initialize"}
    relay.send(_INIT)
    for params in ({"requestId": 1}, {"requestId": "other"}, None):
        relay.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params})
    assert list(relay.lazy.owed.values()) == ["\0init"]


@pytest.mark.parametrize("stopped", [False, True])
def test_a_listen_the_client_cancelled_is_not_sent_to_the_next_server(
    relay: _Relay, stopped: bool
) -> None:
    relay.open()
    relay.send(_request("l:0", "subscriptions/listen"))
    cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "l:0"}}
    if not stopped:
        relay.send(cancel)
        wait_until(lambda: "notifications/cancelled" in relay.server().methods())
    relay.idle_stop()
    if stopped:
        relay.send(cancel)
    relay.send(_call(2, "count"))
    relay.answer(2)
    assert "subscriptions/listen" not in relay.server().methods()


def test_a_list_the_server_says_changed_is_asked_again_for_the_file(
    relay: _Relay, tmp_path: Path
) -> None:
    """The client may not ask for it again, and the next session is declared by the file."""
    relay.open()
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    server = relay.server()
    server.tools = ["late"]
    server.reply({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    def _recorded() -> list[str]:
        lists = json.loads((tmp_path / "k1.json").read_text())["lists"]
        return [t["name"] for t in lists["tools/list\0null"]["tools"]]

    wait_until(lambda: _recorded() == ["late"], describe=_recorded)
    wait_until(lambda: not relay.lazy.owed, describe=lambda: relay.lazy.owed)
    # The client was told once, by the server's own notification.
    assert len(relay.out.notes("notifications/tools/list_changed")) == 1
