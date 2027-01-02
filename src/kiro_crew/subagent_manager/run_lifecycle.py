"""A run from start to end: the timeout-wrapped run, its session teardown and its reap ending.

``_run_impl`` runs one subagent task under its deadline, records how it ended and, in its
``finally``, spawns the terminal report, tears the session down and releases the slot.
``_teardown_run_session_impl`` releases and resets the run's own session,
``_record_reap_ending_impl`` records the ending of a run whose reap got there first,
``_leave_for_next_start_impl`` leaves a run the shutdown ended to the next start's orphan
sweep, ``_touch_activity_impl`` and ``_fire_event_impl`` are the activity stamp and the
lifecycle events a run emits, and ``_effective_turn_limit_impl`` and
``update_completion_keep_impl`` are the turn cap and the completion keep it applies. New
work on a run's start-to-end path goes here; the turn itself is ``run_turn``.

A function here whose first parameter is ``self`` is a ``RunEventCoordinator`` member: the
class binds it under the same name in ``subagent_manager/run.py``. The ``*_impl`` ones are
rebound onto ``kiro_crew.subagent``'s globals by ``bind_component_globals``, so the names
they read unqualified are that module's, imported here for typing only; this module defines
no other.

The manager fields this module uses. Writes: ``_completion_keep``,
``_completion_keep_chars``, ``_process_handles``, ``_published_depths``, ``_report_tasks``,
``_running_count``, ``_run_task_owners``, ``_tasks``, ``_teardown_gates``. Reads: ``_admission``,
``_agents``, ``_await_report``, ``_claim_finalize``, ``_default_timeout``, ``_default_turn_limit``,
``_drain_queue``, ``_effective_turn_limit``, ``_fire_event``, ``_gate_exit_reset``,
``_gate_wait_mark``, ``_on_event``, ``_record_cost``,
``_release_slot``, ``_retain_process_handles``, ``_run_inner``,
``_schedule_cancel_recovery``, ``_sessions``, ``_sessions_under``, ``_shutting_down``,
``_sigkill_sessions``, ``_spawn_terminal_report``, ``_taskq_dependency_coordinator``,
``_teardown_run_session``, ``_tombstone_landed``, ``_write_tombstone``,
``_write_tombstone_off_loop``, ``arm_report_in_flight``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import time
    from typing import Any

    from ..subagent import (
        _ON_DONE_TIMEOUT,
        _RESET_TIMEOUT,
        _TEARDOWN_KILL_TIMEOUT,
        _TURN_LIMIT,
        MAX_ERROR_DETAIL_LEN,
        SESSION_NOT_FOUND_GIVE_UP_TEXT,
        SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
        Stats,
        SubagentInfo,
        _describe_exception,
        _redact,
        _timeout_context,
        acp_error_is_session_not_found,
        append_fallback_story,
        clear_leaked_process,
        failure_name,
        has_dashboard_surface,
        is_runtime_death,
        join_failures,
        kill_set,
        logger,
        process_survived_async,
        read_tombstone,
        read_worktree_note,
        refresh_live_process_tree,
        sel,
        teardown_capture,
        with_kill_failure,
    )
    from .run import RunEventCoordinator


def _effective_turn_limit_impl(self: RunEventCoordinator, info: SubagentInfo) -> int:
    """Resolved turn cap for a run: per-spawn ``max_turns`` → the manager's
    ``default_turn_limit`` (set only by an embedder) → hardcoded ``_TURN_LIMIT``.

    ``0`` at any level means "not set" and falls through to the next.
    """
    return info.max_turns or self._manager._default_turn_limit or _TURN_LIMIT


def update_completion_keep_impl(self: RunEventCoordinator, mode: str, max_chars: int) -> None:
    """Update the live completion-keep mode and char budget.

    Called from ``SubagentManager.reconfigure`` whenever a reload of
    ``config.json`` touches ``agent.completion_keep`` or
    ``agent.completion_keep_chars``, whichever writer produced it (the
    Settings UI, ``kirocrew config set``, a hand edit). The values are read once per subagent at
    completion time (``apply_completion_keep`` call site), so swapping
    them here takes effect for the next subagent to finish — including
    ones already running. No torn-read possible under asyncio: both
    reads happen in the same synchronous block.

    ``mode`` is validated by ``_validated_completion_keep`` at config
    load; this setter is intentionally permissive about ``max_chars``
    so the loader / handler stays the validation choke-point.
    """
    self._manager._completion_keep = mode
    self._manager._completion_keep_chars = max_chars


async def _teardown_run_session_impl(
    self: RunEventCoordinator, info: SubagentInfo, session_key: str
) -> None:
    """Release and reset the run's own session (skipped when reaped).

    Split out of ``_run``'s ``finally`` so the caller can wrap it in a nested
    ``try/finally``: every statement here AWAITS, and a cancellation arriving
    at one of those awaits propagates straight out of the enclosing
    ``finally`` suite (the ``except Exception`` arms do not catch
    ``CancelledError``). That skipped the slot release, the task-registry pop
    and the teardown gate — leaking a concurrency slot, which is the very
    class of bug this module's guard split exists to prevent.
    """
    if not info._session_sharing:
        # Re-walk the tree while the run still holds its lease, so children
        # this run's turns started are on the handle taken below and can
        # vouch for the group once the leader exits. Before ``release()``:
        # a walk after it would leave the key claimable for the walk's
        # length, and a claimer's live turn would then be popped by the
        # reset. A cancellation here still releases the lease and records
        # the undecided kill, like one during the reset.
        try:
            await refresh_live_process_tree(self._manager._sessions, session_key)
        except asyncio.CancelledError as exc:
            try:
                self._manager._sessions.release(session_key, cleanup=False)
            except Exception:
                logger.warning("Subagent %s: release failed", info.id, exc_info=True)
            if not info._reap_started:
                info.error = with_kill_failure(
                    info.error or "",
                    f"{failure_name(exc)}: the teardown was cancelled before its kill decided",
                )
            raise
    try:
        if info._session_sharing:
            # Session-sharing subagents: destroy the session handle
            # (unregister from shared runtime). Don't kill the runtime.
            # Skip when the reaper already tore it down (info.reaped).
            # Retain-by-default: keep the transcript files — they are
            # spawn_continue's resume material. The tombstone pruner
            # deletes them with the run folder (~1h after delivery; on KAS, the last holder's)
            # unless the conversation is promoted (continued / keep).
            if info._shared_provider and not info.reaped:
                try:
                    info._shared_provider.set_keep_transcript(True)
                except Exception:
                    logger.debug("set_keep_transcript failed", exc_info=True)
                # Bounded, because the caller frees the run's slot only after this
                # returns. ``asyncio.wait`` rather than ``wait_for``: on its timeout
                # ``wait_for`` cancels the shutdown and then waits for it to end,
                # and the shutdown's own cleanup (its destroy, its claim release)
                # can be the await that hangs. Past the bound, or on a
                # cancellation, the shutdown is cancelled where it waits and runs
                # on, held by ``_report_tasks``, which ``cancel_all`` drains within
                # its bound.
                shared_shutdown = asyncio.ensure_future(info._shared_provider.shutdown())
                self._manager._report_tasks.add(shared_shutdown)
                shared_shutdown.add_done_callback(self._manager._report_tasks.discard)
                try:
                    finished, _ = await asyncio.wait({shared_shutdown}, timeout=_RESET_TIMEOUT)
                except asyncio.CancelledError:
                    shared_shutdown.cancel()
                    raise
                if finished:
                    shared_shutdown.result()
                else:
                    shared_shutdown.cancel()
                    unfinished = (
                        f"the shared session's shutdown had not finished "
                        f"{_RESET_TIMEOUT:.0f}s after the run ended; not confirmed"
                    )
                    logger.warning("Subagent %s: %s", info.id, unfinished)
                    if info.outcome != "completed":
                        info.error = with_kill_failure(info.error or "", unfinished)
        else:
            # Retain-by-default: never delete session files at teardown.
            # The reset() below still expires the process, so an idle
            # conversation costs a JSON file, not RSS. Deletion is owned
            # by the tombstone pruner (default runs, ~1h) or the
            # conversation TTL sweep / spawn_release (promoted runs).
            self._manager._sessions.release(session_key, cleanup=False)
    except Exception:
        logger.warning("Subagent %s: release failed", info.id, exc_info=True)
    if not info._session_sharing:
        # Taken BEFORE the reset and RETAINED under the run's id: the reset
        # pops the session from the map before the awaits that can hang,
        # and this teardown is the reset that commonly hangs while the
        # reaper (a deadline, a user Stop) arrives to act on it -- the
        # reaper finds the map empty and reads this entry instead. On a map
        # miss here the roles are reversed and the entry is the reaper's.
        # Every process the key names is a candidate, each on its own handle.
        kill_failed: str | None = None
        fallback_ran = False
        try:
            pairs = self._manager._sessions_under(session_key)
            handles = self._manager._retain_process_handles(info.id, session_key, pairs)
            seen = [session for session, _handle in pairs]
            # Under a scope whose hook takes the handle of the exact session the
            # reset pops (a successor a cold start registered after the snapshot);
            # a popped session with no pid the snapshot never saw is a kill
            # failure, one it saw names no process (see ``_force_reap``).
            reset_kwargs, popped = teardown_capture(self._manager._sessions, session_key)
            reset_failed = False
            try:
                await asyncio.wait_for(
                    self._manager._sessions.reset(session_key, **reset_kwargs),
                    timeout=_RESET_TIMEOUT,
                )
            except asyncio.TimeoutError:
                logger.warning("Subagent %s: reset timed out, force-killing", info.id)
                reset_failed = True
            except Exception:
                logger.exception("Subagent %s: reset failed, force-killing", info.id)
                reset_failed = True

            async def _decide_kill() -> tuple[str | None, bool]:
                """The kill half: its reported failure or None, and whether the fallback ran."""
                targets, missing = kill_set(handles, popped, seen=seen)
                if reset_failed:
                    return (
                        join_failures(
                            await self._manager._sigkill_sessions(
                                session_key, targets, popped=popped
                            ),
                            missing,
                        ),
                        True,
                    )
                # A completed reset (True, or False for a key the reaper had
                # already popped) is not proof the process is gone; each
                # handle is asked, and a process still standing gets the
                # fallback (see ``_force_reap``).
                survivors = [handle for handle in targets if await process_survived_async(handle)]
                failed: str | None = None
                if survivors:
                    logger.warning(
                        "Subagent %s: process survived the reset, force-killing", info.id
                    )
                    failed = await self._manager._sigkill_sessions(
                        session_key, survivors, popped=popped
                    )
                return join_failures(failed, missing), bool(survivors or missing)

            # The WAIT is bounded on its own, so the report's grace covers the
            # whole teardown; the kill is not. It runs on as a task the manager
            # holds (``cancel_all()`` drains it), so a handle it has not reached
            # yet is still signalled. A kill that has not decided by then is a
            # kill that was not confirmed: recorded below like any failed kill,
            # which keeps the survivor in orphan reconciliation and hands it to
            # the next start.
            kill = asyncio.ensure_future(_decide_kill())
            self._manager._report_tasks.add(kill)
            kill.add_done_callback(self._manager._report_tasks.discard)

            def _record_late_kill(finished: asyncio.Future[tuple[str | None, bool]]) -> None:
                """Record how a kill that outlived its bound ended.

                The bound recorded the kill as not confirmed, on the audit and as a
                leaked process. A second audit row carries the real outcome, and a
                kill that ended every process drops the leak flag: in memory for a
                report that has not written its tombstone yet, and on the tombstone
                off the loop, so the folder is pruned on its TTL rather than kept
                until the next start. A failed kill keeps the flag for the next start.
                """
                if finished.cancelled():
                    return
                exc = finished.exception()
                late_failed = failure_name(exc) if exc is not None else finished.result()[0]
                try:
                    sel().log_tool_invocation(
                        session_key=session_key,
                        source="subagent",
                        tool_name="run_finally_force_kill",
                        outcome="sigkill" if late_failed is None else "failed",
                        error=late_failed or "",
                        metadata={"subagent_id": info.id, "late": True},
                    )
                except Exception:
                    logger.exception("Subagent %s: SEL audit failed", info.id)
                if late_failed is not None:
                    return
                logger.info("Subagent %s: the kill ended its process after its bound", info.id)
                info._leaked_process = False
                # shortcut: a delivery tombstone whose write is already running in a
                # worker thread can land after this clear and keep the flag; the next
                # start then finds the process gone and drops it. Upgrade to a
                # per-run tombstone lock if that window shows up in practice.
                clear = asyncio.ensure_future(asyncio.to_thread(clear_leaked_process, info.id))
                self._manager._report_tasks.add(clear)
                clear.add_done_callback(self._manager._report_tasks.discard)

            try:
                kill_failed, fallback_ran = await asyncio.wait_for(
                    asyncio.shield(kill), timeout=_TEARDOWN_KILL_TIMEOUT
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Subagent %s: the kill had not decided %.0fs after the reset",
                    info.id,
                    _TEARDOWN_KILL_TIMEOUT,
                )
                kill.add_done_callback(_record_late_kill)
                fallback_ran = True
                kill_failed = (
                    f"the kill had not decided {_TEARDOWN_KILL_TIMEOUT:.0f}s after the reset; "
                    "not confirmed"
                )
                info._late_kill = kill
            if kill_failed is not None:
                info._kill_unconfirmed = True
                # Record the LEAKED PROCESS, apart from the run's outcome, BEFORE
                # the report publishes: the report waits on ``teardown_done``
                # (set by the caller's ``finally``). A completed run gets no
                # tombstone here, so orphan reconciliation can still re-deliver
                # a completion a restart dropped; the acknowledged delivery
                # writes ``delivered`` with ``leaked_process``, and the next
                # start ends the process (``_end_leaked_processes_impl``).
                #
                # A COMPLETED run keeps its clean record: any ``error`` makes
                # ``outcome`` read ``failed`` and would replace a finished
                # answer. The leak is the gateway's to clean up; it stays on
                # the ``run_finally_force_kill`` audit row and the log, as in
                # ``_reap_once_impl``. Other outcomes gain the error suffix.
                if info.outcome != "completed":
                    info.error = with_kill_failure(info.error or "", kill_failed)
                else:
                    logger.warning(
                        "Subagent %s: completed, but its teardown could not end its "
                        "process; kept on the audit and flagged for the next start, "
                        "not on the delivered record: %s",
                        info.id,
                        kill_failed,
                    )
                # The run's own arm waited for its tombstone; one that outlasted
                # that bounded wait is still in flight, and this read follows it.
                await self._manager._tombstone_landed(info, info._record_writer)
                tombstone = read_tombstone(info.id)
                if tombstone is None:
                    info._leaked_process = True
                elif tombstone.get("cause") != "delivered":
                    # The run's own arm wrote it already (an error, a
                    # timeout, a cancel): re-written under the same cause so
                    # the record on disk names the failure too.
                    await self._manager._write_tombstone_off_loop(
                        info, str(tombstone.get("cause") or "error"), leaked_process=True
                    )
            if fallback_ran:
                try:
                    sel().log_tool_invocation(
                        session_key=session_key,
                        source="subagent",
                        tool_name="run_finally_force_kill",
                        # Never ``sigkill`` for a process the kill left
                        # alive; the failure it reported is this row's, and
                        # the record's error text too unless the run
                        # completed (then this row is where it lives).
                        outcome="sigkill" if kill_failed is None else "failed",
                        error=kill_failed or "",
                        metadata={"subagent_id": info.id},
                    )
                except Exception:
                    logger.exception("Subagent %s: SEL audit failed", info.id)
        except asyncio.CancelledError as exc:
            # The kill never decided (e.g. a shutdown cancelled the run task).
            # The caller's ``finally`` releases the gated report anyway, so name
            # the undecided kill BEFORE that: a clean record would publish a
            # success and write a ``delivered`` tombstone that hides a live
            # process from orphan reconciliation. Not when a reap cancelled this
            # task: the reap's own arm records the kill's outcome.
            if not info._reap_started:
                info._kill_unconfirmed = True
                info.error = with_kill_failure(
                    info.error or "",
                    f"{failure_name(exc)}: the teardown was cancelled before its kill decided",
                )
            raise
        finally:
            # Decided (or cancelled out from under -- by the reaper, which
            # consumed the entry before cancelling this task).
            self._manager._process_handles.pop(info.id, None)


def _record_reap_ending_impl(
    self: RunEventCoordinator, info: SubagentInfo, unfinished: str
) -> "asyncio.Future[Any] | None":
    """Record the ending of a run whose reap got there first.

    Answers the tombstone write ``_write_tombstone`` queued, for the caller to
    wait on (``_tombstone_landed``); None when nothing was queued.

    Setting ``done`` here wins the first-arrival record over the reaper's
    own synthesis (guard 1 in ``_force_reap``), so the whole record --
    error, stat, tombstone -- is written once. Neutrality follows the FIRST
    stopper: a Stop that lands while a deadline reap already owns the
    teardown sets ``user_stopped`` too; the record still belongs to the
    deadline, so the flag is put back and the failure kept, named
    ``"<origin> — <unfinished>"``.
    """
    neutral = info.stop_is_neutral
    if not neutral:
        info.user_stopped = False
        if not info.error:
            info.error = f"{info._stop_origin or 'the reaper'} — {unfinished}"
            info._deadline_ending = True
    from kiro_crew.subagent_manager.limit_bail import keep_streamed_partial

    keep_streamed_partial(info, self._manager)
    info.done = True
    # Terminal done flip on the reap-ending path: arm with it. The reap's
    # report is spawned separately and reaches the consumer only after its
    # own teardown, so a done-but-unarmed window here would let a sibling
    # close the wave early (same shape as the run's own terminal flips).
    self._manager.arm_report_in_flight(info)
    if not neutral:
        Stats().inc_subagent_failed()
    return self._manager._write_tombstone(info, info._reap_reason or "reaped")


def _leave_for_next_start_impl(
    self: RunEventCoordinator, info: SubagentInfo, *, stop_reason: str | None = None
) -> bool:
    """Leave a run the shutdown ended to the next start's orphan sweep; False when it is not one.

    True when the shutdown stopped it and its parent has a dashboard tab: a
    dashboard chat, or a channel conversation open in one. The report this run
    makes now would be queued in that slot's memory or start a turn the shutdown
    refuses, and a tombstone would keep the next start's orphan sweep from
    announcing it. So the caller writes none, the report skips the parent, and the
    sweep announces the run in the tab as cut off by the restart, with a resume
    hint while its conversation survives; its notices wait for that start's
    channel tabs. Only a run whose folder was written is left to the sweep, which
    finds runs by that folder. Any other kind of parent (cron, subagent, task
    review) keeps the tombstone and the report.

    The shutdown ends a run in more ways than cancelling its task: while
    ``cancel_all`` still waits, ``close_all`` can cancel the run's turn, kill its
    process or refuse its session start, and each of those ends the run in a
    different arm. The report goes to the same closing tab whichever arm it is,
    so each arm the shutdown can end a run through asks here before it writes its
    tombstone. An outcome the run reached itself (a result, a failed or stalled
    stop, its deadline, a limit) is not the shutdown's: it is reported now, with
    the tombstone its arm writes.

    The in-app restarts (``_restart_gateway``, the Slack ``/kirocrew restart``)
    close the sessions before they call ``cancel_all``, so ``_shutting_down`` is
    still False while ``close_all`` ends a run, and the session manager's
    ``final_drain_started`` is what says its ``close_all`` began; an update pause
    also closes that manager, but it resumes, and is not a
    final drain. The tail passes the stop its turn ended on, which is the
    shutdown's only when it is the drain's cancel: acked (``cancelled``), or
    unanswered while the runtime outlived it (``error: cancel unacked``). A reap
    in flight (``_reap_started``) owns the ending: the run keeps its arm's
    tombstone and its report, as the cancel arm's ``reaped`` guard already decides
    for a run the reap has cancelled.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import (
        STOP_REASON_CANCEL_UNACKED,
        STOP_REASON_CANCELLED,
    )
    from kiro_crew.messaging.link import is_channel_session_key

    parent_key = info.parent_session_key
    if not (
        (
            self._manager._shutting_down
            or getattr(self._manager._sessions, "final_drain_started", False) is True
        )
        and stop_reason in (None, STOP_REASON_CANCELLED, STOP_REASON_CANCEL_UNACKED)
        and not info._reap_started
        and not info.user_stopped
        and info.memory_mode == "persistent"
        and info._folder_seeded
        and (
            parent_key.startswith(("dashboard:", "dashboard_"))
            or is_channel_session_key(parent_key)
        )
        and has_dashboard_surface(parent_key)
    ):
        return False
    info._left_for_next_start = True
    logger.info("Subagent %s left for the next start's orphan sweep", info.id)
    return True


