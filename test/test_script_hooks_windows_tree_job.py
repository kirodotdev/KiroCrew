"""A Windows script hook runs in a tree Job, which a timeout or a cancel ends.

``taskkill /T`` follows parent links, so a child whose shell exited first
(``start /b``) is out of its reach, and once the shell has exited the runner has no
tree to kill at all. The hook's shell starts suspended in a tree Job, and a timeout
or a cancel after the shell exited ends that Job, which ends the child it left.
"""

from __future__ import annotations

import asyncio
import platform
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHook, run_script_hook
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_IS_WINDOWS = platform.system() == "Windows"

_SHELL_PID = UNALLOCATABLE_PID


def _hook(command: str) -> ScriptHook:
    return ScriptHook(
        id="tree-job",
        name="tree-job",
        event=HOOK_EVENT_USER_PROMPT_SUBMIT,
        command=command,
        timeout=FALLBACK_TIMEOUT_SECS,
        enabled=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_the_tree_job_ends_when_the_shell_already_exited(monkeypatch, stop):
    """Given the platform view the runner has on win32, the shell starts suspended
    and in a tree Job; a timeout or a cancel once the shell has exited ends that
    Job. Runs on every platform, so a POSIX CI catches a regression too."""
    from threading import get_ident

    import kiro_crew.hooks as hooks_mod

    loop_thread = get_ident()
    end_threads: list[int] = []
    win_suspended = 0x00000004  # winbase.h CREATE_SUSPENDED
    jobs_started: list[object] = []
    jobs_ended: list[int] = []
    trees_killed: list[int] = []

    class _Win32View:
        IS_WINDOWS = True
        IS_POSIX = False
        CREATE_SUSPENDED = win_suspended

        @staticmethod
        def start_in_tree_job(proc) -> None:
            jobs_started.append(proc)

        @staticmethod
        def _end_tree_job(pid: int) -> bool:
            end_threads.append(get_ident())
            jobs_ended.append(pid)
            return True

        @staticmethod
        async def kill_process_tree_async(pid: int, sig: int) -> bool:
            trees_killed.append(pid)
            return True

        def __getattr__(self, name):
            return getattr(platform_compat, name)

    monkeypatch.setattr(hooks_mod, "platform_compat", _Win32View())

    async def spawn_funnel(argv, *, env=None, **_kwargs):
        return list(argv), env, None

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", spawn_funnel)

    def _eof() -> asyncio.StreamReader:
        reader = asyncio.StreamReader()
        reader.feed_eof()
        return reader

    async def wait() -> int:
        return 0

    # ``start /b`` returned at once: the shell has exited, its child runs on.
    shell = SimpleNamespace(
        pid=_SHELL_PID, returncode=0, stdin=None, stdout=_eof(), stderr=_eof(), wait=wait
    )
    flags: list[int] = []

    async def fake_shell(cmd, **kwargs):
        flags.append(kwargs["creationflags"])
        return shell

    monkeypatch.setattr("asyncio.create_subprocess_shell", fake_shell)

    if stop == "timeout":

        async def timed_out(*_args):
            raise asyncio.TimeoutError

        monkeypatch.setattr(hooks_mod, "_communicate_capped", timed_out)
        result = await run_script_hook(_hook('start /b "" child.exe'), "ctx")
        assert result.error == f"Timed out after {FALLBACK_TIMEOUT_SECS}s"
    else:
        started = asyncio.Event()
        never = asyncio.Event()

        async def read_forever(*_args):
            started.set()
            await never.wait()

        monkeypatch.setattr(hooks_mod, "_communicate_capped", read_forever)
        run = asyncio.create_task(run_script_hook(_hook('start /b "" child.exe'), "ctx"))
        await asyncio.wait_for(started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run, timeout=FALLBACK_TIMEOUT_SECS)

    assert len(flags) == 1 and flags[0] & win_suspended
    assert jobs_started == [shell]
    assert trees_killed == []
    assert jobs_ended == [_SHELL_PID]
    assert len(end_threads) == 1 and end_threads[0] != loop_thread


def _sleeper(tmp_path: Path) -> str:
    """A ``start /b`` hook whose child writes its pid and sleeps far past the test."""
    script = tmp_path / "sleeper.py"
    script.write_text(
        "import os, sys, time\n"
        "with open(sys.argv[1], 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "time.sleep(3600)\n",
        encoding="utf-8",
    )
    pidfile = tmp_path / "child.pid"
    return f'start /b "" "{sys.executable}" -I -S "{script}" "{pidfile}"'


@pytest.mark.skipif(not _IS_WINDOWS, reason="a real cmd.exe start /b and a real tree Job")
@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_a_start_b_child_ends_with_the_hook_on_windows(tmp_path, monkeypatch, stop):
    """On a real Windows host ``start /b`` leaves a child whose shell exited, and
    a timeout or a cancel of the hook ends it."""
    import kiro_crew.hooks as hooks_mod

    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
    shells: list = []
    spawn_shell = asyncio.create_subprocess_shell

    async def recording_shell(*args, **kwargs):
        shells.append(await spawn_shell(*args, **kwargs))
        return shells[-1]

    monkeypatch.setattr("asyncio.create_subprocess_shell", recording_shell)
    reached = asyncio.Event()
    communicate = hooks_mod._communicate_capped

    async def until_stopped(*args):
        real = asyncio.ensure_future(communicate(*args))
        try:
            await reached.wait()
        finally:
            real.cancel()
            await asyncio.gather(real, return_exceptions=True)
        raise asyncio.TimeoutError

    monkeypatch.setattr(hooks_mod, "_communicate_capped", until_stopped)
    pidfile = tmp_path / "child.pid"
    run = asyncio.create_task(run_script_hook(_hook(_sleeper(tmp_path)), "ctx", cwd=str(tmp_path)))
    child = 0
    try:
        child = int(
            await async_wait_until(
                pidfile.read_text, ignoring=(FileNotFoundError, ValueError), off_loop=True
            )
        )
        # The shell has exited, so only the tree Job still reaches the child.
        await async_wait_until(lambda: shells and shells[0].returncode is not None)
        assert platform_compat.pid_exists(child)
        if stop == "cancel":
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run
        else:
            reached.set()
            assert (await run).error == f"Timed out after {FALLBACK_TIMEOUT_SECS}s"
        await async_wait_until(lambda: not platform_compat.pid_exists(child), off_loop=True)
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        if child and platform_compat.pid_exists(child):
            platform_compat.kill_pid(child, platform_compat.SIGKILL)
