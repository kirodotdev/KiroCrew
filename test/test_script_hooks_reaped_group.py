"""A timed-out or cancelled hook whose shell was already reaped: its group is killed by id.

The runner kills such a hook's process group by the reaped shell's pid. The spawn
shim's group anchor keeps that id from being handed to another group until the run
is over. A gateway that is pid 1 starts no anchor, so it sends no such kill.
"""

from __future__ import annotations

import asyncio
import os
import platform
import sys
from asyncio import base_subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHook, run_script_hook
from kiro_crew.shell_quoting import shell_quoted
from kiro_crew.testing.wait import async_wait_until, await_until

_IS_WINDOWS = platform.system() == "Windows"

pytestmark = pytest.mark.skipif(
    _IS_WINDOWS, reason="POSIX process groups; Windows ends trees by taskkill"
)


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    # As in test_script_hooks.py: run_script_hook imports wrap_argv at call time.
    _floor_monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))


@pytest.fixture
def spawned(monkeypatch) -> list:
    """The processes run_script_hook spawns, in order."""
    import kiro_crew.sandbox as sandbox_mod

    procs: list = []
    spawn = sandbox_mod.create_subprocess_limited

    async def recording_spawn(*argv, **kwargs):
        procs.append(await spawn(*argv, **kwargs))
        return procs[-1]

    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", recording_spawn)
    return procs


#: Only a backstop: a ``timeout`` case ends the run through ``deadline``.
_HOOK_TIMEOUT_SECS = 60

#: This interpreter by its absolute path: one process from fork to kill, so ``$!`` is the only
#: member a background payload adds to the hook's group. A ``sleep`` found on PATH may be a
#: wrapper that forks the real sleeper.
_SLEEPER = f"{shell_quoted(sys.executable)} -I -S -c 'import time; time.sleep(3600)'"


@pytest.fixture
def deadline(monkeypatch) -> asyncio.Event:
    """The run times out once this is set, as at ``wait_for``'s deadline."""
    import kiro_crew.hooks as hooks_mod

    reached = asyncio.Event()
    communicate = hooks_mod._communicate_capped

    async def until_deadline(*args):
        real = asyncio.ensure_future(communicate(*args))
        try:
            await reached.wait()
        finally:
            real.cancel()
            await asyncio.gather(real, return_exceptions=True)
        raise asyncio.TimeoutError

    monkeypatch.setattr(hooks_mod, "_communicate_capped", until_deadline)
    return reached


async def _stop(run: asyncio.Task, stop: str, deadline: asyncio.Event) -> None:
    if stop == "cancel":
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
    else:
        deadline.set()
        assert (await run).error == f"Timed out after {_HOOK_TIMEOUT_SECS}s"


def _hook(command: str, timeout: int) -> ScriptHook:
    return ScriptHook(
        id="bg-child",
        name="bg-child",
        event=HOOK_EVENT_USER_PROMPT_SUBMIT,
        command=command,
        timeout=timeout,
        enabled=True,
    )


def _running(pid: int) -> bool:
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is False


