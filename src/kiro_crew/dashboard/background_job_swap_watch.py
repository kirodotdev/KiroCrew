"""On macOS, stop the heaviest background jobs before the swap volume fills.

A Mac whose disk is nearly full cannot add swap files. When background jobs then outgrow
memory the swap room runs out in seconds, every process slows through paging, and with
many jobs of a like size the kernel ends none of them: the Mac stops answering
(``docs/request-for-change/rfc-host-memory-guard.md`` §4.6). The gateway's event loop is
one of the processes that stall, so a stop that waits for it comes too late.

:class:`SwapWatch` is a daemon thread that reads the kernel's pressure level and the
room swap has left once a second. While the level is CRITICAL and the room is under
``platform_compat.MACOS_SWAP_GROWTH_MARGIN_BYTES`` it kills the process groups of the
heaviest background jobs, heaviest first, until the jobs it stopped add up to the room
it wants back (:func:`plan`). It waits for neither the loop nor the engine. The loop
gives it the jobs it may stop (:meth:`SwapWatch.set_jobs`) and, once it runs again,
records each stop and tells the job's chat (:func:`_report`).

It is the one path that stops a job for memory on macOS: the memory guard's critical
pass stops none there (``background_job_relief.job_relief``). Every other Crew stop (the
2-hour limit, the per-engine memory limit, an ended grant) goes through
``background_tasks.crew_stop``, and a job has one stop only: the thread and ``crew_stop``
each :func:`claim` the job first, and the one that loses leaves the job and its notice to
the winner. macOS only: elsewhere :func:`install` does nothing and :func:`claim` always
succeeds.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_job_relief as relief
from kiro_crew.dashboard import gateway_notice as gn

logger = logging.getLogger(__name__)

#: How often the thread reads the level and the room.
POLL_SECS = 1.0
#: The room a pass wants back: twice the margin, so one pass usually ends the episode.
TARGET_ROOM_BYTES = 2 * platform_compat.MACOS_SWAP_GROWTH_MARGIN_BYTES
#: The span the room's fall is measured over, and how much of that fall a pass adds to
#: what it frees: the jobs left keep growing while the stopped ones exit.
FALL_WINDOW_SECS = 5.0
FALL_AHEAD_SECS = 10.0
#: The least time between two passes, so a killed group has a moment to exit.
PASS_GAP_SECS = 2.0
#: How long what a pass stopped counts as already freed: a killed job's pages are not all
#: back at once, and counting it again would stop another job for the same room.
STOPPED_COUNTS_SECS = 10.0
#: How long a job's stop stays taken (:func:`claim`); a killed job has ended well before.
CLAIM_SECS = 60.0

#: The notice's words for the reading, after "Host memory was".
_LOW_WORDS = "Host memory was critically low with too little disk space left for swap to grow"


@dataclass(frozen=True)
class Job:
    """A background job the thread may stop: one the loop saw running with no stop asked."""

    session_id: str
    task_id: str
    engine_pid: int
    started: float  # epoch seconds, ``background_job_relief.job_start``
    asked: float | None = None  # when a person asked to move it (``relief.move_asked``)


@dataclass(frozen=True)
class Stopped:
    """A job the thread killed, for the loop to record and tell its chat."""

    session_id: str
    task_id: str
    mb: int


class _Claims:
    """Which stop took each job, shared by the thread and the loop under one lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.taken: dict[tuple[str, str], float] = {}
        self.watches = 0  # running watches; with none, there is nothing to race


_CLAIMS = _Claims()


def claim(session_id: str, task_id: str, *, now: float | None = None) -> bool:
    """Take the one stop of a job: False when another stop took it in :data:`CLAIM_SECS`.

    The thread calls it before it kills a job, ``crew_stop`` before it asks KAS. With no
    watch running (every host but a Mac) it is always True and keeps nothing.
    """
    with _CLAIMS.lock:
        if not _CLAIMS.watches:
            return True
        at = time.monotonic() if now is None else now
        for key in [k for k, then in _CLAIMS.taken.items() if at - then >= CLAIM_SECS]:
            del _CLAIMS.taken[key]
        key = (session_id, task_id)
        if key in _CLAIMS.taken:
            return False
        _CLAIMS.taken[key] = at
        return True


