"""The lazy MCP launcher holds a server's process only while a session needs it.

KAS keeps every declared stdio server running for the whole session, so an idle
chat held a browser server, a thought history and the rest it never called
(about 0.45 GiB per chat on a test host). ``kas_mcp_lazy`` relays the
handshake, lets the process go, answers list requests from the server's own last
answer, and starts the server again, handshake replayed, on the first call.

Each launcher here is a real child on a clock that moves only when the test says so
(``kas_mcp_lazy_clock``), so a slow host is never an idle session.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from kas_mcp_lazy_clock import advance_line, clocked_argv, is_moved

from kiro_crew import kas_mcp_lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: Each case starts real children (a launcher, a server): one worker, so one case's at a time.
pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups"),
    pytest.mark.xdist_group("kas_mcp_lazy"),
]

_SERVER = r"""
import json, os, sys, time
log = sys.argv[1]
def note(**kw):
    with open(log, "a") as f:
        f.write(json.dumps({"pid": os.getpid(), **kw}) + "\n")
note(ev="start")
tools = os.environ.get("FAKE_TOOLS", "count").split(",")
tools_file = os.environ.get("FAKE_TOOLS_FILE")
calls = 0
for line in sys.stdin:
    m = json.loads(line)
    meth, i = m.get("method"), m.get("id")
    note(ev="in", method=meth, params=m.get("params"))
    if tools_file:
        tools = open(tools_file).read().split(",")
    if meth == "server/discover":
        r = {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}}
    elif meth == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
             "serverInfo": {"name": "fake", "version": "1"}}
    elif meth == "tools/list":
        r = {"tools": [{"name": t, "inputSchema": {"type": "object"}} for t in tools]}
    elif meth == "tools/call":
        if m["params"]["name"] == "die":
            sys.exit(3)
        if tools_file and m["params"]["name"] not in tools:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": i, "error": {
                "code": -32602, "message": "unknown tool " + m["params"]["name"]}}) + "\n")
            sys.stdout.flush()
            continue
        calls += 1
        r = {"content": [{"type": "text", "text": f"{calls}"}]}
    elif meth == "subscriptions/listen":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged"}) + "\n")
        sys.stdout.flush()
        continue
    elif i is None:
        continue
    else:
        r = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": i, "result": r}) + "\n")
    sys.stdout.flush()