async def _run_impl(self: RunEventCoordinator, info: SubagentInfo) -> None:
    """Execute a subagent task in its own session."""
    # The approval wrapper reaches here only once the start is admitted. Hold
    # the actual task through every await, even after its record is evicted or
    # teardown removes the run-id index. A completion callback covers all exits.
    task = asyncio.current_task()
    if task is not None:
        owners = self._manager._run_task_owners
        owners[task] = (info.id, info.parent_session_key)

        def forget_owner(completed: asyncio.Task[None]) -> None:
            owners.pop(completed, None)

        task.add_done_callback(forget_owner)
    # A sub-agent's Kiro prompts wait behind the chats and crons at the request
    # limit gate, and a wait there pauses its start clock as a start-queue wait
    # does; this task is the run, so both marks end with it.
    from kiro_crew.agent_sdk import request_limit as _request_limit_gate

    _request_limit_gate.set_task_priority(_request_limit_gate.PRIORITY_BACKGROUND)
    _mark, _reset = self._manager._gate_wait_mark(info), self._manager._gate_exit_reset(info)

    def _request_limit_queued() -> None:
        info._request_limit_waiting = True
        _mark("kiro_request_limit")

    def _request_limit_done(waited_ms: float) -> None:
        info._request_limit_waiting = False
        _reset(waited_ms, "kiro_request_limit")

    _request_limit_gate.set_task_wait_watch(_request_limit_queued, _request_limit_done)
    session_key = info.conversation_key or f"subagent:{info.id}"
    # Read when this run's KAS session starts: it is held to its parent agent's denies,
    # anchored where a parent that is itself a run has its session bound.
    # Imported here because this body runs on the facade's globals.
    from kiro_crew.agent_sdk.kas_subagent_runs import note_parent
    from kiro_crew.subagent_manager.turn_session import _run_on

    parent_key = info.parent_session_key or ""
    # Set by the reap-echo arm below: the run ended because a reap in
    # flight tore its runtime down, and that reap publishes the terminal
    # report once its kill has decided (see the ``finally``).
    reap_owns_report = False
    try:
        # Inside the ``try``, so a failed read ends this run as any start error does.
        # A parent past the key's cap is not recorded; a KAS session refuses it.
        above = _run_on(self._manager, parent_key) if parent_key.startswith("subagent:") else None
        bound = getattr(above, "_session_cwd", "")
        note_parent(session_key, parent_key, bound if isinstance(bound, str) else "")
        # Capture the deadline once, when execution starts. A record that
        # unexpected-cancel recovery respawns keeps what it captured, no
        # deadline included, so a config reload between the two attempts
        # cannot move it.
        if not info._deadline_captured:
            info.timeout_secs = info.timeout_secs or self._manager._default_timeout
            info._deadline_captured = True
        # This run's turns sit under the spawn that admitted it, in the parent's
        # trace (tracing/subagents.py). ``asyncio.timeout`` runs the body in this task.
        from kiro_crew.edition_locks import runtime_fabric_on
        from kiro_crew.tracing import subagents as trace_subagents
        from kiro_crew.tracing import turns as trace_turns

        # With the runtime fabric on, the run holds its agent-budget slot from here to
        # its last turn (``admission.start_backend.run_held``). Outside the deadline: a
        # wait in line is not run time.
        queue_hold = None
        if runtime_fabric_on():
            import contextlib  # noqa: PLC0415 -- on only

            from kiro_crew.request_limit_level_fabric import run_level  # noqa: PLC0415 -- on only
            from kiro_crew.subagent_manager.admission.start_backend import (  # noqa: PLC0415
                run_held,
            )

            _request_limit_gate.set_task_priority(await run_level(info))
            queue_hold = contextlib.AsyncExitStack()
            await queue_hold.enter_async_context(
                run_held(self._manager, info, session_key, parent_key)
            )
        _trace_root = trace_subagents.bind_child(info)
        # Before the session starts: a KAS session states background jobs on, and the
        # run reads the turns its jobs' ends start before it ends
        # (``agent_sdk.background_settle``).
        from kiro_crew.agent_sdk import background_settle

        background_settle.admit(session_key)
        try:
            async with asyncio.timeout(info.timeout_secs or None) as info._exec_timeout:
                await self._manager._run_inner(info, session_key)
        finally:
            if info._late_approvals is not None:
                info._late_approvals.close()
                info._late_approvals = None
            background_settle.release(session_key)
            info._exec_timeout = None
            trace_turns.release_turn_root(_trace_root)
            if queue_hold is not None:
                await queue_hold.aclose()
        if info._reap_started and not info.done:
            # Returned with no ending while a reap is in flight -- the tail
            # records nothing for a whole answer a reap got to first: the
            # reap's ending, recorded and reported as for the runtime
            # death below. Only a complete event finished the answer.
            reap_owns_report = True
            await self._manager._tombstone_landed(
                info,
                self._record_reap_ending_impl(
                    info,
                    (
                        "the run was stopped as it finished its answer"
                        if info._answer_finished
                        else "the runtime was torn down before the run finished"
                    ),
                ),
            )
    except asyncio.TimeoutError:
        # ``done`` is first-arrival-wins in every arm below, as in
        # _force_reap: an ending already recorded -- a claimed completed
        # ending (``_ending_claimed``) sets ``done`` before _run_inner
        # unwinds -- is never overwritten or respawned, and its log line
        # says the run completed rather than naming what cut its tail short.
        if not info.reaped and not info.done:
            info.error = f"Timed out after {info.timeout_secs // 60} minutes [{_timeout_context(info, turn_limit=self._manager._effective_turn_limit(info))}]"
            info._deadline_ending = True
            from kiro_crew.subagent_manager.limit_bail import keep_streamed_partial

            keep_streamed_partial(info, self._manager)
            info.done = True
            # Armed HERE, synchronously with the flip -- not left to the
            # report task spawned later. Between this flip and that task's
            # first run the coroutine yields (the teardown awaits), and in
            # that done-but-unarmed window a sibling completion reads this
            # member as neither pending nor in flight and closes the wave
            # early; the report then finalizes it AGAIN (the
            # failure-path window). The report machinery's own arm stays
            # as an idempotent no-op.
            self._manager.arm_report_in_flight(info)
            Stats().inc_subagent_failed()
            await self._manager._write_tombstone_off_loop(info, "timeout")
        if info._ending_claimed:
            logger.info("Subagent %s completed before its deadline ended the run", info.id)
        else:
            logger.warning("Subagent %s timed out", info.id)
    except asyncio.CancelledError:
        handed_to_recovery = False
        if not info.reaped and not info.done:
            if (
                not info.user_stopped
                and not self._manager._shutting_down
                and not info._cancel_retry_used
                # A live state-write drain means a worker is still
                # (or may still be) writing state.json: respawning a
                # recovery writer now re-opens the stale-overwrite race
                # (reachable on 3.10 via a second outer
                # cancel interrupting wait_for's _cancel_and_wait).
                and not info._state_drain_active
                and info.tool_count == 0
            ):
                # UNEXPECTED cancellation (not user Stop, not shutdown):
                # one-shot auto-continue on a fresh task, skipping terminal
                # finalization via _recovering.
                #
                # SIDE-EFFECT GATE (tool_count == 0): the respawn's FRESH
                # session has no ledger of prior tool calls, so once any tool
                # ran, re-running could repeat a side effect; finalize with
                # the partial instead. Text-only activity is safe to resume.
                info._cancel_retry_used = True
                info._recovering = True
                logger.warning(
                    "Subagent %s unexpectedly cancelled — scheduling one-shot auto-continue",
                    info.id,
                )
                try:
                    sel().log_tool_invocation(
                        session_key=session_key,
                        source="subagent",
                        tool_name="cancel_auto_continue",
                        outcome="scheduled",
                        metadata={"subagent_id": info.id},
                    )
                except Exception:
                    logger.debug("SEL audit for cancel recovery failed", exc_info=True)
                self._manager._schedule_cancel_recovery(info)
                handed_to_recovery = True
            else:
                info.done = True
                # Same synchronous flip+arm as the timeout arm above --
                # the cancel path yields at teardown before its report
                # task first runs (the failure-path window).
                self._manager.arm_report_in_flight(info)
                if (
                    info.tool_count > 0
                    and not info.user_stopped
                    and not self._manager._shutting_down
                ):
                    # Auto-continue deliberately suppressed (side-effect
                    # gate above): be explicit so the parent/user knows the
                    # run was interrupted and NOT resumed, and why.
                    info.error = (
                        "cancelled (auto-continue suppressed: tools already "
                        "executed — resuming on a fresh session could repeat "
                        "side effects)"
                    )
                else:
                    info.error = "cancelled"
                # Preserve whatever streamed before the cancel as a partial
                # result (delivered with the failure).
                from kiro_crew.subagent_manager.limit_bail import keep_streamed_partial

                keep_streamed_partial(info, self._manager)
                Stats().inc_subagent_failed()
                if not self._leave_for_next_start_impl(info):
                    await self._manager._write_tombstone_off_loop(info, "cancelled")
        if info._ending_claimed:
            logger.info("Subagent %s completed before a cancel ended the run", info.id)
        else:
            logger.info("Subagent %s cancelled", info.id)
        if handed_to_recovery:
            # The run continues on the ``<id>:recovery`` task, so this one
            # must end CANCELLED: a waiter (``await task``, ``wait_for``,
            # ``asyncio.timeout``) would otherwise read a clean completion,
            # and a timed-out ``wait_for`` would not raise ``TimeoutError``.
            # The finally below reports nothing while ``_recovering`` is set.
            raise
    except Exception as exc:
        from kiro_crew.acp_failover_chain import RUNTIME_FAILOVER_REASON, runtime_hop_verdict

        if getattr(exc, "context_overflow", False):
            # Replaying on the same native session reproduces the rejection.
            # A zero-activity first turn on a SHARED runtime retries once on a
            # FRESH dedicated runtime (a best-effort rebuild). An attempt that
            # already ran dedicated is terminal: nothing suggests a replacement
            # would fit. Any text or tool call forbids replay, and the one-shot
            # makes a second overflow terminal.
            can_rebuild = (
                not info._context_overflow_retry_used
                and info._session_sharing
                and not info.conversation_key
                and info.turns == 0
                and info.tool_count == 0
                and not info.streaming_text
                and not info.result
                and not info.user_stopped
                and not info._reap_started
                and not self._manager._shutting_down
            )
            if can_rebuild:
                info._context_overflow_retry_used = True
                info._force_dedicated = True
                info._recovering = True
                logger.warning(
                    "Subagent %s startup context overflowed on a shared runtime; "
                    "retrying once on a fresh dedicated runtime: %s",
                    info.id,
                    exc,
                )
                self._manager._schedule_cancel_recovery(info, reason="context_overflow")
            else:
                from kiro_crew.subagent_manager.limit_bail import keep_streamed_partial

                keep_streamed_partial(info, self._manager)
                detail = _redact(str(exc))[:MAX_ERROR_DETAIL_LEN]
                if info._context_overflow_retry_used:
                    info.error = f"Dedicated-session recovery also overflowed: {detail}"
                elif info.tool_count:
                    # A tool ran: the fresh runtime has no ledger of what it
                    # changed, so replay could repeat a side effect (the
                    # same gate the unexpected-cancel arm applies).
                    info.error = (
                        "Agent context overflowed after tools executed; it was "
                        "not replayed because that could repeat side effects. "
                        f"{detail}"
                    )
                elif info.streaming_text or info.result or info.turns:
                    # Side-effect-free, but the produced work is preserved
                    # and a replay would duplicate it.
                    info.error = (
                        "Agent context overflowed after it had already produced "
                        "work; that work was preserved and it was not replayed "
                        "to avoid duplicating it. "
                        f"{detail}"
                    )
                else:
                    info.error = detail
                info.done = True
                # Same synchronous flip+arm as the timeout arm above
                # (the failure-path window).
                self._manager.arm_report_in_flight(info)
                Stats().inc_subagent_failed()
                await self._manager._write_tombstone_off_loop(info, "error")
                logger.warning("Subagent %s context overflow: %s", info.id, exc)
        elif acp_error_is_session_not_found(exc) and not info._reap_started:
            # A live backend holds no session under this run's id. The
            # teardown in ``finally`` resets the session and keeps its
            # durable pointer, so a respawned run's claim re-loads the SAME
            # id on a fresh runtime. Same side-effect gate as the
            # unexpected-cancel respawn: once a tool ran, re-sending the
            # task could repeat it, so the run ends with the partial kept.
            can_reload = (
                not info._session_not_found_retry_used
                and info.tool_count == 0
                and not info.user_stopped
                and not self._manager._shutting_down
            )
            if can_reload:
                info._session_not_found_retry_used = True
                info._recovering = True
                logger.warning(
                    "Subagent %s: backend lost its session; re-running once on a "
                    "fresh runtime: %s",
                    info.id,
                    exc,
                )
                self._manager._schedule_cancel_recovery(info, reason="session_not_found")
            else:
                from kiro_crew.subagent_manager.limit_bail import keep_streamed_partial

                keep_streamed_partial(info, self._manager)
                detail = _redact(str(exc))[:MAX_ERROR_DETAIL_LEN]
                if info._session_not_found_retry_used:
                    from kiro_crew.llm_helpers import acp_error_needs_fresh_credentials

                    # A credential failure lost no session: its own words are the error.
                    info.error = (
                        detail
                        if acp_error_needs_fresh_credentials(exc)
                        else f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {detail}"
                    )
                elif info.tool_count:
                    info.error = f"{SESSION_NOT_FOUND_NOT_REPLAYED_TEXT} {detail}"
                else:
                    info.error = detail
                info.done = True
                # Same synchronous flip+arm as the timeout arm above
                # (the failure-path window).
                self._manager.arm_report_in_flight(info)
                Stats().inc_subagent_failed()
                await self._manager._write_tombstone_off_loop(info, "error")
                logger.warning("Subagent %s lost its session: %s", info.id, exc)
        elif (
            hop_verdict := runtime_hop_verdict(
                info, exc, shutting_down=self._manager._shutting_down
            )
        ) is not None:
            # A spent allowance or a rejected login on the first request, before
            # any output: the operator's agent.acp_failover chain names a later
            # backend, so the run is torn down and respawned there (the respawn
            # picks the member and records the hop). The gate is in
            # ``runtime_hop_verdict``; without an enabled block nothing changes.
            info._failover_verdict = hop_verdict
            info._failover_detail = _redact(str(exc))[:MAX_ERROR_DETAIL_LEN]
            info._force_dedicated = True
            info._recovering = True
            logger.warning(
                "Subagent %s: %s on its first request; trying the next agent.acp_failover member",
                info.id,
                hop_verdict,
            )
            self._manager._schedule_cancel_recovery(info, reason=RUNTIME_FAILOVER_REASON)
        elif info._reap_started and is_runtime_death(exc):
            # The ECHO of our own teardown, not a fault of the run:
            # ``_force_reap`` resets the session BEFORE cancelling this task,
            # so the stream raises ``AcpProcessDied`` first. Recording that
            # would make every stop read as a runtime death. Only the runtime
            # death is the echo; any OTHER exception keeps the traceback below.
            # The record names the stop instead: a user/parent stop stays
            # neutral, a deadline reap is a failure naming the deadline.
            # Setting ``done`` here wins the first-arrival record (guard 1 in
            # ``_force_reap``). The REPORT is left to the reap, which claims
            # it after its kill has decided (``supersede_recovery=True``); a
            # report from this ``finally`` would publish before the kill
            # decided and lose a fallback failure.
            reap_owns_report = True
            origin = info._stop_origin or "the reaper"
            if not info.done:
                await self._manager._tombstone_landed(
                    info,
                    self._record_reap_ending_impl(
                        info, "the runtime was torn down before the run finished"
                    ),
                )
            # One attributable line, at the level the action deserves: a
            # user's own stop is routine; a parent end or a deadline reap
            # discarded live work the user did not ask to lose.
            log = logger.info if info._reap_reason == "user_stop" else logger.warning
            log(
                "Subagent %s stopped mid-turn by %s (the stream reported: %s)",
                info.id,
                origin,
                _describe_exception(exc),
            )
        else:
            if not info.done:
                # Story appended INSIDE the MAX_ERROR_DETAIL_LEN cap (the text
                # reaches a WS frame and the Subagents panel); the budget trims
                # the error text, never the story.
                info.error = append_fallback_story(
                    _describe_exception(exc), exc, budget=MAX_ERROR_DETAIL_LEN
                )
                from kiro_crew.edition_locks import runtime_fabric_on

                if runtime_fabric_on():
                    from kiro_crew.subagent_shared_death_fabric import (  # noqa: PLC0415
                        name_shared_death,
                    )

                    info.error = name_shared_death(
                        info.error,
                        exc,
                        info._shared_provider or self._manager._sessions.get_provider(session_key),
                        budget=MAX_ERROR_DETAIL_LEN,
                    )
                info.done = True
                # Same synchronous flip+arm as the timeout arm above
                # (the failure-path window).
                self._manager.arm_report_in_flight(info)
                Stats().inc_subagent_failed()
                if not self._leave_for_next_start_impl(info):
                    await self._manager._write_tombstone_off_loop(info, "error")
            if info._ending_claimed:
                logger.error("Subagent %s completed, then its run raised", info.id, exc_info=exc)
            else:
                logger.exception("Subagent %s failed", info.id)
    finally:
        # Every ending but a claimed one leaves result.txt capped before its
        # report exists, so the parent reads a bounded file. Bounded, and it
        # never raises, so it cannot keep the report below from spawning.
        await self._cap_unclaimed_result_impl(info)
        # The completion event names an isolated run's worktree and its commits.
        # A cancellation here is swallowed, so the report below is still spawned.
        try:
            await read_worktree_note(info)
        except asyncio.CancelledError:
            pass
        # Guard 3 of 3 — the terminal REPORT, owned by the finalize claim.
        # Taken (and the report task SPAWNED) before the teardown awaits
        # below, so a cancellation landing anywhere in teardown cannot
        # strand the outcome: the shielded task is already live. The claim
        # returns False while _recovering without consuming itself, so a
        # pending cancel-recovery respawn is not reported done and its
        # respawned run can claim later.
        report_task = None
        # Set once this finally's session teardown has finished, so the
        # already-spawned report holds its "delivered" tombstone until the
        # child is provably gone (see `_report_terminal`).
        teardown_done = asyncio.Event()
        # Published where it survives this record being evicted: a settlement
        # that happens OUTSIDE this report (the parent's queue drain)
        # can come due after a dashboard clear/cancel has removed the run
        # from _agents AND _tasks, and it still must not tombstone a child that
        # is being killed.
        self._manager._teardown_gates[info.id] = teardown_done
        if reap_owns_report:
            # The reap publishes the report once its kill has decided; the run
            # still records its own cost. Keep an ``info.elapsed`` a tombstone
            # write already set, so disk and the terminal event agree.
            if info.elapsed <= 0:
                info.elapsed = time.time() - info.started
            self._manager._record_cost(info)
        elif self._manager._claim_finalize(info):
            if info.elapsed <= 0:
                info.elapsed = time.time() - info.started
            self._manager._record_cost(info)
            report_task = self._manager._spawn_terminal_report(
                info,
                source="Subagent",
                injection_timeout_reason=(
                    f"delivery timed out after {int(_ON_DONE_TIMEOUT)}s" " (queue + injection)"
                ),
                mark_delivered_on_success=True,
                settle_digest=True,
                teardown_done=teardown_done,
            )
        # Nested try/finally: the teardown awaits must never be able to skip
        # the bookkeeping below (see `_teardown_run_session`).
        try:
            if not info.reaped:
                await self._manager._teardown_run_session(info, session_key)
        finally:
            # The floor the run inherited goes with its session, and so does the one its
            # start noted for a sub-agent parent (``turn_session._start_session``), unless
            # another run is on that conversation or was spawned by it. Every later start
            # inherits again. A chat's own floor is never retired here.
            try:
                from kiro_crew.chat_sandbox_floor import forget_floor

                live = list(self._manager._sessions.session_keys())
                for run in self._manager._agents.values():
                    if run is not info and not run.done:
                        live.append(run.conversation_key or f"subagent:{run.id}")
                        live.append(run.parent_session_key or "")
                for held in (session_key, info.parent_session_key or ""):
                    if held.startswith("subagent:"):
                        forget_floor(held, live_keys=live)
            except Exception:
                logger.debug("sandbox floor retire failed for %s", info.id, exc_info=True)
            # Guard 2 of 3 — SLOT accounting on its own one-shot token, so
            # the count is released exactly once whichever terminal path
            # arrives first (and is NOT skipped just because the reaper set
            # `reaped`, which would leak slots).
            if self._manager._release_slot(info):
                self._manager._running_count -= 1
                self._manager._drain_queue()
            # The run's session is torn down, so what it held is free memory
            # again: a start waiting for memory is re-checked now, not at its
            # admit wait (a no-op when none waits).
            self._manager._admission.wake_memory_waits("child_terminal")
            # A run that ended while parked on a wait: its resume entry
            # must not hand a slot to a finished run, and its dependency
            # scope must stop counting it (a finished probe is the scope's
            # recovery signal).
            if info._resume_pending:
                self._withdraw_resume(info)
            _coordinator = getattr(self._manager, "_taskq_dependency_coordinator", None)
            if _coordinator is not None:
                try:
                    _coordinator.forget(info.id)
                except Exception:
                    logger.debug("dependency forget failed for %s", info.id, exc_info=True)
            self._manager._tasks.pop(info.id, None)
            # Teardown is done (or was skipped because the reaper did it) —
            # release the report's delivered-tombstone gate. Unconditional,
            # so the report can never wedge on a cancelled teardown.
            teardown_done.set()
            # Set BEFORE the entry is dropped: a waiter that already holds the
            # event is released by the line above, and one arriving after finds
            # no entry, which now means exactly "nothing left to wait for".
            self._manager._teardown_gates.pop(info.id, None)
            self._forget_finished_live_state(info)
            if info._remote_workspace:
                # Last, since it awaits, so a cancellation cannot skip the
                # bookkeeping; a continuation re-inherits before it starts.
                from kiro_crew.coder.session_launch import forget_subagent_environment

                await forget_subagent_environment(session_key)

    # Wait for the shielded report task spawned above, except during shutdown:
    # the cancellation is consumed by now, so `shield` would wait out the full
    # _ON_DONE_TIMEOUT (up to 20 minutes) inside `cancel_all()`'s gather. The
    # task is in `self._report_tasks`, so `cancel_all()`'s bounded drain owns it.
    if report_task is not None and not self._manager._shutting_down:
        await self._manager._await_report(report_task)


