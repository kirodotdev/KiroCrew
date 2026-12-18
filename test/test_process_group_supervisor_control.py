"""The supervisor's control pipe: a group it leads never outlives the owner of the pipe.

``--control-fd=<n>`` names the read end of a pipe whose write end only the owner holds
(``apps/backend_sdk/children.py``, the App Kit handle). The owner closing it, or the
owner exiting for any reason, ends every member of the supervisor's group, each pinned
by a pidfd before it is signalled; the owner itself signals nothing. These tests drive
the supervisor's own source as the handle does and check the helpers it leaves behind.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import _process_group_supervisor as supervisor
from kiro_crew import platform_compat
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

reaping = pytest.mark.skipif(not supervisor.can_reap(), reason="reaping needs Linux pidfd support")
posix_only = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX process groups")
# Every case starts its own interpreter tree, since ending that tree is what it checks;
# one worker runs them in turn rather than cold-starting them together.
pytestmark = pytest.mark.xdist_group(name="supervised_child_trees")

_CODE = Path(supervisor.__file__).read_text(encoding="utf-8")

# A command that records its own pid, starts a helper in the same group, records the
# helper's pid, each atomically, and then waits on it (``exit`` > 0 exits instead,
# leaving the helper).
_COMMAND = """
import os, subprocess, sys, time
with open({pid_file!r} + ".command.tmp", "w") as out:
    out.write(str(os.getpid()))
os.replace({pid_file!r} + ".command.tmp", {pid_file!r} + ".command")
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
with open({pid_file!r} + ".tmp", "w") as out:
    out.write(str(helper.pid))
os.replace({pid_file!r} + ".tmp", {pid_file!r})
if {exit_code!r}:
    sys.exit({exit_code!r})
helper.wait()
"""

#: The descriptor the high case hands the supervisor: past ``select()``'s 1024 limit.
_HIGH_FD = 2000

# The owner: holds the write end, starts the supervisor with the read end, records the
# supervisor's pid, then waits to be killed.
_OWNER = """
import os, resource, subprocess, sys, time
read_end, write_end = os.pipe()
if {high_fd!r}:
    # A descriptor past select()'s 1024 limit, as a busy owner can hand on.
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, 4096), hard))
    os.dup2(read_end, {high_fd_number!r})
    os.close(read_end)
    read_end = {high_fd_number!r}
proc = subprocess.Popen(
    [sys.executable, "-I", "-c", {code!r}, "--control-fd=%d" % read_end, "--stop-grace=0",
     {python!r}, "-c", {command!r}],
    pass_fds=(read_end,),
    start_new_session=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
os.close(read_end)
with open({owner_file!r} + ".tmp", "w") as out:
    out.write(str(proc.pid))
os.replace({owner_file!r} + ".tmp", {owner_file!r})
time.sleep(120)
"""


def _alive(pid: int) -> bool:
    """Running and not a zombie (a zombie holds no resources)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


def _read_pid(path: Path) -> int:
    return int(
        wait_until(lambda: path.is_file() and path.read_text(), timeout=FALLBACK_TIMEOUT_SECS)
    )


@contextlib.contextmanager
def _controlled(
    tmp_path: Path, *flags: str, exit_code: int = 0, own_group: bool = True
) -> Iterator[tuple[subprocess.Popen[bytes], int, Path]]:
    """Run the supervisor in control mode; yield ``(process, write end, helper pid file)``."""
    pid_file = tmp_path / "helper.pid"
    command = _COMMAND.format(pid_file=str(pid_file), exit_code=exit_code)
    read_end, write_end = os.pipe()
    try:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, test-local
            [
                sys.executable,
                "-I",
                "-c",
                _CODE,
                f"--control-fd={read_end}",
                *flags,
                os.path.realpath(sys.executable),
                "-c",
                command,
            ],
            pass_fds=(read_end,),
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=own_group,
        )
    finally:
        os.close(read_end)
    try:
        yield proc, write_end, pid_file
    finally:
        with contextlib.suppress(OSError):
            os.close(write_end)
        if pid_file.is_file():
            helper = int(pid_file.read_text())
            if own_group and _alive(helper):
                supervisor._signal_member(helper, proc.pid, signal.SIGKILL)
        proc.wait(timeout=FALLBACK_TIMEOUT_SECS)


@posix_only
@reaping
def test_closing_the_control_pipe_ends_the_whole_group(tmp_path: Path) -> None:
    with _controlled(tmp_path, "--stop-grace=0") as (proc, write_end, pid_file):
        helper = _read_pid(pid_file)
        assert proc.poll() is None and _alive(helper)
        os.close(write_end)
        code = proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        # With no grace the SIGKILL can land before the SIGTERM is handled.
        assert code in (128 + signal.SIGTERM, 128 + signal.SIGKILL)
        wait_until(
            lambda: not _alive(helper),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"{helper} alive",
        )


@posix_only
@reaping
def test_the_command_exit_code_passes_through_and_what_it_left_is_ended(tmp_path: Path) -> None:
    with _controlled(tmp_path, "--reap-survivors", exit_code=3) as (proc, _write_end, pid_file):
        assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 3
        helper = int(pid_file.read_text())
        wait_until(
            lambda: not _alive(helper),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"{helper} alive",
        )


