"""How a run gets its session: shared or dedicated, priced, gated and, when late, adopted.

``_should_use_session_sharing_impl`` and ``_sharing_plan_impl`` decide whether a run shares
its parent's runtime (the AWS profile split helpers feed that decision),
``_ensure_dedicated_start_priced_impl`` reserves a dedicated process for a start admitted at
the shared price, ``_gate_wait_mark_impl`` and ``_gate_exit_reset_impl`` pause and resume
the start clock around a start-queue permit, ``_create_shared_session_impl`` creates the
session on the parent's runtime, ``_await_late_start_impl`` waits for a timed-out
``session/new`` to be adopted, ``_bind_shared_handle_impl`` binds a created handle as the
run's provider and ``_get_parent_runtime_impl`` finds the parent's runtime. New work on how
a run starts its session goes here.

A function here whose first parameter is ``self`` is a ``RunEventCoordinator`` member: the
class binds it under the same name in ``subagent_manager/run.py``. The ``*_impl`` ones are
rebound onto ``kiro_crew.subagent``'s globals by ``bind_component_globals``, so the names
they read unqualified are that module's, imported here for typing only; the others run on
this module's own globals.

The manager fields this module uses. Writes: ``_shared_tenants``. Reads: ``_admission``, ``_agents``,
``_bind_shared_handle``, ``_claim_prices``, ``_dedicated_topup_lock``, ``_fire_event``,
``_gate_exit_reset``, ``_gate_wait_mark``, ``_get_parent_runtime``, ``_learned_settled_gb``,
``_memory_pressure_hold``, ``_note_startup_progress``, ``_provider_label_of``,
``_running_count``, ``_sessions``, ``_shared_claims``, ``_shared_tenants``,
``_should_use_session_sharing``, ``_shutting_down``, ``_write_state_off_loop``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ..aws_project_profiles import ResolvedAwsProfile

if TYPE_CHECKING:
    import time
    from collections.abc import Callable

    from ..subagent import (
        _DEDICATED_TOPUP_POLL_SECS,
        _DEDICATED_TOPUP_WAIT_SECS,
        _EFFORT_PIN_REASON,
        DEFAULT_MODEL,
        MEMORY_CAUSE_READ_UNANSWERED,
        AcpRuntime,
        AcpSessionProvider,
        Any,
        KiroCrewConfig,
        LLMProvider,
        SubagentInfo,
        _apply_shared_start_model,
        _cost_bucket,
        _dedicated_start_price_gb,
        _host_memory_reading_off_loop,
        _kind_role_pins,
        _pinned_model_shares,
        _selection_kind,
        _SharingPlan,
        _spawn_memory_floor_and_cost,
        _startup_memory_reserve_gb,
        _subagent_default_effort,
        _subagent_default_model,
        logger,
        platform_compat,
        sel,
    )
    from .run import RunEventCoordinator


def _should_use_session_sharing_impl(self: RunEventCoordinator, info: SubagentInfo) -> bool:
    """Decide whether a subagent should use the shared-runtime path, its pins aside.

    All must hold: session_sharing config True; parent session exists and
    is ACP/kiro-backed (not CC); not a CC-specific spawn (allowed_tools/bare);
    no per-spawn backend; the host is not a codex process a subagent has left.
    A model or effort the run was started on is the sharing plan's question
    (:meth:`_sharing_plan_impl`), not this one's. The reason for a no is left
    on ``info._placement_reason`` for the run's placement log line.
    """
    info._placement_reason = ""
    # Member capability and native prompt documents are prepared at launch.
    if info._force_dedicated:
        info._placement_reason = "a retry asked for a dedicated process"
        return False
    if info.execution_context is not None and info.execution_context.member_id is not None:
        info._placement_reason = "a member run"
        return False
    try:
        from kiro_crew.config import load_memo

        cfg = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
        if not cfg.agent.session_sharing:
            info._placement_reason = "agent.session_sharing is off"
            return False
    except Exception:
        info._placement_reason = "config unreadable"
        return False
    if info.allowed_tools or info.bare:
        info._placement_reason = "allowed_tools or bare spawn"
        return False
    # The shared runtime is the parent's own process, on the parent's backend:
    # a run asked onto a backend of its own needs a process of its own.
    if info.backend is not None:
        info._placement_reason = "a per-spawn backend"
        return False
    if not info.parent_session_key:
        info._placement_reason = "no parent session"
        return False
    eligible = self._manager._sessions.is_session_sharing_eligible(info.parent_session_key)
    if eligible is not True:
        # Which check said no, when the session manager can name it.
        explain = getattr(self._manager._sessions, "session_sharing_refusal", None)
        said = explain(info.parent_session_key) if explain is not None else ""
        if not isinstance(said, str) or not said:
            said = "the parent session cannot share its runtime"
        info._placement_reason = said
        return eligible
    # Imported here: a rebound ``_impl`` resolves globals in ``kiro_crew.subagent``.
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX

    # codex starts an MCP fleet per session that ``session/close`` leaves running
    # (``acp/harness/codex.py``), so a codex process a subagent has left takes no new
    # one: the fleets left there stay bounded, and later runs get their own process.
    # The host is the runtime ``_create_shared_session`` would place the run on.
    host = self._manager._get_parent_runtime(info.parent_session_key) or getattr(
        self._manager._sessions, "_subagent_runtimes", {}
    ).get(info.parent_session_key)
    if (
        getattr(host, "acp_backend", None) == ACP_BACKEND_CODEX
        and getattr(host, "subagent_departed", False) is True
    ):
        info._placement_reason = "a codex parent process a sub-agent has left"
        return False
    masked = self._masked_host_refusal(info, host)
    if masked:
        info._placement_reason = masked
        return False
    # A close the host did not confirm may have left that session resident, so a
    # process holding one takes no new subagent: its memory is not what it reads.
    # A close still on the wire is a session on its way out, not one of those.
    # KAS is exempt: it disposes a closed session's MCP servers before it answers
    # and answers one process's closes in turn, so under load (64 sub-agents, 316
    # processes) a close outlives its 30 s bound while KAS still ends the session,
    # and the guard sent every later sub-agent to a process of its own.
    # Runtime fabric only: main shares the sub-agent whatever the process's closes.
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.kas_subagent_runs import settled_unconfirmed_teardowns

        on_kas = getattr(host, "acp_backend", None) == ACP_BACKEND_KAS
        if not on_kas and settled_unconfirmed_teardowns(host):
            return False
        # Main gives every sub-agent of a chat on a shared process its own. Here only one
        # the engine starts MCP servers for itself gets one (another chat's would be the
        # same process), or one the engine's joined tool list would show more tools. ``start_kwargs`` read the facts; a spawn being priced has none.
        from kiro_crew.fabric_session_verdict import rides_parent

        if not rides_parent(
            self._manager._sessions,
            info.parent_session_key,
            getattr(info, "_engine_native_facts", None),
        ):
            facts = getattr(info, "_engine_native_facts", None)
            info._placement_reason = (
                "the chat's engine would show it more tools up front than its own"
                if getattr(facts, "outgrows", False)
                else "the engine would start its MCP servers beside other chats"
            )
            return False
    return eligible


def _masked_host_refusal(self: RunEventCoordinator, info: SubagentInfo, host: Any) -> str:
    """Why the Windows harness mask keeps *info* off the shared host, ``""`` if it does not.

    The mask labels only the folders the host process was spawned with writable
    for its Low-integrity child (``launch.wrap_harness_session``), once, at spawn.
    A session opened later on that process in another folder cannot write there.
    Such a run takes a process of its own, whose spawn labels its cwd. An
    ``isolate`` run always does: admission prices it before its worktree exists,
    so deciding it by the worktree's place would price one process and start
    another. With no host started yet the run would open a companion, whose spawn
    folder is the data home's ``bg-runtime``, so it takes its own process too.
    Lexical: no filesystem read, so safe on the event loop.

    shortcut: a run with no ``cwd`` of its own keeps today's placement, because
    a dedicated start would move it from the pool workspace to a folder of its
    own; give such a run its pool workspace on a dedicated start if it needs one.
    """
    from kiro_crew.context_assembly.tool_names import windows_write_limit
    from kiro_crew.messaging.outbound_files import lexically_within

    if not info.cwd:
        return ""
    if host is None:
        provider = self._manager._sessions.get_provider(info.parent_session_key)
        client = getattr(provider, "client", None) or getattr(provider, "_client", None)
        backend = getattr(client, "backend", None)
        if isinstance(backend, str) and windows_write_limit(backend):
            return "a masked Windows parent with no process started to share"
        return ""
    backend = getattr(host, "acp_backend", None)
    if not isinstance(backend, str) or not windows_write_limit(backend):
        return ""
    if getattr(host, "_sandbox_wrapped_by_crew", False) is not True:
        return ""
    if info.isolate:
        return "an isolate run under a masked Windows parent"
    writable = getattr(host, "_spawn_write_dirs", ())
    if isinstance(writable, tuple) and any(
        lexically_within(info.cwd, root) for root in writable if isinstance(root, str) and root
    ):
        return ""
    return "a cwd the parent's masked Windows process cannot write"


#: Most sub-agents of one parent placed on its KAS process at once; the next one
#: takes a process of its own. Bounds what one runaway fan-out can load onto the
#: one process that also serves the parent chat.
KAS_SHARED_CHILDREN_PER_PARENT = 8


def _kas_shared_slot_taken(self: RunEventCoordinator, info: SubagentInfo) -> bool:
    """Reserve *info* a place on its KAS parent's process, or answer that none is left.

    One KAS process also serves the parent chat, so a fan-out past
    ``KAS_SHARED_CHILDREN_PER_PARENT`` takes processes of its own rather than
    loading every child onto it. Counted and reserved with no await in between,
    so starts racing on one event loop cannot both take the last place: a child
    counts from this reservation (``_shared_slot_reserved``), before its session
    exists, until it is done or falls back to a dedicated process. Returns True
    when the cap is reached, False after reserving (or on a parent that is not KAS).
    """
    left = self._kas_shared_places_left(info, admitted=False)
    if left is None:
        return False
    if left <= 0:
        return True
    info._shared_slot_reserved = True
    return False


def _kas_shared_places_left(
    self: RunEventCoordinator, info: SubagentInfo, *, admitted: bool
) -> int | None:
    """How many places on *info*'s KAS parent's process its live siblings leave free.

    None when the parent's runtime is not KAS, which has no per-parent bound. A
    sibling holds a place while it shares the runtime or has reserved a place on
    it (``_kas_shared_slot_taken``); with *admitted*, also while admission has
    let it in as a shared start that has not yet placed itself
    (``_admitted_shared``, or a pending claim in ``_shared_claims``), so a burst
    admitted in one pass is counted before any of its runs reserves.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    host = self._manager._get_parent_runtime(info.parent_session_key) or getattr(
        self._manager._sessions, "_subagent_runtimes", {}
    ).get(info.parent_session_key)
    if getattr(host, "acp_backend", None) == ACP_BACKEND_KAS:
        # A claim admitted shared and not yet registered has no row to flag.
        pending = (
            sum(
                1
                for run_id, parent in self._manager._shared_claims.items()
                if run_id != info.id and parent == info.parent_session_key
            )
            if admitted
            else 0
        )
        return (
            KAS_SHARED_CHILDREN_PER_PARENT
            - pending
            - sum(
                1
                for other in list(self._manager._agents.values())
                if other.id != info.id
                and other.parent_session_key == info.parent_session_key
                and (
                    other._session_sharing
                    or getattr(other, "_shared_slot_reserved", False)
                    or (admitted and getattr(other, "_admitted_shared", False))
                )
                and not other.done
            )
        )
    return None


