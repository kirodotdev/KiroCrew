"""A child started inside a tree Job is ended whole by a tree kill, on Windows.

``taskkill /T`` and the drain after it follow parent links, so a process whose own
parent below the root exited first is out of their reach. ``start_in_tree_job``
puts a ``CREATE_SUSPENDED`` child in a Job before it runs, and ``kill_process_tree``
and ``kill_process_tree_pinned`` end that Job too. The spawn sites that stop their
child with a tree kill (a script cron's run, the frontend's ``npm`` build and
install) start it that way, and a cancel of a script cron whose script has exited
still ends its tree. The fakes run on every OS; the last test drives a real build
tree on Windows, under a Python root and under a Node one.
"""

from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from node_vm_child import require_node
from platform_compat_helpers import _fake_windows_bins

from kiro_crew import cron_script, frontend
from kiro_crew import platform_compat as pc
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_PID = 4242
_JOB = 11
_PIN = 12
#: Stand-ins for the Windows creation flags, which are 0 on POSIX.
_GROUP = 0x200
_SUSPENDED = 0x4


def _on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pc, "IS_POSIX", False)
    monkeypatch.setattr(pc, "IS_WINDOWS", True)


def _record_job_ends(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """Record each Job end."""
    monkeypatch.setitem(pc._TREE_JOBS, _PID, (_JOB, _PIN))
    monkeypatch.setattr(
        pc, "_terminate_windows_tree_job", lambda job: events.append(f"end job {job}")
    )


_ROOT_HANDLE = 13


@pytest.mark.parametrize("root", [_ROOT_HANDLE, None], ids=["root-held", "root-not-opened"])
@pytest.mark.parametrize(
    ("taskkill", "drain_fails", "raised"),
    [
        (0, False, None),
        (128, False, ProcessLookupError),
        (5, False, PermissionError),
        ("timeout", False, TimeoutError),
        ("not-started", False, OSError),
        (0, True, OSError),
    ],
    ids=[
        "ended",
        "root-already-gone",
        "access-denied",
        "taskkill-timed-out",
        "taskkill-not-started",
        "drain-failed",
    ],
)
def test_the_tree_kill_ends_the_job_only_while_the_root_handle_holds_its_pid(
    monkeypatch, root, taskkill, drain_fails, raised
):
    events: list[str] = []
    _on_windows(monkeypatch)
    _fake_windows_bins(monkeypatch)
    # No real handle: the pid and the handle are made up.
    monkeypatch.setattr(pc, "_open_process_termination_handle", lambda _pid: root)
    monkeypatch.setattr(pc, "_windows_process_handle_identity", lambda _h: (_PID, 900, None))
    monkeypatch.setattr(pc, "close_process_handle", lambda h: events.append(f"close {h}"))
    _record_job_ends(monkeypatch, events)

    def _drain(*_args):
        events.append("drain")
        if drain_fails:
            raise OSError("the drain failed")

    monkeypatch.setattr(pc, "_end_windows_tree_survivors", _drain)

    def _run(argv, **kwargs):
        events.append("taskkill")
        if taskkill == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        if taskkill == "not-started":
            raise OSError("taskkill could not start")
        return types.SimpleNamespace(returncode=taskkill, stdout=b"", stderr=b"not found")

    monkeypatch.setattr(pc.subprocess, "run", _run)
    if raised is None:
        assert pc.kill_process_tree(_PID, pc.SIGKILL) is True
    else:
        with pytest.raises(raised) as caught:
            pc.kill_process_tree(_PID, pc.SIGKILL)
        assert ("the drain failed" in str(caught.value)) is drain_fails

    # After the drain, which would miss a child that broke away from the Job if a
    # member it hangs from had already been ended with the Job. With no root handle
    # nothing holds the pid, so its Job may be another process's.
    drained = ["drain"] if taskkill in (0, 128) else []
    held = [f"end job {_JOB}", f"close {root}"] if root is not None else []
    assert events == ["taskkill", *drained, *held]


def _pinned_root(monkeypatch, events: list[str], *, pin: str | None = "live", adopts: bool = True):
    """A stand-in admitted tree for ``kill_process_tree_pinned``, with a Job to end."""
    _on_windows(monkeypatch)
    state = types.SimpleNamespace(
        lock=threading.Lock(),
        retired=pin == "retired",
        manual_required=False,
        root_pid=_PID,
        key=(_PID, 900),
        retire_app_tracking=False,
    )
    _record_job_ends(monkeypatch, events)
    monkeypatch.setattr(
        pc,
        "adopt_windows_tree_job",
        lambda pid, job: events.append(f"adopt job {job}") or adopts,
    )
    monkeypatch.setattr(pc, "close_process_handle", lambda h: events.append(f"close {h}"))
    monkeypatch.setattr(pc, "_pin_windows_tree_root", lambda *_: state if pin else None)
    monkeypatch.setattr(pc, "_PENDING_WINDOWS_TREE_CLEANUPS", {})
    return state


def _record_drain(monkeypatch, events: list[str], state, then=None) -> None:
    """Stand in for the drain, which takes the state's lock itself, then run *then*."""

    def _drain(_state):
        events.append("drain" if not state.lock.locked() else "drain under the lock")
        if then is not None:
            then()
        state.retired = True
        return True, True

    monkeypatch.setattr(pc, "_advance_owned_windows_tree", _drain)


@pytest.mark.parametrize("pin", ["live", "retired", None], ids=["live", "retired", "no-pin"])
def test_the_pinned_tree_kill_ends_the_job_only_while_a_live_pin_holds(monkeypatch, pin):
    events: list[str] = []
    state = _pinned_root(monkeypatch, events, pin=pin)
    _record_drain(monkeypatch, events, state)

    assert pc.kill_process_tree_pinned(_PID, "900", pc.SIGKILL) is (pin is not None)

    # After the drain, as in the unpinned kill. A retired state holds no handle, so
    # its pid may name another process's tree.
    assert events == (["drain", f"end job {_JOB}"] if pin == "live" else [])


def _fail_the_drain() -> None:
    raise OSError("the drain failed")


def _register_again() -> None:
    # Equal handle numbers, as reused ones would be, in another registration.
    pc._TREE_JOBS[_PID] = tuple([_JOB, _PIN])


def _forget_the_job() -> None:
    del pc._TREE_JOBS[_PID]


@pytest.mark.parametrize(
    "during_drain",
    [_register_again, _forget_the_job],
    ids=["registered-again", "registration-gone"],
)
def test_the_pinned_tree_kill_ends_only_the_job_its_pin_saw(monkeypatch, during_drain):
    events: list[str] = []
    state = _pinned_root(monkeypatch, events)
    _record_drain(monkeypatch, events, state, then=during_drain)

    assert pc.kill_process_tree_pinned(_PID, "900", pc.SIGKILL) is True

    # The drain can retire the state and close its pin; an entry that is not the one
    # read while the pin held may be another process's.
    assert events == ["drain"]


@pytest.mark.parametrize(
    ("adopts", "manual", "after"),
    [
        (True, False, [f"adopt job {_JOB}", f"close {_PIN}"]),
        (False, False, [f"adopt job {_JOB}", f"end job {_JOB}", f"close {_JOB}", f"close {_PIN}"]),
        (True, True, [f"end job {_JOB}"]),
    ],
    ids=["handed-over", "adoption-refused", "manual-handling"],
)
def test_a_failed_pinned_drain_hands_the_job_to_the_pending_tree(
    monkeypatch, adopts, manual, after
):
    events: list[str] = []
    state = _pinned_root(monkeypatch, events, adopts=adopts)
    state.manual_required = manual
    _record_drain(monkeypatch, events, state, then=_fail_the_drain)

    with pytest.raises(OSError, match="the drain failed"):
        pc.kill_process_tree_pinned(_PID, "900", pc.SIGKILL)

    assert events == ["drain", *after]
    assert (_PID in pc._TREE_JOBS) is manual


@pytest.mark.parametrize(
    ("during_drain", "left"),
    [(_register_again, True), (_forget_the_job, False)],
    ids=["registered-again", "registration-gone"],
)
def test_a_failed_pinned_drain_keeps_its_hands_off_a_job_its_pin_did_not_see(
    monkeypatch, during_drain, left
):
    events: list[str] = []
    state = _pinned_root(monkeypatch, events)

    def _then() -> None:
        during_drain()
        _fail_the_drain()

    _record_drain(monkeypatch, events, state, then=_then)

    with pytest.raises(OSError, match="the drain failed"):
        pc.kill_process_tree_pinned(_PID, "900", pc.SIGKILL)

    assert events == ["drain"]
    assert (_PID in pc._TREE_JOBS) is left


@pytest.mark.parametrize("reopened", [True, False], ids=["root-opened", "root-not-opened"])
@pytest.mark.parametrize("retired", [False, True], ids=["pending", "retired"])
def test_a_by_number_fallback_ends_the_job_a_failed_pinned_drain_handed_over(
    monkeypatch, retired, reopened
):
    events: list[str] = []
    _on_windows(monkeypatch)
    _fake_windows_bins(monkeypatch)
    _record_job_ends(monkeypatch, events)
    state = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE, (_PID, 900, None))
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {state})
    monkeypatch.setattr(pc, "_PENDING_WINDOWS_TREE_CLEANUPS", {})
    monkeypatch.setattr(pc, "_pin_windows_tree_root", lambda *_: state)
    monkeypatch.setattr(pc, "close_process_handle", lambda h: events.append(f"close {h}"))

    def _drain(_state):
        events.append("drain")
        _fail_the_drain()

    monkeypatch.setattr(pc, "_advance_owned_windows_tree", _drain)
    root = _ROOT_HANDLE + 1 if reopened else None
    monkeypatch.setattr(pc, "_open_process_termination_handle", lambda _pid: root)
    monkeypatch.setattr(pc, "_windows_process_handle_identity", lambda _h: (_PID, 900, None))

    def _survivors(*_args):
        events.append("survivors")
        state.retired = retired

    monkeypatch.setattr(pc, "_end_windows_tree_survivors", _survivors)

    def _run(argv, **_kwargs):
        events.append("taskkill")
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(pc.subprocess, "run", _run)

    frontend._end_build_tree(_PID, "900", by_number=True)

    assert state.job == _JOB
    assert _PID not in pc._TREE_JOBS
    ended = [] if retired else [f"end job {_JOB}"]
    assert events == [
        "drain",
        f"close {_PIN}",
        "taskkill",
        "survivors",
        *ended,
        *([f"close {root}"] if reopened else []),
    ]


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "not-pinned"])
def test_only_the_tree_kill_reaches_a_job_an_admitted_tree_keeps(monkeypatch, pinned):
    events: list[str] = []
    _on_windows(monkeypatch)
    _record_job_ends(monkeypatch, events)
    monkeypatch.delitem(pc._TREE_JOBS, _PID)
    state = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE if pinned else 0, (_PID, 900, None))
    state.job = _JOB
    other = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE + 2, (_PID + 1, 900, None))
    other.job = _JOB + 1
    other.handles[_PID] = _ROOT_HANDLE + 3
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {state, other})

    assert pc._end_tree_job(_PID) is False
    assert events == []
    admitted = pc._pinned_admission(_PID)
    assert admitted is (state if pinned else None)
    assert pc._end_pending_tree_job(_PID, admitted) is pinned
    assert events == ([f"end job {_JOB}"] if pinned else [])


