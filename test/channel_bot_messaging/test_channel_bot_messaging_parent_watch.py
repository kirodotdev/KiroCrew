"""The bot messaging server exits once the channel host that started it is gone.

A server left running after its gateway died keeps ``bot_messaging.db`` open beside
the next gateway's server, so writes contend for the database lock.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew import platform_compat
from kiro_crew.testing.wait import wait_until
from kirocrew_channel_bot_messaging import __main__ as server_main
from kirocrew_channel_kit import owner

#: The ``src`` folder holding ``kirocrew_channel_bot_messaging``.
PKG = Path(__file__).resolve().parents[2] / "src"
#: The channel host, standing in: starts the server (on the interpreter ``argv[2]``
#: names) as its child with its own pid as ``CHANNEL_HOST_PID`` and the host's stdout
#: as the server's, prints the child's pid, then waits on the server, so it ends too
#: when the server exits first. The test's end of that pipe reads EOF only once every
#: process holding it, the server included, is gone.
HOST = (
    "import os, subprocess, sys\n"
    "env = dict(os.environ, CHANNEL_HOST_PID=str(os.getpid()))\n"
    "with open(sys.argv[1], 'wb') as log:\n"
    "    child = subprocess.Popen([sys.argv[2], '-m', 'kirocrew_channel_bot_messaging'],\n"
    "                             env=env, stdin=subprocess.DEVNULL,\n"
    "                             stdout=sys.stdout, stderr=log)\n"
    "print(child.pid, flush=True)\n"
    "child.wait()\n"
)
#: The interpreter itself, never a Windows venv's redirector (see ``_Host``).
_HOST_PYTHON = getattr(sys, "_base_executable", sys.executable)
#: The line uvicorn logs once the server listens, naming the port the OS chose.
#: uvicorn colours the address when its stdout is a terminal.
LISTENING = re.compile(r"running on (?:\x1b\[[0-9;]*m)?http://127\.0\.0\.1:(\d+)")


class _Host:
    """One stand-in host and the server it started on a port the OS picks."""

    def __init__(self, tmp_path: Path) -> None:
        #: The server's port, read from its log once it listens.
        self.port = 0
        self.log = tmp_path / "server.log"
        env = {
            **os.environ,
            "PYTHONPATH": str(PKG),
            # Picked by the OS as the server binds, so no other process takes it first.
            "CHANNEL_PORT": "0",
            "CHANNEL_STATE_DIR": str(tmp_path / "state"),
        }
        with unblocked_signals():
            self.proc = subprocess.Popen(
                # The host runs on the base interpreter: a Windows venv's python.exe is
                # a redirector whose kill-on-close job would take the server down with
                # a killed host, passing without the watch. The host needs only the
                # stdlib; the server keeps the venv's interpreter.
                [_HOST_PYTHON, "-c", HOST, str(self.log), sys.executable],
                cwd=tmp_path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                # Its own group, which the server joins, so the cleanup's group kill
                # on POSIX reaches the server and never this test's own group.
                start_new_session=os.name == "posix",
            )
        self.gone = threading.Event()
        self.server_pid = 0
        self.server_start: str | None = None
        self._draining = False
        try:
            assert self.proc.stdout is not None
            self.server_pid = int(self.proc.stdout.readline())
            # Read while the host still holds the server, so the pid names it.
            self.server_start = platform_compat.process_start_time(self.server_pid)
            self._draining = True
            threading.Thread(target=self._drain, name="server-pipe", daemon=True).start()
        except BaseException:
            # A setup that fails or is interrupted (Ctrl-C) ends what it started:
            # the caller holds no handle to close yet.
            self.close()
            raise

    def _drain(self) -> None:
        assert self.proc.stdout is not None
        self.proc.stdout.read()
        self.gone.set()

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def serving(self) -> bool:
        """True once this server bound its port; raises when it exited first."""
        found = LISTENING.search(self.text())
        if found:
            self.port = int(found[1])
            return True
        if self.gone.is_set():
            raise AssertionError(self.text() or "the server exited before it listened")
        return False

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(10)
        if not self.gone.is_set():
            # An orphan this test failed on, ended by its pinned identity.
            if os.name == "posix":
                # macOS answers EPERM for a group whose members are all zombies.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
            elif self.server_start is not None:
                platform_compat.kill_process_tree_pinned(self.server_pid, self.server_start)
            if self._draining:
                wait_until(self.gone.is_set, describe=lambda: "the stray server survived its kill")
        if self.proc.stdout is not None:
            self.proc.stdout.close()


@contextlib.contextmanager
def _serving_host(tmp_path: Path) -> Iterator[_Host]:
    """A host whose server is listening."""
    host = _Host(tmp_path)
    try:
        wait_until(host.serving, describe=host.text)
        yield host
    finally:
        host.close()


def test_a_server_whose_host_is_killed_exits(tmp_path: Path) -> None:
    with _serving_host(tmp_path) as host:
        host.proc.kill()  # as a gateway killed without stopping its children
        host.proc.wait(10)
        wait_until(host.gone.is_set, describe=lambda: "the server outlived its host")


def test_a_server_with_no_port_set_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHANNEL_PORT", raising=False)
    with pytest.raises(SystemExit, match="CHANNEL_PORT is not set"):
        server_main.main()


class _OsWithExit:
    """``os`` for the kit's module alone, with ``_exit`` recorded instead of run, so
    no other thread in the worker loses its real ``os._exit``."""

    def __init__(self, exits: list[int]) -> None:
        self._exits = exits

    def _exit(self, code: int) -> None:
        self._exits.append(code)

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)


def test_on_windows_the_server_waits_on_a_handle_to_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched: list[int] = []
    exits: list[int] = []
    monkeypatch.setattr(owner, "_exit_with_windows_parent", watched.append)
    monkeypatch.setattr(owner, "os", _OsWithExit(exits))
    monkeypatch.setattr(sys, "platform", "win32")
    server_main.exit_with_parent(4242)
    assert (watched, exits) == ([4242], [])


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows parent watch")
def test_a_windows_server_whose_host_is_gone_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    exits: list[int] = []
    monkeypatch.setattr(owner, "os", _OsWithExit(exits))
    server_main.exit_with_parent(0xFFFFFFF0)  # no such process: no handle opens
    assert exits == [0]
