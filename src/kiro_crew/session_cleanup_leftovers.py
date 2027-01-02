"""Leftover-process half of the RSS ceiling tick.

A shell command run under a timeout kills only its direct child. A job that child
started is reparented to init and drops out of the runtime's process tree, but it
keeps the runtime's session id, because the runtime is spawned as a session leader.
``session_pid.find_session_leftovers`` names those processes, and the ceiling's
measurement already counts them. This module is what the ceiling does with them:

* An idle session recycled over the ceiling ends them once its runtime is gone
  (:func:`end_after_recycle`). A leftover still in the runtime's process group is
  already ended by the runtime's own group signal; this reaches the ones that
  left the group too (a job started under ``set -m``).
* A session over the ceiling with a turn in flight is never recycled, so its
  leftovers are logged with pid, size and name, and the person watching it gets
  one notice per turn (:func:`report_busy_sessions`). Ending them mid-turn is
  opt-in behind ``session.watchdog_end_leftovers_mid_turn``, off by default: a
  leftover can be work the agent started on purpose, such as a dev server.

Windows has no sessions: there a leftover is a member of the runtime's Job object
outside its lineage-validated tree, such as a process whose parent exited. Nothing
ends one mid-turn there (:func:`can_end_leftovers`); ending the runtime ends its
job, so the notice promises only the recycle after the turn.

The functions take the :class:`~kiro_crew.session_cleanup.SessionCleanup` instance
as ``cleanup`` and read ``cleanup._owner``, ``cleanup._deps`` and ``cleanup.state``,
as :mod:`kiro_crew.session_cleanup_spare` does.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew import _process_group_supervisor, session_pid
from kiro_crew.session_cleanup_spare import note_rss_measured, rss_limit_for

if TYPE_CHECKING:
    from kiro_crew.session_cleanup import SessionCleanup
    from kiro_crew.session_pid_rss import SessionLeftovers

#: Processes a notice names; the log line names every one.
NOTICE_MAX_LISTED = 5


def end_mid_turn_enabled(cfg: object) -> bool:
    """``session.watchdog_end_leftovers_mid_turn``, read at each tick; only ``True`` is on."""
    return getattr(getattr(cfg, "session", None), "watchdog_end_leftovers_mid_turn", False) is True


def describe(leftovers: SessionLeftovers, limit: int | None = None) -> str:
    """``pid 4242 python3 (1100 MB), ...``, largest first, cut to *limit* entries."""
    items = sorted(leftovers.items, key=lambda item: item.rss_mb, reverse=True)
    shown = items if limit is None else items[:limit]
    text = ", ".join(f"pid {item.pid} {item.name} ({item.rss_mb} MB)" for item in shown)
    if len(items) > len(shown):
        text += f" and {len(items) - len(shown)} more"
    return text


def can_end_leftovers() -> bool:
    """Whether this host can end a leftover: the pinned terminator signals only through a
    Linux pidfd, which a kernel before 5.3 or a seccomp filter refuses."""
    return session_pid.platform_compat.IS_LINUX is True and _process_group_supervisor.can_reap()


def leftover_notice(
    leftovers: SessionLeftovers,
    ceiling_mb: int,
    ended: int | None,
    *,
    can_end: bool,
    ends_with_session: bool = False,
) -> str:
    """The one chat notice a turn gets about its leftovers.

    *ended* is None when ending them mid-turn is off, else how many were ended.
    *can_end* is False on a host that cannot end them at all, where the notice
    promises nothing, unless *ends_with_session* says the session's own teardown
    ends them (Windows: ending the runtime ends its Job object), where it promises
    only that.
    """
    total = sum(item.rss_mb for item in leftovers.items)
    lead = (
        f"Processes that this session's commands left running hold {total} MB, and the "
        f"session is over its memory limit of {ceiling_mb} MB: "
        f"{describe(leftovers, NOTICE_MAX_LISTED)}. They are outside the agent's process "
        "tree, so they keep running after the command that started them ended."
    )
    after_turn = (
        "The watchdog does not recycle a session during a turn; it ends them with the "
        "session when it recycles it after this turn."
    )
    if not can_end and ends_with_session:
        return f"{lead} {after_turn}"
    if not can_end:
        return (
            f"{lead} The watchdog cannot end them safely on this host, so they keep "
            "running until they exit or are ended by hand."
        )
    if ended is None:
        return (
            f"{lead} {after_turn} To end them during a turn, turn on "
            "session.watchdog_end_leftovers_mid_turn."
        )
    if ended:
        return f"{lead} {ended} of them were ended (session.watchdog_end_leftovers_mid_turn)."
    return f"{lead} They could not be ended on this host."


def spawned_start_id(session: Any) -> str | None:
    """The start identity *session*'s client recorded for its runtime at spawn."""
    client = getattr(getattr(session, "provider", None), "client", None)
    start = getattr(client, "_start_time", None)
    return start if isinstance(start, str) and start else None


