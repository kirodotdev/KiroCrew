"""One listener served by one gatewayd after another, each a process of its own.

The hand-over differs by platform (a descriptor, or on Windows a duplicate written to the
new process), and so does who accepts (the loop, or on Windows a thread:
``http_front_accept``). What an engine sees does not: the port is never free, a request
sent while no daemon runs waits, and the next daemon answers it.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import MagicMock

import pytest
from mcp_http_front_helpers import _held_listeners, hold  # noqa: F401

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import (
    http_front,
    http_front_accept,
    http_front_budget,
    http_listener,
    manager_http_regrant,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("subprocess_spawn"),
]

SOCK = "/run/gw.sock"
#: A gatewayd's front and nothing else: adopts what it was handed, serves, says its pid.
_DAEMON = """
import asyncio, os, sys
from kiro_crew.mcp_gateway import http_front, http_listener

async def main():
    sock = http_listener.adopt_handed(int(sys.argv[2]))
    if sock is None:
        print("no listener", flush=True)
        return
    await http_front.start(lambda *_a: None, sock)
    http_front._STATE["regrant_done"] = True
    print(os.getpid(), flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
"""


async def _daemon(tmp_path: Path) -> Any:
    """Start one as ``GatewayManager`` starts gatewayd; answers once it serves."""
    script = tmp_path / "daemon.py"
    script.write_text(_DAEMON, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    http_argv, fds = manager_http_regrant.spawn_args(SOCK)
    argv, stdin = manager_http_regrant.launch([sys.executable, str(script)], http_argv, env)
    process = await asyncio.create_subprocess_exec(
        *argv, stdin=stdin, stdout=asyncio.subprocess.PIPE, env=env, pass_fds=fds
    )
    manager_http_regrant.note_spawned(SOCK, process)
    said = await finished(process.stdout.readline(), "the daemon's front")
    assert int(said) == process.pid == http_listener.serving_daemon(SOCK)
    return process


async def _end(process: Any) -> None:
    process.kill()
    await finished(process.wait(), "the daemon's end")


async def _asked(port: int) -> Any:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        f"POST /mcp/x HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        "Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
    )
    await writer.drain()
    return reader, writer


async def _status(asked: Any) -> bytes:
    reader, writer = asked
    try:
        return await finished(reader.readline(), "the front's status line")
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_each_killed_daemon_is_followed_by_one_that_serves_the_same_port(tmp_path) -> None:
    waiting = None
    for _ in range(3):
        process = await _daemon(tmp_path)
        port = http_listener.held_port(SOCK)
        try:
            if waiting is not None:  # sent while no daemon ran
                assert (await _status(waiting)).startswith(b"HTTP/1.1 401")
            for _ in range(2):
                assert (await _status(await _asked(port))).startswith(b"HTTP/1.1 401")
        finally:
            await _end(process)
        waiting = await _asked(port)
    waiting[1].close()


@pytest.fixture
def many_files() -> Iterator[None]:
    """Room for 300 clients, here and in the daemon started from here: macOS gives a
    process 256 files, and the real gatewayd raises its own limit at start."""
    if platform_compat.IS_WINDOWS:
        yield
        return
    import resource

    before = resource.getrlimit(resource.RLIMIT_NOFILE)
    platform_compat.raise_nofile_soft_limit(4096)
    yield
    resource.setrlimit(resource.RLIMIT_NOFILE, before)


@pytest.mark.asyncio
async def test_more_clients_than_a_small_queue_wait_for_the_next_daemon(
    tmp_path, many_files
) -> None:
    """Sixty chats reconnect at once while no daemon runs; none is refused.

    Past the host's ``somaxconn`` (128 on an older kernel) a connect waits for the daemon,
    so all of them are under way before it starts, not finished one after the other."""
    port = hold(SOCK).getsockname()[1]
    asking = [asyncio.create_task(_asked(port)) for _ in range(300)]
    await async_wait_until(lambda: any(task.done() for task in asking))
    process = await _daemon(tmp_path)
    try:
        waiting = await finished(asyncio.gather(*asking), "every connect")
        answers = await asyncio.gather(*(_status(one) for one in waiting))
        assert all(line.startswith(b"HTTP/1.1 401") for line in answers)
    finally:
        await _end(process)


@pytest.fixture
def threaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The thread accepts on every platform here."""
    monkeypatch.setattr(http_front_accept, "IS_WINDOWS", True)


@pytest.mark.asyncio
async def test_a_front_that_stops_leaves_the_listener_to_the_next(threaded) -> None:
    sock = hold(SOCK)
    port = sock.getsockname()[1]
    for _ in range(2):
        assert await http_front.start(lambda *_a: None, sock.dup()) == port
        [site] = http_front._STATE["runner"].sites
        acceptor = site._server
        assert isinstance(site, http_front_accept.ThreadSite) and acceptor._thread.is_alive()
        http_front._STATE["regrant_done"] = True
        assert (await _status(await _asked(port))).startswith(b"HTTP/1.1 401")
        await http_front.stop()
        assert not acceptor._thread.is_alive() and acceptor.sockets == ()
        assert sock.fileno() >= 0
        acceptor.close()  # a second close is nothing


@pytest.mark.asyncio
async def test_a_client_that_leaves_and_a_refused_accept_do_not_end_the_thread(
    threaded, monkeypatch
) -> None:
    monkeypatch.setattr(http_front_accept, "_RETRY_SECS", 0.01)  # flake-ok: a skipped pause
    refusals = [OSError(24, "no more sockets"), ConnectionResetError(), BlockingIOError()]
    tried: list[int] = []

    class _Refusing(socket.socket):
        def accept(self) -> Any:  # type: ignore[override]
            tried.append(1)
            if refusals:
                raise refusals.pop(0)
            return super().accept()

    sock = hold(SOCK)
    await http_front.start(lambda *_a: None, _Refusing(fileno=sock.dup().detach()))
    try:
        http_front._STATE["regrant_done"] = True
        assert (await _status(await _asked(sock.getsockname()[1]))).startswith(b"HTTP/1.1 401")
        assert len(tried) == 4
        # One whose connection is gone by the time the loop takes it.
        [site] = http_front._STATE["runner"].sites
        dead, other = socket.socketpair()
        dead.close(), other.close()
        site._server._take(dead)
        await async_wait_until(lambda: not site._server._serving)
        assert (await _status(await _asked(sock.getsockname()[1]))).startswith(b"HTTP/1.1 401")
    finally:
        await http_front.stop()


def test_with_no_daemon_to_come_a_call_ends_at_once() -> None:
    """Sharing was switched off while a turn runs: its engine calls the front once more."""
    hold(SOCK)
    where = ("127.0.0.1", http_listener.held_port(SOCK))
    waited = socket.create_connection(where, default_timeout())
    waited.settimeout(default_timeout())
    http_listener.refuse(SOCK)
    http_listener.refuse(SOCK)  # a second stop is nothing
    refusal = http_listener._HELD[SOCK].refusal
    with waited, socket.create_connection(where, default_timeout()) as new:
        assert waited.recv(1) == b"" and new.recv(1) == b""
    http_listener.spawn_args(SOCK)
    assert refusal is not None and not refusal.is_alive()
    with socket.create_connection(where, default_timeout()) as held:
        held.setblocking(False)
        with pytest.raises(BlockingIOError):
            held.recv(1)  # the daemon being spawned takes this one
    http_listener.refuse("/no-listener.sock")


_RESUME = "GET /mcp/kirocrew-core HTTP/1.1\r\nHost: x\r\n{}\r\n"


@pytest.mark.parametrize(
    "asks, answered",
    [
        ([_RESUME.format('last-event-id: call:"c7"\r\n')], '"c7"'),
        ([_RESUME.format("Last-Event-ID: call:7\r\n")[:40], None], "7"),
        ([_RESUME.format("Last-Event-ID: 12\r\n")], ""),
        ([_RESUME.format("")], ""),
        (["POST /mcp/x HTTP/1.1\r\nLast-Event-ID: call:7\r\nContent-Length: 0\r\n\r\n"], ""),
        (["GET / HTTP/1.1\r\n" + "x" * 70_000], ""),
        ([_RESUME.format("Last-Event-ID: call:" + "[" * 60_000 + "\r\n")], ""),
    ],
    ids=["resumed", "in-two-parts", "another-stream", "a-session", "a-call", "endless", "deep"],
)
def test_with_no_daemon_to_come_a_call_already_running_gets_its_error(
    asks: list[str | None], answered: str
) -> None:
    """The stop cut the call, and its client asks for the rest: told nothing, it waits on."""
    hold(SOCK)
    http_listener.refuse(SOCK)
    where = ("127.0.0.1", http_listener.held_port(SOCK))
    silent = socket.create_connection(where, default_timeout())
    with silent, socket.create_connection(where, default_timeout()) as client:
        client.settimeout(default_timeout())
        whole = _RESUME.format("Last-Event-ID: call:7\r\n")
        with contextlib.suppress(ConnectionError):
            for ask in asks:
                client.sendall((whole[40:] if ask is None else ask).encode())
        said = b""
        with contextlib.suppress(ConnectionError):
            while data := client.recv(65536):
                said += data
    refusal = http_listener._HELD[SOCK].refusal
    assert refusal is not None and refusal.is_alive()
    http_listener.spawn_args(SOCK)
    if not answered:
        assert said == b""
        return
    head, _, body = said.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 ") and b"text/event-stream" in head
    assert f"Content-Length: {len(body)}".encode() in head
    message = json.loads(body.decode().removeprefix("event: message\ndata: "))
    assert json.dumps(message["id"]) == answered
    assert "may or may not have executed" in message["error"]["message"]


def test_a_client_that_sends_nothing_holds_up_neither_the_others_nor_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(http_listener._Refusal, "HEAD_SECS", 3600.0)  # flake-ok: never reached
    hold(SOCK)
    http_listener.refuse(SOCK)
    where = ("127.0.0.1", http_listener.held_port(SOCK))
    with socket.create_connection(where, default_timeout()) as silent:
        silent.settimeout(default_timeout())
        with socket.create_connection(where, default_timeout()) as client:
            client.settimeout(default_timeout())
            client.sendall(_RESUME.format("Last-Event-ID: call:7\r\n").encode())
            assert client.recv(12) == b"HTTP/1.1 200"
        http_listener.spawn_args(SOCK)  # the next daemon's spawn ends the thread
        assert silent.recv(1) == b""


def test_one_connection_too_many_is_closed_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows' ``select`` takes 512 sockets, and past that ends the thread."""
    monkeypatch.setattr(http_listener._Refusal, "MAX_HEADS", 1)
    monkeypatch.setattr(http_listener._Refusal, "HEAD_SECS", 3600.0)  # flake-ok: never reached
    hold(SOCK)
    http_listener.refuse(SOCK)
    where = ("127.0.0.1", http_listener.held_port(SOCK))
    with socket.create_connection(where, default_timeout()) as first:
        with socket.create_connection(where, default_timeout()) as second:
            assert second.recv(1) == b""
        first.settimeout(default_timeout())
        first.sendall(_RESUME.format("Last-Event-ID: call:7\r\n").encode())
        assert first.recv(12) == b"HTTP/1.1 200"
    http_listener.spawn_args(SOCK)


def test_a_refused_accept_does_not_end_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_listener._Refusal, "RETRY_SECS", 0.01)  # flake-ok: a skipped pause
    refusals = [OSError(24, "no more sockets"), ConnectionResetError(), BlockingIOError()]

    class _Refusing(socket.socket):
        def accept(self) -> Any:  # type: ignore[override]
            if refusals:
                raise refusals.pop(0)
            return super().accept()

    sock = hold(SOCK)
    with _Refusing(fileno=sock.dup().detach()) as refusing:
        refusal = http_listener._Refusal(refusing)
        refusal.start()
        with socket.create_connection(sock.getsockname(), default_timeout()) as client:
            assert client.recv(1) == b"" and refusals == []
        refusal.end()


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_listener, "IS_WINDOWS", True)
    if sys.platform != "win32":
        monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_KEEPALIVE, raising=False)
        monkeypatch.setattr(ctypes, "WinDLL", lambda _n: MagicMock(), raising=False)