note(ev="eof")
"""

_WAIT = 20.0
_IDLE, _RECHECK = 20.0, 30.0


class _Shim:
    def __init__(
        self, tmp_path: Path, mode: str, opts: list[str] | None = None, env: dict | None = None
    ) -> None:
        self.log = tmp_path / "server.jsonl"
        server = tmp_path / "server.py"
        server.write_text(_SERVER)
        argv = clocked_argv("--mode", mode, *(opts or []), "--idle", str(_IDLE), "--")
        argv += [sys.executable, str(server), str(self.log)]
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=tmp_path,
            env={**os.environ, **(env or {})},
        )
        self.out: queue.Queue = queue.Queue()
        self.moved: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id = 0

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in iter(self.proc.stdout.readline, b""):
            frame = json.loads(line)
            (self.moved if is_moved(frame) else self.out).put(frame)
        self.out.put(None)

    def send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()

    def advance(self, secs: float) -> None:
        """Move the launcher's clock; returns once it did all that is due then."""
        assert self.proc.stdin is not None
        self.proc.stdin.write(advance_line(secs))
        self.proc.stdin.flush()
        self.moved.get(timeout=_WAIT)  # flake-ok: bounded read of a child's stdout

    def idle_stop(self) -> None:
        self.advance(_IDLE)
        self.wait_for(lambda e: _count(e, "eof") == 1, "the idle server to stop")

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})
        answer = self.next_frame()
        assert answer is not None and answer["id"] == self.next_id, answer
        return answer

    def next_frame(self) -> dict:
        return self.out.get(timeout=_WAIT)  # flake-ok: bounded read of a child's stdout

    def handshake(self) -> None:
        init = {"protocolVersion": "2025-06-18", "capabilities": {"x": 1}, "clientInfo": {}}
        assert self.request("initialize", init)["result"]["serverInfo"]["name"] == "fake"
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert self.request("tools/list")["result"]["tools"][0]["name"] == "count"

    def handshake_with(self, tool: str) -> None:
        init = {"protocolVersion": "2025-06-18", "capabilities": {"x": 1}, "clientInfo": {}}
        assert self.request("initialize", init)["result"]["serverInfo"]["name"] == "fake"
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert self.request("tools/list")["result"]["tools"][0]["name"] == tool

    def events(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def wait_for(self, predicate, what: str) -> None:
        wait_until(
            lambda: predicate(self.events()),
            describe=lambda: f"{what}: {self.events()}",
        )

    def close(self) -> int:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        return self.proc.wait(timeout=_WAIT)


def _count(events: list[dict], ev: str) -> int:
    return sum(1 for e in events if e["ev"] == ev)


@pytest.fixture
def shim_factory(tmp_path):
    made: list[_Shim] = []

    def make(mode: str, opts: list[str] | None = None, env: dict | None = None) -> _Shim:
        shim = _Shim(tmp_path, mode, opts, env)
        made.append(shim)
        return shim

    yield make
    for shim in made:
        if shim.proc.poll() is None:
            shim.proc.kill()
            shim.proc.wait(timeout=_WAIT)


def test_a_session_server_runs_again_only_when_it_is_called(shim_factory):
    shim = shim_factory("session")
    shim.handshake()
    shim.idle_stop()
    # A list request is answered from the server's own answer: nothing starts.
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "count"
    assert shim.request("ping")["result"] == {}
    assert _count(shim.events(), "start") == 1
    # The first call starts the server again, with the session's own handshake.
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "1"
    events = shim.events()
    second = [e for e in events if e["pid"] != events[0]["pid"]]
    # Then its lists are asked again, after the call (``recheck_due``).
    assert [e.get("method") for e in second if e["ev"] == "in"][:3] == [
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]
    assert second[1]["params"]["capabilities"] == {"x": 1}
    # From its first call on, the server keeps its state until the session ends.
    shim.advance(_IDLE * 6)
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "2"
    assert _count(shim.events(), "start") == 2
    assert shim.close() == 0
    shim.wait_for(lambda e: _count(e, "eof") == 2, "the server to stop with the session")


def test_an_idle_server_is_stopped_on_the_launchers_own_clock(tmp_path):
    """The one case on the real clock: nothing is asked after the handshake, so
    however slow the host is, the one server starts once and stops once."""
    log, server = tmp_path / "server.jsonl", tmp_path / "server.py"
    server.write_text(_SERVER)
    argv = [sys.executable, "-I", "-S", kas_mcp_lazy.__file__, "--mode", "session"]
    argv += ["--idle", "0.3", "--", sys.executable, str(server), str(log)]
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": _INIT}
        proc.stdin.write((json.dumps(init) + "\n").encode())
        proc.stdin.flush()
        seen = lambda: log.exists() and [  # noqa: E731
            json.loads(line)["ev"] for line in log.read_text().splitlines()
        ]
        wait_until(lambda: seen() == ["start", "in", "eof"], describe=seen)
        assert proc.poll() is None
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=_WAIT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=_WAIT)
            raise
        finally:
            proc.stdout.close()


def test_an_older_shared_declaration_runs_as_a_session_server(shim_factory):
    """An engine started before the upgrade may still declare ``--mode shared``: the
    launcher starts its server and keeps it from its first call on, as ``session``."""
    shim = shim_factory("shared")
    shim.handshake()
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "1"
    shim.advance(_IDLE)
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "2"
    assert _count(shim.events(), "start") == 1
    assert shim.close() == 0
    shim.wait_for(lambda e: _count(e, "eof") == 1, "the server to stop with the session")


