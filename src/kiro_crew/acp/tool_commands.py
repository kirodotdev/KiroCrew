"""The shell commands an agent engine runs for a tool call, and their end when it dies.

An engine runs each shell command in a session of its own (KAS spawns it
``detached``, and so does opencode behind ``AcpClient``), so it can stop the
command's whole group when a turn is cancelled. That same choice hides the command from the runtime's teardown:
a signal to the root's group misses it, and the walk from the root stops
finding it the moment the engine dies and the command is reparented. With a
dead engine nothing is left to stop it, so the command keeps running while
Stop reports the turn stopped, and a recovered turn can start the same work
beside it.

So the client (``AcpRuntime``, or ``AcpClient`` through
``client_tool_commands``) records each such command while the engine is alive,
and ends the ones still running once it sees the engine die. A command is a
descendant of the root that leads its own session and whose parent writes
to the root's own stdout, which is the engine's ACP pipe. That parent test
is what keeps everything else out: an MCP server's stdout is its own pipe,
so a workflow runner a server detaches is never recorded
(``runtime-ownership.md``, rule 7), and a job a command itself detached has
the command's shell as its parent.

shortcut: an adapter that runs its engine as a child on a pipe of its own
(pi behind ``pi-acp``, Claude Code behind ``claude-agent-acp``) gives the
command a parent that writes to that pipe, not the ACP one, so its commands
are not recorded. Telling that engine from an MCP server needs the adapter
to name its engine's pid; upgrade when one does.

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
from typing import TYPE_CHECKING, Any, Mapping, Union

from kiro_crew import platform_compat
from kiro_crew.acp.runtime_process_tree import _get_child_pids
from kiro_crew.executors import subprocess_executor
from kiro_crew.session_pid import group_vouching_available, signal_orphaned_spawn_group

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.runtime import AcpRuntime

    #: Either client owns one engine root and carries the record on itself.
    ToolCommandHost = Union[AcpRuntime, AcpClient]

logger = logging.getLogger("kiro_crew.acp.runtime")

_UPDATE_METHODS = frozenset({"session/update", "_kiro.dev/session/update"})

#: The engine announces a call before it spawns the command, so the tree is
#: read at the frame and again after each of these delays. shortcut: a command
#: spawned and orphaned inside one gap is not recorded; closing that needs the
#: engine to report the pid it spawned, which ACP does not carry today.
_FOLLOW_UPS_SECS = (0.1, 0.4, 1.5)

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
    if kind == "tool_call":
        return True
    # An update that only streams output starts nothing: a status change can
    # (an approved call goes ``in_progress``), so only that one is read.
    return kind == "tool_call_update" and isinstance(update, dict) and "status" in update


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
    """The entries of *commands* whose leader is still the process recorded, not a zombie.

    A record that cannot be read while the pid still answers is kept: an unread
    leader is unresolved, never proof that it ended.
    """
    running: dict[int, str] = {}
    for pid, start in commands.items():
        stat = platform_compat.read_proc_stat(pid)
        if stat is None:
            if platform_compat.pid_exists(pid):
                running[pid] = start
        elif str(stat.start_ticks) == start and stat.state not in ("Z", "X"):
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


def _session_groups(leader: int) -> list[int]:
    """Every process group in *leader*'s session, its own first.

    A command can split its work into groups of its own (``timeout`` does), and
    they stay in the command's session. The kernel does not reuse a leader's pid
    while its session has members, so the session id names this command's.
    """
    groups = [leader]
    for member in platform_compat.linux_session_members(leader) or {}:
        stat = platform_compat.read_proc_stat(member)
        if stat is not None and stat.pgrp is not None and stat.pgrp not in groups:
            groups.append(stat.pgrp)
    return groups


def end_tool_commands_sync(
    commands: Mapping[int, str], instance: str
) -> tuple[list[int], dict[int, str]]:
    """SIGTERM, then SIGKILL, the groups of the *commands* still running.

    Returns ``(ended, left)``: the leaders this call signalled whose session is
    empty now, and ``pid -> start id`` of what still runs: a leader, or any
    member left in a command's session. A command already
    finished at entry is in neither. A host that cannot vouch a group signals
    nothing and returns every running command as left.
    """
    running = _still_running(commands)
    if not running or not group_vouching_available() or not instance:
        return [], running
    # Keyed by process group; the leader's own group is its pid.
    signalled: dict[int, dict[int, str | None]] = {}
    leaders: dict[int, int] = {}
    for pid in running:
        for pgid in _session_groups(pid):
            _vouched, reached = signal_orphaned_spawn_group(
                pgid, platform_compat.SIGTERM, instance, pinned_only=True
            )
            if reached:
                signalled[pgid] = reached
                leaders[pgid] = pid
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
    left = _still_running(running)
    ended = sorted({pid for pid in leaders.values() if pid not in left})
    # A member the vouch could not reach (one started with a clean environment)
    # can outlive its leader. It is not signalled, but it is not gone either.
    for pid in running:
        for member, start in (platform_compat.linux_session_members(pid) or {}).items():
            if start is not None:
                left.setdefault(member, str(start))
    return [pid for pid in ended if pid not in left], left


def _read_commands(root: int, record: Mapping[int, str]) -> tuple[dict[int, str], dict[int, str]]:
    """``(kept, found)``: the recorded commands still running, then the ones running now."""
    return _still_running(record), find_tool_commands(root)


async def _woken(runtime: ToolCommandHost, delay: float) -> bool:
    """Wait *delay*; True as soon as a new tool frame arrives instead."""
    wake = _wake_event(runtime)
    try:
        await asyncio.wait_for(wake.wait(), delay)
    except asyncio.TimeoutError:
        return False
    wake.clear()
    return True


def _wake_event(runtime: ToolCommandHost) -> asyncio.Event:
    wake = getattr(runtime, "_tool_command_wake", None)
    if wake is None:
        wake = runtime._tool_command_wake = asyncio.Event()
    return wake


async def _capture(runtime: ToolCommandHost) -> None:
    """Add the commands the engine runs now to the record, under the root's identity."""
    pid = runtime._pid  # pid-owner-ok: the runtime reads its own root
    if pid is None or not runtime._root_identity_holds():
        return
    record = dict(getattr(runtime, "_tool_commands", {}))
    kept, found = await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), _read_commands, pid, record
    )
    # The identity holds for the same number, so the walk was this root's. Published
    # with no await in between, so a cancel cannot drop a command already found.
    if runtime._root_identity_holds():
        runtime._tool_commands = {**kept, **found}


