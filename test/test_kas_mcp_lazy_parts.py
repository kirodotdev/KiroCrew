"""The lazy launcher's parts below the relay, run in this process.

The launcher runs as ``python -I -S kas_mcp_lazy.py``, which coverage cannot
follow into. These call its pieces directly: the answers it writes to the cache,
the socket a session start asks on, the start turns, the command it resolves,
the server process it holds, and its command line.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import kas_mcp_lazy, kas_mcp_lazy_records, program_resolution
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

_POSIX_ONLY = pytest.mark.skipif(
    os.name == "nt" or not hasattr(socket, "AF_UNIX"), reason="POSIX socket and flock"
)
#: Real children: one worker for every launcher case that starts them.
_REAL_CHILDREN = pytest.mark.xdist_group("kas_mcp_lazy")


# -- the server's answers ------------------------------------------------------
def test_an_unknown_tool_is_read_from_an_error_or_from_an_error_result() -> None:
    names = kas_mcp_lazy._names_unknown_tool
    assert names({"error": {"message": "Unknown tool: x"}})
    assert names({"result": {"isError": True, "content": [{"text": "unknown tool x"}]}})
    assert not names({"result": {"isError": True, "content": ["text", {"text": "bad input"}]}})
    assert not names({"result": {"isError": False, "content": [{"text": "unknown tool"}]}})
    assert not names({"error": "unknown tool"})


def test_the_cache_writes_only_under_a_plain_key(tmp_path: Path) -> None:
    for directory, key in ((None, "k"), (str(tmp_path), None), (str(tmp_path), "../k")):
        cache = kas_mcp_lazy._DiskCache(directory, key)
        assert cache.path is None
        cache.save({"init": 1})
    assert kas_mcp_lazy._DiskCache(str(tmp_path), "k" * 129).path is None
    assert list(tmp_path.iterdir()) == []


def test_the_cache_file_is_private_and_whole(tmp_path: Path) -> None:
    cache = kas_mcp_lazy._DiskCache(str(tmp_path / "c"), "key1")
    cache.save({"init": {"key": "k", "result": {}}, "lists": {}})
    path = tmp_path / "c" / "key1.json"
    assert json.loads(path.read_text()) == {"init": {"key": "k", "result": {}}, "lists": {}}
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["key1.json"]


def test_a_cache_write_waits_for_a_reader_of_the_file(tmp_path: Path, monkeypatch) -> None:
    """Windows refuses to replace a file someone has open; the answer is written once only."""
    cache = kas_mcp_lazy._DiskCache(str(tmp_path), "key1")
    cache.save({"lists": {"l": 1}})
    path = tmp_path / "key1.json"
    with path.open(encoding="utf-8") as reader:
        # The reader is done during the first wait. POSIX replaces an open file and waits for none.
        clock = SimpleNamespace(sleep=lambda _secs: reader.close())
        monkeypatch.setattr(kas_mcp_lazy_records, "time", clock)
        cache.save({"lists": {"l": 2}})
    assert json.loads(path.read_text(encoding="utf-8")) == {"lists": {"l": 2}}
    assert [p.name for p in tmp_path.iterdir()] == ["key1.json"]


def test_a_cache_write_that_fails_leaves_no_temporary_file(tmp_path: Path) -> None:
    cache = kas_mcp_lazy._DiskCache(str(tmp_path), "key1")
    cache.save({"bad": {1, 2}})  # a set is not JSON
    assert list(tmp_path.iterdir()) == []

    blocked = tmp_path / "file"
    blocked.write_text("")
    kas_mcp_lazy._DiskCache(str(blocked), "key1").save({"ok": 1})
    assert [p.name for p in tmp_path.iterdir()] == ["file"]


def test_a_handshake_answer_replaces_the_lists_and_a_list_is_kept() -> None:
    data, same = kas_mcp_lazy.with_handshake({}, "i", {"v": 1})
    assert (data, same) == ({"init": {"key": "i", "result": {"v": 1}}, "lists": {}}, False)
    data["lists"]["l"] = 1
    again, same = kas_mcp_lazy.with_handshake(data, "i", {"v": 1})
    assert again is data and same
    assert kas_mcp_lazy.with_list(data, "l", 2)
    assert not kas_mcp_lazy.with_list(data, "l", 2)
    assert not kas_mcp_lazy.with_list({"lists": []}, "l", 2)


@pytest.mark.parametrize("retyped", [True, 1.0])
def test_an_answer_that_differs_only_in_json_type_is_recorded(retyped) -> None:
    """``1``, ``true`` and ``1.0`` are one value to Python and three to the client."""
    data, _ = kas_mcp_lazy.with_handshake({}, "i", {"v": 1})
    again, same = kas_mcp_lazy.with_handshake(data, "i", {"v": retyped})
    assert not same and again["init"]["result"] == {"v": retyped}
    assert kas_mcp_lazy.with_list(again, "l", {"default": 1})
    assert kas_mcp_lazy.with_list(again, "l", {"default": retyped})
    assert type(again["lists"]["l"]["default"]) is type(retyped)


def test_an_answer_that_differs_only_in_key_order_is_the_record() -> None:
    data, _ = kas_mcp_lazy.with_handshake({}, "i", {"a": 1, "b": 2})
    again, same = kas_mcp_lazy.with_handshake(data, "i", {"b": 2, "a": 1})
    assert same and again is data
    assert kas_mcp_lazy.with_list(again, "l", {"a": [1], "b": {"c": 1, "d": 2}})
    assert not kas_mcp_lazy.with_list(again, "l", {"b": {"d": 2, "c": 1}, "a": [1]})


def test_a_list_key_leaves_out_only_the_envelope() -> None:
    key = kas_mcp_lazy.list_key("tools/list", {"_meta": {"a": 1}, "cursor": "c"})
    assert key == 'tools/list\0{"cursor":"c"}'
    assert kas_mcp_lazy.list_key("tools/list", None) == "tools/list\0null"


# -- the socket a session start asks on ----------------------------------------
def test_no_socket_without_a_cache_a_plain_key_or_a_short_path(tmp_path: Path) -> None:
    assert kas_mcp_lazy._AskSocket(None, "k").path is None
    assert kas_mcp_lazy._AskSocket(str(tmp_path), "a/b").path is None
    assert kas_mcp_lazy._AskSocket(str(tmp_path / ("d" * 120)), "k").path is None
    asker = kas_mcp_lazy._AskSocket(None, None)
    asker.open(lambda: True)
    asker.close()
    assert asker.sock is None


@_POSIX_ONLY
def test_a_connection_is_answered_with_whether_the_lists_were_asked(tmp_path: Path) -> None:
    # A short root: the socket path must fit ``sun_path``.
    root = Path(os.environ.get("TMPDIR", "/tmp"))
    directory = root / f"kl{os.getpid()}"
    asker = kas_mcp_lazy._AskSocket(str(directory), "abc123")
    if asker.path is None:
        pytest.skip("temporary directory too long for a socket path")
    answers = iter([True, False])
    try:
        asker.open(lambda: next(answers))
        first = asker.sock
        asker.open(lambda: True)  # already listening: kept
        assert asker.sock is first
        assert os.path.basename(asker.path).startswith("abc123.")
        assert os.listdir(directory / "live") == [os.path.basename(asker.path)]
        got = []
        for _ in range(2):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(default_timeout())
                client.connect(asker.path)
                got.append(client.makefile("rb").readline())
        assert got == [b"1\n", b"0\n"]
    finally:
        asker.close()
    assert not os.path.exists(asker.path)
    asker.close()
    os.rmdir(directory / "live")
    os.rmdir(directory)


@_POSIX_ONLY
def test_a_socket_that_cannot_bind_is_not_opened(tmp_path: Path) -> None:
    root = Path(os.environ.get("TMPDIR", "/tmp"))
    directory = root / f"kb{os.getpid()}"
    directory.mkdir()
    try:
        (directory / "live").write_text("")  # a file where the directory goes
        asker = kas_mcp_lazy._AskSocket(str(directory), "abc")
        if asker.path is None:
            pytest.skip("temporary directory too long for a socket path")
        asker.open(lambda: True)
        assert asker.sock is None
    finally:
        (directory / "live").unlink()
        directory.rmdir()


def test_an_answer_to_a_closed_connection_is_dropped() -> None:
    class _Conn:
        def __enter__(self) -> "_Conn":
            return self

        def __exit__(self, *_exc: Any) -> None:
            self.closed = True

        def settimeout(self, _secs: float) -> None:
            return None

        def sendall(self, _data: bytes) -> None:
            raise OSError("reset")

    conn = _Conn()
    kas_mcp_lazy._AskSocket._answer(conn, lambda: True)  # type: ignore[arg-type]
    assert conn.closed


def test_the_accept_loop_ends_when_its_socket_fails() -> None:
    readable, writer = socket.socketpair()
    keep, closed = socket.socketpair()
    writer.send(b"x")

    class _Sock:
        """A listener that is ready: first with a client that has gone, then broken."""

        calls = 0

        def fileno(self) -> int:
            return readable.fileno()

        def accept(self) -> Any:
            self.calls += 1
            if self.calls == 1:
                raise BlockingIOError()
            raise OSError("closed")

        def __enter__(self) -> "_Sock":
            return self

        def __exit__(self, *_exc: Any) -> None:
            return None

    sock = _Sock()
    with readable, writer, keep:
        kas_mcp_lazy._AskSocket(None, None)._accept(
            sock, closed, lambda: True  # type: ignore[arg-type]
        )
    assert sock.calls == 2
    assert closed.fileno() == -1


# -- start turns ---------------------------------------------------------------
def test_turns_are_not_taken_without_a_directory_or_a_cap(tmp_path: Path) -> None:
    assert kas_mcp_lazy._StartSlots(None, 4).acquire() is None
    assert kas_mcp_lazy._StartSlots(str(tmp_path), 0).acquire() is None


@_POSIX_ONLY
def test_a_turn_that_cannot_be_made_or_waited_for_goes_ahead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert kas_mcp_lazy._StartSlots(str(blocked), 1).acquire() is None

    slots = kas_mcp_lazy._StartSlots(str(tmp_path / "c"), 1)
    held = slots.acquire()
    assert held is not None
    monkeypatch.setattr(
        kas_mcp_lazy,
        "_SLOT_WAIT_SECS",
        -1.0,  # flake-ok: a deadline already past, so the turn is never waited for
    )
    try:
        assert slots.acquire() is None
    finally:
        kas_mcp_lazy._release(held)

    turns = tmp_path / "c" / "starts"
    for name in os.listdir(turns):
        os.chmod(turns / name, 0)
    if os.access(turns / os.listdir(turns)[0], os.R_OK):
        pytest.skip("this account reads any file")
    assert slots.acquire() is None


@_POSIX_ONLY
def test_the_sweep_removes_only_the_turns_of_gone_engines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots = kas_mcp_lazy._StartSlots(str(tmp_path), 2)
    turns = tmp_path / "starts"
    turns.mkdir()
    for name in ("101.0", "102.0", "notes.txt"):
        (turns / name).write_text("")

    def kill(pid: int, _sig: int) -> None:
        if pid == 101:
            raise ProcessLookupError()
        raise PermissionError()

    monkeypatch.setattr(kas_mcp_lazy.os, "kill", kill)
    slots._sweep()
    assert sorted(os.listdir(turns)) == ["102.0", "notes.txt"]


def test_releasing_a_closed_turn_is_harmless() -> None:
    closed = (1 << 31) - 1  # a number no open file of this worker can have
    with pytest.raises(OSError):
        os.fstat(closed)
    kas_mcp_lazy._release(closed)
    kas_mcp_lazy._release(None)


# -- the command ---------------------------------------------------------------
def test_a_windows_command_is_found_only_on_absolute_path_entries(tmp_path: Path) -> None:
    tool = tmp_path / "srvtool.exe"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    env = {"PATH": os.pathsep.join(["relative", str(tmp_path)])}
    found = kas_mcp_lazy.windows_child_command("srvtool.exe", env)
    assert found is not None and Path(found).parent == tmp_path
    assert kas_mcp_lazy.windows_child_command("srvtool.exe", {"PATH": "relative"}) is None
    assert kas_mcp_lazy.windows_child_command("nothing-here", env) is None
    given = os.path.join(str(tmp_path), "absent")
    assert kas_mcp_lazy.windows_child_command(given, env) == given


@_REAL_CHILDREN
@pytest.mark.skipif(os.name == "nt", reason="a folder in use cannot be removed on Windows")
def test_a_server_starts_from_a_folder_that_was_removed(tmp_path: Path, monkeypatch) -> None:
    """Nothing reads the launcher's folder before the start, so a folder removed
    under it fails no start: the server itself decides what that means."""
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    backend = kas_mcp_lazy._Backend([sys.executable, "-c", "pass"])
    assert backend.proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 0


# -- the server process --------------------------------------------------------
# Bytes in, bytes out: text-mode stdout on Windows would turn "\n" into "\r\n".
_ECHO = (
    "import sys\n"
    "for line in sys.stdin.buffer:\n"
    "    sys.stdout.buffer.write(line)\n"
    "    sys.stdout.buffer.flush()\n"
)


def _reply(backend: kas_mcp_lazy._Backend) -> bytes:
    """The server's next line; a server that never writes one fails the case by name."""
    stdout = backend.proc.stdout
    assert stdout is not None
    lines: queue.Queue[bytes] = queue.Queue()
    threading.Thread(target=lambda: lines.put(stdout.readline()), daemon=True).start()
    try:
        return lines.get(timeout=default_timeout())
    except queue.Empty:
        raise AssertionError("the server never answered") from None


