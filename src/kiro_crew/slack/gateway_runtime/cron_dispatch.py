"""What a cron run must clear before, and while, it dispatches.

The bounded fire-time governance gate and the ``run_never_started`` retention
marker it holds across a cancellation, the screen that keeps a job's ``env`` from
choosing its own governance, the first-run tab pre-create, the claim-time re-vet
inside the cron-pool worker with its handoff against an awaiter that gave up, the
post-token CONTINUE resume of an agent turn (one continue per model), and the rules
both agent arms ask when a turn fails: whether it is deferred, re-run on a fresh runtime or re-run
after a backoff. Also the record of the session a
backoff released for that re-run, and the reset that ends a run's hold on a key
whose session it claimed or released, which both arms call.

The cron callback that sequences them lives in ``cron_fire.py``, its command and
script arms in ``cron_exec.py`` and its agent turns in ``cron_turn.py`` (one agent) and
``cron_turn_sequence.py`` (an agent sequence).

Orchestrator fields read: ``_cron_injecting``, ``cron_svc``, ``sessions``, ``subagent_mgr``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.cron_reserved_env import CRON_RESERVED_ENV_KEYS
from kiro_crew.llm_helpers import annotate_model_fallback
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

if TYPE_CHECKING:
    from kiro_crew.llm_helpers_parts.turn_usage import TurnUsage
    from kiro_crew.slack.gateway import (
        _SUBPROC_CLEANUP_ALLOWANCE_SECS,
        FALLBACK_CANDIDATE_ATTEMPTS,
        TOOL_ACTIVITY_ATTR,
        TURN_FALLBACK_ATTR,
        AcpError,
        AcpProcessDied,
        Any,
        Callable,
        CronJob,
        CronQueueTimeout,
        DashboardState,
        FallbackState,
        GatewayOrchestrator,
        RefusalHopText,
        SessionClosingError,
        _subagent_work_pending,
        acp_error_after_tool_activity,
        acp_error_is_session_not_found,
        acp_error_is_transient,
        advance_fallback_after_activity,
        asyncio,
        cron_gate_budget,
        effective_wake_budget,
        ensure_cron_slot,
        logger,
        provider_last_turn_usage,
        run_in_cron_gate_pool,
        sel,
        stream_and_collect,
        threading,
        time,
        transient_retry_delay,
        vet_job_at_fire_time,
    )


# Whole-callback transient retries for the cron LLM path (session acquire /
# client creation / context assembly), mirroring the subagent path's budget.
# In-stream transient errors are retried separately by stream_and_collect.
_CRON_TRANSIENT_RETRIES = 2


# Continuation prompt for the one-shot post-token resume below. Reuses the
# subagent path's constant verbatim (gateway.py already imports from
# kiro_crew.subagent) instead of adding a third hand-maintained copy next to
# the dashboard's _POSTTOKEN_RECOVER_MSG — see the PARITY NOTE in
# _on_acp_posttoken_transient (dashboard/chat_turn/acp_recovery.py). The cron
# result is delivered once at the end of the turn, so the preserved partial is
# concatenated with the continuation instead of being re-shown to a live viewer.
_CRON_POSTTOKEN_CONTINUE_MSG = _TRANSIENT_CONTINUE_MSG


# Leads the error of a sequence step whose process exited after a tool ran. It
# names no cause because the process's own words follow it.
_CRON_STEP_NOT_REPLAYED_TEXT = (
    "The agent stopped after it had started working. Its step was not re-run, so its "
    "tools do not run twice."
)
# True of a lost session and of a process death alike, so the cause is never read
# back out of the error's text, which can quote a lost session for a process death.
_CRON_STEP_SESSION_IN_USE_TEXT = (
    "The agent's step was not re-run, because its session was still in use."
)


def _cron_turn_closing_defers(exc: BaseException, *, prompt_dispatched: bool) -> bool:
    """Whether a cron agent turn that raised *exc* is deferred rather than failed.

    The gateway stopped admitting turns before the turn's prompt went out, so
    nothing ran and the run is retained (``_defer_cron_before_dispatch``). Both
    agent arms ask this, so the two cannot drift.
    """
    return isinstance(exc, SessionClosingError) and not prompt_dispatched


def _cron_turn_reloads(exc: BaseException, *, prompt_dispatched: bool) -> bool:
    """Whether a cron agent turn that raised *exc* runs once more on a fresh runtime.

    Three cases. The process died before the prompt went out, matched by type
    because the pipe-broken raise sites word it "pipe broken", and held to before
    dispatch, where no tool can have run. An ACP error's text says the process
    exited or is not running, at any point of the turn. Or the live backend lost
    the session before a tool ran: the re-run sends the prompt again, so not after
    one. The caller allows one such re-run per turn.

    The text match leaves out what ``acp_error_is_pipe_death`` leaves out: a
    JSON-RPC error frame, which a live process sent (the claude adapter's ``-32603``
    "Claude Code process exited with code 1"), and an error its raise site ruled
    not transient. A fresh runtime repeats both, so the run fails once in the
    harness's own words.
    """
    message = str(exc).lower()
    return (
        (isinstance(exc, AcpProcessDied) and not prompt_dispatched)
        or (
            isinstance(exc, AcpError)
            and getattr(exc, "code", None) is None
            and getattr(exc, "transient", None) is not False
            and ("not running" in message or "process exited" in message)
        )
        or (acp_error_is_session_not_found(exc) and not acp_error_after_tool_activity(exc))
    )


def _cron_turn_backs_off(job: CronJob, exc: BaseException, *, prompt_dispatched: bool) -> bool:
    """Whether a cron agent turn that raised *exc* runs again after a backoff.

    A transient backend error before the prompt went out (a throttle or a 5xx
    during the session claim or the context build) is weather, not the job's
    fault, so it is retried within the run's budget instead of counting toward
    auto-pause. The budget is the run's: ``job._transient_attempts`` counts the
    retries every turn of the run took, and ``CronService._execute`` clears it.
    """
    return (
        acp_error_is_transient(exc)
        and not prompt_dispatched
        and getattr(job, "_transient_attempts", 0) < _CRON_TRANSIENT_RETRIES
    )


def _cron_note_released_session(
    job: CronJob, session_key: str, *, is_new: bool, resumed: bool
) -> None:
    """Record the session a transient backoff released, live, for the turn's re-run.

    The re-run's claim takes it back with its unsent first turn
    (``_cron_reclaimed_first_turn``). A run that ends before a re-run claims it
    takes the record back (``_cron_unclaimed_released_key``) and ends that session
    (``_cron_end_run_session``). Both agent arms keep it in this one record.
    """
    job._cron_released_session = (session_key, is_new, resumed)  # type: ignore[attr-defined]


def _cron_reclaimed_first_turn(
    job: CronJob, session_key: str, is_new: bool, resumed: bool
) -> tuple[bool, bool]:
    """The ``(is_new, resumed)`` a claim of *session_key* builds its prompt with.

    A backoff re-run's claim of the session its earlier attempt released reads it as
    started, but a first turn that never went out is still the run's to send, with
    the session-start context. The claim takes the record.
    """
    released = getattr(job, "_cron_released_session", None)
    if released is None or released[0] != session_key:
        return is_new, resumed
    job._cron_released_session = None  # type: ignore[attr-defined]
    if released[1] and not is_new:
        return True, released[2]
    return is_new, resumed


def _cron_unclaimed_released_key(job: CronJob, session_key: str) -> str | None:
    """*session_key* when its released session is one no re-run claimed, for the run to end.

    The deadline landed in the backoff, the re-run's claim failed, or the re-run
    stopped before it claimed. Taking the key clears the record.
    """
    released = getattr(job, "_cron_released_session", None)
    if released is None or released[0] != session_key:
        return None
    job._cron_released_session = None  # type: ignore[attr-defined]
    return str(released[0])


async def _cron_end_run_session(self: GatewayOrchestrator, job: CronJob, session_key: str) -> None:
    """Reset a cron run's session on *session_key* and retire the key, unless work is pending.

    Both agent arms end here a run's hold on a key whose session it claimed or
    released, the session a re-run never claimed included; a key no session holds
    is retired where its claim failed. The reset waits while the key's sub-agents
    are running, queued behind the concurrency or stagger gate, or mid-injection:
    ``_subagent_done`` resets after the last one, and the key stays registered so
    the reaper can still target it if that reset hangs.
    """
    assert self.sessions is not None
    has_pending = bool(
        self.subagent_mgr and await _subagent_work_pending(self.subagent_mgr, session_key)
    )
    if has_pending or self._cron_injecting.get(session_key, 0) > 0:
        logger.info("Cron '%s': deferring reset of %s, subagents pending", job.name, session_key)
        return
    # skip_if_busy: the job's dashboard tab runs on the same key, and a tab turn can
    # take the session in the gap the run's release opened. Declined, the reset
    # leaves that turn running instead of killing it. skip_if_injecting: a completion
    # hand-off that began after the read above is seen under the reset's own lock, so
    # the session and its key are left to that delivery's deferred reset.
    # Nothing loads a `cron:` key's session again, so a KAS record the reset ends goes too.
    from kiro_crew.kas_record_retirement import reset_cron_session

    reset = await reset_cron_session(
        self.sessions, session_key, skip_if_busy=True, skip_if_injecting=True
    )
    if not reset and self._cron_injecting.get(session_key, 0) > 0:
        logger.info("Cron '%s': deferring reset of %s, an injection began", job.name, session_key)
        return
    if not reset and self.sessions.is_busy(session_key):
        logger.info("Cron '%s': not resetting %s, another turn holds it", job.name, session_key)
    # The reset is done, or declined for a turn that is not this run's: the reaper
    # does not need this key.
    if self.cron_svc is not None:
        self.cron_svc.clear_active_session_key(job.id, session_key)


def _defer_cron_before_dispatch(job: CronJob, reason: str) -> None:
    """Retain an undispatched run without counting success or failure."""
    # Scoped as close_run's result-less clear: a message job keeps
    # ``last_result``, the "do NOT repeat" context the next run carries.
    if job.command or job.script:
        job.clear_carried_result()
    job.last_status = "error"
    job.last_error = reason
    job.run_never_started = True


async def _await_cron_fire_time_gate(
    job: CronJob, *, tool_name: str, tool_kind: str
) -> tuple[str | None, bool]:
    """Await the fire-time governance gate, bounded, returning ``(reason, starved)``.

    The gate runs on its OWN pool, and its total wait (queue plus execution) is
    bounded below the wake deadline ``_execute_with_timeout`` armed. The shared
    governance pool is paced by remote senders, so an inbound burst would queue
    ahead of the gate, and a message job has no ``_pool_queue_allowance`` to
    absorb that. If the wake deadline fired first, ``_merge_job_result`` would
    see a finished run and consume a ``delete_after_run`` job that never
    dispatched.

    So starvation surfaces as ``CronQueueTimeout`` first: ``starved`` is
    returned and ``run_never_started`` set, which the delete site honours. Not
    ``fire_time_denied``, which parks an at-job disabled as a policy denial.
    ``record_failure()`` is not called: pool capacity must not auto-pause a job
    that never ran a line.
    """
    budget = cron_gate_budget(effective_wake_budget(job))
    # Retain for the whole await, not only in the handler: an event-loop stall
    # can let ``_execute_with_timeout`` cancel this coroutine AT the await, and
    # no handler runs. ``CancelledError`` is a ``BaseException``, so it escapes
    # the ``except Exception`` below and the marker survives.
    job.run_never_started = True
    try:
        reason = await run_in_cron_gate_pool(vet_job_at_fire_time, job, timeout=budget)
    except CronQueueTimeout as exc:
        # Scoped as close_run's result-less clear (cron_service/execution.py).
        # A message job keeps ``last_result``: it is the "do NOT repeat" context
        # cron_prior_result_context carries, and clearing it would make the next
        # run repeat what was already sent. Command and script jobs discard
        # their prompt, so a carried value could only mislabel this run.
        if job.command or job.script:
            job.clear_carried_result()
        job.last_status = "error"
        # Distinct from the pool-starvation text so the two are not conflated:
        # this run never even reached its own dispatch decision.
        job.last_error = f"fire-time gate {exc}"
        # Already True from above; kept so this handler still reads correctly on
        # its own and a later reordering cannot silently drop the retention.
        job.run_never_started = True
        logger.warning("Cron '%s' (%s): not started: %s", job.name, job.id, job.last_error)
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=tool_name,
                tool_kind=tool_kind,
                outcome="error",
                error=job.last_error,
            )
        except Exception:
            logger.debug("SEL logging failed in cron fire-time gate starvation path", exc_info=True)
        return None, True
    except Exception:
        # The gate reached its own WORK and failed there -- a failed dispatch
        # DECISION, not a run that never started.  Clearing preserves the very
        # distinction :class:`CronGateWorkTimeout` draws.
        job.run_never_started = False
        raise
    # A verdict came back, so clear: a marker held past it would retain a
    # healthy one-shot. A deny clears too, since ``fire_time_denied`` owns its
    # retention.
    job.run_never_started = False
    return reason, False


#: Env-var names a cron job's own ``env`` map may never deliver to the spawned
#: session, stripped in :func:`cron_job_env_without_reserved`. Owned by
#: :mod:`kiro_crew.cron_reserved_env`, which says why each name is reserved and
#: which app manifest validation also reads.
_CRON_RESERVED_ENV_KEYS: frozenset[str] = CRON_RESERVED_ENV_KEYS


def cron_job_env_without_reserved(job_env: dict[str, str] | None) -> dict[str, str]:
    """Return *job_env* minus :data:`_CRON_RESERVED_ENV_KEYS` and the names
    ``agent.env`` refuses as code channels or harness homes.

    :func:`kiro_crew.config.sections_agent_env._agent_env_denied` (``PATH``,
    ``NODE_OPTIONS``, loader, ``GIT_*``, ``SystemRoot``...) would make the agent
    child run code its owner never named, and a harness home override
    (``CODEX_HOME``, ``PI_CODING_AGENT_DIR``...) would move the harness's sign-in
    and config directory. The overlay lands after ``agent.env`` was filtered, so
    both are checked here too, case-insensitively. ``agent.env``'s credential-name
    rule is not applied: it is about plaintext config, not about what runs.

    A module-level function rather than a comprehension inside the caller's
    closure so the seam has a name a test can drive: the property it carries is
    about an untrusted map reaching a spawned session, and a closure is reachable
    only by standing a whole gateway up.
    """
    # Local: this body runs on the gateway facade's globals, which do not hold it.
    from kiro_crew.config.sections_agent_env import (
        _agent_env_denied,
        _agent_env_home_override_names,
    )

    homes = _agent_env_home_override_names()
    return {
        k: v
        for k, v in (job_env or {}).items()
        if (upper := str(k).upper()) not in _CRON_RESERVED_ENV_KEYS
        and upper not in homes
        and not _agent_env_denied(upper)
    }


async def _pre_create_cron_slot(dashboard_state: "DashboardState", job: CronJob) -> None:
    """Pre-create the job's first-run dashboard tab, best-effort.

    The tab (via :func:`ensure_cron_slot`) is an amenity, not a precondition,
    and the bind does transcript I/O. ``_execute`` clears ``run_never_started``
    before this callback and never re-arms it, so an error escaping here would
    let the delete site consume a ``delete_after_run`` one-shot that never
    dispatched.

    As in :func:`_await_cron_fire_time_gate`, the marker is armed for exactly
    the await, so a cancel at the await retains the one-shot. An ordinary
    failure is logged and the run proceeds without the tab; delivery's bind
    still creates it later. The marker must be cleared before dispatch, or a
    healthy one-shot is retained. ``record_failure()`` is not called: a tab that
    could not be minted is not a defect of the job.
    """
    job.run_never_started = True
    try:
        await ensure_cron_slot(dashboard_state, job)
    except Exception:
        logger.warning(
            "Cron '%s': first-run tab pre-create failed; running without it",
            job.name,
            exc_info=True,
        )
    job.run_never_started = False


class CronClaimTimeDenied(Exception):
    """Governance refused the job when the worker CLAIMED its execution.

    Distinct from the fire-time deny, which happens before the execution is
    submitted at all.  Deliberately a plain ``Exception``: it must not be caught
    by the :class:`CronQueueTimeout` clause (whose retention semantics are for
    runs that never got a worker) nor by ``asyncio.TimeoutError``, and it must
    be handled BEFORE the generic ``except Exception`` arm, which calls
    ``record_failure()`` and would feed a policy decision into the auto-pause
    counter.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CronClaimAbandoned(Exception):
    """The awaiter gave up before the worker reached the payload, so it must not run.

    Deliberately NOT a :class:`CronClaimTimeDenied` subclass -- an abandoned call
    is a deadline, not a policy decision, and recording it as a denial would
    misreport it.  Deliberately NOT a :class:`CronQueueTimeout` or
    ``asyncio.TimeoutError`` subclass either: by the time this is raised the
    awaiter has already left, so nothing catches it and it exists to say in the
    logs which of the two timeout shapes happened.
    """