def release(session_id: str, task_id: str) -> None:
    """Give a job's stop back: the stop that took it did not happen."""
    with _CLAIMS.lock:
        _CLAIMS.taken.pop((session_id, task_id), None)


def fall_bytes_per_sec(readings: Sequence[tuple[float, int]]) -> float:
    """How fast the room fell over *readings* ``(clock, room bytes)``; 0 when it did not."""
    if len(readings) < 2:
        return 0.0
    (t0, room0), (t1, room1) = readings[0], readings[-1]
    if t1 - t0 <= 0:
        return 0.0
    return max(0.0, (room0 - room1) / (t1 - t0))


def plan(
    room: int,
    fall: float,
    sized: Sequence[tuple[int, Job]],
    already_mb: int,
    stop: Callable[[Job], bool] = lambda _job: True,
) -> list[tuple[int, Job]]:
    """Stop *sized* ``(MiB, job)`` heaviest first until there is enough room; those stopped.

    Enough room is :data:`TARGET_ROOM_BYTES`, plus what the room falls by in
    :data:`FALL_AHEAD_SECS`, less *already_mb* that stops still under way will give back.
    *stop* ends one job and says whether it did; a job it could not end frees nothing, so
    the next heaviest is tried.
    """
    need_mb = (TARGET_ROOM_BYTES - room + fall * FALL_AHEAD_SECS) / 1024**2 - already_mb
    chosen: list[tuple[int, Job]] = []
    freed = 0
    for mb, job in sorted(sized, key=lambda found: -found[0]):
        if freed >= need_mb:
            break
        if stop(job):
            chosen.append((mb, job))
            freed += mb
    return chosen


def _kill_group(pgid: int) -> bool:
    """SIGKILL the process group *pgid*: no grace, its pages come back now. Never raises."""
    try:
        return platform_compat.kill_process_group(pgid, platform_compat.SIGKILL)
    except (OSError, ValueError):
        return False


