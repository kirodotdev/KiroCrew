"""Off-loop watchdog that turns an event-loop stall into a logged stack dump.

KiroCrew's gateway runs the dashboard HTTP server, every agent turn, and all
background tasks on a *single* asyncio event loop on *one* thread.  If a
coroutine performs a blocking syscall on that thread — e.g. an un-timed-out
socket ``close()`` while tearing down a half-dead ACP/model stream, a burst of
``os.waitpid()`` reaping many kiro-cli children at once, or a ``stat`` walk of
a directory holding thousands of entries — the whole loop wedges:

* the HTTP server stops answering (``/api/status`` is itself a coroutine on the
  wedged loop, so it cannot even report "I'm sick" — it just hangs);
* the async event-loop heartbeat can no longer be scheduled, so the log goes
  **silent**; and
* that silence is the only signal, and it carries no information about *where*
  the loop is stuck.

The async heartbeat calls :meth:`LoopStallWatchdog.beat` every tick, and two
things turn the silence that follows a wedge into an actionable artifact:

1. **Authoritative dump-then-exit: the kernel's per-process alarm.**  Each beat
   re-arms ``setitimer(ITIMER_REAL)`` for ``exit_after`` seconds
   (:func:`kiro_crew.platform_compat.arm_process_alarm`), and
   ``faulthandler.register(SIGALRM, chain=True)`` on the dedicated crash-dump
   file makes the alarm dump *all* thread stacks from inside the signal
   handler — in C, with no GIL and no Python — and then hand ``SIGALRM`` to
   its default disposition, which ends the process.  The alarm needs no
   thread and no root, fires whatever the loop thread is doing (a blocking
   syscall or a long C call holding the GIL), and **pauses while the host
   sleeps**: Linux runs ``ITIMER_REAL`` on ``CLOCK_MONOTONIC`` (the kernel
   initialises the process's ``real_timer`` on that clock), and macOS
   schedules it on the absolute mach timebase, which does not advance during
   sleep.  So a laptop resume does not fire a deadline armed before the
   sleep; the heartbeat, on the same monotonic clock, missed no beat either.
   Desktop launches use a 25s exit budget inside Electron's liveness window
   (about a minute, longer while the loop still works); managed services have
   no Electron probe, use a wider budget, and receive the soft dump first.

   faulthandler's own ``dump_traceback_later`` timer cannot be that decider
   on every platform: it waits on an interpreter lock whose deadline clock is
   fixed when CPython is built — ``sem_clockwait(CLOCK_MONOTONIC)`` when the
   build's libc offered it, otherwise ``sem_timedwait`` on
   ``CLOCK_REALTIME``, which jumps forward by the whole suspend on resume
   and fires any pending deadline the instant the host wakes, whatever its
   budget (portable interpreter builds and every macOS build take that
   branch).  Windows has no process alarm, so there that timer carries the
   exit at the same budget (:func:`exit_mechanism`), re-armed by every beat.

   **Journal visibility:** the dump lands in the dedicated file only (not
   stderr/journal) because faulthandler targets a single fd.  On the next
   gateway startup, ``server.py`` detects and replays the dump content to the
   logger at WARNING level (capped at 120 lines / 8 KB), so journal-only
   operators (containers, ``journalctl``) see the stacks one restart later —
   exactly when they are investigating why the gateway died.

2. **Soft observability (the daemon thread).**  A daemon thread measures the
   silence since the last beat on the clock a suspend does not advance
   (:func:`kiro_crew.platform_compat.awake_now`) and, in order:
   emits stall enrichment (the stall timestamp, this process's established
   TCP sockets, and where the loop thread is, with the callback its current
   asyncio handle is running) to the logger at WARNING at ``enrich_after``;
   dumps all thread stacks *without* exiting at ``stall_after``, re-arming on
   recovery.  While the exit is armed that soft dump stays on stderr, so a
   recovered stall is not classified as a fatal crash; when no exit can
   follow (``exit_after`` is ``None``, or the alarm failed to arm) it also
   goes to the dedicated file, because no later fatal capture can make it
   discoverable.  The daemon thread keeps
   running while the loop thread is blocked in the kernel — CPython releases
   the GIL around blocking syscalls such as ``close()`` / ``waitpid()`` /
   ``stat()``, the class of wedge observed in production — and is starved by
   a thread holding the GIL inside a long C call, which is one more reason
   the exit decision does not live on it.

**A suspend is not a stall.**  The heartbeat and the daemon thread both read
:func:`kiro_crew.platform_compat.awake_now`, which does not count time the
host spends suspended (``CLOCK_MONOTONIC`` on Linux, the mach timebase on
macOS, and on Windows, where ``time.monotonic()`` counts a sleep, the
unbiased interrupt time), so across a laptop sleep neither sees silence.
Each poll also samples the suspend-inclusive clock
:func:`kiro_crew.platform_compat.boottime_now`
(``CLOCK_BOOTTIME`` on Linux, the wall clock on macOS, ``None`` where no
such clock exists); when it advances :data:`SUSPEND_SKEW_MIN_SECS` further
than the monotonic clock did since the last poll, the host slept for that
long, and the watchdog says so once at INFO.

**A paging loop thread is not a wedge.**  When the host runs short of memory
the kernel swaps out part of the gateway's heap, and the loop thread stops
beating while it faults those pages back in, for tens of seconds at a time.
A restart cannot fix that: the new process starts into the same shortage.
So on Linux each poll during a silence reads the loop thread's major-fault
count from ``/proc/self/task/<tid>/stat``; while it keeps rising, the poll
re-arms the alarm, for at most :data:`PAGING_GRACE_MAX_SECS` beyond the exit
budget, and says so once at WARNING.  A thread blocked in a syscall or
holding the GIL in a C call takes no major faults, so those still exit on
the normal budget.  A desktop budget (below ``stall_after``) has the rule
below instead.

**A slow desktop loop is not a wedge.**  A desktop computer that runs many
agents can leave the gateway so little CPU that the loop misses its heartbeat
for a minute while it works.  So for a gateway the desktop app hosts, each poll
of a silence asks :mod:`kiro_crew.dashboard.loop_progress` whether the loop
moves on, and moves the exact alarm while it does, up to
:data:`~kiro_crew.dashboard.loop_progress.PROGRESS_GRACE_MAX_SECS` past the
budget.  The desktop app reads that deadline from the dump file's header and
does not end the gateway before it.

**A paused process is not a wedge.**  When the whole host stops running user
processes (heavy memory reclaim, a frozen VM, ``SIGSTOP``) the monotonic clock
keeps running, so every armed alarm expires during the pause and the kernel
delivers it on resume before any thread can look.  So on a managed budget
(``exit_after`` at or above ``stall_after``, the line the paging deferral uses)
the daemon thread makes the normal stall exit when the budget runs out, moved
later by every poll gap of its own longer than one poll interval, which is time
it could not run either. It rechecks the beat and pause-adjusted budget before
exiting and never replaces the backstop with a short alarm. Each beat arms
the kernel alarm one budget later than that, capped at the paging grace, as a
backstop for a daemon thread that never runs again.  A host pause shorter than
the backstop leaves the gateway running; a loop thread holding the GIL in a
long C call starves the daemon thread too, so it ends at the backstop.  A
desktop budget keeps the exact alarm, so a loop that starves the daemon thread
too still ends on the budget.

**A host-wide memory stall is a pause too, whatever the budget.**  A swapless
host running out of memory stops running user processes for a minute or more
before the kernel's OOM killer acts, and an alarm armed before that fires the
moment the host resumes, ending a gateway the host had stopped, not one that
wedged (rfc-host-memory-guard.md §2.3).  So on Linux every poll reads
the host's memory PSI (``/proc/pressure/memory`` ``full avg10``);
while it reads at or over :data:`HOST_STALL_PSI_FULL_AVG10`, each beat and that
poll arm the kernel alarm :data:`HOST_STALL_GRACE_MAX_SECS` past the budget, and the
daemon thread makes the budget's exit itself, net of the time it could not run,
as on a managed budget.  A loop that wedges while the daemon thread runs still
exits on the budget; one that holds the GIL in a C call meanwhile exits at the
backstop.  Off for a gateway the desktop app hosts (``KIROCREW_DESKTOP_GATEWAY``):
its liveness probe waits for about five minutes at most, and for about one where it
cannot read the deadline, so a later alarm there can lose the stack dump.

**Through a memory stall the watchdog exits only once the guard has nothing left
to stop.**  The memory guard runs on the loop, so it cannot act while the loop is
silent.  When such a silence reaches its budget the daemon thread asks the guard's
off-loop step (``tree_hold``, :class:`kiro_crew.session_memory_guard_hold.TreeHold`)
to stop the one tree the guard would pick, and holds while it stops one and for
:data:`HOST_STALL_SETTLE_SECS` after the last; it exits once nothing is left, or at
the outer bound three polls before the held alarm.  Every hold and every exit this
thread makes first writes a reason record (``reasons``,
:mod:`kiro_crew.dashboard.watchdog_reasons`).

**A wedged default executor is a stall too.**  Every ``asyncio.to_thread``
call waits in the loop's default executor, so when its workers are all
blocked no turn runs while the loop keeps beating.  The heartbeat beats only
while :meth:`LoopStallWatchdog.default_executor_live` answers ``True``: a
no-op probe that has waited :data:`EXECUTOR_STALL_SECS` withholds the beat,
and the stages above take it from there.

**An app that starts is not a wedge.**  An app's ``on_startup`` runs on the loop, and one
that blocks it, on a server that does not answer yet, say, would end the gateway at every
start.  So the exit comes :data:`APP_START_GRACE_SECS` later while an app's hooks are being
loaded at a gateway start (:meth:`LoopStallWatchdog.while_an_app_starts`).

The class is deliberately split so the decision logic (:meth:`check`) is a
pure, synchronous step that can be driven from tests with injected clocks
and a dump callback, and the alarm arm/cancel calls are injectable too — so
tests verify the wiring without ever arming a real process-ending timer.
"""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import logging
import os
import signal
import sys
import threading
import time
import typing
from collections.abc import Callable, Iterator