class _ClaimHandoff:
    """Serialises a worker starting its payload against its awaiter giving up.

    A claimed thread cannot be interrupted, and the claim-time vet runs before
    the payload, so the deadline can land mid-vet. The payload would then start
    after the caller's ``finally`` released the overlap guard and run beside the
    next fire, duplicating its side effects.

    The lock makes the outcome deterministic: exactly one of :meth:`claim` and
    :meth:`abandon` sees an unset flag, so a payload either starts (and is
    reported as still running) or never starts.
    """

    def __init__(self) -> None:
        from kiro_crew.cron_service.claims import RUN_CLAIM

        self._lock = threading.Lock()
        self._abandoned = False
        self._started = False
        # Read here, on the run's own task: a pool worker does not see the context.
        self._run = (RUN_CLAIM.get() or ("", None))[1]

    def withdraw(self) -> bool:
        """Whether the run's job was paused or removed while the run waited for its worker."""
        if self._run is None or self._run.withdraw is None:
            return False
        self._run.withdrawn = self._run.withdraw()
        return bool(self._run.withdrawn)

    async def withdraw_starved(self, job: CronJob) -> bool:
        """:meth:`withdraw` for a run that no worker took.

        It gets the time that the run's deadline holds for a worker's check, which is unspent
        here. Without an answer by then (the store is locked) the run counts as starved: an
        alert too many is better than a lost one. The answer is put on the claim here, not in
        the thread, so one that comes after the wait ended counts for nothing.
        """
        if self._run is None or self._run.withdraw is None:
            return False
        look = asyncio.to_thread(self._run.withdraw)
        try:
            self._run.withdrawn = await asyncio.wait_for(look, claim_vet_bound(job))
        except asyncio.TimeoutError:
            return False
        return bool(self._run.withdrawn)

    def abandon(self) -> bool:
        """Record that the awaiter gave up; True if the payload had already started.

        Idempotent, because the ``finally`` that releases the overlap guard runs
        on every exit path including the ones that already called this.
        """
        with self._lock:
            self._abandoned = True
            return self._started

    def claim(self) -> bool:
        """Ask permission to start the payload.  False means refuse."""
        with self._lock:
            if self._abandoned:
                return False
            self._started = True
            return True