def holds_own_runtime(pid: int, session: Any) -> bool | None:
    """Whether *pid* is still the process *session*'s client spawned.

    A client keeps its runtime's pid after the runtime exits, so the number can name
    another process. None when either start identity is unknown; act only on True.
    """
    spawned = spawned_start_id(session)
    live = session_pid.platform_compat.get_process_start_id(pid)
    return None if spawned is None or live is None else live == spawned


def _can_measure_runtime(pid: int, session: Any) -> bool:
    """Read only our runtime, a gone pid, or a host that cannot read any process."""
    own = holds_own_runtime(pid, session)
    if own is not None:
        return own
    return (
        not session_pid.platform_compat.pid_exists(pid)
        or session_pid.platform_compat.get_process_start_id(os.getpid()) is None
    )


async def own_tree_mb(
    cleanup: SessionCleanup,
    pid: int,
    session: Any,
    measure: Callable[[int], int],
    rss_by_pid: dict[int, int],
    loop: asyncio.AbstractEventLoop,
) -> int | None:
    """The tree size of *session*'s runtime *pid*, through the tick's ``rss_by_pid`` cache.

    None, with nothing cached, when *pid* names a stranger or a live process whose
    identity cannot be read. A gone pid, and any pid on a host that can read no process,
    still go to *measure*: neither reading can be a stranger's. A gone runtime's size is
    0 even so: what its leftover jobs hold is not the size of a worker that runs.
    Ownership is checked before and after reading and before using a cached size.
    """
    rss = rss_by_pid.get(pid)
    if not _can_measure_runtime(pid, session):
        return None
    if rss is None:
        rss = await loop.run_in_executor(cleanup._deps.get_maintenance_executor(), measure, pid)
        if not _can_measure_runtime(pid, session):
            return None
        if not holds_own_runtime(pid, session) and not session_pid.platform_compat.pid_exists(pid):
            rss = 0
        rss_by_pid[pid] = rss
        note_rss_measured(pid, rss)
    return rss


async def snapshot(
    cleanup: SessionCleanup, pid: int, session: Any, loop: asyncio.AbstractEventLoop
) -> SessionLeftovers | None:
    """The leftovers of *session*'s runtime *pid*, read off the loop.

    None when unreadable, or when the process read is not the one the session spawned.
    """
    try:
        found = await loop.run_in_executor(
            cleanup._deps.get_maintenance_executor(), session_pid.find_session_leftovers, pid
        )
    except Exception:
        cleanup._deps.logger.debug("Leftover-process read failed for pid %s", pid, exc_info=True)
        return None
    if found is None or found.root_start != spawned_start_id(session):
        return None
    return found


async def _end(
    cleanup: SessionCleanup,
    pid: int,
    leftovers: SessionLeftovers,
    loop: asyncio.AbstractEventLoop,
    *,
    only_if_root_gone: bool,
) -> int:
    try:
        return await loop.run_in_executor(
            cleanup._deps.get_maintenance_executor(),
            lambda: session_pid.end_session_leftovers(
                pid, leftovers, only_if_root_gone=only_if_root_gone
            ),
        )
    except Exception:
        cleanup._deps.logger.warning(
            "Could not end the leftover processes of runtime %s", pid, exc_info=True
        )
        return 0