def test_the_tree_kill_leaves_a_same_pid_tree_admitted_after_its_own_retired(monkeypatch):
    events: list[str] = []
    _on_windows(monkeypatch)
    _record_job_ends(monkeypatch, events)
    old = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE, (_PID, 900, None))
    old.job = _JOB
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {old})
    admitted = pc._pinned_admission(_PID)
    old.retired = True
    new = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE + 2, (_PID, 901, None))
    new.job = _JOB + 1
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {new})

    assert pc._end_pending_tree_job(_PID, admitted) is False
    assert events == []


class _SignalledLock:
    def __init__(self) -> None:
        self.held = threading.Lock()
        self.waiting = threading.Event()

    def __enter__(self) -> _SignalledLock:
        self.waiting.set()
        self.held.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.held.release()


@pytest.mark.parametrize("handed_over", [True, False], ids=["handed-over", "still-registered"])
def test_the_tree_kill_ends_the_job_after_the_pass_holding_the_tree(monkeypatch, handed_over):
    events: list[str] = []
    _on_windows(monkeypatch)
    _record_job_ends(monkeypatch, events)
    state = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE, (_PID, 900, None))
    state.lock = _SignalledLock()
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {state})
    ended: list[bool] = []
    state.lock.held.acquire()
    worker = threading.Thread(
        target=lambda: ended.append(pc._end_pending_tree_job(_PID, state)), daemon=True
    )
    try:
        worker.start()
        assert state.lock.waiting.wait(FALLBACK_TIMEOUT_SECS)
        assert events == []
        if handed_over:
            pc._TREE_JOBS.pop(_PID)
            state.job = _JOB
        events.append("pass done")
    finally:
        state.lock.held.release()
        worker.join(FALLBACK_TIMEOUT_SECS)

    assert not worker.is_alive()
    assert ended == [True]
    assert events == ["pass done", f"end job {_JOB}"]


