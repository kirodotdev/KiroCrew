"""The shell commands an agent engine runs for a tool call, and their end when it dies.

An engine runs each shell command in a session of its own (KAS spawns it
``detached``), so it can stop the command's whole group when a turn is
cancelled. That same choice hides the command from the runtime's teardown:
a signal to the root's group misses it, and the walk from the root stops
finding it the moment the engine dies and the command is reparented. With a
dead engine nothing is left to stop it, so the command keeps running while
Stop reports the turn stopped, and a recovered turn can start the same work
beside it (#61186).

So the runtime records each such command while the engine is alive, and ends
the ones still running once it sees the engine die. A command is a
descendant of the root that leads its own session and whose parent writes
to the root's own stdout, which is the engine's ACP pipe. That parent test
is what keeps everything else out: an MCP server's stdout is its own pipe,
so a workflow runner a server detaches is never recorded
(``runtime-ownership.md``, rule 7), and a job a command itself detached has
the command's shell as its parent.

The end signals the command's process group, each member vouched by this
spawn's ``KIROCREW_SPAWN_INSTANCE`` and pinned by its start id
(:func:`session_pid.signal_orphaned_spawn_group`), and only while the
command's own leader is still the process recorded. A command that has
already finished is not ended, nor is anything it left behind. Linux only,
as the vouch is.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from kiro_crew import platform_compat
from kiro_crew.acp.runtime_process_tree import _get_child_pids
from kiro_crew.executors import subprocess_executor
from kiro_crew.session_pid import group_vouching_available, signal_orphaned_spawn_group

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

_UPDATE_METHODS = frozenset({"session/update", "_kiro.dev/session/update"})
_TOOL_UPDATES = frozenset({"tool_call", "tool_call_update"})

#: The engine announces a call before it spawns the command, so the tree is
#: read once at the frame and once again this long after it.
_FOLLOW_UP_SECS = 1.0

#: How long a signalled command gets to exit before the SIGKILL.
_TERM_GRACE_SECS = 2.0
_EXIT_POLL_SECS = 0.05


def is_tool_call_frame(data: Mapping[str, Any]) -> bool:
    """Whether *data* is a ``session/update`` that starts or advances a tool call."""
    # Every field is the engine's to send as any JSON value, and an unhashable
    # one must not raise inside the reader.
    method = data.get("method")
    if not isinstance(method, str) or method not in _UPDATE_METHODS:
        return False
    params = data.get("params")
    update = params.get("update") if isinstance(params, dict) else None
    kind = update.get("sessionUpdate") if isinstance(update, dict) else None
    return isinstance(kind, str) and kind in _TOOL_UPDATES


def _stdout_pipe(pid: int) -> str | None:
    """``pipe:[inode]`` that *pid*'s stdout writes to, or None."""
    try:
        link = os.readlink(Path("/proc") / str(pid) / "fd" / "1")
    except OSError:
        return None
    return link if link.startswith("pipe:") else None


def find_tool_commands(root: int) -> dict[int, str]:
    """``pid -> start id`` of each command the engine under *root* is running.

    The caller proves *root* is still its process on both sides of the call.
    Linux only: the session and the pipe come from ``/proc``.
    """
    if not platform_compat.IS_LINUX:
        return {}
    pipe = _stdout_pipe(root)
    root_stat = platform_compat.read_proc_stat(root)
    if pipe is None or root_stat is None or root_stat.session is None:
        return {}
    found: dict[int, str] = {}
    for pid in _get_child_pids(root):
        stat = platform_compat.read_proc_stat(pid)
        if stat is None or stat.session != pid or pid == root_stat.session:
            continue
        if stat.start_ticks is None or stat.ppid is None or _stdout_pipe(stat.ppid) != pipe:
            continue
        # The parent read is a window: a pid that changed hands in it is dropped.
        start = str(stat.start_ticks)
        if platform_compat.get_process_start_id(pid) == start:
            found[pid] = start
    return found


def _still_running(commands: Mapping[int, str]) -> dict[int, str]:
    """The entries of *commands* whose leader is still the process recorded, not a zombie."""
    running: dict[int, str] = {}
    for pid, start in commands.items():
        stat = platform_compat.read_proc_stat(pid)
        if stat is not None and str(stat.start_ticks) == start and stat.state not in ("Z", "X"):
            running[pid] = start
    return running


