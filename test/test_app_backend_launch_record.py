"""A backend is on record before it runs.

A gateway that dies hard runs no cleanup, and its next start finds an earlier backend by its
pidfile row alone. So the row is there before the child runs anything of the app, and a
launch that comes to nothing leaves the file as it found it.
"""

from __future__ import annotations

import contextlib
import os
import select
import signal
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from apps_backend_coverage_helpers import _isolated_module_state  # noqa: F401
from apps_backend_coverage_helpers import spawn_root_fixture  # noqa: F401
from apps_backend_coverage_helpers import _fake_proc, _manifest
from spawn_test_helpers import await_gone

import kiro_crew.apps.backend as bmod
from kiro_crew import platform_compat
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

posix_only = pytest.mark.skipif(os.name != "posix", reason="the gate is POSIX's")
#: Each of these starts interpreters of its own and kills them, so they run one after another.
real_processes = pytest.mark.xdist_group(name="app_backend_launch_record_children")

#: A row an earlier start left because it could not end the orphans it names.
_ORPHANS = {"pid": 77, "start_time": "start-77", "port": 9150, "spawn_instance": "gone"}


@pytest.fixture
def launch(spawn_root: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """``launch(...)`` runs one spawn body over a stand-in child, pid 4242."""
    (spawn_root / "server.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(bmod, "_proc_start_time", lambda pid: f"start-{pid}")
    monkeypatch.setattr(bmod, "_own_spawned_tree", lambda *_a: True)
    monkeypatch.setattr(bmod, "_survived_spawn", lambda *_a: True)
    monkeypatch.setattr(bmod, "_start_health_supervisor", lambda *_a: None)

    def _launch(popen: Any = lambda *_a, **_k: _fake_proc()) -> Any:
        monkeypatch.setattr(bmod, "popen_limited", popen)
        return bmod._start_app_backend_body("app", _manifest("server.py"))

    return _launch


def _row() -> Any:
    return bmod._read_pidfile().get("app")


def test_the_row_is_there_before_the_child_is_watched(
    launch: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing listens on the port yet, so the row names the one the child was given."""
    seen: list[Any] = []

    def _survived(_proc: Any, port: int) -> bool:
        seen.append((_row(), port))
        return True

    monkeypatch.setattr(bmod, "_survived_spawn", _survived)
    ap = launch()
    ((row, port),) = seen
    assert row == {
        "pid": 4242,
        "start_time": "start-4242",
        "port": port,
        "spawn_instance": ap.spawn_instance,
    }
    assert ap.pid_start_time == "start-4242"


def test_on_windows_the_child_is_resumed_only_once_it_is_on_record(
    launch: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is created suspended there, and ``_own_spawned_tree`` is what resumes it."""
    seen: list[Any] = []
    monkeypatch.setattr(
        bmod, "_own_spawned_tree", lambda *_a: bool(seen.append(_row()["pid"])) or True
    )
    assert launch() is not None
    assert seen == [4242]


@posix_only
def test_the_gate_opens_only_once_the_child_is_on_record(
    launch: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[int] = []
    opened: list[tuple[str, bool]] = []

    def _popen(*_a: Any, start_fd: int, **_k: Any) -> Any:
        held.append(os.dup(start_fd))
        return _fake_proc()

    def _readable() -> bool:
        return bool(select.select(held, [], [], 0)[0])

    record = bmod._record_app_pid

    def _record(*args: Any) -> Any:
        opened.append(("before the row", _readable()))
        start_time = record(*args)
        opened.append(("after it", _readable()))
        return start_time

    monkeypatch.setattr(bmod, "_record_app_pid", _record)
    try:
        assert launch(_popen) is not None
        assert opened == [("before the row", False), ("after it", False)]
        assert os.read(held[0], 2) == b"\0"
        assert os.read(held[0], 1) == b"", "the gateway keeps no end of the pipe"
    finally:
        for fd in held:
            os.close(fd)


@pytest.mark.parametrize("before", [None, _ORPHANS])
def test_a_launch_that_dies_leaves_the_file_as_it_was(
    launch: Any, monkeypatch: pytest.MonkeyPatch, before: Any
) -> None:
    """The earlier row can be the only handle on an orphan that still holds the app's port,
    and only a backend that came up may replace it."""
    if before is not None:
        bmod._write_pidfile({"app": before})
    monkeypatch.setattr(bmod, "_survived_spawn", lambda *_a: False)
    monkeypatch.setattr(bmod, "_drain_exited_root_tree", lambda *_a: True)
    assert launch() is None
    assert _row() == before


def test_a_dead_launcher_whose_server_outlived_the_drain_stays_on_record(
    launch: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bmod, "_survived_spawn", lambda *_a: False)
    monkeypatch.setattr(bmod, "_drain_exited_root_tree", lambda *_a: False)
    assert launch() is None
    assert _row()["pid"] == 4242


def test_a_child_that_cannot_be_started_leaves_no_row(launch: Any) -> None:
    def _fails(*_a: Any, **_k: Any) -> Any:
        raise OSError("no such file")

    assert launch(_fails) is None
    assert _row() is None


def test_a_stop_leaves_the_row_of_a_child_still_being_watched(
    launch: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The spawn ends that child a moment later. A gateway that dies in between must still
    find it at the next start."""
    slot = bmod._starting_reservation("app")
    bmod._processes["app"] = slot
    seen: list[Any] = []

    def _survived(*_a: Any) -> bool:
        assert bmod.stop_app_backend("app") is True
        seen.append(_row()["pid"])
        return True

    monkeypatch.setattr(bmod, "_survived_spawn", _survived)
    monkeypatch.setattr(bmod, "_signal_backend_tree", lambda *_a: None)
    before = bmod._spawn_publication_owner.get()
    bmod._spawn_publication_owner.set(slot)
    try:
        assert launch() is None
    finally:
        bmod._spawn_publication_owner.set(before)
    assert seen == [4242]
    assert _row() is None


class _GatewayDied(BaseException):
    """The gateway goes away at this point of a launch: no line of it runs after."""


@posix_only
@real_processes
def test_the_next_start_ends_a_backend_whose_gateway_died_while_it_came_up(
    launch: Any, spawn_root: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real child that listens on nothing yet, of a gateway that died a moment after it
    launched it."""
    children: list[subprocess.Popen[bytes]] = []
    from kiro_crew.sandbox import popen_limited

    def _popen(_argv: Any, **kwargs: Any) -> Any:
        child = popen_limited([sys.executable, "-c", "import time; time.sleep(600)"], **kwargs)
        children.append(child)
        return child

    def _dies(*_a: Any) -> bool:
        raise _GatewayDied

    monkeypatch.setattr(bmod, "_proc_start_time", platform_compat.process_start_time)
    monkeypatch.setattr(bmod, "_survived_spawn", _dies)
    try:
        with pytest.raises(_GatewayDied):
            launch(_popen)
        assert children[0].poll() is None
        bmod._processes.clear()
        assert bmod._reap_stale_app_backends() == 1
        assert children[0].wait(FALLBACK_TIMEOUT_SECS) == -signal.SIGTERM
        assert bmod._read_pidfile() == {}
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(FALLBACK_TIMEOUT_SECS)


_GATEWAY = textwrap.dedent("""
    import subprocess, sys, time
    from kiro_crew.apps.backend_runtime.launch import _LaunchGate
    from kiro_crew.sandbox import popen_limited

    gate = _LaunchGate()
    child = popen_limited(
        ["/bin/sh", "-c", "echo ran > " + sys.argv[1] + "; exec sleep 600"],
        start_fd=gate.child_fd, start_new_session=True, stdin=subprocess.DEVNULL,
    )
    if sys.argv[2] == "released":
        gate.release()
    print(child.pid, flush=True)
    time.sleep(600)
    """)


@posix_only
@real_processes
@pytest.mark.parametrize("released", ["released", "held"])
def test_a_gateway_that_dies_before_the_row_leaves_no_backend(
    tmp_path: Path, released: str
) -> None:
    """Real processes: the app's command never runs without a row, and is not left waiting."""
    ran = tmp_path / "ran"
    gateway = subprocess.Popen(
        [sys.executable, "-c", _GATEWAY, str(ran), released],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        **UTF8_TEXT,
    )
    pid = 0
    try:
        assert gateway.stdout is not None
        pid = int(gateway.stdout.readline())
        if released == "released":
            wait_until(ran.exists)
        gateway.kill()
        gateway.wait(FALLBACK_TIMEOUT_SECS)
        if released == "released":
            assert platform_compat.pid_exists(pid), "a backend on record outlives its gateway"
        else:
            assert await_gone(pid, default_timeout()), "the held child outlived its gateway"
            assert not ran.exists()
    finally:
        if gateway.poll() is None:
            gateway.kill()
        gateway.wait(FALLBACK_TIMEOUT_SECS)
        gateway.stdout.close()
        if pid and platform_compat.pid_exists(pid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)
