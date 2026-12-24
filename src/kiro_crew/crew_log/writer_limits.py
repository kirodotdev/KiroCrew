"""The bounds and pace one crew log writer runs on: :class:`WriterLimits`.

Kept out of :mod:`kiro_crew.crew_log.writer`, which re-exports both names, so that module
stays under its size cap; callers import them from ``writer``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Final

from kiro_crew.config.sections_defaults import MAX_CREW_LOG_WRITER_LANES

#: Fewest lanes the default gives, and most any setting may ask for. A lane is one thread
#: that holds one unit at a time (and so one slot), so the writer needs more of them than a
#: handful of slots carrying or recording at once.
LANES_FLOOR: Final[int] = 4
LANES_CAP: Final[int] = MAX_CREW_LOG_WRITER_LANES


def auto_lanes(cpus: "int | None" = None) -> int:
    """The default lane count: a quarter of the cpus, at least :data:`LANES_FLOOR`, at most :data:`LANES_CAP`."""
    count = (os.cpu_count() or 1) if cpus is None else cpus
    return max(LANES_FLOOR, min(LANES_CAP, count // 4))


def configured_lanes() -> int:
    """``session.crew_log_writer_lanes`` when it is set above 0, else :func:`auto_lanes`.

    Read where the writer and its executor are built, so the two agree; a value changed later
    applies at the next gateway start.
    """
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        # The gateway's applied config is a plain attribute read; the disk read is for a
        # process with no config watcher (the CLI, a test), never the gateway's event loop.
        config = live.snapshot() or KiroCrewConfig.load()
        lanes = config.session.crew_log_writer_lanes
    except Exception:
        lanes = 0
    return min(lanes, LANES_CAP) if lanes > 0 else auto_lanes()


@dataclass(frozen=True)
class WriterLimits:
    """Every bound and pace the writer runs on. One frozen value per writer.

    ``batch_deadline_seconds``: pause before a drain pass, so one pass takes a turn's
    burst. Fixed, so a producer's worst case on the file is a constant. It is also the
    group-commit window: consecutive grouped jobs of one unit gathered in it are written
    with one lock, one ``write()`` and one ``fsync`` (see :class:`GroupPart`). A
    :meth:`CrewLogWriter.flush` waiter and a shutdown drain skip it.

    ``group_max_entries``: most jobs one group commit takes, which bounds the size of one
    ``write()``. A unit whose bucket reaches it is drained without waiting out the window.

    ``pending_high_water``: buffered appends past which the backlog is reported once.
    NOT a cap; it makes a filesystem that stopped keeping up visible in the log.

    ``max_pending_count`` / ``max_pending_bytes``: hard ceilings on the buffer (appends
    and body bytes), far above the high-water mark. Crossing one is a memory-exhaustion
    risk, and dropping the newest entries of one buffer beats an OOM that loses every
    unit's entries uncounted. Overflow is rejected at the TAIL, so queued entries keep
    their order and the loss is a counted stop rather than a hole in the middle.

    ``write_stall_secs``: how long one write may take before the writer says so. The job
    is not failed, but nothing else for that unit can proceed.

    ``inline_order_seconds``: how long a synchronous caller waits for an in-flight batch
    before handing its job over instead of writing inline. Writing beside a claimed
    batch would reorder the file.

    ``min_shutdown_retry_gap``: floor between shutdown retry passes, so a nearly spent
    budget is not burned in microseconds against a filesystem that needed a moment.

    ``second_chance_drain_seconds``: budget for the second inline attempt after the
    timed wait already spent the caller's timeout. Short, so exit is not delayed twice.

    ``retry_backoff_seconds`` / ``retry_backoff_max_seconds``: wait before retrying a
    failed batch, doubling to the ceiling; sized for transient ENOSPC/EIO. Per UNIT, so
    one wedged crew log paces only itself.

    ``max_write_attempts``: consecutive failed passes before a unit's batch is DROPPED and
    counted. Without it a filesystem that never answers holds entries in memory forever
    and :meth:`CrewLogWriter.flush` / :meth:`CrewLogWriter.drain_for_shutdown` time out.

    ``lanes``: most drain loops running at once, each on its own executor worker. A lane
    holds one unit at a time and no other lane or inline write touches a held unit, so a
    unit still has one writer and keeps its order; a slow unit holds one lane, not all.
    The executor needs at least this many workers to run them side by side. The default
    scales with the host (:func:`auto_lanes`); ``session.crew_log_writer_lanes`` sets it
    (:func:`configured_lanes`).
    """

    batch_deadline_seconds: float = 0.02
    group_max_entries: int = 128
    pending_high_water: int = 4096
    max_pending_count: int = 100_000
    max_pending_bytes: int = 256 * 1024 * 1024
    write_stall_secs: float = 30.0
    inline_order_seconds: float = 5.0
    min_shutdown_retry_gap: float = 0.01
    second_chance_drain_seconds: float = 0.5
    retry_backoff_seconds: float = 0.05
    retry_backoff_max_seconds: float = 2.0
    max_write_attempts: int = 6
    lanes: int = field(default_factory=auto_lanes)

    def retry_delay(self, attempts: int) -> float:
        """How long to wait before retry number *attempts* + 1. Seconds.

        The SCHEDULE is one named thing: a retained batch's next attempt is due this
        long after its last one failed, doubling from ``retry_backoff_seconds`` to
        ``retry_backoff_max_seconds``.
        """
        return min(
            self.retry_backoff_seconds * 2 ** (max(1, attempts) - 1),
            self.retry_backoff_max_seconds,
        )


DEFAULT_LIMITS: Final[WriterLimits] = WriterLimits()
