"""``supervised_tree``: a command under the supervisor, owned by the process that started it.

The real-process cases start the supervisor's own source, as ``spawn_supervised`` and the
App Kit handle do, and watch the command through a pipe it inherits: end of file on that
pipe means every holder (the supervisor, its forked child, the command) has closed it,
which is a bounded wait on a kernel event rather than on a pid that can be reissued. The
rest replace the spawn and run on every platform.
"""

from __future__ import annotations

import contextlib
import errno
import os
import select
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import _process_group_supervisor, kiro_prerequisite_process, supervised_tree
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

stops_trees = pytest.mark.skipif(
    not supervised_tree.can_stop_a_tree(), reason="a supervised tree needs Linux pidfd support"
)
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
# Every real case starts its own interpreter tree; one worker runs them in turn.
pytestmark = pytest.mark.xdist_group(name="supervised_child_trees")

_ENV = {"PATH": "/usr/bin:/bin"}
_PYTHON = os.path.realpath(sys.executable)
_BOUND_MS = int(FALLBACK_TIMEOUT_SECS * 1000)

# The command: says it runs on the pipe it was handed, then waits to be ended.
_SLEEPER = "import os, sys, time; os.write(int(sys.argv[1]), b'r'); time.sleep(120)"


def _ready(read_end: int) -> bytes:
    """The first byte the command wrote, waiting at most the fallback bound."""
    watcher = select.poll()
    watcher.register(read_end, select.POLLIN)
    assert watcher.poll(_BOUND_MS), "the command never said it runs"
    return os.read(read_end, 1)


def _closed_by_all(read_end: int, timeout_ms: int) -> bool:
    """Whether every holder of the write end has closed it within *timeout_ms*."""
    watcher = select.poll()
    watcher.register(read_end, select.POLLIN | select.POLLHUP)
    while watcher.poll(timeout_ms):
        if not os.read(read_end, 4096):
            return True
    return False


@contextlib.contextmanager
def _pipe() -> Iterator[tuple[int, int]]:
    """A pipe whose write end a child gets through ``pass_fds``; the parent closes its copy.

    Not inheritable here: ``pass_fds`` makes it so in that child alone, and any other
    child would hold the pipe open past the command.
    """
    read_end, write_end = os.pipe()
    try:
        yield read_end, write_end
    finally:
        os.close(read_end)
        with contextlib.suppress(OSError):
            os.close(write_end)


