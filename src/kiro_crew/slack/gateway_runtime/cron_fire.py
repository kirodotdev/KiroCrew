"""Build the cron service and the one callback it fires for every job.

``_init_cron`` creates the service with ``_cron_callback`` as ``on_job``. That callback
runs a crewmate's goal reminder, captures what the fire needs, checks the overlap
guard, and dispatches: the command and script arms, the message job's fire-time gate,
the wait while the host's sign-in has expired, and the first-run tab, then the agent
sequence or the single-agent turn. This module also owns what a fire needs before
its turn runs: the capture, resolving a crew alias to the agent it dispatches, and
acquiring the session that agent runs in; and taking the jobs of disabled and
execution-denied apps off, arming the scheduler once memory is ready, and saying when
startup moved an unreadable cron store aside.

Orchestrator fields read: ``_cfg``, ``_cron_injecting``, ``_no_crons``,
``_running_script_ids``, ``cron_svc``, ``ctx_builder``, ``dashboard_state``,
``sessions``, ``subagent_mgr``.
Orchestrator fields written: ``_cron_armed``, ``_cron_quarantine``,
``_cron_reconciled``, ``_cron_runs_holding`` (a message run's task, from before its
first acquire to its end), ``_cron_fires_in_flight`` (every fire's task, from the
callback's start to its end), ``cron_svc``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.execution_context import ExecutionContext
    from kiro_crew.slack.gateway import (
        CronJob,
        CronService,
        GatewayOrchestrator,
        LLMProvider,
        Path,
        _await_cron_fire_time_gate,
        _defer_cron_before_dispatch,
        _pre_create_cron_slot,
        _subagent_work_pending,
        agent_sequence_dispatches,
        build_cron_session_context,
        cron_gate_budget,
        cron_job_env_without_reserved,
        data_home,
        effective_job_approval_mode,
        effective_wake_budget,
        inject_cron_run_ending_to_dashboard,
        job_session_approval_policy,
        live,
        logger,
        provider_model_pin_refused,
        reads_job_holds,
        redact,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
        settle_job_session_policy,
        work_holders,
    )


class _CronCapture(NamedTuple):
    """What a cron fire captured before it dispatches; see ``_cron_capture``."""

    session_key: str
    msg: str
    cron_agents: list[str]
    cron_execution: ExecutionContext
    cron_memory_store: str
    cron_agent: str
    default_substituted: bool
    # The previous run's result framed as untrusted data, for build_message's
    # request_prefix_context (``cron_prior_result_context``); "" when none.
    prior_result: str = ""
    # The agent name the governance gate is handed: the alias a chat turn on
    # this agent hands it, read before a crewmate's worker swap. "" when unset.
    gate_agent: str = ""
    # The Bot this job runs as, for the table of running Bot turns: the member id
    # of a capture that selected a member, read before a crewmate's worker swap.
    # "" for any other capture.
    bot_member_id: str = ""
    # The job's work and allowed deny rules as this fire captured them
    # (``cron_deny_allow.run_view``): an edit while the run awaits cannot lend
    # it another version's waivers. None: no waiver applies.
    deny_view: Any = None
    # Whether the job's own Reads held when the prompt was taken. A turn may only
    # lose it later (``reads_job_holds`` per request), never gain it, so an edit
    # while the run awaits cannot lend the old prompt a new grant.
    reads_at_capture: bool = False


def _cron_extra_env(job: CronJob) -> dict[str, str] | None:
    """job.env plus KIROCREW_APPROVAL_MODE when the job runs auto.

    SubagentManager.spawn's own auto-approve fallback for a cron's
    spawn_run subagents (parent_trusted, i.e.
    sessions.get_approval_policy(parent_session_key)=="auto")
    depends on parent_session resolving back to this cron's session
    key -- an identity-plumbing path that can fail silently and
    leave the spawn stuck on the interactive approval path a cron
    has no responder for. Injecting the mode directly as an env var
    the spawned kiro-cli process inherits (mirroring
    KIROCREW_SESSION_KEY/KIROCREW_CHANNEL_ID) lets the spawn_run MCP
    tool (mcp_core.py) read and forward its own approval_mode
    explicitly, independent of whether parent_session resolution
    succeeds.

    KIROCREW_APPROVAL_MODE is a RESERVED control var: it is stripped
    from the app/user-controlled ``job.env`` on every path and only
    re-injected here when the job's VALIDATED ``approval_mode`` is
    "auto". Otherwise an app manifest could set it directly in
    ``job.env`` and have an interactive cron's spawn_run subagents
    silently auto-approved -- an authorization bypass.

    The two governance policy-path vars are reserved for the same
    reason, and the strip set is ``_CRON_RESERVED_ENV_KEYS``.
    """
    env = cron_job_env_without_reserved(job.env)
    if effective_job_approval_mode(job.approval_mode) == "auto":
        env["KIROCREW_APPROVAL_MODE"] = "auto"
    return env or None


def _annotate_model_downgrade(job: CronJob, text: str) -> str:
    # job.model is LLM-controllable via MCP; redact before it
    # reaches Slack/dashboard through last_result.
    safe_model = redact_credentials(redact_exfiltration_urls(job.model)[0])[0]
    return f"Warning: Model '{safe_model}' unavailable; ran with default.\n\n" + text


async def _init_cron(self: GatewayOrchestrator, *, arm: bool = True) -> None:
    """Initialize the cron service, optionally arming it immediately."""
    # The cron claim of the run that was to write the history row of each one-shot's
    # wait for the host sign-in, by job id, until the wait ends (_awaits_host_sign_in).
    # Memory only: after a restart the wait stays quiet behind the row it last wrote.
    sign_in_wait_rows: dict[str, Any] = {}

    async def _check_in_stops(job: CronJob) -> bool:
        # A check-in or stale wake still starts an agent turn, so it passes the
        # same fire-time governance gate as a message job: a `capabilities.cron`
        # ceiling tightened after the switch was turned on must stop it.
        gate_reason, gate_starved = await _await_cron_fire_time_gate(
            job, tool_name="cron_goal_checkin", tool_kind="cron_message"
        )
        if gate_starved:
            return True
        if gate_reason:
            # No record_failure(), as for the message-job deny below.
            job.last_status = "error"
            job.last_error = redact(gate_reason)
            job.fire_time_denied = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name="cron_goal_checkin",
                    tool_kind="cron_message",
                    outcome="denied",
                )
            except Exception:
                logger.debug(
                    "SEL logging failed in goal check-in fire-time deny path",
                    exc_info=True,
                )
            await self._alert_cron_failure(job, gate_reason, denied=True)
        return bool(gate_reason)

    async def _cron_callback(job: CronJob) -> str | None:
        # A crewmate's Daily Goal Reminder is not an ordinary cron turn: it
        # runs as one hidden turn in the crewmate's own thread, built from
        # its current goal record (dashboard.goal_reminder).
        from kiro_crew.dashboard import goal_reminder, stale_wake

        # The stale-wake job (dashboard/stale_wake.py) takes the same path: it
        # starts hidden turns in Bots' own threads, so it passes the same gate.
        is_stale_wake = stale_wake.is_stale_wake_job(job)
        if is_stale_wake or goal_reminder.is_reminder_job(job):
            if await _check_in_stops(job):
                return None
            if await _awaits_host_sign_in(job, quiet=True):
                # A tick that woke no one writes no row, and a waiting tick woke
                # no one. Its owner hears it from the notice. A Heartbeat's page
                # refresh needs no model and no sign-in, so it still runs.
                if not is_stale_wake:
                    await goal_reminder.refresh_without_wake(self.dashboard_state, job)
                return None
            if is_stale_wake:
                outcome = await stale_wake.fire(self.dashboard_state, self.cron_svc)
                # A tick every ten minutes that woke no one would fill the
                # shared run history, so it writes no row.
                job.quiet_run = stale_wake.quiet_outcome(outcome)
            else:
                outcome = await goal_reminder.fire(self.dashboard_state, job, stops=_check_in_stops)
            if not outcome:
                return None  # the gate stopped a check-in after its wait, and recorded it
            # The run's summary in the job's history: a check-in delivers
            # nothing itself, so without it a skip ("the mate is busy") would
            # read as a success that said nothing, silent job or not.
            job.set_run_result(redact(outcome))
            return outcome

        # A routine the person asked for in the desktop agent's panel works in apps as a run of
        # that agent (``dashboard.desktop_routine``), which asks the same two gates.
        if getattr(job, "works_in_apps", False) is True:
            from kiro_crew.cron_service.claims import RUN_CLAIM
            from kiro_crew.dashboard import desktop_routine

            gates = (_awaits_host_sign_in, _check_in_stops)
            of_run = RUN_CLAIM.get()
            assert of_run is not None  # the scheduler calls this for a run it claimed
            how, said = await desktop_routine.fire(
                self.dashboard_state, job, gates=gates, claim=of_run[1]
            )
            if how == desktop_routine.GATED:
                return None  # the gate recorded it, or the scheduler has it wait again
            said = redact(said)
            if how == desktop_routine.FAILED:
                job.last_status, job.last_error = "error", said
                job.record_failure()
                await self._alert_cron_failure(job, said)
                return None
            job.run_skipped = how != desktop_routine.DONE
            job.run_row = "stopped" if how == desktop_routine.STOPPED else ""
            job.set_run_result(said)
            return said

        # A Crew API schedule runs as that API's own turn, for the caller it was made
        # for (``dashboard.crew_api_schedule_runs``), after the same gates as above.
        from kiro_crew.dashboard import crew_api_schedule_runs

        if crew_api_schedule_runs.is_schedule_job(job):
            handed_over = False
            try:
                gate_reason, gate_starved = await _await_cron_fire_time_gate(
                    job, tool_name="cron_message_dispatch", tool_kind="cron_message"
                )
                if gate_starved:
                    return None
                if gate_reason:
                    # No response: fire() never took a manual run's promised id, and the
                    # route's settle keeps the failed Response under that id later.
                    crew_api_schedule_runs.set_outcome(job, "", ok=False)
                    job.last_status = "error"
                    job.last_error = redact(gate_reason)
                    job.fire_time_denied = True
                    try:
                        sel().log_tool_invocation(
                            session_key=f"cron:{job.id}",
                            tool_name="cron_message_dispatch",
                            tool_kind="cron_message",
                            outcome="denied",
                        )
                    except Exception:
                        logger.debug(
                            "SEL logging failed in Crew API schedule fire-time deny path",
                            exc_info=True,
                        )
                    await self._alert_cron_failure(job, gate_reason, denied=True)
                    return None
                if await _awaits_host_sign_in(job):
                    return None
                from kiro_crew import bot_pause

                if await _skips_for_paused_bot(job, live.snapshot() or getattr(self, "_cfg", None)):
                    job.fire_time_denied = True
                    job.run_skipped = True
                    job.set_run_result(bot_pause.PAUSED_SKIP)
                    return bot_pause.PAUSED_SKIP
                handed_over = True
            finally:
                # Every exit before fire() judges the grant: a stop's return, an error, a deadline.
                if not handed_over:
                    crew_api_schedule_runs.remove_if_ended(self.dashboard_state, job)
            ran = await crew_api_schedule_runs.fire(self.dashboard_state, job, self.cron_svc)
            if ran is None and (job.failure_recorded or job.refusal_cannot_clear):
                # A run that counted a failure tells its owner, as every other job's does,
                # and so does a run refused before dispatch that counted none, for anything
                # but a busy 409 or 429 (``refusal_cannot_clear``), held only by
                # ``alert_after_failures``. A skip, a stop, a busy refusal or a grant or
                # policy denial tells nothing.
                await self._alert_cron_failure(
                    job, job.last_error or "", uncounted=not job.failure_recorded
                )
            return None if ran is None else redact(ran)

        cap = await self._cron_capture(job)

        # ── A paused Bot's own schedule skips ──
        # Every kind of job (message, script, command), before anything is
        # dispatched, and after the capture, which freezes the job's selectors
        # before any await. Not a failure and not a success: no alert, and the
        # previous outcome and the failure count stand (`run_skipped`). The
        # runtime-only denial mark makes a one-time `at` job park and keeps a
        # delete-after-run one (`run_parks_one_shot`).
        from kiro_crew import bot_pause

        if await _skips_for_paused_bot(job, live.snapshot() or getattr(self, "_cfg", None)):
            job.fire_time_denied = True
            job.run_skipped = True
            # A recurring persistent message job keeps `last_result`: the next
            # run's do-not-repeat context, as `_defer_cron_before_dispatch` keeps
            # it. With no result of its own it writes no row, or the row reads
            # blank. A one-time job parks, so its result says why.
            if job.command or job.script or not job.persistent_session or job.schedule.kind == "at":
                job.set_run_result(bot_pause.PAUSED_SKIP)
            else:
                job.quiet_run = True
            return bot_pause.PAUSED_SKIP

        # ── An app's job never runs as a Bot, and a grant's session leaves no job ──
        # Every kind of job, before anything is dispatched: a script or command
        # job's tool calls take the captured store too. A policy denial like the
        # governance gates below, so it does not feed the auto-pause counter.
        from kiro_crew.dashboard.crew_api_app_turn import is_grants

        refusal = ""
        if is_grants(_job_owning_app(self, job, cap.cron_execution)):
            refusal = GRANT_JOB_REFUSAL
        elif _app_job_runs_as_bot(
            job, cap.cron_execution, cap.cron_agent, live.snapshot() or getattr(self, "_cfg", None)
        ):
            refusal = APP_JOB_BOT_REFUSAL
        if refusal:
            job.last_status = "error"
            job.last_error = refusal
            job.fire_time_denied = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name="cron_dispatch",
                    tool_kind="cron_message",
                    outcome="denied",
                    error=refusal,
                )
            except Exception:
                logger.debug("SEL logging failed in the app-job deny path", exc_info=True)
            # A grant's job is never let run, so the owner hears of it once; the job's
            # row keeps the reason.
            once: dict[str, Any] = {"once": True} if refusal is GRANT_JOB_REFUSAL else {}
            await self._alert_cron_failure(job, refusal, denied=True, **once)
            return None

        # ── An app's model turn never falls back to the owner's default agent ──
        # A job stored before its create was refused, or a manifest entry the
        # bridge has not yet re-applied. Same policy-denial shape as above.
        if _app_job_lacks_agent(self, job, cap):
            from kiro_crew.cron_service.identity import APP_JOB_NEEDS_AGENT

            job.last_status = "error"
            job.last_error = APP_JOB_NEEDS_AGENT
            job.fire_time_denied = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name="cron_dispatch",
                    tool_kind="cron_message",
                    outcome="denied",
                    error=APP_JOB_NEEDS_AGENT,
                )
            except Exception:
                logger.debug("SEL logging failed in the app-job agent deny path", exc_info=True)
            await self._alert_cron_failure(job, APP_JOB_NEEDS_AGENT, denied=True)
            return None

        # ── Concurrent execution guard ──
        if (job.script or job.command) and job.id in self._running_script_ids:
            logger.info("Cron '%s': previous execution still running, skipping", job.name)
            return None

        # ── Command mode: direct shell execution (sandboxed) ──
        if job.command:
            return await self._cron_run_command(job)

        # ── Code-based script execution (deterministic, no LLM) ──
        if job.script:
            # The script's tool calls present `cron:<id>`, and a spawn refuses a key
            # with no admitted memory mode: admit it with the captured mode for this
            # run only, in memory, unless the message arm already admitted it. Store
            # and member come from the job's record already (member_request_scope).
            script_key = f"cron:{job.id}"
            modes = getattr(self.ctx_builder, "_session_memory_modes", None)
            admitted = modes if isinstance(modes, dict) and script_key not in modes else None
            if admitted is not None:
                admitted[script_key] = cap.cron_execution.memory_mode
            try:
                result = await self._cron_run_script(job)
            finally:
                if admitted is not None:
                    admitted.pop(script_key, None)
            from kiro_crew.dashboard import page_refresh as _refresh

            if (
                job.last_status == "error"
                and not getattr(job, "run_never_started", False)
                and not getattr(job, "run_skipped", False)
                and not (getattr(job, "fire_time_denied", False) and _refresh.under_prefix(job))
            ):
                # A failed run writes no record, so the crewmate's page would keep the
                # last good one as current: the gateway records the failure there. A
                # run that never started (overlap guard, admission closed, pool
                # starved) is not a failure of the job, as the scheduler counts it.
                # Nor is a page refresh run refused before it ran (off, retired, a
                # changed file): Schedule's row says why, and a failure record on the
                # page would read as a broken script.
                await self._record_bound_script_failure(job)
            return result

        # ── Fire-time governance gate: message (LLM) jobs ──
        # Command and script jobs are gated inside their blocks above; a job
        # reaching this point dispatches an LLM turn, so it is gated here too:
        # without this check, disabling the cron capability after scheduling
        # would leave message jobs firing. Same deny semantics as the other
        # kinds: mark the run failed, keep the job.
        # Off-loop for the same reason as the command/script sites above, and
        # on the GOVERNANCE pool for the same reason: a message job gets no
        # pool allowance on either deadline, so gating it on the cron pool
        # would charge a saturated pool's queue directly to its execution
        # budget.
        if not await _message_gate_allows(job):
            return None
        # ── Reminder: the message reaches the user as written, no agent turn ──
        if job.notify_only is True:
            # As a command or script job: a restart that closed admission must
            # not see a delivery start after its last count of running work.
            if getattr(self.sessions, "admission_closed", False) is True:
                logger.info("Cron '%s': gateway admission is closed, deferring", job.name)
                _defer_cron_before_dispatch(job, "gateway admission is closed")
                return None
            return await self._deliver_cron_reminder(job)
        if await _awaits_host_sign_in(job):
            return None

        # ── First-run tab pre-create ──
        # The result injection at the end is the only other creator of the
        # job's dashboard tab, so a new job's first run would have none:
        # caller_slot_key refuses every session-control verb with
        # caller_unidentified, and sub-agent/widget/question/approval routing
        # finds no surface row. The tab must exist DURING the run. Eligibility
        # lives in the helper. After the fire-time gate, since a denied run
        # needs no tab; a run that then fails gets its ending row
        # (inject_cron_run_ending_to_dashboard).
        # The guarded wrapper keeps a failed mint from killing or consuming a
        # one-shot run (see _pre_create_cron_slot).
        if self.dashboard_state:
            await _pre_create_cron_slot(self.dashboard_state, job)

        # ── Sequential agent execution ──
        # When agent_sequence has multiple agents, run them sequentially
        # with per-agent session keys and per-job env vars.
        if agent_sequence_dispatches(cap.cron_agents):
            dispatch = self._cron_run_sequence(job, cap)
        else:
            # ── Single-agent path (existing behavior) ──
            # Per-job env vars (single-agent path) travel via extra_env passthrough
            dispatch = self._cron_run_single(job, cap, retry=_cron_callback)
        from kiro_crew.shared_crew.admission_entry import admitted_cron_dispatch

        return await admitted_cron_dispatch(
            job, _held(dispatch), still_allowed=lambda: _message_gate_allows(job)
        )

    async def _message_gate_allows(
        job: CronJob, *, tool_name: str = "cron_message_dispatch", tool_kind: str = "cron_message"
    ) -> bool:
        # False: the run must not start, and the gate recorded why (starved or denied).
        gate_reason, gate_starved = await _await_cron_fire_time_gate(
            job, tool_name=tool_name, tool_kind=tool_kind
        )
        if gate_starved:
            return False
        if gate_reason:
            # No record_failure() — see the command-path deny above: a
            # policy denial must not feed the auto-pause counter.
            job.last_status = "error"
            job.last_error = redact(gate_reason)
            job.fire_time_denied = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name=tool_name,
                    tool_kind=tool_kind,
                    outcome="denied",
                )
            except Exception:
                logger.debug("SEL logging failed in cron fire-time deny path", exc_info=True)
            await self._alert_cron_failure(job, gate_reason, denied=True)
            return False
        return True

    async def _awaits_host_sign_in(job: CronJob, *, quiet: bool = False) -> bool:
        # ── The host's own sign-in ──
        # An edition whose tools sign in with the host's own credential says when
        # it has expired (IdentityProvider.credential_freshness). A scheduled
        # agent turn started then fails at its first such tool and still reads
        # "ok", so it is not started: retained without counting, as a starved
        # run is, and its owner is told how to sign in again, once per wait
        # (_alert_cron_failure). A manual Run starts: its person is there. Command and script jobs do not wait,
        # since a failed call fails their run where a person sees it.
        from kiro_crew.preflight import expired_host_credential

        if self.cron_svc is not None and self.cron_svc.run_trigger(job.id) == "manual":
            return False
        # The job's own choice (CronJob.wait_for_host_sign_in): one that calls no
        # tool needing the sign-in starts, as before the hold.
        if job.wait_for_host_sign_in is False:
            return False
        # Retained for the whole await, as at the fire-time gate: a wake deadline
        # that cancels it must not consume a one-shot that never dispatched. A
        # probe that raised (a broken composition) is a failed run instead.
        # Bounded below the wake deadline as the gate is, so a slow probe on a
        # job with a short timeout ends in its own bound and the run starts.
        job.run_never_started = True
        try:
            expired = await expired_host_credential(cron_gate_budget(effective_wake_budget(job)))
        except Exception:
            job.run_never_started = False
            raise
        job.run_never_started = False
        # Taken off now: a run that does not wait again ends the wait.
        wait_row = sign_in_wait_rows.pop(job.id, None)
        if expired is None:
            return False
        _defer_cron_before_dispatch(job, expired.remedy)
        job.last_error_kind = "host_sign_in_held"
        told = await self._alert_cron_failure(job, expired.remedy, awaiting_sign_in=True)
        # A one-shot is retried on every timer pass while it waits, so only the
        # pass that opened the wait writes a history row (it told its owner, or
        # told nobody because the owner turned the notice off), and a pass after one
        # whose row was not written writes it instead. A recurring job writes one for
        # each slot it was held at, as a run at that slot would.
        one_shot = job.schedule.kind == "at"
        job.quiet_run = quiet or (
            one_shot and not told and (wait_row is None or wait_row.history_written)
        )
        if one_shot:
            from kiro_crew.cron_service.claims import RUN_CLAIM

            run = RUN_CLAIM.get()
            claim = run[1] if run is not None and run[0] == job.id else None
            # Bounded by the live jobs: a job removed while it waits never probes
            # again to clear its own entry.
            svc = self.cron_svc
            if svc is not None:
                for gone in [key for key in sign_in_wait_rows if svc.get_job(key) is None]:
                    del sign_in_wait_rows[gone]
            sign_in_wait_rows[job.id] = wait_row if job.quiet_run else claim
        # A held run with a history row also shows at the gateway's default log level.
        log = logger.info if job.quiet_run else logger.warning
        log("Cron '%s' (%s): the host sign-in expired; not starting this run", job.name, job.id)
        return True

    async def _held(dispatch: Any) -> Any:
        # ── The run's own holding ──
        # The task awaiting this is the cron run from before its first acquire
        # to its end, so a permit it holds is the run's own from the moment the
        # claim sets the session's turn_owner. The idle cleanup after a last
        # sub-agent (_reset_cron_parent_when_idle) reads that holder and leaves
        # a session this task holds to the run's finalizer. The outermost frame
        # owns the entry: a retry re-enters _cron_callback in the same task and
        # must not drop it when its own frame returns.
        run_task = asyncio.current_task()
        owned = run_task if run_task not in self._cron_runs_holding else None
        if owned is not None:
            self._cron_runs_holding.add(owned)
        try:
            return await dispatch
        finally:
            if owned is not None:
                self._cron_runs_holding.discard(owned)

    async def _cron_fire(job: CronJob) -> str | None:
        # The whole fire, for the overnight restart's count of work it would
        # cut: a reminder's send never reaches the agent dispatch _held tracks.
        in_flight = getattr(self, "_cron_fires_in_flight", None)
        if in_flight is None:
            # An orchestrator built without its init (a test double) has none.
            in_flight = self._cron_fires_in_flight = set()
        return await work_holders.track(in_flight, _cron_callback(job))

    self._cron_reconciled = False
    self._cron_armed = False
    # A store at the pre-directory location stays put here: readers resolve it
    # through store_path, and the first writer moves it under the store lock.
    # An unparseable store refuses every write, and the app cron cleanup
    # below and in the dashboard's startup hooks writes to it, so the
    # gateway could not start. create() moves it aside instead.
    self.cron_svc = await CronService.create(
        base_dir=data_home(), on_job=_cron_fire, quarantine_unreadable=True
    )
    moved = getattr(self.cron_svc, "quarantined_store", None)
    self._cron_quarantine = moved if isinstance(moved, Path) else None
    if self.dashboard_state:
        self.cron_svc.set_refresh_callback(self.dashboard_state.push_refresh)
    # A run its deadline ends never returns to _cron_callback, whose failure
    # paths are the only ones that alert; the service hands it back here.
    self.cron_svc.set_timeout_alert(self._alert_cron_timeout)
    # A changed page refresh script a sync or a Heartbeat found: the fire-time alert.
    self.cron_svc.set_changed_script_alert(
        lambda job, reason: self._alert_cron_failure(job, reason, denied=True, changed_script=True)
    )
    # A run the service's stop cuts short is filed cancelled and not retried,
    # so the owner is told here rather than left with only the history row.
    self.cron_svc.set_interrupt_alert(self._alert_cron_interrupted)
    # A persisted auto-pause never runs again until resumed; the save that
    # detects its rising edge runs on a worker thread, so the callback only
    # hands the async notice to this loop. The futures are tracked so the
    # exit path can drain a notice still in flight, bounded, before the loop
    # ends. Per-service, like the two alerts above: it dies with the service.
    # Read into a local while the create above still narrows the Optional:
    # the nested def below would widen the attribute for the checker.
    _cron_svc = self.cron_svc
    _loop = asyncio.get_running_loop()

    def _notify_auto_pause(job: CronJob, streak: int, reason: str) -> None:
        fut = asyncio.run_coroutine_threadsafe(
            self._alert_cron_auto_paused(job, streak, reason), _loop
        )
        # add() runs on whatever thread the save fired on while the done
        # callback discards on the loop thread; each set operation is atomic
        # under the GIL, so no lock is needed around the pair.
        self._auto_pause_alerts.add(fut)
        fut.add_done_callback(self._auto_pause_alerts.discard)

    _cron_svc.set_auto_pause_alert(_notify_auto_pause)

    # The deadline-ended runs' tab rows, from the run's own state the service hands
    # in. The dashboard is read when a run ends: the gateway boots it after this.
    def _write_run_ending(run: CronJob, detail: str) -> None:
        if self.dashboard_state is not None:
            inject_cron_run_ending_to_dashboard(self.dashboard_state, run, detail)

    _cron_svc.set_run_ending_alert(_write_run_ending)
    from kiro_crew.apps.boot_start import bring_up_for_job

    _cron_svc.set_app_starter(bring_up_for_job)

    async def _run_app_hook_job(job: CronJob, event: dict[str, str]) -> None:
        # A hook job's run (``run_execution``): its app's own on_schedule hook, for its
        # timeout_secs, cancelled past it. Silent on success: nothing is delivered.
        from kiro_crew.apps.cron_sdk import app_owner_name
        from kiro_crew.apps.hooks_integration import run_schedule_hook

        # The fire-time gate every kind passes: the app's enabled state and the
        # capabilities.cron switch. It records and alerts its own denial.
        if not await _message_gate_allows(
            job, tool_name="cron_hook_dispatch", tool_kind="cron_hook"
        ):
            return
        # As a command or script job: no app code starts after a restart closed admission.
        if getattr(self.sessions, "admission_closed", False) is True:
            _defer_cron_before_dispatch(job, "gateway admission is closed")
            return
        error = await run_schedule_hook(app_owner_name(job.created_by), job, event)
        if not error:
            return
        job.last_status, job.last_error = "error", error
        job.record_failure()
        await self._alert_cron_failure(job, error)

    _cron_svc.set_app_hook_runner(_run_app_hook_job)
    if self._no_crons:
        logger.info("Cron scheduler disabled (--no-crons)")
    elif arm:
        await self._reconcile_app_crons()
        if self._cron_reconciled:
            await self._start_cron_after_memory_ready()


async def _reconcile_app_crons(self: GatewayOrchestrator) -> None:
    """Take the jobs of disabled and execution-denied apps off before a timer is armed.

    ``CronService.create`` has loaded durable jobs but has not armed a timer yet. If
    this cleanup cannot complete, the entire scheduler stays stopped rather than risk
    firing a denied command: ``_start_cron_after_memory_ready`` arms nothing while
    ``_cron_reconciled`` is false. The gateway start runs it from
    ``_settle_agent_specs``: admission reads the policy first-run setup seeds.
    """
    if self._no_crons or self.cron_svc is None:
        return
    from kiro_crew.apps.bridges import reconcile_app_crons_for_execution

    try:
        await reconcile_app_crons_for_execution(self.cron_svc)
    except Exception:
        logger.exception(
            "App cron execution reconciliation failed; refusing to arm the cron scheduler"
        )
        return
    self._cron_reconciled = True


async def _record_bound_script_failure(self: GatewayOrchestrator, job: CronJob) -> None:
    """Record *job*'s failed run in the crew log of the crewmate it is bound to.

    Only for a job bound to a crewmate (``member_id``). The identity is the
    scheduler's own record of the job, never anything the script said. BEST-EFFORT and
    off the loop: the recorder never raises, and a failure that cannot be recorded
    (no crew log yet, the crew panel off) changes nothing about the run.
    """
    import asyncio as _asyncio

    from kiro_crew.dashboard.handlers.agent_panel import record_cron_failure

    member_id = str(getattr(job, "member_id", "") or "")
    if not member_id:
        return
    try:
        await _asyncio.to_thread(
            record_cron_failure, str(job.id), member_id, str(job.last_error or "")
        )
    except Exception:
        logger.debug("Cron '%s': failure record skipped", job.name, exc_info=True)


async def _alert_cron_timeout(self: GatewayOrchestrator, job: CronJob, detail: str) -> None:
    """The service's timeout alert: record a bound script's failure, then alert.

    A run its deadline ends is cancelled inside ``_cron_run_script``, so the failure
    record after it in ``_cron_callback`` never runs; this is where that run is
    recorded instead. A run that never started is skipped, as there.
    """
    if getattr(job, "script", None) and not getattr(job, "run_never_started", False):
        await self._record_bound_script_failure(job)
    await self._alert_cron_failure(job, detail)


async def _cron_capture(self: GatewayOrchestrator, job: CronJob) -> _CronCapture:
    """What one cron fire captures before it dispatches anything.

    The session key and prompt ``build_cron_session_context`` picks, a snapshot of
    the agent sequence, the execution the run is bound to with its memory store, and
    the agent it dispatches: the configured default stands in for the bare floor
    only where that is safe. Every kind of job captures, before the overlap guard.
    """
    # helper picks stable vs ephemeral session key; a persistent job's previous
    # result is carried separately, framed as data, ahead of the request.
    session_key, msg = build_cron_session_context(job)
    from kiro_crew.dashboard.cron_deny_allow import run_view

    # Taken with the prompt, before any await, so the waivers match what runs.
    deny_view = run_view(job)
    reads_at_capture = reads_job_holds(job)
    # A single-agent retry runs on the key of the run it retries (``_cron_run_single``).
    retry_key = getattr(job, "_cron_retry_session_key", None)
    if isinstance(retry_key, str) and retry_key:
        session_key = retry_key
    from kiro_crew.cron_service.identity import cron_prior_result_context

    prior_result = cron_prior_result_context(job)

    from kiro_crew.cron import resolve_cron_memory
    from kiro_crew.execution_context import (
        execution_for_store,
        execution_from_record,
    )

    # Snapshot the job before yielding; reloading a cron cannot rebind it.
    cron_agents = list(job.agent_sequence)
    # ── Default-agent fallback (LLM jobs) ──
    # A job with no agent_id runs config.agent.default_agent, like the chat
    # transports. Otherwise dispatch falls to AcpClient's "kirocrew" floor,
    # which carries none of the default agent's MCP servers.
    #
    # Resolved above the branch and applied below it, to the dispatched agent
    # only, and only where that agent is still the bare "kirocrew" floor:
    #   * Above the branch, because every post-migration record carries
    #     `execution_context` and takes the other arm.
    #   * Not into the capture: `bind_session_execution` publishes it under the
    #     stable key `cron:{job.id}` and refuses a candidate that differs from
    #     the recorded one, so a changed `template_id` makes every later fire
    #     raise "session already belongs to another execution" until the job
    #     auto-pauses.
    #   * Floor-gated, because a captured `template_id` naming a real template
    #     is a deliberate selection (see the gate below).
    # job.agent_id is never mutated. A dispatching agent_sequence owns its own
    # dispatch (agent_sequence_dispatches); a lone entry is dormant and falls
    # through to agent_id. A non-str configured default degrades to the floor.
    _default_agent = ""
    # True once the dispatched agent came from ``agent.default_agent``.
    # That field is the TEMPLATE namespace (config/sections_agent.py, free-form
    # str, no alias validation) -- unlike the alias-namespaced default,
    # which has its own `default_agent_not_alias` guard. The collapse in
    # _resolve_cron_agent treats ANY name that keys ``cfg.agents`` as a
    # crew alias, so without this flag a default that merely shares a
    # name with a crew member would hand an agent-less cron that crew's
    # workspace and capability MCP servers -- a silent capability and
    # identity widening, announced at DEBUG only.
    _default_substituted = False
    _agentless_job = not (job.agent_id or "").strip() and not agent_sequence_dispatches(
        job.agent_sequence
    )
    if _agentless_job:
        try:
            # Prefer the last applied reload over the boot snapshot: the config
            # watcher adopts agent.default_agent live, while self._cfg is
            # rebuilt only by unrelated MCP handlers.
            _cfg_now = live.snapshot() or self._cfg
            _configured = _cfg_now.agent.default_agent
            if isinstance(_configured, str):
                _default_agent = _configured.strip()
        except Exception:
            _default_agent = ""
    if job.execution_context is not None:
        cron_execution = execution_from_record({"execution_context": job.execution_context})
    else:
        legacy_selection = CronJob(
            id=job.id,
            name=job.name,
            message=job.message,
            member_id=job.member_id,
            memory_store=job.memory_store,
            agent_id=job.agent_id,
        )

        def resolve_legacy_execution():
            # Both calls can load configuration. The worker sees only
            # captured selectors, never the scheduler's mutable job.
            resolve_cron_memory(legacy_selection, validate_memory_files=False)
            return execution_for_store(
                legacy_selection.memory_store,
                template_id=legacy_selection.agent_id or "kirocrew",
            )

        cron_execution = await asyncio.to_thread(resolve_legacy_execution)
    # The governance gate's agent is the name a chat turn on this agent hands
    # it. A capture that selected a member runs as that member whatever the job
    # names in agent_id (the dashboard saves a template there beside member_id;
    # cron_update may set another member's name), so the gate gets the member's
    # live alias, the one _resolve_cron_agent dispatches through
    # member_config_for_id, else its captured selection_name. Only a capture
    # that selected no member uses the job's own alias. Read here, before the
    # worker swap below rewrites a crewmate's selection to the worker template,
    # and kept apart from the dispatched template. A capture that selected
    # nothing falls back to the dispatched agent at the return, so a
    # substituted default is named as a chat turn on the default is.
    if cron_execution.member_id or cron_execution.selection_kind == "member":
        _gate_alias = ""
        if cron_execution.member_id:
            try:
                from kiro_crew.execution_context import member_config_for_id

                _gate_cfg = live.snapshot() or getattr(self, "_cfg", None)
                if _gate_cfg is not None:
                    _gate_alias, _ = member_config_for_id(_gate_cfg, cron_execution.member_id)
            except Exception:
                _gate_alias = ""
        if not _gate_alias and cron_execution.selection_kind == "member":
            _gate_alias = cron_execution.selection_name.strip()
    else:
        _gate_alias = (job.agent_id or "").strip()
    _bot_member_id = (
        cron_execution.member_id
        if cron_execution.selection_kind == "member" and isinstance(cron_execution.member_id, str)
        else ""
    )
    if not agent_sequence_dispatches(cron_agents):
        # A crewmate's scheduled turn is work, so it runs on that crewmate's
        # worker (its kit, servers and permissions), never on the conductor its
        # chat runs on. The key, store, member and mode are the capture's; only
        # the selection becomes the worker's. Read at every fire, so a job
        # captured before the crewmate owned its file needs no migration.
        from kiro_crew.mate_worker import cron_worker_execution

        # The live config the resolver below reads, never a reload: the capture
        # runs on the loop's behalf and a fire must not reread config.json.
        _cfg_live = live.snapshot() or getattr(self, "_cfg", None)
        worker_execution = (
            await asyncio.to_thread(cron_worker_execution, cron_execution, _cfg_live)
            if _cfg_live is not None
            else None
        )
        if worker_execution is not None:
            cron_execution = worker_execution
    cron_memory_store, cron_agent = (
        cron_execution.store.legacy_name,
        cron_execution.template_id,
    )
    # The configured default lands only here: cron_agent is read only by
    # _resolve_cron_agent and the `agent=` kwargs below, which no durable
    # record compares. Every gate is needed:
    #   * cron_agent is still the "kirocrew" floor (after .strip()). A schedule
    #     made from a template chat with no `agent` names its template only in
    #     the captured template_id (bind_cron_memory in cron_service/identity.py
    #     overwrites it only `if job.agent_id`). Overriding that would split
    #     dispatch from the captured store and from dispatched_agents_from_disk,
    #     the delete guard's view of dispatch.
    #   * No cron_execution.member_id. A member whose agent names no kiro_agent
    #     captures the floor spelling; substituting would inject the default
    #     template's prompt into that member's envelope and bill usage to it.
    #   * selection_kind != "member". A pre-migration member persists no
    #     member_id; selection_kind is the authoritative namespace.
    #   * No job.member_id. On the `execution_context is None` arm,
    #     execution_for_store rebuilds the capture as a "template" with a null
    #     member_id, so the job is the only evidence of a member selection.
    #     A truthy non-str declines, which keeps the floor.
    if (
        _default_agent
        and (cron_agent or "").strip() in ("", "kirocrew")
        and not job.member_id
        and not cron_execution.member_id
        and cron_execution.selection_kind != "member"
    ):
        # ── Spawn-allowlist divergence gate ──
        # The substitution reaches the dispatched `agent=` only, while
        # bind_session_execution publishes the UNSUBSTITUTED capture
        # under `cron:{job.id}` -- which it must, for the auto-pause
        # reason above. Both spawn entry points derive the parent's
        # declaration from that record alone: read_session_execution(
        # parent) -> parent_spawn_allowlists(execution.template_id), in
        # dashboard/handlers/messaging.py and the off-loop twin in
        # subagent.py. The floor spelling resolves to `()`, which
        # _vet_parent_available_agents admits as "no declaration to
        # honour" -- so a toolsSettings.subagent.availableAgents list on
        # the substituted template is never consulted and a child it
        # forbids starts.
        #
        # Honouring it would need a NON-DURABLE parent execution the
        # spawn gate reads. Until that exists, a default that declares an
        # allowlist is not substituted, and the job keeps the floor.
        #
        # DENY BY DEFAULT. A non-empty tuple declines, and so does the
        # reader's `None`. Only `()` -- "no readable spec declares this
        # name, and every spec file parsed" -- permits the substitution.
        #
        # `None` must not substitute on the theory that the spawn gate
        # refuses anyway because it asks about the CAPTURE's floor
        # spelling. That premise is false: `agent.py` generates and
        # installs `kirocrew.json` into the agents directory and
        # `config/defaults.json` declares `"name": "kirocrew"`, so a
        # readable spec DOES declare the floor name -- and
        # `parent_spawn_allowlists` answers `None` only when NO readable
        # spec declares the name while some file could not be read. For
        # the floor it therefore returns `()`, "no declaration to
        # honour", and the gate ADMITS. `None` is exactly the state where
        # a restrictive declaration may be sitting in the spec file the
        # hardened reader refused, in a shared user-writable directory,
        # so letting a falsy value skip the check is the deny-by-default
        # violation this clause exists to avoid.
        from kiro_crew.subagent import parent_spawn_allowlists as _spawn_allowlists

        _declared = await asyncio.to_thread(_spawn_allowlists, _default_agent)
        if _declared or _declared is None:
            logger.warning(
                "Cron '%s': default agent %r %s, and the captured "
                "execution's floor template cannot carry that declaration to "
                "the spawn gate; keeping the floor for this fire rather than "
                "dispatching a restricted agent whose allowlist would not be "
                "honoured",
                job.name,
                _default_agent,
                (
                    "declares toolsSettings.subagent.availableAgents"
                    if _declared
                    else "has an unreadable agent spec, so its "
                    "toolsSettings.subagent.availableAgents is unknown"
                ),
            )
        else:
            cron_agent = _default_agent
            _default_substituted = True
    from kiro_crew.dashboard.cron_deny_allow import same_work

    # The capture awaited above: a job edited meanwhile runs with no waiver.
    if not same_work(deny_view, job):
        deny_view = None
        reads_at_capture = False
    return _CronCapture(
        session_key,
        msg,
        cron_agents,
        cron_execution,
        cron_memory_store,
        cron_agent,
        _default_substituted,
        prior_result,
        _gate_alias or cron_agent,
        _bot_member_id,
        deny_view,
        reads_at_capture,
    )


#: Why a fire of an app's job that captured a Bot's execution is refused.
APP_JOB_BOT_REFUSAL = (
    "an app's schedule cannot run as a Bot; recreate it with one of the app's own agents"
)

#: Why a fire of a job that a session of an app's grant left is refused. No create makes
#: one; the grant's own schedules are fired by ``crew_api_schedule_runs`` instead.
GRANT_JOB_REFUSAL = (
    "not run: an app's turn left this schedule, which it may not do; delete it or make your own"
)


def _job_is_an_apps(job: CronJob) -> bool:
    """Whether *job* carries an app's creator tag."""
    return str(getattr(job, "created_by", "") or "").startswith("app:")