from kiro_crew.dashboard.crash_dump_store import (
    FAULTHANDLER_MAX_FRAMES,
    FAULTHANDLER_MAX_THREADS,
    LOOP_THREAD_HEADER,
    record_alarm_due,
)
from kiro_crew.dashboard.loop_progress import PROGRESS_GRACE_MAX_SECS, LoopProgress
from kiro_crew.dashboard.stall_enrichment import collect_stall_enrichment, describe_loop_thread
from kiro_crew.dashboard.watchdog_reasons import (
    WHY_NOTHING_LEFT,
    WHY_OUTER_BOUND,
    WHY_STOPPING,
    WHY_WEDGE,
)
from kiro_crew.diag.thread_cpu import loop_thread_cpu_line
from kiro_crew.diag.threads import _parse_stat, _read_text, _task_dir
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.platform_compat import (
    MEMORY_PRESSURE_WARN,
    arm_process_alarm,
    awake_now,
    boottime_now,
    memory_pressure_level,
    proc_pageins_for_pid,
    process_alarm_available,
)
from kiro_crew.platform_compat_metrics import linux_memory_psi_full_avg10

if typing.TYPE_CHECKING:
    from kiro_crew.session_memory_guard_hold import TreeHold

logger = logging.getLogger("kiro_crew.dashboard.loop_watchdog")

#: Minimum divergence, in seconds across one poll, between the suspend-inclusive
#: clock and the monotonic clock that is reported as a suspend.  On Linux the
#: two clocks otherwise advance in lock-step; on the wall-clock fallback a
#: small NTP slew stays far below this floor.
SUSPEND_SKEW_MIN_SECS: float = 2.0
#: A late poll whose process used at least this share of the gap in CPU time was
#: late because this process's own threads kept the watchdog from the GIL, not
#: because the host stopped the process: a paused process uses no CPU at all.
#: shortcut: a pause that follows seconds of several busy native threads can reach
#: this share too and then counts as the process's own time; lower the share's
#: window to the late part only if that shows up.
OWN_CPU_SHARE: float = 0.9

#: Longest a silence may outlast the exit budget while the loop thread keeps
#: taking major page faults.  Bounds the deferral so a thread that never stops
#: paging still ends the process.
PAGING_GRACE_MAX_SECS: float = 600.0

#: The macOS grace cap, shorter than the Linux one on purpose.  The macOS
#: page-in signal (:func:`read_loop_pageins_under_pressure`) is process-wide,
#: not per-thread, so it cannot tell "the loop thread is paging" from "some
#: other thread in the process is paging".  A shorter cap bounds how long a
#: genuinely wedged loop can be kept alive by an unrelated thread's paging.
PAGING_GRACE_MAX_SECS_MACOS: float = 120.0

#: Memory PSI ``full avg10`` at or above which the host reads as stalling on memory
#: (the same bar the memory guard's ``psi`` trigger uses).
HOST_STALL_PSI_FULL_AVG10: float = 10.0

#: How far past the exit budget the kernel alarm is armed while the host stalls
#: on memory. The daemon thread still exits on the budget when it can run, so only
#: a loop holding the GIL through a host stall waits this long.
HOST_STALL_GRACE_MAX_SECS: float = 300.0


#: How long a silent loop is held after the guard's last stop before the watchdog
#: may exit: the stopped tree's memory is free at once, but the loop thread must
#: fault its own pages back in and PSI ``avg10`` takes about ten seconds to fall.
HOST_STALL_SETTLE_SECS: float = 10.0


#: Which signal the last :func:`host_memory_stalled` that read a stall saw, for the
#: watchdog's log line. One string store, read on the same daemon thread.
#: What the stall log says when no reading named a signal yet.
DEFAULT_STALL_SIGNAL = "a host memory stall"
_last_stall_signal: str = DEFAULT_STALL_SIGNAL


def host_memory_stalled() -> bool:
    """Whether the host reads a memory stall: PSI ``full avg10`` at or over
    :data:`HOST_STALL_PSI_FULL_AVG10`, or free memory under the notifier's tight line
    (the guard's posture, tight or critical). False with neither reading."""
    global _last_stall_signal
    reading = linux_memory_psi_full_avg10()
    if reading is not None and reading >= HOST_STALL_PSI_FULL_AVG10:
        _last_stall_signal = f"memory PSI full avg10 {reading:.0f}"
        return True
    from kiro_crew.session_memory_guard_hold import posture_low

    if posture_low():
        _last_stall_signal = "free memory under the guard's tight line, " + (
            "no PSI reading" if reading is None else f"PSI full avg10 {reading:.0f}"
        )
        return True
    return False


#: Longest a no-op may wait in the loop's default executor before the heartbeat
#: stops beating (:meth:`LoopStallWatchdog.default_executor_live`).  Every
#: ``asyncio.to_thread`` call waits in that one queue, so a pool whose workers
#: are all blocked stops every turn while the loop itself stays live.  A busy
#: pool runs the probe once the work ahead of it drains; five minutes is far
#: past the seconds its bounded callers wait (tool policy 5s, MCP mount 30s),
#: so a queue that deep has already failed them many times over.
EXECUTOR_STALL_SECS: float = 300.0

#: A no-op queued this long means calls wait for a default executor worker, so
#: pages, new chats and turns wait too: every worker is busy, or the host is slow
#: to start another. The WARNING then names the calls that hold the workers, which
#: nothing else records unless the wait reaches :data:`EXECUTOR_STALL_SECS`.
EXECUTOR_BUSY_SECS: float = 5.0
#: At most one such WARNING in this time: once per short burst, and again while
#: a long one lasts, because the calls holding the workers can change.
EXECUTOR_BUSY_LOG_EVERY_SECS: float = 60.0

#: The WARNING a paging deferral logs, once per silence, in two forms selected
#: by the grace cap -- already how the macOS watchdog is distinguished without a
#: platform branch (see :data:`PAGING_GRACE_MAX_SECS_MACOS`). The Linux signal
#: is the loop thread's own major-fault count, so its message names the thread
#: and rules out a wedge. The macOS signal is the whole process's page-in count,
#: which cannot attribute paging to the loop thread, so its message makes no
#: such claim. Each takes three %-args: silence seconds, count delta, budget.
_PAGING_MESSAGE_LINUX: str = (
    "event loop silent %.1fs while its thread is paging (%d major faults "
    "since the last poll): the host is short of memory, not the loop "
    "wedged, so the stall exit is deferred for up to %.0fs of silence"
)
_PAGING_MESSAGE_MACOS: str = (
    "event loop silent %.1fs while the process is paging (%d page-ins "
    "under memory pressure since the last poll): the stall exit is "
    "deferred for up to %.0fs of silence"
)


def read_thread_major_faults(native_thread_id: int | None) -> int | None:
    """Major page faults taken so far by one thread of this process.

    ``None`` off Linux, before the thread is known, or when procfs cannot be
    read.  The row is parsed by :func:`kiro_crew.diag.threads._parse_stat`,
    the one reader of that row's fields.
    """
    if native_thread_id is None or not sys.platform.startswith("linux"):
        return None
    stat_text = _read_text(f"{_task_dir(native_thread_id)}/stat")
    if stat_text is None:
        return None
    major_faults = _parse_stat(stat_text).get("major_faults")
    return major_faults if isinstance(major_faults, int) else None


def read_loop_pageins_under_pressure(
    _native_thread_id: int | None,
    *,
    pressure_level: "Callable[[], int | None]" = memory_pressure_level,
    pageins: "Callable[[int], int | None]" = proc_pageins_for_pid,
    warn_level: int = MEMORY_PRESSURE_WARN,
) -> int | None:
    """macOS analogue of :func:`read_thread_major_faults` for the paging deferral.

    Plugs into the same ``loop_major_faults`` hook, so :meth:`LoopStallWatchdog.
    _defer_exit_while_paging` needs no change.  It returns the process's
    ``ri_pageins`` count **only while the host is under memory pressure**
    (``memory_pressure_level`` at or above WARN); otherwise it returns ``None``.

    The ``None``-when-not-pressured choice is deliberate and load-bearing.  The
    deferral acts on a *rise* between two readings, and ``None`` is already its
    "no reading -- reset the baseline, defer nothing" path.  Returning a flat
    ``0`` instead would manufacture a huge false rise on the first pressured poll
    after an unpressured one (``0`` -> true count) and defer a genuinely wedged
    loop.  So the pressure gate folds into the reader as: no pressure -> ``None``
    -> no baseline -> no deferral.

    This is also why a stall the compressor serves (pressure high, disk pageins
    flat) still exits on the normal budget: the count does not rise, so nothing
    defers.  The signal only ever *extends* the budget on real disk-pagein
    progress; it can never keep a flat-pagein stall alive.

    The signal is process-wide, not per-thread -- macOS exposes no public
    per-thread page-in count -- so ``_native_thread_id`` is accepted to match
    :func:`read_thread_major_faults`'s signature and ignored.  That coarseness
    is bounded by the shorter :data:`PAGING_GRACE_MAX_SECS_MACOS`.

    Off macOS, or on any unreadable signal, returns ``None``.  The two readers
    are injectable so the deferral can be driven deterministically in tests
    without ever inducing real memory pressure.
    """
    level = pressure_level()
    if level is None or level < warn_level:
        return None
    return pageins(os.getpid())


#: Free physical memory or commit, as a share of its total, at or below which a
#: Windows host is paging for :func:`read_process_pagefaults_under_pressure`.
WINDOWS_PRESSURE_FREE_SHARE: float = 0.10


def _windows_under_pressure() -> bool:
    from kiro_crew import platform_compat

    for reading in (platform_compat.system_memory(), platform_compat.system_commit()):
        if reading is None:
            continue
        total, free = reading
        if total > 0 and free <= total * WINDOWS_PRESSURE_FREE_SHARE:
            return True
    return False


def _windows_process_page_faults() -> int | None:
    from kiro_crew import platform_compat

    counters = platform_compat._windows_memory_counters()
    return None if counters is None else int(counters.PageFaultCount)


def read_process_pagefaults_under_pressure(
    _native_thread_id: int | None,
    *,
    under_pressure: "Callable[[], bool]" = _windows_under_pressure,
    page_faults: "Callable[[], int | None]" = _windows_process_page_faults,
) -> int | None:
    """Windows analogue of :func:`read_thread_major_faults` for the paging deferral.

    The process's page-fault count, only while free physical memory or commit is
    at or below :data:`WINDOWS_PRESSURE_FREE_SHARE` of its total; ``None``
    otherwise, for the reason :func:`read_loop_pageins_under_pressure` gives. A
    32 GB Windows host at about 1349 chats paged until the loop went silent past
    its budget and the gateway was ended. Process-wide and soft faults included; it
    counts only while the host is that short, and new starts are paused meanwhile
    (``start_pause``), so the full :data:`PAGING_GRACE_MAX_SECS` applies.
    """
    if not under_pressure():
        return None
    return page_faults()