def _sharing_plan_impl(
    self: RunEventCoordinator,
    info: SubagentInfo,
    *,
    cfg: Any,
    child_aws_profile: ResolvedAwsProfile | None = None,
    start_backend: str | None = None,
    effort_dropped: bool = False,
) -> _SharingPlan:
    """Decide how *info* will start: the ONE decision behind both callers.

    ``_run_inner`` takes the shared-runtime arm exactly when ``shared`` is
    True, and the admission gate prices the start from the same answer, so
    the price can never follow a copy of the rule that drifted. Shared needs
    template execution, no ``keep`` (a kept or continued run owns its
    process), :meth:`_should_use_session_sharing_impl`, and no per-spawn or
    per-role reasoning-effort pin: an effort cannot be applied to the
    parent's already-started runtime, so it forces the dedicated process
    where the override reaches the provider factory. With *effort_dropped*
    (``_dedicated_start_drops_effort``, which reads files, so the caller
    resolves it off the loop) that process would drop the level, so the
    effort pins nothing; ``eff_effort`` stays as requested. A model (per-spawn,
    per-role or routed) shares only where :func:`_pinned_model_shares` says
    the parent's runtime can put one session on it; the shared session is
    then put on it by ``_bind_shared_handle_impl``. An unpinned KAS start
    also needs no configured session effort: only its dedicated factory can
    apply that effort. *cfg* is a config the caller already loaded.

    A run whose ``cwd`` binds another AWS profile (``aws.project_profiles``)
    than the binding set on the parent also takes the dedicated arm, where
    the spawn sets the run's own profile: the shared arm would run it with
    the parent's. Resolving that binding reads the filesystem, so it is never
    done here: the run resolves it off the event loop and passes it as
    *child_aws_profile*. Without it -- the admission probe -- a split that is
    possible at all (a binding in the map, or one on the parent) is read as
    dedicated, the price the run may need. The run and receipt resolve
    *start_backend* from the admitted execution off-loop. The admission probe
    leaves it ``None``; it then keeps the plain role model rather than judging a
    kind's model against the gateway default. Only a real ``True`` from the
    session manager's answers rules sharing out, so a double that cannot answer
    them keeps the decision above.
    """
    kind = _selection_kind(info)
    # A spawn that names a kind of work takes that kind's role pins
    # (``subagent_<kind>``) over the plain sub-agent ones, field by field, and
    # they are pins like any other from here on. A kind's model is judged only
    # against the admitted run's resolved start backend.
    kind_model, kind_effort = _kind_role_pins(cfg, info.task_kind, start_backend)
    if start_backend is None:
        kind_model = ""
    eff_model = info.model or kind_model or _subagent_default_model(cfg) or info.routed_model
    eff_effort = info.reasoning_effort or kind_effort or _subagent_default_effort(cfg)
    effort_pin = bool(eff_effort) and not effort_dropped
    # Not coerced: the eligibility answer is passed through as the run has
    # always read it, and admission prices a start shared only on a real
    # ``True``, so an answer it cannot trust is priced dedicated.
    shared = (
        kind == "template"
        and not info.keep
        and not effort_pin
        and self._manager._should_use_session_sharing(info)
    )
    if kind != "template":
        reason = f"a {kind} run"
    elif info.keep:
        reason = "a kept or continued run"
    elif effort_pin:
        reason = _EFFORT_PIN_REASON
    elif not shared:
        reason = getattr(info, "_placement_reason", "") or "not eligible"
    else:
        reason = ""
    if shared and eff_model:
        shared = _pinned_model_shares(self._manager._sessions, info, cfg)
        reason = "" if shared else "a model pin the parent's runtime cannot take"
    if shared and self._aws_profile_rules_out_sharing(info, child_aws_profile):
        shared = False
        reason = "another AWS profile than the parent's"
    if shared and not eff_model:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

        try:
            host = self._manager._get_parent_runtime(info.parent_session_key) or getattr(
                self._manager._sessions, "_subagent_runtimes", {}
            ).get(info.parent_session_key)
            if getattr(host, "acp_backend", None) == ACP_BACKEND_KAS:
                template = info.agent or getattr(info.execution_context, "template_id", "")
                shared = cfg.resolve_session_effort(template or None, "") == ""
                reason = "" if shared else "a configured session effort on KAS"
        except Exception:
            shared = False
            reason = "the parent's runtime unreadable"
    from kiro_crew.edition_locks import runtime_fabric_on

    capped = True  # main's bound of 8; the runtime fabric may lift it
    if shared and runtime_fabric_on():
        from kiro_crew.agent_sdk.kas_subagent_runs import parent_places_capped

        capped = parent_places_capped()
    if shared and capped:
        # Admission reads this plan before any run of a burst reserves its place,
        # so the siblings it already let in count: past the bound the start is
        # dedicated, priced and spaced as one.
        left = self._kas_shared_places_left(info, admitted=True)
        if left is not None and left <= 0:
            shared = False
            reason = "the KAS parent's process is full"
    return _SharingPlan(eff_model, eff_effort, shared, reason)


