"""App backends end with the gateway on Windows, also when it is killed.

Windows ends no child with its parent. A stop ends the trees it has time for; a killed
gateway, or one that exits with stops still queued, ended none, and every backend went on
serving its port. ``windows_lifetime_job`` puts each spawned backend in a Job the kernel
ends when the gateway's process does. The last test kills a real parent on Windows.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat as pc
from kiro_crew import windows_lifetime_job
from kiro_crew.apps.backend_runtime import ports
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until


def test_a_spawned_backend_is_tied_before_anything_else_is_done_with_it(monkeypatch) -> None:
    events: list[str] = []

    class _Child:
        pid = UNALLOCATABLE_PID

        def poll(self) -> int:
            return 0

    child = _Child()

    def tie(proc: Any) -> bool:
        assert proc is child
        events.append("tied")
        return True

    monkeypatch.setattr(windows_lifetime_job, "end_with_this_process", tie)
    monkeypatch.setattr(pc, "get_process_start_id", lambda _pid: events.append("identified"))

    assert ports._attributed_spawn("app", lambda: events.append("spawned") or child) is child
    assert events[:3] == ["spawned", "tied", "identified"]


def test_nothing_is_tied_off_windows(monkeypatch) -> None:
    monkeypatch.setattr(windows_lifetime_job, "IS_WINDOWS", False)
    monkeypatch.setattr(windows_lifetime_job, "_new_job", pytest.fail)
    child = SimpleNamespace(pid=UNALLOCATABLE_PID, _handle=7)
    assert windows_lifetime_job.end_with_this_process(child) is False


def test_a_child_is_named_by_its_own_handle_only(monkeypatch) -> None:
    """A pid alone could be another process's by now, and the Job would end that one."""
    monkeypatch.setattr(windows_lifetime_job, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_lifetime_job, "_new_job", pytest.fail)
    assert windows_lifetime_job.end_with_this_process(SimpleNamespace(pid=os.getpid())) is False


def test_a_refusal_is_logged_and_never_raised(monkeypatch, caplog) -> None:
    def refuse(_kernel32: Any) -> int:
        raise OSError(5, "no lifetime Job")

    monkeypatch.setattr(windows_lifetime_job, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_lifetime_job, "_job", None)
    monkeypatch.setattr(windows_lifetime_job, "_new_job", refuse)
    child = SimpleNamespace(pid=UNALLOCATABLE_PID, _handle=7)
    assert windows_lifetime_job.end_with_this_process(child) is False
    assert "may outlive it" in caplog.text


class _Kernel32:
    """The Job calls of kernel32, on any host. *refuses* names the one that answers no."""

    def __init__(self, refuses: str = "") -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        for name in ("CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject"):
            setattr(self, name, self._call(name, 0 if name == refuses else 77))

    def _call(self, name: str, answer: int) -> Any:
        def call(*args: Any) -> int:
            self.calls.append((name, args))
            return answer

        return call

    def asked(self, name: str) -> list[tuple[Any, ...]]:
        return [args for called, args in self.calls if called == name]


@pytest.fixture
def on_windows(monkeypatch) -> Any:
    """Run the module as on Windows, with the kernel32 it is given."""

    def use(kernel32: _Kernel32) -> _Kernel32:
        monkeypatch.setattr(windows_lifetime_job, "IS_WINDOWS", True)
        monkeypatch.setattr(windows_lifetime_job, "_job", None)
        monkeypatch.setattr(windows_lifetime_job, "_windows_last_error", lambda: 5)
        monkeypatch.setattr(
            windows_lifetime_job.ctypes, "WinDLL", lambda *_a, **_k: kernel32, raising=False
        )
        return kernel32

    return use


def _child(handle: int) -> SimpleNamespace:
    return SimpleNamespace(pid=UNALLOCATABLE_PID, _handle=handle)


def test_every_tree_joins_one_job_that_ends_them_when_it_closes(on_windows) -> None:
    kernel32 = on_windows(_Kernel32())
    assert windows_lifetime_job.end_with_this_process(_child(7)) is True
    assert windows_lifetime_job.end_with_this_process(_child(8)) is True
    assert kernel32.asked("CreateJobObjectW") == [(None, None)], "one Job, no child inherits it"
    ((job, _kind, info, _size),) = kernel32.asked("SetInformationJobObject")
    flags = info._obj.BasicLimitInformation.LimitFlags
    assert job == 77 and flags == 0x2000 | 0x0800, "kill on close, and a member may leave"
    assert kernel32.asked("AssignProcessToJobObject") == [(77, 7), (77, 8)]


@pytest.mark.parametrize(
    ("refuses", "closed"),
    [("CreateJobObjectW", []), ("SetInformationJobObject", [77]), ("AssignProcessToJobObject", [])],
)
def test_a_call_that_windows_refuses_leaves_the_child_untied(
    on_windows, monkeypatch, caplog, refuses, closed
) -> None:
    """A Job that would not end its members is closed, and is not kept for the next tree."""
    on_windows(_Kernel32(refuses))
    handles: list[int] = []
    monkeypatch.setattr(windows_lifetime_job, "_close_process_handle", handles.append)
    assert windows_lifetime_job.end_with_this_process(_child(7)) is False
    assert "may outlive it" in caplog.text and handles == closed
    kept = windows_lifetime_job._job
    assert kept == (77 if refuses == "AssignProcessToJobObject" else None)


