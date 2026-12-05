"""The spawn gate: every policy and capacity check between a request and its row (``spawn_impl``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .._component import ManagerComponent
from . import gate_capacity as _gate_capacity
from . import gate_execution as _gate_execution
from . import gate_pressure as _gate_pressure
from . import gate_reporting as _gate_reporting
from .types import ClaimPoint, MemoryReadPoint, PreparedSpawn

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from ...subagent import (
        _MAX_SPAWN_DEPTH,
        AGENT_NOT_AVAILABLE_CODE,
        AgentCheck,
        ParentSpawnPolicy,
        SubagentInfo,
        _inherited_member_agent,
        _spawning_agents,
        _validate_agent,
        _validate_app_agent_ownership,
        _vet_parent_available_agents,
        _vet_spawn_governance,
        asyncio,
        logger,
        on_event_loop,
        parent_project_dirs,
        parent_spawn_policy,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
        spawn_cwd_roots,
        time,
        validate_cwd,
    )


class _GateMixin(ManagerComponent):
    __slots__ = ()

    if TYPE_CHECKING:
        # Sibling-mixin methods this module reaches through ``self``; typing only.
        CLAIM_UNAVAILABLE: str
        CLAIM_RETAINED: str

        TASK_STORE_UNAVAILABLE_CODE: str
        WINDOW_ENTRY_RECOVERING: str
        MEMORY_WAIT_UNTIL_KEY: str
        MEMORY_CAUSE_LANE_SHARE: str

        def track_store_task(self, task: "asyncio.Task[Any]") -> "asyncio.Task[Any]": ...

    # Each name below IS its owner module's function, whose first parameter is ``self``:
    # ``_hoist_impls`` and ``bind_component_globals`` see a bound ``*_impl`` exactly as
    # one defined in this class body, and a member without the suffix runs on its
    # owner's globals.
    #
    # The execution a spawn runs under (store, identity, template, app):
    # ``gate_execution``.
    resolve_spawn_execution = _gate_execution.resolve_spawn_execution

    def spawn_impl(
        self,
        task: str,
        parent_session_key: str = "",
        agent: str = "",
        max_turns: int = 0,
        model: str | None = None,
        reasoning_effort: str = "",
        allowed_tools: list[str] | None = None,
        bare: bool = False,
        cwd: str = "",
        approval_mode: str | None = None,
        silent: bool = False,
        batch_id: str = "",
        batch_total: int = 0,
        keep: bool = False,
        conversation_key: str = "",
        app: str = "",
        include_memory: bool = True,
        include_lessons: bool = True,
        include_project: bool = True,
        memory_store: str = "",
        _agent_prevalidated: bool = False,
        _from_queue: bool = False,
        _preassigned_id: str = "",
        _store_accepted: bool = False,
        _prepare_only: bool = False,
        _stop_before_claim: bool = False,
        _claimed: "tuple[int, bool, str] | None" = None,
        _window_hint: "bool | None" = None,
        _child_registration: bool = True,
        _crew_log_asked: "tuple[str, int, int] | None" = None,
        _memory_mode: str | None = None,
        *,
        crew: str = "",
        target_member: str | None = None,
        delegation: dict[str, str] | None = None,
        memory_shadow: bool = False,
        backend: str | None = None,
        failover_from: str | None = None,
        label: str = "",
        isolate: str = "",
        _execution_context: dict | None = None,
        _parent_spawn_policy: "ParentSpawnPolicy | None" = None,
        _parent_project_dirs: "list[str] | None" = None,
        _parent_held_spawn: "tuple[str, ...] | None" = None,
        _parent_live_agent: str = "",
        _agent_check: "AgentCheck | None" = None,
        _recovering_row: bool = False,
        _stop_before_memory_read: bool = False,
        _memory_reading: "tuple[float, str] | None" = None,
        _depth: int | None = None,
        _root_session_key: str | None = None,
        _card_turn: bool = False,
    ) -> "SubagentInfo | PreparedSpawn | ClaimPoint | MemoryReadPoint | None":
        """Spawn a subagent for *task*.

        Approval priority (first match wins):

        1. YOLO mode → immediate execution
        2. ``approval_mode="auto"`` from caller → immediate execution
        3. parent session trust (``approval_policy == "auto"``, the dashboard
           Trust toggle) → auto-approved execution
        4. ``auto_approve_subagent_spawn`` config → auto-approved execution
        5. ``on_spawn_approval`` callback → interactive approval, unless the
           callback reports it has no surface to raise the prompt on, in which
           case the spawn is refused immediately (see
           ``_spawn_with_approval_impl``)
        6. Otherwise → rejected

        Under a moved Bot's held ``subagent`` limit (``mate_held_rules``) the
        parent's spawn skips rungs 1-4: it asks on rung 5 or is rejected on 6.

        When ``approval_mode="auto"`` is set, it has two effects:
        - Skips the spawn approval gate (this method)
        - Sets the subagent's session-level tool approval policy to
          "auto" in ``_run_inner()``, meaning all tool calls within
          the subagent are auto-approved for its entire lifetime.

        This dual behavior is intentional for headless callers (e.g.
        Mochi bg agent) that have no UI to respond to approval prompts.
        The parameter is only accepted via the internal ``POST /api/spawn``
        endpoint (requires X-Internal-Secret), not from LLM tool calls.

        Args:
            task (str): The prompt/task description for the subagent.
            parent_session_key (str): Session key of the caller.
            agent (str): Agent name override (default: "kirocrew").
            model (str): Model override for CC provider (ignored for ACP).
            reasoning_effort (str): Per-call reasoning-effort override; wins
                over the ``role_efforts['subagent']`` pin. ``""`` defers to it.
            allowed_tools (list): Tool allowlist for CC provider (ignored for ACP).
            bare (bool): Launch CC in bare mode (ignored for ACP).
            cwd (str): Optional absolute path where the subagent subprocess
                launches instead of the default ``subagent_<id>`` sandbox.
                Validated against ``AgentConfig.subagent_cwd_allowed_roots``;
                rejected spawns return a done ``SubagentInfo`` with ``error``
                set. Enables cwd-relative resource globs (``AGENTS.md``,
                ``.kiro/steering``, ``CLAUDE.md``) to resolve correctly.
            isolate (str): ``"worktree"`` gives the run a git worktree of the
                repository *cwd* is in, made at run start; needs a *cwd*.
                Any other non-empty value is refused here, without git.
            approval_mode (str | None): "auto" to skip spawn gate and
                set session-level auto-approve.  Only honored from
                authenticated internal callers (X-Internal-Secret).
            silent (bool): Suppress completion notifications.

        Returns:
            SubagentInfo | None: Agent metadata, or None if at capacity.
        """
        # Identity is assigned ONCE, here, and used by every exit path — the
        # queued return, each rejection, and the started record. That is what
        # makes the id the caller is handed the id it will actually see again:
        # ``spawn_run`` prints this id into its wave roster, and the dashboard
        # resolves a wave by matching those printed ids against live per-agent
        # events. A drained spawn passes the id it was queued under back in via
        # ``_preassigned_id``, so a member that waits behind the stagger /
        # concurrency gate keeps its identity across the round-trip instead of
        # being announced under one id and starting under another.
        agent_id: str = _preassigned_id or self._manager._mint_agent_id()
        # A Dashboard card's turn starts no sub-agent. Its words are a page's, and a child
        # would take the approval path of its own (the gateway's sub-agent approver reads
        # the parent thread's trust), a queued start could read a later turn's policy, and
        # its completion would run as a new turn nobody marked as a card's. Refusing here
        # closes all three, and the refusal costs the card reply one delegation.
        #
        # Decided BEFORE the batch accounting, and answered as a NON-batch rejection (no
        # ``batch_id``): a batch member's rejection is announced to the gateway, whose wave
        # digest starts a turn on the parent that nobody marked as a card's. The caller
        # still gets the error synchronously in the returned info, one per task.
        #
        # Only on the FIRST entry: a row a typed turn queued earlier and the pump drains
        # later (``_from_queue``), or one ``spawn_async`` already accepted, was admitted
        # before the card turn and is not failed by it.
        from kiro_crew.dashboard import card_send

        if (
            parent_session_key
            and not _from_queue
            and _claimed is None
            and not _store_accepted
            and _memory_reading is None
            # ``_card_turn``: the caller saw a card turn when its request arrived
            # (card_send.card_turn_seen), so a Stop during the handler's awaits does
            # not let the request through unmarked.
            and (_card_turn or card_send.card_turn_running(parent_session_key))
        ):
            try:
                sel().log_tool_invocation(
                    session_key=parent_session_key,
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="rejected_card_origin_turn",
                    metadata={"agent": agent},
                )
            except Exception:
                logger.debug("SEL audit failed for card-turn spawn rejection", exc_info=True)
            return self._manager._announce_rejection(
                SubagentInfo(
                    id=agent_id,
                    task=redact_credentials(redact_exfiltration_urls(task or "")[0])[0],
                    agent=agent,
                    parent_session_key=parent_session_key,
                    done=True,
                    error="spawn refused: a turn started by a Dashboard card cannot start a sub-agent",
                )
            )

        # Submission accounting: count this member as
        # submitted BEFORE any rejection or queue/registration branching. A
        # member refused below (empty task, low memory, bad cwd, governance)
        # never registers and never completes — if it weren't counted here,
        # batch_members_pending() would see submitted < expected FOREVER and
        # the wave digest would never fire, permanently stranding every
        # sibling's held result. Counted exactly ONCE, on the FIRST entry: a
        # queued member re-enters via _drain_queue and an accepted
        # ``spawn_async`` member re-enters with ``_store_accepted`` -- neither
        # is a new submission. The prepare pass IS the first entry, so a
        # member ``prepare_spawn`` refuses is counted like any other refusal,
        # which is what makes ``/api/spawn``'s ``counted: true`` true. The
        # second half of a memory read (``_memory_reading``) is a re-entry too.
        _memory_reentry = _memory_reading is not None
        if batch_id and not _from_queue and not _store_accepted and not _memory_reentry:
            _owner = (app, parent_session_key)
            _recorded_owner = self._manager._batch_owner.get(batch_id, _owner)
            # Check and claim without yielding: the route's early check can
            # precede another caller's first submission. Owner-only waves may
            # still span parents; an app's wave never crosses this boundary.
            if _recorded_owner != _owner and (
                app or (_recorded_owner is not None and _recorded_owner[0])
            ):
                try:
                    sel().log_tool_invocation(
                        session_key=parent_session_key,
                        source="subagent",
                        tool_name="spawn_run",
                        outcome="rejected_batch_owner",
                        metadata={"agent": agent},
                    )
                except Exception:
                    logger.debug("SEL audit failed for batch-owner rejection", exc_info=True)
                # Not this wave's member: no count, expected-total change or
                # completion announcement into the existing wave's parent.
                return self._manager._announce_rejection(
                    SubagentInfo(
                        id=agent_id,
                        task=redact_credentials(redact_exfiltration_urls(task or "")[0])[0],
                        agent=agent,
                        parent_session_key=parent_session_key,
                        done=True,
                        error="spawn refused: batch belongs to another app or session",
                    )
                )
            _bs = self._manager._batch_submitted.setdefault(batch_id, [0, max(0, int(batch_total))])
            _bs[0] += 1
            self._manager._batch_progress_ts[batch_id] = time.monotonic()
            if self._manager._batch_owner.setdefault(batch_id, _owner) != _owner:
                self._manager._batch_owner[batch_id] = None
        # --- Task guard: refuse empty/whitespace-only tasks (defense in depth).
        # The HTTP handler (api_spawn) and MCP tool schemas validate too, but
        # direct Python callers reach this choke point unvalidated. An empty
        # task produces a useless subagent and a blank Activity card. Must run
        # BEFORE the redaction below, which would raise on a None task. ---
        if not task or not task.strip():
            logger.warning("Subagent spawn refused: empty task (parent=%s)", parent_session_key)
            # Audit is best-effort: the rejection must be returned even if
            # SEL is unavailable (a graceful refusal must not become an
            # unhandled exception in api_spawn / MCP tool callers).
            try:
                sel().log_tool_invocation(
                    session_key=parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="rejected_empty_task",
                    metadata={"agent": agent},
                )
            except Exception:
                logger.debug("SEL audit failed for empty-task rejection", exc_info=True)
            return self._manager._announce_rejection(
                SubagentInfo(
                    id=agent_id,
                    task="",
                    agent=agent,
                    parent_session_key=parent_session_key,
                    done=True,
                    error="spawn refused: task must be a non-empty string",
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
            )

        # --- Redact task once for all SubagentInfo storage (raw task kept for kiro-cli prompt) ---
        _redacted_task = redact_credentials(redact_exfiltration_urls(task)[0])[0]
        delegation = {
            key: redact_credentials(redact_exfiltration_urls(value)[0])[0]
            for key, value in (delegation or {}).items()
        }

        # Synchronous and yield-free with registration below: a spawn is either
        # visible to the updater's busy count before the pause, or rejected after
        # SessionManager closes admission. MagicMock-based embedders only block
        # when they expose the literal boolean True.
        if getattr(self._manager._sessions, "admission_closed", False) is True:
            closed = SubagentInfo(
                id=agent_id,
                task=_redacted_task,
                agent=agent,
                parent_session_key=parent_session_key,
                done=True,
                error="spawn refused: gateway admission is closed",
                batch_id=batch_id,
                batch_total=max(0, int(batch_total)),
            )
            if _store_accepted and _claimed is None:
                # ``spawn_async`` committed this row before its awaits (the
                # accept write, the window decision, the memory read), and
                # admission closed during one of them. The caller is told it
                # was refused, so the store is told the same: a row left
                # queued would run once admission reopens.
                self._manager._admission.taskq_fail(
                    agent_id, closed.error, memory_mode=_memory_mode or ""
                )
            return self._manager._announce_rejection(closed)

        def _refuse_row(info: SubagentInfo) -> SubagentInfo:
            """A policy refusal of a spawn whose row ALREADY exists marks that
            row failed in the same step, so the refusal the caller sees is
            also the store's verdict and the pump can never dispatch work that
            was refused. Two entries carry such a row: a drained row the pump
            re-checks (``_from_queue``), and a row ``spawn_async`` committed
            before its awaits (``_store_accepted``, not yet claimed).

            A drained run is registered as a terminal record too: its caller
            was told it was accepted, and its next ``GET /api/spawn/{id}``
            must read this failure, not a 404 for an id that is neither
            queued nor started any more -- registered once the row's settle
            has landed (``register_refused``), since that record is the
            refusal PUBLISHED to a status poll. ``spawn_async``'s caller has
            not been answered yet, and receives this refusal as its answer."""
            if info.error and (_from_queue or (_store_accepted and _claimed is None)):
                self._manager._admission.taskq_fail(
                    agent_id, info.error, memory_mode=info.memory_mode
                )
                if _from_queue:
                    self._manager._admission.register_refused(info)
            return self._manager._announce_rejection(info)

        # The mutable policy gates (cwd allowlist, governance, the parent
        # spec's allowlist) run on the first entry, again when the pump drains
        # a stored row (the re-check before dispatch), and again on the second
        # half of a memory read (``MemoryReadPoint``) on every path, a row
        # ``spawn_async`` already committed (``_store_accepted``) included: the
        # read is an await of up to ``_HOST_READ_OFF_LOOP_SECS``, and a
        # governance change made during it must hold. Only its batch count and
        # row write are not repeated. A refusal of a row that already exists
        # fails that row (``_refuse_row``), so a refused spawn never leaves
        # executable work queued. The one entry that skips them is
        # ``_store_accepted``'s first pass, right after ``prepare_spawn`` ran
        # them: it never starts anything itself, it stops at the read (whose
        # second half re-runs them) or leaves the row queued (whose drain does).
        _gate = _claimed is None and (not _store_accepted or _memory_reentry)
        # ``_claimed`` is the second half of the event-loop dispatcher's split:
        # the first half stopped at ``_stop_before_claim`` with every gate
        # passed AND the slot reserved (running count + stagger token taken
        # synchronously), the claim was taken on the writer thread, and this
        # re-entry goes straight to registration, CONSUMING that reservation.
        # The capacity gates are not re-run: the reservation is the slot, and a
        # second check would read our own reservation as a full cap.
        _dispatch_now = _claimed is not None
        # A nested spawn (its parent is a subagent): the child reserve below lets
        # it take the reserved slots, and the kernel memory-pressure hold never
        # applies to it.
        _parent_run_id = self._manager._admission.taskq_parent_id_for(parent_session_key)
        _is_child = bool(_parent_run_id)
        # Lineage depth: the deeper of the depth carried in (the queued params
        # of a drained row, a retry's or a continuation's recorded depth) and
        # the depth the spawning parent proves now (its live record's depth + 1,
        # or the one sub-agent level its key proves when the record is gone).
        # Carrying it keeps a drain, retry or continuation at its real depth
        # after the parent's record was dismissed, cancelled or lost to a
        # restart; taking the deeper means a carried value can only raise it.
        # The parent is the run the key names plus every running continuation
        # of it, which has its own id but runs on the original run's
        # ``conversation_key``; after a restart the continuation is the only
        # one live. A finished continuation is left out: its record lingers
        # until eviction and would charge a later, shallower turn its depth.
        _parent_depths = [
            int(getattr(a, "depth", 1) or 1)
            for a in (self._manager._agents.values() if _parent_run_id else ())
            if a.id == _parent_run_id
            or (
                not a.done
                and (getattr(a, "conversation_key", "") or f"subagent:{a.id}") == parent_session_key
            )
        ]
        if _parent_depths:
            _proven_depth = max(_parent_depths) + 1
        elif _is_child:
            _proven_depth = 2
        else:
            _proven_depth = 1
        _carried_depth = _depth if type(_depth) is int else 0
        _depth = max(_carried_depth, _proven_depth)
        # The root carried by a retry, continuation or drained row, else the parent's root or key.
        if not (isinstance(_root_session_key, str) and _root_session_key):
            _parent_record = (
                next(
                    (
                        a
                        for a in self._manager._agents.values()
                        if not a.done
                        and (getattr(a, "conversation_key", "") or f"subagent:{a.id}")
                        == parent_session_key
                    ),
                    self._manager._agents.get(_parent_run_id),
                )
                if _parent_run_id
                else None
            )
            _root_session_key = parent_session_key
            if _parent_record is not None:
                _root_session_key = (
                    getattr(_parent_record, "root_session_key", "")
                    or _parent_record.parent_session_key
                )
        # The second half of a claimed dispatch is never refused for depth: its
        # first half already was checked, and a refusal here would return the
        # claimed row to the store as claimable work the caller was told was
        # refused.
        if _depth > _MAX_SPAWN_DEPTH and not _dispatch_now:
            logger.warning(
                "Subagent spawn refused: depth %d exceeds the cap of %d (parent=%s)",
                _depth,
                _MAX_SPAWN_DEPTH,
                parent_session_key,
            )
            try:
                sel().log_tool_invocation(
                    session_key=parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="rejected_depth_cap",
                    metadata={"agent": agent, "depth": _depth, "cap": _MAX_SPAWN_DEPTH},
                )
            except Exception:
                logger.debug("SEL audit failed for depth-cap rejection", exc_info=True)
            return _refuse_row(
                SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    agent=agent,
                    parent_session_key=parent_session_key,
                    app=app,
                    done=True,
                    error=(
                        f"spawn refused: a sub-agent at depth {_depth} would exceed the "
                        f"nesting cap of {_MAX_SPAWN_DEPTH}; do this work in the current "
                        "run instead of delegating it further"
                    ),
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                    depth=_depth,
                )
            )

        # Freeze before queueing or awaiting approval; a replacement parent must
        # not change the mode of work already admitted under its predecessor. A
        # re-entry carries the frozen mode in its params, so this only re-checks
        # it.
        try:
            if _memory_mode is None:
                resolver = self._manager._memory_mode_for_session
                _memory_mode = (
                    resolver(parent_session_key) if resolver is not None else "persistent"
                )
            if not isinstance(_memory_mode, str) or _memory_mode not in {
                "persistent",
                "incognito",
                "temporary",
            }:
                raise ValueError("unknown memory mode")
        except Exception:
            return _refuse_row(
                SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    parent_session_key=parent_session_key,
                    app=app,
                    done=True,
                    error="memory_unavailable: the parent's memory mode could not be established",
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
            )

        # Capture the immutable parent/continuation before queueing or awaiting.
        try:
            execution = self.resolve_spawn_execution(
                parent_session_key=parent_session_key,
                agent=agent,
                conversation_key=conversation_key,
                memory_store=memory_store,
                app=app,
                crew=crew,
                target_member=target_member,
                _memory_mode=_memory_mode,
                _execution_context=_execution_context,
            )
            app = execution.app
            memory_store = execution.store.legacy_name
            _memory_mode = execution.memory_mode
        except (OSError, ValueError) as exc:
            return _refuse_row(
                SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    memory_mode=_memory_mode,
                    agent=agent,
                    parent_session_key=parent_session_key,
                    app=app,
                    done=True,
                    error=f"memory_unavailable: {exc}",
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
            )

        _persistent_diagnostics = _memory_mode == "persistent"
        _task_audit = (
            {"task": _redacted_task[:120]} if _persistent_diagnostics else {"subagent_id": agent_id}
        )

        # --- isolate: the two checks that need no git (the rest run at run start) ---
        if isolate and _gate:
            if isolate != "worktree":
                isolate_err = "isolate must be 'worktree'"
            elif not cwd:
                isolate_err = "isolate needs a cwd: the repository the worktree is made from"
            else:
                isolate_err = ""
            if isolate_err:
                logger.warning("Subagent %s refused: %s", agent_id, isolate_err)
                sel().log_tool_invocation(
                    session_key=parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="rejected_invalid_isolate",
                    metadata={"reason": isolate_err, **_task_audit},
                )
                return _refuse_row(
                    SubagentInfo(
                        id=agent_id,
                        task=_redacted_task,
                        memory_mode=_memory_mode,
                        agent=agent,
                        parent_session_key=parent_session_key,
                        app=app,
                        done=True,
                        error=f"spawn refused: {isolate_err}",
                        batch_id=batch_id,
                        batch_total=max(0, int(batch_total)),
                    )
                )

        # --- CWD validation: reject bad paths before consuming a slot ---
        resolved_cwd = cwd if cwd and not _gate else ""
        if cwd and _gate:
            allowed_roots = spawn_cwd_roots(self._manager._sessions, parent_session_key)
            resolved_cwd, cwd_err = validate_cwd(cwd, allowed_roots)
            if cwd_err and conversation_key:
                # A follow-up is handed back its conversation's own run directory,
                # which no allowlist names. Only that exact directory passes here.
                from kiro_crew.session_work_dir import conversation_run_dir

                resolved_cwd = conversation_run_dir(cwd, conversation_key)
                cwd_err = "" if resolved_cwd else cwd_err
            if cwd_err:
                if _persistent_diagnostics:
                    logger.warning("Subagent spawn refused: invalid cwd %r: %s", cwd, cwd_err)
                else:
                    logger.warning("Subagent %s refused: invalid cwd", agent_id)
                sel().log_tool_invocation(
                    session_key=parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="rejected_invalid_cwd",
                    metadata=(
                        {"cwd": cwd[:200], "reason": cwd_err, **_task_audit}
                        if _persistent_diagnostics
                        else _task_audit
                    ),
                )
                info = SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    memory_mode=_memory_mode,
                    agent=agent,
                    parent_session_key=parent_session_key,
                    app=app,
                    done=True,
                    error=f"spawn refused: {cwd_err}",
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
                return _refuse_row(info)

        # --- Governance: spawn capability gate (blast-radius containment) ---
        # A policy/profile may disable sub-agent spawning entirely, or bound it
        # to named agents (capabilities.spawn.scopes.agents).  Resolved against
        # the PARENT surface so a per-app/per-surface profile contains what it
        # can spawn — even if the kiro side would allow it.
        # A sub-agent parent started as a named agent is judged by that agent's
        # own profile, the one its tool calls are judged by. Each spawning run
        # must be permitted; with none named, the parent's surface decides.
        gov_spawn_err = None
        if _gate:
            for _parent_agent in _spawning_agents(
                self._manager._agents.values(), parent_session_key or ""
            ) or ("",):
                gov_spawn_err = _vet_spawn_governance(
                    parent_session_key,
                    agent,
                    app=app,
                    **({"parent_agent": _parent_agent} if _parent_agent else {}),
                )
                if gov_spawn_err:
                    break
        if gov_spawn_err:
            if _persistent_diagnostics:
                logger.warning("Subagent spawn refused by governance: %s", gov_spawn_err)
            else:
                logger.warning("Subagent %s refused by governance", agent_id)
            sel().log_tool_invocation(
                session_key=parent_session_key or "",
                source="subagent",
                tool_name="spawn_run",
                outcome="denied",
                error=gov_spawn_err if _persistent_diagnostics else "spawn denied by governance",
                metadata=(
                    {"agent": agent, **_task_audit} if _persistent_diagnostics else _task_audit
                ),
            )
            return _refuse_row(
                SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    memory_mode=_memory_mode,
                    agent=agent,
                    parent_session_key=parent_session_key,
                    app=app,
                    done=True,
                    error=f"spawn refused by governance: {gov_spawn_err}",
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
            )

        # --- Parent agent spec: ``toolsSettings.subagent.availableAgents`` ---
        # kiro-cli's own allowlist of what THIS agent may spawn, honoured here
        # because Kiro Crew's sub-agents bypass kiro-cli's built-in ``subagent``
        # tool. Checked against the EFFECTIVE child template (explicit,
        # inherited, or a member's), so ``crew=`` cannot route around it, and
        # only when the parent's spec declares the key -- omitted is "allow
        # all", the unchanged case. An intersection with the governance gate
        # above: both must admit.
        # ``_parent_spawn_policy`` is the event-loop callers' OFF-loop read
        # (``spawn_async``, ``/api/spawn`` and the durable pump resolve it
        # through ``to_thread``). The inline fallback serves the synchronous
        # ``spawn()`` callers and the in-memory queue's synchronous drain, which
        # re-enters WITHOUT a stored copy so the declaration is read fresh at
        # dispatch (``queue_params`` below says why).
        # ``_parent_project_dirs`` is the parent's project scope at ACCEPT time:
        # read here on the first entry (the resolver is dict reads, no I/O) and
        # carried by every re-entry from ``queue_params``, so a drain re-reads
        # the declaration from the scope the spawn was admitted under even when
        # the parent session has since ended and its live scope reads empty.
        if _parent_project_dirs is None:
            _parent_project_dirs = list(parent_project_dirs(parent_session_key))
        # The parent's live agent, read at accept time and carried the same way: it
        # names the Bot of a session that records none (a channel's), which a drain
        # after that session left the session map would read as no agent.
        if not _parent_live_agent and parent_session_key:
            _parent_live_agent = self._manager._sessions.get_agent(parent_session_key)
        if _gate and _parent_spawn_policy is None:
            _parent_spawn_policy = parent_spawn_policy(parent_session_key, _parent_project_dirs)
        allowlist_err = (
            _vet_parent_available_agents(_parent_spawn_policy, execution.template_id, app=app)
            if _gate and _parent_spawn_policy is not None
            else None
        )
        if allowlist_err:
            if _persistent_diagnostics:
                logger.warning("Subagent spawn refused by parent agent spec: %s", allowlist_err)
            else:
                logger.warning("Subagent %s refused by parent agent spec", agent_id)
            sel().log_tool_invocation(
                session_key=parent_session_key or "",
                source="subagent",
                tool_name="spawn_run",
                outcome="denied",
                error=allowlist_err if _persistent_diagnostics else "spawn denied by agent spec",
                metadata=(
                    {"agent": execution.template_id, **_task_audit}
                    if _persistent_diagnostics
                    else _task_audit
                ),
            )
            return _refuse_row(
                SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    memory_mode=_memory_mode,
                    agent=agent,
                    parent_session_key=parent_session_key,
                    app=app,
                    done=True,
                    error=f"spawn refused: {allowlist_err}",
                    error_code=AGENT_NOT_AVAILABLE_CODE,
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
            )

        # --- Persist BEFORE any resource check: write-before-ack. Policy refusals
        # above (empty task, memory identity, cwd, governance, the parent spec's
        # allowlist) never reach the
        # store, so a refused spawn leaves no row; from here on the row exists
        # and every later exit either starts it, defers it, or marks it failed.
        # A drained spawn (_from_queue) already has its row. ---
        # The asking unit, turn and attempt, read once on the first pass and carried
        # on the row below, so a durable replay after a restart pins the unit that
        # asked rather than the parent's post-restart one.
        if _crew_log_asked is None and not _from_queue:
            # Imported here: this body runs on the facade's globals.
            from kiro_crew.subagent_manager.admission.gate_reporting import (
                crew_log_asking_origin,
            )

            _crew_log_asked = crew_log_asking_origin(self._manager._sessions, parent_session_key)
        if not _from_queue:
            # Where this child's turns go in the parent's trace, read while the
            # spawn tool call is still open (tracing/subagents.py).
            from kiro_crew.tracing import subagents as trace_subagents

            trace_subagents.pin_origin(agent_id, self._manager._sessions, parent_session_key)
        queue_params: dict = {
            "task": task,
            "parent_session_key": parent_session_key,
            "agent": agent,
            "max_turns": max_turns,
            "model": model,
            "reasoning_effort": reasoning_effort,
            # The drain re-enters ``spawn`` from this dict alone: a run that hit
            # the concurrency gate would otherwise start on the default backend.
            "backend": backend,
            # Same reason: a queued row would otherwise lose the hop it reports.
            "failover_from": failover_from,
            # Same reason: a queued row would otherwise start under its task text.
            "label": label,
            # Same reason: a queued row would otherwise start in the shared checkout.
            "isolate": isolate,
            "allowed_tools": allowed_tools,
            "bare": bare,
            "cwd": resolved_cwd,
            "approval_mode": approval_mode,
            "silent": silent,
            "batch_id": batch_id,
            "batch_total": batch_total,
            "keep": keep,
            "conversation_key": conversation_key,
            "app": app,
            "delegation": delegation,
            "memory_shadow": memory_shadow,
            "include_memory": include_memory,
            "include_lessons": include_lessons,
            "include_project": include_project,
            # Queued alongside the context triple, and for the same
            # reason: the drain re-enters `spawn` from this dict alone, so
            # a field missing here is a scope the run silently regains.
            # For the store that means a delegation which happened to hit
            # the concurrency gate runs against the GLOBAL memory instead
            # of the crew it was handed to.
            "memory_store": memory_store,
            "_execution_context": execution.to_record(),
            # Deliberately NOT queued: ``_parent_spawn_policy``, nor the parent
            # Bot's held limits (``_parent_held_spawn``, re-read by the durable
            # pump off-loop and by the in-memory synchronous drain at the start
            # ladder below, from ``_parent_live_agent``). The queued entry waits
            # on capacity, so the wait is unbounded in time, and
            # the declaration it was admitted under may have been tightened
            # while it waited. Every drain re-reads it: the durable pump
            # off-loop before its re-check, the in-memory synchronous drain
            # through the gate's inline fallback above -- a memo-pinned
            # directory read (``_PARENT_ALLOWLIST_MEMO``), so a ``scandir``
            # in the ordinary case, and a full parse only when the memo
            # declines to pin. What IS queued is where to read it from: the
            # parent's project directories at accept time, applied on top of
            # its live ones at every drain.
            "_parent_project_dirs": _parent_project_dirs,
            "_parent_live_agent": _parent_live_agent,
            "crew": crew,
            "_memory_mode": _memory_mode,
            "_depth": _depth,
            "_root_session_key": _root_session_key,
            # Same rule for the asking turn: `spawn_async` re-enters from this
            # dict (prepare -> write -> re-enter), so a follow-up whose asking
            # ordinal was pinned by its watcher would otherwise be re-read from
            # the parent's LIVE turn -- the very misfiling `_crew_log_asked` exists
            # to prevent. A drained member ignores it (already pinned).
            "_crew_log_asked": _crew_log_asked,
            "_agent_prevalidated": _agent_prevalidated,
            "_preassigned_id": agent_id,
        }
        if _recovering_row:
            # The window's ``recovering`` mark (``WINDOW_ENTRY_RECOVERING``)
            # rides the round-trip like the id: a drained restart survivor
            # this gate re-queues is still unclaimed, so its row is still
            # ``recovering`` and the chip must keep leaving it out.
            queue_params[self.WINDOW_ENTRY_RECOVERING] = True
        if _prepare_only and _memory_mode == "persistent":
            # ``spawn_async``: every policy gate above has passed; hand back the
            # row to write OFF-LOOP, then re-enter with ``_store_accepted``.
            return PreparedSpawn(
                agent_id=agent_id,
                params=dict(queue_params),
                record=self._manager._admission.taskq_build_record(
                    agent_id,
                    queue_params,
                    parent_session_key=parent_session_key,
                    memory_store=memory_store,
                    app=app,
                    model=model,
                    allowed_tools=allowed_tools,
                    approval_mode=approval_mode,
                ),
            )
        if (
            not _from_queue
            and not _store_accepted
            and not _memory_reentry
            and _memory_mode == "persistent"
        ):
            store_err = self._manager._admission.taskq_accept(
                agent_id,
                queue_params,
                parent_session_key=parent_session_key,
                memory_store=memory_store,
                app=app,
                model=model,
                allowed_tools=allowed_tools,
                approval_mode=approval_mode,
            )
            if store_err:
                sel().log_tool_invocation(
                    session_key=parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="refused_task_store",
                    metadata={"error": store_err[:200], "subagent_id": agent_id},
                )
                return self._manager._announce_rejection(
                    SubagentInfo(
                        id=agent_id,
                        task=_redacted_task,
                        memory_mode=_memory_mode,
                        agent=agent,
                        parent_session_key=parent_session_key,
                        done=True,
                        error=f"spawn refused: task store unavailable ({store_err})",
                        error_code=self.TASK_STORE_UNAVAILABLE_CODE,
                        batch_id=batch_id,
                        batch_total=max(0, int(batch_total)),
                    )
                )
        _durable = (
            _memory_mode == "persistent" and self._manager._admission.taskq_store() is not None
        )
        if _durable and approval_mode:
            # The one process-local param a waiting row must keep: a window
            # refill rebuilds its entry from the store, which never carries it
            # (``_window_entry``), and the drain would then raise a prompt the
            # caller -- an App Kit spawn, typically -- has no surface for. This
            # process only; a restart replays the row without it, as documented.
            self._manager._held_approval_modes[agent_id] = approval_mode
        admitted_memory_mode: str = _memory_mode

        def _deferred(
            reason: str, refused: SubagentInfo, *, wait: dict[str, Any]
        ) -> SubagentInfo | None:
            if not _durable:
                return None
            # Pressure is a scheduling fact, not a verdict on the task: the row
            # stays queued, holds nothing, and is re-checked after the admit
            # wait. None when the store holds no such row (a legacy in-memory
            # entry): there is nothing durable to park, so the caller refuses --
            # ``_from_queue`` alone does not prove a row exists, because
            # ``_queue`` also holds entries that never reached the store, so the
            # write's BOOLEAN is what separates the two and is never discarded.
            # WHERE that write runs is the caller's: a row this very call wrote
            # (``_store_accepted``) is queued either way and posts it, a
            # coroutine dispatcher (``_stop_before_claim``) owns every DB phase
            # and gets it parked with both answers, and only a caller with no
            # loop to hand it to takes ``BEGIN IMMEDIATE`` here -- on the loop
            # that wait is the whole busy timeout, with chat and the heartbeat
            # behind it.
            # ``wait`` is the same verdict as a label: it rides on the returned
            # record and on the ``subagent_queued`` event, so the UI and
            # ``POST /api/spawn`` can say a MEMORY deferral is one instead of
            # rendering it as the capacity queue. It is recorded only by the
            # depth request that FOLLOWS the defer (each branch below carries it
            # to its own request), so a row the store refused -- not queued --
            # leaves no label behind for the parent's other rows to wear.
            queued = SubagentInfo(
                id=agent_id,
                task=_redacted_task,
                memory_mode=admitted_memory_mode,
                agent=agent,
                label=label,
                app=app,
                parent_session_key=parent_session_key,
                queued=True,
                queued_reason=str(wait.get("reason", "")),
                queued_reason_detail=reason,
                batch_id=batch_id,
                batch_total=max(0, int(batch_total)),
                delegation=dict(delegation or {}),
                memory_shadow=memory_shadow,
                include_memory=include_memory,
                include_lessons=include_lessons,
                include_project=include_project,
            )
            if _store_accepted:
                self._manager._admission.taskq_defer_posted(agent_id, reason=reason)
            elif _stop_before_claim:
                self._manager._admission.park_defer(
                    agent_id,
                    reason=reason,
                    parent_session_key=parent_session_key,
                    batch_id=batch_id,
                    queued=queued,
                    refused=refused,
                    wait=wait,
                )
                return queued
            elif not self._manager._admission.taskq_defer(agent_id, reason=reason):
                return None
            self._manager._emit_queue_depth(parent_session_key, batch_id, wait=wait)
            return queued

        def _defer_or_refuse(
            reason: str, refused: SubagentInfo, *, wait: dict[str, Any]
        ) -> SubagentInfo:
            """The memory exits' one epilogue: deferred when a row backs it, else refused."""
            deferred = _deferred(reason, refused, wait=wait)
            if deferred is not None:
                return deferred
            return self._manager._announce_rejection(refused)

        # --- Agent validation, BEFORE the memory and capacity gates: a name that
        # does not resolve is refused now (``agent_not_found``), never queued
        # behind a wait it will fail at the end of. A queued row clears
        # ``_agent_prevalidated`` (below), so its drain validates again. ---
        # `_agent_prevalidated` skips the on-loop agent-directory scan: a caller
        # that already confirmed the agent exists OFF the loop (the app SpawnSDK
        # validates via `list_agents()` in a thread) would otherwise make
        # `_validate_agent` re-scan/stat every agent file synchronously here,
        # stalling chat and the heartbeat on a populated agents directory. Only
        # the app path sets it; every other caller still validates inline.
        # The off-loop answer, when the caller took one for this exact
        # ``(agent, cwd, app)``: both checks below walk the agents directory, which
        # must not happen on the gateway loop.
        _effective_cwd = resolved_cwd or str(
            getattr(self._manager._sessions, "_pool_cwd", "") or ""
        )
        _checked_name = agent or (
            ""
            if conversation_key
            else _inherited_member_agent(
                execution.selection_kind, execution.template_id, _effective_cwd
            )
        )
        _checked = (
            _agent_check
            if _agent_check is not None
            and _agent_check[:3]
            == (
                _checked_name,
                _effective_cwd,
                app,
            )
            else None
        )
        if agent and app and not _agent_prevalidated:
            # An app spawn that waited in the queue re-proves ownership here:
            # the same filename-prefix test the SpawnSDK ran off-loop at request
            # time (an app may only run its OWN materialized agents).
            owner_err = (
                _checked[3] if _checked is not None else _validate_app_agent_ownership(agent, app)
            )
            if owner_err:
                self._manager._admission.taskq_fail(agent_id, owner_err, memory_mode=_memory_mode)
                info = SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    memory_mode=_memory_mode,
                    agent=agent,
                    app=app,
                    parent_session_key=parent_session_key,
                    done=True,
                    error=owner_err,
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
                return self._manager._announce_rejection(info)
        if _checked_name and not _agent_prevalidated:
            # Validate against the cwd the subagent will ACTUALLY run in. When no
            # explicit cwd was given the runtime falls back to the session pool's
            # cwd, so validating only the explicit value refused a project agent
            # kiro-cli would have loaded — the same interface asymmetry the project
            # scope exists to remove, just one layer down.
            # An event-loop caller (``spawn_async``, the coroutine pump) took
            # this answer off the loop; it is used for the same inputs only, so a
            # cwd the gate resolved differently is checked here as before.
            if _checked is not None and _effective_cwd == _checked[1]:
                validated, err, err_code = _checked[4:]
            elif agent or not on_event_loop():
                validated, err, err_code = _validate_agent(_checked_name, _effective_cwd)
            else:
                validated, err, err_code = "", "", ""
            if agent:
                agent = validated
            if err:
                # The row was accepted; an agent name that does not resolve at
                # dispatch is a terminal failure of THAT row, never a silent drop.
                self._manager._admission.taskq_fail(agent_id, err, memory_mode=_memory_mode)
                info = SubagentInfo(
                    id=agent_id,
                    task=_redacted_task,
                    memory_mode=_memory_mode,
                    agent="",
                    parent_session_key=parent_session_key,
                    done=True,
                    error=err,
                    error_code=err_code,
                    batch_id=batch_id,
                    batch_total=max(0, int(batch_total)),
                )
                return self._manager._announce_rejection(info)

        # --- Memory guard and the atomic claim: ``gate_capacity``. ---
        return self._admit_by_capacity(
            task=task,
            parent_session_key=parent_session_key,
            agent=agent,
            max_turns=max_turns,
            model=model,
            reasoning_effort=reasoning_effort,
            allowed_tools=allowed_tools,
            bare=bare,
            approval_mode=approval_mode,
            silent=silent,
            batch_id=batch_id,
            batch_total=batch_total,
            keep=keep,
            conversation_key=conversation_key,
            app=app,
            include_memory=include_memory,
            include_lessons=include_lessons,
            include_project=include_project,
            memory_store=memory_store,
            _agent_prevalidated=_agent_prevalidated,
            _from_queue=_from_queue,
            _stop_before_claim=_stop_before_claim,
            _claimed=_claimed,
            _window_hint=_window_hint,
            _child_registration=_child_registration,
            _crew_log_asked=_crew_log_asked,
            _memory_mode=_memory_mode,
            crew=crew,
            delegation=delegation,
            memory_shadow=memory_shadow,
            backend=backend,
            failover_from=failover_from,
            label=label,
            isolate=isolate,
            _parent_held_spawn=_parent_held_spawn,
            _parent_live_agent=_parent_live_agent,
            _stop_before_memory_read=_stop_before_memory_read,
            _memory_reading=_memory_reading,
            _depth=_depth,
            _root_session_key=_root_session_key,
            _defer_or_refuse=_defer_or_refuse,
            _dispatch_now=_dispatch_now,
            _durable=_durable,
            _is_child=_is_child,
            _persistent_diagnostics=_persistent_diagnostics,
            _redacted_task=_redacted_task,
            _task_audit=_task_audit,
            agent_id=agent_id,
            execution=execution,
            queue_params=queue_params,
            resolved_cwd=resolved_cwd,
        )

    # The memory guard and the atomic claim: ``gate_capacity``.
    _admit_by_capacity = _gate_capacity._admit_by_capacity

    # The macOS kernel memory-pressure hold: ``gate_pressure``.
    _memory_pressure_hold_impl = _gate_pressure._memory_pressure_hold_impl
    _pressure_lane_started_impl = _gate_pressure._pressure_lane_started_impl
    _forget_pressure_clock_impl = _gate_pressure._forget_pressure_clock_impl
    _memory_pressure_holds_impl = _gate_pressure._memory_pressure_holds_impl
    # How a spawn's outcome reaches others (the done-callback announce and the
    # crew-log pin and entries): ``gate_reporting``.
    _safe_announce_impl = _gate_reporting._safe_announce_impl
    _record_crew_log_dispatch = _gate_reporting._record_crew_log_dispatch
    if TYPE_CHECKING:
        # ``_PumpMixin`` declares these two as ``def`` stubs. mypy compares the two
        # bases' definitions without binding ``self`` on a name bound by assignment,
        # so it reads their bound types here.
        _record_crew_log_spawn_started: Callable[[SubagentInfo], None]
        _record_crew_log_spawn_approval_requested: Callable[..., tuple[str, int]]
    else:
        _record_crew_log_spawn_started = _gate_reporting._record_crew_log_spawn_started
        _record_crew_log_spawn_approval_requested = (
            _gate_reporting._record_crew_log_spawn_approval_requested
        )
    _announce_rejection_impl = _gate_reporting._announce_rejection_impl
