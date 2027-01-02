"""A Windows gateway and a WSL gateway cannot hold one data home together.

The two systems cannot both run here, so the refusal each one meets is raised from the
guard file's own open. The Windows tests at the end use real share modes.
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys

import pytest

from kiro_crew import gateway_lock, gateway_system_guard, platform_compat, sandbox_probe
from kiro_crew.gateway_lock import GatewayLock, GatewayLockError, LockFileError, LockPathError
from kiro_crew.taskq import store as taskq_store
from kiro_crew.testing.wait import wait_until

GUARD = "gateway-system.lock"


def _held_open() -> PermissionError:
    """What opening a file the other system has open raises, on either system."""
    return PermissionError(errno.EACCES, "held", GUARD, 32)


@pytest.fixture
def shared_home(tmp_path, monkeypatch):
    """A home a Windows gateway could reach too, with no wait for its guard file."""
    monkeypatch.setattr(gateway_system_guard, "other_system", lambda home: "Windows")
    monkeypatch.setattr(gateway_system_guard, "_WAIT_SECS", 0.0)
    monkeypatch.setattr(gateway_system_guard, "_WAIT_STEP_SECS", 0.0)
    return tmp_path


def _refuse_opens(monkeypatch, times: int | None = None) -> list[int]:
    """Refuse the guard's first *times* opens (every one when ``None``); return the calls."""
    real, calls = gateway_system_guard._open, []

    def opening(path):
        calls.append(1)
        path.touch()  # a held file exists, and its mode allows the open
        if times is None or len(calls) <= times:
            raise _held_open()
        return real(path)

    monkeypatch.setattr(gateway_system_guard, "_open", opening)
    return calls


def test_a_home_the_other_systems_gateway_holds_is_refused(shared_home, monkeypatch):
    with monkeypatch.context() as held:
        _refuse_opens(held)
        with pytest.raises(GatewayLockError) as refused:
            GatewayLock(shared_home).acquire()
    text = str(refused.value)
    assert "gateway on Windows seems to be using the data home" in text
    assert "Stop the gateway on Windows first" in text
    assert "KIROCREW_HOME" in text
    assert "permissions" in text  # WSL cannot tell a held file from a denied one
    assert isinstance(refused.value, LockFileError)  # no proof that a gateway has it
    assert refused.value.live_holder is False  # a supervisor tries again
    # The refused start kept nothing: once the other side stops, this one starts.
    assert not gateway_lock.held_by_this_process(shared_home)
    GatewayLock(shared_home).acquire().release()


def test_refused_windows_start_preserves_the_other_gateways_pid_file(shared_home, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "pid_liveness", lambda pid: platform_compat.PID_DEAD)
    _refuse_opens(monkeypatch)
    path = shared_home / gateway_lock.LOCK_FILENAME
    path.write_bytes(b"1234\n")
    inode = path.stat().st_ino

    with pytest.raises(LockFileError, match="seems to be using the data home"):
        GatewayLock(shared_home).acquire()
    assert path.read_bytes() == b"1234\n"
    assert path.stat().st_ino == inode


def test_gateway_lock_refusal_closes_the_new_guard(shared_home, monkeypatch):
    opened: list[int] = []
    real = gateway_system_guard._open

    def opening(path):
        opened.append(real(path))
        return opened[-1]

    with GatewayLock(shared_home):
        monkeypatch.setattr(gateway_system_guard, "_open", opening)
        with pytest.raises(GatewayLockError):
            GatewayLock(shared_home).acquire()
        assert len(opened) == 1
        with pytest.raises(OSError) as closed:
            os.fstat(opened[0])
        assert closed.value.errno == errno.EBADF


def test_a_short_hold_by_another_program_is_waited_out(shared_home, monkeypatch):
    monkeypatch.setattr(gateway_system_guard, "_WAIT_SECS", 60.0)  # flake-ok: a ceiling only
    calls = _refuse_opens(monkeypatch, times=2)
    GatewayLock(shared_home).acquire().release()
    assert len(calls) == 3


def test_the_guard_is_open_until_the_lock_is_released(shared_home):
    lock = GatewayLock(shared_home).acquire()
    fd = lock._system_fd
    assert fd is not None
    os.fstat(fd)
    lock.release()
    with pytest.raises(OSError):
        os.fstat(fd)
    GatewayLock(shared_home).acquire().release()  # a restart


def test_a_guard_that_cannot_be_opened_names_the_cause(shared_home, monkeypatch):
    def full(path):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(gateway_system_guard, "_open", full)
    with pytest.raises(LockFileError, match="No space left on device"):
        GatewayLock(shared_home).acquire()
    assert not gateway_lock.held_by_this_process(shared_home)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows names a held file itself")
def test_a_guard_its_permissions_deny_is_not_taken_for_the_other_system(shared_home, monkeypatch):
    monkeypatch.setattr(gateway_system_guard.os, "access", lambda path, mode: False)
    _refuse_opens(monkeypatch)
    with pytest.raises(LockFileError, match="held"):
        GatewayLock(shared_home).acquire()


def test_a_directory_at_the_guards_name_is_refused(shared_home):
    (shared_home / GUARD).mkdir()
    with pytest.raises(LockPathError, match=GUARD):
        GatewayLock(shared_home).acquire()


