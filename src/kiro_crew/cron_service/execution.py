"""How long a cron run may take, and what its end writes back.

The run's deadline terms: the per-wake execution budget (:func:`effective_wake_budget`)
and the allowances a command or script job spends inside it before its own code
runs. The service sums the same terms twice -- for the execution guard
(:meth:`CronService._execute_with_timeout`) and for the reaper's defence-in-depth
sweep (:meth:`CronService._reaper_loop`) -- so the two deadlines cannot drift and
pre-empt one another.

A run's terminal record: the fields its finalizer freezes before the claim is
released (:func:`close_run`) and the fields the locked merge copies from that
record onto the store's copy of the job (:func:`apply_run_record`).

The service's run lifecycle -- claim, jitter, marker, execute, finalize -- calls
these; nothing here holds state.
"""

from __future__ import annotations

import copy
import math
from typing import TYPE_CHECKING, Any

from kiro_crew.cron_service.model import USAGE_LIMIT_HELD_KIND
from kiro_crew.cron_service.schedule import schedule_identity
from kiro_crew.executors import _CRON_QUEUE_WAIT_SECS, cron_gate_budget

if TYPE_CHECKING:
    from kiro_crew.cron_service.model import CronJob, CronSchedule

# Margin the per-wake budget must leave above a command/script subprocess
# timeout: the wake deadline cancels only the executor FUTURE (threads are
# not interruptible), so a budget shorter than the subprocess bound leaves
# the subprocess running while the guards clear and later wakes duplicate it.
_SUBPROC_CLEANUP_ALLOWANCE_SECS = 5


def _pool_queue_allowance(job: CronJob | None) -> int:
    """Queue budget a command/script job may spend before its own code runs.

    Single-sourced deliberately. TWO deadlines bound one run -- the execution
    guard in :meth:`CronService._execute_with_timeout` and the reaper's
    defence-in-depth sweep -- and the cron pool's queue wait happens inside both.
    If only one of them accounts for that wait, the other pre-empts it, and the
    two failures are opposite and both silent: a reaper that does not account for
    it cancels a job that never executed (a skipped run), while an execution
    deadline that does not account for it kills a job still sitting in the pool
    queue and reports it as an overrun, and lets a claimed subprocess run on
    while the overlap guards clear. Deriving both from this one function is
    what keeps them from drifting.

    Only command and script jobs dispatch through the pool to EXECUTE, so only
    they need the allowance; a message job gets none and neither deadline is
    widened for it. That scoping holds only because the one piece of pool work
    every job kind shares -- the fire-time governance gate -- is dispatched to
    the GOVERNANCE pool rather than this one. Gating on the cron pool would put
    a message job's gate behind job-duration work while its deadline was already
    armed, spending an execution budget it has no allowance to cover; the fix
    for that belongs at the gate's dispatch, not in a wider deadline here, since
    widening would also delay the wedged-delivery backstop for runs that never
    queue at all. See the gate sites in slack/gateway_runtime/cron_fire.py and
    cron_exec.py.
    """
    if job is None:
        return 0
    return _CRON_QUEUE_WAIT_SECS if (job.command or job.script) else 0


def _gate_budget_allowance(job: CronJob | None) -> int:
    """Seconds the fire-time gate may consume inside a pool-dispatching job's deadline.

    A third term of the same shape as :func:`_pool_queue_allowance`.  The gate is
    awaited BEFORE the pool dispatch and inside the deadline armed for the whole
    run, so a gate that spends its full bound leaves the subprocess that much
    less -- and a thread cannot be interrupted, so when the deadline then fires
    with a worker already claimed, the overlap guards clear while the subprocess
    runs on and the next wake duplicates its side effects.  That is the hazard
    ``_SUBPROC_CLEANUP_ALLOWANCE_SECS`` exists for; the queue wait was a second
    term it did not account for, and the gate bound is a third.

    Scoped to command/script for the same reason the queue allowance is: only
    those dispatch through the pool to EXECUTE, so only they carry the
    claimed-worker hazard.  A message job's budget is left exactly as set -- its
    protection is that :func:`cron_gate_budget` lands strictly below the wake
    deadline and is the gate's TOTAL across both its phases, so the gate's own
    bound fires first and the run is retained.

    Rounded UP to an int: the value is added to a deadline that reaches the
    operator as ``Timed out after {deadline}s``, and a float would render there
    as ``2.0s``.  Up is the safe direction -- it can only add headroom.
    """
    if job is None or not (job.command or job.script):
        return 0
    return math.ceil(cron_gate_budget(effective_wake_budget(job)))