async def _touch_activity_impl(self: RunEventCoordinator, info: SubagentInfo) -> None:
    """Record stream activity for idle-stall detection.

    Updates ``last_activity`` and, if the subagent was flagged
    stalled by the reaper, clears the flag and notifies the UI so the
    running-card drops the "stalled" warning the moment work resumes.
    """
    info.last_activity = time.time()
    info._last_activity_mono = time.monotonic()
    info._stall_suspect_at = 0.0  # activity resets the 2-sweep confirmation
    # Retire the oracle so the next suspicion samples a fresh baseline rather
    # than differencing against counters from before this activity, and bump
    # the generation so a consult submitted before this moment cannot land a
    # stalled verdict on an agent that has just proven it is working.
    if info._stall_oracle is not None:
        info._stall_oracle = info._stall_oracle.fresh()
    info._stall_gen += 1
    info._stall_notice_owed = None
    if info.stalled:
        info.stalled = False
        await self._manager._fire_event("subagent_stalled", info, {"stalled": False})


async def _fire_event_impl(
    self: RunEventCoordinator, etype: str, info: SubagentInfo, extra: dict | None = None
) -> None:
    # Recorded before the frame goes out, so a slots push serialized after
    # this frame can never carry an older depth than the frame did.
    if etype == "subagent_queued":
        frame = extra or {}
        label = {k: v for k, v in frame.items() if k != "queued"} if "reason" in frame else None
        self._manager._published_depths.record(info.parent_session_key, frame.get("queued"), label)
    # A retry or recovery is the newer health state, so it ends a stall here
    # as it does on the card: a reconnect snapshot replays `info.stalled` and
    # must not bring the older stall back over the retry. The suspicion also
    # restarts, so the reaper needs two fresh sweeps to flag it again.
    if etype in ("subagent_retrying", "subagent_recovering"):
        info.stalled = False
        info._stall_notice_owed = None
        info._stall_suspect_at = 0.0
    if self._manager._on_event:
        try:
            await self._manager._on_event(etype, info, extra or {})
        except Exception:
            logger.warning("on_event failed for %s/%s", etype, info.id, exc_info=True)
    # A child started or ended while its parent still advertises waiting rows:
    # re-derive the depth from state, and publish it only if it changed. A path
    # that pops or ends a row without its own emit would otherwise leave the
    # table (and every slots push, including a reload's first) holding a count
    # nothing will clear; a path that did emit already published this count, so
    # a heal that agrees with it sends nothing. One read per lifecycle edge, and
    # only for a parent with a non-zero entry.
    if (
        etype in ("subagent_spawn", "subagent_done")
        and self._manager._published_depths.get(info.parent_session_key) > 0
    ):
        self._request_queue_depth(info.parent_session_key, set(), heal=True)
