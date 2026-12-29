"""A timed-out lifecycle script or app build must not leave a TERM-ignoring step running.

``/bin/bash -c`` with more than one command forks each step and dies on the
SIGTERM the timeout sends to the group. Once the leader has exited there is
nothing left for a leader-keyed SIGKILL escalation to wait on, so a step that
ignores SIGTERM kept running. The same holds when bash has already exited and a
background child still holds the output pipe. These tests use a real bash and a
real step.
"""

from __future__ import annotations

import asyncio
import contextlib
import shlex
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.apps import lifecycle_scripts, registry
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.skipif(
        not platform_compat.IS_POSIX, reason="process groups and SIGTERM semantics are POSIX"
    ),
    pytest.mark.xdist_group(name="subprocess_spawn"),
]

_SCRIPT_TIMEOUT_SECS = 5
_SHORT_GRACE_SECS = 0.5
_TRAP_GRACE_SECS = 5  # longer than the one second the trap step needs
_GONE_BOUND_SECS = 15  # lost-run bound for a step to disappear after the stop

# A subshell that ignores SIGTERM, then execs a shell that announces its pid and
# becomes the sleeper; an ignored signal stays ignored across exec, and this avoids
# $BASHPID, which macOS bash 3.2 lacks. A second command follows, so the bash
# leader is not the sleeper.
_STEP = "( trap '' TERM; exec /bin/sh -c 'echo $$ > \"$1\"; exec /bin/sleep 600' sh {pidfile} )"
# The same step in the background: bash exits at once, the step keeps the pipe open.
_BACKGROUND_STEP = _STEP + " &"
# A step whose TERM trap needs a full second, so an early SIGKILL cannot pass.
_TRAP_STEP = (
    "( M={marker}; trap '/bin/sleep 1; echo ran > \"$M\"; exit 0' TERM;"
    " /bin/sh -c 'echo $PPID > \"$1\"' sh {ready};"
    " while :; do /bin/sleep 0.2; done )"
)


def _script(template: str, **paths: Path) -> str:
    """Fill the template with shell-quoted paths, so a temp dir with a space still works."""
    return template.format(**{name: shlex.quote(str(path)) for name, path in paths.items()})


def _running(pid: int) -> bool:
    return platform_compat.pid_exists(pid) and not platform_compat.pid_is_zombie(pid)


def _reap_announced(pidfile: Path) -> None:
    """Kill the step if it announced itself, so a failing test leaves nothing running."""
    text = pidfile.read_text().strip() if pidfile.exists() else ""
    if text:
        with contextlib.suppress(OSError):
            platform_compat.kill_process_tree(int(text), platform_compat.SIGKILL)


async def _announced_pid(pidfile: Path) -> int:
    def _read() -> int | None:
        text = pidfile.read_text().strip() if pidfile.exists() else ""
        return int(text) if text else None

    return await async_wait_until(_read, describe=lambda: f"pid file {pidfile} never filled")


async def _assert_step_gone(pid: int) -> None:
    try:
        await async_wait_until(
            lambda: not _running(pid),
            timeout=_GONE_BOUND_SECS,  # flake-ok: input under test
            describe=lambda: f"step {pid} still running",
        )
    finally:
        if _running(pid):
            with contextlib.suppress(OSError):
                platform_compat.kill_process_tree(pid, platform_compat.SIGKILL)


@pytest.fixture
def lifecycle_env(monkeypatch, tmp_path):
    (tmp_path / "demo-app").mkdir()
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle_scripts, "wrap_argv", lambda argv, **k: (argv, None))
    monkeypatch.setattr(lifecycle_scripts, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(
        lifecycle_scripts, "_TERM_GRACE_SECS", _SHORT_GRACE_SECS
    )  # flake-ok: input under test


async def _run_timed_out_script(script: str, pidfile: Path) -> int:
    """Run *script* to its 5 s timeout and return the pid the step announced."""
    try:
        result = await lifecycle_scripts.run_lifecycle_script(
            "demo-app", script, timeout=_SCRIPT_TIMEOUT_SECS  # flake-ok: input under test
        )
        assert result == {
            "output": f"script timed out after {_SCRIPT_TIMEOUT_SECS}s",
            "failed": True,
        }
        return await _announced_pid(pidfile)
    except BaseException:
        _reap_announced(pidfile)
        raise


@pytest.mark.asyncio
async def test_lifecycle_timeout_kills_a_step_that_ignores_sigterm(lifecycle_env, tmp_path) -> None:
    pidfile = tmp_path / "step.pid"
    script = _script(_STEP, pidfile=pidfile) + "\necho cleanup-done"
    await _assert_step_gone(await _run_timed_out_script(script, pidfile))


@pytest.mark.asyncio
async def test_lifecycle_timeout_kills_a_background_step_after_bash_exited(
    lifecycle_env, tmp_path
) -> None:
    pidfile = tmp_path / "step.pid"
    script = _script(_BACKGROUND_STEP, pidfile=pidfile)
    await _assert_step_gone(await _run_timed_out_script(script, pidfile))


@pytest.mark.asyncio
async def test_lifecycle_timeout_lets_a_term_trap_finish_inside_the_grace(
    lifecycle_env, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(
        lifecycle_scripts, "_TERM_GRACE_SECS", _TRAP_GRACE_SECS
    )  # flake-ok: input under test
    marker, ready = tmp_path / "marker", tmp_path / "ready"
    script = _script(_TRAP_STEP, marker=marker, ready=ready) + "\necho cleanup-done"
    try:
        result = await lifecycle_scripts.run_lifecycle_script(
            "demo-app", script, timeout=_SCRIPT_TIMEOUT_SECS  # flake-ok: input under test
        )
        assert result == {
            "output": f"script timed out after {_SCRIPT_TIMEOUT_SECS}s",
            "failed": True,
        }
        assert marker.exists()
    finally:
        _reap_announced(ready)


@pytest.mark.asyncio
async def test_kill_process_group_kills_a_step_that_ignores_sigterm(monkeypatch, tmp_path) -> None:
    pidfile = tmp_path / "step.pid"
    monkeypatch.setattr(
        registry, "_KILL_GRACE_PERIOD", _SHORT_GRACE_SECS
    )  # flake-ok: input under test
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-c",
        _script(_STEP, pidfile=pidfile) + "\necho cleanup-done",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
        cwd=str(tmp_path),
    )
    try:
        pid = await _announced_pid(pidfile)
        await registry._kill_process_group(proc)
        assert proc.returncode is not None
    except BaseException:
        _reap_announced(pidfile)
        with contextlib.suppress(OSError):
            platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)
        raise
    await _assert_step_gone(pid)


@pytest.mark.asyncio
async def test_kill_process_group_kills_a_background_step_after_bash_exited(
    monkeypatch, tmp_path
) -> None:
    pidfile = tmp_path / "step.pid"
    monkeypatch.setattr(
        registry, "_KILL_GRACE_PERIOD", _SHORT_GRACE_SECS
    )  # flake-ok: input under test
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-c",
        _script(_BACKGROUND_STEP, pidfile=pidfile),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
        cwd=str(tmp_path),
    )
    try:
        pid = await _announced_pid(pidfile)
        await async_wait_until(
            lambda: proc.returncode is not None, describe=lambda: "bash leader never exited"
        )
        await registry._kill_process_group(proc)
    except BaseException:
        _reap_announced(pidfile)
        with contextlib.suppress(OSError):
            platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)
        raise
    await _assert_step_gone(pid)
