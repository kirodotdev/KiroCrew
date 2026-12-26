"""The dashboard tunnel and the sign-in callback tunnel are ready only on the plugin's report.

A stand-in plugin runs where ``open_port_forward`` spawns its child (the argv
builder points at it). It binds ``127.0.0.1:<port>``, prints the line the real
session-manager-plugin prints once it has bound the port, and records what is sent
to it. In ``late`` mode another local listener takes the port right after the spawn,
and the stand-in first waits, as the real plugin waits for its session handshake: the
forward's child still runs, but the listener answering the port is not the forward's.
"""

from __future__ import annotations

import socket
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest

from kiro_crew.cloud import connect, login, ssm
from kiro_crew.testing.wait import wait_until

# One worker runs the four stand-in children, one test at a time.
pytestmark = pytest.mark.xdist_group(name="cloud_forward_stand_in")

# The stand-in's exit codes when its bind is refused: in late mode the other listener
# holds the port; otherwise something outside the test took it first.
_HELD, _TAKEN = 5, 3

_STAND_IN = """
import os, socket, sys, time
port, mode, record = int(sys.argv[1]), sys.argv[2], sys.argv[3]
if mode == "late":
    # The test touches .taken once the other listener holds the port, within
    # moments of the spawn; the ceiling only ends a lost run.
    end = time.monotonic() + 60
    while not os.path.exists(record + ".taken"):
        if time.monotonic() > end:
            sys.exit(4)
        time.sleep(0.05)
    # The session handshake: bind only once the test sent the browser somewhere,
    # or after a few seconds.
    end = time.monotonic() + 3
    while not os.path.exists(record + ".sent") and time.monotonic() < end:
        time.sleep(0.05)
listener = socket.socket()
try:
    listener.bind(("127.0.0.1", port))
except OSError:
    # The port is taken, so the forward ends, as the plugin's does.
    sys.exit(5 if mode == "late" else 3)
listener.listen(8)
print(f"Port {port} opened for sessionId s-test.", flush=True)
while True:
    conn, _ = listener.accept()
    with conn, open(record, "ab") as out:
        while True:
            data = conn.recv(4096)
            if not data:
                break
            out.write(data)
            out.flush()
"""

_AUTH_URL = "https://auth.example.com/start?session=abc"


def _free_port() -> int:
    """A loopback port nobody listens on: the forward needs its number before it binds."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _OtherListener:
    """Another local process's listener on the forward's port, recording what reaches it."""

    def __init__(self, port: int) -> None:
        self._sock = socket.create_server(("127.0.0.1", port))
        self._stop = False
        self.received = bytearray()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            conn, _ = self._sock.accept()
            if self._stop:
                conn.close()
                return
            with conn:
                while data := conn.recv(4096):
                    self.received += data

    def close(self) -> None:
        self._stop = True
        # Wake the accept with one last connection, so the thread ends on its own.
        socket.create_connection(self._sock.getsockname()).close()
        wait_until(lambda: not self._thread.is_alive(), describe=lambda: "the listener thread")
        self._sock.close()


class _Forward:
    """Points ``open_port_forward`` at the stand-in and records what reaches it."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._script = tmp_path / "plugin.py"
        self._script.write_text(_STAND_IN, encoding="utf-8")
        self.record = tmp_path / "plugin-received"
        self._sent = tmp_path / "plugin-received.sent"
        self._taken = tmp_path / "plugin-received.taken"
        self._monkeypatch = monkeypatch
        self.procs: list = []
        self.others: list[_OtherListener] = []
        self.minted = 0
        self.opened: list[str] = []
        self._port_taken = False

    def run(self, mode: str, scenario, *, other_takes_port: bool):
        """Run ``scenario(port)`` against the stand-in and return ``(port, its result)``.

        The forward needs its port number before anything binds it, so another process
        on this machine can take a free port first (D9). That run is set aside and the
        scenario runs again on a fresh port.
        """
        self._patch(mode, other_takes_port)
        for _ in range(3):
            port = _free_port()
            result = scenario(port)
            if not self._port_taken and all(p.poll() != _TAKEN for p in self.procs):
                return port, result
            result.close()
            self.close()
            self.procs, self.others, self.minted, self.opened = [], [], 0, []
            self._port_taken = False
            for stale in (self.record, self._sent, self._taken):
                stale.unlink(missing_ok=True)
        raise AssertionError("three free loopback ports in a row were taken by other processes")

    def _patch(self, mode: str, other_takes_port: bool) -> None:
        head, record = [sys.executable, "-B", str(self._script)], str(self.record)
        self._monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        self._monkeypatch.setattr(
            ssm,
            "build_port_forward_argv",
            lambda _t, _r, local, *_a, **_k: [*head, str(local), mode, record],
        )
        real_free, real_open = ssm.port_is_free, ssm.open_port_forward

        def _free(port: int, *args, **kwargs) -> bool:
            free = real_free(port, *args, **kwargs)
            self._port_taken |= not free
            return free

        def _open(*args, **kwargs):
            proc = real_open(*args, **kwargs)
            self.procs.append(proc)
            if other_takes_port:  # right after the spawn, before the plugin binds
                try:
                    self.others.append(_OtherListener(args[2]))
                except OSError:  # something outside the test holds the port
                    self._port_taken = True
                self._taken.touch()
            return proc

        self._monkeypatch.setattr(ssm, "port_is_free", _free)
        self._monkeypatch.setattr(ssm, "open_port_forward", _open)

    def mint(self, *_args, **_kwargs) -> str:
        self.minted += 1
        return "tok"

    def browse(self, url: str) -> bool:
        """The browser: send a request to *url* when it is on this machine."""
        self.opened.append(url)
        parts = urllib.parse.urlsplit(url)
        if parts.hostname == "127.0.0.1":
            with socket.create_connection((parts.hostname, parts.port)) as sock:
                sock.sendall(f"GET /?{parts.query} HTTP/1.1\r\n\r\n".encode())
        self._sent.touch()
        return True

    def plugin_received(self) -> bytes:
        return self.record.read_bytes() if self.record.exists() else b""

    def close(self) -> None:
        for proc in self.procs:
            ssm.kill_port_forward(proc)
        for other in self.others:
            other.close()


