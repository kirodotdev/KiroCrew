"""The memory graph's build child ends when the process that started it execs or is killed.

One test starts real processes, three in all: a helper parent, which starts a
build child through the product's spawn function, replaces itself with exec,
starts a second build child and is then killed. Each child is pointed at a FIFO
as its store, so it parks opening it, after its watchers are armed, until
something ends it; the test waits for it to be parked there (``/proc/<pid>/wchan``
reads ``wait_for_partner``) before it acts, and every wait is bounded. That the
output of a child ended this way is never adopted is tested with a fake child in
``test_memory_graph_layout_api.py``.
"""

from __future__ import annotations

import errno
import os
import select
import subprocess
import sys
import types
from pathlib import Path

import pytest

from kiro_crew import memory_graph_build_child as build_child
from kiro_crew import platform_compat
from kiro_crew.testing.wait import wait_until

#: Half the per-test timeout, so a child that does not end fails by name here.
WAIT_SECS = 60

#: The helper parent. Stage "first": start a build child through the product's
#: spawn, print its pid, wait for the test, then exec itself into stage "second".
#: Stage "second" (the same pid): reap the first child and print its exit status,
#: start a second build child, print its pid and block until it is killed.
_HELPER = """
import os, sys
from kiro_crew import memory_graph_layout as gl
stage, fifo, out = sys.argv[1], sys.argv[2], sys.argv[3]
if stage == "second":
    _, status = os.waitpid(int(sys.argv[4]), 0)
    print(os.waitstatus_to_exitcode(status), flush=True)
proc = gl.spawn_rebuild(fifo, out + "." + stage)
print(proc.pid, flush=True)
sys.stdin.readline()
if stage == "first":
    os.execv(sys.executable, [sys.executable, "-c", HELPER, "second", fifo, out, str(proc.pid)])
"""


def _helper_source() -> str:
    # The exec'd image runs the same source: it is passed to itself by value.
    return "HELPER = " + repr(_HELPER) + "\n" + _HELPER


def _read_line(helper: subprocess.Popen) -> int:
    ready, _, _ = select.select([helper.stdout], [], [], WAIT_SECS)
    assert ready, "the helper did not report"
    return int(helper.stdout.readline())


#: What ``/proc/<pid>/wchan`` reads while a process blocks opening a FIFO.
_FIFO_WAITS = ("wait_for_partner", "fifo_open")


def _parked(pid: int) -> None:
    """Wait until build child *pid* blocks opening its FIFO store: watchers armed.

    A running process reads ``0``, so ``0`` means "not yet"; a kernel that hides
    where a process waits reads ``0`` throughout, or has no such file, and the
    test is skipped there instead of failing.
    """
    if not Path("/proc/self/wchan").exists():
        pytest.skip("this kernel has no /proc/<pid>/wchan")
    seen: list[str] = []

    def wchan() -> bool:
        seen.append(Path(f"/proc/{pid}/wchan").read_text())
        return seen[-1] in _FIFO_WAITS

    try:
        wait_until(wchan, describe=lambda: f"wchan last read {seen[-1:]!r}")
    except AssertionError:
        if seen and set(seen) == {"0"}:
            pytest.skip("this kernel does not report where a process waits")
        raise


def _alive(pidfd: int) -> bool:
    return not select.select([pidfd], [], [], 0)[0]


def _wait_gone(pidfd: int) -> bool:
    """True once the process behind *pidfd* has exited (its pidfd turns readable)."""
    ready, _, _ = select.select([pidfd], [], [], WAIT_SECS)
    return bool(ready)


def _pidfds_work() -> bool:
    """Whether this host can open a pidfd: the call exists and its kernel or
    sandbox allows it (a CI container can refuse it with ENOSYS)."""
    if not hasattr(os, "pidfd_open"):
        return False
    try:
        os.close(os.pidfd_open(os.getpid()))
    except OSError as exc:
        if exc.errno in (errno.ENOSYS, errno.EPERM, errno.EACCES):
            return False
        raise
    return True


