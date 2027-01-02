"""The loop stall watchdog's runtime fabric additions; loaded only with the fabric on.

``dashboard.loop_watchdog`` keeps main's watchdog. With the runtime fabric on, its
poll also defers the stall exit while the silent loop thread keeps running or
waiting its turn (:func:`defer_exit_while_busy`), and the stall capture names the
loop thread's callers and every busy thread (:func:`stall_lines`). The watchdog
reads the switch at each of its seams and imports this module only in the on
branch; the heartbeat loads it at the watchdog's start, with the switch on, so the
watchdog thread never runs this module's import.
"""

from __future__ import annotations

import sys
import threading
from typing import TYPE_CHECKING

from kiro_crew import start_pause
from kiro_crew.dashboard.stall_enrichment import describe_busy_threads, describe_loop_thread
from kiro_crew.diag.threads import _parse_stat, _parse_status, _read_text, _task_dir

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog

#: Longest a silence may outlast the exit budget while the silent loop thread
#: keeps running or waiting its turn (:func:`read_thread_progress`). A loaded
#: gateway's loop can sit 20 s and more behind other threads' work and recover;
#: a thread that never stops spinning still ends the process past this.
BUSY_GRACE_MAX_SECS: float = 120.0

_BUSY_MESSAGE: str = (
    "event loop silent %.1fs while its thread keeps running or waiting its turn "
    "(%d CPU ticks and context switches since the last poll): it is behind, not "
    "wedged, so the stall exit is deferred for up to %.0fs of silence"
)


def read_thread_progress(native_thread_id: int | None) -> int | None:
    """CPU ticks plus context switches of one thread of this process.

    It rises while the thread runs and while it waits for the GIL (each timed
    wait is a context switch), and stays flat while it is blocked in a call
    that never returns or a lock nobody releases. ``None`` off Linux, before
    the thread is known, or when procfs cannot be read.
    """
    if native_thread_id is None or not sys.platform.startswith("linux"):
        return None
    task = _task_dir(native_thread_id)
    stat_text = _read_text(f"{task}/stat")
    status_text = _read_text(f"{task}/status")
    if stat_text is None or status_text is None:
        return None
    ticks = _parse_stat(stat_text).get("cpu_ticks")
    switches = _parse_status(status_text)
    voluntary = switches.get("voluntary_ctxt_switches")
    involuntary = switches.get("involuntary_ctxt_switches")
    if not (isinstance(ticks, int) and isinstance(voluntary, int) and isinstance(involuntary, int)):
        return None
    return ticks + voluntary + involuntary


def note_paging() -> None:
    """Paging, not wedged: new sessions wait until it stops (``start_pause``)."""
    start_pause.note_paging()


def stall_lines(loop_thread_id: int | None) -> list[str]:
    """The stall capture's loop-thread lines with its callers, then the busy threads."""
    return [
        *describe_loop_thread(loop_thread_id, callers=True),
        *describe_busy_threads(loop_thread_id),
    ]


def defer_exit_while_busy(watchdog: LoopStallWatchdog, silence: float) -> None:
    """Re-arm the alarm while the silent loop thread keeps running or waiting its turn.

    A rise in the loop thread's CPU ticks and context switches between two
    polls of one silence means it is not blocked for good: it runs a long
    piece of work or waits for the GIL behind other threads, which a loaded
    gateway's loop does for 20 s and more and then recovers. That is load,
    and ending the gateway for it loses every session. A loop blocked in a
    call that never returns, or on a lock nobody releases, keeps the counter
    flat and exits on its budget. The deadline never reaches past
    ``exit_after + BUSY_GRACE_MAX_SECS`` of silence, so a thread spinning for
    good still ends the process. Applies to every budget, the desktop one
    included. Nothing is deferred while the beat is withheld for a wedged
    default executor: the loop thread is running then. Nor is anything deferred
    on the real counters when the poll runs on the loop thread itself, as a
    ``check()`` stepped by hand does: that thread is running the poll, so its
    counters rise with the poll's own work. The watchdog's daemon thread, which
    makes every poll of a running gateway, reads them.
    """
    wd = watchdog
    exit_after = wd._exit_after
    if not wd._later_active or exit_after is None or wd._executor_stalled:
        return
    generation = wd._beat_generation
    if silence < 2 * wd._poll_interval:
        wd._progress_baseline = None
        return
    reader = wd._loop_progress
    if reader is None:
        if threading.get_native_id() == wd._loop_native_thread_id:
            wd._progress_baseline = None
            return
        reader = read_thread_progress
    progress = reader(wd._loop_native_thread_id)
    baseline, wd._progress_baseline = (
        wd._progress_baseline,
        None if progress is None else (generation, progress),
    )
    if progress is None or baseline is None or baseline[0] != generation:
        return
    if progress <= baseline[1]:
        return
    remaining_budget = exit_after + BUSY_GRACE_MAX_SECS - silence
    if remaining_budget <= 0:
        return
    deferral = min(exit_after, remaining_budget)
    # As ``_decide_exit``: the daemon thread owns the exit, or the host-stall hold does.
    owns = wd._decides_exit or wd._held_generation == generation
    backstop = min(deferral + wd._backstop_slack, remaining_budget) if owns else deferral
    if not wd._rearm_alarm(backstop, unless_beat_since=generation):
        return
    if owns:
        wd._exit_due = max(wd._exit_due, silence - wd._paused + deferral)
        wd._exit_started = False
    if wd._busy_logged_generation != generation:
        wd._busy_logged_generation = generation
        wd._log.warning(
            _BUSY_MESSAGE,
            silence,
            progress - baseline[1],
            exit_after + BUSY_GRACE_MAX_SECS,
        )
