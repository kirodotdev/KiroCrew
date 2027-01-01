"""The manager's orphan and stall watch: the reaper loop, process probes, orphan
notices, tool-call attribution for the stall detector, slow-command notes, live cost
sampling, the dependency coordinator, the task-queue pump, and the delegations into
:class:`~kiro_crew.subagent_manager.OrphanStallMonitor`.

Each function takes the manager as ``self`` and is bound as the ``SubagentManager``
attribute of the same name in :mod:`kiro_crew.subagent_parts.manager`.

Manager fields read: ``_admission``, ``_monitor``.

Manager fields written: none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import time

    from kiro_crew.subagent import (
        TERMINAL_TOOL_STATUSES,
        Any,
        SubagentDelivery,
        SubagentInfo,
        SubagentManager,
        ToolCallState,
        _redact,
        boottime_now,
        failure_name,
        logger,
        platform_compat,
        record_slow_command,
    )


def start_reaper(self: SubagentManager) -> None:
    return self._monitor.start_reaper_impl()


async def _reconcile_orphans(self: SubagentManager) -> None:
    return await self._monitor._reconcile_orphans_impl()


async def _end_leaked_processes(self: SubagentManager) -> None:
    return await self._monitor._end_leaked_processes_impl()


async def _end_orphan_process(
    self: SubagentManager, agent_id: str, state: dict, *, reason: str
) -> str | None:
    return await self._monitor._end_orphan_process_impl(agent_id, state, reason=reason)


def _is_pid_alive(pid: int) -> bool:
    """Check if a PID is still running: one that exited and waits to be reaped is not."""
    # os.kill(pid, 0) would terminate the process on Windows — probe instead.
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is not True


def _is_orphan_process(pid: int, spawned_at: float) -> bool:
    """Check if PID belongs to the original subagent (not a recycled PID).

    Compares the process's start time, from ``/proc/<pid>/stat`` field 22,
    against the recorded spawn time. Returns False if the process started after
    the agent was spawned (indicating PID reuse), and when the start time cannot
    be read: the process is gone, or there is no ``/proc`` (macOS, Windows).

    A wall-clock step between the record and this call moves the answer, so
    ``subagent_manager.pid_record.is_recorded_process`` asks it only for a
    record that has no ``pid_incarnation`` field.

    The ``/proc/<pid>`` directory's own ``st_ctime`` is not a start time: procfs
    stamps it when it first builds that inode, at the first lookup of the pid or
    again after the dentry was reclaimed, so a long-lived process can read as
    newer than its record.
    """
    stat = platform_compat.read_proc_stat(pid)
    if stat is None or stat.start_ticks is None:
        return False
    age = platform_compat.process_age_secs(stat.start_ticks)
    if age is None:
        return False
    return time.time() - age <= spawned_at + 2.0


async def _kill_orphan_pid(pid: int) -> str | None:
    """Best-effort SIGKILL of an orphaned process; returns what stopped it.

    ``None`` once the process is gone -- signalled here, or already exited
    by the time the signal went out (nothing to kill is not a failure) --
    and otherwise the failure the kill raised (``PermissionError: …``),
    named the way the reaper's record names one, so the caller's audit row
    can say ``failed`` for a process the kill left standing rather than
    ``killed`` regardless. Never raises: the caller owns a reconciliation
    it must still finish.

    The signal goes through :func:`platform_compat.kill_pid_async`: the
    Windows kill is a ``taskkill`` spawn that waits up to five seconds for
    the target, and the reconciliation runs on the event loop, so that wait
    happens on the subprocess executor while the loop keeps serving; the
    POSIX ``os.kill`` is a non-blocking syscall and runs inline.
    """
    try:
        await platform_compat.kill_pid_async(pid, platform_compat.SIGKILL)
    except ProcessLookupError:
        return None
    except OSError as exc:
        return failure_name(exc)
    return None


async def _notify_orphan(
    self: SubagentManager, agent_id: str, state: dict, has_result: bool
) -> str | None:
    return await self._monitor._notify_orphan_impl(agent_id, state, has_result)


async def _try_inject_orphan_notification(
    self: SubagentManager,
    parent_session: str,
    msg: str,
    meta: dict | None = None,
    delivery: SubagentDelivery | None = None,
    *,
    visible: bool = True,
) -> bool | str:
    return await self._monitor._try_inject_orphan_notification_impl(
        parent_session, msg, meta, delivery, visible=visible
    )


async def _send_orphan_slack_dm(self: SubagentManager, msg: str) -> None:
    return await self._monitor._send_orphan_slack_dm_impl(msg)


def _live_shared_count(self: SubagentManager, pid: int | None, agents: "list[SubagentInfo]") -> int:
    return self._monitor._live_shared_count_impl(pid, agents)


def _sample_live_costs(self: SubagentManager) -> None:
    return self._monitor._sample_live_costs_impl()


def _refresh_learned_settled(self: SubagentManager) -> None:
    return self._monitor._refresh_learned_settled_impl()


def _record_cost(self: SubagentManager, info: SubagentInfo) -> None:
    return self._monitor._record_cost_impl(info)


async def _reaper_loop(self: SubagentManager) -> None:
    return await self._monitor._reaper_loop_impl()


def _is_startup_stalled(
    self: SubagentManager, info: SubagentInfo, now: float, mono_now: float | None = None
) -> bool:
    return self._monitor._is_startup_stalled_impl(info, now, mono_now)


def _note_tool_dispatch(
    info: SubagentInfo, event: Any, backend: str | None = None, servers: tuple[str, ...] = ()
) -> None:
    """Record the in-flight tool for liveness attribution.

    Mirrors ``AcpSessionHandle``'s ``_inflight_tool`` snapshot: title, the
    already-redacted input, the dispatch instant, and the TRUSTED
    ``is_shell`` / ``tool_name`` fields from ``_meta.kiro`` (never the
    LLM-authored title). The subagent event loop already receives the same
    ``AcpEvent``, and keeping only ``title`` would leave stall detection
    with nothing to attribute evidence with.

    The hand-off itself runs through the shared :class:`InFlightToolTracker`
    (``dispatch``), the same rule the main agent uses: the call becomes the
    judged one and, when it carries a toolCallId, is stored under it.

    Retiring the oracle here (rather than clearing it) is load-bearing: a
    movement walk still running against the PREVIOUS tool's command holds a
    reference to the old instance, and clearing in place would let its late
    write land on the new tool's baseline and read as movement. A dispatch
    always changes the judged call, so the oracle is always retired.

    A native child's call (``sub_session_id`` set, from a permission
    request) is judged but takes the empty-id slot and is NOT stored by id:
    its result goes to the backend's own session and never reaches this
    loop, so nothing would ever pop a stored entry. A normal call is stored
    under its toolCallId until its terminal result, so a parallel call that
    finishes first hands the slot back to one still running instead of
    emptying it.

    *backend* is the harness the run is on; opencode's, pi's and claude's identity is
    read from its fused name only there, and *servers* are the MCP servers the
    session handed that harness (:meth:`ToolCallState.identity_of`). A later frame for a
    call already held as a trusted wait (opencode's permission request, which
    carries no wire title) keeps that identity and the seconds already read.
    """
    # A folder round is a question about a call already in flight, not a new call
    # (``AcpEvent.folder_round``): the call stays the judged one.
    if getattr(event, "folder_round", False) is True:
        return
    server, tool_name = ToolCallState.identity_of(event, backend=backend, servers=servers)
    call_id = getattr(event, "tool_call_id", "") or ""
    prior = info._tool_tracker.active_calls.get(call_id) if call_id and not server else None
    if prior is not None and prior[0].is_trusted_wait():
        server, tool_name = prior[0].mcp_server_name, prior[0].tool_name
    state = ToolCallState(
        title=event.title or "",
        command=event.tool_input or "",
        dispatch_ts=time.monotonic(),
        dispatch_boot_ts=boottime_now(),
        # No consumer parking on this path: a subagent's events are consumed
        # by the run loop itself, with no approval / IM send / hook holding a
        # frame, so this stamp cannot lag the runtime's spawn the way the
        # dashboard dispatch loop's can.
        dispatch_parked_secs=0.0,
        is_shell=bool(getattr(event, "is_shell", False)),
        # Only a provenance-verified identity, KAS's half-identity for a
        # kirocrew-core call, or opencode's, pi's or claude's fused name for one,
        # names the server, so a frame without one cannot select the trusted wait
        # contract.
        mcp_server_name=server,
        tool_name=tool_name,
    )
    if prior is not None:
        state.refine_wait_input(prior[0].command)
    # A native child's call (``sub_session_id`` set) is judged but takes the
    # empty-id slot: its result goes to the backend's own session and never
    # reaches this loop, so a stored entry would never be popped. A normal call is
    # stored under its toolCallId so a parallel call finishing first hands the
    # judged slot back to one still running.
    if getattr(event, "sub_session_id", ""):
        info._tool_tracker.dispatch("", state)
    else:
        info._tool_tracker.dispatch(call_id, state)
    SubagentManager._retire_subagent_oracle(info)


def _note_tool_update(info: SubagentInfo, event: Any) -> None:
    """Give a held trusted wait the seconds its ``tool_call_update`` first states.

    The duration counts from this update, so time spent waiting on a person's
    approval of the call does not use it up. A shell call whose first frame named
    no command takes it from this update (:meth:`ToolCallState.refine_shell_input`);
    when that call is the judged one the oracle is retired, as a dispatch does.
    """
    call_id = getattr(event, "tool_call_id", "") or ""
    tool_input = getattr(event, "tool_input", "")
    entry = info._tool_tracker.active_calls.get(call_id)
    if entry is not None:
        entry[0].refine_wait_input(tool_input, time.monotonic())
    if info._tool_tracker.refine_shell(call_id, tool_input):
        SubagentManager._retire_subagent_oracle(info)


def _note_tool_result(info: SubagentInfo, event: Any) -> None:
    """Retire attribution on a terminal tool result or native dispatch roster row.

    The gate lives here rather than at the call site so the invariant is
    directly testable. ``EVENT_TOOL_RESULT`` is also emitted for
    non-terminal progress updates, and treating one of those as the end of
    the tool would drop attribution while the command is still running —
    degrading liveness to idle-time-only for exactly the long silent command
    this detection exists to judge, and so raising the badge on a healthy
    agent. A failed, cancelled or refused call is over as surely as a
    completed one, which is the set ``AcpSessionHandle`` retires on too, and
    which ``acp.client`` gates on the same way.

    The hand-off runs through the shared :class:`InFlightToolTracker`
    (``result``): the finished call is dropped and, when it was the judged
    one, the slot passes to the most recently dispatched call still running,
    so a file write returning beside a ``wait`` leaves the reaper judging the
    wait rather than nothing. A judged native-child call is never in the
    running set (it took the empty-id slot and was never stored), so this
    agent's own next terminal result moves the slot off it. The oracle is
    retired only when the judged call actually changed — the signal the
    tracker returns.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_SUBAGENT_LIST

    if getattr(event, "kind", "") == EVENT_SUBAGENT_LIST:
        if event.runtime_global:
            return
        from kiro_crew.agent_sdk.kas_subagent_runs import liveness_key

        # KAS reports native dispatch completion in the roster, not as a tool result.
        terminal_keys = set()
        for row in event.subagents or ():
            if not isinstance(row, dict):
                continue
            key, status = row.get("dispatch_call"), row.get("status")
            kind = status.get("type") if isinstance(status, dict) else None
            if (
                isinstance(key, str)
                and key
                and isinstance(kind, str)
                and kind in TERMINAL_TOOL_STATUSES
            ):
                terminal_keys.add(key)
        if not terminal_keys:
            return
        call_ids = [
            call_id
            for call_id in info._tool_tracker.active_calls
            if liveness_key(call_id) in terminal_keys
        ]
    else:
        terminal = getattr(event, "tool_status", "") in TERMINAL_TOOL_STATUSES
        if not (event.tool_final or terminal):
            return
        call_ids = [getattr(event, "tool_call_id", "") or ""]

    for call_id in call_ids:
        if info._tool_tracker.result(call_id, terminal=True):
            SubagentManager._retire_subagent_oracle(info)


