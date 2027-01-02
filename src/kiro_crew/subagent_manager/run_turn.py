"""The run's turn: its session, its prompt and the streamed answer, in ``_run_inner_impl``.

``_run_inner_impl`` is the body ``_run_impl`` wraps in its deadline. It resolves the agent
and the execution the run carries, starts the session on the parent's shared runtime or a
dedicated process (``run_start`` decides which), builds the prompt, streams the turn through
the retry ladder in its nested ``_stream_with_transient_retry``, answers the child's tool
prompts through the run's permission ladder (``RunEventCoordinator._permission_policy``),
and records the completion. The steps before the prompt that hand back a value and close
over none of the turn's locals live in ``turn_session`` (the inherited approval policy, the
session start's kwargs, the session acquisition, the spawn records, the prompt hooks), and
so does the restore of a continuation's memory mode, which sets it on the run's record. The
rest is one function, kept whole so its locals and nested closures stay as they are. The
per-prompt usage row's body is in ``usage_row`` (the nested ``_persist_usage_row`` calls
it), which adds the row's task to the manager's ``_report_tasks``. How a run ends the prompt
it stops at its turn or child-escalation limit is in ``limit_bail`` (the nested
``_end_limited_prompt`` calls it).

A function here whose first parameter is ``self`` is a ``RunEventCoordinator`` member: the
class binds it under the same name in ``subagent_manager/run.py``. The ``*_impl`` ones are
rebound onto ``kiro_crew.subagent``'s globals by ``bind_component_globals``, so the names
they read unqualified are that module's, imported here for typing only; this module defines
no other.

The manager fields this module uses. Writes: ``_agents``, ``_conversations``. Reads:
``_append_result_chunk``, ``_clear_tool_dispatch``, ``_completion_keep``,
``_completion_keep_chars``, ``_ctx_builder``, ``_effective_turn_limit``, ``_fire_event``,
``_leave_startup``, ``_note_tool_dispatch``, ``_note_tool_result``, ``_note_tool_update``,
``_provider_label_of``, ``_sessions``, ``_shutting_down``,
``_start_result_file``, ``_stop_error_text``, ``_stop_recovery_wanted``, ``_touch_activity``,
``_write_finished_result_off_loop``, ``_write_state_off_loop``, ``_write_tombstone_off_loop``,
``_yield_for_dependency``, ``_yield_for_infra_retry``, ``_yield_for_stop_recovery``,
``arm_report_in_flight``, ``dependency_coordinator_async``, ``hook_store``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import time

    from ..subagent import (
        _CANCEL_RESUME_PREFIX,
        _TRANSIENT_CONTINUE_MSG,
        EVENT_AGENT_SWITCHED,
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_TEXT_CHUNK,
        EVENT_THINKING_CHUNK,
        EVENT_TOOL_CALL,
        EVENT_TOOL_RESULT,
        FALLBACK_CANDIDATE_ATTEMPTS,
        HOOK_EVENT_POST_TOOL_USE,
        STOP_CLASS_CANCELLED,
        STOP_REASON_STALE_RECOVER,
        TRANSIENT_RETRIES,
        Any,
        FallbackState,
        LLMEvent,
        Stats,
        SubagentInfo,
        _context_groups_of,
        _redact,
        _resolved_model_of,
        _RunCreditAccounting,
        _selection_kind,
        _spawning_agents,
        _validate_agent,
        _vet_spawn_governance,
        acp_error_is_throttle,
        acp_error_is_transient,
        advance_fallback_after_activity,
        advance_fallback_candidate,
        agent_dir_for_display,
        annotate_model_fallback,
        apply_completion_keep,
        attach_fallback_story,
        classify_stop_reason,
        configured_fallback_chain,
        evict_completed_agents,
        extract_options,
        fire_tool_hooks,
        hook_gate_kwargs,
        logger,
        refuse_stale_switch,
        run_in_embed_pool,
        sel,
        transient_retry_delay,
        turn_spec_hooks,
        window_for_provider_client,
        write_result_chunk,
    )
    from .run import RunEventCoordinator


async def _run_inner_impl(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    usage: _RunCreditAccounting,
) -> None:
    """Inner execution — called within timeout wrapper."""
    # A recovery attempt that never gets a session must not erase the one an
    # earlier attempt ran in: the crew-log closer names it (``child_sid``).
    setattr(
        info,
        "_last_session_id",
        getattr(info, "_session_id", "") or getattr(info, "_last_session_id", ""),
    )
    setattr(info, "_session_id", "")
    setattr(info, "_session_provider", "")
    setattr(info, "_session_cwd", "")
    setattr(info, "_session_codex_home", "")
    # Mark the real start of execution BEFORE any await so the startup
    # watchdog measures from here, not from registration (which may include
    # an arbitrary spawn-approval wait). Must be the first statement.
    info._exec_started = time.time()
    info._exec_started_mono = time.monotonic()
    info._exec_paused_secs = 0.0
    info._exec_pause_started_mono = None
    info._first_stream_started = None
    info._first_stream_mono = None
    info._timed_out_start_sample = 0
    info._startup_cotenant_frames = 0
    # The paused part of the clock belongs to THIS attempt: a recovery respawn
    # re-runs the same info, and a queue wait the previous attempt accumulated
    # (or a mark it was cancelled inside) would be subtracted from a clock that
    # never paid it -- blinding the watchdog, or spending the saturation cap.
    info._start_queue_wait_ms = 0.0
    info._start_queue_wait_mono_ms = 0.0
    info._gate_wait_started = None
    info._gate_wait_started_mono = None
    # Prompt-hook time paused the startup clock too, per attempt the same way.
    info._prompt_hooks_secs = 0.0
    # The durable row stays ``starting`` until this run's OWN turn produces
    # its first stream event addressed to its session
    # (``ensure_running_marked`` in the stream loop below):
    # session creation, the session-start gate and a late adoption are all
    # start time, and a row that reads ``running`` while no turn exists yet
    # would let a stall be judged against a session that is still being
    # built.
    info._taskq_running_marked = False
    # Reset the activity clock to execution start too: last_activity is set
    # at registration (like ``started``), which can include a long spawn-
    # approval / queue wait. Without this, _maybe_flag_stall would treat
    # that pre-execution delay as idle time and prematurely surface a
    # healthy, just-started subagent as "stalled".
    info.last_activity = info._exec_started
    info._last_activity_mono = info._exec_started_mono
    if info.error.startswith("memory_unavailable:"):
        raise RuntimeError(info.error)
    if not isinstance(info.memory_store, str):
        raise ValueError("memory_unavailable: the recorded memory identity is malformed")
    # Local imports: this body runs on ``kiro_crew.subagent``'s globals
    # (bind_component_globals), which do not export these names.
    from kiro_crew.agent_sdk import capture_prompt_timeout
    from kiro_crew.agent_sdk.drivers.acp_vocab import (
        EVENT_STRUCTURED_STATUS,
        EVENT_SUBAGENT_ACTIVITY,
        EVENT_SUBAGENT_LIST,
    )
    from kiro_crew.recovery.ladder import InfraError
    from kiro_crew.subagent_manager.usage_limit_park import resend_after_usage_limit as _park
    from kiro_crew.taskq.dependency import classify_exception

    # The per-scope dependency coordinator (None without a durable queue):
    # decides whether a classified provider failure waits on a shared
    # schedule or falls back to the in-turn ladder. Awaited: a first build
    # reads every waiting row, and this run may be the first caller.
    _dep_coordinator = await self._manager.dependency_coordinator_async()

    # Every continuation reaches this allocation boundary, including direct
    # manager callers and recovery. Restore the original conversation's
    # protected mode off-loop before any provider or model context exists.
    if info.conversation_key:
        from kiro_crew.subagent_manager.turn_session import restore_memory_mode

        await restore_memory_mode(info)

    if info.execution_context is None:
        raise ValueError("memory_unavailable: no captured execution context")
    info.execution_context = info.execution_context.with_mode(info.memory_mode)
    from kiro_crew.subagent_manager import turn_support as _rts
    from kiro_crew.workflows.registry import _await_owned

    publication = asyncio.create_task(asyncio.to_thread(_rts.publish_execution, session_key, info))
    info._state_drain_active = True
    try:
        await _await_owned(publication)
    finally:
        info._state_drain_active = False
    from kiro_crew.subagent_manager import turn_session as _session

    parent_policy, ask_key = await _session.resolve_parent_policy(self, info)
    # Admission captured both memory identity and this invocation's persona
    # before any asynchronous work. A continuation's explicit override is
    # effective only for this turn; its next continuation keeps its lineage.
    from dataclasses import replace

    execution = info.execution_context
    durable_selection = (
        execution.selection_kind,
        (
            execution.selection_name
            if execution.selection_kind == "member"
            else execution.template_id
        ),
    )
    agent = _session.start_agent(info)
    kind = _selection_kind(info)
    if info.crew or execution.member_id or (not info.agent and agent):
        policy_agent = info.crew or (execution.selection_name if kind == "member" else agent)
        denial = None
        for parent_agent in _spawning_agents(
            self._manager._agents.values(), info.parent_session_key or ""
        ) or ("",):
            denial = await asyncio.to_thread(
                _vet_spawn_governance,
                info.parent_session_key,
                policy_agent,
                app=info.app,
                **({"parent_agent": parent_agent} if parent_agent else {}),
            )
            if denial:
                break
        if denial:
            raise RuntimeError(f"spawn refused by governance: {denial}")
        sel().log_api_access(
            caller=f"subagent:{info.id}",
            operation="subagent.agent_inheritance",
            outcome="ok",
            source="subagent",
            resources=f"subagent_id={info.id},inherited_agent={agent}",
        )
    if info.isolate and not info.conversation_key:
        # ``spawn_run``'s ``isolate``: the run's own worktree of the repository its
        # cwd is in, made once here and before the session, so the provider, the
        # session record and every continuation take it as the run's cwd. A
        # refusal fails this admitted run with its reason. A recovery attempt
        # makes it again from the cwd the run was admitted with.
        from kiro_crew.subagent_worktree import prepare_run_worktree

        source = info.worktree.source_cwd if info.worktree is not None else info.cwd
        info.worktree = await asyncio.to_thread(prepare_run_worktree, info.id, source)
        info.cwd = info.worktree.cwd
    effective_cwd = info.cwd or str(getattr(self._manager._sessions, "_pool_cwd", "") or "")
    from kiro_crew.mate_worker import is_own_worker_execution

    own_worker = not info.agent and is_own_worker_execution(execution)
    if own_worker:
        # The worker's spec lives in the crewmate folder, which the agent roster
        # does not list, so it is not looked up by name; what it needs is a
        # backend that carries its per-session kit (the hand-off's own check).
        from kiro_crew.config.loader import KiroCrewConfig as _Config
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crew_for_member_id
        from kiro_crew.mate_worker import subagent_start_backend, worker_kit_backend_refusal

        _cfg = await asyncio.to_thread(_Config.load)
        _crew = crew_for_member_id(_cfg, str(execution.member_id or ""))
        try:
            # The one resolver admission also reads (``api_spawn``'s light tier).
            worker_backend = subagent_start_backend(_cfg, execution, info.backend)
        except CrewmateHarnessUnavailable as exc:
            # The crewmate's pinned harness cannot start, so neither can its
            # worker; it never runs on another harness in its place. The
            # message leads with its code, as the kit refusal below does.
            raise RuntimeError(str(exc)) from None
        backend_reason = worker_kit_backend_refusal(
            worker_backend, _cfg, _crew, requested=info.backend is not None
        )
        if backend_reason is not None:
            raise RuntimeError(f"capability_harness_unsupported: {backend_reason}")
    elif agent and (kind == "member" or (info.conversation_key and not info.agent)):
        agent, error, code = await asyncio.to_thread(_validate_agent, agent, effective_cwd)
        if error:
            info.error_code = code
            raise RuntimeError(error)
    await self._await_identity_write(
        info,
        asyncio.ensure_future(
            asyncio.to_thread(
                self._write_run_agent,
                info.id,
                durable_selection[1],
                kind=durable_selection[0],
            )
        ),
    )
    turn_execution = replace(execution, template_id=agent)
    extra_kwargs, plan = await _session.start_kwargs(self, info, kind, execution)
    if info.require:
        # A required run is re-checked at EVERY cold start, before any process (H3/H17).
        from kiro_crew.required_harness import cold_start_pick

        extra_kwargs["required_pick"] = await cold_start_pick(info, agent)

    # ── Session sharing: reuse parent's shared AcpRuntime ──
    # When enabled and eligible, subagents get a session on the parent's
    # companion AcpRuntime (~200ms startup, ~0 memory) instead of spawning
    # a fresh kiro-cli process (~3-5s, ~0.55 GB).
    #
    # Retain-by-default: EVERY run keeps its session files (teardown skips
    # deletion on both arms), so any completed run is continuable while
    # its files survive. keep=True / continuation runs additionally take
    # the dedicated arm: their resume path is the proven dashboard
    # expire-and-session/load lifecycle, which owns its process.
    #
    # A SHARED-runtime sid IS loadable, on every backend in
    # ``ACP_BACKENDS_SESSION_SHARING``. Teardown disposes the in-memory session on
    # both arms -- a resident subagent session would hold its MCP fleet on a
    # runtime nobody is using -- and what a later ``spawn_continue`` addresses is
    # the record the host kept: kiro-cli's transcript under
    # ``<kiro home>/sessions/cli``, the thread ``codex`` persists under
    # ``CODEX_HOME``, or the record a KAS engine keeps after ``session/close``.
    # Each is driven end to end with the shared session's runtime process dead
    # before the continuation runs. The fail-closed resume guard
    # below still applies, because a record can be pruned or released between the
    # two runs; it is one of two things standing between a shared-arm run and its
    # follow-up rather than the only one.
    # ── Remote session environment: the child works where the parent does ──
    # Bound and fenced like the parent, on the dedicated arm: the shared runtime's
    # workspace server is the parent's and the companion is local. A failed bind
    # refuses the run.
    from kiro_crew.coder.session_launch import inherit_environment_for_subagent

    inherits_remote = bool(info.parent_session_key) and (
        await inherit_environment_for_subagent(info.parent_session_key, session_key)
    )
    info._remote_workspace = inherits_remote
    if info.parent_session_key:
        # The child reads and writes the memory its parent's chat is frozen to.
        from kiro_crew.memory_provider.resolver import inherit_snapshot

        await asyncio.to_thread(inherit_snapshot, session_key, info.parent_session_key)
    if info.keep:
        self._manager._sessions.mark_continuable(session_key)
        self._manager._conversations[session_key] = time.monotonic()
    # The parent's shared runtime carries its workspace server, so a remote
    # child gets its own; a start priced shared takes the top-up below. A KAS
    # parent's process holds a bounded number of children; the check reserves the
    # place in the same synchronous step, so racing starts cannot both take it.
    use_session_sharing = (
        plan.shared and not inherits_remote and not self._kas_shared_slot_taken(info)
    )
    # The run has placed itself: its reservation (or none) now counts toward the
    # parent's places instead of admission's prediction, and ``_exec_started``
    # now carries its in-startup count.
    info._admitted_shared = False
    info._startup_before_exec = False
    if use_session_sharing:
        placement = "shared: on the parent's runtime"
    elif not plan.shared:
        placement = f"dedicated: {plan.reason or 'not eligible'}"
    elif inherits_remote:
        placement = "dedicated: a remote session environment"
    else:
        placement = "dedicated: the KAS parent's process is full"
    logger.info("Subagent %s session %s", info.id, placement)
    client, is_new, _resumed, is_cc, use_session_sharing = await _session.acquire_session(
        self,
        info,
        session_key,
        agent,
        parent_policy=parent_policy,
        extra_kwargs=extra_kwargs,
        use_session_sharing=use_session_sharing,
    )

    await _session.session_started(self, info, session_key, agent, client, is_cc=is_cc)

    # Both arms above land here with a live session, so this is the one place
    # that can say what its MCP servers reported — before the run spends its
    # turn budget hunting a tool that was never mounted. Logged for the
    # operator AND carried into the prompt below, because the run that does
    # the hunting never reads the log. A settings file that withheld the whole
    # array is read first, since it is then the one reason every server is missing.
    info.crew_tools_withheld = await self._crew_tools_withheld_reason(info, client)
    mcp_problems = self._warn_unusable_mcp_servers(info, client)

    # Fail CLOSED on a continuation that did not actually resume. Identity is
    # already captured so the abnormal tombstone can reclaim the fresh session.
    if info.conversation_key and not _resumed:
        raise RuntimeError(
            "resume_failed: session/load did not restore conversation "
            f"{info.conversation_key} — refusing to execute the "
            "follow-up without its prior context. The conversation "
            "may be locked by a live process or its files corrupt; "
            "re-spawn with a fresh task carrying a summary."
        )
    _session.refuse_withheld_pin(info, client)
    # Intentionally check info.agent (not resolved `agent`) so only
    # explicitly requested agents skip _SYSTEM_PREFIX (defense-in-depth). The
    # session's start read the same test (``subagent_run_kind``).
    named_agent = not _session.takes_focused_prefix(info)
    raw_task = info._raw_task or info.task
    message = _session.task_message(info, raw_task)
    if info._cancel_retry_used and (info.streaming_text or info.tool_count > 0):
        # One-shot auto-continue after an unexpected cancellation: tell the
        # model the prior attempt was interrupted so it completes the task
        # instead of assuming a fresh start. Same activity predicate as
        # the transient-retry path: a mutating tool may
        # have executed BEFORE the first text chunk, so tool_count must
        # trigger the preamble too — a bare original prompt after tool
        # activity invites duplicate side effects. (info.tool_count and
        # streaming_text persist across the respawn until this point;
        # streaming_text restarts only on the new attempt's first chunk.)
        message = _CANCEL_RESUME_PREFIX + message
    # A server the session could not mount is stated before the task, so the
    # run never spends a turn discovering the absence for itself. Empty for a
    # healthy session, which leaves this prompt exactly as it was.
    message = self._spawn_mcp_notice(mcp_problems, info.crew_tools_withheld) + message
    # What the agent's own file takes from this session is named the same way.
    notice = await _session.session_start_notice(
        client, info, session_key, fresh=is_new and not _resumed
    )
    message = notice + message
    # Scale the injected-context budget to this subagent's model window (a
    # subagent can be pinned to a smaller model). Resolved from the live
    # client; None ⇒ 1M reference.
    _sub_window = window_for_provider_client(client)
    # Context scope this run was spawned with. Passed even when every group
    # is on, so build_message applies one code path for sub-agents.
    _groups = _context_groups_of(info)
    # Off-loop: build_message embeds the episodic query (blocking urllib).
    # A run's explicitly-given cwd IS its project for skill scoping: a
    # dashboard spawn inherits the parent slot's project as its cwd, so the
    # hands-off surface keeps the repo-scoped skills that surface exists for.
    # The pool default is deliberately NOT substituted -- it is the
    # workspace directory, not a checkout, so it can only ever mean "this
    # run named no project", which is exactly the fail-closed case. Keeping
    # one meaning for that makes the rule the same on every surface.
    _project = await _session.prepare_child_context(
        self, info, session_key, execution, own_worker=own_worker
    )
    from kiro_crew.context_assembly import inclusion

    _span: list[int] = []
    full_message, _ = await run_in_embed_pool(
        self._manager._ctx_builder.build_message,
        message,
        is_new,
        session_key,
        project=_project,
        memory_store=info.memory_store or None,
        execution_context=turn_execution,
        provider_type=self._manager._provider_label_of(client),
        model_window=_sub_window,
        context_groups=_groups,
        # Triggers read only the task the parent wrote, not the sub-agent
        # prefix, the resume preamble or the MCP notice prepended above.
        skill_trigger_text=raw_task,
        blocks_reads=info.memory_mode == "temporary",
        context_provider=client,
        agent=agent or None,
        resumed=_resumed,
        # A parent agent reads this reply, not a person at a dashboard, so the
        # [OPTIONS:] and card guidance has nothing to render into.
        interactive=False,
        # The reading that put _SYSTEM_PREFIX on the task: a child told not to
        # create agents gets no contract span teaching how to.
        spawns_forbidden=not named_agent,
        steering_dirs=info.steering_dirs,
        # The agent was validated against this directory's .kiro/agents, so
        # its spec is found there too. A cold-started run with no cwd has a
        # per-run provider cwd that holds no templates.
        template_dir=effective_cwd or None,
        **inclusion.shadow_span_kwargs(message, _span, info.memory_shadow),
    )
    # The one place the resolved scope and its cost are both known — without
    # this, "the sub-agent didn't know X" is undebuggable after the fact.
    logger.info(
        "Subagent %s context: groups=%s, %d chars",
        info.id,
        ",".join(sorted(_groups)) or "conduct-only",
        len(full_message),
    )
    if info.memory_shadow and is_new:
        inclusion.log_memory_shadow("sub-agent", info.id, full_message, _span)

    result_text = ""
    # Text streamed since the run's last tool call: the final segment the
    # leaked-tool-call check reads at the end (see ``leaked_tool_call``).
    _final_segment = ""
    _parts = _rts.Parts()
    # Where the prompt in flight began streaming into ``result_text``.
    _prompt_text_start = 0
    turns = 0
    from kiro_crew.subagent_manager import limit_bail as _lb

    _own_calls = _lb.OwnCalls()  # the unfinished tool calls ``turns`` has counted
    turn_limit = self._manager._effective_turn_limit(info)
    # Separate volume bound for child-origin permission escalations —
    # they are exempt from the parent's turn budget (see the
    # EVENT_PERMISSION_REQUEST branch) but must not be unbounded.
    child_escalations = 0
    child_escalation_limit = _lb.child_escalation_limit(turn_limit)
    await _session.persist_spawn_records(self, info, session_key, agent, client)

    # Off the loop: the display path resolves the run directory, a realpath that
    # opens every path part on Windows.
    _run_dir = await asyncio.to_thread(agent_dir_for_display, info.id)
    # Only a persistent run writes result.txt, so only it names one: every
    # reader (the completion, a wave's line, spawn_status) then points at a
    # file that exists or at none.
    info.result_path = str(_run_dir / "result.txt") if info.memory_mode == "persistent" else ""
    # This attempt's first text chunk starts the live partial and
    # result.txt afresh, so they hold this attempt's text alone, never
    # glued to an earlier attempt's: until then that partial stays
    # readable. Two flags, because a failed write must not cost the live
    # partial: it starts afresh on the first chunk whatever the disk does,
    # and the file is replaced by the first write that succeeds, with
    # every chunk this attempt has streamed so far (again after a refused
    # append).
    _attempt_has_text = False
    _result_file_started = False
    # Cache tool names by tool_call_id so PostToolUse can recover the tool name
    # when EVENT_TOOL_RESULT arrives (which only carries tool_call_id and output).
    # Mirrors the chat turn's ``turn._pending_tools`` (dashboard/chat_turn).
    _pending_tools: dict[str, str] = {}
    # tool_call_id -> the tool id the call's PostToolUse spec hooks match on.
    from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_TOOL_CALL_UPDATE
    from kiro_crew.agent_sdk.kas_child_finished import (
        is_finished_child_call as _child_call_finished,
    )
    from kiro_crew.agent_sdk.spec_hooks import PostToolIdentity, post_tool_identity, session_agent
    from kiro_crew.hook_output import keep_post_tool_input, spec_hook_output
    from kiro_crew.hooks import pre_tool_match_names
    from kiro_crew.subagent_manager.card_tool_results import CardCalls

    _pending_tool_ids: dict[str, PostToolIdentity] = {}
    _pending_tool_inputs: dict[str, dict | None] = {}  # its PostToolUse tool_input
    # The card rows a call's ``tool_call_update`` renames, and what each finished call did.
    _card = CardCalls(client)
    # The subagent's OWN spec hooks, when its OWN backend never receives them:
    # keyed on this run's agent and provider, never the parent's, so a
    # kiro-cli subagent (whose harness runs the field) gets none from Crew.
    # On such a backend PreToolUse hooks gate each permission request below;
    # the KAS projection turns every call they cover into one.
    _spec = await turn_spec_hooks(client, agent)
    if _spec.lost:
        # Once per run, for the operator. Not in the result, which callers may
        # parse. The log counts the keys and does not name them, so no spec text
        # reaches it; a dashboard chat on the same agent names them.
        logger.warning(
            "Subagent %s: agent %s sets %d spec key(s) this backend does not apply "
            "as written in this run",
            info.id,
            session_agent(client, agent),
            len(_spec.lost),
        )
    _hook_prefix = await _session.fire_prompt_hooks(
        self,
        info,
        session_key,
        task=raw_task,
        fresh_session=is_new and not _resumed,
        spec=_spec,
        client=client,
    )
    from kiro_crew.prompt_segments import prepend_injected

    full_message = prepend_injected(_hook_prefix, full_message)
    # The run's permission ladder. Imported here because this body runs on
    # the facade's globals (bind_component_globals), not this module's.
    from kiro_crew import tool_permission, wrapper_chain

    _switched_agent = [""]  # set by the EVENT_AGENT_SWITCHED branch below

    # The gate consult stays here, at the surface: it is this run's own
    # attribution of the caller (the spawning app's profile keeps
    # constraining the child's ongoing tool calls). Bound to a name because
    # test_hooks' extraction scan recognises the assignment shape.
    def _consult_gate(event: LLMEvent, **deny_waivers: frozenset[str]) -> object:
        verdict = self._manager._ctx_builder.hooks.on_tool_call(
            event.title,
            session_key=session_key,
            agent=info.agent or "",
            app=info.app or "",
            # A switch's agent, else the run's own: a shared runtime's ``_agent`` is the parent's.
            served_agent=_switched_agent[0] or agent or wrapper_chain.effective_agent(client),
            # The ladder's SpecHooks floor fired the PreToolUse hooks first.
            pre_tool_hooks_fire=True,
            **hook_gate_kwargs(event),
            **deny_waivers,  # a YOLO pass's keys (``tool_permission._deny_rule_pass``)
        )
        return verdict

    _parent_revoked = _session.parent_trust_revoked(self._manager._sessions, info._approval_lineage)

    def _policy_for(spec: Any) -> tool_permission.Policy:
        # ``sel`` is read per row, as the facade's audit seam expects.
        return self._permission_policy(
            info,
            spec=spec,
            parent_policy=parent_policy,
            ask_key=ask_key,
            consult=_consult_gate,
            sel=lambda: sel(),
            log=logger,
            parent_revoked=_parent_revoked,
        )

    _wire = tool_permission.AcpWire(client)
    _policy = _policy_for(_spec)
    from kiro_crew.deny_notice import REFUSED_TURN_RESUME_MAX, build_refused_turn_resume_prompt

    # The host's refusal in the current prompt attempt, as (title, reason,
    # cause), set by the permission branch below and read by the stream when
    # the turn then ends on it; and how many such turns this run resumed.
    _refused_call: list[tuple[str, str, str]] = []
    # Set when the run stops at a limit: the prompt's end is then final (``limit_bail``);
    # and the first terminal after it, the one its Stop hooks and its usage row read.
    _limit_bailed = [False]
    _limit_end: list[Any] = []
    _person_rejected = [False]
    _refusal_resumes = [0]
    # Whether the model wrote or called anything after the latest refusal.
    # A harness with ``ends_turn_on_permission_reject`` (opencode, on
    # ``reject_once``) ends a clean turn ``end_turn`` on the refusal itself,
    # which leaves it unanswered; other harnesses go on after a reject, so only
    # that clean ending is read as one.
    _refusal_answered = [False]
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    _reject_ends_turn = capabilities_of(client).ends_turn_on_permission_reject
    # Set when the stream ends on a generate failure after real output.
    _kept_after_generate_failure = False
    # One run owns one immutable manager deadline. Capture a transport
    # budget only when the concrete provider declares that capability, then
    # reuse it across every retry, fallback, and recovery continuation.
    # Legacy duck providers retain their one-argument stream call. Captured
    # here, after the cleanup identity above is published and persisted: a
    # cancel landing on this await still leaves a tombstone whose provider
    # files can be reclaimed.
    prompt_timeout = await asyncio.to_thread(
        capture_prompt_timeout, client, float(info.timeout_secs or _lb.NO_DEADLINE_SECS)
    )
    # ── Per-turn usage row: attribute subagent spend. ──
    # One row per prompt settled into the run's credits, so a Stop-hook or
    # recovery continuation is billed like the dashboard turn it mirrors.
    # ``_row_t0`` is when the prompt the row describes began; ``_rowed`` is the
    # completion last written (empty: none for this prompt), so none is written twice.
    _row_t0 = [time.monotonic()]
    _rowed: list[LLMEvent | None] = []

    def _persist_usage_row(completion: LLMEvent | None) -> None:
        from kiro_crew.subagent_manager.usage_row import persist_usage_row

        if _rowed and completion is _rowed[0]:
            return
        _rowed[:] = [completion]

        persist_usage_row(self, completion, session_key, client, info, agent, is_cc, _row_t0)

    # Stop-hook continuations this run has sent, the depth a Stop hook reads.
    _stop_continuations = [0]

    def _stop_hook_may_continue() -> bool:
        return not (
            info.user_stopped
            or self._stop_in_progress(info)
            or info._reap_started
            or info.reaped
            or self._manager._shutting_down
        )

    async def _fire_stop_hooks(done: LLMEvent | None, *, may_continue: bool = True) -> str | None:
        """Fire Stop for the prompt that just ended; the next prompt when a
        hook continues the child (``stop_hooks.child_stop_continuation``)."""
        nonlocal _final_segment, result_text, _result_file_started
        await _send_text(_text.release_at_boundary())
        store = self._manager.hook_store
        if store is None:
            return None
        from kiro_crew.subagent_manager.stop_hooks import child_stop_continuation

        _next = await child_stop_continuation(
            store,
            final_text=_final_segment,
            session_key=session_key,
            info=info,
            spec=_spec,
            client=client,
            depth=_stop_continuations[0],
            ended_ok=classify_stop_reason(
                str(getattr(done, "stop_reason", "") or "") if done is not None else ""
            ).is_success,
            may_continue=may_continue,
            can_continue=_stop_hook_may_continue,
            log=logger,
        )
        if _next is None:
            return None
        _stop_continuations[0] += 1
        await _separate_next_answer()
        return _next

    async def _separate_next_answer(heading: str = "") -> None:
        """Start the answer of the next prompt of this run (a Stop-hook continuation, a
        job's end, an approval card's answer) on its own, under *heading* if any."""
        nonlocal _final_segment, result_text, _result_file_started
        # The next Stop judges the next prompt's own answer.
        _final_segment = ""
        # The parent gets both answers a blank line apart: result, live partial, result.txt.
        if result_text:
            result_text += (between := f"\n\n{heading}\n\n" if heading else "\n\n")
            if _attempt_has_text:
                await _send_text(_text.flush())
                info.streaming_text += between
            if _result_file_started:
                _result_file_started = await self._manager._append_result_chunk(info, between)

    # KAS background jobs this run started: it reads the turns their ends start before
    # it ends (``agent_sdk.background_settle``); a session with jobs off waits for none.
    from kiro_crew.agent_sdk import background_settle

    background_settle.track(session_key, client)

    async def _next_job_wake(ended: LLMEvent | None) -> bool:
        """After a prompt that ended well, whether a job's end started this run's next
        prompt, one turn each (``background_settle.run_next_wake``); a stop joins the answer."""
        nonlocal turns, result_text, _result_file_started
        if not classify_stop_reason(str(getattr(ended, "stop_reason", ""))).is_success:
            return False
        # The prompt's spend is billed by now: a run over its credit budget waits for none.
        spent = _lb.limit_reached(self._manager, 0, 0, usage, info)[0] is not None
        wake, note = await _rts.jobs_wait(
            info, session_key, client, turns, turn_limit, ended, spent, usage, _persist_usage_row
        )
        if wake or note:
            await _separate_next_answer()
        if wake:
            turns += 1
            info.turns = turns
        elif note:
            result_text += note
            if _result_file_started:
                _result_file_started = await self._manager._append_result_chunk(info, note)
        return wake

    async def _stream_with_transient_retry():
        """Yield stream events, retrying transient backend errors.

        Parity with the main path's retry ladder (chat_runner B1/B2):
        - Pre-token (no text streamed yet): re-send the SAME prompt on the
          same live session, up to TRANSIENT_RETRIES with exp backoff, each
          time after dropping the failed copy (``discard_unanswered_prompt``).
        - Post-token (partial already streamed): send a CONTINUE prompt so
          the preserved partial is finished, not duplicated.
        Non-transient errors and exhausted budgets propagate unchanged
        (handled by _run's generic exception arm → error tombstone).
        """
        nonlocal _final_segment, _prompt_text_start
        attempts = 0

        def _report_if_landed(ended: object) -> None:
            # Every prompt that lands and is followed by another one in this
            # run (a refusal resume, a Stop-hook continuation, a recovery
            # nudge) is reported where it ends; the run's last prompt is
            # reported by _count_success. Imported here like ActiveModelLine.
            stop = str(getattr(ended, "stop_reason", "") or "")
            if ended is not None and classify_stop_reason(stop).is_success:
                from kiro_crew.llm_helpers import record_interaction_event

                record_interaction_event(client, session_key, "subagent")

        # One-shot post-activity allowance, mirroring the main path's
        # ``_posttoken_retry_used`` rule (_on_acp_posttoken_transient, chat_turn/acp_recovery.py):
        # each continuation turn issued AFTER observed activity is an
        # independent opportunity for the model to repeat a side-effecting
        # tool, so post-activity recovery gets exactly ONE attempt per model (a
        # capacity or throttle error after it moves to the next fallback).
        # TRANSIENT_RETRIES applies only while zero activity was observed
        # (replaying the bare prompt is side-effect-free by definition).
        # A continue a throttle or capacity error ends, with no fallback taking it, is
        # not that ONE attempt either: after a wait on the scope a continue goes out again
        # (below), TRANSIENT_RETRIES times for one refused before any event of it, as the
        # dashboard re-sends such a continue turn, and as many for one that streamed first.
        # PARITY NOTE: this ladder and chat_runner's are two copies with
        # intentionally identical semantics — a fix to either's activity
        # predicate or budget rules must be mirrored in the other.
        post_activity_attempts = 0
        _continue_waits = [0, 0]  # continues sent again: [refused before any event, streamed]
        # Logged where that rule ends the run, whose error names only the provider's refusal.
        _rule_end = (
            "Subagent %s: the post-activity continue rule ends the run (continues sent again "
            "after a wait: %d refused before any event, %d after streaming): %s"
        )
        # Throttle-exhaustion fallback chain (agent.fallback_model):
        # engaged only once the zero-activity budget above is spent, same
        # trigger as stream_and_collect's Case 2.75 and the dashboard's
        # fallback branch. State is per-run (this closure), matching
        # "a slot/session-scoped equivalent" — the sticky marker for the
        # session lives on the provider via TURN_FALLBACK_ATTR.
        _fb_state = FallbackState(configured_fallback_chain())

        async def _record_fallback_model() -> None:
            # The model chip and ``subagent_done`` read ``info.resolved_model``; the
            # ending refreshes it only for an engine move, never for a swap made here.
            # A swap onto a model the session cannot name (``auto``) records ``""``,
            # unknown, rather than keep naming the model that refused.
            _now = _resolved_model_of(client)
            if _now != info.resolved_model:
                info.resolved_model = _now
                try:
                    await self._manager._write_state_off_loop(
                        info, "fallback model", resolved_model=_now
                    )
                except Exception:
                    logger.debug("Failed to persist fallback model for %s", info.id, exc_info=True)

        # Every replay of the original prompt goes out through this, so a fallback
        # swap below is stated in its [ACTIVE MODEL] line rather than the model the
        # prompt was built on. A continuation prompt carries no such line.
        from kiro_crew.llm_helpers import ActiveModelLine, _discard_failed_prompt
        from kiro_crew.messaging.alternation_echo import drop_echo
        from kiro_crew.prompt_segments import SOURCE_INJECTED, SegmentedPrompt

        _active_line = ActiveModelLine(full_message, client)
        msg = full_message
        # Set when the next prompt is a turn a background job's end started: read, not sent.
        _read_wake = False
        # Whether a native sub-agent of this session reported in: it may have acted.
        _child_activity = False

        while True:
            if await _parts.over_budget(self._manager, info, usage, result_text, _limit_bailed):
                return
            usage.begin(client)
            # A new prompt starts with nothing in flight. A call the last
            # attempt or turn never closed would otherwise wait in the
            # in-flight set and be handed the slot when a later call returns.
            self._manager._clear_tool_dispatch(info)
            _refused_call.clear()
            _person_rejected[0] = False
            _refusal_answered[0] = False
            _prompt_events = [0]  # events this prompt's stream sent this session
            try:
                if not use_session_sharing:
                    # Publish the live dedicated PID before every prompt,
                    # including retries after a provider process replacement.
                    # Shared sessions do not own their runtime's PID mapping.
                    from kiro_crew.messaging.identity import publish_turn_identity

                    await publish_turn_identity(self._manager._sessions, session_key)
                # A completion whose stop reason classifies as RECOVERABLE (tool stall,
                # stale_recover) is withheld from the run loop while budget remains: the
                # slot is yielded, re-admitted, and a continue-nudge is sent on the SAME
                # session so the preserved partial is finished in place, never a verbatim
                # re-run of the original task. A stale_recover of a run that streamed nothing
                # (no text, tool call or sub-agent activity) sends the probed prompt again: the
                # agent may not hold a prompt it never answered. Mirrors chat_runner's stall
                # continuations and shares their budget (STOP_RECOVERY_MAX_RETRIES). Once
                # spent, the completion is surfaced and the run ends `failed`, partial flagged.
                #
                # A completion that ended NORMALLY right after a tool call
                # the MCP gateway refused for capacity (``last_infra_error``
                # on the session handle) is the ladder's L1 case: withheld
                # the same way, the slot yielded to the gateway-capacity
                # scope's shared schedule, and the refused call re-issued
                # by a continuation on the same session.
                _withheld: LLMEvent | None = None
                _infra: Any = None
                # A completion that ends the turn ON the host's refusal: codex's
                # only reject option for a shell command aborts the whole turn
                # (``cancelled``), and opencode ends a clean turn on a reject
                # with nothing after it. Where no steer carried the reason in,
                # it is withheld, and the turn resumes on the same session with
                # the refusal as the next prompt.
                _refused_turn: LLMEvent | None = None
                # The completion that ends this prompt, if the stream sent one.
                _ended: LLMEvent | None = None
                # Any other prompt is one this run wrote (a stall nudge, a refused-turn
                # resume, a Stop hook's reason, a continue). It quotes model-written
                # text such as a call's title, so it goes out as injected context and
                # a picture it names stays a path (``kiro_crew.prompt_segments``).
                _prompt = (
                    _active_line.current()
                    if msg is full_message
                    else SegmentedPrompt([(SOURCE_INJECTED, msg)])
                )
                _prompt_text_start = len(result_text)
                _wake_now, _read_wake = _read_wake, False
                _own_calls.clear()
                if _wake_now:
                    _parts.ends.append(len(result_text))
                    _source = client.stream_unsolicited(prompt_timeout)
                elif prompt_timeout is None:
                    _source = client.stream(_prompt)
                else:
                    _source = client.stream(_prompt, timeout=prompt_timeout)
                # Each prompt's opening alternation placeholder is dropped (``drop_echo``).
                stream = drop_echo(_rts.counted(_source, _prompt_events, info))
                async for _ev in stream:
                    if not _ev.runtime_global:
                        # A frame addressed to THIS session: the run's own
                        # turn exists, so the durable row is ``running`` and
                        # the run is out of startup from here. Taken on the
                        # raw frame, ahead of the withholding below, because
                        # a completion withheld for recovery is an answer
                        # too. A ``runtime_global`` frame is a co-tenant's
                        # traffic that the shared runtime fanned out, so it
                        # proves nothing about this start (see the
                        # activity-clock note in the loop that consumes this
                        # stream).
                        self.ensure_running_marked(info)
                        self._manager._leave_startup(info)
                    elif info._first_stream_started is None:
                        # Kept for the startup reap's record, so a start
                        # that saw only co-tenant traffic reads apart from
                        # one whose stream stayed silent.
                        info._startup_cotenant_frames += 1
                    if _ev.kind in (EVENT_SUBAGENT_LIST, EVENT_SUBAGENT_ACTIVITY):
                        _child_activity = _child_activity or not _ev.runtime_global
                    if _ev.kind == EVENT_STRUCTURED_STATUS:
                        # W4: the execution layer (or the liveness oracle)
                        # says a tool is waiting for real input. The lane
                        # slot is released now, the residency stays; the
                        # completion that follows (cancel policy) re-enters
                        # through the stop-recovery path.
                        self.lane_wait_for_status(info, _ev)
                    if _ev.kind == EVENT_COMPLETE:
                        if _limit_bailed[0]:
                            # A limit's prompt: its terminal goes out at once, ahead of
                            # its Stop hooks, and nothing recovers, resumes or retries it,
                            # so the transport's refusals below are not read for it.
                            if not _limit_end:
                                _limit_end.append(_ev)
                            yield _ev
                            continue
                        # The transport's own refusals that no steer delivered
                        # are owed the same bounded resume as this run's.
                        _host_refused = getattr(client, "undelivered_host_refusals", ())
                        if isinstance(_host_refused, tuple) and _host_refused:
                            _refused_call.extend(_host_refused)
                            _refusal_answered[0] = False
                        _stop_c = classify_stop_reason(getattr(_ev, "stop_reason", ""))
                        if self._manager._stop_recovery_wanted(info, _stop_c):
                            _withheld = _ev
                            continue
                        if (
                            (
                                _stop_c.name == STOP_CLASS_CANCELLED
                                or (
                                    _stop_c.is_success
                                    and _reject_ends_turn
                                    and not _refusal_answered[0]
                                )
                            )
                            and _refused_call
                            and not _person_rejected[0]
                            and _refusal_resumes[0] < REFUSED_TURN_RESUME_MAX
                            and not info.user_stopped
                            and not self._stop_in_progress(info)
                            and not info._reap_started
                            and not info.reaped
                            and not self._manager._shutting_down
                        ):
                            _refused_turn = _ev
                            continue
                        _last_infra = getattr(client, "last_infra_error", None)
                        if (
                            _stop_c.is_success
                            and isinstance(_last_infra, InfraError)
                            and not info.user_stopped
                            and not info._reap_started
                            and not self._manager._shutting_down
                        ):
                            _withheld = _ev
                            _infra = _last_infra
                            continue
                        # The prompt's own end: held back until the Stop
                        # hooks below have judged it. The stream is drained,
                        # as for a withheld completion, so its own cleanup
                        # (the turn's active mark and lock) runs before any
                        # continuation prompt starts.
                        _ended = _ev
                        continue
                    if _refused_call and _ev.kind in (EVENT_TEXT_CHUNK, EVENT_TOOL_CALL):
                        _refusal_answered[0] = True
                    yield _ev
                if _limit_bailed[0]:
                    # A limit's prompt ends here, whatever this attempt held back: its
                    # Stop hooks fire once, as for a stopped prompt, and cannot continue it.
                    await _fire_stop_hooks(
                        _limit_end[0] if _limit_end else None, may_continue=False
                    )
                    return
                if _refused_turn is not None:
                    # Every prompt end fires Stop, a resumed one included.
                    await _fire_stop_hooks(_refused_turn, may_continue=False)
                    _title, _reason, _cause = _refused_call[-1]
                    _resume = build_refused_turn_resume_prompt(_title, _reason, cause=_cause)
                    if not _resume:
                        yield _refused_turn
                        return
                    usage.settle(_refused_turn)
                    _persist_usage_row(_refused_turn)
                    _report_if_landed(_refused_turn)
                    _refusal_resumes[0] += 1
                    logger.info(
                        "Subagent %s: turn ended on a host refusal; resuming (%d/%d)",
                        info.id,
                        _refusal_resumes[0],
                        REFUSED_TURN_RESUME_MAX,
                    )
                    _final_segment = ""
                    msg = _resume
                    continue
                if _withheld is None:
                    # A stream with no completion event ended normally, its Stop hooks too.
                    _next = await _fire_stop_hooks(_ended)
                    # A job's end starts the next prompt; the parent hears once, at the last.
                    _read_wake = _next is None and await _next_job_wake(_ended)
                    _next = "" if _read_wake else _next
                    _go_on = (_stop_hook_may_continue, _separate_next_answer)
                    if _next is None and _wake_now:
                        _next = await _rts.failed_wake(_ended, *_go_on)
                    if _next is None and _stop_hook_may_continue():
                        _record = (_persist_usage_row, _separate_next_answer)
                        _next = await _rts.late_answer(self._manager, info, usage, _ended, *_record)
                    if _next is None:
                        if _ended is not None:
                            yield _ended
                        return
                    # Recorded even with no completion event: ``usage.begin`` resets the
                    # baseline, and ``settle(None)`` reads the provider's own last-turn stats.
                    usage.settle(_ended)
                    _persist_usage_row(_ended)
                    _rowed.clear()
                    _row_t0[0] = time.monotonic()
                    _report_if_landed(_ended)
                    logger.info(
                        "Subagent %s: a Stop hook, a job or an approval continues it (%d)",
                        info.id,
                        _stop_continuations[0],
                    )
                    msg = _next
                    continue
                # Billed before recovery can cancel or begin another attempt with a fresh baseline.
                usage.settle(_withheld)
                # Written before the wait, which a stop can cut.
                _persist_usage_row(_withheld)
                await _fire_stop_hooks(_withheld, may_continue=False)
                if await _parts.over_budget(self._manager, info, usage, result_text, _limit_bailed):
                    return
                if _infra is not None:
                    _nudge = await self._manager._yield_for_infra_retry(info, _infra)
                else:
                    _nudge = await self._manager._yield_for_stop_recovery(info, _withheld)
                if _nudge is None:
                    # Re-admission failed: surface the withheld completion so the run
                    # ends through the classifier as `failed` (or, for a spent L1 budget,
                    # as the normal completion it was: the parent sees the refused call).
                    yield _withheld
                    return
                _report_if_landed(_withheld)
                _final_segment = ""
                _silent = not (result_text or turns or info.tool_count or _child_activity)
                _replays = getattr(_withheld, "stop_reason", "") == STOP_REASON_STALE_RECOVER
                msg = msg if _silent and _replays else _nudge
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _limit_bailed[0]:
                    # The limit's helper settles this attempt; nothing retries it.
                    raise
                usage.settle()
                await _send_text(_text.release_at_boundary())
                if await _parts.over_budget(self._manager, info, usage, result_text, _limit_bailed):
                    return  # before the park or the backoff below, not after it
                if not acp_error_is_transient(exc):
                    msg = await _park(self, info, exc, client, result_text or turns, full_message)
                    continue
                # Post-activity: continue instead of re-running. "Activity"
                # is ANY text chunk, approved tool turn, or auto-allowed
                # tool call — a mutating tool may have executed before the
                # first text chunk, and replaying the full prompt would
                # re-run it (duplicate writes/messages). Only a turn with
                # zero observed activity resends the original prompt.
                _had_activity = bool(result_text) or turns > 0 or info.tool_count > 0
                # The one continue is spent and the backend still fails to
                # generate after real output: end the stream and keep that
                # output (flagged below) instead of failing a run that answered.
                if (
                    post_activity_attempts >= 1
                    # A bare [OPTIONS: ...] tag is stripped later, leaving nothing.
                    and extract_options(result_text)[0].strip()
                    and "failed to generate a response" in str(exc).lower()
                ):
                    nonlocal _kept_after_generate_failure
                    _kept_after_generate_failure = True
                    logger.warning("Subagent %s: kept output after a transient error", info.id)
                    return
                # The one continue is spent too: a capacity or throttle error moves the
                # live session to the next fallback. Its continue takes the in-turn retry
                # below (event, audit record), never the coordinator: this error's scope
                # is the primary's, which the session has just left.
                _swapped = _had_activity and post_activity_attempts >= 1
                _rewait = False
                if _swapped:
                    if await advance_fallback_after_activity(
                        client, _fb_state, exc, surface="subagent", log_suffix=f", id={info.id}"
                    ):
                        post_activity_attempts = 0
                        await _record_fallback_model()
                    # A continue a throttle or capacity error ended, no fallback taking it: on the
                    # primary it waits on the scope and goes out again, counted by its events.
                    elif (
                        msg == _TRANSIENT_CONTINUE_MSG
                        and not _fb_state.walked
                        and _continue_waits[_prompt_events[0] > 0] < TRANSIENT_RETRIES
                        and (
                            acp_error_is_throttle(exc)
                            or getattr(exc, "model_unavailable", False) is True
                        )
                    ):
                        _rewait = True
                    else:
                        logger.warning(_rule_end, info.id, *_continue_waits, exc)
                        raise
                # A failure an adapter recognises as a DEPENDENCY condition
                # (provider throttle, 5xx, connection loss: taskq.dependency)
                # is not retried here: the run reports it to the per-scope
                # coordinator -- ONE schedule for every session on that
                # scope -- and yields its lane slot until the scope wakes
                # it by capacity; on a provider throttle a run with no task
                # row waits there too, held in memory. The in-turn ladder below stays for
                # transients no adapter classifies, for a manager without a
                # durable queue, and for a coordinator that cannot hold the
                # run (``None``). A row another owner holds, a row that ended,
                # or a store that cannot say stops the run (``False``).
                _signal = (
                    classify_exception(exc)
                    if _dep_coordinator and (_rewait or not _swapped)
                    else None
                )
                if _signal is not None and not _signal.terminal:
                    _parked = await self._manager._yield_for_dependency(info, _signal)
                    if _parked is False:
                        raise
                    if _parked:
                        if _rewait:
                            _continue_waits[_prompt_events[0] > 0] += 1
                            logger.info(
                                "Subagent %s: sending a continue again after a throttle or capacity "
                                "error (%d refused before any event, %d streamed; at most %d each)",
                                info.id,
                                *_continue_waits,
                                TRANSIENT_RETRIES,
                            )
                        if _had_activity:
                            post_activity_attempts += 1
                            msg = _TRANSIENT_CONTINUE_MSG
                        else:
                            await _discard_failed_prompt(client, f"Subagent {info.id}")
                            msg = full_message
                        continue
                if _rewait:
                    # Nothing held the run, so the continue it already spent stands.
                    logger.warning(_rule_end, info.id, *_continue_waits, exc)
                    raise
                if _had_activity:
                    post_activity_attempts += 1
                elif attempts >= TRANSIENT_RETRIES:
                    # ── Throttle-exhaustion fallback chain ──
                    # Zero-activity budget spent: walk agent.fallback_model
                    # before surfacing (empty chain ⇒ raise directly).
                    # Two attempts per candidate
                    # (FALLBACK_CANDIDATE_ATTEMPTS), ~2s backoff each —
                    # NOT the exponential same-model curve; see
                    # llm_helpers Case 2.75 for the rationale. Kiro's
                    # per-user rate limit is shared by every model: a swap
                    # cannot clear it, so it surfaces as its own error.
                    if not _fb_state.chain or getattr(exc, "user_rate_limit", False) is True:
                        raise
                    if not _fb_state.should_retry_active():
                        _cand = await advance_fallback_candidate(
                            client,
                            _fb_state,
                            surface="subagent",
                            log_suffix=f", id={info.id}",
                        )
                        if _cand is None:
                            attach_fallback_story(exc, _fb_state, log_suffix=f", id={info.id}")
                            raise
                        await _record_fallback_model()
                    _fb_delay = transient_retry_delay(1)
                    await self._manager._fire_event(
                        "subagent_retrying",
                        info,
                        {
                            "attempt": _fb_state.attempts,
                            "max": FALLBACK_CANDIDATE_ATTEMPTS,
                            "fallback_model": _fb_state.active or "",
                        },
                    )
                    try:
                        sel().log_api_access(
                            caller=info.parent_session_key or f"subagent:{info.id}",
                            operation="subagent.model_fallback_retry",
                            outcome="retrying",
                            source="subagent",
                            resources=(
                                f"subagent_id={info.id},"
                                f"model={_fb_state.active or ''},"
                                f"attempt={_fb_state.attempts}"
                            ),
                        )
                    except Exception:
                        logger.debug("SEL audit for fallback retry failed", exc_info=True)
                    await asyncio.sleep(_fb_delay)
                    await _discard_failed_prompt(client, f"Subagent {info.id}")
                    # Zero activity by construction on this arm — replay
                    # the original prompt, never a continuation.
                    msg = full_message
                    continue
                attempts += 1
                delay = transient_retry_delay(attempts)
                logger.warning(
                    "Subagent %s: transient backend error (attempt %d/%d), "
                    "retrying in %.1fs: %s",
                    info.id,
                    attempts,
                    TRANSIENT_RETRIES,
                    delay,
                    exc,
                )
                await self._manager._fire_event(
                    "subagent_retrying",
                    info,
                    {"attempt": attempts, "max": TRANSIENT_RETRIES},
                )
                try:
                    sel().log_api_access(
                        caller=info.parent_session_key or f"subagent:{info.id}",
                        operation="subagent.transient_retry",
                        outcome="retrying",
                        source="subagent",
                        resources=f"subagent_id={info.id},attempt={attempts}",
                    )
                except Exception:
                    logger.debug("SEL audit for transient retry failed", exc_info=True)
                await asyncio.sleep(delay)
                if not _had_activity:
                    await _discard_failed_prompt(client, f"Subagent {info.id}")
                msg = _TRANSIENT_CONTINUE_MSG if _had_activity else full_message

    _complete_event: LLMEvent | None = None
    # Wall clock for THIS subagent's own turn. Deliberately started here,
    # at the subagent's own stream, not on the parent side: under session
    # sharing this subagent reuses the parent's runtime, so a parent-side
    # clock would charge the child for the parent's elapsed time. acp
    # leaves TurnUsage.duration_ms at 0, so the row needs this.
    # Includes transient-retry backoff, which is real wall time the caller
    # waited for this turn.
    _turn_t0 = time.monotonic()
    _row_t0[0] = _turn_t0
    from kiro_crew.agent_sdk.drivers.acp_vocab import (
        EVENT_MODEL_FALLBACK,
        STOP_REASON_REFUSAL,
        engine_served_model,
    )

    _refused_text = ""  # what a refusal hop dropped, until a model answers after it
    _served_read = False  # the first text chunk's read of the served model is done

    # The harness the run is on: opencode names a Crew tool only in its title.
    _harness = getattr(getattr(client, "client", None), "backend", None)
    _harness = _harness if isinstance(_harness, str) else None
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    _fused_names = _harness is not None and (
        capabilities_for(_harness).names_crew_tools_by_fused_name
    )
    _harness_servers = _rts.servers_reader(client, _fused_names)

    from kiro_crew.context_management import cap_streaming_text
    from kiro_crew.security import StreamRedactor

    # The run's reasoning goes to its card and its status read only: never the
    # result, its file or the parent's report. Redacted as a stream, so a
    # credential split across two thinking chunks never reaches the wire.
    _thinking = StreamRedactor()
    _text: StreamRedactor = (
        StreamRedactor()
    )  # its text the same way: a value cut in two is read whole

    async def _send_thinking(text: str) -> None:
        if not text:
            return
        info.streaming_thinking = cap_streaming_text(info.streaming_thinking + text)
        await self._manager._fire_event("subagent_thinking", info, {"text": text})

    async def _send_text(text: str) -> None:
        if not text:
            return
        text = _redact(text)  # each piece also read alone, as every chunk was
        info.streaming_text += text
        if len(info.streaming_text) > 50_000:
            info.streaming_text = "…(truncated)\n" + info.streaming_text[-40_000:]
        await self._manager._fire_event("subagent_chunk", info, {"text": text})

    import weakref

    # Only the loop holds the stream strongly, so the stream goes when the loop ends,
    # however it ends; a limit's bail reads it through this weak reference.
    _held_stream = [_stream_with_transient_retry()]
    _stream_ref = weakref.ref(_held_stream[0])

    async def _end_limited_prompt(cause: tool_permission.BailReason) -> None:
        # The limit's prompt is cancelled and read on to the terminal that bills it.
        _limit_bailed[0] = True
        await _lb.end_limited_run(
            self._manager,
            info,
            client,
            _stream_ref,
            usage,
            _persist_usage_row,
            lambda request: tool_permission.bail(
                tool_permission.Ask(request, _wire, session_key, agent), _policy, cause
            ),
            _parts.apart(result_text),
            cause,
            log=logger,
        )

    async for event in _held_stream.pop():
        # Refresh the activity clock for every event kind that BELONGS to
        # this session (thinking chunks, tool-call updates, etc.) before
        # dispatch, so idle-stall detection only trips on a genuine no-event
        # hang -- not on an event kind this switch does not special-case.
        #
        # ``runtime_global`` events are the one exclusion: the frame behind
        # them carried no ``sessionId`` and the runtime fanned it out to
        # several sessions sharing one kiro-cli process, so it is another
        # tenant's traffic. Under ``agent.session_sharing`` (default true)
        # co-tenant subagents are separate sessions on the parent's runtime,
        # and counting the roster broadcast as activity reset
        # ``last_activity`` for a whole batch of wedged subagents at the same
        # instant, cleared their "stalled" badge and restarted the idle count
        # on agents that had made no progress -- so the badge flapped and the
        # reported ``idle_secs`` measured time since an unrelated agent's
        # roster churn. Field data: three co-tenants flagged in one reaper
        # sweep at idle 214s/214s/215s (one shared refresh instant) while
        # their elapsed was 1445s/1447s/1538s.
        #
        # Deliberately a PROVENANCE test, not an event-kind test: the same
        # kind reached through a routed frame (the KAS sub-agent lifecycle
        # path) is this session's own progress and must still count, or a
        # working agent gets falsely badged. Approval waits stay exempt via
        # _awaiting_approval.
        #
        # Plain attribute access: every provider yields ``LLMEvent`` (an
        # alias of ``AcpEvent``), which declares the field, so there is no
        # shape here that could raise. A hop that forgets to carry the flag
        # degrades to the default False, i.e. "counts as activity" -- the
        # fail-open direction, which can only delay a badge, never invent
        # one.
        if not event.runtime_global:
            await self._manager._touch_activity(info)
        if event.kind != EVENT_THINKING_CHUNK and _rts.shows_something(event):
            # Any sender's frame may sit between two thoughts: release, never flush,
            # so a credential split around it is still read whole.
            await _send_thinking(_thinking.release_at_boundary())
        if event.kind != EVENT_TEXT_CHUNK and _rts.shows_something(event):
            await _send_text(_text.release_at_boundary())
            _parts.note(event, len(result_text))
        if event.kind == EVENT_TEXT_CHUNK:
            # The CC/raw provider only learns its served model once the
            # backend answers the first turn, and a KAS start that went on
            # before its pin was answered reads the engine default at spawn
            # until the late answer lands (``kas_start_pin``). By the first
            # text chunk the backend has answered, so the spawn-time read is
            # checked once here, and again on each chunk while it is still
            # unknown: covers every downstream exit path (normal,
            # turn_limit, child-escalation, cancel) without threading the
            # live client through each. An engine move is left to its own
            # notice below: the session's field still names the pin after a
            # turn-scoped hop. Never overwrites a good spawn-time read with "".
            if not _served_read or not info.resolved_model:
                _served_read = True
                _live_model = "" if engine_served_model(client) else _resolved_model_of(client)
                if _live_model and _live_model != info.resolved_model:
                    info.resolved_model = _live_model
                    # Persist the CC-path refinement so a restart after the
                    # first turn still recovers the served model. Off-loop
                    # and drained on cancellation via _write_state_off_loop.
                    try:
                        await self._manager._write_state_off_loop(
                            info, "refined model", resolved_model=_live_model
                        )
                    except Exception:
                        logger.debug(
                            "Failed to persist refined model for %s", info.id, exc_info=True
                        )
            result_text += event.text
            _final_segment += event.text
            if event.text.strip():
                _refused_text = ""  # a model answered after a refusal hop
            if not _attempt_has_text:
                # The in-memory partial a stop or a cancel delivers: the only
                # copy left when the file cannot be written.
                _attempt_has_text = True
                info.streaming_text = ""
            # Before the file starts off the loop: a Stop in that wait still delivers this text.
            await _send_text(_text.feed(event.text) + _text.release_sentence_end())
            if _result_file_started:
                # A refused append starts the file over on the next
                # chunk, so a lost chunk leaves no hole mid-file either.
                _result_file_started = await self._manager._append_result_chunk(info, event.text)
            else:
                _result_file_started = await self._manager._start_result_file(info, result_text)
        elif event.kind == EVENT_THINKING_CHUNK:
            # A thought's last plain word ("now.") goes with its chunk, not after the reply.
            await _send_thinking(_thinking.feed(event.text) + _thinking.release_sentence_end())
        elif event.kind == EVENT_PERMISSION_REQUEST:
            # Both kiro-cli and claude-agent-acp surface tool calls via
            # session/request_permission. Every one is settled by the run's
            # permission ladder (``_permission_policy``), the limit bails
            # below included.
            #
            # Child-origin escalations (runtime-routed backend subagents)
            # do NOT consume the parent's turn budget: a child asking for
            # enough permissions would otherwise trip the parent's
            # turn_limit and kill the whole subagent run on activity that
            # is not the parent's own turns. They get their OWN bound
            # instead — without one, a chatty or adversarial backend
            # child could generate unbounded approval prompts until the
            # wall-clock reaper fires. Generous multiple of the parent's
            # limit: legitimate crews fan many small child tool calls.
            # The id the request names the tool by is what the call's
            # PostToolUse spec hooks match on.
            if event.tool_call_id:
                _named = post_tool_identity(
                    client,
                    event,
                    is_shell=False,
                    earlier=_pending_tool_ids.get(event.tool_call_id),
                )
                if _named is not None:
                    _pending_tool_ids[event.tool_call_id] = _named
            keep_post_tool_input(_pending_tool_inputs, event, permission_request=True)
            _ask = tool_permission.Ask(event, _wire, session_key, agent)
            # A run that is being stopped bails every request as ``stopped``
            # before any grant or person is consulted: audited, and rejected
            # bare on the wire. The stop cancels this task only after its
            # session teardown; when the teardown and its kill both fail, the
            # stream keeps going, and a request read here would otherwise be
            # settled for a run the user stopped. The request is answered
            # (it is already dequeued) and the run ends here; the stream's own
            # ending arms record the stop.
            if self._stop_in_progress(info):
                logger.warning(
                    "Subagent %s: rejecting a tool request, a stop is in progress",
                    info.id,
                )
                try:
                    await tool_permission.bail(_ask, _policy, "stopped")
                except Exception:
                    logger.exception("failed to reject a request after a stop")
                break
            if not event.sub_session_id:
                turns = await _own_calls.count(client, info, turns, turn_limit, event)
                # The run's own gated call is a tool-call boundary too (a
                # backend may surface it ONLY as this request), so the
                # final segment starts again after it.
                _final_segment = ""
            else:
                # Child escalation: counted toward its own volume bound
                # here; side-effect activity (tool_count) is counted at
                # APPROVAL by the ladder's narrator — a purely rejected
                # escalation executed nothing and must not consume the
                # run's replay budget (tool_count gates prompt replay
                # and cancel-respawn).
                child_escalations += 1
                if child_escalations > child_escalation_limit and not _lb.ending_owned(info):
                    # Answer the triggering request BEFORE bailing: this
                    # event is already dequeued, so returning without a
                    # response would strand the child's oneshot — under
                    # session sharing the runtime outlives this subagent
                    # and nothing else tears the connection down.
                    try:
                        await tool_permission.bail(_ask, _policy, "child_escalation_limit")
                    except Exception:
                        logger.exception("failed to reject escalation-limit trigger request")
                    # In-run terminal flip, armed with it: the report is spawned only
                    # after this return unwinds to ``_run``'s ``finally``.
                    _error = f"child_escalation_limit:{child_escalation_limit}"
                    if not _lb.mark_limit_ended(self._manager, info, result_text, _error):
                        usage.settle()
                        return  # a Stop took the ending while the request was answered
                    await _end_limited_prompt("child_escalation_limit")
                    return
            # Diagnostic pointer is written for BOTH origins — orphan
            # recovery must see child activity too; only the turn
            # increment is parent-scoped.
            info.last_tool = event.title or ""
            info.last_tool_call_id = event.tool_call_id or ""
            self._manager._note_tool_dispatch(info, event, _harness, _harness_servers())
            _card.note_call(event)
            # Persist turn state for orphan recovery diagnostics. Off-loop
            # and drained on cancellation via _write_state_off_loop — the
            # highest-frequency of the three off-loop state
            # writers, so the one most likely to be in flight when a
            # cancellation lands.
            try:
                await self._manager._write_state_off_loop(
                    info, "diagnostics", turns=turns, last_tool=event.title or ""
                )
            except Exception:
                # Diagnostics only: a failed write must not stop the tool event.
                pass
            await self._manager._fire_event(
                "subagent_tool",
                info,
                {
                    "tool": _redact(event.title or ""),
                    "tool_kind": event.tool_kind,
                    "turns": info.turns,
                    "tool_count": info.tool_count,
                    # Lets the card's tool-call list tell this request apart
                    # from the parent's own call that announced it (same id,
                    # same tool_count) and from a child's request (other id,
                    # tool_count unchanged).
                    "tool_call_id": _redact(event.tool_call_id or ""),
                },
            )
            _limit_cause, _limit_error = _lb.limit_reached(
                self._manager, turns, turn_limit, usage, info
            )
            if _limit_cause is not None:
                # As for the child_escalation_limit bail: answer the dequeued request first.
                try:
                    await tool_permission.bail(_ask, _policy, _limit_cause)
                except Exception:
                    logger.exception("failed to reject %s trigger request", _limit_cause)
                if not _lb.mark_limit_ended(self._manager, info, result_text, _limit_error):
                    usage.settle()
                    return  # a Stop took the ending while the request was answered
                await _end_limited_prompt(_limit_cause)
                return
            settled = await tool_permission.settle(_ask, _policy)
            _card.settled(event, settled.approved)
            if settled.outcome == "rejected":
                # A person said no in this attempt: their answer stands, so a
                # cancelled ending is never resumed as a host refusal.
                _person_rejected[0] = True
            elif settled.outcome == "refused" and settled.cause is not None:
                _refused_call.append((event.title or "", settled.reason, settled.cause))
                _refusal_answered[0] = False
            if settled.rung == "stopped":
                # The ladder bailed this request for a stop that landed
                # while it was being settled: the run ends here, as at the
                # bail above. A person's no reads on: a stream the stop tore
                # down raises at the next read, a live one meets the bail.
                break
        elif event.kind == EVENT_MODEL_FALLBACK:
            # The engine moved this run onto another model. Persisted now,
            # while the run is live and holds its conversation, as the refined
            # model above is; the ending only mirrors it in memory.
            _moved_to = engine_served_model(client)
            if _moved_to and _moved_to != info.resolved_model:
                info.resolved_model = _moved_to
                try:
                    await self._manager._write_state_off_loop(
                        info, "engine fallback model", resolved_model=_moved_to
                    )
                except Exception:
                    logger.debug(
                        "Failed to persist engine fallback model for %s", info.id, exc_info=True
                    )
            _notice = event.model_fallback
            if (
                _notice is not None
                and not _notice.promoted
                and _notice.cause == "refused"
                and _final_segment
            ):
                # The text this prompt streamed since the last tool call is the
                # refused model's, not the answer: it leaves the result, the live
                # partial and result.txt. An earlier prompt's preserved partial stays.
                _cut = min(len(_final_segment), len(result_text) - _prompt_text_start)
                if _cut > 0:
                    if result_text[-_cut:].strip():
                        _refused_text = result_text[-_cut:]
                    result_text = _parts.cut(result_text, _cut)
                    _final_segment = _final_segment[:-_cut]
                    _text.reset()
                    info.streaming_text = cap_streaming_text(_redact(result_text))
                    _result_file_started = await self._manager._start_result_file(info, result_text)
        elif event.kind == EVENT_AGENT_SWITCHED:
            # A switch runs another agent: ITS spec hooks gate the requests that follow (unnamed:
            # the agent the session recorded), and a bound grant follows only the session's own.
            if not event.runtime_global:
                _switched_agent[0] = session_agent(client, event.text or "")
            _spec = await turn_spec_hooks(client, event.text or "")
            _policy = _policy_for(_spec)
            await refuse_stale_switch(client, event.text or "")
        elif event.kind == EVENT_TOOL_CALL:
            # Auto-allowed tools surface here, never as EVENT_PERMISSION_REQUEST; counted alike.
            info.tool_count += 1
            _final_segment = ""
            info.last_tool = event.title or info.last_tool
            if event.title:
                info.last_tool_call_id = event.tool_call_id or ""
            self._manager._note_tool_dispatch(info, event, _harness, _harness_servers())
            _card.note_call(event)
            await self._manager._fire_event(
                "subagent_tool",
                info,
                {
                    "tool": _redact(event.title or ""),
                    "tool_kind": event.tool_kind,
                    "turns": info.turns,
                    "tool_count": info.tool_count,
                    "tool_call_id": _redact(event.tool_call_id or ""),
                },
            )
            # Fire PreToolUse hooks for auto-approved tools (informational only).
            # This frame precedes the call's permission request on every turn, so
            # it records the call, not a decision; the permission path logs the verdict.
            sel().log_tool_invocation(
                session_key=session_key,
                source="subagent",
                tool_name=event.title,
                tool_kind=event.tool_kind,
                outcome="invoked",
                metadata={"subagent_id": info.id},
            )
            # Cache tool name so PostToolUse can recover it on EVENT_TOOL_RESULT.
            # Strip "Running: " prefix to match the name passed to PreToolUse hooks.
            _raw = event.title or ""
            if _raw.startswith("Running: "):
                _raw = _raw[9:]
            if event.tool_call_id:
                _pending_tools[event.tool_call_id] = _raw
                _named = post_tool_identity(
                    client, event, is_shell=bool(getattr(event, "is_shell", False))
                )
                if _named is None:
                    _pending_tool_ids.pop(event.tool_call_id, None)
                else:
                    _pending_tool_ids[event.tool_call_id] = _named
                keep_post_tool_input(_pending_tool_inputs, event)
            # A gated turn runs PreToolUse hooks on the permission request
            # instead (see hooks.permission_pre_tool_block); firing here too
            # would run each twice.
            if not _spec.gated:
                await fire_tool_hooks(
                    self._manager.hook_store,
                    event.title,
                    event.tool_input,
                    subagent_id=info.id,
                    parent_session_key=info.parent_session_key or None,
                    agent_role=info.agent or None,
                    # The run's own key, as its Post, prompt and Stop hooks get, so a
                    # scoped hook reads one scope for the whole run.
                    session_key=session_key,
                    raw_tool_params=getattr(event, "raw_tool_params", None),
                )
        elif event.kind == EVENT_TOOL_CALL_UPDATE:
            self._manager._note_tool_update(info, event)
            await _card.refine(self._manager, info, event)
        elif event.kind == EVENT_SUBAGENT_LIST:
            self._manager._note_tool_result(info, event)
        elif event.kind == EVENT_TOOL_RESULT or _child_call_finished(event, client):
            if event.kind != EVENT_TOOL_RESULT:
                # A native sub-agent's finished call (``acp.kas_child_finished``):
                # no tool_call frame named it here, so its event names it now.
                _pending_tools[event.tool_call_id] = (
                    getattr(event, "hook_subject", "") or ""
                ).removeprefix("Running: ")
                _named = post_tool_identity(
                    client,
                    event,
                    is_shell=bool(event.is_shell),
                    earlier=_pending_tool_ids.get(event.tool_call_id),
                )
                if _named is not None:
                    _pending_tool_ids[event.tool_call_id] = _named
            else:
                # Progress frames keep attribution until the tool returns.
                # Only a terminal result can hand off the judged slot.
                self._manager._note_tool_result(info, event)
            # PostToolUse hooks, as on the chat turn loop: once per call, on its terminal
            # result (a progress frame carrying partial output is not the finished call).
            _hook_output = _card.hook_output(event)
            _terminal = await _card.finish(self._manager, info, event)
            if _terminal and not event.sub_session_id:
                _own_calls.finished(event.tool_call_id, info._late_approvals)
            if self._manager.hook_store is not None and _terminal:
                try:
                    _tool_name = _pending_tools.pop(event.tool_call_id, "")
                    _named = _pending_tool_ids.pop(event.tool_call_id, None)
                    # The child's own ACP session id, for its spec hooks only.
                    _sid = getattr(client, "session_id", "") if _spec.hooks else ""
                    _post_output = _redact(_hook_output)
                    # The spec's hooks get the longer copy of a result the ACP hold cut.
                    _spec_output = (
                        _redact(event.hook_tool_output) if event.hook_tool_output else _post_output
                    )
                    await self._manager.hook_store.fire(
                        HOOK_EVENT_POST_TOOL_USE,
                        tool_name=_tool_name,
                        tool_input=_pending_tool_inputs.pop(event.tool_call_id, None),
                        tool_response=_card.post_tool_response(event, _post_output),
                        extra_hooks_tool_response=spec_hook_output(
                            _spec_output, event.hook_tool_output_cut
                        ),
                        # This child's own key, for per-session attribution;
                        # parent_session_key below names who spawned it.
                        session_key=session_key,
                        subagent_id=info.id,
                        parent_session_key=info.parent_session_key or None,
                        agent_role=info.agent or None,
                        extra_hooks=_spec.hooks,
                        extra_hooks_cwd=_spec.cwd,
                        # The spec's matchers are kiro-cli tool names, which a
                        # KAS call's title is not; None keeps title matching.
                        extra_hooks_tool_names=(
                            pre_tool_match_names(
                                _tool_name,
                                tool_identity=_named.tool_identity,
                                mcp_server=_named.mcp_server,
                                harness_tool_id=_named.tool_id,
                            )[1]
                            if _named is not None and _spec.hooks
                            else None
                        ),
                        extra_hooks_tool_id=_named.tool_id if _named is not None else None,
                        acp_session_id=_sid if isinstance(_sid, str) and _sid else None,
                    )
                except Exception:
                    logger.warning("PostToolUse hook error in subagent", exc_info=True)
            # An auto-allowed call raises no request to refuse, so the budget is read here,
            # once every dispatched call has returned and its audit row and hooks have run.
            if _terminal and info._inflight_tool is None:
                _args = (self._manager, info, usage, result_text, _end_limited_prompt)
                if await _lb.end_if_spent(*_args):
                    return
        elif event.kind == EVENT_COMPLETE:
            _complete_event = event
            info.stale_idle_secs = getattr(event, "stale_idle_secs", None)
            usage.settle(event)
            break

    if _limit_bailed[0]:
        return
    # The run's end lands whatever the thinking and text redactors still hold.
    await _send_thinking(_thinking.flush())
    await _send_text(_text.flush())

    # A provider may finish without an explicit completion event. Its
    # current prompt stats are still the authoritative billing record.
    usage.settle()

    # kiro-cli's [STEERING steer-…] ack and a quoted directive marker line are
    # protocol, not the run's answer: drop them before the completion result and
    # the result.txt rewrite both read it.
    # Imported here: this body runs on kiro_crew.subagent's globals.
    from kiro_crew.messaging.driver import strip_steering_markers
    from kiro_crew.session_directive import strip_quoted_markers

    if _refused_text and getattr(_complete_event, "stop_reason", "") == STOP_REASON_REFUSAL:
        result_text += _refused_text  # nothing answered: keep the provider's words
        if _result_file_started:
            # The hop cut them from result.txt, which a refused ending never rewrites.
            # On the loop, like the warning below: no await before the ending.
            write_result_chunk(info.id, _refused_text)
    result_text = strip_quoted_markers(strip_steering_markers(_parts.apart(result_text)))
    # Strip [OPTIONS: ...] tags and redact sensitive content
    cleaned, _ = extract_options(result_text) if result_text else (result_text, [])
    # Read before the fallback annotation, which is not a reply.
    _no_reply = not cleaned.strip()
    info.returned_reply = not _no_reply
    if cleaned:
        from kiro_crew.security import (
            redact_credentials,
            redact_exfiltration_urls,
        )

        cleaned, _ = redact_exfiltration_urls(cleaned)
        cleaned, _ = redact_credentials(cleaned)
    # The engine may have moved this run onto another model inside its last
    # prompt (acp/engine_fallback.py). The panel's model chip, the
    # ``subagent_done`` frame and the completion card all read
    # ``info.resolved_model``, set at spawn from the session's served model,
    # so a fallback the engine made would otherwise leave them naming the
    # model that refused. Set here without an await, so the ending below is
    # still claimed first-arrival-wins. ``state.json`` already has it: the
    # move was persisted when its notice arrived (``EVENT_MODEL_FALLBACK``).
    _engine_model = engine_served_model(client)
    if _engine_model and _engine_model != info.resolved_model:
        info.resolved_model = _engine_model
    # Model-fallback visibility (agent.fallback_model): a run served by a
    # fallback model must say so in the delivered result — same contract as
    # the cron/heartbeat annotation and the dashboard notice card. One
    # shared spelling (llm_helpers.annotate_model_fallback) redacts the
    # config-sourced model ids the same way as the result body.
    _end = (
        str(getattr(_complete_event, "stop_reason", "") or "")
        if _complete_event is not None
        else None
    )
    cleaned = annotate_model_fallback(cleaned, client, stop_reason=_end)
    # EVENT_COMPLETE only says the stream ENDED. Classify its stop reason
    # (one mapping for every entry: acp.types.classify_stop_reason) so a
    # stall, a runtime cancel or a transport death is never recorded as a
    # finished result. The compaction-transient verdict is deliberately NOT
    # passed here: a sub-agent has no reset+resume ladder to recover a
    # transient compaction failure in place, so for it that reason is
    # terminal (the main chat passes the verdict and re-queues).
    _stop = classify_stop_reason(
        str(getattr(_complete_event, "stop_reason", "") or "")
        if _complete_event is not None
        else ""
    )
    info.stop_reason = _stop.stop_reason
    info.stop_class = _stop.name
    if _stop.is_success and _final_segment:
        # A normal end of turn whose final segment carries a tool call
        # written as prose: the call never ran, yet the run reads as a
        # success. Flag it for the parent, whatever the earlier tool-call
        # count, NOTICE-ONLY like the dashboard's mixed-turn notice
        # (should_notice_mixed_turn_leak): earlier calls may have taken
        # effect, so the outcome stays completed and nothing is re-issued.
        # Deferred import: a core module must not import the dashboard
        # layer at import time.
        from kiro_crew.dashboard.chat_utils_turn_text import has_leaked_tool_call

        info.leaked_tool_call = has_leaked_tool_call(_final_segment)
    _reap_echo = self._shared_reap_echo(info, _stop)
    # An ending another path owns (``limit_bail.ending_owned``) gets no warning below, which
    # names the run's own ending; one it has recorded keeps its error. A reap in flight
    # that is not a Stop owns only a stream that did not fail (below) or its shared echo,
    # so any other failed stream writes its own error. Read once: no await before the claim.
    _owned = _lb.ending_owned(info)
    if not _stop.is_success:
        # Whatever streamed before the non-success completion is a PARTIAL:
        # preserved (result + result.txt) and flagged, never a finished
        # answer. A cancel the user asked for keeps the neutral record
        # contract (error unset, ``user_stopped`` carries the outcome).
        info.partial = bool(cleaned)
        if not (info.done or info.error or info.user_stopped or _reap_echo):
            info.error = self._manager._stop_error_text(info, _stop, _complete_event)
    info.result = cleaned or "_No response._"
    # Flag whether the completion-event copy will drop content, so the gateway
    # emits a summary + result_path pointer (read on demand) instead of a lossy
    # blob. The full transcript stays in result.txt for the TTL grace window.
    info.result_truncated = (
        self._manager._completion_keep_chars > 0
        and len(info.result) > self._manager._completion_keep_chars
    )
    info.result = apply_completion_keep(
        info.result,
        self._manager._completion_keep,
        self._manager._completion_keep_chars,
    )
    if _kept_after_generate_failure:
        info.partial = True  # whoever owns the ending: the output is a partial
    if _kept_after_generate_failure and not _owned:
        # Added AFTER the keep cap, so no keep mode can cut it off.
        _warn = (
            "_Warning: the backend failed to generate a final response; "
            "this is the output streamed before that._"
        )
        info.result = f"{_warn}\n\n{info.result}"
        # result.txt is what spawn_status / spawn_run read for a done run.
        # Once per run and on the loop: an await here would let a cancel cut
        # this tail before the ending below is recorded. The fallback line goes
        # with it: this ending is not claimed, so result.txt is never rewritten.
        _fb = annotate_model_fallback("", client, stop_reason=_end)
        write_result_chunk(info.id, f"\n\n{_fb}\n\n{_warn}\n" if _fb else f"\n\n{_warn}\n")
    # The whole answer a claimed completed ending rewrites result.txt from, under
    # the same fallback line the completion carries: spawn_status reads that file.
    _finished_text = annotate_model_fallback(result_text, client, stop_reason=_end)
    if _stop.is_success and _no_reply and not info.made_no_tool_calls:
        # A child that called a tool and then closed without a reply: its side
        # effects already landed, so a bare "_No response._" invites the
        # parent to re-spawn it and run them twice. Flag it partial and say
        # to continue, never resend (messaging.empty_turn_copy). Added after
        # the keep cap, like the warning above, so no keep mode cuts it off.
        from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE_AFTER_WORK

        info.partial = True
        _base = info.result.strip() or "_No response._"
        info.result = f"{_base}\n\n{EMPTY_TURN_NOTICE_AFTER_WORK}"
        _finished_text = info.result
    evict_completed_agents(self._manager._agents)

    _persist_usage_row(_complete_event)

    def _count_success() -> None:
        # The one success bookkeeping, for a claimed ending and the tail's alike.
        self._manager._sessions.record_success(session_key)
        # Per-interaction telemetry for the run's LAST prompt, and only when a
        # completion was observed: output kept after a generation failure ends
        # the stream with none. Earlier prompts a Stop hook continued are
        # reported where they end, in the stream above.
        if _complete_event is not None:
            from kiro_crew.llm_helpers import record_interaction_event

            record_interaction_event(client, session_key, "subagent")
        Stats().inc_subagent_completed()
        logger.info("Subagent %s completed", info.id)

    # ── The ending, claimed once. ──
    # No await since the complete event, so this is first-arrival-wins
    # against every stop. A whole answer -- a SUCCESSFUL complete event: the
    # generator can also just stop between chunks when the transport dies,
    # and that absent stop reason classifies as a normal end of turn, which
    # the explicit ``_complete_event`` check tells apart -- claims the
    # completed ending unless a stop got here first. From the claim on, every
    # stop path treats the run as ``done`` and does nothing, and a cancel,
    # the shutdown or the deadline only cuts this tail short: ``done`` is
    # recorded either way, and _run's arms leave a recorded ending alone.
    # An ``error`` already stamped is a stop too: a failed child under
    # ``on_child_failure=fail_parent`` and an expired wait stamp it and only
    # schedule their cancel.
    if _complete_event is not None and _stop.is_success and not _owned:
        info._ending_claimed = True
        _count_success()
        try:
            # result.txt rewritten whole from memory, then the flag that says
            # so (``subagent_persistence.result_is_whole``).
            await self._manager._write_finished_result_off_loop(info, _finished_text)
        except Exception:
            logger.warning("Failed to record result_complete for %s", info.id, exc_info=True)
        else:
            # Persist the completed turn into sessions/subagent_<id>.jsonl for
            # persistent runs so apps can read what the subagent did (#56171).
            _ctx = getattr(info, "execution_context", None)
            if _ctx is None or getattr(_ctx, "memory_mode", "persistent") == "persistent":
                try:
                    from kiro_crew.history import ConversationLog

                    _session_key = info.conversation_key or f"subagent:{info.id}"
                    _agent_name = info.agent or None
                    _task_text = info.task or ""

                    def _persist_subagent_turn() -> None:
                        _log = ConversationLog()
                        if _task_text:
                            _log.append(_session_key, "user", _task_text, agent=_agent_name)
                        if _finished_text:
                            _log.append(_session_key, "assistant", _finished_text, agent=_agent_name)

                    await asyncio.to_thread(_persist_subagent_turn)
                except Exception:
                    logger.debug("Failed to persist subagent turn transcript for %s", info.id, exc_info=True)
        finally:
            # Read before the flip: the hold belongs to the line that makes
            # the done transition (see the ``was_done`` arm below).
            _flipped = not info.done
            info.done = True
            # The claimed-success flip is a terminal done transition like
            # any other, and the most common one. _run's finally spawns the
            # report task then awaits the session teardown; the report's own
            # arm runs only after that teardown await, so without arming
            # here member A is done, not pending, and not in flight for the
            # whole teardown window -- a sibling completion would read the
            # wave as closeable and finalize it early, and A's late report
            # would finalize it again. Arm with the flip.
            if _flipped:
                self._manager.arm_report_in_flight(info)
        return
    if _reap_echo:  # the reap in flight owns this ending and its report
        return
    # Any other ending, including a whole answer a stop got to first: _run's
    # ``finally`` caps the streamed file and records no whole answer.
    if _stop.is_success and info._reap_started and not info.done:
        # A reap in flight got here first and owns this ending: ``_run``
        # records the stop it is making and leaves the report to it, as for
        # the runtime death its teardown causes. A bare ``done`` here would
        # make the reap's record guard skip, so a deadline-stopped run would
        # be reported completed. A stream that just stopped, with no
        # complete event, had not finished its answer, and the record says so.
        info._answer_finished = _complete_event is not None
        logger.info(
            "Subagent %s %s after a reap began",
            info.id,
            "finished its answer" if info._answer_finished else "stream ended",
        )
        return
    was_done = info.done
    info.done = True
    # Armed with the flip on EVERY terminal path: the caller's teardown can yield
    # before the report task runs. Only on the transition: when another path
    # (``was_done``, a reap) recorded the ending first, it armed at its own flip,
    # and a re-arm here would pin the wave-close fallback until ``finalize_batch``.
    if not was_done:
        self._manager.arm_report_in_flight(info)
    if info.user_stopped:
        # Neutral: no stat. The stop's reap leaves a run that is done to its own record,
        # and one with no tombstone is announced at the next start as lost to the restart.
        if not was_done:
            await self._manager._write_tombstone_off_loop(info, info._reap_reason or "user_stop")
        logger.info("Subagent %s stream ended by user stop (%s)", info.id, _stop.stop_reason)
    elif _stop.is_success and not info.error:
        if was_done:
            # Another path recorded this run's ending first; it owns the stat.
            logger.info("Subagent %s finished after its ending was recorded", info.id)
        else:
            _count_success()
    else:
        Stats().inc_subagent_failed()
        _tombstone_cause = "cancelled" if _stop.name == STOP_CLASS_CANCELLED else "error"
        if not self._leave_for_next_start_impl(info, stop_reason=_stop.stop_reason):
            await self._manager._write_tombstone_off_loop(info, _tombstone_cause)
        logger.warning(
            "Subagent %s ended %s (stop_reason=%r, recovery attempts=%d, partial=%s)",
            info.id,
            _stop.name,
            _stop.stop_reason,
            info._stop_recovery_used,
            info.partial,
        )