@pytest.mark.parametrize(
    ("platform", "wsl", "network", "expected"),
    [
        pytest.param("win32", False, False, "WSL", id="windows"),
        pytest.param("linux", True, True, "Windows", id="wsl-on-a-windows-drive"),
        pytest.param("linux", True, None, "Windows", id="wsl-on-an-unknown-disk"),
        pytest.param("linux", True, False, None, id="wsl-on-its-own-disk"),
        pytest.param("linux", False, True, None, id="linux-on-a-network-disk"),
        pytest.param("darwin", False, False, None, id="macos"),
    ],
)
def test_which_homes_need_the_guard(tmp_path, monkeypatch, platform, wsl, network, expected):
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: wsl)
    monkeypatch.setattr(taskq_store, "detect_network_filesystem", lambda path: network)
    monkeypatch.setattr(gateway_system_guard.sys, "platform", platform)
    assert gateway_system_guard.other_system(tmp_path) == expected


def test_a_home_that_needs_no_guard_gets_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_system_guard, "other_system", lambda home: None)
    with GatewayLock(tmp_path):
        assert not (tmp_path / GUARD).exists()


@pytest.fixture
def doctor_home(shared_home, monkeypatch):
    """*shared_home* with a task store, as the doctor check finds it."""
    import kiro_crew.config.paths as paths

    (shared_home / "tasks").mkdir()
    (shared_home / "tasks" / "tasks.db").write_bytes(b"")
    monkeypatch.setattr(paths, "data_home", lambda: shared_home)
    return shared_home


def test_doctor_leaves_a_store_the_other_system_uses_alone(doctor_home, monkeypatch, capsys):
    from kiro_crew import cli_doctor
    from kiro_crew.taskq import TaskStore

    monkeypatch.setattr(TaskStore, "open", lambda self: pytest.fail("the store was opened"))
    _refuse_opens(monkeypatch)
    issues: list[str] = []
    cli_doctor._doctor_task_store(issues)
    assert "not checked (a Kiro Crew gateway on Windows" in capsys.readouterr().out
    assert len(issues) == 1  # no gateway can start here either


def test_doctor_holds_the_guard_while_it_reads_the_store(doctor_home, monkeypatch):
    from kiro_crew import cli_doctor
    from kiro_crew.taskq import TaskStore, TaskStoreUnavailable

    opened: list[int] = []
    real = gateway_system_guard._open

    def opening(path):
        opened.append(real(path))
        return opened[-1]

    def reading(self):
        os.fstat(opened[0])  # raises once the guard is closed
        raise TaskStoreUnavailable("read")

    monkeypatch.setattr(gateway_system_guard, "_open", opening)
    monkeypatch.setattr(TaskStore, "open", reading)
    issues: list[str] = []
    cli_doctor._doctor_task_store(issues)
    assert len(issues) == 1 and "cannot be opened" in issues[0]
    with pytest.raises(OSError):
        os.fstat(opened[0])


def test_a_seed_wipe_keeps_the_guard_file(shared_home):
    from kiro_crew import seed

    fixture = shared_home / "fixture"
    fixture.mkdir()
    (fixture / "config.json").write_text("{}", encoding="utf-8")
    home = shared_home / "home"
    home.mkdir()
    (home / "old.json").write_text("{}", encoding="utf-8")
    (home / GUARD).touch()
    before = (home / GUARD).stat().st_ino
    seed._seed_holding_gateway_lock(fixture, home, replace=True)
    assert sorted(p.name for p in home.iterdir()) == ["config.json", GUARD]
    assert (home / GUARD).stat().st_ino == before


def test_a_home_inside_a_home_the_other_system_holds_stops_the_wipe(shared_home, monkeypatch):
    from kiro_crew import seed

    inner = shared_home / "pods" / "one"
    inner.mkdir(parents=True)
    (inner / GUARD).touch()
    assert seed._held_home_inside(shared_home) is None
    _refuse_opens(monkeypatch)
    refused = seed._held_home_inside(shared_home)
    assert refused is not None and str(inner) in refused and "Windows" in refused


_HOLD_OPEN = """
import os, sys
os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
open(sys.argv[2], "w").close()
sys.stdin.read()
"""


@pytest.fixture
def file_open_in_another_process(tmp_path):
    """The guard file open for writing with normal sharing, as an open from WSL reaches Windows."""
    opened = tmp_path / "opened"
    child = subprocess.Popen(
        [sys.executable, "-c", _HOLD_OPEN, str(tmp_path / GUARD), str(opened)],
        stdin=subprocess.PIPE,
        cwd=tmp_path,
    )
    try:
        wait_until(opened.exists, describe=lambda: f"child exit {child.poll()}")
        yield child
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=30)
        child.stdin.close()


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows share modes")
def test_windows_start_is_refused_while_the_file_is_open_and_works_after_a_kill(
    tmp_path, monkeypatch, file_open_in_another_process
):
    with monkeypatch.context() as short:
        short.setattr("kiro_crew.gateway_system_guard._WAIT_SECS", 0.0)
        with pytest.raises(GatewayLockError, match="gateway on WSL"):
            GatewayLock(tmp_path).acquire()
    file_open_in_another_process.kill()
    file_open_in_another_process.wait(timeout=30)
    with GatewayLock(tmp_path):
        with pytest.raises(PermissionError):
            os.open(tmp_path / GUARD, os.O_RDWR)
        # Doctor on this system can hold it too, and a backup can read it.
        second = gateway_system_guard.take(tmp_path)
        assert second is not None
        os.close(second)
        os.close(os.open(tmp_path / GUARD, os.O_RDONLY))