@_REAL_CHILDREN
def test_the_server_process_is_written_to_and_stopped(tmp_path: Path, monkeypatch) -> None:
    # The end of its input ends this server: no signal, however late it is scheduled.
    monkeypatch.setattr(kas_mcp_lazy, "_STOP_GRACE_SECS", default_timeout())
    turn = os.open(tmp_path / "turn", os.O_RDWR | os.O_CREAT)
    backend = kas_mcp_lazy._Backend([sys.executable, "-c", _ECHO], slot=turn)
    try:
        assert backend.write(b'{"id":1}')
        assert _reply(backend) == b'{"id":1}\n'
        backend.mark_ready(True)
        assert backend.ready.is_set() and backend.ready_ok
        assert backend.slot is None
        with pytest.raises(OSError):
            os.fstat(turn)
    finally:
        backend.stop()
    assert backend.stopping
    assert backend.proc.returncode == 0
    assert not backend.write(b"late")


def test_a_server_that_is_not_there_gives_back_its_turn(tmp_path: Path) -> None:
    turn = os.open(tmp_path / "turn", os.O_RDWR | os.O_CREAT)
    with pytest.raises(OSError):
        kas_mcp_lazy._Backend([str(tmp_path / "no-such-server")], slot=turn)
    with pytest.raises(OSError):
        os.fstat(turn)