def _end_group(pgid: int) -> None:
    """SIGKILL what is left in a group a test started, while a member still holds its id."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


@stops_trees
def test_a_bare_argv0_runs_through_the_exec_path_and_is_kept(tmp_path: Path) -> None:
    log = tmp_path / "log"
    # Two commands, so the shell forks ``cat`` rather than becoming it: the
    # cmdline read is the shell's own, as the kernel holds it.
    argv = ["kc-bare-shell", "-c", "cat /proc/$$/cmdline; exit 0"]
    with log.open("wb") as out:
        proc, control = supervised_tree.spawn_supervised(
            argv, env=_ENV, pass_fds=(), log=out, exec_path="/bin/sh"
        )
    try:
        assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 0
    finally:
        os.close(control)  # the supervisor ends its own group
        proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
    assert log.read_bytes().split(b"\0")[:2] == [b"kc-bare-shell", b"-c"]


def _run_supervisor(args: list[str]) -> subprocess.CompletedProcess[bytes]:
    """The supervisor's own source run as a process over *args*, from ``/``."""
    return subprocess.run(  # noqa: S603 - fixed argv, test-local
        [sys.executable, "-I", "-c", supervised_tree.SUPERVISOR_CODE, *args],
        cwd="/",
        env=_ENV,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@posix_only
@pytest.mark.parametrize(
    ("flags", "argv0", "code"),
    [
        (["--exec-path=/bin/sh", "--"], "kc-bare-shell", 0),
        (["--exec-path=bin/sh", "--"], "kc-bare-shell", 127),
        (["--exec-path=./bin/sh", "--"], "kc-bare-shell", 127),
        ([], "sh", 127),
        (["--exec-path=/bin/sh"], "kc-bare-shell", 127),
        (["--exec-path=/bin/sh", "--"], "", 127),
        (["--exec-path={tmp}/absent", "--"], "kc-bare-shell", 127),
        (["--exec-path={tmp}/plain", "--"], "kc-bare-shell", 127),
        (["--exec-path={tmp}", "--"], "kc-bare-shell", 127),
    ],
    ids=[
        "absolute-exec-path",
        "relative-exec-path",
        "dot-relative-exec-path",
        "bare-argv0",
        "no-end-of-options",
        "empty-argv0",
        "missing-exec-path",
        "non-executable-exec-path",
        "directory-exec-path",
    ],
)
def test_only_an_absolute_program_runs(tmp_path: Path, flags, argv0, code) -> None:
    # Started in ``/``, where ``bin/sh`` would name the real shell: a relative path is
    # refused for what it is, not because it happens to name nothing here. An absolute
    # one the exec cannot run (gone, not executable, a directory) exits 127 as well.
    marker = tmp_path / "ran"
    plain = tmp_path / "plain"
    plain.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
    plain.chmod(0o644)
    args = [flag.format(tmp=tmp_path) for flag in flags]
    done = _run_supervisor([*args, argv0, "-c", f"echo ran > '{marker}'"])
    assert (done.returncode, marker.exists()) == (code, code == 0)


@posix_only
@pytest.mark.parametrize("argv0", ["--exec-path=/usr/bin/false", "--control-fd=0", "--"])
def test_an_argv0_that_reads_like_an_option_stays_the_commands_own(tmp_path, argv0) -> None:
    # ``env`` runs the shell whatever its own name is: read as an option, the name would
    # replace the program, or refuse the line, and no marker would be left.
    marker = tmp_path / "ran"
    done = _run_supervisor(
        ["--exec-path=/usr/bin/env", "--", argv0, "/bin/sh", "-c", f"echo ran > '{marker}'"]
    )
    assert (done.returncode, marker.exists()) == (0, True)


@stops_trees
@pytest.mark.parametrize("parent_death", [True, False], ids=["tied", "untied"])
def test_a_killed_supervisor_takes_a_tied_command_with_it(parent_death: bool) -> None:
    with _pipe() as (read_end, write_end):
        proc, control = supervised_tree.spawn_supervised(
            [_PYTHON, "-c", _SLEEPER, str(write_end)],
            env=_ENV,
            pass_fds=(write_end,),
            log=subprocess.DEVNULL,
            parent_death=parent_death,
        )
        os.close(write_end)
        ended = False
        try:
            assert _ready(read_end) == b"r"
            proc.kill()  # the supervisor alone; the command is its child
            assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == -signal.SIGKILL
            if parent_death:
                ended = _closed_by_all(read_end, _BOUND_MS)
                assert ended, "the tied command outlived its supervisor"
            else:
                # Untied, the command runs on: only it still holds the pipe.
                assert not _closed_by_all(read_end, 0)
        finally:
            os.close(control)
            if not ended:
                _end_group(proc.pid)  # the command, if it runs, still holds the group id
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        assert ended or _closed_by_all(read_end, _BOUND_MS)


@stops_trees
def test_an_argv0_that_names_a_control_fd_leaves_the_stop_channel_with_the_owner() -> None:
    # Read as an option, the name would make the other pipe the stop channel, and closing
    # the end ``spawn_supervised`` returned would stop nothing.
    with _pipe() as (read_end, write_end), _pipe() as (other_read, _other_write):
        proc, control = supervised_tree.spawn_supervised(
            [f"--control-fd={other_read}", _PYTHON, "-c", _SLEEPER, str(write_end)],
            env=_ENV,
            pass_fds=(write_end, other_read),
            log=subprocess.DEVNULL,
            exec_path="/usr/bin/env",
        )
        os.close(write_end)
        released = False
        try:
            assert _ready(read_end) == b"r"
            os.close(control)
            released = True
            assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 128 + signal.SIGTERM
        finally:
            if not released:
                os.close(control)
            if proc.poll() is None:
                _end_group(proc.pid)
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)