@pytest.mark.parametrize("refused", [False, True], ids=["registered-ended", "registered-refused"])
def test_the_tree_kill_ends_an_admitted_trees_job_only_when_no_registered_job_ended(
    monkeypatch, refused
):
    events: list[str] = []
    _on_windows(monkeypatch)
    _fake_windows_bins(monkeypatch)
    _record_job_ends(monkeypatch, events)
    state = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE, (_PID, 900, None))
    state.job = _JOB + 1
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {state})

    def _end(job):
        events.append(f"end job {job}")
        if refused and job == _JOB:
            raise OSError("refused")

    monkeypatch.setattr(pc, "_terminate_windows_tree_job", _end)
    monkeypatch.setattr(pc, "_open_process_termination_handle", lambda _pid: _ROOT_HANDLE + 1)
    monkeypatch.setattr(pc, "_windows_process_handle_identity", lambda _h: (_PID, 900, None))
    monkeypatch.setattr(pc, "_end_windows_tree_survivors", lambda *_args: True)
    monkeypatch.setattr(pc, "close_process_handle", lambda h: events.append(f"close {h}"))
    monkeypatch.setattr(
        pc.subprocess,
        "run",
        lambda argv, **_kwargs: types.SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
    )

    pc.kill_process_tree(_PID, pc.SIGKILL)

    pending = [f"end job {_JOB + 1}"] if refused else []
    assert events == [f"end job {_JOB}", *pending, f"close {_ROOT_HANDLE + 1}"]