async def _skips_for_paused_bot(job: CronJob, cfg: Any) -> bool:
    """Whether *job* runs as one Bot alone whose thread is paused (``bot_pause``)."""
    import asyncio

    from kiro_crew import bot_pause, crew_pause

    await crew_pause.ensure_loaded()
    if cfg is None or not crew_pause.paused_roots():
        return False
    return bool(await asyncio.to_thread(bot_pause.paused_bot_for_job, job, cfg))


def _app_job_runs_as_bot(
    job: CronJob, cron_execution: ExecutionContext, cron_agent: str, cfg: Any
) -> bool:
    """Whether *job* is an app's and runs on a Bot's own: its capture or a file it names.

    An app does not reach a Bot's memory store or chat by naming the Bot
    (``execution_context.is_bot_own_execution``). A create refuses such a job; one
    stored before that refusal still carries the capture, and is refused here.
    Nor does it reach a Bot's own file: a name the job stores, its ``agent_id``
    or any ``agent_sequence`` step, is judged for every job. The effective
    ``cron_agent`` after default substitution is judged only for a job that
    dispatches an agent. In the template namespace a Bot's own file
    (``mate_worker.is_mate_owned_agent``) would load that Bot's prompt, servers
    and tools, so such a job fails by name before dispatch.
    """
    from kiro_crew import mate_worker
    from kiro_crew.execution_context import is_bot_own_execution

    if not _job_is_an_apps(job):
        return False
    names = [job.agent_id, *(job.agent_sequence or [])]
    if not (job.script or job.command):
        names.append(cron_agent)
    return is_bot_own_execution(cron_execution, cfg) or any(
        mate_worker.is_mate_owned_agent(str(name or "").strip()) for name in names
    )