# Runs the supervisor's own source as the supervisor, except that its forked child first
# ends the supervisor and waits, on a pidfd, until it is gone, and only then is tied to it
# by the real code: the supervisor died between the fork and the ``prctl``. The command
# would leave a marker; the child holds the inherited pipe until it ends.
_GONE_BEFORE_THE_TIE = """
import os, select, signal, sys
ns = {{"__name__": "kc_supervisor"}}
exec(compile({code!r}, "supervisor", "exec"), ns)
tie = ns["_die_with_parent"]


def lose_the_parent_first(parent):
    gone = ns["_pidfd_open"](parent)
    os.kill(parent, signal.SIGKILL)
    watcher = select.poll()
    watcher.register(gone, select.POLLIN)
    watcher.poll({bound_ms!r})  # past the bound the tie finds the parent and the marker shows
    tie(parent)


ns["_die_with_parent"] = lose_the_parent_first
sys.argv = ["supervisor", "--parent-death-signal", "/bin/sh", "-c", {command!r}]
ns["main"]()
"""


@stops_trees
def test_a_supervisor_gone_before_the_tie_leaves_the_command_unrun(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    source = _GONE_BEFORE_THE_TIE.format(
        code=supervised_tree.SUPERVISOR_CODE, bound_ms=_BOUND_MS, command=f"echo ran > '{marker}'"
    )
    with _pipe() as (read_end, write_end):
        driver = subprocess.Popen(  # noqa: S603 - fixed argv, test-local
            [sys.executable, "-I", "-c", source],
            env=_ENV,
            pass_fds=(write_end,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        os.close(write_end)
        ended = False
        try:
            assert driver.wait(timeout=FALLBACK_TIMEOUT_SECS) == -signal.SIGKILL
            ended = _closed_by_all(read_end, _BOUND_MS)
            assert ended, "the forked child never ended"
        finally:
            if not ended:
                _end_group(driver.pid)
            driver.wait(timeout=FALLBACK_TIMEOUT_SECS)
    assert not marker.exists()


class _Spawn:
    """Stands in for the spawn: records the ``Popen`` call and every pipe opened and closed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, error: BaseException | None = None):
        self.error = error
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.pipes: list[tuple[int, int]] = []
        self.closed: list[int] = []
        monkeypatch.setattr(supervised_tree, "can_stop_a_tree", lambda: True)
        monkeypatch.setattr(
            supervised_tree,
            "subprocess",
            SimpleNamespace(Popen=self.popen, DEVNULL=subprocess.DEVNULL),
        )
        monkeypatch.setattr(
            supervised_tree,
            "os",
            SimpleNamespace(**{**vars(os), "pipe": self.pipe, "close": self.close}),
        )

    def pipe(self) -> tuple[int, int]:
        pair = os.pipe()
        self.pipes.append(pair)
        return pair

    def close(self, fd: int) -> None:
        self.closed.append(fd)
        os.close(fd)

    def popen(self, argv: list[str], **kwargs: Any) -> Any:
        self.calls.append((argv, kwargs))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(pid=4321)


@posix_only
def test_spawn_supervised_starts_the_supervisor_in_control_mode(monkeypatch, tmp_path) -> None:
    spawn = _Spawn(monkeypatch)
    env = {"PATH": "/usr/bin"}
    with (tmp_path / "log").open("wb") as log:
        proc, write_end = supervised_tree.spawn_supervised(
            ["kc-app", "--flag"],
            env=env,
            pass_fds=(7,),
            log=log,
            exec_path="/usr/bin/kc-app",
            parent_death=True,
        )
    try:
        [(read_end, pipe_write_end)] = spawn.pipes
        [(argv, kwargs)] = spawn.calls
        assert argv == [
            sys.executable,
            "-I",
            "-c",
            supervised_tree.SUPERVISOR_CODE,
            "--reap-survivors",
            f"--control-fd={read_end}",
            "--stop-grace=2",
            "--parent-death-signal",
            "--exec-path=/usr/bin/kc-app",
            "--",
            "kc-app",
            "--flag",
        ]
        assert kwargs == {
            "stdin": subprocess.DEVNULL,
            "stdout": log,
            "stderr": log,
            "env": env,
            "pass_fds": (7, read_end),
            "close_fds": True,
            "start_new_session": True,
        }
        assert kwargs["env"] is not env  # a copy of the caller's, never a live mapping
        # The parent keeps only the write end, and no child it starts later inherits it.
        assert (spawn.closed, write_end) == ([read_end], pipe_write_end)
        assert proc.pid == 4321 and not os.get_inheritable(write_end)
    finally:
        os.close(write_end)


@posix_only
def test_a_spawn_that_fails_leaves_no_end_of_the_control_pipe_open(monkeypatch) -> None:
    spawn = _Spawn(monkeypatch, OSError(errno.EMFILE, "no fds"))
    with pytest.raises(OSError):
        supervised_tree.spawn_supervised(["/bin/true"], env=_ENV, pass_fds=(), log=0)
    assert sorted(spawn.closed) == sorted(spawn.pipes[0])


def test_without_the_new_flags_the_argv_is_the_control_mode_one() -> None:
    argv = supervised_tree.supervisor_argv(
        ["/bin/tool", "-x"],
        control_fd=9,
        stop_grace=0.5,  # flake-ok: formatted into the argv, never waited on
    )
    assert argv == [
        sys.executable,
        "-I",
        "-c",
        supervised_tree.SUPERVISOR_CODE,
        "--reap-survivors",
        "--control-fd=9",
        "--stop-grace=0.5",
        "/bin/tool",
        "-x",
    ]


@pytest.mark.parametrize(
    ("argv", "exec_path"),
    [
        ([], None),
        (["tool"], None),
        (["/bin/tool"], "bin/tool"),
        (["tool"], ""),
        ([""], "/bin/tool"),
    ],
    ids=["no-command", "bare-argv0", "relative-exec-path", "empty-exec-path", "empty-argv0"],
)
def test_spawn_supervised_refuses_a_command_it_cannot_run_as_given(argv, exec_path) -> None:
    with pytest.raises(ValueError):
        supervised_tree.spawn_supervised(
            argv, env=_ENV, pass_fds=(), log=subprocess.DEVNULL, exec_path=exec_path
        )


@pytest.mark.parametrize("captured", ["", "source"], ids=["no-source", "source"])
def test_a_supervisor_that_was_never_captured_cannot_stop_a_tree(monkeypatch, captured) -> None:
    monkeypatch.setattr(_process_group_supervisor, "can_reap", lambda: True)
    monkeypatch.setattr(supervised_tree, "SUPERVISOR_CODE", captured)
    assert supervised_tree.can_stop_a_tree() is bool(captured)


@posix_only
def test_spawn_supervised_refuses_a_host_that_cannot_stop_a_tree(monkeypatch) -> None:
    monkeypatch.setattr(supervised_tree, "can_stop_a_tree", lambda: False)
    with pytest.raises(OSError) as refused:
        supervised_tree.spawn_supervised(
            ["/bin/true"], env=_ENV, pass_fds=(), log=subprocess.DEVNULL
        )
    assert refused.value.errno == errno.ENOTSUP


def test_one_captured_copy_of_the_supervisor_serves_every_caller() -> None:
    on_disk = Path(_process_group_supervisor.__file__).read_text(encoding="utf-8")
    assert supervised_tree.SUPERVISOR_CODE == on_disk
    assert (
        kiro_prerequisite_process._PROCESS_GROUP_SUPERVISOR_CODE is supervised_tree.SUPERVISOR_CODE
    )
