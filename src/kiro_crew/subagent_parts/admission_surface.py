"""The manager's spawn entry: admission of a new run (sync and async) and its spawn
approval, the in-startup population and its clock, the run-id draw, the memory-pressure
hold, the queue drain and dispatch, the queued-run and task-memory reads, and the
delegations into :class:`~kiro_crew.subagent_manager.SpawnAdmissionCoordinator`.

Each function takes the manager as ``self`` and is bound as the ``SubagentManager``
attribute of the same name in :mod:`kiro_crew.subagent_parts.manager`.

Manager fields read: ``_admission``, ``_admitting_waiting``, ``_agents``,
``_batch_owner``, ``_batch_progress_ts``, ``_batch_submitted``, ``_floor_deferred_ids``,
``_floor_waits``, ``_held_approval_modes``, ``_learned_settled_gb``, ``_max_concurrent``, ``_memory_mode_for_session``, ``_monitor``,
``_run_events``, ``_session_start_concurrency``, ``_session_start_configured``,
``_sessions``, ``_startup_reservations``.

Manager fields written: none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import os
    import time

    from kiro_crew.subagent import (
        _QUEUED_SPAWN_ATTEMPT_LIMIT,
        _RUN_ID_HEX_CHARS,
        _STARTUP_CAP_GATE_ROUNDS,
        AgentCheck,
        Any,
        Callable,
        ClaimPoint,
        KiroCrewConfig,
        Mapping,
        MemoryReadPoint,
        ParentSpawnPolicy,
        PreparedSpawn,
        QueuedRun,
        QueuedRunListing,
        SubagentInfo,
        SubagentManager,
        _host_memory_reading_off_loop,
        _inherited_member_agent,
        _redact,
        _settled_runtime_hold_gb,
        _validate_agent,
        _validate_app_agent_ownership,
        asyncio,
        cached_session_start_concurrency,
        logger,
        parent_project_dirs,
        parent_spawn_policy,
        parent_template_spawn_policy,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
        validate_cwd,
    )


def _mint_agent_id(self: SubagentManager) -> str:
    """Draw a run id: :data:`_RUN_ID_HEX_CHARS` hex characters of random bytes.

    Every spawn identity comes from here, which is the point -- one draw site
    is what lets the width be a single number.

    The width carries the uniqueness on its own, with nothing to remember and
    nothing to read. At 8 characters the id was 32 bits, so 2000 spawns on
    one host collided about once in 2,100 times, and the collision did not
    read as one: identity is assigned before registration, so the caller was
    handed the id and the accept then failed on the duplicate primary key,
    reaching the user as ``task store write failed`` -- naming a subsystem
    that was working correctly. 64 bits puts that at about 1 in 10**13.

    Drawn from ``os.urandom`` rather than a ``uuid4`` prefix. A v4 UUID spends
    its 13th hex character on the fixed version digit ``4``, so the first 16
    characters of one carry 60 random bits, not 64 -- a 16-fold worse bound
    than the width advertises, from a detail no reader of the slice can see.

    A checked narrow draw would need to know which ids are taken, and a
    durable task row outlives the process that wrote it, so it would have to
    ask the store -- which the spawn path cannot do, because taking a
    task-store connection on the event loop stalls every session's turn
    (:mod:`kiro_crew.on_loop_db` refuses it). Widening removes the question.
    """
    return os.urandom(_RUN_ID_HEX_CHARS // 2).hex()


# ── In-startup population ──────────────────────────────────────────────
#
# Three different things bound a fan-out: ``_spawn_stagger_secs`` bounds
# the RATE of starts, ``_max_concurrent`` bounds the RUNNING population,
# and ``_startup_cap`` bounds how many admitted agents may be IN STARTUP at
# once. Without the third, one start is admitted every stagger interval however long each
# takes, and when starts are slow (a dedicated process per model override,
# a queue at the session-start gate, a throttled provider handshake) dozens
# sit in startup together, every one of them contending for the same gate
# and every one of them running down the same fixed startup deadline.
# Measured on a 623-item fan-out: waves of 24-45 lost ~2%, a wave of 120
# lost ~50%, every loss a healthy start the watchdog reaped as
# "Failed to start within 120s".


def _in_startup(info: SubagentInfo) -> bool:
    """True while *info* has entered execution but has nothing to show yet.

    The same shape the startup watchdog reaps on (:meth:`_is_startup_stalled`),
    minus the clock: past ``_run_inner``'s first statement (``_exec_started``
    set), no runtime PID, no answer on its own session yet
    (:meth:`_leave_startup`), no turn, and not already ending. A queued
    spawn is not in it (not registered until admitted), and
    neither is an agent PARKED at the spawn-approval prompt
    (``_awaiting_approval``, ``_exec_started`` still ``None``): it is
    starting nothing, so it must not consume the startup bound -- counting
    it would let a handful of unanswered prompts hold every other spawn on
    the host, auto-approved ones from unrelated parents included. What has
    to be bounded is the moment its prompt resolves, since a bulk grant
    (``tool_approval:bulk_trust`` / ``bulk_yolo``) resolves EVERY pending
    prompt at once: a released agent therefore re-enters through the pump
    (:meth:`_admit_released_start`) and is metered into startup by the SAME
    stagger and in-startup checks a fresh spawn passes, so ``_startup_cap``
    holds through the flood without the parked agents ever counting.
    """
    # A shared start counts before ``_exec_started`` once it is handed to its run
    # (``_startup_before_exec``: at registration, or at its approval release): it
    # does not stamp the stagger clock, so nothing else covers the step before its
    # run begins, and a burst admitted in one pass would otherwise all pass the
    # bound. One still parked at, or waiting for release from, the prompt does not.
    begun = info._exec_started is not None or getattr(info, "_startup_before_exec", False)
    return (
        not info.done
        and not info._reap_started
        and begun
        and info.turns == 0
        and info._pid is None
        and info._first_stream_started is None
    )


def _startup_population(self: SubagentManager, *, exclude: SubagentInfo | None = None) -> int:
    """How many admitted agents are in startup right now (see :meth:`_in_startup`).

    Includes ``_startup_reservations``: a durable-store spawn reserves its
    slot BEFORE its claim is awaited (``ClaimPoint``, reserve-then-commit)
    and registers its ``SubagentInfo`` only on re-entry, which skips the
    admission gate because the reservation already passed it. Between
    reserve and re-entry the start is admitted but has no info to count, so
    the reservation is counted in its place; the re-entry's registration
    and ``release_reservation`` both give it back.
    """
    return int(self._startup_reservations) + sum(
        1 for info in self._agents.values() if info is not exclude and self._in_startup(info)
    )


def _startup_cap(self: SubagentManager) -> int:
    """The in-startup bound: ``_STARTUP_CAP_GATE_ROUNDS x session_start_concurrency``.

    Twice the session-start gate's width, clamped to ``[1, cap]``. The
    bound is tied to the GATE, not to the running cap, because the gate is
    the one resource every start in startup contends for: ``session/new``
    runs under ``G`` permits, so at most ``G`` starts make progress at any
    moment and every other admitted start is a spawned process (dedicated
    path) or a claimed slot holding nothing but a place in the gate's
    queue. Time spent in that queue is not charged to the startup deadline
    (the clock pauses at queue entry and resumes at acquisition --
    ``_gate_wait_mark`` / ``_gate_exit_reset``), so the queue's length is
    not what reaps a healthy start; what the bound decides is how much of
    the running cap may sit in startup contending for ``G`` permits at
    once. ``2G`` is the smallest value that never idles the gate -- one
    round holding permits and one round already admitted to take them the
    moment they free -- and admitting more buys no starts, since the gate
    serves ``G`` per round however many are queued: it only lengthens the
    queue and grows the population of admitted-but-idle starts. A
    cap-derived term (``max(..., ceil(cap / 4))``, say) would do exactly
    that: 16 in startup at a cap of 64 against a 2-permit gate is seven
    rounds queued for two permits. The population the bound is checked
    against (:meth:`_in_startup`) is the agents actually starting, plus
    reservations not yet registered (:meth:`_startup_population`). Agents
    parked at the spawn-approval prompt are NOT in it -- they start nothing
    and must not block unrelated spawns -- and are instead metered through
    the pump when their prompt resolves (:meth:`_admit_released_start`), so
    "at most ``2G`` in startup" holds even when a bulk trust/yolo grant
    releases them all at once.

    There is deliberately NO config key for this value. ``2G`` is both the
    floor and the ceiling of the useful range: fewer than ``2G`` idles the
    gate between rounds (no next round already admitted when the current
    one releases), and more than ``2G`` buys no starts -- the gate serves
    ``G`` per round however many are queued behind it -- only a longer
    queue of idle admitted starts. A knob could therefore only make the
    system worse, and the operator's real lever on this bound already
    exists: ``agent.session_start_concurrency`` sizes the gate, and the
    bound tracks it.

    Never above the effective running cap (a larger value could not bind)
    and never below 1, so at a cap of ``0`` this returns ``1``: the running
    cap, not this bound, is what pauses admission there.
    """
    cap = max(0, int(self._max_concurrent))
    bound = _STARTUP_CAP_GATE_ROUNDS * self._resolved_session_start_width()
    return max(1, min(bound, cap))


def _resolved_session_start_width(self: SubagentManager) -> int:
    """The session-start gate width as an in-memory read (no probe, no lock)."""
    if self._session_start_concurrency is not None:
        return int(self._session_start_concurrency)
    try:
        return max(1, cached_session_start_concurrency(self._session_start_configured))
    except Exception:
        return 2


def _note_startup_progress(self: SubagentManager, info: SubagentInfo) -> None:
    """Wake the spawn queue when *info* leaves startup without ending.

    A runtime PID (``_run_inner``'s PID record, ``_bind_shared_handle``) or
    the first answer on its own session (:meth:`_leave_startup`) takes
    *info* out of the in-startup population, which may open a slot under
    :meth:`_startup_cap` that no other edge announces: the slot-release
    drain fires only on a terminal, and the pump does not poll. Called at
    those two transitions -- at most twice per start -- and the pump
    returns at once when nothing waits and re-checks every gate itself, so
    a call that opens nothing is cheap. A pump failure is logged, never
    raised: the run that just progressed is not the one at fault, and the
    next terminal or arrival pumps again.

    Also restarts the activity clock: the first-prompt silence window
    (``_FIRST_PROMPT_SILENT_SECS``) measures from here, so the handshake
    that preceded the PID is never charged to it.
    """
    info.last_activity = time.time()
    info._last_activity_mono = time.monotonic()
    try:
        self._drain_queue()
    except Exception:
        logger.debug("startup-progress queue pump failed for %s", info.id, exc_info=True)


def _leave_startup(self: SubagentManager, info: SubagentInfo) -> None:
    """Take *info* out of startup: its own session has answered its prompt.

    Two moments prove that, and each calls this: the first frame out of the
    provider stream that is addressed to THIS session (the stream loop in
    ``_run_inner``), and a dependency verdict on the prompt
    (``_yield_for_dependency``), which
    the durable row records as ``starting -> running`` in the same step.
    An opened stream proves neither, and neither does a ``runtime_global``
    frame -- a co-tenant's traffic that a shared runtime fanned out to
    every session on it. Stamps ``info._first_stream_started`` once per
    execution and, on a first turn, wakes a spawn the in-startup bound is
    holding (:meth:`_note_startup_progress`).
    """
    if info._first_stream_started is not None:
        return
    info._first_stream_started = time.time()
    info._first_stream_mono = time.monotonic()
    info._first_stream_generation = info._rss_generation
    if info.turns == 0:
        self._note_startup_progress(info)


def running_agents_for(self: SubagentManager, parent_key: str) -> list[dict]:
    return self._run_events.running_agents_for_impl(parent_key)


def task_memory_rows(self: SubagentManager) -> list[dict[str, object]]:
    return self._monitor.task_memory_rows_impl()


def settled_runtime_hold_gb(self: SubagentManager, cost_gb: float) -> float:
    """What this manager's settled runtimes hold outside the free-memory reading (GiB).

    0.0 except on macOS (:func:`_settled_runtime_hold_gb`). Host memory sizing
    (``_host_mem_term``) subtracts it, so the TaskRunner's memory-sized value
    and the auto cap with the floor at 0 count our runtimes as the floor does.
    Reads no config and takes no lock, so any thread may call it.
    """
    return _settled_runtime_hold_gb(
        list(self._agents.values()), cost_gb=cost_gb, settled_gb=self._learned_settled_gb
    )


def spawn(
    self: SubagentManager,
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
    _crew_log_asked: "tuple[str, int, int] | None" = None,
    _memory_mode: str | None = None,
    _store_accepted: bool = False,
    _stop_before_claim: bool = False,
    _claimed: "tuple[int, bool, str] | None" = None,
    _window_hint: "bool | None" = None,
    _child_registration: bool = True,
    *,
    crew: str = "",
    target_member: str | None = None,
    delegation: dict[str, str] | None = None,
    memory_shadow: bool = False,
    backend: str | None = None,
    failover_from: str | None = None,
    label: str = "",
    isolate: str = "",
    require: "tuple[str, ...] | list[str]" = (),
    task_kind: str = "",
    _execution_context: dict | None = None,
    _execution_is_parent: bool = False,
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
    _live_place: "list[str] | None" = None,
    _card_turn: bool = False,
    _person_child: bool | None = None,
    _first_run_key: str | None = None,
    _guard_consent: "tuple | None" = None,
    _owner_grants_withheld: bool = False,
) -> SubagentInfo | None:
    from kiro_crew.edition_locks import runtime_fabric_on

    admission: Any = self._admission
    if runtime_fabric_on():
        from kiro_crew.agent_budget import admitting, person_child  # noqa: PLC0415

        if _person_child is None:
            # The agent budget's line class (``agent_budget.person_child``), read on the
            # FIRST entry only, inside the parent's turn. Every re-entry (a queue drain,
            # the store's accept, a claim, a memory read, a restart survivor) carries it
            # in its params, so the parent's turn is never read again, and a row queued
            # before the field existed reads False.
            again = _from_queue or _store_accepted or _recovering_row or _claimed is not None
            _person_child = _memory_reading is None and not again
            _person_child = _person_child and person_child(parent_session_key, self._sessions)
        from types import SimpleNamespace  # noqa: PLC0415

        latch, impl = _person_child, admission.spawn_impl
        admission = SimpleNamespace(spawn_impl=lambda *a, **k: admitting(latch, impl, *a, **k))
    result = admission.spawn_impl(
        task,
        parent_session_key,
        agent,
        max_turns,
        model,
        reasoning_effort,
        allowed_tools,
        bare,
        cwd,
        approval_mode,
        silent,
        batch_id,
        batch_total,
        keep,
        conversation_key,
        app,
        include_memory,
        include_lessons,
        include_project,
        memory_store,
        _agent_prevalidated,
        _from_queue,
        _preassigned_id,
        _crew_log_asked=_crew_log_asked,
        _memory_mode=_memory_mode,
        _store_accepted=_store_accepted,
        _stop_before_claim=_stop_before_claim,
        _claimed=_claimed,
        _window_hint=_window_hint,
        _child_registration=_child_registration,
        crew=crew,
        target_member=target_member,
        delegation=delegation,
        memory_shadow=memory_shadow,
        backend=backend,
        failover_from=failover_from,
        label=label,
        isolate=isolate,
        require=require,
        task_kind=task_kind,
        _execution_context=_execution_context,
        _execution_is_parent=_execution_is_parent,
        _parent_spawn_policy=_parent_spawn_policy,
        _parent_project_dirs=_parent_project_dirs,
        _parent_held_spawn=_parent_held_spawn,
        _parent_live_agent=_parent_live_agent,
        _agent_check=_agent_check,
        _recovering_row=_recovering_row,
        _stop_before_memory_read=_stop_before_memory_read,
        _memory_reading=_memory_reading,
        _depth=_depth,
        _root_session_key=_root_session_key,
        _live_place=_live_place,
        _card_turn=_card_turn,
        _person_child=_person_child,
        _first_run_key=_first_run_key,
        _guard_consent=_guard_consent,
        _owner_grants_withheld=_owner_grants_withheld,
    )
    assert not isinstance(result, PreparedSpawn)
    if isinstance(result, SubagentInfo):
        from kiro_crew.cron_turn_agents import running_cron_agent

        # The agent noted for a cron turn streaming on the parent key as this
        # run registers (``cron_turn_agents``); "" with none.
        result.parent_agent = running_cron_agent(parent_session_key)
    # Every synchronous gate return (started, queued, or refused) receives
    # the same admission snapshot before a scheduled announce can run.
    # ``ClaimPoint`` comes back ONLY for ``_stop_before_claim=True`` and
    # ``MemoryReadPoint`` ONLY for ``_stop_before_memory_read=True``, whose
    # callers are the event-loop entries (``spawn_async`` and the coroutine
    # pump); every other caller receives a ``SubagentInfo`` or None as
    # declared.
    return result  # type: ignore[return-value]


async def _spawn_after_memory_read(
    self: SubagentManager,
    first: Any,
    proceed: "Callable[[], bool] | None" = None,
    /,
    **reentry: Any,
) -> Any:
    """Finish a spawn the gate stopped at its memory read, else return *first*.

    The host is read on a worker (:func:`_host_memory_reading_off_loop`) and
    the gate re-entered from the params its first half built, with the
    caller's own re-entry flags (*reentry*) on top, so the floor is never
    read on the event loop. Anything else -- a refusal, a queued handle, a
    ``ClaimPoint`` -- passes through untouched. *proceed*, when given, is
    asked after the read: a False answer (the row was stopped while the
    read ran) re-enters nothing and returns None.
    """
    if not isinstance(first, MemoryReadPoint):
        return first
    reading = await _host_memory_reading_off_loop(first.min_gb)
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        # The re-entry asks the agent budget whether the floor is lifted.
        from kiro_crew.agent_budget import AGENT_BUDGET  # noqa: PLC0415 -- on only

        await AGENT_BUDGET.fresh_reading()
    if proceed is not None and not proceed():
        return None
    return self.spawn(**{**first.params, **reentry}, _memory_reading=reading)


def prepare_spawn(
    self: SubagentManager, task: str, **kwargs: Any
) -> "SubagentInfo | PreparedSpawn | MemoryReadPoint | None":
    """Run every policy gate of :meth:`spawn` and return the row to persist
    instead of starting anything. A refusal comes back as the same done
    ``SubagentInfo`` :meth:`spawn` would return; ``None`` is the legacy
    at-capacity answer. A spawn with no row to persist runs the whole gate
    here, and with ``_stop_before_memory_read`` stops at its memory read."""
    kwargs.pop("_from_queue", None)
    kwargs.pop("_store_accepted", None)
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        prepared = self._admission.spawn_impl(task, _prepare_only=True, **kwargs)
        assert not isinstance(prepared, ClaimPoint)  # never requested here
        return prepared
    from kiro_crew.agent_budget import admitting, person_child  # noqa: PLC0415 -- on only

    if kwargs.get("_person_child") is None:  # a first entry: latched as ``spawn`` does
        kwargs["_person_child"] = person_child(kwargs.get("parent_session_key", ""), self._sessions)
    # Every record this pass builds, a run it starts at once included, carries the latch.
    latch = bool(kwargs["_person_child"])
    prepared = admitting(latch, self._admission.spawn_impl, task, _prepare_only=True, **kwargs)
    assert not isinstance(prepared, ClaimPoint)  # never requested here
    return prepared


async def _check_agent_off_loop(
    self: SubagentManager,
    agent: str,
    cwd: str,
    *,
    app: str = "",
    execution_context: "Mapping[str, Any] | None" = None,
    prevalidated: bool = False,
    conversation_key: str = "",
) -> "AgentCheck | None":
    """The gate's two agent-directory checks for *agent*, on a worker thread.

    App ownership (when *app* is set) and ``_validate_agent`` in the cwd the
    run will use, keyed by their inputs so the gate uses the answer only for
    the same ``(agent, cwd, app)`` (``AgentCheck``). An explicit *cwd* is
    canonicalized here exactly as the gate resolves it (``validate_cwd``
    against the configured roots, then, for a continuation, its
    *conversation_key*'s own run directory), and the app is the one the gate
    settles on (the captured *execution_context*'s app wins over the caller's,
    as ``resolve_spawn_execution`` does), so the keys match. None when there is
    nothing to check, or when the cwd will be refused anyway."""
    if prevalidated:
        return None
    named = agent
    context = execution_context or {}
    selection_kind = str(context.get("selection_kind") or "")
    template_id = str(context.get("template_id") or "")
    if not named and not _inherited_member_agent(selection_kind, template_id):
        return None
    app = str(context.get("app") or "") or app
    pool_cwd = str(getattr(self._sessions, "_pool_cwd", "") or "")

    def _check() -> "AgentCheck | None":
        effective = pool_cwd
        if cwd:
            from kiro_crew.subagent_backend_guards import allowed_cwd_roots

            try:
                roots = allowed_cwd_roots(KiroCrewConfig.load())
            except Exception:
                roots = []  # the gate fails closed the same way
            resolved, err = validate_cwd(cwd, roots)
            if err and conversation_key:
                from kiro_crew.session_work_dir import conversation_run_dir

                resolved = conversation_run_dir(cwd, conversation_key)
            if not resolved:
                return None
            effective = resolved
        checked = named or _inherited_member_agent(selection_kind, template_id, effective)
        if not checked:
            return None
        owner_err = _validate_app_agent_ownership(checked, app) if app and named else ""
        return (
            checked,
            effective,
            app,
            owner_err or "",
            *_validate_agent(checked, effective),
        )

    return await asyncio.to_thread(_check)


async def spawn_async(self: SubagentManager, task: str, **kwargs: Any) -> SubagentInfo | None:
    """:meth:`spawn` for event-loop callers (``/api/spawn``).

    Write-before-ack with the write OFF the loop: the policy gates run
    first (``prepare_spawn``), the row is written on the store's dedicated
    writer thread (``TaskStore.run``), and only then does the sync
    ``spawn`` start the run with ``_store_accepted=True`` -- the SQLite
    lock wait never blocks the loop, and the caller is still acked only
    once the row exists. Without a durable store this is plain ``spawn``.

    The same holds for the run's folder. A start that ``spawn`` confirmed
    hands its ``state.json`` write to a worker thread (``_log_spawned``), and
    this call answers only once that write has landed and its outcome is on
    the record: the caller reads a seeded run, or ``memory_unavailable`` on
    ``info.error``.
    """
    info = await self._spawn_async_start(task, **kwargs)
    if info is not None:
        if getattr(info, "queued", False) is True and not info.done:
            from kiro_crew.dashboard import deny_override

            # The pump builds this member's real record when it starts it. Its senders
            # are carried whether or not it follows: a continuation of it runs their words.
            follows = deny_override.SPAWN_FOLLOWS_CHAT_MODE.get()
            if follows or deny_override.SPAWN_SENDERS.get():
                self.carry_spawn_follows(
                    info.id, deny_override.SPAWN_DASHBOARD_STATE.get(), follows=follows
                )
        await self._await_spawn_record(info)
    return info


async def _spawn_async_start(
    self: SubagentManager, task: str, **kwargs: Any
) -> SubagentInfo | None:
    """:func:`spawn_async` up to the started (or queued, or refused) run."""
    # Snapshot loop-owned policy inputs before reading a missing durable
    # carrier. The admission gate below still runs on-loop after the await.
    if (
        not isinstance(task, str)
        or not task.strip()
        or getattr(self._sessions, "admission_closed", False) is True
    ):
        return self.spawn(task, **kwargs)
    if kwargs.get("_parent_project_dirs") is None:
        # The parent's project scope, read before the first await (dict reads
        # only), so the policy reads below and the queued row all use the scope
        # the parent had when it asked, even if its session ends meanwhile.
        kwargs["_parent_project_dirs"] = list(
            parent_project_dirs(str(kwargs.get("parent_session_key") or ""))
        )
    if kwargs.get("_execution_context") is None:
        from kiro_crew.execution_context import read_session_execution
        from kiro_crew.subagent_persistence import read_run_execution

        parent = str(kwargs.get("parent_session_key") or "")
        conversation = str(kwargs.get("conversation_key") or "")
        mode = kwargs.get("_memory_mode")
        inherited = None
        try:
            if mode is None:
                resolver = self._memory_mode_for_session
                mode = resolver(parent) if resolver is not None else "persistent"
            if not isinstance(mode, str) or mode not in {
                "persistent",
                "incognito",
                "temporary",
            }:
                raise ValueError("unknown memory mode")
            if parent and not kwargs.get("agent") and not conversation:
                inherited = self._sessions.get_agent_selection(parent)
            record_id = (conversation or parent).removeprefix("subagent:")
            live = (
                self._agents.get(record_id)
                if (conversation or parent).startswith("subagent:")
                else None
            )
            record = live.execution_context if live is not None else None
            if record is None:
                record = (
                    await asyncio.to_thread(read_run_execution, record_id)
                    if conversation
                    else await asyncio.to_thread(read_session_execution, parent)
                )
            if kwargs.get("_parent_spawn_policy") is None and not conversation:
                # The PARENT record is in hand: its template names the spec
                # whose ``availableAgents`` the gate honours, so the
                # declaration is read here, off-loop, without a second
                # record read.
                template = record.template_id if record is not None else ""
                kwargs["_parent_spawn_policy"] = (
                    await asyncio.to_thread(
                        parent_template_spawn_policy,
                        parent,
                        template,
                        kwargs.get("_parent_project_dirs"),
                    )
                    if template
                    else (template, (), ())
                )
            kwargs["agent"], execution = self._admission.resolve_spawn_agent(
                parent_session_key=parent,
                conversation_key=conversation,
                agent=kwargs.get("agent", ""),
                memory_store=kwargs.get("memory_store", ""),
                app=kwargs.get("app", ""),
                crew=kwargs.get("crew", ""),
                target_member=kwargs.get("target_member"),
                _memory_mode=mode,
                _record=record,
                _inherited_selection=inherited,
            )
            kwargs["_execution_context"] = execution.to_record()
            kwargs["_memory_mode"] = execution.memory_mode
        except (OSError, ValueError) as exc:
            batch_id = str(kwargs.get("batch_id") or "")
            batch_total = max(0, int(kwargs.get("batch_total") or 0))
            error = f"memory_unavailable: {exc}"
            if batch_id and not kwargs.get("_from_queue") and not kwargs.get("_store_accepted"):
                owner = (str(kwargs.get("app") or ""), parent)
                recorded_owner = self._batch_owner.get(batch_id, owner)
                if recorded_owner != owner and (
                    owner[0] or (recorded_owner is not None and recorded_owner[0])
                ):
                    try:
                        sel().log_tool_invocation(
                            session_key=parent,
                            source="subagent",
                            tool_name="spawn_run",
                            outcome="rejected_batch_owner",
                            metadata={"agent": str(kwargs.get("agent") or "")},
                        )
                    except Exception:
                        logger.debug("SEL audit failed for batch-owner rejection", exc_info=True)
                    # As at the gate, this refusal belongs to no batch. Do not
                    # count it or announce its task into another owner's wave.
                    batch_id, batch_total = "", 0
                    error = "spawn refused: batch belongs to another app or session"
                else:
                    submitted = self._batch_submitted.setdefault(batch_id, [0, batch_total])
                    submitted[0] += 1
                    self._batch_progress_ts[batch_id] = time.monotonic()
                    if self._batch_owner.setdefault(batch_id, owner) != owner:
                        self._batch_owner[batch_id] = None
            return self._announce_rejection(
                SubagentInfo(
                    id=kwargs.get("_preassigned_id") or self._mint_agent_id(),
                    task=_redact(task),
                    parent_session_key=parent,
                    agent=str(kwargs.get("agent") or ""),
                    memory_mode=mode if isinstance(mode, str) else "persistent",
                    done=True,
                    error=error,
                    batch_id=batch_id,
                    batch_total=batch_total,
                )
            )
    if kwargs.get("_parent_spawn_policy") is None and not kwargs.get("_store_accepted"):
        # A caller that supplied the execution (``/api/spawn`` hands the
        # policy along with it; a continuation or retry does not): the
        # parent's declaration is read OFF the loop here, like the record
        # above, so the gate below consumes it without a directory scan.
        kwargs["_parent_spawn_policy"] = await asyncio.to_thread(
            parent_spawn_policy,
            str(kwargs.get("parent_session_key") or ""),
            kwargs.get("_parent_project_dirs"),
        )
    if kwargs.get("_parent_held_spawn") is None:
        from kiro_crew.subagent_backend_guards import spawn_holds

        # The moved Bot's held sub-agent limits and the guards the run's backend may
        # run without, read off the loop like the declaration above, so the gate
        # never reads them on the loop.
        parent = str(kwargs.get("parent_session_key") or "")
        kwargs["_parent_held_spawn"] = await asyncio.to_thread(
            spawn_holds, self, parent, "", kwargs
        )
    if kwargs.get("_agent_check") is None:
        # The agent-directory scan, off the loop: the gate consumes this
        # answer instead of walking the directory on the loop itself.
        kwargs["_agent_check"] = await self._check_agent_off_loop(
            str(kwargs.get("agent") or ""),
            str(kwargs.get("cwd") or ""),
            app=str(kwargs.get("app") or ""),
            execution_context=kwargs.get("_execution_context"),
            prevalidated=bool(kwargs.get("_agent_prevalidated")),
            conversation_key=str(kwargs.get("conversation_key") or ""),
        )
    conversation = str(kwargs.get("conversation_key") or "")
    from kiro_crew.dashboard.deny_override import SPAWN_APPROVE_FOR_ME

    if conversation and SPAWN_APPROVE_FOR_ME.get():
        from kiro_crew.subagent_manager.turn_session import _founding_session

        # The asker's approve-for-me never reaches a conversation that another session
        # started, or one whose starter is not known. Read before the start's own card is
        # decided; the caller's ``spawn_mode`` ends what is set here.
        founder = await asyncio.to_thread(_founding_session, conversation)
        if founder != str(kwargs.get("parent_session_key") or ""):
            SPAWN_APPROVE_FOR_ME.set(False)
    if kwargs.get("_first_run_key") is None and kwargs.get("cwd") and conversation:
        from kiro_crew.session_work_dir import first_run_key

        # The run records a follow-up's run directory is derived from
        # (``conversation_run_dir``), read off the loop for the gate below.
        kwargs["_first_run_key"] = await asyncio.to_thread(first_run_key, conversation)
    # The memory read's re-entry re-runs the policy gates and the agent
    # check; the parent's declaration and the agent answer read off the
    # loop above are handed to it too, so neither scans the agents
    # directory on the loop.
    # Neither pass registers a nested child synchronously: that walks the
    # store's ledger on the loop. It is awaited below, off-loop, as the
    # durable path does (taskq.waits, W3).
    policy = {
        "_parent_spawn_policy": kwargs.get("_parent_spawn_policy"),
        "_parent_held_spawn": kwargs.get("_parent_held_spawn"),
        "_agent_check": kwargs.get("_agent_check"),
        "_first_run_key": kwargs.get("_first_run_key"),
        "_child_registration": False,
    }
    prepared: Any = (
        self.spawn(task, **kwargs, _stop_before_memory_read=True, _child_registration=False)
        if self._admission.taskq_store() is None
        else self.prepare_spawn(
            task, **kwargs, _stop_before_memory_read=True, _child_registration=False
        )
    )
    if not isinstance(prepared, PreparedSpawn):
        # No row to write: the task queue is off, the spawn was refused, or
        # it is non-persistent and ran the whole gate in the prepare pass,
        # stopping at its memory read.
        result: SubagentInfo | None = await self._spawn_after_memory_read(prepared, **policy)
        if result is not None and not result.done:
            # Started or queued under a parent blocked in spawn_sub_agents:
            # the parent yields its slot, with the store I/O off the loop.
            await self._admission.taskq_child_registered_async(result)
        return result
    # From the moment the row exists until this call has claimed or
    # windowed it, the pump's refill must not pick it up: the awaits below
    # are where a concurrent drain could otherwise start it twice.
    admitting: set[str] = self.__dict__.setdefault("_admitting_ids", set())
    admitting.add(prepared.agent_id)
    outcome: SubagentInfo | None = None
    try:
        outcome = await self._spawn_async_accepted(task, prepared, **kwargs)
        return outcome
    finally:
        try:
            # A pressure defer posted on the way out must be ON the row
            # before the pump may refill it, or the next pass re-runs the
            # gate on a row whose ``next_run_at`` is not set yet. Shielded:
            # a cancel of this call must not cancel that write too, or the
            # row stays QUEUED with no ``next_run_at`` for good. A cancel
            # ends this wait at once, but the write is already queued on the
            # store's writer thread (posted by the call that deferred), ahead
            # of every refill read the release below lets through.
            await asyncio.shield(self._admission.await_pending_defer(prepared.agent_id))
        finally:
            # Whatever ended the wait, a cancel included: a row left marked
            # here is skipped by the refill, Stop all and the chip forever.
            waiting = prepared.agent_id in self._admitting_waiting
            admitting.discard(prepared.agent_id)
            self._admitting_waiting.discard(prepared.agent_id)
            if waiting or outcome is None:
                # The row may still wait, and every pump pass during this
                # call left it out: the slot one of them would have given
                # it may be free already, with nothing left to ask again.
                self._drain_queue()


async def _spawn_async_accepted(
    self: SubagentManager, task: str, prepared: PreparedSpawn, **kwargs: Any
) -> SubagentInfo | None:
    store = self._admission.taskq_store()
    assert store is not None
    store_err = await store.run(self._admission.taskq_accept_record, prepared.record)
    if store_err:
        sel().log_tool_invocation(
            session_key=str(kwargs.get("parent_session_key") or ""),
            source="subagent",
            tool_name="spawn_run",
            outcome="refused_task_store",
            metadata={"error": str(store_err)[:200], "subagent_id": prepared.agent_id},
        )
        return self._announce_rejection(
            SubagentInfo(
                id=prepared.agent_id,
                task=redact_credentials(redact_exfiltration_urls(task)[0])[0],
                agent=str(kwargs.get("agent") or ""),
                parent_session_key=str(kwargs.get("parent_session_key") or ""),
                done=True,
                error=f"spawn refused: task store unavailable ({store_err})",
                error_code=self._admission.TASK_STORE_UNAVAILABLE_CODE,
                batch_id=str(kwargs.get("batch_id") or ""),
                batch_total=max(0, int(kwargs.get("batch_total") or 0)),
            )
        )
    params = dict(prepared.params)
    params.pop("_preassigned_id", None)
    # No store I/O on the loop from here on: the window decision and the
    # claim run on the writer thread; the sync re-entry only registers.
    await self._admission.ensure_coordinator_async()
    window_hint = await self._admission.taskq_should_window_async(prepared.agent_id)
    common: dict[str, Any] = dict(
        _preassigned_id=prepared.agent_id,
        _store_accepted=True,
        _window_hint=window_hint,
        _child_registration=False,  # the W3 branch runs awaited, below
        _agent_check=kwargs.get("_agent_check"),
        _first_run_key=kwargs.get("_first_run_key"),
        _parent_held_spawn=kwargs.get("_parent_held_spawn"),
    )
    # The read's re-entry re-runs the policy gates on this committed row
    # (a refusal there fails it); the parent's declaration ``spawn_async``
    # read off the loop is handed along so the allowlist vet does not
    # scan the agents directory on the loop.
    first: Any = await self._spawn_after_memory_read(
        self.spawn(**params, **common, _stop_before_claim=True, _stop_before_memory_read=True),
        **common,
        _stop_before_claim=True,
        _parent_spawn_policy=kwargs.get("_parent_spawn_policy"),
    )
    if not isinstance(first, ClaimPoint):
        if first is not None and first.queued and not first.done:
            # The gate queued the row this call still holds (deferred, or
            # behind the cap): the chip counts it from here on, while the
            # refill still leaves it to this call. Marked before any await,
            # so the read the verdict's depth request makes, a loop step
            # later, already sees it.
            self._admitting_waiting.add(prepared.agent_id)
            await self._admission.taskq_child_registered_async(first)
        return first
    # The slot is reserved (ClaimPoint); the claim is awaited off-loop and
    # the re-entry consumes the reservation or releases it.
    result = await self._admission.claim_and_start(
        first,
        lambda claimed: self.spawn(**params, **common, _claimed=claimed),
        stop_params={**params, **common},
    )
    if result is not None and result.queued and not result.done:
        # The claim did not take the row and the gate queued it again.
        self._admitting_waiting.add(prepared.agent_id)
    if result is not None and not result.done and result.id in self._agents:
        # Nested child of a parent blocked in spawn_sub_agents: the parent
        # yields its slot (taskq.waits, W3) with the store I/O off-loop.
        await self._admission.taskq_child_registered_async(result)
    return result


async def _safe_announce(self: SubagentManager, info: SubagentInfo) -> None:
    return await self._admission._safe_announce_impl(info)


def _announce_rejection(self: SubagentManager, info: SubagentInfo) -> SubagentInfo:
    return self._admission._announce_rejection_impl(info)


def _should_stagger_queue(
    self: SubagentManager, now: float, *, shared: bool = False
) -> tuple[bool, bool]:
    return self._admission._should_stagger_queue_impl(now, shared=shared)


def _memory_pressure_hold(self: SubagentManager, *, floor_gb: float | None = None) -> int | None:
    return self._admission._memory_pressure_hold_impl(floor_gb=floor_gb)


def memory_pressure_hold_active(self: SubagentManager) -> bool:
    """Whether the macOS kernel memory-pressure hold applies right now.

    For a speculative caller (the eager-spawn admission) that must not take
    the memory held starts wait for.
    """
    return self._memory_pressure_hold() is not None


def _memory_pressure_holds(
    self: SubagentManager,
    agent_id: str,
    level: int,
    *,
    parent_session_key: str = "",
    batch_id: str = "",
    available_gb: float | None = None,
    relabel: bool = False,
    commit_expiry: bool = True,
) -> str:
    return self._admission._memory_pressure_holds_impl(
        agent_id,
        level,
        parent_session_key=parent_session_key,
        batch_id=batch_id,
        available_gb=available_gb,
        relabel=relabel,
        commit_expiry=commit_expiry,
    )


def _pressure_lane_started(
    self: SubagentManager, parent_session_key: str, started_at: float
) -> None:
    self._admission._pressure_lane_started_impl(parent_session_key, started_at)


def _forget_pressure_clock(self: SubagentManager, agent_id: str) -> None:
    self._admission._forget_pressure_clock_impl(agent_id)


def carry_spawn_attempt(self: SubagentManager, agent_id: str, token: Any) -> None:
    """Hand the parent turn attempt that spawned a queued member to its real record.

    ``POST /api/spawn`` gets back a stand-in record for a member the admission
    gate queued (a stagger, capacity or memory wait); the pump builds the real
    one, with the same id, when the member starts. A member already started gets
    the attempt on its live record at once; otherwise it is kept in memory, by
    id, until the start takes it (``_take_spawn_attempt``) or the row ends
    unstarted (``_forget_pending_start``). Bounded to
    ``_QUEUED_SPAWN_ATTEMPT_LIMIT``, oldest dropped first: a dropped member holds
    nothing, so its completion is delivered.
    """
    live = self._agents.get(agent_id)
    if live is not None:
        if getattr(live, "_spawned_under", None) is None:
            live._spawned_under = token
        return
    carried = self.__dict__.setdefault("_queued_spawn_attempts", {})
    carried.pop(agent_id, None)
    carried[agent_id] = token
    while len(carried) > _QUEUED_SPAWN_ATTEMPT_LIMIT:
        del carried[next(iter(carried))]


def _take_spawn_attempt(self: SubagentManager, agent_id: str) -> Any:
    """The spawning attempt carried for ``agent_id``, removed; None when none is."""
    carried = self.__dict__.get("_queued_spawn_attempts")
    return carried.pop(agent_id, None) if carried else None


def carry_spawn_follows(
    self: SubagentManager, agent_id: str, state: Any, *, follows: bool = True
) -> None:
    """Keep, for a queued member, whether its spawn follows its chat's approval mode and
    who it rests on.

    :func:`spawn_async` calls it for a member the gate queued whose start *follows* the
    chat's mode (``deny_override.SPAWN_FOLLOWS_CHAT_MODE``) or names senders
    (``SPAWN_SENDERS``), so the run the pump starts later answers as one started at once
    does. *state* is the dashboard state the chat lives in, one per process. In memory,
    bounded like the attempts above; a dropped or forgotten member follows no mode.
    """
    if state is not None:
        self.spawn_dashboard_state = state
    from kiro_crew.dashboard.deny_override import (
        SPAWN_APPROVE_FOR_ME,
        SPAWN_ASKERS,
        SPAWN_SENDERS,
    )
    from kiro_crew.shared_crew.turn_sender import merge

    senders = SPAWN_SENDERS.get()
    approve_for_me = (SPAWN_APPROVE_FOR_ME.get() is True, SPAWN_ASKERS.get())
    live = self._agents.get(agent_id)
    if live is not None:
        if follows:
            live._deny_follows_chat_mode = True
            live._approve_for_me, live._approve_for_me_askers = approve_for_me
        # Merged: admission may already have named the conversation's earlier runs.
        live._spawn_senders = merge(getattr(live, "_spawn_senders", ()), senders)
        return
    for kept, value in (
        ("_queued_spawn_follows", follows),
        ("_queued_spawn_approve_for_me", approve_for_me),
        ("_queued_spawn_senders", senders),
    ):
        carried = self.__dict__.setdefault(kept, {})
        carried.pop(agent_id, None)
        carried[agent_id] = value
        while len(carried) > _QUEUED_SPAWN_ATTEMPT_LIMIT:
            del carried[next(iter(carried))]


def keep_queued_senders(self: SubagentManager, agent_id: str) -> None:
    """Keep who the spawn the gate is admitting now rests on
    (``deny_override.SPAWN_SENDERS``), none included, unless something is kept for it
    already: a member nothing is kept for at its drain is one a restart left
    (:func:`_take_spawn_senders`)."""
    from kiro_crew.dashboard.deny_override import SPAWN_SENDERS

    carried = self.__dict__.setdefault("_queued_spawn_senders", {})
    carried.setdefault(agent_id, SPAWN_SENDERS.get())
    while len(carried) > _QUEUED_SPAWN_ATTEMPT_LIMIT:
        del carried[next(iter(carried))]


def _take_spawn_follows(self: SubagentManager, agent_id: str, queued: bool) -> bool:
    """``SubagentInfo._deny_follows_chat_mode`` for a member starting now: what was carried
    for a *queued* one, False when nothing was; what the call starting any other says
    (``deny_override.SPAWN_FOLLOWS_CHAT_MODE``)."""
    if not queued:
        from kiro_crew.dashboard.deny_override import SPAWN_FOLLOWS_CHAT_MODE

        return SPAWN_FOLLOWS_CHAT_MODE.get()
    carried = self.__dict__.get("_queued_spawn_follows") or {}
    return carried.pop(agent_id, False)


def _take_spawn_approve_for_me(
    self: SubagentManager, agent_id: str, queued: bool, parent_session_key: str
) -> tuple[bool, tuple[str, ...] | None]:
    """``SubagentInfo._approve_for_me`` and ``_approve_for_me_askers`` for a member starting
    now, as :func:`_take_spawn_follows` reads its flag (``deny_override.SPAWN_APPROVE_FOR_ME``,
    ``SPAWN_ASKERS``). Whoever asked is named by the request, never read from the parent's key
    here: another run may hold that key by now."""
    if queued:
        carried = self.__dict__.get("_queued_spawn_approve_for_me") or {}
        follows, askers = carried.pop(agent_id, (False, None))
    else:
        from kiro_crew.dashboard.deny_override import SPAWN_APPROVE_FOR_ME, SPAWN_ASKERS

        follows, askers = SPAWN_APPROVE_FOR_ME.get() is True, SPAWN_ASKERS.get()
    if askers is None and not parent_session_key.startswith("subagent:"):
        askers = ()  # a chat asked: no run stands between
    return follows, askers


def _take_spawn_senders(
    self: SubagentManager,
    agent_id: str,
    queued: bool,
    conversation_key: str = "",
    parent_session_key: str = "",
) -> tuple[str, ...]:
    """``SubagentInfo._spawn_senders`` for a member starting now, as
    :func:`_take_spawn_follows` reads its flag (``deny_override.SPAWN_SENDERS``), and for
    a continuation everyone the conversation's earlier runs rested on: it runs their words
    again (``turn_sender.of_conversation``). A queued member this process kept nothing for
    (a restart) rests on words nobody here can name where a teammate may have written in
    the chat *parent_session_key*, its spawn tree's root session, or where that chat is
    not held here to read (``deny_override.teammate_may_have_written_in``); its
    conversation is not marked as born here, so a continuation reads the chat again."""
    from kiro_crew.shared_crew.turn_sender import UNNAMED, merge, of_conversation

    restored = False
    if not queued:
        from kiro_crew.dashboard.deny_override import SPAWN_SENDERS

        taken = SPAWN_SENDERS.get()
    else:
        carried = (self.__dict__.get("_queued_spawn_senders") or {}).pop(agent_id, None)
        restored = carried is None
        if restored:
            from kiro_crew.dashboard.deny_override import teammate_may_have_written_in

            state = getattr(self, "spawn_dashboard_state", None)
            carried = UNNAMED if teammate_may_have_written_in(state, parent_session_key) else ()
        taken = carried
    if not conversation_key and not (queued and restored):
        # A conversation that starts in this process: it holds all of it.
        born = self.__dict__.setdefault("_conversations_born", {})
        born[f"subagent:{agent_id}"] = True
        while len(born) > _QUEUED_SPAWN_ATTEMPT_LIMIT * 8:
            del born[next(iter(born))]
    kept = self.__dict__.get("_conversation_senders")
    return merge(taken, of_conversation(self._agents, conversation_key, kept))


def _forget_pending_start(self: SubagentManager, agent_id: str) -> None:
    """Drop what this process kept for a start that began or never will."""
    self._forget_pressure_clock(agent_id)
    for kept in (
        "_queued_spawn_attempts",
        "_queued_spawn_follows",
        "_queued_spawn_approve_for_me",
        "_queued_spawn_senders",
    ):
        carried = self.__dict__.get(kept)
        if carried:
            carried.pop(agent_id, None)
    self._floor_waits.pop(agent_id, None)
    self._held_approval_modes.pop(agent_id, None)
    self._floor_deferred_ids.discard(agent_id)
    self._admission.memory_wait_ended(agent_id)


def _drain_queue(self: SubagentManager) -> None:
    return self._admission._drain_queue_impl()


async def _admit_released_start(self: SubagentManager, info: SubagentInfo) -> str:
    return await self._admission._admit_released_start_impl(info)


def _release_admitted_start(self: SubagentManager) -> str:
    return self._admission._release_admitted_start_impl()


async def _drain_queue_async(self: SubagentManager) -> None:
    return await self._admission._drain_queue_async_impl()


async def _drain_queue_pass(self: SubagentManager) -> None:
    return await self._admission._drain_queue_pass_impl()


def _drain_queue_sync(
    self: SubagentManager,
    *,
    refill: Callable[..., int],
    dispatch: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    return self._admission._drain_queue_sync_impl(refill=refill, dispatch=dispatch)


async def _dispatch_async(self: SubagentManager, params: dict[str, Any]) -> SubagentInfo | None:
    return await self._admission._dispatch_async_impl(params)


def _after_dispatch(
    self: SubagentManager,
    params: dict[str, Any],
    drained: SubagentInfo | None,
    *,
    refill: Callable[..., int],
) -> None:
    return self._admission._after_dispatch_impl(params, drained, refill=refill)


async def _spawn_with_approval(
    self: SubagentManager, info: SubagentInfo, held: tuple[str, ...] = ()
) -> None:
    from kiro_crew.dashboard.deny_override import asking_for_run
    from kiro_crew.messaging import owner_grants

    # The approver reads the run it asks about.
    asks = asking_for_run(info, self.spawn_dashboard_state)
    with asks, owner_grants.asking_for(owner_grants.withheld_of(info)):
        return await self._admission._spawn_with_approval_impl(info, held)


def _log_spawned(self: SubagentManager, info: SubagentInfo) -> None:
    return self._admission._log_spawned_impl(info)


async def queued_run_async(self: SubagentManager, agent_id: str) -> "QueuedRun | None":
    """The accepted, not yet registered spawn *agent_id*, or None.

    For a reader that must not answer "not found" for a spawn the gate is
    holding (``GET /api/spawn/{id}`` and its ownership check). None also
    for a registered id: :meth:`get` answers that one.
    """
    return await self._admission.taskq_queued_run_async(agent_id)


async def queued_runs_async(
    self: SubagentManager, parent_session_key: str | None = None, *, app: str | None = None
) -> "QueuedRunListing":
    """Every accepted spawn with no registered run, for one parent or all.

    The rows :attr:`all_agents` cannot list: gate-deferred rows, rows
    waiting for a slot, claimed unregistered rows and window entries
    (``GET /api/spawn?queued=1``). A bounded page: ``partial`` says when it
    cannot be all of them.
    """
    return await self._admission.taskq_queued_runs_async(parent_session_key, app=app)
