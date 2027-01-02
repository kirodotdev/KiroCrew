"""The runs in flight: their claims, the session keys they register, and a manual run.

A run's claim lives in :class:`~kiro_crew.cron_service.claims.RunClaims`; these are
the service's doors onto it, plus the exact live session keys a reap or cancel ends.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_active_session_keys``, ``_app_hook_runner``, ``_app_starter``, ``_changed_script_alert``,
``_finished_session_keys``, ``_interrupt_alert``, ``_push_refresh``, ``_routine_gate``, ``_run_ending_alert``,
``_script_offer_alert``, ``_timeout_alert``.

Instance fields read: ``_active_session_lock``, ``_history``, ``_runs``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Callable, Coroutine

from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.cron_service.claims import RUN_CLAIM, _manual_run_refused, _RunClaim

if TYPE_CHECKING:
    from kiro_crew.cron import CronService


# ── Active session tracking ──


def register_active_session_key(self: CronService, job_id: str, session_key: str) -> None:
    """Register one live exact key for ``job_id`` under the run that holds the job's claim.

    Several distinct keys may coexist: a finished stateless run can stay alive
    for pending subagents while a newer run starts, and a sequential job holds
    one key per agent inside one run. Each key is attributed to the run that
    registered it -- the ``_RunClaim`` stored for the job at that moment, the
    run the gateway's cron callback is executing under -- so a reap or cancel
    of that run ends every key it registered and no other run's
    (:meth:`_run_session_keys`). Pop-and-reinsert refreshes recency for
    reaper/cancel targeting and re-attributes a stable key to the run
    registering it now. Re-registering the same exact key is idempotent
    because all claimants share one SessionManager runtime.
    """
    # Loop-owned, read on the loop: both product registrants run inside the
    # cron callback, under the claim ``_run_job_isolated`` holds for the run.
    run = self._claims.get(job_id)
    with self._active_session_lock:
        keys = self._active_session_keys.setdefault(job_id, {})
        keys.pop(session_key, None)
        keys[session_key] = run
        self._finished_session_keys.discard((job_id, session_key))


def clear_active_session_key(self: CronService, job_id: str, session_key: str) -> None:
    """Retire the exact key whose SessionManager reset completed."""
    with self._active_session_lock:
        self._finished_session_keys.discard((job_id, session_key))
        keys = self._active_session_keys.get(job_id)
        if not keys:
            return
        keys.pop(session_key, None)
        if not keys:
            self._active_session_keys.pop(job_id, None)


def finish_session_key(self: CronService, job_id: str, session_key: str) -> None:
    """The run that registered ``session_key`` has ended its turn on it.

    Called by a cron engine as it releases the key's session. From here the key
    is owed only to the cleanup after its last sub-agent, so
    :meth:`retire_finished_session_key` retires it even while that run's claim is
    still live (a sequence on a later step, a run between its ``finally`` and its
    claim release). Registering the key again, by any run, takes the mark off.
    """
    with self._active_session_lock:
        if session_key in (self._active_session_keys.get(job_id) or {}):
            self._finished_session_keys.add((job_id, session_key))


def retire_finished_session_key(self: CronService, job_id: str, session_key: str) -> None:
    """Retire ``session_key`` unless the job's live run registered it and still needs it.

    For a cleanup that runs after a finished run, outside any run's claim: the last
    sub-agent's idle cleanup. A stable key (a persistent job's, or its sequence step's)
    is re-attributed to each run that registers it, so a newer run of the job may
    own it now, waiting for the permit or already holding it. That run's reap and
    cancel targeting needs the key, and its own finalizer retires it
    (:meth:`clear_active_session_key`). A key the live run has ended its turn on
    (:meth:`finish_session_key`) is owed only to this cleanup, so it is retired
    even under the live claim. A key the live claim did not register, or any key
    when the job has no live claim, is popped as that method pops it.
    """
    live = self._claims.get(job_id)
    with self._active_session_lock:
        keys = self._active_session_keys.get(job_id)
        if not keys or session_key not in keys:
            return
        if (
            live is not None
            and keys[session_key] is live
            and (job_id, session_key) not in self._finished_session_keys
        ):
            return
        keys.pop(session_key, None)
        self._finished_session_keys.discard((job_id, session_key))
        if not keys:
            self._active_session_keys.pop(job_id, None)


def _run_session_keys(self: CronService, job_id: str, run: _RunClaim) -> list[str]:
    """Every live exact key ``run`` registered, newest first: the keys a reap or cancel of that run ends.

    A key another run registered -- a finished run's session kept alive for
    its pending sub-agents -- is not this run's and is left to its own end.
    A key registered under no claim (no product path registers outside the
    run callback; legacy callers and tests) belongs to whichever run of the
    job is ended next, as the newest key did before keys were attributed.
    Empty when the run registered none: the caller then ends the job's
    stable key.
    """
    with self._active_session_lock:
        keys = self._active_session_keys.get(job_id) or {}
        return [key for key, owner in reversed(keys.items()) if owner is run or owner is None]


def job_session_keys(self: CronService, job_id: str) -> list[str]:
    """Every exact live key of ``job_id``'s running runs, newest first: whose jobs its tab
    lists. A finished run's key kept alive for a straggler (:meth:`finish_session_key`) is
    left out, so the tab of the run that runs now never stops an earlier run's job."""
    with self._active_session_lock:
        keys = self._active_session_keys.get(job_id) or {}
        return [k for k in reversed(list(keys)) if (job_id, k) not in self._finished_session_keys]


