"""The health notice a running sub-agent sends its parent.

A sub-agent has no tool-call or wall-clock limit by default, so the parent model is
the one that decides whether a quiet child is working or stuck. The notice gives it the
facts to decide with: the liveness reading, how long the run has gone, its idle time,
tool calls and credits. The parent answers with the tools it already has
(``spawn_status``, ``spawn_steer``, ``spawn_stop``, ``spawn_continue``).

The reaper sends it when it flags a run stalled, no tool call of the run's own is in
flight, and the liveness reading is not ``working`` (:func:`notice_fact_holds`). Only
calls stored by ``toolCallId`` count. A native child's own call takes the id-less slot
because its result never reaches the run loop. The run's dispatch of that child (a KAS
subtask or a Claude Task call) is stored by id and holds the notice while the child works.
A matching terminal KAS roster row retires the KAS dispatch.

A run inside its own tool call is waiting on that tool, not idle. The session's tool-stall
watchdog uses the same liveness oracle to end a hung call, and the run's completion reaches
the parent. Each run sends at most :data:`NOTICE_MAX_PER_RUN`, at least
:data:`NOTICE_MIN_GAP_SECS` apart, so a flapping stall wakes its parent a bounded number of
times.

Delivery is the gateway's: the manager holds the callback the gateway installed
(``SubagentManager._on_health_notice``, called as ``callback(info, text, reason=...)``)
and nothing here knows about tabs or channels. A notice is delivered only by starting the
parent's turn at once, never by waiting in a queue, and only while the fact still holds.

Once its turn has started it is an ordinary gateway prompt to the turn engine, retried and
recovered like a heartbeat prompt's when the provider fails, because opting out of that
ladder would drop a notice the engine could still deliver. The text is written for that: it
is a dated observation, says the run may have resumed or finished since, and tells the
parent to read ``spawn_status`` before it acts, so a retry that lands after the child moved
on states nothing false and costs one status read.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.subagent_manager.run import _stop_in_progress
from kiro_crew.taskq.model import WAITING_DEPENDENCY
from kiro_crew.taskq.waits import EVIDENCE_DEPENDENCY_ADAPTER

if TYPE_CHECKING:
    from kiro_crew.subagent import SubagentInfo, SubagentManager

logger = logging.getLogger(__name__)

#: The notice's first line. Automation, not the person's words: the notice rides the
#: queue under ``SUBAGENT_HEALTH_PROMPT_KIND``, which is how it is classified.
SUBAGENT_HEALTH_PREFIX = "[Subagent health notice]"

#: Notices one run may send in its life. Bounds what a flapping stall can cost its
#: parent in woken turns.
NOTICE_MAX_PER_RUN = 12

#: Least time between two notices of one run, on the monotonic clock.
NOTICE_MIN_GAP_SECS = 600.0

REASON_STALLED = "stalled"


def _parked_on_dependency(info: SubagentInfo) -> bool:
    """Whether the run gave up its lane slot for a wait a dependency adapter reported (a
    provider throttle, an infrastructure retry) and is held until its scheduled wake.

    Only that parked state counts: it ends at the wake, the scope's failure or the
    wait's own timeout. The report that precedes it, and a dependency record another
    source wrote (an in-place stop recovery), have no such bound, so a run held there
    is left to the stall check.
    """
    record = info._wait_record
    return bool(
        info._slot_released
        and record is not None
        and record.get("state") == WAITING_DEPENDENCY
        and record.get("evidence_source") == EVIDENCE_DEPENDENCY_ADAPTER
    )


def crew_owns_the_wait(info: SubagentInfo) -> bool:
    """Whether the run's silence is Kiro Crew's own wait: a person's tool approval, its
    prompt-start hooks, a usage limit it is parked on, Kiro's request limit gate holding
    its prompt, its own background jobs' ends, or a dependency adapter's park once the
    slot is given up. Such a run is not stalled."""
    return bool(
        info._awaiting_approval
        or info._prompt_hooks_running
        or info._usage_limit_wait
        or info._request_limit_waiting
        or info._jobs_wait
        or _parked_on_dependency(info)
    )


def _read_as_working(info: SubagentInfo) -> bool:
    """Whether the liveness reading the run's stall was flagged on said ``working``.

    The reaper flags a run stalled on a ``working`` reading once its silence passes the
    suppression ceiling, which keeps the card's badge honest about a misattributed
    child. The parent is not woken for it: the reading it would carry says the child is
    progressing (``info._stall_notice_owed`` holds that reading until the notice is
    delivered or the stall ends).
    """
    # Imported here: the facade imports this module, and the verdict words reach
    # application code through it, not from the ACP layer.
    from kiro_crew.subagent import VERDICT_WORKING

    owed = info._stall_notice_owed
    return owed is not None and owed[0] == VERDICT_WORKING


def notice_fact_holds(info: SubagentInfo, reason: str) -> bool:
    """Whether the child is still running and, for a stall notice, still stalled.

    A run that is done, has claimed its ending (its result is being written) or is being
    stopped is not running: the reaper's sweep skips the first two the same way. A stall
    notice also needs the flag still set, no wait of Kiro Crew's own in progress (the
    reaper's own test before it flags a stall), no tool call of the run's own still
    stored by ``toolCallId``, and a liveness reading other than ``working``. A native
    child's own call in the id-less slot does not count: its result never reaches the
    run loop. The manager, the gateway and the queue drain all ask this, so a notice
    that is sent is one that still holds when its turn starts.
    """
    if info.done or info._ending_claimed or _stop_in_progress(info):
        return False
    return reason != REASON_STALLED or (
        info.stalled is True
        and not crew_owns_the_wait(info)
        and not info._tool_tracker.any_active
        and not _read_as_working(info)
    )


def active_run_secs(info: SubagentInfo, mono_now: float) -> float:
    """Execution time for a health notice, excluding completed and current quota waits."""
    if info._exec_started_mono is None:
        return 0.0
    end = info._exec_pause_started_mono if info._exec_pause_started_mono is not None else mono_now
    return max(0.0, end - info._exec_started_mono - info._exec_paused_secs)


def format_duration(secs: float) -> str:
    """``secs`` as ``1h 05m``, ``12m 03s`` or ``45s``."""
    total = max(0, int(secs))
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def _clock(wall: float) -> str:
    """*wall* as ``HH:MM:SS UTC``."""
    return time.strftime("%H:%M:%S UTC", time.gmtime(wall))


def _credits_now(info: SubagentInfo) -> float:
    accounting = info._credit_accounting
    try:
        value = accounting.live_credits() if accounting is not None else info.credits
    except Exception:
        value = info.credits
    return float(value) if isinstance(value, (int, float)) else 0.0


def build_notice(
    info: SubagentInfo,
    *,
    idle_secs: float,
    elapsed_secs: float,
    verdict: str = "",
    verdict_at: float | None = None,
    now: float | None = None,
) -> str:
    """The stall notice text for *info*, dated *now* (the wall clock when not given).

    *verdict* is a word from the liveness oracle, and *verdict_at* is the wall time of
    that reading. The notice carries only the run ID, measured facts and fixed text.
    """
    seen_at = _clock(time.time() if now is None else now)
    lines = [
        SUBAGENT_HEALTH_PREFIX,
        f"Sub-agent `{info.id}` has had no output for {format_duration(idle_secs)} and may "
        "be stuck.",
        (
            f"Running {format_duration(elapsed_secs)}, idle {format_duration(idle_secs)}, "
            f"{info.tool_count} tool calls, {_credits_now(info):.1f} credits."
        ),
    ]
    if verdict:
        when = f" at {_clock(verdict_at)}" if verdict_at is not None else ""
        lines.append(f"Liveness check{when}: {verdict}")
    lines.append(
        "This is an automatic notice from Kiro Crew, not a message from the user. It "
        f"states what was seen at {seen_at}: nothing was stopped, and the sub-agent may "
        "have resumed or finished since."
    )
    lines.append(
        f"Read spawn_status for `{info.id}` before you act. If it is working or has "
        "finished, do nothing: its completion event still arrives. If it is stuck or off "
        "track, correct it with spawn_steer or end it with spawn_stop (the partial result "
        "is kept and spawn_continue can resume it)."
    )
    return "\n".join(lines)


async def notify_parent(
    manager: SubagentManager,
    info: SubagentInfo,
    reason: str,
    *,
    idle_secs: float,
    elapsed_secs: float,
    verdict: str = "",
    verdict_at: float | None = None,
) -> bool:
    """Send *info*'s parent a health notice; whether the gateway took it.

    Nothing is sent when no gateway installed a callback, the fact does not hold
    (:func:`notice_fact_holds`: the run has ended, or its stall is over, is Kiro Crew's own
    wait, has a tool call stored by id or was read as working), the run has used its
    :data:`NOTICE_MAX_PER_RUN`, or its last attempt was less than
    :data:`NOTICE_MIN_GAP_SECS` ago. Only a delivered notice counts toward the cap; an
    attempt the gateway declined (a parent that is busy or cannot be reached) is tried
    again after the gap, so a stall that begins inside a gap is still told.
    """
    callback = manager._on_health_notice
    if callback is None or not notice_fact_holds(info, reason):
        return False
    now = time.monotonic()
    if info._health_notices >= NOTICE_MAX_PER_RUN:
        return False
    if info._health_last_at and now - info._health_last_at < NOTICE_MIN_GAP_SECS:
        return False
    info._health_last_at = now
    try:
        text = build_notice(
            info,
            idle_secs=idle_secs,
            elapsed_secs=elapsed_secs,
            verdict=verdict,
            verdict_at=verdict_at,
        )
        delivered = bool(await callback(info, text, reason=reason))
    except Exception:
        logger.debug("health notice for %s was not delivered", info.id, exc_info=True)
        return False
    if delivered:
        info._health_notices += 1
        if reason == REASON_STALLED:
            info._stall_notice_owed = None
    return delivered