def _clear_tool_dispatch(info: SubagentInfo) -> None:
    """Drop every in-flight tool snapshot and retire the oracle with them.

    Called at the start of each prompt, so a call the previous turn never
    closed cannot be handed the slot when a later call returns. The card
    marks its records of those calls stale (``CardCalls.new_prompt``): a
    reused id starts afresh, a late result still finishes its row, and the
    ending closes none of them.
    """
    info._tool_tracker.clear()
    if info._card_calls is not None:
        info._card_calls.new_prompt()
    SubagentManager._retire_subagent_oracle(info)


def _retire_subagent_oracle(info: SubagentInfo) -> None:
    """Retire this agent's stall oracle and bump its generation.

    Called whenever the judged tool call changes (new dispatch, final
    result, cleared snapshot). Swaps in a ``fresh()`` oracle rather than
    clearing in place — a walk still running against the previous command
    holds the old instance, and the generation bump lets a verdict that
    outlived its tool be recognised as stale and discarded. The counterpart
    of ``AcpSessionHandle._retire_liveness_state``; the two differ only in
    the machinery each owns (a bound oracle + consult future there, a
    generation counter here), which is why the retirement is NOT part of the
    shared tracker — only the hand-off decision is.
    """
    oracle = info._stall_oracle
    info._stall_oracle = oracle.fresh() if oracle is not None else None
    info._stall_gen += 1


