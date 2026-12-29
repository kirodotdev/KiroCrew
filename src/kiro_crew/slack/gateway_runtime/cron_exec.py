"""Run a command or script cron job and deliver what it returns.

Both arms hold the overlap guard for their run and release it in one ``finally``,
after abandoning the claim hand-off; both pass the fire-time governance gate and the
claim-time re-vet, and record the run's verdict on the job. A script's
``notify()`` authenticates with the live dashboard's internal secret.

Orchestrator fields read: ``_dashboard_runner``, ``_running_script_ids``, ``cron_svc``,
``dashboard_state``, ``sessions``, ``slack``.
Orchestrator fields written: none.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.slack.gateway import (
        _CRON_FAILURE_DETAIL_CAP,
        _CRON_MSG_LIMIT,
        CronClaimTimeDenied,
        CronJob,
        CronQueueTimeout,
        CronStoreBusy,
        CronStoreMigrationError,
        CronStoreUnreadable,
        CronVetOverran,
        GatewayOrchestrator,
        _await_cron_fire_time_gate,
        _claim_backstop,
        _ClaimHandoff,
        _defer_cron_before_dispatch,
        _run_cancelled_reader,
        _vet_app_messaging,
        _vet_at_claim_then,
        delivery_fingerprint,
        derive_caller_app,
        display_safe,
        load_window_off_loop,
        logger,
        redact,
        rehydrate_slot_from_history_async,
        render_for_slack,
        resurface_stale_grant,
        run_command_sandboxed,
        run_in_cron_pool,
        run_script_sandboxed,
        runtime_death,
        sel,
        vet_and_audit,
        work_holders,
    )


def _cron_runs_in_flight(self: GatewayOrchestrator, job: CronJob) -> str:
    """The other command and script runs in flight, longest running first.

    Logged when *job* never got a cron worker: these jobs are the cron pool's only
    callers, so the runs that held its workers are the first ones listed.
    """
    holders = work_holders.summarize(
        work_holders.script_holder(self.cron_svc, run_id)
        for run_id in list(self._running_script_ids)
        if run_id != job.id
    )
    return work_holders.describe(*work_holders.payload(holders)) or "none"


async def _cron_run_command(self: GatewayOrchestrator, job: CronJob) -> str | None:
    """Run a command job: sandboxed shell execution, holding the overlap guard.

    The ``finally`` is the one place the guard is released, after the claim
    hand-off is abandoned. Every exit returns or raises.
    """
    if getattr(self.sessions, "admission_closed", False) is True:
        logger.info("Cron '%s': gateway admission is closed, deferring", job.name)
        _defer_cron_before_dispatch(job, "gateway admission is closed")
        return None
    self._running_script_ids.add(job.id)
    # Bound to the overlap guard's own lifetime, and created HERE rather
    # than at the submit below so the ``finally`` that releases the guard
    # can always reach it -- including on the fire-time deny paths that
    # return before anything is submitted.
    handoff = _ClaimHandoff()
    try:
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome="invoked",
            )
        except Exception:
            logger.debug("SEL logging failed in cron command invoked path", exc_info=True)
        # Re-run governance at fire time, not just at cron_add authoring
        # time. A job vetted when it was scheduled can outlive a later
        # policy tightening: the mcp_cron _vet_* gates only run once, at
        # authoring, so a ceiling change has no effect on an
        # already-scheduled job until someone notices and re-authors it.
        # Denial here does not delete the job, so a later policy
        # loosening lets it resume on its own. vet_job_at_fire_time is
        # the shared gate for all three job kinds (command/script/message).
        # Off-loop: the script variant of this gate reads the script
        # file from disk, and governance profile resolution can touch
        # the filesystem too — neither may block the event loop.
        #
        # On the GOVERNANCE pool, deliberately NOT the cron pool. This
        # await sits inside the deadline _execute_with_timeout arms
        # BEFORE the callback runs, so whatever this gate waits for is
        # charged to the job's own execution budget. The cron pool is
        # bounded at _MAX_CRON_WORKERS and its workers are held for a
        # whole job's DURATION, so gating there puts a short policy
        # check behind however many long-running command/script jobs
        # currently occupy it -- and a job whose budget is spent that
        # way is killed having run no code, reported as an overrun,
        # and (if delete_after_run) deleted without ever dispatching.
        # The governance pool holds only short, bounded policy work,
        # which is what makes the residual wait here proportionate.
        #
        # The alternative -- widening every job's deadline by the pool
        # allowance instead -- is the wrong lever twice over: it would
        # delay the wedged-delivery backstop by that allowance for
        # runs that never queue, and it would leave THIS wait
        # unbounded and still misreported, merely later.
        gate_reason, gate_starved = await _await_cron_fire_time_gate(
            job, tool_name="cron_command_exec", tool_kind="cron_command"
        )
        if gate_starved:
            return None
        if gate_reason:
            # Deliberately NOT record_failure(): a governance denial
            # is a policy state, not a job defect. Counting it would
            # auto-pause the job after _AUTO_PAUSE_THRESHOLD fires,
            # and a paused job never fires again — breaking the
            # documented resume-on-policy-loosening semantic.
            # A denial is result-less: without this the run shows a
            # PREVIOUS run's output beside this run's error status.
            job.clear_carried_result()
            job.last_status = "error"
            job.last_error = redact(gate_reason)
            job.fire_time_denied = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name="cron_command_exec",
                    tool_kind="cron_command",
                    outcome="denied",
                )
            except Exception:
                logger.debug(
                    "SEL logging failed in cron command fire-time deny path",
                    exc_info=True,
                )
            await self._alert_cron_failure(job, gate_reason, denied=True)
            return None
        cmd_timeout = job.timeout or 300
        # Read once, as the script arm does: the output goes to the channel the
        # run launched with, not to a pin or a --channel edited while it ran.
        run_dest = (job.channel_type, job.target_id)
        run_channel = (job.channel or "", job.thread_ts or "")
        # Queue wait is NOT charged to cmd_timeout: see
        # run_in_cron_pool.  The timeout here is a backstop only --
        # run_command_sandboxed already enforces cmd_timeout on the
        # subprocess itself -- but it must stay, or a wedged worker
        # leaves this entry un-failed forever.
        #
        # Submitted through _vet_at_claim_then for the same reason as
        # the script site: the command TEXT cannot be substituted
        # (it is already captured in job.command), but the governance
        # POLICY it was vetted against can tighten during the queue
        # wait, and the gate above ran before that wait.
        import functools

        result = await run_in_cron_pool(
            _vet_at_claim_then,
            handoff,
            job,
            functools.partial(run_command_sandboxed, run_cancelled=_run_cancelled_reader()),
            job.command,
            cmd_timeout,
            job.id,
            job.secret_env,
            job.secret_env_pin,
            job.env,
            timeout=_claim_backstop(job, cmd_timeout),
        )
        if result.get("status") == "cancelled":
            # User-initiated cancel: CronService.cancel() owns the
            # bookkeeping/history — no failure counting, no delivery.
            return None
        if result.get("status") == "skipped":
            # Overlapping wake refused because this job is already
            # spawning or running. Not a job defect, so no failure
            # counting and no delivery -- counting it would strike a
            # job for a transient scheduling overlap.
            #
            # But returning None alone is NOT neutral: _execute treats
            # any non-"error" last_status as success, so it would set
            # last_status="ok" AND call record_success(), fabricating a
            # run that never happened and refilling the auto-pause
            # budget. The cancelled branch above escapes that only
            # because _execute additionally checks the run claim's
            # cancel flag, and a refused overlap never sets it.
            #
            # So use the established deliberately-neutral shape of the
            # starvation and fire-time-denial paths: last_status="error"
            # to skip the success branch, run_never_started=True as the
            # retention marker, and DELIBERATELY NOT record_failure() --
            # a strike is only ever counted by that explicit call, never
            # by last_status, so this spends no budget and refills none.
            logger.info("Cron '%s': overlapping run refused, skipping", job.name)
            job.clear_carried_result()
            job.last_status = "error"
            job.last_error = "Another run of this job was already starting or running"
            job.run_never_started = True
            return None
        output = result.get("output", "")
        if not output.strip():
            if result.get("status") == "ok":
                # Cleared, not marked: last_status already says the run
                # succeeded, so last_result carries produced text only.
                job.clear_carried_result()
                job.last_status = "ok"
                job.last_error = ""
                job.record_success()
                # Same reason record_success resets consecutive_failures: a run that
                # worked proves the job can work, so the shared-death streak that
                # substitutes for that counter is reset with it. Without this the
                # streak is a LIFETIME total, so after enough deaths the bound is
                # permanently tripped and the exemption silently stops applying.
                runtime_death.clear_shared_deaths(f"cron:{job.id}")
            else:
                # Cleared so displays fall back to last_error below.
                job.clear_carried_result()
                job.last_status = "error"
                job.last_error = f"non-ok status with no output (status={result.get('status')})"
                job.record_failure()
                await self._alert_cron_failure(job, job.last_error)
            return None  # no output = no delivery
        job.set_run_result(redact(output, escaped_quotes=True))
        job.last_error = ""
        if result.get("status") == "ok":
            job.last_status = "ok"
            job.record_success()
            # Same reason record_success resets consecutive_failures: a run that
            # worked proves the job can work, so the shared-death streak that
            # substitutes for that counter is reset with it. Without this the
            # streak is a LIFETIME total, so after enough deaths the bound is
            # permanently tripped and the exemption silently stops applying.
            runtime_death.clear_shared_deaths(f"cron:{job.id}")
        else:
            job.last_status = "error"
            job.last_error = f"command failed (exit_code={result.get('exit_code')})"
            if result.get("timed_out"):
                # The words of a run past its own deadline, which the page shows as Timeout
                # (cronTimedOutPattern). No command ended with a code here.
                job.last_error = f"Timed out after {cmd_timeout}s"
            if not result.get("shell_refusal_cached"):
                # A shell refusal from a probe failure this job already counted
                # is not counted again: each job counts each failure once, so a
                # job firing faster than the retry interval reaches the
                # re-probe unpaused. A launch, or a shell probe, that failed on
                # this gateway's own removed interpreter counts but never
                # auto-pauses, as on the script path.
                job.record_failure(auth_expiry=result.get("install_removed") is True)
            if result.get("install_removed") is True and job.schedule.kind == "at":
                # The command never started, counted or not: a one-shot is kept for
                # the restart, not paused or parked. A recurring job is not marked:
                # its run is still a failure of the job (trace, bound record).
                job.run_never_started = True
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome=job.last_status,
            )
        except Exception:
            logger.debug("SEL logging failed in cron command result path", exc_info=True)
        if job.last_status == "error":
            # A non-zero exit DOES produce output, and that output is
            # the reason — carry it. The exit code goes in the alert's
            # header, once; the body leads with the stderr tail, where a
            # dying command writes its cause. A run with no process (a
            # timeout, a spawn error) reports -1 and a one-line reason
            # whose failure lead the header already shows.
            from kiro_crew.cron_script import _strip_error_lead

            code = result.get("exit_code")
            reason = _strip_error_lead(output)
            if "stderr" in result:
                # The streams come only from a process that exited, so its
                # code is real even when it is -1 (killed by SIGHUP).
                # The alert keeps the head of its body: hand it stderr's tail.
                err = result["stderr"][-_CRON_FAILURE_DETAIL_CAP:]
                out = result["stdout"]
                reason = f"{err}\n\nstdout:\n{out}" if err and out else err or out or "no output"
            elif code == -1:
                code = None
            await self._alert_cron_failure(
                job, reason, exit_code=code if isinstance(code, int) else None
            )
        else:
            # The scheduler drops this return value, so a clean exit's stdout
            # reaches anyone only through this call: the bell and the channel the
            # run launched with, nothing when silent. Never the origin chat: a row
            # there starts an agent turn, and a command job is the no-LLM kind.
            await self._deliver_script_result(
                job, job.last_result or "", pin=run_dest, channel=run_channel, to_session=False
            )
        return job.last_result
    except CronQueueTimeout as exc:
        # Pool starvation, not a broken command: every worker was
        # busy for the whole budget so this never started.  Say so,
        # or the next saturation reads as N independent failures.
        logger.warning(
            "Command cron '%s' never got a worker slot: %s; runs in flight: %s",
            job.name,
            exc,
            self._cron_runs_in_flight(job),
        )
        # Retention-only marker: a one-shot must not be consumed by a
        # run it never had.  NOT fire_time_denied -- that would also
        # park an at-job disabled and call this a policy denial.
        job.run_never_started = True
        if await handoff.withdraw_starved(job):
            # The job was paused or removed during the wait, so no tick of it is
            # lost: no failure, no alert, and the scheduler files the run.
            return None
        job.clear_carried_result()
        job.last_error = str(exc)
        job.last_status = "error"
        # Deliberately NOT record_failure(): starvation is a fleet
        # state, not a job defect, exactly as a fire-time governance
        # denial is a policy state.  Counting it would auto-pause the
        # job after _AUTO_PAUSE_THRESHOLD starved wakes, and a paused
        # job never fires again -- so a pool that recovers would leave
        # a perfectly healthy job disabled and its work unscheduled.
        # The distinct error text above is what makes the saturation
        # legible; the counter is for runs that actually ran.
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome="error",
                error=str(exc),
            )
        except Exception:
            logger.debug(
                "SEL logging failed in cron command queue-timeout path",
                exc_info=True,
            )
        # Told like a failed run, under the job's own alert threshold: the
        # tick is lost, and the run history alone would show it.
        await self._alert_cron_failure(job, f"command {exc}: every cron worker stayed busy")
        return None
    except asyncio.TimeoutError:
        # Retain the one-shot when the payload never started. This arm
        # is the CLAIM BACKSTOP expiring, and it fires for two
        # different runs: a slow claim-time vet that burned the bound
        # before ``claim()`` was ever granted, and a payload that DID
        # start and then overran. Only the first is a never-started
        # run, and ``abandon()`` is the only thing that can tell them
        # apart -- it returns whether the payload had started, and
        # ``claim()`` refuses once it has been called, so a False here
        # can never become True later. Without this the marker stayed
        # unset and ``_merge_job_result`` consumed a
        # ``delete_after_run`` job that dispatched nothing.
        #
        # Deliberately scoped to THIS arm rather than to the shared
        # ``finally`` below, which also runs on the fire-time deny
        # path: a deny reaches it with the payload equally unstarted,
        # but its retention is owned by ``fire_time_denied``, whose
        # readers park an at-job disabled. Setting this marker there
        # would park a job for a policy decision never made -- the
        # opposite silent failure. ``abandon()`` is documented
        # idempotent, so calling it here and again in the ``finally``
        # is safe.
        started = handoff.abandon()
        job.run_never_started = not started
        job.clear_carried_result()
        job.last_error = f"timeout ({cmd_timeout + 5}s)"
        job.last_status = "error"
        # Count only a run that DISPATCHED. The same reasoning the
        # starvation, gate-deny and vet-overrun arms above already
        # apply: a backstop that expired before ``claim()`` means no
        # line of this job ran, so it is a fleet state rather than a
        # job defect, and counting it auto-pauses at
        # _AUTO_PAUSE_THRESHOLD -- a paused job never fires again, so
        # repeated wedged wakes would permanently disable a healthy
        # job and leave its work unscheduled.
        # ``CronService._execute_with_timeout``'s guard already refuses to count a
        # never-started run, but this arm calls record_failure()
        # DIRECTLY and so never reaches it. A genuine overrun (the
        # payload started, then ran long) still counts, which is what
        # keeps this a discriminator rather than a deletion.
        if started:
            job.record_failure()
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome="timeout",
            )
        except Exception:
            logger.debug("SEL logging failed in cron command timeout path", exc_info=True)
        await self._alert_cron_failure(job, f"command {job.last_error}")
        return None
    except CronClaimTimeDenied as exc:
        # Governance refused this run when the worker claimed it --
        # the policy tightened during the queue wait.  Same
        # disposition as the fire-time deny above, deliberately:
        # result-less, keeps the job, and NOT record_failure(),
        # because a policy state must not feed the auto-pause
        # counter.  This clause exists so the run cannot reach the
        # generic arm below, which does count it.
        job.clear_carried_result()
        job.last_status = "error"
        job.last_error = redact(exc.reason)
        job.fire_time_denied = True
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome="denied",
            )
        except Exception:
            logger.debug(
                "SEL logging failed in cron command claim-time deny path",
                exc_info=True,
            )
        return None
    except CronVetOverran as exc:
        # The vet outran the allowance the deadline carries for it, so
        # the payload was REFUSED rather than started with a margin
        # that cannot cover its own bound plus teardown.  Nothing
        # ran, so this is retention-shaped like starvation: mark the
        # run never-started and deliberately do NOT record_failure() --
        # a slow governance read is a fleet state, not a job defect,
        # and counting it would auto-pause a healthy job at
        # _AUTO_PAUSE_THRESHOLD.  NOT fire_time_denied: no policy
        # decision was made, and that flag also parks an at-job.
        logger.warning("Cron '%s': %s; payload refused", job.name, exc)
        job.clear_carried_result()
        job.last_error = str(exc)
        job.last_status = "error"
        job.run_never_started = True
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome="error",
                error=str(exc),
            )
        except Exception:
            logger.debug("SEL logging failed in cron command vet-overrun path", exc_info=True)
        return None
    except asyncio.CancelledError:
        # The wake deadline cancelled this callback outright, so none of
        # the arms above ran: CancelledError is a BaseException, which
        # the ``except Exception`` below deliberately does not catch.
        # Without this the run reaches cron.py's delete site with
        # neither retention flag set, so a ``delete_after_run`` one-shot
        # is consumed having never executed.
        #
        # ``abandon()`` is the discriminator, exactly as the claim
        # backstop above uses it: it reports whether the payload had
        # already started, and ``claim()`` refuses once abandoned, so a
        # False can never later become True.  Assigning ``not started``
        # rather than setting True unconditionally is what keeps the
        # opposite failure closed -- a payload that DID run reports True,
        # so the marker stays clear and the one-shot is still consumed
        # instead of firing a second time.
        #
        # Deliberately NOT in the shared ``finally`` below, which the
        # fire-time deny path also reaches with the payload equally
        # unstarted: retention there is owned by ``fire_time_denied``,
        # and setting this marker would park an at-job disabled for a
        # policy decision that was never made.
        job.run_never_started = not handoff.abandon()
        raise
    except Exception as exc:
        logger.exception("Command cron '%s' failed: %s", job.name, exc)
        job.clear_carried_result()
        err_str = redact(str(exc), escaped_quotes=True)
        job.last_error = err_str[:200]
        job.last_status = "error"
        job.record_failure()
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_command_exec",
                tool_kind="cron_command",
                outcome="error",
            )
        except Exception:
            logger.debug("SEL logging failed in cron command error path", exc_info=True)
        await self._alert_cron_failure(job, f"{type(exc).__name__}: {exc}")
        return None
    finally:
        # Abandon BEFORE releasing the overlap guard, and do it here
        # rather than in the timeout arm because this ``finally`` is the
        # single place the guard is released -- so it also covers any
        # exit no ``except`` arm above handles.  A no-op on the success
        # path: the payload already ran.  ``abandon()`` is idempotent,
        # so the cancellation arm above having already called it changes
        # nothing observed here.
        handoff.abandon()
        self._running_script_ids.discard(job.id)


async def _deliver_script_result(
    self: GatewayOrchestrator,
    job: CronJob,
    message: str,
    *,
    remove: bool = False,
    pin: tuple[str, str] | None = None,
    channel: tuple[str, str] | None = None,
    to_session: bool = True,
) -> None:
    """Deliver a script or command cron result to its origin session and its pin.

    Optionally remove the job.

    *pin* is the ``(channel_type, target_id)`` the run launched with. *channel*
    is the ``(channel, thread_ts)`` it launched with: when the run had no pin, the
    result is posted there, each part only while the job's own cron profile
    permits the service under ``channels`` and, for a job an app created, while
    that app may send messages. ``None`` posts nothing there. With *to_session*
    False the dashboard leg is the bell even when the job has an origin session,
    so no agent turn starts. With *remove* as well, the text is the gateway's own
    and its note names the job's session, so the job's cron profile, as well as the
    host's, decides whether a chat app gets a copy.
    """
    delivered = False
    # `result_ts` names the stored result the note carries (`message` is it).
    note_meta: dict[str, str | float | bool] = {"job_id": job.id, "result_ts": job.last_result_ts}
    from kiro_crew.cron_service.execution import removed_after_run, runs_once
    from kiro_crew.notifications import inbox

    # Every caller delivers a run that succeeded, after which a one-shot is removed, as
    # is a job its script ended (*remove*): the note offers Done, since an Acknowledge
    # finds no job. The second only with Smart notification on: off, notes are as before,
    # with a mark the bell reads if it is turned on later (``inbox.is_one_shot``).
    if removed_after_run(job) or (remove and inbox.enabled()):
        note_meta["one_shot"] = True
    elif remove:
        note_meta["job_ended"] = True
    # No later run tells the person this result, so the note waits on them.
    last_word = remove or runs_once(job)
    try:
        if message and not job.silent and self.dashboard_state and job.session_key and to_session:
            slot_key = job.session_key.removeprefix("dashboard:")
            slot = self.dashboard_state.get_slot(slot_key)
            if slot is None:
                # Async form: the sync one parses the whole transcript on
                # the loop, which stalls every other session's frames on
                # a large store.
                slot = await rehydrate_slot_from_history_async(self.dashboard_state, slot_key)
            elif getattr(slot, "window_pending", False) is True:
                # A tab restored as a sidebar row: its window loads
                # before the delivery below appends to it, off the loop
                # for the same reason, and the tab is read again after.
                await load_window_off_loop(slot)
                slot = self.dashboard_state.get_slot(slot_key)
            label = redact(job.name)
            if slot:
                # Imported here: this function runs on the facade's globals,
                # which a module-level import in this owner never reaches.
                # The same wrapper a cron's send_message uses: the queue drain
                # reads its prefix to write the cron row with the job's label.
                # The job-authored name and message cannot close the frame early.
                from kiro_crew.context_assembly.markers import (
                    cron_notify_label,
                    neutralize_cron_notify_closer,
                )
                from kiro_crew.dashboard import session_deliver
                from kiro_crew.dashboard.state import (
                    CRON_NOTIFY_END,
                    CRON_NOTIFY_PREFIX,
                )

                wrapped = (
                    f'{CRON_NOTIFY_PREFIX}"{cron_notify_label(label)}"]\n'
                    f"{neutralize_cron_notify_closer(message)}\n{CRON_NOTIFY_END}"
                )

                # The session decides idle (a cron row and a turn) vs running
                # (a queued card); the cron names only itself. On a full live
                # queue the oldest entry gives way, as for a cron's
                # send_message: a script that fires faster than its
                # notification turns run would otherwise grow the queue
                # without bound.
                delivery = await session_deliver.deliver(
                    self.dashboard_state,
                    slot,
                    wrapped,
                    session_deliver.cron(label),
                    evict_oldest=True,
                )
                self.dashboard_state.push_slots_update()
                if delivery in (session_deliver.QUEUE_FULL, session_deliver.NOT_DELIVERED):
                    # Nothing in the full queue could give way, or the session
                    # closed meanwhile: the result goes out as a notification,
                    # as it does when the session is gone.
                    self.dashboard_state.notify(
                        "cron", f"{label}", message, meta=note_meta, waits_on_person=last_word
                    )
            else:
                self.dashboard_state.notify(
                    "cron", f"{label}", message, meta=note_meta, waits_on_person=last_word
                )
        elif message and not job.silent and self.dashboard_state:
            label = redact(job.name)
            self.dashboard_state.notify(
                "cron",
                f"{label}",
                message,
                meta=note_meta,
                waits_on_person=last_word,
                publisher_session=f"cron:{job.id}" if remove and not to_session else None,
            )
        delivered = True
    except Exception as notify_exc:
        logger.warning("Cron '%s' delivery failed: %s", job.name, notify_exc)
    if message and not job.silent:
        # The creating app is read off the stored job, so this runs before a removal.
        # No origin key: a script's result never went to the chat channel that made it.
        # The job's own caption, when set, replaces the default one ("" = none).
        caption = job.header if isinstance(job.header, str) else f"⏰ Cron: {job.name}"
        try:
            await self._deliver_cron_to_channel(
                "",
                f"{caption}\n\n{message}" if caption else message,
                actor_key=f"cron:{job.id}",
                pin=pin,
            )
        except Exception as pin_exc:
            logger.warning("Cron '%s' pinned delivery failed: %s", job.name, pin_exc)
    launched_pinned = pin is not None and all(pin)
    if channel and channel[0] and not launched_pinned and message and not job.silent and self.slack:
        # A refused post rings with the result's own marks, but it is not that result.
        failure_meta = {k: v for k, v in note_meta.items() if k != "result_ts"}
        await self._post_to_launch_channel(
            job, message, *channel, failure_meta=failure_meta, waits_on_person=last_word
        )
    if remove and delivered and self.cron_svc:
        try:
            await self.cron_svc.remove_job_async(
                job.id,
                actor="cron",
                source="cron",
                one_shot_path="cron_gateway",
            )
        except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError):
            # No caller to retry this fire-and-forget removal, so hand
            # it to the service's deferred-removal queue: the job is
            # disabled in memory immediately (can't re-fire) and the
            # next timer tick drains it from disk under the store lock.
            # No audit here — whichever path lands the removal on disk
            # emits cron.remove: the deferred drain, or the run-merge
            # consume when a delete_after_run job's merge gets there
            # first.
            self.cron_svc.defer_removal(job.id)
            logger.warning(
                "Cron '%s': store busy, queued one-shot removal for " "the next timer tick",
                job.name,
            )


async def _post_to_launch_channel(
    self: GatewayOrchestrator,
    job: CronJob,
    message: str,
    launch_channel: str,
    launch_thread: str,
    *,
    failure_meta: dict[str, str | float | bool],
    waits_on_person: bool,
) -> None:
    """Post *message* to the job's ``--channel`` under its own governance; never raises.

    The creating app's messaging grant is asked once, then the cron profile's
    ``channels`` scope before each part, so a denial stops the parts not yet
    sent. No ``app=`` on that ask: an app bind would replace the cron surface's
    profile rather than intersect with it. No owner-DM fallback and no thread
    claim: a command job runs no model, so a reply there must never reach ``cron:<id>``.
    A failed post rings the bell with *failure_meta* and *waits_on_person*.
    """
    from kiro_crew.slack.retry import post_after_rate_limit

    actor = f"cron:{job.id}"
    slack = self.slack
    if slack is None:
        return
    try:
        app = derive_caller_app(None, actor, [job])
        refusal = await asyncio.to_thread(_vet_app_messaging, app, actor) if app else ""
        if refusal:
            logger.info("Cron '%s': channel post refused: %s", job.name, refusal)
            return
        thread_ts = launch_thread or None
        # The job's own caption, when set, replaces the default one ("" = none).
        caption = job.header if isinstance(job.header, str) else f"⏰ *Cron: {job.name}*"
        for part in render_for_slack(
            message, limit=_CRON_MSG_LIMIT, header=f"{caption}\n\n" if caption else ""
        ):
            decision = await asyncio.to_thread(
                vet_and_audit,
                "channels",
                "slack",
                session_key=actor,
                tool_name="cron.channel_delivery",
                fail_closed=True,
            )
            if not getattr(decision, "permitted", False):
                logger.info("Cron '%s': channel post denied by the governance profile", job.name)
                return

            # Last, after the mrkdwn conversion that could rebuild one: a broadcast
            # mention in the output or the job name is shown, never sent as one.
            async def _send(text: str = display_safe(part), thread: str | None = thread_ts) -> str:
                return await slack.post_message(launch_channel, text, thread)

            posted_ts = await post_after_rate_limit(_send)
            # Overflow parts continue in the launch thread, else under the first post.
            thread_ts = thread_ts or posted_ts or None
    except Exception as post_exc:
        logger.warning("Cron '%s': channel post stopped", job.name, exc_info=True)
        if self.dashboard_state:
            # The bell says it, as for an agent job (``_deliver_cron_response``). The run
            # keeps its status: the command itself succeeded.
            try:
                self.dashboard_state.notify(
                    "cron",
                    redact(job.name),
                    f"Warning: Job completed but Slack delivery failed: {redact(str(post_exc))}",
                    meta=failure_meta,
                    waits_on_person=waits_on_person,
                )
            except Exception:
                logger.warning("Cron '%s': could not ring for it", job.name, exc_info=True)


async def _cron_run_script(self: GatewayOrchestrator, job: CronJob) -> str | None:
    """Run a script job: the deterministic, no-LLM path, holding the overlap guard.

    The ``finally`` is the one place the guard is released, after the claim
    hand-off is abandoned. Every exit returns or raises.
    """
    if getattr(self.sessions, "admission_closed", False) is True:
        logger.info("Cron '%s': gateway admission is closed, deferring", job.name)
        _defer_cron_before_dispatch(job, "gateway admission is closed")
        return None
    self._running_script_ids.add(job.id)
    # Bound to the overlap guard's own lifetime, and created HERE rather
    # than at the submit below so the ``finally`` that releases the guard
    # can always reach it -- including on the fire-time deny paths that
    # return before anything is submitted.
    handoff = _ClaimHandoff()
    # Set at launch, below; a failure before it has no run output to route.
    run_dest: tuple[str, str] | None = None
    # The failure the run itself reported, raised to reach the error arm below.
    reported_failure: RuntimeError | None = None
    try:
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=job.script,
                tool_kind="cron_script",
                outcome="invoked",
            )
        except Exception:
            logger.debug("SEL logging failed in cron script invoked path", exc_info=True)
        # Fire-time governance gate — mirrors the command path above.
        # vet_job_at_fire_time re-runs the capabilities.cron gate AND
        # re-scans the script BODY on the freshly re-resolved path
        # (which also validates the path, making a bare
        # resolve_script_path call here redundant), so a policy
        # tightened after scheduling — or a script file edited on disk
        # after authoring — denies this run. The job is kept: a later
        # policy loosening lets it resume on its own.
        # Off-loop: reads the script body from disk (up to the scan
        # cap) — must not block the event loop on a wedged FS.
        # Governance pool, not the cron pool: see the command site.
        gate_reason, gate_starved = await _await_cron_fire_time_gate(
            job, tool_name="cron_script_exec", tool_kind="cron_script"
        )
        if gate_starved:
            return None
        # Imported here: this module's functions run under the gateway's globals.
        from kiro_crew.dashboard import page_refresh as _refresh

        if _refresh.settle_skip(job, gate_reason):
            return None
        if gate_reason:
            # No record_failure() — see the command-path deny above:
            # a policy denial must not feed the auto-pause counter.
            # A denial is result-less: without this the run shows a
            # PREVIOUS run's output beside this run's error status.
            job.clear_carried_result()
            job.last_status = "error"
            job.last_error = redact(gate_reason)
            job.fire_time_denied = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name=job.script,
                    tool_kind="cron_script",
                    outcome="denied",
                )
            except Exception:
                logger.debug(
                    "SEL logging failed in cron script fire-time deny path",
                    exc_info=True,
                )
            # A changed file is told; a missing one (MISSING_ERROR) is no change.
            await self._alert_cron_failure(
                job, gate_reason, denied=True, changed_script=gate_reason == _refresh.TAMPERED_ERROR
            )
            return None
        # Run in sandboxed subprocess via wrap_argv()
        script_timeout = job.timeout or 30
        # Queue wait is NOT charged to script_timeout: see
        # run_in_cron_pool.  The timeout here is a backstop only --
        # run_script_sandboxed already enforces script_timeout on
        # the subprocess itself -- but it must stay, or a wedged
        # worker leaves this entry un-failed forever.
        #
        # Submitted through _vet_at_claim_then, not bare: the gate
        # above ran before the queue wait, and the launcher re-reads
        # the body from disk in the child, so the gate's scan alone
        # authorises bytes that may be gone by then.  The re-vet
        # runs inside the worker, after the wait, so the decision
        # holds at the moment of use.  It shares the backstop below,
        # which is why it must stay short.
        #
        # The pin is read ONCE: the job object is shared with the store, so an
        # approval landing during the run rewrites job.secret_env_pin in place,
        # and the stale-grant resurfacer must compare against the pin this run
        # actually verified, not the one that replaced it. The destination pair is
        # read once for the same reason: this run's output goes where the grant
        # fingerprint below bound it, not to a pin edited while the script ran.
        run_pin = job.secret_env_pin
        run_dest = (job.channel_type, job.target_id)
        run_channel = (job.channel or "", job.thread_ts or "")
        # A page's refresh script runs only the bytes its approved file name hashes.
        # Imported here: this module's functions run under the gateway's globals.
        import functools

        from kiro_crew.cron_service.execution import runs_once
        from kiro_crew.cron_turn_agents import cron_turn_agent
        from kiro_crew.dashboard import page_refresh

        expected = page_refresh.expected_digest(job)
        if page_refresh.under_prefix(job) and not expected:
            # A refresh job runs only pinned: with no digest to verify its bytes
            # against, nothing launches, and it settles as the integrity refusal.
            result: dict[str, Any] = {
                "status": "error",
                "error": page_refresh.UNPINNED_ERROR,
                "integrity_refused": True,
            }
        else:
            # What the script starts (a sub-agent, a message) is the job's own.
            with cron_turn_agent(f"cron:{job.id}", ""):
                result = await run_in_cron_pool(
                    _vet_at_claim_then,
                    handoff,
                    job,
                    (
                        functools.partial(
                            run_script_sandboxed,
                            expected_sha256=expected,
                            run_cancelled=_run_cancelled_reader(),
                        )
                        if expected
                        else functools.partial(
                            run_script_sandboxed, run_cancelled=_run_cancelled_reader()
                        )
                    ),
                    job.script,
                    job.id,
                    job.message,
                    script_timeout,
                    job.secret_env,
                    run_pin,
                    delivery_fingerprint(
                        job.session_key,
                        job.silent,
                        *run_channel,
                        *run_dest,
                    ),
                    self._live_internal_secret,
                    job.env,
                    timeout=_claim_backstop(job, script_timeout),
                )
        status = result.get("status", "error")
        if status == "cancelled":
            # User-initiated cancel: CronService.cancel() owns the
            # bookkeeping/history — no failure counting, no delivery.
            return None
        if status == "skipped":
            # Overlapping wake refused because this job is already
            # spawning or running -- no failure counting, no delivery.
            # See the command path for why returning None alone would
            # be recorded as a SUCCESS: last_status="error" skips
            # _execute's success branch, run_never_started=True is the
            # retention marker, and record_failure() is deliberately
            # NOT called so the overlap costs no auto-pause strike.
            logger.info("Cron '%s': overlapping run refused, skipping", job.name)
            job.clear_carried_result()
            job.last_status = "error"
            job.last_error = "Another run of this job was already starting or running"
            job.run_never_started = True
            return None
        # What the script printed, for its history row's trace on every outcome below.
        output = result.get("output")
        job.run_output = output if isinstance(output, str) else ""
        if status == "ok":
            job.clear_carried_result()
            job.last_error = ""
            job.last_status = "ok"
            job.record_success()
            # Same reason record_success resets consecutive_failures: a run that
            # worked proves the job can work, so the shared-death streak that
            # substitutes for that counter is reset with it. Without this the
            # streak is a LIFETIME total, so after enough deaths the bound is
            # permanently tripped and the exemption silently stops applying.
            runtime_death.clear_shared_deaths(f"cron:{job.id}")
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name=job.script,
                    tool_kind="cron_script",
                    outcome="ok",
                )
            except Exception:
                logger.debug("SEL logging failed in cron script ok path", exc_info=True)
            return "ok"
        elif status == "skip":
            # A completed Skip is a successful run that chose no-op —
            # the same "success" outcome as the ok/done/report
            # siblings above. Unlike them it deliberately does NOT
            # call job.record_success() here: CronScheduler._execute
            # is the backstop that resets consecutive_failures (and
            # lifts auto-pause) on every non-error return — Skip
            # included, since this branch returns None without
            # setting last_status="error" — and its reset is guarded
            # by the claim.cancelled cancel-race check. Resetting in
            # this branch would bypass that guard and could re-enable
            # a job cancelled mid-tick.
            # Result-less like the deny paths: a Skip that carried the
            # previous run's output read as though it had produced it.
            job.clear_carried_result()
            job.idle_run = True
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name=job.script,
                    tool_kind="cron_script",
                    outcome="skip",
                )
            except Exception:
                logger.debug("SEL logging failed in cron script skip path", exc_info=True)
            return None
        elif status == "done":
            msg = result.get("message")
            # Any JSON type may arrive: redact() takes text.
            if msg and not isinstance(msg, str):
                msg = str(msg)
            script_msg = redact(msg, escaped_quotes=True) if msg else ""
            # A repeating job that ends without a word would vanish unexplained. This says
            # what the script did, not that the job is gone: the removal follows the notice
            # and can be queued or fail, and an app can add its job again. Only the bell and
            # the run's row carry it: in the job's channel, pin or chat it would be a new
            # message, sent without asking the owning app's permission.
            wordless = not script_msg and not runs_once(job)
            if wordless:
                script_msg = "The script finished with Done(), which ends this job."
            job.set_run_result(script_msg)
            job.last_error = ""
            job.last_status = "ok"
            job.record_success()
            # Same reason record_success resets consecutive_failures: a run that
            # worked proves the job can work, so the shared-death streak that
            # substitutes for that counter is reset with it. Without this the
            # streak is a LIFETIME total, so after enough deaths the bound is
            # permanently tripped and the exemption silently stops applying.
            runtime_death.clear_shared_deaths(f"cron:{job.id}")
            await self._deliver_script_result(
                job,
                script_msg,
                remove=True,
                pin=("", "") if wordless else run_dest,
                channel=("", "") if wordless else run_channel,
                to_session=not wordless,
            )
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name=job.script,
                    tool_kind="cron_script",
                    outcome="done",
                )
            except Exception:
                logger.debug("SEL logging failed in cron script done path", exc_info=True)
            return script_msg or "done"
        elif status == "report":
            msg = result.get("message")
            # Any JSON type may arrive: redact() takes text, and an empty value sends nothing.
            if msg and not isinstance(msg, str):
                msg = str(msg)
            script_msg = redact(msg, escaped_quotes=True) if msg else ""
            job.set_run_result(script_msg)
            job.last_error = ""
            job.last_status = "ok"
            job.record_success()
            # Same reason record_success resets consecutive_failures: a run that
            # worked proves the job can work, so the shared-death streak that
            # substitutes for that counter is reset with it. Without this the
            # streak is a LIFETIME total, so after enough deaths the bound is
            # permanently tripped and the exemption silently stops applying.
            runtime_death.clear_shared_deaths(f"cron:{job.id}")
            # Deliver Report message (keep job running)
            await self._deliver_script_result(job, script_msg, pin=run_dest, channel=run_channel)
            try:
                sel().log_tool_invocation(
                    session_key=f"cron:{job.id}",
                    tool_name=job.script,
                    tool_kind="cron_script",
                    outcome="report",
                )
            except Exception:
                logger.debug("SEL logging failed in cron script report path", exc_info=True)
            return script_msg or "report"
        else:
            err = result.get("error", "unknown error")
            if result.get("integrity_refused") is True:
                # The launcher refused bytes that do not hash to the approved
                # name: nothing ran. The gates' own disposition -- result-less, a
                # denial the owner is told of, and never record_failure(). Said in the
                # gates' own words (Schedule's row and the alert), so the reminder
                # window holds one alert for one change whichever stage caught it.
                # The launcher's own words for a refusal that compared no digest
                # (unpinned) or that today's policy made on verified bytes.
                compared = err != page_refresh.UNPINNED_ERROR and not result.get("policy_refused")
                # The launcher's own read decides: a file it could not read is gone.
                changed = compared and not result.get("missing")
                told = err
                if page_refresh.job_owner(job) and compared:
                    told = page_refresh.TAMPERED_ERROR if changed else page_refresh.MISSING_ERROR
                job.clear_carried_result()
                job.last_status = "error"
                job.last_error = redact(told)
                job.fire_time_denied = True
                try:
                    sel().log_tool_invocation(
                        session_key=f"cron:{job.id}",
                        tool_name=job.script,
                        tool_kind="cron_script",
                        outcome="denied",
                    )
                except Exception:
                    logger.debug(
                        "SEL logging failed in cron script launcher deny path", exc_info=True
                    )
                # A changed-script alert only for a digest that was compared: an
                # unpinned refusal compared nothing.
                await self._alert_cron_failure(job, told, denied=True, changed_script=changed)
                return None
            unrecorded = page_refresh.unrecorded_reason(job, err)
            if unrecorded:
                # A page refresh that ended on the record door's recording-side
                # refusal (a switch off, a crew-log outage): not the script's fault.
                # A skipped run (``run_skipped``), as a paused Bot's is: the previous
                # outcome and the failure count stand, no failure record reaches the
                # page, and the run's own row says why.
                job.clear_carried_result()
                job.run_skipped, job.run_row = True, "success"  # it ran
                job.set_run_result(unrecorded)
                return None
            if result.get("grant_stale") is True and self.cron_svc is not None:
                # The run failed closed on a grant pinned to older code. File
                # the re-approval request the operator needs to heal it, so the
                # Schedule page shows something to approve; the run itself is
                # still recorded as the failure below.
                await resurface_stale_grant(self.cron_svc, job.id, run_pin)
            reported_failure = RuntimeError(err)
            raise reported_failure
    except CronQueueTimeout as exc:
        # Pool starvation, not a broken script: every worker was
        # busy for the whole budget so this never ran a line.  The
        # distinct text is what makes the next saturation legible
        # instead of looking like N scripts that each overran.
        logger.warning(
            "Script cron '%s' never got a worker slot: %s; runs in flight: %s",
            job.name,
            exc,
            self._cron_runs_in_flight(job),
        )
        # Retention-only marker, then the look at the job: see the command path.
        job.run_never_started = True
        if await handoff.withdraw_starved(job):
            return None
        job.clear_carried_result()
        job.last_error = str(exc)
        job.last_status = "error"
        # Deliberately NOT record_failure(): see the command path.
        # Starvation means the script never ran a line, so counting it
        # would auto-pause a healthy job after _AUTO_PAUSE_THRESHOLD
        # starved wakes and leave it disabled once the pool recovered.
        # No auto-pause log here either: this path cannot reach the
        # threshold.
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=job.script,
                tool_kind="cron_script",
                outcome="error",
                error=str(exc),
            )
        except Exception:
            logger.debug(
                "SEL logging failed in cron script queue-timeout path",
                exc_info=True,
            )
        # Told like a failed run: see the command path.
        await self._alert_cron_failure(
            job, f"script {exc}: every cron worker stayed busy", pin=run_dest
        )
        return None
    except asyncio.TimeoutError:
        # See the command path above: this is the claim backstop, and
        # only ``abandon()`` distinguishes a vet that burned the bound
        # before ``claim()`` from a payload that started and overran.
        # Scoped to this arm, not the shared ``finally``, so the
        # fire-time deny path keeps its retention in
        # ``fire_time_denied`` instead of parking an at-job disabled.
        started = handoff.abandon()
        job.run_never_started = not started
        logger.warning("Script cron '%s' timed out after %ds", job.name, script_timeout + 5)
        job.clear_carried_result()
        job.last_error = f"timeout ({script_timeout + 5}s)"
        job.last_status = "error"
        # See the command path: count only a run that DISPATCHED, so a
        # backstop that expired before ``claim()`` cannot auto-pause a
        # job that never ran a line. A genuine overrun still counts.
        if started:
            job.record_failure()
        if job.auto_paused:
            logger.warning(
                "Script cron '%s' auto-paused after %d consecutive errors",
                job.name,
                job.consecutive_failures,
            )
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=job.script,
                tool_kind="cron_script",
                outcome="error",
                error=f"timeout ({script_timeout + 5}s)",
            )
        except Exception:
            logger.debug("SEL logging failed in cron script timeout path", exc_info=True)
        await self._alert_cron_failure(job, f"script {job.last_error}", pin=run_dest)
        return None
    except CronClaimTimeDenied as exc:
        # Governance refused this run when the worker claimed it --
        # the body on disk, or the policy, changed during the queue
        # wait.  Same disposition as the fire-time deny above,
        # deliberately: result-less, keeps the job, and NOT
        # record_failure(), because a policy state must not feed the
        # auto-pause counter.  This clause exists so the run cannot
        # reach the generic arm below, which does count it.
        from kiro_crew.dashboard import page_refresh as _refresh

        if _refresh.settle_skip(job, exc.reason):
            # A page refresh whose recording side went off during the queue wait.
            return None
        job.clear_carried_result()
        job.last_status = "error"
        job.last_error = redact(exc.reason)
        job.fire_time_denied = True
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=job.script,
                tool_kind="cron_script",
                outcome="denied",
            )
        except Exception:
            logger.debug(
                "SEL logging failed in cron script claim-time deny path",
                exc_info=True,
            )
        if exc.reason == _refresh.TAMPERED_ERROR:
            # Changed after the owner's yes: told, as at fire time and at launch.
            await self._alert_cron_failure(job, exc.reason, denied=True, changed_script=True)
        return None
    except CronVetOverran as exc:
        # The vet outran the allowance the deadline carries for it, so
        # the payload was REFUSED rather than started with a margin
        # that cannot cover its own bound plus teardown.  Nothing
        # ran, so this is retention-shaped like starvation: mark the
        # run never-started and deliberately do NOT record_failure() --
        # a slow governance read is a fleet state, not a job defect,
        # and counting it would auto-pause a healthy job at
        # _AUTO_PAUSE_THRESHOLD.  NOT fire_time_denied: no policy
        # decision was made, and that flag also parks an at-job.
        logger.warning("Cron '%s': %s; payload refused", job.name, exc)
        job.clear_carried_result()
        job.last_error = str(exc)
        job.last_status = "error"
        job.run_never_started = True
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=job.script,
                tool_kind="cron_script",
                outcome="error",
                error=str(exc),
            )
        except Exception:
            logger.debug("SEL logging failed in cron script vet-overrun path", exc_info=True)
        return None
    except asyncio.CancelledError:
        # See the command path above: a wake deadline cancelling this
        # callback runs no ``except`` arm, because CancelledError is a
        # BaseException, so without this the delete site consumes a
        # one-shot that never executed.  ``abandon()`` reports whether
        # the payload had started, so ``not started`` retains only the
        # run that dispatched nothing and leaves a completed run
        # deletable.  Not in the shared ``finally``, whose deny path
        # retention belongs to ``fire_time_denied``.
        job.run_never_started = not handoff.abandon()
        raise
    except Exception as exc:
        logger.exception("Script cron '%s' failed: %s", job.name, exc)
        job.clear_carried_result()
        err_str = redact(str(exc), escaped_quotes=True)
        job.last_error = err_str
        job.last_status = "error"
        # The cron worker classified the launch error (``run_script_sandboxed``): one
        # on this gateway's own interpreter, which an update removed, counts but never
        # auto-pauses, as a restart clears it. No payload started, so a one-shot is
        # kept for that restart, not paused or parked.
        install_removed = getattr(exc, "install_removed", False) is True
        job.record_failure(auth_expiry=install_removed)
        if install_removed and job.schedule.kind == "at":
            job.run_never_started = True
        if job.auto_paused:
            logger.warning(
                "Script cron '%s' auto-paused after %d consecutive errors",
                job.name,
                job.consecutive_failures,
            )
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name=job.script,
                tool_kind="cron_script",
                outcome="error",
                error=err_str,
            )
        except Exception:
            logger.debug("SEL logging failed in cron script error path", exc_info=True)
        # The reason a script cron dies is often environmental (a
        # startup RuntimeError, a missing dependency) and identical on
        # every fire, so it read as an idle job rather than a broken
        # one until this alert carried the reason out. A failure the run
        # reported (an exit code, the script's own exception) is told in its
        # own words: the RuntimeError carrying it here is not the script's.
        detail = str(exc) if exc is reported_failure else f"{type(exc).__name__}: {exc}"
        await self._alert_cron_failure(job, detail, pin=run_dest)
        return None
    finally:
        # Abandon BEFORE releasing the overlap guard, and do it here
        # rather than in the timeout arm because this ``finally`` is the
        # single place the guard is released -- so it also covers any
        # exit no ``except`` arm above handles.  A no-op on the success
        # path: the payload already ran.  ``abandon()`` is idempotent,
        # so the cancellation arm above having already called it changes
        # nothing observed here.
        handoff.abandon()
        self._running_script_ids.discard(job.id)


def _live_internal_secret(self: GatewayOrchestrator) -> str:
    """This gateway's LIVE internal-API secret, for script-cron ``notify()``.

    The dashboard mints the secret at startup and the auth middleware
    compares against that same in-memory value (``app["local_secret"]``).
    A script cron's child authenticates ``/api/send-message`` with the
    secret it is handed at spawn, so the in-process scheduler hands it THIS
    value rather than one re-derived from the environment or a per-port
    file — a stale ``KIROCREW_INTERNAL_SECRET`` or ``.secret`` file
    otherwise wins the derivation and 403s every ``notify()``.

    Returns ``""`` when no dashboard has started (``--no-dashboard`` /
    API-only), so ``run_script_sandboxed`` falls back to env/file
    derivation. Read-only and in-process only: the value is never logged or
    returned over HTTP.
    """
    runner = self._dashboard_runner
    if runner is None:
        return ""
    try:
        return runner.app.get("local_secret", "") or ""
    except Exception:
        return ""
