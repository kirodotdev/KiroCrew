"""No command of a stuck engine reaches its next step when the engine is ended.

``echo begin; sleep 100; echo end`` was running when its engine froze, and ``end`` was
written the moment the engine was ended. KAS runs a command as ``bash -c`` in a session of
its own, so no signal to the engine's group reaches it: the chat's teardown ended what was
left one pid at a time, the innermost first (``_kill_escaped_children``), and the shell went
on to its next step before its own turn came. The shells here are real and stand that way,
in a group of their own, or in the engine's, where the kill's SIGTERM did the same.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import shutil
import signal
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest
from test_engine_stuck_fabric import (  # noqa: F401  (fixtures)
    _A,
    _B,
    _both_chats,
    _dead,
    _prompt,
    engine,
    lease_table,
    quick,
)

from kiro_crew import (
    _process_group_supervisor,
    platform_compat,
    platform_compat_tree_end,
    runtime_death,
)
from kiro_crew.acp import tool_commands
from kiro_crew.acp.client import _capture_child_records, _get_child_pids, _kill_escaped_children
from kiro_crew.acp.liveness import InFlightToolTracker, ToolCallState
from kiro_crew.agent_sdk.cut_commands_fabric import at_death, note_death
from kiro_crew.dashboard.cut_commands_fabric import _any_left
from kiro_crew.testing.wait import async_wait_until, finished

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shells and signals")
pytestmark = pytest.mark.xdist_group("engine_stuck_kill")

#: How a shell stands to the engine's process group.
_WHERE = {
    "own session": {"start_new_session": True},  # as KAS starts one
    "own group": {"preexec_fn": "os.setpgrp"},
    "same group": {},
}
_STEPS = {
    ";": "sleep 300; echo end >> F",
    "&&": "sleep 300 && echo end >> F",
    "||": "sleep 300 || echo end >> F",
    "set -m": "set -m; sleep 300; echo end >> F",
    "nested": "setsid -w bash -c 'sleep 300; echo end >> F'; echo end >> F",
}


def _starter(where: str, script: str, count: int = 1) -> str:
    """The engine's first lines: start *count* shells."""
    options = ", ".join(f"{k}={v}" for k, v in _WHERE[where].items())
    return (
        "import os, subprocess\n"
        f"for _ in range({count}):\n"
        f"    subprocess.Popen(['bash', '-c', {script!r}], {options})\n"
    )


@contextlib.contextmanager
def _busy_gateway() -> Iterator[None]:
    """Another thread that wants the interpreter, as a gateway recovering its chats has: it
    widens the gap between two signals of one loop from microseconds to milliseconds."""
    done = threading.Event()

    def spin() -> None:
        while not done.is_set():
            sum(range(200))

    thread = threading.Thread(target=spin)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def _sleeping(root: int) -> int:
    """How many commands under *root* reached their long step."""
    return sum(platform_compat.linux_process_name(pid) == "sleep" for pid in _get_child_pids(root))


@pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("setsid"), reason="reads /proc, needs setsid"
)
@pytest.mark.asyncio
@pytest.mark.parametrize("where", list(_WHERE))
@pytest.mark.parametrize("steps", list(_STEPS))
async def test_no_shell_runs_its_next_step(
    engine, lease_table, tmp_path, where, steps  # noqa: F811
):
    await _end_a_stuck_engine(engine, lease_table, tmp_path, where, steps)


@pytest.mark.skipif(sys.platform != "linux", reason="every other host has no pidfd at all")
@pytest.mark.asyncio
@pytest.mark.parametrize("where", list(_WHERE))
async def test_a_kernel_with_no_pidfd_ends_it_the_same_way(
    engine, lease_table, tmp_path, monkeypatch, where  # noqa: F811
):
    """Linux before 5.3, and a container whose seccomp profile refuses the call."""

    def refused(_pid: int) -> int:
        raise OSError(errno.ENOSYS, "Function not implemented")

    monkeypatch.setattr(_process_group_supervisor, "_pidfd_open", refused)
    await _end_a_stuck_engine(engine, lease_table, tmp_path, where, ";")


async def _end_a_stuck_engine(engine, lease_table, tmp_path, where, steps):  # noqa: F811
    log, shells = tmp_path / "log", 3
    script = f"echo begin >> {log}; " + _STEPS[steps].replace("F", str(log))
    if where == "same group":
        script = "trap : TERM HUP; " + script  # it outlives a SIGTERM, its sleep does not
    rt = await engine(prelude=_starter(where, script, shells))
    child = rt._process
    await _both_chats(lease_table, rt)
    await async_wait_until(lambda: _sleeping(child.pid) == shells)
    under = _get_child_pids(child.pid)
    records = _capture_child_records(under)
    os.kill(child.pid, signal.SIGSTOP)
    try:
        await _prompt(rt, "sid-a")
        await _dead(rt)
        if where != "same group":
            # What a chat's own teardown does as soon as it hears of the death.
            with contextlib.suppress(ProcessLookupError):
                await platform_compat.kill_process_tree_async(child.pid, platform_compat.SIGKILL)
            with _busy_gateway():
                await asyncio.to_thread(_kill_escaped_children, records)
        await finished(child.wait(), "the engine ends")
        await async_wait_until(lambda: not any(_runs(pid) for pid in under))
    finally:
        for pid in filter(_runs, under):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    assert log.read_text().split() == ["begin"] * shells