def test_a_server_that_exits_on_its_own_ends_the_launcher(shim_factory):
    """Only a stop the launcher chose is hidden; a crash reaches KAS as before."""
    shim = shim_factory("session")
    shim.handshake()
    shim.send({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "die"}})
    assert shim.proc.wait(timeout=_WAIT) == 3


def test_a_stateless_protocol_server_is_reopened_with_its_discover(shim_factory):
    """A server answering ``server/discover`` gets no ``initialize``: the discover
    request is its handshake, and it is what a restarted process is sent."""
    shim = shim_factory("session")
    discover = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
    assert shim.request("server/discover", discover)["result"]["capabilities"] == {"tools": {}}
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "count"
    shim.idle_stop()
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "1"
    events = shim.events()
    second = [e for e in events if e["pid"] != events[0]["pid"] and e["ev"] == "in"]
    assert [e["method"] for e in second][:2] == ["server/discover", "tools/call"]
    assert second[0]["params"] == discover
    # A list asked again carries the session's envelope.
    assert all(e["params"].get("_meta") for e in second[2:]), second
    assert shim.close() == 0


def test_an_open_listen_stream_does_not_keep_the_process(shim_factory):
    """The stateless protocol opens ``subscriptions/listen`` and never closes it.
    The process still stops when idle; a restarted one is sent the stream again,
    and KAS sees one acknowledgement."""
    shim = shim_factory("session")
    shim.send({"jsonrpc": "2.0", "id": "listen:0", "method": "subscriptions/listen", "params": {}})
    assert shim.next_frame()["method"] == "notifications/subscriptions/acknowledged"
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "count"
    shim.idle_stop()
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "1"
    events = shim.events()
    second = [e for e in events if e["pid"] != events[0]["pid"] and e["ev"] == "in"]
    # Then the list it answered is asked again, which may not have arrived yet.
    methods = [e["method"] for e in second]
    assert sorted(methods[:2]) == ["subscriptions/listen", "tools/call"]
    assert methods[2:] in ([], ["tools/list"])
    assert shim.out.empty()
    assert shim.close() == 0


_KEY = "a" * 64
_INIT = {"protocolVersion": "2025-06-18", "capabilities": {"x": 1}, "clientInfo": {}}


def test_a_new_engine_process_waits_for_its_server_and_writes_the_file_owner_only(
    shim_factory, tmp_path
):
    """The record a server left is written 0600 and never answers a later process:
    its handshake and lists are the server's own, asked before they are answered."""
    cache = tmp_path / "cache"
    opts = ["--cache", str(cache), "--key", _KEY]
    first = shim_factory("session", opts)
    first.handshake()
    assert first.close() == 0
    recorded = json.loads((cache / f"{_KEY}.json").read_text())
    assert len(recorded["init"]["result"]) == 64, "a digest of the handshake answer"
    assert (cache / f"{_KEY}.json").stat().st_mode & 0o077 == 0
    first.log.unlink()

    shim = shim_factory("session", opts)
    assert shim.request("initialize", _INIT)["result"]["serverInfo"]["name"] == "fake"
    shim.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "count"
    methods = [e["method"] for e in shim.events() if e["ev"] == "in"]
    assert methods == ["initialize", "notifications/initialized", "tools/list"]
    assert shim.out.empty()
    assert shim.close() == 0


def test_a_list_that_changed_since_it_was_recorded_is_the_server_s_and_recorded(
    shim_factory, tmp_path
):
    cache = tmp_path / "cache"
    opts = ["--cache", str(cache), "--key", _KEY]
    first = shim_factory("session", opts)
    first.handshake()
    assert first.close() == 0

    shim = shim_factory("session", opts, {"FAKE_TOOLS": "count,more"})
    assert shim.request("initialize", _INIT)["result"]["serverInfo"]["name"] == "fake"
    shim.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    names = [t["name"] for t in shim.request("tools/list")["result"]["tools"]]
    assert names == ["count", "more"]
    assert shim.out.empty()
    recorded = json.loads((cache / f"{_KEY}.json").read_text())
    assert [t["name"] for t in next(iter(recorded["lists"].values()))["tools"]] == names
    assert shim.close() == 0


