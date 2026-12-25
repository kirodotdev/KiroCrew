"""What the lazy launcher owes and keeps stays bounded, and a stop takes the whole tree.

A list the launcher asks again but cannot send is owed nothing (an owed answer keeps the
server from going idle and a session start's ask waiting), and the list answers it keeps
are capped in count and bytes. A launcher that ends leaves no server behind.
"""

from __future__ import annotations

import io
import json
import os
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import kas_mcp_lazy as lazy
from kiro_crew import kas_mcp_lazy_records as records
from kiro_crew.mcp_gateway import per_chat_record
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_TOOLS = lazy.list_key("tools/list", {})


class _Backend:
    """A running server whose writes are refused, or taken and failed later."""

    def __init__(self, takes: bool) -> None:
        self.takes = takes
        self.failed: list[Any] = []
        self.ready = SimpleNamespace(is_set=lambda: True)
        self.ready_ok = True
        self.replayed_listen = False
        self.stopping = False
        self.stopped = threading.Event()
        self.slot: int | None = None
        self.marked: list[bool] = []

    def write(self, line: bytes, on_fail: Any = None) -> bool:
        if self.takes:
            self.failed.append(on_fail)
        return self.takes

    def mark_ready(self, ok: bool) -> None:
        self.marked.append(ok)

    def stop(self) -> None:
        pass


def _server(backend: Any, cache: Any = None) -> tuple[lazy.LazyServer, io.BytesIO]:
    out = io.BytesIO()
    server = lazy.LazyServer(["srv"], 0.0, out, cache=cache)
    server.backend = backend
    return server, out


# -- owed --


def test_a_refresh_the_server_queue_refuses_leaves_nothing_owed():
    server, _out = _server(_Backend(takes=False))
    server.lists = {_TOOLS: {"tools": []}, lazy.list_key("prompts/list", {}): {}}
    assert server.answer_ask() is False  # at once: no answer is coming
    assert server.owed == {} and server.ask_waiters == []
    assert server.idle_stop_due(float("inf"))


def test_a_refresh_the_writer_fails_later_leaves_nothing_owed():
    backend = _Backend(takes=True)
    server, _out = _server(backend)
    server.lists = {_TOOLS: {"tools": []}}
    with server.lock:
        server._recheck_lists(backend)
    assert len(server.owed) == 1 and not server.idle_stop_due(server.refresh_asked_at)
    (failed,) = backend.failed
    failed()
    assert server.owed == {} and server.idle_stop_due(server.refresh_asked_at)


def test_a_replayed_handshake_that_is_not_sent_is_not_waited_for():
    backend = _Backend(takes=False)
    server, _out = _server(backend)
    server._ask_server(backend, {"jsonrpc": "2.0", "method": "initialize"}, "\0replay")
    assert server.owed == {} and backend.marked == [False]


def test_a_handshake_that_is_not_sent_gets_an_error_answer():
    backend = _Backend(takes=False)
    server, out = _server(backend)
    server.from_client(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}')
    assert json.loads(out.getvalue())["error"]["message"].endswith("not accepting requests")
    assert server.owed == {} and backend.marked == [False]


# -- the lists it keeps --


def _answer(server: lazy.LazyServer, params: Any, result: Any) -> None:
    """The server answers one of the client's ``tools/list`` requests with *result*."""
    server.owed["7"] = lazy.list_key("tools/list", params)
    msg = {"jsonrpc": "2.0", "id": 7, "result": result}
    server._from_server(server.backend, json.dumps(msg).encode())


def test_the_bounds_are_the_ones_gatewayd_keeps_its_record_within():
    for name in ("MAX_LISTS", "MAX_LIST_KEY_BYTES", "MAX_ANSWER_BYTES", "MAX_RECORD_BYTES"):
        assert getattr(lazy, name) == getattr(per_chat_record, name), name


