"""Which KAS background job goes when memory runs out, so the engine does not.

One engine process runs a chat's jobs, so losing the engine loses all of them.

* **Linux.** The kernel's out-of-memory killer takes the biggest process in the engine's
  cgroup scope, and with many small jobs that is the engine. :func:`prefer_for_oom` marks
  a job's processes to be killed first, as the ``tool`` spawns already are.
* **Windows.** Nothing is killed there: allocations fail, in whichever process asks. The
  host memory guard (``session_memory_guard``) cannot stop a tool tree there either, so at
  critical memory it asks :func:`job_relief`, which stops the job that holds the most
  memory through KAS's own cancel (``background_tasks.crew_stop``).
* **macOS.** The kernel swaps and compresses instead, so memory running low stops
  nothing, until the swap volume fills: then the Mac hangs and its watchdog panics it.
  ``background_job_swap_watch`` is the one path that stops a job for it: a thread that
  stops the heaviest jobs while the kernel reports CRITICAL and swap cannot grow. The
  guard's critical pass stops none here (:func:`job_relief`), so a Mac with free disk
  holds no work back for a reading. A job is measured by ``phys_footprint``.

The per-engine memory limit (``background_tasks._rss_relief``) picks the job it stops by
:func:`heaviest_job` on every platform.

Design: ``docs/request-for-change/rfc-host-memory-guard.md`` §4.2.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import Counter
from datetime import datetime
from typing import Any, Awaitable, Callable, Iterable, Sequence

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_job_moves
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import job_leftovers
from kiro_crew.dashboard import gateway_notice as gn

logger = logging.getLogger(__name__)

#: No second job is stopped this soon after one: the guard passes every 5 s while memory
#: is critical, and the first job needs a moment to exit and give its memory back.
RELIEF_GAP_SECS = 10.0

_NOTICE = (
    '⚠ {low}, so Kiro Crew is stopping the background job "{description}" in this chat. '
    "It was one of the background jobs using the most memory ({mb} MB)."
)


# ── the processes of an engine's jobs ──


def _darwin_group_of(pid: int) -> int | None:
    facts = platform_compat.darwin_process_facts(pid)
    return None if facts is None or facts.zombie or facts.pgid <= 0 else facts.pgid


def _job_trees(
    engine_pid: int,
    children_of: Callable[[int], Iterable[int]],
    group_of: Callable[[int], int | None],
) -> dict[int, dict[int, list[int]]]:
    """The commands under *engine_pid*: ``{command's group: {group: its processes}}``.

    KAS runs each shell job in a process group of its own, and the engine's MCP servers
    stay in the engine's. A command is a process group started from the engine's own
    group. A group started from a process of another group (``timeout`` runs its command
    in one) belongs to that group's command, so a command's groups are known from the
    tree, not from when they started.
    """
    own = group_of(engine_pid)
    if own is None:
        return {}
    group_at: dict[int, int | None] = {engine_pid: own}
    pids_of: dict[int, list[int]] = {}
    started_from: dict[int, int | None] = {}  # group -> the group its leader came from
    seen: set[int] = set()
    frontier = [(pid, engine_pid) for pid in children_of(engine_pid)]
    while frontier:
        pid, parent = frontier.pop()
        if pid in seen:
            continue
        seen.add(pid)
        frontier.extend((child, pid) for child in children_of(pid))
        group = group_at[pid] = group_of(pid)
        if group is None or group == own:
            continue
        pids_of.setdefault(group, []).append(pid)
        if pid == group or group not in started_from:
            started_from[group] = group_at.get(parent)

    def command_of(group: int) -> int:
        for _hop in range(len(pids_of)):
            up = started_from.get(group)
            if up is None or up == own or up == group or up not in pids_of:
                break
            group = up
        return group

    trees: dict[int, dict[int, list[int]]] = {}
    for group, pids in pids_of.items():
        trees.setdefault(command_of(group), {})[group] = pids
    return trees


def _linux_job_trees(engine_pid: int) -> dict[int, dict[int, list[int]]]:
    """:func:`_job_trees` from ``/proc``."""
    from kiro_crew.session_pid import _build_child_map

    def group_of(pid: int) -> int | None:
        info = platform_compat.read_proc_stat(pid)  # bytes: a non-UTF-8 name cannot break it
        return None if info is None else info.pgrp

    child_map = _build_child_map()
    return _job_trees(engine_pid, lambda pid: child_map.get(pid, ()), group_of)


def darwin_job_groups(engine_pid: int) -> list[tuple[tuple[int, ...], float, int]]:
    """``(process groups, start time, memory MiB)`` of each command under *engine_pid*.

    The groups are the command's own first, then those it started. From libproc, each
    process measured by its ``phys_footprint``. ``ps`` RSS is not used: it leaves out the
    swapped and compressed pages, which under memory pressure are most of a job's memory.
    Blocking; never starts a process.
    """
    found: list[tuple[tuple[int, ...], float, int]] = []
    trees = _job_trees(
        engine_pid, lambda pid: platform_compat.darwin_child_pids(pid) or (), _darwin_group_of
    )
    for command, groups in trees.items():
        facts = platform_compat.darwin_process_facts(command)
        if facts is None:
            continue
        held = [
            platform_compat.proc_phys_footprint_bytes_for_pid(pid)
            for pids in groups.values()
            for pid in pids
        ]
        if all(size is None for size in held):
            continue
        mib = sum(size or 0 for size in held) // (1024 * 1024)
        pgids = (command, *(group for group in groups if group != command))
        found.append((pgids, facts.start_secs, mib))
    return found


#: ``(start time, resident MiB, held MiB)`` of one command (:func:`job_groups`).
JobGroup = tuple[float, int, int]


def job_groups(engine_pid: int) -> list[JobGroup]:
    """Each command *engine_pid* started, with all below it, as a :data:`JobGroup`.

    The start time is the command's own process's, in epoch seconds. A command is a
    process group with those it started on Linux and macOS (:func:`_job_trees`) and a
    direct child of the engine on Windows. Blocking; empty where nothing could be read.

    On Linux the resident size counts a page the command's processes share once in each
    of them, as the engine's total does. The held size is PSS, which splits a page among
    all the processes that share it, in the command or not; a process whose PSS cannot be
    read counts there by its resident size. macOS and Windows have one measure, which is
    both sizes.
    """
    if engine_pid <= 1:
        return []
    if platform_compat.IS_WINDOWS:
        from kiro_crew.session_pid_rss import windows_child_trees

        return [(started, mib, mib) for started, mib in windows_child_trees(engine_pid)]
    if platform_compat.IS_MACOS:
        return [(started, mib, mib) for _groups, started, mib in darwin_job_groups(engine_pid)]
    if not platform_compat.IS_LINUX:
        return []
    from kiro_crew.session_pid import _PAGE_SIZE, _read_rss_pages

    # Both clocks once, before the walk: what the walk takes must not date a start earlier.
    now, boot_now = time.time(), platform_compat.boottime_now()
    found: list[JobGroup] = []
    for leader, groups in _linux_job_trees(engine_pid).items():
        info = platform_compat.read_proc_stat(leader)
        if info is None or info.start_ticks is None:
            continue
        age = platform_compat.process_age_secs(info.start_ticks, now=boot_now)
        if age is None:
            continue
        resident = held = 0
        for pid in (pid for pids in groups.values() for pid in pids):
            size = _read_rss_pages(pid) * _PAGE_SIZE
            pss_kb = platform_compat._proc_pss_kb(pid)
            resident += size
            held += pss_kb * 1024 if pss_kb >= 0 else size
        found.append((now - age, resident // (1024 * 1024), held // (1024 * 1024)))
    return found


# ── Linux: the kernel takes a job before the engine ──

#: The most passes over one engine's jobs: a process forked before its parent was marked
#: is found by the next pass.
_MARK_PASSES = 3


def prefer_for_oom(engine_pid: int) -> None:
    """Mark every job process under *engine_pid* to be the kernel's first kill. Blocking.

    ``oom_score_adj`` 1000, which what they start later inherits. Raising it needs no
    privilege. Never raises: a process that is gone, or refuses, is passed over.
    """
    if not platform_compat.IS_LINUX or engine_pid <= 1:
        return
    for _ in range(_MARK_PASSES):
        marked = False
        for groups in _linux_job_trees(engine_pid).values():
            for pid in (pid for pids in groups.values() for pid in pids):
                marked = _mark_for_oom(f"/proc/{pid}/oom_score_adj") or marked
        if not marked:
            return


def _mark_for_oom(path: str) -> bool:
    """Whether this call raised the score at *path* to 1000."""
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
        return False


def _on_job_start(state: Any) -> bt.Listener:
    """The store listener that marks a job's processes when it first runs."""
    # Each running job marked, by (session, job). Pruned against the store whenever one
    # is added, so a job the store forgot or evicted without an end is let go too.
    seen: set[tuple[str, str]] = set()

    async def mark(pid: int) -> None:
        try:
            await asyncio.to_thread(prefer_for_oom, pid)
        except Exception:  # noqa: BLE001 -- the job runs on, unmarked
            logger.debug("background job: OOM preference not set", exc_info=True)

    def heard(session_id: str, task: bt.BackgroundTask) -> None:
        key = (session_id, task.id)
        if task.backend != bt.BACKEND_KAS or task.status != bt.STATUS_RUNNING:
            seen.discard(key)
            return
        if key in seen:
            return
        for gone in [k for k in seen if not _still_running(*k)]:
            seen.discard(gone)
        seen.add(key)
        from kiro_crew.dashboard import background_tasks as jobs  # it imports this module

        pid = _engines(state)(session_id)
        if pid > 1:
            jobs._spawn(state, mark(pid))

    return heard


def _still_running(session_id: str, task_id: str) -> bool:
    task = bt.STORE.get(session_id, task_id)
    return task is not None and task.status == bt.STATUS_RUNNING


# ── which job holds how much ──


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


#: KAS moves a call still running after this long to the background, and names that
#: moment as the job's start: its process started this much earlier.
_AUTO_MOVE_SECS = job_leftovers.KAS_AUTO_MOVE_SECS
#: How far a command's start may be from the one its job's start names.
_JOB_START_SLACK_SECS = 5.0


def match_groups(
    starts: list[float | None],
    group_starts: list[float],
    *,
    asked: Sequence[float | None] = (),
) -> dict[int, int]:
    """Which job each command group belongs to: ``{group index: job index}``.

    *starts* are the jobs' own start times (epoch seconds, None when unknown) and
    *group_starts* their commands'. KAS reports no pid for a job, only when it started.
    A group is a job's when the job's start is within :data:`_JOB_START_SLACK_SECS` of
    the group's own, or of :data:`_AUTO_MOVE_SECS` after it. Nearest first, each job gets
    one group, so jobs started together do not lose theirs to one of them. A group no job
    matched one to one is no job's: it may be a command still running in the foreground.

    *asked* holds, for each job a person moved, when the move was asked; such a job's
    start is its command's own (:func:`job_start`). KAS starts a step's next foreground
    command only after the ask, so the job's group began within the slack of its start and
    before the ask. Such a job takes part with that group alone, and only when no other group
    fits the job and no other moved job fits the group: a group nearer to another job is
    still that job's.
    shortcut: jobs started in the same instant may get each other's group; match by pid
    once KAS names it.
    """
    moved = {i: when for i, when in enumerate(asked) if when is not None}
    fits = [
        (abs(when - started), g, i)
        for i, ask in moved.items()
        if (when := starts[i]) is not None
        for g, started in enumerate(group_starts)
        if started <= ask and abs(when - started) <= _JOB_START_SLACK_SECS
    ]
    of_group, of_job = Counter(g for _gap, g, _i in fits), Counter(i for _gap, _g, i in fits)
    near = [(gap, g, i) for gap, g, i in fits if of_group[g] == of_job[i] == 1]
    near += [
        (gap, g, i)
        for i, when in enumerate(starts)
        if when is not None and i not in moved
        for g, started in enumerate(group_starts)
        if (gap := min(abs(when - started), abs(when - started - _AUTO_MOVE_SECS)))
        <= _JOB_START_SLACK_SECS
    ]
    near.sort()
    owner: dict[int, int] = {}
    taken: set[int] = set()
    for _gap, g, i in near:
        if g not in owner and i not in taken:
            owner[g] = i
            taken.add(i)
    return owner


def job_start(task: bt.BackgroundTask) -> float | None:
    """When *task*'s command started, as a match reads it; None when that is unknown.

    KAS's start of the job, in epoch seconds. For a job a person moved to the background
    while its call ran, KAS names the move as its start, and the command that started
    nearest that moment may be another one: the start is then the call's own
    (``agent_sdk.background_job_moves``). Unknown while KAS has not named the job's call
    (``_kiro/job/update`` names only the job, and the call's card follows at once): until
    then nothing says it was not moved by hand.
    """
    if task.tool_call_id is None:
        return None
    move = background_job_moves.move_of(bt.STORE, task)
    return _epoch(task.started_at) if move is None else move.began


def move_asked(task: bt.BackgroundTask) -> float | None:
    """When a person asked to move *task*; None for any other job (:func:`match_groups`)."""
    move = background_job_moves.move_of(bt.STORE, task)
    return None if move is None else move.asked


def _group_of_each(
    running: list[bt.BackgroundTask], groups: list[JobGroup]
) -> list[JobGroup | None]:
    """The group of each of *running*, in its order; None for a job no group matched.

    The groups are matched to the jobs by :func:`match_groups`, each job by its command's
    own start (:func:`job_start`). A command's group already holds every group it started
    (:func:`job_groups`).
    """
    found: list[JobGroup | None] = [None] * len(running)
    owner = match_groups(
        [job_start(task) for task in running],
        [group[0] for group in groups],
        asked=[move_asked(task) for task in running],
    )
    for g, i in owner.items():
        found[i] = groups[g]
    return found


def job_sizes(running: list[bt.BackgroundTask], groups: list[JobGroup]) -> list[int | None]:
    """The resident MiB of each of *running*, in its order; None for one no group matched."""
    return [None if group is None else group[1] for group in _group_of_each(running, groups)]


def heaviest_job(
    running: list[bt.BackgroundTask], groups: list[JobGroup], over_mb: int
) -> bt.BackgroundTask | None:
    """The job to stop for an engine *over_mb* above its limit; None when none matched.

    Of the jobs whose resident size alone covers *over_mb*, the one that holds the most;
    when none covers it, the one with the largest resident size.

    The limit is compared with a resident total. A job that holds much and reads little
    can leave that total over the limit, and the next tick then stops another job. While
    the sizes hold steady and a stop ends the whole job, this stops no more jobs than
    taking the largest resident size each time. The total is read before the jobs are, so
    that is not promised for sizes that move in between.

    On Linux the held size is the measured PSS. The highest is not always the job whose
    stop frees the most: a page shared with a process outside the job stays in memory.
    """
    sized = [(t, g) for t, g in zip(running, _group_of_each(running, groups)) if g is not None]
    enough = [(t, resident, held) for t, (_start, resident, held) in sized if resident >= over_mb]
    if enough:
        # Held sizes equal to the MiB rank by resident size: which holds more is not known.
        return max(enough, key=lambda found: (found[2], found[1]))[0]
    return max(sized, key=lambda found: found[1][1])[0] if sized else None


def stoppable(task: bt.BackgroundTask) -> bool:
    """Whether a memory stop may ask for *task*: a running KAS job no Crew stop asked for."""
    return (
        task.backend == bt.BACKEND_KAS
        and task.status == bt.STATUS_RUNNING
        and task.stop_reason is None
        and not task.stop_failed
    )


# ── Windows: at critical memory, one job stops ──


def _engines(state: Any) -> Callable[[str], int]:
    """Which engine process runs an ACP session: its pid, or 0 when it is not known.

    The pids are the ones the memory guard reads for the live sessions
    (``session_memory_guard_hold.session_engines``), read once, now. A session is found
    by its own id; a cron run's or a sub-agent's session on an engine a live session
    holds is found by that engine.
    """
    from kiro_crew.dashboard import background_tasks as jobs  # it imports this module
    from kiro_crew.session_memory_guard_hold import session_engines

    sessions = getattr(state, "sessions", None)
    try:
        engines = session_engines(sessions) if sessions is not None else []
    except Exception:  # noqa: BLE001 -- no engine known: nothing is marked or measured
        logger.debug("background job: the engines could not be read", exc_info=True)
        engines = []
    by_session = {acp_id: pid for acp_id, _runtime, pid in engines if acp_id}

    def pid_of(session_id: str) -> int:
        pid = by_session.get(session_id)
        if pid is None and engines:
            client = bt._session_client(jobs._provider_for(state, session_id))
            runtime = getattr(client, "_runtime", None)
            if runtime is not None:
                pid = next((p for _id, held, p in engines if held is runtime), None)
        return pid if isinstance(pid, int) else 0

    return pid_of


def job_relief(
    state: Any, clock: Callable[[], float] = time.monotonic
) -> Callable[[str], Awaitable[bool]]:
    """What a guard pass awaits, on the loop, to stop the job that holds the most memory.

    A pass asks it at critical memory on a host where it can read no tool tree. It stops
    nothing on macOS, where ``background_job_swap_watch`` is the one path that stops a job
    for memory: there critical memory with swap that can still grow stops nothing.

    It takes the guard's own words for the memory reading, which open the chat's notice,
    and answers whether a job is stopping. One pass runs at a time
    (``session_memory_guard.request``), so two never overlap.
    """
    last_stop = float("-inf")

    async def relieve(low: str) -> bool:
        nonlocal last_stop
        from kiro_crew.dashboard import background_tasks as jobs  # it imports this module
        from kiro_crew.executors import guard_executor
        from kiro_crew.session_memory_guard import TREE_FLOOR_MB

        if platform_compat.IS_MACOS:
            return False
        if clock() - last_stop < RELIEF_GAP_SECS:
            return True
        engine_of = _engines(state)
        by_engine: dict[int, list[tuple[str, bt.BackgroundTask]]] = {}
        for session_id in bt.STORE.busy_session_ids():
            running = [t for t in bt.STORE.running(session_id) if t.backend == bt.BACKEND_KAS]
            pid = engine_of(session_id) if running else 0
            if pid > 1:
                by_engine.setdefault(pid, []).extend((session_id, t) for t in running)
        loop = asyncio.get_running_loop()
        measured: list[tuple[int, str, bt.BackgroundTask]] = []
        for pid, owned in by_engine.items():
            groups = await loop.run_in_executor(guard_executor(), job_groups, pid)
            # Every running job is matched, so the memory of one that cannot be stopped
            # is never credited to another.
            sizes = job_sizes([task for _sid, task in owned], groups)
            measured += [(mb, sid, t) for (sid, t), mb in zip(owned, sizes) if mb is not None]
        # Read after the measuring: a job may have ended, or its stop begun, meanwhile.
        measured = [
            (mb, sid, task)
            for mb, sid, task in measured
            if bt.STORE.get(sid, task.id) is task and stoppable(task)
        ]
        total = sum(mb for mb, _sid, _task in measured)
        if total < TREE_FLOOR_MB:
            return False  # the jobs are not what fills the host
        # Only a job whose session the stop can reach may be chosen; else it is chosen again
        # on every pass and nothing is stopped.
        reachable = [m for m in measured if jobs._provider_for(state, m[1]) is not None]
        if not reachable:
            return False
        mb, session_id, victim = max(reachable, key=lambda found: found[0])
        description = victim.description or victim.id
        notice = _NOTICE.format(low=low, description=description, mb=mb)
        # The dashboard draws its own copy from the token; the English is for the rest.
        token = gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_BACKGROUND_JOB_MEMORY_STOPPED, description=description, mb=mb
        )
        if not jobs.crew_stop(
            state, session_id, victim, bt.STOP_MEMORY_WATCHDOG, notice, notice_meta=token
        ):
            return False
        last_stop = clock()
        logger.warning(
            "Memory guard: %s; stopping background job %s session=%s job_mb=%d "
            "measured_jobs=%d measured_mb=%d",
            low,
            victim.id,
            bt.STORE.session_key_of(session_id) or session_id,
            mb,
            len(measured),
            total,
        )
        return True

    return relieve


def install(state: Any) -> Callable[[], None]:
    """Mark jobs as they start and give the memory guard :func:`job_relief`; the undo."""
    undo_listener = bt.STORE.add_global_listener(_on_job_start(state))
    sessions = getattr(state, "sessions", None)
    if sessions is not None:
        sessions.memory_guard_job_relief = job_relief(state)

    def undo() -> None:
        undo_listener()
        if sessions is not None:
            sessions.memory_guard_job_relief = None

    return undo
