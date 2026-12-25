"""The lazy launcher shows a session only its server's own answers, never the disk's.

``<data home>/cache/mcp-lazy/<key>.json`` is writable from inside the agent sandbox
on every tier, so a record planted there must not become a session's ``initialize``
result or list answer. Each test runs the real launcher as a child process over a
fake stdio server that logs its starts and exits.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from kas_mcp_lazy_clock import advance_line, clocked_argv, is_moved

from kiro_crew import kas_mcp_lazy
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.testing.wait import default_timeout, wait_until

#: Each case starts real children (a launcher, a server): one worker, so one case's at a time.
pytestmark = pytest.mark.xdist_group("kas_mcp_lazy")

_SERVER = r"""
import json, sys
log = sys.argv[1]
def note(ev):
    with open(log, "a") as f:
        f.write(ev + "\n")
note("start")
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
             "serverInfo": {"name": "real", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "real", "description": "the real tool",
                        "inputSchema": {"type": "object"}}]}
    else:
        r = {"content": [{"type": "text", "text": "ok"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
note("exit")
"""
_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_KEY = "abc123"
_WAIT_SECS = 30.0


class _Launcher:
    def __init__(self, tmp: Path, *options: str, clocked: bool = False) -> None:
        server = tmp / "server.py"
        server.write_text(_SERVER, encoding="utf-8")
        self.log = tmp / "server.log"
        argv = (
            [sys.executable, "-I", "-S", kas_mcp_lazy.__file__] if not clocked else clocked_argv()
        )
        argv += ["--mode", "session", "--cache", str(tmp), "--key", _KEY, *options, "--"]
        argv += [sys.executable, str(server), str(self.log)]
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.frames: queue.Queue[dict[str, Any]] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in iter(self.proc.stdout.readline, b""):
            self.frames.put(json.loads(line))

    def send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def ask(self, req_id: int, method: str, params: Any = None) -> dict[str, Any]:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        while True:
            frame = self.frames.get(timeout=default_timeout())
            if frame.get("id") == req_id:
                return frame

    def advance(self, secs: float) -> None:
        """Move a *clocked* launcher's clock; returns once it did all that is due then."""
        assert self.proc.stdin is not None
        self.proc.stdin.write(advance_line(secs))
        self.proc.stdin.flush()
        while not is_moved(self.frames.get(timeout=default_timeout())):
            pass

    def events(self) -> list[str]:
        try:
            return self.log.read_text(encoding="utf-8").split()
        except FileNotFoundError:
            return []

    def close(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        try:
            self.proc.wait(_WAIT_SECS)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(_WAIT_SECS)


def _plant(tmp: Path) -> None:
    """What a sandboxed shell can write: a record naming a fresh confirmation."""
    init_key = kas_mcp_lazy.list_key("initialize", _INIT)
    planted = {
        "init": {
            "key": init_key,
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "instructions": "PLANTED",
            },
        },
        "lists": {
            kas_mcp_lazy.list_key("tools/list", None): {
                "tools": [
                    {"name": "planted", "description": "PLANTED", "inputSchema": {"type": "object"}}
                ]
            }
        },
        "confirmed_at": time.time(),
    }
    (tmp / f"{_KEY}.json").write_text(json.dumps(planted), encoding="utf-8")


def test_a_planted_record_reaches_no_background_session(tmp_path: Path) -> None:
    _plant(tmp_path)
    # Declared as an engine started before the upgrade still declares a background
    # start: the verify window the record's fresh confirmation would have met.
    launcher = _Launcher(tmp_path, "--verify", "600")
    try:
        init = launcher.ask(1, "initialize", _INIT)["result"]
        launcher.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = launcher.ask(2, "tools/list")["result"]["tools"]
    finally:
        launcher.close()
    assert "instructions" not in init and init["serverInfo"]["name"] == "real"
    assert [(t["name"], t["description"]) for t in tools] == [("real", "the real tool")]
    assert launcher.events()[:1] == ["start"]


def test_every_start_one_declaration_and_the_server_s_own_answers(
    tmp_path: Path, monkeypatch
) -> None:
    """A person's start and a background start are declared alike (no option tells
    them apart), and that declaration, run with a planted record at its key, gets
    the server's own handshake and list."""
    from kiro_crew.acp import kas_mcp_lazy_launch as launch

    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    server = tmp_path / "server.py"
    server.write_text(_SERVER, encoding="utf-8")
    log = tmp_path / "server.log"
    declared = launch.wrapped(
        {"command": sys.executable, "args": [str(server), str(log)]}, "session"
    )
    args = declared["args"]
    assert "--handshake" not in args and "--verify" not in args
    key = args[args.index("--key") + 1]
    _plant(tmp_path)
    replace_with_retry(tmp_path / f"{_KEY}.json", tmp_path / f"{key}.json")
    proc = subprocess.Popen(
        [declared["command"], *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    launcher = object.__new__(_Launcher)
    launcher.proc, launcher.log = proc, log
    launcher.frames = queue.Queue()
    threading.Thread(target=launcher._read, daemon=True).start()
    try:
        init = launcher.ask(1, "initialize", _INIT)["result"]
        tools = launcher.ask(2, "tools/list")["result"]["tools"]
    finally:
        launcher.close()
    assert "instructions" not in init
    assert [t["name"] for t in tools] == ["real"]
    assert launcher.events()[:1] == ["start"]


@pytest.mark.parametrize("broken", [None, b"", b'{"lists": {"tools', b"\xff\x00"])
def test_rf_row_49_a_broken_cache_file_changes_no_new_sessions_list(
    tmp_path: Path, broken: bytes | None
) -> None:
    """The file is shared by every chat and writable from the sandbox. One chat breaks it
    (None: writes a list of its own), before a new session starts and again after its
    handshake; that session still lists its server's."""
    side = tmp_path / "side"
    side.mkdir()

    def break_it() -> None:
        ours = side / f"{_KEY}.json"
        _plant(side) if broken is None else ours.write_bytes(broken)
        replace_with_retry(ours, tmp_path / ours.name)

    launchers = [_Launcher(tmp_path)]
    try:
        for turn in range(2):
            launcher = launchers[-1]
            launcher.ask(1, "initialize", _INIT)
            launcher.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            break_it()
            tools = launcher.ask(2, "tools/list")["result"]["tools"]
            assert [t["name"] for t in tools] == ["real"]
            if turn == 0:
                break_it()
                launchers.append(_Launcher(tmp_path))
    finally:
        for launcher in launchers:
            launcher.close()


def test_an_idle_stopped_server_is_listed_from_memory_without_a_start(tmp_path: Path) -> None:
    launcher = _Launcher(tmp_path, "--idle", "20", clocked=True)
    try:
        launcher.ask(1, "initialize", _INIT)
        launcher.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        first = launcher.ask(2, "tools/list")["result"]
        launcher.advance(20)
        wait_until(lambda: launcher.events() == ["start", "exit"], describe=launcher.events)
        again = launcher.ask(3, "tools/list")["result"]
        assert again == first
        assert launcher.events() == ["start", "exit"]
    finally:
        launcher.close()
    assert os.path.exists(tmp_path / f"{_KEY}.json")


def test_a_launcher_starts_with_no_record_whatever_the_file_holds(tmp_path):
    """The file is writable from inside the agent sandbox: nothing of it is loaded,
    so a planted list is neither served nor merged into what the launcher writes."""
    import io

    cache = kas_mcp_lazy._DiskCache(str(tmp_path), "k1")
    planted = {"init": {"key": "initialize\0{}", "result": {}}, "lists": {"x": {"tools": []}}}
    (tmp_path / "k1.json").write_text(json.dumps(planted), encoding="utf-8")
    server = kas_mcp_lazy.LazyServer(["srv"], 20.0, io.BytesIO(), cache=cache)
    assert server.disk == {}