class CronVetOverran(Exception):
    """The claim-time vet spent more than the allowance the deadline carries for it.

    The remaining budget then cannot cover the subprocess bound plus
    :data:`~kiro_crew.cron._SUBPROC_CLEANUP_ALLOWANCE_SECS`, so the deadline
    would fire mid-subprocess, the overlap guard would clear, and the next fire
    would duplicate its side effects. Refusing trades that for a reported
    missed run.

    Not a :class:`CronClaimTimeDenied` subclass (an overrun is not a policy
    decision and must not park an at-job), nor a :class:`CronQueueTimeout`
    subclass (the vet did get a worker slot).
    """

    def __init__(self, elapsed: float, bound: float) -> None:
        super().__init__(f"claim-time vet took {elapsed:.2f}s of a {bound:.2f}s allowance")
        self.elapsed = elapsed
        self.bound = bound


def claim_vet_bound(job: CronJob) -> float:
    """Seconds the claim-time vet may spend before its payload must be refused.

    The same bound the FIRE-time gate is held to for the same
    ``vet_job_at_fire_time`` work, so the two do not drift, and the number
    ``kiro_crew.cron._vet_allowance`` adds to the run deadline.  Read from
    :func:`cron_gate_budget` rather than kept as a literal, which is what makes
    the widened backstop below a guarantee instead of a hope.
    """
    return cron_gate_budget(effective_wake_budget(job))