def test_a_pending_tree_job_that_refuses_to_end_is_logged_and_kept(monkeypatch, caplog):
    _on_windows(monkeypatch)
    state = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE, (_PID, 900, None))
    state.job = _JOB
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", {state})

    def _refuse(_job):
        raise OSError("refused")

    monkeypatch.setattr(pc, "_terminate_windows_tree_job", _refuse)

    with caplog.at_level("WARNING"):
        assert pc._end_pending_tree_job(_PID, state) is False

    assert state.job == _JOB
    assert "Could not end the pending tree Job" in caplog.text


def test_the_tree_kill_ends_the_job_of_a_tree_admitted_while_it_held_the_root(monkeypatch):
    events: list[str] = []
    _on_windows(monkeypatch)
    _fake_windows_bins(monkeypatch)
    _record_job_ends(monkeypatch, events)
    monkeypatch.delitem(pc._TREE_JOBS, _PID)
    state = pc._PendingWindowsTreeCleanup(_ROOT_HANDLE, (_PID, 900, None))
    state.job = _JOB
    admissions: set[pc._PendingWindowsTreeCleanup] = set()
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", admissions)
    monkeypatch.setattr(pc, "_open_process_termination_handle", lambda _pid: _ROOT_HANDLE + 1)
    monkeypatch.setattr(pc, "_windows_process_handle_identity", lambda _h: (_PID, 900, None))
    monkeypatch.setattr(pc, "_end_windows_tree_survivors", lambda *_args: admissions.add(state))
    monkeypatch.setattr(pc, "close_process_handle", lambda h: events.append(f"close {h}"))
    monkeypatch.setattr(
        pc.subprocess,
        "run",
        lambda argv, **_kwargs: types.SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
    )

    pc.kill_process_tree(_PID, pc.SIGKILL)

    assert events == [f"end job {_JOB}", f"close {_ROOT_HANDLE + 1}"]