def test_a_different_handshake_waits_for_the_server(shim_factory, tmp_path):
    cache = tmp_path / "cache"
    opts = ["--cache", str(cache), "--key", _KEY]
    first = shim_factory("session", opts)
    first.handshake()
    assert first.close() == 0
    shim = shim_factory("session", opts)
    other = {**_INIT, "protocolVersion": "2024-11-05"}
    assert shim.request("initialize", other)["result"]["serverInfo"]["name"] == "fake"
    second_pid = shim.events()[-1]["pid"]
    assert [e["params"] for e in shim.events() if e["pid"] == second_pid and e["ev"] == "in"] == [
        other
    ]
    assert shim.close() == 0


def test_starts_are_taken_in_turns(tmp_path, monkeypatch):
    """L4: at most the cap of one engine process's servers start at once."""
    monkeypatch.setattr(kas_mcp_lazy, "_SLOT_WAIT_SECS", 0.0)
    slots = kas_mcp_lazy._StartSlots(str(tmp_path), 2)
    first, second = slots.acquire(), slots.acquire()
    assert first is not None and second is not None
    assert slots.acquire() is None
    kas_mcp_lazy._release(first)
    third = slots.acquire()
    assert third is not None
    kas_mcp_lazy._release(second)
    kas_mcp_lazy._release(third)


def test_a_launcher_starts_its_server_beside_another_engines_turn_files(shim_factory, tmp_path):
    """The launcher runs as ``python -I -S``, so it imports nothing of kiro_crew.
    Another engine's turn files (one gone, one alive) are swept before the first
    turn, and the server still starts and answers."""
    cache = tmp_path / "cache"
    starts = cache / "starts"
    starts.mkdir(parents=True)
    gone = starts / f"{(1 << 31) - 1}.0"  # past any POSIX pid_max, and still a C int
    gone.write_text("")
    (starts / "1.0").write_text("")  # init: alive, and not this launcher's owner
    shim = shim_factory("session", ["--cache", str(cache), "--key", _KEY])
    shim.handshake()
    assert shim.request("tools/call", {"name": "count"})["result"]["content"][0]["text"] == "1"
    assert not gone.exists()
    assert (starts / "1.0").exists()
    assert shim.close() == 0


def test_without_fcntl_no_turn_file_is_probed(tmp_path, monkeypatch):
    """``os.kill(pid, 0)`` ends the target on Windows, so the sweep that sends it is
    reachable only where the flock turn files exist: with no fcntl, no start takes a
    turn and nothing is signalled, even beside another engine's turn files."""
    monkeypatch.setattr(kas_mcp_lazy, "fcntl", None)
    (tmp_path / "starts").mkdir()
    (tmp_path / "starts" / "1.0").write_text("")
    kills: list[tuple[int, int]] = []
    monkeypatch.setattr(kas_mcp_lazy.os, "kill", lambda pid, sig: kills.append((pid, sig)))
    slots = kas_mcp_lazy._StartSlots(str(tmp_path), 2)
    assert slots.dir is None
    assert slots.acquire() is None
    assert kills == []


def _bin(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for the launchers")
def test_an_npx_or_uvx_server_starts_through_its_launcher(tmp_path, monkeypatch):
    """Each launcher picks the package against settings and registry state only it
    reads, so the server starts through it, as KAS starts it, even where an install
    for exactly that spec is already in place."""
    install = tmp_path / ".npm" / "_npx" / "abc"
    install.mkdir(parents=True)
    (install / "package.json").write_text(json.dumps({"_npx": {"packages": ["@x/srv@1.0.0"]}}))
    pkg = install / "node_modules" / "@x" / "srv"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({"bin": {"mcp-srv": "index.js"}}))
    _bin(install / "node_modules" / ".bin" / "mcp-srv")
    _bin(tmp_path / ".local" / "share" / "uv" / "tools" / "mcp-time" / "bin" / "mcp-time")
    launchers = tmp_path / "launchers"
    for name in ("npx", "uvx"):
        script = launchers / name
        _bin(script)
        script.write_text(f'#!/bin/sh\necho "{name} $*" >> "{tmp_path / "ran"}"\n')
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{launchers}{os.pathsep}{os.environ.get('PATH', '')}")
    for argv in (["npx", "-y", "@x/srv@1.0.0", "/data"], ["uvx", "mcp-time", "--tz", "UTC"]):
        backend = kas_mcp_lazy._Backend(argv)
        assert backend.proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 0
    assert (tmp_path / "ran").read_text().splitlines() == [
        "npx -y @x/srv@1.0.0 /data",
        "uvx mcp-time --tz UTC",
    ]


