"""The pause, drain and fence a restart takes before it may cut the process.

A user-clicked restart (``updates_apply._restart_gateway``, behind the dashboard
and desktop Restart buttons) is the only in-app path that cuts the process (the
bind refresh, ``dashboard/bind_refresh.py``, calls it too, only once the gateway
is idle; the overnight update, ``update_overnight``, calls it too, forced, without
waiting).
``admit_restart`` is the sequence it takes before it saves slots and calls
``close_all()``:

1. take the update pause (new turns are refused and spooled, not started);
2. drain callbacks and refusal writes, bounded (and, unless forced, the running
   turn tasks: a forced restart cuts those, so it never waits on them);
3. unless forced, read the quiescence census and REFUSE if work is in flight
   (a claimed cron run the census does not count, one waiting out its jitter
   included, and a chat's background job count as background work:
   :func:`with_cron_claims`),
   reopening admission so the gateway keeps serving;
4. fence the pause so the final drain cannot be raced.

The wait is bounded: the drain by ``_UPDATE_DRAIN_TIMEOUT_SECS`` and the pause
by the session manager's lock. The census is never waited on, because a refusal
is cheap and the caller can ask again; waiting would hold admission closed for
a restart that may never come.

"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import Any

from kiro_crew import quiescence, shutdown_event, work_holders

logger = logging.getLogger(__name__)

#: ``_update_pause_holder`` while a dashboard restart owns the pause.
HOLDER = "dashboard_restart"

REASON_SHUTTING_DOWN = "shutting_down"
REASON_BUSY = "work_in_flight"
REASON_PAUSE_HELD = "pause_held_elsewhere"
REASON_DRAIN = "callbacks_not_drained"
REASON_FENCE = "fence_lost"


@dataclass(frozen=True)
class RestartAdmission:
    """Whether the restart may proceed, and the census that decided it."""

    admitted: bool
    reason: str = ""
    census: quiescence.Quiescence | None = None

    def detail(self) -> str:
        """One sentence for the progress stream and the log."""
        if self.admitted:
            return ""
        if self.reason == REASON_BUSY and self.census is not None:
            c = self.census
            return (
                "Restart postponed so running work is not interrupted "
                f"(turns {c.turns}, background {c.background}, "
                f"queued messages {c.queued_messages}, "
                f"pending approvals {c.pending_approvals}). "
                "Try again when everything is idle."
            )
        return {
            REASON_SHUTTING_DOWN: "Restart skipped: the gateway is shutting down.",
            REASON_PAUSE_HELD: "Restart postponed: another update step holds turn admission.",
            REASON_DRAIN: "Restart postponed: incoming messages did not settle in time.",
            REASON_FENCE: "Restart postponed: the gateway began shutting down.",
        }.get(self.reason, "Restart postponed.")


def preflight_restart(orchestrator: Any) -> RestartAdmission:
    """The refusals that need no side effect, read before the request answers 200."""
    if shutdown_event.is_set():
        return RestartAdmission(False, REASON_SHUTTING_DOWN)
    if getattr(orchestrator, "_update_pause_holder", None) is not None:
        return RestartAdmission(False, REASON_PAUSE_HELD)
    return RestartAdmission(True)


async def admit_restart(orchestrator: Any, *, force: bool = False) -> RestartAdmission:
    """Pause, drain, judge and fence for a dashboard restart.

    ``force`` skips the work judgement only: the pause, the drain and the fence
    still run, so a forced restart cuts running turns but never races an
    inbound message.
    """
    if shutdown_event.is_set():
        return RestartAdmission(False, REASON_SHUTTING_DOWN)
    sessions = getattr(orchestrator, "sessions", None)
    # The explicit restart is itself a person's act, so only the structural half
    # of quiescence applies: the typing window is for the unattended paths.
    if sessions is None:
        census = _judge(orchestrator)
        if census.busy > 0 and not force:
            return RestartAdmission(False, REASON_BUSY, census)
        return RestartAdmission(True)

    if getattr(orchestrator, "_update_pause_holder", None) is not None:
        return RestartAdmission(False, REASON_PAUSE_HELD)
    try:
        paused = await sessions.pause_turn_admission_for_update()
    except Exception:
        logger.exception("Restart could not pause turn admission")
        paused = False
    if not paused:
        return RestartAdmission(False, REASON_PAUSE_HELD)
    # Read with no await since the pause returned: the pause is re-entrant,
    # so whoever took it while this waited for the lock still owns it.
    if getattr(orchestrator, "_update_pause_holder", None) is not None:
        return RestartAdmission(False, REASON_PAUSE_HELD)
    orchestrator._update_pause_holder = HOLDER

    async def refuse(reason: str, census: quiescence.Quiescence | None = None) -> RestartAdmission:
        await release_restart(orchestrator)
        return RestartAdmission(False, reason, census)

    # A confirmed restart cuts the running turns (close_all unwinds them), so
    # it waits only for inbound callbacks and refusal writes: that is the part
    # that keeps it from racing an inbound message.
    drained = await orchestrator._drain_update_callback_work(
        timeout=orchestrator._UPDATE_DRAIN_TIMEOUT_SECS, include_turns=not force
    )
    if not drained:
        return await refuse(REASON_DRAIN)
    judged = _judge(orchestrator)
    if judged.busy > 0 and not force:
        logger.info("Restart refused: %s", RestartAdmission(False, REASON_BUSY, judged).detail())
        return await refuse(REASON_BUSY, judged)
    if not sessions.fence_update_restart():
        return await refuse(REASON_FENCE)
    return RestartAdmission(True, "", judged)


async def release_restart(orchestrator: Any) -> None:
    """Reopen admission after a restart that did not replace the process."""
    finish = getattr(orchestrator, "_finish_auto_update_apply", None)
    if callable(finish):
        await finish()


def wire(state: Any, orchestrator: Any) -> None:
    """Hand the dashboard the orchestrator's admission and census (the seams on its state)."""
    state._restart_admission = lambda *, force=False: admit_restart(orchestrator, force=force)
    state._restart_preflight = lambda: preflight_restart(orchestrator)
    state._restart_release = lambda: release_restart(orchestrator)
    state._quiescence_probe = lambda *, quiet_window_secs: quiescence.assess(
        orchestrator, quiet_window_secs=quiet_window_secs
    )
    state._cron_claims = lambda: cron_claims(orchestrator)
    state._restart_cron_claims = lambda: gate_uncounted_work(orchestrator)
    state._hold_cron_claims = lambda held: hold_cron_claims(orchestrator, held)