def _live_members(pgid: int) -> list[int] | None:
    """The group's members that have not exited, or None when they cannot be read."""
    if sys.platform == "darwin":
        procs = platform_compat.darwin_pgroup_members(pgid)
        return None if procs is None else [p.pid for p in procs if not p.zombie]
    members = platform_compat.linux_pgroup_members(pgid)
    return None if members is None else list(members)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_a_child_the_exited_shell_left_running_is_killed(
    tmp_path: Path, spawned: list, deadline: asyncio.Event, stop: str
):
    """``cmd &`` with no redirect: the shell exits at once and its child holds the
    output pipe, so the run ends only at its timeout or a cancel. Either one kills
    the child, though the shell that started it has already been reaped."""
    pidfile = tmp_path / "child.pid"
    # Far longer than the absence wait below, so only a kill ends it in time.
    hook = _hook(f"{_SLEEPER} & echo $! > {shell_quoted(pidfile)}", _HOOK_TIMEOUT_SECS)
    run = asyncio.create_task(run_script_hook(hook, "test-context", cwd=str(tmp_path)))
    child = 0
    try:
        # The loop has reaped the shell, so only its child is left in the group.
        await async_wait_until(lambda: spawned and spawned[0].returncode is not None)
        child = int(pidfile.read_text())
        await _stop(run, stop, deadline)
        await async_wait_until(lambda: not _running(child), off_loop=True)
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        if child and _running(child):
            os.kill(child, platform_compat.SIGKILL)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_a_child_is_killed_while_the_shells_reap_is_unpublished(
    tmp_path: Path, spawned: list, deadline: asyncio.Event, monkeypatch, stop: str
):
    """The loop reaps the shell, then runs a queued callback that publishes its exit,
    so for a while the shell is gone and its return code still reads None. A timeout
    or a cancel then still kills the child it left running. The shell's callback is
    held here until that kill, so the window stays open for as long as the run needs."""
    exited = base_subprocess.BaseSubprocessTransport._process_exited
    held: list = []
    shell_reaped = asyncio.Event()

    def hold_the_shells(transport, returncode):
        if shell_reaped.is_set():
            exited(transport, returncode)
            return
        held.append((transport, returncode))
        shell_reaped.set()

    def publish() -> None:
        if held:
            exited(*held.pop())

    kill_group = platform_compat.kill_process_group

    def kill_then_publish(*args, **kwargs):
        sent = kill_group(*args, **kwargs)
        # The timeout's drain waits on the exit this publishes.
        publish()
        return sent

    monkeypatch.setattr(base_subprocess.BaseSubprocessTransport, "_process_exited", hold_the_shells)
    monkeypatch.setattr(platform_compat, "kill_process_group", kill_then_publish)
    pidfile = tmp_path / "child.pid"
    hook = _hook(f"{_SLEEPER} & echo $! > {shell_quoted(pidfile)}", _HOOK_TIMEOUT_SECS)
    run = asyncio.create_task(run_script_hook(hook, "test-context", cwd=str(tmp_path)))
    child = 0
    try:
        await async_wait_until(lambda: shell_reaped.is_set() and spawned)
        child = int(
            await async_wait_until(pidfile.read_text, ignoring=(FileNotFoundError,), off_loop=True)
        )
        assert held[0][0].get_pid() == spawned[0].pid
        assert spawned[0].returncode is None
        await _stop(run, stop, deadline)
        await async_wait_until(lambda: not _running(child), off_loop=True)
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        publish()
        if child and _running(child):
            os.kill(child, platform_compat.SIGKILL)