@posix_only
@reaping
def test_the_group_ends_when_the_owner_lets_go_after_the_command_exited(tmp_path: Path) -> None:
    # No --reap-survivors: the helper the command left stays in the group until the
    # owner lets go, and then it is ended too.
    with _controlled(tmp_path, "--stop-grace=0", exit_code=5) as (proc, write_end, pid_file):
        helper = _read_pid(pid_file)
        command = _read_pid(pid_file.with_name(pid_file.name + ".command"))
        # Only once the command has exited is its status 5 whatever the release does.
        wait_until(
            lambda: not _alive(command) and _alive(helper) and proc.poll() is None,
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"command {command} alive={_alive(command)}",
        )
        os.close(write_end)
        assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 5
        wait_until(
            lambda: not _alive(helper),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"{helper} alive",
        )


@posix_only
@reaping
@pytest.mark.parametrize("high_fd", [False, True], ids=["low-fd", "fd-2000"])
def test_the_owner_exiting_ends_the_group_it_held(tmp_path: Path, high_fd: bool) -> None:
    if high_fd:
        resource = pytest.importorskip("resource")
        hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
        if hard != resource.RLIM_INFINITY and hard <= _HIGH_FD:
            pytest.skip(f"the hard RLIMIT_NOFILE ({hard}) leaves no descriptor {_HIGH_FD}")
    pid_file = tmp_path / "helper.pid"
    owner_file = tmp_path / "supervisor.pid"
    command = _COMMAND.format(pid_file=str(pid_file), exit_code=0)
    owner = subprocess.Popen(  # noqa: S603 - fixed argv, test-local
        [
            sys.executable,
            "-c",
            _OWNER.format(
                code=_CODE,
                python=os.path.realpath(sys.executable),
                command=command,
                owner_file=str(owner_file),
                high_fd=high_fd,
                high_fd_number=_HIGH_FD,
            ),
        ],
        cwd=tmp_path,
    )
    try:
        helper = _read_pid(pid_file)
        supervised = _read_pid(owner_file)
        assert _alive(helper) and _alive(supervised)
        owner.kill()
        owner.wait(timeout=FALLBACK_TIMEOUT_SECS)
        wait_until(
            lambda: not _alive(helper),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"{helper} alive",
        )
        wait_until(lambda: not _alive(supervised), timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=FALLBACK_TIMEOUT_SECS)


@posix_only
@reaping
def test_a_control_fd_that_is_not_a_pipe_is_refused_before_the_command_runs(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "ran"
    with tempfile.TemporaryFile(dir=tmp_path) as plain:
        fd = plain.fileno()
        proc = subprocess.run(  # noqa: S603 - fixed argv, test-local
            [
                sys.executable,
                "-I",
                "-c",
                _CODE,
                f"--control-fd={fd}",
                os.path.realpath(sys.executable),
                "-c",
                f"open({str(marker)!r}, 'w').close()",
            ],
            pass_fds=(fd,),
            start_new_session=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    assert proc.returncode == 127
    assert not marker.exists()


@posix_only
@reaping
def test_control_mode_refuses_a_supervisor_that_does_not_lead_its_group(tmp_path: Path) -> None:
    with _controlled(tmp_path, own_group=False) as (proc, _write_end, pid_file):
        assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 127
        assert not pid_file.exists()


@posix_only
@pytest.mark.parametrize("grace", ["31", "-1", "nan", "inf", "soon"])
def test_a_stop_grace_outside_its_range_is_refused(grace: str) -> None:
    with pytest.raises(SystemExit) as refused:
        supervisor._parse_stop_grace(grace)
    assert refused.value.code == 127


@posix_only
@pytest.mark.parametrize("raw", ["", "1", "2", "-3", "x"])
def test_a_control_fd_that_names_no_inherited_pipe_is_refused(raw: str) -> None:
    with pytest.raises(SystemExit) as refused:
        supervisor._parse_control_fd(raw)
    assert refused.value.code == 127


@posix_only
def test_the_control_pipe_reads_released_only_once_the_owner_lets_go() -> None:
    read_end, write_end = os.pipe()
    try:
        assert supervisor._control_released(read_end) is False
        os.close(write_end)
        assert supervisor._control_released(read_end) is True
    finally:
        os.close(read_end)
    # A descriptor poll cannot watch reads as the owner gone.
    assert supervisor._control_released(read_end) is True


# A command that keeps forking members into its group, each recording its pid, so a
# member always appears after any one sweep's listing.
_FORKER = """
import os, time
with open({pids!r}, "a") as out:
    while True:
        pid = os.fork()
        if pid == 0:
            time.sleep(120)
            os._exit(0)
        out.write("%d\\n" % pid)
        out.flush()
        time.sleep(0.01)
"""


@posix_only
@reaping
def test_a_member_forked_after_a_sweep_is_ended_by_the_next(tmp_path: Path) -> None:
    pids = tmp_path / "members"
    read_end, write_end = os.pipe()
    try:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, test-local
            [
                sys.executable,
                "-I",
                "-c",
                _CODE,
                f"--control-fd={read_end}",
                "--stop-grace=0",
                os.path.realpath(sys.executable),
                "-c",
                _FORKER.format(pids=str(pids)),
            ],
            pass_fds=(read_end,),
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    finally:
        os.close(read_end)
    try:
        wait_until(
            lambda: pids.is_file() and len(pids.read_text().split()) >= 5,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    finally:
        os.close(write_end)
    proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
    members = [int(pid) for pid in pids.read_text().split()]
    wait_until(
        lambda: not any(_alive(pid) for pid in members),
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: [pid for pid in members if _alive(pid)],
    )
