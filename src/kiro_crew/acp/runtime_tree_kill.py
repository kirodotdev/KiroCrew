"""The runtime's process tree and its teardown.

Proving the root process is still the one this runtime spawned, recording its
descendants, signalling the whole tree, and ``kill`` with its reap and the release of
the resources the process held.

Each function here whose first parameter is ``self`` is an ``AcpRuntime`` method: the class
binds it by name, so it reads and writes the runtime's own state on the instance, and a patch
of the method on the class or on an instance reaches every caller.

Instance fields written: ``_bound_workspace_fd``, ``_child_pids``, ``_descendant_rescan_task``,
``_private_state_dir``, ``_process``, ``_process_instance``, ``_process_tree_confirmed_dead``,
``_scope_unit``, ``_start_tree_scans``, ``_spawn_work_dir``, ``_unreaped_pids``, ``_windows_cleanup_receipt``.

Instance fields read: ``_KILL_TREE_WAIT_SECS``, ``_close_remote_workspace``, ``_descendant_scan_lock``,
``_exit_watch_task``, ``_held_logs``, ``_native_skill_projection``, ``_pid``, ``_reader_task``,
``_rescan_descendants_later``, ``_spawn_skill_projection``, ``_spawn_start_token``,
``_spawn_wall``, ``_start_time``, ``_stderr_task``, ``_work_dir``, ``wait_tree_recorded``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import TYPE_CHECKING, Awaitable, Callable, Mapping

from kiro_crew import (
    agent_scratch,
    diagnostics_kiro_home_logs,
    platform_compat,
    repo_checkout_guard,
)
from kiro_crew.acp import runtime_process_tree, tool_commands
from kiro_crew.acp.client_timeouts import _EOF_EXIT_GRACE_SECS
from kiro_crew.acp.runtime_process_tree import ChildRecord, _capture_child_records, _get_child_pids
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.background_pools import run_in_reclaim_pool
from kiro_crew.close_slot import wait_outside_slot
from kiro_crew.executors import subprocess_executor
from kiro_crew.runtime_ownership import authorize_runtime_kill
from kiro_crew.sandbox import release_bound_agent_workspace
from kiro_crew.session_pid import (
    _marked_group_members,
    _pgroup_has_member_besides,
    _pid_gone_or_unmanaged,
    _replace_child_pids,
    _signal_orphaned_runtime_group,
    _track_child_pids,
    _untrack_child_pids,
    _untrack_pid,
    _untrack_pid_if_dead,
    _untrack_root_by_identity,
    _untrack_session_pid,
    end_session_leftovers,
    find_session_leftovers,
    group_vouching_available,
    signal_orphaned_spawn_group,
    unregister_protected_pid,
)

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.session_pid_rss import SessionLeftovers

#: The runtime's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.runtime")


def _escapee_is_still_ours(pid: int, record: ChildRecord) -> bool:
    """Whether a descendant outside the walk is still the process we recorded.

    Liveness alone cannot answer this, and answering it with liveness is how a
    stranger gets killed: a descendant that exited and had its number taken
    reads as alive, and carrying its record forward would publish the number as
    ours. The sweep then finds live identity and recorded identity in agreement
    -- both the stranger's -- and signals it.

    So compare the identity instead. A pid that is gone reads ``None`` and fails
    the same comparison, which is the answer we want for it too. An unreadable
    identity (a live process we may not introspect) also fails: we cannot vouch
    for it, and a record we cannot vouch for must not be written.
    """
    recorded = record[0] if isinstance(record, tuple) and record else None
    if recorded is None:
        return False
    return platform_compat.get_process_start_id(pid) == recorded


async def _read_root_leftovers(pid: int, start_id: str) -> SessionLeftovers | None:
    """Root *pid*'s session leftovers, or None unless the reading names *start_id*'s process."""
    try:
        leftovers = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), find_session_leftovers, pid
        )
    except Exception:
        logger.debug("session leftovers of root PID %d unreadable", pid, exc_info=True)
        return None
    if leftovers is None or leftovers.root_start != start_id or not leftovers.items:
        return None
    return leftovers


async def _end_root_leftovers(pid: int, leftovers: SessionLeftovers) -> None:
    """End the *leftovers* still in root *pid*'s session, once the root is gone."""
    try:
        ended = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(),
            functools.partial(end_session_leftovers, pid, leftovers, only_if_root_gone=True),
        )
    except Exception:
        logger.warning("Could not end the leftover processes of root PID %d", pid, exc_info=True)
        return
    if ended:
        logger.warning(
            "Runtime teardown: ended %d leftover process(es) of root PID %d's session "
            "outside its tree: %s",
            ended,
            pid,
            ", ".join(f"pid {item.pid} {item.name}" for item in leftovers.items),
        )


async def kill_ending_session_leftovers(
    pid: int | None, start_id: str | None, kill: Callable[[], Awaitable[None]]
) -> None:
    """Run *kill*, then end what root *pid* left in its session outside its tree.

    A job the agent's shell left running (started under ``set -m``, or by a shell
    that ran in its own group) is reparented to init when its shell exits. No walk
    from the root finds it and no signal to the root's group reaches it, but it
    keeps the root's session id. So the session is read first, while the root is
    alive and still *start_id*'s process, and what was read is ended through
    ``end_session_leftovers`` once *kill* has returned or raised, which signals
    nothing while the root is still that process. A cancel that lands in the read
    still lets *kill* run, and then propagates unless *kill* raises. Linux only,
    as the pinned terminator is; a *pid* of None (no live root) reads nothing.
    """
    leftovers: SessionLeftovers | None = None
    cancel: asyncio.CancelledError | None = None
    if platform_compat.IS_LINUX and pid is not None and start_id is not None:
        try:
            leftovers = await _read_root_leftovers(pid, start_id)
        except asyncio.CancelledError as exc:
            cancel = exc
    try:
        await kill()
    finally:
        if pid is not None and leftovers is not None:
            await _end_root_leftovers(pid, leftovers)
    if cancel is not None:
        raise cancel