@pytest.mark.asyncio
async def test_a_cancel_before_the_hooks_process_exists_starts_no_hook(tmp_path: Path, monkeypatch):
    """A cancel that lands while the spawn has not yet started the hook's process
    (its PATH search, or its retry while the launcher interpreter is rebuilt) starts
    no hook. The spawn is held there until the cancel."""
    import kiro_crew.sandbox as sandbox_mod

    spawn = sandbox_mod.create_subprocess_limited
    entered = asyncio.Event()
    release = asyncio.Event()
    went_on: list = []

    async def held_spawn(*argv, **kwargs):
        entered.set()
        await release.wait()
        went_on.append(argv)
        return await spawn(*argv, **kwargs)

    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", held_spawn)
    run = asyncio.create_task(
        run_script_hook(_hook("true", _HOOK_TIMEOUT_SECS), "test-context", cwd=str(tmp_path))
    )
    try:
        await await_until(entered, what="the hook's spawn")
        run.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await run
        assert went_on == []
    finally:
        release.set()
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_a_reaped_shells_group_id_stays_held_until_the_run_is_over(
    tmp_path: Path, spawned: list, deadline: asyncio.Event, stop: str
):
    """A child that left the group (``setsid``) holds the output pipe once the shell is
    reaped, so none of the hook's own processes is left in its group while the run
    waits. The group's id must still be held then, so the kill by that id cannot reach
    a group it was handed on to, by a process that carries none of the hook's
    arguments (process sweeps match on them), and that process must be gone once the
    run has returned. The child itself left the group, so it is not the runner's to
    kill."""
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "escape.py"
    # The helper lives only while this file exists, an hour at most.
    hold = tmp_path / "hold"
    hold.touch()
    script.write_text(
        "import os, sys, time\n"
        "os.setsid()\n"
        "end = time.monotonic() + 3600\n"
        "while os.path.exists(sys.argv[1]) and time.monotonic() < end:\n"
        "    time.sleep(0.1)\n",
        encoding="utf-8",
    )
    hook = _hook(
        f"{shell_quoted(sys.executable)} {shell_quoted(script)} {shell_quoted(hold)} & "
        f"echo $! > {shell_quoted(pidfile)}",
        _HOOK_TIMEOUT_SECS,
    )

    def left_its_group(pid: int) -> bool:
        try:
            return os.getpgid(pid) == pid
        except ProcessLookupError:
            return False

    run = asyncio.create_task(run_script_hook(hook, "test-context", cwd=str(tmp_path)))
    child = 0
    try:
        await async_wait_until(lambda: spawned and spawned[0].returncode is not None)
        child = int(pidfile.read_text())
        await async_wait_until(lambda: left_its_group(child), off_loop=True)
        group = spawned[0].pid
        assert platform_compat.pgroup_exists(group)

        def held_by_none_of_the_hook() -> bool:
            argvs = [platform_compat.process_argv(pid) or [] for pid in _live_members(group) or []]
            return bool(argvs) and not [argv for argv in argvs if str(script) in " ".join(argv)]

        await async_wait_until(held_by_none_of_the_hook, off_loop=True)
        await _stop(run, stop, deadline)
        # Exited, not reaped: the host's init reaps the reparented anchor in its own time.
        await async_wait_until(lambda: _live_members(group) == [], off_loop=True)
        assert _running(child)
    finally:
        try:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
            if child and _running(child):
                os.kill(child, platform_compat.SIGKILL)
        finally:
            hold.unlink(missing_ok=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_no_kill_by_the_reaped_shells_id_once_its_anchor_is_gone(
    tmp_path: Path, spawned: list, deadline: asyncio.Event, monkeypatch, stop: str
):
    """The kill by the reaped shell's pid is sent only while the anchor holds that id.
    With the anchor gone, nothing proves the id still names the hook's group, so no
    kill is sent by it, though a child of the hook is still in that group here."""
    pidfile = tmp_path / "child.pid"
    hook = _hook(f"{_SLEEPER} & echo $! > {shell_quoted(pidfile)}", _HOOK_TIMEOUT_SECS)
    run = asyncio.create_task(run_script_hook(hook, "test-context", cwd=str(tmp_path)))
    child = 0
    kills: list = []
    try:
        await async_wait_until(lambda: spawned and spawned[0].returncode is not None)
        child = int(pidfile.read_text())
        group = spawned[0].pid
        await async_wait_until(lambda: len(_live_members(group) or []) == 2, off_loop=True)
        (anchor,) = set(_live_members(group) or []) - {child}
        os.kill(anchor, platform_compat.SIGKILL)
        await async_wait_until(lambda: _live_members(group) == [child], off_loop=True)
        monkeypatch.setattr(
            platform_compat, "kill_process_group", lambda *args, **kwargs: kills.append(args)
        )
        await _stop(run, stop, deadline)
        assert kills == []
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        if child and _running(child):
            os.kill(child, platform_compat.SIGKILL)


@pytest.mark.asyncio
async def test_a_gateway_running_as_pid_1_starts_no_group_anchor(tmp_path: Path, monkeypatch):
    """The anchor outlives the hook's shell, so a gateway that is pid 1 adopts it, and
    that gateway reaps only the children it started. It starts no anchor, and a hook
    that ends on its own still succeeds."""
    import kiro_crew.hooks as hooks_mod
    import kiro_crew.sandbox as sandbox_mod

    # run_script_hook runs on the facade's globals (``_facade_compose``), so its os is this.
    monkeypatch.setattr(hooks_mod, "os", SimpleNamespace(**{**vars(os), "getpid": lambda: 1}))
    anchors: list = []
    spawn = sandbox_mod.create_subprocess_limited

    async def recording_spawn(*argv, **kwargs):
        anchors.append(kwargs.get("group_anchor_fd"))
        return await spawn(*argv, **kwargs)

    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", recording_spawn)
    hook = _hook("echo ok", _HOOK_TIMEOUT_SECS)
    result = await run_script_hook(hook, "test-context", cwd=str(tmp_path))
    assert anchors == [None]
    assert (result.exit_code, result.stdout, result.error) == (0, "ok", "")