class SwapWatch:
    """The thread. Every reader and the clock are injected, so a test drives :meth:`step`."""

    def __init__(
        self,
        report: Callable[[list[Stopped]], None],
        *,
        read_level: Callable[[], int | None] = platform_compat.memory_pressure_level,
        read_room: Callable[[], int | None] = platform_compat.macos_swap_headroom_bytes,
        read_groups: Callable[
            [int], list[tuple[tuple[int, ...], float, int]]
        ] = relief.darwin_job_groups,
        kill: Callable[[int], bool] = _kill_group,
        take: Callable[[str, str], bool] = claim,
        give_back: Callable[[str, str], None] = release,
        clock: Callable[[], float] = time.monotonic,
        poll_secs: float = POLL_SECS,
    ) -> None:
        self._report = report
        self._read_level = read_level
        self._read_room = read_room
        self._read_groups = read_groups
        self._kill = kill
        self._take = take
        self._give_back = give_back
        self._clock = clock
        self._poll = poll_secs
        # The jobs the loop last published; replaced whole, so a read sees one set.
        self._jobs: tuple[Job, ...] = ()
        # The rest is the thread's own.
        self._readings: deque[tuple[float, int]] = deque()
        self._stopped: deque[tuple[float, int]] = deque()
        self._killed: dict[int, float] = {}
        self._last_pass = float("-inf")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ended: threading.Thread | None = None

    def set_jobs(self, jobs: Sequence[Job]) -> None:
        """From the loop: the jobs that may be stopped now."""
        self._jobs = tuple(jobs)

    def start(self) -> None:
        if self._thread is not None:
            return
        with _CLAIMS.lock:
            _CLAIMS.watches += 1
        self._thread = threading.Thread(target=self._run, name="kirocrew-swap-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the thread without waiting for it: a pass under way signals no more groups."""
        self._stop.set()
        thread, self._thread = self._thread, None
        self._ended = thread
        if thread is None:
            return
        with _CLAIMS.lock:
            _CLAIMS.watches = max(0, _CLAIMS.watches - 1)
            if not _CLAIMS.watches:
                _CLAIMS.taken.clear()

    def join(self, timeout: float) -> bool:
        """Off the loop: wait up to *timeout* for a stopped thread; whether it ended."""
        thread = self._ended
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def _run(self) -> None:
        while not self._stop.wait(self._poll):
            self.step()

    def step(self) -> None:
        """One reading, and a pass when it calls for one. Never raises."""
        try:
            self._step()
        except Exception:  # noqa: BLE001 -- the next reading tries again
            logger.warning("background job swap watch: a step failed", exc_info=True)

    def _step(self) -> None:
        if self._stop.is_set():
            return
        room = self._read_room()
        if room is None:
            self._readings.clear()
            return
        now = self._clock()
        self._readings.append((now, room))
        while len(self._readings) > 2 and now - self._readings[1][0] >= FALL_WINDOW_SECS:
            self._readings.popleft()
        if room >= platform_compat.MACOS_SWAP_GROWTH_MARGIN_BYTES:
            return
        if self._read_level() != platform_compat.MEMORY_PRESSURE_CRITICAL:
            return
        if now - self._last_pass < PASS_GAP_SECS:
            return
        self._last_pass = now
        while self._stopped and now - self._stopped[0][0] >= STOPPED_COUNTS_SECS:
            self._stopped.popleft()
        for pgid in [g for g, at in self._killed.items() if now - at >= STOPPED_COUNTS_SECS]:
            del self._killed[pgid]
        sized = self._measure(self._jobs)
        from kiro_crew.session_memory_guard import TREE_FLOOR_MB

        if sum(mb for mb, _job, _groups in sized) < TREE_FLOOR_MB:
            return  # the jobs are not what fills the Mac
        # Measuring takes a moment: a Mac that got its room back since stops nothing.
        room = self._read_room()
        if room is None or room >= platform_compat.MACOS_SWAP_GROWTH_MARGIN_BYTES:
            return
        if self._read_level() != platform_compat.MEMORY_PRESSURE_CRITICAL:
            return
        now = self._clock()
        self._readings.append((now, room))  # the fall to plan by is the one up to now
        groups_of = {job: groups for _mb, job, groups in sized}
        already = sum(mb for _at, mb in self._stopped)
        fall = fall_bytes_per_sec(self._readings)

        def stop(job: Job) -> bool:
            if self._stop.is_set():
                return False  # the watch was stopped while this pass ran
            if not self._take(job.session_id, job.task_id):
                return False  # another stop has it, and tells its chat
            killed: list[int] = []
            for pgid in groups_of[job]:
                if self._stop.is_set():
                    break  # the watch was stopped between this job's groups
                if self._kill(pgid):
                    killed.append(pgid)
            if not killed:
                self._give_back(job.session_id, job.task_id)
                return False
            for pgid in killed:
                self._killed[pgid] = now
            return True

        chosen = plan(room, fall, [(mb, job) for mb, job, _g in sized], already, stop)
        for mb, _job in chosen:
            self._stopped.append((now, mb))
        stopped = [Stopped(job.session_id, job.task_id, mb) for mb, job in chosen]
        logger.log(
            logging.WARNING if stopped else logging.INFO,
            "Memory guard: macOS swap cannot grow (%d MB room, falling %d MB/s); "
            "stopped %d of %d background jobs (%d MB, %d MB already stopping)",
            room // 1024**2,
            fall / 1024**2,
            len(stopped),
            len(sized),
            sum(found.mb for found in stopped),
            already,
        )
        if stopped:
            self._report(stopped)

    def _measure(self, jobs: Sequence[Job]) -> list[tuple[int, Job, list[int]]]:
        """``(MiB, job, its process groups)`` of each job a group matched."""
        by_engine: dict[int, list[Job]] = {}
        for job in jobs:
            by_engine.setdefault(job.engine_pid, []).append(job)
        sized: list[tuple[int, Job, list[int]]] = []
        for engine, owned in by_engine.items():
            # A command being killed still shows; it is neither killed nor counted again.
            groups = [g for g in self._read_groups(engine) if g[0][0] not in self._killed]
            # A command no job matched one to one may be running in the foreground.
            owner = relief.match_groups(
                [job.started for job in owned],
                [started for _pgids, started, _mb in groups],
                asked=[job.asked for job in owned],
                leftovers=False,
            )
            held: dict[int, tuple[int, list[int]]] = {}
            for g, i in owner.items():
                mb, pgids = held.get(i, (0, []))
                held[i] = (mb + groups[g][2], pgids + list(groups[g][0]))
            sized += [(mb, owned[i], pgids) for i, (mb, pgids) in held.items()]
        return sized


# ── the loop's half ──


def _signalable(task: bt.BackgroundTask) -> bool:
    """A running KAS job no Crew stop is asking for now. One KAS refused to stop is still
    one: the watch signals its processes and asks KAS nothing."""
    return (
        task.backend == bt.BACKEND_KAS
        and task.status == bt.STATUS_RUNNING
        and task.stop_reason is None
    )


def _stoppable_jobs(state: Any) -> list[Job]:
    """The running KAS jobs no Crew stop is asking for, with their engines. On the loop."""
    engine_of = relief._engines(state)
    jobs: list[Job] = []
    for session_id in bt.STORE.busy_session_ids():
        running = [t for t in bt.STORE.running(session_id) if _signalable(t)]
        pid = engine_of(session_id) if running else 0
        if pid <= 1:
            continue
        for task in running:
            started = relief.job_start(task)
            if started is not None:
                jobs.append(Job(session_id, task.id, pid, started, relief.move_asked(task)))
    return jobs


def _report(state: Any, stopped: list[Stopped]) -> None:
    """On the loop: record each stop and tell the job's chat, unless another stop has."""
    from kiro_crew.dashboard import background_tasks as jobs  # it imports this module

    for found in stopped:
        task = bt.STORE.get(found.session_id, found.task_id)
        if task is None or task.stop_reason is not None:
            continue  # the stop that marked it first tells the chat
        description = task.description or task.id
        notice = relief._NOTICE.format(low=_LOW_WORDS, description=description, mb=found.mb)
        token = gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_BACKGROUND_JOB_MEMORY_STOPPED, description=description, mb=found.mb
        )
        # Its processes are gone, so KAS is not asked: the job ends on its own.
        jobs.crew_stopped(
            state, found.session_id, task, bt.STOP_MEMORY_WATCHDOG, notice, notice_meta=token
        )
        logger.warning(
            "Memory guard: stopped background job %s session=%s job_mb=%d (macOS swap)",
            task.id,
            bt.STORE.session_key_of(found.session_id) or found.session_id,
            found.mb,
        )


def install(state: Any) -> Callable[[], None]:
    """Start the watch on macOS and keep its jobs current; the undo. On the loop."""
    if not platform_compat.IS_MACOS:
        return lambda: None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("background jobs: no event loop, so the macOS swap watch is off")
        return lambda: None

    def report(stopped: list[Stopped]) -> None:
        loop.call_soon_threadsafe(_report, state, stopped)

    watch = SwapWatch(report)
    pending = False

    def refresh() -> None:
        nonlocal pending
        pending = False
        try:
            watch.set_jobs(_stoppable_jobs(state))
        except Exception:  # noqa: BLE001 -- the next change tries again
            logger.debug("background job swap watch: the jobs were not read", exc_info=True)

    def heard(_session_id: str, task: bt.BackgroundTask) -> None:
        nonlocal pending
        if task.backend != bt.BACKEND_KAS or pending:
            return
        pending = True  # one read for a burst of updates
        loop.call_soon_threadsafe(refresh)

    undo_listener = bt.STORE.add_global_listener(heard)
    refresh()  # the jobs already running; the listener hears only later changes
    watch.start()

    def undo() -> None:
        undo_listener()
        watch.stop()

    return undo
