"""How a script cron's MCP server is stopped: the whole tree, on every platform.

Windows is driven by mocks only: ``platform_compat`` is swapped through the facade,
so no real ``taskkill`` runs and no real ``.cmd`` server is started. The POSIX stop
is ``platform_compat.terminate_popen_tree_pinned`` (its own order, grace and
fallback are pinned in ``test_platform_compat_terminate_popen_tree.py``); on POSIX
a real ``/bin/sh`` launcher that starts the server as its child proves the server
does not outlive ``close()``.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from spawn_test_helpers import await_gone, kill_leftovers, plain_sleeper_argv

import kiro_crew.cron_script as cron_script
from kiro_crew import cron_script_mcp, platform_compat
from kiro_crew.cron_script_mcp import KeptMcpServers, McpToolClient
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout, wait_until


def _client(stderr_name=None):
    client = object.__new__(McpToolClient)
    client._proc = MagicMock(pid=UNALLOCATABLE_PID)
    client._sandbox_cleanup = None
    if stderr_name is not None:
        client._stderr_file = SimpleNamespace(name=str(stderr_name), close=lambda: None)
    return client


def _platform(monkeypatch, *, windows):
    fake = SimpleNamespace(
        IS_WINDOWS=windows,
        kill_popen_tree=MagicMock(),
        terminate_popen_tree_pinned=MagicMock(),
    )
    monkeypatch.setattr(cron_script, "platform_compat", fake)
    return fake


def test_windows_close_stops_the_whole_server_tree(monkeypatch):
    fake = _platform(monkeypatch, windows=True)
    client = _client()
    client.close()
    fake.kill_popen_tree.assert_called_once_with(client._proc)
    fake.terminate_popen_tree_pinned.assert_not_called()
    client._proc.terminate.assert_not_called()
    client._proc.wait.assert_called_once()


def test_posix_close_stops_the_server_and_the_descendants_read_before_it(monkeypatch):
    fake = _platform(monkeypatch, windows=False)
    client = _client()
    client.close()
    fake.terminate_popen_tree_pinned.assert_called_once_with(
        client._proc, grace_secs=5.0  # flake-ok: a mock's asserted argument; nothing here waits
    )
    fake.kill_popen_tree.assert_not_called()
    client._proc.terminate.assert_not_called()


_STUB_SERVER = """\
import json, os, sys, time
tmp = sys.argv[1] + ".tmp"
with open(tmp, "w") as handle:
    handle.write(str(os.getpid()))
