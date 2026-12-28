"""A timed-out or retired guest command cannot leave its process group running."""

import contextlib
import functools
import os
import shlex
import signal
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew.remote_session import workspace_tools as wt
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import wait_until

posix_groups = pytest.mark.skipif(
    not hasattr(os, "killpg"), reason="guest commands run on a POSIX workspace"
)


@pytest.fixture
def no_coreutils_timeout(monkeypatch):
    """The host has no ``timeout`` (stock macOS), whatever this machine has: ``run_command`` then signals the group itself."""
    real_which = wt.shutil.which
    monkeypatch.setattr(
        wt.shutil,
        "which",
        lambda name, *a, **kw: None if name == "timeout" else real_which(name, *a, **kw),
    )


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); it is dead for this purpose.
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as handle:
            return handle.read().split(") ", 1)[1][:1] != "Z"
    except OSError:
        return True


def _background_pid(path) -> int:
    text = wait_until(
        lambda: path.exists() and path.read_text(encoding="ascii").strip(),
        describe=lambda: "the command never started its background job",
    )
    return int(text)


def _wait_dead(pid: int) -> None:
    wait_until(lambda: not _alive(pid), describe=lambda: f"pid {pid} still alive")


def _reap_leftover(pid: int) -> None:
    """Kill a background job a failing test left behind, so no run leaks a process.

    The orphan can be reaped between ``_alive``'s two reads, which then reports it
    alive; a kill that finds no process means it is already gone.
    """
    if _alive(pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


@posix_groups
def test_reap_leftover_accepts_a_pid_reaped_after_the_liveness_read(monkeypatch):
    # _alive saw the zombie; the reaper won before the kill.
    monkeypatch.setattr(sys.modules[__name__], "_alive", lambda pid: True)
    with patch_on_this_thread(
        "os.kill", side_effect=ProcessLookupError(3, "No such process")
    ) as kill:
        _reap_leftover(4242)
    kill.assert_called_once_with(4242, signal.SIGKILL)


@posix_groups
def test_a_survivor_still_fails_the_wait_and_is_then_killed(monkeypatch):
    # The cleanup only tolerates a pid that is gone: a live one still fails the test.
    lapsing_wait = functools.partial(wait_until, timeout=0.2)  # flake-ok: must lapse on a live pid
    monkeypatch.setattr(sys.modules[__name__], "wait_until", lapsing_wait)
    survivor = subprocess.Popen(["sleep", "300"])
    try:
        with pytest.raises(AssertionError, match=f"pid {survivor.pid} still alive"):
            try:
                _wait_dead(survivor.pid)
            finally:
                _reap_leftover(survivor.pid)
        assert survivor.wait(timeout=10) == -signal.SIGKILL
    finally:
        survivor.kill()
        survivor.wait()


@posix_groups
def test_a_timed_out_command_takes_its_whole_group_with_it(tmp_path, no_coreutils_timeout):
    # sleep 300 outlasts wait_until's deadline, so only a group stop can end it.
    marker = tmp_path / "bg.pid"
    ws = wt.Workspace(str(tmp_path))
    out = ws.run_command(
        f"sleep 300 & echo $! > {shlex.quote(str(marker))}; echo partial; sleep 300", timeout=1
    )
    assert out.startswith("partial\n") and out.endswith("[timed out after 1s]")
    pid = _background_pid(marker)
    try:
        _wait_dead(pid)
    finally:
        _reap_leftover(pid)


@posix_groups
def test_a_group_that_ignores_term_is_killed_after_the_grace(
    tmp_path, monkeypatch, no_coreutils_timeout
):
    # The shell and its job both ignore TERM, so only the KILL after the grace ends them.
    monkeypatch.setattr(wt, "_KILL_GRACE_SECS", 0.2)  # flake-ok: the grace must lapse to test KILL
    marker = tmp_path / "bg.pid"
    ws = wt.Workspace(str(tmp_path))
    cmd = f"trap '' TERM; sleep 300 & echo $! > {shlex.quote(str(marker))}; sleep 300"
    out = ws.run_command(cmd, timeout=1)  # flake-ok: the command must time out
    assert out.endswith("[timed out after 1s]")
    pid = _background_pid(marker)
    try:
        _wait_dead(pid)
    finally:
        _reap_leftover(pid)


@posix_groups
def test_a_child_that_ignores_term_is_killed_after_the_shell_exits(
    tmp_path, monkeypatch, no_coreutils_timeout
):
    # The shell exits on TERM; only its child ignores it, so only the group KILL ends it.
    monkeypatch.setattr(wt, "_KILL_GRACE_SECS", 0.2)  # flake-ok: the grace must lapse to test KILL
    marker = tmp_path / "bg.pid"
    ws = wt.Workspace(str(tmp_path))
    cmd = f"(trap '' TERM; sleep 300) & echo $! > {shlex.quote(str(marker))}; wait"
    out = ws.run_command(cmd, timeout=1)  # flake-ok: the command must time out
    assert out.endswith("[timed out after 1s]")
    pid = _background_pid(marker)
    try:
        _wait_dead(pid)
    finally:
        _reap_leftover(pid)


@posix_groups
def test_a_retired_command_takes_its_whole_group_with_it(
    tmp_path, monkeypatch, no_coreutils_timeout
):
    marker = tmp_path / "bg.pid"
    real_popen = subprocess.Popen

    class RetiredWhileWaiting(real_popen):
        def wait(self, timeout=None):
            if timeout is not None and timeout > 10:
                _background_pid(marker)
                raise SystemExit(0)  # what main()'s SIGTERM handler raises
            return super().wait(timeout=timeout)

    monkeypatch.setattr(wt.subprocess, "Popen", RetiredWhileWaiting)
    ws = wt.Workspace(str(tmp_path))
    with pytest.raises(SystemExit):
        ws.run_command(f"sleep 300 & echo $! > {shlex.quote(str(marker))}; sleep 300", timeout=60)
    pid = _background_pid(marker)
    try:
        _wait_dead(pid)
    finally:
        _reap_leftover(pid)


@posix_groups
def test_a_finished_command_reports_its_output_and_code(tmp_path):
    ws = wt.Workspace(str(tmp_path))
    assert ws.run_command("echo ok; exit 3", timeout=10) == "ok\n\n[exit 3]"


@posix_groups
def test_endless_output_is_kept_as_a_bounded_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(wt, "MAX_OUTPUT_BYTES", 1024)
    seen = []
    real_snapshot = wt._OutputTail.snapshot

    def snapshot(self):
        seen.append(len(self._buf))
        return real_snapshot(self)

    monkeypatch.setattr(wt._OutputTail, "snapshot", snapshot)
    ws = wt.Workspace(str(tmp_path))
    total = 4 * 1024 * 1024
    script = f"import sys; sys.stdout.write('x' * {total - 4} + 'END\\n')"
    out = ws.run_command(f'{sys.executable} -c "{script}"', timeout=60)
    assert out.startswith(f"[{total - 1024} earlier bytes omitted]\n")
    assert out.endswith("END\n\n[exit 0]")
    assert seen == [1024]


def test_the_tail_never_holds_more_than_its_limit():
    tail = wt._OutputTail(10)
    chunks = [b"a" * 7, b"b" * 7, b"c" * 30, b""]
    sizes = []

    class Stream:
        def read1(self, _n):
            if tail._buf:
                sizes.append(len(tail._buf))
            return chunks.pop(0)

        def close(self):
            sizes.append("closed")

    tail.drain(Stream())
    assert all(s == "closed" or s <= 10 for s in sizes) and sizes[-1] == "closed"
    assert tail.snapshot() == (b"c" * 10, 34)


def test_a_command_runs_under_coreutils_timeout_when_present(tmp_path, monkeypatch):
    # On expiry timeout signals the command's group; the guest signals it only on unwind.
    seen = []
    real_popen = subprocess.Popen

    def popen(argv, **kw):
        seen.append(argv)
        return real_popen(argv, **kw)

    monkeypatch.setattr(wt.subprocess, "Popen", popen)
    wt.Workspace(str(tmp_path)).run_command("true", timeout=7)
    timer = __import__("shutil").which("timeout")
    assert seen[0][:4] == ([timer, "-k", str(wt._KILL_GRACE_SECS), "7"] if timer else seen[0][:4])
    assert seen[0][-3:] == ["/bin/sh", "-c", "true"]


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("op", ["git_status", "git_log", "git_bodies"])
def test_a_timed_out_git_read_stops_under_timeout_then_reaps(tmp_path, monkeypatch, op, platform):
    # Both branches run on every runner: the guest's own platform is pinned.
    # POSIX wraps the read in coreutils timeout, which signals its group; Windows
    # runs it unwrapped on its own deadline and ends the whole tree.
    events = []
    grace = wt._KILL_GRACE_SECS
    posix = platform != "win32"
    monkeypatch.setattr(wt, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(wt, "_stop_tree", lambda proc: events.append("tree stopped"))

    def communicate(**kwargs):
        # Under timeout the read waits out its expiry and KILL grace first.
        assert kwargs == {"timeout": 30 + 2 * grace if posix else 30}
        raise subprocess.TimeoutExpired("git", 30)

    process = SimpleNamespace(
        pid=UNALLOCATABLE_PID,
        returncode=None,
        stdout=Mock(),
        stderr=Mock(),
        communicate=communicate,
        terminate=lambda: events.append("stopped"),
        wait=lambda **kw: events.append("reaped"),
        kill=lambda: events.append("killed"),
    )

    def spawn(argv, **kwargs):
        if posix:
            # coreutils timeout, not the guest, signals the read's process group.
            assert argv[:5] == ["/usr/bin/timeout", "-k", str(grace), "30", "git"]
        else:
            # A `timeout` on Windows may be System32's unrelated wait command.
            assert argv[0] == "git"
        assert kwargs["start_new_session"] is True
        return process

    monkeypatch.setattr(wt.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    monkeypatch.setattr(wt.subprocess, "Popen", spawn)
    result = wt.browse(wt.Workspace(str(tmp_path)), {"op": op})
    assert events == (["stopped", "reaped"] if posix else ["tree stopped", "reaped"])
    assert result["code"] == "git_failed"
    process.stdout.close.assert_called_once()
    process.stderr.close.assert_called_once()


@posix_groups
@pytest.mark.skipif(not wt.shutil.which("timeout"), reason="needs coreutils timeout")
def test_a_timed_out_git_read_takes_its_whole_group_with_it(tmp_path):
    # Stands in for a filter driver: a child git started that would outlive it.
    # It outlasts wait_until's deadline, so only the group stop can end it.
    marker = tmp_path / "bg.pid"
    script = f"sleep 300 & echo $! > {shlex.quote(str(marker))}; sleep 300"
    with pytest.raises(subprocess.TimeoutExpired):
        wt._run_grouped(
            ["/bin/sh", "-c", script],
            cwd=str(tmp_path),
            env=dict(os.environ),
            timeout=1,
            stderr=subprocess.PIPE,
        )
    pid = _background_pid(marker)
    try:
        _wait_dead(pid)
    finally:
        _reap_leftover(pid)


def test_stdio_retirement_unwinds_and_restores_signal_handler(tmp_path, monkeypatch):
    handlers = []
    previous = signal.getsignal(signal.SIGTERM)
    real_signal = signal.signal

    def install(sig, handler):
        if sig != signal.SIGTERM:
            return real_signal(sig, handler)
        handlers.append(handler)
        return previous

    def serve(_server):
        handlers[0](signal.SIGTERM, None)
        pytest.fail("SIGTERM must unwind the command")

    monkeypatch.setattr(signal, "signal", install)
    monkeypatch.setattr(wt, "serve", serve)
    with pytest.raises(SystemExit):
        wt.main(["--root", str(tmp_path)])
    assert handlers[-1] is previous


def test_retirement_ignores_a_second_sigterm_during_command_cleanup(tmp_path, monkeypatch):
    # The worker sends TERM on stop and again on exit; the second must not raise
    # inside run_command's cleanup and let the command outlive the server.
    handlers = []
    previous = signal.getsignal(signal.SIGTERM)
    real_signal = signal.signal

    def install(sig, handler):
        if sig != signal.SIGTERM:
            return real_signal(sig, handler)
        handlers.append(handler)
        return previous

    def serve(_server):
        retire = handlers[0]
        with pytest.raises(SystemExit):
            retire(signal.SIGTERM, None)
        # Retirement switched TERM off before unwinding.
        assert handlers[1] is signal.SIG_IGN
        raise SystemExit(0)

    monkeypatch.setattr(signal, "signal", install)
    monkeypatch.setattr(wt, "serve", serve)
    with pytest.raises(SystemExit):
        wt.main(["--root", str(tmp_path)])
    assert handlers[-1] is previous