def _claim_backstop(job: CronJob, subprocess_bound: int) -> float:
    """The inner ``run_in_cron_pool`` bound: subprocess + teardown + vet.

    One budget covers all three serially, so each needs a term.  The teardown
    margin is read from
    :data:`~kiro_crew.cron._SUBPROC_CLEANUP_ALLOWANCE_SECS` rather than repeated
    here as a literal, which keeps it single-sourced, and the
    :func:`claim_vet_bound` term stops the vet spending the teardown's share of
    it.
    """
    return subprocess_bound + _SUBPROC_CLEANUP_ALLOWANCE_SECS + claim_vet_bound(job)


def _run_cancelled_reader() -> Callable[[], bool] | None:
    """A reader of the flags ``cancel()`` and ``stop()`` set on this task's run.

    The cron callbacks hand it to the runner (``run_cancelled``), which asks it
    right before the spawn. ``cancel()`` flags the claim before its kill call, so
    a cancel that landed while the job was in neither spawn registry (the checks
    ahead of the slot, before the worker took its hand-off claim, between the two
    attempts of the config-save rerun) is still honoured. ``stop()`` flags it
    (``_RunClaim.stopped``) before it ends the children that run, so none starts
    behind it. None outside a run's
    callback, where ``RUN_CLAIM`` is unset.
    """
    from kiro_crew.cron_service.claims import RUN_CLAIM

    own = RUN_CLAIM.get()
    if own is None or own[1] is None:
        return None
    claim = own[1]
    return lambda: claim.cancelled or claim.stopped