def active_session_keys(self: CronService) -> frozenset[str]:
    """Snapshot every exact live key across current and deferred cron runs."""
    with self._active_session_lock:
        return frozenset(
            session_key for keys in self._active_session_keys.values() for session_key in keys
        )


def get_history(self: CronService) -> CronHistoryStore:
    """Public accessor for the history store."""
    return self._history


def is_running(self: CronService, job_id: str) -> bool:
    """Return whether a job is currently executing."""
    return job_id in self._claims


def claimed_run_count(self: CronService) -> int:
    """How many runs are claimed now, from the claim to their end, a jitter wait included."""
    return len(self._claims)


def claimed_job_ids(self: CronService) -> frozenset[str]:
    """The jobs with a claimed run now, from the claim to its end, a jitter wait included."""
    return frozenset(self._claims)


def hold_claims(self: CronService, held: bool) -> None:
    """Hold back, or let through again, every new run claim. Loop-only.

    The restart gate holds them for as long as its committed hold stands
    (``restart_gate._arm_commit_hold``), so a stop that follows a committed
    ``cron_claims: 0`` cuts no run. While held the due-scan claims nothing and
    keeps its previous tick time, so a job that falls due stays due and a cron
    minute it passes is caught up once the hold ends (``_skipped_cron_minute``);
    a manual run is refused. The end of the hold re-arms the timer at once.
    """
    was, self._claims_held = self._claims_held, held
    if was and not held:
        self._arm_timer()


def claims_held(self: CronService) -> bool:
    """Whether new run claims are held back for a restart (:meth:`hold_claims`)."""
    return self._claims_held


def _claim_run(self: CronService, job_id: str, trigger: str, initiator: str = "") -> _RunClaim:
    """Claim ``job_id`` for a new run and return the claim (:meth:`RunClaims.claim`).

    The dispatchers' one door: :meth:`run_job` and the due-scan call it in
    the loop step that found the job idle.
    """
    claim = self._runs.claim(job_id, trigger, initiator)
    # A pause meant for a run that waits is one that comes after this: a run by hand works on a
    # job that was paused before.
    job = self.get_job(job_id)
    if job is not None:
        claim.was_on = trigger != "manual" or job.enabled
        claim.pauses = job.user_pause_generation
    return claim