def _vet_allowance(job: CronJob | None) -> int:
    """Seconds the CLAIM-TIME vet may consume inside a pool-dispatching job's deadline.

    A FOURTH term of the same shape as the three above, and it exists for the
    same reason :func:`_gate_budget_allowance` does.  The fire-time gate runs
    ``vet_job_at_fire_time`` BEFORE the pool dispatch; the claim-time vet runs
    the SAME function again INSIDE the worker, ahead of the subprocess it
    authorises -- so it too is spent inside the deadline armed for the whole run,
    and a vet that spends its bound leaves the subprocess that much less.  A
    thread cannot be interrupted, so when the deadline then fires with the
    subprocess already started, the overlap guards clear while it runs on and the
    next wake duplicates its side effects.  That is the hazard
    :data:`_SUBPROC_CLEANUP_ALLOWANCE_SECS` exists for; the queue wait was a
    second term it did not account for, the gate bound a third, and this a
    fourth.

    Sized from :func:`_gate_budget_allowance` rather than from a second copy of
    its expression: it is the same work under the same bound, and two copies
    would drift.  The direction of drift matters -- an allowance SMALLER than the
    bound the vet is actually held to is exactly the unaccounted margin this
    closes.

    Scoped to command/script for the reason the other two are: only those
    dispatch through the pool to EXECUTE, so only they carry the claimed-worker
    hazard.  A message job never reaches ``_vet_at_claim_then`` at all.
    """
    return _gate_budget_allowance(job)