class _Child:
    """A stand-in for the suspended child's ``Popen``: a pid, and ``kill``."""

    def __init__(self) -> None:
        self.pid = _PID
        self.killed = False

    def kill(self) -> None:
        self.killed = True


def _start(monkeypatch, *, parent: int, resumed: bool) -> tuple[_Child, list[int], list[int]]:
    """Run ``start_in_tree_job`` on a stand-in child whose parent pid is *parent*."""
    _on_windows(monkeypatch)
    resumes: list[int] = []
    closed: list[int] = []
    monkeypatch.setattr(pc, "get_ppid", lambda pid: parent)
    monkeypatch.setattr(pc, "open_windows_tree_job", lambda pid: _JOB)
    monkeypatch.setattr(pc, "_open_process_query_handle", lambda pid: _PIN)
    monkeypatch.setattr(pc, "close_process_handle", closed.append)
    monkeypatch.setattr(
        pc, "resume_process_main_thread", lambda pid: resumes.append(pid) or resumed
    )
    monkeypatch.setattr(pc, "_TREE_JOBS", {})
    child = _Child()
    pc.start_in_tree_job(child)
    return child, resumes, closed


def test_the_job_is_kept_with_the_child_and_closed_when_its_popen_goes(monkeypatch):
    child, resumes, closed = _start(monkeypatch, parent=os.getpid(), resumed=True)

    assert pc._TREE_JOBS == {_PID: (_JOB, _PIN)}
    assert resumes == [_PID] and not child.killed
    del child
    gc.collect()
    assert pc._TREE_JOBS == {} and closed == [_JOB, _PIN]


@pytest.mark.parametrize("ours", [True, False], ids=["our-child", "another-process"])
def test_only_a_confirmed_child_gets_a_job_or_is_killed_when_it_cannot_resume(monkeypatch, ours):
    parent = os.getpid() if ours else os.getpid() + 1
    child, resumes, _closed = _start(monkeypatch, parent=parent, resumed=False)

    assert resumes == [_PID]
    assert (pc._TREE_JOBS == {_PID: (_JOB, _PIN)}) is ours
    assert child.killed is ours


def test_an_object_with_no_pid_is_left_as_it_is(monkeypatch):
    _on_windows(monkeypatch)

    def _no_call(*_args, **_kwargs):
        raise AssertionError("an object with no pid reached a process call")

    for name in ("get_ppid", "open_windows_tree_job", "resume_process_main_thread"):
        monkeypatch.setattr(pc, name, _no_call)

    pc.start_in_tree_job(types.SimpleNamespace())


@pytest.fixture
def started(monkeypatch) -> list[object]:
    """The children the code under test handed to ``start_in_tree_job``."""
    seen: list[object] = []
    monkeypatch.setattr(pc, "CREATE_NEW_PROCESS_GROUP", _GROUP)
    monkeypatch.setattr(pc, "CREATE_SUSPENDED", _SUSPENDED)
    # Absent before this change, so the test fails on its assertion there.
    monkeypatch.setattr(pc, "start_in_tree_job", seen.append, raising=False)
    return seen