#: The mechanism the last :func:`_default_arm_later` armed the dump-then-exit
#: on — ``"alarm"`` or ``"faulthandler"`` — or ``None`` while it holds no
#: pending deadline.  Process-wide like the two deadlines it names
#: (``ITIMER_REAL`` and faulthandler's single timer); written only by the
#: default arm/cancel pair, and read by the cancel so it targets the deadline
#: that was actually started, not the one :func:`exit_mechanism` would pick now.
_armed_mechanism: str | None = None


def _executor_noop() -> None:
    """The probe :meth:`LoopStallWatchdog.default_executor_live` runs on the default executor."""


def _default_dump(file: "typing.IO[str] | typing.Any | None" = None) -> None:
    """Dump every thread's stack to a dedicated file and stderr.

    The caller passes ``dump_file`` only when no exit can follow the soft
    dump. That keeps soft-only failures discoverable by ``doctor`` while a
    recoverable pre-exit dump in a managed service remains journal-only and
    cannot masquerade as a fatal crash at the next clean startup.
    """
    target = file or sys.stderr
    faulthandler.dump_traceback(file=target, all_threads=True)
    if target is not sys.stderr:
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)


def exit_mechanism() -> str:
    """Which mechanism carries the dump-then-exit here: ``alarm`` or ``faulthandler``.

    The kernel's process alarm where it exists (POSIX) **and** ``SIGALRM`` is
    still at its default disposition.  A process that already handles
    ``SIGALRM`` from Python — pytest-timeout in a test process, an embedding
    host with its own alarm — owns ``ITIMER_REAL`` too, and arming or
    cancelling it from here would silently remove that owner's deadline; the
    watchdog then leaves both alone and uses faulthandler's own
    ``dump_traceback_later`` thread at the same budget.  Windows has no such
    timer, so faulthandler's thread stands in there as well.
    faulthandler's own ``SIGALRM`` registration is not a Python-level handler,
    so the check keeps answering ``alarm`` once the watchdog holds the signal.
    Asked once per arm by :func:`_default_arm_later`, which latches the answer
    for the matching :func:`_default_cancel_later`; an owner that appears or
    leaves between two beats therefore moves the exit at the next re-arm and
    never has the cancel aimed at a deadline that was not the one started.
    """
    if not process_alarm_available():
        return "faulthandler"
    return "alarm" if signal.getsignal(signal.SIGALRM) == signal.SIG_DFL else "faulthandler"


def _default_arm_later(timeout: float, file: "typing.IO[str] | typing.Any | None" = None) -> None:
    """Arm the dump-then-exit: dump every thread from C after ``timeout``, then end.

    Where the process alarm exists, registers faulthandler's ``SIGALRM``
    handler on the dedicated crash-dump file with ``chain=True`` and starts the
    kernel's ``ITIMER_REAL`` countdown.  When it fires, faulthandler writes
    every thread's stack to the file inside the signal handler — no GIL, no
    Python — and then re-raises ``SIGALRM`` under its default disposition,
    which terminates the process.  ``SIGALRM`` and ``ITIMER_REAL`` belong to
    the watchdog in the gateway process.  Where the alarm is unavailable or
    another Python handler already owns ``SIGALRM`` (see
    :func:`exit_mechanism`) it arms ``faulthandler.dump_traceback_later``
    with ``exit=True``, which dumps and ``_exit(1)``s from faulthandler's own
    thread, and touches neither the signal nor the interval timer.  Re-armed
    by every :meth:`LoopStallWatchdog.beat`, so it fires only after a genuine
    ``exit_after`` gap with no beats.  The ``SIGALRM`` registration is released
    and renewed on every arm: ``faulthandler.register`` reinstalls nothing while
    it believes it still holds the signal, so a temporary owner that handed the
    signal back with ``SIG_DFL`` would otherwise leave the next alarm to end the
    process without a dump.

    The mechanism is decided here, once per arm, and latched in
    :data:`_armed_mechanism` so :func:`_default_cancel_later` cancels the
    deadline this arm started rather than re-deriving which one that was: a
    foreign ``signal.signal(SIGALRM, ...)`` installed between an arm and the
    next beat flips :func:`exit_mechanism`, and a cancel that followed the
    new answer would cancel faulthandler's idle timer and leave the pending
    itimer to fire into the foreign handler beside the exit the re-arm then
    starts.  With the latch, that beat cancels the itimer and the re-arm moves
    the exit onto faulthandler's timer, so exactly one exit is pending on the
    mechanism the foreign owner leaves free.

    *file* can be any object with a ``fileno()`` method (including
    :class:`~kiro_crew.dashboard.crash_dump_store.DumpFile`).  faulthandler
    extracts the fd via ``fileno()`` at registration and holds only the
    integer — so the fd must remain valid until fire.  :class:`DumpFile`
    guarantees this by never closing its fd.

    **Trade-off:** this dump lands ONLY in the dedicated file (not
    stderr/journal) because faulthandler targets a single fd.  To ensure
    journal-only operators (containers, systemd) still see the stacks, the
    gateway replays the dump content into the logger on the next startup (see
    ``server.py`` startup dump surfacing).
    """
    global _armed_mechanism
    target = file or sys.stderr
    mechanism = exit_mechanism()
    if mechanism == "alarm":
        # ``faulthandler.register`` installs its C handler only while it holds
        # no registration for the signal; a repeat call updates the file and
        # flags and leaves the disposition alone.  A temporary Python owner of
        # ``SIGALRM`` that hands the signal back with ``SIG_DFL`` has overwritten
        # that handler, so a bare re-register would arm an alarm whose delivery
        # ends the process with no dump.  Releasing the registration first makes
        # every arm install the handler afresh.  Every caller cancels the pending
        # deadline before it arms, so no alarm of ours can land in the gap.
        faulthandler.unregister(signal.SIGALRM)
        faulthandler.register(signal.SIGALRM, file=target, all_threads=True, chain=True)
        arm_process_alarm(timeout)
    else:
        faulthandler.dump_traceback_later(timeout, repeat=False, file=target, exit=True)
    _armed_mechanism = mechanism


def _default_exit_now(file: "typing.IO[str] | typing.Any | None" = None) -> None:
    """Fire the armed mechanism without replacing its backstop deadline.

    Raising SIGALRM runs the registered faulthandler dump and default signal
    exit, on this thread. The fallback uses the same all-thread dump target
    and status 1 as faulthandler's timer. No armed mechanism means no exit.
    """
    if _armed_mechanism == "alarm":
        signal.raise_signal(signal.SIGALRM)
    elif _armed_mechanism == "faulthandler":
        faulthandler.dump_traceback(file=file or sys.stderr, all_threads=True)
        os._exit(1)


def _default_cancel_later() -> None:
    """Cancel the pending dump-then-exit on the mechanism the last arm latched.

    Nothing latched means this module armed nothing, so nothing is cancelled:
    the alternative — deriving a mechanism to cancel — would reach for a timer
    another owner may hold.  The latch is cleared only once the cancel has
    happened, so a cancel that raises leaves the pending deadline recorded for
    the next beat to retry.
    """
    global _armed_mechanism
    if _armed_mechanism == "alarm":
        arm_process_alarm(0.0)
    elif _armed_mechanism == "faulthandler":
        faulthandler.cancel_dump_traceback_later()
    _armed_mechanism = None


def disarm_inherited_alarm() -> bool:
    """Cancel a process alarm this image inherited across ``execv``; True if one was cancelled.

    ``execve`` preserves ``ITIMER_REAL`` and resets a caught ``SIGALRM`` to its
    default disposition, so an in-app restart or update could hand this process
    the predecessor's pending dump-then-exit deadline as a lethal signal it never
    armed -- during boot, before :meth:`LoopStallWatchdog.start` runs and
    replaces the deadline with its own.  The predecessor cancels its alarm inside
    the exec seam (:func:`kiro_crew.platform_compat.reexec_launcher`,
    :func:`kiro_crew.platform_compat.reexec_python_module`); this is the
    successor's own half, called once from the gateway entrypoint as soon as
    faulthandler is enabled.  Same ownership rule as :func:`exit_mechanism`:
    the timer is ours to clear only while ``SIGALRM`` is at its default
    disposition -- a process that already handles ``SIGALRM`` from Python
    (pytest-timeout in a test worker, an embedding host) owns ``ITIMER_REAL``
    too, and its deadline is left alone.  Nothing is armed here.
    """
    if exit_mechanism() != "alarm":
        return False
    return arm_process_alarm(0.0)


#: How much later the exit comes while an app's hooks are loaded at a gateway start. Under
#: the five minutes the desktop app's liveness probe waits for the deadline in the header.
APP_START_GRACE_SECS: float = 240.0


