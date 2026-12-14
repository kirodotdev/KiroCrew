"""Monitoring behavior for the SubagentManager facade."""

from __future__ import annotations

import asyncio as _asyncio
import logging as _logging
import os as _os
import time as _time
from typing import TYPE_CHECKING, Any

from ..session_map import session_files_resumable
from ..subagent_persistence import (
    _agent_dir,
    _check_result_available,
    result_is_whole,
    subagent_id_from_conversation_key,
)
from ._component import ManagerComponent

_glue_logger = _logging.getLogger(__name__)

#: Longest a start may spend queued for start permits, in total, before it is reaped
#: as never started. The startup clock pauses while a start is queued, so without a
#: bound a start parked behind holders that no watchdog bounds would wait forever.
#: Not ``agent.subagent_queue_max_wait_secs``: that key bounds a spawn deferred for
#: memory before it starts, and this caps a started run's wait for permits, which is
#: a capacity wait and is deliberately not counted as a memory wait.
_START_QUEUE_MAX_SECS = 1800.0

#: Longest a start may stay silent after its runtime is up (``_pid`` is recorded
#: only once the session exists) with no frame on its own session and no turn,
#: before it is reaped as never answering its first prompt. Without it, a runtime
#: that finished its handshake but wedged on the first prompt ran to the full
#: ``subagent_timeout_secs``: the startup watchdog stops looking once a PID exists.
_FIRST_PROMPT_SILENT_SECS = 300.0

#: Longest the learned settled map goes without a re-read when no run recorded a
#: settled reading. Readings age out of it (``SETTLED_SAMPLE_MAX_AGE_SECS``), and
#: the host whose figure has gone stale is exactly the one that records nothing new
#: (its dedicated starts are held back), so time alone must also re-read the log.
_SETTLED_REREAD_SECS = 3600.0

#: Longest the boot orphan sweep holds its notices for the gateway's release
#: (``hold_orphan_notices``). Long enough for a cautious boot, whose staggered
#: startup pauses come before the dashboard restores its tabs; short enough that a
#: dashboard that never comes up still has the owner DM digest sent within minutes.
_ORPHAN_NOTICE_HOLD_SECS = 300.0


if TYPE_CHECKING:
    from kiro_crew import taskq as _taskq
    from kiro_crew.platform_compat import SubtreeSample
    from kiro_crew.taskq import dependency as _dependency

    from ..subagent import (
        _CLK_TCK,
        _REAPER_INTERVAL,
        _SUPPRESS_CEILING,
        ORPHAN_NOTICE_OWED,
        OUTCOME_FAILED,
        OUTCOME_INTERRUPTED,
        OUTCOME_OK,
        SUBAGENT_COMPLETION_PREFIX,
        VERDICT_DEAD,
        VERDICT_STUCK_INPUT,
        VERDICT_UNKNOWN,
        VERDICT_WORKING,
        LivenessOracle,
        SubagentDelivery,
        SubagentInfo,
        _attributed_count,
        _cost_bucket,
        _proc_subtree_sample,
        _redact,
        _redact_and_truncate,
        agent_dir_for_display,
        append_cost_sample,
        asyncio,
        cap_buckets,
        clear_leaked_process,
        consult_offloaded,
        has_dashboard_surface,
        list_leaked_processes,
        list_orphans,
        logger,
        maintenance_executor,
        prune_stale_tombstones,
        read_learned_costs_checked,
        sel,
        single_completion_meta,
        subprocess_executor,
        time,
        write_tombstone,
    )


#: Longest ``last_tool`` an orphan's notice and its tombstone keep. The title is
#: backend-authored (a shell tool's is the whole command) and the tombstone a queued
#: notice owes rides the slot ledger in memory until the notice drains; the ledger's
#: entry cap bounds how many records it holds, not how large each one is.
_ORPHAN_LAST_TOOL_CHARS = 80


def orphan_carried_fields(state: dict) -> dict[str, Any]:
    """The fields of a restart orphan's tombstone that come from its run record.

    Bounded where they are built, because the record outlives this call: a type
    that is not the one the run's writer stores reads as absent (``pid`` ``None``,
    ``turns`` 0, ``last_tool`` empty), and ``last_tool`` is flattened to one line,
    redacted over the whole value, then cut to :data:`_ORPHAN_LAST_TOOL_CHARS`.
    """
    # Imported here, as ``orphan_resume_hint`` below does.
    from ..security import redact_and_truncate

    pid, turns, tool = state.get("pid"), state.get("turns"), state.get("last_tool")
    return {
        "pid": pid if type(pid) is int else None,
        "turns": turns if type(turns) is int else 0,
        "last_tool": (
            redact_and_truncate(" ".join(tool.split()), _ORPHAN_LAST_TOOL_CHARS)
            if isinstance(tool, str)
            else ""
        ),
    }


def orphan_resume_hint(agent_id: str, state: dict) -> str:
    """The resume line for a lost orphan's notice, or ``""`` when nothing survives.

    A run the restart caught before its first token leaves no ``result.txt``,
    but its CONVERSATION -- every turn and tool call kiro-cli persisted -- is a
    file the reconciliation deliberately keeps (retain-by-default), and
    ``spawn_continue`` re-seeds the session map from the run's ``state.json`` to
    resume it after a restart. "No result was captured" therefore under-tells:
    the parent re-spawns from scratch and pays for the same tool calls twice.

    The hint is offered only when the conversation is actually resumable by the
    one rule ``SessionMap.get`` applies before it hands a sid out
    (``session_map.session_files_resumable``: for kiro-cli the ``{sid}.json``
    present and the ``{sid}.jsonl`` holding a turn; for any other backend the
    resume itself decides, so the handle is offered and ``spawn_continue``
    refuses typed if the session is gone). A pruned, released or never-started
    kiro-cli conversation is therefore never advertised. Progress rides along so
    the parent can weigh resuming against re-spawning. Never raises: a notice
    that cannot be decorated is still a notice.
    """
    try:
        sid = str(state.get("session_id") or "")
        if not sid or not session_files_resumable(sid, str(state.get("provider") or "")):
            return ""
        turns = int(state.get("turns") or 0)
        # ``last_tool`` is backend/agent-authored: for a shell tool it is the raw
        # command, which can be multi-line and unbounded. Flatten it so the notice
        # stays one line (a blank line inside it would split the completion card's
        # head/body in the middle of a command), and let ``redact_and_truncate``
        # cap it -- redaction must run over the WHOLE value first, or a credential
        # straddling the cut would survive the later whole-message redaction. The
        # import is local: this is a module-level helper, not an ``_impl`` method
        # ``bind_component_globals`` rebinds onto ``subagent``'s namespace.
        from ..security import redact_and_truncate

        last_tool = redact_and_truncate(
            " ".join(str(state.get("last_tool") or "").split()), _ORPHAN_LAST_TOOL_CHARS
        )
        progress = f"It had completed {turns} turn(s)"
        if last_tool:
            progress += f"; its last tool call was `{last_tool}`"
        # The handle names the CONVERSATION's owner, not this run: a run minted
        # by ``spawn_continue`` records ``conversation_key="subagent:<original>"``
        # and shares that run's sid, and continuing under its own id would seed a
        # second session-map key onto the same sid.
        owner = (
            subagent_id_from_conversation_key(str(state.get("conversation_key") or "")) or agent_id
        )
        return (
            f"{progress}. Its conversation survived the restart: "
            f'`spawn_continue(conversation="{owner}", task=...)` resumes it with '
            f"everything it had already read and done, instead of re-spawning from scratch."
        )
    except Exception:
        _glue_logger.debug("orphan resume hint failed for %s", agent_id, exc_info=True)
        return ""


def tombstone_recovery_action(agent_id: str, state: dict) -> str:
    """The terminal ``recovery_action`` for a tombstone: read it, or still notify.

    ONE rule for every writer, so the two call sites cannot disagree.

    Whole or not is :func:`~kiro_crew.subagent_persistence.result_is_whole`;
    bytes it does not vouch for are an opening sentence, not an answer.
    """
    if not _check_result_available(_agent_dir(agent_id) / "result.txt"):
        return "notification_pending"
    return "result_available" if result_is_whole(state) else "partial_result"


def _cost_log_identity() -> tuple[int, int, int, int] | None:
    """The cost log's inode, size and change times, or ``None`` when it cannot be read."""
    from ..subagent_cost import _cost_log_path

    try:
        st = _os.stat(_cost_log_path())
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def compact_cost_log_when_changed(seen: list[tuple[int, int, int, int] | None]) -> None:
    """Trim the cost log unless it is the file the last trim left behind.

    The trim parses every record, so a log that nothing has appended to since
    the last trim costs a full read for no change. *seen* holds the identity the
    last trim ended on (one slot, owned by the caller); an unreadable or absent
    log is never remembered, so it is tried again on the next call. A trim that
    something outside the log stopped (it returned false: the log could not be
    read just now, or the replacement could not be written) or that raised
    leaves *seen* as it was, so the next call tries it again. A trim the log's
    own contents rule out is remembered like a finished one: the same bytes
    would be refused again, so it waits for the log to change.
    """
    from .. import subagent as _facade

    before = _cost_log_identity()
    if before is not None and before == seen[0]:
        return
    if _facade.compact_cost_log():
        seen[0] = _cost_log_identity()