def _job_owning_app(
    self: GatewayOrchestrator, job: CronJob, execution: ExecutionContext | None = None
) -> str:
    """The app that made *job*: its ``app:`` tag, the app its capture names, or the app
    owning its maker session.

    A job the ``cron_add`` tool made from an app's session carries no tag. Its capture
    keeps the maker's app (*execution*, the record ``/api/spawn`` also reads app
    identity from), including for a job made by such a job's own run. A job whose
    maker was released keeps the app its maker chain resolved to in
    ``released_app_origin``. Failing that, the stored maker key is resolved in its own namespace
    (``token_auth_callers.app_owner_of_session_key``); a maker the registries no
    longer hold (a deleted slot, a finished run) resolves to no app.
    """
    from kiro_crew.apps.cron_sdk import app_owner_name

    owner = app_owner_name(getattr(job, "created_by", "") or "")
    if not owner and execution is not None:
        owner = str(getattr(execution, "app", "") or "")
    released_origin = getattr(job, "released_app_origin", "")
    if not owner and isinstance(released_origin, str):
        owner = released_origin
    maker = str(getattr(job, "session_key", "") or "")
    if owner or not maker:
        return owner
    from kiro_crew.dashboard.token_auth_callers import app_owner_of_session_key

    state = getattr(self, "dashboard_state", None)
    if state is None:
        return ""
    return app_owner_of_session_key(
        getattr(state, "_slots", None),
        maker,
        getattr(getattr(state, "crons", None), "_jobs", None),
        getattr(getattr(state, "subagents", None), "_agents", None),
    )