def test_a_stateless_server_s_first_request_is_the_session_s_own(shim_factory, tmp_path):
    """The 2026 SDK fixes a connection's protocol era on its first request, so
    a server started for a stateless session sees that session's own enveloped
    request first, never a bare list of the launcher's, and every request after it
    carries the same envelope. A record left by an earlier process changes nothing."""
    cache = tmp_path / "cache"
    opts = ["--cache", str(cache), "--key", _KEY]
    envelope = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    first = shim_factory("session", opts)
    assert first.request("server/discover", {"_meta": envelope})["result"]["capabilities"]
    assert first.request("tools/list", {"_meta": envelope})["result"]["tools"]
    assert first.close() == 0
    first.log.unlink()

    shim = shim_factory("session", opts)
    assert shim.request("tools/list", {"_meta": envelope})["result"]["tools"][0]["name"] == "count"
    call = {"name": "count", "_meta": envelope}
    assert shim.request("tools/call", call)["result"]["content"][0]["text"] == "1"
    seen = [e for e in shim.events() if e["ev"] == "in"]
    assert [e["method"] for e in seen] == ["tools/list", "tools/call"], seen
    assert all((e.get("params") or {}).get("_meta") == envelope for e in seen), seen
    assert shim.close() == 0


def _frames_until(shim, method: str) -> list[dict]:
    seen = []
    while True:
        frame = shim.next_frame()
        assert frame is not None, seen
        seen.append(frame)
        if frame.get("method") == method:
            return seen


def test_a_running_server_whose_tools_changed_is_announced(shim_factory, tmp_path):
    """A server that changes its own tools and sends no ``list_changed``
    (the tester's numcp reads its tool from a side file) would leave every new chat
    on the engine with the old list, calling a tool the server dropped. The
    launcher asks a running server its lists again and announces a change."""
    tools = tmp_path / "tools.txt"
    tools.write_text("nu_ping_v1")
    # Session mode and one call keep the server running (pinned) through the test.
    shim = shim_factory("session", ["--recheck", str(_RECHECK)], {"FAKE_TOOLS_FILE": str(tools)})
    shim.handshake_with("nu_ping_v1")
    assert "result" in shim.request("tools/call", {"name": "nu_ping_v1"})
    tools.write_text("nu_ping_v2")
    shim.advance(_RECHECK)
    _frames_until(shim, "notifications/tools/list_changed")
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "nu_ping_v2"


def test_an_unknown_tool_answer_refreshes_the_list(shim_factory, tmp_path):
    tools = tmp_path / "tools.txt"
    tools.write_text("nu_ping_v1")
    shim = shim_factory("session", ["--recheck", "600"], {"FAKE_TOOLS_FILE": str(tools)})
    shim.handshake_with("nu_ping_v1")
    tools.write_text("nu_ping_v2")
    assert "error" in shim.request("tools/call", {"name": "nu_ping_v1"})
    _frames_until(shim, "notifications/tools/list_changed")
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "nu_ping_v2"


