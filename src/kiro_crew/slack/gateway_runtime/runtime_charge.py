"""Charge a runtime death only to whoever caused it.

A death on a shared runtime is a process event: the session that saw it did not
necessarily cause it. The cron gate verdict, the cron failure attribution with
the substitute streak's hand-over, the charge itself, and the death arms of a
completion's injection all ask ``runtime_death.caused_by_this_session`` here,
beside ``note_shared_death``. The verdict of a run the engine stopped early sits
beside the gate verdict it calls, and so does the success a run records after its
delivery returns.

Orchestrator fields read: ``sessions``, ``subagent_mgr``.
Orchestrator fields written: none.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.slack.gateway import (
        _AUTO_PAUSE_THRESHOLD,
        _CRON_FAILURE_DETAIL_CAP,
        SESSION_NOT_FOUND_GIVE_UP_TEXT,
        SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
        AcpError,
        AcpProcessDied,
        Any,
        CronJob,
        GatewayOrchestrator,
        PromptBusyExhaustedError,
        SubagentInfo,
        _GateTally,
        acp_error_after_tool_activity,
        acp_error_is_session_not_found,
        acp_error_needs_sign_in,
        logger,
        note_turn_landed,
        record_interaction_event,
        runtime_death,
        settle_turn,
        stop_reason_landed,
        stream_and_collect,
    )


def _apply_gate_verdict(job: CronJob, tally: _GateTally) -> bool:
    """Record a finished cron run's failure from its gate outcomes, if it failed.

    Shared by both cron agent paths so their verdicts cannot drift. Mutating
    ``last_status`` is how the non-raising cron paths signal failure:
    ``CronService._execute`` keeps an explicit "error" rather than
    overwriting it with "ok".

    Returns whether this call counted a failure, because a run must increment
    ``consecutive_failures`` **at most once**. On the single-agent path the
    delivery work that follows (dashboard broadcast, Slack post) runs inside a
    ``try`` whose handler counts too, so a blocked turn whose delivery then
    failed would otherwise reach the auto-pause threshold in three runs rather
    than five — pausing on arithmetic instead of on evidence.

    Five outcomes, not two. A run with every call security-blocked is a
    failure and is counted. A run with SOME call security-blocked keeps
    ``last_status = "error"`` with the refusal as its reason but is counted in
    neither direction: the approved calls prove the job can work, so it must
    not march toward auto-pause, and the lost call means it did not succeed, so
    it must not read as ``ok`` and must not reset a failure streak or the
    failure-alert dedup the way a success does. A run with no approved call and
    no security block, but at least one call refused another way, is recorded
    the same way: nothing ran, so it did not succeed, and a policy state or an
    absent approver is not evidence the job is broken. A run with an approved
    call and no security block, but at least one call blocked because a policy
    refused to run a spec hook, is recorded the same way: that hook never ran,
    so its calls are lost on every run however the model adapts. Only a run
    with at least one approved call, no security block and no such call, or no
    tool call at all, is a success. Its shared-death streak ends here, before
    the delivery; both paths record the success itself with
    :func:`_record_delivered_success` once the delivery returns.
    """
    if tally.all_blocked:
        # Nothing the model attempted was permitted, so the run accomplished
        # nothing however plausible its reply reads. A success resets
        # consecutive_failures and clears auto_paused, so recording one here
        # would keep a structurally-failing job firing on its schedule forever.
        job.last_status = "error"
        job.last_error = tally.refusal_summary()
        job.record_failure()
        if job.auto_paused:
            logger.warning(
                "Cron '%s': auto-paused after %d consecutive failures",
                job.name,
                job.consecutive_failures,
            )
        return True
    if tally.partially_blocked or tally.none_approved or tally.hook_refused_some:
        # The run did work AND lost work, or every call it tried was refused
        # by policy or left unapproved, or a policy refused to run a hook that
        # guards some of its calls. "error" is the one non-ok status the
        # row, cron_list and the history record understand, and the reason
        # names the refused calls. Neither counter moves: not record_failure(),
        # because approved calls, a policy state or an absent approver are not
        # evidence the job is broken; not record_success(), because that would
        # reset a failure streak and the failure-alert dedup on a run that did
        # not succeed.
        job.last_status = "error"
        job.last_error = tally.refusal_summary()
        return False
    # Only a clean tally of a run the engine did not stop early reaches this arm:
    # _apply_stopped_early_verdict calls this function only for a tally that is not
    # clean. The shared-death streak ends here, before the delivery, whether or not
    # the delivery then fails: the streak counts deaths of the runtime the job
    # shares, and the delivery runs no turn on it. Without this the streak is a
    # lifetime total: after enough deaths the bound stays tripped and the
    # exemption silently stops applying.
    runtime_death.clear_shared_deaths(f"cron:{job.id}")
    return False


def _apply_stopped_early_verdict(job: CronJob, tally: _GateTally, stopped: str) -> bool:
    """Record a run whose turn the engine stopped early (*stopped*) as a failure.

    A tally that is not clean (``_GateTally.clean``) goes through
    ``_apply_gate_verdict`` as on any run, so its refusal summary and its
    count stand, the governance-denial and partial-block exemptions included;
    the run then reads as stopped early, with the refused calls after the
    reason. Only a clean tally skips it: its one arm is a success, and the stop
    is the failure, counted here. Returns whether the run was counted, as
    ``_apply_gate_verdict`` does.
    """
    if not tally.clean:
        counted = _apply_gate_verdict(job, tally)
        job.last_error = f"{stopped} Refused calls: {job.last_error}"[:_CRON_FAILURE_DETAIL_CAP]
    else:
        job.last_error = stopped[:_CRON_FAILURE_DETAIL_CAP]
        job.record_failure()
        counted = True
        if job.auto_paused:
            logger.warning(
                "Cron '%s': auto-paused after %d consecutive failures",
                job.name,
                job.consecutive_failures,
            )
    job.last_status = "error"
    return counted


def _record_delivered_success(job: CronJob, tally: _GateTally, stopped: str) -> None:
    """Record a cron agent run's success once its delivery returns.

    Both cron agent paths call this after ``_deliver_cron_agent_result``
    returns, never before, and the single-agent path only once its closing
    session reset returned too, as a sequence's resets come before it delivers:
    a delivery or reset error that escapes reaches the run's
    failure handler, which charges it by its usual rules, and a success
    recorded first would reset the streak that charge adds to. A job whose
    delivery failed that way on every run would then read one failure forever
    and never reach an auto-pause limit above one. The Slack and channel legs
    catch their own errors, so a run in which only those legs failed still
    returns here. A run the engine stopped early (*stopped*), or whose *tally*
    is not clean, is no success: its verdict was recorded before delivery. The
    shared-death streak is not the job's own counter: on a success,
    :func:`_apply_gate_verdict` already ended it, before the delivery.
    """
    if stopped or not tally.clean:
        return
    # A success clears the failure-alert dedup with the streak, whether or not
    # its result repeats the last one, so the next failure alert of a job that
    # recovered is not suppressed as a repeat of the old one.
    job.record_success()


def _cron_lost_network(exc: BaseException) -> bool:
    """Whether a cron agent run ended because the link dropped under a running agent.

    The typed ``connection_failure`` tag only. The network comes back without the owner,
    so an alert for it does not wait on them. ``model_list_unavailable`` is left out: an
    agent started offline gives it, but so does a sign-in the service refuses every time.
    """
    return isinstance(exc, AcpError) and exc.connection_failure is True


def _cron_auth_expiry(job: CronJob, exc: BaseException) -> bool:
    """Whether a failed cron run failed only for a reason that clears outside the job.

    Typed data only, never the error's text: the harness needs a new sign-in
    (``acp_error_needs_sign_in``: it reported itself signed out, the ACP layer tagged a
    session-expiry answer for the sign-in card, or the error's AWS code is an expired
    token), an update removed the install this gateway runs from
    (``AcpInstallRemoved``'s ``install_removed`` tag), which the restart its error asks
    for clears, the link dropped (:func:`_cron_lost_network`), or the model list did not
    load (``model_list_unavailable``): the agent was started offline, or the service
    refuses the sign-in, and neither is the job's fault. Agent jobs only: a command or
    script job never runs the ACP turn those verdicts come from, and its own launch
    checks the interpreter (``cron_exec``).
    """
    if job.command or job.script:
        return False
    return (
        acp_error_needs_sign_in(exc)
        or getattr(exc, "install_removed", False) is True
        or _cron_lost_network(exc)
        or (isinstance(exc, AcpError) and exc.model_list_unavailable)
    )


def _cron_failure_attribution(job: CronJob, _run_provider: object | None) -> tuple[bool, bool]:
    """Whether a failed cron run is its job's own failure, and whether its streak hands over.

    Returns ``(job_owns_failure, hand_over_streak)`` for :func:`_charge_failure`.
    """
    # Was this run's failure this JOB's, or its runtime's? A cron
    # runtime hosts the job's own sub-agents, so a death there is a
    # process event several accounts witness -- and five of them
    # auto-pause a job that has done nothing wrong, which is the
    # threshold this guard protects. Read the record the death wrote
    # once, through the provider the manager still holds for this key
    # (never a pid, which a session must not be able to name).
    # Unattributable, or a runtime this job was alone on: counted
    # exactly as before.
    _job_owns_failure = runtime_death.caused_by_this_session(_run_provider)
    # Set only when the substitute bound reaches its limit below, and
    # consumed only beside record_failure(), so the three steps of the
    # hand-over stay contiguous.
    _hand_over_streak = False

    if not _job_owns_failure:
        # Not charging is not the same as never charging. A job whose
        # shared runtime dies every run would otherwise re-fire on
        # every tick forever, because record_failure() is the only
        # actuator auto-pause has. So the exemption is bounded by the
        # job's own threshold, counted against the shared runtime
        # rather than against the job -- the same substitute bound the
        # chat runner and the taskrunner use.
        # Keyed to the JOB, never to this run's session key. The
        # counter this substitutes for -- job.consecutive_failures --
        # lives on the job, while a non-persistent job's session key
        # is `cron:{id}:{uuid}`, fresh every run: a streak keyed there
        # would never reach 2, so the bound would never fire and the
        # exemption would be unbounded for exactly the jobs that most
        # need it. A substitute bound is keyed to whatever owns the
        # counter it replaces.
        _shared_streak = runtime_death.note_shared_death(f"cron:{job.id}")
        if _shared_streak >= _AUTO_PAUSE_THRESHOLD:
            # At the limit the substitute bound HANDS OVER its
            # accumulated value to the counter it stood in for,
            # instead of adding a single charge to a counter still at
            # zero. Adding one would deliver twice the bound this
            # claims: the exemption spends the first
            # _AUTO_PAUSE_THRESHOLD deaths, and the job's own counter
            # would then need that many charges again, so a job whose
            # shared runtime dies every run keeps firing for about
            # twice as many runs as a job that was never exempted.
            # The hand-over leaves the one charge below to land ON the
            # threshold, so record_failure() stays the sole owner of
            # both the counter and the pause, and the alert's
            # displayed count is the number that actually paused it.
            #
            # The transfer itself is NOT performed here. It is a
            # three-step move -- raise the counter, forget the streak,
            # charge the failure -- and every await in this handler
            # precedes the counter for the reason the comment beside
            # record_failure() gives. Splitting the move across those
            # awaits leaves a window: `cancel()` is a plain
            # ``task.cancel()`` that charges nothing, so a cancellation
            # during the failure alert would leave the counter at
            # threshold-1 with the streak already erased, and the next
            # failure would pause a job that had not reached the
            # threshold. So the decision is recorded now and the move
            # happens beside record_failure(), where the three steps
            # are contiguous and cannot be torn apart.
            _hand_over_streak = True
            logger.warning(
                "Cron '%s': the runtime it shares has died %d times running — "
                "handing the streak to the job's own counter so it pauses now",
                job.name,
                _shared_streak,
            )
            _job_owns_failure = True
        else:
            logger.warning(
                "Cron '%s': the runtime it shares died (%d running) — recording the "
                "error but not counting it toward auto-pause",
                job.name,
                _shared_streak,
            )
    return _job_owns_failure, _hand_over_streak


def _charge_failure(job: CronJob, _hand_over_streak: bool, *, auth_expiry: bool = False) -> None:
    """Charge this run's failure, performing any pending hand-over first.

    The two are one indivisible move. The hand-over raises the
    job's counter to one below the threshold so that the charge
    below lands ON it, and forgets the streak whose value it just
    transferred -- and none of those three steps may be separated
    from the others by an await. ``cancel()`` is a plain
    ``task.cancel()`` which, unlike the wake-budget timeout,
    charges nothing on its way out, so a torn move would leave the
    counter and the streak disagreeing with no writer left to
    reconcile them.

    ``auth_expiry`` is forwarded to :meth:`CronJob.record_failure`: the failure
    counts like any other, but never auto-pauses the job. The pause this
    charge can land is announced at the store-side merge, not here: the
    stored limit decides it (``pause_at_current_limit``).
    """
    if _hand_over_streak:
        job.consecutive_failures = max(job.consecutive_failures, _AUTO_PAUSE_THRESHOLD - 1)
        runtime_death.clear_shared_deaths(f"cron:{job.id}")
    job.record_failure(auth_expiry=auth_expiry)


def _streak_after_charge(job: CronJob, charges: bool, _hand_over_streak: bool) -> int:
    """The counter :func:`_charge_failure` will leave, read before it runs.

    The failure path decides what to deliver before it charges, so it needs the
    count the charge is about to produce, hand-over included. A run that charges
    nothing leaves the counter where it is.
    """
    if not charges:
        return job.consecutive_failures
    base = job.consecutive_failures
    if _hand_over_streak:
        base = max(base, _AUTO_PAUSE_THRESHOLD - 1)
    return base + 1


async def _inject_with_retry(
    self: GatewayOrchestrator,
    info: SubagentInfo,
    client,
    msg: str,
    parent_key: str,
    label: str,
    *,
    delivery: dict[str, Any] | None = None,
) -> str | None:
    """Retry stream_and_collect up to 3 times on AcpError.

    Cancels any orphaned prompt between attempts so the next
    retry doesn't hit 'Prompt already in progress'. A live backend
    that lost the parent's session is answered once by a reset and a
    fresh claim, which re-loads the same backend id, claimed with the ended
    session's ``allocation_identity`` minus its approval policy; the caller's
    single ``release(parent_key)`` balances against that claim. A
    ``cron:`` parent is given up on instead: its key is stateless, so
    the fresh claim would start a session holding none of the run.

    *delivery* is the caller's record of this injection attempt, shared so its
    timeout handler sees the provider that holds the prompt. A reload replaces
    the provider, so it rewrites ``client`` and the ``written_before`` count
    baseline there. When ``full_msg`` is set, *msg* is a note that leans on
    backend session ``sent_to_session`` already holding the full report; a
    reload onto any other session has never seen it and is sent ``full_msg``.

    A completion's turn is not a person's, and no session applier reads its
    stream, so a directive only a person's turn may issue (``set_project``, ...)
    is refused and audited (``person_only_directive_refuser``, as on a cron
    turn). Every refusal of the call, a retried attempt's included, leads the
    reply. For the same reason every attempt sends *msg* as injected context, so a
    picture its text names stays a path (:mod:`kiro_crew.prompt_segments`).
    """
    from kiro_crew.agent_sdk.spec_hooks import live_session_entry
    from kiro_crew.channel_spec_hooks import SessionSpecGate
    from kiro_crew.cron_turn_agents import cron_turn_agent, report_agent_of
    from kiro_crew.dashboard.handlers.usage import turn_usage_row
    from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser
    from kiro_crew.prompt_segments import SOURCE_INJECTED, SegmentedPrompt
    from kiro_crew.session_directive import strip_quoted_markers
    from kiro_crew.session_lifecycle import allocation_identity
    from kiro_crew.unattended_fail_closed import unattended_kwargs

    refusals: list[str] = []
    _refuse_person_only = person_only_directive_refuser(parent_key, refusals)
    # With hooks.fail_closed_unattended on, the report turn is judged as an
    # unattended one: a governance evaluation that raises refuses its call.
    unattended = await unattended_kwargs()
    # The cron turn's agent the child recorded when it registered; read with a
    # default, as this module's callers hand it lean records.
    agent = getattr(info, "parent_agent", "")
    _snf_reloaded = False
    attempt = 0
    while True:
        # This attempt's stop reason, as the cron engine records it: None until a
        # completion is seen, so a stream that ends without one never landed.
        stop: dict[str, str | None] = {"reason": None}

        def _note_complete(event: Any, _box: dict[str, str | None] = stop) -> None:
            _box["reason"] = str(getattr(event, "stop_reason", "") or "")

        try:
            # A spawn from this turn is judged as the agent its tool gate judges
            # it as, as on the cron turn itself (``cron_turn_agents``).
            # Each attempt is a turn of the parent's session, billed to it.
            with cron_turn_agent(parent_key, report_agent_of(info)):
                async with turn_usage_row(
                    parent_key, client, surface="subagent_report", trigger="subagent", agent=agent
                ) as billed:
                    response = await stream_and_collect(
                        client,
                        SegmentedPrompt([(SOURCE_INJECTED, msg)]),
                        retry_transient=False,
                        on_complete=_note_complete,
                        on_event=_refuse_person_only,
                        # The parent agent's own spec PreToolUse hooks, read from this
                        # attempt's session (a reload hands the next attempt a new one).
                        spec_hooks=SessionSpecGate(client, parent_key),
                        # Judged as a turn of the parent's session, so the profile bound
                        # to the parent's surface applies, as it does to this turn's
                        # spawns; a cron parent's child names the cron turn's agent it
                        # recorded, and a task profile bound to that name replaces it.
                        session_key=parent_key,
                        agent=agent,
                        **unattended,
                    )
                    # A directive tool result the reply quotes is protocol, not reply text.
                    response = "\n\n".join([*refusals, strip_quoted_markers(response)])
                    billed.delivered = bool(response)
            # The parent's turn consumed the report: the positive
            # acknowledgement an owed expiry report is cleared on.
            info._report_delivered = True
            # Only a landed turn confirms what it received inline from a
            # spawn_sub_agents call of its own. ``stream_and_collect`` also
            # returns normally for a user stop, a refusal, a tool stall and a
            # stream with no completion, and none of those landed.
            if stop_reason_landed(stop["reason"]):
                note_turn_landed(self.sessions, parent_key)
                # Per-interaction telemetry, as every landed-turn engine
                # reports it: the parent ran a model turn on the report.
                # The row's read consumed the turn's total: hand it on.
                record_interaction_event(client, parent_key, "subagent_report", usage=billed.usage)
            return response
        except PromptBusyExhaustedError:
            # Provider is dead after exhausting prompt-busy retries.
            # Reset session + notify, same as TimeoutError path.
            logger.error(
                "Subagent %s: provider dead after prompt-busy retries (%s)",
                info.id,
                label,
            )
            # Same ownership question as the AcpProcessDied arm below:
            # the provider being dead is a PROCESS fact, and on a
            # shared runtime the process that died was carrying the
            # parent and its co-tenants too. Resetting the parent for
            # a death it did not cause takes their sessions with it.
            if runtime_death.caused_by_this_session(client):
                try:
                    assert self.sessions is not None
                    await self.sessions.reset(parent_key)
                except Exception:
                    logger.debug(
                        "Failed to reset %s after busy exhaustion",
                        parent_key,
                        exc_info=True,
                    )
            else:
                logger.warning(
                    "Subagent %s: the SHARED runtime died — leaving parent %s "
                    "to re-acquire on its own next turn",
                    info.id,
                    parent_key,
                )
            if self.subagent_mgr:
                self.subagent_mgr.notify_injection_failed(
                    info,
                    reason="provider dead after prompt-busy retries",
                )
            return None
        except AcpProcessDied:
            logger.warning(
                "Subagent %s: ACP process died during %s injection",
                info.id,
                label,
            )
            # The parent is reset only when the death was the
            # PARENT's runtime ending. A sub-agent runs on its
            # parent's process, so this handler also catches the
            # child's own death -- and resetting the parent for that
            # tears down a healthy conversation, plus every other
            # tenant's session with it, over a child that failed.
            # A single-tenant runtime is reset exactly as before.
            if runtime_death.caused_by_this_session(client):
                try:
                    assert self.sessions is not None
                    await self.sessions.reset(parent_key)
                except Exception:
                    logger.debug(
                        "Failed to reset %s after process death",
                        parent_key,
                        exc_info=True,
                    )
            else:
                logger.warning(
                    "Subagent %s: the SHARED runtime died — leaving parent %s "
                    "to re-acquire on its own next turn",
                    info.id,
                    parent_key,
                )
            if self.subagent_mgr:
                self.subagent_mgr.notify_injection_failed(
                    info,
                    reason="ACP process died",
                )
            return None
        except AcpError as exc:
            if acp_error_is_session_not_found(exc):
                if acp_error_after_tool_activity(exc):
                    raise AcpError(f"{SESSION_NOT_FOUND_NOT_REPLAYED_TEXT} {exc}") from exc
                if _snf_reloaded or parent_key.startswith("cron:"):
                    raise AcpError(f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {exc}") from exc
                _snf_reloaded = True
                logger.warning(
                    "Subagent %s: backend lost parent session %s during %s "
                    "injection — re-loading it on a fresh runtime",
                    info.id,
                    parent_key,
                    label,
                )
                assert self.sessions is not None
                # The reload's replay is a second turn inside this one claim,
                # so it gets an attempt of its own: the first attempt ended
                # without landing, and what it received inline is revoked now.
                settle_turn(self.sessions, parent_key)
                # Rebuilt as the session the reset ends, like the other
                # successors: a later claim takes a live session as it is, so an
                # agentless claim would answer the thread as the default agent.
                # The approval policy is not passed, as a fresh claim passes
                # none; a successor the reset starts for queued follow-ups
                # keeps its own.
                ended = live_session_entry(self.sessions, parent_key)
                identity = (
                    {} if ended is None else allocation_identity(self.sessions, parent_key, ended)
                )
                identity.pop("approval_policy", None)
                await self.sessions.reset(parent_key)
                client, _is_new, _resumed = await self.sessions.get_or_create(
                    parent_key, **identity
                )
                if delivery is not None:
                    full_msg = delivery.get("full_msg")
                    if isinstance(full_msg, str) and getattr(
                        client, "session_id", ""
                    ) != delivery.get("sent_to_session"):
                        msg = full_msg
                    delivery["client"] = client
                    count = getattr(client, "prompts_written", None)
                    delivery["written_before"] = count if isinstance(count, int) else None
                continue
            if attempt == 2:
                raise
            logger.warning(
                "Subagent %s %s injection attempt %d failed, retrying",
                info.id,
                label,
                attempt + 1,
            )
            try:
                assert self.sessions is not None
                # Fenced to this task's lease: a turn that claimed the key
                # after a reset is the parent's own and must run on.
                await self.sessions.cancel_current(parent_key, owner_task=asyncio.current_task())
            except Exception:
                logger.debug(
                    "Failed to cancel parent prompt for %s",
                    info.id,
                    exc_info=True,
                )
            # The retry is a second turn inside this one claim. This attempt
            # ended without landing, so what it received inline is revoked now,
            # never confirmed by the retry's landing.
            settle_turn(self.sessions, parent_key)
            await asyncio.sleep(2**attempt)
            attempt += 1
