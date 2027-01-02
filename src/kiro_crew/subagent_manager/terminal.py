"""Terminal behavior for the SubagentManager facade."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._component import ManagerComponent

if TYPE_CHECKING:
    from ..subagent import (
        _ON_DONE_TIMEOUT,
        _RESET_TIMEOUT,
        _TEARDOWN_REPORT_GRACE,
        MAX_ERROR_DETAIL_LEN,
        SUBAGENT_COMPLETION_PREFIX,
        Iterable,
        Mapping,
        ProcessHandle,
        Stats,
        SubagentInfo,
        _done_result,
        _injection_notice_outcome,
        _parked_at_spawn_approval,
        _redact,
        _timeout_context,
        _ws_result_path,
        add_handle,
        asyncio,
        child_process_helpers,
        completion_notes,
        ending_fence,
        failure_name,
        format_subagent_usage,
        join_failures,
        kill_each,
        kill_set,
        kill_verified_process,
        logger,
        mark_delivered,
        os,
        process_handle_of,
        process_survived_async,
        read_worktree_note,
        refresh_live_process_tree,
        sel,
        spawn_in_flight,
        teardown_capture,
        with_kill_failure,
    )


class TerminalCoordinator(ManagerComponent):
    """Own terminal transitions while state remains facade-owned."""

    __slots__ = ()

    def _record_crew_log_terminal(self, info: SubagentInfo) -> None:
        """Close *info*'s entry in the PARENT session's crew log, once.

        Called from the exclusive one-shot terminal report, so a child cannot be
        closed twice however the race between the reaper and ``_run``'s ``finally``
        resolves.

        The closer is chosen from the runtime's own three-way ``outcome`` and never
        re-derived from error-nullability: ``completed`` closes as a completion, and
        ``stopped`` and ``failed`` both close through ``subagent/failed`` carrying
        which one it was. A stop is not a success and must not read as one, and it
        is not an error either.

        The parent session and the turn that asked are read back from the origin
        pinned at the dispatch, and released here -- the parent is very likely on a
        different turn by now, and asking which one would file this outcome under a
        turn that did not cause it. An unknown origin means the dispatch was never
        recorded (the flag was off then, or the parent could not be resolved), and
        the emitter's empty-session-id no-op drops the closer rather than inventing
        an opener for it.

        Every name is imported inside the body: this method does not end in
        ``_impl``, so it keeps this module's globals, where the facade's imports
        exist only under ``TYPE_CHECKING``.
        """
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.subagent import logger as _logger

        try:
            if not crew_log_emit.enabled():
                return
            sid, _asking_turn = crew_log_emit.child_origin(info.id)
            if not sid:
                # Pinned but never opened -- a spawn the approval gate declined.
                # It closes nothing, and the pin is dropped here rather than left
                # for the FIFO to evict.
                crew_log_emit.forget_child_origin(info.id)
                return
            # The pin is READ here and released in the finally, after the entry is
            # handed to the writer. It is the only thing covering the gap the
            # normal path opens: `done` flips in the run loop, which drops the
            # child from the manager's running set, and this method runs later
            # from the report task -- so between them the child is neither running
            # nor owed, and a repair reading there would close it as `unknown`
            # ahead of the outcome below. Releasing after the handover means the
            # writer's debt takes over from the pin with no instant in between.
            # Reporting stays one-shot without the pop: every route here is gated
            # on `_claim_finalize`, which hands out one token.
            elapsed_ms = int(max(0.0, float(info.elapsed or 0.0)) * 1000)
            # The run's own accumulator, already cumulative across every attempted
            # turn. Handed over as measured: the emitter is the one place that decides
            # what a charge has to be to be written, and it refuses anything not
            # positive and finite. Screening here as well would put that rule in two
            # places, where only one of them is the writer.
            credits = float(info.credits or 0.0)
            # The session the child last ran in: this attempt's, or an earlier
            # attempt's when a recovery never got one; "" when none ever did.
            child_sid = str(
                getattr(info, "_session_id", "") or getattr(info, "_last_session_id", "") or ""
            )
            outcome = info.outcome
            if outcome == "completed":
                crew_log_emit.on_subagent_completed(
                    sid,
                    agent_id=info.id,
                    duration_ms=elapsed_ms,
                    credits=credits,
                    child_sid=child_sid,
                )
            else:
                crew_log_emit.on_subagent_failed(
                    sid,
                    agent_id=info.id,
                    reason=info.error or "",
                    outcome=outcome,
                    duration_ms=elapsed_ms,
                    credits=credits,
                    child_sid=child_sid,
                )
        except Exception:
            _logger.debug("crew log: closing a subagent entry failed", exc_info=True)
        finally:
            # Unconditional: a pin this method fails to release is a child the
            # repair would treat as live forever.
            try:
                crew_log_emit.forget_child_origin(info.id)
            except Exception:
                _logger.debug("crew log: releasing a child origin failed", exc_info=True)

    def _record_terminal_metric(self, info: SubagentInfo) -> None:
        """Count *info* reaching a terminal state, once; never raises.

        Called from the same exclusive point as :meth:`_record_crew_log_terminal`
        and for the same reason -- past the finalize claim, so the reaper and the
        run loop's ``finally`` cannot both increment -- but NOT from inside it:
        that method returns early when the crew log emitter is off, and this
        series is gated on ``telemetry.enabled`` alone. Counting a run only on
        installs that happen to keep a crew log would make every rate read off
        this counter describe a population nobody chose.

        The outcome is the runtime's own three-way classification, folded onto a
        closed enum. ``result`` says only whether a completed run's result was
        empty (``events.SUBAGENT_RESULT_VALUES``). Nothing else from the record is
        published: the ``error`` text, the result text, the agent name and the
        task are all free text.

        Like every other name in this module's methods, the import is inside the
        body (see :meth:`_record_crew_log_terminal`).
        """
        from kiro_crew.metrics.events import (
            SUBAGENT_COMPLETED,
            emit_counter,
            subagent_outcome,
            subagent_result_kind,
        )
        from kiro_crew.subagent import logger as _logger

        try:
            outcome = subagent_outcome(getattr(info, "outcome", None))
        except Exception:
            # ``outcome`` is a PROPERTY, so reading it is the one line here that
            # can raise, and a record whose outcome cannot be read is exactly the
            # one the remainder member names.
            _logger.debug("metrics: reading a subagent terminal outcome failed", exc_info=True)
            outcome = subagent_outcome(None)
        try:
            # Only whether the result was empty leaves this method, never its text.
            result = subagent_result_kind(
                outcome,
                getattr(info, "result", ""),
                getattr(info, "result_truncated", False),
                returned_reply=getattr(info, "returned_reply", None),
            )
        except Exception:
            result = "none"
        emit_counter(SUBAGENT_COMPLETED, {"outcome": outcome, "result": result})

    def _finish(self, info: SubagentInfo) -> None:
        """Make *info*'s ending final, in the one order every terminal report uses.

        The order is settle, record, flip. Usage still pending is settled first,
        as the reap does before its tombstone, so the crew log closer, the
        tombstone and the ``subagent_done`` frame all carry the same credits. The
        crew log closer and the terminal metric are then written from the settled
        record, and only after them is ``done`` flipped. The caller broadcasts
        next, so the frame is built from the record this method made final.

        Called once per run, from the exclusive terminal report past the finalize
        claim.

        Contains no ``await``: the steps cannot interleave with another task.
        Every name is imported inside the body, like
        :meth:`_record_crew_log_terminal`.
        """
        if info._credit_accounting is not None:
            info._credit_accounting.settle()
        self._record_crew_log_terminal(info)
        self._record_terminal_metric(info)
        # This flip matters on the paths that reach a terminal without the run
        # loop. On the normal path the loop flipped ``done`` long ago, and the
        # closer above is covered by the child's origin pin, which
        # `_record_crew_log_terminal` holds until the closer reaches the writer.
        info.done = True
        # Arm the done-but-unreported hold in the same synchronous block as
        # the flip, so the hold and the flip can never be observed apart: from
        # this line until the completion consumer lands the member's
        # contribution, ``batch_reports_in_flight`` holds the wave-close
        # fallback open.
        self._manager.arm_report_in_flight(info)

    def _claim_finalize_impl(self, info: SubagentInfo, *, supersede_recovery: bool = False) -> bool:
        """Claim the exclusive right to report ``info``'s terminal outcome.

        Returns True for exactly one caller. Both the reap path and ``_run``'s
        ``finally`` call this and report only if it returns True, so the parent
        is notified exactly once no matter which wins the race or whether the
        loser is cancelled part-way through its teardown. One exception: a run
        whose stream died under a reap's own reset (the reap-echo arm) does not
        claim at all -- the reap does, after its fallback kill has decided, so
        the report it publishes carries a kill that failed (see ``_run``).

        Contains no ``await``, so on a single-threaded event loop the
        check-and-set is atomic with respect to other tasks.

        Returns False while ``_recovering`` — a cancel-recovery respawn is
        pending and the agent must not be reported done yet — leaving the claim
        OPEN so the respawned run can take it later.

        ``supersede_recovery=True`` overrides that withholding and is used ONLY
        by definitively-terminal callers (`_force_reap`, which also serves user
        Stop). Without it a reap landing inside the recovery window stranded the
        outcome: the reap was refused the claim, performed teardown and set
        ``reaped``, reported nothing — and `_resume`'s ``reaped`` abort path
        bare-returns, so no path ever reported and the agent sat unfinished
        until the reaper's wall-clock deadline. Superseding also clears
        ``_recovering``, because a killed agent has nothing left to respawn.

        Scope note: this token governs REPORTING only, and it deliberately does
        NOT consult ``info.done``. Gating it on ``done`` is wrong:
        if ``_run_inner`` set ``done`` while the reap awaited its session reset,
        the reaper refused the claim, still marked ``reaped``, and ``_run``'s
        finally then skipped its own claim — nobody reported. The terminal RECORD
        (tombstone/stat) keeps its own ``not info.done`` guard and slot accounting
        has its own one-shot token (:meth:`_release_slot`); three concerns, three
        guards. Session teardown stays keyed on ``reaped``.
        """
        if info._recovering and not supersede_recovery:
            return False
        if info._finalized:
            return False
        if info._recovering:
            # A terminal reap/stop SUPERSEDES a pending cancel-recovery respawn:
            # the agent is being killed, so there is nothing left to respawn.
            # Clearing the flag here is what keeps `False` from meaning two
            # different things to this caller ("someone else already reported"
            # vs "withheld for a respawn that will report later") — the exact
            # conflation this token exists to remove.
            info._recovering = False
        info._finalized = True
        return True

    def suppress_retired_delivery_impl(
        self, info: SubagentInfo, members: Iterable[str] = ()
    ) -> bool:
        """Suppress *info*'s delivery when its parent has been retired; True if it did.

        Retired means the teardown marked *info*'s own id, or one of *members*
        (the ids a parked completion carries or holds), in
        ``_teardown_cancelled_ids``. ``_on_done`` and the gateway's routes resolve
        the parent key through the session registry and inject, which CREATES a
        session when none is live, so delivering a retired completion rebuilds the
        conversation the teardown took down and seeds it with a retired run's text.
        The terminal report asks this before ``_on_done``, and a parked completion
        before its route (``_finish_parked``). False leaves the record untouched.

        On True the delivery is stopped and the wave hold released with it. A wave
        member parks its siblings' announces on its own digest (``_digest_held_at``,
        ``_digest_settle_deliveries``), and the reaper's hold-expiry sweep arms a
        ``force_digest_flush`` for a batch whose hold has aged out. That flush builds
        a SYNTHETIC record with a fresh id, which the id gate cannot match, so it
        would reach ``_on_done`` on its own and rebuild the retired parent's
        conversation. Dropping *info* out of the hold and marking the siblings it was
        holding leaves no injector armed for the wave. The siblings are NOT marked
        delivered: their results never reached a parent, so orphan reconciliation
        must still be able to find them. A memory-wait expiry held here is the
        exception: it has no folder, and the store owes its report only to the parent
        that ended, so its owed mark is cleared. *info*'s own id is discarded from the
        gate, which has done its job for it, so the gate depends on its age backstop
        only for an id whose delivery is never attempted; and ``_report_delivered``
        is set, since the report was owed only to the parent that ended. The run's
        result file is unaffected; a caller holding the completion's own delivery
        marks writes them.
        """
        gate = getattr(self._manager, "_teardown_cancelled_ids", ())
        if info.id not in gate and not any(member in gate for member in members):
            return False
        info._digest_held_at = 0.0
        held, info._digest_settle_deliveries = info._digest_settle_deliveries, []
        if held:
            self._manager._teardown_cancelled_ids.update(delivery.agent_id for delivery in held)
            owed = [delivery.agent_id for delivery in held if delivery.report_owed]
            if owed:
                self._manager._admission.taskq_clear_owed_reports(owed)
        logger.info("Reaper: skipping parent delivery for %s — its parent ended", info.id)
        self._manager._teardown_cancelled_ids.discard(info.id)
        info._report_delivered = True
        return True

    async def _report_terminal_impl(
        self,
        info: SubagentInfo,
        *,
        source: str,
        injection_timeout_reason: str,
        mark_delivered_on_success: bool,
        settle_digest: bool = False,
        teardown_done: "asyncio.Event | None" = None,
        gate: "asyncio.Future[bool] | None" = None,
    ) -> bool:
        """Deliver ``info``'s one-shot terminal report as a single unit.

        This is the exact work the finalize claim guards: fire the
        ``subagent_done`` WS event, then inject the completion into the parent
        (``_on_done``) with its ``_ON_DONE_TIMEOUT`` cap, timeout handling, and
        (for the ``_run`` path) the result.txt TTL / workspace-cleanup
        bookkeeping.

        Why this is a separate coroutine run under ``asyncio.shield`` (see
        ``_run_terminal_report``): the claim makes reporting EXCLUSIVE but not
        ATOMIC. A claimer cancelled mid-report (``_force_reap`` /
        ``cancel_all()`` cancelling the task while it awaits ``_fire_event`` or
        ``_on_done``) would exit without delivering, and the other path — seeing
        the claim already taken — stays silent, so the completed outcome never
        reaches the parent. Running the report on a shielded, strongly-held task
        makes it complete independently of caller cancellation.

        ``gate`` is for a caller that spawns this report BEFORE the record is
        final -- ``_force_reap``, ahead of the reset and kill awaits it may be
        cancelled at -- so the task exists, strongly held and drained by
        ``cancel_all()``, before any point the caller can be cancelled at. The
        report waits on it: ``True`` once the caller holds the finalize claim
        and the record is written, and the payload is built from ``info`` only
        then; ``False`` when the claim went to another path, which reports, and
        this task returns without a word (its caller disowns it from
        ``_report_owners`` before releasing it, so its exit latches nothing).
        A stop of a queued run whose cancel did not land passes one too: it
        resolves once that cancel is durably settled (``_report_queued_stop``).

        The two call sites (reap vs. ``_run``'s ``finally``) differ only in the
        injection-timeout reason string, the log ``source`` prefix, and whether
        a successful delivery marks the result delivered — those are passed as
        arguments rather than unified away. The WS payload is identical (both
        set ``info.elapsed`` before calling), so it is built from ``info`` here.
        """
        if gate is not None and not await gate:
            return True
        # The run path spawns this report AHEAD of its session teardown (so a
        # cancellation landing in the teardown cannot strand the outcome) and
        # the record is not final until that teardown has decided: a reset that
        # left the process standing ends in a kill, and a kill the run's own
        # ``finally`` could not deliver is folded into ``info.error`` there
        # (``_teardown_run_session``). Published ahead of it, the parent
        # received a clean completion, the ``delivered`` tombstone below hid the
        # surviving process from orphan reconciliation, and nothing ever named
        # it. So the payload is built only once the teardown is done: the event
        # is set in the caller's ``finally`` whatever the teardown did (return,
        # raise or cancellation), and the wait is bounded so the report can
        # never wedge. The teardown's reset half is bounded by ``_RESET_TIMEOUT`` and its kill
        # half by ``_TEARDOWN_KILL_TIMEOUT``, so an ordinary teardown decides in
        # this grace; one held past both can still leave the kill UNDECIDED.
        # Published clean then, ``mark_delivered`` would write the tombstone that
        # excludes the folder from orphan reconciliation, and the teardown's later
        # decision could not land on it (a ``delivered`` tombstone is never
        # re-written). So a wait that runs out publishes the record with the kill
        # named undecided, through the one spelling of the suffix
        # (``with_kill_failure``): ``outcome`` reads ``failed``, no ``delivered``
        # tombstone is written, and the teardown's eventual decision joins the
        # record it finds. A run that claimed its completed ending keeps its
        # answer in that completion (``_compose_subagent_completion``). ``None``
        # is a caller that decided the kill before spawning this (the reap).
        if teardown_done is not None and not teardown_done.is_set():
            grace = _RESET_TIMEOUT + _TEARDOWN_REPORT_GRACE
            try:
                await asyncio.wait_for(teardown_done.wait(), timeout=grace)
            except asyncio.TimeoutError:
                logger.warning(
                    "Subagent %s: teardown had not decided its kill %.0fs after the record; "
                    "publishing with the kill named undecided",
                    info.id,
                    grace,
                )
                info.error = with_kill_failure(
                    info.error or "",
                    f"the teardown had not decided its kill {grace:.0f}s after the record; "
                    "not confirmed",
                )
        # A queued synthetic terminal is registered before all sibling reports
        # are scheduled, with ``done=False`` as a batch-completion hold. The
        # exclusive report task owns the terminal transition; flipping here
        # means only the last sibling can observe the batch as fully settled.
        # ``_finish`` settles, records and flips; the broadcast below follows it.
        self._finish(info)
        try:
            return await self._report_terminal_guarded_impl(
                info,
                source=source,
                injection_timeout_reason=injection_timeout_reason,
                mark_delivered_on_success=mark_delivered_on_success,
                settle_digest=settle_digest,
                teardown_done=teardown_done,
            )
        finally:
            # ONE structural release replacing the former per-arm clears: by
            # the time the report coroutine ends -- success (the consumer
            # already released the hold inside its accounting block; this is
            # an idempotent no-op), injection timeout, announce failure,
            # cancellation, or the no-consumer early return -- the report is
            # not in flight. A hold that outlived its report would
            # strand the wave-close fallback forever; releasing here keeps the
            # wave's degraded a-sibling-can-close liveness instead.
            self._manager.consume_report_hold(info.batch_id, info.id)
            from kiro_crew import subagent_backend_guards

            subagent_backend_guards.note_unreached(info)

    async def _report_terminal_guarded_impl(
        self,
        info: SubagentInfo,
        *,
        source: str,
        injection_timeout_reason: str,
        mark_delivered_on_success: bool,
        settle_digest: bool = False,
        teardown_done: "asyncio.Event | None" = None,
    ) -> bool:
        """Body of :meth:`_report_terminal_impl` past the terminal transition.

        Split out so the done-flip + hold-arm in :meth:`_report_terminal_impl`
        can wrap the ENTIRE remainder -- every await, every failure arm, every
        early return -- in one structural ``try/finally`` release without
        re-indenting the report machinery. Only :meth:`_report_terminal_impl`
        may call this. (The ``_impl`` suffix keeps it inside
        ``bind_component_globals``' rebind set, like every other coordinator
        body that touches ``subagent`` module globals.)
        """
        # A report a Stop or a reap publishes does not wait for the run's own
        # ``finally``, where an isolated run's worktree line is read.
        await read_worktree_note(info)
        await self._manager._fire_event(
            "subagent_done",
            info,
            {
                "elapsed": info.elapsed,
                "credits": info.credits,
                "cost_usd": info.cost_usd,
                "error": _redact(info.error) if info.error else None,
                "stopped": info.user_stopped,
                "outcome": info.outcome,
                "task": _redact(info.task),
                "agent": _redact(getattr(info, "run_agent", info.agent)),
                "label": _redact(info.label),
                # The sub-agent's own session key (see build_subagent_snapshot):
                # lets a client fetch this node's own context-trace even after
                # it has finished.
                "child_session": info.conversation_key or f"subagent:{info.id}",
                # The model actually served. By the terminal
                # report this is the authoritative value on every provider — the
                # CC/raw path has completed at least one turn, so its
                # ``_resolved_model_id`` is populated (refreshed in ``_run``).
                "model": info.resolved_model,
                # Carry the requested pin on the terminal report too, redacted
                # like the spawn frame: after a reconnect the completed card is
                # rebuilt from this event alone, so without it the live-downgrade
                # amber chip would silently vanish from a downgraded finished run.
                "requested_model": _redact(info.requested_model),
                "backend": info.harness_backend,
                "picked_model": _redact(info.picked_model),
                "result": _done_result(info.result),
                # WHY the run ended and whether ``result`` is a partial, so the
                # parent does not infer success from ``error`` being unset.
                "stop_reason": info.stop_reason,
                "stop_class": info.stop_class,
                "partial": info.partial,
                # A normal end whose final segment leaked a tool call as
                # text: completed, but that last call never ran.
                "leaked_tool_call": bool(getattr(info, "leaked_tool_call", False)),
            },
        )
        # A terminal is where the user watches the wave settle, so it
        # re-publishes the parent's authoritative queued depth. The pushed
        # count is advisory and otherwise only reset on a reconnect's snapshot;
        # without this, a missed or superseded frame leaves "N waiting to
        # start" and its wait reason on the card after every run has finished.
        # A queued-stop terminal is the exception: it is the synthetic record
        # of a row stopped before it started, and the stop that removed the row
        # has already asked for the depth (and a read that fails is retried),
        # so another request would only discard that stop's read and queue a
        # fresh one behind the stop's settle writes. Guarded: an advisory emit
        # must never cost the parent its completion.
        if info.parent_session_key and not info.queued:
            try:
                self._manager._emit_queue_depth(info.parent_session_key, info.batch_id)
            except Exception:
                logger.debug("queue-depth re-emit failed after terminal", exc_info=True)
        # The ending's tombstone is written on a worker thread, and a reap queues
        # it without waiting so its slot release and row settle stay in one loop
        # step. The wait is here, past the frames above: the record is on disk
        # before delivery is tried and before the reap that awaits this returns.
        # A cancel is re-raised, so a report the shutdown cancels here ends
        # cancelled and ``cancel_all`` re-admits the run to orphan recovery.
        await self._manager._await_record_writer(info)
        if not self._manager._on_done:
            # No parent consumer is wired: nothing will ever deliver it here.
            info._report_delivered = True
            return True
        # A retired parent gets no injection. The ``subagent_done`` event above has
        # already gone out, so a dashboard watching the card still sees the run end.
        if self.suppress_retired_delivery_impl(info):
            return True
        if info._left_for_next_start:  # reported by the next start's orphan sweep
            return True
        try:
            await asyncio.wait_for(self._manager._on_done(info), timeout=_ON_DONE_TIMEOUT)
            # The outcome has REACHED the parent. Recorded before any further
            # await so a shutdown cancellation landing in the teardown wait or
            # the tombstone write below is not mistaken for a lost delivery by
            # `cancel_all()` (which would re-deliver it on the next start).
            info._reported_to_parent = True
            if not (info._digest_held or info._delivery_queued or info._report_undelivered):
                # Its guard note is in the parent's context now (any other ending:
                # ``note_unreached`` below).
                from kiro_crew import subagent_backend_guards

                subagent_backend_guards.note_reached(info)
            if settle_digest:
                # _on_done returned without raising, so the wave digest (if this
                # was the final member) has been handed off. Only NOW settle the
                # held members' delivery tombstones.
                await self._manager._settle_digest_holds(info)
            # Digest-held wave members are NOT marked delivered here: their
            # result has not reached the parent yet (the gateway marks them when
            # the digest fires), so a restart mid-wave leaves them visible to
            # orphan reconciliation.
            #
            # A QUEUED injection is the same statement about a different wait:
            # the announce is parked in the parent's slot queue, so the result is
            # not in its context yet and the retention clock must not start (the
            # drain settles it). Both flags are set by the gateway inside
            # _on_done, above.
            delivered = False
            if (
                mark_delivered_on_success
                and not info.error
                # A completed run whose kill failed keeps an empty error, so the
                # flag sends it to the ``leaked_process`` branch below.
                and not info._leaked_process
                and not info._digest_held
                and not info._delivery_queued
                # A report the gateway gave up on reached the parent at most as a
                # notice queued in the slot's memory, so the folder stays visible
                # to restart reconciliation until the drain of that notice
                # settles it.
                and not info._report_undelivered
            ):
                # The teardown has decided by now (this report waited for it), so
                # no error and no leaked process means the process is gone: only
                # then does a plain ``delivered`` tombstone end reconciliation.
                #
                # Retain result.txt for a TTL grace window instead of deleting
                # it now, so the parent can read the full transcript
                # (spawn_status / read / grep) after the completion event. A
                # "delivered" tombstone excludes it from orphan reconciliation;
                # the reaper prunes it after agent.subagent_result_ttl_secs.
                try:
                    # Off the loop: this writes a file and also reads the
                    # existing tombstone, so that the terminal outcome an earlier
                    # write recorded is not erased by this one. The drained path
                    # offloads the same call for the same reason. The terminal
                    # usage still travels with it -- offloading must not cost the
                    # tombstone its elapsed and credits. Through the run's writer
                    # queue, so it lands after an ending's tombstone that is
                    # still on its worker thread.
                    await self._manager._write_record_in_order(
                        (info,), mark_delivered, info.id, elapsed=info.elapsed, credits=info.credits
                    )
                except Exception:
                    logger.debug("Failed to mark subagent %s delivered", info.id, exc_info=True)
                delivered = True
            elif (
                mark_delivered_on_success
                and info._leaked_process
                and not info._digest_held
                and not info._delivery_queued
                and not info._report_undelivered
            ):
                # A completed run whose kill left its process standing, and the
                # parent took the completion: the ``delivered`` tombstone ends the
                # run for reconciliation and its ``leaked_process`` flag hands the
                # process to the next start, which ends it without a notice. A
                # queued or digest-held delivery writes nothing here, so a
                # restart before the parent consumes it still finds the folder
                # and re-delivers the completion; so does an injection the
                # gateway gave up on, which returns normally from ``_on_done``.
                try:
                    await self._manager._write_record_in_order(
                        (info,),
                        mark_delivered,
                        info.id,
                        elapsed=info.elapsed,
                        credits=info.credits,
                        leaked_process=True,
                        outcome=info.outcome,
                        detail=_redact(info.error)[:MAX_ERROR_DETAIL_LEN] if info.error else "",
                    )
                except Exception:
                    logger.debug("Failed to mark subagent %s delivered", info.id, exc_info=True)
                delivered = True
            if delivered:
                # Both branches above mean the parent took the completion, so
                # the copy in its workspace (agent-{id}.md) has served its turn.
                # The directory is named after the parent's SLOT, which a
                # channel-born parent has while its session key stays the
                # channel's own; without a tab there is no directory to clean.
                try:
                    # Lazy: the dashboard layer must not be imported by a core
                    # module at import time.
                    from kiro_crew.dashboard.chat_utils import dashboard_slot_key
                    from kiro_crew.session_surface import dashboard_tab_name

                    slot_key = dashboard_tab_name(info.parent_session_key) or dashboard_slot_key(
                        info.parent_session_key
                    )
                    if slot_key:
                        _ws_result_path(slot_key, info.id).unlink(missing_ok=True)
                except Exception:
                    logger.debug("Failed to clean workspace result for %s", info.id, exc_info=True)
            return True
        except asyncio.TimeoutError:
            logger.error(
                "%s: completion injection timed out for %s after %.0fs",
                source,
                info.id,
                _ON_DONE_TIMEOUT,
            )
            # Kill the parent session's kiro-cli process so the next agent's
            # injection gets a clean provider instead of hitting "Prompt already
            # in progress" on the stuck one. The cancelled injection has released
            # any lease it held by now, so a turn still holding the session is the
            # parent's own, which the injection was only waiting behind: that one
            # is left running. A permit that release just handed to a queued
            # claimant names no holder yet, and that claimant gets the clean one.
            try:
                if self._manager._sessions.turn_holder(info.parent_session_key) is None:
                    await self._manager._sessions.reset(info.parent_session_key)
                else:
                    logger.info(
                        "%s: left parent %s running after the injection timeout: "
                        "its own turn holds the session",
                        source,
                        info.parent_session_key,
                    )
            except Exception:
                logger.debug(
                    "Failed to reset parent session %s after injection timeout",
                    info.parent_session_key,
                    exc_info=True,
                )
            self._manager.notify_injection_failed(info, reason=injection_timeout_reason)
            return False
        except Exception:
            logger.exception("%s: announce failed for %s", source, info.id)
            return False

    async def _run_terminal_report_impl(
        self,
        info: SubagentInfo,
        *,
        source: str,
        injection_timeout_reason: str,
        mark_delivered_on_success: bool,
        settle_digest: bool = False,
        teardown_done: "asyncio.Event | None" = None,
    ) -> bool:
        """Spawn the shielded terminal report and block until it completes.

        Convenience for callers that have no cancellable ``await`` between
        taking the claim and reporting (the cancel-recovery failure arm): there is no window in which a cancellation
        could strand the outcome before the report task exists, so spawning and
        awaiting can be adjacent. Callers that DO have awaits between the claim
        and the report must instead :meth:`_spawn_terminal_report` BEFORE those
        awaits and :meth:`_await_report` after, so the report task is already
        live (and shielded) no matter where the cancellation lands: ``_run``'s
        ``finally`` spawns ahead of its session teardown, and ``_force_reap``
        spawns ahead of its reset and kill, gated until its record is final.
        """
        return await self._manager._await_report(
            self._manager._spawn_terminal_report(
                info,
                source=source,
                injection_timeout_reason=injection_timeout_reason,
                mark_delivered_on_success=mark_delivered_on_success,
                settle_digest=settle_digest,
                teardown_done=teardown_done,
            )
        )

    def _spawn_terminal_report_impl(
        self,
        info: SubagentInfo,
        *,
        source: str,
        injection_timeout_reason: str,
        mark_delivered_on_success: bool,
        settle_digest: bool = False,
        teardown_done: "asyncio.Event | None" = None,
        gate: "asyncio.Future[bool] | None" = None,
    ) -> "asyncio.Task[bool]":
        """Launch :meth:`_report_terminal` on a strongly-referenced task.

        Returns immediately (no ``await``) so the caller can start the report
        BEFORE its own teardown awaits, guaranteeing the report exists and is
        held alive independently of the caller's fate. The task is retained in
        ``self._report_tasks`` (so it cannot be garbage-collected while its
        awaiter is cancelled, and so ``cancel_all()`` can drain it) and
        self-removes on completion. ``gate`` (see :meth:`_report_terminal`)
        lets a caller spawn before its record is final and release the report,
        or dismiss it, once it knows.
        """
        task = asyncio.create_task(
            self._manager._report_terminal(
                info,
                source=source,
                injection_timeout_reason=injection_timeout_reason,
                mark_delivered_on_success=mark_delivered_on_success,
                settle_digest=settle_digest,
                teardown_done=teardown_done,
                gate=gate,
            )
        )
        self._manager._report_tasks.add(task)
        # Owner map so `cancel_all()` can identify WHOSE outcome it is about to
        # abandon (and re-admit it to orphan recovery). Kept alongside the set
        # rather than replacing it: `_report_tasks` is the strong reference that
        # keeps the task alive, and both are cleared by the one done callback.
        self._manager._report_owners[task] = info

        def _forget(t: "asyncio.Task") -> None:  # type: ignore[type-arg]
            self._manager._report_tasks.discard(t)
            owner = self._manager._report_owners.pop(t, None)
            self._manager._run_events._forget_finished_live_state(info)
            if owner is None:
                # This task was DISOWNED: another path (a reap or Stop
                # teardown) took over reporting for the same agent and
                # relinquished this task. The hold is keyed by
                # ``(batch_id, agent_id)``, so the winning report shares this
                # agent's hold -- releasing it here would clear the hold the
                # winner still needs and reopen the premature-finalize window.
                # The winner owns the release (its own body/consumer or its own
                # ``_forget``). Return before touching the hold.
                return
            if not t.cancelled():
                # Retrieve the outcome so a failed report never logs
                # "Task exception was never retrieved".
                t.exception()
            # Strand-guard for the flip-site arms: a report task cancelled
            # BEFORE its first execution step never runs its body's structural
            # release, and a hold that nothing releases pins
            # ``batch_reports_in_flight`` -- making even the reaper's deadline
            # sweep skip the wave forever. By task-done time an OWNED report is
            # not in flight on ANY path, so this release is always correct (and
            # an idempotent no-op when the body or consumer already released).
            self._manager.consume_report_hold(info.batch_id, info.id)

        task.add_done_callback(_forget)
        return task

    def _release_slot_impl(self, info: SubagentInfo) -> bool:
        """Claim the exclusive right to free ``info``'s concurrency slot.

        Returns True for exactly one caller; that caller decrements
        ``_running_count`` once and drains the queue. Contains no ``await``, so
        the check-and-set is atomic with respect to other tasks on the loop.

        Why this is its OWN token rather than a side effect of ``done`` or
        ``reaped``: both terminal paths (`_force_reap` and `_run`'s ``finally``)
        can run for the same agent, and previous revisions inferred slot
        ownership from whichever flag happened to be set. That produced a double
        decrement in one interleaving and — after the flag order was changed to
        fix a delivery bug — no decrement at all in another, inflating
        ``_running_count`` and permanently starving the spawn queue. An explicit
        one-shot token makes the count independent of report and record ordering.

        Note the recovery respawn's own ``_running_count += 1`` re-admit is
        unaffected: it runs after the interrupted run's ``finally`` has already
        released, and this token is per-``SubagentInfo``.

        A ``queued`` record never holds a slot: admission registers a fresh,
        unqueued record when it takes one, and the records left ``queued`` are a
        waiting row's and a queued stop's terminal record. So no path frees a
        slot through one, whichever terminal path reaches it.
        """
        if info.queued:
            return False
        if info._slot_released:
            return False
        info._slot_released = True
        return True

    async def _force_reap_impl(
        self, agent_id: str, info: SubagentInfo, elapsed: float, *, reason: str = ""
    ) -> None:
        """Kill a subagent's session process and mark it done -- once, however many stops ask.

        A dashboard Stop racing a deadline reap (or a parent-end cancel racing
        either) ran two reaps over one run: both retained handles, both reset,
        both killed, and when the kill failed both appended the ``; kill
        failed: …`` suffix to the persisted record while only the first
        published a report -- the record on disk and the completion the parent
        received disagreed. The first caller runs the reap (``_reap_once``);
        a caller arriving while it is in flight joins it and returns once the
        record is final -- written, audited, the report released -- not once
        that report is delivered (``_reap_once`` settles the join there; the
        delivery, capped at ``_ON_DONE_TIMEOUT``, is the first caller's alone
        to wait on), so the kill is decided once, recorded once and
        reported once. The join is shielded: a joiner cancelled mid-wait (a
        Stop request whose client went away) leaves the reap it joined
        untouched. A caller arriving after the reap has finished finds the run
        reaped and does nothing.
        """
        in_flight = self._manager._reaps_in_flight.get(agent_id)
        if in_flight is not None:
            logger.info(
                "Reaper: %s is already being reaped; joining that reap (%s)",
                agent_id,
                reason or "deadline",
            )
            await asyncio.shield(in_flight)
            return
        if info._reap_started or info._ending_claimed:
            # Reaped already, or ending completed on its own: the run claimed
            # its completed ending (see ``SubagentInfo._ending_claimed``),
            # which is ``done`` to every stop.
            return
        settled: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._manager._reaps_in_flight[agent_id] = settled
        try:
            await self._manager._reap_once(agent_id, info, elapsed, reason=reason)
        finally:
            # Settled on every exit -- return, raise, or the cancellation the
            # arm below re-raises -- so a joiner never waits on a reap that
            # is gone.
            self._manager._reaps_in_flight.pop(agent_id, None)
            if not settled.done():
                settled.set_result(None)

    async def _reap_once_impl(
        self, agent_id: str, info: SubagentInfo, elapsed: float, *, reason: str = ""
    ) -> None:
        """The one reap of a run: teardown, record, audit, report. Entered via ``_force_reap``."""
        # The key the run's session is REGISTERED under -- the same derivation
        # as ``_run`` and ``_teardown_run_session``. A continuation
        # (``spawn_continue``) is a new run id on the ORIGINAL run's
        # conversation key, so ``subagent:<agent_id>`` would name a session
        # that is not there: a reset of it stops nothing, the retain finds no
        # handle, the fallback has nothing to signal, and the release leaves
        # the conversation's lease held -- all audited ``reaped``.
        session_key = info.conversation_key or f"subagent:{agent_id}"

        # Reap-in-flight marker + recovery cancel BEFORE ANY await in this
        # method. The session teardown below yields (bounded by _RESET_TIMEOUT,
        # longer still on the SIGKILL path). If they sat after it, a
        # cancel-recovery task whose bounded handshake expired inside that window
        # would respawn the very run being killed — tools executing after a user
        # Stop, strictly worse than a duplicate report. Note this sets
        # `_reap_started`, NOT `reaped`: setting `reaped` this early makes a run
        # woken by our own session reset skip its error synthesis and report a
        # false SUCCESS before we own the record. See `_reap_started`.
        # Read before ``_reap_started`` takes the run out of ``_in_startup``: a
        # startup reap of a run already out of startup had its runtime up.
        runtime_up = reason == "startup_timeout" and not self._manager._in_startup(info)
        info._reap_started = True
        # Snapshot what the reap is interrupting BEFORE the first await below.
        # Both flags are cleared by their owners' ``finally`` -- the approval
        # prompt's, and the admission wait's once the pump resolves its future --
        # and the session teardown below yields long enough for either to run
        # (``sessions.reset`` waits on the registry lock under fan-out). Both
        # only ever go True -> False from here, so an early read is the reading
        # of what was interrupted; a late one would drop the "never started"
        # record for the deadline text. Both conjuncts are load-bearing: run.py
        # also sets ``_awaiting_approval`` for mid-run TOOL prompts, where
        # ``_exec_started`` is already set, so ``_exec_started is None`` is what
        # distinguishes "never started" from "was running".
        approval_parked = _parked_at_spawn_approval(info)
        # Same capture for the state right after: approved, and waiting for the
        # pump to meter the start into startup (``_admit_released_start``).
        release_parked = info._start_release is not None and info._exec_started is None
        # Written next to the marker, for the run loop: the session teardown
        # below poisons the run's stream, which raises ``AcpProcessDied`` inside
        # ``_run`` before this method's own record is written. ``_run`` reads
        # these to record the reap that caused the death rather than the death
        # itself. ``_stop_origin`` is left alone when a cancel already named
        # one ("stopped by user", a parent-end verb).
        if not info._reap_reason:
            info._reap_reason = reason or "reaped"
        if not info._stop_origin:
            info._stop_origin = f"reaped after {int(elapsed)}s ({reason or 'deadline'})"
        # A pending cancel-recovery respawn is moot — this agent is being killed.
        # Cancel it rather than letting it sit in its bounded handshake wait
        # (_RESET_TIMEOUT + 60s) only to discover `reaped` and bare-return.
        # The reap owns the terminal report from here (see the claim below).
        recovery_task = self._manager._tasks.pop(f"{agent_id}:recovery", None)
        if recovery_task and not recovery_task.done():
            recovery_task.cancel()

        # Guard 3 of 3 -- the terminal REPORT (subagent_done + _on_done) -- is
        # LAUNCHED HERE, before any await this method can be cancelled at, and
        # PUBLISHED at the end, once the record is final. The two halves are
        # what make the outcome safe on both sides of a cancellation:
        #
        # * A gateway shutdown runs ``cancel_all()``, which cancels the reaper
        #   task while this method awaits the reset or the fallback kill after
        #   it (a user Stop's own task can be cancelled the same way). By then
        #   the reset has usually already killed the run's runtime, so the run's
        #   reap-echo arm has written the record and the tombstone and LEFT THE
        #   REPORT TO THIS REAP (see ``_run``). A report launched only after the
        #   window was a report no cancellation point inside the window could
        #   reach: nobody reported, the parent never received the completion,
        #   and the tombstone already on disk excluded the folder from the next
        #   start's orphan recovery, so the outcome was lost for good. Launched
        #   here, the task exists -- strongly held, in ``_report_tasks``, drained
        #   by ``cancel_all()`` and re-admitted to orphan recovery if that drain
        #   has to abandon it -- before the first point the reap can be cut at.
        # * It waits on ``report_gate`` and builds its payload only when the
        #   gate is released, so it cannot tell the parent the run was reaped
        #   before the kill has decided; the tail below releases it after the
        #   record (kill failure appended, tombstone written) and the claim.
        #   ``False`` dismisses it: another path reported (the run finished on
        #   its own inside the window), exactly as the late claim decided before.
        report_gate: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        report_task = self._manager._spawn_terminal_report(
            info,
            source="Reaper",
            injection_timeout_reason=(
                f"delivery timed out after {int(_ON_DONE_TIMEOUT)}s (reaper)"
            ),
            mark_delivered_on_success=False,
            # This member's own result is NOT marked delivered (it was
            # reaped, not completed) — but if it was the wave member whose
            # `_on_done` flushed the batch digest, its SIBLINGS' successful
            # results HAVE now reached the parent. Settling is about their
            # holds, not this member's outcome, so it must happen on this
            # path too or held siblings stay visible to orphan
            # reconciliation and get spuriously "recovered" after a restart.
            settle_digest=True,
            gate=report_gate,
        )

        # What the fallback could not do, named for the record and the audit.
        # ``_sigkill_session`` raises nothing -- the reap must still finish
        # the teardown it owns -- but it REPORTS a refused or failed signal as
        # its result, so a process it left alive is never audited ``reaped``.
        kill_failed: str | None = None
        # The cancellation that cut the teardown short, if one did. The reap
        # still owes the record, the audit and the release of the report above
        # (a cancellation let straight out would leave the launched report
        # waiting on a gate nobody releases, until the shutdown drain abandons
        # it); the cancellation is re-raised once those are done. The kill it
        # did not finish is undecided, and undecided is recorded as a failure
        # the record names (``…; kill failed: CancelledError: …``), never as
        # ``reaped``: the process may well be alive.
        interrupted: asyncio.CancelledError | None = None
        # The key's ENDING FENCE (``SessionManager.ending_key``, the cron
        # reaper's shape), raised HERE -- synchronously, before the first await
        # of the teardown -- and held through the passes, the terminal record,
        # the audit and the release below; it lifts when the block ends, however
        # it ends. While it is up, a claim or a new allocation under the key --
        # a queued ``spawn_continue`` cold-starting the conversation key, a
        # parent's turn re-claiming it -- is HELD at the door of
        # ``get_or_create`` and lands only once the run is recorded, and an
        # allocation already in flight when it went up -- a cold start caught
        # inside ``provider.start()``, which has published nothing any snapshot
        # below could see -- is invalidated: refused at registration when its
        # start returns, its provider hard-killed by the allocation path, its
        # call allocating again after the lift. Without the fence that start
        # registered after the passes and ran on, holding its turn permit,
        # behind a record that said ``reaped`` -- and nothing reclaimed it:
        # the run's own teardown is skipped once ``reaped`` is set, and the
        # idle sweep skips a session whose semaphore is held. The startup-stall
        # reap fires exactly while such a start is in flight. A session manager
        # without the fence (a test double) is not fenced: the passes and their
        # post-pass read are the whole answer.
        with ending_fence(self._manager._sessions, session_key):
            try:
                if info._session_sharing:
                    # Session-sharing subagent: NEVER SIGKILL the shared runtime —
                    # the parent session owns it and other co-tenants may be active.
                    # Conservative approach: shut down only this subagent's provider
                    # handle, leaving the shared runtime intact.
                    runtime_pid = info._pid
                    logger.info(
                        "Reaper: conservative shutdown for session-sharing %s — "
                        "runtime pid=%s kept alive (shared runtime, never SIGKILL)",
                        agent_id,
                        runtime_pid,
                    )
                    try:
                        sel().log_tool_invocation(
                            session_key=session_key,
                            source="subagent",
                            tool_name="smart_hard_kill",
                            outcome="conservative-shutdown",
                            resources=f"runtime_pid={runtime_pid}",
                            metadata={
                                "subagent_id": agent_id,
                                "runtime_pid": runtime_pid,
                                "decision": "session-sharing-never-kill",
                            },
                        )
                    except Exception:
                        logger.debug("SEL audit for conservative shutdown failed", exc_info=True)
                    # Shutdown the shared provider handle only
                    try:
                        if info._shared_provider:
                            try:
                                info._shared_provider.set_keep_transcript(True)
                            except Exception:
                                logger.debug("set_keep_transcript failed", exc_info=True)
                            # Bounded, because the run task is cancelled and its
                            # slot freed only after this returns. ``asyncio.wait``
                            # rather than ``wait_for``: on its timeout ``wait_for``
                            # cancels the shutdown and then waits for it to end, and
                            # the shutdown's own cleanup can be the await that hangs.
                            # Past the bound, or on a cancellation, the shutdown is
                            # cancelled where it waits and runs on, held by
                            # ``_report_tasks``, which ``cancel_all`` drains.
                            reap_shutdown = asyncio.ensure_future(info._shared_provider.shutdown())
                            self._manager._report_tasks.add(reap_shutdown)
                            reap_shutdown.add_done_callback(self._manager._report_tasks.discard)
                            try:
                                finished, _ = await asyncio.wait(
                                    {reap_shutdown}, timeout=_RESET_TIMEOUT
                                )
                            except asyncio.CancelledError:
                                reap_shutdown.cancel()
                                raise
                            if finished:
                                reap_shutdown.result()
                            else:
                                # Not a kill failure: no process of this run's is
                                # left, and the shared runtime is the parent's. A
                                # close the cancel cuts short inside the session's
                                # terminate stays in the runtime's unconfirmed
                                # teardowns, which a continuation of a shared
                                # session reads.
                                # shortcut: a cancel landing before the terminate is
                                # sent (in the elicitation cancel) leaves no record
                                # and nothing retries the close; record it there if
                                # that step is ever seen to hang.
                                reap_shutdown.cancel()
                                logger.warning(
                                    "Reaper: the shared session's shutdown had not finished "
                                    "%.0fs into the reap of %s; cancelled, not confirmed",
                                    _RESET_TIMEOUT,
                                    agent_id,
                                )
                    except Exception:
                        logger.debug(
                            "Reaper: shared session shutdown failed for %s",
                            agent_id,
                            exc_info=True,
                        )
                else:
                    # Kill the process FIRST so the pipe unblocks, then cancel the task.
                    # This order is load-bearing for ``_run``'s reap-echo arm: the run's
                    # stream observes this teardown as ``AcpProcessDied`` before the
                    # cancel lands, and the arm reads ``_reap_started`` to record the
                    # stop instead of that death. Reordering these would not make the
                    # arm wrong, only unreachable -- the cancel's own path already
                    # records a stop -- so the arm and this order stand or fall together.
                    #
                    # Taken BEFORE the reset: the reset pops the session from the map
                    # before it can hang, so a kill that looks the key up afterwards
                    # finds nothing and leaves the process it names running. Every
                    # process the key names now is a candidate: the handle the run's
                    # own ``finally`` retained before ITS reset (the common shape: the
                    # run's teardown is the reset that hangs, and this reap is what has
                    # to act on it), a session another path is tearing down, and a
                    # session still live under the key -- the run's own, or a successor
                    # this reset pops too. Each is verified and killed on its own handle.
                    # The live tree is re-walked first so the run's late children are
                    # recorded and can vouch for the group once the leader exits.
                    await refresh_live_process_tree(self._manager._sessions, session_key)
                    pairs = self._manager._sessions_under(session_key)
                    handles = self._manager._retain_process_handles(agent_id, session_key, pairs)
                    seen = [session for session, _handle in pairs]
                    # The reset runs under a scope whose hook takes the handle of the
                    # exact session it pops: a cold start can register a successor
                    # under the key between the snapshot above and the pop, and it is
                    # that session the reset then pops and hangs on. Its handle joins
                    # the kill set; a popped session with no pid that the snapshot
                    # never saw is a kill failure (one it saw names no process).
                    reset_kwargs, popped = teardown_capture(self._manager._sessions, session_key)
                    try:
                        await asyncio.wait_for(
                            self._manager._sessions.reset(session_key, **reset_kwargs),
                            timeout=_RESET_TIMEOUT,
                        )
                    except asyncio.TimeoutError:
                        logger.warning("Reaper: reset hung for %s, attempting SIGKILL", agent_id)
                        targets, missing = kill_set(handles, popped, seen=seen)
                        kill_failed = join_failures(
                            await self._manager._sigkill_sessions(
                                session_key, targets, popped=popped
                            ),
                            missing,
                        )
                    except Exception:
                        logger.exception(
                            "Reaper: reset failed for %s, attempting SIGKILL", agent_id
                        )
                        targets, missing = kill_set(handles, popped, seen=seen)
                        kill_failed = join_failures(
                            await self._manager._sigkill_sessions(
                                session_key, targets, popped=popped
                            ),
                            missing,
                        )
                    else:
                        # A completed reset -- True, or False for a key the run's own
                        # teardown had already popped -- is not proof the process is
                        # gone: the reset's own shutdown can fail without raising out
                        # of it, and a False one stopped nothing at all. Each handle is
                        # asked instead (pid + recorded start id, and the tree the
                        # leader led); a process still standing gets the fallback, and
                        # what the fallback reports is what the record says. Nothing to
                        # verify without a handle: no session was live under the key
                        # before either reset.
                        targets, missing = kill_set(handles, popped, seen=seen)
                        survivors = [
                            handle for handle in targets if await process_survived_async(handle)
                        ]
                        if survivors:
                            logger.warning(
                                "Reaper: process survived the reset for %s, attempting SIGKILL",
                                agent_id,
                            )
                            kill_failed = await self._manager._sigkill_sessions(
                                session_key, survivors, popped=popped
                            )
                        kill_failed = join_failures(kill_failed, missing)
                    # Read after the passes, fence still up: a cold start under the
                    # key that was past its spawn door -- inside ``provider.start()``
                    # with nothing published for the snapshot to see, or already
                    # refused at registration during the passes and hard-killed there
                    # by the allocation path -- is a process the passes did not
                    # answer. Named, not waited for: the fence has settled what
                    # happens to it, and the record must not say ``reaped`` over it.
                    kill_failed = join_failures(
                        kill_failed, spawn_in_flight(self._manager._sessions, session_key)
                    )
                    # Decided: the handles were consumed by the kill, or the survivor
                    # check found the processes gone. Whatever the run's own teardown
                    # does after the cancel below re-reads nothing here.
                    self._manager._process_handles.pop(agent_id, None)
            except asyncio.CancelledError as exc:
                interrupted = exc
                kill_failed = f"{failure_name(exc)}: the stop was cancelled before its kill decided"
                # Cut short, and nothing re-reads the entry either way: a run whose
                # own teardown still runs after this skips it (``reaped`` is set
                # below), and the run's own ``finally`` pops what it retained itself.
                self._manager._process_handles.pop(agent_id, None)
                logger.warning(
                    "Reaper: the stop of %s was cancelled before its kill decided; "
                    "recording and reporting it before the cancellation goes through",
                    agent_id,
                )
            # The record leaves out a start the fence itself refused: that is not a
            # kill that failed. The conversation stays held until its process is
            # seen to exit (below), and the audit still names it.
            from kiro_crew.subagent_manager.fenced_start import (
                hold_until_exited,
                split_fenced_start,
            )

            unended, refused = split_fenced_start(self._manager._sessions, session_key, kill_failed)
            if unended is not None:
                # Marked whichever record branch below runs, the delivered one
                # included: a continuation reads it (``process_stop_unconfirmed``)
                # and must not start the conversation beside a process this kill
                # may have left running.
                info._kill_unconfirmed = True

            task = self._manager._tasks.pop(agent_id, None)
            if task and not task.done():
                # `reaped` is set HERE — late, immediately before the intentional
                # cancel — not at the top of the method. Late enough that a run woken
                # by the session reset above still synthesizes its own error (a run
                # that sees `reaped` skips error synthesis, and reporting with no
                # error set delivers a false success). Early enough to satisfy the
                # intentional-cancel contract: visible when the task's
                # CancelledError arm runs. The recovery scheduler reads the earlier
                # `_reap_started` instead, so it is not affected by this placement.
                info.reaped = True
                self._manager._cancel_task_intentionally(task, info, reason=reason or "reaped")

            if refused is not None and unended is None:
                hold_until_exited(info, refused, self._manager._report_tasks)

            # No live task to cancel above (already exited) — the reap still owns
            # teardown bookkeeping from here, so mark it now.
            info.reaped = True
            # Cancellation can be draining a state writer rather than unwinding the
            # consumer. Settle synchronously before either tombstone or WS snapshot;
            # the consumer's eventual finally shares this once-only accounting.
            if info._credit_accounting is not None:
                info._credit_accounting.settle()
            # Finalize the reap's authoritative elapsed sample BEFORE the
            # tombstone write below, so the persisted record and the terminal
            # ``subagent_done`` event carry the same value. ``_write_tombstone``
            # reads ``info.elapsed`` once it is set; leaving it 0.0 here made the
            # tombstone self-sample a fresh (and different) wall-clock value than
            # the ``info.elapsed = elapsed`` assignment at the tail of this
            # method. The tail assignment remains for the branches that write no
            # tombstone but still report.
            info.elapsed = elapsed
            # Guard 1 of 3 — the terminal RECORD (done/error/stat/tombstone/cost) is
            # first-arrival-wins on `info.done`, so it is never written twice. The
            # report task already exists (launched above, before the teardown), so a
            # tombstone written here is never a tombstone with no report to deliver
            # the outcome it excludes from orphan recovery.
            if not info.done:
                info.done = True
                # Terminal done transition: arm with the flip. The reap's own
                # report is launched for this record, but the finalize-claim
                # award and the SEL/teardown bookkeeping sit between the flip
                # and that report reaching the consumer -- keep the hold and
                # the flip observable only together.
                self._manager.arm_report_in_flight(info)
                # Neutrality follows the FIRST stopper (``stop_is_neutral`` reads
                # ``_reap_reason``): a Stop that arrived while this deadline reap was
                # already tearing the run down does not turn its failure neutral.
                if not info.stop_is_neutral:
                    info.user_stopped = False
                if not info.error and not info.user_stopped:
                    # A user stop is neutral — never synthesize a reap error for it.
                    if approval_parked:
                        # Approval-parked reap: the run never began execution — it sat
                        # registered behind an unanswered spawn approval and the
                        # reaper's wall clock fired before the (longer) approval window
                        # closed. It reached no execution deadline, so DO NOT frame it
                        # as one. Predicate captured above the cancel; see there.
                        info.error = f"Reaped after {int(elapsed)}s while still awaiting an unanswered spawn approval (never started) [{_timeout_context(info, include_elapsed=False, turn_limit=self._manager._effective_turn_limit(info))}]"
                    elif release_parked:
                        info.error = f"Reaped after {int(elapsed)}s while still waiting to be admitted into startup after spawn approval (never started) [{_timeout_context(info, include_elapsed=False, turn_limit=self._manager._effective_turn_limit(info))}]"
                    elif reason == "start_queue_saturated":
                        # Imported here: this ``_impl`` resolves globals in ``subagent``.
                        from kiro_crew.subagent_manager.monitoring import _START_QUEUE_MAX_SECS

                        info.error = f"Never started: start queues saturated (over {int(_START_QUEUE_MAX_SECS)}s queued for start permits in total, behind other starts) [{_timeout_context(info, include_elapsed=False, turn_limit=self._manager._effective_turn_limit(info))}]"
                    elif runtime_up:
                        from kiro_crew.subagent_manager.monitoring import _FIRST_PROMPT_SILENT_SECS

                        info.error = f"Runtime launched but its first prompt got no answer within {int(_FIRST_PROMPT_SILENT_SECS)}s (no turn produced) [{_timeout_context(info, include_elapsed=False, turn_limit=self._manager._effective_turn_limit(info))}]"
                    elif reason == "startup_timeout":
                        info.error = f"Failed to start within {self._manager._startup_deadline}s (no runtime launched, no turn produced; {info._startup_cotenant_frames} co-tenant frame(s) received, none addressed to this session) [{_timeout_context(info, include_elapsed=False, turn_limit=self._manager._effective_turn_limit(info))}]"
                    else:
                        # The deadline the reaper enforced (monitoring.py): the
                        # run's own captured timeout, or the manager default for a
                        # run that never read one. A config reload moves the
                        # default without moving this run's deadline.
                        info.error = f"Reaped after {int(elapsed)}s (exceeded {info.timeout_secs or self._manager._default_timeout}s deadline) [{_timeout_context(info, include_elapsed=False, turn_limit=self._manager._effective_turn_limit(info))}]"
                    info._deadline_ending = True
                from kiro_crew.subagent_manager.limit_bail import keep_streamed_partial

                keep_streamed_partial(info, self._manager)
                if unended is not None:
                    # The caller's error text names what the fallback could not
                    # do, next to the reap that asked for it; ``outcome`` still
                    # follows the stop (a user stop stays ``stopped``), so this
                    # adds the failure to the record rather than substituting it.
                    info.error = with_kill_failure(info.error, unended)
                if not info.user_stopped:
                    # A user-initiated stop is a neutral outcome, not a failure.
                    Stats().inc_subagent_failed()
                if unended is not None:
                    # The process may still run: flagged for the next start's
                    # reconciliation, which ends it without a second notice.
                    self._manager._write_tombstone(info, reason or "reaped", leaked_process=True)
                else:
                    self._manager._write_tombstone(info, reason or "reaped")
                self._manager._record_cost(info)
            elif unended is not None and not info._finalized:
                # The run's own arm wrote the record first (its stream died under
                # this teardown), ahead of the kill's decision, and LEFT THE
                # REPORT TO THIS REAP (see ``_run``), so the tombstone it wrote
                # does not know the failure. Append it and re-write the
                # tombstone under the same cause. The write is queued behind the
                # run's own, and the report released below waits for it
                # (``_await_record_writer``), so the record on disk carries the
                # failure BEFORE delivery is tried.
                info.error = with_kill_failure(info.error, unended)
                self._manager._write_tombstone(
                    info, info._reap_reason or "reaped", leaked_process=True
                )
            elif unended is not None:
                # ``done`` AND the finalize token are both taken: the run finished
                # on its own inside the reap window -- a result, or an exception
                # that was not this teardown's -- and ``_run`` claimed and
                # published ITS OWN report, so the parent already holds that
                # outcome. Re-writing the record here left the tombstone on disk
                # contradicting the completion the parent received, with nothing
                # that ever re-reconciled the two. The delivered record stands;
                # the failure is kept where it is still true -- on the audit row
                # below (``outcome="failed"``, the reason named) and in the log.
                # A delivery rule for a run that completes under its own reap
                # (the report carrying both) is tracked follow-up work, not
                # this branch.
                logger.warning(
                    "Reaper: %s completed and reported before its kill decided; "
                    "the kill failure is kept on the audit, not on the delivered record: %s",
                    agent_id,
                    unended,
                )
                if info.user_stopped:
                    # A stop's record says the same as its report; the flag alone is new,
                    # and the next start ends the process by it.
                    self._manager._write_tombstone(
                        info, info._reap_reason or "user_stop", leaked_process=True
                    )
            # Guard 2 of 3 — SLOT accounting, on its own one-shot token and therefore
            # independent of both `done` (above) and `reaped`. A reap/cancel frees a
            # slot but — unlike normal completion — does NOT otherwise pump the queue,
            # so queued spawns would sit stranded until an unrelated agent finished.
            # Drain here so the freed slot is used immediately.
            if self._manager._release_slot(info):
                self._manager._running_count = max(0, self._manager._running_count - 1)
                self._manager._drain_queue()
            # The reap ended its process: a start waiting for memory is
            # re-checked now (a no-op when none waits).
            self._manager._admission.wake_memory_waits("child_terminal")

            try:
                sel().log_tool_invocation(
                    session_key=session_key,
                    source="subagent",
                    tool_name="reaper_force_kill",
                    # Never ``reaped`` for a process the kill left alive -- or one
                    # the kill never got to decide on: the reap ended the run's
                    # record, not its process.
                    outcome="reaped" if kill_failed is None else "failed",
                    metadata={
                        "subagent_id": agent_id,
                        "session_key": session_key,
                        "elapsed": int(elapsed),
                        # What the kill could not do, named on the row that says
                        # ``failed`` -- the audit keeps it even when the record
                        # above could not (a report already delivered). Held to
                        # the record's own bound: a failed Windows tree drain
                        # carries one line per process the run spawned.
                        **(
                            {"kill_failed": kill_failed[:MAX_ERROR_DETAIL_LEN]}
                            if kill_failed is not None
                            else {}
                        ),
                    },
                )
            except Exception:
                logger.exception("Reaper: SEL audit failed for %s", agent_id)

            try:
                # Retain-by-default: the reaped run's session files stay on disk
                # (spawn_continue resume material); the tombstone pruner owns
                # their deletion. A force-reaped long run is exactly the case
                # retention exists for.
                self._manager._sessions.release(session_key, cleanup=False)
            except Exception:
                logger.warning("Reaper: release failed for %s", agent_id, exc_info=True)
        # The fence is down: the run is recorded and audited, so a caller held
        # at the door lands under a key whose record it follows.

        # Guard 3 of 3 — the terminal REPORT (subagent_done + _on_done), owned by
        # the finalize claim. The claim deliberately does NOT consult `info.done`:
        # `_run_inner` may set `done` while the teardown above is suspended, and
        # gating on it made the reaper decline while `_run`'s finally also declined
        # (it sees `reaped`) — so nobody reported. The report runs SHIELDED, so a
        # cancellation landing mid-report (cancel_all during shutdown) still
        # delivers rather than stranding the outcome with the claim consumed.
        # The task was launched ahead of the teardown (see there); the record is
        # final now, so this is where it is RELEASED to publish -- or dismissed,
        # when the claim went to another path that reports instead. A dismissed
        # task is disowned first, so its silent exit latches no delivery failure.
        info.elapsed = elapsed
        if report_gate.done():
            # The report was abandoned before the record was final: the shutdown
            # drain cancelled it (and re-admitted the run to orphan recovery),
            # which cancels the gate it waited on. Nothing is left to release,
            # and a ``set_result`` here would raise out of a tail that still owes
            # its caller the cancellation below.
            self._manager._report_owners.pop(report_task, None)
        elif self._manager._claim_finalize(info, supersede_recovery=True):
            report_gate.set_result(True)
        else:
            self._manager._report_owners.pop(report_task, None)
            report_gate.set_result(False)
        # The record is final and the report is released (or dismissed): this
        # is what a caller that JOINED this reap (``_force_reap``) is waiting
        # for, so it is settled here, not when the delivery below returns.
        # ``_await_report`` is an unbounded shield over a parent injection
        # capped at ``_ON_DONE_TIMEOUT``, and the joiner may be the reaper's own
        # sweep or a Stop request: neither should stand behind one run's
        # delivery once the kill is decided and written. The entry itself is
        # popped by ``_force_reap`` when this reap is gone.
        joined = self._manager._reaps_in_flight.get(agent_id)
        if joined is not None and not joined.done():
            joined.set_result(None)
        if interrupted is not None:
            # The record is written, the audit says what the kill did not get
            # to decide, and the report is released on its own strongly-held
            # task (``_report_tasks``): ``cancel_all()``'s bounded drain owns it
            # from here, as it owns the run path's report. Not awaited: the
            # caller is being cancelled -- at shutdown, inside ``cancel_all()``'s
            # own gather -- and a shielded await here would hold that gather
            # for the injection cap, the very wait the drain bounds.
            raise interrupted
        await self._manager._await_report(report_task)

        # Truncate retained text AFTER _on_done to preserve full output for result injection
        if len(info.streaming_text) > 10_000:
            info.streaming_text = info.streaming_text[:10_000] + "\n…(truncated)"

    def _sessions_under_impl(self, session_key: str) -> list[tuple[Any, ProcessHandle]]:
        """Every session the key names right now, each with its kill handle: torn-down first, then live.

        The cron reaper's ``_sessions_under``. Two sources, read once, here, and
        never after a reset:

        * every session the session manager is tearing down under the key
          (``SessionManager.tearing_down``, the list in pop order), for a reset
          started outside the two teardown paths -- a dashboard reset,
          ``cancel_all`` -- that retained nothing; two teardowns can hang under
          one key (a successor a cold start registered while the first hung,
          whose own reset popped it and hung too), and each is a process of its
          own. Each entry is a :class:`kiro_crew.session_lifecycle.TornDown`
          record, and the kill handle is the entry's ``handle`` -- the identity
          captured AT THE POP -- never a re-read of the popped session, whose pid
          the hung teardown may since have cleared with the process still
          standing (the ACP client's reset clears it after a kill it could not
          confirm, then hangs on the transport). Reading the record as a session
          found no provider on it, named no pid, dropped every torn-down process,
          and the reap recorded ``reaped`` over it. An entry of another shape (a
          double's default return) is not a teardown;
        * the session still live under the key -- the run's own when this path is
          first, else a successor a cold start registered under the key during
          the other path's awaits -- with its handle read now, before the reset
          pops it (:func:`kiro_crew.process_identity.process_handle_of`).

        The live table is the session map's own ``_sessions`` dict, read the way
        the kill always read it; a map that exposes no such mapping, or no
        ``tearing_down``, is a miss, not an error -- this runs ahead of EVERY
        reset, and a reap that raised here would stop nothing and record nothing.
        The session objects are what ``kill_set`` compares the reset's pop
        against: a popped session with no pid that this snapshot already named
        is nothing to kill, one it never saw is a cold start still spawning.
        """
        sessions = self._manager._sessions
        live = getattr(sessions, "_sessions", None)
        tearing_down = getattr(sessions, "tearing_down", None)
        torn = tearing_down(session_key) if callable(tearing_down) else None
        pairs: list[tuple[Any, ProcessHandle]] = []
        if isinstance(torn, list):
            for entry in torn:
                session = getattr(entry, "session", None)
                handle = getattr(entry, "handle", None)
                if session is not None and isinstance(handle, ProcessHandle):
                    pairs.append((session, handle))
        live_session = live.get(session_key) if isinstance(live, Mapping) else None
        if live_session is not None:
            pairs.append((live_session, process_handle_of(live_session)))
        return pairs

    def _retain_process_handles_impl(
        self,
        agent_id: str,
        session_key: str,
        pairs: "list[tuple[Any, ProcessHandle]] | None" = None,
    ) -> list[ProcessHandle]:
        """Every process the key names at this point, the run's own first, taken BEFORE a reset.

        Called by both teardown paths (``_teardown_run_session`` and
        ``_force_reap``) immediately ahead of their ``reset``, because the reset
        that follows pops the session from the map before the awaits that can
        hang. Two sources:

        * the entry RETAINED in ``_process_handles`` under ``agent_id`` by the
          other path before ITS reset -- the run's own process, when that reset
          is the one hanging (the common shape: the run's own ``finally`` popped
          the session, the reaper then arrives and has to act on the process the
          run could not stop);
        * ``pairs``, every session the key names now with its kill handle
          (:meth:`_sessions_under`: the torn-down ones on their captured handles,
          then the live one -- the run's own, or a successor the reap's reset pops
          too, a candidate in its own right); read here when the caller did not.
          Preferring either alone would leave the other's process unrecorded.

        Distinct processes only: the same pid AND start id under two sources is
        one handle carrying both sources' evidence
        (:func:`kiro_crew.process_identity.add_handle` -- the retained entry
        names the children the client had recorded then, the live reading names
        the ones recorded since, and keeping the first reading alone dropped the
        later children from the sweep while the record said ``reaped`` over
        them); the same pid under two start ids is two processes, and both are
        kept -- the later reading names the live successor the pid was handed
        to, the only identity the kill can verify and signal, the earlier an
        exited leader whose leftovers are reached only through what that handle
        retained (on Windows the exact-tree cleanup pin under (pid, old start id),
        on POSIX the group id it led), and each is killed on its own. A session
        with no recorded pid names no process. What this path holds is recorded
        back under ``agent_id`` so the other path finds it on its miss, and the
        caller clears the entry once it has decided. An empty list means no
        session was live, torn down or retained before either reset: nothing to
        stop.
        """
        if pairs is None:
            pairs = self._manager._sessions_under(session_key)
        handles: list[ProcessHandle] = []
        for candidate in (
            *self._manager._process_handles.get(agent_id, ()),
            *(handle for _session, handle in pairs),
        ):
            if candidate.pid is None:
                continue
            add_handle(handles, candidate)
        if handles:
            self._manager._process_handles[agent_id] = list(handles)
        return handles

    async def _sigkill_sessions_impl(
        self,
        session_key: str,
        handles: list[ProcessHandle],
        *,
        popped: "list[tuple[Any, ProcessHandle]] | None" = None,
    ) -> str | None:
        """Kill every handle's process (:func:`kiro_crew.process_identity.kill_each`); the failures joined, or None.

        ``popped`` is the caller's captured pop, forwarded so each kill can release
        the lease of the session its own reset destroyed even when that reset was
        cancelled before ``provider.shutdown()`` -- the case where the manager's
        torn-down table has already unwound and holds nothing.
        """
        return await kill_each(
            handles,
            lambda handle: self._manager._sigkill_session(session_key, handle, popped=popped),
        )

    async def _sigkill_session_impl(
        self,
        session_key: str,
        handle: ProcessHandle | None,
        *,
        popped: "list[tuple[Any, ProcessHandle]] | None" = None,
    ) -> str | None:
        """Best-effort SIGKILL when graceful reset hangs.

        ``handle`` is one of the process handles the caller retained before the
        reset (:meth:`_retain_process_handles`), and it is the ONLY thing that names
        the process. The reset pops the session from the map before it can
        hang, and a session found under the key afterwards is a successor a
        cold start registered during the reset's awaits (a queued turn, a
        continuation) -- a different process, whose kill would leave the run's
        own alive while its record said reaped. So the map is never consulted
        here; ``session_key`` names the run in the log only. ``None`` means no
        session was live before the reset: nothing to kill, not a failure.

        The kill itself -- the root verified by its recorded start id before
        anything reads through the pid and again immediately before the
        signal, the group signal with its pid-scoped fallback, the tree a gone
        leader left behind decided by the group id retained while it was
        alive, the escaped-children sweep, the failure naming -- is
        :func:`kiro_crew.process_identity.kill_verified_process`, the one home
        it shares with the cron reaper, so the two audit trails read alike and
        a rule change cannot regress one caller to a silent "reaped". It never
        raises (the caller owns a teardown it must still finish) and never
        swallows: it returns what stopped the kill, and the caller records it.
        Returns None once the run's process tree has been signalled or shown
        gone, otherwise the named failure for the caller's record.

        The client's child-tree probe, record capture and escaped-children
        sweep are resolved at call time INSIDE ``child_process_helpers`` (the
        session module looks the client functions up when called), so a test's
        patch of the client module is what the sweep runs; the helper itself is
        a plain top-level import (``subagent`` imports the session module, which
        imports nothing from the subagent modules -- there is no cycle).
        """
        if handle is None:
            logger.warning("Reaper: no session found for %s", session_key)
            return None
        # Imported HERE, not at the top of the module, and structurally required
        # rather than a style choice: ``bind_component_globals`` rebuilds every
        # ``*_impl`` with ``subagent``'s module dict as its ``__globals__``
        # (``subagent_manager/_component.py``), whose own docstring states the
        # consequence -- "an import at the top of its defining module is inert for
        # it. Every global it loads must resolve in ``namespace`` -- add the name
        # there, or import it inside the function." A top-level import here would
        # raise NameError at the first call, and the alternative is adding these two
        # names to another module's globals.
        from kiro_crew.process_identity import release_teardown_lease, teardown_barriers
        from kiro_crew.runtime_ownership import authorize_runtime_kill

        # Ownership, asked once before the verified kill. The recycle check
        # inside it answers a different question -- whether this pid is still
        # the process we recorded -- and a yes to that is not a yes to this:
        # with session sharing on, the process this sub-agent ran on also
        # carries its parent and its siblings, and the graceful reset this
        # ladder is the fallback for hung for ONE of them.
        #
        # The run's OWN lease goes first, through the helper the cron reaper
        # shares, so the two teardown paths cannot drift: a gate asked while the
        # subject still holds its lease lets the session being destroyed refuse
        # its own last-resort kill. What the release leaves is another owning
        # session's lease and every tenancy on the process -- and the tenancy is
        # how a session-sharing sub-agent is represented, since at cap=1 it holds
        # no lease. The gate reads both, so a co-tenant mid-turn still refuses.
        # The captured pop goes with it: a reset abandoned on its timeout has
        # already unwound the scope that made the subject readable through
        # ``tearing_down``, and the caller's pop is then the only thing that still
        # names the session whose lease must go before the gate is asked.
        await release_teardown_lease(
            self._manager._sessions, session_key, handle, who="Reaper", popped=popped
        )

        # A refusal withholds the tree signal AND the escaped-children sweep. The
        # recorded child set is the SHARED root's whole descendant tree, not this
        # run's alone -- with session sharing on it holds the co-tenant's MCP and
        # node children -- so sweeping it after sparing the root would spare the
        # process and kill the processes it depends on, which is worse than either
        # ending it or leaving it alone. The refusal is RETURNED so the caller's
        # record cannot say the run was reaped, and the surviving tree stays the
        # reconciler's to count.
        helpers = child_process_helpers()
        if handle.pid and not authorize_runtime_kill(
            handle.pid,
            reason=f"graceful reset hung for {session_key}",
            caller="subagent_manager.terminal._sigkill_session_impl",
        ):
            logger.warning(
                "Reaper: another session holds a lease on PID %d; leaving its tree to the "
                "reconciler for %s",
                handle.pid,
                session_key,
            )
            return "RuntimeOwnership: a session still holds a lease on the runtime"
        # Same window as the cron reaper's: the verified kill re-reads the start id,
        # resolves the group and walks the descendants before its first signal, and a
        # shared turn can claim a tenancy anywhere in there.
        with teardown_barriers([handle.pid], who="Reaper") as barriered:
            if handle.pid and not barriered:
                logger.warning(
                    "Reaper: PID %d gained a tenant after the gate allowed it; leaving its "
                    "tree to the reconciler for %s",
                    handle.pid,
                    session_key,
                )
                return "a tenant claimed the runtime after the gate allowed it"
            return await kill_verified_process(
                handle, who="Reaper", key=session_key, child_helpers=helpers
            )

    def notify_injection_failed_impl(
        self, info: SubagentInfo, reason: str = "delivery timed out"
    ) -> None:
        """Notify UI and queue failure for LLM when injection times out.

        Appends a synthetic error to the dashboard slot (UI) and queues a
        failure message into ``slot._pending_subagent_failures`` so the LLM
        learns about the failure on the next ``_run_chat`` turn and can read
        the result from disk if needed. The notice's outcome line is derived
        from the record (:func:`_injection_notice_outcome`) rather than
        asserting completion: this path fires for every terminal state whose
        report could not be injected, including runs cancelled or rejected
        before they ever executed.
        """
        if info.id in getattr(self._manager, "_teardown_cancelled_ids", ()):
            # Same statement as the terminal-report gate: this run's parent has
            # been retired, so there is no conversation for a failure notice to
            # belong to. The notice is queued into the parent's slot and drained
            # into the LLM's context on the parent key's next turn, so leaving it
            # queued would surface a retired run's completion text inside whatever
            # conversation that key serves next. This is the single choke point
            # for every failure-announce caller (the ``_on_done`` timeout here and
            # the gateway's injection paths), so gating it once covers them all.
            logger.info("Reaper: skipping failure announce for %s — its parent ended", info.id)
            return
        # Every route that gives up on an injection comes through here, and most
        # then return normally from ``_on_done``, so this is where the record
        # learns its report did not reach the parent. Set before the slot check:
        # a parent with no tab gets no notice at all.
        info._report_undelivered = True
        try:
            # Lazy: the dashboard layer must not be imported by a core module at
            # import time. ``clip_preview`` is imported here because an ``_impl``
            # runs on the subagent module's globals.
            from kiro_crew.dashboard.chat_utils import dashboard_slot_key
            from kiro_crew.preview_text import clip_preview
            from kiro_crew.session_surface import dashboard_tab_name

            # The failure is queued into a SLOT, so the gate is whether the
            # parent has a tab — true for a channel-born parent whose session
            # key is the channel's own. Without one there is nothing to append
            # to and nothing to drain on the next turn. The published tab name
            # finds a Task Runner result chat and a workflow result tab, which
            # the key's fold does not name.
            slot_name = dashboard_tab_name(info.parent_session_key) or dashboard_slot_key(
                info.parent_session_key
            )
            if not slot_name:
                return

            # Build failure message the LLM will see on next turn
            task_preview = clip_preview(_redact(info.task or ""), 100)
            result_hint = ""
            if info.memory_mode != "persistent":
                # An incognito or temporary run writes no result.txt, so a path
                # would lead nowhere: its answer travels in the notice, bounded by
                # the completion keep it was already cut to. Finished means what
                # ``_compose_subagent_completion`` reads as finished, including a
                # whole answer a stop got to first (``_answer_finished``). A
                # partial answer is the only copy of that output, so it travels
                # too, named incomplete.
                from kiro_crew.context_management import kept_answer

                if info.result and info.partial:
                    result_hint = (
                        "\nThis run keeps no result file; its partial answer, "
                        "which is incomplete:\n"
                        + kept_answer(_redact(info.result), truncated=info.result_truncated)
                    )
                elif info.result and (
                    info.outcome == "completed" or info._answer_finished or info._ending_claimed
                ):
                    result_hint = "\nThis run keeps no result file; its answer:\n" + kept_answer(
                        _redact(info.result), truncated=info.result_truncated
                    )
            elif info.result_path:
                try:
                    size = os.path.getsize(info.result_path)
                    size_str = f"{size:,} bytes"
                except OSError:
                    size_str = ""
                result_hint = (
                    f"\nResult saved at: {info.result_path}"
                    + (f" ({size_str})" if size_str else "")
                    + "\nUse the read tool to retrieve it if needed."
                )
            failure_msg = (
                f"{SUBAGENT_COMPLETION_PREFIX}\n"
                f"Agent `{info.id}` failed: {reason}\n"
                f"Task: {task_preview}\n"
                f"Usage: {format_subagent_usage(info.credits, info.elapsed)}\n"
                f"{_injection_notice_outcome(info)}{result_hint}"
            )
            # The lines the completion event would have ended with: ``result.txt``,
            # which the notice points at, holds none of them.
            notes = completion_notes(info, completed=info.outcome == "completed")
            if notes:
                failure_msg = f"{failure_msg}\n\n{notes}"
            # A wave digest that failed to deliver carried its held members'
            # results too, so each one is named here by the line the digest
            # held for it: its result path, or the kept answer of a run with no
            # result file. The line was captured with the hold, so a record that
            # left ``_agents`` since loses nothing. The drain of this notice is
            # their delivery.
            held = list(info._digest_settle_deliveries)
            for delivery in held:
                failure_msg += (
                    f"\n\nAgent `{delivery.agent_id}` was held in the same wave digest, "
                    "so its result was not delivered either."
                    + (f"\n{_redact(delivery.notice_line)}" if delivery.notice_line else "")
                )

            # Queue for LLM context drain on next _run_chat
            if self._manager._on_event:
                _task = asyncio.ensure_future(
                    self._manager._fire_event(
                        "subagent_injection_failed",
                        info,
                        {
                            "error": reason,
                            "slot": slot_name,
                            "failure_msg": failure_msg,
                            "held_deliveries": held,
                        },
                    )
                )
                _task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                self._manager._report_tasks.add(_task)
                _task.add_done_callback(self._manager._report_tasks.discard)
        except Exception:
            logger.debug("notify_injection_failed failed for %s", info.id, exc_info=True)
