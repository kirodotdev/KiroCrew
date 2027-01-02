"""The shell commands an agent engine runs for a tool call, and their end when it dies.

An engine runs each shell command in a session of its own (KAS spawns it
``detached``), so it can stop the command's whole group when a turn is
cancelled. That same choice hides the command from the runtime's teardown:
a signal to the root's group misses it, and the walk from the root stops
finding it the moment the engine dies and the command is reparented. With a
dead engine nothing is left to stop it, so the command keeps running while
Stop reports the turn stopped, and a recovered turn can start the same work
beside it.

So the runtime records each such command while the engine is alive, and ends
the ones still running once it sees the engine die. A command is a
descendant of the root that leads its own session and whose parent writes
to the root's own stdout, which is the engine's ACP pipe. That parent test
is what keeps everything else out: an MCP server's stdout is its own pipe,
so a workflow runner a server detaches is never recorded
(``runtime-ownership.md``, rule 7), and a job a command itself detached has
the command's shell as its parent.

Once a background job says it runs, the commands found are marked, so that the kernel's
out-of-memory killer takes them before the engine (:func:`prefer_for_oom`).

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
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Collection, Mapping

from kiro_crew import platform_compat
from kiro_crew.acp.kas_background_jobs import METHOD_JOB_UPDATE
from kiro_crew.acp.runtime_process_tree import _direct_children, _get_child_pids
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors import subprocess_executor
from kiro_crew.session_pid import group_vouching_available, signal_orphaned_spawn_group

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

_UPDATE_METHODS = frozenset({"session/update", "_kiro.dev/session/update"})

#: How long after a tool frame the tree is read. The engine announces a call before it
#: spawns the command, so a read at the frame itself finds nothing of that call, while it
#: slows the answer to the call's own permission request. The frames that arrive
#: meanwhile share the read. A job that says it runs is read at once.
_SETTLE_SECS = 0.1

#: When the tree is read again, each counted from the read before it. shortcut: a command
#: spawned and orphaned between two reads is not recorded; closing that needs the
#: engine to report the pid it spawned, which ACP does not carry today.
_FOLLOW_UPS_SECS = (0.4, 1.5)

#: How many trees are read at the same time. A read is a few ms of Python work, so more
#: would wait for each other, and with one alone a slow read would hold up every engine's.
_READ_WORKERS = 2
_read_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_read_pool_lock = threading.Lock()

#: The most passes over one command's processes: one forked before its parent was
#: marked is found by the next pass, or by a follow-up if it was not listed yet.
_MARK_PASSES = 3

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


def is_job_running_frame(data: Mapping[str, Any]) -> bool:
    """Whether *data* says a background job runs, which KAS sends once it spawned the command."""
    params = data.get("params")
    return (
        data.get("method") == METHOD_JOB_UPDATE
        and isinstance(params, dict)
        and params.get("status") == "running"
    )


def _stdout_of(pid: int) -> str | None:
    """What *pid*'s stdout is (``pipe:[inode]``, ``/dev/null``), or None when it cannot be read."""
    try:
        return os.readlink(f"/proc/{pid}/fd/1")
    except OSError:
        return None


def find_tool_commands(root: int) -> dict[int, str]:
    """``pid -> start id`` of each command the engine under *root* is running.

    Only the engine's own processes are asked for their children: the root, and each one
    below it whose stdout is the root's or cannot be read. A command and an MCP server
    have a stdout of their own, so what they started is never looked at, and the cost of
    a read follows what the engine itself started.

    The caller proves *root* is still its process on both sides of the call.
    Linux only: the session and the pipe come from ``/proc``.
    """
    if not platform_compat.IS_LINUX:
        return {}
    pipe = _stdout_of(root)
    root_stat = platform_compat.read_proc_stat(root)
    if pipe is None or not pipe.startswith("pipe:"):
        return {}
    if root_stat is None or root_stat.session is None:
        return {}
    found: dict[int, str] = {}
    seen = {root}
    to_ask = [root]
    while to_ask:
        parent = to_ask.pop()
        leaders: dict[int, str] = {}
        for pid in _direct_children(parent):
            if pid in seen:
                continue
            seen.add(pid)
            stdout = _stdout_of(pid)
            if stdout is None or stdout == pipe:
                to_ask.append(pid)
            # One read answers for the process: a pid that changed hands since the
            # listing has another parent.
            stat = platform_compat.read_proc_stat(pid)
            if stat is None or stat.ppid != parent or stat.start_ticks is None:
                continue
            if stat.session == pid and pid != root_stat.session:
                leaders[pid] = str(stat.start_ticks)
        # Asked last: a process between its fork and its exec still shows the stdout of
        # the one that started it.
        if leaders and _stdout_of(parent) == pipe:
            found.update(leaders)
    return found