class OrphanStallMonitor(ManagerComponent):
    """Own monitoring transitions while state remains facade-owned."""

    __slots__ = ()

    def start_reaper_impl(self) -> None:
        """Start the periodic reaper loop.  Call once after the event loop is running."""
        if self._manager._reaper_task is None:
            self._manager._reaper_task = asyncio.create_task(self._manager._reaper_loop())
            # One-shot orphan reconciliation on startup
            self._manager._reconcile_task = asyncio.create_task(self._manager._reconcile_orphans())
            # Durable rows that survived the restart are dispatched once the
            # loop runs; the dependency coordinator rebuilds its per-scope
            # schedule from the same rows (after ``WaitLedger.rebuild`` ran in
            # ``open_default_store``) and the pump is armed for its first
            # deadline.
            self._manager._admission.taskq_boot_dispatch()
            self._manager._taskq_pump()

    # ── taskq pump: dependency coordinator + wait deadlines ──────────────────

    def _dependency_coordinator_impl(self) -> Any:
        """The manager's ONE dependency coordinator (``taskq.dependency``), or None.

        Built lazily from ``agent.dependency_*`` on first use, over the same
        store the admission glue writes, and registered process-wide so the
        main chat can read its scope schedules. None without a durable store:
        the coordinator's whole point is a schedule that survives the run, so
        with the queue disabled the run loop keeps its in-turn ladder.
        """
        return self.taskq_coordinator()

    def taskq_coordinator(self) -> "_dependency.DependencyCoordinator | None":
        """Build the manager's ONE coordinator, or return the built one.

        The FIRST build reads every waiting row (``rebuild``), so a coroutine
        caller takes ``ensure_coordinator_async`` /
        ``SubagentManager.dependency_coordinator_async`` instead of this entry.
        """
        existing = getattr(self._manager, "_taskq_dependency_coordinator", None)
        if existing is not None:
            return existing
        store = self._manager._admission.taskq_store()
        if store is None:
            return None
        from kiro_crew.on_loop_db import OnLoopStoreError
        from kiro_crew.taskq import dependency as _dependency

        try:
            from kiro_crew.config.loader import KiroCrewConfig

            agent_cfg: Any = KiroCrewConfig.load().agent
        except Exception:
            agent_cfg = None
        coordinator = _dependency.coordinator_from_config(
            store,
            agent_cfg,
            capacity=lambda: max(1, int(self._manager._max_concurrent)),
            on_wake=self.taskq_on_wake,
            wake_through=self.taskq_wake_through,
            on_fail=self.taskq_on_wait_failed,
        )
        try:
            restored = coordinator.rebuild()
        except OnLoopStoreError:
            # Not a rebuild failure: the guard's verdict names THIS caller as
            # the defect. Swallowing it would report a restored schedule of 0
            # and leave every waiter unscheduled with nothing said about why.
            raise
        except Exception:
            restored = 0
            _glue_logger.warning("dependency coordinator rebuild failed", exc_info=True)
        if restored:
            _glue_logger.info("dependency coordinator: %d waiter(s) restored", restored)
        setattr(self._manager, "_taskq_dependency_coordinator", coordinator)
        _dependency.register_coordinator(coordinator)
        return coordinator

    def taskq_wake_through(self, task_id: str, generation: int | None) -> bool:
        """Coordinator seam: a LIVE run that yielded its lane slot re-enters
        through admission (FIFO, capacity, stagger) -- never a direct wake.

        Returns True when this manager owns the run and queued its resume;
        the coordinator then writes nothing but the wake event. False hands
        the row back to the coordinator (parked row, or a run that is gone).
        """
        info = self._manager._agents.get(task_id)
        if info is None or info.done or info.reaped or not info._slot_released:
            return False
        if generation is not None and info._taskq_generation not in (0, generation):
            return False
        return self._manager._admission.request_resume(
            info, reason="dependency scope recovered; resumed through admission"
        )

    def taskq_on_wake(self, task_id: str) -> None:
        """Coordinator woke a PARKED row (``retry_wait -> queued``): arm the pump."""
        if task_id in self._manager._agents:
            return  # a live run's wake went through ``taskq_wake_through``
        try:
            _asyncio.get_event_loop().call_later(0.0, self._manager._drain_queue)
        except RuntimeError:
            pass

    def taskq_on_wait_failed(self, task_id: str, reason: str) -> None:
        """Coordinator failed a scope: release the run blocked on its wake."""
        info = self._manager._agents.get(task_id)
        if info is None or info.done:
            return
        info._wait_failed = str(reason or "dependency wait failed")
        event = getattr(info, "_resume_event", None)
        if event is not None:
            event.set()

    def _taskq_pump_impl(self) -> None:
        """One pump pass: replay owed terminal writes, expire wait deadlines, tick
        due dependency scopes, re-arm.

        Runs from every reaper sweep as the backstop and re-arms itself with a
        one-shot timer at the coordinator's next ``retry_at`` so a scope is
        woken when it is due, not on the next 60s sweep. A request arriving while
        a sweep is in flight is coalesced (:meth:`taskq_sweep`), never dropped:
        such a request is a park that has just written an instant the pass in
        flight cannot see.
        """
        self.taskq_pump()

    def taskq_pump(self) -> None:
        admission = self._manager._admission
        store = admission.taskq_store()
        try:
            loop = _asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and store is not None and type(admission).pump_off_loop:
            pending = getattr(self._manager, "_taskq_tick_task", None)
            if pending is not None and not pending.done():
                setattr(self._manager, "_taskq_tick_again", True)
                return
            setattr(self._manager, "_taskq_tick_again", False)
            setattr(
                self._manager,
                "_taskq_tick_task",
                admission.track_store_task(loop.create_task(self.taskq_sweep(store))),
            )
            return
        self.taskq_retry_terminal_writes()
        try:
            admission.taskq_expire_waits()
        except Exception:
            _glue_logger.debug("taskq: wait expiry failed", exc_info=True)
        coordinator = self.taskq_coordinator()
        if coordinator is None:
            # No shared schedule: the runner adapters' time-based waits
            # (TaskRunner steps / workflow calls parked in ``retry_wait``) are
            # woken by their own ledger tick from this same sweep.
            runner_tick = getattr(self._manager, "_runner_admission_tick", None)
            if runner_tick is not None:
                try:
                    runner_tick()
                except Exception:
                    _glue_logger.debug("taskq: runner admission tick failed", exc_info=True)
            return
        try:
            woken = coordinator.tick()
        except Exception:
            _glue_logger.warning("dependency coordinator tick failed", exc_info=True)
            woken = []
        self.taskq_arm_tick(woken, coordinator.next_deadline())

    async def taskq_sweep(self, store: "_taskq.TaskStore") -> None:
        """The pump's off-loop sweeps: one pass, plus one more for a request that
        arrived while a pass was running.

        A request landing mid-sweep is a run that just parked and wrote a NEW
        ``retry_at`` (``run_yields.py``'s dependency park), while the pass in flight
        arms from the deadline it has already read. Without the extra pass that
        scope's instant is armed by nobody and every waiter behind it waits for
        the 60s reaper sweep. Coalescing here, in the SAME task, because the
        entry point sees this task as still active and can schedule nothing --
        exactly the dispatch pump's ``_drain_again`` shape.
        """
        while True:
            setattr(self._manager, "_taskq_tick_again", False)
            await self.taskq_sweep_pass(store)
            if not getattr(self._manager, "_taskq_tick_again", False):
                return

    async def taskq_sweep_pass(self, store: "_taskq.TaskStore") -> None:
        """One pass: replay owed terminal writes, expire wait deadlines, tick due
        dependency scopes, re-arm -- every store call on the writer thread."""
        admission = self._manager._admission
        try:
            await store.run(self.taskq_retry_terminal_writes)
            admission.taskq_expire_waits_apply(await store.run(admission.taskq_expire_waits_store))
            await admission.ensure_coordinator_async()
            coordinator = self.taskq_coordinator()
            if coordinator is None:
                return
            callbacks: list[Any] = []
            # A run still parking counts: its report can reach the writer thread
            # ahead of this tick before ``yield_slot`` has set ``_slot_released``.
            # ``or None`` is the generation the park's report recorded
            # (``_dependency_verdict``), so a run with no row matches its waiter.
            live_waiters = frozenset(
                (task_id, info._taskq_generation or None)
                for task_id, info in self._manager._agents.items()
                if not info.done
                and not info.reaped
                and (info._slot_released or info._dependency_parking)
            )
            woken = await store.run(
                coordinator.tick, callbacks=callbacks, live_waiters=live_waiters
            )
            deadline = await store.run(coordinator.next_deadline)
            for callback in callbacks:
                callback()
            self.taskq_arm_tick(woken, deadline)
        except Exception:
            _glue_logger.warning("taskq: dependency pump failed", exc_info=True)

    def taskq_retry_terminal_writes(self) -> int:
        """Replay the runner admission's owed terminal writes; 0 when none are.

        A terminal write the store refused keeps its row ``running`` under this
        incarnation's lease, and a running row is claimable by nobody, so the
        replay is the only thing that ends the task before a restart. The pump
        owns it in every mode because a bound coordinator is what stops
        ``RunnerAdmission.tick`` -- the adapter's own replay -- ever running
        again. Called on the store's writer thread by :meth:`taskq_sweep_pass`.
        """
        retry = getattr(self._manager, "_runner_terminal_write_retry", None)
        if retry is None:
            return 0
        try:
            return int(retry())
        except Exception:
            _glue_logger.debug("taskq: terminal write replay failed", exc_info=True)
            return 0

    def taskq_arm_tick(self, woken: list[str], deadline: float | None) -> None:
        """Apply the worker's result and re-arm its next loop-owned timer."""
        if woken:
            _glue_logger.info("dependency coordinator woke %d waiter(s)", len(woken))
        if deadline is None:
            return
        delay = max(0.05, deadline - _time.time())
        try:
            loop = _asyncio.get_event_loop()
        except RuntimeError:
            return
        pending = getattr(self._manager, "_taskq_pump_timer", None)
        if pending is not None and not pending.cancelled():
            when = pending.when()
            now_loop = loop.time()
            if now_loop < when <= now_loop + delay:
                return  # an earlier (or equal) timer is still armed
        # A later timer that is still armed simply fires a harmless extra pass;
        # the earlier deadline gets its own one-shot.
        setattr(self._manager, "_taskq_pump_timer", loop.call_later(delay, self._taskq_pump_fired))

    def _taskq_pump_fired(self) -> None:
        """The armed one-shot's callback: this handle is SPENT before the pass runs.

        asyncio runs a timer whose ``when`` is within the loop's clock resolution of
        now -- 15.625 ms wherever ``monotonic()`` rides the system tick, against ~1 ns
        on Linux -- so a pass re-entering through this handle would read its own
        ``when`` as a still-armed timer and arm nothing for the next rung. The
        one-shot is the only tick between reaper sweeps, so every waiter behind that
        scope would then wait for a sweep, or forever in a process with no reaper.
        Clearing the handle before the pass states that a fired timer is spent, which
        arm time cannot tell from a handle that is still to fire.
        """
        setattr(self._manager, "_taskq_pump_timer", None)
        self.taskq_pump()

    async def _reconcile_orphans_impl(self) -> None:
        """Scan for orphaned agent folders from a prior gateway run.

        For each orphan (folder with state.json but no tombstone.json
        and not tracked in ``_agents``):
        - PID alive → SIGKILL, tombstone (gateway_restart)
        - PID dead + result → tombstone (gateway_restart, delivered)
        - PID dead + no result → tombstone (gateway_restart, notification_pending)

        A surviving ``result.txt`` is classified further by
        :func:`tombstone_recovery_action`: a whole answer, or a fragment the
        restart cut off mid-turn.

        Every orphan's process is ended before any notice goes out. On a manager
        built with ``hold_orphan_notices`` the notices then wait for
        :meth:`release_orphan_notices`: the gateway calls it once the dashboard
        has restored the tabs they are injected into, and before that every
        notice would find no tab and fall back to the owner DM. The wait is
        bounded by ``_ORPHAN_NOTICE_HOLD_SECS``. Released or timed out, the
        notices then go out by the rules below, the digest DM included. A sweep
        cancelled while it waits writes no tombstone, so the next start
        announces those runs.
        """
        from kiro_crew.subagent_manager.monitoring import _ORPHAN_NOTICE_HOLD_SECS

        try:
            await self._manager._end_leaked_processes()
        except Exception:
            logger.warning("Ending leaked subagent processes failed", exc_info=True)
        # The runs the last planned restart (or a stop before an update) cut, taken
        # once whether or not any is still an orphan. Imported here: an ``_impl``
        # runs on the subagent module's globals.
        from kiro_crew import subagent_restart_resume

        resume_ids = await subagent_restart_resume.take_for_boot()
        try:

            orphans = list_orphans()
            if not orphans:
                return
            logger.info("Reconciling %d orphaned subagent(s)", len(orphans))
            processed = 0
            # What each orphan's notice and tombstone are built from, collected
            # while its process is ended so that no process waits on the notice
            # hold below.
            reconciled: list[tuple[str, dict, bool, dict[str, Any]]] = []
            for state in orphans:
                agent_id = state.get("id", "")
                if not agent_id or agent_id in self._manager._agents:
                    continue  # tracked in current run, skip
                try:
                    pid = state.get("pid")
                    recovery = tombstone_recovery_action(agent_id, state)
                    has_result = recovery != "notification_pending"
                    if pid:
                        await self._manager._end_orphan_process(
                            agent_id,
                            state,
                            reason=f"orphaned subagent {agent_id} from a prior gateway run",
                        )

                    # The tombstone excludes the folder from every later
                    # reconciliation, so it is written only once the notice is
                    # recorded: by _notify_orphan when a slot took it, or after the
                    # digest below for a notice bound for the owner DM. A notice
                    # that is not recorded leaves the folder to the next start,
                    # which announces the run again rather than never.
                    tombstone: dict[str, Any] = {
                        "cause": "gateway_restart",
                        "recovery_action": recovery,
                        **orphan_carried_fields(state),
                        # A run that finished is completed, whichever reader
                        # asks: the panel, this notice and the task queue.
                        **({"outcome": "completed"} if result_is_whole(state) else {}),
                    }

                    # Retain-by-default: session files are deliberately NOT
                    # deleted here — an orphaned run's transcript is still
                    # spawn_continue resume material after the restart. The
                    # tombstone pruner owns deletion (with the keep guard for
                    # promoted conversations).

                    logger.info(
                        "Reconciled orphan %s: recovery=%s, pid=%s, has_result=%s",
                        agent_id,
                        recovery,
                        pid,
                        has_result,
                    )
                    reconciled.append((agent_id, state, has_result, tombstone))
                except Exception:
                    logger.warning("Failed to reconcile orphan %s", agent_id, exc_info=True)

                # Rate limit: yield to event loop every 50 entries
                processed += 1
                if processed % 50 == 0:
                    await asyncio.sleep(0)

            gate = getattr(self._manager, "_orphan_notice_gate", None)
            if reconciled and gate is not None and not gate.is_set():
                try:
                    await asyncio.wait_for(gate.wait(), timeout=_ORPHAN_NOTICE_HOLD_SECS)
                except asyncio.TimeoutError:
                    logger.warning(
                        "Orphan notices held %.0fs with no release from the gateway; "
                        "sending them to the tabs back so far and the owner DM",
                        _ORPHAN_NOTICE_HOLD_SECS,
                    )

            # DM-fallback messages are DIGESTED: collected across the whole
            # scan and delivered as ONE message at the end — a restart with N
            # in-flight agents must never produce N pings. (The session-
            # injection path batches naturally via the parent slot's pending-
            # failures drain.)
            dm_pending: list[str] = []
            # Written after the scan: a DM-bound notice's tombstone waits for the
            # digest DM below, and a run whose notifier raised is tombstoned with them.
            held_tombstones: list[tuple[str, dict[str, Any]]] = []

            def _tombstone_unless_present(agent_id: str, fields: dict[str, Any]) -> None:
                from kiro_crew.subagent_persistence import read_tombstone

                if read_tombstone(agent_id) is None:
                    write_tombstone(agent_id, **fields)

            for agent_id, state, has_result, tombstone in reconciled:
                # A recorded run whose conversation survived continues instead of
                # being announced lost; its parent chat gets one line saying so.
                if agent_id in resume_ids and await subagent_restart_resume.resume_and_settle(
                    self._manager, agent_id, state, tombstone
                ):
                    continue
                # Notify user about the orphaned agent. Injection happens
                # per-orphan (it rides the parent slot's batched pending-
                # failures queue); DM fallback is deferred to the digest.
                try:
                    undelivered = await self._manager._notify_orphan(agent_id, state, has_result)
                    if undelivered == ORPHAN_NOTICE_OWED:
                        # Queued for the parent agent with its tombstone, which
                        # the drain of the notice writes: no DM and no write here.
                        pass
                    elif undelivered:
                        dm_pending.append(undelivered)
                        held_tombstones.append((agent_id, tombstone))
                    else:
                        # A slot took the notice: _notify_orphan writes its
                        # delivered tombstone after the injection. When none
                        # landed, this boot's own is written, as before.
                        try:
                            await asyncio.to_thread(_tombstone_unless_present, agent_id, tombstone)
                        except Exception:
                            logger.debug("Failed to tombstone orphan %s", agent_id, exc_info=True)
                except Exception:
                    logger.debug("Notification failed for orphan %s", agent_id, exc_info=True)
                    # A notifier that raises would raise again at every start,
                    # so the run is tombstoned as before, after the scan; only a
                    # process that dies first leaves it to the next start.
                    held_tombstones.append((agent_id, tombstone))

                # The same yield as the scan above: a notice for a parent with no
                # tab awaits nothing.
                processed += 1
                if processed % 50 == 0:
                    await asyncio.sleep(0)

            # Single digest for everything the injection path couldn't deliver.
            if dm_pending:
                if len(dm_pending) == 1:
                    digest = dm_pending[0]
                else:
                    digest = (
                        f"[Subagent restart digest] {len(dm_pending)} subagent(s) "
                        f"orphaned by a gateway restart:\n\n" + "\n\n".join(dm_pending)
                    )
                try:
                    await self._manager._send_orphan_slack_dm(digest)
                except Exception:
                    # Raised rather than died: tombstoned as before. A process that
                    # dies before the DM leaves these runs to the next start.
                    logger.debug("Orphan digest DM failed", exc_info=True)
            for agent_id, tombstone in held_tombstones:
                try:
                    # Off the loop: this writes a file and reads any existing
                    # tombstone to preserve a recorded terminal outcome.
                    await asyncio.to_thread(write_tombstone, agent_id, **tombstone)
                except Exception:
                    logger.debug("Failed to tombstone orphan %s", agent_id, exc_info=True)
        except Exception:
            logger.warning("Orphan reconciliation failed", exc_info=True)

    async def _end_leaked_processes_impl(self) -> None:
        """End the processes a prior gateway run's kills left standing, without a notice.

        A run whose own teardown (or reap) could not kill its process was
        tombstoned with ``leaked_process``. A completed run gets that tombstone
        only once the parent acknowledged its completion; any other ending's is
        its terminal record, written before the report (a report the shutdown
        drain abandons clears it, which hands the run to :func:`list_orphans`
        instead). Either way the parent holds the outcome, and announcing it
        here would hand over the same completion a second time. The process is still owed its end, so it gets the same
        guarded kill an orphan gets. The flag is dropped once nothing is left
        to try -- the kill landed, the process is gone, or the lease table
        refused it because other tenants hold it -- and kept after a kill that
        failed, so the next start tries again.
        """
        for state in await asyncio.to_thread(list_leaked_processes):
            agent_id = state.get("id", "")
            if not agent_id or agent_id in self._manager._agents:
                continue
            try:
                outcome = await self._manager._end_orphan_process(
                    agent_id,
                    state,
                    reason=f"subagent {agent_id}'s process outlived its kill in a prior gateway run",
                )
                if outcome == "unverified":
                    # The pid is live but cannot be shown to be the run's (no
                    # /proc, or a process started after the recorded spawn).
                    # Nothing was signalled, and the next start would read the
                    # same answer, so the flag goes -- but the log says a
                    # process may still be running rather than that none is.
                    logger.warning(
                        "Leaked process of subagent %s not ended: pid=%s is running but "
                        "cannot be verified as the run's; it may still be running",
                        agent_id,
                        state.get("pid"),
                    )
                elif outcome == "failed":
                    logger.warning(
                        "Leaked process of subagent %s not ended: the kill of pid=%s failed; "
                        "the next start tries again",
                        agent_id,
                        state.get("pid"),
                    )
                elif outcome == "refused":
                    logger.info(
                        "Leaked process of subagent %s left running: the lease table refused "
                        "the kill of pid=%s because other tenants hold it",
                        agent_id,
                        state.get("pid"),
                    )
                elif outcome == "killed":
                    logger.info(
                        "Ended leaked process of subagent %s: pid=%s",
                        agent_id,
                        state.get("pid"),
                    )
                elif state.get("pid"):
                    logger.info(
                        "Leaked process of subagent %s already gone: pid=%s is not running",
                        agent_id,
                        state.get("pid"),
                    )
                else:
                    logger.warning(
                        "Leaked process of subagent %s cannot be ended: its state record "
                        "names no pid; dropping the flag",
                        agent_id,
                    )
                if outcome != "failed":
                    await asyncio.to_thread(clear_leaked_process, agent_id)
            except Exception:
                logger.warning("Failed to end leaked process of %s", agent_id, exc_info=True)

    async def _end_orphan_process_impl(
        self, agent_id: str, state: dict, *, reason: str
    ) -> str | None:
        """End the process a prior gateway run's record names, and audit what happened.

        Returns the audited outcome -- ``killed``, ``refused`` or ``failed`` --
        ``unverified`` when the recorded pid is running but cannot be shown to be
        the run's (``_is_orphan_process`` is False: no ``/proc`` on this
        platform, an unreadable start time, or a process started after the
        recorded spawn: a recycled pid), so nothing was signalled, or None when the recorded pid is not
        running, so there was nothing to end.
        """
        # Imported HERE, not at this module's top, and structurally required
        # rather than a style choice: ``bind_component_globals`` rebuilds every
        # ``*_impl`` with ``subagent``'s module dict as its ``__globals__``
        # (``subagent_manager/_component.py``), whose own docstring states the
        # consequence -- "an import at the top of its defining module is inert
        # for it. Every global it loads must resolve in ``namespace`` -- add the
        # name there, or import it inside the function." A top-level import here
        # would raise NameError at the first call. ABSOLUTE, because the rebound
        # function's package is ``kiro_crew`` -- a relative import resolves
        # against that and walks off the top of the package.
        from kiro_crew.process_identity import teardown_barriers
        from kiro_crew.runtime_ownership import authorize_runtime_kill

        pid = state.get("pid")
        if not pid or not self._manager._is_pid_alive(pid):
            return None
        # Stays ``unverified`` unless the identity check below passes: a live
        # pid it cannot vouch for was not signalled, which is not "not running".
        outcome: str | None = "unverified"
        # Use pid_recorded_at (when PID was actually written) instead of
        # started (folder creation time) to avoid false negatives under load
        pid_recorded_at = state.get("pid_recorded_at", state.get("started", 0))
        if self._manager._is_orphan_process(pid, pid_recorded_at):
            # ``state.json`` is a record this run wrote before the
            # restart, and it says nothing about who is using the
            # process NOW. A shared runtime carries the parent and
            # every sibling sub-agent on one pid, so a per-run file
            # naming it is not authority to end it: the lease table
            # is, and it is the only thing that can see the tenants
            # this file never knew about.
            #
            # A refused kill still leaves the run tombstoned by the
            # caller. That is the point: this run is over either way,
            # and the tombstone is what says so. What the refusal
            # prevents is ending a process the tombstone has no claim on.
            authorized = authorize_runtime_kill(
                pid,
                reason=reason,
                caller="subagent_manager.reconcile_orphans",
            )
            # Awaited: the Windows arm is a taskkill spawn that
            # waits on the target, kept off the loop. Behind a barrier,
            # because the tree kill re-reads and walks before signalling
            # and a shared turn can claim a tenancy in that window.
            with teardown_barriers([pid] if authorized else [], who="Reaper") as barriered:
                kill_failed = (
                    await self._manager._kill_orphan_pid(pid) if authorized and barriered else None
                )
            try:
                # Never ``killed`` for a process the kill
                # left standing: the caller tombstones the
                # run either way, so this row is the only
                # place the process's fate is recorded. A
                # refusal and a failed signal are separate
                # outcomes because only one of them means
                # something tried and could not.
                #
                # TWO ways to be refused, and both must read as
                # one: the gate declining, and the teardown
                # barrier declining because a tenant arrived
                # after it allowed. The second leaves
                # ``kill_failed`` None -- no signal was even
                # attempted -- which is indistinguishable from a
                # clean kill by that field alone.
                if not authorized or not barriered:
                    outcome = "refused"
                elif kill_failed is None:
                    outcome = "killed"
                else:
                    outcome = "failed"
                sel().log_tool_invocation(
                    session_key=f"subagent:{agent_id}",
                    source="subagent",
                    tool_name="orphan_reconcile_kill",
                    outcome=outcome,
                    error=kill_failed or "",
                    metadata={"subagent_id": agent_id, "pid": pid},
                )
            except Exception:
                logger.debug("SEL audit failed for orphan %s", agent_id)
        return outcome

    async def _notify_orphan_impl(self, agent_id: str, state: dict, has_result: bool) -> str | None:
        """Notify user about an orphaned subagent.

        1. Try session injection if parent session still exists (delivered
           messages return ``None``; a notice the slot queued together with
           its tombstone returns ``ORPHAN_NOTICE_OWED``, and the drain of the
           notice writes that tombstone).
        2. Otherwise return the redacted message so the caller can batch all
           undelivered notifications into a SINGLE digest DM — never N pings.

        Which notice is decided by the run's own record (``result_is_whole``)
        and whether ``result.txt`` holds text (*has_result*): the same facts
        ``tombstone_recovery_action`` and the task queue's boot probe read, so
        the three cannot disagree.
        """
        # Imported here: an ``_impl`` runs on the subagent module's globals.
        from kiro_crew.preview_text import clip_preview

        task_preview = clip_preview(_redact(state.get("task", "") or ""), 100)
        parent_session = state.get("parent_session", "")
        # Off the loop: the display path resolves the run directory (a realpath).
        run_dir = await asyncio.to_thread(agent_dir_for_display, agent_id)
        result_path = str(run_dir / "result.txt")

        if result_is_whole(state):
            # A run that finished before the restart, caught before delivery:
            # completed (ok, and the word the prose carries is derived from that),
            # as its tombstone and task row record it. The note says why it
            # arrives late.
            word, note, outcome = "completed", "finished before gateway restart", OUTCOME_OK
            lines = (
                [f"Result saved at: `{result_path}`", "Use the read tool to retrieve it."]
                if has_result
                else ["It finished before the restart without writing any text."]
            )
            # The live completion's watchdog warning, read back from the record.
            stale = SubagentInfo.stale_turn_end_note_from_state(state)
            if stale:
                lines.append(f"Warning: Agent `{agent_id}` {stale}")
        elif has_result:
            # Interrupted, and the note has to carry it: the wording is all that
            # stops a parent from acting on an opening sentence as though it
            # were a finding.
            word, note, outcome = (
                "interrupted",
                "cut off mid-turn by gateway restart",
                OUTCOME_INTERRUPTED,
            )
            lines = [
                f"Partial output saved at: `{result_path}`",
                "It stops wherever the restart landed — read it as an unfinished "
                "fragment, not as the agent's answer.",
            ]
        else:
            word, note, outcome = "failed", "lost to gateway restart", OUTCOME_FAILED
            lines = ["No result was captured before the restart."]
        if not result_is_whole(state):
            # An unfinished run is not no work, whether or not it streamed any
            # text first: a long run cut off mid-turn has usually streamed some,
            # and its conversation is exactly as resumable as one that streamed
            # none. When it is still on disk the parent is told how far the run
            # got and how to resume it. The probe stats session files under
            # KIRO_HOME, which can be network-backed, so it runs off the loop
            # like this module's other file reads.
            resume = await asyncio.get_running_loop().run_in_executor(
                maintenance_executor(), orphan_resume_hint, agent_id, state
            )
            if resume:
                lines.append(resume)
        # The task preview is cut at 100 characters, so a worktree the task text
        # names is cut with it. The run's recorded working directory is the whole
        # path, and it is what the parent needs to find the run's files again.
        cwd = state.get("cwd")
        worktree = [f"Worktree: `{cwd}`"] if isinstance(cwd, str) and cwd.strip() else []
        msg = "\n".join(
            [
                SUBAGENT_COMPLETION_PREFIX,
                f"Agent `{agent_id}` {word}: {note}",
                f"Task: {task_preview}",
                *worktree,
                *lines,
            ]
        )
        row_meta = single_completion_meta(
            agent_id=agent_id,
            outcome=outcome,
            task=task_preview,
            note=note,
            requested_model=str(state.get("requested_model") or ""),
            resolved_model=str(state.get("resolved_model") or ""),
        )

        # Redact before any delivery path (injection or Slack DM)
        msg = _redact(msg)

        # Try session injection first. The question is whether a tab is OPEN to
        # receive the notice, not where the conversation started — a channel-born
        # parent keeps its channel session key while its tab is open, and with no
        # tab the digest DM below is the only surface.
        if has_dashboard_surface(parent_session):
            # The record a notice leaves once the parent agent has it. It is written
            # after the notice, so no earlier tombstone carries the outcome forward:
            # it is stated here. The slot ledger holds it in memory until the notice
            # drains, so its fields are bounded as they are built.
            fields = {
                "recovery_action": "delivered",
                **orphan_carried_fields(state),
                **({"outcome": "completed"} if result_is_whole(state) else {}),
            }
            try:
                # A gateway that queues the notice in memory takes the record as a
                # debt the drain settles, so a restart before then leaves the run to
                # the next start.
                injected = await self._manager._try_inject_orphan_notification(
                    parent_session,
                    msg,
                    row_meta,
                    delivery=SubagentDelivery(
                        agent_id, 0.0, 0.0, tombstone={"cause": "gateway_restart", **fields}
                    ),
                )
                if injected == ORPHAN_NOTICE_OWED:
                    # No tombstone exists yet (the scan writes one only after a
                    # notice is recorded), and the drain of the queued notice
                    # writes the one it owes, so none is written here.
                    return ORPHAN_NOTICE_OWED
                if injected:
                    # Update tombstone recovery_action
                    try:
                        # Off the loop, same reason as the reconciliation write.
                        await asyncio.to_thread(
                            write_tombstone, agent_id, cause="gateway_restart", **fields
                        )
                    except Exception:
                        pass
                    return None
            except Exception:
                logger.debug("Injection failed for orphan %s", agent_id, exc_info=True)

        # Undelivered: hand back for the caller's single digest DM.
        return msg

    async def _try_inject_orphan_notification_impl(
        self,
        parent_session: str,
        msg: str,
        meta: dict | None = None,
        delivery: "SubagentDelivery | None" = None,
        *,
        visible: bool = True,
    ) -> bool | str:
        """Try to inject a message into the parent dashboard session.

        Delegates to the gateway-wired ``on_orphan_notify`` callback, which
        appends the (already-redacted) message to the parent slot's transcript
        and queues it into ``slot._pending_subagent_failures`` so the LLM
        learns about the orphan on its next turn. Returns True if delivered,
        and ``ORPHAN_NOTICE_OWED`` when the callback also took *delivery*, the
        tombstone the queued notice owes. ``visible=False`` queues it for the
        LLM only, with no transcript row.

        ``meta`` carries the structured completion facts for the dashboard card
        so the orphan row renders without re-parsing its prose header.
        """
        if self._manager._on_orphan_notify is None:
            return False
        try:
            if not visible:
                verdict = await self._manager._on_orphan_notify(
                    parent_session, msg, meta, visible=False
                )
            elif delivery is None:
                verdict = await self._manager._on_orphan_notify(parent_session, msg, meta)
            else:
                verdict = await self._manager._on_orphan_notify(
                    parent_session, msg, meta, delivery=delivery
                )
            delivered = bool(verdict)
        except Exception:
            logger.debug("on_orphan_notify raised for %s", parent_session, exc_info=True)
            return False
        if delivered:
            try:
                sel().log_api_access(
                    caller=parent_session,
                    operation="subagent.orphan_notification_injected",
                    outcome="ok",
                    source="subagent",
                )
            except Exception:
                logger.debug("SEL audit for orphan injection failed", exc_info=True)
        if delivered and verdict == ORPHAN_NOTICE_OWED:
            return ORPHAN_NOTICE_OWED
        return delivered

    async def _send_orphan_slack_dm_impl(self, msg: str) -> None:
        """Deliver an orphan notification via the owner DM / notification path.

        Delegates to the gateway-wired ``on_orphan_dm`` callback (Slack DM +
        dashboard notification). Falls back to a log line when no callback is
        wired (e.g. slack-only setups constructed without the gateway hooks).
        """
        if self._manager._on_orphan_dm is not None:
            try:
                delivered = bool(await self._manager._on_orphan_dm(msg))
                if delivered:
                    return
            except Exception:
                logger.debug("on_orphan_dm raised", exc_info=True)
        # The log line is the only copy of the notice here, so it carries all of
        # it: the result path and worktree sit past the first 200 characters. The
        # caller redacts each notice before it reaches this method.
        logger.warning("Orphan notification (no delivery channel wired): %s", msg)

    def _live_shared_count_impl(self, pid: int | None, agents: "list[SubagentInfo]") -> int:
        """Count live session-shared subagents sharing runtime *pid* (>= 1).

        Averages the shared AcpRuntime's measured RSS/CPU across the
        sessions currently running inside it, so each shared subagent is charged
        an empirical per-session share rather than the whole process.

        *agents* is the registry snapshot the caller already took, and is
        required: the sole caller runs on a worker thread (see
        ``_sample_live_costs``), where iterating the live registry would raise
        ``RuntimeError`` the moment the event loop registered or evicted an
        agent. An on-loop caller passes ``list(self._agents.values())``.
        """
        if not pid:
            return 1
        n = sum(1 for a in agents if not a.done and a._session_sharing and a._pid == pid)
        return n if n > 0 else 1

    def _sample_live_costs_impl(self) -> None:
        """Sample high-water RSS/CPU for each live agent (reaper-loop piggyback).

        Updates per-run peaks on ``SubagentInfo`` (dynamic-subagent-sizing.md
        *Learned Per-Agent Cost*). RSS is the subtree VmRSS in GB; CPU is cores used since the last
        sample = Δ(utime+stime jiffies) / (CLK_TCK × Δt). The first sample only
        seeds the CPU baseline (no delta yet). Best-effort: a dead/unreadable
        pid is simply skipped.

        BLOCKING, and therefore off-loop: every dedicated run, and every runtime
        its session-shared runs share, costs ONE ``/proc`` subtree walk
        (:func:`_proc_subtree_sample`, which returns RSS, CPU
        jiffies and the process/stub counts from a single frontier), so the
        caller hands this to :func:`maintenance_executor` and the body must stay
        thread-safe. Concretely that means it takes ONE snapshot of the agent
        registry up front and derives everything, sharer counts included, from
        that list: iterating the live dict from a worker thread would raise
        ``RuntimeError`` the moment the event loop registered or evicted an
        agent mid-sweep. Writes are plain float/int field assignments on
        ``SubagentInfo``, which the surface only ever reads.
        """
        now = time.monotonic()
        agents = list(self._manager._agents.values())
        # Sessions that shared children run on, by their parent's session key: a
        # dedicated run that is one of these carries its children's sessions --
        # and their per-session MCP servers -- in its own process tree.
        hosting = {a.parent_session_key for a in agents if not a.done and a._session_sharing}
        # Every session-shared run reports its runtime's pid, and so does the
        # dedicated run hosting them, so one plain walk per pid per sweep answers
        # for all of them. Only a PSS read, which neither of those takes, walks alone.
        samples: dict[int, SubtreeSample] = {}
        for info in agents:
            # Generation first, then pid: a respawn after this read moves the
            # generation, so the recheck below drops a walk of the pid it replaced.
            generation = info._rss_generation
            pid = info._pid
            if info.done or not pid:
                continue
            # Session-shared subagents run inside the parent's AcpRuntime process;
            # every sharing subagent reports the SAME runtime PID, so naive
            # per-PID sampling would attribute the whole shared process to each
            # of them. Instead attribute the runtime's measured RSS/CPU divided
            # by the number of concurrently-live shared sessions on that PID — an
            # empirical per-session average, not a guessed constant
            # (dynamic-subagent-sizing.md *Session-shared sub-agents (AcpRuntime)*).
            #
            # Sole tenant of its own process: the subtree reading IS this run's,
            # which is a share of one.
            shared_n = self._manager._live_shared_count(pid, agents) if info._session_sharing else 1
            # Settled-runtime reading (docs/system-specs/modules/subagent.md
            # *Memory guard*, "The learned settled size"): the first
            # quiet sample of a DEDICATED process once its own session has
            # answered (``_first_stream_started``), with no tool in flight before
            # the read, none after it, and no activity during it (``_stall_gen``
            # unchanged; snapshot BEFORE the off-loop read, so a tool that started
            # or came and went during it voids the reading). That subtree is the
            # runtime itself -- kiro-cli and the MCP servers up at that moment --
            # not the builds or tests a tool launches, which is what
            # ``peak_rss_gb`` follows. Never a shared run (its pid's tree holds the
            # other tenants and the parent's own tools) nor a dedicated run whose
            # own children share its runtime (its tree holds theirs). Read in PSS
            # from the same walk, the unit the unlearned price is measured in:
            # summed RSS counts pages a tree of processes shares once per process.
            # Keyed on the LOCAL generation the recheck below proves current, so a
            # respawn re-captures for its fresh process and a reading of the dead
            # one is never stamped as the new one's. ``_inflight_tool`` is None
            # only when none of this agent's own calls is in flight, parallel
            # ones included.
            tool_before = info._inflight_tool
            stall_before = info._stall_gen
            want_settled = (
                not info._session_sharing
                and info._settled_rss_generation != generation
                and info._first_stream_started is not None
                and tool_before is None
                and (info.conversation_key or f"subagent:{info.id}") not in hosting
            )
            if want_settled:
                sample = _proc_subtree_sample(pid, pss=True)
            elif pid in samples:
                sample = samples[pid]
            else:
                sample = samples[pid] = _proc_subtree_sample(pid)
            if info._rss_generation != generation:
                # The run was respawned while this off-loop read was in flight:
                # the reading describes the dead process and must not settle
                # the one that replaced it.
                continue
            if sample.rss_kb > 0 and shared_n > 0:
                gb = (sample.rss_kb / (1024 * 1024)) / shared_n
                info.last_rss_gb = gb
                info._rss_samples += 1
                if gb > info.peak_rss_gb:
                    info.peak_rss_gb = gb
                if want_settled and info._inflight_tool is None and info._stall_gen == stall_before:
                    info.settled_rss_gb = sample.pss_kb / (1024 * 1024) if sample.pss_kb > 0 else gb
                    info._settled_rss_generation = generation
            info.last_procs = _attributed_count(sample.procs, shared_n, info.last_procs)
            info.last_stubs = _attributed_count(sample.matched, shared_n, info.last_stubs)
            jiffies = sample.jiffies
            if info._cpu_sample_ts > 0.0 and jiffies >= info._cpu_jiffies_prev and shared_n > 0:
                dt = now - info._cpu_sample_ts
                if dt > 0:
                    cores = ((jiffies - info._cpu_jiffies_prev) / (_CLK_TCK * dt)) / shared_n
                    info.last_cpu_cores = cores
                    if cores > info.peak_cpu_cores:
                        info.peak_cpu_cores = cores
            info._cpu_jiffies_prev = jiffies
            info._cpu_sample_ts = now

    def _record_cost_impl(self, info: SubagentInfo) -> None:
        """Persist this run's high-water RSS/CPU to the learned-cost store."""
        if info.peak_rss_gb <= 0 and info.peak_cpu_cores <= 0:
            return  # never sampled (e.g. finished before the first reaper sweep)
        try:
            append_cost_sample(
                _cost_bucket(
                    info.agent, info.execution_context, remote=bool(info._remote_workspace)
                ),
                info.peak_rss_gb,
                info.peak_cpu_cores,
                shared=bool(info._session_sharing),
                settled_gb=info.settled_rss_gb,
            )
            if info.settled_rss_gb > 0:
                self._manager._learned_settled_dirty = True
        except Exception:
            logger.debug("Failed to record subagent cost for %s", info.id, exc_info=True)

    def _refresh_learned_settled_impl(self) -> None:
        """Re-read the learned settled RSS per bucket into the manager's map.

        BLOCKING (it streams the cost log), so it runs on
        :func:`maintenance_executor` -- at reaper start and after every cost
        sweep -- and the admission gate only ever reads the map it leaves. The
        map is replaced whole, never mutated, so a reader on the loop sees one
        consistent version. An incomplete read (a refused or unreadable record)
        or a failed one keeps the figures it could not confirm, folded under the
        bucket bound, but only while the map rests on a read younger than
        ``SETTLED_SAMPLE_MAX_AGE_SECS``: past that, every reading behind a kept
        figure has expired, so the map is rebuilt from what this read saw. Runs
        after a run recorded a settled reading (or once at start), and otherwise
        every ``_SETTLED_REREAD_SECS``: readings expire with time, so the map
        changes even when no run records anything.
        """
        # Imported here: this method runs on the ``subagent`` facade's globals.
        from kiro_crew.subagent_cost import SETTLED_SAMPLE_MAX_AGE_SECS
        from kiro_crew.subagent_manager.monitoring import _SETTLED_REREAD_SECS

        mono = time.monotonic()
        last = self._manager._learned_settled_read_mono
        if (
            not self._manager._learned_settled_dirty
            and last is not None
            and mono - last < _SETTLED_REREAD_SECS
        ):
            return
        self._manager._learned_settled_dirty = False
        self._manager._learned_settled_read_mono = mono
        try:
            costs, complete = read_learned_costs_checked(
                "settled_gb",
                dedicated_only=True,
                max_age_secs=SETTLED_SAMPLE_MAX_AGE_SECS,
                now=time.time(),
            )
        except Exception:
            costs, complete = None, False
            logger.debug("learned settled RSS unreadable; keeping the previous map", exc_info=True)
        # When the oldest read the map may still hold figures from was taken.
        basis = self._manager._learned_settled_basis_mono
        if complete:
            self._manager._learned_settled_basis_mono = mono
            self._manager._learned_settled_gb = dict(costs or {})
            return
        if basis is not None and mono - basis >= SETTLED_SAMPLE_MAX_AGE_SECS:
            self._manager._learned_settled_basis_mono = mono
            self._manager._learned_settled_gb = cap_buckets(dict(costs or {}))
            return
        if basis is None:
            self._manager._learned_settled_basis_mono = mono
        if costs is not None:
            held = self._manager._learned_settled_gb
            self._manager._learned_settled_gb = cap_buckets({**held, **costs})

    async def _reaper_loop_impl(self) -> None:
        """Periodically force-kill subagents that exceed the timeout.

        Defense-in-depth: catches cases where ``asyncio.wait_for`` in
        ``_run()`` fails to fire (event-loop saturation, orphaned tasks,
        or ``reset()`` hanging in the finally block).
        """

        # Imported here: this method runs on the ``subagent`` facade's globals.
        from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

        compacted_identity: list[Any] = [None]

        async def compact_cost_log_off_loop(label: str = "") -> None:
            # Off the loop: the trim reads, fsyncs and replaces a file, and on a
            # slow, saturated disk that held the loop past the stall watchdog.
            # Not during shutdown: it is housekeeping the next start redoes.
            if self._manager._shutting_down:
                return
            try:
                await asyncio.get_running_loop().run_in_executor(
                    maintenance_executor(), compact_cost_log_when_changed, compacted_identity
                )
            except Exception:
                logger.debug("Reaper: %scost-log compaction failed", label, exc_info=True)

        # Startup FIFO trim (dynamic-subagent-sizing.md *Learned Per-Agent Cost*).
        await compact_cost_log_off_loop("startup ")
        # Seed the dedicated start projection before the first sweep, off-loop,
        # so the first interval after boot does not price at the start cost only.
        try:
            await asyncio.get_running_loop().run_in_executor(
                maintenance_executor(), self._manager._refresh_learned_settled
            )
        except Exception:
            logger.debug("Reaper: learned settled RSS seed failed", exc_info=True)
        while True:
            await asyncio.sleep(_REAPER_INTERVAL)
            now = time.time()
            # The ages that decide a reap or a release are measured on the
            # monotonic clock: a wall-clock step (an NTP correction, a manual
            # change) must not reap every healthy run, spare a stuck one, or
            # expire every continuable conversation at once.
            mono_now = time.monotonic()
            if not self._manager._conv_registry_rebuilt:
                # First pass after (re)start: re-seed the conversation TTL
                # registry from state.json so promoted conversations survive
                # a gateway restart under sweep ownership. The flag
                # is set only on SUCCESS — a failed rebuild retries on the
                # next sweep instead of silently leaving those conversations
                # orphaned until the next restart.
                try:
                    await self._manager._rebuild_conversation_registry()
                    self._manager._conv_registry_rebuilt = True
                except Exception:
                    logger.warning(
                        "Reaper: conversation registry rebuild failed — retrying next sweep",
                        exc_info=True,
                    )
            # Off the event loop: the sweep is several /proc walks per live agent,
            # and the reaper shares the loop with every chat turn and heartbeat.
            try:
                await asyncio.get_running_loop().run_in_executor(
                    maintenance_executor(), self._manager._sample_live_costs
                )
            except Exception:
                logger.debug("Reaper: live-cost sample failed", exc_info=True)
            try:
                await asyncio.get_running_loop().run_in_executor(
                    maintenance_executor(), self._manager._refresh_learned_settled
                )
            except Exception:
                logger.debug("Reaper: learned settled RSS refresh failed", exc_info=True)
            # Wave liveness backstop: reconcile waves wedged by submissions
            # lost before the process boundary (see _sweep_stuck_waves). The
            # progress stamps are monotonic readings, so the sweep takes
            # ``mono_now``, not ``now``.
            try:
                await self._manager._sweep_stuck_waves_async(mono_now)
            except Exception:
                logger.debug("Reaper: stuck-wave sweep failed", exc_info=True)
            # Digest hold deadline: release completed wave results that a
            # straggler (or a hung member) has been withholding. The hold stamp
            # is a monotonic reading, so the sweep takes ``mono_now``, not ``now``.
            try:
                await self._manager._sweep_digest_holds_async(mono_now)
            except Exception:
                logger.debug("Reaper: digest-hold sweep failed", exc_info=True)
            try:
                await self._manager._sweep_conversations_async(mono_now)
            except Exception:
                logger.debug("Reaper: conversation sweep failed", exc_info=True)
            # Wait deadlines + due dependency scopes: the pump's own one-shot
            # timer normally fires first; this sweep is the backstop.
            try:
                self._manager._taskq_pump()
            except Exception:
                logger.debug("Reaper: taskq pump failed", exc_info=True)
            # A store that failed to open is re-attempted here rather than at the
            # next restart: the conditions kept as a refusal (a lock, a busy or
            # full disk, a read-only mount) are transient, and while one stands
            # EVERY spawn is refused. Same rule as the conversation-registry
            # rebuild above, and its backoff deadline is what bounds the cost.
            try:
                self._manager._admission.taskq_reopen_if_due()
            except Exception:
                logger.debug("Reaper: task-store re-open failed", exc_info=True)
            # An owed-report replay the store refused is retried here; a no-op
            # once one replay has read every owed row.
            try:
                self._manager._admission.taskq_schedule_owed_replay()
            except Exception:
                logger.debug("Reaper: owed-report replay failed", exc_info=True)
            # A parent-end teardown whose store read was refused is swept again.
            try:
                await self._manager.retry_owed_teardown_sweeps()
            except Exception:
                logger.debug("Reaper: teardown store-sweep retry failed", exc_info=True)
            # A tombstone whose write failed (a full disk) is written once space
            # returns, so a run already reported is not reported again at the next
            # start. Off the loop: it writes files. Not during shutdown: cancel_all
            # retries before it re-admits undelivered runs to orphan recovery, and
            # a retry still writing when shutdown begins stops before its next write.
            from functools import partial

            from kiro_crew.subagent_persistence import has_owed_tombstones, retry_owed_tombstones

            if has_owed_tombstones() and not self._manager._shutting_down:
                try:
                    await asyncio.get_running_loop().run_in_executor(
                        maintenance_executor(),
                        partial(retry_owed_tombstones, stop=lambda: self._manager._shutting_down),
                    )
                except Exception:
                    logger.debug("Reaper: owed tombstone retry failed", exc_info=True)
            # Periodic FIFO trim (also bounds a long-running gateway).
            await compact_cost_log_off_loop()
            # A run parked on a wait whose own runtime died ends now, not at its wake.
            try:
                self._manager._run_events._release_dead_runtime_waits()
            except Exception:
                logger.debug("Reaper: dead-runtime wait release failed", exc_info=True)
            for agent_id, info in list(self._manager._agents.items()):
                if info.done or info._ending_claimed:
                    continue
                # Startup watchdog: a subagent that entered execution but is
                # still on turn 0 with no runtime PID after the startup window
                # is wedged in startup (e.g. a hung provider/ACP handshake that
                # never launches the child process). Reap it fast with a clear
                # "failed to start" error instead of burning the full deadline
                # and surfacing a misleading 30-minute turn-0 timeout.
                queued_for = self._start_queue_saturated_secs(info, now, mono_now)
                if queued_for:
                    logger.warning(
                        "Reaper: subagent %s never started: start queues saturated for %.0fs, "
                        "force-killing",
                        agent_id,
                        queued_for,
                    )
                    try:
                        await self._manager._force_reap(
                            agent_id,
                            info,
                            self._startup_elapsed(info, now, mono_now),
                            reason="start_queue_saturated",
                        )
                    except Exception:
                        logger.exception("Reaper: failed to reap %s", agent_id)
                    continue
                if self._manager._is_startup_stalled(info, now, mono_now):
                    # The in-startup population is diagnostic only: the
                    # deadline is the fixed ``_startup_deadline`` whatever the
                    # crowd, on a clock paused while queued (``_gate_exit_reset``).
                    logger.warning(
                        "Reaper: subagent %s failed to start within %ds "
                        "(turn 0, no runtime launched; %d other agent(s) in startup; "
                        "%d co-tenant frame(s) received), force-killing",
                        agent_id,
                        self._stamped_startup_deadline(info),
                        self._manager._startup_population(exclude=info),
                        info._startup_cotenant_frames,
                    )
                    try:
                        await self._manager._force_reap(
                            agent_id,
                            info,
                            self._startup_elapsed(info, now, mono_now),
                            reason="startup_timeout",
                        )
                    except Exception:
                        logger.exception("Reaper: failed to reap %s", agent_id)
                    continue
                if self._is_first_prompt_silent(info, now, mono_now):
                    # Imported here: this ``_impl`` resolves globals in ``subagent``.
                    from kiro_crew.subagent_manager.monitoring import _FIRST_PROMPT_SILENT_SECS

                    logger.warning(
                        "Reaper: subagent %s launched its runtime but nothing "
                        "answered its first prompt for %ds (turn 0), force-killing",
                        agent_id,
                        int(_FIRST_PROMPT_SILENT_SECS),
                    )
                    try:
                        await self._manager._force_reap(
                            agent_id,
                            info,
                            self._startup_elapsed(info, now, mono_now),
                            reason="startup_timeout",
                        )
                    except Exception:
                        logger.exception("Reaper: failed to reap %s", agent_id)
                    continue
                # Idle-stall detection (see _maybe_flag_stall). The main-agent
                # watchdog stack does not govern subagents; this is their
                # equivalent — surface a "stalled" UI signal well before the
                # 30-min ceiling. Surface-only: it never terminates the agent
                # (users close it from the UX), so we always fall through to
                # the wall-clock check below.
                await self._manager._maybe_flag_stall(agent_id, info, now)
                exec_started = info._exec_started_mono
                if exec_started is None:
                    # Not executing: parked at spawn approval, approved and
                    # waiting to be admitted into startup, or between the two
                    # attempts of a context-overflow cancel recovery, which
                    # clears the clock before the replacement waits for capacity.
                    # The clock is the registration age on the monotonic clock,
                    # like every other duration the reaper reads. A run parked before its
                    # first start has captured no deadline and is bounded by the
                    # live default; a run between attempts keeps the deadline it
                    # captured, so a reload during that wait cannot cut it.
                    # ``_force_reap`` words a parked reap as the parked state it
                    # is, not as an execution deadline.
                    elapsed = mono_now - info._started_mono
                else:
                    elapsed = mono_now - exec_started
                deadline = info.timeout_secs or self._manager._default_timeout
                if elapsed <= deadline:
                    continue
                logger.warning(
                    "Reaper: subagent %s exceeded %ds (ran %.0fs), force-killing",
                    agent_id,
                    deadline,
                    elapsed,
                )
                try:
                    await self._manager._force_reap(agent_id, info, elapsed)
                except Exception:
                    logger.exception("Reaper: failed to reap %s", agent_id)

            # Prune stale tombstoned folders (>7 days old). A refusal tombstone
            # is kept while its row is not durably terminal: it is the verdict
            # the boot reconcile settles the row on (``REFUSED``) and, once the
            # refusal was published on it, the only durable record of the
            # refusal, so a store wedged past the retention window must not
            # cost it. A store that cannot answer keeps it too.
            try:
                pruned = await asyncio.get_running_loop().run_in_executor(
                    maintenance_executor(),
                    prune_stale_tombstones,
                    7,
                    self._manager._result_ttl_secs,
                    self._refusal_tombstone_unsettled,
                )
                if pruned:
                    logger.info("Reaper: pruned %d stale tombstone(s)", pruned)
            except Exception:
                logger.debug("Reaper: tombstone pruning failed", exc_info=True)

    def _refusal_tombstone_unsettled(self, agent_id: str, tombstone: dict) -> bool:
        """True for a refusal, queued-stop or parent-end tombstone whose task row is not terminal.

        The pruner's ``keep``: any other cause answers False. A store that is
        REQUIRED but not open -- still initializing on this boot, or a failed
        open the reaper will retry -- keeps it, since the reopen's reconcile is
        what reads it; so does a store that raises, since the row may still owe
        the ending the tombstone stands in for. A parent-end tombstone is also
        what keeps a retained claim from starting once the teardown mark ages
        out, so it is held for the same reason. Only with the task queue
        deliberately off (no store will ever read it), or with no row behind
        it, does the tombstone decide nothing and go on its window. Runs on the
        maintenance executor; the store's reads take its lock.
        """
        from kiro_crew import taskq as _taskq
        from kiro_crew.subagent_manager.admission.types import (
            PARENT_END_TOMBSTONE_CAUSE,
            QUEUED_STOP_TOMBSTONE_CAUSE,
            REFUSAL_TOMBSTONE_CAUSE,
        )

        if tombstone.get("cause") not in (
            REFUSAL_TOMBSTONE_CAUSE,
            QUEUED_STOP_TOMBSTONE_CAUSE,
            PARENT_END_TOMBSTONE_CAUSE,
        ):
            return False
        admission = self._manager._admission
        store = admission.taskq_store()
        if store is None:
            return admission.taskq_required_but_unavailable() is not None
        try:
            state = store.state_of(agent_id)
        except _taskq.TaskStoreUnavailable:
            return True
        return state is not None and not _taskq.is_terminal(state)

    def _is_startup_stalled_impl(
        self, info: SubagentInfo, now: float, mono_now: float | None = None
    ) -> bool:
        """True if a subagent is wedged in startup and should be reaped early.

        A subagent qualifies only once it has actually entered execution
        (``_exec_started`` set by ``_run_inner``) yet has launched no runtime
        (``_pid is None``), had no answer on its own session
        (``_first_stream_started``, see ``_leave_startup``) and produced no turn
        (``turns == 0``) within ``_startup_deadline`` seconds. A provider can
        create its child lazily from ``stream()``, so a missing PID alone is not
        evidence that startup has not progressed; an opened stream is not
        evidence that it has. Keying on
        ``_exec_started`` — not the registration timestamp ``started`` — means
        an agent merely awaiting spawn approval (never entered ``_run_inner``)
        is never caught here.

        The deadline is the fixed ``_startup_deadline`` however many other
        agents are in startup, and the clock it is measured on PAUSES while the
        run is queued for a start-queue permit: at queue entry
        ``_gate_wait_mark`` stamps ``_gate_wait_started``, which stands in for
        *now* here, and at acquisition ``_gate_exit_reset`` adds the wait to
        ``_start_queue_wait_ms``, which is subtracted. The dedicated path pauses
        at all three start queues (cold-start semaphore, spawn admission,
        ``session/new`` gate), the shared path at the ``session/new`` gate and,
        while it waits for the parent's companion runtime
        (``START_QUEUE_COMPANION``), at that runtime's per-parent lock and its
        spawn's admission; the companion spawn's own work runs on the clock. So
        the clock measures time spent STARTING since ``_exec_started`` -- never
        time queued behind other starts -- and the in-startup population is
        bounded separately by ``_startup_cap`` at admission. The paused total is
        bounded too, by :meth:`_start_queue_saturated_secs`. The deadline does not grow with the
        population: a term sampled at sweep time against a clock spanning the
        whole crowded period would not be monotonic -- it would shrink as the
        crowd drained and could reap at one sweep an agent the sweep before had
        left inside its window.
        """
        exec_started = info._exec_started
        if exec_started is None:
            return False
        gate_mark, queued_ms = info._gate_wait_started, info._start_queue_wait_ms
        if mono_now is not None and info._exec_started_mono is not None:
            # The run carries its monotonic stamps: measure on that clock, so a
            # wall-clock step cannot reap a start in progress.
            now, exec_started = mono_now, info._exec_started_mono
            gate_mark, queued_ms = info._gate_wait_started_mono, info._start_queue_wait_mono_ms
        # Queued for a permit: the clock reads as it stood when the wait began.
        clock_now = gate_mark if gate_mark is not None else now
        # Prompt hooks are Crew's work, not the start's: off the clock.
        starting = clock_now - exec_started - queued_ms / 1000.0 - info._prompt_hooks_secs
        return (
            not info._prompt_hooks_running
            and info.turns == 0
            and info._pid is None
            and info._first_stream_started is None
            and starting > self._stamped_startup_deadline(info)
        )

    def _is_first_prompt_silent(
        self, info: SubagentInfo, now: float, mono_now: float | None = None
    ) -> bool:
        """True if *info* launched its runtime but nothing answered its first prompt.

        The complement of :meth:`_is_startup_stalled_impl`, which needs ``_pid is
        None``: here the PID is recorded (the session exists), yet there is still
        no turn and no frame addressed to this session, and the activity clock
        (restarted when the PID is recorded, ``_note_startup_progress``) has
        not moved for :data:`_FIRST_PROMPT_SILENT_SECS`, so handshake time is
        never charged to the window. A start queued for a permit or
        parked on an approval is not silent; it is waiting.
        """
        # Out of startup with no turn and no answer leaves one way out: the
        # runtime PID is recorded (``_in_startup``), read without touching it.
        return (
            info._exec_started is not None
            and not info._reap_started
            and info.turns == 0
            and info._first_stream_started is None
            and not self._manager._in_startup(info)
            and info._gate_wait_started is None
            and not info._awaiting_approval
            and not info._prompt_hooks_running
            and self._idle_since_activity(info, now, mono_now) > _FIRST_PROMPT_SILENT_SECS
        )

    def _idle_since_activity(self, info: SubagentInfo, now: float, mono_now: float | None) -> float:
        """Seconds since *info*'s last activity, as :func:`idle_since_activity`."""
        from kiro_crew.subagent import idle_since_activity

        return idle_since_activity(info, now, mono_now)

    def _startup_elapsed(self, info: SubagentInfo, now: float, mono_now: float) -> float:
        """Seconds since *info* began executing, on the clock its watchdogs read."""
        if info._exec_started_mono is not None:
            return mono_now - info._exec_started_mono
        return now - (info._exec_started or now)

    def _start_queue_saturated_secs(
        self, info: SubagentInfo, now: float, mono_now: float | None = None
    ) -> float:
        """Seconds *info* has spent queued for start permits, when that is past
        :data:`_START_QUEUE_MAX_SECS` and it has still not started; else 0.

        The startup clock pauses while a start is queued, so a start parked behind
        holders that no watchdog bounds (a cron run, a workflow stage, the task
        runner, a pool fill) would otherwise sit there until the run's own
        ``subagent_timeout_secs`` ended it, reporting the turn deadline instead of
        the queue that held it. A run whose ``subagent_timeout_secs`` is at or
        under the cap (the default is above it) still ends on that deadline first.
        """
        if not self._manager._in_startup(info):
            return 0.0
        queued_ms, gate_mark = info._start_queue_wait_ms, info._gate_wait_started
        if mono_now is not None and info._exec_started_mono is not None:
            now = mono_now
            queued_ms, gate_mark = info._start_queue_wait_mono_ms, info._gate_wait_started_mono
        queued = queued_ms / 1000.0
        if gate_mark is not None:
            queued += max(0.0, now - gate_mark)
        return queued if queued > _START_QUEUE_MAX_SECS else 0.0

    def _stamped_startup_deadline(self, info: SubagentInfo) -> int:
        """*info*'s startup deadline, fixed per start clock so a config write
        moves only the windows of starts that begin after it."""
        stamp = info._startup_deadline_stamp
        if stamp is None or stamp[0] != info._exec_started:
            stamp = (info._exec_started or 0.0, self._manager._startup_deadline)
            info._startup_deadline_stamp = stamp
        return stamp[1]

    async def _stall_verdict_impl(self, info: SubagentInfo) -> tuple[str, str]:
        """Liveness verdict for an idle subagent: working, wedged, or unknown.

        Idle time alone cannot separate a hung tool call from a slow silent one,
        so this consults the same ``LivenessOracle`` the main agent's watchdog
        uses (:mod:`kiro_crew.acp.liveness`) for ``/proc`` evidence.

        The attribution is what makes it sound. With the in-flight tool's real
        ``is_shell`` + command, the consult takes the oracle's shell-child
        branch, which matches a live descendant by CMDLINE and then tracks that
        pid — so the evidence belongs to THIS subagent's own child even when the
        runtime is shared with sibling subagents. That is the distinction an
        earlier whole-subtree attempt could not make: a subtree aggregate is
        dominated by kiro-cli's own background socket/keepalive traffic, so a
        ``sleep``-only subagent read as "working" and was never flagged.

        Returns ``(verdict, evidence)``; any failure degrades to
        ``(VERDICT_UNKNOWN, ...)`` so the caller falls back to idle time.
        """
        if not info._pid:
            return VERDICT_UNKNOWN, "no runtime pid"
        tool = info._inflight_tool
        if tool is None:
            # Idle with no tool in flight is a model-wait, not a hung command.
            # The model-wait branch reads the whole runtime subtree, which is not
            # attributable on a shared runtime — so decline rather than guess.
            return VERDICT_UNKNOWN, "no tool in flight"
        if not tool.is_shell:
            # The kirocrew-core wait tool's declared-duration contract reads only
            # this agent's own tool input and dispatch instant, so it is as
            # attributable as the shell-child match and needs no /proc walk. It is
            # selected by the adapter-authored identity, never the model-authored
            # title, because it lifts the suppression ceiling below.
            if tool.is_trusted_wait():
                return tool.declared_wait_verdict(time.monotonic())
            # Any other non-shell MCP tool has no child process to match, so the
            # oracle can only offer the same unattributable subtree aggregate.
            # Decline.
            return VERDICT_UNKNOWN, "non-shell tool — not attributable"
        if info._stall_oracle is None:
            info._stall_oracle = LivenessOracle()
        # The consult is a SYNCHRONOUS /proc filesystem walk (``iter_descendants``
        # over the runtime's descendant subtree, plus ``os.readlink`` on
        # ``/proc/<pid>/fd/*``, which can block on the very wedged fd being
        # investigated) — and this runs on the reaper's event loop, the same loop
        # that serves every chat turn and the liveness heartbeat, sweeping agents
        # serially. Inline, one wedged read freezes the gateway until the
        # loop-stall watchdog kills it. Offload it exactly as the main-agent path
        # does (``AcpSessionHandle._consult_oracle_offloaded``): bounded await,
        # and at most ONE outstanding walk per agent so a permanently wedged read
        # cannot leave a new blocked worker behind on every sweep.
        # ``consult_offloaded`` owns that whole sequence -- one outstanding walk per
        # holder, submission inside the guard, exception retrieval attached at
        # submission, every failure degrading to UNKNOWN -- for the two watchdog
        # paths that already depend on it, so a fix there lands here too.
        # ``SubagentInfo`` satisfies its ``ConsultFutureHolder`` protocol via
        # ``_consult_future``. That handle deliberately OUTLIVES snapshot
        # retirement: ``_clear_tool_dispatch`` bumps ``_stall_gen`` (which
        # invalidates a stale verdict, below) but leaves the future in place, so a
        # walk still wedged on a stuck fd keeps suppressing resubmission instead
        # of letting each later sweep strand another blocked worker.
        submitted_gen = info._stall_gen
        # Read here, not bound: the component's functions run on the facade's globals.
        from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

        executor_factory = subprocess_executor
        if runtime_fabric_on():
            # Runtime Fabric: the consults' own pool (``executors.liveness_executor``).
            from kiro_crew.executors import liveness_executor  # noqa: PLC0415

            executor_factory = liveness_executor
        verdict = await consult_offloaded(
            info,
            info._stall_oracle.check_tool,
            (info._pid, tool),
            executor_factory=executor_factory,
            log_label=f"stall consult for {info.id}",
        )
        # The consult awaits, so fresh activity, a final tool result, or the next
        # dispatch can retire this snapshot while the walk is still running. A
        # verdict about a tool that is not in flight must not be applied to
        # whatever replaced it: DEAD/STUCK_INPUT skips the two-sweep confirmation,
        # so a stale one would flag an agent that has demonstrably resumed working.
        if info._stall_gen != submitted_gen:
            return VERDICT_UNKNOWN, "superseded mid-consult"
        return verdict

    def _waits_on_moving_children(self, agent_id: str, info: SubagentInfo) -> bool:
        """True while *info* blocks in its own ``spawn_sub_agents`` (the trusted
        tool name ``taskq_child_registered`` reads) and a child it started runs
        unflagged."""
        tool = info._inflight_tool
        if tool is None or not str(tool.tool_name or "").endswith("spawn_sub_agents"):
            return False
        key = info.conversation_key or f"subagent:{agent_id}"
        return any(
            c.parent_session_key == key and not c.done and not c.stalled
            for c in list(self._manager._agents.values())
        )

    async def _maybe_flag_stall_impl(self, agent_id: str, info: SubagentInfo, now: float) -> None:
        """Idle-stall detection for a running subagent (surface-only).

        A subagent that has started (>=1 turn or a live runtime PID) but has
        emitted no stream activity for ``_stall_idle_secs`` may be wedged in a
        hung tool call — or simply running one slow, silent command. Idle time
        cannot tell those apart, so the flag is gated on a ``LivenessOracle``
        consult (:meth:`_stall_verdict`) that attributes evidence to the
        subagent's OWN child process by cmdline match:

        * ``WORKING`` — a live matched child, so it is progressing: not flagged.
        * ``DEAD`` / ``STUCK_INPUT`` — the child exited with no result frame, or
          its subtree is flat and blocked on a tty/stdin read. That is positive
          evidence of a wedge, so it flags IMMEDIATELY, skipping the two-sweep
          confirmation the idle-time path needs.
        * ``UNKNOWN`` — no attributable evidence (no shell child to match, no
          tool in flight, unreadable ``/proc``). Falls back to idle time with the
          two-sweep confirmation, i.e. exactly the previous behaviour.

        Still deliberately *surface-only*: it emits a ``subagent_stalled`` UI
        signal and records the slow command, but NEVER terminates the agent, so
        a slow-but-healthy command can only ever produce a self-clearing badge.
        Escalating a ``DEAD`` verdict to an early reap would be a change to kill
        semantics and is intentionally NOT part of this; the wall-clock reaper at
        ``_TIMEOUT_SECS`` remains the only automatic terminator.
        """
        if not (info.turns > 0 or info._pid is not None):
            return
        # A subagent blocked on a human tool-approval prompt is healthy, not
        # stalled — the permission request bumps `turns` before the approval
        # wait, so without this a slow approval would be mislabelled idle.
        # Its prompt-start hooks are running: Crew's wait, not the runtime's.
        if info._awaiting_approval or info._prompt_hooks_running:
            return
        # Blocked in its own wave: its children stream on their own sessions, so
        # its silence is their work. Once none moves, idle time decides afresh.
        if self._waits_on_moving_children(agent_id, info):
            info._stall_suspect_at = 0.0
            return
        # Monotonic when the run carries its stamps, like every other reaper age:
        # a host sleep moves the wall clock, not the silence of a run.
        idle = self._idle_since_activity(info, now, time.monotonic())
        if not info.stalled and idle > self._manager._stall_idle_secs:
            verdict, evidence = await self._manager._stall_verdict(info)
            # The wait contract bounds itself at seconds + slack and cannot land
            # on another session's process, so the ceiling below (which exists
            # for a fallible cmdline match) does not apply to its WORKING.
            tool = info._inflight_tool
            self_bounded = tool is not None and tool.is_trusted_wait()
            if verdict == VERDICT_WORKING and (
                self_bounded or idle < self._manager._stall_idle_secs * _SUPPRESS_CEILING
            ):
                # Attributable progress in this subagent's own child: silent, not
                # stalled. Leave the suspicion open (do not reset
                # _stall_suspect_at) so the badge appears as soon as that child
                # stops moving or exits.
                #
                # The ceiling above bounds how long a WORKING reading may hold the
                # badge back, because attribution is not infallible: under
                # ``session_sharing`` two siblings running similar commands can
                # cmdline-match the SAME child, so a wedged agent can read WORKING
                # for as long as its sibling's child lives. Without a bound that
                # turns an old true positive into a permanent false negative —
                # strictly worse than the idle-time-only path it replaces. With
                # it, misattribution costs latency, not the signal.
                logger.debug(
                    "Reaper: subagent %s idle %.0fs but working (%s) — not flagging",
                    agent_id,
                    idle,
                    evidence,
                )
                return
            # A wedged verdict normally skips it: DEAD/STUCK_INPUT is positive
            # evidence about this agent's child rather than a guess from elapsed
            # silence, so dampening it would only delay a signal already earned.
            #
            # BUT that trust is only warranted when the cmdline match cannot have
            # landed on someone else's child. ``_SUPPRESS_CEILING`` exists
            # precisely because the match is fallible under a shared runtime, and
            # a DEAD derived from a fallible match is exactly as wrong as the
            # WORKING the ceiling bounds — a sibling's matched child exiting would
            # otherwise raise an immediate badge on a healthy agent, skipping the
            # very dampening added to keep the badge trustworthy at scale. So the
            # skip is withdrawn whenever another session could be the one being
            # measured, and the wedged verdict then earns its badge the same way
            # an idle-time guess does: by holding across two sweeps.
            #
            # The gate keys on ``session_sharing`` itself, not on a count of live
            # siblings, because the confusable co-tenant is not only a sibling:
            # ``_create_shared_session`` puts the subagent on the PARENT's
            # AcpRuntime ("one process hosts everything"), so ``info._pid`` is the
            # parent's process and the parent's own tool children are descendants
            # of it too. ``_live_shared_count`` iterates the subagent registry and
            # therefore cannot see the parent, so a LONE subagent counted 1 and
            # kept the fast path while still able to cmdline-match the parent's
            # child — and flag instantly when that child exited. Since a shared
            # runtime always has the parent in it, "could this match belong to
            # someone else?" is true for every session-sharing agent.
            wedged = verdict in (VERDICT_DEAD, VERDICT_STUCK_INPUT)
            if wedged and info._session_sharing:
                wedged = False
            # Two-sweep confirmation (scale dampening): at 60-100 concurrent
            # agents a single-window trip ambers several healthy-slow agents at
            # any moment, training users to ignore the badge. Require the idle
            # threshold to hold across TWO consecutive reaper sweeps before
            # flagging — a stream event between sweeps resets the suspicion
            # (_touch_activity clears both flags). Adds at most one sweep
            # interval (~60s) of latency to a genuine stall.
            if not wedged and info._stall_suspect_at <= 0.0:
                info._stall_suspect_at = now
                return
            info.stalled = True
            logger.warning(
                "Reaper: subagent %s idle %.0fs (verdict=%s; %s) — marking stalled",
                agent_id,
                idle,
                verdict,
                evidence,
            )
            # Persist the slow command for future analysis. Best-effort; must
            # not disturb the still-running agent (NOT a tombstone — the agent
            # is alive, not dead).
            self._manager._record_slow_command(info, idle)
            try:
                await self._manager._fire_event(
                    "subagent_stalled",
                    info,
                    # The verdict and its evidence are deliberately NOT on the
                    # wire: no consumer reads them (the frontend narrows this
                    # payload to {slot, id, stalled, idle_secs} on arrival, and
                    # the coalesced batch update forwards only `stalled`), and the
                    # event is app-sdk-forwarded, so shipping unread keys would
                    # create semi-permanent surface. The log line above records
                    # both for diagnosis; add them here when something renders it.
                    {"stalled": True, "idle_secs": int(idle)},
                )
            except Exception:
                logger.debug(
                    "Reaper: failed to emit subagent_stalled for %s", agent_id, exc_info=True
                )

    def task_memory_rows_impl(self) -> list[dict[str, object]]:
        """Per-running-task memory/CPU rows for the session-memory surface.

        Reads the samples the reaper sweep already takes (``_sample_live_costs``,
        every ``_REAPER_INTERVAL`` seconds) — this method itself does no ``/proc``
        work, so it is safe on the event loop. ``rss_mb`` is 0.0 until the first
        sweep observes the agent, which is why ``sampled`` is reported separately:
        a fresh task genuinely has no measurement yet, and rendering that as
        "0 MB" would be a lie.

        ``shared`` mirrors ``_session_sharing``: the value is that runtime's
        measurement divided by the number of concurrently-live sharing sessions
        on the same pid, i.e. an average share, not an exclusive figure. The same
        split applies to ``procs``/``mcp`` (see ``_attributed_count``), which are
        null until a sweep has counted them — a task row that reported no MCP
        stubs because the field was simply absent read as "subagents do not use
        the MCP pool", which is the opposite of what they do.
        """
        return [
            {
                "id": a.id,
                "task": _redact_and_truncate(a.task, 80),
                "agent": _redact(a.agent),
                "parent": a.parent_session_key,
                # The key a CHILD of this task records as its ``parent`` -- the
                # same derivation the WS frames use for ``child_session``. A
                # continued run keeps ``subagent:<original>`` as its key, so
                # ``subagent:<id>`` alone would orphan that run's children.
                "session_key": a.conversation_key or f"subagent:{a.id}",
                "rss_mb": round(a.last_rss_gb * 1024, 1),
                "peak_rss_mb": round(a.peak_rss_gb * 1024, 1),
                "cpu_cores": round(a.last_cpu_cores, 2),
                "procs": a.last_procs,
                "mcp": a.last_stubs,
                # Burned so far, the prompt in flight included; null while none,
                # so its cell reads "—", not 0.0.
                "credits": round(
                    a._credit_accounting.live_credits() if a._credit_accounting else a.credits, 3
                )
                or None,
                "started_at": a.started,
                "shared": a._session_sharing,
                "pid": a._pid,
                # "Has this PROCESS been measured": a counted sweep or a live
                # reading -- not the peak, which a respawned run keeps from the
                # dead process while its own readings start over.
                "sampled": a._rss_samples > 0 or a.last_rss_gb > 0.0,
            }
            for a in self._manager._agents.values()
            if not a.done and not a.queued
        ]