def test_a_script_cron_child_starts_suspended_in_its_tree_job(started):
    seen: dict[str, object] = {}
    proc = MagicMock(returncode=0)
    proc.communicate.return_value = ('__t__:{"status": "ok"}', "")

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return proc

    with (
        patch.object(cron_script, "_new_envelope_tag", return_value="__t__:"),
        patch.object(cron_script, "resolve_script_path", return_value=("/f.py", "run")),
        patch.object(cron_script, "wrap_argv", return_value=(["true"], None)),
        patch.object(cron_script, "_resolve_internal_secret", return_value="s"),
        patch.object(cron_script, "popen_limited", side_effect=fake_popen),
    ):
        result = cron_script.run_script_sandboxed(
            "/f.py:run", "job-t", "", timeout=FALLBACK_TIMEOUT_SECS
        )

    assert result == {"status": "ok"}
    assert seen.get("creationflags") == _GROUP | _SUSPENDED
    assert started == [proc]


def test_a_windows_cancel_ends_the_tree_job_of_a_script_that_already_exited(monkeypatch):
    _on_windows(monkeypatch)
    # The script exited; a process left in its tree Job may still hold the output open.
    exited = types.SimpleNamespace(pid=UNALLOCATABLE_PID, poll=lambda: 0)
    monkeypatch.setitem(cron_script._RUNNING_PROCS, "job-x", exited)
    tree: list[tuple[int, int]] = []

    def _tree_kill(pid, sig):
        tree.append((pid, sig))
        # What taskkill answers for a root that has exited, once its Job is ended.
        raise ProcessLookupError(pid)

    monkeypatch.setattr(pc, "kill_process_tree", _tree_kill)
    threads: list[dict] = []
    monkeypatch.setattr(
        cron_script.threading,
        "Thread",
        lambda **kw: threads.append(kw) or types.SimpleNamespace(start=lambda: None),
    )

    assert cron_script.kill_running_process("job-x") is False
    assert tree == [(UNALLOCATABLE_PID, pc.SIGTERM)]
    assert "job-x" not in cron_script._CANCELLED_PROC_JOBS
    assert threads == []


def _project(tmp_path: Path) -> None:
    (tmp_path / "src" / "kiro_crew" / "static").mkdir(parents=True)
    (tmp_path / "website").mkdir()


def test_the_frontend_build_starts_suspended_in_its_tree_job(tmp_path, monkeypatch, started):
    _project(tmp_path)
    seen: dict[str, object] = {}

    class _Failed:
        returncode = 1

        def wait(self, timeout=None):
            return self.returncode

    proc = _Failed()

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return proc

    monkeypatch.setattr(frontend.subprocess, "Popen", fake_popen)

    assert frontend.build_and_stage(tmp_path, npm="/usr/bin/true") is False
    assert seen.get("creationflags") == _GROUP | _SUSPENDED
    assert started == [proc]


def test_the_frontend_install_starts_suspended_in_its_tree_job(tmp_path, monkeypatch, started):
    _project(tmp_path)
    (tmp_path / "website" / "package-lock.json").write_text("{}")
    monkeypatch.delenv("KIROCREW_EDITION_DIR", raising=False)
    monkeypatch.delenv("KIROCREW_ALLOW_EDITION", raising=False)
    monkeypatch.setattr(frontend.shutil, "which", lambda _name: "/usr/bin/npm")
    seen: dict[str, object] = {}

    class _Failed:
        pid = -1
        returncode = None

        def communicate(self, timeout=None):
            self.returncode = 1
            return (b"", b"")

    proc = _Failed()

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return proc

    monkeypatch.setattr(frontend.subprocess, "Popen", fake_popen)

    frontend.build_frontend_sync(tmp_path, log=lambda _m: None)

    assert seen.get("creationflags") == _GROUP | _SUSPENDED
    assert started == [proc]