async def _stall_verdict(self: SubagentManager, info: SubagentInfo) -> tuple[str, str]:
    return await self._monitor._stall_verdict_impl(info)


async def _maybe_flag_stall(
    self: SubagentManager, agent_id: str, info: SubagentInfo, now: float
) -> None:
    return await self._monitor._maybe_flag_stall_impl(agent_id, info, now)


def _record_slow_command(info: SubagentInfo, idle: float) -> None:
    """Best-effort append of a stalled subagent's slow command for analysis.

    Writes to ``~/.kiro/crew/subagents/slow_commands.jsonl`` (rotated at
    1 MiB keeping one previous generation, survives per-agent folder
    cleanup). Deliberately separate from the
    tombstone path, which marks an agent dead — a stalled agent is still
    running.
    """
    try:
        record_slow_command(
            info.id,
            last_tool=_redact(info.last_tool or ""),
            tool_count=info.tool_count,
            turns=info.turns,
            idle_secs=int(idle),
            elapsed_secs=int(time.time() - info.started),
            parent_session=info.parent_session_key or "",
            session_sharing=info._session_sharing,
        )
    except Exception:
        logger.debug("Failed to record slow command for %s", info.id, exc_info=True)


def _dependency_coordinator(self: SubagentManager) -> Any:
    return self._monitor._dependency_coordinator_impl()


def dependency_coordinator(self: SubagentManager) -> Any:
    """The manager's ONE ``DependencyCoordinator`` (or None without a store).

    Public seam for the gateway: it registers this process-wide so the
    main chat and the monitors read the shared ``retry_at`` per scope, and
    subscribes the runner adapters' waiters to the same schedule.
    """
    return self._dependency_coordinator()


async def dependency_coordinator_async(self: SubagentManager) -> Any:
    """:meth:`dependency_coordinator` for an event-loop caller.

    The FIRST build runs ``rebuild()`` over every waiting row, so a loop
    caller that may be the first one takes it on the store's writer thread.
    """
    await self._admission.ensure_coordinator_async()
    return self._dependency_coordinator()


def _taskq_pump(self: SubagentManager) -> None:
    self._monitor._taskq_pump_impl()