def effective_wake_budget(job: CronJob) -> int:
    """Seconds :meth:`CronService._execute_with_timeout` will allow this run.

    Extracted so the fire-time gate can cap its own bound against the same
    number rather than re-deriving the rule.  A second copy would drift, and the
    direction it drifts matters: a gate bound that exceeded the real wake budget
    would let the wake deadline fire first, which is the state where starvation
    is indistinguishable from an overrun and a one-shot gets consumed by a run
    that never dispatched.

    Returns an int: the value reaches the operator through
    ``last_error = f"Timed out after {deadline}s"``, and a float would render
    there as ``2.0s``.

    A non-numeric ``timeout_secs`` falls back to the default rather than raising:
    the fire-time gate derives its own bound from this and runs on every job
    kind, so the rule has to tolerate a store entry (or a test double) whose
    field is not a number.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    raw = getattr(job, "timeout_secs", None)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return seams._JOB_TIMEOUT_SECS
    return int(raw) if 1 <= raw <= 86400 else seams._JOB_TIMEOUT_SECS


def starts_before_due(schedule: CronSchedule, trigger: str, started_at: float) -> bool:
    """Whether a run is a person's Run of an ``at`` job whose time has not come.

    Such a run is an extra one: the job still owes its run at the set time, so it is
    neither removed nor parked (:func:`one_shot_consume_owed`, :func:`run_parks_one_shot`).
    """
    return (
        trigger == "manual"
        and schedule.kind == "at"
        and schedule.at_ts is not None
        and started_at < schedule.at_ts
    )


def runs_once(job: CronJob) -> bool:
    """Whether ``job`` is a one-shot: a run that succeeds is its last.

    It is then removed (``delete_after_run``) or, a plain ``at`` job, kept and disabled
    (:func:`run_parks_one_shot`), as an imported one is.
    """
    return job.delete_after_run or job.schedule.kind == "at"


def run_parks_one_shot(job: CronJob) -> bool:
    """Whether this run of ``job`` leaves it, a one-shot ``at`` job, disabled.

    A fired one-shot that keeps its row is parked so it cannot run again, and a
    fire-time denial is parked too: its due time has passed, so left enabled it
    would be due on every tick. A run whose payload never started
    (``run_never_started``: refused before dispatch, or starved in the queue) is
    not parked, whatever the job's shape: nothing ran, so the one-shot stays
    enabled and retries, as :meth:`CronService._merge_job_result` keeps a
    ``delete_after_run`` one-shot whose fire never started. The exception is a
    plain one-shot refused for a reason it should not retry on every tick
    (``refusal_cannot_clear``: one in its own configuration, which a retry meets
    again, or a Crew API schedule's refusal other than a busy one), so it is parked.
    A run before the job's time (``run_before_due``) never parks it, however it ended:
    the job is not due yet, so left enabled it waits for its time.
    """
    if job.schedule.kind != "at" or job.run_before_due:
        return False
    if job.fire_time_denied:
        return True
    if job.delete_after_run:
        return False
    return not job.run_never_started or job.refusal_cannot_clear


def one_shot_consume_owed(record: CronJob, listed: CronJob | None) -> bool:
    """Whether the run ``record`` closes deletes its ``delete_after_run`` one-shot.

    The one copy of the rule, for the finalizer's early queue and the merge's
    consume. No consume for a fire-time DENIED run (an at-job must resume when
    policy loosens), a run that never STARTED (the job stays enabled and
    retries) or a run before the job's time (``run_before_due``: it still runs
    then). A failed run is parked, not consumed: its auto-pause rides the held
    run record. Nor for a ``listed`` row another writer gave a new schedule since
    the fire: the consume was the fired schedule's, as its park is.
    """
    return (
        record.delete_after_run
        and not record.run_before_due
        and record.last_status != "error"
        and not (record.fire_time_denied or record.run_never_started)
        and (listed is None or listed.schedule == record.schedule)
    )


def one_shot_decision(run: CronJob) -> str:
    """What the merge of the delivered run ``run`` decides for its ``delete_after_run`` one-shot.

    ``retry`` (held before dispatch and still due, :func:`delivered_run_owed`), ``consume``
    (:func:`one_shot_consume_owed`), ``park`` (a fire-time denial, :func:`run_parks_one_shot`,
    or a failed run, :func:`auto_pause_failed_one_shot`) or ``keep`` (anything else, which
    stays as it is); ``""`` for any other job. Written on the run's row, so a next start
    that finds the merge lost decides as the merge would have.
    """
    if run.schedule.kind != "at" or not run.delete_after_run or not run.delivery_run:
        return ""
    if delivered_run_owed(run):
        return "retry"
    # None for the listed job: the merge compares the listed schedule, and the next start
    # applies this only while the stored job still names the run's occurrence
    # (delivery._occurrence_key), which an at-job's one time decides alone.
    if one_shot_consume_owed(run, None):
        return "consume"
    if run_parks_one_shot(run) or (run.last_status == "error" and not run.run_never_started):
        return "park"
    return "keep"


def auto_pause_failed_one_shot(job: CronJob, last_status: str | None) -> None:
    """Auto-pause ``job`` when this run is a failed ``delete_after_run`` one-shot.

    The one copy of the rule. A one-shot whose run failed (``last_status`` is
    ``error``: an error, a timeout, a cancel or a reap) is kept and auto-paused
    instead of consumed. The pause is execution-owned, so ``apply_run_record``
    persists it under the generation fence. A fire-time denial and a run whose
    payload never started are not failed runs and keep their own handling, and a run
    before the job's time (``run_before_due``) leaves it to run then. A job
    already auto-paused is left alone, so the transition is audited once.
    """
    if not job.delete_after_run or last_status != "error" or job.auto_paused:
        return
    if job.fire_time_denied or job.run_never_started or job.run_before_due:
        return
    job.enabled, job.auto_paused = False, True
    job._audit_pause_change("auto_paused")


def interruption_note(*, dispatched: bool) -> str:
    """The history row's error text for a run the cron service stopped.

    ``dispatched`` is whether ``_execute`` had started this run (reset its
    outcome fields). A run stopped before that -- in its jitter wait, or in
    the in-flight marker write -- ran nothing, and the row says so.
    """
    if dispatched:
        return "Interrupted: the cron service stopped before this run finished"
    return "Interrupted: the cron service stopped before this run started"


def close_run(
    job: CronJob,
    *,
    started_at: float,
    generation: int,
    being_cancelled: bool,
    prior_status: str | None = None,
    prior_error: str | None = None,
    prior_error_kind: str = "",
    dispatched: bool = True,
) -> tuple[CronJob, str, str | None]:
    """Write a finished run's own terminal fields on ``job``; return its frozen record.

    Returns ``(terminal, status, run_result)``: the shallow copy the locked merge
    applies, the history row's status, and the result this run produced (None
    when it produced none). The caller takes it while the run still holds its
    claim -- see :meth:`CronService._run_job_isolated`.

    ``being_cancelled`` is a run ``stop()`` cancelled: it set no cancel or reap
    flag, so it reaches this path. When it has no outcome of its own -- stopped
    before ``_execute`` (``dispatched`` false: the job still holds the previous
    run's fields) or before its callback set a status -- its row is
    ``cancelled``, and ``last_status`` / ``last_error`` / ``last_error_kind`` go
    back to ``prior_status`` / ``prior_error`` / ``prior_error_kind``, what the job
    held when the run began, so the registry is not handed a blank status or a
    stale error as this run's. A stopped run that had already recorded its
    outcome keeps it. The record of a ``delete_after_run`` job's run stopped
    before ``_execute`` carries ``run_never_started``: the run ran nothing, so
    ``one_shot_consume_owed`` keeps the job instead of consuming it on the
    previous run's ``last_status``. The mark is the record's, not the shared
    job's, whose own flag the next ``_execute`` resets.
    """
    # For 'every' jobs, use started_at to prevent cumulative drift.
    # `_execute` bound this run's retry count to the `last_run_ts` it
    # stamped; moving that stamp has to move the binding with it, or
    # the pair disagrees for every completed `every` run and the
    # Schedule page never shows a count. Only a bound pair moves: a
    # run that timed out never reached `_execute`'s stamp, so its
    # pair is (previous run, this run) and stays mismatched.
    if job.schedule.kind == "every":
        if job.last_retry_run_ts == job.last_run_ts:
            job.last_retry_run_ts = started_at
        job.last_run_ts = started_at
    # One clear per result-less run. Scattering it over exit sites is
    # what let the fire-time deny and script Skip paths keep a result.
    if (job.command or job.script) and not being_cancelled:
        job.clear_carried_result()
    if being_cancelled and (not dispatched or job.last_status is None):
        # Same rule as the retry telemetry (see apply_run_record): a run that
        # never ended on its own leaves the last completed run's values intact.
        # A run whose callback had already recorded its outcome (a failed
        # command cancelled while its failure alert goes out) keeps that one.
        # Not for a one-shot that had started: the merge decides its consume
        # or park from this run's last_status, and a restored "error" from an
        # earlier run would leave a started one-shot neither consumed nor
        # parked, so its payload would run again.
        if not (dispatched and job.schedule.kind == "at"):
            job.last_status = prior_status
            job.last_error = prior_error
            job.last_error_kind = prior_error_kind
        status = "cancelled"
    else:
        # A skipped run keeps the previous run's last_status; its row is the skip's.
        status = "success" if job.last_status == "ok" else "failure"
        if job.run_skipped:
            status = job.run_row or "skipped"
        if status == "failure" and job.usage_limit_held_run:
            # This run met a spent usage limit and held the job for its reset
            # (``usage_limit_cron_hold``): a wait, not a failure of the job.
            status = "held"
            job.last_error_kind = USAGE_LIMIT_HELD_KIND
    # Attribute last_result to this run only if the run actually
    # produced it (set_run_result sets the marker). Reading it
    # unconditionally would record the PREVIOUS run's result as this
    # run's summary/trace whenever the run ended without producing
    # one: a timed-out run's history row would carry the prior
    # success's summary verbatim, fabricated history on a
    # status=failure record.
    run_result = job.last_result if job.result_produced else None
    # The merge copies this run's fields to the disk copy field by
    # field; a shallow copy freezes them as this run left them.
    terminal = copy.copy(job)
    if being_cancelled and not dispatched and job.delete_after_run:
        # The run ran nothing, so its record says so and ``one_shot_consume_owed``
        # keeps the job. On the copy, not the shared job: the mark is this run's.
        terminal.run_never_started = True
    # The record's generation, which the merge compares against the
    # one the store holds and stamps on it. Set on the copy, not
    # the shared job -- only a merge moves the store's generation,
    # so a run that has merely STARTED behind this one does not
    # discard this record; a run whose record already landed does.
    terminal.run_generation = generation
    return terminal, status, run_result


def pause_changed_since_start(target: CronJob, auto_paused_at_start: bool | None) -> bool:
    """Whether the store's ``auto_paused`` moved while a run was in flight.

    ``target`` is the store's copy; ``auto_paused_at_start`` is what the run
    saw when it started (:attr:`CronJob.auto_paused_at_start`). A difference
    is another writer's (a ``cron resume`` that lifted the pause), or this
    run's own pause already on the shared in-memory job; either way the store
    already holds the pause state to keep. None (nothing stamped) is never a
    change.
    """
    return auto_paused_at_start is not None and target.auto_paused != auto_paused_at_start


def delivered_run_owed(run: CronJob) -> bool:
    """Whether a delivered one-shot's run is still owed: it never started and stays enabled.

    A hold before dispatch (the host's own sign-in) leaves such a one-shot due, and the
    timer retries it on every pass. Under delivery its occurrence is already decided,
    so its claim is kept and the run is queued again
    (``delivery.requeue_held_one_shot``) instead of being settled.
    """
    return bool(run.delivery_run) and (
        run.schedule.kind == "at" and run.run_never_started and run.enabled
    )


def apply_run_record(target: CronJob, run: CronJob) -> None:
    """Copy the fields a completed run persists from its record ``run`` onto ``target``.

    ``target`` is the store's copy of the job, freshly reloaded under the lock:
    a different object than the run's, so every field the run produces is
    copied explicitly. The caller has already checked the record's generation.
    """
    target.run_generation = run.run_generation
    target.last_run_ts = run.last_run_ts
    target.last_status = run.last_status
    target.last_error = run.last_error
    target.last_error_kind = run.last_error_kind
    # Only propagate enabled=False for one-shot at-jobs that fired.
    # Never overwrite enabled for recurring jobs — user_paused is the
    # sole authority for user-controlled pause/resume state.
    # Propagate the fired/parked disable for at-jobs — including a
    # fire-time-DENIED one (parked disabled instead of deleted so
    # it cannot refire every tick yet stays re-enableable). A park
    # lands only from a record that says the job is disabled: a run
    # stop() cut before that disable leaves the store's own enabled
    # and user_paused alone, a pause another writer saved included.
    if run_parks_one_shot(run) and not run.enabled:
        target.enabled = False
        target.user_paused = True
    # auto_paused is execution-owned (repeated-failure auto-pause and
    # its reset on success), so propagate it for every job — unlike
    # `enabled`, which must not be clobbered for recurring jobs. Also
    # reflect it into the disk copy's derived `enabled` so the next
    # reader sees the pause before a reload re-derives it. Not when the
    # store's pause changed while the run was in flight: that is a
    # resume (or another writer's pause), and the run, which started
    # from the old state, must not write it back. The failure count and
    # its dedup anchor go with it, or the resume's fresh attempts are lost
    # and the old streak's alert mutes the new one's.
    keep_pause = pause_changed_since_start(target, run.auto_paused_at_start)
    if not keep_pause:
        target.auto_paused = run.auto_paused
        if run.auto_paused and not target.user_paused:
            target.enabled = False
    target.last_result = run.last_result
    # Both stamp fields travel WITH last_result. The merge's _sync()
    # replaced the job list with the disk copies, so target is a
    # different object than `run` and every field a run produces
    # has to be copied explicitly. Omitting these would persist the new
    # result under the PREVIOUS run's stamp, so after a reload
    # /to-chat would render a header the executor never wrote and
    # append_if_absent would duplicate the row instead of collapsing it.
    target.last_result_ts = run.last_result_ts
    target.last_result_stamp = run.last_result_stamp
    # A destination changed while the run was in flight keeps its cleared anchors: the run
    # posted to the old one (``fields.apply_job_update`` clears them).
    same_destination = target.destination == run.destination
    if same_destination:
        target.last_posted_hash = run.last_posted_hash
        target.consecutive_dupes = run.consecutive_dupes
        target.last_posted_at = run.last_posted_at
    if not keep_pause:
        target.consecutive_failures = run.consecutive_failures
        if same_destination:
            target.last_failure_hash = run.last_failure_hash
            target.last_failure_at = run.last_failure_at
    # Same shape as the other runtime->disk copies on this call: a
    # field `_execute` sets on the in-memory `run` is invisible after
    # reload unless copied here explicitly. A cancelled run never
    # reached the stamp in `_execute`, so on it these still hold the
    # last completed run's values and the copy changes nothing.
    target.limit_hold_until = run.limit_hold_until
    target.usage_hold_until = run.usage_hold_until
    target.usage_hold_account = run.usage_hold_account
    # A Crew API schedule's last ``resp_`` id, which only its run path writes. Never
    # over a newer outcome: a record Cancel run or the reaper froze before its stopped
    # run wrote one (``record_crew_api_stop_async``) carries the run before it.
    if run.crew_api_run_at >= target.crew_api_run_at:
        target.crew_api_response = run.crew_api_response
        target.crew_api_run_at = run.crew_api_run_at
        target.crew_api_status = run.crew_api_status
    target.last_retry_count = run.last_retry_count
    target.last_retry_run_ts = run.last_retry_run_ts
    # The servers the run's agent called (``mcp_check.after_agent_run``).
    target.mcp_servers_used = dict(run.mcp_servers_used)
    # The delivery fields belong to the delivery decision, not to the run: the run's
    # copy is as old as its start, and a newer delivery decided since must stand, so
    # the occurrence only ever goes up and the claims stay the store's. A settled
    # delivered run's claim stays until its history row is filed
    # (``delivery.forget_delivered_claim``), so a hard exit between the two still
    # leaves a row at the next start.
    target.last_delivered_occurrence = max(
        target.last_delivered_occurrence, run.last_delivered_occurrence
    )
    if run.last_fired_occurrence > target.last_fired_occurrence:
        target.last_fired_occurrence = run.last_fired_occurrence
        target.last_fired_schedule = run.last_fired_schedule
    if run.delivery_run and not delivered_run_owed(run):
        # The run's claim says its merge landed, in the merge's own write: the next start
        # reads a claim without the mark as a run whose job stands as before it
        # (``delivery._merge_landed``), a filed row notwithstanding.
        # With how the run came out, so a row the run did not get to write is filed from
        # the run itself (``outcome``), or not at all for a quiet run.
        row = run.delivery_row or {}
        mark: dict[str, Any] = (
            {"merged": True, "quiet": True}
            if row.get("quiet") is True
            else {"merged": True, "outcome": dict(row)} if row else {"merged": True}
        )
        target.delivery_claims = [
            ({**c, **mark} if c.get("run") == run.delivery_run and "note" not in c else c)
            for c in target.delivery_claims
        ]
    if run.delivery_run and delivered_run_owed(run):
        # Held before dispatch: the mark is what tells the next start the run never went
        # ahead, so it queues the one-shot again rather than filing it as cut.
        target.delivery_claims = [
            # With the schedule it fired for, so a restart's retry of an edited one-shot
            # starts nothing (``delivery._queued_skip_reason``).
            (
                {**c, "held": True, "schedule": schedule_identity(run)}
                if c.get("run") == run.delivery_run and "note" not in c
                else c
            )
            for c in target.delivery_claims
        ]


def pause_at_current_limit(target: CronJob, run: CronJob) -> None:
    """Decide the auto-pause a failed recurring run causes against ``target``'s limit.

    The run counted its failure on its own copy of the job, against the limit
    that copy held. ``target`` is the store's copy, after ``apply_run_record``,
    and carries the limit as stored, so a limit saved while the run was in
    flight decides here, in both directions. A one-shot keeps its own pause, and
    a run that started auto-paused keeps the pause it started in. The decision
    is written onto the record ``run``, so each later apply of the record starts
    from it and audits only a decision that changed. An auth-expiry failure
    (``run.failure_auth_expiry``) never pauses, as in ``CronJob.record_failure``.

    The notice for a pause this decision lands fires at the save that
    persists it (``store_sync._save``'s rising edge), never here: an apply
    can be provisional, and the scheduler can run the job on the store's own
    object, so nothing at this layer is authoritative.
    """
    if not run.failure_recorded or run.auto_paused_at_start or run.schedule.kind == "at":
        return
    limit = target.auto_pause_limit()
    paused = (
        limit is not None and target.consecutive_failures >= limit and not run.failure_auth_expiry
    )
    if target.auto_paused != paused:
        target.auto_paused = paused
        target.enabled = not (paused or target.user_paused)
    if run.auto_paused != paused:
        run.auto_paused = paused
        target._audit_pause_change("auto_paused" if paused else "auto_pause_cleared")