def _app_job_lacks_agent(self: GatewayOrchestrator, job: CronJob, cap: _CronCapture) -> bool:
    """Whether *job* is an app's model turn that would run on the owner's default agent.

    That is the ``kirocrew`` floor the capture names when no agent was chosen, or the
    configured ``agent.default_agent`` standing in for it
    (``cron_service.identity.names_no_agent``), or a dispatching ``agent_sequence``
    with a step that names no agent. A command or script job or a ``notify_only``
    reminder runs no agent and a member capture runs its member's, so neither is
    judged. The owner's own jobs are never judged.
    """
    from kiro_crew.cron_service.identity import agent_sequence_dispatches, names_no_agent

    if job.script or job.command or job.notify_only is True:
        return False
    if agent_sequence_dispatches(cap.cron_agents):
        # Each step dispatches as the agent it names; one naming none runs the floor.
        if not any(names_no_agent(str(step or "")) for step in cap.cron_agents):
            return False
        return bool(_job_owning_app(self, job, cap.cron_execution))
    execution = cap.cron_execution
    if execution.member_id is not None or execution.selection_kind == "member":
        return False
    if not (cap.default_substituted or names_no_agent(cap.cron_agent)):
        return False
    return bool(_job_owning_app(self, job, execution))


def _app_job_names_bot(job: CronJob, alias: str | None, cfg: Any) -> bool:
    """Whether *job* is an app's and *alias*, a name it stores, is a Bot's own row.

    Such a name is dispatched in the template namespace
    (``_resolve_cron_agent(..., template_namespace=True)``): the run takes none
    of the Bot's agent, workspace, model pin or crew identity, and a name no
    template declares fails the run by name. A row on the shared store still
    collapses, as for any job. In memory; a row whose binding cannot be
    resolved answers True, so it is not handed to an app on a guess.
    """
    if not alias or not _job_is_an_apps(job) or alias not in (getattr(cfg, "agents", None) or {}):
        return False
    from kiro_crew.execution_context import is_bot_own_execution, resolve_member_execution

    try:
        return is_bot_own_execution(resolve_member_execution(cfg, alias), cfg)
    except ValueError:
        return True