@pytest.mark.skipif(
    not (_pidfds_work() and hasattr(os, "mkfifo") and Path("/proc").is_dir()),
    reason="watches the children through pidfds and /proc (Linux)",
)
def test_the_child_ends_when_its_parent_execs_and_when_its_parent_is_killed(tmp_path):
    fifo = tmp_path / "store.fifo"
    os.mkfifo(fifo)
    helper = subprocess.Popen(
        [sys.executable, "-c", _helper_source(), "first", str(fifo), str(tmp_path / "out")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        # Unbuffered, so select() and readline() see the same bytes.
        bufsize=0,
    )
    fds: list[int] = []
    try:
        first_pid = _read_line(helper)
        first = os.pidfd_open(first_pid)
        fds.append(first)
        _parked(first_pid)
        assert _alive(first), "the build child died before its parent's exec"
        # The in-place restart: the parent replaces itself, keeping its pid.
        helper.stdin.write(b"exec\n")
        assert _read_line(helper) == build_child.OWNER_GONE_EXIT
        assert _wait_gone(first), "the build child outlived its parent's exec"
        second_pid = _read_line(helper)
        second = os.pidfd_open(second_pid)
        fds.append(second)
        _parked(second_pid)
        assert _alive(second), "the build child died before its parent was killed"
        assert helper.poll() is None
        # The hard death: no exit code of the parent runs.
        platform_compat.kill_pid(helper.pid, platform_compat.SIGKILL)
        helper.wait(timeout=WAIT_SECS)
        assert _wait_gone(second), "the build child outlived its killed parent"
    finally:
        if helper.poll() is None:
            platform_compat.kill_pid(helper.pid, platform_compat.SIGKILL)
            helper.wait(timeout=WAIT_SECS)
        for fd in fds:
            if _alive(fd):
                import signal

                signal.pidfd_send_signal(fd, platform_compat.SIGKILL)
            os.close(fd)


class _Exited(Exception):
    pass


#: Every status the child passed to its fake ``os._exit``, first one first: the
#: real call never returns, so only the first one would ever take effect.
_exits: list[int] = []


def _exit(code):
    _exits.append(code)
    raise _Exited(code)


def test_a_read_error_on_the_pipe_exits_the_child_as_a_lost_gateway(monkeypatch):
    def broken_read(_fd, _n):
        raise OSError("read failed")

    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(read=broken_read, _exit=_exit))
    with pytest.raises(_Exited) as caught:
        build_child._exit_at_eof()
    assert caught.value.args == (build_child.OWNER_GONE_EXIT,)


class _Thread:
    """Runs the parent watcher at its start, on this thread; the end-of-file
    watcher is only recorded (it would block on the test's own stdin)."""

    started: list[str] = []

    def __init__(self, target, name, daemon, args=()):
        self.target, self.name, self.args = target, name, args

    def start(self):
        _Thread.started.append(self.name)
        if self.name == "kc-graph-build-parent":
            self.target(*self.args)


#: The watchers each platform starts: on Windows the gateway's pid alone ties the child.
_WATCHERS = {
    "linux": ["kc-graph-build-eof", "kc-graph-build-parent"],
    "win32": ["kc-graph-build-parent"],
}


@pytest.mark.parametrize("platform", sorted(_WATCHERS))
def test_a_gateway_gone_before_the_childs_first_look_ends_it_at_the_first_check(
    tmp_path, monkeypatch, platform
):
    from kiro_crew import memory_graph_layout as gl

    def slept(_secs):
        raise AssertionError("the parent watcher waited for a later check")

    built: list[tuple] = []
    _Thread.started = []
    # The gateway that started the child is gone: the pid it gave is not this
    # process's parent, whatever process adopted the child meanwhile.
    gone_gateway = str(os.getppid() + 1_000_000)
    monkeypatch.setattr(build_child, "sys", types.SimpleNamespace(platform=platform))
    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Thread))
    monkeypatch.setattr(build_child, "time", types.SimpleNamespace(sleep=slept))
    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(getppid=os.getppid, _exit=_exit))
    monkeypatch.setattr(gl, "build_sidecar", lambda *a: built.append(a))

    _exits.clear()
    with pytest.raises(_Exited):
        build_child.main(["build", "store.db", str(tmp_path / "out.sqlite"), gone_gateway, ""])

    assert _exits[0] == build_child.OWNER_GONE_EXIT
    assert built == []
    assert _Thread.started == _WATCHERS[platform]


#: A fake gateway pid, distinct from this process and its parent, so a fake
#: liveness or token answer never stands for a real process here.
_GATEWAY = max(os.getpid(), os.getppid()) + 1_000_000