def test_a_backend_with_no_stdin_cannot_be_written(tmp_path: Path) -> None:
    backend = object.__new__(kas_mcp_lazy._Backend)

    class _Proc:
        stdin = None

    backend.proc = _Proc()  # type: ignore[assignment]
    assert backend.write(b"x") is False


@_REAL_CHILDREN
@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_a_server_that_ignores_its_stdin_and_sigterm_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        kas_mcp_lazy,
        "_STOP_GRACE_SECS",
        0.5,  # flake-ok: the child never exits on its own, so every wait runs out
    )
    stubborn = (
        "import signal, sys\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "sys.stdout.write('up\\n'); sys.stdout.flush()\n"
        "signal.pause()\n"
    )
    backend = kas_mcp_lazy._Backend([sys.executable, "-c", stubborn])
    try:
        assert _reply(backend) == b"up\n"
    finally:
        backend.stop()
    assert backend.proc.returncode == -9


def test_a_group_signal_is_not_sent_to_pid_zero_or_one() -> None:
    backend = object.__new__(kas_mcp_lazy._Backend)

    class _Proc:
        pid = 1

    backend.proc = _Proc()  # type: ignore[assignment]
    backend.taskkill = None
    sent: list[int] = []
    with pytest.MonkeyPatch.context() as m:
        m.setattr(kas_mcp_lazy.os, "killpg", lambda pid, sig: sent.append(pid), raising=False)
        backend._signal_group(kill=True)
    assert sent == []