def _resolve_cron_agent(
    self: GatewayOrchestrator,
    cron_execution: ExecutionContext,
    alias: str | None,
    *,
    template_namespace: bool = False,
    sequence_step: bool = False,
) -> "tuple[str | None, str | None, str | None]":
    """Resolve a cron agent alias to (kiro_agent, cwd, crew_alias).

    A channel-bound cron carries the channel's agent ALIAS (e.g. ``in-3d``),
    but kiro-cli accepts only a materialized agent mode, so the raw alias fails
    with "Agent mode 'in-3d' is not available". Like ``_turn_admit``'s
    ``_allocation_kwargs``, dispatch the alias's ``kiro_agent`` in its workspace
    ``cwd`` and return ``crew_alias`` for ``crew_agent=``. Without it
    ``resolve_crew_identity`` returns ``""`` and the crew's member gates,
    pinned model / reasoning effort and watchdog windows are skipped. Returns
    (None, None, None) on any miss, so the caller keeps the raw value.

    ``sequence_step`` marks an ``agent_sequence`` step, where ``alias`` is the
    step's own crew. The captured-member pin is then skipped so each step runs
    as its own crew; the captured memory store stays shared by every step.
    """
    if not alias:
        return None, None, None
    # A template-namespace name is NOT a crew alias, even when it
    # happens to key ``cfg.agents``. ``agent.default_agent`` is a
    # free-form str in the template namespace with no alias
    # validation (config/sections_agent.py), so an operator naming a crew
    # member there is ordinary input -- and the collapse below keys
    # only on membership in ``cfg.agents``, then returns the alias as
    # ``crew_agent``, which ``resolve_crew_identity`` honours
    # verbatim. That would give an agent-less cron the named crew's
    # workspace, pinned model and capability MCP servers, silently
    # apart from a DEBUG line. Return the EXPLICIT no-crew spelling
    # rather than the miss tuple the other early returns use: `""`
    # is what `resolve_crew_identity` documents as opting out of the
    # fallback ("an explicit crew_agent wins verbatim -- including
    # \"\""), while `None` is the fallback-ENABLED spelling, so a
    # `None` here would still let `if agent and agent in
    # config.agents` reselect the colliding crew (loader.py) and the
    # bypass would be a no-op. `kiro_agent`/`cwd` stay None so the
    # name dispatches as the TEMPLATE it was configured as, in the
    # default workspace.
    # Consequence to expect, and the intended one: a default that is
    # really only a crew alias now fails closed and loudly with
    # "Agent mode '<name>' is not available", instead of quietly
    # inheriting that crew's identity.
    if template_namespace:
        return None, None, ""
    try:
        from kiro_crew.config.loader import resolve_agent_bindings
        from kiro_crew.config.loader_locations import usable_workspace_dir_from_entry

        cfg = getattr(self, "_cfg", None)
        # Prefer the last applied reload: an agent created at runtime is in
        # live.snapshot() but not in the boot self._cfg.
        cfg = live.snapshot() or cfg
        if cfg is None:
            return None, None, None
        agents = getattr(cfg, "agents", None) or {}
        # Resolve a member execution by IDENTITY, not name. The store was
        # captured at authoring; if a same-name alias was deleted and
        # recreated, a by-name lookup would bind the new member's runtime to
        # the retired member's store. member_config_for_id pins to the captured
        # member_id and raises on a mismatch, so we fall back to the raw value.
        # Skipped for an agent_sequence step, whose ``alias`` is its own crew.
        resolved_alias = alias
        captured_member = None if sequence_step else getattr(cron_execution, "member_id", None)
        from kiro_crew.mate_worker import MATE_WORKER_AGENT, is_own_worker_execution

        own_worker = not sequence_step and is_own_worker_execution(cron_execution)
        if captured_member:
            try:
                from kiro_crew.execution_context import member_config_for_id

                resolved_alias, _ = member_config_for_id(cfg, captured_member)
            except Exception:
                logger.debug(
                    "cron member identity %r not resolvable in live cfg; "
                    "leaving agent %r unchanged",
                    captured_member,
                    alias,
                    exc_info=True,
                )
                return None, None, None
        # A non-member execution collapses only a real Kiro Crew alias:
        # resolve_agent_bindings falls back to the default agent for an unknown
        # name, which would rewrite a real kiro mode (e.g. 'kirocrew-lite').
        elif alias not in agents:
            return None, None, None
        # validate_memory_files=False: this runs on the event loop, and the
        # default does a synchronous stat + SQLite read. The session validates
        # the store later.
        bindings = resolve_agent_bindings(cfg, resolved_alias, validate_memory_files=False)
        kiro_agent = bindings.kiro_agent or None
        if own_worker:
            # The crewmate's alias resolves to its chat agent, the conductor; a
            # scheduled turn runs on its worker instead, in the crewmate's
            # workspace. No crew alias: a worker is a template session whose
            # identity is its record (member, store), as a hand-off opens it.
            kiro_agent = MATE_WORKER_AGENT
        # Anchor the workspace dir by the one placement rule. The
        # resolved bindings.workspace_dir is the RAW configured value
        # (e.g. the shipped relative default "workspace"); handing
        # that to the provider as a cwd would resolve it against the
        # gateway PROCESS directory, not the data home. Resolve the
        # alias's workspace entry through workspace_dir_from_entry so
        # a relative dir anchors under config_dir() and an absolute
        # dir is honored as-is.
        agent_cfg = agents.get(resolved_alias)
        ws_name = getattr(agent_cfg, "workspace", None) if agent_cfg else None
        ws_entry = None
        if ws_name:
            ws_entry = getattr(cfg, "workspaces", {}).get(ws_name)
        # workspace_dir_from_entry(None) is the BASE workspace
        # directory under config_dir() — the documented answer for an
        # unmapped/empty workspace name (loader.py's workspace_dir_for
        # rule). Deliberately NOT cfg.default_workspace's dir: that
        # rule forbids an unmapped name hopping to whatever absolute
        # dir the default declares, so a missing mapping anchors to
        # the data home rather than escaping it (or defaulting to the
        # gateway process cwd via a None).
        # A sensitive folder falls back to the base workspace, as chat does for its default
        # project folder. A folder that is not there yet is kept: it is created on use.
        ws_dir = usable_workspace_dir_from_entry(ws_entry, ws_name or "", must_exist=False)
        cwd = str(ws_dir) if ws_dir else None
        # Carry the identity-resolved alias back as crew_alias:
        # prepare_runtime needs it to resolve the member identity (the
        # kiro_agent name alone is not a config.agents key), and it is
        # the alias pinned to the captured member_id above.
        return kiro_agent, cwd, ("" if own_worker else resolved_alias)
    except Exception:
        logger.debug("cron agent resolve failed for %r", alias, exc_info=True)
        return None, None, None