@pytest.mark.parametrize("ppid_alive", [False, True], ids=["plain", "live-venv-launcher"])
def test_a_windows_gateway_pid_taken_by_another_process_ends_the_build(
    tmp_path, monkeypatch, ppid_alive
):
    from kiro_crew import embeddings_child
    from kiro_crew import memory_graph_layout as gl

    # The gateway at its first check, then another process Windows gave its pid
    # to. The child's own parent (a venv redirector, when alive) is not asked.
    tokens = iter(["1000", "2000"])
    launcher = _GATEWAY + 1
    monkeypatch.setattr(embeddings_child, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        platform_compat,
        "pid_exists",
        lambda pid: pid == _GATEWAY or (ppid_alive and pid == launcher),
    )
    monkeypatch.setattr(
        platform_compat,
        "process_start_time",
        lambda pid: next(tokens, None) if pid == _GATEWAY else None,
    )
    sleeps: list[float] = []

    def slept(secs):
        if len(sleeps) == 3:
            raise AssertionError("the parent watcher kept a reused gateway pid")
        sleeps.append(secs)

    built: list[tuple] = []
    _Thread.started = []
    monkeypatch.setattr(build_child, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Thread))
    monkeypatch.setattr(build_child, "time", types.SimpleNamespace(sleep=slept))
    monkeypatch.setattr(
        build_child, "os", types.SimpleNamespace(getppid=lambda: launcher, _exit=_exit)
    )
    monkeypatch.setattr(gl, "build_sidecar", lambda *a: built.append(a))

    _exits.clear()
    with pytest.raises(_Exited):
        build_child.main(["build", "store.db", str(tmp_path / "out.sqlite"), str(_GATEWAY), "1000"])

    assert _exits[0] == build_child.OWNER_GONE_EXIT
    assert built == []
    assert len(sleeps) == 1


@pytest.mark.parametrize(
    ("argv", "expected_started"),
    [
        (["build", "store.db", "out.sqlite", "123"], None),
        (["build", "store.db", "out.sqlite", "123", "1000"], "1000"),
    ],
    ids=["older-gateway", "creation-token"],
)
def test_supported_command_lines_watch_the_given_gateway_identity(
    monkeypatch, argv, expected_started
):
    from kiro_crew import embeddings_child

    watched: list[tuple[int, str | None]] = []

    def parent_gone(parent, started):
        watched.append((parent, started))
        return True

    _Thread.started = []
    monkeypatch.setattr(embeddings_child, "_parent_gone", parent_gone)
    monkeypatch.setattr(build_child, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Thread))
    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(_exit=_exit))

    _exits.clear()
    with pytest.raises(_Exited):
        build_child.main(argv)

    assert watched == [(123, expected_started)]
    assert _exits[0] == build_child.OWNER_GONE_EXIT


@pytest.mark.parametrize(
    "argv",
    [
        ["build", "a", "b"],
        ["other", "a", "b", "12"],
        ["build", "a", "b", "x12"],
        ["build", "a", "b", "x12", ""],
        ["build", "a", "b", "12", "", "extra"],
    ],
)
def test_an_invalid_command_line_is_a_usage_error(argv):
    assert build_child.main(argv) == 2


def test_the_spawn_gives_the_child_the_gateway_identity(tmp_path, monkeypatch) -> None:
    from kiro_crew import embeddings_child
    from kiro_crew import memory_graph_layout as gl

    monkeypatch.setattr(embeddings_child, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        platform_compat,
        "process_start_time",
        lambda pid: "1000" if pid == os.getpid() else None,
    )
    seen: dict = {}
    monkeypatch.setattr(gl.subprocess, "Popen", lambda argv, **kw: seen.update(argv=argv))
    gl.spawn_rebuild(tmp_path / "memory.db", tmp_path / "out.sqlite")

    assert seen["argv"][-2:] == [str(os.getpid()), "1000"]


