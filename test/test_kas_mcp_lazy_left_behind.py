"""What the lazy launcher leaves behind when a write, a start or a handshake fails: nothing.

A server that will not answer its replayed handshake is let go, a record that was not
written is written again, a refused re-ask is asked again, and what a stopped server says
last ends no stream. The fakes are those of the relay's own tests.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from test_kas_mcp_lazy_owed_and_bounds import _Backend, _server
from test_kas_mcp_lazy_relay import _call, _line, _Relay, _request

from kiro_crew import kas_mcp_lazy as lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_TOOLS = lazy.list_key("tools/list", None)
_LISTEN = _request(9, "subscriptions/listen")


def _cancel(req_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": lazy._CANCELLED, "params": {"requestId": req_id}}


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    made = _Relay(monkeypatch, tmp_path)
    yield made
    made.close()


# -- the launch ------------------------------------------------------------------
def test_run_as_a_file_it_needs_nothing_of_the_package(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-I", "-S", lazy.__file__, "--mode", "nothing", "--", "srv"],
        cwd=tmp_path,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.stderr.decode().strip() == lazy._USAGE


# -- the handshake ---------------------------------------------------------------
@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX: no list socket on Windows")
def test_a_handshake_is_relayed_with_no_descriptor_left_for_the_list_socket(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asker = lazy._AskSocket(None, None)
    asker.path = str(tmp_path / "s")
    relay.lazy.asker = asker

    def none_left(*_args: Any) -> Any:
        raise OSError(24, "Too many open files")

    with monkeypatch.context() as m:
        m.setattr(lazy.socket, "socket", none_left)
        relay.open()
    assert asker.sock is None


def test_a_restarted_server_that_never_answers_its_handshake_is_let_go(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay.open()
    relay.idle_stop()
    relay.silent = {"initialize"}
    with monkeypatch.context() as m:
        m.setattr(lazy, "_REPLAY_TIMEOUT_SECS", 0.0)
        relay.send(_call(4, "count"))
    assert "did not start again" in relay.answer(4)["error"]["message"]
    assert relay.lazy.backend is None and relay.lazy.owed == {}
    stuck = relay.server()
    wait_until(stuck.ended.is_set, describe=stuck.methods)
    relay.silent = set()
    relay.send(_call(5, "count"))
    assert "result" in relay.answer(5)
    assert len(relay.servers) == 3 and relay.exits == []


def test_a_restarted_server_that_closed_its_stdin_is_let_go_by_the_next_request(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    ends: list[Any] = []

    class _Closed(list):
        def append(self, server: Any) -> None:
            if len(self) == 1:  # it lives on: its own exit would end the launcher
                server.broken = True
                ends.append(server.end)
                server.end = lambda code=None: None
            super().append(server)

    relay.open()
    relay.idle_stop()
    relay.servers = _Closed(relay.servers)
    relay.send(_call(4, "count"))
    assert "error" in relay.answer(4)
    monkeypatch.setattr(lazy, "_STOP_GRACE_SECS", 0.0)
    relay.send(_call(5, "count"))
    ends[0]()  # let go by now: its exit is the launcher's own choice
    assert "result" in relay.answer(5)
    assert len(relay.servers) == 3


# -- the record ------------------------------------------------------------------
def test_a_list_whose_write_failed_is_written_by_the_next_same_answer(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    relay.open()
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    relay.server().tools = ["renamed"]

    def full(*_args: Any) -> None:
        raise OSError(28, "No space left on device")

    def kept() -> Any:
        return json.loads((tmp_path / "k1.json").read_text())["lists"][_TOOLS]["tools"]

    with monkeypatch.context() as m:
        m.setattr(lazy.os, "replace", full)
        assert relay.lazy.answer_ask() is False, "the file still holds the old list"
    assert kept() == [{"name": "count"}]
    assert relay.lazy.answer_ask() is True
    assert kept() == [{"name": "renamed"}]


def test_a_changed_list_the_server_could_not_be_asked_for_is_asked_later() -> None:
    class _Full(_Backend):
        sent: list[Any] = []

        def write(self, line: bytes, on_fail: Any = None, capped: bool = True) -> bool:
            if self.takes:
                self.sent.append(json.loads(line)["method"])
            return self.takes

    backend = _Full(takes=False)
    server, _out = _server(backend)
    server._keep_list(_TOOLS, {"tools": []})
    server._from_server(backend, b'{"method":"notifications/tools/list_changed"}')
    assert server.lists == {} and server.owed == {}
    backend.takes = True
    server.from_client(_line(_call(1, "count")))
    assert backend.sent == ["tools/call", "tools/list"]


# -- a stop ----------------------------------------------------------------------
def test_an_idle_stop_does_not_end_the_clients_stream(relay: _Relay) -> None:
    relay.open()
    relay.send(_LISTEN)
    first = relay.server()
    wait_until(lambda: relay.out.notes(lazy._LISTEN_ACK), describe=relay.out.messages)
    end = first.end

    def graceful(code: int | None = None) -> None:
        first.reply({"jsonrpc": "2.0", "id": 9, "result": {}})
        first.reply(_request("s1", "roots/list"))
        end(code)

    first.end = graceful  # type: ignore[method-assign]
    relay.idle_stop()
    wait_until(first.lines.empty, describe=first.methods)
    relay.send(_call(10, "count"))
    relay.answer(10)
    assert "subscriptions/listen" in relay.server().methods()
    assert relay.out.find(9) is None and relay.lazy.asked == set()


def test_a_server_that_outlives_its_kill_is_not_waited_for_twice() -> None:
    class _Unkillable:
        pid, stdin = 0, io.BytesIO()

        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired("srv", timeout or 0)

    backend = lazy._Backend.__new__(lazy._Backend)
    backend.proc = _Unkillable()  # type: ignore[assignment]
    backend._write_lock, backend._writer = lazy.threading.Lock(), None
    backend.stopped = threading.Event()
    server, _out = _server(None)
    server.running.append(backend)
    server._stop_backend(backend)
    assert server.running == []


# -- cancellations ---------------------------------------------------------------
def test_a_cancelled_stream_is_ended_on_a_server_whose_queue_is_full() -> None:
    class _Full(_Backend):
        sent: list[bytes] = []

        def write(self, line: bytes, on_fail: Any = None, capped: bool = True) -> bool:
            if not capped:
                self.sent.append(line)
            return not capped

    backend = _Full(takes=True)
    server, _out = _server(backend)
    server.listen = (_line(_LISTEN), "9")
    server.from_client(_line(_cancel(9)))
    assert server.listen is None and backend.sent == [_line(_cancel(9))]


def test_a_call_stopped_before_it_was_sent_never_reaches_the_server(relay: _Relay) -> None:
    """One waits for the replayed handshake, one in line behind it; both are stopped."""
    relay.open()
    relay.idle_stop()
    relay.silent = {"initialize"}

    def lines():
        yield _line(_call(4, "count")) + b"\n"
        wait_until(lambda: len(relay.servers) == 2 and relay.server().received)
        second = relay.server()
        for msg in (_call(5, "count"), _cancel(4), _cancel(5)):
            yield _line(msg) + b"\n"
        # Read after the reader took both cancellations: now the handshake is answered.
        second.reply({"jsonrpc": "2.0", "id": second.received[0]["id"], "result": {}})
        yield _line(_call(6, "count")) + b"\n"
        relay.answer(6)
        yield b""

    reads = lines()

    class _In:
        readline = staticmethod(lambda: next(reads))

    relay.lazy.run(_In())
    called = [m["id"] for m in relay.server().received if m.get("method") == "tools/call"]
    assert called == [6]
    assert relay.out.find(4) is None and relay.out.find(5) is None
    assert relay.lazy.cancelled == set() and relay.lazy.owed == {}


def test_a_huge_handshake_answer_leaves_the_record_small(relay: _Relay, tmp_path: Path) -> None:
    """The generation reader stops at a bound the lists alone must fit in."""
    relay.lazy._record(None, {"icons": "x" * (4 << 20)})
    relay.lazy.init_key = "k"
    relay.lazy._record(None, {"icons": "x" * (4 << 20)})
    relay.lazy._keep_list(_TOOLS, {"tools": []})
    assert (tmp_path / "k1.json").stat().st_size < 4096
    relay.lazy._record(None, {"icons": "y"})
    assert relay.lazy.disk["lists"] == {}, "another answer may come with other lists"


def test_a_call_during_an_idle_stop_starts_the_next_server_once_the_old_one_ended(
    relay: _Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server that holds a fixed port or a lock file would meet its own old process."""
    relay.open()
    old = relay.lazy.backend
    assert old is not None
    entered, release = threading.Event(), threading.Event()
    stop, wait = old.stop, getattr(relay.lazy, "_wait_unlocked", None)

    def slow_stop() -> None:
        entered.set()
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        stop()

    seen: list[int] = []

    def waited(event: Any, secs: float | None = None) -> None:
        seen.append(len(relay.servers))
        release.set()
        assert wait is not None
        wait(event, secs)

    monkeypatch.setattr(old, "stop", slow_stop)
    stopping = threading.Thread(target=relay.lazy.watch_step)
    stopping.start()
    try:
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(relay.lazy, "_wait_unlocked", waited, raising=False)
        relay.send(_call(4, "count"))
        assert "result" in relay.answer(4)
    finally:
        release.set()
        stopping.join(FALLBACK_TIMEOUT_SECS)
    assert seen[:1] == [1], "the next server was started beside the one still stopping"
    assert len(relay.servers) == 2 and relay.exits == []


def test_a_call_the_server_was_not_sent_does_not_keep_it_running() -> None:
    server, _out = _server(_Backend(takes=False))
    server.from_client(_line(_call(4, "count")))
    assert server.pinned is False