def _release_stdin(process: asyncio.subprocess.Process) -> None:
    """Close this gateway's write end of *process*'s stdin, discarding unsent bytes.

    The kill's last word to a tree no signal reached. A root that exits before its
    tree does -- the leader killed first, or a launcher that died under its agent --
    leaves descendants holding the write ends of stdout and stderr, so asyncio's
    transport never sees every pipe close, never finishes, and never closes stdin
    either. The agent below then reads no EOF and outlives the session for as long
    as the gateway runs. Where the leaderless group cannot be vouched
    (``group_vouching_available`` is Linux-only), nothing else reaches it unless a
    descendant was recorded before the root died, so on macOS this is the whole
    teardown of a tree whose root died during the initialize handshake.

    Signals nothing: only holders of the pipe's other end see the EOF, and those
    are by construction this spawn's own tree. ``abort`` rather than ``close``,
    because ``close`` waits for buffered bytes to drain into a reader that may
    never read again, and the stdin pipe's transport rather than the subprocess
    transport, whose ``close`` kills a root that is still running.
    """
    stdin = getattr(process, "stdin", None)
    transport = getattr(stdin, "transport", None)
    if transport is None or transport.is_closing():
        return
    try:
        transport.abort()
    except Exception:  # noqa: BLE001 - a teardown never fails on a pipe close
        logger.debug("AcpRuntime kill: could not release the root's stdin", exc_info=True)


async def _engine_exits_on_eof(
    runtime: AcpRuntime, process: asyncio.subprocess.Process, *, expected: bool
) -> bool:
    """Windows: let a KAS engine end itself before its tree is terminated.

    The engine keeps a lease file per session it has open and deletes them as it
    exits. Its next start reads a lease whose pid is alive as a session another
    program owns and refuses the chat, and Windows soon gives a dead engine's pid
    to another process. POSIX asks with SIGTERM; Windows has only a forced
    termination, which leaves every lease behind, so stdin's EOF asks here.

    Bounded by ``_EOF_EXIT_GRACE_SECS``; whatever still runs is terminated by the
    caller. A kill of a runtime found dead or broken (not *expected*) does not wait.
    Neither does a tree without a Job object: only the job still reaches a process
    whose parent exited. The wait gives back the shutdown slot the caller holds, so a
    gateway stop asks every engine at once and only the terminations stay bounded.

    Returns whether the wait was cancelled. The caller terminates the tree first
    and re-raises after, so a cancelled teardown leaves no process.
    """
    asks = (
        expected
        and runtime.acp_backend == ACP_BACKEND_KAS
        and process.returncode is None
        and platform_compat.windows_tree_keeps_job(process.pid)
    )
    if not asks:
        return False
    _release_stdin(process)
    try:
        await wait_outside_slot(_root_exits(process, _EOF_EXIT_GRACE_SECS))
    except asyncio.CancelledError:
        return True
    if process.returncode is None:
        logger.info(
            "AcpRuntime: engine PID %d still ran %.1fs after its stdin closed; ending it",
            process.pid,
            _EOF_EXIT_GRACE_SECS,
        )
    return False