def _group_left(pgid: int, members: Mapping[int, str | None]) -> dict[int, str | None]:
    """The *members* of group *pgid* still running under the same start id."""
    live = platform_compat.linux_pgroup_members(pgid) or {}
    return {
        pid: start
        for pid, start in members.items()
        if pid in live and start is not None and str(live[pid]) == start
    }


def end_tool_commands_sync(commands: Mapping[int, str], instance: str) -> dict[int, str]:
    """SIGTERM, then SIGKILL, the groups of the *commands* still running.

    Returns the commands whose leader is still running afterwards. A host
    that cannot vouch a group signals nothing and returns every running one.
    """
    running = _still_running(commands)
    if not running or not group_vouching_available() or not instance:
        return running
    signalled: dict[int, dict[int, str | None]] = {}
    for pid in running:
        _vouched, reached = signal_orphaned_spawn_group(
            pid, platform_compat.SIGTERM, instance, pinned_only=True
        )
        if reached:
            signalled[pid] = reached
    deadline = time.monotonic() + _TERM_GRACE_SECS
    while time.monotonic() < deadline:
        if not any(_group_left(pid, members) for pid, members in signalled.items()):
            break
        time.sleep(_EXIT_POLL_SECS)
    for pid, members in signalled.items():
        if _group_left(pid, members):
            signal_orphaned_spawn_group(
                pid, platform_compat.SIGKILL, instance, expected=members, pinned_only=True
            )
    return _still_running(running)


async def _capture(runtime: AcpRuntime) -> None:
    """Add the commands the engine runs now to the record, under the root's identity."""
    pid = runtime._pid  # pid-owner-ok: the runtime reads its own root
    if pid is None or not runtime._root_identity_holds():
        return
    loop = asyncio.get_running_loop()
    found = await loop.run_in_executor(subprocess_executor(), find_tool_commands, pid)
    # The identity holds for the same number, so the walk was this root's.
    if not runtime._root_identity_holds():
        return
    kept = await loop.run_in_executor(
        subprocess_executor(), _still_running, dict(getattr(runtime, "_tool_commands", {}))
    )
    runtime._tool_commands = {**kept, **found}


async def _scan(runtime: AcpRuntime) -> None:
    """Read the tree at a tool frame and once more after it, while frames keep coming."""
    try:
        while True:
            runtime._tool_command_rescan = False
            await _capture(runtime)
            await asyncio.sleep(_FOLLOW_UP_SECS)
            await _capture(runtime)
            if not getattr(runtime, "_tool_command_rescan", False):
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("AcpRuntime: tool command scan failed", exc_info=True)


def note_tool_call(runtime: AcpRuntime) -> None:
    """Record the commands a tool call starts. Never waits; one scan at a time."""
    if not platform_compat.IS_LINUX:
        return
    task = getattr(runtime, "_tool_command_scan", None)
    if task is not None and not task.done():
        runtime._tool_command_rescan = True
        return
    runtime._tool_command_scan = asyncio.ensure_future(_scan(runtime))


async def _stop_scan(runtime: AcpRuntime) -> None:
    task = getattr(runtime, "_tool_command_scan", None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def drop_tool_commands(runtime: AcpRuntime) -> None:
    """Stop recording and forget the record: the process it describes is gone."""
    await _stop_scan(runtime)
    runtime._tool_commands = {}


async def end_tool_commands(runtime: AcpRuntime, root: int, instance: str) -> None:
    """End the recorded commands still running once the engine under *root* is gone.

    Called only on a death the runtime observed, never on a kill of a live
    engine, so a teardown it chose leaves the engine's own cleanup alone.
    """
    await _stop_scan(runtime)
    commands = dict(getattr(runtime, "_tool_commands", {}))
    if not commands:
        return
    loop = asyncio.get_running_loop()
    try:
        left = await loop.run_in_executor(
            subprocess_executor(),
            functools.partial(end_tool_commands_sync, commands, instance),
        )
    except Exception:
        logger.warning(
            "AcpRuntime: could not end the shell commands of root PID %d",
            root,
            exc_info=True,
        )
        return
    runtime._tool_commands = left
    ended = sorted(set(commands) - set(left))
    if ended:
        logger.warning(
            "AcpRuntime: the engine of root PID %d died; ended %d shell command(s) it "
            "left running: %s",
            root,
            len(ended),
            ended,
        )
    if left:
        logger.warning(
            "AcpRuntime: %d shell command(s) of the dead engine of root PID %d are "
            "still running: %s",
            len(left),
            root,
            sorted(left),
        )