def attach_run_task(self: CronService, job_id: str, task: asyncio.Task[Any]) -> None:
    """Track ``task`` as the run that :meth:`run_job` just claimed ``job_id`` for.

    :meth:`trigger_run` wraps the coroutine ``run_job`` returns in a task
    on the same line and hands it in here, still await-free, so ``cancel()``
    can reach a run parked in its store refresh and ``stop()`` can await it.
    See :meth:`RunClaims.attach_task`.
    """
    self._runs.attach_task(job_id, task)


def discard_finished_run(self: CronService, job_id: str) -> bool:
    """Drop the claim of a run whose task has already finished (:meth:`RunClaims.discard_finished`).

    Asked first by the three consumers that gate on "is a run in flight?" --
    :meth:`trigger_run` before its guard, the reaper sweep before its
    deadline math, and :meth:`cancel` before its guard. Returns True when a
    stale claim was dropped.
    """
    return self._runs.discard_finished(job_id)


def running_since(self: CronService, job_id: str) -> float | None:
    """Return the epoch start time of a running job, or None (:meth:`RunClaims.running_since`)."""
    return self._runs.running_since(job_id)


def run_waiting_until(self: CronService, job_id: str) -> float | None:
    """Return the epoch time a job's claimed run starts executing, or None.

    Set while the run waits out its jitter: the job is claimed, so
    :meth:`is_running` is true, and it has executed nothing. None for a job with
    no run, a run that is executing, and a run ``cancel()`` or the reaper has
    taken (as :meth:`running_since`).
    """
    claim = self._runs.claims.get(job_id)
    if claim is None or claim.taken:
        return None
    return claim.waiting_until


def run_trigger(self: CronService, job_id: str) -> str | None:
    """How a job's running run was started (``"manual"`` or ``"scheduled"``), or None."""
    claim = self._runs.claims.get(job_id)
    return claim.trigger if claim is not None else None


def run_teardown(self: CronService, job_id: str) -> str:
    """Which teardown has taken a job's running run: ``"cancelled"``, ``"reaped"`` or ``""``.

    ``""`` for a job with no run and for a run no teardown has taken. Read by
    the gateway's cron callback while the teardown's kill makes the turn
    raise. There the run's own claim answers (``RUN_CLAIM``): a turn in its
    own task, as fair admission runs it, can read its error after the
    teardown's ``finish_taken`` popped the stored one. Elsewhere the stored
    claim does.
    """
    own = RUN_CLAIM.get()
    claim = own[1] if own is not None and own[0] == job_id else self._runs.claims.get(job_id)
    if claim is None or not claim.taken:
        return ""
    if claim.cancelled:
        return "cancelled"
    return "reaped" if claim.reaped else ""


def set_refresh_callback(self: CronService, cb: Any) -> None:
    """Set the dashboard refresh callback."""
    self._push_refresh = cb


def set_app_starter(self: CronService, cb: Any) -> None:
    """Set ``cb(app)``, what a run of an app's job awaits first: None when there is nothing to.

    The awaitable answers True once *app* is up, or was turned off, however long that takes,
    and False when the gateway stops before that. The gateway starts an app when it is first
    needed, and a job is one who needs it.
    """
    self._app_starter = cb


def set_app_hook_runner(self: CronService, cb: Any) -> None:
    """Set ``cb(job, event)``, what a hook job's run awaits to call its app's hook.

    Only the gateway sets it: it is the one process that starts apps, so a hook job run
    by any other cron service fails, saying it runs in the gateway (``run_execution``).
    The runner records the run's failure itself, and returns normally on success.
    """
    self._app_hook_runner = cb


def set_routine_gate(self: CronService, gate: Any) -> None:
    """Set ``gate(job, claim)``, what a run of a routine that works in apps awaits before it
    begins: it returns once the person's screen is there for it, or its time is over
    (``dashboard.desktop_routine.wait_to_start``). The wait is no part of the run's time limit."""
    self._routine_gate = gate


def set_changed_script_alert(self: CronService, cb: Any) -> None:
    """Set the coroutine function ``cb(job, reason)`` that tells the owner a page
    refresh script changed, for a change found outside a run (``report_changed_script_async``)."""
    self._changed_script_alert = cb