def _worker_run_pick(config: Any, execution: Any, job: CronJob) -> tuple[str, str, str]:
    """``(model, effort, effort_without_model)`` a Bot's scheduled worker turn starts on.

    The pair a hand-off to the Bot's worker starts on (``worker_start_pair``): a
    model the hand-off's guards refuse is dropped, never fatal, and the Bot's own
    effort goes with it. A job that names its model keeps it, and only the
    profile's ``worker_reasoning_effort`` rides that model: the Bot's own level was
    chosen for another one. ``effort_without_model`` is the effort the run keeps
    when its model is dropped later, such as in the model retry. An empty entry
    means that half stays with the factory's chain.
    """
    from kiro_crew.config.sections import coerce_effort, worker_session_defaults
    from kiro_crew.crewmate_harness import crew_for_member_id
    from kiro_crew.dashboard.session_control_parts.session_create_pins import worker_start_pair
    from kiro_crew.execution_context import member_config_for_id
    from kiro_crew.mate_worker import crewmate_worker_backend

    _, bot = member_config_for_id(config, str(execution.member_id))
    worker_effort = coerce_effort(bot.worker_reasoning_effort)
    if job.model:
        return "", worker_effort, worker_effort
    crew = crew_for_member_id(config, str(execution.member_id))
    try:
        model, effort = worker_start_pair(bot, config, crew, crewmate_worker_backend(config, crew))
    except Exception as exc:
        logger.warning("cron '%s': worker pair unresolved (%s)", job.name, type(exc).__name__)
        return "", worker_effort, worker_effort
    if not model and worker_session_defaults(bot)[0]:
        # The helper names no reason, and the model value is never logged.
        logger.warning("cron '%s': the Bot's model is not carried on its worker", job.name)
    return model, effort, worker_effort