def test_a_finished_build_exits_0_without_the_interpreters_shutdown(tmp_path, monkeypatch):
    from kiro_crew import memory_graph_layout as gl
    from kiro_crew import memory_graph_redact

    built: list[tuple] = []
    filed: list[tuple] = []
    out = tmp_path / "out.sqlite"
    # Two looks at the clock: before the chain's load, and after the build.
    looks = iter([10.0, 12.5])
    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Recorded))
    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(getppid=os.getppid, _exit=_exit))
    monkeypatch.setattr(build_child, "time", types.SimpleNamespace(perf_counter=looks.__next__))
    monkeypatch.setattr(memory_graph_redact, "warm", lambda *_a: None)
    monkeypatch.setattr(gl, "build_sidecar", lambda *a: built.append(a) or {"seconds": 1.5})
    monkeypatch.setattr(
        "kiro_crew.memory_graph_layout.file_build_seconds", lambda *a: filed.append(a)
    )

    with pytest.raises(_Exited) as caught:
        build_child.main(["build", "store.db", str(out), str(os.getppid()), ""])

    assert caught.value.args == (0,)
    assert [a[:2] for a in built] == [(Path("store.db"), out)]
    # The child, not the shared build, files the build's own time, from before
    # the chain's load.
    assert filed == [(out, 2.5)]


def test_the_first_status_is_written_before_the_chain_loads(tmp_path, monkeypatch):
    from kiro_crew import memory_graph_layout as gl
    from kiro_crew import memory_graph_progress as gp
    from kiro_crew import memory_graph_redact

    out = tmp_path / "attempt.building"
    seen: list[str] = []
    files = len(memory_graph_redact.chain_files())

    def warm(on_file):
        # The tab's first poll during the load already has a share: the load's start.
        state = gp.read_progress(gp.progress_path(out))
        assert state == {"phase": gp.PHASE_LOAD, "rows": 0, "done": 0, "total": files}
        seen.append("warm")
        on_file(files)

    def build(_db, _out, progress):
        # The load ended whole before the build's first phase.
        state = gp.read_progress(gp.progress_path(out))
        assert state["phase"] == gp.PHASE_LOAD and state["done"] == files
        seen.append("build")
        return {"seconds": 1.0}

    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Recorded))
    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(getppid=os.getppid, _exit=_exit))
    monkeypatch.setattr(memory_graph_redact, "warm", warm)
    monkeypatch.setattr(gl, "build_sidecar", build)
    monkeypatch.setattr("kiro_crew.memory_graph_layout.file_build_seconds", lambda *_a: None)
    _exits.clear()

    with pytest.raises(_Exited):
        build_child.main(["build", "store.db", str(out), str(os.getpid()), ""])

    assert _exits == [0]
    assert seen == ["warm", "build"]


class _Recorded:
    """A watcher thread that is created and started but never runs."""

    def __init__(self, target, name, daemon, args=()):
        pass

    def start(self):
        pass


def test_a_build_that_raises_exits_1_without_the_interpreters_shutdown(tmp_path, monkeypatch):
    from kiro_crew import memory_graph_layout as gl
    from kiro_crew import memory_graph_redact

    def broken(*_a):
        raise RuntimeError("build failed")

    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Recorded))
    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(getppid=os.getppid, _exit=_exit))
    monkeypatch.setattr(memory_graph_redact, "warm", lambda *_a: None)
    monkeypatch.setattr(gl, "build_sidecar", broken)
    _exits.clear()

    with pytest.raises(_Exited):
        build_child.main(["build", "store.db", str(tmp_path / "out.sqlite"), str(os.getppid()), ""])

    assert _exits == [1]


@pytest.mark.parametrize("fails", [False, True])
def test_the_child_removes_its_status_file_when_its_build_ends(tmp_path, monkeypatch, fails):
    from kiro_crew import memory_graph_layout as gl
    from kiro_crew import memory_graph_progress as gp

    out = tmp_path / "attempt.building"

    def build(_db, _out, progress):
        progress.phase(gp.PHASE_TITLES, total=3, rows=3)
        gp.staging_path(progress.path).write_bytes(b"{}")
        assert gp.progress_path(out).exists()
        if fails:
            raise RuntimeError("the build failed")
        return {"seconds": 1.0}

    monkeypatch.setattr(build_child, "threading", types.SimpleNamespace(Thread=_Recorded))
    monkeypatch.setattr(build_child, "os", types.SimpleNamespace(getppid=os.getppid, _exit=_exit))
    monkeypatch.setattr("kiro_crew.memory_graph_redact.warm", lambda *_a: None)
    monkeypatch.setattr(gl, "build_sidecar", build)
    monkeypatch.setattr("kiro_crew.memory_graph_layout.file_build_seconds", lambda *_a: None)
    _exits.clear()

    with pytest.raises(_Exited):
        build_child.main(["build", "store.db", str(out), str(os.getpid()), ""])

    assert _exits == [1 if fails else 0]
    assert sorted(tmp_path.iterdir()) == []