def test_a_list_asked_of_a_stopped_server_is_checked_again(shim_factory, tmp_path):
    """Stopped between calls, the server's list is served from memory; that answer
    starts it behind, and a changed list is announced."""
    tools = tmp_path / "tools.txt"
    tools.write_text("nu_ping_v1")
    shim = shim_factory("session", ["--recheck", str(_RECHECK)], {"FAKE_TOOLS_FILE": str(tools)})
    shim.handshake_with("nu_ping_v1")
    shim.idle_stop()
    tools.write_text("nu_ping_v2")
    shim.advance(_RECHECK - _IDLE)
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "nu_ping_v1"
    _frames_until(shim, "notifications/tools/list_changed")
    assert shim.request("tools/list")["result"]["tools"][0]["name"] == "nu_ping_v2"


def test_a_new_sessions_declaration_follows_the_servers_current_list(tmp_path, monkeypatch):
    """KAS keeps one connection, and one tool list, per identical
    declaration for every session of an engine, and does not take a server's
    ``list_changed`` into a session it already listed for. So a new chat kept
    calling a tool the server had dropped. The declaration carries the
    generation of the list the launchers last recorded for it: unchanged, every
    session shares one process; changed, a new session gets a new process that
    lists the server's current tools."""
    from kiro_crew.acp import kas_mcp_lazy_launch as launch

    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    entry = {"command": "uvx", "args": ["numcp"]}
    key = launch.cache_key(entry)
    path = tmp_path / f"{key}.json"
    tools = lambda name: {"tools/list\0null": {"tools": [{"name": name}]}}  # noqa: E731
    path.write_text(json.dumps({"init": {}, "lists": tools("nu_ping_v1"), "confirmed_at": 1}))
    first = launch.wrapped(dict(entry), launch.MODE_SESSION)
    again = launch.wrapped(dict(entry), launch.MODE_SESSION)
    assert first == again
    path.write_text(json.dumps({"init": {}, "lists": tools("nu_ping_v1"), "confirmed_at": 9}))
    assert launch.wrapped(dict(entry), launch.MODE_SESSION) == first
    path.write_text(json.dumps({"init": {}, "lists": tools("nu_ping_v2"), "confirmed_at": 9}))
    changed = launch.wrapped(dict(entry), launch.MODE_SESSION)
    assert changed != first
    assert launch.cache_key(entry) == key
    # The launcher takes the generation and ignores it.
    assert kas_mcp_lazy._parse(changed["args"][changed["args"].index("--mode") :])[2] == [
        "uvx",
        "numcp",
    ]


def test_rechecking_the_lists_does_not_keep_an_idle_server_running(shim_factory):
    shim = shim_factory("session", ["--recheck", str(_IDLE / 2)])
    shim.handshake()
    shim.advance(_IDLE / 2)
    asked = lambda e: sum(1 for m in e if m.get("method") == "tools/list")  # noqa: E731
    shim.wait_for(lambda e: asked(e) == 2, "the list to be asked again")
    shim.advance(_IDLE / 2)
    shim.wait_for(lambda e: _count(e, "eof") == 1, "the idle server to stop")
    assert shim.close() == 0


def _gen(declaration: dict) -> str:
    args = declaration["args"]
    return args[args.index("--gen") + 1]