def hold_cron_claims(orchestrator: Any, held: bool) -> None:
    """Hold back, or let through again, every new cron run claim (``CronService.hold_claims``)."""
    hold = getattr(getattr(orchestrator, "cron_svc", None), "hold_claims", None)
    if callable(hold):
        hold(held)


def cron_claims(orchestrator: Any) -> int:
    """Cron runs a stop would cut that the in-flight census leaves out.

    Every cron fire for its whole span (a reminder's send included), a message
    run's task, and every claimed run from its claim on: one still waiting out
    its jitter has not reached the callback, and a restart's cron stop cancels
    it. Nothing reruns any of them.
    """
    fires = {
        id(task): task
        for task in (
            *getattr(orchestrator, "_cron_fires_in_flight", ()),
            *getattr(orchestrator, "_cron_runs_holding", ()),
        )
    }
    count = sum(1 for task in list(fires.values()) if not task.done())
    claimed = getattr(orchestrator.cron_svc, "claimed_run_count", None)
    if callable(claimed):
        count += max(0, int(claimed()))
    return count


def gate_cron_claims(orchestrator: Any) -> tuple[quiescence.Holder, ...]:
    """Claimed cron runs the census does not count, one holder each, for a restart gate.

    Every claimed run counts once, from its claim to its end (its jitter wait
    and a reminder's delivery included): a restart's cron stop cancels it and
    nothing reruns it. A run the census already holds as a running script
    (``_running_script_ids``) is left out, so it is not counted twice. Each is
    named as the census names a script run (``work_holders.script_holder``). A
    count that cannot be read is one unreadable holder: a gate that cannot
    tell must not read idle.
    """
    svc = getattr(orchestrator, "cron_svc", None)
    claimed = getattr(svc, "claimed_job_ids", None)
    if not callable(claimed):
        return ()
    try:
        scripts = set(getattr(orchestrator, "_running_script_ids", ()))
        return tuple(
            work_holders.script_holder(svc, job_id) for job_id in sorted(set(claimed()) - scripts)
        )
    except Exception:
        logger.warning("Restart gate: the cron run count could not be read", exc_info=True)
        return (quiescence.Holder(work_holders.UNREADABLE, "cron"),)


def background_jobs(orchestrator: Any) -> tuple[quiescence.Holder, ...]:
    """The background jobs chats left running, one holder each, for a restart gate.

    A job ends with its engine, which a restart stops, and nothing starts it again. The
    census leaves it out: it counts turns, and the chat's turn ended. A job of a cron run
    or a sub-agent is left out here, as the run that waits for it is already counted.
    """
    from kiro_crew.agent_sdk.background_settle import run_key
    from kiro_crew.agent_sdk.background_tasks import STORE, awake_now

    now = awake_now()
    slots = work_holders.slot_names(getattr(orchestrator, "dashboard_state", None))
    return tuple(
        work_holders.Holder(
            work_holders.BACKGROUND_JOB,
            work_holders.session_name(key, slots),
            max(0.0, now - task.started_awake),
        )
        for session_id in sorted(STORE.live_session_ids())
        # A run's first job is in the record before the run's key is bound to its session.
        if not (key := run_key(session_id) or STORE.session_key_of(session_id)).startswith(
            ("cron:", "subagent:")
        )
        for task in STORE.tasks(session_id)
        if task.live
    )


def gate_uncounted_work(orchestrator: Any) -> tuple[quiescence.Holder, ...]:
    """What a restart cuts and the census leaves out: claimed cron runs and background jobs."""
    return (*gate_cron_claims(orchestrator), *background_jobs(orchestrator))


def with_cron_claims(
    census: quiescence.Quiescence, claims: tuple[quiescence.Holder, ...]
) -> quiescence.Quiescence:
    """*census* with *claims* (:func:`gate_uncounted_work`) counted and named as background work.

    The census leaves out a claimed cron run that is not a running script, and
    a restart's cron stop cancels it with nothing to rerun it; a chat's background
    job ends with its engine in the same way. So every gate that decides whether a
    restart may run now reads both as work.
    """
    if not claims:
        return census
    return dataclasses.replace(
        census,
        background=census.background + len(claims),
        holders=work_holders.summarize([*census.holders, *claims]),
    )


def _judge(orchestrator: Any) -> quiescence.Quiescence:
    """The census a non-forced restart is judged on, with the work it leaves out."""
    return with_cron_claims(
        quiescence.assess(orchestrator, quiet_window_secs=0.0), gate_uncounted_work(orchestrator)
    )