async def end_after_recycle(
    cleanup: SessionCleanup,
    key: str,
    pid: int,
    leftovers: SessionLeftovers | None,
    loop: asyncio.AbstractEventLoop,
) -> None:
    """End *leftovers*, read before *key* was recycled, once runtime *pid* is gone.

    Nothing is signalled while *pid* is still the process it was: a runtime a
    co-tenant keeps alive keeps its processes too.
    """
    if leftovers is None or not leftovers.items:
        return
    ended = await _end(cleanup, pid, leftovers, loop, only_if_root_gone=True)
    if ended:
        cleanup._deps.logger.warning(
            "RSS recycle: ended %d leftover process(es) of session %s outside its "
            "runtime's tree: %s",
            ended,
            key,
            describe(leftovers),
        )


async def report_busy_sessions(
    cleanup: SessionCleanup,
    busy: list[tuple[str, int, Any]],
    measure: Callable[[int], int] | None,
    rss_by_pid: dict[int, int],
    loop: asyncio.AbstractEventLoop,
) -> None:
    """Log and surface the leftovers of each session over the ceiling mid-turn.

    A turn is never recycled, so this is the one place a leftover holding the
    memory of a running turn is named. The log line fires again only when the set
    of leftover pids changes, and the notice once per turn: a key leaves the record
    when its turn releases the session (``SessionAllocationService.release``), or
    on the first tick that finds it idle. ``rss_by_pid`` is the tick's per-runtime
    cache, shared with the recycle pass.
    """
    noticed: dict[str, frozenset[int]] = cleanup.state.leftover_noticed
    busy_keys = {key for key, _, _ in busy}
    for key in [key for key in noticed if key not in busy_keys]:
        del noticed[key]
    ceiling = cleanup.state.rss_max_mb
    if not busy or measure is None or not ceiling:
        return
    end_mid_turn = end_mid_turn_enabled(cleanup._owner._cfg)
    can_end = can_end_leftovers()
    for key, pid, session in busy:
        try:
            rss = await own_tree_mb(cleanup, pid, session, measure, rss_by_pid, loop)
            if rss is None:
                continue
            # Scaled by the chat leases on the pid, as the idle pass scales it: a
            # shared runtime's tree holds every co-tenant's memory.
            limit = rss_limit_for(cleanup, pid, rss)
            if rss <= limit:
                continue
            leftovers = await snapshot(cleanup, pid, session, loop)
            if leftovers is None or not leftovers.items:
                continue
            pids = frozenset(item.pid for item in leftovers.items)
            if noticed.get(key) != pids:
                cleanup._deps.logger.warning(
                    "RSS ceiling: session %s tree rss=%dMB exceeds %dMB during a turn; "
                    "processes outside its runtime's tree hold memory: %s",
                    key,
                    rss,
                    limit,
                    describe(leftovers),
                )
            # The opt-in is honoured on every tick, not only when the set changes:
            # turning it on mid-turn ends leftovers that were already reported.
            ended: int | None = None
            if can_end and end_mid_turn:
                ended = await _end(cleanup, pid, leftovers, loop, only_if_root_gone=False)
                if ended:
                    cleanup._deps.logger.warning(
                        "RSS ceiling: ended %d leftover process(es) of session %s mid-turn "
                        "(session.watchdog_end_leftovers_mid_turn)",
                        ended,
                        key,
                    )
            first = key not in noticed
            noticed[key] = pids
            callback = getattr(cleanup._owner, "on_leftover_memory", None)
            if first and callback is not None:
                callback(
                    key,
                    leftover_notice(
                        leftovers,
                        limit,
                        ended,
                        can_end=can_end,
                        # Windows cannot end one mid-turn, but ending the
                        # runtime ends its Job object.
                        ends_with_session=cleanup._deps.is_windows(),
                    ),
                )
        except Exception:
            cleanup._deps.logger.exception("Leftover-process report failed for session %s", key)