def _start_scoped_out(client: Any, pinned: str) -> bool:
    """Whether the session's start left *pinned* off as another harness's model.

    Such a pin is no refusal: ``model_pin_refused`` stays empty and the session runs
    the harness default. The factory's selection and a launch-argument harness
    record the pin in ``model_pin_scoped_out``. A start that judged the pin against
    the session's own model list (``apply_configured_model``) records nothing, so
    that judgement is asked again. The reader a sub-agent spawn uses for its own
    pin (``_refused_spawn_pin``). Never raises: the caller holds a session claim.
    """
    try:
        from kiro_crew.subagent import _names_one_model, _spawn_pin_out_of_scope

        recorded = getattr(client, "model_pin_scoped_out", "")
        if isinstance(recorded, str) and _names_one_model(recorded, pinned):
            return True
        return _spawn_pin_out_of_scope(pinned, client)
    except Exception:
        logger.debug("cron: pin scope of the session unreadable", exc_info=True)
        return False


async def _acquire_with_model_fallback(
    self: GatewayOrchestrator,
    job: CronJob,
    cron_execution: ExecutionContext,
    key: str,
    agent_id: str | None,
    cwd: str | None = None,
    crew_agent: str | None = None,
    *,
    execution: ExecutionContext | None = None,
    replace_execution: bool = False,
) -> "tuple[LLMProvider, bool, bool, bool, Any]":
    """get_or_create honoring job.model; if that model is
    unavailable, retry once with the registry default.
    Returns (client, is_new, resumed, downgraded, claim_token).

    ``agent_id`` is the RESOLVED kiro agent mode (an alias must be
    collapsed via _resolve_cron_agent before this call), ``cwd``
    is that agent's workspace so the session runs in the right tree,
    and ``crew_agent`` is the original alias so prepare_runtime
    resolves the member identity (its capability gates, model /
    reasoning-effort pins, and watchdog windows). ``execution``
    overrides only the record published under the session key; its
    store and member identity must remain the captured run's.
    ``replace_execution`` admits a sequence step's template switch
    only while the durable record still matches the fresh read.
    """

    assert self.sessions is not None
    from kiro_crew.agent_sdk.spec_hooks import make_claim_token as _claim_token
    from kiro_crew.execution_context import (
        bind_session_execution,
        read_session_execution,
    )

    # A stateless run's KAS record goes with its transcript.
    from kiro_crew.kas_record_retirement import note_stateless_run_session

    bound_execution = execution if execution is not None else cron_execution
    if replace_execution:
        expected_execution = await asyncio.to_thread(read_session_execution, key)
        await asyncio.to_thread(
            bind_session_execution,
            key,
            bound_execution,
            replace_existing=True,
            expected=expected_execution,
        )
    else:
        await asyncio.to_thread(bind_session_execution, key, bound_execution)
    # A crewmate's scheduled turn runs on its worker (``cron_worker_execution``),
    # so its key takes the worker's backend route (``select_provider_backend``:
    # the crewmate's member backend), as a hand-off's worker does.
    from kiro_crew.mate_worker import is_own_worker_execution, note_worker_session

    note_worker_session(key, bound_execution)
    modes = getattr(self.ctx_builder, "_session_memory_modes", None)
    if isinstance(modes, dict):
        # A separately scheduled run is durable work, not a child
        # conversation. Only this trusted dispatch admits its key.
        from kiro_crew.messaging.privacy_mode import strictest
        from kiro_crew.subagent_persistence import bind_session_memory_mode
        from kiro_crew.workflows.registry import _await_owned

        publication = asyncio.create_task(
            asyncio.to_thread(bind_session_memory_mode, key, bound_execution.memory_mode)
        )
        admitted_mode = await _await_owned(publication)
        modes[key] = strictest((admitted_mode, modes.get(key, "persistent"))) or "persistent"

    async def _rebind_prepared_execution(client: LLMProvider) -> None:
        if not replace_execution:
            return
        prepared_template = getattr(client, "loaded_capability_template", None)
        if (
            not isinstance(prepared_template, str)
            or not prepared_template
            or prepared_template == bound_execution.template_id
        ):
            return
        rebound = bound_execution.with_template(prepared_template, crew_agent or "")
        await asyncio.to_thread(
            bind_session_execution,
            key,
            rebound,
            replace_existing=True,
            expected=bound_execution,
        )

    # A Bot's own worker allocates with no crew name (``_resolve_cron_agent``), so the
    # factory finds no Bot there to read a model or effort pin from. The scheduled turn
    # takes the pick a worker the Bot opens with ``session_create`` takes.
    carried_model = carried_effort = retry_effort = ""
    own_worker = is_own_worker_execution(bound_execution)
    if own_worker:
        try:
            carried_model, carried_effort, retry_effort = _worker_run_pick(
                live.snapshot() or getattr(self, "_cfg", None), bound_execution, job
            )
        except Exception:
            logger.debug("cron '%s': worker pick unresolved", job.name, exc_info=True)
            carried_model = carried_effort = retry_effort = ""
    worker_effort: dict[str, Any] = (
        {"reasoning_effort_override": carried_effort} if carried_effort else {}
    )
    pinned_model = job.model or carried_model

    # An app's own agent runs under its app's home masks here too, as from the palette.
    from kiro_crew.apps.agent_launch import bind_scheduled_run, release_scheduled_run

    await asyncio.to_thread(bind_scheduled_run, key, agent_id or "")
    try:
        # The acquire runs the Kiro account check first
        # (chat_turn.account_identity.install_acquire_identity_check), which
        # retires a session this job kept alive past an earlier fire when the
        # account that session holds is not the signed-in one.
        try:
            client, is_new, resumed = await self.sessions.get_or_create(
                key,
                agent=agent_id,
                crew_agent=crew_agent,
                channel_id=job.channel,
                approval_policy=job_session_approval_policy(job.approval_mode),
                model=pinned_model or None,
                extra_env=_cron_extra_env(job),
                cwd=cwd,
                **worker_effort,
            )
            # A retained session keeps an earlier fire's Trust otherwise.
            settle_job_session_policy(self.sessions, key, job.approval_mode)
            # Minted the instant the claim returns, BEFORE the rebind await below: a
            # hard Stop and a successor claim during that await cannot make the token
            # name the successor. See spec_hooks re-projection.
            _token = _claim_token(self.sessions, key)
            await asyncio.to_thread(note_stateless_run_session, key, client)
            await _rebind_prepared_execution(client)
            # A config-option backend refuses a pin without raising and
            # stays on its default: the same downgrade as the except
            # below, so report it the same way.
            # With no model sent there is no pin to refuse, and the client is not read.
            # A pin the start left off as another harness's model runs the same default,
            # and the session records it as no refusal: count it as one here, on the
            # Bot's worker only. A run not on the worker reads only the refusal.
            refused = bool(pinned_model) and (
                provider_model_pin_refused(client)
                or (own_worker and _start_scoped_out(client, pinned_model))
            )
            # A retained session still records the refusal from its own start. Only the
            # fire that started the session pushes the effort: a later fire must leave
            # the session on the pair it started on until its next cold start.
            if is_new and refused and retry_effort:
                from kiro_crew.workflows.agent_exec import apply_step_effort

                try:
                    await apply_step_effort(client, retry_effort)
                except Exception as exc:
                    logger.warning(
                        "Cron '%s': worker effort apply after model refusal failed (%s)",
                        job.name,
                        type(exc).__name__,
                    )
                except BaseException:
                    # The caller records the claim only after this helper returns. A
                    # cancellation here, such as the cron deadline, gives the claim
                    # back first, or the next fire of the job waits on it.
                    self.sessions.release(key)
                    raise
            return client, is_new, resumed, bool(job.model) and refused, _token
        except Exception as model_exc:
            if not pinned_model:
                raise
            # Only fall back when the failure plausibly implicates the
            # pinned model; unrelated session-creation errors (provider
            # spawn, missing factory, transient I/O) must propagate so
            # they are not misreported as a model downgrade.
            _err = str(model_exc).lower()
            if "model" not in _err and pinned_model.lower() not in _err:
                raise
            logger.warning(
                "Cron '%s': model %r unavailable (%s); retrying with default",
                job.name,
                pinned_model,
                model_exc,
            )
            # The model is gone, so the Bot's own effort goes with it (``_worker_run_pick``).
            worker_effort = {"reasoning_effort_override": retry_effort} if retry_effort else {}
            client, is_new, resumed = await self.sessions.get_or_create(
                key,
                agent=agent_id,
                crew_agent=crew_agent,
                channel_id=job.channel,
                approval_policy=job_session_approval_policy(job.approval_mode),
                extra_env=_cron_extra_env(job),
                cwd=cwd,
                **worker_effort,
            )
            settle_job_session_policy(self.sessions, key, job.approval_mode)
            # Minted before the rebind await, as on the primary arm.
            _token = _claim_token(self.sessions, key)
            await asyncio.to_thread(note_stateless_run_session, key, client)
            await _rebind_prepared_execution(client)
            # A carried model the backend refused is no downgrade the job asked for.
            return client, is_new, resumed, bool(job.model), _token
    except BaseException:
        # A claim that failed or was cancelled with no session on the key leaves no
        # session whose reset would end the binding (``reset_cron_session``).
        if self.sessions.get_provider(key) is None:
            release_scheduled_run(key)
        raise