def prefer_for_oom(command: int, again: bool = False) -> bool:
    """Mark *command* and all below it to be the kernel's first kill. Blocking.

    ``oom_score_adj`` 1000, as the ``tool`` spawns have, which what they start later
    inherits. Raising it needs no privilege. Never raises: a process that is gone, or
    refuses (``sudo``), is passed over, not what it started. A command marked before is
    passed over with all below it, unless *again*: a process whose fork was under way at
    the mark took the old score and was not listed yet. Returns whether it marked any.
    """
    leader = _mark_for_oom(f"/proc/{command}/oom_score_adj")
    if leader is False and not again:
        return False
    marked = leader is True
    for _ in range(_MARK_PASSES):
        below = [_mark_for_oom(f"/proc/{pid}/oom_score_adj") for pid in _get_child_pids(command)]
        if not any(below):
            break
        marked = True
    return marked


def _mark_for_oom(path: str) -> bool | None:
    """Whether this call raised the score at *path* to 1000; None when it cannot be."""
    try:
        fd = os.open(path, os.O_RDWR)
        try:
            if os.read(fd, 16).strip() == b"1000":
                return False
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"1000")
            return True
        finally:
            os.close(fd)
    except OSError:
        return None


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


def _read_commands(
    runtime: AcpRuntime, root: int, record: Mapping[int, str]
) -> tuple[dict[int, str], dict[int, str]] | None:
    """*record* brought up to date, and the commands that run now. Blocking.

    A recorded one that the read does not find stays while it runs. None when *root* is not
    proven to be this runtime's process on both sides of the read.
    """
    if not runtime._root_identity_holds():
        return None
    found = find_tool_commands(root)
    unseen = {pid: start for pid, start in record.items() if pid not in found}
    kept = _still_running(unseen)
    if not runtime._root_identity_holds():
        return None
    return {**kept, **found}, found


def _mark_commands(found: Mapping[int, str], again: Collection[int]) -> set[int]:
    """Mark each of *found* that still runs, and look below it once more if it is in *again*
    (:func:`prefer_for_oom`). Returns those it marked. Blocking."""
    return {pid for pid in _still_running(found) if prefer_for_oom(pid, pid in again)}


async def _woken(runtime: AcpRuntime, delay: float) -> bool:
    """Wait *delay*; True as soon as a new tool frame arrives instead."""
    wake = _wake_event(runtime)
    try:
        await asyncio.wait_for(wake.wait(), delay)
    except asyncio.TimeoutError:
        return False
    wake.clear()
    return True


def _wake_event(runtime: AcpRuntime) -> asyncio.Event:
    """Set by every frame that tells of a command."""
    wake = getattr(runtime, "_tool_command_wake", None)
    if wake is None:
        wake = runtime._tool_command_wake = asyncio.Event()
    return wake


def _job_event(runtime: AcpRuntime) -> asyncio.Event:
    """Set by a job that says it runs."""
    started = getattr(runtime, "_tool_command_job", None)
    if started is None:
        started = runtime._tool_command_job = asyncio.Event()
    return started


async def _settled(runtime: AcpRuntime) -> None:
    """Wait :data:`_SETTLE_SECS`, or until a job says it runs. Any other frame changes
    nothing here, so a burst of them cannot put the read off."""
    try:
        await asyncio.wait_for(_job_event(runtime).wait(), _SETTLE_SECS)
    except asyncio.TimeoutError:
        pass