def test_a_new_session_is_declared_with_the_list_a_running_server_has_now(
    shim_factory, tmp_path, monkeypatch
):
    """A chat opened a second after the server changed its tool must not get the
    generation of the old list, which a running launcher that has not asked again
    still holds (KAS would give it the old connection and the dropped tool). The
    session start asks a running launcher for the lists now and declares the generation of
    its answer; the next session's launcher then lists the current tool from its own
    server."""
    import asyncio
    import shutil
    import tempfile

    from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

    from kiro_crew.acp import kas_mcp_lazy_launch as launch
    from kiro_crew.acp import kas_mcp_list_ask

    # A socket path has a length limit, which a pytest tmp_path can pass.
    # nosemgrep: kirocrew.test-shared-tmp-dir -- a short AF_UNIX socket path under short_tmp_base(), removed in this test's finally
    cache = Path(tempfile.mkdtemp(prefix=SHORT_TMP_PREFIX + "ask-", dir=short_tmp_base()))
    try:
        monkeypatch.setattr(launch, "cache_dir", lambda: cache)
        # The start's own wait for the answer is not what is asserted here.
        monkeypatch.setattr(kas_mcp_list_ask, "ASK_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(kas_mcp_lazy, "_ASK_ANSWER_SECS", FALLBACK_TIMEOUT_SECS)
        entry = {"name": "numcp", "command": "numcp", "args": []}
        key = launch.cache_key(entry)
        tools = tmp_path / "tools.txt"
        tools.write_text("nu_ping_v1")
        opts = ["--cache", str(cache), "--key", key, "--recheck", "600"]
        env = {"FAKE_TOOLS_FILE": str(tools)}
        running = shim_factory("session", opts, env)
        running.handshake_with("nu_ping_v1")
        assert "result" in running.request("tools/call", {"name": "nu_ping_v1"})
        declared = launch.wrapped(dict(entry), "session")
        assert kas_mcp_list_ask.running_launchers(key), "the running launcher is not listed"

        tools.write_text("nu_ping_v2")
        _, servers = asyncio.run(kas_mcp_list_ask.current_lists(None, [declared]))
        assert _gen(servers[0]) != _gen(declared)
        assert _gen(servers[0]) == launch.list_generation(key)

        started = _count(running.events(), "start")
        fresh = shim_factory("session", opts, env)
        fresh.handshake_with("nu_ping_v2")
        # Its own server answered (the two share one log): nothing came from the file.
        assert _count(running.events(), "start") == started + 1
        assert fresh.close() == 0
        assert running.close() == 0
        assert not kas_mcp_list_ask.running_launchers(key)
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def test_a_session_start_with_no_running_launcher_keeps_the_recorded_generation(
    tmp_path, monkeypatch
):
    import asyncio

    from kiro_crew.acp import kas_mcp_lazy_launch as launch
    from kiro_crew.acp import kas_mcp_list_ask

    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    entry = {"name": "numcp", "command": "numcp", "args": []}
    declared = launch.wrapped(dict(entry), launch.MODE_SESSION)
    agents = [{"name": "a", "mcpServers": {"numcp": declared}}]
    remote = {"name": "r", "url": "https://example.invalid/mcp"}
    out_agents, servers = asyncio.run(kas_mcp_list_ask.current_lists(agents, [declared, remote]))
    assert servers == [declared, remote]
    assert out_agents == agents


def test_the_launcher_ends_cleanly_while_a_thread_is_inside_a_write_to_its_client():
    """A client that stopped reading leaves a daemon thread inside a write to stdout. The
    launcher still ends with its own status, not with an interpreter abort."""
    child = (
        "import runpy, sys, threading\n"
        "path = sys.argv.pop(1)\n"
        "write = lambda: sys.stdout.buffer.write(b'x' * (1 << 22))\n"
        "threading.Thread(target=write, daemon=True).start()\n"
        "runpy.run_path(path, run_name='__main__')\n"
    )
    argv = [sys.executable, "-I", "-S", "-c", child, kas_mcp_lazy.__file__, "--", "unstarted"]
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert proc.stdin is not None and proc.stdout is not None
        assert os.read(proc.stdout.fileno(), 1) == b"x"  # the thread is inside its write
        proc.stdin.close()
        assert proc.wait(timeout=_WAIT) == 0
    finally:
        proc.kill()
        proc.wait(timeout=_WAIT)
        assert proc.stdout is not None
        proc.stdout.close()


def test_a_command_that_is_not_there_is_named_to_the_engine(tmp_path: Path) -> None:
    """The engine keeps only the answer's message, so the cause is said there."""
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    ended = subprocess.run(
        [sys.executable, "-I", "-S", kas_mcp_lazy.__file__, "--", "no-such-server-for-test"],
        input=json.dumps(init) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
        # A PATH folder this user cannot search turns the answer into EACCES.
        env={**os.environ, "PATH": str(tmp_path)},
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert ended.returncode == 127
    said = json.loads(ended.stdout)["error"]["message"]
    assert said == "spawn no-such-server-for-test ENOENT"