def set_timeout_alert(self: CronService, cb: Any) -> None:
    """Set the coroutine function ``cb(job, detail)`` that tells the user a run timed out.

    The gateway sets its cron failure alert here. A run its deadline ended never
    returns to the callback that would have reported it, so without this the
    timeout reaches the history and the log and no one is told.
    """
    self._timeout_alert = cb


def set_run_ending_alert(self: CronService, cb: Any) -> None:
    """Set the SYNC callback ``cb(run, detail)`` that writes a deadline-ended run into its tab.

    The gateway sets its ending-row writer here. ``run`` is a copy of the job the
    run executed on, taken when the deadline ended it, so a later run of the job,
    which resets that object's runtime-only fields, cannot change what it reads.
    """
    self._run_ending_alert = cb


def set_interrupt_alert(self: CronService, cb: Any) -> None:
    """Set the coroutine function ``cb(job, detail)`` that tells the user a run was stopped.

    The gateway sets its interrupted-run notice here. ``stop()`` cancels every run
    with no cancel or reap flag, so a run that recorded no outcome of its own
    leaves a ``cancelled`` history row and nothing retries it;
    without this, that row is the only trace and no one is told.
    """
    self._interrupt_alert = cb


def set_script_offer_alert(self: CronService, cb: Any) -> None:
    """Set the coroutine that stores a script-job note, or refuses an app's job.

    ``cb(job, repeated, runs, same_answer)`` returns True when the note is stored
    or the runtime resolves the job to an app, and False when storage fails. The
    gateway sets it here. It is awaited after an agent run whose last runs repeat
    (``cron_service.script_offer``). While it is unset nothing is offered or
    recorded, so a gateway with no dashboard spends no job's one offer.
    """
    self._script_offer_alert = cb


#: ``trigger_run(refusal=)``: a run of the job holds its claim.
RUN_REFUSED_RUNNING = "running"
#: ``trigger_run(refusal=)``: a restart's committed hold, or a stop, refuses every new claim.
RUN_REFUSED_HELD = "held"


def trigger_run(
    self: CronService,
    job_id: str,
    *,
    expected_owner: str | None = None,
    on_done: Callable[[], None] | None = None,
    initiator: str = "",
    refusal: list[str] | None = None,
) -> bool:
    """Start a manual run of ``job_id`` now; False when one is in flight or claims are held.

    *refusal*, when given, gets the reason of a False: :data:`RUN_REFUSED_RUNNING` (a
    claim is held, ``is_running``, a run being torn down included) or
    :data:`RUN_REFUSED_HELD` (a restart holds every claim), so a caller that says why
    reads it from the decision itself.

    Claims are held while a restart's committed hold stands (:meth:`hold_claims`), and
    from the start of ``stop()`` until the service starts again.

    *initiator*, the fair-admission budget key the request that asked for the run is
    charged to, is kept on its claim, so fair admission charges the run to it.

    *on_done*, when given, is called once that run's task ends, however it ends
    (finished, refused before dispatch, cancelled).

    The check-and-claim the manual-run route and ``CronSDK.run_job_async`` share.
    Loop-only and await-free, so nothing interleaves between the guard and the
    claim :meth:`run_job` takes. A live run is refused, not queued: a second one
    would orphan the first one's task handle.
    """
    self.discard_finished_run(job_id)
    if self.is_running(job_id) or self._claims_held is True or self._stopped is True:
        if refusal is not None:
            refusal.append(RUN_REFUSED_RUNNING if self.is_running(job_id) else RUN_REFUSED_HELD)
        return False
    task = asyncio.create_task(
        self.run_job(job_id, expected_owner=expected_owner, initiator=initiator)
    )
    self.attach_run_task(job_id, task)
    if on_done is not None:
        task.add_done_callback(lambda _task: on_done())
    return True