async def _root_exits(process: asyncio.subprocess.Process, timeout: float) -> None:
    """Return once *process* itself has exited, or after *timeout* seconds.

    Polls ``returncode``: ``process.wait()`` wakes only once every pipe has closed, and
    a descendant that inherited stdout holds one open until the tree is terminated.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while process.returncode is None and loop.time() < deadline:
        await asyncio.sleep(_GROUP_EXIT_POLL_SECS)


def _prune_dead_descendants(saved: Mapping[int, object]) -> list[int]:
    """Untrack the descendants that are gone; return the ones still alive.

    A descendant's entry is pruned by ITS OWN liveness, never by the root's
    fate. One that escaped the group kill (it called setsid, so killpg never
    reached it) must keep its entry: that entry is the only handle the periodic
    sweep and the next startup cleanup have on it, and dropping it is precisely
    the leak this tracking exists to close.

    A synchronous unit so the caller can hand the whole thing to a worker
    thread: the liveness probes read ``/proc`` and the untrack takes the PID
    file's exclusive lock, neither of which may run on the event loop.
    """
    dead = {pid: rec for pid, rec in saved.items() if _pid_gone_or_unmanaged(pid)}
    if dead:
        try:
            _untrack_child_pids(dead)
        except Exception:
            logger.debug(
                "AcpRuntime: untracking descendant PIDs %s failed", list(dead), exc_info=True
            )
    return [pid for pid in saved if pid not in dead]


#: How often a kill re-reads whether a root, or the group it left behind, has exited.
_GROUP_EXIT_POLL_SECS = 0.05


async def _wait_for_group_exit(pgid: int, deadline: float) -> bool:
    """Wait until process group *pgid* has no member left, or until *deadline* (loop time).

    True once the group is empty, False when *deadline* came with a member left.

    The group of a root whose identity held at the SIGTERM and that exited inside
    the kill's grace. The SIGTERM went to every member through the live root, so a
    member still there is still stopping, or has exited and is not yet reaped by
    the init it was reparented to. ``pgroup_exists`` counts both, which is the
    reading the checks after the kill take, so the wait ends only once they would
    agree that the group is gone. A root that exits between the identity read and
    the signal leaves a group no SIGTERM reached; that costs the rest of the grace.

    The root's number cannot be reissued while its group has a member. A number
    the kernel reissues to a new group leader after the group emptied reads as
    still there, which costs the rest of the grace and never a signal. Nothing is
    signalled here either: the caller ends a member still standing at *deadline*.

    The probe runs on the loop, not on the subprocess executor: it is a signal-0
    probe of the group (on macOS also the kernel's group listing) that cannot
    block, and a hung tree walk holding that executor would otherwise hold the
    probe, and the kill, past *deadline*.
    """
    loop = asyncio.get_running_loop()
    while platform_compat.pgroup_exists(pgid):
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(_GROUP_EXIT_POLL_SECS, remaining))
    return True


def _untrack_killed_root(pid: int, start_token: str | None) -> None:
    """Retire the killed root's PID-registry entry, by identity when it has one.

    A synchronous unit so the caller can hand the whole thing to a worker
    thread, the same way ``_prune_dead_descendants`` is: the untrack takes the
    PID file's exclusive lock and rewrites it through ``atomic_write``, neither
    of which may run on the event loop. ``unregister_protected_pid`` is
    ``_PROTECTED_LOCK``-guarded, so it is safe on the worker thread too.

    A recorded start token names the session line that is ours, so the retire
    goes by identity; the bare line is removed only while the number is dead at
    that moment -- never by number alone. A root whose identity could not be
    read at spawn has no token to compare and keeps the prefix-matched untrack.
    """
    if start_token:
        if not _untrack_root_by_identity(pid, start_token):
            # No session line of ours to retire (spawn's append
            # failed, or a successor already replaced it): the
            # bare line still goes, but only while the number
            # is dead -- never by number alone.
            _untrack_pid_if_dead(pid)
    else:
        _untrack_pid(pid)
        _untrack_session_pid(pid)
    unregister_protected_pid(pid)


async def _discard_bound_workspace(self: AcpRuntime) -> None:
    """Close the parent copy of a macOS workspace identity off-loop."""
    descriptor = getattr(self, "_bound_workspace_fd", None)
    self._bound_workspace_fd = None
    work_dir = getattr(self, "_work_dir", None)
    if work_dir is not None:
        self._spawn_work_dir = str(work_dir)
    if descriptor is not None:
        await release_bound_agent_workspace(descriptor)


def _root_identity(self: AcpRuntime) -> str:
    """``"holds"``, ``"mismatch"`` or ``"unknown"`` for this runtime's root.

    ``_start_time`` is read once, at spawn (``get_process_start_id``), and a
    pid plus a start instant name one process for good: two processes on the
    same number at different times cannot share it.

    The three answers are not two. ``"mismatch"`` is a MEASUREMENT: both
    identities were read and they differ, so the number is provably someone
    else's. ``"unknown"`` is the absence of one -- nothing was recorded at
    spawn, or the live read failed, which
    :func:`platform_compat.get_process_start_id` also returns for a pid that
    is simply gone. Both refuse authorization, and callers must treat them
    alike when deciding, but only the first may DESCRIBE the root: saying "no
    longer the process spawned" about a read that never happened sends a
    diagnostic after the wrong cause.
    """
    pid = self._pid
    recorded = self._start_time
    if pid is None or recorded is None:
        return "unknown"
    live = platform_compat.get_process_start_id(pid)
    if live is None:
        return "unknown"
    return "holds" if live == recorded else "mismatch"


def _root_identity_holds(self: AcpRuntime) -> bool:
    """Whether the root's identity is PROVEN to still be ours.

    Refuses on ``"unknown"`` as firmly as on ``"mismatch"`` -- recording or
    signalling a tree we cannot prove is ours is how a stranger gets
    signalled -- and logs only what it measured.
    """
    verdict = self._root_identity()
    if verdict == "mismatch":
        logger.warning(
            "AcpRuntime: root PID %d is no longer the process spawned for this "
            "runtime -- recording nothing",
            self._pid,
        )
    elif verdict == "unknown":
        logger.debug(
            "AcpRuntime: root PID %s identity is unreadable -- treated as not "
            "ours, so nothing is recorded or resolved from its number",
            self._pid,
        )
    return verdict == "holds"


async def refresh_process_tree(self: AcpRuntime) -> None:
    """Re-walk this runtime's tree before a teardown takes its kill handle.

    The snapshot otherwise runs only at spawn, create and resume, so a child
    a turn started is missing from the handle, and only a recorded member may
    vouch for a leaderless group (``process_identity._group_member_vouches``).
    Same guarded pass as every other snapshot (:meth:`_snapshot_descendants`),
    taken after any background pass still running has written its record.
    """
    await self.wait_tree_recorded()
    await self._snapshot_descendants()


def _record_tree_in_background(self: AcpRuntime, *, retry_when_empty: bool = False) -> None:
    """Run a descendant pass beside a start or a turn's end, not in front of it.

    A runtime's spawn, every session start on it (fresh or resumed), and every
    turn on it fork processes the last pass could not see, so the tree is
    walked again once the ``initialize`` handshake, ``session/new`` or
    ``session/load`` has succeeded, and when a turn ends
    (``process_identity.record_live_children_after_turn``).
    The pass is the same guarded :meth:`_snapshot_descendants`, and its caller
    does not wait for it, because a person's first prompt has no use for the
    record. What does use it is a kill, so every path that signals by the
    record or takes a kill handle from it waits for this pass first
    (:meth:`wait_tree_recorded`): the runtime's own kill and the pre-teardown
    refresh. The record is therefore the same identity data, written before
    anything kills by it; a pass the kill's bound (``_KILL_TREE_WAIT_SECS``)
    cuts short is cancelled, and the kill acts on the earlier record.

    The pass swallows its own failures, so the task never ends in an
    exception; a cancellation (loop shutdown) leaves the earlier record.
    """
    scans = getattr(self, "_start_tree_scans", None)
    if scans is None:
        scans = self._start_tree_scans = set()
    task = asyncio.ensure_future(self._snapshot_descendants(retry_when_empty=retry_when_empty))
    scans.add(task)
    task.add_done_callback(scans.discard)


async def wait_tree_recorded(self: AcpRuntime, timeout: float | None = None) -> bool:
    """Return once every background descendant pass has finished.

    Waits without cancelling: a caller cancelled while it waits leaves the
    pass running, so the record still lands for the orphan sweep. With a
    *timeout*, returns ``False`` when a pass is still running at its expiry,
    and leaves that pass running; ``True`` otherwise.
    """
    pending = [t for t in getattr(self, "_start_tree_scans", ()) if not t.done()]
    if not pending:
        return True
    _done, still = await asyncio.wait(pending, timeout=timeout)
    return not still


async def _snapshot_descendants(self: AcpRuntime, *, retry_when_empty: bool = False) -> None:
    """Record this runtime's descendant PIDs in the tracking file.

    The PID this runtime registers is the sandbox launcher, not the agent:
    the tree is ``launcher -> agent -> agent chat process -> MCP servers``,
    and every one of those below the root held no entry in either PID file.
    A root that died before its subtree -- a teardown race, a crash mid-init
    -- therefore left a multi-hundred-MB subtree reparented to init that no
    reaper could act on, because every sweep keys off those files.

    Every pass re-enumerates the tree and writes the whole answer, because
    nothing tells this process when a descendant exits: they are its
    grandchildren, so there is no ``SIGCHLD`` and no wait to reap. Looking is
    the only way to learn, and the record has to be corrected in both
    directions -- a pid that left keeps or loses its line by its own
    liveness, and a pid still there gets the identity read on THIS pass, not
    the one recorded earlier. A stale identity is what would make the
    teardown sweep read a live descendant as recycled and skip it.

    A pid the walk cannot reach but which is still alive keeps its record:
    that is the child that left the process group, and its record is the only
    handle the teardown and the sweeps have on it. One confirmed gone is
    dropped from both the record and the file.

    The identity captured is re-confirmed against a second walk before it is
    persisted. A pid released between the enumeration and the capture can be
    held by an unrelated process by the time its identity is read, and that
    identity would then be recorded as OURS -- self-consistent, so every
    later ownership check passes and the teardown signals a stranger. A pid
    absent from the second walk is not a descendant of this root and is
    dropped, and so is one whose start id now reads back as something other
    than the one captured. The window is not closed, but crossing it now needs a pid to
    become a stranger and then become our descendant again under the
    identity it had before.

    The walk itself is :func:`runtime_process_tree.guarded_tree_pass` in
    replace mode, the same pass ``AcpClient.refresh_process_tree`` runs
    add-only.

    The file is written BEFORE the in-memory record is replaced, and a failed
    write publishes nothing: the next pass re-reads the tree and tries again.

    Never raises on failure. A failed scan must not fail the spawn or the
    session start that called it -- the cost is a leak the sweep still
    reports, not a broken session -- but it logs at WARNING, because that
    report is then the only signal left. A CANCELLATION is not a failure and
    is deliberately NOT swallowed: it reaches the awaiting caller (a refresh,
    or the failed-start record before its kill), or ends a background pass.

    Never waits for a tree to appear. *retry_when_empty* asks for one more
    look when this pass sees no descendant, and that look runs as a task of
    its own after ``_DESCENDANT_RESCAN_DELAY``, so the caller -- the spawn a
    user is waiting on -- returns at once. The spawn asks because its root
    has only just answered ``initialize`` and may fork a moment later; every
    session start scans again, so one retry is enough.

    On Windows the walk is ``platform_compat.attributed_descendants`` from the
    root's spawn identity, every parent-child edge attributed by creation
    order, so the rows a gateway that exits uncleanly leaves name the exact
    processes the next one's orphan sweep may end. No retry is scheduled
    there: only the POSIX walk waits (``runtime_process_tree.wait_for_descendants``).
    """
    pid = self._pid
    observes = runtime_process_tree.walk_observes_descendants()
    if pid is None or not (observes or platform_compat.IS_WINDOWS):
        return
    try:
        walk = (
            _get_child_pids
            if observes
            else functools.partial(
                platform_compat.attributed_descendants, root_token=self._start_time or ""
            )
        )
        async with self._descendant_scan_lock:
            # The root's own number can be reused too, and a walk from a
            # recycled root enumerates a stranger's whole tree, so the pass
            # brackets the walk with the root's identity. No recorded
            # identity means it cannot be verified at all: nothing is
            # recorded. The blocking reads ride the subprocess executor.
            result = await runtime_process_tree.guarded_tree_pass(
                pid,
                self._child_pids,
                probes=runtime_process_tree.TreeProbes(
                    walk=walk,
                    capture=_capture_child_records,
                    start_id=platform_compat.get_process_start_id,
                    write=_replace_child_pids,
                ),
                executor=subprocess_executor(),
                root_holds=self._root_identity_holds,
                replace=True,
                keep_unwalked=_escapee_is_still_ours,
            )
            # A written record is published before the hold's file work, so a kill that
            # cancels this pass there still sees every descendant the write recorded.
            if result.outcome == "written":
                self._child_pids = result.record
            # Before the other branches; a refused pass, whose root is gone or not ours,
            # holds none. A stale record entry is held only while its start id reads back.
            if result.outcome != "refused":
                await diagnostics_kiro_home_logs.off_loop(
                    diagnostics_kiro_home_logs.hold,
                    getattr(self, "_held_logs", {}),
                    {pid: self._start_time, **{p: rec[0] for p, rec in self._child_pids.items()}},
                    getattr(self, "_spawn_wall", None),
                )
            if result.outcome == "empty" and retry_when_empty and observes:
                pending = getattr(self, "_descendant_rescan_task", None)
                if pending is None or pending.done():
                    self._descendant_rescan_task = asyncio.ensure_future(
                        self._rescan_descendants_later()
                    )
                return
            if result.outcome == "write_failed":
                logger.warning(
                    "AcpRuntime: could not write the descendant PIDs of root %d -- "
                    "retrying on the next scan",
                    pid,
                )
                return
            if result.outcome != "written":
                return
        logger.info(
            "AcpRuntime: tracking %d descendant PID(s) of root %d (%d outside the tree)",
            len(result.record),
            pid,
            len(result.kept),
        )
    except Exception:
        logger.warning(
            "AcpRuntime: descendant PID snapshot failed for root %s -- a tree "
            "that outlives this runtime would be invisible to every reaper",
            pid,
            exc_info=True,
        )


async def _rescan_descendants_later(self: AcpRuntime) -> None:
    """The one more look a spawn asked for after its scan saw no descendant.

    Runs as a task of its own, so nobody waits on the delay. It is an ordinary
    pass once it wakes: serialized with the session-start scans, bracketed by
    the root's identity (a root that died or was replaced meanwhile records
    nothing), and silent on failure. ``_kill_inner`` cancels it.
    """
    if await runtime_process_tree.wait_for_descendants(self._DESCENDANT_RESCAN_DELAY):
        await self._snapshot_descendants()


async def _signal_tree(
    self: AcpRuntime,
    pid: int,
    sig: int,
    *,
    instance: str,
    expected: dict[int, str | None] | None = None,
) -> dict[int, str | None]:
    """Signal this runtime's process tree; return the orphans it reached.

    ``kill_process_tree`` is ``killpg(getpgid(pid))``, and ``getpgid`` raises
    once the root has exited. Read as "already dead", that leaves every
    process still in the group -- the launcher's children, the agent, its
    chat process -- unsignalled, reparented to init and holding their
    memory. A root that dies a few seconds into its life, before any
    descendant was recorded, is exactly the tree nothing else can find.

    So a reaped root is not the end of the teardown. The root was spawned as
    a session leader, so its pid IS the group id, and
    :func:`_signal_orphaned_runtime_group` signals that group once a live
    member vouches for it by identity -- and by *instance*: the per-spawn
    token this runtime put in its child's environment, which is what tells
    the root's own tree from a fresh runtime that took the root's recycled
    pid and leads a group that vouches just as well. The members it returns are empty for
    a tree that really is gone, which is what the caller needs to decide
    whether the grace-and-escalate that ``wait()`` would otherwise have
    driven is still owed -- and, when it is, they are what the escalation
    hands back as *expected*, so a group SIGKILL after the grace lands only
    on the group the SIGTERM did, never on a fresh runtime that took the
    root's number in between.

    Windows has no process groups, so this ladder is the POSIX half of the
    teardown and a Windows runtime does not reach it: ``_kill_inner`` drains
    the tree through its owned handles first and returns. That drain is what
    closes the reaped-root gap described above on Windows -- the descendants
    are pinned when the tree is SPAWNED, so a root that dies before any of
    them was recorded is still reachable, where ``kill_process_tree``'s
    ``taskkill /T`` walk would find nothing to tear down. The vouched-group
    path below is therefore guarded by ``IS_POSIX``, not merely
    platform-agnostic code that happens to no-op.
    Every call is off-loop: ``taskkill`` is a blocking spawn, and the group
    walk reads ``/proc``.

    The kill is attributed once, in ``kill``, not here. ``_kill_inner`` is
    this method's only caller, so the whole ladder -- SIGTERM, the grace, the
    SIGKILL escalation, the vouched-group arm -- is the mechanics of that one
    decision, and noting it per signal would write the same shot three times.
    """
    loop = asyncio.get_running_loop()
    # kill_process_tree resolves the group FROM the root's number, so it may
    # run only while that number is provably still ours, and the one proof
    # is the live start id matching the one recorded at spawn. ``returncode``
    # is NOT that proof: asyncio's child watcher does the waitpid in the
    # background and propagates the code to the Process object a callback
    # later, so a root can be reaped -- its number free for a fresh session
    # leader whose getpgid SUCCEEDS -- while ``returncode`` still reads None.
    # A root whose identity cannot be read is treated as gone: the vouched
    # path below reaches its members where it can, and where it cannot the
    # cost is a leak the sweep reports, never a signal to a stranger. The
    # same reasoning bars re-resolving on the escalation (``expected`` set).
    identity = self._root_identity()
    if expected is None and identity == "holds":
        recorded = self._start_time
        assert recorded is not None  # implied by identity == "holds"
        try:
            # PINNED, not merely checked. The tree kill is deferred to an
            # executor, so the identity verified here has to stay pinned
            # across that hop: a check that ends with its handle closed
            # leaves the root free to exit and the number free to be
            # recycled in between, and a kill that re-resolves the pid would
            # then tear down whatever holds it now.
            # kill_process_tree_pinned keeps the identity PINNED across the
            # terminate, which is what makes the number still mean this
            # process. On Windows it re-resolves nothing from the number at
            # all: it drains the tree through process handles opened against
            # this exact creation identity and held open until every member's
            # exit is confirmed. POSIX delegates straight through, where
            # os.killpg is issued in-process by this same interpreter.
            pinned = await loop.run_in_executor(
                subprocess_executor(),
                functools.partial(platform_compat.kill_process_tree_pinned, pid, recorded, sig),
            )
            if pinned:
                return {}
            # False is "identity unconfirmed" and NO signal was sent. Treat it
            # exactly as an identity that does not hold: fall through to the
            # vouched path, which names members by an inherited token instead
            # of by the root's number.
            logger.warning(
                "AcpRuntime kill: not resolving the tree of root PID %d from its "
                "number -- its identity could not be pinned across the terminate",
                pid,
            )
        except ProcessLookupError:
            pass
        except OSError:
            return {}
    reached: dict[int, str | None] = {}
    if platform_compat.IS_POSIX:
        reached = await loop.run_in_executor(
            subprocess_executor(),
            functools.partial(
                _signal_orphaned_runtime_group, pid, sig, instance, expected=expected
            ),
        )
    if reached:
        logger.warning(
            "AcpRuntime kill: root PID %d was already gone; signalled %d orphaned "
            "member(s) of its process group with signal %d",
            pid,
            len(reached),
            sig,
        )
    else:
        # Nothing was reached. The tree is leaked to the orphan sweep -- the
        # deliberate trade, a leak over a signal to a stranger -- but a silent
        # return made that trade invisible in the field, where it reads as a
        # teardown that worked.
        #
        # The guard is the GROUP, not the platform. A host that cannot read the
        # token never reaches a member, and so does a Linux host whose members
        # are there but do not vouch -- a sandbox that scrubbed the token, an
        # unreadable environ, a missing argv identity. The second is the
        # reported leak's own shape, so the line must cover it too; keying this
        # on the platform hid exactly that case on the one platform where the
        # vouched path runs.
        #
        # Still only when something is plausibly there: a root that exited
        # cleanly before a routine kill() leaves an empty group, and a line on
        # that path is noise on the ordinary teardown.
        # _pgroup_has_member_besides answers on every platform and is
        # conservative on a failed read, so an unreadable group still speaks. It
        # scans /proc or sysctl, hence the executor. Reporting only, never
        # routing: the attempt above is unconditional on POSIX and
        # _marked_group_members owns the platform answer.
        leaked = await loop.run_in_executor(
            subprocess_executor(),
            functools.partial(_pgroup_has_member_besides, pid, pid),
        )
        if leaked:
            logger.warning(
                "AcpRuntime kill: root PID %d could not be reached with signal %d -- "
                "%s, and %s, so its tree is left to the orphan sweep",
                pid,
                sig,
                self._ROOT_UNREACHED_REASON_BY_VERDICT[identity],
                (
                    "no member of its group vouched for this spawn's incarnation"
                    if group_vouching_available()
                    else "this host cannot vouch a process group by incarnation token"
                ),
            )
    return reached


async def kill(self: AcpRuntime, *, expected: bool = False, reason: str = "") -> None:
    """Kill the subprocess and release spawn resources even when cancelled.

    ``reason`` names the caller's intent ("warm mint teardown", "failed
    session setup cleanup", ...) and flows into the death log line and
    ``death_summary()``. Unattributed kills proved undiagnosable in the
    field: a runtime killed under a live turn surfaces to the turn only
    as a bare "process died during prompt", and a log line that says
    "killed" without saying WHO killed leaves nothing to correlate.

    The attribution line is written HERE, before any signal, rather than
    where the process is reaped -- a line saying a process died cannot say
    who decided it should.

    A REFUSED kill returns without signalling and without discarding
    anything. The sandbox and the bound workspace below belong to the
    *process*, not to this handle: releasing them under a runtime another
    lease is still using would strand a live agent on a deleted workspace,
    which is worse than the leak the kill was meant to prevent.

    An admitted kill also ends what the root left in its session outside its tree
    (:func:`kill_ending_session_leftovers`): a job the agent's shell left outside
    the process group would otherwise outlive the chat that started it.
    """
    if not authorize_runtime_kill(self, reason=reason or "runtime kill", caller="AcpRuntime.kill"):
        return
    # A kill with no process left keeps the verdict the kill that reaped it wrote:
    # resetting it here would read a tree confirmed dead earlier as unconfirmed.
    if self._process is not None:
        self._process_tree_confirmed_dead = False
        self._unreaped_pids = ()
    try:
        # Marked dead before the leftover read's await, as `_kill_inner` would at
        # once: a turn that claims this runtime while its session is read is refused
        # before it sends, not killed mid-turn. `_kill_inner`'s own call then returns.
        self._mark_dead(f"killed ({reason})" if reason else "killed", expected=expected)
        process = self._process
        await kill_ending_session_leftovers(
            process.pid if process is not None and process.returncode is None else None,
            getattr(self, "_start_time", None),
            functools.partial(self._kill_inner, expected=expected, reason=reason),
        )
        # The skill views the process ran on are its resources too: released
        # once it is gone, like the direct client's, so this home's unused
        # views are pruned now rather than at a next boot that a stopped and
        # deleted home never has. Not after a raised kill (a Windows tree still
        # draining keeps them). The objects stay: a frame still being drained
        # may name one of their aliases.
        for projection in (
            getattr(self, "_spawn_skill_projection", None),
            getattr(self, "_native_skill_projection", None),
        ):
            if projection is not None:
                try:
                    projection.release()
                except Exception:
                    logger.debug("skill projection release failed", exc_info=True)
        # A Codex runtime's private SQLite home is mounted by this process alone, so a
        # kill that confirmed the tree dead reclaims it now: the sweep's own checks for
        # that one directory, with no idle wait. Every other ending leaves it to the sweep.
        private_state = getattr(self, "_private_state_dir", None)
        if private_state is not None and self._process_tree_confirmed_dead:
            try:
                # Its own pool: one tree, so it never waits behind the hourly sweep.
                await run_in_reclaim_pool(agent_scratch.sweep_dead_scratch, only=private_state.name)
            except Exception:
                logger.debug("private-state reclaim at kill failed", exc_info=True)
            self._private_state_dir = None
    finally:
        self._discard_sandbox_cleanup()
        await self._discard_bound_workspace()
        await self._close_remote_workspace()
        await _end_remaining_session_states(self)
        # Last, so a cancel landing here skips no cleanup; a thread already running finishes.
        # A teardown that kept a live root leaves its logs held for the kill that ends it.
        if self._process is None or self._process.returncode is not None:
            await diagnostics_kiro_home_logs.off_loop(
                diagnostics_kiro_home_logs.keep_exited, getattr(self, "_held_logs", {})
            )


async def _end_remaining_session_states(runtime: AcpRuntime) -> None:
    """Release what each session still registered had prepared (its settings seed).

    The process is gone, so its sessions are too; a session no teardown reached
    would otherwise leave its prepared state behind. ``end_session`` runs once per
    state and sends nothing. Never raises.
    """
    states = getattr(runtime, "_session_harness_states", None)
    if not states:
        return
    held = list(states.values())
    states.clear()
    for state in held:
        try:
            await asyncio.shield(runtime._harness.end_session(state))
        except BaseException:  # noqa: BLE001 - a kill's cleanup must finish
            logger.debug("releasing a session's harness state at kill failed", exc_info=True)


def teardown_leftovers_running(
    root_dead: bool,
    root_pid: int | None,
    root_start: str | None,
    survivors: Mapping[int, object],
) -> bool:
    """Whether a teardown's leftovers still run: its root, or a descendant it left.

    The busy check of a branch switch keeps an unanswered prompt of such a
    process counted until this reads False (``repo_checkout_guard``), so it
    follows the PID tracking's own fail-safe rule: anything inconclusive is
    still running, including a root the teardown could not prove dead and has
    no pid to probe. Synchronous and off-loop only: it reads ``/proc`` and the
    descendant prune takes the PID file's lock.
    """
    if root_pid is not None and platform_compat.windows_tree_cleanup_pending(root_pid, root_start):
        return True
    if not root_dead and (root_pid is None or not _pid_gone_or_unmanaged(root_pid)):
        return True
    return bool(survivors) and bool(_prune_dead_descendants(dict(survivors)))


def end_prompts_after_teardown(
    instance: str,
    root_dead: bool,
    root_pid: int | None,
    root_start: str | None,
    survivors: Mapping[int, object],
) -> None:
    """End ``instance``'s unanswered prompts once its process tree is gone.

    At once when the teardown confirmed it (root dead, no survivor); otherwise
    as soon as the leftovers it named are gone, checked by the switch's busy
    check, so a respawn or a later kill of the same runtime cannot lose the
    verdict.
    """
    pending = root_pid is not None and platform_compat.windows_tree_cleanup_pending(
        root_pid, root_start
    )
    if root_dead and not survivors and not pending:
        repo_checkout_guard.prompt_process_gone(instance)
    else:
        repo_checkout_guard.prompt_process_lingering(
            instance,
            functools.partial(
                teardown_leftovers_running,
                root_dead,
                root_pid,
                root_start,
                dict(survivors),
            ),
        )


async def _kill_inner(self: AcpRuntime, *, expected: bool = False, reason: str = "") -> None:
    """Kill the subprocess and clean up all state.

    ``expected`` changes log severity only: a deliberate teardown of a
    healthy runtime (pool TTL recycle, session shutdown, logout) passes
    ``expected=True`` to log the death at INFO. The default is False —
    matching ``_mark_dead`` — so every cleanup kill on a failure path
    (``initialize()``'s failed-spawn cleanup, a failed session setup) and
    any future call site stays a WARNING without having to opt in.
    ``_mark_dead`` additionally refuses to downgrade when the process
    already exited on its own, so a reap-after-death can never log INFO.
    """
    # Fail pending futures + poison session queues FIRST. _mark_dead sets
    # self._dead internally; doing it up front (before teardown) ensures any
    # waiters learn the runtime died. Calling it after setting _dead=True
    # would hit its early-return guard and skip all cleanup.
    # Whose prompts a confirmed death below ends (repo_checkout_guard).
    dying_instance = str(getattr(self, "_process_instance", "") or "")
    dying_start = getattr(self, "_spawn_start_token", None)
    self._mark_dead(f"killed ({reason})" if reason else "killed", expected=expected)

    if self._reader_task and not self._reader_task.done():
        self._reader_task.cancel()
        try:
            await self._reader_task
        except (asyncio.CancelledError, Exception):
            pass

    if self._exit_watch_task and not self._exit_watch_task.done():
        self._exit_watch_task.cancel()
        try:
            await self._exit_watch_task
        except (asyncio.CancelledError, Exception):
            pass

    if self._stderr_task and not self._stderr_task.done():
        self._stderr_task.cancel()
        try:
            await self._stderr_task
        except (asyncio.CancelledError, Exception):
            pass

    # A background pass still running is waited for: its record is what the
    # signals below and the survivor retention after them act on, and the root
    # is not signalled until it is written. Waited for first, because a pass
    # that sees no descendant schedules the deferred rescan cancelled next.
    # Bounded: a pass still running at the bound (a hung walk) is cancelled,
    # and the kill acts on the record the earlier passes wrote, the same as a
    # kill that ran before the pass started.
    if not await self.wait_tree_recorded(timeout=self._KILL_TREE_WAIT_SECS):
        logger.warning(
            "AcpRuntime: a descendant pass was still running after %.1fs "
            "-- killing on the earlier record",
            self._KILL_TREE_WAIT_SECS,
        )
        stuck = [t for t in getattr(self, "_start_tree_scans", ()) if not t.done()]
        for task in stuck:
            task.cancel()
        await asyncio.gather(*stuck, return_exceptions=True)
    # A deferred descendant scan must not change this runtime's record under the
    # kill. A file write it already handed to the executor still lands, as one
    # from a cancelled session-start scan does: those lines stay for the orphan
    # sweep, which acts on each by its recorded identity.
    rescan_task = getattr(self, "_descendant_rescan_task", None)
    if rescan_task is not None and not rescan_task.done():
        rescan_task.cancel()
        try:
            await rescan_task
        except (asyncio.CancelledError, Exception):
            pass

    if self._process and platform_compat.IS_WINDOWS:
        # The Windows completion of the same teardown ``_signal_tree`` drives
        # on POSIX, and it runs INSTEAD of that ladder rather than inside it.
        # Both close the one failure: a root that exits while its agent and
        # MCP descendants keep running and holding their memory. They cannot
        # share a seam, because the evidence arrives at different times. POSIX
        # can name the survivors AFTER the fact -- the root was a session
        # leader, so its pid is still the group id and a live member vouches
        # for the group by an inherited token. Windows has no group and no
        # such token, and a reaped root leaves ``taskkill /T`` nothing to
        # walk, so the tree is instead pinned by handle when it is SPAWNED
        # and drained from those handles here. That also makes the ladder
        # below vestigial on Windows and not merely unused: the drain returns
        # only once every member's exit is CONFIRMED, so there is no grace
        # left to serve and no escalation owed. A drain that cannot confirm
        # raises, keeping the pins and the tracking for maintenance to retry,
        # which is why this must not be softened into a best-effort call.
        process = self._process
        pid = process.pid
        cancelled = await _engine_exits_on_eof(self, process, expected=expected)
        try:
            try:
                await platform_compat.terminate_windows_asyncio_tree(process)
            except BaseException:
                # The drain could not confirm the tree; its prompts stay counted
                # until the root can be probed gone (a later kill or the cleanup
                # sweep may still reap it).
                end_prompts_after_teardown(dying_instance, False, pid, dying_start, {})
                raise
        except platform_compat.WindowsTreeDrainPending as exc:
            # Pending, not lost: every pin is in the pending registry and the
            # cleanup sweep resumes this drain. One line, because a traceback
            # here reads as the crash and buries the failure that asked for
            # this kill. Still raised, so the caller retains.
            # The receipt the sweep retires once drained: a close retry's evidence.
            self._windows_cleanup_receipt = getattr(process, "_windows_cleanup_state", None)
            logger.warning(
                "AcpRuntime Windows tree for PID %s did not finish one bounded drain "
                "pass (%d member(s) pending cleanup); its handles stay pinned and the "
                "cleanup sweep keeps reaping it",
                pid,
                exc.pending,
            )
            raise
        except (OSError, asyncio.TimeoutError):
            logger.warning(
                "AcpRuntime Windows tree cleanup incomplete for PID %s; retaining process",
                pid,
                exc_info=True,
            )
            raise
        # Before the handle is dropped, and on this branch rather than at the
        # ladder's own amendment below: the death line was written pre-signal
        # and says returncode=<not reaped>, and the drain above returns only
        # once every member's exit is CONFIRMED, so the status is knowable at
        # exactly this point. The drain's failure path raises instead, keeping
        # the placeholder true for a tree it could not confirm.
        self._note_reaped_after_kill(process.returncode)
        self._process_tree_confirmed_dead = process.returncode is not None
        self._unreaped_pids = ()
        end_prompts_after_teardown(
            dying_instance,
            self._process_tree_confirmed_dead,
            getattr(process, "pid", None),
            dying_start,
            {},
        )
        self._process = None
        self._process_instance = ""
        self._scope_unit = ""
        # Tracking was retired by the shared drain under the original pin.
        if cancelled:
            raise asyncio.CancelledError
        return

    if self._process:
        pid = self._process.pid
        # platform_compat.kill_process_tree: killpg on POSIX (the spawn
        # sets start_new_session=IS_POSIX, so the group is the tree);
        # taskkill /T on Windows, where os.getpgid/os.killpg do not exist
        # (a raw call raises AttributeError, which the OSError guard here
        # would NOT catch — the kiro-cli tree then leaks on every session
        # recycle). Offloaded to the subprocess executor: on Windows the
        # shim shells out to taskkill (a blocking subprocess.run), which
        # must not run on the event loop (no blocking call on the event
        # loop).
        # Read before the kill clears it: the group fallback needs the
        # incarnation this process was spawned as, not the empty successor.
        instance = self._process_instance
        # Read before the signal too: while the root's identity holds, the
        # SIGTERM goes through it to its whole group, and only that group is
        # waited out below.
        root_held = self._root_identity() == "holds"
        # An exit status already in hand is the proof the engine died before
        # this kill; an unreadable identity alone is not.
        exited_first = not root_held and self._process.returncode is not None

        async def escalate_spawn_group() -> tuple[dict[int, str | None], dict[int, str | None]]:
            """SIGKILL what is left of this spawn's group: the members found, and those it got."""
            if not instance:
                return {}, {}
            return await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(),
                functools.partial(
                    signal_orphaned_spawn_group, pid, platform_compat.SIGKILL, instance
                ),
            )

        async def group_reaped() -> None:
            """A killed member still counts for the checks below until it is reaped."""
            reaped_by = asyncio.get_running_loop().time() + self._KILL_REAP_TIMEOUT
            await _wait_for_group_exit(pid, reaped_by)

        grace_ends = asyncio.get_running_loop().time() + self._KILL_TERM_TIMEOUT
        orphaned_group = await self._signal_tree(pid, platform_compat.SIGTERM, instance=instance)
        # The group's members found here, which no scan may have listed as children.
        found = dict(orphaned_group)
        escalated = False
        try:
            try:
                await asyncio.wait_for(self._process.wait(), timeout=self._KILL_TERM_TIMEOUT)
            except asyncio.TimeoutError:
                escalated = True
                found.update(
                    await self._signal_tree(pid, platform_compat.SIGKILL, instance=instance)
                )
                # Reap the child so a delivered SIGKILL doesn't leave a zombie
                # that the liveness probe below would misread as a survivor.
                try:
                    await asyncio.wait_for(self._process.wait(), timeout=self._KILL_REAP_TIMEOUT)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            # A replacement can hold the pipes open after the root exits. Neither
            # root wait may let shutdown cancellation skip its group's escalation.
            if root_held:
                await asyncio.shield(escalate_spawn_group())
            raise
        # Only when the wait did NOT time out. The block below exists because
        # a root that was already gone makes wait() return at once, so the
        # escalation never ran; if it DID run, repeating it here would pay a
        # second grace and send the members a duplicate SIGKILL.
        if orphaned_group and not escalated:
            # The root was already gone, so wait() above returned at once and
            # the escalation never ran for the members left in the group.
            # Give them the same grace a live tree gets, then escalate to
            # the group -- aimed by the members the SIGTERM vouched, not by
            # the root's number, which a fresh runtime can hold by now.
            escalate = functools.partial(
                self._signal_tree,
                pid,
                platform_compat.SIGKILL,
                instance=instance,
                expected=orphaned_group,
            )
            try:
                await asyncio.sleep(self._KILL_TERM_TIMEOUT)
            except asyncio.CancelledError:
                # A shutdown that cancels this teardown inside the grace must
                # not leave SIGTERM-ignoring members alive: they were vouched
                # and signalled, and the SIGKILL is the only thing still
                # owed. Shielded so THIS cancellation cannot cut it short; a
                # further cancel raises at the await and leaves it running
                # unawaited, which is the bound this gives, not immunity. It
                # is one identity re-check per member and a signal each.
                await asyncio.shield(escalate())
                raise
            await escalate()
            await group_reaped()
        elif root_held:
            # A late member may hold the root's pipes open past wait()'s timeout,
            # or outlive a root whose wait() returns inside the grace. Both paths
            # owe that member an instance-verified signal without the runtime argv
            # gate: a user's MCP server need not have runtime argv.
            try:
                group_empty = await _wait_for_group_exit(pid, grace_ends)
            except asyncio.CancelledError:
                # Shutdown cancellation must not skip the signal owed to members
                # still in this spawn's group. A further cancel leaves it running.
                await asyncio.shield(escalate_spawn_group())
                raise
            if not group_empty:
                members, signalled = await escalate_spawn_group()
                found.update(members)
                if signalled or escalated:
                    await group_reaped()
        # An engine that died before this kill, or that did not end cleanly on its
        # SIGTERM (an OOM kill or abort inside the grace), ran no cleanup of its
        # own, so its shell commands are ended here; the death path may have done
        # it already, or been cancelled mid-way. One that went down on its SIGTERM
        # ended its own, so the record is only dropped.
        commands_left: list[int] = []
        # Only an exit our SIGTERM asked for (or a clean one) means the engine shut
        # itself down; SIGKILL, an abort or any other fatal status ran no cleanup.
        clean_exit = self._process.returncode in (0, -platform_compat.SIGTERM)
        if exited_first or escalated or not clean_exit:
            commands_left = await tool_commands.end_tool_commands(self, pid, instance)
        await tool_commands.drop_tool_commands(self)
        # Before the handle is dropped, whatever the ladder reached: see
        # _release_stdin for the tree this is the whole teardown of.
        _release_stdin(self._process)
        # Before the handle is dropped: the death line above was
        # written pre-signal and says returncode=<not reaped>.
        root_confirmed_dead = self._process.returncode is not None
        self._note_reaped_after_kill(self._process.returncode)
        self._process = None
        # The id names the process that just ended; the next spawn mints its
        # own, and nothing may answer with this one in between.
        self._process_instance = ""
        self._scope_unit = ""
        if platform_compat.pid_exists(pid):
            # Both kill_process_tree calls above swallow OSError by design
            # (racing a normal exit), which makes a signal-delivery failure
            # (EPERM through a launcher wrapper, pgid drift) look identical
            # to success. Verify instead of assuming: a survivor must stay
            # PID-tracked so the startup/periodic sweeps keep a handle on
            # it — untracking here would leak the process until reboot.
            logger.warning(
                "AcpRuntime kill: PID %d survived SIGTERM/SIGKILL escalation; "
                "leaving PID tracked for sweep",
                pid,
            )
        else:
            logger.info("AcpRuntime killed (PID %d)", pid)

            # Untrack the PID so the orphan sweep doesn't chase a dead entry
            # (mirrors AcpClient._reset_state). Best-effort — a leftover entry
            # is only pruned lazily otherwise. _untrack_killed_root retires it
            # by identity when a start token names the line that is ours.
            #
            # Run off the loop: the untrack takes the PID file's exclusive lock
            # and rewrites it through atomic_write, a syscall that blocks the
            # event loop (and so the wait_for timeout that bounds this kill)
            # on a slow disk. Hand it to a worker thread, the same way
            # _prune_dead_descendants below is.
            try:
                await asyncio.to_thread(_untrack_killed_root, pid, self._spawn_start_token)
            except Exception:
                logger.debug("AcpRuntime: PID untracking failed for %s", pid, exc_info=True)

        # Runs on BOTH branches above: whether the root died or survived says
        # nothing about a descendant that left the process group, and the
        # entry of one still running is what the sweep needs to reap it.
        if not root_held:
            # A member whose signal the kernel refused is in no answer above.
            left = functools.partial(_marked_group_members, pid, instance)
            found.update(
                await asyncio.get_running_loop().run_in_executor(subprocess_executor(), left)
            )
        found.pop(pid, None)  # the root has its own checks
        saved_children = {**found, **self._child_pids}
        unlisted = found.keys() - self._child_pids.keys()
        self._child_pids = {}
        survivors: list[int] = []
        if saved_children:
            survivors = await asyncio.to_thread(_prune_dead_descendants, saved_children)
            if survivors:
                logger.warning(
                    "AcpRuntime: retained tracking for %d descendant PID(s) that "
                    "survived teardown; the orphan sweep will reap them: %s",
                    len(survivors),
                    survivors,
                )
                if new := {p: saved_children[p] for p in survivors if p in unlisted}:
                    try:
                        await asyncio.to_thread(_track_child_pids, new, pid)
                    except Exception:
                        logger.warning("AcpRuntime: PIDs %s not recorded", list(new), exc_info=True)
        # A shell command still running is a survivor too: it has no line of its own.
        survivors += [p for p in commands_left if p not in survivors]
        self._process_tree_confirmed_dead = root_confirmed_dead and not survivors
        # What a later evict re-checks: the PIDs this kill could not show gone.
        self._unreaped_pids = tuple(survivors) + ((pid,) if not root_confirmed_dead else ())
        end_prompts_after_teardown(
            dying_instance,
            root_confirmed_dead,
            pid,
            dying_start,
            # A surviving shell command may have no record: then None.
            {p: saved_children.get(p) for p in survivors},
        )
