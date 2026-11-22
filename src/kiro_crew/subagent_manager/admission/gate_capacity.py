"""The spawn gate's capacity half: the memory guard and the atomic claim.

``spawn_impl`` runs every policy refusal (empty task, memory identity, cwd,
governance, the parent spec, agent validation) and the write-before-ack persist,
then hands the start to ``_admit_by_capacity``. A capacity verdict here is a
scheduling fact, never a refusal: a start that does not fit queues, durable or not,
and one that fits takes its row with the one claim write.

A function here whose first parameter is ``self`` is a ``_GateMixin`` method: the class
binds it under the same name in ``admission/gate.py``. It does not end in ``_impl``, so
it runs on this module's own globals and imports every ``kiro_crew.subagent`` name it
uses inside its body, where a patch of that name still reaches it.

The manager fields this module uses. Writes: ``_agents``, ``_claim_prices``,
``_dispatching_ids``, ``_floor_deferred_ids``, ``_floor_waits``, ``_last_spawn_ts``,
``_queue``, ``_running_count``, ``_seen_batches``, ``_shared_claims``,
``_startup_reservations``, ``_tasks``. Reads: ``_admission``, ``_announce_rejection``,
``_ctx_builder``, ``_drain_queue``, ``_emit_queue_depth``, ``_fire_event``,
``_forget_pending_start``, ``_forget_pressure_clock``, ``_is_yolo``,
``_learned_settled_gb``, ``_log_spawned``, ``_memory_pressure_hold``,
``_memory_pressure_holds``, ``_on_done``, ``_on_spawn_approval``,
``_pressure_lane_started``, ``_run``, ``_safe_announce``, ``_sessions``,
``_sharing_plan``, ``_should_stagger_queue``, ``_spawn_stagger_secs``,
``_spawn_with_approval``, ``_startup_cap``, ``_startup_population``,
``arm_report_in_flight``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .types import ClaimPoint, MemoryReadPoint

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from ...execution_context import ExecutionContext
    from ...subagent import SubagentInfo
    from .gate import _GateMixin
    from .types import PreparedSpawn


def _admit_by_capacity(
    self: _GateMixin,
    *,
    task: str,
    parent_session_key: str,
    agent: str,
    max_turns: int,
    model: "str | None",
    reasoning_effort: str,
    allowed_tools: "list[str] | None",
    bare: bool,
    approval_mode: "str | None",
    silent: bool,
    batch_id: str,
    batch_total: int,
    keep: bool,
    conversation_key: str,
    app: str,
    include_memory: bool,
    include_lessons: bool,
    include_project: bool,
    memory_store: str,
    _agent_prevalidated: bool,
    _from_queue: bool,
    _stop_before_claim: bool,
    _claimed: "tuple[int, bool, str] | None",
    _window_hint: "bool | None",
    _child_registration: bool,
    _crew_log_asked: "tuple[str, int, int] | None",
    _memory_mode: str,
    crew: str,
    delegation: "dict[str, str] | None",
    memory_shadow: bool,
    backend: "str | None",
    failover_from: "str | None",
    label: str,
    isolate: str,
    _parent_held_spawn: "tuple[str, ...] | None",
    _parent_live_agent: str,
    _stop_before_memory_read: bool,
    _memory_reading: "tuple[float, str] | None",
    _depth: int,
    _root_session_key: str,
    _defer_or_refuse: "Callable[..., SubagentInfo]",
    _dispatch_now: bool,
    _durable: bool,
    _is_child: bool,
    _persistent_diagnostics: bool,
    _redacted_task: str,
    _task_audit: "dict[str, Any]",
    agent_id: str,
    execution: "ExecutionContext",
    queue_params: "dict[str, Any]",
    resolved_cwd: str,
) -> "SubagentInfo | PreparedSpawn | ClaimPoint | MemoryReadPoint | None":
    """Admit a start past ``spawn_impl``'s policy gates: queue it, or claim its row.

    Every keyword is the ``spawn_impl`` local of the same name at the point the
    policy half ends, so the moved code reads exactly what it read in place. It
    returns what ``spawn_impl`` returns: the claimed or queued ``SubagentInfo``, a
    refused one, a ``MemoryReadPoint`` or ``ClaimPoint`` for an event-loop caller to
    re-enter with, or ``None`` for a legacy in-memory capacity refusal.
    """
    from ...subagent import (
        MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE,
        MEMORY_CAUSE_READ_UNANSWERED,
        MEMORY_PRESSURE_DETAIL,
        MEMORY_PRESSURE_NEVER_STARTED,
        QUEUED_REASON_CONCURRENCY_LIMIT,
        QUEUED_REASON_LOW_MEMORY,
        QUEUED_REASON_MEMORY_PRESSURE,
        QUEUED_WAIT_EXPIRED_TEXT,
        KiroCrewConfig,
        SubagentInfo,
        _cost_bucket,
        _dedicated_start_price_gb,
        _parent_runs_remotely,
        _shared_start_price_gb,
        _spawn_memory_floor_and_cost,
        _startup_memory_reserve_gb,
        asyncio,
        check_memory_available,
        logger,
        platform_compat,
        pop_memory_check_cause,
        sel,
        time,
    )

    # --- Memory guard: a start that does not fit QUEUES, durable or not.
    # A capacity verdict is a scheduling fact, never a refusal: the policy
    # refusals in ``spawn_impl`` (memory identity, cwd, governance, the parent
    # spec) are the only ones. ---
    agents_snapshot = list(self._manager._agents.values())
    loaded_cfg = None
    try:
        loaded_cfg = KiroCrewConfig.load()
    except Exception:
        logger.debug("Subagent spawn: config unreadable; pricing at defaults", exc_info=True)
    # Clamped once here, so every price below is built on the same
    # non-negative cost.
    min_mem, start_cost = _spawn_memory_floor_and_cost(
        loaded_cfg.agent if loaded_cfg is not None else None
    )
    # The floor itself, before the reserve below is added: the off switch the
    # kernel memory-pressure hold shares with it.
    floor_gb = min_mem
    # This start's price: what it is reserved at here, and what the row
    # carries (``_start_price_gb``) so every later admission charges it the
    # same until it settles. A start the run will put on its parent's
    # runtime launches no process; the decision is the run's own
    # (``_sharing_plan``), and only a real True prices it shared -- an
    # unknown answer is the dedicated projection, since it may become one.
    # The probe resolves no AWS profile binding (that reads paths, and this
    # runs on the loop), so a start that may bind another profile than its
    # parent (``aws.project_profiles``) is priced dedicated.
    candidate_price: float | None = None
    priced_shared = False
    # A nested start that will share its parent's runtime: its
    # parent is a live runtime of ours, already paid for and often waiting
    # on exactly this child, so the start is admitted at ~0 against the
    # floor -- it can take the host down to the floor less its shared price
    # -- while its row still carries the shared price, so every later
    # admission charges it until it settles. Without it, a parent waiting on
    # its own child at the floor could only end at the max wait.
    nested_shared = False
    settled = self._manager._learned_settled_gb
    # The fields the sharing decision reads, shared by the prediction's probe
    # and the row registered below so the two cannot describe different runs.
    # ``agent`` is passed apart, as the validation above normalized it.
    run_fields: dict[str, Any] = {
        "id": agent_id,
        "parent_session_key": parent_session_key,
        "model": model or "",
        "reasoning_effort": reasoning_effort or "",
        "backend": backend,
        "failover_from": failover_from,
        "allowed_tools": list(allowed_tools) if allowed_tools else [],
        "bare": bare,
        "keep": keep,
        "execution_context": execution,
        "cwd": resolved_cwd,
        "isolate": isolate,
    }
    # A remote session's child works in that workspace; only its engine runs
    # here, and it is never put on its parent's runtime (``_run_inner``).
    remote_child = _parent_runs_remotely(parent_session_key)
    # Whether this start will put its session on its parent's running runtime,
    # read once for the price below and for the spawn stagger. The stagger
    # spaces process launches, so a start that launches none neither waits on
    # it nor stamps it. Only a real True counts: an unknown answer is a
    # dedicated start.
    starts_shared = False
    if _dispatch_now:
        # A claim re-entry keeps the answer its first half admitted it on, as
        # it keeps that half's price: recomputed here, a claim admitted shared
        # could turn dedicated with the stagger check already behind it.
        starts_shared = agent_id in self._manager._shared_claims
    else:
        try:
            plan = self._manager._sharing_plan(
                SubagentInfo(task="", agent=agent, **run_fields), cfg=loaded_cfg
            )
            starts_shared = plan.shared is True and not remote_child
        except Exception:
            logger.debug("Subagent spawn: sharing prediction failed", exc_info=True)
    if _dispatch_now:
        # The claim re-entry registers at the price its first half CHECKED;
        # recomputing here would store a price no admission ever tested. A
        # re-entry that does not proceed (a retained claim) keeps the entry,
        # so the slot it still holds stays charged at that price.
        claim = self._manager._claim_prices
        candidate_price, priced_shared = (
            claim.pop(agent_id, (None, False))
            if _claimed is not None and _claimed[1]
            else claim.get(agent_id, (None, False))
        )
    elif min_mem > 0:
        # A remote session's child works in that workspace; only its engine runs
        # here. So it is priced from its ``@remote`` bucket and owes the engine
        # reserve, not ``spawn_min_memory_gb``; the 0 off-switch and posture gate
        # still apply, and it is never priced shared (``_run_inner``).
        candidate_price = _dedicated_start_price_gb(
            start_cost, settled, _cost_bucket(agent, execution, remote=remote_child)
        )
        if starts_shared:
            candidate_price = _shared_start_price_gb(candidate_price)
            priced_shared = True
            nested_shared = _is_child
        # RSS grows after a process starts. Reserve the unobserved part so
        # a fast drain cannot repeatedly spend the same free memory before
        # the next controller sample: this start at its own price, and each
        # row still warming at the price it was admitted at. Memory used by
        # work a run launches later is not priced here.
        min_mem = (0.0 if remote_child else min_mem) + _startup_memory_reserve_gb(
            agents_snapshot,
            running_count=self._manager._running_count,
            cost_gb=start_cost,
            next_start_gb=0.0 if nested_shared else candidate_price,
            settled_gb=settled,
            claim_prices=[price for price, _ in self._manager._claim_prices.values()],
        )
    # A disabled floor (``agent.spawn_min_memory_gb`` <= 0) takes no reading
    # at all, so an unanswered read can never hold back a start it does not
    # gate. ``min_mem`` is still the raw floor here: the reserve above is
    # only added to a positive one.
    floor_off = min_mem <= 0
    # The per-lane memory share: while another lane waits for
    # memory below its share, a root start of a lane already at or above its
    # own waits too, whatever the host reads, so the memory goes to the
    # starved lane next. No reading is taken for it. A nested start is never
    # held by it: its parent is a running tree of that lane, which frees its
    # memory only once its children have run.
    lane_held = (
        not _dispatch_now
        and not floor_off
        and not _is_child
        and self._manager._admission.lane_share_holds(parent_session_key, agent_id)
    )
    if lane_held:
        mem_ok, avail_gb, memory_cause = False, -1.0, self.MEMORY_CAUSE_LANE_SHARE
    elif _dispatch_now or floor_off:
        mem_ok, avail_gb, memory_cause = True, -1.0, ""
    elif _memory_reading is not None:
        # The second half of an off-loop read (``MemoryReadPoint``): the
        # reading is the worker's, the fit is decided HERE, on the loop,
        # against the bar recomputed above, so a start admitted while the
        # read ran is charged. -1 is the reader's "unmeasurable": fail open.
        # A worker that never answered read nothing at all: it waits.
        avail_gb, memory_cause = _memory_reading
        mem_ok = memory_cause != MEMORY_CAUSE_READ_UNANSWERED and (
            avail_gb < 0 or avail_gb >= min_mem
        )
    elif _stop_before_memory_read:
        # An event-loop caller: the reader walks cgroup files, so it is taken
        # on a worker and this method re-entered with it. Nothing is reserved
        # yet, so nothing leaks if the caller never comes back.
        return MemoryReadPoint(min_gb=min_mem, params=dict(queue_params))
    else:
        pop_memory_check_cause()  # drop a cause left by any earlier reading
        mem_ok, avail_gb = check_memory_available(min_gb=min_mem)
        memory_cause = pop_memory_check_cause()
    # A non-durable start that does not fit waits in the in-memory window
    # (the capacity queue below), labelled and re-checked like a durable one.
    memory_wait: dict[str, Any] | None = None
    memory_detail = ""
    if not mem_ok:
        # An unreadable cgroup usage file, or an off-loop read that never
        # answered, still defers; only the words change.
        unknown_note = {
            MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE: (
                "memory headroom unknown: a finite cgroup memory limit is set but its "
                "usage is unreadable; restore read access to memory.current / "
                "memory.usage_in_bytes"
            ),
            MEMORY_CAUSE_READ_UNANSWERED: (
                "memory headroom unknown: the host memory reading did not answer in time"
            ),
            self.MEMORY_CAUSE_LANE_SHARE: (
                "waiting for memory: subagents of another chat are waiting for memory "
                "and this chat already runs its share"
            ),
        }.get(memory_cause, "")
        unknown_usage = bool(unknown_note)
        # The record keeps what this start charges, which the event wake's
        # fit pass rebuilds the bar from.
        self._manager._admission.memory_wait_began(
            agent_id,
            parent_session_key=parent_session_key,
            start_gb=0.0 if nested_shared else candidate_price,
            price_gb=candidate_price,
            nested=_is_child,
            durable=_durable,
            remote=remote_child,
        )
        if lane_held:
            # No reading was taken and the bar is not what holds it.
            logger.warning("Subagent spawn deferred: %s (per-lane memory share).", unknown_note)
        else:
            logger.warning(
                "Subagent spawn deferred: %s, need %.2f GB (this start "
                "priced at %.2f GB, plus the starts still warming, with "
                "agent.spawn_min_memory_gb left over).",
                unknown_note if unknown_usage else f"only {avail_gb:.2f} GB available",
                min_mem,
                candidate_price or 0.0,
            )
        sel().log_tool_invocation(
            session_key=parent_session_key or "",
            source="subagent",
            tool_name="spawn_run",
            outcome="deferred_low_memory",
            metadata={
                # No figure when nothing was read: -1 is not an amount.
                **(
                    {}
                    if memory_cause in (MEMORY_CAUSE_READ_UNANSWERED, self.MEMORY_CAUSE_LANE_SHARE)
                    else {"available_gb": avail_gb}
                ),
                "min_gb": min_mem,
                "startup_cost_gb": start_cost,
                "start_price_gb": candidate_price,
                **({"cause": memory_cause} if memory_cause else {}),
                **_task_audit,
            },
        )
        if lane_held:
            memory_detail = unknown_note
        elif unknown_usage:
            memory_detail = f"{unknown_note}; need {min_mem:.1f} GB"
        else:
            memory_detail = (
                f"low memory: {avail_gb:.1f} GB free, needs {min_mem:.1f} GB; "
                "close other apps to free some"
            )
        # A floor wait carries no pressure clock (the hold below is not
        # evaluated for it): one an earlier hold started is dropped, so time
        # spent below the floor never counts toward the hold's bound.
        self._manager._forget_pressure_clock(agent_id)
        headroom_unknown = memory_cause in (
            MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE,
            MEMORY_CAUSE_READ_UNANSWERED,
        )
        memory_wait = {
            "reason": QUEUED_REASON_LOW_MEMORY,
            # No figure when nothing was read: -1 is not an amount. An
            # unreadable cgroup usage file reads as 0, which is not an amount
            # either. Both name their cause, so the chip says free memory is
            # unknown, or that the reading did not answer, instead of naming
            # a shortage nothing measured. A start the lane share holds
            # names no bar either: the bar is not what holds it, so the UI
            # says "waiting for memory" figure-less.
            **(
                {"available_gb": round(float(avail_gb), 2)}
                if avail_gb >= 0 and not headroom_unknown
                else {}
            ),
            **({} if lane_held else {"required_gb": round(float(min_mem), 2)}),
            **({"cause": memory_cause} if headroom_unknown else {}),
        }
        if _durable:
            # Built ahead of the deferral, not after it: a durable defer the
            # store could not write -- no row behind a ``_queue`` entry, or
            # the store unavailable for the write -- answers with this
            # refusal, since no pump could ever pick a wait nothing recorded.
            # It is the STORE's verdict, so it says so and carries the
            # store's retry code; the memory figures ride along as context.
            info = SubagentInfo(
                id=agent_id,
                task=_redacted_task,
                memory_mode=_memory_mode,
                agent=agent,
                parent_session_key=parent_session_key,
                done=True,
                error=(
                    "spawn refused: the task store could not record this start's "
                    f"memory wait ({memory_detail})"
                ),
                error_code=self.TASK_STORE_UNAVAILABLE_CODE,
                batch_id=batch_id,
                batch_total=max(0, int(batch_total)),
            )
            # The row keeps only ``next_run_at``, so the refill that brings it
            # back stamps it as a floor wait from this mark and the pick
            # leaves it to this gate, floor first. A refusal below forgets it.
            self._manager._floor_deferred_ids.add(agent_id)
            return _defer_or_refuse(memory_detail, info, wait=memory_wait)
        # No durable row, so the store sweep cannot bound this wait: the
        # time it has spent PARKED on the floor is kept here (closed parks,
        # each cut at its planned end, so a later wait for a slot is not
        # counted) and checked as it is parked again, under the same live
        # ``agent.subagent_queue_max_wait_secs`` (0 is no bound). Kept in
        # integer nanoseconds: a park adds exactly its planned span, so a
        # bound that is a whole number of admit waits ends the row on the
        # re-park that reaches it. Float seconds would add ``(t + 30) - t``
        # per park, which can fall an ulp short of the bound and keep the
        # row for one more admit wait.
        floor_now = time.monotonic_ns()
        floor_parked, park_from, park_end = self._manager._floor_waits.get(
            agent_id, (0, floor_now, floor_now)
        )
        floor_parked += max(0, min(park_end, floor_now) - park_from)
        bound = self._manager._admission.taskq_memory_wait_bound_secs()
        if bound > 0 and floor_parked >= round(bound * 1e9):
            logger.warning(
                "Subagent %s waited for memory longer than %.0fs; ending it (%s)",
                agent_id,
                bound,
                QUEUED_WAIT_EXPIRED_TEXT,
            )
            self._manager._forget_pending_start(agent_id)
            ended = SubagentInfo(
                id=agent_id,
                task=_redacted_task,
                memory_mode=_memory_mode,
                agent=agent,
                parent_session_key=parent_session_key,
                app=app,
                done=True,
                error=QUEUED_WAIT_EXPIRED_TEXT,
                batch_id=batch_id,
                batch_total=max(0, int(batch_total)),
            )
            self._manager._agents.setdefault(agent_id, ended)
            self._manager._emit_queue_depth(parent_session_key, batch_id)
            return self._manager._announce_rejection(ended)
        self._manager._floor_waits[agent_id] = (
            floor_parked,
            floor_now,
            floor_now + round(self._manager._admission.taskq_admit_wait_secs() * 1e9),
        )
    elif not _dispatch_now:
        # The wait ends here: it fits now. Whatever follows (the cap, the
        # stagger) is not a memory wait.
        waited = self._manager._admission.memory_wait_ended(agent_id)
        if waited is not None:
            logger.info(
                "Subagent %s fits the memory floor after waiting %.0fs for memory",
                agent_id,
                time.monotonic() - waited.since,
            )
    if (
        mem_ok
        and avail_gb < 0
        and (platform_compat.IS_LINUX or platform_compat.IS_MACOS)
        and not _dispatch_now
        and not floor_off
    ):
        # A negative reading means the guard did not run: /proc/meminfo on
        # Linux, or the Mach reclaimable figure on macOS, is unreadable on a
        # platform where it must exist. Proceeding is the stated fail-open
        # contract for an unmeasurable host, but it must be observable
        # rather than indistinguishable from a healthy check. Windows is
        # left quiet: its reader is a best-effort probe whose failure would
        # fire on every spawn and drown the signal.
        logger.warning(
            "Subagent memory guard could not run (min %.1f GB); proceeding unchecked",
            min_mem,
        )
        # Context-aware pass so a host with a companion loaded is not
        # audited with the weaker OSS baseline (the census gate in
        # test_security_posture.py pins the baseline site count). Imported
        # here because this function runs rebound on the subagent module's
        # namespace, where a module-level import in this file is inert
        # (see _component.bind_component_globals). The slice comes AFTER
        # redaction: slicing first could split a companion-only credential
        # at the boundary and persist an unmatched fragment.
        from kiro_crew.platform.context import redact_log_via_context

        task_note = redact_log_via_context(_redacted_task)[:120] if _persistent_diagnostics else ""
        sel().log_tool_invocation(
            session_key=parent_session_key or "",
            source="subagent",
            tool_name="spawn_run",
            outcome="memory_check_unavailable",
            metadata={
                "min_gb": min_mem,
                **({"task": task_note} if _persistent_diagnostics else _task_audit),
            },
        )

    now = time.monotonic()
    should_queue, slot_free = self._manager._should_stagger_queue(now, shared=starts_shared)
    if _dispatch_now:
        should_queue = False
    if memory_wait is not None:
        should_queue = True
    # Child reserve (RFC §6, Q3): a depth-0 start may not take the last
    # reserved slot(s) while nested work is pending or a parent waits on
    # its children; only children and resuming parents may. The gate
    # above answered for the whole cap, so narrow it here for roots.
    if (
        not should_queue
        and not _dispatch_now
        and not _is_child
        and not self._manager._admission.root_may_start()
    ):
        should_queue, slot_free = True, False
    # The macOS kernel memory-pressure hold, the floor's second input: a root
    # start waits in the window below like a capacity wait, re-checked on
    # every slot release and pump pass. Every rule of it is stated once, in
    # subagent.md (*macOS: the kernel memory-pressure hold*). A start that
    # did not fit the floor already waits as ``low_memory``: the floor's
    # own verdict outranks the kernel's, and that wait carries no pressure
    # clock, so it can never be ended as "never started".
    pressure_level = (
        None
        if _dispatch_now or _is_child or memory_wait is not None
        else self._manager._memory_pressure_hold(floor_gb=floor_gb)
    )
    verdict = (
        self._manager._memory_pressure_holds(
            agent_id,
            pressure_level,
            parent_session_key=parent_session_key,
            available_gb=avail_gb,
        )
        if pressure_level is not None
        else "release"
    )
    if verdict == "expired":
        # Never proceeds into the pressure it waited on: ended, never
        # started, its row failed so the depth stops counting it, and
        # registered as a terminal record -- once that failure has landed
        # -- so a caller that was told it was queued reads this outcome by
        # id rather than a 404.
        ended = SubagentInfo(
            id=agent_id,
            task=_redacted_task,
            memory_mode=_memory_mode,
            agent=agent,
            parent_session_key=parent_session_key,
            app=app,
            done=True,
            error=MEMORY_PRESSURE_NEVER_STARTED,
            batch_id=batch_id,
            batch_total=max(0, int(batch_total)),
        )
        self._manager._admission.taskq_fail(
            agent_id, MEMORY_PRESSURE_NEVER_STARTED, memory_mode=_memory_mode
        )
        self._manager._admission.register_refused(ended)
        self._manager._emit_queue_depth(parent_session_key, batch_id)
        return self._manager._announce_rejection(ended)
    if verdict == "held":
        should_queue, slot_free = True, False
    else:
        pressure_level = None
    if should_queue:
        # A prevalidated app spawn does not carry its prevalidation INTO the
        # queue. `_agent_prevalidated` skips the agent-directory ownership
        # scan (it was validated off the loop at request time); while the
        # spawn waits, the app could be disabled and its agent file removed,
        # and the drain would then run a same-named FOREIGN agent under the
        # app's auto-approval. Capacity is a scheduling fact, not a verdict:
        # the row was accepted (write-before-ack), so it QUEUES like any
        # other spawn -- with the flag cleared, so the drain re-validates
        # the agent AND, for an app spawn, re-proves app ownership
        # (`_validate_app_agent_ownership`) before it starts.
        if _agent_prevalidated:
            queue_params["_agent_prevalidated"] = False
        # Carry this spawn's id (assigned at the top) in the queue entry so
        # the drained spawn runs under it. The identity must survive the
        # round-trip because it is the only handle the caller gets: spawn_run
        # prints the id this call returns, and the inline SubagentRunCard
        # resolves a wave by matching those printed ids against live
        # per-agent events. Returning a throwaway sentinel (the old
        # ``q<n>``) and minting a fresh uuid on drain meant every wave member
        # after the first was announced under an id no agent ever had — with
        # the default 0.25s stagger that is EVERY member after the first, so a
        # 2-agent wave permanently rendered "1 agent running" while the
        # sidebar and Subagents panel correctly showed 2.
        # The in-memory queue is a bounded WINDOW over the store's queued
        # rows: a new row joins it only when there is room and no older
        # row is waiting outside it (FIFO across the boundary); otherwise
        # it waits on disk and the drain's refill brings it in. A drained
        # spawn that hit the stagger gate re-joins the window directly --
        # it is already the oldest eligible row.
        # Restricted work has no stored row to refill; retain its only copy.
        # One that did not fit the memory floor is not eligible again until
        # the admit wait passes, as a durable row's ``next_run_at`` is not.
        admit_wait = self._manager._admission.taskq_admit_wait_secs()
        if memory_wait is not None:
            queue_params[self.MEMORY_WAIT_UNTIL_KEY] = now + admit_wait
        if (
            not _durable
            or _from_queue
            or (
                _window_hint
                if _window_hint is not None
                else self._manager._admission.taskq_should_window(agent_id)
            )
        ):
            self._manager._queue.append(queue_params)
        logger.info(
            "Subagent queued (%d running, %d queued, slot_free=%s, in_startup=%d/%d)",
            self._manager._running_count,
            len(self._manager._queue),
            slot_free,
            self._manager._startup_population(),
            self._manager._startup_cap(),
        )
        # Which wait this is. A memory wait keeps its own label and sentence,
        # the same ones a durable deferral carries; otherwise the stagger
        # tick or a full cap, which both clear on their own and are never
        # surfaced as prose. The execution cap is never paused (the adaptive
        # controller does not read memory or loop lag), so a capacity wait
        # is always this ordinary kind.
        capacity_wait: dict[str, Any] = memory_wait or {"reason": QUEUED_REASON_CONCURRENCY_LIMIT}
        capacity_detail = memory_detail or ""
        if pressure_level is not None:
            # No GB figures: the figure cleared the floor, so any "N GB free,
            # needs M GB" pair would contradict the verdict.
            capacity_wait = {"reason": QUEUED_REASON_MEMORY_PRESSURE}
            capacity_detail = MEMORY_PRESSURE_DETAIL
        # Advisory UI signal: tell the chip how many agents are now waiting
        # to start for this parent so it can appear immediately and show a
        # "waiting" count instead of only running/completed ones.
        self._manager._emit_queue_depth(parent_session_key, batch_id, wait=capacity_wait)
        # If a slot is free, no running agent will trigger the drain on
        # completion — schedule the staggered pump at the interval boundary
        # so the queued spawn still launches. A memory wait is re-checked
        # when its admit wait passes instead.
        if memory_wait is not None:
            self._manager._admission.arm_memory_wait(queue_params[self.MEMORY_WAIT_UNTIL_KEY])
        elif slot_free:
            delay = max(
                0.0, self._manager._spawn_stagger_secs - (now - self._manager._last_spawn_ts)
            )
            try:
                asyncio.get_event_loop().call_later(delay, self._manager._drain_queue)
            except RuntimeError:
                pass  # no running loop (sync/test context)
        info = SubagentInfo(
            id=agent_id,
            task=_redacted_task,
            agent=agent,
            label=label,
            app=app,
            parent_session_key=parent_session_key,
            queued=True,
            queued_reason=str(capacity_wait["reason"]),
            queued_reason_detail=capacity_detail,
            memory_mode=_memory_mode,
            execution_context=execution,
            batch_id=batch_id,
            batch_total=max(0, int(batch_total)),
            delegation=dict(delegation or {}),
            memory_shadow=memory_shadow,
            include_memory=include_memory,
            include_lessons=include_lessons,
            include_project=include_project,
        )
        self._record_crew_log_dispatch(info, from_queue=_from_queue, asked=_crew_log_asked)
        # A queued child still blocks a parent waiting in spawn_sub_agents:
        # the parent yields its slot now, which is what lets the queue it
        # is waiting on actually drain (taskq.waits, W3). An event-loop
        # caller (``_child_registration=False``) runs that branch itself,
        # awaited, with its store reads and writes on the writer thread.
        if _child_registration:
            self._manager._admission.taskq_child_registered(info)
        return info

    # --- Atomic claim: the ONE write that takes the row for dispatch. It
    # bumps the generation every later write is fenced with, and it fails
    # for a row cancelled while it waited (the store is re-read here, after
    # the wait, which is what makes cancel-vs-drain safe). ---
    if _claimed is not None:
        taskq_generation, proceed, claim_reason = _claimed
    elif _memory_mode != "persistent":
        taskq_generation, proceed, claim_reason = 0, True, ""
    else:
        if _stop_before_claim and self._manager._admission.taskq_store() is not None:
            # Reserve-then-commit: take the slot NOW, before the caller
            # awaits the claim, so nothing admitted during that await can
            # overshoot the cap or skip the stagger.
            self._manager._running_count += 1
            # The reservation is also an admitted-but-unstarted agent
            # for the in-startup bound (``_startup_population``): the
            # re-entry skips the admission gate, so it must have been
            # counted by every admission decided in between.
            self._manager._startup_reservations += 1
            if starts_shared:
                # Holds its place on the parent's runtime until it registers.
                self._manager._shared_claims[agent_id] = parent_session_key or ""
            else:
                self._manager._last_spawn_ts = time.monotonic()
            if candidate_price is not None:
                # Charged at its checked price while the claim is pending,
                # and carried to the re-entry that registers it.
                self._manager._claim_prices[agent_id] = (candidate_price, priced_shared)
            return ClaimPoint(agent_id, parent_session_key)
        taskq_generation, proceed, claim_reason = self._manager._admission.taskq_claim(agent_id)
    if not proceed and claim_reason in (self.CLAIM_UNAVAILABLE, self.CLAIM_RETAINED):
        # A pre-claim outage leaves the row QUEUED and needs an ordinary
        # refill. A post-claim outage leaves it ADMITTED under this process;
        # claim_and_start retains its generation and reservation, and its
        # dedicated retry pass owns the wake.
        retained = claim_reason == self.CLAIM_RETAINED
        logger.warning(
            "taskq: %s of %s unavailable; %s",
            "post-claim settlement" if retained else "claim",
            agent_id,
            "retained admitted generation" if retained else "left queued for the pump",
        )
        # The row is still QUEUED (or ADMITTED and retained), and the depth
        # published here counts both: ``taskq_overflow`` includes admitted
        # rows no run is registered for. A pump that popped it marked it
        # dispatching; that mark describes an attempt that just ended.
        self._manager._dispatching_ids.discard(agent_id)
        self._manager._emit_queue_depth(parent_session_key, batch_id)
        if not retained:
            try:
                asyncio.get_event_loop().call_later(
                    self._manager._admission.taskq_admit_wait_secs(),
                    self._manager._drain_queue,
                )
            except RuntimeError:
                pass
        info = SubagentInfo(
            id=agent_id,
            task=_redacted_task,
            memory_mode=_memory_mode,
            agent=agent,
            label=label,
            app=app,
            parent_session_key=parent_session_key,
            queued=True,
            batch_id=batch_id,
            batch_total=max(0, int(batch_total)),
            delegation=dict(delegation or {}),
            memory_shadow=memory_shadow,
            include_memory=include_memory,
            include_lessons=include_lessons,
            include_project=include_project,
        )
        # Pinned HERE, on the pass that still knows which turn asked. The
        # pump re-enters this method after the store answers, where that
        # turn cannot be read; the pin this leaves is what that pass carries
        # forward, and ``remember_child_origin`` refuses to move it.
        self._record_crew_log_dispatch(info, from_queue=_from_queue, asked=_crew_log_asked)
        return info
    if not proceed:
        # Cancelled while it waited: it will never start.
        self._manager._forget_pending_start(agent_id)
        self._manager._emit_queue_depth(parent_session_key, batch_id)
        return SubagentInfo(
            id=agent_id,
            task=_redacted_task,
            memory_mode=_memory_mode,
            agent=agent,
            parent_session_key=parent_session_key,
            queued=True,
            done=True,
            user_stopped=True,
            batch_id=batch_id,
            batch_total=max(0, int(batch_total)),
        )

    info = SubagentInfo(
        task=_redacted_task,
        agent=agent,
        label=label,
        app=app,
        approval_mode=approval_mode or "",
        silent=silent,
        max_turns=max_turns,
        batch_id=batch_id,
        batch_total=max(0, int(batch_total)),
        conversation_key=conversation_key,
        delegation=dict(delegation or {}),
        memory_shadow=memory_shadow,
        include_memory=include_memory,
        include_lessons=include_lessons,
        include_project=include_project,
        memory_store=memory_store or "",
        crew=crew,
        memory_mode=_memory_mode,
        depth=_depth,
        root_session_key=_root_session_key,
        **run_fields,
    )
    info._start_price_gb = candidate_price
    info._start_priced_shared = priced_shared
    info._admitted_shared = starts_shared
    # Registered: the row's own flag now holds the place a pending claim held.
    self._manager._shared_claims.pop(agent_id, None)
    info._raw_task = task  # unredacted prompt for kiro-cli execution
    info._memory_mode_ready = not bool(conversation_key)
    info._taskq_generation = taskq_generation
    info._taskq_attempt = taskq_generation
    self._manager._agents[agent_id] = info
    # A member that waited in the queue gets the parent turn attempt its
    # ``POST /api/spawn`` named (``carry_spawn_attempt``), before the pending
    # start is forgotten with it.
    take_attempt = getattr(self._manager, "_take_spawn_attempt", None)
    carried = take_attempt(agent_id) if callable(take_attempt) else None
    if carried is not None:
        info._spawned_under = carried
    self._manager._forget_pending_start(agent_id)
    self._record_crew_log_dispatch(info, from_queue=_from_queue, asked=_crew_log_asked)
    if not _dispatch_now:  # a ClaimPoint re-entry already holds its reservation
        self._manager._running_count += 1
    else:
        # Registered: the info now counts in ``_startup_population``
        # itself, so the reservation stands down.
        self._manager._startup_reservations = max(0, int(self._manager._startup_reservations) - 1)
    started_at = time.monotonic()
    if not starts_shared:
        # Stagger gate: one process launch per interval. A shared start
        # launches none, so a burst of them leaves the clock where the last
        # dedicated start put it.
        self._manager._last_spawn_ts = started_at
    if not _is_child:
        # Progress of the lane the pressure hold may keep rows waiting in.
        self._manager._pressure_lane_started(parent_session_key, started_at)
    # Batch lifecycle: announce the wave ONCE, on its first member to
    # actually start (queued members haven't started yet — the event marks
    # execution begin, and the UI uses it to key batch progress).
    if batch_id and batch_id not in self._manager._seen_batches:
        self._manager._seen_batches.add(batch_id)
        try:
            loop = asyncio.get_event_loop()
            self.track_store_task(
                loop.create_task(
                    self._manager._fire_event(
                        "spawn_batch_started",
                        info,
                        {"batch_id": batch_id, "count": info.batch_total},
                    )
                )
            )
        except RuntimeError:
            pass  # no running loop (sync/test context)

    # A spawn's own ``approval_mode="auto"`` is a session Trust: a ``permission_mode``
    # deny of ``trust`` refuses it, and the spawn takes the approval path below.
    from kiro_crew.approval_mode_policy import session_mode_permitted

    spawn_auto = approval_mode == "auto" and session_mode_permitted("trust")
    # Check parent session trust (approval_policy="auto") set by dashboard trust toggle.
    from kiro_crew.subagent_manager.turn_session import approval_policy_of

    parent_trusted = (
        parent_session_key and approval_policy_of(self._manager, parent_session_key) == "auto"
    )

    # Shared Crew: each run's runtime starts in its initiator's containment slice.
    from kiro_crew.shared_crew.containment import start_run_task as _start_run_task

    _yolo = bool(self._manager._is_yolo and self._manager._is_yolo())
    _hooks = self._manager._ctx_builder.hooks if self._manager._ctx_builder else None
    # A moved Bot's held ``subagent`` limit: no rung below starts the sub-agent
    # on its own, and rung 5's approver is told the spawn is held, so only a
    # person answers it (rung 6 still rejects). The event-loop entry points
    # hand in their off-loop read; the synchronous callers read it here.
    if _parent_held_spawn is None and parent_session_key:
        from kiro_crew.mate_held_rules import held_spawn_limits

        _parent_held_spawn = tuple(
            held_spawn_limits(
                parent_session_key,
                self._manager._sessions.get_agent(parent_session_key) or _parent_live_agent,
            )
        )
    held_spawn = bool(_parent_held_spawn)
    # Counted in startup from here when the run starts now; a start sent to
    # the approval prompt below is counted only once the pump releases it.
    info._startup_before_exec = starts_shared
    if held_spawn:
        logger.info("Subagent %s asks a person: its Bot holds a sub-agent limit", agent_id)

    if _yolo and not held_spawn:
        self._manager._tasks[agent_id] = _start_run_task(self._manager._run(info), info)
        self._manager._log_spawned(info)
    elif spawn_auto and not held_spawn:
        self._manager._tasks[agent_id] = _start_run_task(self._manager._run(info), info)
        self._manager._log_spawned(info)
        sel().log_tool_invocation(
            session_key=info.parent_session_key,
            source="subagent",
            tool_name="spawn_run",
            outcome="auto_approved_spawn",
            metadata={"subagent_id": agent_id, "reason": "approval_mode_auto"},
        )
    elif parent_trusted and not held_spawn:
        self._manager._tasks[agent_id] = _start_run_task(self._manager._run(info), info)
        self._manager._log_spawned(info)
        sel().log_tool_invocation(
            session_key=info.parent_session_key,
            source="subagent",
            tool_name="spawn_run",
            outcome="auto_approved_spawn",
            metadata={"subagent_id": agent_id, "reason": "parent_trusted"},
        )
    elif _hooks:
        if _hooks.auto_approve_subagent_spawn is True and not held_spawn:
            self._manager._tasks[agent_id] = _start_run_task(self._manager._run(info), info)
            self._manager._log_spawned(info)
            sel().log_tool_invocation(
                session_key=info.parent_session_key,
                source="subagent",
                tool_name="spawn_run",
                outcome="auto_approved_spawn",
                metadata={"subagent_id": agent_id, "reason": "tool_calls_gated"},
            )
        elif self._manager._on_spawn_approval:
            info._startup_before_exec = False
            self._manager._tasks[agent_id] = asyncio.create_task(
                self._manager._spawn_with_approval(info, _parent_held_spawn or ())
            )
        else:
            info.done = True
            info.error = "spawn rejected: no approval mechanism configured"
            # Registered terminal flip whose announce task arms a loop
            # cycle later -- arm with the flip.
            self._manager.arm_report_in_flight(info)
            self._manager._running_count -= 1
            self._manager._drain_queue()
            sel().log_tool_invocation(
                session_key=info.parent_session_key,
                source="subagent",
                tool_name="spawn_run",
                outcome="rejected_spawn",
                metadata={"subagent_id": agent_id, "reason": "no_approval_mechanism"},
            )
            # Batch members must still reach the gateway's completion
            # consumer: this is a REGISTERED rejection
            # (done=True in _agents), so batch_members_pending() already
            # counts it as complete — without an announce, a wave whose
            # final member lands here closes with no event and every held
            # sibling digest strands forever.
            self._manager._admission.taskq_settle(info)
            return self._manager._announce_rejection(info)
    elif self._manager._on_spawn_approval:
        info._startup_before_exec = False
        self._manager._tasks[agent_id] = asyncio.create_task(
            self._manager._spawn_with_approval(info, _parent_held_spawn or ())
        )
    else:
        info.done = True
        info.error = "spawn rejected: no approval mechanism configured"
        # Registered terminal flip whose announce task arms a loop cycle
        # later -- arm with the flip.
        self._manager.arm_report_in_flight(info)
        self._manager._running_count -= 1
        self._manager._drain_queue()
        sel().log_tool_invocation(
            session_key=info.parent_session_key,
            source="subagent",
            tool_name="spawn_run",
            outcome="rejected",
            metadata={"subagent_id": agent_id, "reason": "no approval mechanism"},
        )
        logger.warning("Subagent %s rejected: no approval callback", agent_id)
        if self._manager._on_done:
            self._manager._tasks[agent_id] = asyncio.ensure_future(
                self._manager._safe_announce(info)
            )

    if info.done:
        # Rejected after the claim (no approval mechanism): terminal in the
        # store too, under the generation the claim minted.
        self._manager._admission.taskq_settle(info)
    else:
        # Registered and handed to a run (or to the approval prompt, which
        # is part of starting): admitted -> starting. A row the off-loop
        # pump claimed is ``starting`` already (``claim_and_start`` took
        # that write as its compare-and-set), and ``advance`` writes
        # nothing for it; an inline claim writes it here. ``running`` is
        # written by the run itself at its first stream event addressed to
        # its session.
        self._manager._admission.taskq_mark(info, "starting")
        # Nested: a parent blocked in spawn_sub_agents yields its lane slot
        # for this child (taskq.waits, W3); an event-loop caller awaits the
        # off-loop variant instead.
        if _child_registration:
            self._manager._admission.taskq_child_registered(info)
    return info
