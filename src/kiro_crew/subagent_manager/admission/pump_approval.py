"""The pump's approval-gated start: the spawn prompt, and metering the start it releases.

``_spawn_with_approval_impl`` asks the parent's approval surface whether a spawn may
start and settles the row on the answer. A start the prompt released re-enters the
queue through ``_admit_released_start_impl``, and ``_release_admitted_start_impl`` meters
those admitted starts into startup one at a time, the stagger and the startup cap
deciding when the next may go.

A function here whose first parameter is ``self`` is a ``_PumpMixin`` method: the class
binds it under the same name in ``admission/pump.py``. Each is an ``*_impl``, rebound
onto ``kiro_crew.subagent``'s globals by ``bind_component_globals``, so the names it
reads unqualified are that module's, imported here for typing only.

The manager fields this module uses. Writes: ``_last_spawn_ts``, ``_queue``,
``_running_count``, ``_tasks``. Reads: ``_admit_released_start``, ``_claim_finalize``,
``_drain_queue``, ``_emit_queue_depth``, ``_forget_pending_start``, ``_log_spawned``,
``_memory_pressure_hold``, ``_memory_pressure_holds``, ``_on_done``,
``_on_spawn_approval``, ``_pressure_lane_started``, ``_release_slot``, ``_run``,
``_safe_announce``, ``_sessions``, ``_spawn_stagger_secs``, ``_startup_cap``,
``_startup_population``, ``arm_report_in_flight``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    from ...subagent import (
        _RELEASE_REPUMP_SECS,
        DENY_CAUSE_APPROVAL_UNDELIVERABLE,
        MEMORY_PRESSURE_NEVER_STARTED,
        HostSpawnDecision,
        SpawnApprovalUnreachable,
        SubagentInfo,
        asyncio,
        logger,
        sel,
        time,
    )
    from .pump import _PumpMixin


async def _spawn_with_approval_impl(
    self: _PumpMixin, info: SubagentInfo, held: tuple[str, ...] = ()
) -> None:
    """Request approval before starting the subagent.

    If approval is denied the subagent is marked as done with an
    error and the running count is decremented without executing.

    A callback that has nowhere to raise the prompt reports it by raising
    ``SpawnApprovalUnreachable``, and the spawn is refused right here rather
    than left registered until the reaper's deadline. Waiting is only correct
    when a prompt actually reached a surface and went unanswered; when it
    reached none, the wait can only end one way and costs the caller the full
    deadline to learn it.

    Args:
        info (SubagentInfo): The subagent metadata.
        held (tuple[str, ...]): The parent Bot's held ``subagent`` limits the
            gate found; under them only a person may answer the prompt.
    """
    assert self._manager._on_spawn_approval is not None
    request_id: str = f"spawn:{info.id}"
    # Set only on the unreachable path, where it carries the refusal prose.
    # Also the flag that picks the audit reason below, so the two cannot
    # drift apart.
    no_surface_error: str = ""
    # The crew-log pair for this prompt, which is the only record of the wait
    # a fold can read: the SEL audit below says how the spawn ended, not that
    # anyone was ever asked. ``_log_origin`` is what the request entry was
    # filed under, so the decision lands beside its own request rather than
    # under whatever turn the parent reached while a person took their time.
    #
    # The decision fields are PRE-SEEDED with the reading that holds for an
    # exit neither handler below sees: a user Stop or a reap cancels this
    # task, and a CancelledError is not an ``Exception``. Nothing judged the
    # spawn there, so it is attributed to the host with no reason code --
    # the same shape the chat runner's own host-cancelled approval writes.
    # Seeding them and writing in a ``finally`` is what makes the pair total
    # over every exit; an unanswered request left in the fold's ``pending``
    # map forever is the same missing record of the wait, one step along.
    _log_origin: tuple[str, int] = ("", 0)
    _log_decision: str = "rejected"
    _log_by: str = "host"
    _log_cause: str = ""
    _trace_approval: Any = None
    from kiro_crew.tracing import steps as trace_steps

    try:
        try:
            from kiro_crew.security import (
                redact_credentials,
                redact_exfiltration_urls,
            )

            task_safe, _ = redact_exfiltration_urls(info.task)
            task_safe, _ = redact_credentials(task_safe)
            task_preview: str = task_safe[:80]
            # Mark the pre-execution spawn gate as a human-wait so the reaper
            # does not misreport it. This is the SAME lifecycle the mid-run TOOL
            # approvals use in run.py: set before the await, cleared in a
            # finally. The run has NOT started here (_exec_started is None),
            # which is exactly what lets _force_reap distinguish a never-answered
            # spawn approval from a mid-run tool prompt and report the accurate
            # cause.
            info._awaiting_approval = True
            # Name the wait as well as marking it. The flag above is machine
            # state read by the reaper and by the wire; this is the line an
            # operator gets. Without it an operator has no lead at all:
            # ``kirocrew logs`` holds no record keyed to the affected run id,
            # while a wait with no deadline of its own holds the run at turn 0.
            # ``parent_session_key`` is in the record on purpose: an unowned
            # spawn (the CLI posts none) raises its prompt with ``slot=""``, so
            # it is surfaced only on the global approvals feed and appears in no
            # chat tab, which is the case with the least other evidence.
            logger.info(
                "Subagent %s awaiting spawn approval (request_id=%s, parent=%s)",
                info.id,
                request_id,
                info.parent_session_key or "<unowned>",
            )
            # Before the await, so a fold read while the prompt is still open
            # shows it as pending -- which is the whole point of recording it.
            _log_origin = self._record_crew_log_spawn_approval_requested(
                info, approval_id=request_id, reason=f"spawn_run({task_preview})"
            )
            # Its span, under the parent's spawn tool span (tracing/steps.py).
            _trace_approval = trace_steps.approval_opened(
                request_id, subagent_id=info.id, spawn=True
            )
            # Imported here: this body runs on ``kiro_crew.subagent``'s globals.
            from contextlib import nullcontext

            from kiro_crew import mate_held_rules

            try:
                # The prompt alone is marked held, never the run it starts.
                with mate_held_rules.held_call(list(held)) if held else nullcontext():
                    answer = await self._manager._on_spawn_approval(
                        request_id, f"spawn_run({task_preview})", info.parent_session_key
                    )
            finally:
                info._awaiting_approval = False
            if isinstance(answer, HostSpawnDecision):
                # The callback decided on its own, with nobody asked.
                approved, _log_by, _log_cause = answer.approved, "host", answer.cause
            else:
                # A person answered, at a surface this site cannot name, so the
                # entry asserts neither who decided nor why.
                approved, _log_by, _log_cause = answer, "", ""
            _log_decision = "approved" if approved else "rejected"
        except SpawnApprovalUnreachable as unreachable:
            # Not a refusal: nobody was there to refuse. Ordered ABOVE the
            # generic handler below, which would otherwise flatten this into the
            # same "spawn rejected" a human decline produces — and the generic
            # prose is slow to diagnose.
            #
            # The raiser names the missing SURFACE; the rungs are this gate's own
            # cascade. Keeping the split means the sentence does not go stale
            # when a channel learns to deliver the prompt itself.
            detail = (
                str(unreachable).strip() if info.memory_mode == "persistent" else ""
            ) or "no interactive surface is attached"
            # TWO AUDIENCES, and which text each gets is a security decision, not
            # a formatting one. The rung list is the OPERATOR's: it names two
            # `config.json` keys, and `security.py` records that `config.json` is
            # writable by any auto-approved agent shell. `info.error` travels to
            # the calling agent as a completion event — automation input — so
            # putting the how-to there hands the party this gate CONSTRAINS the
            # recipe for removing it, which an unattended or prompt-injected
            # agent can simply follow. The log is where an operator looks, so
            # the how-to lives here and nowhere the agent can read it.
            logger.warning(
                "Subagent %s refused: the spawn approval prompt reached no "
                "surface that could answer it (%s, parent=%s). To let spawns run "
                "without a prompt, use any one of: spawn with "
                'approval_mode="auto"; turn on Trust for the parent session in '
                "the dashboard; set hooks.auto_approve_subagent_spawn to true in "
                'config.json; or add "subagent" to hooks.auto_approve_sources.',
                info.id,
                detail,
                info.parent_session_key or "<unowned>",
            )
            approved = False
            _log_cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
            # Terse, and names no file and no key — so it is actionable for the
            # agent (tell the human, or stop delegating) without being followable
            # into a self-granted bypass.
            no_surface_error = (
                "spawn rejected: no surface could show the approval prompt, so "
                f"nobody could answer it ({detail}). The spawn was refused now "
                "rather than held until the reaper's deadline. Ask the operator "
                "to open the dashboard and spawn again, or to enable spawn "
                "auto-approval."
            )
        except Exception:
            logger.error(
                "Spawn approval failed for %s",
                info.id,
                exc_info=info.memory_mode == "persistent",
            )
            approved = False
            # The approval callback itself raised; no hook ran, so the cause
            # is a failure to deliver the prompt, not a hook error.
            _log_cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
    finally:
        # The request's answer, on every exit including the cancelled one.
        # A no-op when no request was written, so the two are all-or-nothing.
        self._record_crew_log_approval_decided(
            _log_origin,
            approval_id=request_id,
            decision=_log_decision,
            by=_log_by,
            cause=_log_cause,
        )
        trace_steps.approval_closed(
            _trace_approval,
            approved=_log_decision == "approved",
            by=trace_steps.decided_by(host=_log_by == "host", cause=_log_cause),
        )

    if not approved:
        # Read before the flip: a Stop that landed while the prompt was
        # open (see the slot note below) recorded this ending first, armed
        # at its own flip, and its report releases that hold. The claim
        # below is gone then, so a re-arm here would never be released.
        _was_done = info.done
        info.done = True
        # Prose only, deliberately no ``error_code``. The one reader of
        # that field (``POST /api/spawn``) runs BEFORE this task does, so a
        # code minted here would reach no caller — and an unread code is
        # contract surface bought for nothing (see ``error_code``'s own
        # note in ``subagent_parts/run_record.py``). The audit ``reason`` below is what
        # separates this from a decline for a machine; the prose is what
        # separates it for the agent that receives the completion event.
        info.error = no_surface_error or "spawn rejected"
        # Registered terminal flip whose announce is awaited below after a
        # claim/slot/drain hop -- arm with the flip so no sibling
        # completion can observe this member as done-but-unarmed.
        if not _was_done:
            self._manager.arm_report_in_flight(info)
        # Slot accounting through the one-shot token, NOT a bare decrement.
        # A user Stop funnels into `_force_reap` and can land while this
        # approval is still pending (a human prompt has no deadline), and
        # `_force_reap` releases the slot and reports. A bare decrement here
        # would double-release — driving `_running_count` negative — and the
        # announce below would double-report the completion.
        if self._manager._release_slot(info):
            self._manager._running_count -= 1
            self._manager._drain_queue()
        self._manager._tasks.pop(info.id, None)
        # ``outcome`` keeps its existing vocabulary — the refusal is still a
        # rejection — and the reason rides in metadata, so an auditor can
        # tell a declined spawn from an undeliverable one without a new
        # outcome value to teach every reader.
        _reject_meta: dict[str, str] = {"subagent_id": info.id}
        if no_surface_error:
            _reject_meta["reason"] = "no_approval_surface"
        sel().log_tool_invocation(
            session_key=info.parent_session_key,
            source="subagent",
            tool_name="spawn_run",
            outcome="rejected",
            metadata=_reject_meta,
        )
        logger.info("Subagent %s spawn rejected", info.id)
        # Report ownership through the same claim every other terminal path
        # uses, so a concurrent reap/stop cannot also announce.
        if self._manager._on_done and self._manager._claim_finalize(info):
            await self._manager._safe_announce(info)
        return

    # The prompt resolved; the START has not been admitted. While parked
    # this agent counted against nothing (it was starting nothing), so its
    # release is where the in-startup bound has to be applied -- and a bulk
    # trust/yolo grant releases every parked prompt in one pass. It goes
    # through the pump like a fresh spawn and is metered into startup by
    # the same stagger and in-startup checks. Three ways out, each its own
    # outcome, because they are announced differently:
    outcome = await self._manager._admit_released_start(info)
    if outcome == "admission_closed":
        # Refused at release: the run holds a slot and a row but never
        # started. Same terminal bookkeeping as a declined prompt, so the
        # slot, the queue and the parent's completion event all settle.
        info.done = True
        info.error = (
            "spawn rejected: the gateway closed admission before this " "approved spawn could start"
        )
        # Registered terminal flip; arm with it.
        self._manager.arm_report_in_flight(info)
        if self._manager._release_slot(info):
            self._manager._running_count -= 1
            self._manager._drain_queue()
        self._manager._tasks.pop(info.id, None)
        sel().log_tool_invocation(
            session_key=info.parent_session_key,
            source="subagent",
            tool_name="spawn_run",
            outcome="rejected",
            metadata={"subagent_id": info.id, "reason": "admission_closed"},
        )
        if self._manager._on_done and self._manager._claim_finalize(info):
            await self._manager._safe_announce(info)
        return
    if outcome == "never_started":
        # The macOS pressure hold kept it past its bound: ended, never
        # started, with the same terminal bookkeeping as a refusal here.
        info.done = True
        info.error = MEMORY_PRESSURE_NEVER_STARTED
        # Registered terminal flip; arm with it.
        self._manager.arm_report_in_flight(info)
        if self._manager._release_slot(info):
            self._manager._running_count -= 1
            self._manager._drain_queue()
        self._manager._tasks.pop(info.id, None)
        if self._manager._on_done and self._manager._claim_finalize(info):
            await self._manager._safe_announce(info)
        return
    if outcome != "admitted":
        # A user stop or a reap landed while the start waited for the bound.
        # Neither is a rejection: ``_force_reap`` owns that run's terminal
        # record (a stop is neutral; a reap names the wait it interrupted)
        # and its announce, so nothing is written here.
        return
    # The confirmed-start funnel: recorded only for a start that is
    # actually about to run, never for one refused or ended while waiting.
    self._manager._log_spawned(info)
    from kiro_crew.shared_crew.containment import principal_scope, run_principal

    # The child's own admitted budget, not the parent session's next sender.
    with principal_scope(run_principal(info)):
        await self._manager._run(info)


async def _admit_released_start_impl(self: _PumpMixin, info: SubagentInfo) -> str:
    """Wait for the pump to meter *info* -- released from the approval
    prompt -- into startup. Answers one of three outcomes: ``"admitted"``
    (it may run); ``"admission_closed"`` (gateway admission is closed at
    release time -- an approved start that has not begun is new work, and
    the updater's pause admits none; the caller writes that refusal); or
    ``"ended"`` (a user stop or a reap landed while it waited -- the path
    that ended it owns the terminal record and the announce, so the caller
    writes nothing).

    The entry reuses the queue's RESIDENT shape (``_resume_id``): every
    scan that separates unstarted spawns from resident runs -- the
    queued-stop paths, the refill census, the eviction, the continuation
    lookup -- already leaves such an entry alone, and the run IS resident:
    registered, holding its slot, its row claimed. ``_startup_release``
    tells the pump this resident is waiting to START rather than to resume,
    so it is admitted by the stagger + in-startup gate
    (:meth:`_release_admitted_start_impl`) and never by the resume grant, which
    hands back a yielded lane slot this run never gave up. Accounting while
    it waits: in ``_agents``, in ``_running_count``, in the queue depth its
    parent's chip shows, and NOT in ``_startup_population`` -- it is not
    starting until the pump says so.
    """
    # A stop or a reap that landed while the approval prompt was open wins
    # over the admission gate: its own path owns the record, and a closed
    # gateway must not add a rejection to a run already being ended.
    if info.done or info.user_stopped or info.reaped or info._reap_started:
        return "ended"
    # The same admission gate every registration in this package sits
    # behind: yield-free with the append below, so the start is either
    # queued for release before the updater's pause or refused after it.
    if getattr(self._manager._sessions, "admission_closed", False) is True:
        logger.info("Subagent %s: approved start refused (gateway admission is closed)", info.id)
        return "admission_closed"
    loop = asyncio.get_event_loop()
    fut: asyncio.Future = loop.create_future()
    info._start_release = fut
    entry = {
        "_resume_id": info.id,
        "_startup_release": True,
        # The waiter itself, so the pump can always wake it -- including a
        # run that is not registered in ``_agents`` at the time it is metered.
        "_start_info": info,
        "parent_session_key": info.parent_session_key,
        "batch_id": info.batch_id,
    }
    # Metered in the lane of the person the child was admitted for, not the
    # parent session's latest sender.
    from kiro_crew.shared_crew.containment import run_principal
    from kiro_crew.taskq.lanes import PRINCIPAL_LANE_PREFIX

    if principal := run_principal(info, own_only=True):
        entry["_lane"] = PRINCIPAL_LANE_PREFIX + principal
    self._manager._queue.append(entry)
    self._manager._emit_queue_depth(info.parent_session_key, info.batch_id)
    # The wait is edge-driven (PID / first answer / terminal / stagger
    # boundary all pump), with a slow self-re-arming re-pump as the
    # backstop: a pump pass that failed on an unrelated row is logged and
    # swallowed, and without this the released start would wait for the
    # next edge to arrive by itself. A timer rather than ``wait_for`` so the
    # wake stays ONE hop from ``set_result``: the pump re-arms itself at the
    # stagger boundary right after a release, and the released run's first
    # step (which puts it in ``_startup_population``) must land before that
    # re-arm can admit the next one -- the same ordering the direct
    # dispatch paths rely on.
    repump: Any = None

    def _repump() -> None:
        nonlocal repump
        repump = None
        if fut.done():
            return
        self._manager._drain_queue()
        repump = loop.call_later(_RELEASE_REPUMP_SECS, _repump)

    try:
        self._manager._drain_queue()
        if not fut.done():
            repump = loop.call_later(_RELEASE_REPUMP_SECS, _repump)
        granted = await fut
    finally:
        if repump is not None:
            repump.cancel()
        info._start_release = None
        # A stop or a reap while waiting leaves the entry behind; drop it
        # so the pump never meters a run that already ended.
        for index, params in enumerate(list(self._manager._queue)):
            if params.get("_startup_release") and str(params.get("_resume_id") or "") == info.id:
                self._manager._queue.pop(index)
                self._manager._emit_queue_depth(info.parent_session_key, info.batch_id)
                break
    if info.done or info.user_stopped or info.reaped or info._reap_started:
        return "ended"
    if granted == "never_started":
        # The pressure hold ended it (``_release_admitted_start_impl``).
        return "never_started"
    return "admitted" if granted else "ended"


def _release_admitted_start_impl(self: _PumpMixin) -> str:
    """The pump's released-start phase: meter ONE approval-released start
    into startup, under the same stagger and in-startup checks a fresh
    spawn passes. Returns ``"released"`` when a start was let into startup
    this pass, ``"held"`` when one is waiting but may not start yet (the
    stagger or the in-startup bound), and ``""`` when none is waiting. The
    caller treats none of these as the end of the pass: a held start holds
    only STARTS, and the resume grants that follow it wait on lane slots,
    not on the startup bound.

    Runs BEFORE the capacity check on purpose: a released start already
    holds its slot, so at a full cap ``any_slot`` is False and a pass that
    checked capacity first would never reach it -- two approved spawns at a
    cap of two would wait on each other forever. It also runs before the
    resume grants, since a released start is older than anything admitted
    after it and the bound it waits on is the one the resumes skip.
    """
    queue = self._manager._queue
    while True:
        index = next(
            (i for i, p in enumerate(queue) if p.get("_startup_release")),
            None,
        )
        if index is None:
            return ""
        params = queue[index]
        info = params.get("_start_info")
        fut = getattr(info, "_start_release", None) if info is not None else None
        if (
            info is None
            or fut is None
            or fut.done()
            or info.done
            or info.user_stopped
            or info.reaped
            or info._reap_started
        ):
            # Ended while waiting, or already released: not a start. Wake
            # the waiter with False so it returns without running.
            queue.pop(index)
            if fut is not None and not fut.done():
                fut.set_result(False)
            continue
        break
    head = info
    elapsed = time.monotonic() - self._manager._last_spawn_ts
    # A start admitted to share its parent's runtime launches no process, so
    # the stagger does not hold its release (``_should_stagger_queue_impl``).
    if not info._admitted_shared and elapsed < self._manager._spawn_stagger_secs:
        try:
            asyncio.get_event_loop().call_later(
                self._manager._spawn_stagger_secs - elapsed, self._manager._drain_queue
            )
        except RuntimeError:
            pass  # no running loop (sync/test context)
        return "held"
    if self._manager._startup_population() >= self._manager._startup_cap():
        # Held; the next edge out of startup pumps again (see the same
        # hold on the spawn side below).
        return "held"
    # The kernel memory-pressure hold re-checked at release, so a prompt
    # answered after the hold began does not launch past it. It is decided
    # per entry (roots only, each with its own clock), so a held root is
    # passed over rather than blocking the nested starts queued behind it.
    # Its recheck timer and ``_RELEASE_REPUMP_SECS`` both pump again.
    # An entry that ended while it waited is retired here as in the head
    # scan above, wherever it sits: behind a held root it would otherwise
    # stay counted, and its waiter parked, for as long as that root is held.
    pressure: list[int | None] = []
    held = False
    index = 0
    while index < len(queue):
        params = queue[index]
        if not params.get("_startup_release"):
            index += 1
            continue
        info = params.get("_start_info")
        fut = getattr(info, "_start_release", None) if info is not None else None
        if (
            info is None
            or fut is None
            or fut.done()
            or info.done
            or info.user_stopped
            or info.reaped
            or info._reap_started
        ):
            queue.pop(index)
            if fut is not None and not fut.done():
                fut.set_result(False)
            if info is not None:
                self._manager._forget_pending_start(info.id)
            continue
        if self.entry_is_child(params):
            break
        if not pressure:
            pressure.append(self._manager._memory_pressure_hold())
        verdict = (
            "release"
            if pressure[0] is None
            else self._manager._memory_pressure_holds(
                info.id,
                pressure[0],
                parent_session_key=info.parent_session_key,
                batch_id=info.batch_id,
                relabel=True,
            )
        )
        if verdict == "expired":
            # Ended, never started: the waiter answers it as such.
            queue.pop(index)
            fut.set_result("never_started")
            self._manager._forget_pending_start(info.id)
            self._manager._emit_queue_depth(info.parent_session_key, info.batch_id)
            continue
        if verdict != "held":
            break
        held = True
        index += 1
    else:
        return "held" if held else ""
    if (
        info is not head
        and not info._admitted_shared
        and elapsed < self._manager._spawn_stagger_secs
    ):
        # The pressure hold passed over a shared head to a dedicated start:
        # that one is spaced like any process launch.
        try:
            asyncio.get_event_loop().call_later(
                self._manager._spawn_stagger_secs - elapsed, self._manager._drain_queue
            )
        except RuntimeError:
            pass  # no running loop (sync/test context)
        return "held"
    queue.pop(index)
    self._manager._forget_pending_start(info.id)
    # This start begins NOW. Stamp the stagger clock as every direct
    # dispatch does at ``create_task``: ``_run_inner`` writes
    # ``_exec_started`` on its first step, one loop iteration from here,
    # and the stamp keeps the pump from admitting into that gap -- the
    # same cover the direct paths rely on. One release per pass; the
    # re-arm at the stagger boundary takes the next. A shared start
    # launches no process and leaves the clock alone.
    released_at = time.monotonic()
    if not info._admitted_shared:
        self._manager._last_spawn_ts = released_at
    # A released root member is progress of its lane, where the hold may
    # keep rows waiting behind it. A child entry also ends the scan above
    # and is released here; it is not held, so it is not progress.
    if not self.entry_is_child(params):
        self._manager._pressure_lane_started(info.parent_session_key, released_at)
    logger.info(
        "Releasing approved spawn %s into startup (%d left queued, in_startup=%d/%d)",
        info.id,
        len(queue),
        self._manager._startup_population(),
        self._manager._startup_cap(),
    )
    # A released shared start stamps no clock: it counts in startup now, so
    # the next pass sees it before its run begins.
    info._startup_before_exec = info._admitted_shared
    fut.set_result(True)
    self._manager._emit_queue_depth(info.parent_session_key, info.batch_id)
    if queue:
        try:
            asyncio.get_event_loop().call_later(
                self._manager._spawn_stagger_secs, self._manager._drain_queue
            )
        except RuntimeError:
            pass
    return "released"