def _vet_at_claim_then(
    handoff: _ClaimHandoff, job: CronJob, fn: Callable[..., Any], *args: Any
) -> Any:
    """Re-vet inside the worker, immediately before the execution it authorises.

    The fire-time gate authorises a run and then the execution is submitted to
    the cron pool, whose queue wait is deliberately NOT charged to the job's
    deadline (that uncharging is this change's sibling and the point of the
    surrounding work).  So the authorisation and the use it authorises are
    separated by a wait bounded only by ``_CRON_QUEUE_WAIT_SECS`` -- and both
    inputs to the decision can change inside it:

    * a script's BODY, because ``run_script_sandboxed``'s launcher re-reads the
      file in the sandboxed child (``open`` + ``compile`` + ``exec``), so the
      bytes that run are whatever is on disk when the worker gets there, not
      the bytes the gate scanned;
    * the governance POLICY, which applies to ``command`` jobs too even though
      a command's text is already captured in ``job.command``.

    Running the vet here closes that window to nil: the queue wait now happens
    BEFORE the decision, and the decision holds at the moment of use.

    This is deliberately an ADDITIONAL vet, not a moved one.  Keeping the
    fire-time gate means a denial is still refused early and cheaply, without
    occupying a cron worker for the queue's duration, and it leaves the gate's
    starvation/retention plumbing (``gate_starved`` ->
    ``run_never_started``) untouched.  The cost is one extra governance
    evaluation per EXECUTED run, plus for a command one extra composition scan of
    its body (length-capped by ``mcp_cron._CRON_MAX_COMMAND_SCAN``) and for a
    script one extra capped body read.
    That work runs inside a worker this job already holds, so unlike gating on
    this pool it puts no policy check behind other jobs' queue -- the property
    the governance-pool split at the call sites protects.  It does count against
    the ``+5s`` backstop the call sites arm, which is why the vet must stay
    short and bounded.

    Consequence for the audit trail, by design: an EXECUTED command/script run
    leaves TWO ``governance_decision`` events per gate (gate time and claim
    time), not one.  They are genuinely distinct decisions -- the second
    is the one that authorised the bytes that ran -- and
    ``vet_job_at_fire_time`` already audits every decision "in its own right so
    the SEL trail shows every permission decision that authorized this
    execution".  A reader counting events per run should expect the pair.

    Because the vet runs BEFORE the payload inside the same budget, the
    caller's deadline can land while the vet is still going -- with the payload
    not yet started.  ``handoff`` is what stops that call dispatching anyway
    once the caller has given up and released its overlap guard; see
    :class:`_ClaimHandoff`.  The check sits immediately before the dispatch and
    nowhere earlier on purpose: the vet itself takes time, so a check made
    before it would be stale by the time it mattered.

    The vet is also BOUNDED here rather than merely asked to "stay short".  The
    caller's backstop carries an allowance for it (:func:`_claim_backstop`), and
    an allowance is only a guarantee if the thing it covers cannot exceed it --
    so a vet that overruns refuses its payload instead of starting one whose
    remaining margin cannot cover the subprocess and its teardown.  Measured
    on ``monotonic`` so a clock adjustment cannot make an overrun look fine.
    """
    started_at = time.monotonic()
    # Before the vet: it can wait for the store lock, and the vet has to hold at the launch.
    # That wait counts into the vet's bound on purpose. The pool, scheduler and reaper
    # deadlines carry this one allowance for all a worker does before the payload, so a
    # payload started past it could outlive them and run beside the next fire. A job with a
    # short time limit can so miss a run while the store is busy: the run is reported as
    # never started, it is no strike against the job, and a one-shot stays due.
    if handoff.withdraw():
        # As for a user's cancel: no failure, no alert, and the scheduler files the run.
        return {"status": "cancelled"}
    reason = vet_job_at_fire_time(job)
    if reason:
        raise CronClaimTimeDenied(reason)
    elapsed = time.monotonic() - started_at
    bound = claim_vet_bound(job)
    if elapsed > bound:
        raise CronVetOverran(elapsed, bound)
    if not handoff.claim():
        raise CronClaimAbandoned(
            f"cron '{job.name}': awaiter gave up during the claim-time vet; "
            "payload refused rather than run beside the next fire"
        )
    return fn(*args)


# One spelling of the fallback-served warning for every unattended surface: the
# body lives next to TURN_FALLBACK_ATTR in llm_helpers; this module-level name
# serves the cron/heartbeat call sites and their tests.
_annotate_model_fallback = annotate_model_fallback