@pytest.fixture
def forward(tmp_path, monkeypatch):
    fwd = _Forward(tmp_path, monkeypatch)
    yield fwd
    fwd.close()


def _connect(forward: _Forward, monkeypatch):
    monkeypatch.setattr(connect, "mint_token", forward.mint)
    monkeypatch.setattr(connect, "_browser_open_supported", lambda: True)
    # A user's own lookup value keeps the faked opener in process on Windows too.
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
    monkeypatch.setattr(connect.webbrowser, "open", lambda u, **_k: forward.browse(u))
    return lambda port: connect.connect("i-0abc", "dev", "us-east-1", local_port=port)


def _callback_login(forward: _Forward, monkeypatch, commands: list[str]):
    ports: list[int] = []

    def fake_run_command(_instance_id, command, *_args, **_kwargs):
        commands.append(command)
        if "mkfifo" in command:
            out = f"Forward http://localhost:{ports[-1]}/callback, then press Enter"
            return ssm.CommandResult("Success", out, "", 0)
        if "exec 4<>" in command:
            return ssm.CommandResult("Success", f"Open {_AUTH_URL}", "", 0)
        raise AssertionError(command)

    monkeypatch.setattr(ssm, "run_command", fake_run_command)
    monkeypatch.setattr(login, "_open_browser", forward.browse)

    def start(port: int) -> login.LoginPrompt:
        ports.append(port)
        commands.clear()
        return login._start_callback_login("i-0abc", "dev", "us-west-2", open_browser=True)

    return start


class TestDashboardTunnel:
    def test_a_listener_that_took_the_port_first_never_gets_a_token(self, forward, monkeypatch):
        port, conn = forward.run("late", _connect(forward, monkeypatch), other_takes_port=True)

        assert conn.ready is False
        assert str(port) in conn.error
        assert forward.minted == 0  # no token was minted
        assert forward.opened == []
        assert bytes(forward.others[0].received) == b""
        assert forward.procs[0].poll() == _HELD  # the stand-in found the port held and ended

    def test_the_tunnel_is_ready_once_its_plugin_reports_the_port(self, forward, monkeypatch):
        port, conn = forward.run("ready", _connect(forward, monkeypatch), other_takes_port=False)
        try:
            assert conn.ready is True, conn.error
            assert conn.url == f"http://127.0.0.1:{port}/?token=tok"
            assert forward.minted == 1
            assert forward.opened == [conn.url]
            wait_until(
                lambda: b"token=tok" in forward.plugin_received(),
                describe=lambda: f"the plugin received {forward.plugin_received()!r}",
            )
        finally:
            conn.close()


class TestSignInCallbackTunnel:
    def test_a_listener_that_took_the_port_first_never_gets_the_callback(
        self, forward, monkeypatch
    ):
        commands: list[str] = []
        start = _callback_login(forward, monkeypatch, commands)

        port, prompt = forward.run("late", start, other_takes_port=True)

        assert prompt.error == (
            f"SSM callback port-forward did not become ready on local port {port}."
        )
        assert prompt.port_forward is None
        assert forward.opened == []
        assert not any("exec 4<>" in command for command in commands)  # sign-in not continued
        assert forward.procs[0].poll() == _HELD  # the stand-in found the port held and ended

    def test_the_callback_is_ready_once_its_plugin_reports_the_port(self, forward, monkeypatch):
        start = _callback_login(forward, monkeypatch, [])

        _, prompt = forward.run("ready", start, other_takes_port=False)
        try:
            assert prompt.error == ""
            assert prompt.url == _AUTH_URL
            assert prompt.port_forward is forward.procs[0]
            assert forward.opened == [_AUTH_URL]
        finally:
            prompt.close()