def run_job(
    self: CronService, job_id: str, *, expected_owner: str | None = None, initiator: str = ""
) -> Coroutine[Any, Any, bool]:
    """Manually trigger a job via _run_job_isolated (records history).

    A plain ``def`` that returns the coroutine, on purpose: the claim on the
    job -- its ``_RunClaim`` with ``trigger="manual"`` -- is taken HERE,
    synchronously, while the call expression is evaluated. It therefore
    exists before the caller's ``asyncio.create_task`` has scheduled
    anything and before the coroutine's first ``await``. The manual-run
    route answers 409 "already running" off the claim and hands the task it
    creates to ``attach_run_task``, and ``cancel()`` reads the same claim: a
    claim taken only inside the coroutine -- after the offloaded store
    refresh, up to a full lock spin later -- leaves a window in which Cancel
    answers "not running" about a run that Run calls "already running", and
    the run then executes anyway. Loop-only and await-free, so the
    check-and-claim stays atomic against the due-scan and a concurrent
    manual trigger; ``_run_claimed_manual`` releases the claim if the store
    does not hold the job. Every caller awaits or schedules the returned
    coroutine at once (:meth:`trigger_run` wraps it in a task on the same
    line); one that dropped it would leave the job claimed.

    ``expected_owner``, when given, must equal the ``created_by`` of the job
    the refreshed store resolves, or the claim is released and nothing runs:
    the app SDK's own ownership check read the cache, not the store.
    """
    if job_id in self._claims or self._claims_held or self._stopped:
        return _manual_run_refused()
    claim = self._claim_run(job_id, "manual", initiator)
    return self._run_claimed_manual(job_id, claim, expected_owner)


async def _run_claimed_manual(
    self: CronService, job_id: str, claim: _RunClaim, expected_owner: str | None = None
) -> bool:
    """Body of :meth:`run_job`, entered with the claim already taken."""
    # Refresh the store off the loop, then resolve + spawn on the loop.
    #
    # The locked _sync() + snapshot runs in a worker thread (_synced_snapshot
    # via asyncio.to_thread) so a manual trigger never pays the whole-file
    # read_bytes() + blake2b hash of crons.json on the event loop.
    # _claims is loop-owned; the claim was taken on the loop before this
    # coroutine started, so a cancel() that lands while the refresh is in
    # flight finds the run and cancels THIS task.
    #
    # One residual, benign race remains against the batch-remove worker: it
    # may delete the job on its own thread in the instant between our
    # snapshot and our spawn, so a manual run can execute a just-removed job
    # ONCE (non-destructive — it is not persisted, and the next scan won't
    # see it). The batch-remove worker holds the SAME flock, so a lock-held
    # claim could not observe a delete mid-way regardless. Degrades to the
    # in-memory snapshot under lock contention.
    try:
        snapshot = await asyncio.to_thread(self._synced_snapshot, True)
    except BaseException:
        # No run will consume the claim: release it unless cancel() already
        # took it (the fence fails) or a newer claim has replaced it. A
        # cancel flag cancel() set goes with the claim.
        self._runs.release(job_id, claim)
        raise
    if not self._runs.holds(job_id, claim):
        # cancel() took the claim while the refresh was in flight and is
        # still tearing down: it takes the claim first and cancels the
        # tracked task only after its process-kill / session-reset awaits,
        # so this coroutine can resume inside that gap. Dispatching here
        # would start the very run cancel() is about to report cancelled.
        return False
    job = next((j for j in snapshot if j.id == job_id), None)
    if not job or (expected_owner is not None and job.created_by != expected_owner):
        self._runs.release(job_id, claim)
        return False
    task = asyncio.create_task(self._run_job_isolated(job, claim))
    claim.task = task
    try:
        await task
    except asyncio.CancelledError:
        if not task.cancelled():
            raise  # outer coroutine was cancelled, propagate
    finally:
        # Backstop for a run whose finally was cut short, idempotent with
        # it and fenced the same way: the wrapper resumes one loop
        # iteration after the run ends, and a claim that is not this
        # wrapper's by then belongs to a replacement run.
        if task.done():
            self._runs.release(job.id, claim)
    return True