async def _scan(runtime: ToolCommandHost) -> None:
    """Read the tree at a tool frame and at each follow-up, while frames keep coming."""
    try:
        restart = True
        while restart:
            restart = False
            _wake_event(runtime).clear()
            await _capture(runtime)
            for delay in _FOLLOW_UPS_SECS:
                # A new frame reads the tree at once and starts the follow-ups again.
                if await _woken(runtime, delay):
                    restart = True
                    break
                await _capture(runtime)
            # A frame that arrived during the last capture is read too.
            restart = restart or _wake_event(runtime).is_set()
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("%s: tool command scan failed", type(runtime).__name__, exc_info=True)


def note_tool_call(runtime: ToolCommandHost) -> None:
    """Record the commands a tool call starts. Never waits; one scan at a time."""
    if not platform_compat.IS_LINUX:
        return
    task = getattr(runtime, "_tool_command_scan", None)
    if task is not None and not task.done():
        _wake_event(runtime).set()
        return
    runtime._tool_command_scan = asyncio.ensure_future(_scan(runtime))


async def _stop_scan(runtime: ToolCommandHost) -> None:
    task = getattr(runtime, "_tool_command_scan", None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def drop_tool_commands(runtime: ToolCommandHost) -> None:
    """Stop recording and forget the record: the process it describes is gone."""
    await _stop_scan(runtime)
    runtime._tool_commands = {}


async def _end(runtime: ToolCommandHost, root: int, instance: str) -> list[int]:
    await _stop_scan(runtime)
    commands = dict(getattr(runtime, "_tool_commands", {}))
    if not commands:
        return []
    loop = asyncio.get_running_loop()
    try:
        ended, left = await loop.run_in_executor(
            subprocess_executor(),
            functools.partial(end_tool_commands_sync, commands, instance),
        )
    except Exception:
        logger.warning(
            "%s: could not end the shell commands of root PID %d",
            type(runtime).__name__,
            root,
            exc_info=True,
        )
        return list(commands)
    runtime._tool_commands = left
    if ended:
        logger.warning(
            "%s: the engine of root PID %d is gone; ended %d shell command(s) "
            "it left running: %s",
            type(runtime).__name__,
            root,
            len(ended),
            ended,
        )
    if left:
        logger.warning(
            "%s: %d shell command(s) of the gone engine of root PID %d are still running: %s",
            type(runtime).__name__,
            len(left),
            root,
            sorted(left),
        )
    return sorted(left)


async def end_tool_commands(runtime: ToolCommandHost, root: int, instance: str) -> list[int]:
    """End the recorded commands still running once the engine under *root* is gone.

    Returns the pids of the recorded commands still running afterwards. The
    reader's EOF path, the exit watcher and a kill can all ask; they share one
    pass, so a command is signalled once, and a kill that cancels the reader
    does not cut the pass short. A teardown of a live engine that went down on
    its SIGTERM does not call this: that engine ran its own cleanup.
    """
    task = getattr(runtime, "_tool_command_end", None)
    if task is None or task.done():
        task = asyncio.ensure_future(_end(runtime, root, instance))
        runtime._tool_command_end = task
    return list(await asyncio.shield(task))
