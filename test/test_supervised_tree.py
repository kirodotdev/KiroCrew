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
import sysconfig
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import _process_group_supervisor, supervised_tree
from kiro_crew.testing.ids import UNALLOCATABLE_PID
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
    """The supervisor's own source run as a process over *args*, from ``/``, as
    :func:`supervised_tree.supervisor_argv` runs it."""
    return subprocess.run(  # noqa: S603 - fixed argv, test-local
        [sys.executable, "-I", "-S", "-c", supervised_tree.SUPERVISOR_CODE, *args],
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
        return SimpleNamespace(pid=UNALLOCATABLE_PID)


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
            supervised_tree.supervisor_interpreter(),
            "-I",
            "-S",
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
            "cwd": None,
            "pass_fds": (7, read_end),
            "close_fds": True,
            "start_new_session": True,
        }
        assert kwargs["env"] is not env  # a copy of the caller's, never a live mapping
        # The parent keeps only the write end, and no child it starts later inherits it.
        assert (spawn.closed, write_end) == ([read_end], pipe_write_end)
        assert proc.pid == UNALLOCATABLE_PID and not os.get_inheritable(write_end)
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
        supervised_tree.supervisor_interpreter(),
        "-I",
        "-S",
        "-c",
        supervised_tree.SUPERVISOR_CODE,
        "--reap-survivors",
        "--control-fd=9",
        "--stop-grace=0.5",
        "/bin/tool",
        "-x",
    ]