# -- the command line ----------------------------------------------------------
def signal_number(name: str) -> int:
    return int(getattr(kas_mcp_lazy.signal, name))


def test_the_command_line_is_refused_without_a_command_or_with_an_unknown_option() -> None:
    for argv in (["--mode", "session"], ["--bogus", "1", "--", "srv"], ["--mode", "x", "--"]):
        with pytest.raises(SystemExit):
            kas_mcp_lazy._parse(argv)
    with pytest.raises(SystemExit):
        kas_mcp_lazy._parse(["--mode", "session", "--"])
    idle, opts, command = kas_mcp_lazy._parse(["--idle", "2.5", "--key", "k", "--", "srv", "-x"])
    assert (idle, opts, command) == (2.5, {"key": "k"}, ["srv", "-x"])


def test_main_runs_the_server_with_the_options_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def run(self: kas_mcp_lazy.LazyServer, stdin: Any) -> int:
        seen.update(
            argv=self.argv,
            idle=self.idle_secs,
            recheck=self.recheck_secs,
            cache=self.cache.path,
            taskkill=self.taskkill,
        )
        return 5

    handlers: dict[int, Any] = {}
    monkeypatch.setattr(kas_mcp_lazy.LazyServer, "run", run)
    monkeypatch.setattr(
        kas_mcp_lazy.signal, "signal", lambda sig, handler: handlers.__setitem__(sig, handler)
    )
    argv = ["--cache", str(tmp_path), "--key", "k9", "--recheck", "soon", "--taskkill", "tk"]
    assert kas_mcp_lazy.main([*argv, "--", "srv"]) == 5
    assert seen == {
        "argv": ["srv"],
        "idle": kas_mcp_lazy.SESSION_IDLE_SECS,
        "recheck": kas_mcp_lazy.LIST_RECHECK_SECS,
        "cache": str(tmp_path / "k9.json"),
        "taskkill": "tk",
    }
    assert int(signal_number("SIGTERM")) in handlers

    exits: list[int] = []

    def _exit(code: int) -> None:
        exits.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(kas_mcp_lazy.os, "_exit", _exit)
    with pytest.raises(SystemExit):
        handlers[int(signal_number("SIGTERM"))](signal_number("SIGTERM"), None)
    assert exits == [128 + int(signal_number("SIGTERM"))]


def test_main_carries_on_when_a_signal_cannot_be_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_sig: int, _handler: Any) -> None:
        raise ValueError("not the main thread")

    monkeypatch.setattr(kas_mcp_lazy.LazyServer, "run", lambda self, stdin: 0)
    monkeypatch.setattr(kas_mcp_lazy.signal, "signal", refuse)
    assert kas_mcp_lazy.main(["--recheck", "0.01", "--", "srv"]) == 0


@pytest.mark.parametrize("home", ["someone", ""], ids=["a home folder", "the root"])
def test_the_launchers_copy_of_the_home_collapse_answers_as_the_shared_one(
    monkeypatch: pytest.MonkeyPatch, home: str
) -> None:
    """The launcher imports nothing of the package, so it keeps its own copy."""
    root = os.path.abspath(os.sep)
    home = os.path.join(root, home) if home else root
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    for path in (home, home + "-other", os.path.join(home, "bin", "npx"), root, "npx", ""):
        assert kas_mcp_lazy._home_collapsed(path) == program_resolution.home_collapsed(path)