_LEAF = (
    "import os, sys, time\n"
    "open('leaf.pid', 'w').write(str(os.getpid()))\n"
    "end = time.monotonic() + 300\n"
    "while not os.path.exists('stop') and time.monotonic() < end:\n"
    "    time.sleep(0.1)\n"
)
_MID = "import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', sys.argv[1]])\n"
#: ``npm run build`` as ``<python> run build``: the root starts a middle process,
#: which starts the leaf and exits, and then writes ``mid.done``. The root keeps the
#: middle's ``Popen``, so its pid is not reused, and runs until the test stops it.
_ROOT = (
    "import os, subprocess, sys, time\n"
    f"mid = subprocess.Popen([sys.executable, '-c', {_MID!r}, {_LEAF!r}])\n"
    "mid.wait()\n"
    "open('mid.done', 'w').close()\n"
    "end = time.monotonic() + 300\n"
    "while not os.path.exists('stop') and time.monotonic() < end:\n"
    "    time.sleep(0.1)\n"
)


def _node_root(python: str) -> str:
    """The same tree under ``node run build``, the shape of an ``npm`` script.

    Node starts the middle process in a nested Job of its own, as it starts
    ``npm``'s script shell, and the leaf, that process's child, must still end.
    """
    argv = ", ".join(json.dumps(a) for a in ("-c", _MID, _LEAF))
    return (
        "const fs = require('fs');\n"
        f"const mid = require('child_process').spawn({json.dumps(python)}, [{argv}], {{ stdio: 'ignore' }});\n"
        "mid.on('exit', () => fs.writeFileSync('mid.done', ''));\n"
        "const end = Date.now() + 300000;\n"
        "const poll = setInterval(() => {\n"
        "  if (fs.existsSync('stop') || Date.now() > end) clearInterval(poll);\n"
        "}, 100);\n"
    )


def _a_working_node() -> str:
    """The absolute path of the node ``PATH`` names, asked of node itself, or skip.

    A version-manager shim with no node selected is on ``PATH`` but runs nothing.
    """
    found = require_node()
    try:
        probe = subprocess.run(
            [found, "-e", "process.stdout.write(process.execPath)"],
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pytest.skip("the node on PATH does not run")
    real = probe.stdout.decode("utf-8", "replace").strip()
    if probe.returncode != 0 or not os.path.isabs(real):
        pytest.skip("the node on PATH names no node it runs")
    return real


@pytest.mark.skipif(not pc.IS_WINDOWS, reason="Windows Job objects")
@pytest.mark.parametrize("root", ["python", "node"])
def test_a_timed_out_build_ends_a_process_whose_parent_exited_first(tmp_path, monkeypatch, root):
    _project(tmp_path)
    website = tmp_path / "website"
    python = getattr(sys, "_base_executable", sys.executable)
    npm = python if root == "python" else _a_working_node()
    (website / "run").write_text(_ROOT if root == "python" else _node_root(python))
    leaf: list[int] = []

    def _times_out(wait, timeout, progress):
        # Once the leaf runs with its parent gone, as a launcher's server would.
        pid_file = website / "leaf.pid"
        pid = int(wait_until(lambda: pid_file.is_file() and pid_file.read_text()))
        wait_until((website / "mid.done").is_file)
        handle = pc._open_process_termination_handle(pid)
        assert handle is not None
        leaf.append(handle)
        raise subprocess.TimeoutExpired("npm", timeout)

    monkeypatch.setattr(frontend.step_progress, "wait_reporting", _times_out)
    try:
        assert frontend.build_and_stage(tmp_path, npm=npm) is False
        # The leaf runs until the stop file, which only teardown writes, so only the
        # build's tree kill ends it within this wait.
        wait_until(lambda: not pc.process_handle_active(leaf[0]))
    finally:
        (website / "stop").touch()
        for handle in leaf:
            pc.terminate_process_handle(handle)
            pc.close_process_handle(handle)