def _retained_session_agent_mismatch(
    self: GatewayOrchestrator, job: CronJob, key: str, agent: str | None
) -> str | None:
    """Return the retained agent only on positive mismatch evidence."""
    live_agent = None
    try:
        reader = getattr(self.sessions, "_get_session_agent", None)
        if callable(reader):
            live_agent = reader(key)
    except Exception:
        logger.debug("cron '%s': live session agent unreadable", job.name, exc_info=True)
        live_agent = None
    if isinstance(live_agent, str) and live_agent and live_agent != (agent or ""):
        return live_agent
    return None


async def _cron_key_work_pending(self: GatewayOrchestrator, key: str) -> bool:
    """Whether sub-agent work or an injection still runs on *key*'s session.

    A sub-agent probe that raises counts as pending: a batch is never reset under
    work nobody could rule out.
    """
    if self._cron_injecting.get(key, 0) > 0:
        return True
    if not self.subagent_mgr:
        return False
    try:
        return await _subagent_work_pending(self.subagent_mgr, key)
    except Exception:  # noqa: BLE001 - counted as pending
        logger.debug(
            "cron: sub-agent work on %s unreadable; counted as pending", key, exc_info=True
        )
        return True


async def _cron_batch_kind_defers(
    self: GatewayOrchestrator,
    job: CronJob,
    key: str,
    provider: Any,
    *,
    reprojected: bool,
) -> bool:
    """Defer a scheduled fire that cannot run on the batch a person's turn projected.

    That batch recorded withholding what the fire auto-approves
    (``kas_project_hooks.scheduled_turn_reprojects``), so the fire re-projects it
    first. Before the re-projection, it waits while work is pending on *key*
    (``_cron_key_work_pending``: sub-agent work, an injection, or a probe that
    raised); after it (*reprojected*), it waits when the batch is still
    person-kind, never running on it or dropping the spec's hooks. A manual Run is
    never deferred: its person is there to answer the asks, so with work pending it
    runs as projected, without the kind reset (the caller's ``scheduled=False``).
    """
    from kiro_crew.agent_sdk.kas_project_hooks import scheduled_turn_reprojects

    if not scheduled_turn_reprojects(provider):
        return False
    if self.cron_svc is not None and self.cron_svc.run_trigger(job.id) == "manual":
        return False
    if not reprojected and not await self._cron_key_work_pending(key):
        return False
    logger.warning(
        "Cron '%s' (%s): %s runs a person's batch; deferring this fire", job.name, job.id, key
    )
    _defer_cron_before_dispatch(
        job, "the session runs a batch a person's turn projected and cannot be re-projected yet"
    )
    return True


def _announce_cron_quarantine(self: GatewayOrchestrator) -> None:
    """Tell the dashboard that startup moved an unreadable cron store aside."""
    moved = getattr(self, "_cron_quarantine", None)
    if moved is None or self.dashboard_state is None:
        return
    self.dashboard_state.notify(
        "cron",
        "Scheduled tasks could not be read",
        "The schedule file was not a readable schedule (invalid JSON, or no jobs "
        f"list), so Kiro Crew moved it to {moved} and started with no scheduled "
        "tasks. Nothing was deleted. To restore: fix that copy, stop Kiro Crew, "
        f"move it back to {data_home() / 'cron-store' / 'crons.json'}, and start again. "
        "`kirocrew doctor` shows the same steps.",
        waits_on_person=True,
    )


async def _start_cron_after_memory_ready(self: GatewayOrchestrator) -> None:
    """Arm overdue jobs only after the memory preparation fence completes.

    It waits for no app: a run of an app's job brings its own app up first
    (``boot_start.bring_up_for_job``, set in :func:`_init_cron`).
    """
    if self._no_crons or self.cron_svc is None or not self._cron_reconciled:
        return
    if self._cron_armed:
        return
    startup = getattr(self, "_memory_startup", None)
    if startup is not None and (startup.stopped or not startup.ready):
        raise RuntimeError("Cron scheduler cannot start before memory preparation completes")
    await self.cron_svc.start()
    self._cron_armed = True
    # The stale-wake job exists in every build but LTS, so it is matched once here,
    # off the boot path.
    from kiro_crew.dashboard import stale_wake

    stale_wake.schedule_sync(self.cron_svc)
    # Each Bot page's refresh jobs follow the version in force; matched once here.
    from kiro_crew.dashboard import page_refresh

    page_refresh.schedule_sync_all(self.cron_svc)
    if self.sessions:
        self.cron_svc.start_reaper(self.sessions)
    else:
        logger.warning("Cron reaper not started: sessions not available")