def test_paging_through_a_catalog_keeps_the_first_pages_and_relays_every_one(tmp_path):
    cache = lazy._DiskCache(str(tmp_path), "k")
    server, out = _server(_Backend(takes=True), cache)
    pages = lazy.MAX_LISTS * 3
    _answer(server, {}, {"tools": [], "nextCursor": "0"})
    for page in range(1, pages):
        _answer(server, {"cursor": str(page)}, {"tools": [{"name": f"t{page}"}]})
    assert len(out.getvalue().splitlines()) == pages
    assert len(server.lists) == lazy.MAX_LISTS and _TOOLS in server.lists
    kept = json.loads((tmp_path / "k.json").read_text())["lists"]
    assert len(kept) == lazy.MAX_LISTS and _TOOLS in kept
    # Only what is kept is asked again.
    server._recheck_lists(server.backend)
    assert len(server.owed) == lazy.MAX_LISTS


@pytest.mark.parametrize(
    "params, size",
    [({}, lazy.MAX_ANSWER_BYTES), ({"cursor": "c" * lazy.MAX_LIST_KEY_BYTES}, 1)],
    ids=["answer", "key"],
)
def test_one_answer_or_key_past_its_cap_is_relayed_and_not_kept(tmp_path, params, size):
    server, out = _server(_Backend(takes=True), lazy._DiskCache(str(tmp_path), "k"))
    _answer(server, params, {"tools": "x" * size})
    assert len(out.getvalue()) > size
    assert server.lists == {} and not (tmp_path / "k.json").exists()


