"""Stopping a child whose shared scratch directory was refused during its spawn.

:func:`kiro_crew.acp.launch.launch` checks the refusal before it builds the
child's scratch window (:func:`_drop_a_refused_shared_scratch`) and again once the
process exists. A child started in the
gap between the two is stopped here before the session uses it, and a respawn's
work directory is moved out of the refused directory.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import agent_scratch_trees, platform_compat
from kiro_crew.acp.transport_errors import AcpError

if TYPE_CHECKING:
    from kiro_crew.acp.launch import LaunchHost, LaunchRequest


async def _leave_a_refused_scratch_cwd(
    host: LaunchHost, request: LaunchRequest, refused: Path, scratch_hop: Any, log: Any
) -> None:
    """Move a work directory inside *refused* out of it before a respawn.

    Only a respawn calls this, whether *refused* was its own directory or one it
    inherited. The process this one replaces ran with *refused* mounted, so a cwd inside it was readable; refusing the directory across session
    trees takes the mount away, and the child could not read its own cwd. It starts in the default directory, the one
    a fresh start uses. A first start that inherited *refused* keeps its explicit cwd
    and fails loudly, as ``fallback_hidden_cwd`` in ``get_or_create`` requires.
    The sandbox-off and Windows cases keep the cwd by the rule the resume path
    applies (``_stored_cwd_is_hidden_scratch``), judged for the backend this spawn
    runs (``request.backend``), so an ``agent.harness_sandbox`` floor on it moves the cwd.
    """
    from kiro_crew.config.paths import KEYLESS_WORK_DIR_NAME, data_home
    from kiro_crew.session_allocation_parts.scratch_cwd import _stored_cwd_is_hidden_scratch

    cwd = str(host._work_dir)

    def hidden_inside_refused() -> bool:
        inside = Path(os.path.realpath(cwd)).is_relative_to(os.path.realpath(refused))
        return inside and _stored_cwd_is_hidden_scratch(
            cwd, None, request.scratch_label, request.backend
        )

    if not await scratch_hop(hidden_inside_refused):
        return
    default = data_home() / KEYLESS_WORK_DIR_NAME
    await scratch_hop(functools.partial(default.mkdir, parents=True, exist_ok=True))
    log.warning(
        "agent-scratch: work directory %s is inside refused %r; spawning in %s",
        cwd,
        refused.name,
        default,
    )
    host._work_dir = default
    host._spawn_work_dir = str(default)


def _is_a_respawn(host: LaunchHost) -> bool:
    """Whether a process of *host* already ran, with its windows mounted.

    Read off its own record, not ``_scratch_dir``: a start whose allocation failed ran
    with no directory of its own and is still the process this one replaces.
    """
    return bool(getattr(host, "_launched_before", False))


async def _drop_a_refused_shared_scratch(
    host: LaunchHost, request: LaunchRequest, respawn: bool, scratch_hop: Any, log: Any
) -> None:
    """Unset *host*'s shared directory before the spawn when it is refused across trees.

    A directory refused across session trees is never remounted, a respawn of a
    process that already ran in it included: the spawn starts in the fresh directory
    already allocated, and only a *respawn* moves its cwd out of the refused one.
    """
    shared = host._shared_scratch
    if shared is None:
        return
    settled = await agent_scratch_trees.resolve_open_ownership(shared)
    if settled and not await scratch_hop(agent_scratch_trees.refused_across_trees, shared):
        return
    log.warning("agent-scratch: %r is quarantined; spawning in a fresh directory", shared.name)
    host._shared_scratch = None
    if respawn:
        await _leave_a_refused_scratch_cwd(host, request, shared, scratch_hop, log)


async def _stop_child(
    process: asyncio.subprocess.Process,
    log: Any,
    instance: str = "",
) -> None:
    """Kill *process*'s tree and wait a bounded time for it to exit.

    On Windows the child holds a cleanup admission from its spawn, which only the
    owned-tree drain releases; a kill by pid would pin it until a restart.
    *instance* is the ``KIROCREW_SPAWN_INSTANCE`` the spawn put on the child's
    environment, which vouches for each member of its group, the leader included.
    """
    if platform_compat.IS_WINDOWS:
        try:
            await platform_compat.terminate_windows_asyncio_tree(process)
        except platform_compat.WindowsTreeDrainPending as exc:
            log.warning(
                "agent-scratch: the stopped child %d's tree is still draining "
                "(%d member(s) pending cleanup); the cleanup sweep keeps reaping it",
                process.pid,
                exc.pending,
            )
        except (OSError, asyncio.TimeoutError):
            log.warning(
                "agent-scratch: Windows tree cleanup incomplete for the stopped child %d",
                process.pid,
                exc_info=True,
            )
        return
    # No signal goes by the bare pid or group number: asyncio's child watcher reaps
    # in a thread and sets ``returncode`` a loop step later, so for that step the
    # number may already name another process. The group's members, the leader
    # included while it runs, are found by the spawn's instance token and each is
    # signalled pinned to its start (``signal_orphaned_spawn_group``, off the loop);
    # with no token or no vouching member, that signals nothing.
    from kiro_crew.session_pid_provider_kill import (
        group_vouching_available,
        signal_orphaned_spawn_group,
    )

    if instance:
        await asyncio.to_thread(
            signal_orphaned_spawn_group, process.pid, platform_compat.SIGKILL, instance
        )
        if not await asyncio.to_thread(group_vouching_available):
            # No member's group or environment can be read here, so nothing vouched
            # for a helper the child forked: it is reported, never guessed at.
            log.warning(
                "agent-scratch: the stopped child %d's process group could not be read; "
                "a helper it forked is left to the orphan sweep",
                process.pid,
            )
    if process.returncode is not None:
        return
    # The direct child once more through asyncio's own handle, which refuses a child
    # it has seen exit (the host where the vouch cannot be read, or no token).
    with contextlib.suppress(OSError, ProcessLookupError):
        process.kill()
    try:
        await asyncio.wait_for(process.wait(), platform_compat.REAP_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        log.warning("agent-scratch: the stopped child %d did not exit in time", process.pid)


async def _stop_a_child_that_mounted_a_refused_tree(
    host: LaunchHost,
    request: LaunchRequest,
    process: asyncio.subprocess.Process,
    respawn: bool,
    scratch_hop: Any,
    log: Any,
    instance: str = "",
) -> None:
    """Stop a child whose shared directory was refused while it was being spawned.

    The refusal is checked before the window is built, and a co-owner's resume can
    mark the directory between that check and the process existing. A child started
    in that gap holds a window into a refused directory, so it is stopped before
    the session uses it and the spawn fails; the next spawn mounts a fresh directory.
    Only a *respawn* moves its cwd out of the refused directory, as before the
    spawn: a first start keeps its explicit cwd, so its retry fails loudly instead
    of running elsewhere. A mark that lands after this check finds a running
    process, which no refusal stops.
    """
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    shared = host._shared_scratch
    if shared is None:
        return

    async def teardown(leave: bool) -> None:
        # Nothing has recorded the child yet, so this is the only place that can
        # stop it and release what the spawn bound: one unit a cancellation
        # cannot cut short (``run_to_completion`` re-raises it once done).
        try:
            await _stop_child(process, log, instance)
            if leave:
                await _leave_a_refused_scratch_cwd(host, request, shared, scratch_hop, log)
        finally:
            await host._discard_bound_workspace()
            host._discard_sandbox_cleanup()

    try:
        refused = await scratch_hop(agent_scratch_trees.refused_across_trees, shared)
        if not refused:
            # Ownership evidence written while the child spawned (a co-owner that
            # moved to another tree) is weighed again, as the check before the spawn did.
            try:
                refused = not await agent_scratch_trees.resolve_open_ownership(shared)
            except OSError:
                refused = True
    except BaseException:
        # Cancelled or failed mid-check: the child is running, so it is stopped
        # here rather than leaked.
        await run_to_completion(teardown(False))
        raise
    if not refused:
        return
    log.warning("agent-scratch: %r was refused during the spawn; stopping the child", shared.name)
    host._shared_scratch = None
    await run_to_completion(teardown(respawn))
    raise AcpError(
        f"the scratch directory {shared.name!r} was refused during the spawn; "
        "the next spawn starts in a fresh directory",
        transient=True,
    )