# Stands in for the gateway: it starts one backend as the gateway does, with no cleanup slot
# left, and then waits to be killed. A backend whose pin is refused has no Job of its own.
_GATEWAY = textwrap.dedent("""
    import subprocess, sys
    from kiro_crew import platform_compat as pc, platform_compat_wintree
    from kiro_crew.apps.backend_runtime import ports, termination
    platform_compat_wintree._WINDOWS_CLEANUP_ROOT_LIMIT = 0
    if sys.argv[2] == "no-pin":
        pc.pin_windows_process_tree = lambda *_a: False
    python = getattr(sys, "_base_executable", sys.executable)
    proc = ports._attributed_spawn("app", lambda: subprocess.Popen(
        [python, "-I", "-S", "-B", sys.argv[1] + "/backend.py", sys.argv[1]],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=pc.CREATE_NEW_PROCESS_GROUP | pc._SUBPROCESS_NO_WINDOW | pc.CREATE_SUSPENDED,
    ))
    assert termination._own_spawned_tree("app", proc, termination._proc_start_time(proc.pid))
    assert pc.windows_tree_keeps_job(proc.pid) is (sys.argv[2] == "pin")
    sys.stdin.read()
    """)
# A worker, a worker whose own parent exits, and a program that is meant to outlive it. The
# last has a console of its own: the host of the backend's is a member of the Job, and takes
# the programs attached to it along.
_BACKEND = textwrap.dedent("""
    import json, os, subprocess, sys, time
    home, sleep = sys.argv[1], [sys.executable, "-I", "-S", "-c", "import time; time.sleep(120)"]
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    worker = subprocess.Popen(sleep, **quiet)
    code = "import subprocess, sys; print(subprocess.Popen(sys.argv[1:], stdin=-3, stdout=-3, stderr=-3).pid)"
    orphan = subprocess.run([sys.executable, "-I", "-S", "-c", code, *sleep],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True)
    leaves = subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW
    apart = subprocess.Popen(sleep, creationflags=leaves, **quiet)
    pids = {"backend": os.getpid(), "worker": worker.pid, "orphan": int(orphan.stdout), "apart": apart.pid}
    with open(home + "/pids.part", "w", encoding="utf-8") as fh:
        json.dump(pids, fh)
    os.replace(home + "/pids.part", home + "/pids.json")
    time.sleep(120)
    """)


def _runs(pid: int, start: str | None) -> bool:
    """Whether the process that had *pid* at *start* still runs.

    Its start time alone does not say so: it stays readable while anybody holds a handle.
    """
    return pc.process_start_time(pid) == start and pc.pid_liveness(pid) != pc.PID_DEAD


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job objects")
@pytest.mark.xdist_group(name="windows_lifetime_job_children")
@pytest.mark.parametrize("own_job", ["pin", "no-pin"])
def test_a_killed_gateway_takes_every_backend_process_with_it(tmp_path: Path, own_job: str) -> None:
    (tmp_path / "backend.py").write_text(_BACKEND, encoding="utf-8")
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path)}
    gateway = subprocess.Popen(
        [getattr(sys, "_base_executable", sys.executable), "-c", _GATEWAY, str(tmp_path), own_job],
        stdin=subprocess.PIPE,
        env={**env, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
        cwd=tmp_path,
        creationflags=pc._SUBPROCESS_NO_WINDOW,
    )
    started: dict[str, tuple[int, str | None]] = {}
    try:

        def pids() -> dict[str, int]:
            assert gateway.poll() is None, "the stand-in gateway ended before it was killed"
            return json.loads((tmp_path / "pids.json").read_text(encoding="utf-8"))

        found = wait_until(pids, ignoring=(FileNotFoundError, PermissionError))
        started = {name: (pid, pc.process_start_time(pid)) for name, pid in found.items()}
        assert all(start is not None for _pid, start in started.values()), started

        gateway.kill()
        gateway.wait(timeout=FALLBACK_TIMEOUT_SECS)

        tied = [started[name] for name in ("backend", "worker", "orphan")]
        wait_until(lambda: not any(_runs(*process) for process in tied))
        assert _runs(*started["apart"]), "a program that left the Job was ended"
    finally:
        gateway.kill()
        gateway.wait(timeout=FALLBACK_TIMEOUT_SECS)
        if gateway.stdin is not None:
            gateway.stdin.close()
        for pid, start in started.values():
            if start is not None and _runs(pid, start):
                pc.kill_pid_pinned(pid, start, pc.SIGKILL)
        # Each works in the test's folder, and Windows removes no folder a process works in.
        wait_until(lambda: not any(_runs(*process) for process in started.values()))