def test_the_kept_answers_stay_under_the_byte_cap_together():
    server, _out = _server(_Backend(takes=True))
    for page in range(5):
        _answer(server, {"cursor": page}, {"tools": "x" * (lazy.MAX_ANSWER_BYTES // 2)})
    assert len(server.lists) == 3
    assert len(json.dumps(server.lists, separators=(",", ":"))) <= lazy.MAX_RECORD_BYTES


def test_a_kept_answer_that_grows_past_its_cap_is_dropped_and_announced(tmp_path):
    server, out = _server(_Backend(takes=True), lazy._DiskCache(str(tmp_path), "k"))
    _answer(server, {}, {"tools": []})
    grown = {"tools": "x" * lazy.MAX_ANSWER_BYTES}
    server._refreshed(_TOOLS, {"result": grown})
    assert server.lists == {}  # the next request for it goes to the server
    assert json.loads((tmp_path / "k.json").read_text())["lists"] == {}
    assert json.loads(out.getvalue().splitlines()[-1])["method"].endswith("tools/list_changed")


# -- a list the server never answers --


def test_a_list_still_unanswered_is_not_asked_a_second_time():
    backend = _Backend(takes=True)
    server, _out = _server(backend)
    server.lists = {_TOOLS: {"tools": []}, lazy.list_key("prompts/list", {}): {}}
    for _ in range(5):
        server._recheck_lists(backend)
    assert len(backend.failed) == len(server.owed) == 2


def test_a_server_that_never_answers_a_refresh_still_goes_idle():
    backend = _Backend(takes=True)
    server, _out = _server(backend)
    server.lists = {_TOOLS: {"tools": []}}
    server._recheck_lists(backend)
    asked = server.refresh_asked_at
    assert not server.idle_stop_due(asked + server.recheck_secs / 2)
    server._recheck_lists(backend)  # the periodic one does not restart the window
    assert server.idle_stop_due(asked + server.recheck_secs)
    server.owed["7"] = ""  # the session's own request keeps it, however old
    assert not server.idle_stop_due(asked + server.recheck_secs)


def test_an_ask_that_times_out_leaves_no_waiter(monkeypatch):
    monkeypatch.setattr(lazy, "_ASK_ANSWER_SECS", 0.0)
    server, _out = _server(_Backend(takes=True))
    server.lists = {_TOOLS: {"tools": []}}
    assert server.answer_ask() is False
    assert server.ask_waiters == []


@pytest.mark.parametrize("answer", [{"result": {"tools": []}}, {"error": {"code": -1}}])
def test_an_ask_is_answered_yes_only_when_the_server_gave_the_list(answer):
    """An error keeps the list held and sends the session start to the next launcher."""

    class _Answers(_Backend):
        def write(self, line: bytes, on_fail: Any = None) -> bool:
            asked = json.loads(line)
            reply = {"jsonrpc": "2.0", "id": asked["id"], **answer}
            server._from_server(self, json.dumps(reply).encode())
            return True

    server, _out = _server(None)
    backend: Any = _Answers(takes=True)
    server.backend = backend
    server.lock = threading.RLock()  # the server's answer comes on this thread
    server.lists = {_TOOLS: {"tools": []}}
    assert server.answer_ask() is ("result" in answer)
    assert server.lists == {_TOOLS: {"tools": []}} and server.owed == {}


# -- asked --


def test_what_the_server_may_ask_at_once_is_bounded():
    """Past the count, or under an id too long to keep, a request of the server gets an
    error and never reaches the session; those the session holds keep their way back."""
    written: list[dict[str, Any]] = []

    class _Told(_Backend):
        def write(self, line: bytes, on_fail: Any = None, capped: bool = True) -> bool:
            written.append(json.loads(line))
            return True

    backend: Any = _Told(takes=True)
    server, out = _server(backend)

    def ask(req_id: Any) -> None:
        msg = {"jsonrpc": "2.0", "id": req_id, "method": "elicitation/create"}
        server._from_server(backend, json.dumps(msg).encode())

    ask("x" * records.MAX_ASKED_ID_CHARS)
    for n in range(records.MAX_ASKED + 1):
        ask(n)
    refused = [m["id"] for m in written]
    assert refused == ["x" * records.MAX_ASKED_ID_CHARS, records.MAX_ASKED]
    assert all("error" in m for m in written) and len(server.asked) == records.MAX_ASKED
    assert len(out.getvalue().splitlines()) == records.MAX_ASKED

    server._client_answer({"id": 0, "result": {}}, b'{"id":0,"result":{}}')
    ask("next")
    assert len(written) == 3 and len(server.asked) == records.MAX_ASKED


def test_the_bounds_are_the_fronts():
    from kiro_crew.mcp_gateway import http_front_events as front

    assert records.MAX_ASKED == front.MAX_OPEN_ASKS
    assert records.MAX_ASKED_ID_CHARS == front.MAX_ASK_ID_CHARS


# -- this process ending in the middle of a stop --


class _Stubborn:
    """A server that ignores stdin EOF and SIGTERM, and what it was sent."""

    def __init__(self) -> None:
        self.signals: list[str] = []
        self.stops = 0
        self.stopped = threading.Event()
        self.proc = SimpleNamespace(wait=self._wait)

    @staticmethod
    def _wait(_timeout: float) -> int:
        raise lazy.subprocess.TimeoutExpired("srv", 0)

    def _signal_group(self, kill: bool = False) -> None:
        self.signals.append("KILL" if kill else "TERM")

    def stop(self) -> None:
        self.stops += 1


def test_a_server_whose_stop_was_cut_short_is_ended_before_the_launcher_goes():
    server, _out = _server(None)
    stubborn: Any = _Stubborn()
    server.running = [stubborn]  # another stop holds it: ``backend`` is None already
    assert server.run(io.BytesIO(b"")) == 0
    assert stubborn.signals == ["TERM", "KILL"]


def test_a_signal_during_a_stop_ends_the_server_before_the_exit(monkeypatch):
    handlers: dict[int, Any] = {}
    stubborn: Any = _Stubborn()
    monkeypatch.setattr(lazy.signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))

    class _Exit(Exception):
        pass

    def _exit(_code: int) -> None:
        raise _Exit

    monkeypatch.setattr(lazy.os, "_exit", _exit)

    def _run(self: lazy.LazyServer, _stdin: Any) -> int:
        self.running = [stubborn]
        next(iter(handlers.values()))(15, None)
        return 0

    monkeypatch.setattr(lazy.LazyServer, "run", _run)
    with pytest.raises(_Exit):
        lazy.main(["--", "srv"])
    assert stubborn.signals == ["TERM", "KILL"]


def test_a_stop_that_finished_leaves_nothing_to_end():
    stubborn: Any = _Stubborn()
    server, _out = _server(stubborn)
    server.running = [stubborn]
    server.finish(0)
    server.end_running()
    assert stubborn.stops == 1 and server.running == [] and stubborn.signals == []


# -- the sockets of launchers that were killed --


@pytest.mark.asyncio
async def test_an_ask_looks_past_every_dead_launchers_socket(monkeypatch, tmp_path):
    """A scan names three; after a crash the live one can be behind many dead ones."""
    from kiro_crew.acp import kas_mcp_list_ask as ask

    sockets = [tmp_path / f"k.{n}" for n in range(8)]

    async def _ask_one(path: Any) -> bool | None:
        if path is sockets[-1]:
            return True
        sockets.remove(path)
        return None

    live = sockets[-1]
    monkeypatch.setattr(ask, "running_launchers", lambda _key: list(sockets[:3]))
    monkeypatch.setattr(ask, "_ask_one", _ask_one)
    assert await ask._ask("k") is True
    assert sockets == [live]


@pytest.mark.asyncio
async def test_an_ask_tries_a_silent_launcher_once(monkeypatch, tmp_path):
    from kiro_crew.acp import kas_mcp_list_ask as ask

    silent, dead = tmp_path / "k.1", tmp_path / "k.2"
    names, tried = [silent, dead], []

    async def _ask_one(path: Any) -> bool | None:
        tried.append(path)
        if path == dead:
            names.remove(dead)
            return None
        return False

    monkeypatch.setattr(ask, "running_launchers", lambda _key: list(names))
    monkeypatch.setattr(ask, "_ask_one", _ask_one)
    assert await ask._ask("k") is False
    assert tried == [silent, dead]


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="the launcher listens on AF_UNIX")
async def test_a_dead_launchers_socket_is_removed_and_told_apart(tmp_path, monkeypatch):
    import socket

    from kiro_crew.acp import kas_mcp_list_ask as ask

    monkeypatch.chdir(tmp_path)  # a short socket path, however deep the folder is
    path = Path("k.1")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.bind(str(path))
    assert await ask._ask_one(path) is None and not path.exists()


@pytest.mark.skipif(os.name == "nt", reason="the launcher listens on AF_UNIX")
def test_a_launchers_socket_has_its_name_only_once_it_listens(tmp_path, monkeypatch):
    """So one that refuses a connection is dead, and its name, never used again, may go."""
    directory = Path(os.environ.get("TMPDIR", "/tmp")) / f"kn{os.getpid()}"
    asker = lazy._AskSocket(str(directory), "abc123")
    if asker.path is None:
        pytest.skip("temporary directory too long for a socket path")
    live, seen = directory / lazy.LIVE_DIR, []

    class _Socket(lazy.socket.socket):
        def listen(self, *args: Any) -> None:
            seen.append([n for n in os.listdir(live) if n.startswith("abc123.")])
            super().listen(*args)

    monkeypatch.setattr(lazy.socket, "socket", _Socket)
    names = []
    try:
        for _ in range(2):
            asker.open(lambda: True)
            names += os.listdir(live)
            asker.close()
        assert seen == [[], []] and os.listdir(live) == []
        assert len(set(names)) == 2 and all(n.startswith("abc123.") for n in names)
    finally:
        asker.close()
        os.rmdir(live)
        os.rmdir(directory)


# -- a server that ends on its own --


@pytest.mark.parametrize(
    "platform, code, status",
    [("nt", 0xC0000005, 0xC0000005 - (1 << 32)), ("nt", 3, 3), ("posix", -9, 137), ("posix", 3, 3)],
)
def test_a_servers_own_exit_is_a_status_the_launcher_can_end_with(
    monkeypatch, platform, code, status
):
    with monkeypatch.context() as m:
        m.setattr(lazy.os, "name", platform)
        assert lazy._exit_status(code) == status
    assert -(1 << 31) <= status < 1 << 31  # a C int, or ``os._exit`` raises


def test_a_server_that_crashed_has_its_group_ended_before_the_launcher_goes(monkeypatch):
    order: list[Any] = []
    backend: Any = SimpleNamespace(
        proc=SimpleNamespace(stdout=io.BytesIO(b""), wait=lambda: 7),
        stopping=False,
        stopped=threading.Event(),
        ready=SimpleNamespace(set=lambda: None),
        release_slot=lambda: None,
        stop=lambda: order.append("group ended"),
        slot=None,
    )
    server, _out = _server(backend)
    server.running = [backend]
    monkeypatch.setattr(lazy.os, "_exit", order.append)
    server._pump(backend)
    assert order == ["group ended", 7] and server.running == []


# -- the client's open listen --


def _listen(server: lazy.LazyServer) -> None:
    server.from_client(b'{"jsonrpc":"2.0","id":"l:0","method":"subscriptions/listen"}')


def _errors(out: io.BytesIO) -> list[Any]:
    return [m["id"] for m in map(json.loads, out.getvalue().splitlines()) if "error" in m]


def test_a_listen_no_server_can_take_is_answered_with_an_error(monkeypatch):
    server, out = _server(None)
    monkeypatch.setattr(server, "_ensure", lambda: None)
    _listen(server)
    assert _errors(out) == ["l:0"] and server.listen is None


def test_a_listen_the_server_queue_refuses_is_answered_with_an_error():
    backend = _Backend(takes=False)
    server, out = _server(backend)
    server._ensure = lambda: backend  # type: ignore[method-assign,assignment,return-value]
    _listen(server)
    assert _errors(out) == ["l:0"] and server.listen is None


@pytest.mark.parametrize("stopping", [False, True])
def test_a_listen_whose_write_fails_later_ends_unless_the_server_is_being_stopped(stopping):
    backend = _Backend(takes=True)
    server, out = _server(backend)
    server._ensure = lambda: backend  # type: ignore[method-assign,assignment,return-value]
    _listen(server)
    assert server.listen is not None and _errors(out) == []
    backend.stopping = stopping
    backend.failed[0]()
    assert _errors(out) == ([] if stopping else ["l:0"])
    assert (server.listen is None) is not stopping  # kept for the next server


# -- a list that changed only in a JSON type --


@pytest.mark.parametrize("new", [1, 1.0])
def test_a_schema_that_changes_only_in_type_is_kept_and_announced(new):
    server, out = _server(_Backend(takes=True))
    _answer(server, {}, {"tools": [{"inputSchema": {"const": True}}]})
    server._refreshed(_TOOLS, {"result": {"tools": [{"inputSchema": {"const": new}}]}})
    assert repr(server.lists[_TOOLS]["tools"][0]["inputSchema"]["const"]) == repr(new)
    assert b"tools/list_changed" in out.getvalue()


def test_a_line_nested_past_the_parser_does_not_end_the_relay():
    server, out = _server(_Backend(takes=True))
    line = b"[" * 200_000 + b"]" * 200_000
    server._from_server(server.backend, line)
    server.from_client(line)
    assert out.getvalue().strip() == line


# -- the client's lines --


def test_a_clients_answer_is_queued_past_a_full_write_queue():
    """The server waits for it, and nobody could be told it was refused."""
    backend: Any = object.__new__(lazy._Backend)
    backend.proc = SimpleNamespace(stdin=io.BytesIO())
    backend._write_lock = threading.Lock()
    backend._writes = queue.SimpleQueue()
    backend._writer = threading.current_thread()  # nothing drains it here
    backend.write_broken = backend.stopping = False
    backend._queued = lazy._WRITE_QUEUE_CAP
    server, _out = _server(None)
    server.backend = backend
    server.asked = {'"q"'}
    answer = b'{"jsonrpc":"2.0","id":"q","result":{}}'
    assert backend.write(answer) is False
    server._client_answer(json.loads(answer), answer)
    assert backend._writes.get_nowait()[0] == answer + b"\n" and server.asked == set()


def test_a_cancellation_reaches_a_server_whose_write_queue_is_full():
    """The server took the call, so it must hear the stop; one it took no call for is capped."""
    backend: Any = object.__new__(lazy._Backend)
    backend.proc = SimpleNamespace(stdin=io.BytesIO())
    backend._write_lock = threading.Lock()
    backend._writes = queue.SimpleQueue()
    backend._writer = threading.current_thread()  # nothing drains it here
    backend.write_broken = backend.stopping = False
    backend.slot, backend.ready, backend.ready_ok = None, threading.Event(), True
    backend.ready.set()
    backend._queued = lazy._WRITE_QUEUE_CAP
    server, _out = _server(None)
    server.backend = backend
    server.owed = {"7": ""}
    stop = b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":7}}'
    server.from_client(stop)
    assert backend._writes.get_nowait()[0] == stop + b"\n" and server.owed == {}
    server.from_client(stop)
    assert backend._writes.empty()


def test_a_cancellation_is_held_past_full_lines_behind_its_call(monkeypatch):
    server, out = _server(None)
    monkeypatch.setattr(lazy, "_WRITE_QUEUE_CAP", 2 * lazy._LINE_COST)
    lines = lazy._Lines()
    call = b'{"id":1,"method":"tools/call"}'
    stop = b'{"method":"notifications/cancelled","params":{"requestId":1}}'
    assert lines.put(call) and not lines.put(stop)
    server._refuse_line(stop, lines)
    server._refuse_line(b'{"method":"notifications/progress"}', lines)
    lines.close()
    assert list(iter(lines.get, None)) == [call, stop]
    assert _errors(out) == []


def test_held_lines_are_bounded_in_bytes_and_one_longer_line_is_taken_alone():
    lines = lazy._Lines()
    big = b"x" * (lazy._WRITE_QUEUE_CAP + 1)
    assert lines.put(big) and not lines.put(b"y")
    assert lines.get() == big and lines.put(b"y")
    taken = 1
    while lines.put(b"z"):
        taken += 1
    assert taken * lazy._LINE_COST <= lazy._WRITE_QUEUE_CAP


def test_a_line_there_is_no_room_for_is_refused_and_a_reply_behind_it_passes(monkeypatch):
    """The relay is stuck in the first line, as in a handshake that waits for the reply."""
    server, out = _server(None)
    entered, released = threading.Event(), threading.Event()
    replies: list[bytes] = []

    def _from_client(line: bytes) -> None:
        if "method" not in lazy._parsed(line):
            replies.append(line)
            released.set()
        else:
            entered.set()
            released.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(server, "from_client", _from_client)
    monkeypatch.setattr(lazy, "_WRITE_QUEUE_CAP", 4 * lazy._LINE_COST)
    calls = [b'{"id":%d,"method":"tools/call"}\n' % n for n in range(9)]
    note = b'{"method":"notifications/progress"}\n'
    reply = b'{"id":"s1","result":{}}\n'

    def _stdin():
        yield calls[0]
        # Off the queue and held, so the queue the rest meets only fills.
        assert entered.wait(FALLBACK_TIMEOUT_SECS), "the relay never took the first call"
        yield from (*calls[1:], note, reply, b"")

    server.run(SimpleNamespace(readline=_stdin().__next__))
    assert replies == [reply]
    refused = _errors(out)
    assert refused and refused == list(range(9 - len(refused), 9))


# -- the file --


@pytest.mark.parametrize(
    "hard",
    [
        pytest.param(
            False,
            marks=pytest.mark.skipif(os.name == "nt", reason="a file symlink needs a privilege"),
        ),
        True,
    ],
)
def test_a_link_where_the_record_is_written_is_replaced_not_written_through(tmp_path, hard):
    other = tmp_path / "notes.md"
    other.write_text("mine")
    folder = tmp_path / "cache"
    folder.mkdir()
    at = folder / f"k.json.{os.getpid()}.tmp"
    if hard:
        at.hardlink_to(other)
    else:
        at.symlink_to(other)
    lazy._DiskCache(str(folder), "k").save({"lists": {}})
    assert other.read_text() == "mine"
    assert json.loads((folder / "k.json").read_text()) == {"lists": {}}
    assert [p.name for p in folder.iterdir()] == ["k.json"]