def _venv(root: Path, *, copies: bool = False) -> Path:
    """A virtual environment of this interpreter under *root*; its ``bin/python``, a
    copy of the interpreter when *copies* is set and a symlink to it otherwise."""
    venv = root / "venv"
    layout = ["--copies"] if copies else []
    subprocess.run(  # noqa: S603 - fixed argv, test-local
        [sys.executable, "-I", "-m", "venv", "--without-pip", *layout, str(venv)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    if copies:
        # ``venv`` copies the executable alone, and a build that loads ``libpython``
        # from ``$ORIGIN/../lib`` starts only with the library in the environment's
        # ``lib``.
        libdir = Path(sysconfig.get_config_var("LIBDIR") or sys.base_prefix)
        for shared in libdir.glob("libpython*"):
            (venv / "lib" / shared.name).symlink_to(shared)
    return venv / "bin" / "python"


def _venv_with_a_pth_file(root: Path, marker: Path) -> Path:
    """A virtual environment under *root* whose site folder holds a ``.pth`` file that
    writes *marker*; its interpreter."""
    python = _venv(root)
    venv = python.parent.parent
    [site] = (venv / "lib").glob("python*/site-packages")
    (site / "kc-marker.pth").write_text(
        f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')\n", encoding="utf-8"
    )
    return python


@posix_only
def test_the_supervisor_runs_no_pth_file_of_its_interpreter(monkeypatch, tmp_path) -> None:
    """A ``.pth`` file in a virtual environment the account owns runs at the start of
    every interpreter of it that runs the site module, ``-I`` included; the supervisor's
    argv skips that module, so the file runs nothing before or around the command."""
    marker = tmp_path / "ran"
    python = _venv_with_a_pth_file(tmp_path, marker)
    # The file is live: the same interpreter with ``-I`` alone runs it.
    subprocess.run(  # noqa: S603 - fixed argv, test-local
        [str(python), "-I", "-c", "pass"], check=True, env=_ENV, timeout=FALLBACK_TIMEOUT_SECS
    )
    assert marker.read_text(encoding="utf-8") == "ran"
    marker.unlink()

    # The environment's own interpreter, as on a host without ``/proc``: on Linux the
    # supervisor runs the program this process runs, whose site folders ``-S`` skips too.
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(tmp_path / "absent"))
    monkeypatch.setattr(supervised_tree.sys, "executable", str(python))
    with _pipe() as (read_end, _write_end):
        argv = supervised_tree.supervisor_argv(["/bin/true"], control_fd=read_end, stop_grace=0)
        assert argv[0] == str(python)
        done = subprocess.run(  # noqa: S603 - the supervisor's own argv, test-local
            argv,
            cwd="/",
            env=_ENV,
            pass_fds=(read_end,),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    assert not marker.exists()
    # The supervisor needs nothing from a site folder: it ran the command where it can
    # stop a tree, and refused the control pipe, as it does, where it cannot.
    assert done.returncode == (0 if supervised_tree.can_stop_a_tree() else 127)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux names the running program")
def test_on_linux_the_supervisor_runs_the_program_this_process_runs() -> None:
    argv = supervised_tree.supervisor_argv(["/bin/true"], control_fd=9, stop_grace=0)
    assert argv[0] == "/proc/self/exe"
    assert os.path.samefile(argv[0], sys.executable)


def test_without_proc_the_supervisor_runs_the_path_this_process_started_from(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(tmp_path / "absent"))
    argv = supervised_tree.supervisor_argv(["/bin/true"], control_fd=9, stop_grace=0)
    assert argv[0] == sys.executable


def _base_prefix_of(interpreter: str) -> str:
    """``sys.base_prefix``, the folder the standard library comes from, of *interpreter*
    started as the supervisor is, with ``-I -S``."""
    done = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [interpreter, "-I", "-S", "-c", "import sys; print(sys.base_prefix)"],
        capture_output=True,
        check=True,
        encoding="utf-8",
        env=_ENV,
        text=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.stdout.strip()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux names the running program")
def test_the_supervisor_takes_no_standard_library_an_environment_names(
    monkeypatch, tmp_path
) -> None:
    """An environment's ``pyvenv.cfg``, which the account can write, names the folder its
    ``bin/python`` takes the standard library from; the supervisor's interpreter reads no
    environment's, so its prefix is the runtime's own."""
    # A copied interpreter takes the folder on every build. A symlinked one built by
    # python-build-standalone (uv, mise, rye) finds the library from the binary the
    # link resolves to, so a ``home`` line would not move it.
    python = _venv(tmp_path, copies=True)
    home = tmp_path / "home"
    (home / sys.platlibdir).mkdir(parents=True)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    (home / sys.platlibdir / version).symlink_to(sysconfig.get_path("stdlib"))
    cfg = python.parent.parent / "pyvenv.cfg"
    lines = cfg.read_text(encoding="utf-8").splitlines()
    named = [f"home = {home / 'bin'}" if line.startswith("home") else line for line in lines]
    cfg.write_text("\n".join(named) + "\n", encoding="utf-8")
    # The file is live: the environment's own interpreter takes the folder it names.
    assert _base_prefix_of(str(python)) == str(home)

    monkeypatch.setattr(supervised_tree.sys, "executable", str(python))
    interpreter = supervised_tree.supervisor_argv(["/bin/true"], control_fd=9, stop_grace=0)[0]
    assert _base_prefix_of(interpreter) == sys.base_prefix


@stops_trees
def test_a_program_put_at_the_interpreter_path_never_runs_as_the_supervisor(
    monkeypatch, tmp_path
) -> None:
    """The path this process was started from, in a virtual environment its
    ``bin/python``, can be replaced while it runs; the supervisor still runs the program
    this process runs, and the command runs under it."""
    put = tmp_path / "put"
    ran = tmp_path / "ran"
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\necho put > '{put}'\nexit 3\n", encoding="utf-8")
    python.chmod(0o755)
    monkeypatch.setattr(supervised_tree.sys, "executable", str(python))
    proc, control = supervised_tree.spawn_supervised(
        ["/bin/sh", "-c", f"echo ran > '{ran}'"], env=_ENV, pass_fds=(), log=subprocess.DEVNULL
    )
    try:
        code = proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        os.close(control)
        proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
    assert (code, ran.exists(), put.exists()) == (0, True, False)


@posix_only
def test_spawn_supervised_starts_the_tree_in_the_folder_it_names(monkeypatch) -> None:
    spawn = _Spawn(monkeypatch)
    _proc, write_end = supervised_tree.spawn_supervised(
        ["/bin/true"], env=_ENV, pass_fds=(), log=subprocess.DEVNULL, cwd="/"
    )
    os.close(write_end)
    [(_argv, kwargs)] = spawn.calls
    assert kwargs["cwd"] == "/"


@posix_only
def test_spawn_supervised_refuses_a_relative_folder_before_any_pipe(monkeypatch) -> None:
    spawn = _Spawn(monkeypatch)
    with pytest.raises(ValueError):
        supervised_tree.spawn_supervised(
            ["/bin/true"], env=_ENV, pass_fds=(), log=subprocess.DEVNULL, cwd="home"
        )
    assert spawn.pipes == [] and spawn.calls == []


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


def test_the_captured_copy_is_the_supervisors_source() -> None:
    on_disk = Path(_process_group_supervisor.__file__).read_text(encoding="utf-8")
    assert supervised_tree.SUPERVISOR_CODE == on_disk


@pytest.mark.parametrize(
    ("err", "release", "blocked"),
    [
        (errno.EPERM, "6.12.0-1.x86_64", True),
        (errno.EACCES, "6.12.0", True),
        (errno.ENOSYS, "6.12.0-1.x86_64", True),
        (errno.ENOSYS, "4.19.0-25-amd64", False),
        (errno.ENOMEM, "6.12.0", False),
    ],
)
def test_a_syscall_filter_is_told_apart_from_an_old_kernel(monkeypatch, err, release, blocked):
    """A seccomp filter answers EPERM (or EACCES), or ENOSYS on a kernel that has the
    call; ENOSYS before 5.3 is the kernel itself."""

    def _refuse(_pid):
        raise OSError(err, os.strerror(err))

    monkeypatch.setattr(supervised_tree.sys, "platform", "linux")
    monkeypatch.setattr(supervised_tree, "SUPERVISOR_CODE", "source")
    monkeypatch.setattr(supervised_tree.Path, "is_dir", lambda _self: True)
    monkeypatch.setattr(_process_group_supervisor, "_pidfd_open", _refuse)
    monkeypatch.setattr(
        supervised_tree.os, "uname", lambda: SimpleNamespace(release=release), raising=False
    )
    assert supervised_tree.pidfd_refused_by_policy() is blocked


def test_a_filter_is_not_named_when_another_check_fails(monkeypatch):
    """With no supervisor source, allowing pidfd_open would not let the tree start."""

    def _refuse(_pid):
        raise OSError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(supervised_tree.sys, "platform", "linux")
    monkeypatch.setattr(supervised_tree, "SUPERVISOR_CODE", "")
    monkeypatch.setattr(_process_group_supervisor, "_pidfd_open", _refuse)
    assert supervised_tree.pidfd_refused_by_policy() is False