def _venv(monkeypatch: pytest.MonkeyPatch, hops: int) -> None:
    monkeypatch.setattr(platform_compat, "python_launcher_hops", lambda: hops)
    monkeypatch.setattr(sys, "_base_executable", "C:/base/python.exe", raising=False)


def test_on_windows_the_socket_goes_to_the_interpreter_not_to_its_launcher(
    windows, monkeypatch
) -> None:
    """A duplicate opens in one process, so the spawned pid must be the daemon's own."""
    http_argv, fds = http_listener.spawn_args(SOCK)
    assert (http_argv, fds) == ([http_listener.FD_FLAG, "0"], ())
    argv, env = ["C:/venv/Scripts/python.exe", "-m", "gatewayd"], {"A": "1"}
    _venv(monkeypatch, 0)
    assert http_listener.launch(argv, http_argv, env) == ([*argv, *http_argv], subprocess.PIPE)
    assert env == {"A": "1"}
    _venv(monkeypatch, 1)
    started, _pipe = http_listener.launch(argv, http_argv, env)
    assert started == ["C:/base/python.exe", "-m", "gatewayd", *http_argv]
    assert env == {"A": "1", "__PYVENV_LAUNCHER__": argv[0]}


@pytest.mark.parametrize("fails", [False, True], ids=["shared", "refused"])
def test_the_new_daemons_stdin_gets_its_duplicate_and_always_ends(fails: bool) -> None:
    """With no data the daemon runs no front, and its sessions keep their stubs."""
    said: list[Any] = []

    def share(pid: int) -> bytes:
        if fails:
            raise OSError("gone")
        return b"for %d" % pid

    real = hold(SOCK)
    http_listener._HELD[SOCK].sock = SimpleNamespace(share=share, close=real.close)
    pipe = SimpleNamespace(write=said.append, close=lambda: said.append("closed"))
    http_listener.hand_over(SOCK, SimpleNamespace(pid=UNALLOCATABLE_PID, stdin=pipe))
    assert said == ([] if fails else [b"for %d" % UNALLOCATABLE_PID]) + ["closed"]
    http_listener.hand_over(SOCK, SimpleNamespace(pid=UNALLOCATABLE_PID, stdin=None))  # not Windows