def _aws_profile_rules_out_sharing(
    self: RunEventCoordinator,
    info: SubagentInfo,
    child_aws_profile: ResolvedAwsProfile | None,
) -> bool:
    """Whether *info*'s AWS profile binding alone keeps it off the shared arm.

    The plan's AWS term (:func:`_sharing_plan_impl`): a split must be possible,
    and then an unresolved binding, or one the session manager says differs
    from the parent's, rules sharing out.
    """
    if not self._aws_profile_split_possible(info):
        return False
    if child_aws_profile is None:
        return True
    differs = getattr(self._manager._sessions, "aws_profile_differs_from_parent", None)
    return differs is not None and differs(info.parent_session_key, child_aws_profile.name) is True


def _aws_profile_split_possible(self: RunEventCoordinator, info: SubagentInfo) -> bool:
    """Whether *info* could bind another AWS profile than its parent; reads no path."""
    possible = getattr(self._manager._sessions, "aws_profile_split_possible", None)
    return possible is not None and possible(info.parent_session_key) is True


async def _resolve_child_aws_profile(
    self: RunEventCoordinator, info: SubagentInfo
) -> ResolvedAwsProfile | None:
    """*info*'s own ``aws.project_profiles`` binding, resolved off the event loop.

    ``realpath`` over every mapped directory: one on a mount that stops
    answering stalls this run's thread, not the gateway's loop. ``None`` when
    no split is possible, so a run with no binding anywhere takes no thread hop.
    """
    if not self._aws_profile_split_possible(info):
        return None
    resolve = getattr(self._manager._sessions, "project_aws_profile", None)
    if resolve is None:
        return None
    name = await asyncio.to_thread(resolve, info.cwd)
    return ResolvedAwsProfile(name if isinstance(name, str) else None)