def _posttoken_fallback_state(client: Any, chain: tuple[str, ...]) -> FallbackState:
    """The post-token arm's chain walk, started past the candidate the session is on.

    ``stream_and_collect``'s pre-token walk and an earlier turn of this session
    both leave the provider's sticky marker ``(primary, active)``. When ``active``
    is one of *chain*'s entries, the walk starts after it, with that candidate's
    budget spent: the turn already left every candidate before it, so a continue
    there would only repeat a prompt this turn or session found throttled. The
    sub-agent ladder gets the same by sharing one state across its arms. A marker
    that names no chain entry (an unqualified spelling, ``"auto"`` served as a
    real model) leaves the walk at the chain's start, where the shared helper's
    active-model skip still protects the current candidate.
    """
    state = FallbackState(chain)
    marker = getattr(client, TURN_FALLBACK_ATTR, None)
    active = ""
    if isinstance(marker, (tuple, list)) and len(marker) == 2 and isinstance(marker[1], str):
        active = marker[1].strip().lower()
    if not active:
        return state
    for i, cand in enumerate(chain):
        if isinstance(cand, str) and cand.strip().lower() == active:
            state.pos = i + 1
            state.active = cand.strip()
            state.attempts = FALLBACK_CANDIDATE_ATTEMPTS
            break
    return state


