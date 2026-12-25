"""Run an agent-sequence message cron job, one step after another.

Each step is a turn of its own agent on that agent's session key, and its re-run,
backoff and cleanup stay in the run's one method, so the flags the run's failure
handler reads stay plain locals of that method. One agent runs in
:mod:`kiro_crew.slack.gateway_runtime.cron_turn`.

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
        _CRON_STEP_NOT_REPLAYED_TEXT,
        _CRON_STEP_SESSION_IN_USE_TEXT,
        _CRON_TRANSIENT_RETRIES,
        SESSION_NOT_FOUND_GIVE_UP_TEXT,
        SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
        UNATTENDED_MCP_WAIT_SECS,
        AcpError,
        Any,
        CronJob,
        GatewayOrchestrator,
        SessionClosingError,
        ToolApprovalPolicy,
        _annotate_model_downgrade,
        _annotate_model_fallback,
        _annotate_partial_block,
        _app_job_names_bot,
        _apply_gate_verdict,
        _apply_stopped_early_verdict,
        _cron_auth_expiry,
        _cron_end_run_session,
        _cron_failure_attribution,
        _cron_note_released_session,
        _cron_quiet_end,
        _cron_reclaimed_first_turn,
        _cron_stopped_early,
        _cron_stream_with_posttoken_resume,
        _cron_turn_backs_off,
        _cron_turn_closing_defers,
        _cron_turn_reloads,
        _cron_unclaimed_released_key,
        _CronCapture,
        _dedup_text,
        _defer_cron_before_dispatch,
        _end_failed_cron_turn,
        _GateTally,
        _normalize_slot_key,
        _record_delivered_success,
        _result_hash,
        _subagent_work_pending,
        acp_error_after_tool_activity,
        acp_error_is_session_not_found,
        approval_wait_marker,
        auto_job_approver,
        cancelled_wait_raises,
        configured_fallback_chain,
        consume_reinjection,
        cron_sequence_step_keys,
        cron_tab_name,
        current_job,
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
        reads_job_holds,
        rearm_reinjection,
        record_interaction_event,
        reinjection_landed,
        rollback_skill_bodies,
        run_in_embed_pool,
        settle_turn,
        stop_reason_landed,
        transient_retry_delay,
        wait_for_declared_mcp,
    )


async def _cron_run_sequence(
    self: GatewayOrchestrator, job: CronJob, cap: _CronCapture
) -> str | None:
    """Run an agent-sequence message job, one step after another.

    Each step runs on its own session key (``cron_sequence_step_keys``: stable for a
    persistent job, fresh on every run for a stateless one) and hands back,
    releases and resets that key in its own ``finally``. A failed step is retried
    or the run deferred by the single-agent site's rules (``cron_dispatch``), and a
    run that still fails is alerted and charged by ``_cron_single_failure`` before
    the error propagates, as a single-agent run is. A step that fails the run for
    good stops its key's sub-agent runs in its own ``finally`` instead of deferring
    its reset to them (``_end_failed_cron_turn``). A session a step's backoff
    released and no re-run claimed is ended by the run's own ``finally``.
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

    # For the run's failure handler, which the single-agent site shares: whether a
    # step ran or the failing attempt's prompt went out, the failing step and its
    # provider, whether the gate verdict counted this run, the errors to report
    # and read a sign-in expiry from, and the error a failed re-run ended with.
    _seq_steps_ran = False
    _seq_dispatched = False
    _seq_failing_agent, _seq_failing_key = "", f"cron:{job.id}"
    _seq_failing_provider: object | None = None
    _seq_gate_counted = False
    _seq_reported_exc: Exception | None = None
    _seq_exc_for_auth: Exception | None = None
    _seq_rerun_exc: Exception | None = None
    # The step key whose session a backoff last released for its re-run, which the
    # run's ``finally`` ends when no re-run claimed it.
    _seq_released_key: str | None = None
    # The deny-rule refusals this run has not told the owner about yet.
    _deny_hits: list[tuple[str, str, bool]] = []
    # The scheduler's current record of the job, so a switch off Trust asks at the next
    # call, here and in what a step starts.
    from kiro_crew.cron_service import run_mode as _run_mode

    _run_mode_now = _run_mode.JobMode(
        self.cron_svc,
        job,
        lambda of: effective_job_approval_mode(getattr(of, "approval_mode", "")),
    )

    try:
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
            # The directory of the captured job version, which its waivers are for.
            _seq_cwd = await asyncio.to_thread(cron_session_cwd, cap.deny_view or job, _seq_cwd)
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
                logger.warning(
                    "Cron '%s' (%s): sequence step %r session retained under agent %r "
                    "but this fire resolves it to %r; deferring the whole sequence "
                    "rather than reusing its runtime",
                    job.name,
                    job.id,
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
        # The MCP servers every step called, recorded once the result is stored.
        from kiro_crew.cron_service.mcp_check import listed_server_aliases

        _seq_listed_at_start = await listed_server_aliases()
        _seq_servers_called: set[str] = set()
        # Run-scoped for the same reason: a refused person-only directive.
        _seq_directive_refusals: list[str] = []
        _seq_downgraded = False
        # Why the step that ended the run stopped early, once one did.
        _seq_stopped = ""
        # Run-scoped: a sequence where one agent got a tool through has
        # done work, even if a later agent was blocked outright.
        _gate = _GateTally()
        _gate.deny_hits = _deny_hits
        # The deny rules the owner allowed for this job, for every step of this run.
        from kiro_crew.dashboard import cron_deny_allow

        # The bell is told as each refusal is recorded; the calls after the run
        # tell the whole set again (the same keyed note) and post the channel line.
        _gate.on_deny_hit_noted = lambda hit: cron_deny_allow.tell_refused_later(
            self, job, [hit], channel=False
        )
        _deny_waivers = await asyncio.to_thread(cron_deny_allow.run_waivers, cap.deny_view)
        # The run's result is the last agent's reply: whether that reply was empty
        # (for the duplicate check, as on the single-agent site), the session and
        # client that wrote it, which deliver it, and that session's MCP report,
        # read before the step's own reset clears it.
        _seq_empty_reply = False
        # The directive tools the last agent's turn completed (``_cron_quiet_end``).
        _seq_reply_directives: set[str] = set()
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
            # A failed step runs again by the single-agent site's rules (``_cron_turn_reloads``,
            # ``_cron_turn_backs_off``): once on a fresh runtime that session/loads the same id,
            # or after a backoff within the run's budget, and only this step. A failed re-run is
            # attributed to the runtime that died, not the replacement with no death on record.
            _seq_reload_cause: Exception | None = None
            _seq_reload_provider: object | None = None
            while True:
                # "reload" or "backoff" once this attempt failed and runs again.
                _seq_retry = ""
                # What a reset that prepared this attempt's reload raised.
                _seq_reset_exc: Exception | None = None
                # Set when this attempt fails the run for good (every raise in its
                # ``except``, never a reload or backoff): the finally then stops the
                # key's sub-agent runs instead of deferring its reset to them.
                _seq_failed = False
                # Whether this attempt's prompt went out (the single-agent site's
                # ``_prompt_dispatched``): after it, a re-run could repeat a tool.
                _seq_dispatched = False
                agent = step.alias
                agent_session_key = step.session_key
                _seq_failing_agent, _seq_failing_key = agent, agent_session_key
                _seq_failing_provider = None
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
                # Whether a re-projection left this step holding the replay gap.
                _seq_reprojected = False
                # Post-compaction re-injection bookkeeping for the finally:
                # consumed the one-shot flag / turn landed. The stream
                # returns text only, so the completion's stop reason is
                # captured through on_complete (last completion wins: a
                # post-token resume's continuation is the turn that ended).
                _seq_reinjection = False
                _seq_landed = False
                # Whether its context is in the conversation, which a capped
                # turn also counts as (``reinjection_landed``); the re-arm reads it.
                _seq_copy_landed = False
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
                    # Whether this step's session runs in its asked-for cwd and environment.
                    _seq_cwd_ok = await asyncio.to_thread(
                        cron_deny_allow.session_launch_ok, client, step.cwd, job, bool(is_new)
                    )
                    _acq = True
                    _seq_failing_provider = client
                    # As on the single-agent site: a backoff re-run on the session this
                    # step released before its prompt went out still sends its first turn.
                    is_new, _resumed = _cron_reclaimed_first_turn(
                        job, agent_session_key, is_new, _resumed
                    )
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
                        nonlocal _seq_downgraded, _seq_failing_provider, _seq_cwd_ok
                        got, fresh, resumed, downgraded, tok = (
                            await self._acquire_with_model_fallback(
                                job,
                                cron_execution,
                                _step.session_key,
                                _step.dispatch_agent,
                                _step.cwd,
                                _step.crew,
                                execution=_execution,
                                replace_execution=True,
                            )
                        )
                        _seq_downgraded = _seq_downgraded or downgraded
                        _seq_failing_provider = got
                        # The waiver follows the runtime the step runs on: the reclaimed one.
                        _seq_cwd_ok = await asyncio.to_thread(
                            cron_deny_allow.session_launch_ok, got, _step.cwd, job, bool(fresh)
                        )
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
                    from kiro_crew.cron_service.identity import cron_acked_items_context

                    # The previous run's result and the results the user
                    # acknowledged, both framed as data, ahead of the request.
                    _seq_prefix = cap.prior_result + cron_acked_items_context(job)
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
                        request_prefix_context=_seq_prefix or None,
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
                    _seq_dispatched = True
                    _seq_directives: set[str] = set()
                    # The browser tool's own card and what this step starts ask the mode.
                    _run_mode.begin(agent_session_key, _run_mode_now)
                    result_text, _carried_credits = await _cron_stream_with_posttoken_resume(
                        client,
                        full_message,
                        job_name=job.name,
                        directive_refusals=_seq_directive_refusals,
                        directives_completed=_seq_directives,
                        mcp_servers_called=_seq_servers_called,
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
                                    ),
                                    holds=lambda: _run_mode_now() == "auto",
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
                        # Held as the prompt was taken; withdrawn per request, never added.
                        trust_reads=(
                            (lambda: reads_job_holds(current_job(self.cron_svc, job)))
                            if cap.reads_at_capture
                            else None
                        ),
                        on_complete=_seq_note_complete,
                        on_compaction=_seq_note_compaction,
                        fallback_models=configured_fallback_chain(),
                        spec_hooks=_seq_hooks,
                        deny_waivers=(
                            cron_deny_allow.turn_waivers(_deny_waivers, cap.deny_view, job)
                            if _seq_cwd_ok
                            else frozenset()
                        ),
                        on_deny_hit=_gate.note_deny_hit,
                    )
                    # The prompt reached the model and the turn completed, so
                    # the finally must NOT restore the re-injection flag --
                    # only for a succeeded stop reason.
                    _seq_landed = stop_reason_landed(_seq_stop["reason"])
                    _seq_copy_landed = reinjection_landed(_seq_stop["reason"])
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
                    _seq_reply_directives = _seq_directives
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
                    # A step the engine stopped early is a failed step: no later
                    # step runs, and the run is recorded as stopped early below.
                    _seq_stopped = _cron_stopped_early(
                        _seq_stop["reason"],
                        teardown=(
                            self.cron_svc.run_teardown(job.id) if self.cron_svc is not None else ""
                        ),
                    )
                    if _seq_stopped:
                        _seq_stopped = f"Sequence step {agent!r}: {_seq_stopped}"
                except Exception as _seq_exc:
                    # As on the single-agent site, a step whose run the reaper or a
                    # Cancel took is not run again: their kill is what made it raise.
                    _seq_torn_down = self.cron_svc is not None and self.cron_svc.run_teardown(
                        job.id
                    ) in ("cancelled", "reaped")
                    # Until a reload or a backoff below takes the step back. A closing
                    # gateway that refused the run before any of its prompts went out
                    # defers the run instead (the run's own handler asks the same
                    # question), and a deferred run has not failed.
                    _seq_failed = not _cron_turn_closing_defers(
                        _seq_exc, prompt_dispatched=_seq_steps_ran or _seq_dispatched
                    )
                    if (
                        not _seq_torn_down
                        and _seq_reload_cause is None
                        and _cron_turn_reloads(_seq_exc, prompt_dispatched=_seq_dispatched)
                    ):
                        if acp_error_after_tool_activity(_seq_exc):
                            # Unlike the single-agent site, which re-runs on the
                            # process's words at any point: a step whose tools ran is
                            # never run again, as a lost session's is not.
                            _seq_exc_for_auth = _seq_exc
                            raise AcpError(
                                f"{_CRON_STEP_NOT_REPLAYED_TEXT} {_seq_exc}"
                            ) from _seq_exc
                        # Spawning a sub-agent is tool activity, so with no tool run
                        # this is work another turn left on the same key, still
                        # running or injecting. A re-run against the un-reset stale
                        # binding would only fail again, and a reset under that work
                        # is what the step gives up instead of. Decided here, while
                        # the step still holds the key, so the finally stops those
                        # runs before a waiting completion can claim the session.
                        if (
                            self.subagent_mgr
                            and await _subagent_work_pending(self.subagent_mgr, agent_session_key)
                        ) or self._cron_injecting.get(agent_session_key, 0) > 0:
                            logger.info(
                                "Cron '%s': step %r needs a fresh runtime but sub-agents "
                                "pending; not retrying this step",
                                job.name,
                                agent,
                            )
                            _seq_exc_for_auth = _seq_exc
                            raise AcpError(
                                f"{_CRON_STEP_SESSION_IN_USE_TEXT} {_seq_exc}"
                            ) from _seq_exc
                        _seq_failed = False
                        _seq_reload_cause, _seq_retry = _seq_exc, "reload"
                        _seq_reload_provider = _seq_failing_provider
                        logger.warning(
                            "Cron '%s': %s in step %r, re-loading it on a fresh runtime "
                            "and retrying the step",
                            job.name,
                            (
                                "backend lost the session"
                                if acp_error_is_session_not_found(_seq_exc)
                                else "ACP process died"
                            ),
                            agent,
                        )
                    # A re-run backs off too, as the single-agent site's re-entered
                    # turn does, while its own prompt has not gone out.
                    elif not _seq_torn_down and _cron_turn_backs_off(
                        job, _seq_exc, prompt_dispatched=_seq_dispatched
                    ):
                        job._transient_attempts = getattr(job, "_transient_attempts", 0) + 1  # type: ignore[attr-defined]
                        _seq_failed = False
                        _seq_retry = "backoff"
                        logger.warning(
                            "Cron '%s': transient backend error in step %r (attempt %d/%d), "
                            "retrying: %s",
                            job.name,
                            agent,
                            job._transient_attempts,  # type: ignore[attr-defined]
                            _CRON_TRANSIENT_RETRIES,
                            _seq_exc,
                        )
                    else:
                        # The step ends. As on the single-agent site, a failed re-run is
                        # reported by the error that caused it, its alert opens with how
                        # the re-run ended, and a sign-in expiry is read from the step's
                        # own last error; a closing gateway is the run's.
                        _seq_exc_for_auth = _seq_reported_exc = _seq_exc
                        if _seq_reload_cause is not None and not isinstance(
                            _seq_exc, SessionClosingError
                        ):
                            _seq_reported_exc = _seq_reload_cause
                            _seq_failing_provider = _seq_reload_provider
                            _seq_rerun_exc = _seq_exc
                        if acp_error_is_session_not_found(_seq_exc):
                            # The job's last error says why the step was not re-run.
                            if acp_error_after_tool_activity(_seq_exc):
                                raise AcpError(
                                    f"{SESSION_NOT_FOUND_NOT_REPLAYED_TEXT} {_seq_exc}"
                                ) from _seq_exc
                            raise AcpError(
                                f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_seq_exc}"
                            ) from _seq_exc
                        raise _seq_reported_exc
                finally:
                    # Before the release below: the next turn on the key is another's.
                    _run_mode.end(agent_session_key, _run_mode_now)
                    # Before the reset below: a turn that consumed the
                    # post-compaction flag but never landed, or whose backend
                    # compacted the session, sets the flag so a session that
                    # survives (deferred reset) re-injects.
                    rearm_reinjection(
                        self.sessions,
                        agent_session_key,
                        consumed=_seq_reinjection,
                        landed=_seq_copy_landed,
                        compacted=_seq_compaction["completed"],
                    )
                    rollback_skill_bodies(self.ctx_builder, agent_session_key, landed=_seq_landed)
                    if _acq and _seq_retry == "backoff":
                        # The re-run claims the same live session, as the single-agent
                        # site's transient arm does: released here, not reset, and
                        # recorded so the run ends it if no re-run claims it.
                        self.sessions.release(agent_session_key)
                        _cron_note_released_session(
                            job, agent_session_key, is_new=is_new, resumed=_resumed
                        )
                        _seq_released_key = agent_session_key
                        if _seq_reprojected:
                            from kiro_crew.agent_sdk.spec_hooks import close_reprojection_gap

                            close_reprojection_gap(self.sessions, agent_session_key)
                    elif _acq:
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
                        if _seq_failed:
                            # The failed step stopped its key's runs above, so nothing
                            # is left to defer to and the reaper needs no key of it.
                            if self.cron_svc is not None:
                                self.cron_svc.clear_active_session_key(job.id, agent_session_key)
                        else:
                            # As the single-agent finally does, the reset waits while
                            # this agent's sub-agents are still running, QUEUED behind
                            # the concurrency/stagger gate, or mid-injection. Now that
                            # this path publishes turn identity, a non-final agent's
                            # spawn_run resolves a REAL parent key, so an unconditional
                            # reset here would tear down the session a pending
                            # completion is about to inject into (cold-starting a
                            # context-free replacement) and the completion's own
                            # cleanup would clear the reaper registration for the NEXT
                            # agent's still-in-flight turn.
                            try:
                                await _cron_end_run_session(self, job, agent_session_key)
                            except Exception as _seq_end_exc:
                                # A reload's failed teardown is decided below, by the error
                                # that asked for the reload.
                                if _seq_retry != "reload":
                                    raise
                                _seq_reset_exc = _seq_end_exc
                    elif _seq_retry != "backoff":
                        # This attempt failed before it held the key: the key's runs
                        # stop when no session is left under it. A session a backoff
                        # released and no re-run claimed is the run's own finally's
                        # to end, as on the single-agent site.
                        _released = getattr(job, "_cron_released_session", None)
                        if _seq_failed and (_released is None or _released[0] != agent_session_key):
                            await _end_failed_cron_turn(self.sessions, agent_session_key)
                        # The step's claim failed: with no session under its key the
                        # reaper has nothing to end, so the key is retired. A backoff keeps
                        # it registered for the re-run, as the single-agent site's does.
                        if self.cron_svc is not None and not self.sessions.has_session(
                            agent_session_key
                        ):
                            self.cron_svc.clear_active_session_key(job.id, agent_session_key)
                if not _seq_retry:
                    break
                if _seq_retry == "reload" and _seq_reset_exc is None:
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
                            "Cron '%s': step %r needs a fresh runtime but sub-agents "
                            "pending; deferring reset and not retrying this step",
                            job.name,
                            agent,
                        )
                        _seq_exc_for_auth = _seq_reload_cause
                        raise AcpError(f"{_CRON_STEP_SESSION_IN_USE_TEXT} {_seq_reload_cause}")
                    # A turn that took the key after the finally's release (the
                    # job's dashboard tab shares it) is not torn down for the retry.
                    # A retry against the un-reset stale binding would
                    # only hit Session not found again, so give the step up.
                    try:
                        _seq_reset = await self.sessions.reset(agent_session_key, skip_if_busy=True)
                    except Exception as _seq_end_exc:
                        _seq_reset_exc = _seq_end_exc
                    else:
                        if not _seq_reset and self.sessions.is_busy(agent_session_key):
                            logger.info(
                                "Cron '%s': step %r needs a fresh runtime but another turn "
                                "holds it; not resetting and not retrying this step",
                                job.name,
                                agent,
                            )
                            _seq_exc_for_auth = _seq_reload_cause
                            raise AcpError(f"{_CRON_STEP_SESSION_IN_USE_TEXT} {_seq_reload_cause}")
                if _seq_reset_exc is not None:
                    # As on the single-agent site, a reset that fails cancels the reload: the
                    # error that asked for it backs off when transient, or ends the step.
                    assert _seq_reload_cause is not None
                    logger.warning(
                        "Cron '%s': resetting step %r for its re-run failed: %s",
                        job.name,
                        agent,
                        _seq_reset_exc,
                        exc_info=_seq_reset_exc,
                    )
                    if not _cron_turn_backs_off(
                        job, _seq_reload_cause, prompt_dispatched=_seq_dispatched
                    ):
                        if self.cron_svc is not None and not self.sessions.has_session(
                            agent_session_key
                        ):
                            self.cron_svc.clear_active_session_key(job.id, agent_session_key)
                        _seq_exc_for_auth = _seq_reported_exc = _seq_reload_cause
                        if acp_error_is_session_not_found(_seq_reload_cause):
                            raise AcpError(
                                f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_seq_reload_cause}"
                            ) from _seq_reload_cause
                        raise _seq_reload_cause
                    job._transient_attempts = getattr(job, "_transient_attempts", 0) + 1  # type: ignore[attr-defined]
                    _seq_retry = "backoff"
                    # The reload never ran, so the backoff's re-run may still take it.
                    _seq_reload_cause = _seq_reload_provider = None
                if _seq_retry == "backoff":
                    # The finally above released this attempt's session and handed back its
                    # re-injection and skill bodies, so the re-run starts as this attempt did.
                    try:
                        await asyncio.sleep(
                            transient_retry_delay(job._transient_attempts)  # type: ignore[attr-defined]
                        )
                    except BaseException:
                        # The run's deadline landed in the backoff, so no re-run claims the
                        # key: it is retired once no session holds it.
                        if self.cron_svc is not None and not self.sessions.has_session(
                            agent_session_key
                        ):
                            self.cron_svc.clear_active_session_key(job.id, agent_session_key)
                        raise
            _seq_steps_ran = True
            if _seq_stopped:
                break
        _seq_note = "\n".join(
            f"Warning: {agent}: {note}." for agent, note in _seq_step_notes if note
        )
        _seq_missing = declared_mcp_note_change(f"cron:{job.id}", _seq_note, record=False)
        if _seq_missing:
            _seq_mcp_notes.insert(0, _seq_missing)

        def _seq_annotated(text: str) -> str:
            if _seq_directive_refusals:
                text = "\n\n".join([*_seq_directive_refusals, text])
            if _seq_downgraded:
                text = _annotate_model_downgrade(job, text)
            text = _annotate_partial_block(text, _gate)
            return f"{_seq_stopped}\n\n{text}" if _seq_stopped else text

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
        from kiro_crew.cron_service.mcp_check import after_agent_run

        await after_agent_run(self, job, _seq_servers_called, listed_at_start=_seq_listed_at_start)
        # This path owns the same verdict as the single-agent one, so a
        # multi-agent job's failure counter moves in both directions —
        # which is what keeps auto-pause both reachable and clearable.
        if _seq_stopped:
            _seq_gate_counted = _apply_stopped_early_verdict(job, _gate, _seq_stopped)
            await self._alert_cron_failure(job, job.last_error or _seq_stopped)
        else:
            _seq_gate_counted = _apply_gate_verdict(job, _gate)
        # Its own task, so a deadline or Cancel from here on cannot lose it.
        cron_deny_allow.tell_refused_later(self, job, _gate.deny_hits)
        # The result reaches the job's tab, the bell, Slack and a channel as a
        # single-agent run's does, from the session of the agent that wrote it. No
        # context meter or turn footer goes with it: the tab runs on the job's own
        # key, which is none of the agents' sessions, and the run was several turns.
        stored_result = await self._deliver_cron_agent_result(
            job,
            _seq_reply_key,
            _seq_reply_client,
            result_text,
            rh,
            None,
            None,
            mcp_report=_seq_reply_mcp,
            quiet_end=_cron_quiet_end(
                empty_reply=_seq_empty_reply,
                directives=_seq_reply_directives,
                tally=_gate,
                stopped_early=_seq_stopped,
                directive_refusals=_seq_directive_refusals,
            ),
        )
        _record_delivered_success(job, _gate, _seq_stopped)
        return stored_result
    except Exception as exc:
        # The single-agent site's failure path: the same deferral, alert and
        # charge, so a failed multi-agent run reaches its owner and auto-pause.
        # A re-run of the first step whose process died before its tools ran is refused
        # as the single-agent site's re-entered turn is: deferred, as nothing ran.
        if _cron_turn_closing_defers(exc, prompt_dispatched=_seq_steps_ran or _seq_dispatched):
            logger.info(
                "Cron '%s': gateway admission closed before dispatch, deferring",
                job.name,
            )
            _defer_cron_before_dispatch(job, "gateway admission is closed")
            return None
        if isinstance(exc, SessionClosingError):
            # A step ran or this attempt's prompt went out, which a deferred run would send
            # again on the next fire: it is neither kept as never started nor charged, like
            # a step a Stop replaced.
            job.last_status = "error"
            job.last_error = (
                f"the gateway stopped admitting turns at sequence step "
                f"{_seq_failing_agent!r} after this run had sent a prompt; it is not retried"
            )
            return None
        logger.exception("Cron job '%s' failed", job.name)
        _seq_auth_exc = exc if _seq_exc_for_auth is None else _seq_exc_for_auth
        if (
            getattr(_seq_auth_exc, "install_removed", False) is True
            and not (_seq_steps_ran or _seq_dispatched)
            and job.schedule.kind == "at"
        ):
            # No step could start on the removed install: kept for the restart, as above.
            job.run_never_started = True
        _job_owns_failure, _hand_over_streak = _cron_failure_attribution(job, _seq_failing_provider)
        await self._cron_single_failure(
            job,
            exc if _seq_reported_exc is None else _seq_reported_exc,
            _seq_failing_key,
            _seq_gate_counted,
            _job_owns_failure,
            _hand_over_streak,
            _auth_expiry=_cron_auth_expiry(job, _seq_auth_exc),
            _rerun_exc=_seq_rerun_exc,
        )
        raise
    finally:
        # An allow-once the owner gave this run ends with it; a run cut short
        # (deadline, cancel, failure) still tells the owner what was refused.
        from kiro_crew.dashboard import cron_deny_allow as _cron_deny_allow

        _cron_deny_allow.end_run(job.id)
        _cron_deny_allow.tell_refused_later(self, job, _deny_hits)
        # As the single-agent finally does: a step's backoff released its session for a
        # re-run that never claimed it (the deadline landed in the backoff, the re-run's
        # claim failed, or the run stopped before it), so the run ends that session.
        if (
            _seq_released_key is not None
            and _cron_unclaimed_released_key(job, _seq_released_key) is not None
        ):
            await _cron_end_run_session(self, job, _seq_released_key)