def test_with_nothing_to_hand_over_the_spawn_is_mains() -> None:
    argv, env = ["python", "-m", "gatewayd"], {"A": "1"}
    assert manager_http_regrant.launch(argv, [], env) == (argv, asyncio.subprocess.DEVNULL)
    assert env == {"A": "1"}


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows hands over on stdin")
@pytest.mark.asyncio
async def test_a_daemon_whose_stdin_holds_no_socket_runs_no_front(tmp_path) -> None:
    script = tmp_path / "daemon.py"
    script.write_text(_DAEMON, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    for data in (b"", b"not a socket"):
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, str(script), http_listener.FD_FLAG, "0"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env=env,
        )
        out, _err = await finished(process.communicate(data), "the daemon's answer")
        assert out.strip() == b"no listener"


@pytest.mark.parametrize(("on_windows", "cap"), [(True, 8192), (False, 1024)])
def test_windows_has_no_descriptor_limit_to_halve(monkeypatch, on_windows: bool, cap: int) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", on_windows)
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: 0)
    assert http_front_budget._connection_cap() == cap


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["own-token", None])
async def test_the_daemon_still_gets_its_owners_pid_and_start_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    """Main's arguments, in the spawn that also hands over the front's socket."""
    from kiro_crew.mcp_gateway import manager

    launched: list[tuple[str, ...]] = []

    async def launch(*argv: str, **_kwargs: Any) -> SimpleNamespace:
        launched.append(argv)
        return SimpleNamespace(returncode=None, pid=UNALLOCATABLE_PID, stdin=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: token)
    spec = manager.GatewaySpec(socket_path=Path("gw.sock"))
    gateway = manager.GatewayManager(spec)
    monkeypatch.setattr(gateway, "_gatewayd_log_path", lambda: tmp_path / "logs" / "gw.stdout")
    monkeypatch.setattr(gateway, "_host_memory_mb", lambda: 2048.0)
    monkeypatch.setattr(gateway, "_credential_watch_paths", lambda: [])
    await gateway._spawn_once()
    [argv] = launched
    assert argv[argv.index("--owner-pid") + 1] == str(os.getpid())
    starts = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--owner-start"]
    assert starts == ([token] if token else [])
    assert http_listener.serving_daemon("gw.sock") == UNALLOCATABLE_PID
