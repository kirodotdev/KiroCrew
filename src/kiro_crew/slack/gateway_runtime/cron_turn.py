"""Run a message cron job's agent turn: an agent sequence, or one agent.

The single-agent turn keeps its dispatch, its ACP-death and transient retries, the
runtime-death attribution call and its cleanup in one method, so the flags its
failure handler and its ``finally`` read stay plain locals of that method.

Orchestrator fields read: ``_cfg``, ``_cron_injecting``, ``cron_svc``, ``ctx_builder``,
``sessions``, ``subagent_mgr``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import time

    from kiro_crew.slack.gateway import (
        _CRON_TRANSIENT_RETRIES,
        SESSION_NOT_FOUND_GIVE_UP_TEXT,
        SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
        UNATTENDED_MCP_WAIT_SECS,
        AcpError,
        AcpProcessDied,
        Any,
        Awaitable,
        Callable,
        CronJob,
        GatewayOrchestrator,
        SessionClosingError,
        ToolApprovalPolicy,
        _annotate_model_downgrade,
        _annotate_model_fallback,
        _annotate_partial_block,
        _app_job_names_bot,
        _apply_gate_verdict,
        _cron_auth_expiry,
        _cron_failure_attribution,
        _cron_stream_with_posttoken_resume,
        _CronCapture,
        _dedup_text,
        _defer_cron_before_dispatch,
        _GateTally,
        _normalize_slot_key,
        _result_hash,
        _subagent_work_pending,
        acp_error_after_tool_activity,
        acp_error_is_session_not_found,
        acp_error_is_transient,
        agent_sequence_dispatches,
        approval_wait_marker,
        auto_job_approver,
        cancelled_wait_raises,
        configured_fallback_chain,
        consume_reinjection,
        context_meter_reading,
        cron_sequence_step_keys,
        cron_tab_name,
        dataclass,
        declared_mcp_not_ready_note,
        declared_mcp_note_change,
        effective_job_approval_mode,
        engine_attributed_model,
        live,
        logger,
        note_turn_landed,
        open_turn_crew_log,
        persist_token_record_async,
        provider_fallback_active,
        provider_last_turn_usage,
        provider_model_pin_partial,
        publish_turn_identity,
        read_context_tokens,
        read_effective_agent,
        read_turn_model,
        rearm_reinjection,
        record_interaction_event,
        rollback_skill_bodies,
        run_in_embed_pool,
        settle_turn,
        stop_reason_landed,
        transient_retry_delay,
        turn_stats_meta,
        wait_for_declared_mcp,
    )


async def _end_failed_cron_turn(sessions: Any, session_key: str) -> bool:
    """Stop the sub-agent runs of a failed cron run's attempt on *session_key*.

    A turn that returns normally leaves its session to the sub-agents it spawned (its
    ``finally`` defers the reset), since each completion continues the orchestration
    there. A run that failed for good has no orchestration left: it is recorded as
    failed, so a worker left running keeps acting with the job's permissions for a run
    that is over. The attempt whose failure handler records that failure calls this on
    its own key, before it releases the key: the attempt that failed the run, and, as
    the failure unwinds, each attempt that handed the run to an ACP-death retry. That
    retry runs on the same key (``_cron_retry_session_key``) and may have failed before
    its turn began. An attempt that is retried calls this at no point before the run
    fails for good.

    - It still holds the key's session: the conversation ends as a cron reaper or
      cancel ends it (``reset(..., ends_conversation=True)``), which stops the key's
      runs. Only the entry this task holds is reset (``expect_session``), and a
      completion waiting on the permit is woken by the pop and finds no session.
    - No session is registered under the key: one was torn down under the turn (a
      completion's timeout reset, a provider shutdown, the retry's own ending), or
      this attempt never acquired one. The key's runs are ended with
      ``end_children_for``.
    - A session the attempt does not hold is registered under the key (another turn's,
      or one a transient retry released, which ``_cron_run_single`` ends through
      ``_end_run_session`` instead of calling this): it is left alone with its runs,
      since runs are told apart by key only. Whether one is registered is read in the
      same lock hold as the runs' snapshot (``unless_registered``), so a successor
      registered while this attempt waited for that lock keeps the runs its own turn
      spawned meanwhile.

    On a stable ``cron:`` key the key's runs include those an earlier fire or the job's
    dashboard tab started there, as they do for the reaper and a cancel.

    Returns whether the key's runs were stopped, so the caller can retire the key's
    reaper registration: no completion of a stopped run is delivered, so no deferred
    reset retires it later. Never raises ``Exception``.
    """
    try:
        if sessions.turn_holder(session_key) is asyncio.current_task():
            entry = sessions._sessions.get(sessions._fold_key(session_key))
            if entry is not None and await sessions.reset(
                session_key, ends_conversation=True, expect_session=entry
            ):
                logger.info("Cron session %s: the failed run ended its conversation", session_key)
                return True
        if not await sessions.end_children_for(session_key, unless_registered=True):
            logger.info(
                "Cron session %s: the failed run does not hold the session registered "
                "there; its sub-agent runs are left running",
                session_key,
            )
            return False
        logger.info(
            "Cron session %s: no session left for the failed run; its sub-agent runs ended",
            session_key,
        )
        return True
    except Exception:
        logger.exception("Cron session %s: could not end the failed run's sub-agents", session_key)
        return False


async def _cron_run_sequence(
    self: GatewayOrchestrator, job: CronJob, cap: _CronCapture
) -> str | None:
    """Run an agent-sequence message job, one step after another.

    Each step runs on its own session key (``cron_sequence_step_keys``: stable for a
    persistent job, fresh on every run for a stateless one) and hands back,
    releases and resets that key in its own ``finally``. A step that fails for good
    stops its key's sub-agent runs there instead (``_end_failed_cron_turn``), and the
    failure propagates.
    """
    msg, cron_execution = cap.msg, cap.cron_execution
    cron_memory_store = cap.cron_memory_store
    agents = cap.cron_agents
    assert self.sessions is not None
    assert self.ctx_builder is not None

    @dataclass(frozen=True)
    class _SequenceStep:
        alias: str
        kiro_agent: str | None
        cwd: str | None
        crew: str | None
        dispatch_agent: str
        session_key: str

    # Resolve once per fire so the pre-loop comparison and dispatch
    # use one runtime identity. Keep a list parallel to ``agents``:
    # duplicate aliases are separate steps sharing one key.
    steps: list[_SequenceStep] = []
    # The job's own project directory is one per job, so every
    # step runs in it; a job without one keeps each step's own workspace.
    from kiro_crew.cron_service.fields import cron_session_cwd

    # Read with the keys and kept for the whole run: the flag can be changed while
    # the run is in flight, and every step follows the key it was given.
    persistent = job.persistent_session
    for agent, step_key in zip(agents, cron_sequence_step_keys(job, agents)):
        # Off the loop: the workspace folder is resolved and judged on the filesystem.
        _seq_kagent, _seq_cwd, _seq_crew = await asyncio.to_thread(
            self._resolve_cron_agent,
            cron_execution,
            agent,
            sequence_step=True,
            template_namespace=_app_job_names_bot(
                job, agent, live.snapshot() or getattr(self, "_cfg", None)
            ),
        )
        _seq_cwd = await asyncio.to_thread(cron_session_cwd, job, _seq_cwd)
        steps.append(
            _SequenceStep(
                alias=agent,
                kiro_agent=_seq_kagent,
                cwd=_seq_cwd,
                crew=_seq_crew,
                dispatch_agent=_seq_kagent or agent,
                session_key=step_key,
            )
        )

    # Sweep every per-step key before dispatching anything.
    # Deferring mid-loop would replay completed steps on the next
    # fire, so one mismatch defers the whole sequence instead.
    for step in steps:
        if not step.alias:
            logger.error(
                "Cron '%s': empty agent_sequence step cannot resolve a crew; "
                "refusing to dispatch",
                job.name,
            )
            _defer_cron_before_dispatch(
                job,
                f"cron '{job.name}': empty agent_sequence step cannot resolve a crew; "
                "refusing to dispatch",
            )
            # The job's own configuration causes this refusal, so a
            # retry meets it again: a plain one-shot is parked
            # (``run_parks_one_shot``) instead of retried every floor.
            job.refusal_cannot_clear = True
            return None
        _live_agent = self._retained_session_agent_mismatch(
            job, step.session_key, step.dispatch_agent
        )
        if _live_agent is not None:
            logger.info(
                "Cron '%s': sequence step %r session retained under agent %r "
                "but this fire resolves it to %r; deferring the whole sequence "
                "rather than reusing its runtime",
                job.name,
                step.alias,
                _live_agent,
                step.dispatch_agent,
            )
            _defer_cron_before_dispatch(
                job,
                f"sequence step {step.alias!r} session retained under agent "
                f"{_live_agent!r} with work pending; this fire resolves the "
                f"step to {step.dispatch_agent!r} and will not run a partial "
                "sequence",
            )
            return None
        _live = self.sessions.get_provider(step.session_key) if self.sessions else None
        if _live is not None and await self._cron_batch_kind_defers(
            job, step.session_key, _live, reprojected=False
        ):
            return None

    result_text = "_No response._"
    # Each step's spec notices, kept apart from result_text because the next
    # step's reply replaces it; the stored result carries all of them.
    _seq_mcp_notes: list[str] = []
    # Each step's (agent, missing-server note): the run keeps one combined
    # note under the job's key, recorded only once the result is stored, so
    # a step that raises or a superseded run delivers none.
    _seq_step_notes: list[tuple[str, str]] = []
    # Run-scoped for the same reason: a refused person-only directive.
    _seq_directive_refusals: list[str] = []
    _seq_downgraded = False
    # Run-scoped: a sequence where one agent got a tool through has
    # done work, even if a later agent was blocked outright.
    _gate = _GateTally()
    # The run's result is the last agent's reply: whether that reply was empty
    # (for the duplicate check, as on the single-agent site), the session and
    # client that wrote it, which deliver it, and that session's MCP report,
    # read before the step's own reset clears it.
    _seq_empty_reply = False
    _seq_reply_key = ""
    _seq_reply_client: Any = None
    _seq_reply_mcp: dict[str, Any] | None = None
    # Imported here: this module's functions run on the gateway's globals.
    from kiro_crew.apps.own_agent_tools import app_run_of
    from kiro_crew.dashboard.mate_thread_wakes import provider_mcp_payload
    from kiro_crew.tracing import turns as trace_turns

    for step in steps:
        # Each agent is its own turn of the run's trace, not an attempt of the
        # previous one; outside the re-load loop, so a re-run stays an attempt.
        trace_turns.next_turn()
        # One re-load per step when a live backend lost this step's
        # session: the step is re-run on a fresh runtime that
        # session/loads the same id. A second loss ends the fire.
        _seq_snf_retry_used = False
        while True:
            _seq_snf_retry = False
            _seq_snf_err = ""
            agent = step.alias
            agent_session_key = step.session_key
            if self.cron_svc is not None:
                self.cron_svc.register_active_session_key(job.id, agent_session_key)
            if not persistent:
                # As on the single-agent site: a stateless step's key is new on
                # every fire, so its transcript is tagged for the residue prune
                # once the key is active.

                def tag_step_transcript(key: str = agent_session_key) -> None:
                    from kiro_crew.history import ConversationLog

                    ConversationLog().update_metadata(key, {"cron_run": "ephemeral"})

                await asyncio.to_thread(tag_step_transcript)
            _acq = False
            # Set when this attempt fails the step for good (every raise below, not
            # the Session-not-found re-load): the finally then stops the key's
            # sub-agent runs instead of deferring its reset to them.
            _seq_failed = False
            # Whether a re-projection left this step holding the replay gap.
            _seq_reprojected = False
            # Post-compaction re-injection bookkeeping for the finally:
            # consumed the one-shot flag / turn landed. The stream
            # returns text only, so the completion's stop reason is
            # captured through on_complete (last completion wins: a
            # post-token resume's continuation is the turn that ended).
            _seq_reinjection = False
            _seq_landed = False
            # None until a completion is observed: a stream that ends
            # without one is not landed.
            _seq_stop: dict[str, str | None] = {"reason": None}
            # Whether the backend reported a completed compaction during
            # the step's stream, which drops the session-start context.
            _seq_compaction: dict[str, bool] = {"completed": False}

            def _seq_note_complete(ev: Any, _box: dict[str, str | None] = _seq_stop) -> None:
                _box["reason"] = str(getattr(ev, "stop_reason", "") or "")

            def _seq_note_compaction(ev: Any, _box: dict[str, bool] = _seq_compaction) -> None:
                if getattr(ev, "text", "") == "completed":
                    _box["completed"] = True

            try:
                _seq_execution = cron_execution.with_template(
                    step.dispatch_agent, step.crew or step.alias
                )
                (
                    client,
                    is_new,
                    _resumed,
                    _downgraded,
                    _seq_token,
                ) = await self._acquire_with_model_fallback(
                    job,
                    cron_execution,
                    step.session_key,
                    step.dispatch_agent,
                    step.cwd,
                    step.crew,
                    execution=_seq_execution,
                    replace_execution=True,
                )
                _seq_downgraded = _seq_downgraded or _downgraded
                _acq = True
                # As on the single-agent site: a stale KAS batch is reset and
                # claimed again under the replay gap, closed after the release. The
                # fence reads the token the acquire minted the instant its claim
                # returned (before the rebind await), never the live session.
                from kiro_crew.agent_sdk.spec_hooks import (
                    reproject_unattended_claim,
                    running_agent,
                )

                async def _seq_reclaim(
                    _step: Any = step, _execution: Any = _seq_execution
                ) -> tuple[tuple[Any, bool, bool], Any]:
                    nonlocal _seq_downgraded
                    got, fresh, resumed, downgraded, tok = await self._acquire_with_model_fallback(
                        job,
                        cron_execution,
                        _step.session_key,
                        _step.dispatch_agent,
                        _step.cwd,
                        _step.crew,
                        execution=_execution,
                        replace_execution=True,
                    )
                    _seq_downgraded = _seq_downgraded or downgraded
                    return (got, fresh, resumed), tok.entry

                # Past the sweep a step never defers, or the steps before it would
                # replay: on a person's batch with sub-agent work on its key, it runs
                # as projected.
                from kiro_crew.agent_sdk.kas_project_hooks import scheduled_turn_reprojects

                _seq_kind = scheduled_turn_reprojects(
                    client
                ) and not await self._cron_key_work_pending(agent_session_key)
                _seq_reprojection = await reproject_unattended_claim(
                    self.sessions,
                    agent_session_key,
                    running_agent(client, step.dispatch_agent or ""),
                    (client, is_new, _resumed),
                    _seq_reclaim,
                    _seq_token,
                    scheduled=_seq_kind,
                )
                client, is_new, _resumed = _seq_reprojection.claimed
                _seq_reprojected = _seq_reprojection.reprojected
                if _seq_reprojection.superseded:
                    # A hard Stop replaced this step's session with a successor
                    # another turn owns during the staleness probe: abandon the
                    # fire. The finally releases and closes the gap.
                    logger.info(
                        "Cron '%s': step session replaced during re-projection; abandoning",
                        job.name,
                    )
                    if step is steps[0]:
                        # Nothing was sent on this fire, so it is retained like
                        # every other undispatched exit, not recorded as a success.
                        _defer_cron_before_dispatch(
                            job, "the session was replaced by a Stop before this run started"
                        )
                    else:
                        # Earlier steps already ran: a retry would replay them, so
                        # the fire is not kept as never started, nor a success.
                        job.last_status = "error"
                        job.last_error = (
                            f"the session of sequence step {step.alias!r} was replaced "
                            "by a Stop; the steps before it ran, the rest did not"
                        )
                    return None
                # Publish this turn's session identity so managed MCP
                # tools resolve their parent session. The cron path was
                # the ONE turn-running surface that skipped this (every
                # other surface publishes — see messaging.identity), and
                # under session sharing the runtime env carries no
                # KIROCREW_SESSION_KEY and macOS sets no
                # KIROCREW_HOST_PID, so the ancestor PID-walk over the
                # per-turn pidfile mapping is the only identity source
                # left. Without the publish, spawn_run resolved an
                # empty parent ("notification only (parent=)") unless an
                # unrelated surface happened to be mid-turn.
                await publish_turn_identity(self.sessions, agent_session_key)
                if persistent:
                    # The step's crew log, which its ledger records into, filed
                    # under the key's tab name: the name the ledger's
                    # ``canonical_slot`` folds a session-less read of the key to. A
                    # stateless step opens none, as on the single-agent site.
                    open_turn_crew_log(
                        client,
                        session_key=agent_session_key,
                        agent=step.dispatch_agent or "",
                        resumed=_resumed,
                        slot=_normalize_slot_key(cron_tab_name(agent_session_key)),
                    )
                if is_new:
                    # Unattended: hold the first prompt (bounded) for the
                    # agent spec's MCP servers, which nobody can reconnect.
                    await wait_for_declared_mcp(client, UNATTENDED_MCP_WAIT_SECS)
                # A compaction drops session-start context. Read-and-clear
                # the one-shot flag so this turn re-injects it exactly
                # once; the finally re-arms it if the turn never lands.
                _seq_reinjection = consume_reinjection(self.sessions, agent_session_key)
                # Off-loop: build_message embeds the episodic query.
                full_message, _ = await run_in_embed_pool(
                    self.ctx_builder.build_message,
                    msg,
                    is_new,
                    agent_session_key,
                    interactive=False,
                    # The execution template, as dispatched: a crew
                    # alias names no template file, and a private
                    # crewmate's essentials refuse a missing one.
                    agent=step.dispatch_agent,
                    memory_store=cron_memory_store or None,
                    execution_context=cron_execution,
                    context_provider=client,
                    resumed=_resumed,
                    needs_reinjection=_seq_reinjection,
                    minimal_context=job.minimal_context,
                    request_prefix_context=cap.prior_result or None,
                )
                # The step agent's own spec hooks on a backend that never runs
                # them (KAS): AgentSpawn and UserPromptSubmit before the prompt,
                # PreToolUse on each permission request, Stop once it lands.
                from kiro_crew.cron_service.turn_hooks import CronTurnHooks
                from kiro_crew.messaging.script_hooks import with_hook_context

                _seq_hooks = await CronTurnHooks.prepare(
                    client,
                    step.dispatch_agent,
                    agent_session_key,
                    msg,
                    fresh_session=is_new and not _resumed,
                )
                full_message = await with_hook_context(
                    full_message, await _seq_hooks.prompt_context()
                )
                # Wall clock for the cron agent turn: acp never assigns
                # TurnUsage.duration_ms, so the row falls back to this.
                # Brackets only the model turn — session acquisition and
                # the episodic-query embed above are setup, not the turn.
                _turn_t0 = time.monotonic()
                result_text, _carried_credits = await _cron_stream_with_posttoken_resume(
                    client,
                    full_message,
                    job_name=job.name,
                    directive_refusals=_seq_directive_refusals,
                    on_resume=lambda: settle_turn(self.sessions, agent_session_key),
                    # The gate resolves this session's governance profile, as it
                    # does for a chat turn, and refuses when it cannot evaluate.
                    # The agent is the step's alias or record name, the id a chat
                    # turn on it hands the gate, so a task profile bound to that
                    # name applies here; the template is for dispatch only.
                    session_key=agent_session_key,
                    agent=step.alias,
                    app_run=app_run_of(job, client),
                    unattended=True,
                    approval_policy=(
                        ToolApprovalPolicy.AUTO_APPROVE
                        if effective_job_approval_mode(job.approval_mode) == "auto"
                        else ToolApprovalPolicy.HOOK_BASED
                    ),
                    hooks=self.ctx_builder.hooks,
                    # The job names the call it waits on, so its deadline can say so.
                    # The card's requester line ends with the user-authored job
                    # name, so it cannot forge the id or agent before it.
                    on_tool_approval=approval_wait_marker(
                        job,
                        # ``auto`` is re-checked per request: a mid-turn deny asks instead.
                        (
                            auto_job_approver(
                                self._interactive_approval(
                                    "cron",
                                    requester=f"cron job {job.id}, agent {step.alias}: {job.name}",
                                    on_host_decision=cancelled_wait_raises,
                                )
                            )
                            if effective_job_approval_mode(job.approval_mode) == "auto"
                            else self._interactive_approval(
                                "cron",
                                requester=f"cron job {job.id}, agent {step.alias}: {job.name}",
                                on_host_decision=cancelled_wait_raises,
                            )
                        ),
                    ),
                    on_tool_gate=_gate.note,
                    on_complete=_seq_note_complete,
                    on_compaction=_seq_note_compaction,
                    fallback_models=configured_fallback_chain(),
                    spec_hooks=_seq_hooks,
                )
                # The prompt reached the model and the turn completed, so
                # the finally must NOT restore the re-injection flag --
                # only for a succeeded stop reason.
                _seq_landed = stop_reason_landed(_seq_stop["reason"])
                if _seq_landed:
                    # This step's release confirms what it received inline.
                    note_turn_landed(self.sessions, agent_session_key)
                    # Per-interaction telemetry, as every landed-turn engine
                    # reports it: one event per step that landed.
                    record_interaction_event(client, agent_session_key, "cron")
                    await _seq_hooks.stop(result_text)
                _seq_empty_reply = not result_text
                if _seq_empty_reply:
                    result_text = _gate.empty_reply_placeholder()
                result_text = _annotate_model_fallback(
                    result_text, client, stop_reason=_seq_stop["reason"]
                )
                _seq_reply_key, _seq_reply_client = agent_session_key, client
                _seq_reply_mcp = provider_mcp_payload(client)
                _seq_step_notes.append((agent, declared_mcp_not_ready_note(client)))
                # The spec notices for this step's session, once per agent.
                _seq_notices = _seq_hooks.notices()
                if _seq_notices and _seq_notices not in _seq_mcp_notes:
                    _seq_mcp_notes.append(_seq_notices)
                logger.info("Cron '%s': agent '%s' completed", job.name, agent)

                # ── Per-turn usage row: background spend. ──
                try:

                    _used, _window = read_context_tokens(client)
                    _turn_usage = provider_last_turn_usage(client)
                    if _carried_credits:
                        # A resumed turn's post-turn read sees only the
                        # continuation prompt; bill the interrupted
                        # prompt's snapshotted credits too.
                        _turn_usage.credits += _carried_credits
                    await persist_token_record_async(
                        agent_session_key,
                        # Blank on a downgrade: the configured model was
                        # unavailable and the default ran instead, so the
                        # requested id would attribute spend to a model
                        # that never executed. Blank defers to
                        # model_source, which reports what actually ran.
                        # A half-applied pair pin bills the bare
                        # model that ran, not the suffixed pin, and an
                        # engine fallback bills the model it moved to.
                        (
                            ""
                            if (_seq_downgraded or provider_fallback_active(client))
                            else engine_attributed_model(
                                (job.model and provider_model_pin_partial(client))
                                or job.model
                                or "",
                                client,
                            )
                        ),
                        _turn_usage,
                        provider=(self._cfg.agent.provider if hasattr(self, "_cfg") else "acp"),
                        surface="cron",
                        agent=read_effective_agent(client) or agent or "",
                        context_used=_used,
                        context_window=_window,
                        elapsed_ms=int((time.monotonic() - _turn_t0) * 1000),
                        model_source=client,
                        trigger="cron",
                    )
                except Exception:
                    logger.debug("usage row (cron seq) persist failed", exc_info=True)
            except Exception as _seq_exc:
                _seq_failed = True
                if not acp_error_is_session_not_found(_seq_exc):
                    raise
                # Re-running the step re-sends its prompt, which
                # could repeat a tool the lost turn already ran.
                if acp_error_after_tool_activity(_seq_exc):
                    raise AcpError(
                        f"{SESSION_NOT_FOUND_NOT_REPLAYED_TEXT} {_seq_exc}"
                    ) from _seq_exc
                if _seq_snf_retry_used:
                    raise AcpError(f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_seq_exc}") from _seq_exc
                # Spawning a sub-agent is tool activity, so a loss with THIS
                # turn's sub-agents in flight took the no-replay arm above; this
                # is work another turn left on the same key, still running or
                # injecting. A re-run against the un-reset stale binding would
                # only hit Session not found again, and a reset under that work
                # is what the step gives up instead of. Decided here, while the
                # step still holds the key, so the finally stops those runs
                # before a waiting completion can claim the session.
                if (
                    self.subagent_mgr
                    and await _subagent_work_pending(self.subagent_mgr, agent_session_key)
                ) or self._cron_injecting.get(agent_session_key, 0) > 0:
                    logger.info(
                        "Cron '%s': lost session of step %r but sub-agents "
                        "pending; not retrying this step",
                        job.name,
                        agent,
                    )
                    raise AcpError(f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_seq_exc}") from _seq_exc
                _seq_failed = False
                _seq_snf_retry_used = True
                _seq_snf_retry = True
                _seq_snf_err = str(_seq_exc)
                logger.warning(
                    "Cron '%s': backend lost the session of step %r, "
                    "re-loading it on a fresh runtime and retrying the step",
                    job.name,
                    agent,
                )
            finally:
                # Before the reset below: a turn that consumed the
                # post-compaction flag but never landed, or whose backend
                # compacted the session, sets the flag so a session that
                # survives (deferred reset) re-injects.
                rearm_reinjection(
                    self.sessions,
                    agent_session_key,
                    consumed=_seq_reinjection,
                    landed=_seq_landed,
                    compacted=_seq_compaction["completed"],
                )
                rollback_skill_bodies(self.ctx_builder, agent_session_key, landed=_seq_landed)
                if _acq:
                    try:
                        # As on the single-agent site, a failed step ends its
                        # conversation before its key is marked finished.
                        if _seq_failed:
                            await _end_failed_cron_turn(self.sessions, agent_session_key)
                    finally:
                        # Owed even when the run is cancelled meanwhile, as on
                        # the single-agent site. This step is done with its key:
                        # the last sub-agent's cleanup may retire it while the run
                        # goes on.
                        _finish_key = getattr(self.cron_svc, "finish_session_key", None)
                        if callable(_finish_key):
                            _finish_key(job.id, agent_session_key)
                        self.sessions.release(agent_session_key)
                        if _seq_reprojected:
                            # After the release, as on the single-agent site.
                            from kiro_crew.agent_sdk.spec_hooks import close_reprojection_gap

                            close_reprojection_gap(self.sessions, agent_session_key)
                elif _seq_failed:
                    # This attempt failed before it held the key: the key's runs
                    # stop when no session is left under it, and the key itself
                    # is retired below.
                    await _end_failed_cron_turn(self.sessions, agent_session_key)
                if _acq and _seq_failed:
                    # The failed step stopped its key's runs above, so nothing
                    # is left to defer to and the reaper needs no key of it.
                    if self.cron_svc is not None:
                        self.cron_svc.clear_active_session_key(job.id, agent_session_key)
                elif _acq:
                    # Mirror the single-agent finally below: defer the
                    # reset when this agent's sub-agents are still
                    # running, QUEUED behind the concurrency/stagger
                    # gate, or mid-injection — _subagent_done resets
                    # after the last one. Now that this path publishes
                    # turn identity, a non-final agent's spawn_run
                    # resolves a REAL parent key, so an unconditional
                    # reset here would tear down the session a pending
                    # completion is about to inject into (cold-starting
                    # a context-free replacement) and the completion's
                    # own cleanup would clear the reaper registration
                    # for the NEXT agent's still-in-flight turn.
                    _has_pending = bool(
                        self.subagent_mgr
                        and await _subagent_work_pending(self.subagent_mgr, agent_session_key)
                    )
                    _has_injecting = self._cron_injecting.get(agent_session_key, 0) > 0
                    if _has_pending or _has_injecting:
                        logger.info(
                            "Cron '%s': deferring reset of %s, subagents pending",
                            job.name,
                            agent_session_key,
                        )
                    else:
                        # skip_if_busy: as in the single-agent finally, a tab
                        # turn that took the key after the release above is
                        # left running rather than killed. skip_if_injecting:
                        # as there, a hand-off that began after the read above
                        # keeps the session and its key.
                        reset = await self.sessions.reset(
                            agent_session_key, skip_if_busy=True, skip_if_injecting=True
                        )
                        if not reset and self._cron_injecting.get(agent_session_key, 0) > 0:
                            logger.info(
                                "Cron '%s': deferring reset of %s, an injection began",
                                job.name,
                                agent_session_key,
                            )
                        else:
                            if not reset and self.sessions.is_busy(agent_session_key):
                                logger.info(
                                    "Cron '%s': not resetting %s, another turn holds it",
                                    job.name,
                                    agent_session_key,
                                )
                            if self.cron_svc is not None:
                                self.cron_svc.clear_active_session_key(job.id, agent_session_key)
                else:
                    # The step's claim failed: with no session under its key the
                    # reaper has nothing to end, so the key is retired.
                    if self.cron_svc is not None and not self.sessions.has_session(
                        agent_session_key
                    ):
                        self.cron_svc.clear_active_session_key(job.id, agent_session_key)
            if not _seq_snf_retry:
                break
            # The finally above defers its reset while sub-agents
            # are pending so a completion about to inject is not
            # torn down; honour that same deferral here. Work pending
            # before the release gave the step up there already; this
            # is work that appeared after it (a turn that took the key
            # in the gap). The step does not hold the key here and a
            # session is registered there, so the give-up leaves that
            # session and its runs alone and the reset to
            # _subagent_done (a re-run against the un-reset stale
            # binding would only hit Session not found again).
            _retry_has_pending = bool(
                self.subagent_mgr
                and await _subagent_work_pending(self.subagent_mgr, agent_session_key)
            )
            _retry_has_injecting = self._cron_injecting.get(agent_session_key, 0) > 0
            if _retry_has_pending or _retry_has_injecting:
                logger.info(
                    "Cron '%s': lost session of step %r but sub-agents "
                    "pending; deferring reset and not retrying this step",
                    job.name,
                    agent,
                )
                raise AcpError(f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_seq_snf_err}")
            # A turn that took the key after the finally's release (the
            # job's dashboard tab shares it) is not torn down for the retry.
            # A retry against the un-reset stale binding would
            # only hit Session not found again, so give the step up.
            if not await self.sessions.reset(
                agent_session_key, skip_if_busy=True
            ) and self.sessions.is_busy(agent_session_key):
                logger.info(
                    "Cron '%s': lost session of step %r but another turn "
                    "holds it; not resetting and not retrying this step",
                    job.name,
                    agent,
                )
                raise AcpError(f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_seq_snf_err}")
    _seq_note = "\n".join(f"Warning: {agent}: {note}." for agent, note in _seq_step_notes if note)
    _seq_missing = declared_mcp_note_change(f"cron:{job.id}", _seq_note, record=False)
    if _seq_missing:
        _seq_mcp_notes.insert(0, _seq_missing)

    def _seq_annotated(text: str) -> str:
        if _seq_directive_refusals:
            text = "\n\n".join([*_seq_directive_refusals, text])
        if _seq_downgraded:
            text = _annotate_model_downgrade(job, text)
        return _annotate_partial_block(text, _gate)

    _seq_reply = result_text
    result_text = _seq_annotated(
        "\n".join(_seq_mcp_notes) + "\n\n" + _seq_reply if _seq_mcp_notes else _seq_reply
    )
    # As on the single-agent site, the duplicate check carries the run's full
    # missing-server note rather than the warning printed only when that set
    # changes, and leaves out the spec notices that lead every run.
    _seq_dedup = _seq_annotated(f"{_seq_note}\n\n{_seq_reply}" if _seq_note else _seq_reply)
    rh = _result_hash(_dedup_text(_seq_dedup, _gate, empty_reply=_seq_empty_reply))
    job.set_run_result(result_text)
    declared_mcp_note_change(f"cron:{job.id}", _seq_note)
    # This path owns the same verdict as the single-agent one, so a
    # multi-agent job's failure counter moves in both directions —
    # which is what keeps auto-pause both reachable and clearable.
    _apply_gate_verdict(job, _gate)
    # The result reaches the job's tab, the bell, Slack and a channel as a
    # single-agent run's does, from the session of the agent that wrote it. No
    # context meter or turn footer goes with it: the tab runs on the job's own
    # key, which is none of the agents' sessions, and the run was several turns.
    return await self._deliver_cron_agent_result(
        job,
        _seq_reply_key,
        _seq_reply_client,
        result_text,
        rh,
        None,
        None,
        mcp_report=_seq_reply_mcp,
    )


async def _cron_run_single(
    self: GatewayOrchestrator,
    job: CronJob,
    cap: _CronCapture,
    *,
    retry: Callable[[CronJob], Awaitable[str | None]],
) -> str | None:
    """Run a single-agent message job: dispatch, retries, attribution and cleanup.

    The turn's flags stay locals of this one method, so its ``except`` and its
    ``finally`` read exactly what the dispatch set. *retry* is the fire's
    ``_cron_callback``, which the ACP-death and transient arms re-enter whole.
    """
    session_key, msg = cap.session_key, cap.msg
    cron_execution, cron_memory_store = cap.cron_execution, cap.cron_memory_store
    cron_agent, _default_substituted = cap.cron_agent, cap.default_substituted
    # True once ANY prompt has been handed to the provider this
    # invocation. The whole-callback transient retry below is only
    # safe BEFORE dispatch: after it, tools may have run, so a
    # resubmit risks duplicate side effects (in-stream transient
    # errors are stream_and_collect's own retry's job).
    _prompt_dispatched = False
    # Tell the reaper which key to target if this run hangs.
    if self.cron_svc is not None:
        self.cron_svc.register_active_session_key(job.id, session_key)
    # A stateless job's per-run transcript is tagged for the residue prune here,
    # once the fire passed its gate and admission and the key is active, so a
    # refused fire leaves no file and the prune cannot remove this one mid-run.
    # Only an agent run writes a transcript under this key; tagging a script or
    # command job would create an empty transcript on every fire.
    if (
        not job.persistent_session
        and not (job.script or job.command)
        and not agent_sequence_dispatches(cap.cron_agents)
    ):

        def tag_run_transcript() -> None:
            from kiro_crew.history import ConversationLog

            ConversationLog().update_metadata(session_key, {"cron_run": "ephemeral"})

        await asyncio.to_thread(tag_run_transcript)

    _acquired = False
    # This run's entry in the table of running Bot turns (``GET /v1/crew/bots``).
    from kiro_crew import running_bot_turns

    _bot_turn = object()
    # Set when this attempt's failure handler records the run as failed: the
    # attempt that failed it, or one whose ACP-death retry failed. Never while the
    # run is handed to a retry. The ``finally`` then stops this attempt's key's
    # sub-agent runs instead of deferring its reset to them.
    _turn_failed = False
    # Whether a re-projection left this run holding the replay gap.
    _reprojected = False
    _model_downgraded = False
    # Set when the gate verdict below already counted this run, so the
    # exception handler does not count it a second time.
    _gate_counted = False
    # The provider THIS run acquired, held for the failure handler's
    # attribution question. Captured here rather than looked up when the
    # failure is handled, because by then the runtime is gone: the
    # ACP-death arm resets the session before it retries, and the retry
    # frame's own finally resets again on unwind -- so a lookup by key
    # answers None, or worse the REPLACEMENT provider, and either one
    # reads as "this job's own fault".
    _run_provider: object | None = None
    # Post-compaction re-injection bookkeeping for the finally: consumed
    # the one-shot flag / turn landed. Stop reason captured through
    # on_complete, as on the sequential path above.
    _needs_reinjection = False
    _turn_landed = False
    _turn_stop: dict[str, str | None] = {"reason": None}
    # Whether the backend reported a completed compaction during the
    # turn's stream, which drops the session-start context.
    _turn_compaction: dict[str, bool] = {"completed": False}

    def _note_complete(ev: Any, _box: dict[str, str | None] = _turn_stop) -> None:
        _box["reason"] = str(getattr(ev, "stop_reason", "") or "")

    def _note_compaction(ev: Any, _box: dict[str, bool] = _turn_compaction) -> None:
        if getattr(ev, "text", "") == "completed":
            _box["completed"] = True

    async def _end_run_session() -> None:
        """Reset the run's released session and retire its key, unless work is pending."""
        assert self.sessions is not None
        # Defer session reset if subagents are still running,
        # queued behind the concurrency/stagger gate, or
        # mid-injection — _subagent_done will reset after the last one.
        has_pending = bool(
            self.subagent_mgr and await _subagent_work_pending(self.subagent_mgr, session_key)
        )
        has_injecting = self._cron_injecting.get(session_key, 0) > 0
        if has_pending or has_injecting:
            logger.info("Cron '%s': deferring reset, subagents pending", job.name)
            # leave the active-session registration in place so
            # the reaper can still target the ephemeral key if the deferred
            # reset hangs. _subagent_done will clear it after the real reset.
            return
        # skip_if_busy: the job's dashboard tab runs on this same
        # key, and a tab turn can take the session in the gap the
        # release opened. Declined, the reset leaves that
        # turn running instead of killing it. skip_if_injecting: a
        # completion hand-off that began after the read above is
        # seen under the reset's own lock, so the session and its
        # key are left to that delivery's deferred reset.
        reset = await self.sessions.reset(session_key, skip_if_busy=True, skip_if_injecting=True)
        if not reset and self._cron_injecting.get(session_key, 0) > 0:
            logger.info("Cron '%s': deferring reset, an injection began", job.name)
            return
        if not reset and self.sessions.is_busy(session_key):
            logger.info("Cron '%s': not resetting %s, another turn holds it", job.name, session_key)
        # reset done, or declined for a turn that is not this
        # run's → the reaper does not need this key.
        if self.cron_svc is not None:
            self.cron_svc.clear_active_session_key(job.id, session_key)

    try:
        assert self.sessions is not None
        assert self.ctx_builder is not None
        # Collapse an alias (channel-bound agent) to its real kiro mode
        # + workspace before dispatch; falls back to the raw value when
        # it is already a real mode or unset.
        # Off the loop: the workspace folder is resolved and judged on the filesystem.
        _single_kagent, _single_cwd, _single_crew = await asyncio.to_thread(
            self._resolve_cron_agent,
            cron_execution,
            cron_agent or None,
            template_namespace=_default_substituted
            or _app_job_names_bot(job, cron_agent, live.snapshot() or getattr(self, "_cfg", None)),
        )
        # A job's own project directory outranks the agent's workspace;
        # a job without one keeps the cwd resolved above.
        from kiro_crew.cron_service.fields import cron_session_cwd

        _single_cwd = await asyncio.to_thread(cron_session_cwd, job, _single_cwd)
        _dispatch_agent = _single_kagent or cron_agent or None
        # ── Missing-agent guard ──
        # A template name that resolves to no agent (renamed or uninstalled)
        # would dispatch some other agent without its tool permissions, and
        # the unattended run would stop on prompts. Fail the run with the name
        # instead. A Bot's run is resolved by identity above, so it is skipped.
        # Only a name the job itself stores is checked: an agent-less job runs the
        # floor or the configured default, which this report is not about.
        if (
            _single_kagent is None
            and _dispatch_agent
            and (job.agent_id or "").strip()
            and not job.member_id
            and not cron_execution.member_id
            and cron_execution.selection_kind != "member"
        ):
            from kiro_crew.config import live as _live
            from kiro_crew.cron_service.agent_presence import (
                cron_agent_missing,
                unavailable_cron_agent_message,
            )

            _presence_cfg = _live.snapshot() or getattr(self, "_cfg", None)
            if await asyncio.to_thread(
                cron_agent_missing, _presence_cfg, _dispatch_agent, _single_cwd
            ):
                _missing = unavailable_cron_agent_message(_dispatch_agent)
                logger.warning("Cron '%s': %s", job.name, _missing)
                job.last_status = "error"
                job.last_error = _missing
                job.record_failure()
                if self.cron_svc is not None:
                    self.cron_svc.clear_active_session_key(job.id, session_key)
                await self._alert_cron_failure(job, _missing)
                return None
        # ── Retained-session agent guard (every single-agent job) ──
        # The key is the stable f"cron:{job.id}", and the run's `finally`
        # defers the reset while sub-agents are pending, so a session can
        # outlive its fire. The claim path returns that live provider by key
        # WITHOUT comparing `agent` (session_allocation.py), so a changed agent
        # would run the new context on the old process, with its MCP servers,
        # workspace and pinned model.
        #
        # Runs for every single-agent dispatch, not only when
        # `_default_substituted`: the default can be cleared between fires, and
        # `cron update` re-points a pinned job's template
        # (`recapture_cron_template`). An unchanged agent compares equal.
        # Dispatching sequences use the pre-loop sweep above instead.
        #
        # DEFER, never reset: a retained session means sub-agent work in
        # flight. The retention is temporary (`_subagent_done` resets, and the
        # reaper targets this key). `_defer_cron_before_dispatch` counts the run
        # as neither success nor failure, and `run_never_started` keeps a
        # delete_after_run job. The active-session-key registration stays,
        # since a session really is live under this key.
        #
        # Positive evidence only: a non-empty `str` that differs from the
        # dispatch name is a mismatch; a missing reader, a non-`str` or ""
        # leaves the dispatch alone, or a silent reader would stall every
        # agent-less cron. `session.agent` stores the `agent` kwarg verbatim.
        _live_agent = self._retained_session_agent_mismatch(job, session_key, _dispatch_agent)
        if _live_agent is not None:
            logger.info(
                "Cron '%s': session retained under agent %r but this fire "
                "dispatches %r; deferring rather than reusing its runtime",
                job.name,
                _live_agent,
                _dispatch_agent or "",
            )
            _defer_cron_before_dispatch(
                job,
                f"session retained under agent {_live_agent!r} with work "
                f"pending; this fire dispatches "
                f"{_dispatch_agent or ''!r} and will not reuse it",
            )
            return None
        # After an agent change the session record a previous run left
        # under the stable key still names the template captured before,
        # and the plain bind in `_acquire_with_model_fallback` refuses
        # it. Bring the job's own record to the execution this fire binds,
        # template only; any other difference is left for that bind to
        # refuse. Done here, at the fire, so a record published late (a
        # run still in flight during the update) or one written while the
        # job was stateless is caught on the next fire, and a failed
        # write is retried by it.
        # A member's turn dispatches the agent its binding names, which a 1.0
        # capture or a job-level agent can spell differently. The record under
        # the key is what the spawn gate reads as this session's template, so
        # it names the agent this fire runs; member, store and mode stay.
        if (
            cron_execution.selection_kind == "member"
            and cron_execution.member_id
            and _single_kagent
            and _single_kagent != cron_execution.template_id
        ):
            from dataclasses import replace as _with_dispatched

            cron_execution = _with_dispatched(cron_execution, template_id=_single_kagent)
        from kiro_crew.cron_service.identity import rebind_cron_session_template

        await asyncio.to_thread(rebind_cron_session_template, session_key, cron_execution, job.name)
        # The job's own ``auto``, else the grant of the Bot that made it, read
        # against the live Profile (``owner_grant``) and re-read on every request.
        # The Bot's grant reaches only this turn's own calls: the session's stored
        # policy and a spawn's ``KIROCREW_APPROVAL_MODE`` keep the job's own mode,
        # so no child holds a grant the Bot's Profile could not take back.
        # shortcut: a spawn_run child of a Bot-granted job asks; carry the grant to
        # children once the Profile change can revoke a cron session's policy.
        from kiro_crew.cron_service.owner_grant import fire_approval_mode

        _fire_execution = cron_execution

        def _fire_mode() -> str:
            return fire_approval_mode(
                job, _fire_execution, live.snapshot() or getattr(self, "_cfg", None)
            )

        _single_mode = _fire_mode()
        (
            client,
            is_new,
            _resumed,
            _model_downgraded,
            _single_token,
        ) = await self._acquire_with_model_fallback(
            job, cron_execution, session_key, _dispatch_agent, _single_cwd, _single_crew
        )
        _acquired = True
        _released = getattr(job, "_cron_released_session", None)
        if _released is not None and _released[0] == session_key:
            # A backoff re-run on the session a transient error released before
            # its prompt went out: a first turn that never went out is still this
            # run's to send, with the session-start context.
            job._cron_released_session = None  # type: ignore[attr-defined]
            if _released[1] and not is_new:
                is_new, _resumed = True, _released[2]
        # The run holds its session: the Bot list reads this run as the Bot's the
        # fire captured, also where that Bot's schedule runs on its worker.
        running_bot_turns.begin_scheduled(_bot_turn, cap.bot_member_id)
        _run_provider = client
        # A KAS batch that auto-approves what a PreToolUse hook now covers is reset
        # and claimed again under the replay gap, which the ``finally`` closes after
        # the release. The fence reads the token the acquire minted the instant its
        # claim returned (before the rebind await), never the live session. A cron
        # turn reads no Stop count before its prompt, so a Stop before its stream is
        # not honoured, with or without this reset.
        from kiro_crew.agent_sdk.spec_hooks import (
            reproject_unattended_claim,
            running_agent,
        )

        async def _reclaim() -> tuple[tuple[Any, bool, bool], Any]:
            nonlocal _model_downgraded, _run_provider
            got, fresh, resumed, downgraded, tok = await self._acquire_with_model_fallback(
                job, cron_execution, session_key, _dispatch_agent, _single_cwd, _single_crew
            )
            _model_downgraded = _model_downgraded or downgraded
            _run_provider = got
            return (got, fresh, resumed), tok.entry

        # A batch a person's turn projected with folder hooks is re-projected for
        # this turn, never while work is pending on its key: a scheduled fire
        # defers then, and a manual Run (never deferred) runs as projected, with
        # no kind reset; ordinary hook staleness still re-projects either.
        from kiro_crew.agent_sdk.kas_project_hooks import scheduled_turn_reprojects

        _single_agent = running_agent(client, _dispatch_agent or "")
        if await self._cron_batch_kind_defers(job, session_key, client, reprojected=False):
            return None
        _kind_reset = not (
            scheduled_turn_reprojects(client) and await self._cron_key_work_pending(session_key)
        )
        _reprojection = await reproject_unattended_claim(
            self.sessions,
            session_key,
            _single_agent,
            (client, is_new, _resumed),
            _reclaim,
            _single_token,
            scheduled=_kind_reset,
        )
        client, is_new, _resumed = _reprojection.claimed
        _reprojected = _reprojection.reprojected
        if _reprojection.superseded:
            # A hard Stop replaced the session with a successor another turn
            # owns during the staleness probe: abandon this run, do not stream
            # on the popped session. The finally releases and closes the gap.
            logger.info("Cron '%s': session replaced during re-projection; abandoning", job.name)
            _defer_cron_before_dispatch(
                job, "the session was replaced by a Stop before this run started"
            )
            return None
        if await self._cron_batch_kind_defers(job, session_key, client, reprojected=True):
            return None
        # The job's tab reads this lease as running, and with surface_channel_sessions
        # off no reconcile pass pushes the start.
        if self.dashboard_state is not None:
            self.dashboard_state.push_slots_update()
        # Same identity publish as the sequential site above — the
        # single-agent cron turn must publish its pidfile mapping or
        # spawn_run's parent resolution has no source to walk to.
        await publish_turn_identity(self.sessions, session_key)
        if job.persistent_session:
            # The job's crew log, as on the sequence site; its tab name is also the
            # slot a dashboard turn in the job's tab records. A stateless run's key is
            # new on every fire and its reset unit is never collected, so it opens none.
            open_turn_crew_log(
                client,
                session_key=session_key,
                agent=_dispatch_agent or "",
                resumed=_resumed,
                slot=_normalize_slot_key(cron_tab_name(session_key)),
            )
        if is_new:
            # Unattended: hold the first prompt (bounded) for the agent spec's
            # MCP servers, which nobody can reconnect by hand in this run.
            await wait_for_declared_mcp(client, UNATTENDED_MCP_WAIT_SECS)
        # Skill triggers read the job's own prompt: the acknowledged-items list
        # below is Kiro Crew's text, so its words must not load or veto a skill.
        trigger_text = msg
        if job.acked_items:
            msg += (
                "\n\n[User has seen and acknowledged ALL of the following — "
                "do NOT repeat the same content]\n" + "\n".join(f"- {a}" for a in job.acked_items)
            )
        _provider = self._cfg.agent.provider if hasattr(self, "_cfg") else "acp"
        # A compaction drops session-start context. Read-and-clear the
        # one-shot flag so this turn re-injects it exactly once; the
        # finally re-arms it if the turn never lands.
        _needs_reinjection = consume_reinjection(self.sessions, session_key)
        # Off-loop: build_message embeds the episodic query.
        full_message, _ = await run_in_embed_pool(
            self.ctx_builder.build_message,
            msg,
            is_new,
            session_key,
            interactive=False,
            # The execution template, as dispatched (see the sequence site).
            agent=_dispatch_agent,
            memory_store=cron_memory_store or None,
            execution_context=cron_execution,
            context_provider=client,
            resumed=_resumed,
            needs_reinjection=_needs_reinjection,
            provider_type=_provider,
            minimal_context=job.minimal_context,
            # The previous run's result, framed as data, ahead of the request.
            request_prefix_context=cap.prior_result or None,
            skill_trigger_text=trigger_text,
        )
        # The agent spec's own hooks on a backend that never runs them (KAS), as
        # on the sequence site: AgentSpawn and UserPromptSubmit on the job's own
        # prompt, PreToolUse on each permission request, Stop once the turn lands.
        from kiro_crew.apps.own_agent_tools import app_run_of
        from kiro_crew.cron_service.turn_hooks import CronTurnHooks
        from kiro_crew.messaging.script_hooks import with_hook_context

        _hook_turn = await CronTurnHooks.prepare(
            client,
            _dispatch_agent or "",
            session_key,
            trigger_text,
            fresh_session=is_new and not _resumed,
        )
        full_message = await with_hook_context(full_message, await _hook_turn.prompt_context())

        # Wall clock for the cron agent turn — see the sequential site
        # above. acp reports no duration, so this is the row's fallback.
        _turn_t0 = time.monotonic()
        _gate = _GateTally()
        _directive_refusals: list[str] = []
        _prompt_dispatched = True
        result_text, _carried_credits = await _cron_stream_with_posttoken_resume(
            client,
            full_message,
            job_name=job.name,
            directive_refusals=_directive_refusals,
            on_resume=lambda: settle_turn(self.sessions, session_key),
            # The gate resolves this session's governance profile, as it does
            # for a chat turn, and refuses when it cannot evaluate. The agent is
            # the job's alias or the member it selected (captured before a
            # crewmate's worker swap), as on the sequence site; cron_agent is
            # the template it dispatches.
            session_key=session_key,
            agent=cap.gate_agent or "",
            app_run=app_run_of(job, client),
            unattended=True,
            approval_policy=(
                ToolApprovalPolicy.AUTO_APPROVE
                if _single_mode == "auto"
                else ToolApprovalPolicy.HOOK_BASED
            ),
            hooks=self.ctx_builder.hooks,
            # The job names the call it waits on, so its deadline can say so.
            # The job name ends the requester line, as on the sequence site.
            on_tool_approval=approval_wait_marker(
                job,
                # ``auto`` is re-checked per request: a mid-turn deny asks instead.
                (
                    auto_job_approver(
                        self._interactive_approval(
                            "cron",
                            requester=f"cron job {job.id}"
                            + (f", agent {cap.gate_agent}" if cap.gate_agent else "")
                            + f": {job.name}",
                            on_host_decision=cancelled_wait_raises,
                        ),
                        holds=lambda: _fire_mode() == "auto",
                    )
                    if _single_mode == "auto"
                    else self._interactive_approval(
                        "cron",
                        requester=f"cron job {job.id}"
                        + (f", agent {cap.gate_agent}" if cap.gate_agent else "")
                        + f": {job.name}",
                        on_host_decision=cancelled_wait_raises,
                    )
                ),
            ),
            on_tool_gate=_gate.note,
            on_complete=_note_complete,
            on_compaction=_note_compaction,
            fallback_models=configured_fallback_chain(),
            spec_hooks=_hook_turn,
        )

        # The prompt reached the model and the turn completed, so the
        # finally must NOT restore the re-injection flag -- only for a
        # succeeded stop reason.
        _turn_landed = stop_reason_landed(_turn_stop["reason"])
        if _turn_landed:
            # This turn's release confirms what it received inline; a turn the
            # deadline, a stop or a reap ends first never gets here.
            note_turn_landed(self.sessions, session_key)
            # Per-interaction telemetry, as every landed-turn engine reports it.
            record_interaction_event(client, session_key, "cron")
            await _hook_turn.stop(result_text)

        # Recorded, not inferred from the text: the dedup hash below
        # swaps the placeholder for its count-free twin only when the
        # placeholder was substituted here, never over model prose.
        _empty_reply = not result_text
        if _empty_reply:
            result_text = _gate.empty_reply_placeholder()

        if _model_downgraded:
            result_text = _annotate_model_downgrade(job, result_text)
        result_text = _annotate_model_fallback(
            result_text, client, stop_reason=_turn_stop["reason"]
        )
        if _directive_refusals:
            result_text = "\n\n".join([*_directive_refusals, result_text])
        # Before set_run_result and the dedup hash below, so the stored
        # result, the slot, the bell and every transport carry the
        # refusal, and a run that lost a call never hashes equal to
        # one that did not.
        result_text = _annotate_partial_block(result_text, _gate)
        # The spec notices for this run's session, as a dashboard chat says them.
        # The same notices lead every run, so the dedup key is taken without them.
        # The MCP warning prints only when its set changes, so the key carries
        # the run's full missing-server note instead: the same answer with the
        # same missing set is still a duplicate, and a changed set is posted.
        _mcp_note = declared_mcp_not_ready_note(client)
        _dedup_source = f"{_mcp_note}\n\n{result_text}" if _mcp_note else result_text
        # Keyed on the job, not the session: a stateless job's key changes every fire.
        _missing = declared_mcp_note_change(f"cron:{job.id}", _mcp_note)
        if _missing:
            result_text = f"Warning: {_missing}.\n\n{result_text}"
        _notices = _hook_turn.notices()
        if _notices:
            result_text = f"{_notices}\n\n{result_text}"

        job.set_run_result(result_text)

        # Context-meter reading for the dashboard slot, captured NOW:
        # the finally block below resets this session, so the open
        # path can never read the provider live. Routed through
        # broadcast_context_usage by inject_cron_result_to_dashboard.
        _ctx_reading = context_meter_reading(client)

        # ── Per-turn usage row: attribute background spend. ──
        # Best-effort; must never fail the cron turn.
        # The same usage feeds the result row's footer (meta.turn_stats).
        _turn_stats: dict[str, Any] | None = None
        try:

            _used, _window = read_context_tokens(client)
            _turn_usage = provider_last_turn_usage(client)
            if _carried_credits:
                # See the sequential site above: bill the interrupted
                # prompt's snapshotted credits alongside the
                # continuation's on a resumed turn.
                _turn_usage.credits += _carried_credits
            _turn_stats = turn_stats_meta(
                int(_turn_usage.duration_ms or (time.monotonic() - _turn_t0) * 1000),
                float(_turn_usage.credits or 0.0),
                float(_turn_usage.cost_usd or 0.0),
                read_turn_model(client),
            )
            await persist_token_record_async(
                session_key,
                # Blank on a downgrade or an active fallback — see the
                # sequential site above / provider_fallback_active. A
                # half-applied pair pin bills the bare model that ran, and an
                # engine fallback the model it moved to.
                (
                    ""
                    if (_model_downgraded or provider_fallback_active(client))
                    else engine_attributed_model(
                        (job.model and provider_model_pin_partial(client)) or job.model or "",
                        client,
                    )
                ),
                _turn_usage,
                provider=_provider,
                surface="cron",
                agent=read_effective_agent(client) or cron_agent or "",
                context_used=_used,
                context_window=_window,
                elapsed_ms=int((time.monotonic() - _turn_t0) * 1000),
                model_source=client,
                trigger="cron",
            )
        except Exception:
            logger.debug("usage row (cron) persist failed", exc_info=True)

        # ── Error deduplication ──
        # Suppress repeated identical results to avoid spam. This is
        # delivery-agnostic in both directions: the anchor it reads is
        # advanced by _record_cron_delivery on EVERY confirmed surface,
        # so the early return below suppresses the channel post too,
        # not only Slack's. Deliberate for a channel-delivered cron:
        # identical output is equally noisy in a Telegram chat, and the
        # 24h reminder plus the "same result N times in a row" caption
        # are what keep a persistently-identical job from going
        # unnoticed. An empty reply is hashed over its count-free
        # placeholder: the approved-call count the user sees is per-run,
        # and a key that moves with it never suppresses.
        rh = _result_hash(_dedup_text(_dedup_source, _gate, empty_reply=_empty_reply))

        _gate_counted = _apply_gate_verdict(job, _gate)

        # Session cleanup happens in finally block
        return await self._deliver_cron_agent_result(
            job, session_key, client, result_text, rh, _ctx_reading, _turn_stats
        )
    except Exception as exc:
        if isinstance(exc, SessionClosingError) and not _prompt_dispatched:
            logger.info(
                "Cron '%s': gateway admission closed before dispatch, deferring",
                job.name,
            )
            _defer_cron_before_dispatch(job, "gateway admission is closed")
            return None
        # Attempt one retry for ACP process death before any dedup / alert.
        exc_msg = str(exc).lower()
        # Set once the ACP retry below enters its attempt. If that
        # attempt fails it may have dispatched, so the transient ladder
        # must not run again. A failed reset leaves it unset.
        _acp_retry_attempted = False
        _retry_exc_for_auth: Exception | None = None  # set when the retry ran and failed
        if (
            # Match the death by type: the pipe-broken raise sites in
            # acp/client.py word it "pipe broken", which no substring
            # below covers. The typed arm is held to before dispatch,
            # where no tool can have run yet. Once the retry attempt
            # has started, this frame skips its transient ladder, so
            # no prompt is sent again after that attempt.
            # The substrings keep their old reach.
            (
                (isinstance(exc, AcpProcessDied) and not _prompt_dispatched)
                or (
                    isinstance(exc, AcpError)
                    and ("not running" in exc_msg or "process exited" in exc_msg)
                )
                # A live backend that lost the session under the mapped
                # id: the reset keeps the session-map entry, so the
                # retry's claim re-loads the SAME id on a fresh runtime.
                # Not after a tool ran: the retry re-sends the prompt.
                or (acp_error_is_session_not_found(exc) and not acp_error_after_tool_activity(exc))
            )
            and not getattr(job, "_acp_retried", False)
            and self.sessions is not None
        ):
            logger.warning(
                "Cron '%s': %s, resetting session and retrying",
                job.name,
                (
                    "backend lost the session"
                    if acp_error_is_session_not_found(exc)
                    else "ACP process died"
                ),
            )
            job._acp_retried = True  # type: ignore[attr-defined]
            try:
                if _acquired:
                    self.sessions.release(session_key)
                    _acquired = False
                await self.sessions.reset(session_key)
                # The reset destroyed the live session that carried the
                # consumed re-injection flag, and the retry starts the
                # replacement cold (session-start context comes with a
                # fresh session). Hand the bookkeeping to the retry, as
                # the transient arm does, or the finally below would
                # re-arm the REPLACEMENT after the retry lands and keeps
                # it (deferred reset for pending sub-agents) -- one
                # duplicated re-injection on its next turn. A compaction
                # the destroyed session reported goes with it.
                _needs_reinjection = False
                _turn_compaction["completed"] = False
                _acp_retry_attempted = True
                # On this run's own key: ``_cron_capture`` would mint a stateless
                # job a fresh one, and leave this key registered.
                job._cron_retry_session_key = session_key  # type: ignore[attr-defined]
                return await retry(job)
            except Exception as _retry_exc:
                # Keep the retry's exception for the auth-expiry decision only
                # (``_cron_auth_expiry`` below). The outer raise stays bare so the
                # original process-death exception is reported and stored, and
                # the transient-retry ladder can still read it.
                if _acp_retry_attempted:
                    _retry_exc_for_auth = _retry_exc
            finally:
                job._acp_retried = False  # type: ignore[attr-defined]
                job._cron_retry_session_key = None  # type: ignore[attr-defined]
        # ── Transient backend errors: retry the whole callback with ──
        # backoff instead of counting a failure. stream_and_collect's
        # in-stream retry only covers errors raised INSIDE the prompt
        # stream; a throttle/5xx during session acquire, client
        # creation, or context assembly propagates here, and without
        # this branch would go straight to record_failure(), marching
        # consecutive_failures toward auto-pause (threshold 5) on pure
        # infrastructure weather -- five throttled wakes silently
        # auto-pausing a healthy perpetual agent. The subagent path
        # retries these 3x with backoff; the cron path carries the same
        # semantics.
        #
        # Guarded by the same recursion marker pattern as the ACP
        # retry: the attempt counter lives on the job for the duration
        # of the outermost invocation only, and the recursive call
        # re-enters the full callback so a retry that succeeds runs
        # the complete delivery path.
        if acp_error_is_transient(exc) and not _prompt_dispatched and not _acp_retry_attempted:
            _t_attempt = getattr(job, "_transient_attempts", 0)
            if _t_attempt < _CRON_TRANSIENT_RETRIES:
                job._transient_attempts = _t_attempt + 1  # type: ignore[attr-defined]
                _delay = transient_retry_delay(_t_attempt + 1)
                logger.warning(
                    "Cron '%s': transient backend error (attempt %d/%d), " "retrying in %.1fs: %s",
                    job.name,
                    _t_attempt + 1,
                    _CRON_TRANSIENT_RETRIES,
                    _delay,
                    exc,
                )
                # The callback only INCREMENTS `_transient_attempts`
                # (above). Reading it into the persisted telemetry and
                # clearing it for the next run both belong to
                # `CronService._execute`, which owns every other
                # per-run stamp (`last_run_ts` first among them): a
                # write from inside this frame would land BEFORE that
                # method stamps this run's `last_run_ts`, binding the
                # count to the previous run. Its read-and-clear is in a
                # `finally`, so a wake-budget cancellation landing in
                # this sleep cannot strand the just-consumed attempt on
                # the in-memory job either.
                try:
                    if _acquired and self.sessions is not None:
                        self.sessions.release(session_key)
                        _acquired = False
                        # Released live, without a reset: the re-run's claim takes
                        # it back (and its unsent first turn), or the finally of a
                        # frame no re-run claimed it for ends it.
                        job._cron_released_session = (  # type: ignore[attr-defined]
                            session_key,
                            is_new,
                            _resumed,
                        )
                except Exception:
                    logger.debug("release before transient retry failed", exc_info=True)
                # The retry re-enters this callback on the SAME live
                # session (no reset on this arm), so give it back the
                # re-injection this attempt consumed and never delivered
                # -- and hand the bookkeeping to the retry, or the
                # finally below would re-arm a second time after it lands.
                rearm_reinjection(
                    self.sessions,
                    session_key,
                    consumed=_needs_reinjection,
                    landed=_turn_landed,
                )
                # Same reason, for the build-time skill-body dedup: this
                # attempt recorded its injected bodies as sent, but a
                # transient error discarded the prompt before it landed
                # (_turn_landed is False on this arm). Without the
                # rollback the retry's build sees them already-sent and
                # demotes to a pointer, so the body never reaches the
                # window for a run that otherwise succeeds -- the skill
                # is lost for that run. Roll back so the retry re-injects
                # full bodies, and hand the settle to the retry (the
                # finally below would otherwise settle a second time).
                rollback_skill_bodies(self.ctx_builder, session_key, landed=_turn_landed)
                _needs_reinjection = False
                await asyncio.sleep(_delay)
                # On this run's own key, as the ACP arm above.
                job._cron_retry_session_key = session_key  # type: ignore[attr-defined]
                try:
                    return await retry(job)
                finally:
                    job._cron_retry_session_key = None  # type: ignore[attr-defined]
            # Retries exhausted — fall through to dedup + alert +
            # record_failure: a persistent outage should still count.
        logger.exception("Cron job '%s' failed", job.name)
        # The run has failed for good. A frame whose ACP retry failed stops the
        # runs of its key too: the retry ran on this same key
        # (``_cron_retry_session_key``) and may have failed before its turn.
        _turn_failed = True
        # During an in-flight ACP retry (inner recursive _cron_callback
        # call), suppress all notify/slack/dedup work — the outer
        # invocation is authoritative and will handle notification
        # for the retry's final failure. Without this guard, the
        # inner call emits its own dashboard notify + Slack alert
        # and advances dedup state, duplicating the outer handler.
        if getattr(job, "_acp_retried", False):
            raise
        # Classify from the retry's exception when the ACP retry ran and failed,
        # since that is what ended the turn; else from the original one.
        _exc_for_auth = _retry_exc_for_auth if _retry_exc_for_auth is not None else exc
        # From typed data only (``acp_error_needs_sign_in``), never the error's text.
        _auth_expiry = _cron_auth_expiry(job, _exc_for_auth)
        _job_owns_failure, _hand_over_streak = _cron_failure_attribution(job, _run_provider)
        await self._cron_single_failure(
            job,
            exc,
            session_key,
            _gate_counted,
            _job_owns_failure,
            _hand_over_streak,
            _auth_expiry=_auth_expiry,
        )
        raise
    finally:
        running_bot_turns.end(_bot_turn)  # first, so nothing below can skip it; never raises
        assert self.sessions is not None
        # Before the reset below: a turn that consumed the post-compaction
        # flag but never landed, or whose backend compacted the session,
        # sets the flag so a session that survives (deferred reset)
        # re-injects on its next turn.
        rearm_reinjection(
            self.sessions,
            session_key,
            consumed=_needs_reinjection,
            landed=_turn_landed,
            compacted=_turn_compaction["completed"],
        )
        rollback_skill_bodies(self.ctx_builder, session_key, landed=_turn_landed)
        if _acquired:
            try:
                # A failed run ends its conversation first: a completion that reset
                # wakes must not retire the key while the reset still tears its
                # process down, or the reaper would lose that process.
                if _turn_failed:
                    await _end_failed_cron_turn(self.sessions, session_key)
            finally:
                # Owed even when the run is cancelled while that reset waits: a
                # permit left held would lock the session against every later turn.
                # The run is done with its key: the last sub-agent's cleanup may
                # retire it before the run's claim is released.
                _finish_key = getattr(self.cron_svc, "finish_session_key", None)
                if callable(_finish_key):
                    _finish_key(job.id, session_key)
                self.sessions.release(session_key)
                if _reprojected:
                    # After the release, as the shared channel pipeline closes its own.
                    from kiro_crew.agent_sdk.spec_hooks import close_reprojection_gap

                    close_reprojection_gap(self.sessions, session_key)
            if _turn_failed:
                # The failed run stopped its key's runs above, so nothing is left to
                # defer to and the reaper needs no key of it.
                if self.cron_svc is not None:
                    self.cron_svc.clear_active_session_key(job.id, session_key)
            else:
                await _end_run_session()
        else:
            _released = getattr(job, "_cron_released_session", None)
            _own_released = _released is not None and _released[0] == session_key
            try:
                # This attempt holds no key here: it failed before it acquired one,
                # or handed its key to a retry. A failed one stops the key's runs
                # when no session is left under it; a session the transient arm
                # released and no re-run claimed is ended below instead.
                if _turn_failed and not _own_released:
                    await _end_failed_cron_turn(self.sessions, session_key)
            finally:
                if _reprojected:
                    # A retry arm released early; the gap ends with this run too,
                    # even when the run is cancelled while its cleanup waits.
                    from kiro_crew.agent_sdk.spec_hooks import close_reprojection_gap

                    close_reprojection_gap(self.sessions, session_key)
            if _own_released:
                # The transient arm released this key's session and no re-run
                # claimed it (a deadline in the backoff, a failed re-claim, a
                # re-run that stopped first): it is this run's to end.
                job._cron_released_session = None  # type: ignore[attr-defined]
                await _end_run_session()
            # The claim failed, or a retry arm handed the key on: with no session
            # under it the reaper has nothing to end, so the key is retired. That
            # covers runs the failed attempt stopped above, which deliver no
            # completion that would retire it.
            elif self.cron_svc is not None and not self.sessions.has_session(session_key):
                self.cron_svc.clear_active_session_key(job.id, session_key)
        # A reset that took the lease away (a cancel, a reap) absorbs the release
        # above, and the release observer never sees an absorbed one.
        if self.dashboard_state is not None:
            self.dashboard_state.push_slots_update()
