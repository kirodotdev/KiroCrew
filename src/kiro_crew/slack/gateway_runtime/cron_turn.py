"""Run a message cron job's turn on one agent, and stop a failed run's sub-agents.

The single-agent turn keeps its dispatch, its ACP-death and transient retries, the
runtime-death attribution call and its cleanup in one method, so the flags its
failure handler and its ``finally`` read stay plain locals of that method. An agent
sequence runs in :mod:`kiro_crew.slack.gateway_runtime.cron_turn_sequence`, which
stops a failed step's sub-agents with ``_end_failed_cron_turn`` here.

Orchestrator fields read: ``_cfg``, ``cron_svc``, ``ctx_builder``, ``dashboard_state``,
``sessions``.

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
        UNATTENDED_MCP_WAIT_SECS,
        Any,
        Awaitable,
        Callable,
        CronJob,
        GatewayOrchestrator,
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
        _GateTally,
        _normalize_slot_key,
        _record_delivered_success,
        _result_hash,
        acp_error_is_session_not_found,
        agent_sequence_dispatches,
        approval_wait_marker,
        auto_job_approver,
        cancelled_wait_raises,
        configured_fallback_chain,
        consume_reinjection,
        context_meter_reading,
        cron_tab_name,
        current_job,
        declared_mcp_not_ready_note,
        declared_mcp_note_change,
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
        reads_job_holds,
        rearm_reinjection,
        record_interaction_event,
        reinjection_landed,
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
    its own key, before it releases the key: the single-agent attempt or the sequence
    step that failed the run, and, as the failure unwinds, each attempt that handed the
    run to an ACP-death retry. That retry runs on the same key
    (``_cron_retry_session_key``) and may have failed before its turn began. An attempt
    that is retried calls this at no point before the run fails for good. A script
    job's run, whose tool calls spawn under the job's key, calls it after it failed
    (``cron_fire.py``'s script arm); it never holds a session there.

    - It still holds the key's session: the conversation ends as a cron reaper or
      cancel ends it (``reset_cron_session(..., ends_conversation=True)``), which stops
      the key's runs and deletes the ended session's KAS record. Only the entry this task holds is reset (``expect_session``), and a
      completion waiting on the permit is woken by the pop and finds no session.
    - No session is registered under the key: one was torn down under the turn (a
      completion's timeout reset, a provider shutdown, the retry's own ending), or
      this attempt never acquired one. The key's runs are ended with
      ``end_children_for``.
    - A session the attempt does not hold is registered under the key (another turn's,
      or one a transient backoff released and no re-run claimed, which the run ends
      through ``_cron_end_run_session`` instead of calling this): it is left alone
      with its runs, since runs are told apart by key only. Whether one is registered
      is read in the same lock hold as the runs' snapshot (``unless_registered``), so
      a successor registered while this attempt waited for that lock keeps the runs
      its own turn spawned meanwhile.

    On a stable ``cron:`` key the key's runs include those an earlier fire or the job's
    dashboard tab started there, as they do for the reaper and a cancel.

    Returns whether it ended the conversation or asked the key's runs to stop; a
    teardown that raised is logged and returns False. The callers retire the key's
    reaper registration either way, as a finished run does: the registration only
    lets the reaper end a run that hangs, and this run is ending. Never raises
    ``Exception``.
    """
    try:
        if sessions.turn_holder(session_key) is asyncio.current_task():
            entry = sessions._sessions.get(sessions._fold_key(session_key))
            # Through the KAS record retirement, as ``_cron_end_run_session``: the
            # ended session's record is deleted, not left behind.
            from kiro_crew.kas_record_retirement import reset_cron_session

            if entry is not None and await reset_cron_session(
                sessions, session_key, ends_conversation=True, expect_session=entry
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
    # How what follows this run reads the job's mode, once the turn starts.
    from kiro_crew.cron_service import run_mode

    _noted_mode: Callable[[], str] | None = None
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
    # on_complete, as on the sequence's path (``cron_turn_sequence.py``).
    _needs_reinjection = False
    _turn_landed = False
    # Whether its context is in the conversation, which a capped turn also
    # counts as (``reinjection_landed``); the re-arms read it.
    _reinjection_landed = False
    # Whether the prompt itself landed, which settles the context it carried; a wake
    # turn's failure after it is the run's verdict, not the prompt's.
    _context_landed = False
    # Whether this run's stream returned. Once it has, a re-run's later error (its
    # delivery) is its own, and the frame that re-ran it charges it as such.
    _turn_returned = False
    # Whether this run delivered its result. Its success is recorded only once the
    # finally's session reset, the last step that can still fail it, has returned.
    _result_delivered = False
    _turn_stop: dict[str, str | None] = {"reason": None}
    # Whether the backend reported a completed compaction during the
    # turn's stream, which drops the session-start context.
    _turn_compaction: dict[str, bool] = {"completed": False}

    def _note_complete(ev: Any, _box: dict[str, str | None] = _turn_stop) -> None:
        _box["reason"] = str(getattr(ev, "stop_reason", "") or "")
        if _live_run is not None:
            _word = stop_word(getattr(ev, "engine_stop_reason", ""))
            crew_api_chat_stream.note_stop_reason(self.dashboard_state, _live_run[0], _word)

    def _note_compaction(ev: Any, _box: dict[str, bool] = _turn_compaction) -> None:
        if getattr(ev, "text", "") == "completed":
            _box["completed"] = True

    # The deny-rule refusals this run has not told the owner about yet.
    _deny_hits: list[tuple[str, str, bool]] = []
    # KAS background jobs: this run reads its own (``agent_sdk.background_settle``).
    from kiro_crew.agent_sdk import background_settle as _jobs_settle
    from kiro_crew.cron_service import held_fires as _held_fires

    _jobs_admitted = False
    # Whether the landed prompt's Stop hook already fired, before its jobs were read.
    _stop_hook_fired = False
    # What the run's turns before its last wake turn used, which that turn's start zeroes.
    _jobs_usage: Any = None
    _jobs_stats: Any = None  # the stats object the last wake turn found, before it began
    # The live stream record of the job's tab this run opened: its slot key and turn.
    _live_run: tuple[str, int] | None = None
    # Imported here: this function runs on the gateway's globals.
    from kiro_crew.dashboard import crew_api_chat_stream
    from kiro_crew.dashboard.crew_tool_data import stop_word
    from kiro_crew.dashboard.turn_end_event import ran_result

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

        # The directory of the job version the fire captured, which its waivers are for.
        _single_cwd = await asyncio.to_thread(cron_session_cwd, cap.deny_view or job, _single_cwd)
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
        # Dispatching sequences use the pre-loop sweep in ``cron_turn_sequence.py``.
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
            logger.warning(
                "Cron '%s' (%s): session retained under agent %r but this fire "
                "dispatches %r; deferring rather than reusing its runtime",
                job.name,
                job.id,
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
        # The session's stored policy and a spawn's ``KIROCREW_APPROVAL_MODE`` keep the
        # job's own mode, so no child stores a grant the Bot's Profile could not take
        # back: a child reads the Bot's grant through ``run_mode``, on every request.
        from kiro_crew.cron_service.owner_grant import fire_approval_mode

        _fire_execution = cron_execution

        def _fire_mode(of: Any = job) -> str:
            return fire_approval_mode(
                of, _fire_execution, live.snapshot() or getattr(self, "_cfg", None)
            )

        _single_mode = _fire_mode()
        # Before the session starts, so its start states background jobs on.
        _jobs_settle.admit(session_key)
        _jobs_admitted = True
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
        # Read before the first-turn adjustment below: whether this acquire made
        # the session, so a waiver reaches only a session launched as asked for.
        from kiro_crew.dashboard import cron_deny_allow as _deny_allow

        _waiver_cwd_ok = await asyncio.to_thread(
            _deny_allow.session_launch_ok, client, _single_cwd, job, bool(is_new)
        )
        # A backoff re-run on the session a transient error released before its
        # prompt went out still sends that session's first turn.
        is_new, _resumed = _cron_reclaimed_first_turn(job, session_key, is_new, _resumed)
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
            nonlocal _model_downgraded, _run_provider, _waiver_cwd_ok
            got, fresh, resumed, downgraded, tok = await self._acquire_with_model_fallback(
                job, cron_execution, session_key, _dispatch_agent, _single_cwd, _single_crew
            )
            _model_downgraded = _model_downgraded or downgraded
            _run_provider = got
            # The waiver follows the runtime the turn runs on: the reclaimed one.
            _waiver_cwd_ok = await asyncio.to_thread(
                _deny_allow.session_launch_ok, got, _single_cwd, job, bool(fresh)
            )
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
        # Same identity publish as the sequence's site (``cron_turn_sequence.py``) — the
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
        _provider = self._cfg.agent.provider if hasattr(self, "_cfg") else "acp"
        # A compaction drops session-start context. Read-and-clear the
        # one-shot flag so this turn re-injects it exactly once; the
        # finally re-arms it if the turn never lands.
        _needs_reinjection = consume_reinjection(self.sessions, session_key)
        from kiro_crew.cron_service.identity import cron_acked_items_context

        # The previous run's result and the results the user acknowledged,
        # both framed as data, ahead of the request (as on the sequence site).
        _prefix = cap.prior_result + cron_acked_items_context(job)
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
            request_prefix_context=_prefix or None,
            skill_trigger_text=msg,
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
            msg,
            fresh_session=is_new and not _resumed,
        )
        full_message = await with_hook_context(full_message, await _hook_turn.prompt_context())

        # Wall clock for the cron agent turn — see the sequence's site in
        # ``cron_turn_sequence.py``. acp reports no duration, so this is the row's fallback.
        _turn_t0 = time.monotonic()
        _gate = _GateTally()
        _gate.deny_hits = _deny_hits
        # The deny rules the owner allowed for this job, and an allow-once (used up here).
        from kiro_crew.dashboard import cron_deny_allow

        # The bell is told as each refusal is recorded; the calls after the run
        # tell the whole set again (the same keyed note) and post the channel line.
        _gate.on_deny_hit_noted = lambda hit: cron_deny_allow.tell_refused_later(
            self, job, [hit], channel=False
        )
        _deny_waivers = await asyncio.to_thread(cron_deny_allow.run_waivers, cap.deny_view)
        _directive_refusals: list[str] = []
        _directives: set[str] = set()
        from kiro_crew.cron_service.mcp_check import listed_server_aliases

        _listed_at_start = await listed_server_aliases()
        _servers_called: set[str] = set()
        _prompt_dispatched = True
        # This run's session reads the turns its jobs start once its turn ends.
        _jobs_on = _jobs_settle.track(session_key, client)

        # Read from the scheduler's current record of the job, so a switch off Trust
        # asks at the next call, here and in what this run starts.
        _run_mode_now = run_mode.JobMode(self.cron_svc, job, _fire_mode)

        _turn_kwargs: dict[str, Any] = dict(
            job_name=job.name,
            directive_refusals=_directive_refusals,
            directives_completed=_directives,
            mcp_servers_called=_servers_called,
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
                        holds=lambda: _run_mode_now() == "auto",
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
            # The job's own Reads as the prompt was taken (``cap.reads_at_capture``),
            # which a later change or a policy deny can withdraw per request but
            # never add (``reads_job_holds`` on the scheduler's current record).
            trust_reads=(
                (lambda: reads_job_holds(current_job(self.cron_svc, job)))
                if cap.reads_at_capture
                else None
            ),
            on_complete=_note_complete,
            on_compaction=_note_compaction,
            fallback_models=configured_fallback_chain(),
            spec_hooks=_hook_turn,
            deny_waivers=(
                cron_deny_allow.turn_waivers(_deny_waivers, cap.deny_view, job)
                if _waiver_cwd_ok
                else frozenset()
            ),
            on_deny_hit=_gate.note_deny_hit,
        )
        # A Crew API reader of the job's tab follows this run: its turns run here, not
        # in the tab's slot, so no turn opens there. Opened only where delivery writes
        # the tab (``cron_delivery``), so a job hidden from chat streams into none.
        # A run that reads its own KAS background jobs (``background_settle``) opens
        # none either, as the turns their ends start run after the prompt, outside it.
        if job.persistent_session and not job.hide_in_chat and not _jobs_on:
            _live_run = crew_api_chat_stream.open_run(self.dashboard_state, session_key)
        # The browser tool's own card and what this run starts ask the job's mode.
        run_mode.begin(session_key, _run_mode_now)
        _noted_mode = _run_mode_now
        result_text, _carried_credits = await _cron_stream_with_posttoken_resume(
            client,
            full_message,
            live_tab=(self.dashboard_state, _live_run[0]) if _live_run is not None else None,
            **_turn_kwargs,
        )
        _prompt_stop = _turn_stop["reason"]
        # Settled for the prompt now: a cancel during the wait keeps what it delivered.
        _reinjection_landed = reinjection_landed(_prompt_stop)
        _context_landed = stop_reason_landed(_prompt_stop)
        # Only a prompt that landed waits for its jobs: one that failed ends the run as a
        # failure, and the run's end stops its jobs (``background_settle.release``).
        if (
            _jobs_on
            and stop_reason_landed(_turn_stop["reason"])
            and _jobs_settle.has_work(session_key, client)
        ):
            # The run ends only once no job runs and the last turn a job's end started
            # has ended, each read through this turn's own gate and approvals, by the
            # run's own deadline; its text and any stop are this run's result.
            # The prompt landed: its Stop hook fires for it now, and its attempt keeps
            # what it received inline and ends here, so a wake turn after it is an
            # attempt of its own.
            note_turn_landed(self.sessions, session_key)
            settle_turn(self.sessions, session_key)
            await _hook_turn.stop(result_text)
            _stop_hook_fired = True
            # The text a failed wake turn streamed: the run's verdict is the failure,
            # and its text stays in the result.
            _failed_wake: list[str] = []
            # Each landed wake's reply, empty ones too: its Stop hook fires after the wait.
            _landed_wakes: list[str] = []

            async def _read_wake() -> str:
                nonlocal _carried_credits, _jobs_usage, _jobs_stats
                from kiro_crew.llm_helpers_parts.turn_usage import _billing_stats, _sum_usage

                # Billed with the run's row: the wake's own start zeroes the counters.
                _before = provider_last_turn_usage(client)
                _jobs_stats = _billing_stats(client)
                _jobs_usage = _before if _jobs_usage is None else _sum_usage(_jobs_usage, _before)
                # Until it ends well, a turn that fails, raises or is cut at the
                # deadline is the run's verdict: a failure, never a success.
                _turn_stop["reason"] = _jobs_settle.WAKE_UNFINISHED
                try:
                    text, more = await _cron_stream_with_posttoken_resume(
                        client, "", agent_started=True, **_turn_kwargs
                    )
                except (Exception, asyncio.CancelledError) as _wake_exc:
                    # What a timed-out or cut turn streamed first stays in the result,
                    # and a cut continuation's earlier prompts stay billed.
                    _failed_wake.append(str(getattr(_wake_exc, "partial_output", "") or ""))
                    _cut_credits = getattr(_wake_exc, "carried_credits", None)
                    if isinstance(_cut_credits, (int, float)) and _cut_credits:
                        _carried_credits = (_carried_credits or 0.0) + _cut_credits
                    raise
                if more:
                    _carried_credits = (_carried_credits or 0.0) + more
                if not stop_reason_landed(_turn_stop["reason"]):
                    # This failure is the run's verdict: no later turn reads over it.
                    _failed_wake.append(text)
                    raise RuntimeError(f"the turn ended {_turn_stop['reason'] or 'early'}")
                # A landed wake keeps what it received inline; the next is its own.
                # Its Stop hook fires once the wait is over, outside its cutoff.
                _landed_wakes.append(text)
                note_turn_landed(self.sessions, session_key)
                settle_turn(self.sessions, session_key)
                return text

            def _unsettled() -> None:
                # Jobs stopped or a turn left unread: the run did not finish. A wake's
                # own failure (its stop reason) is kept as the reason; a cancel no
                # teardown owns would read as a clean run, so it is unfinished too.
                _teardown = self.cron_svc.run_teardown(job.id) if self.cron_svc else ""
                if stop_reason_landed(_turn_stop["reason"]) or (
                    not _teardown and not _cron_stopped_early(_turn_stop["reason"])
                ):
                    _turn_stop["reason"] = _jobs_settle.WAKE_UNFINISHED

            _until, _margin = _held_fires.background_jobs_until(job)
            _wake_texts, _jobs_stopped = await _jobs_settle.read_wakes(
                session_key,
                client,
                _until,
                _read_wake,
                max_wakes=_jobs_settle.MAX_RUN_WAKES,
                stop_secs=_margin / 2,
                on_unsettled=_unsettled,
            )

            async def _wake_stop_hooks() -> None:
                for _wake_text in _landed_wakes:
                    await _hook_turn.stop(_wake_text)

            try:
                # Within the half of the margin kept for the run's own report.
                if _landed_wakes:
                    # On the awake clock, as the wake reads: a host sleep spends none of it.
                    await _jobs_settle.awake_bounded(
                        _wake_stop_hooks(), max(0.0, _until + _margin / 2 - _jobs_settle.awake())
                    )
            except asyncio.TimeoutError:
                logger.warning("Cron '%s': a wake turn's Stop hook ran out of time", job.name)
            result_text = "\n\n".join(
                part for part in (result_text, *_wake_texts, *_failed_wake, _jobs_stopped) if part
            )
        elif _jobs_on:
            # Nothing to wait for; a job whose engine stopped is still named, and the
            # run, its outcome unknown, did not finish (a failure already known stays).
            _lost = _jobs_settle.lost_note(session_key, client)
            if _lost and stop_reason_landed(_turn_stop["reason"]):
                # The prompt itself landed: its Stop hook fires for its reply, and it
                # keeps what it received inline.
                note_turn_landed(self.sessions, session_key)
                await _hook_turn.stop(result_text)
                _stop_hook_fired = True
                _turn_stop["reason"] = _jobs_settle.WAKE_UNFINISHED
            result_text = "\n\n".join(p for p in (result_text, _lost) if p)
        _turn_returned = True

        # The prompt reached the model and the turn completed, so the
        # finally must NOT restore the re-injection flag -- only for a
        # succeeded stop reason.
        _turn_landed = stop_reason_landed(_turn_stop["reason"])
        # A turn the engine stopped early returns its text as an answer; the run
        # failed. Its text stays the result, after the reason.
        _stopped_early = _cron_stopped_early(
            _turn_stop["reason"],
            teardown=self.cron_svc.run_teardown(job.id) if self.cron_svc is not None else "",
        )
        if _turn_landed:
            # This turn's release confirms what it received inline; a turn the
            # deadline, a stop or a reap ends first never gets here.
            note_turn_landed(self.sessions, session_key)
            # Per-interaction telemetry, as every landed-turn engine reports it.
            record_interaction_event(client, session_key, "cron")
            if not _stop_hook_fired:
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
        if _stopped_early:
            result_text = f"{_stopped_early}\n\n{result_text}"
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
        # After the result is set: recording awaits a read, and a reap that lands
        # in that wait must still find the run's result.
        from kiro_crew.cron_service.mcp_check import after_agent_run

        await after_agent_run(self, job, _servers_called, listed_at_start=_listed_at_start)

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
            if _jobs_usage is None:
                _turn_usage = provider_last_turn_usage(client)
            else:
                # The turns before the last wake turn (their calls, context and credits),
                # then the last one's own figures only if it began billing: else they are
                # still the turn already summed.
                from kiro_crew.llm_helpers_parts.turn_usage import _sum_usage

                _last = provider_last_turn_usage(client, since=_jobs_stats)
                _turn_usage = _sum_usage(_jobs_usage, _last)
            if _carried_credits:
                # See the sequence's site in ``cron_turn_sequence.py``: bill the interrupted
                # prompt's snapshotted credits alongside the
                # continuation's on a resumed turn.
                _turn_usage.credits += _carried_credits
            _turn_stats = turn_stats_meta(
                int(_turn_usage.duration_ms or (time.monotonic() - _turn_t0) * 1000),
                float(_turn_usage.credits or 0.0),
                float(_turn_usage.cost_usd or 0.0),
                read_turn_model(client),
                model_source=client,
            )
            await persist_token_record_async(
                session_key,
                # Blank on a downgrade or an active fallback — see the
                # sequence's site in ``cron_turn_sequence.py`` / provider_fallback_active. A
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

        if _stopped_early:
            _gate_counted = _apply_stopped_early_verdict(job, _gate, _stopped_early)
            await self._alert_cron_failure(job, job.last_error or _stopped_early)
        else:
            _gate_counted = _apply_gate_verdict(job, _gate)
        # Its own task, so a deadline or Cancel from here on cannot lose it.
        cron_deny_allow.tell_refused_later(self, job, _gate.deny_hits)

        # Session cleanup happens in finally block
        stored_result = await self._deliver_cron_agent_result(
            job,
            session_key,
            client,
            result_text,
            rh,
            _ctx_reading,
            _turn_stats,
            quiet_end=_cron_quiet_end(
                empty_reply=_empty_reply,
                directives=_directives,
                tally=_gate,
                stopped_early=_stopped_early,
                directive_refusals=_directive_refusals,
            ),
        )
        _result_delivered = True
        return stored_result
    except Exception as exc:
        # The retry and deferral rules are the ones the sequence's steps ask too.
        if _cron_turn_closing_defers(exc, prompt_dispatched=_prompt_dispatched):
            logger.info(
                "Cron '%s': gateway admission closed before dispatch, deferring",
                job.name,
            )
            _defer_cron_before_dispatch(job, "gateway admission is closed")
            return None
        # A run the reaper or a Cancel took is theirs to end: their kill is what
        # made the turn raise, so neither retry below runs the job again.
        _torn_down = self.cron_svc is not None and self.cron_svc.run_teardown(job.id) in (
            "cancelled",
            "reaped",
        )
        # Attempt one retry for ACP process death before any dedup / alert.
        # Set once the ACP retry below enters its attempt. If that
        # attempt fails it may have dispatched, so the transient ladder
        # must not run again. A failed reset leaves it unset.
        _acp_retry_attempted = False
        _rerun_exc: Exception | None = None  # set when the retry ran and failed
        # Set instead when the retry's turn returned and a later step of it failed.
        _rerun_returned_exc: Exception | None = None
        if (
            # A live backend that lost the session under the mapped id keeps
            # its session-map entry through the reset below, so the retry's
            # claim re-loads the SAME id on a fresh runtime.
            not _torn_down
            and _cron_turn_reloads(exc, prompt_dispatched=_prompt_dispatched)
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
            # Hold the key from the release below until the retry is done. A sub-agent
            # completion waiting on it would otherwise claim it after the reset, find
            # no session, start one with none of the job's agent, folder, model or
            # env, and leave its result to the bell. The retry runs in this task, so
            # its own claims pass the gap; every other claim waits for it.
            _open_gap = getattr(self.sessions, "open_replay_gap", None)
            if callable(_open_gap):
                _open_gap(session_key)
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
                job._cron_rerun_returned = None  # type: ignore[attr-defined]
                if _live_run is not None:
                    # The dead attempt's record ends here; the retry opens its own, or none.
                    crew_api_chat_stream.close_turn(self.dashboard_state, *_live_run, "incomplete")
                    _live_run = None
                return await retry(job)
            except Exception as _retry_exc:
                _returned = getattr(job, "_cron_rerun_returned", None)
                if _returned is not None:
                    # The re-run's turn returned on its fresh runtime, so its later
                    # error is its own, as a sequence step's is after its re-run:
                    # reported as itself, charged to the runtime that ran it, and
                    # not counted again when its verdict already counted the run.
                    _rerun_returned_exc = _retry_exc
                    _run_provider, _gate_counted = _returned
                elif _acp_retry_attempted:
                    # Keep the retry's exception for the auth-expiry decision
                    # (``_cron_auth_expiry`` below) and for the alert's opening
                    # sentence. The outer raise stays bare so the original
                    # process-death exception is reported and stored, and the
                    # transient-retry ladder can still read it.
                    _rerun_exc = _retry_exc
            finally:
                job._acp_retried = False  # type: ignore[attr-defined]
                job._cron_retry_session_key = None  # type: ignore[attr-defined]
                job._cron_rerun_returned = None  # type: ignore[attr-defined]
                _close_gap = getattr(self.sessions, "close_replay_gap", None)
                if callable(_close_gap):
                    _close_gap(session_key)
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
        if (
            not _acp_retry_attempted
            and not _torn_down
            and _cron_turn_backs_off(job, exc, prompt_dispatched=_prompt_dispatched)
        ):
            _t_attempt = getattr(job, "_transient_attempts", 0)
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
                    _cron_note_released_session(job, session_key, is_new=is_new, resumed=_resumed)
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
                landed=_reinjection_landed,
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
            rollback_skill_bodies(self.ctx_builder, session_key, landed=_context_landed)
            _needs_reinjection = False
            await asyncio.sleep(_delay)
            # On this run's own key, as the ACP arm above.
            job._cron_retry_session_key = session_key  # type: ignore[attr-defined]
            try:
                return await retry(job)
            finally:
                job._cron_retry_session_key = None  # type: ignore[attr-defined]
        # Not transient, or the run's retries are spent: fall through to
        # dedup + alert + record_failure, as a persistent outage should count.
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
            if _turn_returned:
                # The runtime this re-run's turn ran on, and whether its verdict
                # already counted the run, for the outer invocation's charge.
                job._cron_rerun_returned = (_run_provider, _gate_counted)  # type: ignore[attr-defined]
            raise
        # The error that ended the run: a returned re-run's own, else the original one.
        _reported_exc = _rerun_returned_exc if _rerun_returned_exc is not None else exc
        # Classify from the retry's exception when the ACP retry ran and failed,
        # since that is what ended the turn; else from the reported one.
        _exc_for_auth = _rerun_exc if _rerun_exc is not None else _reported_exc
        # From typed data only (``acp_error_needs_sign_in``), never the error's text.
        _auth_expiry = _cron_auth_expiry(job, _exc_for_auth)
        if (
            getattr(_exc_for_auth, "install_removed", False) is True
            and not _prompt_dispatched
            and job.schedule.kind == "at"
        ):
            # The harness could not start on the removed install and no prompt went
            # out: a one-shot is kept for the restart, not paused or parked.
            job.run_never_started = True
        _job_owns_failure, _hand_over_streak = _cron_failure_attribution(job, _run_provider)
        await self._cron_single_failure(
            job,
            _reported_exc,
            session_key,
            _gate_counted,
            _job_owns_failure,
            _hand_over_streak,
            _auth_expiry=_auth_expiry,
            _rerun_exc=_rerun_exc,
        )
        if _rerun_returned_exc is not None:
            raise _rerun_returned_exc
        raise
    finally:
        # An allow-once the owner gave this run ends with it; a run cut short
        # (deadline, cancel, failure) still tells the owner what was refused.
        from kiro_crew.dashboard import cron_deny_allow as _cron_deny_allow

        if _noted_mode is not None:
            run_mode.end(session_key, _noted_mode)
        _cron_deny_allow.end_run(job.id)
        _cron_deny_allow.tell_refused_later(self, job, _deny_hits)
        running_bot_turns.end(_bot_turn)  # first, so nothing below can skip it; never raises
        if _jobs_admitted:
            _jobs_settle.release(session_key)
        if _live_run is not None:
            # After the result's rows are in the tab, and before the release below, where a
            # turn of the tab's own can start. It ends as a typed turn's does: cancelled for a
            # run a Cancel took, failed for one the reaper took or one that delivered no
            # result, otherwise by its stop reason.
            # The job's own verdict (a refused call, a failed reset) stays on its history row.
            _teardown = self.cron_svc.run_teardown(job.id) if self.cron_svc is not None else ""
            if _teardown == "cancelled":
                _live_result = "cancelled"
            elif _result_delivered and _teardown != "reaped":
                _live_result = ran_result(_turn_stop["reason"] or "", terminal=True)
            else:
                _live_result = "failed"
            crew_api_chat_stream.close_turn(self.dashboard_state, *_live_run, _live_result)
        assert self.sessions is not None
        # Before the reset below: a turn that consumed the post-compaction
        # flag but never landed, or whose backend compacted the session,
        # sets the flag so a session that survives (deferred reset)
        # re-injects on its next turn.
        rearm_reinjection(
            self.sessions,
            session_key,
            consumed=_needs_reinjection,
            landed=_reinjection_landed,
            compacted=_turn_compaction["completed"],
        )
        rollback_skill_bodies(self.ctx_builder, session_key, landed=_context_landed)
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
                try:
                    await _cron_end_run_session(self, job, session_key)
                except Exception as _end_exc:
                    # Only a run that delivered its result is failed by this reset, as a
                    # sequence's run is by a step's, so it is reported and charged here,
                    # once. Any other error is raised as it came.
                    if not _result_delivered:
                        raise
                    if getattr(job, "_acp_retried", False):
                        # A re-run's turn: the frame that re-ran it charges it.
                        job._cron_rerun_returned = (_run_provider, _gate_counted)  # type: ignore[attr-defined]
                        raise
                    logger.exception("Cron job '%s' failed", job.name)
                    _job_owns_failure, _hand_over_streak = _cron_failure_attribution(
                        job, _run_provider
                    )
                    await self._cron_single_failure(
                        job,
                        _end_exc,
                        session_key,
                        _gate_counted,
                        _job_owns_failure,
                        _hand_over_streak,
                        _auth_expiry=_cron_auth_expiry(job, _end_exc),
                    )
                    raise
        else:
            _released_key = _cron_unclaimed_released_key(job, session_key)
            try:
                # This attempt holds no key here: it failed before it acquired one,
                # or handed its key to a retry. A failed one stops the key's runs
                # when no session is left under it; a session the transient arm
                # released and no re-run claimed is ended below instead.
                if _turn_failed and _released_key is None:
                    await _end_failed_cron_turn(self.sessions, session_key)
            finally:
                if _reprojected:
                    # A retry arm released early; the gap ends with this run too,
                    # even when the run is cancelled while its cleanup waits.
                    from kiro_crew.agent_sdk.spec_hooks import close_reprojection_gap

                    close_reprojection_gap(self.sessions, session_key)
            if _released_key is not None:
                # The transient arm released this key's session and no re-run
                # claimed it (a deadline in the backoff, a failed re-claim, a
                # re-run that stopped first): it is this run's to end.
                await _cron_end_run_session(self, job, session_key)
            # The claim failed, or a retry arm handed the key on: with no session
            # under it the reaper has nothing to end, so the key is retired. That
            # covers runs the failed attempt stopped above, which deliver no
            # completion that would retire it.
            elif self.cron_svc is not None and not self.sessions.has_session(session_key):
                self.cron_svc.clear_active_session_key(job.id, session_key)
        if _result_delivered:
            _record_delivered_success(job, _gate, _stopped_early)
        # A reset that took the lease away (a cancel, a reap) absorbs the release
        # above, and the release observer never sees an absorbed one.
        if self.dashboard_state is not None:
            self.dashboard_state.push_slots_update()
