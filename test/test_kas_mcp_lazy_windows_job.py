"""The lazy launcher on Windows: one process, start turns, and a job per server run.

A ``taskkill`` of the server's pid leaves a grandchild whose own parent has gone, and a
launcher that is terminated runs no cleanup at all. The job object ends both. The calls
are checked against fakes on any platform; the last tests run the real ones on Windows.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew import (
    kas_env_shim,
    kas_mcp_lazy,
    kas_mcp_lazy_windows_job,
    platform_compat,
    platform_compat_native,
)
from kiro_crew.acp import kas_mcp_lazy_launch as launch
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="Windows job objects")
#: Real children: one worker for every launcher case that starts them.
_REAL_CHILDREN = pytest.mark.xdist_group("kas_mcp_lazy")


# -- the copy of the package's job struct --------------------------------------
def test_the_job_limits_are_the_shims_and_the_struct_is_the_packages() -> None:
    ours = kas_mcp_lazy_windows_job._job_limits()
    theirs = platform_compat_native._JobObjectExtendedLimitInformation
    assert ctypes.sizeof(ours) == ctypes.sizeof(theirs)
    for name, *_ in theirs._fields_:
        assert getattr(type(ours), name).offset == getattr(theirs, name).offset, name
        assert getattr(type(ours), name).size == getattr(theirs, name).size, name
    basic = platform_compat_native._JobObjectBasicLimitInformation
    assert type(ours.BasicLimitInformation)._fields_ == basic._fields_
    assert ours.BasicLimitInformation.LimitFlags == kas_env_shim._CHILD_JOB_LIMITS
    assert kas_mcp_lazy_windows_job._JOB_EXTENDED_LIMITS == kas_env_shim._JOB_EXTENDED_LIMITS


def test_the_launcher_loads_the_job_from_the_file_beside_it(monkeypatch) -> None:
    loaded: list[str] = []
    real = kas_mcp_lazy.importlib.util.spec_from_file_location

    def spec(name: str, path: str) -> Any:
        found = real(name, path)
        assert found is not None and found.loader is not None
        run = found.loader.exec_module

        def exec_module(module: Any) -> None:
            run(module)
            module._WindowsJob.make = classmethod(lambda _cls: loaded.append(path) or "job")

        monkeypatch.setattr(found.loader, "exec_module", exec_module, raising=False)
        return found

    monkeypatch.setattr(kas_mcp_lazy.importlib.util, "spec_from_file_location", spec)
    assert kas_mcp_lazy._new_job() == "job"
    assert [Path(p) for p in loaded] == [Path(kas_mcp_lazy_windows_job.__file__)]


def test_a_missing_job_file_leaves_the_server_without_a_job(monkeypatch) -> None:
    monkeypatch.setattr(kas_mcp_lazy, "_JOB_FILE", "not_there.py")
    assert kas_mcp_lazy._new_job() is None


# -- the order of the calls ----------------------------------------------------
class _Kernel:
    def __init__(self, calls: list[Any], **answers: int) -> None:
        self.calls, self.answers = calls, {"CreateJobObjectW": 77, **answers}

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any) -> int:
            self.calls.append((name, *(a for a in args if isinstance(a, int))))
            return self.answers.get(name, 0 if name == "NtResumeProcess" else 1)

        return call


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch):
    """Make :class:`_Backend` start its server as on Windows, against recorded calls."""

    def make(**answers: int) -> tuple[list[Any], list[dict[str, Any]]]:
        calls: list[Any] = []
        starts: list[dict[str, Any]] = []
        kernel = _Kernel(calls, **answers)

        def popen(argv: list[str], **kwargs: Any) -> Any:
            calls.append("start")
            starts.append({"argv": argv, **kwargs})
            return SimpleNamespace(
                pid=UNALLOCATABLE_PID,
                _handle=5,
                stdin=None,
                wait=lambda _t=None: 0,
                kill=lambda: calls.append("kill"),
            )

        job = kas_mcp_lazy_windows_job
        patched.setattr(job, "_windows_apis", lambda: (kernel, kernel))
        patched.setattr(kas_mcp_lazy, "_new_job", job._WindowsJob.make)
        patched.setattr(kas_mcp_lazy, "windows_child_resolution", lambda c, _e: (c, "given"))
        patched.setattr(
            kas_mcp_lazy,
            "subprocess",
            SimpleNamespace(
                Popen=popen,
                PIPE=-1,
                DEVNULL=-3,
                CREATE_NEW_PROCESS_GROUP=0x200,
                TimeoutExpired=subprocess.TimeoutExpired,
                run=lambda argv, **_k: calls.append(argv),
            ),
        )
        patched.setattr(kas_mcp_lazy.os, "name", "nt")
        return calls, starts

    with monkeypatch.context() as patched:
        yield make


def test_rf_row_27_the_server_is_put_in_its_job_before_it_runs(windows) -> None:
    calls, starts = windows()
    backend = kas_mcp_lazy._Backend(["srv.exe"], taskkill="tk")
    assert starts[0]["creationflags"] == 0x200 | 0x4
    assert calls == [
        ("CreateJobObjectW",),
        ("SetInformationJobObject", 77, 9, ctypes.sizeof(kas_mcp_lazy_windows_job._job_limits())),
        "start",
        ("AssignProcessToJobObject", 77, 5),
        ("NtResumeProcess", 5),
    ]
    del calls[:]
    backend.stop()
    assert calls == [("TerminateJobObject", 77, 1), ("CloseHandle", 77)]
    backend.end_job()
    assert len(calls) == 2, "the handle is closed once"


def test_rf_row_27_a_stop_that_waits_ends_the_job_not_one_pid(windows) -> None:
    calls, _starts = windows()
    backend = kas_mcp_lazy._Backend(["srv.exe"], taskkill="tk")
    backend.proc.pid = UNALLOCATABLE_PID
    waits = iter([True, False])

    def wait(_timeout: float | None = None) -> int:
        if next(waits, False):
            raise subprocess.TimeoutExpired("srv", 0)
        return 0

    backend.proc.wait = wait
    del calls[:]
    backend.stop()
    assert calls == [("TerminateJobObject", 77, 1), ("CloseHandle", 77)]


@pytest.mark.parametrize("answers", [{"CreateJobObjectW": 0}, {"SetInformationJobObject": 0}])
def test_with_no_job_the_server_still_starts_and_taskkill_ends_it(windows, answers) -> None:
    calls, starts = windows(**answers)
    backend = kas_mcp_lazy._Backend(["srv.exe"], taskkill="tk")
    assert backend.job is None
    assert starts[0]["creationflags"] == 0x200, "never left suspended"
    backend.proc.pid = UNALLOCATABLE_PID
    backend._signal_group(kill=True)
    assert calls[-1] == ["tk", "/T", "/F", "/PID", str(UNALLOCATABLE_PID)]


def test_a_server_the_job_refuses_runs_outside_it(windows) -> None:
    calls, _starts = windows(AssignProcessToJobObject=0)
    backend = kas_mcp_lazy._Backend(["srv.exe"])
    assert ("NtResumeProcess", 5) in calls
    assert backend.job is None


def test_a_server_that_cannot_be_resumed_is_ended_and_gives_back_its_turn(
    windows, tmp_path: Path
) -> None:
    calls, _starts = windows(NtResumeProcess=-1)
    turn = os.open(tmp_path / "turn", os.O_RDWR | os.O_CREAT)
    with pytest.raises(OSError, match="could not be resumed"):
        kas_mcp_lazy._Backend(["srv.exe"], slot=turn)
    assert "kill" in calls and calls[-1] == ("CloseHandle", 77)
    with pytest.raises(OSError):
        os.fstat(turn)


# -- the signatures the real calls go through ----------------------------------
class _ForeignCall:
    """One DLL export, converting as ctypes does: an undeclared type is a C ``int``."""

    argtypes: list[Any] | None = None
    restype: Any = ctypes.c_int

    def __init__(self, name: str, answer: int, calls: list[Any]) -> None:
        self.name, self.answer, self.calls = name, answer, calls

    def __call__(self, *args: Any) -> int:
        kinds = self.argtypes or [ctypes.c_int] * len(args)
        assert len(kinds) == len(args), self.name
        plain = [k(a).value for k, a in zip(kinds, args) if isinstance(a, int)]
        self.calls.append((self.name, *plain))
        return self.restype(self.answer).value


def _foreign_dlls(monkeypatch: pytest.MonkeyPatch, **answers: int) -> list[Any]:
    calls: list[Any] = []

    class _Dll:
        def __init__(self, library: str, **_kwargs: Any) -> None:
            self.library = library

        def __getattr__(self, name: str) -> Any:
            found = _ForeignCall(f"{self.library}.{name}", answers.get(name, 1), calls)
            setattr(self, name, found)
            return found

    monkeypatch.setattr(ctypes, "WinDLL", _Dll, raising=False)
    return calls


def test_a_handle_wider_than_an_int_reaches_every_call_whole(monkeypatch) -> None:
    job_handle, process = (1 << 40) + 8, (1 << 41) + 4
    calls = _foreign_dlls(monkeypatch, CreateJobObjectW=job_handle, NtResumeProcess=0)
    job = kas_mcp_lazy_windows_job._WindowsJob.make()
    assert job is not None and job.hold(process)
    job.end()
    size = ctypes.sizeof(kas_mcp_lazy_windows_job._job_limits())
    assert calls == [
        ("kernel32.CreateJobObjectW",),
        ("kernel32.SetInformationJobObject", job_handle, 9, size),
        ("kernel32.AssignProcessToJobObject", job_handle, process),
        ("ntdll.NtResumeProcess", process),
        ("kernel32.TerminateJobObject", job_handle, 1),
        ("kernel32.CloseHandle", job_handle),
    ]


def test_a_host_whose_libraries_do_not_load_makes_no_job(monkeypatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("not found")

    monkeypatch.setattr(ctypes, "WinDLL", refuse, raising=False)
    assert kas_mcp_lazy_windows_job._WindowsJob.make() is None


# -- start turns without fcntl -------------------------------------------------
class _Msvcrt:
    """``msvcrt.locking`` over a table: one holder per file, as Windows keeps it."""

    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self) -> None:
        self.held: dict[int, int] = {}

    def locking(self, fd: int, mode: int, _nbytes: int) -> None:
        inode = os.fstat(fd).st_ino
        if mode == self.LK_UNLCK:
            if self.held.get(inode) != fd:
                raise PermissionError(13, "not locked")
            del self.held[inode]
        elif inode in self.held:
            raise PermissionError(13, "locked")
        else:
            self.held[inode] = fd


@pytest.mark.skipif(os.name == "nt", reason="the real msvcrt is used there")
def test_rf_row_27_windows_starts_are_taken_in_turns(monkeypatch, tmp_path: Path) -> None:
    signalled: list[Any] = []
    monkeypatch.setattr(kas_mcp_lazy, "fcntl", None)
    monkeypatch.setattr(kas_mcp_lazy, "msvcrt", _Msvcrt())
    monkeypatch.setattr(kas_mcp_lazy.os, "kill", lambda *a: signalled.append(a))
    monkeypatch.setattr(
        kas_mcp_lazy,
        "_SLOT_WAIT_SECS",
        -1.0,  # flake-ok: a deadline already past, so no turn is waited for
    )
    turns = tmp_path / "starts"
    turns.mkdir()
    left_behind = turns / f"{UNALLOCATABLE_PID}.0"  # never this worker's own parent
    left_behind.write_text("")
    slots = kas_mcp_lazy._StartSlots(str(tmp_path), 2)
    first, second = slots.acquire(), slots.acquire()
    assert first is not None and second is not None
    assert slots.acquire() is None
    kas_mcp_lazy._release(first)
    third = slots.acquire()
    assert third is not None
    kas_mcp_lazy._release(second)
    kas_mcp_lazy._release(third)
    assert not left_behind.exists()
    assert signalled == [], "os.kill(pid, 0) ends the process it names on Windows"


def test_a_command_that_is_not_found_gives_its_start_turn_back(windows) -> None:
    _calls, starts = windows()
    released: list[int | None] = []
    # Undone here: ``windows`` patched the lookup first and is undone before ``monkeypatch``.
    with pytest.MonkeyPatch.context() as inner:
        inner.setattr(kas_mcp_lazy, "windows_child_resolution", lambda _c, _e: (None, "absent"))
        inner.setattr(kas_mcp_lazy, "_release", released.append)
        with pytest.raises(FileNotFoundError):
            kas_mcp_lazy._Backend(["gone"], slot=7)
    assert released == [7]
    assert starts == []


# -- one process per launcher --------------------------------------------------
@pytest.mark.parametrize(
    ("hops", "there", "base"), [(1, True, True), (0, True, False), (1, False, False)]
)
def test_rf_row_27_the_launcher_runs_on_the_base_interpreter(
    monkeypatch, tmp_path: Path, hops: int, there: bool, base: bool
) -> None:
    interpreter = tmp_path / "python.exe"
    if there:
        interpreter.write_text("")
    monkeypatch.setattr(platform_compat, "python_launcher_hops", lambda: hops)
    monkeypatch.setattr(launch.sys, "_base_executable", str(interpreter), raising=False)
    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    entry = launch.wrapped({"command": "srv", "args": []}, "session")
    assert entry["command"] == (str(interpreter) if base else sys.executable)
    assert entry["args"][:3] == ["-I", "-S", launch.launcher_path()]


# -- the real calls ------------------------------------------------------------
_PARENT_THAT_LEAVES = (
    "import pathlib, subprocess, sys\n"
    "mid = 'import subprocess, sys, pathlib; p = subprocess.Popen([sys.executable, \"-c\", '\n"
    "mid += '\"import time; time.sleep(600)\"]); pathlib.Path(sys.argv[1]).write_text(str(p.pid))'\n"
    "subprocess.run([sys.executable, '-c', mid, sys.argv[1]], check=True)\n"
    "print('up', flush=True)\n"
    "sys.stdin.read()\n"
)


class _Tree:
    """The processes of one case: what is still up when the case ends is ended by hand,
    so a job that never held them leaves nothing behind."""

    def __init__(self, note: Path) -> None:
        self.note = note
        self.parents: list[subprocess.Popen[bytes]] = []

    def noted(self) -> bool:
        return self.note.exists() and bool(self.note.read_text().strip())

    def grandchild(self) -> int:
        wait_until(self.noted, describe=lambda: self.note)
        return int(self.note.read_text())

    def grandchild_ends(self) -> None:
        pid = self.grandchild()
        wait_until(lambda: not platform_compat.pid_exists(pid), describe=lambda: pid)
        self.note.unlink()  # its pid is free for another process: not ours to end

    def end(self) -> None:
        try:
            for proc in self.parents:
                # A parent still up may not have started its grandchild yet.
                wait_until(lambda: self.noted() or proc.poll() is not None)
            if self.noted():
                with contextlib.suppress(OSError):
                    os.kill(int(self.note.read_text()), signal.SIGTERM)
        finally:
            for proc in self.parents:
                proc.kill()
                proc.wait(FALLBACK_TIMEOUT_SECS)
                for pipe in (proc.stdin, proc.stdout):
                    if pipe is not None:
                        pipe.close()


@pytest.fixture
def tree(tmp_path: Path):
    made = _Tree(tmp_path / "pid")
    yield made
    made.end()


@_WINDOWS_ONLY
@_REAL_CHILDREN
def test_rf_row_27_a_grandchild_whose_parent_left_ends_with_a_stop(tree: _Tree) -> None:
    python = getattr(sys, "_base_executable", sys.executable)
    backend = kas_mcp_lazy._Backend([python, "-c", _PARENT_THAT_LEAVES, str(tree.note)])
    tree.parents.append(backend.proc)
    assert backend.job is not None
    assert platform_compat.pid_exists(tree.grandchild())
    backend.stop()
    tree.grandchild_ends()


@_WINDOWS_ONLY
@_REAL_CHILDREN
def test_rf_row_27_a_terminated_launcher_leaves_nothing(tree: _Tree) -> None:
    python = getattr(sys, "_base_executable", sys.executable)
    with unblocked_signals():
        proc = subprocess.Popen(
            [python, "-I", "-S", kas_mcp_lazy.__file__, "--mode", "session", "--"]
            + [python, "-c", _PARENT_THAT_LEAVES, str(tree.note)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
    tree.parents.append(proc)
    assert proc.stdin is not None
    proc.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n')
    proc.stdin.flush()
    tree.grandchild()
    proc.kill()
    proc.wait(FALLBACK_TIMEOUT_SECS)
    tree.grandchild_ends()


@_WINDOWS_ONLY
def test_rf_row_27_real_turns_hold_across_handles(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        kas_mcp_lazy,
        "_SLOT_WAIT_SECS",
        -1.0,  # flake-ok: a deadline already past, so no turn is waited for
    )
    slots = kas_mcp_lazy._StartSlots(str(tmp_path), 1)
    held = slots.acquire()
    assert held is not None and slots.acquire() is None
    kas_mcp_lazy._release(held)
    again = slots.acquire()
    assert again is not None
    kas_mcp_lazy._release(again)