def _build_read_pool() -> ThreadPoolExecutor:
    """Blocking: it starts threads."""
    global _read_pool
    with _read_pool_lock:
        if _read_pool is None:
            _read_pool = EnqueueOnlyThreadPoolExecutor(
                max_workers=_READ_WORKERS, thread_name_prefix="mc-toolcmds"
            )
        return _read_pool


async def read_pool() -> ThreadPoolExecutor:
    """The pool the reads run on, built by another thread at the first one.

    They share none with the clean-ups: what dead engines left holds a worker of
    ``subprocess_executor`` for seconds, and a sweep one of ``maintenance_executor`` for
    minutes. A command that no read has recorded by the time its own engine dies runs on.
    """
    if _read_pool is not None:
        return _read_pool
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(subprocess_executor(), _build_read_pool)


async def _capture(
    runtime: AcpRuntime, mark: bool, again: Collection[int] = frozenset()
) -> set[int]:
    """Bring the record up to date with the commands the engine runs now. With *mark*, mark
    them too, and return those it marked (:func:`_mark_commands`)."""
    pool = await read_pool()
    pid = runtime._pid  # pid-owner-ok: the runtime reads its own root
    if pid is None:
        return set()
    loop = asyncio.get_running_loop()
    record = dict(getattr(runtime, "_tool_commands", {}))
    read = await loop.run_in_executor(pool, _read_commands, runtime, pid, record)
    if read is None:
        return set()
    # A teardown cancels this scan before it drops the record or ends the commands, so
    # what is written here is still the record of that root. It is written before the
    # marks: a teardown that cuts those short ends what this read found.
    runtime._tool_commands, found = read
    if not mark or not found:
        return set()
    return await loop.run_in_executor(pool, _mark_commands, found, again)


async def _scan(runtime: AcpRuntime) -> None:
    """Read the tree after a tool frame and at each follow-up, while frames keep coming.

    From the first job that says it runs, each read marks what it finds: which command is
    the job's is not told, and a follow-up can be the first to find it. A follow-up also
    marks what a command was starting when it was marked.
    """
    job = _job_event(runtime)
    try:
        mark = False
        fresh: set[int] = set()  # marked, and no follow-up has looked below them since
        restart = True
        while restart:
            restart = False
            await _settled(runtime)
            mark = mark or job.is_set()
            job.clear()
            _wake_event(runtime).clear()
            fresh |= await _capture(runtime, mark)
            for delay in _FOLLOW_UPS_SECS:
                # A new frame starts over.
                if await _woken(runtime, delay):
                    restart = True
                    break
                fresh = await _capture(runtime, mark, again=fresh)
            # A frame that arrived during the last capture is read too.
            restart = restart or _wake_event(runtime).is_set()
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("AcpRuntime: tool command scan failed", exc_info=True)


def note_frame(runtime: AcpRuntime, data: Mapping[str, Any]) -> None:
    """Have the tree read when *data* tells of a command. Never waits."""
    if is_job_running_frame(data):
        _job_event(runtime).set()
    elif not is_tool_call_frame(data):
        return
    note_tool_call(runtime)


def note_tool_call(runtime: AcpRuntime) -> None:
    """Record the commands a tool call starts. Never waits; one scan at a time."""
    if not platform_compat.IS_LINUX:
        return
    task = getattr(runtime, "_tool_command_scan", None)
    if task is not None and not task.done():
        _wake_event(runtime).set()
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


async def _end(runtime: AcpRuntime, root: int, instance: str) -> list[int]:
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
            "AcpRuntime: could not end the shell commands of root PID %d",
            root,
            exc_info=True,
        )
        return list(commands)
    runtime._tool_commands = left
    if ended:
        logger.warning(
            "AcpRuntime: the engine of root PID %d is gone; ended %d shell command(s) "
            "it left running: %s",
            root,
            len(ended),
            ended,
        )
    if left:
        logger.warning(
            "AcpRuntime: %d shell command(s) of the gone engine of root PID %d are "
            "still running: %s",
            len(left),
            root,
            sorted(left),
        )
    return sorted(left)


async def end_tool_commands(runtime: AcpRuntime, root: int, instance: str) -> list[int]:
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