class LoopStallWatchdog:
    """Detects a wedged asyncio loop and captures the frozen stacks.

    Two layers, both fed by :meth:`beat` (called from the async heartbeat):

    * the kernel's per-process alarm, re-armed by every beat for ``exit_after``
      seconds with faulthandler's ``SIGALRM`` handler registered on the
      crash-dump file, which dumps **and exits** at ``exit_after`` seconds of
      silence — authoritative, GIL-free, no-root, and paused by a host suspend
      (faulthandler's own timer stands in where no alarm exists, see
      :func:`exit_mechanism`); and
    * the daemon-thread :meth:`check` that enriches at ``enrich_after`` and
      dumps **without** exiting at ``stall_after`` — a soft observability
      layer on the monotonic clock, which also reports a resume once at INFO.

    When ``exit_after`` is below ``stall_after`` (the desktop default), the
    alarm exits before the soft threshold.  When it is above ``stall_after``
    (the managed-service default), the soft dump records the transient stall,
    the daemon thread dumps and exits on the first poll after ``exit_after`` of
    silence it could see has passed, and each beat arms the alarm one budget
    later as a backstop (:meth:`_decide_exit`).

    Args:
        stall_after: Seconds of heartbeat silence before the soft daemon-thread
            dump fires. Should comfortably exceed the heartbeat interval
            (default heartbeat is 5s, so 30s ≈ 6 missed ticks avoids false
            positives).
        exit_after: Seconds of silence before the alarm dumps every thread's
            stack and ends the process.  The alarm is re-armed only on each
            :meth:`beat`, so the real silence tolerated is ``exit_after`` minus
            up to one heartbeat interval.  ``None`` disables the exit (only
            the soft dump remains).
        poll_interval: How often the daemon thread evaluates liveness.
        now: Clock the silence is measured on, injectable for tests.  Defaults
            to :func:`kiro_crew.platform_compat.awake_now`, which a host
            suspend does not advance on any platform.
        suspend_clock: Suspend-inclusive clock read beside ``now`` on every
            poll to recognise a resume, ``None`` where the platform has none;
            injectable for tests.  Defaults to
            :func:`kiro_crew.platform_compat.boottime_now`.
        dump: Soft stack-dump callback, injectable for tests. By default a
            soft dump is stderr-only while the alarm is armed, otherwise it is
            written to both ``dump_file`` and stderr.
        arm_later: Arms the dump-then-exit for N seconds, injectable for
            tests so they never arm a real process-ending timer.  Defaults to
            :func:`_default_arm_later`.
        cancel_later: Cancels the armed dump-then-exit, injectable for tests.
            Defaults to :func:`_default_cancel_later`.
        exit_now: Performs the managed stall's dump-then-exit on this thread,
            injectable for tests. Defaults to :func:`_default_exit_now`.
        dump_file: The crash-dump file (any object with ``fileno()``) the
            alarm and the soft-only dump write into.
        enrich_after: Seconds of heartbeat silence before the daemon thread
            emits stall enrichment (stall UTC timestamp + this process's
            established TCP sockets with rx/tx queue depths) to the logger at
            WARNING.  Must sit below ``exit_after`` so the capture lands
            *before* the alarm's dump-then-exit — with the 5s poll cadence,
            15s triggers on the 15–20s tick, ahead of the 25s exit.
            Never written into ``dump_file``: that file is the boot-time
            crash sentinel (line-count classified), so an append would make a
            recovered stall read as a fatal crash on the next startup.  Both
            production stalls to date froze the loop inside websocket frame
            parsing; this records *which* socket without needing a repro.
            The watchdog appends where the loop thread is
            (:func:`kiro_crew.dashboard.stall_enrichment.describe_loop_thread`)
            and, on Windows, logs its CPU over 100 ms next
            (:func:`kiro_crew.diag.thread_cpu.loop_thread_cpu_line`).
        enrich: Enrichment collector ``silence_secs -> lines``, injectable for
            tests.  Defaults to
            :func:`kiro_crew.dashboard.stall_enrichment.collect_stall_enrichment`.
        loop_major_faults: Reads the loop thread's major-fault count from its
            native thread id, ``None`` when unknown; injectable for tests.
            Defaults to :func:`read_thread_major_faults`.  macOS passes
            :func:`read_loop_pageins_under_pressure` instead.
        paging_grace_max: Longest the exit may be deferred past ``exit_after``
            while the loop keeps paging.  ``None`` resolves to the module
            :data:`PAGING_GRACE_MAX_SECS` at construction; macOS passes the
            shorter :data:`PAGING_GRACE_MAX_SECS_MACOS` because its page-in
            signal is process-wide rather than per-thread.
        progress: Decides how long a silent desktop loop still has, injectable
            for tests. Built when ``desktop_hosted`` with a budget below
            ``stall_after``.
        log: Logger, injectable for tests.
    """

    # Floor between heartbeat-lag captures, across episodes.
    _LAG_CAPTURE_COOLDOWN_SECS = 60.0
    # Sustained lag: a loop that keeps answering late, never long enough for a
    # stall dump, still makes every request take seconds. The heartbeat sleeps
    # this long between beats, so a gap past it is lag.
    _HEARTBEAT_INTERVAL_SECS = 5.0
    _SUSTAINED_LAG_SECS = 2.0
    _SUSTAINED_LAG_SAMPLES = 3

    def __init__(
        self,
        *,
        stall_after: float = 30.0,
        exit_after: float | None = 25.0,
        poll_interval: float = 5.0,
        now: Callable[[], float] = awake_now,
        suspend_clock: Callable[[], float | None] | None = None,
        dump: Callable[[], None] | None = None,
        arm_later: Callable[[float], None] | None = None,
        cancel_later: Callable[[], None] | None = None,
        dump_file: "typing.IO[str] | typing.Any | None" = None,
        enrich_after: float = 15.0,
        enrich: "Callable[[float], list[str]] | None" = None,
        loop_major_faults: Callable[[int | None], int | None] = read_thread_major_faults,
        paging_grace_max: float | None = None,
        loop_progress: Callable[[int | None], int | None] | None = None,
        log: logging.Logger | None = None,
        exit_now: Callable[[], None] | None = None,
        wall: Callable[[], float] = time.time,
        host_stalled: Callable[[], bool] | None = None,
        desktop_hosted: bool = False,
        progress: LoopProgress | None = None,
        tree_hold: "TreeHold | None" = None,
        reasons: Callable[[dict[str, typing.Any]], object] | None = None,
        cpu_clock: Callable[[], float] = time.process_time,
    ) -> None:
        self._stall_after = stall_after
        # The budget as configured, and the one in force (:meth:`while_an_app_starts`).
        self._budget = exit_after
        self._apps_starting = 0
        self._exit_after = exit_after
        self._poll_interval = poll_interval
        self._now = now
        self._suspend_clock = suspend_clock or boottime_now
        self._dump_file = dump_file
        self._dump = dump
        self._arm_later = arm_later or (lambda t: _default_arm_later(t, dump_file))
        self._cancel_later = cancel_later or _default_cancel_later
        self._exit_now = exit_now or (lambda: _default_exit_now(dump_file))
        self._enrich_after = enrich_after
        self._enrich = enrich or collect_stall_enrichment
        self._enriched = False
        self._lag_enriched = False
        self._lag_inflight = False
        self._lag_next_at = 0.0
        self._log = log or logger
        self._last_beat = now()
        # The gap the latest beat closed (loop thread writes, daemon reads).
        self._last_gap: float | None = None
        # Sustained-lag state, read and written on the daemon thread only.
        self._lag_sampled_generation = 0
        self._lag_streak = 0
        self._lag_episode_max = 0.0
        self.lagging = False
        self.sustained_lag_episodes = 0
        # ``threading.get_ident()`` of the thread that started the watchdog or
        # last beat: the loop thread the enrichment locates.  None until then.
        self._loop_thread_id: int | None = None
        # The kernel's id for that same thread, which names its procfs row.
        self._loop_native_thread_id: int | None = None
        self._loop_major_faults = loop_major_faults
        # The grace cap for THIS instance, resolved from the module default at
        # construction when not given.  Reading the module name here (not as a
        # default-arg value, which binds once at def time) keeps a
        # ``monkeypatch.setattr(loop_watchdog, "PAGING_GRACE_MAX_SECS", ...)``
        # done before construction effective, and lets the macOS watchdog pass
        # the shorter ``PAGING_GRACE_MAX_SECS_MACOS`` without a platform branch
        # inside the hot path.
        self._paging_grace_max = (
            PAGING_GRACE_MAX_SECS if paging_grace_max is None else paging_grace_max
        )
        # The WARNING a paging deferral logs, once per silence. Selected from
        # the grace cap, the same signal that already distinguishes the macOS
        # watchdog without a platform branch: the macOS cap pairs with the
        # process-wide page-in message, every other cap with the Linux
        # per-thread major-fault message. Takes three %-args: silence seconds,
        # the count delta, total budget.
        self._paging_log_message = (
            _PAGING_MESSAGE_MACOS
            if self._paging_grace_max == PAGING_GRACE_MAX_SECS_MACOS
            else _PAGING_MESSAGE_LINUX
        )
        # On a managed budget the daemon thread makes the stall exit and the
        # kernel alarm is a backstop this much later (see the module docstring).
        self._decides_exit = exit_after is not None and exit_after >= stall_after
        self._backstop_slack = (
            min(exit_after, self._paging_grace_max)
            if self._decides_exit and exit_after is not None
            else 0.0
        )
        # The host-stall hold (see the module docstring): the reader, whether it is
        # allowed (an exit budget, not desktop-hosted), whether the last poll read a
        # stall, and the beat generation whose silence the daemon thread then owns
        # the exit of.
        self._host_stalled = host_stalled
        self._host_hold_on = (
            host_stalled is not None and exit_after is not None and not desktop_hosted
        )
        self._host_stalling = False
        self._held_generation: int | None = None
        # The guard hold (see the module docstring): the memory guard's off-loop step,
        # the reason-record writer, and per silence (beat generation) on the daemon
        # thread only: whether it read a stall, the trees the guard stopped or could
        # not end, the last step's leftovers and idle reason, and the silence until
        # which the hold settles after a stop.
        self._tree_hold = tree_hold
        self._reasons = reasons
        self._reasons_pending = False
        self._hold_generation: int | None = None
        self._stalled_in_silence = False
        self._hold_stopped: list[typing.Any] = []
        self._hold_failed: list[typing.Any] = []
        self._hold_left: tuple[typing.Any, ...] = ()
        self._hold_idle: str | None = None
        # Whether a step this silence found the guard's own trigger held.
        self._guard_triggered = False
        self._settle_until: float | None = None
        # Per silence (beat generation), on the daemon thread only: the seconds
        # it could not run, the silence net of those at which it exits, and
        # whether it has started that exit.
        self._paused_generation: int | None = None
        self._paused = 0.0
        self._exit_due = exit_after or 0.0
        self._exit_started = False
        self._pause_logged = False
        self._own_pause_logged = False
        self._last_check_mono: float | None = None
        self._cpu_clock = cpu_clock
        self._last_check_cpu: float | None = None
        # Counts beats, so a paging deferral can tell that the loop beat after
        # it sampled and must leave the beat's fresh deadline alone.
        self._beat_generation = 0
        # (beat generation, major faults) at the previous poll, and the beat
        # generation whose silence has already logged its paging deferral.
        self._fault_baseline: tuple[int, int] | None = None
        self._paging_logged_generation: int | None = None
        # The same pair for the runtime fabric's busy deferral
        # (``loop_watchdog_fabric.defer_exit_while_busy``); its reader when None is
        # ``loop_watchdog_fabric.read_thread_progress``.
        self._loop_progress = loop_progress
        self._progress_baseline: tuple[int, int] | None = None
        self._busy_logged_generation: int | None = None
        # Desktop budget only: tells a slow loop from a stuck one (loop_progress).
        self._progress = progress
        if progress is None and desktop_hosted and exit_after is not None:
            if not self._decides_exit:
                self._progress = LoopProgress(exit_after)
        self._progress_logged_generation: int | None = None
        # Serialises alarm changes and the final exit decision with beat/stop.
        self._alarm_lock = threading.Lock()
        # Where the dump file ended before the loop thread's stack was written
        # into it, so a recovery can truncate it back. None when not written.
        self._loop_stack_offset: int | None = None
        self._dumped = False
        # When the armed alarm is due, on the ``now`` clock: set by every arm,
        # read by the daemon thread, which records it in the dump file's header
        # on the wall clock (:meth:`_record_alarm_due`). ``_due_written`` is the
        # value last written there, None for the header's "no alarm".
        self._wall = wall
        self._alarm_due_at: float | None = None
        self._due_written: int | None = None
        # True only between start() and stop() when exit_after is set; gates the
        # alarm so a dashboard-only process (e.g. `kirocrew chat`, where
        # start() is never called) never arms a process-ending timer.
        self._later_active = False
        # The two clock readings of the last poll, for the suspend comparison.
        self._last_poll_mono: float | None = None
        self._last_poll_suspend: float | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # The default-executor probe in flight, when it was submitted, and whether
        # it has outwaited EXECUTOR_STALL_SECS. Written on the loop thread; the
        # daemon thread reads the flag to skip the paging deferral.
        self._executor_probe: asyncio.Future[None] | None = None
        self._executor_probe_at = 0.0
        self._executor_busy_log_at: float | None = None
        self._executor_stalled = False

    def beat(self) -> None:
        """Record that the event loop is alive *now* and re-pet the alarm.

        Called from the async heartbeat each tick.  The liveness write is a
        single atomic float store (the GIL makes it safe between the loop thread
        and the daemon thread).  While the alarm is armed, each beat cancels and
        re-arms it, so it only fires after a genuine ``exit_after`` gap with no
        beats — i.e. a real wedge, not a transient lag.  It also records the
        calling thread as the loop thread the stall enrichment locates.
        """
        with self._alarm_lock:
            beat_at = self._now()
            self._last_gap = beat_at - self._last_beat
            self._last_beat = beat_at
            self._loop_thread_id = threading.get_ident()
            self._loop_native_thread_id = threading.get_native_id()
            self._beat_generation += 1
        if self._later_active and self._exit_after is not None:
            if self._host_stalling:
                # Armed under the lock in ``_rearm_alarm``; the generation this beat
                # opened is the silence the daemon thread owns the exit of.
                self._held_generation = self._beat_generation
                self._rearm_alarm(self._exit_after + HOST_STALL_GRACE_MAX_SECS)
            else:
                self._rearm_alarm(self._exit_after + self._backstop_slack)

    @contextlib.contextmanager
    def while_an_app_starts(self) -> Iterator[None]:
        """Move the exit :data:`APP_START_GRACE_SECS` later for the body. Loop thread only."""
        self._count_app_start(1)
        try:
            yield
        finally:
            self._count_app_start(-1)

    def _count_app_start(self, change: int) -> None:
        self._apps_starting += change
        if self._budget is not None:
            self._exit_after = self._budget + (APP_START_GRACE_SECS if self._apps_starting else 0)
            # The alarm, and the daemon thread's own exit, are measured from a beat.
            self.beat()

    def default_executor_live(self, loop: asyncio.AbstractEventLoop) -> bool:
        """Probe *loop*'s default executor; ``False`` once a probe has waited too long.

        The heartbeat beats only while this is ``True``.  With no probe in
        flight it submits a no-op to the default executor, the queue every
        ``asyncio.to_thread`` call waits in.  A probe still unrun after
        :data:`EXECUTOR_STALL_SECS` means the pool is wedged while the loop runs
        on: one ERROR, then ``False``, so the withheld beat meets the same
        enrichment, dump and exit as a wedged loop.  Once the probe runs the
        answer is ``True`` again and the stall recovers.  Loop thread only.
        """
        probe = self._executor_probe
        if probe is not None and not probe.done():
            waited = self._now() - self._executor_probe_at
            self._note_executor_busy(loop, waited)
            if waited < EXECUTOR_STALL_SECS:
                return True
            if not self._executor_stalled:
                self._executor_stalled = True
                self._log.error(
                    "default executor has not run a no-op in %.0fs while the event loop runs, "
                    "so every to_thread call is stuck; withholding the heartbeat so the stall "
                    "watchdog dumps every thread's stack (the 'event loop silent' lines that "
                    "follow are this executor, not the loop)",
                    waited,
                )
            return False
        if self._executor_stalled:
            self._executor_stalled = False
            self._log.warning("default executor ran its probe again; heartbeat resumed")
        self._executor_probe_at = self._now()
        self._executor_probe = loop.run_in_executor(None, _executor_noop)
        return True

    def _note_executor_busy(self, loop: asyncio.AbstractEventLoop, waited: float) -> None:
        """Log what holds the default executor once a probe waited :data:`EXECUTOR_BUSY_SECS`."""
        now = self._now()
        if waited < EXECUTOR_BUSY_SECS or (
            self._executor_busy_log_at is not None
            and now - self._executor_busy_log_at < EXECUTOR_BUSY_LOG_EVERY_SECS
        ):
            return
        describe = getattr(getattr(loop, "_default_executor", None), "describe_running", None)
        if describe is None:
            return  # an executor Kiro Crew did not build
        self._executor_busy_log_at = now
        try:
            self._log.warning(
                "default executor busy: a call has waited %.0fs for a worker; %s",
                waited,
                describe(),
            )
        except Exception:  # noqa: BLE001 - a record must never stop the heartbeat
            self._log.debug("default executor holders not read", exc_info=True)

    def _rearm_alarm(self, seconds: float, *, unless_beat_since: int | None = None) -> bool:
        """Cancel the pending alarm and arm a fresh one ``seconds`` from now.

        Runs on the loop thread for a beat and on the daemon thread for a
        paging deferral, so the cancel-then-arm pair holds ``_alarm_lock``.
        ``unless_beat_since`` is the beat generation a deferral sampled at: a
        beat since then has armed the full budget, which a deferral's shorter
        remainder must not replace.  Nor may a deferral arm earlier than the
        alarm already pending: the busy cap is shorter than the paging grace,
        and the later of the two holds.  A beat that lands after this check
        waits on the lock and arms last.  Returns ``True`` when an alarm at
        or past the asked deadline is armed, the pending later one included,
        so the deferral still moves its own exit; ``False`` when none is:
        the alarm is inactive, a beat came since the sample, the cancel
        failed, or the arm failed.
        """
        with self._alarm_lock:
            if not self._later_active:
                return False
            if unless_beat_since is not None and unless_beat_since != self._beat_generation:
                return False
            if (
                unless_beat_since is not None
                and runtime_fabric_on()
                and self._alarm_due_at is not None
                and self._now() + seconds < self._alarm_due_at
            ):
                return True
            try:
                self._cancel_later()
            except Exception:  # pragma: no cover - never let petting crash the loop
                # Cancellation failed, so the previous alarm may still be
                # pending and still owns the crash file.  Keep the active flag
                # rather than creating a competing soft sentinel on that
                # uncertain path.
                self._log.exception("loop watchdog failed to cancel the alarm before re-arm")
                return False
            try:
                self._arm_later(seconds)
                self._alarm_due_at = self._now() + seconds
            except Exception:  # pragma: no cover - never let petting crash the loop
                # Cancellation succeeded but no replacement alarm exists, and
                # with the flag cleared no later beat arms one: the exit is off
                # for the rest of this run, so the soft watchdog writes the
                # discoverable file as well as stderr from here on.
                self._later_active = False
                self._log.exception(
                    "loop watchdog failed to re-arm the alarm; the stall exit stays off "
                    "for the rest of this run"
                )
                return False
            return True

    def _note_sustained_lag(self) -> None:
        """Warn once per episode when the loop keeps beating late.

        One sample per new beat: the gap that beat closed, past the heartbeat's
        own sleep. ``_SUSTAINED_LAG_SAMPLES`` samples in a row over
        ``_SUSTAINED_LAG_SECS`` open an episode. A loop that stops beating
        altogether is the stall path below, not this one. Logged from this
        thread, so the warning reaches the journal while the loop is the thing
        that is slow.
        """
        generation = self._beat_generation
        gap = self._last_gap
        if generation == self._lag_sampled_generation or gap is None:
            return
        # Polls run every few seconds and beats about as often, so two beats
        # can land between polls; the newest gap stands for both.
        self._lag_sampled_generation = generation
        lag = gap - self._HEARTBEAT_INTERVAL_SECS
        if lag < self._SUSTAINED_LAG_SECS:
            self._lag_streak = 0
            if self.lagging:
                self.lagging = False
                self._log.info(
                    "event loop recovered from sustained lag (worst %.1fs)",
                    self._lag_episode_max,
                )
            self._lag_episode_max = 0.0
            return
        self._lag_streak += 1
        self._lag_episode_max = max(self._lag_episode_max, lag)
        if not self.lagging and self._lag_streak >= self._SUSTAINED_LAG_SAMPLES:
            self.lagging = True
            self.sustained_lag_episodes += 1
            self._log.warning(
                "event loop lagging: %d heartbeats in a row ran %.1fs+ late (latest %.1fs); "
                "every request waits that long",
                self._lag_streak,
                self._SUSTAINED_LAG_SECS,
                lag,
            )

    def check(self) -> bool:
        """Evaluate liveness once.  Returns ``True`` iff a soft dump was emitted.

        Pure and synchronous so tests can step it with fake clocks.  Emits at
        most one dump per stall episode and re-arms when the loop recovers.

        Stages by silence duration on the monotonic clock (defaults):
        **enrichment** at ``enrich_after`` (15s) — stall timestamp + socket
        table emitted to the logger at WARNING while the armed 25s alarm is
        still pending — then the **soft dump** at ``stall_after`` (30s),
        reachable only when the alarm is off, failed, or set later.

        A poll first compares the two clocks' advance since the previous poll:
        the suspend-inclusive clock running ahead of the monotonic one by
        :data:`SUSPEND_SKEW_MIN_SECS` or more means the host was suspended for
        that long.  That is reported once at INFO and changes no decision —
        the silence measured here is monotonic, and the alarm pauses during a
        suspend, so a suspend never counts as a stall on either layer.

        The other enrichment lines go to the logger only.  The one thing the
        watchdog writes into ``dump_file`` is the loop thread's stack and CPU
        sample (:meth:`_write_loop_stack`), and it truncates that away again when the
        loop recovers: the file is the boot-time crash sentinel
        (``crash_dump_store._is_header_only`` counts lines), so a recovered
        stall must leave it header-only.  The journal WARNING survives both
        outcomes — the process lives to keep logging on recovery, and journald
        has already persisted the line when the alarm ends a fatal stall.
        """
        mono = self._now()
        self._note_resume(mono)
        self._record_alarm_due(mono)
        generation = self._beat_generation
        silence = mono - self._last_beat
        self._note_own_pause(mono, silence, generation)
        self._note_sustained_lag()
        self._defer_exit_while_paging(silence)
        self._defer_exit_while_progressing(silence, generation)
        self._hold_while_host_stalls(silence, generation)
        if runtime_fabric_on():
            from kiro_crew.dashboard import loop_watchdog_fabric  # noqa: PLC0415 -- on only

            loop_watchdog_fabric.defer_exit_while_busy(self, silence)
        self._decide_exit(silence, generation)
        if silence >= self._enrich_after and not self._enriched:
            self._enriched = True
            try:
                lines = self._enrich(silence)
            except Exception:  # pragma: no cover - collector already degrades; belt & braces
                self._log.exception("loop watchdog stall enrichment failed")
                lines = ["=== STALL ENRICHMENT FAILED (collector raised) ==="]
            if runtime_fabric_on():
                from kiro_crew.dashboard import loop_watchdog_fabric  # noqa: PLC0415 -- on only

                lines = [*lines, *loop_watchdog_fabric.stall_lines(self._loop_thread_id)]
            else:
                lines = [*lines, *describe_loop_thread(self._loop_thread_id)]
            # Both captures come before the CPU sample: the alarm stays armed while it sleeps.
            self._log.warning(
                "event loop silent %.1fs — stall enrichment captured:\n%s",
                silence,
                "\n".join(lines),
            )
            self._write_loop_stack(silence)
            cpu_lines = loop_thread_cpu_line(self._loop_native_thread_id)
            if cpu_lines and self._beat_generation != generation:
                # The sample spans a beat, so it holds CPU spent after the stall.
                cpu_lines = ["(loop thread cpu unavailable: the loop beat during the capture)"]
            if self._dump_file is not None and self._loop_stack_offset is not None:
                # Part of the block, so a recovery truncates it away too.
                with contextlib.suppress(OSError):
                    os.write(
                        self._dump_file.fileno(),
                        "".join(f"# {line}\n" for line in cpu_lines).encode("utf-8", "replace"),
                    )
            for line in cpu_lines:
                self._log.warning("event loop silent %.1fs — %s", silence, line)
        if silence >= self._stall_after:
            if not self._dumped:
                self._dumped = True
                self._log.error(
                    "event loop STALLED for %.1fs — dumping all thread stacks. "
                    "The loop thread is almost certainly blocked in a syscall "
                    "(e.g. an un-timed-out socket close on a teardown path).",
                    silence,
                )
                try:
                    if self._dump is not None:
                        self._dump()
                    elif self._later_active:
                        # A managed service may recover before its wider alarm
                        # budget. Keep that diagnostic in the journal; the
                        # alarm owns the fatal crash-sentinel file.
                        _default_dump()
                    else:
                        # No alarm can create a discoverable artifact, so
                        # retain the soft-only dump in the dedicated file too.
                        _default_dump(self._dump_file)
                except Exception:  # pragma: no cover - dump must never crash the watchdog
                    self._log.exception("loop watchdog stack dump failed")
                return True
            return False
        if silence >= self._enrich_after:
            # Mid-episode: enriched but below the soft-dump threshold.  Keep the
            # episode flags so neither capture repeats within one stall.
            return False
        # Healthy / recovered — silence is back below the first threshold.
        if self._dumped:
            self._log.warning("event loop recovered after stall (last beat %.1fs ago)", silence)
        if self._enriched and not self._dumped:
            self._log.warning(
                "event loop recovered after stall enrichment (last beat %.1fs ago)",
                silence,
            )
        self._drop_loop_stack()
        self._dumped = False
        self._enriched = False
        return False

    def _record_alarm_due(self, mono: float) -> None:
        """Keep the dump header's ``alarm-due=`` value at the armed alarm's deadline.

        Written from this thread, so the loop thread does no file I/O for it.
        The kernel holds an expired alarm until the process runs again, so a
        dump that fired well after the recorded deadline belongs to a process
        the host stopped running, not to a wedged loop
        (:func:`kiro_crew.dashboard.crash_dump_store.dump_host_pause_secs`).
        "No alarm" is written once the alarm is off, before this poll can
        write a soft dump into the file, so a late soft dump never reads as a
        late alarm.

        shortcut: the value is moved to the wall clock once per poll, so a
        host suspend that ends less than one poll before the alarm fires
        leaves a deadline that reads the suspend as lateness; upgrade if such
        dumps turn up.
        """
        due = self._alarm_due_at if self._later_active else None
        value = None if due is None else int(self._wall() + (due - mono))
        if value == self._due_written:
            return
        record_alarm_due(self._dump_file, value)
        self._due_written = value

    def _write_loop_stack(self, silence: float) -> None:
        """Write the loop thread's stack into the dump file, ahead of the fatal dump.

        faulthandler lists at most :data:`FAULTHANDLER_MAX_THREADS` threads,
        newest first, so in a gateway with more threads the loop thread (the
        oldest) is the one it leaves out.  This block is written from the
        daemon thread while the alarm is still pending, so the alarm's
        all-thread dump lands after it and the readers in
        :mod:`kiro_crew.dashboard.crash_dump_store` take it as the wedged
        thread.  Only while the alarm is armed: that is the only case where
        the file is not otherwise written, and :meth:`_drop_loop_stack`
        removes the block if the loop recovers.  Nothing here runs in a
        signal handler.  A daemon thread that cannot get the GIL in time (the
        loop thread holds it inside a C call, or the whole host is frozen)
        writes nothing, and the readers then say the loop thread is missing.
        """
        target, thread_id = self._dump_file, self._loop_thread_id
        if target is None or thread_id is None or not self._later_active:
            return
        generation = self._beat_generation
        try:
            frames = sys._current_frames()
            frame = frames.get(thread_id)
            if frame is None:
                return
            cut = (
                f"; only the newest {FAULTHANDLER_MAX_THREADS} are listed after this block"
                if len(frames) > FAULTHANDLER_MAX_THREADS
                else ""
            )
            lines = [
                f"# Event-loop thread after {silence:.0f}s of silence, written by the loop "
                f"watchdog: {len(frames)} threads were alive{cut}.\n",
                f"{LOOP_THREAD_HEADER} 0x{thread_id:016x} (most recent call first):\n",
            ]
            for _depth in range(FAULTHANDLER_MAX_FRAMES):
                if frame is None:
                    break
                code = frame.f_code
                lines.append(
                    f'  File "{code.co_filename}", line {frame.f_lineno} in {code.co_name}\n'
                )
                frame = frame.f_back
            lines.append("\n")
            fd = target.fileno()
            offset = os.lseek(fd, 0, os.SEEK_CUR)
            os.write(fd, "".join(lines).encode("utf-8", "replace"))
            self._loop_stack_offset = offset
        except Exception:  # noqa: BLE001 - a capture must never stop the watchdog
            self._log.debug("loop watchdog could not write the loop thread's stack", exc_info=True)
            return
        # A beat or a stop() that landed while the block was being written makes
        # it stale, and stop() saw no offset to drop, so the writer drops it.
        # Nothing on the loop thread touches the file: a beat leaves a stale
        # block to the next poll's recovery branch.
        # shortcut: a block from a recovered stall stays until that poll, so if
        # the loop holds the GIL in a C call within one poll of recovering and
        # the gateway has over 100 threads, the readers show the old stack;
        # upgrade if such dumps turn up.
        if self._stop.is_set() or self._beat_generation != generation:
            self._drop_loop_stack()

    def _drop_loop_stack(self) -> None:
        """Truncate the dump file back to before :meth:`_write_loop_stack`'s block."""
        offset, self._loop_stack_offset = self._loop_stack_offset, None
        if offset is None or self._dump_file is None:
            return
        try:
            fd = self._dump_file.fileno()
            os.ftruncate(fd, offset)
            os.lseek(fd, offset, os.SEEK_SET)
        except OSError:
            self._log.warning(
                "loop watchdog could not remove the loop thread's stack from the dump file; "
                "the next start may report this recovered stall as a crash",
                exc_info=True,
            )

    def _defer_exit_while_paging(self, silence: float) -> None:
        """Re-arm the alarm while the silent loop thread keeps paging.

        A rise in the loop thread's major-fault count between two polls of
        one silence means the silent thread is reading swapped-out memory back
        in: progress the heartbeat cannot see.  Only a silence of two poll
        intervals counts, so drift between the heartbeat and the poll cannot
        make a healthy loop's stray fault look like paging.  The fresh
        deadline never reaches past ``exit_after + PAGING_GRACE_MAX_SECS`` of total
        silence.

        Nothing is deferred when ``exit_after`` is below ``stall_after``: that
        is the desktop budget, which :meth:`_defer_exit_while_progressing`
        covers.  Nor while the beat is
        withheld for a wedged default executor: the loop thread is running
        then, so its faults say nothing about the silence.
        """
        exit_after = self._exit_after
        if (
            not self._later_active
            or exit_after is None
            or exit_after < self._stall_after
            or self._executor_stalled
        ):
            return
        generation = self._beat_generation
        if silence < 2 * self._poll_interval:
            self._fault_baseline = None
            return
        major_faults = self._loop_major_faults(self._loop_native_thread_id)
        baseline, self._fault_baseline = (
            self._fault_baseline,
            None if major_faults is None else (generation, major_faults),
        )
        if major_faults is None or baseline is None or baseline[0] != generation:
            return
        if major_faults <= baseline[1]:
            return
        remaining_budget = exit_after + self._paging_grace_max - silence
        if remaining_budget <= 0:
            return
        deferral = min(exit_after, remaining_budget)
        backstop = min(deferral + self._backstop_slack, remaining_budget)
        if not self._rearm_alarm(backstop, unless_beat_since=generation):
            return
        # The daemon thread's own exit moves with the deferral; the backstop
        # it just armed stays one budget behind, inside the grace cap.
        self._exit_due = silence - self._paused + deferral
        self._exit_started = False
        if runtime_fabric_on():
            from kiro_crew.dashboard import loop_watchdog_fabric  # noqa: PLC0415 -- on only

            # Paging, not wedged: new sessions wait until it stops, so it can.
            loop_watchdog_fabric.note_paging()
        if self._paging_logged_generation != generation:
            self._paging_logged_generation = generation
            self._log.warning(
                self._paging_log_message,
                silence,
                major_faults - baseline[1],
                exit_after + self._paging_grace_max,
            )

    def _defer_exit_while_progressing(self, silence: float, generation: int) -> None:
        """Move a desktop gateway's alarm while its silent loop still works.

        :class:`~kiro_crew.dashboard.loop_progress.LoopProgress` says how long
        the loop still has. The deadline goes into the dump file's header at
        once: the desktop app reads it there and leaves the gateway alone until
        it has passed. Not while the beat is withheld for a wedged default
        executor: the loop runs then, so its callbacks say nothing about the
        silence.
        """
        progress, thread_id = self._progress, self._loop_thread_id
        if progress is None or thread_id is None or not self._later_active:
            return
        if self._executor_stalled:
            return
        now = self._now()
        left = progress.seconds_left(now, silence, generation, thread_id)
        due = self._alarm_due_at
        if left is None or left <= 0 or due is None or now + left <= due + 0.5:
            return
        if not self._rearm_alarm(left, unless_beat_since=generation):
            return
        self._record_alarm_due(now)
        budget = self._exit_after or 0.0
        if silence >= budget and self._progress_logged_generation != generation:
            self._progress_logged_generation = generation
            self._log.warning(
                "event loop silent %.1fs but still working (its callbacks move on, or "
                "the running one gets little CPU): the host is slow, so the stall exit "
                "waits, for at most %.0fs of silence",
                silence,
                budget + PROGRESS_GRACE_MAX_SECS,
            )

    def _hold_while_host_stalls(self, silence: float, generation: int) -> None:
        """Move the kernel alarm past the budget while the host stalls on memory.

        Evidence: the host's memory PSI (:func:`host_memory_stalled`). While it
        holds, every beat arms the alarm
        :data:`HOST_STALL_GRACE_MAX_SECS` past the budget (:meth:`beat`), and this
        poll re-arms it now for the silence under way, so an alarm armed before a
        stall cannot fire into its resume. The daemon thread then owns that
        silence's exit (:meth:`_decide_exit`), at the budget net of its own pauses.
        """
        reader = self._host_stalled
        if (
            reader is None
            or not self._host_hold_on
            or not self._later_active
            or self._exit_after is None
        ):
            return
        try:
            stalled = bool(reader())
        except Exception:  # noqa: BLE001 - a reading must never stop the watchdog
            stalled = False
        was, self._host_stalling = self._host_stalling, stalled
        if stalled:
            self._open_hold(generation)
            self._stalled_in_silence = True
        if not stalled:
            if was:
                self._log.info("host memory stall over; the stall alarm is back on its budget")
            return
        # Re-asserted on every stalled poll: a paging deferral in this same poll may
        # have armed the alarm earlier than the hold's deadline.
        remaining = self._exit_after + HOST_STALL_GRACE_MAX_SECS - silence
        due = self._alarm_due_at
        if remaining > 0 and (due is None or due < self._now() + remaining - 0.5):
            if not self._rearm_alarm(remaining, unless_beat_since=generation):
                return
        # Under the lock, and only for the silence still under way: a beat since this
        # poll sampled owns a newer generation, which a stale poll must not replace.
        with self._alarm_lock:
            if generation == self._beat_generation:
                self._held_generation = generation
        if not was:
            self._log.warning(
                "host is stalling on memory (%s): the stall exit "
                "stays at %.0fs of silence the watchdog could see, and the "
                "kernel alarm moves to %.0fs so a host pause cannot fire it",
                _last_stall_signal,
                self._exit_after,
                self._exit_after + HOST_STALL_GRACE_MAX_SECS,
            )

    def _note_own_pause(self, mono: float, silence: float, generation: int) -> None:
        """Add this poll's own lateness to the time this thread could not run.

        The poll should come one ``poll_interval`` after the previous one; any
        more is time the daemon thread was not running either, so the whole
        process was paused, not the loop wedged.  Counted only within the
        current silence, and reset by a beat.  Logged once per silence.
        """
        prev, self._last_check_mono = self._last_check_mono, mono
        cpu = self._cpu_clock()
        prev_cpu, self._last_check_cpu = self._last_check_cpu, cpu
        if self._paused_generation != generation:
            self._paused_generation = generation
            self._paused = 0.0
            self._exit_due = self._exit_after or 0.0
            self._exit_started = False
            self._pause_logged = False
            self._own_pause_logged = False
        if prev is None:
            return
        late = mono - prev - self._poll_interval
        if late <= 0:
            return
        used = cpu - prev_cpu if prev_cpu is not None else 0.0
        if used >= OWN_CPU_SHARE * (mono - prev):
            # This process ran the whole time: its own threads held the GIL. That is
            # no host pause, so it counts toward the exit like any other silence.
            if self._decides_exit and not self._own_pause_logged and late >= SUSPEND_SKEW_MIN_SECS:
                self._own_pause_logged = True
                self._log.warning(
                    "the stall watchdog's own thread could not run for about %.0fs while "
                    "this process used %.0fs of CPU: its other threads held the GIL. The "
                    "time counts toward the %.0fs stall exit",
                    late,
                    used,
                    self._exit_after,
                )
            return
        self._paused = min(silence, self._paused + late)
        if self._decides_exit and not self._pause_logged and late >= SUSPEND_SKEW_MIN_SECS:
            self._pause_logged = True
            self._log.warning(
                "this process did not run for about %.0fs (the stall watchdog's own thread "
                "was stopped too, not only the event loop): the host paused it, so that "
                "time does not count toward the %.0fs stall exit",
                late,
                self._exit_after,
            )

    def _decide_exit(self, silence: float, generation: int) -> None:
        """Exit on this thread only after the pause-adjusted budget is spent.

        Never shorten the backstop: a pause before the next poll must still
        leave time to account for it. Serialize the final clock and generation
        check with beat/stop so a recovered loop cannot lose to a stale poll.
        Through a host memory stall the guard hold (:meth:`_hold_for_guard`) may
        keep the gateway up past the budget; an exit writes its reason record
        first (:meth:`_write_reason`).
        """
        owns = self._decides_exit or self._held_generation == generation
        if not owns or not self._later_active or self._exit_started:
            return
        if silence - self._paused < self._exit_due:
            # A paging deferral moves the exit, not the guard's turn: once a stalled
            # silence passes its own budget the guard steps, and the outer bound holds.
            if not self._guard_turn(silence, generation):
                return
            if silence < self._outer_bound():
                self._hold_for_guard(silence, generation)
                return
            why: str | None = WHY_OUTER_BOUND
        else:
            why = self._hold_for_guard(silence, generation)
        if why is None:
            return
        forced = why == WHY_OUTER_BOUND
        # The fatal dump marks this watchdog as Current thread, so preserve
        # the loop's identity even when exit precedes the enrichment capture.
        if self._loop_stack_offset is None:
            self._write_loop_stack(silence)
        if generation != self._beat_generation:
            return
        # Gathered here (the survey reads /proc), written only once the exit commits.
        record = self._reason_record("exit", why, silence, survey=True)
        with self._alarm_lock:
            if not self._later_active or generation != self._beat_generation:
                return
            mono = self._now()
            silence = mono - self._last_beat
            self._note_own_pause(mono, silence, generation)
            if not forced and silence - self._paused < self._exit_due:
                return
            self._exit_started = True
            self._emit_reason(record)
            self._exit_now()

    def _open_hold(self, generation: int) -> None:
        """Start the guard hold's per-silence state for *generation*, once."""
        if self._hold_generation == generation:
            return
        self._hold_generation = generation
        self._stalled_in_silence = False
        self._hold_stopped, self._hold_failed = [], []
        self._hold_left, self._hold_idle, self._settle_until = (), None, None
        self._guard_triggered = False
        if self._tree_hold is not None:
            self._tree_hold.reset()

    def _guard_turn(self, silence: float, generation: int) -> bool:
        """Whether a silence whose exit a paging deferral moved still gets the hold:
        it read a stall, a step is wired, and it is past its own budget."""
        return (
            self._host_hold_on
            and self._tree_hold is not None
            and self._hold_generation == generation
            and self._stalled_in_silence
            and silence - self._paused >= (self._exit_after or 0.0)
        )

    def _outer_bound(self) -> float:
        """The silence past which the hold never keeps the gateway: three polls before
        the kernel alarm actually armed, so this thread writes the reason and stack
        first. That alarm is at least the held one (budget plus
        :data:`HOST_STALL_GRACE_MAX_SECS`), and later while a paging deferral moved it,
        so the hold never ends a paging gateway sooner than main's deferral would."""
        held = (self._exit_after or 0.0) + HOST_STALL_GRACE_MAX_SECS
        due = self._alarm_due_at
        armed = held if due is None else max(held, due - self._last_beat)
        return armed - 3 * self._poll_interval

    def _hold_for_guard(self, silence: float, generation: int) -> str | None:
        """Hold a silent loop while the memory guard still has a tree to stop.

        Returns None to hold, else the exit's reason. Holds only in a silence that
        read a host memory stall (:meth:`_hold_while_host_stalls`), with a guard
        step wired: each poll the step stops the one tree the guard would pick,
        and after a stop, or a tree that would not end, the hold settles for
        :data:`HOST_STALL_SETTLE_SECS`. It exits once no tree is left and the
        settle is over, or at :meth:`_outer_bound` whatever is left.
        """
        self._open_hold(generation)
        if not self._host_hold_on or not self._stalled_in_silence:
            return WHY_WEDGE
        if self._tree_hold is None:
            return WHY_NOTHING_LEFT
        if silence >= self._outer_bound():
            return WHY_OUTER_BOUND
        settling = self._settle_until is not None and silence < self._settle_until
        if not self._host_stalling:
            # The stall is over and the loop is still silent: past the last stop's
            # settle, that is a wedge the guard cannot help.
            return None if settling else self._why_nothing_left()
        mono_before = self._now()
        try:
            step = self._tree_hold.step()
        except Exception:  # noqa: BLE001 - a step that raises stops nothing
            self._log.warning("loop watchdog: memory guard step raised", exc_info=True)
            step = None
        # The step's own scan and stop are this thread's work, not a host pause.
        self._last_check_mono = self._now()
        self._last_check_cpu = self._cpu_clock()
        if step is not None:
            self._hold_idle = step.idle
            self._hold_left = step.left
            if step.idle != "guard trigger not held":
                self._guard_triggered = True
        if step is not None and (step.stopped or step.failed):
            # Recorded first, whatever happens next: freeing the memory is what lets
            # the loop beat again, and a tree stopped then must still be told.
            self._hold_stopped.extend(step.stopped)
            self._hold_failed.extend(step.failed)
            now_silence = silence + (self._now() - mono_before)
            self._settle_until = now_silence + HOST_STALL_SETTLE_SECS
            self._write_reason(
                "hold", WHY_STOPPING, now_silence, stopped=step.stopped, failed=step.failed
            )
            self._reasons_pending = True
        if generation != self._beat_generation:
            return None  # the loop beat meanwhile: nothing to exit
        if step is None:
            return None if settling else self._why_nothing_left()
        if step.stopped or step.failed:
            return None
        if step.left or settling:
            return None
        return self._why_nothing_left()

    def _why_nothing_left(self) -> str:
        """Why a held silence with nothing left to stop ends.

        ``wedge`` when no step this silence found the guard's trigger held and nothing
        was stopped: the stall reading came from tight free memory alone, so memory
        is no cause the record can name and no chat is told. Otherwise
        ``memory_stall_nothing_left``.
        """
        if not self._guard_triggered and not self._hold_stopped and not self._hold_failed:
            return WHY_WEDGE
        return WHY_NOTHING_LEFT

    def take_reasons_pending(self) -> bool:
        """Whether a hold wrote a reason since the last call; clears it. Loop thread.

        The heartbeat asks after each beat, so True means the loop recovered from a
        held silence and its records can be told now
        (:func:`kiro_crew.dashboard.watchdog_reasons.deliver`).
        """
        pending, self._reasons_pending = self._reasons_pending, False
        return pending

    def _write_reason(
        self,
        event: str,
        why: str,
        silence: float,
        *,
        stopped: tuple[typing.Any, ...] | None = None,
        failed: tuple[typing.Any, ...] | None = None,
        survey: bool = False,
    ) -> None:
        """Append the reason record for a hold or an exit. Never raises."""
        self._emit_reason(
            self._reason_record(event, why, silence, stopped=stopped, failed=failed, survey=survey)
        )

    def _emit_reason(self, record: dict[str, typing.Any] | None) -> None:
        """Hand *record* to the writer. Never raises."""
        if record is None or self._reasons is None:
            return
        try:
            self._reasons(record)
        except Exception:  # noqa: BLE001 - a record must never stop an exit
            self._log.debug("loop watchdog reason record failed", exc_info=True)

    def _reason_record(
        self,
        event: str,
        why: str,
        silence: float,
        *,
        stopped: tuple[typing.Any, ...] | None = None,
        failed: tuple[typing.Any, ...] | None = None,
        survey: bool = False,
    ) -> dict[str, typing.Any] | None:
        """The reason record for a hold or an exit, or None with no writer. Never raises."""
        if self._reasons is None:
            return None
        try:
            hold = self._tree_hold
            if hold is not None and (hold.last_psi is not None or hold.last_free_gb is not None):
                reading = hold.reading()
            else:
                reading = {"psi_full_avg10": linux_memory_psi_full_avg10(), "free_gb": None}
            heaviest: tuple[typing.Any, ...] = ()
            if survey and hold is not None:
                try:
                    heaviest = hold.survey()[:5]
                except Exception:  # noqa: BLE001 - a survey must never stop an exit
                    self._log.debug("loop watchdog: tree survey failed", exc_info=True)
            stopped = tuple(self._hold_stopped) if stopped is None else stopped
            failed = tuple(self._hold_failed) if failed is None else failed
            return {
                "event": event,
                "why": why,
                "pid": os.getpid(),
                # One silence's hold and exit records are told as one.
                "silence": f"{os.getpid()}-{self._hold_generation}",
                "budget_secs": self._exit_after,
                "silence_secs": round(silence, 1),
                "paused_secs": round(self._paused, 1),
                **reading,
                "guard": self._hold_idle,
                "stopped": [t.as_record() for t in stopped],
                "failed": [t.as_record() for t in failed],
                "left": [t.as_record() for t in self._hold_left],
                "heaviest": [t.as_record() for t in heaviest],
                "threads": threading.active_count(),
            }
        except Exception:  # noqa: BLE001 - a record must never stop an exit
            self._log.debug("loop watchdog reason record failed", exc_info=True)
            return None

    def claim_lag_enrichment(self, lag: float) -> bool:
        """Return ``True`` at most once per episode of heartbeat lag.

        Cheap and non-blocking, so the heartbeat may call it on the loop every
        tick, before :meth:`beat`. A lag at or below the heartbeat's 1s warning
        threshold ends the episode. A stall :meth:`check` already captured, a
        capture still running, or one within the cooldown is not captured. On
        ``True`` the caller runs :meth:`log_lag_enrichment` off the loop.
        """
        if lag <= 1.0:
            self._lag_enriched = False
            return False
        now = self._now()
        if self._lag_enriched or self._enriched or self._lag_inflight or now < self._lag_next_at:
            return False
        self._lag_next_at = now + self._LAG_CAPTURE_COOLDOWN_SECS
        self._lag_enriched = True
        self._lag_inflight = True
        return True

    def log_lag_enrichment(self, lag: float) -> None:
        """Log the ``enrich`` capture for a recovered heartbeat lag.

        Logger only, never ``dump_file``, for the crash-sentinel reason that
        :meth:`check` gives. The collector's own header describes a capture
        taken during a stall, so it is replaced. Reads procfs: run off the loop.
        """
        try:
            lines = self._enrich(lag)[1:]
        except Exception:  # pragma: no cover - collector already degrades
            self._log.exception("loop watchdog lag enrichment failed")
            lines = ["(collector raised)"]
        finally:
            self._lag_inflight = False
        self._log.warning(
            "event-loop heartbeat lag %.1fs — socket snapshot after recovery:\n%s",
            lag,
            "\n".join(lines),
        )

    def _note_resume(self, mono: float) -> None:
        """Compare the two clocks' advance since the last poll; log a suspend once.

        On a live host the suspend-inclusive clock and the monotonic clock
        advance together.  Time the host spent suspended advances only the
        former, so their difference across one poll is the length of a sleep
        that ended since the last poll.  The comparison is between consecutive
        polls, not since the last beat, so one resume produces one line.
        """
        try:
            suspend_now = self._suspend_clock()
        except Exception:  # pragma: no cover - a clock read must never stop the check
            self._log.debug("loop watchdog suspend clock unreadable", exc_info=True)
            return
        if suspend_now is None:
            return
        prev_mono, prev_suspend = self._last_poll_mono, self._last_poll_suspend
        self._last_poll_mono, self._last_poll_suspend = mono, suspend_now
        if prev_mono is None or prev_suspend is None:
            return
        mono_delta = mono - prev_mono
        skew = (suspend_now - prev_suspend) - mono_delta
        if skew >= SUSPEND_SKEW_MIN_SECS:
            self._log.info(
                "host was suspended (or its clock stepped forward) for about %.0fs: the "
                "suspend-inclusive clock advanced %.0fs while the monotonic clock advanced "
                "%.1fs since the last poll; the event loop's heartbeat silence is %.1fs on "
                "the monotonic clock and the stall alarm paused with the host, so this is "
                "not a stall and nothing exits",
                skew,
                skew + mono_delta,
                mono_delta,
                mono - self._last_beat,
            )

    def _run(self) -> None:
        # ``Event.wait`` returns True only when stopped; on timeout it returns
        # False, which is our cue to run another liveness check.
        while not self._stop.wait(self._poll_interval):
            try:
                self.check()
            except Exception:  # pragma: no cover - watchdog must outlive any error
                self._log.exception("loop watchdog check raised")
        # Stopped: no alarm can follow, so an orderly stop must not leave the
        # block behind to read as a crash at the next start.  Dropped here,
        # on this thread, so all dump-file I/O stays off the loop thread.
        self._drop_loop_stack()

    def start(self) -> None:
        """Arm the dump-then-exit alarm and spawn the daemon thread (idempotent).

        Called on the loop thread, which it records, so a stall before the
        first beat can still read that thread's fault count.
        """
        if self._thread is not None:
            return
        self._stop.clear()
        self._last_beat = self._now()
        self._loop_thread_id = threading.get_ident()
        self._loop_native_thread_id = threading.get_native_id()
        self._last_poll_mono = None
        self._last_poll_suspend = None
        self._last_check_mono = self._last_beat
        self._last_check_cpu = self._cpu_clock()
        # Prime the authoritative dump-then-exit before the first beat.
        if self._exit_after is not None:
            try:
                self._cancel_later()
                self._arm_later(self._exit_after + self._backstop_slack)
                self._alarm_due_at = self._now() + self._exit_after + self._backstop_slack
                self._later_active = True
            except Exception:  # pragma: no cover - degrade to soft dump only
                self._log.exception("loop watchdog failed to arm the stall alarm")
                self._later_active = False
        self._thread = threading.Thread(target=self._run, name="loop-stall-watchdog", daemon=True)
        self._thread.start()
        if self._exit_after is not None and self._enrich_after >= self._exit_after:
            # Not fatal — enrichment just never lands before the exit.  Flag it
            # so a tuned exit budget doesn't silently disable the capture.
            self._log.warning(
                "loop watchdog enrich_after (%.0fs) >= exit_after (%.0fs); "
                "stall enrichment will not be captured before dump-then-exit",
                self._enrich_after,
                self._exit_after,
            )
        if self._exit_after is not None and self._later_active:
            exit_desc = f"{self._exit_after:.0f}s ({exit_mechanism()})"
        else:
            exit_desc = "off"
        self._log.info(
            "loop stall watchdog armed (stall_after=%.0fs, poll=%.0fs, exit_after=%s, "
            "enrich_after=%.0fs)",
            self._stall_after,
            self._poll_interval,
            exit_desc,
            self._enrich_after,
        )

    def stop(self, timeout: float | None = 2.0) -> None:
        """Cancel the alarm, signal the daemon thread to exit, join it (idempotent)."""
        self._stop.set()
        # Under the lock, so a paging deferral on the daemon thread cannot
        # arm a fresh alarm after this cancel.
        with self._alarm_lock:
            if self._later_active:
                self._later_active = False
                try:
                    self._cancel_later()
                except Exception:  # pragma: no cover - cancel must never crash shutdown
                    self._log.exception("loop watchdog failed to cancel the stall alarm")
        # The daemon thread drops a loop-thread block on its way out (_run), so
        # this method, which runs on the loop thread, does no file I/O.
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def is_running(self) -> bool:
        """True while the daemon thread is started (between start() and stop()).

        A small public accessor so callers/tests can assert lifecycle state
        without reaching into the private ``_thread`` attribute.
        """
        return self._thread is not None and self._thread.is_alive()