os.replace(tmp, sys.argv[1])
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {}}
    else:
        result = {"content": [{"type": "text", "text": "pong"}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
time.sleep(30)
"""


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="a real /bin/sh launcher tree")
def test_a_server_behind_a_launcher_script_does_not_outlive_close(tmp_path, monkeypatch):
    """The launcher runs the server as its child, without ``exec``, so SIGTERM to the
    launcher alone would leave the server running under init."""
    stub = tmp_path / "stub.py"
    stub.write_text(_STUB_SERVER, encoding="utf-8")
    pidfile = tmp_path / "server.pid"
    launcher = tmp_path / "launcher.sh"
    launcher.write_text(
        f'{shlex.quote(sys.executable)} {shlex.quote(str(stub))} "$1"\nexit $?\n', encoding="utf-8"
    )
    argv = ["/bin/sh", str(launcher), str(pidfile)]
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    cron_script._resolve_mcp_server.cache_clear()
    control = subprocess.Popen(plain_sleeper_argv(30), cwd=tmp_path)
    server_pid = 0
    try:
        with (
            patch("kiro_crew.cron_script._resolve_mcp_server", return_value=(tuple(argv), {})),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(list(argv), None)),
            patch("kiro_crew.cron_script.cgroup_scope_argv", side_effect=lambda argv: list(argv)),
        ):
            client = McpToolClient("stub")
        try:
            assert client.call_tool("ping", {}) == "pong"
            server_pid = int(
                wait_until(
                    lambda: pidfile.read_text(encoding="utf-8"), ignoring=(FileNotFoundError,)
                )
            )
            assert server_pid != client._proc.pid, "the launcher must not have exec'd"
            assert os.getpgid(control.pid) == os.getpgid(
                client._proc.pid
            ), "the control shares the server's group: only a by-pid stop leaves it alive"
        finally:
            client.close()
        assert await_gone(server_pid), f"server {server_pid} outlived close()"
        assert client._proc.poll() is not None
        assert platform_compat.pid_exists(control.pid) and control.poll() is None
    finally:
        kill_leftovers([server_pid] if server_pid else [])
        control.kill()
        control.wait(timeout=10)


def test_a_capture_file_that_cannot_be_deleted_is_logged_at_warning(tmp_path, monkeypatch, caplog):
    _platform(monkeypatch, windows=False)
    held = tmp_path / "mcp-stderr-held.log"
    held.mkdir()  # unlink() of a directory raises OSError on every platform
    client = _client(stderr_name=held)
    with caplog.at_level(logging.WARNING, logger=cron_script_mcp.logger.name):
        client.close()
    assert any(
        r.levelno == logging.WARNING and "stderr capture" in r.getMessage() for r in caplog.records
    )


class _WatchedLock:
    """The capture lock, telling the test when a second holder starts waiting for it."""

    def __init__(self):
        self._lock = threading.Lock()
        self.contended = threading.Event()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.contended.set()
            self._lock.acquire()

    def __exit__(self, *exc):
        self._lock.release()


def test_close_deletes_the_capture_only_after_a_tail_read_of_it_ends(tmp_path, monkeypatch):
    """A call given up on reads the stderr capture on its own thread once the stop has
    closed the server's stdout, and Windows refuses to delete a file that is open."""
    _platform(monkeypatch, windows=True)
    capture = tmp_path / "mcp-stderr-read.log"
    # Longer than the tail's read span, so the read scans the head while the file is open.
    capture.write_text("x" * (cron_script_mcp._STDERR_TAIL_READ_SPAN + 1024), encoding="utf-8")
    client = _client(stderr_name=capture)
    client._server_name = "stub"
    client._proc.stdout.readline.return_value = ""  # the stop closed the server's stdout
    reading, release = threading.Event(), threading.Event()
    scan = cron_script_mcp._pem_state_before

    def held_scan(fh, end):
        reading.set()
        release.wait(default_timeout())
        return scan(fh, end)

    class WindowsPath:
        def __init__(self, name):
            self._path = Path(name)

        def unlink(self, missing_ok=False):
            if reading.is_set() and not release.is_set():
                raise PermissionError(13, "the file is open in another thread")
            self._path.unlink(missing_ok=missing_ok)

    lock = _WatchedLock()
    monkeypatch.setattr(cron_script, "_pem_state_before", held_scan)
    monkeypatch.setattr(cron_script, "Path", WindowsPath)
    monkeypatch.setattr(McpToolClient, "_capture_lock", lock, raising=False)
    errors: list[Exception] = []

    def given_up_call():
        try:
            client._local_answer("tools/call", 1)
        except RuntimeError as error:
            errors.append(error)

    reader = threading.Thread(target=given_up_call, daemon=True)
    reader.start()
    assert reading.wait(default_timeout()), "the tail read never opened the capture"
    closer = threading.Thread(target=client.close, daemon=True)
    closer.start()
    wait_until(lambda: lock.contended.is_set() or not closer.is_alive())
    release.set()
    closer.join(default_timeout())
    reader.join(default_timeout())
    assert not closer.is_alive() and not reader.is_alive()
    assert errors and "disconnected during 'tools/call'" in str(errors[0])
    assert not capture.exists(), "close() tried to delete the capture during the tail read"


class _ServerTeardown:
    """A server process as Windows reports it while ``taskkill /F`` stops it.

    ``TerminateProcess`` starts the stop and returns. From then on the kernel refuses
    another ``TerminateProcess`` (ACCESS_DENIED, a process already in teardown) and
    the exit code reads back, but the process object is signalled, and the handles the
    server inherited (its stderr capture among them) are closed, only when the
    teardown ends, which the test releases.
    """

    def __init__(self):
        self.stopping = False
        self.waited = threading.Event()
        self.ended = threading.Event()

    def terminate_process(self):
        if self.stopping:
            raise PermissionError(13, "Access is denied")
        self.stopping = True

    def exit_code(self):
        return 1 if self.stopping else 259  # 259 is STILL_ACTIVE

    def wait(self, timeout):
        self.waited.set()
        return self.ended.wait(timeout)


class _WindowsPopen:
    """``subprocess.Popen``'s Windows ``kill``, ``poll`` and ``wait`` (CPython 3.12,
    ``Lib/subprocess.py``), with :class:`_ServerTeardown` standing in for ``_winapi``."""

    args = ["server"]
    pid = UNALLOCATABLE_PID

    def __init__(self, server):
        self._server = server
        self.returncode = None

    def kill(self):
        if self.returncode is not None:
            return
        try:
            self._server.terminate_process()
        except PermissionError:
            rc = self._server.exit_code()
            if rc == 259:
                raise
            self.returncode = rc

    def poll(self):
        if self.returncode is None and self._server.ended.is_set():
            self.returncode = self._server.exit_code()
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            if not self._server.wait(timeout):
                raise subprocess.TimeoutExpired(self.args, timeout)
            self.returncode = self._server.exit_code()
        return self.returncode


def test_windows_close_deletes_the_capture_only_once_the_stopped_server_lets_go_of_it(
    tmp_path, monkeypatch, caplog
):
    """``taskkill`` starts the server's teardown; the tree kill's ``Popen.kill()`` that
    follows is refused and reads the exit code, so ``Popen`` counts the server as
    finished while it still holds the stderr capture it inherited, and Windows refuses
    to delete a file that is open."""
    server = _ServerTeardown()
    monkeypatch.setattr(
        cron_script,
        "platform_compat",
        SimpleNamespace(IS_WINDOWS=True, kill_popen_tree=platform_compat.kill_popen_tree),
    )
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(
        platform_compat, "kill_process_tree", lambda pid: server.terminate_process()
    )

    class WindowsPath:
        def __init__(self, name):
            self._path = Path(name)

        def unlink(self, missing_ok=False):
            if not server.ended.is_set():
                raise PermissionError(13, "the server still holds the file open", str(self._path))
            self._path.unlink(missing_ok=missing_ok)

    monkeypatch.setattr(cron_script, "Path", WindowsPath)
    capture = tmp_path / "mcp-stderr-held.log"
    capture.write_text("", encoding="utf-8")
    client = _client(stderr_name=capture)
    client._proc = _WindowsPopen(server)

    with caplog.at_level(logging.WARNING, logger=cron_script_mcp.logger.name):
        closer = threading.Thread(target=client.close, daemon=True)
        closer.start()
        try:
            wait_until(lambda: server.waited.is_set() or not closer.is_alive())
        finally:
            server.ended.set()
            closer.join(default_timeout())
    assert not closer.is_alive()
    assert not capture.exists(), "close() deleted the capture before the server let go of it"
    assert not [r for r in caplog.records if "stderr capture" in r.getMessage()]


def test_a_failed_stop_never_replaces_the_calls_own_error(monkeypatch):
    class StuckClient:
        def __init__(self, server, session_key="", answer_by=None):
            pass

        def call_tool(self, tool, args):
            raise RuntimeError("MCP server 'slack' disconnected")

        def close(self):
            raise PermissionError("capture file still open")

    monkeypatch.setattr(cron_script, "McpToolClient", StuckClient)
    servers = KeptMcpServers()
    monkeypatch.setattr(servers, "_tools_switched_off", lambda server: frozenset())
    with pytest.raises(RuntimeError, match="disconnected"):
        servers.call_tool("slack", "post", {})