async def _ensure_dedicated_start_priced_impl(
    self: RunEventCoordinator, info: SubagentInfo
) -> None:
    """Reserve a dedicated process for a start admitted at the shared price.

    Admission reserved the shared price (:func:`_shared_start_price_gb`) for
    a start predicted to share its parent's runtime. When the start takes the
    dedicated arm instead -- the shared runtime was unavailable, or the
    decision changed while the row waited -- the process it is about to
    launch costs the dedicated projection, which nobody reserved. Raise the
    row's price first, so every later admission charges it, then re-check
    the floor with this row at that price. Below the floor the start waits
    here with its start clock frozen (it holds its slot, so it is still
    counted), one such start at a time so waiters do not each count the
    others and all hold, for at most ``_DEDICATED_TOPUP_WAIT_SECS``; past
    that it starts anyway and says so. A root start also waits here while the
    macOS kernel memory-pressure hold applies (subagent.md, *macOS: the
    kernel memory-pressure hold*), under the same bound: it is an admitted
    run already starting, not a held start, so it is not ended. A capacity verdict
    never fails a run that was admitted. A row not admitted at the shared
    price returns at once;
    the flag that marks it clears only once the check passed or the wait ran
    out, so a cancel during the wait leaves the respawn to re-check.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.agent_budget import AGENT_BUDGET
        from kiro_crew.subagent_manager.admission.start_backend import dedicated_on_own_engine

        def paused(waiting: bool) -> None:  # a wait in the budget's line stops the clock
            if waiting:
                return self._manager._gate_wait_mark(info)()
            self._manager._gate_exit_reset(info)(0.0)

        # Bounded as the top-up below: a run already admitted is never ended for room.
        # A start on a KAS engine of its own weighs that engine's three slots.
        key = info.conversation_key or f"subagent:{info.id}"
        own = dedicated_on_own_engine(info)
        await AGENT_BUDGET.weigh_whole(key, paused, _DEDICATED_TOPUP_WAIT_SECS, own_engine=own)
    if not info._start_priced_shared:
        return
    floor, cost = _spawn_memory_floor_and_cost()
    settled = self._manager._learned_settled_gb
    info._start_price_gb = _dedicated_start_price_gb(
        cost,
        settled,
        _cost_bucket(info.agent, info.execution_context, remote=bool(info._remote_workspace)),
    )
    if floor <= 0:
        info._start_priced_shared = False
        return
    started = time.monotonic()
    deadline = started + _DEDICATED_TOPUP_WAIT_SECS
    self._manager._gate_wait_mark(info)()
    lock = self._manager._dedicated_topup_lock
    held = False
    try:
        info._topup_waiting = True
        try:
            await asyncio.wait_for(lock.acquire(), timeout=_DEDICATED_TOPUP_WAIT_SECS)
            held = True
        except asyncio.TimeoutError:
            pass
        info._topup_waiting = False

        def _need() -> float:
            # Rows still waiting for their turn have launched nothing; each
            # is counted once it holds the turn, against what went first.
            rows = list(self._manager._agents.values())
            queued_behind = sum(a._topup_waiting and not a._slot_released for a in rows)
            return floor + _startup_memory_reserve_gb(
                [a for a in rows if not a._topup_waiting],
                running_count=self._manager._running_count - queued_behind,
                cost_gb=cost,
                next_start_gb=0.0,
                settled_gb=settled,
                claim_prices=[price for price, _ in self._manager._claim_prices.values()],
            )

        # A nested child is never held by the kernel pressure hold; this row
        # itself does not count as a runtime of ours while it waits, since it
        # is still flagged shared-priced.
        root = not self._manager._admission.entry_is_child(
            {"parent_session_key": info.parent_session_key}
        )
        while True:
            asked = _need()
            avail, cause = await _host_memory_reading_off_loop(asked)
            # A read that never answered measured nothing: unknown, so it
            # keeps waiting, as the gate does. It is never the reader's
            # "unmeasurable" -1 (that fails open) and never re-read on the loop.
            unanswered = cause == MEMORY_CAUSE_READ_UNANSWERED
            # Decided here, on the loop, against what the reserve owes NOW:
            # other rows may have started or settled while the read ran.
            need = max(asked, _need())
            hold = self._manager._admission.pressure_for  # judged for the run's backend
            pressure = hold({}, info.execution_context, info.backend, floor) if root else None
            # -1 is the reader's "unmeasurable": fail open, as the gate does.
            fits = not unanswered and (avail < 0 or avail >= need)
            if fits and pressure is None:
                info._start_priced_shared = False
                break
            if time.monotonic() >= deadline and fits:
                waited = time.monotonic() - started
                logger.warning(
                    "Subagent %s: starting a dedicated process under macOS memory "
                    "pressure (%s); waited %.0fs",
                    info.id,
                    platform_compat.memory_pressure_name(pressure),
                    waited,
                )
                sel().log_tool_invocation(
                    session_key=info.parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="dedicated_start_under_memory_pressure",
                    metadata={
                        "memory_pressure_level": pressure,
                        "waited_secs": round(waited, 1),
                        "subagent_id": info.id,
                    },
                )
                info._start_priced_shared = False
                break
            if time.monotonic() >= deadline:
                waited = time.monotonic() - started
                logger.warning(
                    "Subagent %s: starting a dedicated process with %s, "
                    "below the %.2f GB its start needs; waited %.0fs",
                    info.id,
                    (
                        "memory headroom unknown (the host reading did not answer)"
                        if unanswered
                        else f"{avail:.2f} GB available"
                    ),
                    need,
                    waited,
                )
                sel().log_tool_invocation(
                    session_key=info.parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_run",
                    outcome="dedicated_start_below_floor",
                    metadata={
                        # No figure when nothing was read: -1 is not an amount.
                        **({"cause": cause} if unanswered else {"available_gb": avail}),
                        "min_gb": need,
                        "start_price_gb": info._start_price_gb,
                        "waited_secs": round(waited, 1),
                        "subagent_id": info.id,
                    },
                )
                info._start_priced_shared = False
                break
            await asyncio.sleep(
                min(_DEDICATED_TOPUP_POLL_SECS, max(0.0, deadline - time.monotonic()))
            )
    finally:
        info._topup_waiting = False
        if held:
            lock.release()
        # Resume the start clock: the wait was admission's cost, not this
        # start's -- including a cancel that lands mid-wait, so a respawn
        # never inherits a paused clock.
        self._manager._gate_exit_reset(info)(0.0)


def _gate_exit_reset_impl(self: RunEventCoordinator, info: SubagentInfo) -> "Callable[..., None]":
    """The ``on_gate_acquired`` callback for *info*'s start queues.

    A start's clock PAUSES while it waits for a permit and resumes when it gets
    one: the startup watchdog (:meth:`_is_startup_stalled`) measures from
    ``_exec_started`` minus ``_start_queue_wait_ms``, the time spent queued
    in total, so only real start work counts against the deadline and a start
    overtaken in a queue is not reaped for the wait. ONE definition for both
    start paths: the dedicated path (``_run_inner`` -> ``get_or_create`` ->
    ``AcpProvider``) fires it at all three start queues -- the cold-start
    semaphore, the spawn admission and the ``session/new`` gate -- and the
    shared path (``_create_shared_session``) at the ``session/new`` gate and,
    when it needs the parent's companion runtime, at that runtime's per-parent
    lock and its spawn's admission (never across the spawn's own work).
    :meth:`_gate_wait_mark_impl` marks queue ENTRY; between the two the
    watchdog reads the clock as paused. The paused total is itself bounded
    (``monitoring._START_QUEUE_MAX_SECS``), so a start parked behind holders
    no watchdog bounds still ends.
    """
    # Imported here: a rebound ``_impl`` resolves globals in ``kiro_crew.subagent``.
    from kiro_crew.start_priority import START_QUEUE_LOG_MIN_MS, START_QUEUE_SESSION_NEW

    def _on_gate_acquired(queue_wait_ms: float, queue: str = START_QUEUE_SESSION_NEW) -> None:
        now = time.time()
        mono = time.monotonic()
        # The pause is measured on the watchdog's own clock (``time.time()``,
        # from the mark), not on the queue's monotonic wait: the two disagree
        # by however long the host was suspended during the wait, and a laptop
        # that slept in a gate queue would have that sleep charged as start
        # time. The queue's own measurement is the log's, and the fallback for
        # a grant whose entry was never marked. The monotonic twin pairs with
        # ``_exec_started_mono`` the same way.
        marked = info._gate_wait_started
        marked_mono = info._gate_wait_started_mono
        info._gate_wait_started = None
        info._gate_wait_started_mono = None
        info.last_activity = now
        info._last_activity_mono = mono
        info._start_queue_wait_ms += (
            max(0.0, now - marked) * 1000.0 if marked is not None else float(queue_wait_ms)
        )
        info._start_queue_wait_mono_ms += (
            max(0.0, mono - marked_mono) * 1000.0
            if marked_mono is not None
            else float(queue_wait_ms)
        )
        if queue_wait_ms >= START_QUEUE_LOG_MIN_MS:
            logger.info(
                "Subagent %s: waited %.0fms at the %s queue (start clock paused; "
                "%.0fms queued in total)",
                info.id,
                queue_wait_ms,
                queue,
                info._start_queue_wait_ms,
            )

    return _on_gate_acquired


def _gate_wait_mark_impl(self: RunEventCoordinator, info: SubagentInfo) -> "Callable[..., None]":
    """The ``on_gate_queued`` callback for *info*'s start queues.

    Fires immediately before a wait for a start-queue permit begins. It stamps
    ``_gate_wait_started``, and while that is set the startup watchdog reads the
    start clock as paused at that moment: a run queued for a permit is not
    starting, and the queue's length is set by the starts ahead of it. Same ONE
    definition for both start paths as :meth:`_gate_exit_reset_impl`, which
    clears the mark and adds the wait to the paused total.
    """
    from kiro_crew.start_priority import START_QUEUE_SESSION_NEW

    def _on_gate_queued(queue: str = START_QUEUE_SESSION_NEW) -> None:
        info._gate_wait_started = time.time()
        info._gate_wait_started_mono = time.monotonic()

    return _on_gate_queued


async def _create_shared_session_impl(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    agent: str,
) -> "LLMProvider":
    """Create a subagent session on the parent's AcpRuntime.

    The parent session (provider=kiro) runs on an AcpRuntime via
    AcpSessionProvider. Subagents create additional sessions on that SAME
    runtime — one process hosts everything. Falls back to
    get_subagent_runtime() (companion runtime) if the parent doesn't use
    AcpSessionProvider. Marks info._session_sharing=True so cleanup calls
    provider.shutdown() instead of SessionManager.release/reset.
    """

    # The clock pauses at queue ENTRY (``_gate_wait_mark``) and resumes at
    # queue EXIT (``_gate_exit_reset``); the dedicated-process path in
    # ``_run_inner`` installs the same pair at every start queue.
    _on_gate_acquired = self._manager._gate_exit_reset(info)
    _on_gate_queued = self._manager._gate_wait_mark(info)
    runtime = self._manager._get_parent_runtime(info.parent_session_key)
    retiring = getattr(self._manager._sessions, "is_retiring", None)
    if runtime is not None and callable(retiring) and retiring(info.parent_session_key) is True:
        # Marked to restart on the current sign-in after this start was planned: its
        # process may hold the previous one, so the sub-agent takes the companion runtime.
        runtime = None
    if runtime is None:
        # Paused only while this start WAITS for the parent's companion
        # runtime: on the per-parent lock behind a sibling spawning it, and
        # at its own spawn's admission. Its own spawn work (kill of a dead
        # runtime, process spawn, ``initialize``) stays on the running clock,
        # which the deadline budgets, so a spawn that hangs is reaped.
        runtime = await self._manager._sessions.get_subagent_runtime(
            info.parent_session_key,
            on_gate_queued=_on_gate_queued,
            on_gate_acquired=_on_gate_acquired,
        )
    if runtime is None:
        raise RuntimeError("no shared runtime available for session sharing")
    shared_runtime: AcpRuntime = runtime

    cwd = info.cwd or str(getattr(self._manager._sessions, "_pool_cwd", ""))
    # Imported here: a rebound ``_impl`` resolves globals in ``kiro_crew.subagent``.
    from kiro_crew.agent_sdk.kas_default_model import serve_kiro_cli_default_model

    async def _serve_cli_default(handle: Any) -> None:
        # After the bind, which publishes ownership before any cancellable await.
        # A run's own pin was applied in the bind and is not overwritten.
        # KAS's agent projection carries no model, so apply Crew's agent/global
        # pin before falling back to kiro-cli's chat.defaultModel.
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.capabilities import capabilities_for
        from kiro_crew.agent_sdk.drivers.acp import apply_configured_model

        start_agent = agent or getattr(shared_runtime, "_agent", "") or None
        pin = info.requested_model if info.requested_model != DEFAULT_MODEL else ""
        if not pin and shared_runtime.acp_backend == ACP_BACKEND_KAS:
            try:
                pin = await asyncio.to_thread(
                    self._manager._sessions._cfg.acp_effective_model,
                    start_agent,
                    None,
                    namespace=capabilities_for(shared_runtime.acp_backend).model_id_namespace,
                )
                if pin and pin != DEFAULT_MODEL:
                    await apply_configured_model(handle, pin, backend=shared_runtime.acp_backend)
                    return
            except Exception:
                logger.warning(
                    "Subagent %s: could not apply model %s to its shared session",
                    info.id,
                    pin,
                    exc_info=True,
                )
                return
        await serve_kiro_cli_default_model(
            shared_runtime,
            handle,
            cwd,
            lambda: pin,
        )

    # Which attempt of the run this start belongs to: cancel recovery spends this
    # one-shot as it ends the first attempt, before the respawn reuses the record.
    retry_used_at_start = info._cancel_retry_used

    async def _late_adopter(handle: Any) -> bool:
        # A late session/new answer arrived. Keep the session only when this
        # ATTEMPT is still waiting for exactly that: a run that was stopped,
        # reaped or shut down in the meantime lets the collector tear it down,
        # and so does one a cancel handed to a respawn, which starts its own.
        if (
            info.user_stopped
            or info.reaped
            or info._reap_started
            or info.done
            or self._manager._shutting_down
            or info._cancel_retry_used != retry_used_at_start
        ):
            return False
        provider = await self._manager._bind_shared_handle(
            info, session_key, shared_runtime, handle
        )
        if info._cancel_retry_used != retry_used_at_start:
            # Cancelled while the bind was suspended: that attempt's teardown owns this
            # provider and closes it with its record kept, so the collector must not
            # close it again. The field below is the respawn's to fill.
            return True
        info._late_start_provider = provider
        await _serve_cli_default(handle)
        return True

    # With the runtime fabric on, the child joins its parent chat's user servers on
    # its parent's process, as the engine's dedupe does on main (``kas_mcp_session_scope``).
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.agent_sdk.kas_mcp_sessions import share_parent_scope
        from kiro_crew.claims_fabric import bind_throttle, binding_adopter

        share_parent_scope(session_key, info.parent_session_key)
        # Its budget slot counts under the account of the process its session opens on.
        _late_adopter = binding_adopter(_late_adopter, info, session_key)  # noqa: F811
    handle = await runtime.create_session(
        cwd=cwd or None,
        agent=agent or None,
        # THE reason this item exists: the subagent runs on the parent's
        # kiro-cli process, so every process-tree identity source answers
        # with the PARENT slot. Naming the owner here binds this session's
        # stub token to the subagent before its stubs register, so the
        # subagent cannot act as — or be re-pointed at — its parent.
        session_key=session_key,
        memory_mode=info.memory_mode,
        on_gate_acquired=_on_gate_acquired,
        on_gate_queued=_on_gate_queued,
        late_adopter=_late_adopter,
    )
    provider = await self._manager._bind_shared_handle(info, session_key, runtime, handle)
    if runtime_fabric_on():
        bind_throttle(session_key, provider)
    await _serve_cli_default(handle)
    return provider


async def _await_late_start_impl(
    self: RunEventCoordinator, info: SubagentInfo, session_key: str, exc: Exception
) -> "LLMProvider":
    """Wait for the StartCollector owning a timed-out ``session/new``.

    The row is ``recovering`` while the collector holds the request; a
    late answer adopted into this run continues it on that session, and
    any other verdict (torn down, abandoned, runtime dead) ends this start
    attempt with a typed error. Nothing here re-issues ``session/new`` or
    starts a dedicated process: the outstanding request is the one start
    this attempt owns.
    """
    collector = getattr(exc, "collector", None)
    if collector is None:
        # The request never reached the wire (nothing to own) -- a plain
        # start failure for the ladder.
        raise RuntimeError(f"start_timeout: {exc}")
    self._manager._admission.taskq_mark(info, "recovering")
    try:
        await self._manager._fire_event(
            "subagent_recovering",
            info,
            {
                "attempt": 1,
                "max": 1,
                "stop_reason": "session_start_timeout",
                "stop_class": "start_collecting",
            },
        )
    except Exception:
        logger.debug("subagent_recovering emit failed for %s", info.id, exc_info=True)
    logger.warning(
        "Subagent %s: session/new timed out; start collector owns req_id=%s for up to %gs",
        info.id,
        getattr(collector, "req_id", "?"),
        getattr(collector, "timeout", 0.0),
    )
    try:
        await asyncio.wait_for(
            collector.settled.wait(), timeout=float(getattr(collector, "timeout", 300.0)) + 5.0
        )
    except asyncio.TimeoutError:
        raise RuntimeError(
            f"start_abandoned: session/new collector for {info.id} did not settle"
        ) from exc
    provider = getattr(info, "_late_start_provider", None)
    if getattr(collector, "outcome", None) == "adopted" and provider is not None:
        info._late_start_provider = None
        now = time.time()
        # The adopted session is this run's real start: its clock starts here,
        # so the queue waits the abandoned attempt accumulated are not its.
        info._exec_started = now
        info._exec_started_mono = time.monotonic()
        info._exec_paused_secs = 0.0
        info._exec_pause_started_mono = None
        info._start_queue_wait_ms = 0.0
        info._start_queue_wait_mono_ms = 0.0
        info._gate_wait_started = None
        info._gate_wait_started_mono = None
        info.last_activity = now
        info._last_activity_mono = info._exec_started_mono
        # ``recovering`` is the lost-owner (claimable) state; the adopted
        # session is live under our lease, so the row leaves it now rather
        # than at the first stream event.
        self._manager._admission.taskq_mark(info, "running")
        info._taskq_running_marked = True
        logger.info("Subagent %s: adopted late session %s", info.id, collector.session_id)
        return provider
    raise RuntimeError(
        f"start_abandoned: session/new for {info.id} ended {collector.outcome or 'unsettled'} "
        f"({exc})"
    )


async def _bind_shared_handle_impl(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    runtime: "AcpRuntime",
    handle: Any,
) -> "LLMProvider":
    """Wrap a created session handle as this run's provider and publish its identity.

    Shared by the direct create path and a late adoption: both end with a
    live handle whose ownership must be recorded before any cancellable
    await, so force-reap always finds and destroys it.
    """
    # A subagent's provider never rekeys either, and its whole point is that
    # it is NOT its parent: without the key its re-claim carries none and
    # gatewayd drops it, leaving this session unable to re-bind its token.
    provider = AcpSessionProvider(
        handle, runtime, session_key=session_key, kas_memory_mode=handle.kas_memory_mode
    )
    provider.memory_mode = info.memory_mode
    # The handle exists now. Publish ownership before any cancellable await so
    # force-reap always takes the shared-session branch and destroys this handle
    # instead of resetting a nonexistent dedicated session.
    provider.child_fidelity_aware = True
    retry_used_at_bind = info._cancel_retry_used
    info._session_sharing = True
    info._shared_provider = provider
    # Published first, so the shutdown that releases this hold always finds it.
    provider.hold_shared_session()
    # Capture cleanup identity before persistence or later setup can fail,
    # otherwise the live handle becomes an untracked ghost.
    cleanup_session_id = str(handle.session_id or "")
    # A tenant of the runtime's pid mapping from here, before any cancellable
    # await: a run cancelled during setup may still leave this session resident.
    if cleanup_session_id:
        self._manager._shared_tenants[cleanup_session_id] = (runtime, session_key)
    # The backend that actually served this session (the parent's, whichever it
    # is), never a fixed kiro label. ``_run_inner_impl`` re-captures it right
    # after session acquisition; this write covers a run cancelled before that.
    # A wrong kiro label there makes the tombstone prune take
    # ``_cleanup_session_files_sync``'s kiro branch and report cleanup SUCCEEDED,
    # instead of failing closed with the retry metadata kept. Resolved through
    # ``PROVIDER_LABEL_BY_BACKEND`` (harness-parity H13).
    cleanup_provider = self._manager._provider_label_of(provider)
    # Imported here: a rebound ``_impl`` resolves globals in ``kiro_crew.subagent``.
    from kiro_crew.agent_sdk.codex_transcripts import is_codex_provider_label, recorded_codex_home

    # The runtime's extra_env can move the store, and the prune has no session to ask.
    cleanup_codex_home = (
        recorded_codex_home(provider) if is_codex_provider_label(cleanup_provider) else ""
    )
    setattr(info, "_session_id", cleanup_session_id)
    setattr(info, "_session_provider", cleanup_provider)
    setattr(info, "_session_codex_home", cleanup_codex_home)
    self._publish_identity(
        info.id,
        session_id=cleanup_session_id,
        provider=cleanup_provider,
        keep=info.keep,
        conversation_key=session_key if info.keep else "",
        codex_home=cleanup_codex_home,
    )
    try:
        await self._remember_identity_off_loop(
            info,
            session_id=cleanup_session_id,
            provider=cleanup_provider,
            keep=info.keep,
            conversation_key=session_key if info.keep else "",
            codex_home=cleanup_codex_home,
        )
    except (OSError, ValueError, RecursionError):
        logger.debug(
            "Shared-session identity persistence failed for %s",
            info.id,
            exc_info=True,
        )
    # A bind its attempt's cancel outran leaves the PID to the respawn.
    if runtime.pid and info._cancel_retry_used == retry_used_at_bind:
        # Imported here: an ``_impl`` runs on the subagent module's globals, where
        # this module's top-level imports do not exist (``bind_component_globals``).
        from kiro_crew.subagent_manager.pid_record import pid_incarnation

        info._pid = runtime.pid
        # Out of startup (see the dedicated-process PID record in
        # ``_run_inner``): wake a spawn the in-startup bound is holding.
        self._manager._note_startup_progress(info)
        try:
            # Keep the shared handle alive on a storage error, but route the
            # write through the run-owned off-loop drain so cancellation
            # cannot detach a stale whole-file writer.
            await self._manager._write_state_off_loop(
                info,
                "PID record",
                pid=runtime.pid,
                pid_recorded_at=time.time(),
                pid_incarnation=pid_incarnation(runtime.pid),
            )
        except Exception:
            logger.debug(
                "Shared-session PID persistence failed for %s",
                info.id,
                exc_info=True,
            )
    # The parent's pid mapping must name this session as a co-tenant before
    # its first prompt: its process tree inherits the parent's host pid, so a
    # caller with no token of its own would otherwise resolve as the parent.
    from kiro_crew.messaging.identity import publish_pid_tenants

    if not await publish_pid_tenants(self._manager._sessions, info.parent_session_key):
        # The old mapping still names the parent alone. Running anyway would
        # let this session's tokenless callers act as the parent. The session is
        # closed here, because the caller may answer the error by clearing the
        # run's shared ownership and starting a dedicated process instead.
        try:
            await provider.shutdown()
        except Exception:
            logger.debug("Shared session close after a failed publish: %s", info.id, exc_info=True)
        raise RuntimeError(
            f"shared session for {info.id}: the parent's pid mapping could not be "
            "updated to name it as a co-tenant"
        )
    # After ownership is published, so a run cancelled inside the model write
    # is still found and its handle destroyed.
    await _apply_shared_start_model(info, handle, runtime)
    logger.info(
        "Subagent %s using session sharing on runtime PID %s (session %s, key %s)",
        info.id,
        runtime.pid,
        handle.session_id,
        session_key,
    )
    return provider


def _get_parent_runtime_impl(
    self: RunEventCoordinator, parent_session_key: str
) -> "AcpRuntime | None":
    """Extract the AcpRuntime from the parent session's provider.

    Returns the runtime if the parent uses AcpSessionProvider (kiro unified
    path), or None if the parent uses AcpClient (CC or legacy).
    """
    provider = self._manager._sessions.get_provider(parent_session_key)
    if provider is None:
        return None
    inner = getattr(provider, "client", None) or getattr(provider, "_client", None)
    if isinstance(inner, AcpSessionProvider):
        return inner._runtime
    return None