def _runs(pid: int) -> bool:
    stat = platform_compat.read_proc_stat(pid)
    if stat is None:  # gone, or unreadable: a process that ends during the read is gone
        return platform_compat.pid_exists(pid)
    return stat.state not in ("Z", "X")


@posix_only
@pytest.mark.asyncio
async def test_a_job_left_in_the_session_is_ended_with_it(
    engine, lease_table, tmp_path  # noqa: F811
):
    """Its own shell exited, so it hangs under no process of the tree."""
    log = tmp_path / "log"
    script = f"(echo begin >> {log}; sleep 300; echo end >> {log}) & echo $! > {log}.pid"
    rt = await engine(prelude=_starter("same group", script))
    child = rt._process
    await async_wait_until(lambda: log.exists() and Path(f"{log}.pid").exists())
    os.kill(child.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-a")
    await _dead(rt)
    await finished(child.wait(), "the engine ends")
    pid = int(Path(f"{log}.pid").read_text())
    await async_wait_until(lambda: not _runs(pid))
    assert log.read_text().split() == ["begin"]


@posix_only
@pytest.mark.asyncio
async def test_a_pid_that_names_another_process_is_not_touched(engine, lease_table):  # noqa: F811
    rt = await engine()
    frozen = platform_compat_tree_end.freeze_tree(rt.pid, "0-not-its-start")
    assert frozen.members == [] and frozen.end() == 0
    assert await finished(rt._send_and_await("hello", {}), "it runs on") == {}
    stranger = platform_compat_tree_end.FrozenTree([(rt.pid, "0-not-its-start")])
    assert stranger.end() == 0 and rt._process.returncode is None


@posix_only
@pytest.mark.asyncio
async def test_a_kill_the_gate_refuses_ends_nothing(engine, lease_table, monkeypatch):  # noqa: F811
    from kiro_crew.acp import engine_stuck_fabric as stuck

    ended: list[int] = []
    monkeypatch.setattr(stuck, "authorize_runtime_kill", lambda *a, **k: False)
    monkeypatch.setattr(
        platform_compat_tree_end.FrozenTree, "end", lambda self: ended.append(1) or 0
    )
    rt = await engine()
    os.kill(rt.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-a")
    await _dead(rt)
    assert ended == []


@pytest.mark.skipif(sys.platform != "win32", reason="NtSuspendProcess")
@pytest.mark.asyncio
async def test_a_windows_tree_is_suspended_whole(engine, tmp_path):  # noqa: F811
    from kiro_crew.platform_compat_stopped import process_is_stopped

    log = tmp_path / "log"
    inner = f"import time; open({str(log)!r}, 'a').write('begin'); time.sleep(300)"
    # A Python that shares the pipe the engine is reading waits for that read as it starts.
    rt = await engine(
        prelude="import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {inner!r}],"
        " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)\n"
    )
    await async_wait_until(lambda: log.exists())
    with platform_compat.windows_lineage_tree_pids(rt.pid) as tree:
        members = set(tree or ())
    try:
        assert len(members) >= 2
        platform_compat_tree_end.freeze_tree(rt.pid, rt._start_time)
        # A thread inside a blocking read stops as the read returns, before it runs again.
        rt._process.stdin.write(b"\n")
        await async_wait_until(lambda: all(process_is_stopped(pid) for pid in members))
    finally:  # the fixture ends the engine alone, and nothing resumes what it ran
        for pid in members - {rt.pid}:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)


@pytest.mark.skipif(sys.platform != "linux", reason="an engine's commands are recorded there")
@pytest.mark.asyncio
@pytest.mark.parametrize("recorded", [True, False], ids=["persistent", "incognito"])
async def test_every_chat_can_be_told_which_command_was_cut(
    engine, lease_table, monkeypatch, recorded  # noqa: F811
):
    """A chat that keeps no record of its turns too: what names the command is its process."""
    monkeypatch.setenv("KIRO_SESSION_ID", "sid-a")
    runtime_death.subscribe(note_death)
    rt = await engine(prelude=_starter("own session", "sleep 300; echo end"))
    rt.recording_allowed = recorded
    await async_wait_until(lambda: _sleeping(rt.pid) == 1)
    await tool_commands._capture(rt, False)
    [command] = rt._tool_commands
    calls = InFlightToolTracker()
    now = platform_compat.boottime_now()
    calls.dispatch("call-1", ToolCallState(is_shell=True, dispatch_boot_ts=now))
    calls.dispatch("read-1", ToolCallState(is_shell=False, dispatch_boot_ts=now))
    chat = SimpleNamespace(_runtime=rt, _session_id="sid-a", _tool_tracker=calls)
    os.kill(rt.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-a")
    await _dead(rt)
    assert at_death(SimpleNamespace(_handle=chat)) == (["call-1"], [command])
    await async_wait_until(lambda: not _any_left({command}), off_loop=True)