async def _cron_stream_with_posttoken_resume(
    client: Any,
    message: str,
    *,
    job_name: str,
    directive_refusals: list[str],
    directives_completed: set[str] | None = None,
    mcp_servers_called: set[str] | None = None,
    on_resume: Callable[[], None] | None = None,
    live_tab: tuple[Any, str] | None = None,
    **stream_kwargs: Any,
) -> tuple[str, TurnUsage | None]:
    """Run a cron agent turn, resuming once per model after a post-token transient error.

    stream_and_collect's in-stream retry stops once text has streamed or a tool
    call has fired, and _cron_callback's whole-callback retry stops once the
    prompt is dispatched, so a transient error after that point would fail the
    cycle while the live session still holds the turn's context.

    Like chat_runner's ``_posttoken_retry_used`` branch, the streamed partial is
    kept and the SAME session is re-prompted with a continuation instruction
    (never the original message, so completed work is not re-run); the result
    is partial + continuation. One continue per model: a transient during the
    continuation propagates, unless it is a capacity or throttle error and
    ``agent.fallback_model`` names a candidate. Then, as the dashboard
    (``_on_acp_posttoken_fallback``) and the sub-agent ladder do, the live
    session moves to that candidate through
    ``llm_helpers.advance_fallback_after_activity`` and the candidate gets its
    own continue; a spent chain raises the last continue's error with the
    chain's story attached, and a plain 5xx or a dropped connection raises.
    Kiro's per-user rate limit never moves the session. While the request limit
    gate paces it (``request_limit_gate.paces``), Kiro can refuse any model call of
    a long run, so each refusal after output continues the run again, and up to
    ``TRANSIENT_RETRIES`` in a row may end a continue before its first output; with
    the gate off it raises. The chain is the caller's
    ``fallback_models`` (the same one ``stream_and_collect`` walks before any
    text), and a candidate the turn already left, whether in that pre-token
    walk or on an earlier turn of this session (the provider's sticky marker
    names it), is never revisited. Only ``acp_error_is_transient`` errors
    qualify, and only after text streamed or a tool call fired (the dashboard's
    ``_turn_emitted`` counts a tool call as output too).

    Returns ``(text, carried_usage)``. ``carried_usage`` is ``None``
    without a resume; otherwise it is the sum of every interrupted prompt's
    usage, each snapshotted before ``AcpPromptStats.carry_over()`` zeroes the
    counter, so the usage row and the interaction event both count every
    prompt of the turn, backend request ids included.

    Accepted tradeoffs:

    - A side-effecting tool IN FLIGHT when the transient hit may be re-issued
      by the continuation (CONTINUE forbids re-running *completed* tools only).
      On an ``approval_mode == "auto"`` job that re-issue meets no gate and no
      human. Accepted because the window is rare.
    - The resume adds one prompt plus one backoff sleep per model the turn runs
      on (the primary, then each fallback candidate the chain reaches), and per
      refusal the request limit gate paces, inside the same per-wake deadline
      (``_wait_awake``); ``CancelledError`` is not caught.

    ``parts`` spans stream_and_collect's internal attempts. That retry fires
    only before any text streams, and we ASSUME (not enforced) a prompt-busy
    error is raised only at submission, so no chunks from an abandoned attempt
    end up in the text.

    A cron turn is never a person's, and no session applier reads its stream,
    so a directive only a person's turn may issue (``set_project``, ...) would
    end with only the tool's own "requested" text. Each one this turn completes
    is refused instead, audited as the chat path's refusal is, and its refusal
    is appended to ``directive_refusals`` for the caller to lead the run's
    result with (``person_only_directive_refuser``, shared with workflow agent
    steps). Each directive tool the turn completes, by the same call identity,
    is added to *directives_completed* when the caller passes one, so it can
    tell a run that ended on ``nothing_to_do`` (``_cron_quiet_end``). The MCP
    server each tool call of the turn names is added to *mcp_servers_called*
    when the caller passes one, for the job's MCP check
    (``cron_service.mcp_check``).

    *live_tab*, the dashboard state and the slot key of the job's tab whose live
    stream record the caller opened (``crew_api_chat_stream.open_run``), gets the
    text the run delivers as it streams: through a ``StreamRedactor`` as the
    dashboard's wire is, cut at each tool call and at each continue, and dropped
    where a refusal hop cuts it, so the record holds what the delivered text holds.

    *late*, the turn's open approval cards, is closed when this returns or raises.
    """
    from copy import copy

    from kiro_crew.agent_sdk import request_limit as request_limit_gate
    from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_TOOL_CALL
    from kiro_crew.cron_turn_agents import cron_turn_agent
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream
    from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES, _discard_failed_prompt

    # Local: this function runs on the gateway facade's globals, which do not
    # bind _sum_usage, so a module-level import here would not resolve there.
    from kiro_crew.llm_helpers_parts.turn_usage import _sum_usage
    from kiro_crew.security import StreamRedactor
    from kiro_crew.session_directive import strip_quoted_markers

    _refuse_person_only = person_only_directive_refuser(
        stream_kwargs.get("session_key", ""), directive_refusals, completed=directives_completed
    )

    parts: list[str] = []
    # What the streamed chunks deliver once a refusal hop's cut is applied, the
    # same fold stream_and_collect gives its own text: ``on_chunk`` passes the
    # refused model's text on before the hop that cuts it.
    refusal = RefusalHopText()
    delivered = ""

    live_state, live_key = live_tab or (None, "")
    wsred = StreamRedactor()
    # wsred as the record's last cut left it, which a refusal hop withdrawing the
    # text after that cut restores.
    mark = copy(wsred)

    def _live(text: str) -> None:
        if live_key and text:
            _live_stream.note_text(live_state, live_key, text)

    def _live_cut() -> None:
        # A tool call or a continue ends the record's item, not the text: a run wsred
        # still holds may start a value the text after the cut ends, so it opens the
        # item after the cut, redacted with that text.
        nonlocal mark
        if live_key:
            _live(wsred.release_at_boundary())
            mark = copy(wsred)
            _live_stream.cut(live_state, live_key)

    def _on_chunk(chunk: str) -> None:
        nonlocal delivered
        parts.append(chunk)
        delivered += chunk
        if live_key:
            _live(wsred.feed(chunk) + wsred.release_sentence_end())

    async def _on_event(event: Any) -> None:
        nonlocal delivered, wsred
        before = delivered
        delivered = refusal.fold(event, delivered)
        server = getattr(event, "mcp_server_name", "")
        if mcp_servers_called is not None and isinstance(server, str) and server:
            mcp_servers_called.add(server)
        await _refuse_person_only(event)
        if live_key:
            if event.kind == EVENT_TOOL_CALL:
                _live_cut()
            elif len(delivered) < len(before):
                # The hop withdraws the text since the last cut, so the redactor goes
                # back to the cut: the text before it, and a run it still held there,
                # redact the fallback's text as the delivered text does.
                wsred = copy(mark)
                _live_stream.drop(live_state, live_key)
            elif len(delivered) > len(before):
                # The refused text put back at the turn's end.
                _live(wsred.feed(delivered[len(before) :]))

    preserved = ""
    unanswered = ""
    carried_usage: TurnUsage | None = None
    # What carried_usage held before its last snapshot, while that snapshot's
    # prompt stats are still the provider's (no continuation sent yet): a
    # caller's own usage read counts the snapshot already, so an error raised
    # in that window carries only what came before it.
    carried_before_pending: TurnUsage | None = None
    _resume_used = False  # one-shot, same style as slot._posttoken_retry_used
    _refused_in_a_row = 0  # continues Kiro's per-user limit ended before any output
    # Throttle-exhaustion fallback chain (agent.fallback_model) for the
    # post-token arm, from the same kwarg stream_and_collect walks before any
    # text, so one caller argument governs both arms. Per claim, like the
    # sub-agent run's state. Seeded lazily, at the first post-token swap, so it
    # sees the marker the pre-token walk may have published during this call.
    _fb_chain = tuple(stream_kwargs.get("fallback_models") or ())
    _fb_state: FallbackState | None = None
    # A turn a background job's end started is read, not sent; its continue is a prompt.
    agent_started = bool(stream_kwargs.pop("agent_started", False))
    # A turn of the run's wait for its jobs, read or sent: a cut one's text and usage
    # are the caller's to keep.
    in_wait = bool(stream_kwargs.pop("in_wait", False)) or agent_started
    msg = message
    try:
        while True:
            try:
                # A spawn from this turn is judged as the agent its tool gate judges
                # it as, so one task profile decides both (``cron_turn_agents``).
                with cron_turn_agent(stream_kwargs.get("session_key"), stream_kwargs.get("agent")):
                    carried_before_pending = carried_usage
                    text = await stream_and_collect(
                        client,
                        msg,
                        on_chunk=_on_chunk,
                        # The continuation call owns NO further transient budget: its
                        # in-stream retry re-sends the prompt whenever no text has
                        # streamed, so a mutating tool completed by the continuation
                        # followed by a pre-text transient would be re-run by the
                        # inner replay — amplifying the one-shot. The first call keeps
                        # the default (existing pre-token behaviour, unchanged).
                        retry_transient=not _resume_used,
                        # A continuation is the same turn, not a new one: no
                        # start-of-turn restore probe, which would hand it straight
                        # back to the primary the session just left for throttling.
                        probe_restore=not _resume_used,
                        on_event=_on_event,
                        refused_text=unanswered,
                        agent_started=agent_started and not _resume_used,
                        **stream_kwargs,
                    )
                _live(wsred.flush())
                # A directive tool result the reply quotes is protocol, not the run's result.
                return strip_quoted_markers(preserved + text), carried_usage
            except Exception as exc:
                partial = "".join(parts)
                # A fired tool call counts as output, as streamed text does.
                emitted = bool(partial) or acp_error_after_tool_activity(exc)
                if _resume_used:
                    _paced = request_limit_gate.paces(exc)
                    _refused_in_a_row = _refused_in_a_row + 1 if _paced and not emitted else 0
                    _again = _paced and _refused_in_a_row <= TRANSIENT_RETRIES
                    # The continuation's own tag sees only the continuation. The
                    # first prompt already produced output and may have run tools,
                    # so a caller must never re-send the task after this.
                    try:
                        setattr(exc, TOOL_ACTIVITY_ATTR, True)
                    except Exception:
                        # An exception type that refuses attributes cannot carry the tag.
                        pass
                    # This model's one continue is spent. A capacity or throttle
                    # error is one another model may serve, so the live session
                    # moves to the next agent.fallback_model candidate and that
                    # candidate gets its own continue -- never the task again. The
                    # shared helper answers None for any other error, an empty
                    # chain or a spent one (its story then rides on *exc*). A refusal
                    # the request limit gate paces continues on the same model.
                    _candidate: str | None = None
                    if not _again:
                        if _fb_state is None:
                            _fb_state = _posttoken_fallback_state(client, _fb_chain)
                        _candidate = await advance_fallback_after_activity(
                            client, _fb_state, exc, surface="cron", log_suffix=f", job={job_name}"
                        )
                        if _candidate is None:
                            raise
                    # What the spent continue delivered once a refusal hop's cut is
                    # applied, and what a hop nothing answered yet hands on to the
                    # next candidate's continue (the same fold as the first resume
                    # below).
                    preserved += delivered
                    unanswered = "" if delivered[refusal.start :].strip() else refusal.kept
                    parts.clear()
                    refusal, delivered = RefusalHopText(kept=unanswered), ""
                    _live_cut()
                    # The failed continuation's own spend, before the next
                    # continuation's carry_over() zeroes it (see below).
                    # A wake's snapshot leaves the published total for the caller's read,
                    # which a cut before the next attempt still counts.
                    carried_before_pending = carried_usage
                    _snapshot = provider_last_turn_usage(client, consume=not in_wait)
                    carried_usage = (
                        _snapshot if carried_usage is None else _sum_usage(carried_usage, _snapshot)
                    )
                    _delay = transient_retry_delay(1)
                    logger.warning(
                        "Cron '%s': capacity/throttle error after the continue — %s, "
                        "CONTINUE re-prompt in %.1fs: %s",
                        job_name,
                        (
                            f"live session moved to fallback {_candidate}"
                            if _candidate
                            else "the request limit gate paces it"
                        ),
                        _delay,
                        exc,
                    )
                    if on_resume is not None:
                        on_resume()
                    await asyncio.sleep(_delay)
                    if not emitted:
                        # The refused continue. One the backend still holds is only read
                        # twice: it asks for nothing new.
                        await _discard_failed_prompt(client, f"Cron '{job_name}'")
                    msg = _CRON_POSTTOKEN_CONTINUE_MSG
                    continue
                if not emitted or not acp_error_is_transient(exc):
                    raise
                _resume_used = True
                # Whether to resume reads what streamed; what is kept is what it delivers.
                preserved = delivered
                # A hop nothing has answered yet hands its cut text to the continuation,
                # which puts it back if it too ends ``refusal`` with no text. Text after
                # the hop answered it, whether or not a later event cleared ``kept``.
                unanswered = "" if delivered[refusal.start :].strip() else refusal.kept
                parts.clear()
                # The continue's own fold starts with the hop's text, as
                # stream_and_collect's does from ``refused_text``, so a continue that
                # throttles before any text still hands it to the next candidate.
                refusal, delivered = RefusalHopText(kept=unanswered), ""
                # The continuation's fold starts over, so the record's item does too: a
                # refusal hop in it withdraws only the continuation's own text.
                _live_cut()
                # Snapshot the interrupted prompt's billing NOW: sending the
                # continuation runs AcpPromptStats.carry_over(), which zeroes the
                # per-turn credit counter, and the caller's single post-turn read
                # would otherwise bill only the continuation.
                carried_before_pending = carried_usage
                _snapshot = provider_last_turn_usage(client, consume=not in_wait)
                carried_usage = (
                    _snapshot if carried_usage is None else _sum_usage(carried_usage, _snapshot)
                )
                _delay = transient_retry_delay(1)
                logger.warning(
                    "Cron '%s': transient backend error after %d chars streamed — "
                    "one-shot CONTINUE re-prompt of live session in %.1fs: %s",
                    job_name,
                    len(preserved),
                    _delay,
                    exc,
                )
                # The continuation is a second turn inside this claim. The
                # interrupted prompt's attempt ends here, before the backoff, so
                # what it received inline from a spawn_sub_agents call is revoked
                # and delivered, never confirmed by the continuation's landing.
                if on_resume is not None:
                    on_resume()
                await asyncio.sleep(_delay)
                msg = _CRON_POSTTOKEN_CONTINUE_MSG
    except BaseException as exc:
        # A wake read that ends any way but a reply (an engine exit, a cut at its
        # cutoff, even during a backoff) keeps what it delivered, folded as a reply
        # is, and the usage its earlier prompts carried, for the caller to keep.
        if in_wait:
            try:
                exc.partial_output = strip_quoted_markers(  # type: ignore[attr-defined]
                    preserved + delivered
                )
                exc.carried_usage = carried_before_pending  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 -- an exception that refuses attributes keeps none
                pass
        raise
    finally:
        late = stream_kwargs.get("late")
        if late is not None:
            late.close()
