"""Tell the user a cron run failed, once per distinct failure.

The one spelling of the alert threshold, the duplicate check, the Slack-safe fence,
the two delivery legs and the dedup advance, and their two callers: the command,
script and denial alert, and the agent turn's failure path, which both agent arms
(one agent, and an agent sequence) take and which also charges the run. Also the
notice for a run the cron service's stop cut short, which takes the same two legs
but is not a failure.

Orchestrator fields read: ``dashboard_state``, ``slack``.
Orchestrator fields written: none.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import socket
    import time

    from kiro_crew.slack.gateway import (
        _CRON_FAILURE_DETAIL_CAP,
        _CRON_STEP_NOT_REPLAYED_TEXT,
        _CRON_STEP_SESSION_IN_USE_TEXT,
        _FAILURE_REMINDER_SECS,
        _TIMER_POLL_SECS,
        SESSION_NOT_FOUND_GIVE_UP_TEXT,
        SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
        CronJob,
        GatewayOrchestrator,
        _charge_failure,
        _result_hash,
        _streak_after_charge,
        acp_error_after_tool_activity,
        acp_error_is_session_not_found,
        append_fallback_story,
        channel_namespace_of,
        cron_gate_budget,
        effective_wake_budget,
        escape_mrkdwn,
        inject_cron_run_ending_to_dashboard,
        jitter_bound,
        live,
        logger,
        payload_from_legacy,
        redact,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
    )


def _failure_alert_due(
    job: CronJob,
    streak: int,
    *,
    denied: bool = False,
    auth_expiry: bool = False,
    uncounted: bool = False,
) -> bool:
    """Whether this failure leaves the dashboard bell for the channel or DM.

    *streak* counts consecutive failed runs including this one, floored at 1: a
    run the counter does not charge is still one failure the user would hear
    about on the default threshold. Below the job's ``alert_after_failures``
    only the bell rings and the dedup anchor stays, so the failure that reaches
    the threshold alerts even with an identical reason. A policy denial never
    clears on retry, and the run that reaches the auto-pause limit is the last
    one, so both alert whatever the threshold. A one-shot never runs again: a
    ``delete_after_run`` job is paused after a failed run
    (``auto_pause_failed_one_shot``) and a retained ``at`` job is parked
    (``run_parks_one_shot``), so it alerts too. A silent job reaches nobody
    either way and keeps its own path; the one silent run that is told, a run
    waiting for the host sign-in, comes here as *denied*, since it does not
    clear on retry either. An *auth_expiry* failure never pauses the
    job (``record_failure``), and neither does an *uncounted* run (one its
    caller counted no failure for), so the run at the pause limit is not its
    last one and only ``alert_after_failures`` decides.
    """
    if denied or job.silent or job.delete_after_run or job.schedule.kind == "at":
        return True
    streak = max(streak, 1)
    pause_limit = job.auto_pause_limit()
    if not (auth_expiry or uncounted) and pause_limit is not None and streak >= pause_limit:
        return True
    return streak >= job.alert_after_limit()


def _threshold_reached_note(job: CronJob, streak: int) -> str:
    """The bell title's note for the alert sent at ``alert_after_failures``.

    The held rows before it read "failure N of M", so the one that reaches M
    says the alert went out; on the default threshold there is nothing held.
    """
    limit = job.alert_after_limit()
    if limit > 1 and streak == limit:
        return f" (failure {streak} of {limit}, alert sent)"
    return ""


def _log_held_alert(job: CronJob) -> None:
    """Audit a failure that reached only the bell, like a suppressed duplicate."""
    try:
        sel().log_tool_invocation(
            session_key=f"cron:{job.id}",
            tool_name="cron_failure_alert_held",
            outcome="held",
            downstream_service="none",
        )
    except Exception:
        logger.debug("SEL logging failed in cron failure hold path", exc_info=True)


def _no_sound_bell(
    state: Any, title: str, body: str, meta: dict[str, Any], *, waits: bool = False
) -> None:
    """Record a failure in the bell without a sound.

    For a failure the user does not need to hear about now: a repeat of one
    already told, or one held below ``alert_after_failures``. The note keeps the
    ``system.cron`` priority, so it still counts on the badge and shows its
    banner; only the sound is dropped. The first alert keeps its sound. The flag
    is set on the payload, the way every legacy producer sets a schema field.
    With *waits* only the person can end the failure, by a sign-in or a restart, so the
    bell lists it from the first one, without a sound all the same.
    """
    from kiro_crew.dashboard.inbox_settle import JOB_WAITS_FIELD, JOB_WAITS_RUN

    if waits:
        meta = {**meta, JOB_WAITS_FIELD: JOB_WAITS_RUN}
    payload = payload_from_legacy("cron", title, body, meta)
    payload.no_sound = True
    payload.waits_on_person = waits
    state.notification_bus.push(payload)


def _failure_alert_is_duplicate(
    self: GatewayOrchestrator, job: CronJob, failure_hash: str, *, slack: float = 0.0
) -> bool:
    """Whether this failure repeats the last one inside the reminder window.

    A job that fails identically every minute alerts once per
    ``_FAILURE_REMINDER_SECS`` rather than once per fire. Both surfaces read
    the SAME ``last_failure_hash`` / ``last_failure_at`` pair; a job is
    exactly one kind, so the two writers never interleave on one job.

    *slack* widens the window by how late a run can reach this check after
    its slot: a run held for the host sign-in passes
    :func:`_sign_in_wait_slack`, so an hourly job stays in one wait.
    """
    return (
        failure_hash == job.last_failure_hash
        and time.time() - job.last_failure_at < _FAILURE_REMINDER_SECS + slack
    )


def _sign_in_wait_slack(job: CronJob) -> float:
    """How much later than its schedule a held run of *job* can reach the sign-in check.

    A held run's anchor is written at (or after) its own check, and the next
    slot is due one interval after the previous run's CLAIM (``last_run_ts``).
    Between that claim and the check the run spends its jitter wait
    (``jitter_bound``), the fire-time governance gate and the sign-in probe
    (each bounded by ``cron_gate_budget``), and the timer may wake up to
    ``_TIMER_POLL_SECS`` after the slot came due. So two held runs of one wait
    reach the check at most their interval plus this apart. The capture and the
    paused-Bot read in between are local reads with no bound of their own.
    """
    gate = cron_gate_budget(effective_wake_budget(job))
    return _TIMER_POLL_SECS + jitter_bound(job) + 2 * gate


def _scrubbed(text: str, cap: int | None = None) -> str:
    """The one spelling of the alert-side scrub: redact, strip exfiltration
    URLs and credentials, trim, and cap.

    Every cron notice interpolates two attacker-shaped strings — the
    user-authored job name and a reason that can carry subprocess output — and
    each one must take all three passes before it reaches a surface. The
    message path's exception text keeps its own pipeline (its redaction order
    is entangled with the fallback-story append) and is deliberately not a
    caller.
    """
    out = redact(text or "", escaped_quotes=True)
    out, _ = redact_exfiltration_urls(out)
    out, _ = redact_credentials(out)
    out = out.strip()
    return out[:cap] if cap is not None else out


def _slack_safe_fenced(self: GatewayOrchestrator, text: str) -> str:
    """Make *text* safe to interpolate into a Slack mrkdwn code fence.

    Two hazards, one of which escaping alone does not cover. Slack PARSES
    entity markup, and both halves of a failure alert are attacker-shaped --
    the job name is user-authored and the reason carries subprocess output, so
    a job named ``<!channel>`` would notify a whole channel the moment it
    failed. And three backticks inside the reason would CLOSE the fence early
    and hand the remainder to the parser as markup, which escaping does not
    prevent.

    Slack-facing sinks only. The dashboard bell is not a mrkdwn sink and
    escaping there would render a literal ``&lt;``.
    """
    return escape_mrkdwn(text).replace("```", "'''")


async def _deliver_failure_alert(
    self: GatewayOrchestrator,
    job: CronJob,
    *,
    mrkdwn: str,
    plain: str,
    actor_key: str,
    silent: bool = False,
    pin: tuple[str, str] | None = None,
) -> tuple[bool, bool, bool]:
    """Deliver a failure alert on exactly ONE surface.

    Returns ``(channel_delivered, slack_delivered, slack_failed)``.
    ``slack_failed`` names a real delivery exception, never an unresolved
    channel -- the caller's dedup decision turns on that split.

    The one-surface rule: when the conversation that scheduled the job will
    hear about the failure, the owner DM would be a second alert for one
    event. An explicit ``job.channel`` is a destination the user pinned and
    still wins, so the channel leg is skipped for it -- without that guard the
    channel leg reports a delivery, stands the Slack leg down, and the alert
    lands on the origin conversation instead of the destination the user
    named. A non-empty launch *pin* outranks a Slack channel set while the
    run ran: the run launched with none, so its Slack fallback is the owner DM.

    *mrkdwn* and *plain* are composed by the caller and are deliberately two
    strings: Slack's markup is not another transport's dialect, so a shared
    string would show ``&lt;`` and stray backticks to a channel reader.

    Never raises. Both failure callers are inside an ``except`` whose exception
    is the real story, and one of them re-raises it. The third caller, the
    interrupted-run notice, runs as a task the cron service's ``stop()`` waits
    on.
    """
    channel_delivered = False
    slack_delivered = False
    slack_failed = False
    launched_pinned = pin is not None and all(pin)
    if not silent and (launched_pinned or not job.channel):
        try:
            channel_delivered = await self._deliver_cron_to_channel(
                job.session_key,
                plain,
                actor_key=actor_key,
                pin=pin if pin is not None else (job.channel_type, job.target_id),
            )
        except Exception:
            logger.error(
                "Cron '%s': channel failure-alert delivery failed",
                job.name,
                exc_info=True,
            )
    if self.slack and not silent and not channel_delivered:
        try:
            channel = "" if launched_pinned else job.channel
            dm_user = self._cron_dm_user(job)
            if not channel and dm_user:
                channel = await self._open_dm_with_retry(dm_user, job.name)
            if channel:
                from kiro_crew.slack.retry import post_after_rate_limit

                slack = self.slack
                await post_after_rate_limit(lambda: slack.post_message(channel, mrkdwn))
                slack_delivered = True
            else:
                logger.warning("Cron '%s': no channel resolved for failure alert", job.name)
        except Exception:
            slack_failed = True
            logger.error(
                "Cron '%s': Slack failure-alert delivery failed",
                job.name,
                exc_info=True,
            )
    return channel_delivered, slack_delivered, slack_failed


def _advance_failure_dedup(
    self: GatewayOrchestrator,
    job: CronJob,
    failure_hash: str,
    *,
    channel_delivered: bool,
    slack_failed: bool,
) -> None:
    """Advance the dedup anchor once the reason actually reached someone.

    "No channel available" counts as delivered -- the bell rang -- so a
    Slack-less install does not re-notify the dashboard on every fire. A
    confirmed channel delivery counts for the same reason: the reason reached
    the user even when the Slack leg threw. Only a REAL Slack exception holds
    the anchor back, so the next identical failure tries again.

    Only the dedup fields move here. ``record_failure()`` has its own owner
    per run and is deliberately not touched. A run before a one-time job's time
    (``run_before_due``) leaves no anchor, so a failure at that time is told.
    """
    if job.run_before_due:
        return
    if channel_delivered or not slack_failed:
        job.last_failure_hash = failure_hash
        job.last_failure_at = time.time()


async def _alert_cron_failure(
    self: GatewayOrchestrator,
    job: CronJob,
    detail: str,
    *,
    denied: bool = False,
    awaiting_sign_in: bool = False,
    exit_code: int | None = None,
    pin: tuple[str, str] | None = None,
    uncounted: bool = False,
    changed_script: bool = False,
    once: bool = False,
) -> bool:
    """Tell the user WHY a script/command cron run failed or was denied.

    The script and command paths signal failure by mutating the job
    (``last_status="error"`` + ``last_error``) and returning normally, so
    they never reached the message path's failure alert below — the reason
    existed only in the gateway log and in a dashboard field nobody is
    watching when the notification they expected simply never arrives. A
    job whose every run dies on a startup-time ``RuntimeError`` therefore
    looked idle rather than broken.

    Deliberately NOT a delivery of the run's *result*: this is a bell plus
    a DM carrying the reason, never an injected turn like
    :func:`_deliver_script_result`. A job failing on its own schedule must
    not spend a model turn per failure, and an injected turn is exactly how
    a failing cron would amplify itself.

    Contract, so the two failure surfaces cannot drift:

    * ``record_failure()`` is NOT called here. Every call site already
      counted the run (or deliberately did not, as for a policy denial or a
      run that never started), and the counter has one owner per
      run — see :func:`_apply_gate_verdict`.
      Callers therefore alert AFTER counting, so ``consecutive_failures``
      reads true if a future body wants it.
    * Dedup reuses the SAME ``last_failure_hash`` / ``last_failure_at``
      fields as the message path. A job is exactly one kind, so the two
      writers never interleave on one job, and a run that fails
      identically every minute alerts once per
      ``_FAILURE_REMINDER_SECS`` instead of once per fire.
    * Never raises. Every call site is inside an ``except`` block whose
      exception is the real story; an alert that failed must not replace
      it. Cancellation still propagates (``CancelledError`` is a
      ``BaseException``).

    *pin* is a script run's launch ``(channel_type, target_id)``: its reason
    carries that run's output, so it goes where the run's grant bound it.

    *changed_script* is a denial of a script whose bytes differ from the ones the
    owner approved (a page refresh script changed or gone on disk): a sign someone else
    wrote it, so it is told whatever ``silent`` says, once per reminder window.

    *once* is a refusal nothing but the owner's own change can end: it is told once, and
    a repeat of it adds no bell row and no reminder.

    *uncounted* is a run its caller counted no failure for, such as a Crew API
    schedule refused before dispatch: only ``alert_after_failures`` holds it,
    and its texts say no failure was counted.

    *awaiting_sign_in* is a run that was not started because the host's sign-in
    expired (the reason says how to sign in again). Nothing of the job runs
    until the person acts, so this is not run noise: it is sent whatever
    ``silent`` and the threshold say. A repeat less than the reminder window
    after the last one, plus how late a slot can reach the check
    (:func:`_sign_in_wait_slack`, so an hourly job stays in one wait), is the
    same wait: it tells nothing, not even a bell row, and moves the window on,
    so a one-shot retried on every timer pass, or a tick every ten minutes, is
    told once while the sign-in stays expired. A job held again later than
    that after it was last held (a nightly job, whose
    person may have signed in since and seen it expire again) is told again,
    and so is the first wait after a run that succeeded (``record_success``
    clears the anchor). With ``cron.sign_in_notice`` off the owner chose to hear
    none of it: the wait still starts and moves the same way, but nothing is
    sent, not even the bell row, and the Schedules page shows the held run.

    Returns whether the alert went out: False when nothing did, or only a bell
    row for an alert held below the threshold or a repeat. The first run of a
    sign-in wait with the notice off also answers True: it is the wait's one
    recorded run, as a told one is.
    """
    try:
        text = _scrubbed(detail, _CRON_FAILURE_DETAIL_CAP) or "no reason reported"
        if denied:
            # A fire-time denial stops the run before it starts: logged at
            # WARNING, the gateway's default level, silent job or not.
            logger.warning("Cron '%s' (%s): blocked by policy: %s", job.name, job.id, text)
        if job.silent and not awaiting_sign_in and not changed_script:
            # Silent jobs still execute and still count toward auto-pause;
            # only the user-facing surfaces are suppressed.
            return False
        # job.name is user-controlled and the reason can carry subprocess
        # output, so both are scrubbed once, ahead of either surface and
        # of either branch below.
        label = _scrubbed(job.name)
        if awaiting_sign_in:
            headline, kind = "Not run", "sign-in"
            # Names the job's own switch, so an agent asked why the job did not
            # run can turn the wait off for a job that needs no such sign-in.
            text = (
                f"{text}\nThis job waits for the sign-in (wait_for_host_sign_in: true). If "
                "it calls no tool that needs it, set wait_for_host_sign_in to false with "
                "cron_update, or turn off the wait on the job's row on the Schedule page."
            )
        elif denied and changed_script:
            headline, kind = "Blocked: its script changed after you approved it", "denied"
        elif denied:
            headline, kind = "Blocked by policy", "denied"
        elif uncounted:
            headline, kind = "Not run, no failure counted", "uncounted"
        else:
            headline, kind = "Run failed", "failed"
        if exit_code is not None and not denied:
            # Said once, here, so the fenced body is only what the command wrote.
            headline = f"Run failed with exit code {exit_code}"
        # Each kind hashes apart, so a policy denial or an uncounted refusal does
        # not read as a dup of a same-worded crash (and vice versa); so do exit codes.
        reason = text if exit_code is None else f"{exit_code}:{text}"
        fh = _result_hash(f"{kind}:{reason}")
        if once and fh == job.last_failure_hash:
            return False
        # The streak is the counter, floored at 1 as _failure_alert_due floors it:
        # a run its call site did not count (a policy denial, a run that never
        # started) is still one failure toward the threshold, never "failure 0 of N".
        streak = max(job.consecutive_failures, 1)
        # A held run waits for the person's sign-in, a removed install for their
        # restart, and a refused run stays refused until they change what refuses
        # it: a policy, or a one-time job itself, which is not tried again.
        waits = (
            awaiting_sign_in
            or denied
            or (job.failure_auth_expiry and not uncounted)
            or (job.refusal_cannot_clear and job.schedule.kind == "at")
        )
        if not _failure_alert_due(
            job, streak, denied=denied or awaiting_sign_in, uncounted=uncounted
        ):
            limit = job.alert_after_limit()
            if uncounted:
                logger.info(
                    "Cron '%s': not run, no failure counted, held below alert_after_failures",
                    job.name,
                )
            else:
                logger.info(
                    "Cron '%s': failure %d of %d held below alert_after_failures",
                    job.name,
                    streak,
                    limit,
                )
            try:
                if self.dashboard_state:
                    count = "no failure counted" if uncounted else f"failure {streak} of {limit}"
                    # An uncounted run brings the threshold no closer, so it names none.
                    held = "" if uncounted else f" (alert held until failure {limit})"
                    _no_sound_bell(
                        self.dashboard_state,
                        f"Cron: {label} ({count})",
                        f"{headline}{held}:\n{text}",
                        {"job_id": job.id, "failure_hash": fh},
                        waits=waits,
                    )
            except Exception:
                logger.debug(
                    "Dashboard notify failed in cron run-failure hold path",
                    exc_info=True,
                )
            _log_held_alert(job)
            return False
        slack = _sign_in_wait_slack(job) if awaiting_sign_in else 0.0
        if self._failure_alert_is_duplicate(job, fh, slack=slack):
            if awaiting_sign_in:
                # Still the same wait, and told: the window runs from this run on.
                job.last_failure_at = time.time()
                logger.info("Cron '%s': still waiting for the host sign-in; told already", job.name)
                return False
            logger.info("Cron '%s': duplicate failure alert suppressed (%s)", job.name, kind)
            # Same split the message path draws: the LOCAL bell still
            # records it (marked suppressed, so a user watching the feed
            # sees the job is still down), without a sound, and only the
            # Slack DM is withheld.
            try:
                if self.dashboard_state:
                    still = "Still not run" if uncounted else "Still failing"
                    _no_sound_bell(
                        self.dashboard_state,
                        f"Cron: {label} (repeat)",
                        f"{still} (suppressed — same reason):\n{text}",
                        {"job_id": job.id, "failure_hash": fh},
                    )
            except Exception:
                logger.debug(
                    "Dashboard notify failed in cron run-failure suppress path",
                    exc_info=True,
                )
            return False
        if awaiting_sign_in and not (live.snapshot() or self._cfg).cron.sign_in_notice:
            logger.info("Cron '%s': waiting for the host sign-in; notice turned off", job.name)
            self._advance_failure_dedup(job, fh, channel_delivered=False, slack_failed=False)
            _log_held_alert(job)
            return True
        try:
            if self.dashboard_state:
                from kiro_crew.dashboard.inbox_settle import JOB_WAITS_FIELD, JOB_WAITS_RUN

                note = "" if uncounted else _threshold_reached_note(job, streak)
                self.dashboard_state.notify(
                    "cron",
                    f"Cron: {label}{note}",
                    f"{headline}:\n{text}",
                    # A run that succeeds then ends the wait.
                    meta={
                        "job_id": job.id,
                        "failure_hash": fh,
                        **({JOB_WAITS_FIELD: JOB_WAITS_RUN} if waits else {}),
                    },
                    waits_on_person=waits,
                )
        except Exception:
            logger.debug("Dashboard notify failed in cron run-failure alert path", exc_info=True)
        # Name the machine for the same reason the message path does: a
        # laptop and a cloud desktop can both run Kiro Crew, and the
        # alert is the only place the user learns which one failed. Read
        # once, ahead of both delivery legs, so they cannot disagree.
        host = socket.gethostname().split(".")[0]
        # Slack PARSES entity markup and a fence can be closed early by
        # the reason's own backticks; `_slack_safe_fenced` is the one
        # spelling of that hardening. `label` and `text` are already
        # scrubbed above, and the transport leg redacts again at egress.
        safe_label = self._slack_safe_fenced(label)
        safe_text = self._slack_safe_fenced(text)
        msg = f"*Cron: {safe_label}* " f"_{headline} on {escape_mrkdwn(host)}_\n```{safe_text}```"
        msg, _ = redact_exfiltration_urls(msg)
        msg, _ = redact_credentials(msg)
        # Plain twin for a non-Slack transport: mrkdwn is not another
        # channel's dialect, so a shared string would show `&lt;` and
        # stray backticks there.
        plain = f"Cron: {label} — {headline} on {host}\n{text}"
        # A silent job gets here only waiting for the host sign-in, which is
        # told whatever ``silent`` says, so this leg is never suppressed here.
        channel_delivered, slack_delivered, slack_failed = await self._deliver_failure_alert(
            job,
            mrkdwn=msg,
            plain=plain,
            actor_key=f"cron:{job.id}",
            pin=pin,
        )
        self._advance_failure_dedup(
            job, fh, channel_delivered=channel_delivered, slack_failed=slack_failed
        )
        try:
            # Name every surface the alert actually left on, so the trail
            # does not read "none" for a run answered on Discord.
            surfaces = ["slack"] if slack_delivered else []
            if channel_delivered:
                # A pinned job's channel leg sent to its pin (a script run's, when
                # given), not its origin.
                sent_to = pin[0] if pin is not None else job.channel_type
                surfaces.append(sent_to or channel_namespace_of(job.session_key))
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_run_failure_alert",
                outcome="denied" if denied else "alerted",
                downstream_service=",".join(surfaces) or "none",
            )
        except Exception:
            logger.debug("SEL logging failed in cron run-failure alert path", exc_info=True)
        return True
    except Exception:
        logger.warning("Cron '%s': run-failure alert failed", job.name, exc_info=True)
        return False


async def _alert_cron_auto_paused(
    self: GatewayOrchestrator, job: CronJob, streak: int, reason: str
) -> None:
    """Tell the user *job* paused ITSELF and does not run again until resumed.

    A cron notice ``silent`` does not gate, as the one for a run waiting for the
    host sign-in is not (:func:`_alert_cron_failure`). ``silent`` suppresses a
    run's noise — results and per-run failure alerts — and this is not run noise: the
    job's schedule just ended, for every future run, until someone resumes it.
    A silent job is exactly the one whose owner heard none of the failures that
    led here, so this notice is the first and only word they get; without it
    the job reads as idle from the moment it stops, the state the failure
    ladder exists to prevent.

    *streak* and *reason* are the transition's own readings, passed rather
    than re-read: the notice is composed on the loop after a hand-off that can
    cross threads, and a resume plus a successful run in that window resets
    the live job's count and error — a notice reading them late would claim
    "0 consecutive failures".

    Fires once per transition by construction: it rides the audit's one
    spelling (``_audit_pause_change`` → ``announce_auto_pause``, state-gated),
    and every writer that lands a pause audits only a decision that changed.
    No dedup anchor moves here — the failure dedup belongs to the per-run
    alerts, and a once-per-transition notice has nothing to dedup. Never
    raises: it is scheduled from the model's bookkeeping, which an alert
    failure must not undo.
    """
    try:
        label = _scrubbed(job.name)
        detail = _scrubbed(reason, _CRON_FAILURE_DETAIL_CAP)
        # The loop-stall breaker pauses a job whose streak is 0: its pause is
        # not failure-driven, so claiming "0 consecutive failed runs" would be
        # the exact stale-count message the snapshot exists to prevent. The
        # cause then lives in the reason block alone.
        cause = f" after {streak} consecutive failed runs" if streak > 0 else ""
        cause_mrkdwn = f" after {streak} consecutive failures" if streak > 0 else ""
        text = (
            f"Paused itself{cause}. It does not run "
            f"again until you resume it: the Schedule page, `cron resume {job.id}` "
            f"in chat, or `kirocrew cron resume {job.id}`."
        )
        if detail:
            text += f"\nLast error: {detail}"
        try:
            if self.dashboard_state:
                from kiro_crew.dashboard.inbox_settle import JOB_WAITS_FIELD, JOB_WAITS_RESUME

                self.dashboard_state.notify(
                    "cron",
                    f"Cron: {label} paused itself",
                    # No mark: emoji are replaced with icons only where the web
                    # UI shows them, and the notification card does not map
                    # this one; the Slack and channel twins keep theirs.
                    text,
                    meta={"job_id": job.id, JOB_WAITS_FIELD: JOB_WAITS_RESUME},
                    waits_on_person=True,
                )
                # Awaited to disk, as the interrupted-run notice is: a pause
                # landed by stop()'s held-record flush is composed while the
                # gateway exits, and on a silent job the bell is the surface
                # the owner actually watches.
                persisted = self.dashboard_state.last_notification_persist
                if persisted is not None:
                    await persisted
        except Exception:
            logger.debug("Dashboard notify failed in cron auto-pause notice path", exc_info=True)
        host = socket.gethostname().split(".")[0]
        safe_label = self._slack_safe_fenced(label)
        # The reason is fenced, as the failure alert fences it — stray
        # backticks or markup in subprocess output must not swallow the
        # resume affordances. The instruction line is authored here, with
        # its own deliberate code spans, so it is not escaped.
        reason_block = f"\n```{self._slack_safe_fenced(detail)}```" if detail else ""
        msg = (
            f"⏰ *Cron: {safe_label}* ⏸ _Paused itself on {escape_mrkdwn(host)}"  # emoji-ok: the cron alert family's mark, matching the sibling alerts' feed
            f"{cause_mrkdwn} — it does not run again until "
            f"you resume it: the Schedule page, `cron resume {job.id}` in chat, "
            f"or `kirocrew cron resume {job.id}`._{reason_block}"
        )
        msg, _ = redact_exfiltration_urls(msg)
        msg, _ = redact_credentials(msg)
        plain = f"⏰ Cron: {label} ⏸ Paused itself on {host}\n{text}"  # emoji-ok: the cron alert family's mark, matching the sibling alerts' feed
        plain, _ = redact_exfiltration_urls(plain)
        plain, _ = redact_credentials(plain)
        # Deliberately not ``silent=job.silent``: see the docstring.
        channel_delivered, slack_delivered, _ = await self._deliver_failure_alert(
            job, mrkdwn=msg, plain=plain, actor_key=f"cron:{job.id}"
        )
        try:
            surfaces = ["slack"] if slack_delivered else []
            if channel_delivered:
                surfaces.append(job.channel_type or channel_namespace_of(job.session_key))
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_auto_pause_alert",
                outcome="alerted",
                downstream_service=",".join(surfaces) or "none",
            )
        except Exception:
            logger.debug("SEL logging failed in cron auto-pause notice path", exc_info=True)
    except Exception:
        logger.warning("Cron '%s': auto-pause notice failed", job.name, exc_info=True)


async def _alert_cron_interrupted(self: GatewayOrchestrator, job: CronJob, detail: str) -> None:
    """Tell the user a gateway stop or restart cut *job*'s run short.

    The cron service's interrupt notice (``CronService.set_interrupt_alert``):
    ``stop()`` cancels the run, the run is filed ``cancelled`` with *detail* (its
    interruption note), and nothing retries it, so a daily job skips that day. A
    cron-expression run keeps the previous run's ``last_run_ts``, so a gateway back
    within the minute that run was due finds the slot due again, and the note says so.
    The bell note comes first and is awaited until it is on disk, because the
    gateway exits right after; then the job's channel or Slack destination, by the
    failure alert's one-surface rule.

    Not a failure: nothing is counted and the failure dedup anchor does not move.
    ``job.silent`` gates every surface, as for a failure. Never raises.
    """
    try:
        if job.silent:
            return
        label = _scrubbed(job.name)
        text = f"{detail}."
        if job.schedule.kind != "at" and not job.enabled:
            # A paused job can still be run by hand; the scheduler skips it,
            # so no next scheduled time is coming.
            text += " The job is paused, so it does not run again until you resume it in Schedule."
        elif job.schedule.kind != "at":
            text += " The job runs again at its next scheduled time"
            if job.schedule.kind == "cron":
                text += ", or at once if Kiro Crew is back within the minute this run was due"
            text += "."
        try:
            if self.dashboard_state:
                self.dashboard_state.notify(
                    "cron", f"Cron: {label}", f"Stopped: {text}", meta={"job_id": job.id}
                )
                # notify() installs the append's future before it returns.
                persisted = self.dashboard_state.last_notification_persist
                if persisted is not None:
                    await persisted
        except Exception:
            logger.debug("Dashboard notify failed in cron interrupted-run path", exc_info=True)
        host = socket.gethostname().split(".")[0]
        msg = (
            f"*Cron: {self._slack_safe_fenced(label)}* "
            f"_Interrupted on {escape_mrkdwn(host)}_\n{escape_mrkdwn(text)}"
        )
        msg, _ = redact_exfiltration_urls(msg)
        msg, _ = redact_credentials(msg)
        plain = f"Cron: {label} — Interrupted on {host}\n{text}"
        await self._deliver_failure_alert(job, mrkdwn=msg, plain=plain, actor_key=f"cron:{job.id}")
    except Exception:
        logger.warning("Cron '%s': interrupted-run notice failed", job.name, exc_info=True)


async def _cron_single_failure(
    self: GatewayOrchestrator,
    job: CronJob,
    exc: Exception,
    session_key: str,
    _gate_counted: bool,
    _job_owns_failure: bool,
    _hand_over_streak: bool,
    *,
    _auth_expiry: bool = False,
    _rerun_exc: Exception | None = None,
) -> None:
    """Alert a failed cron agent run, or suppress a duplicate, and charge it.

    The one failure path of both agent arms, a single agent's run and an agent
    sequence's, called from the run's failure handler, which re-raises *exc* afterwards.
    Every await precedes the charge, so a cancellation mid-alert counts nothing.
    ``_auth_expiry`` (see ``_cron_auth_expiry``) is passed on to the charge, so
    the failure counts like any other but never auto-pauses the job, and to the
    alert threshold, which then reads ``alert_after_failures`` alone.
    ``_rerun_exc`` is the error the handler's one retry ended with, when it
    retried the turn after a reset and that failed too. The alert then opens with
    how the retry ended, whatever *exc*, the error that caused the retry, says.
    """
    # ── Failure dedup: suppress repeated identical crash notifications ──
    # A chain-exhaustion failure carries the fallback story on the
    # exception (llm_helpers.FALLBACK_STORY_ATTR); append it so the
    # alert names the whole walk, not just the last candidate's
    # error.
    # Redact over the FULL error text BEFORE any truncation — a cap
    # applied first can cut a credential at the boundary, leaving a
    # fragment the redaction regexes cannot match. The story is
    # redacted+capped centrally in fallback_story_of.
    _exc_text = f"{type(exc).__name__}: {exc}"
    _snf_text = str(exc)
    # What the retry did, when the alert opens with it rather than with a
    # sentence about the first attempt's error.
    _rerun_text = ""
    if _rerun_exc is not None:
        from kiro_crew.llm_helpers import (
            acp_error_needs_fresh_credentials,
            credential_give_up_text,
        )

        # What the retry did decides the sentence. A retry that ran a tool had
        # reconnected, so whatever ended it is named as its own failure. Before
        # any tool, a credential failure gets the provider's remedy and a lost
        # session means the reconnect failed. Any other retry failed for a
        # reason of its own.
        _rerun_ran_a_tool = acp_error_after_tool_activity(_rerun_exc)
        if not _rerun_ran_a_tool and acp_error_needs_fresh_credentials(_rerun_exc):
            _rerun_text = credential_give_up_text(_rerun_exc)
        elif not _rerun_ran_a_tool and acp_error_is_session_not_found(_rerun_exc):
            _exc_text = f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_exc_text}"
        else:
            _rerun_text = (
                "The run was retried and failed again: "
                f"{type(_rerun_exc).__name__}: {_rerun_exc}"
            )
    elif (
        acp_error_is_session_not_found(exc)
        and SESSION_NOT_FOUND_GIVE_UP_TEXT not in _snf_text
        and SESSION_NOT_FOUND_NOT_REPLAYED_TEXT not in _snf_text
        and _CRON_STEP_NOT_REPLAYED_TEXT not in _snf_text
        and _CRON_STEP_SESSION_IN_USE_TEXT not in _snf_text
    ):
        # Name the outcome, not just the backend's words: a lost session that
        # was not re-run, after a tool ran so its tools do not run twice, or
        # because no reconnect could start.
        _exc_text = (
            f"{SESSION_NOT_FOUND_NOT_REPLAYED_TEXT} {_exc_text}"
            if acp_error_after_tool_activity(exc)
            else f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_exc_text}"
        )
    _exc_text, _ = redact_exfiltration_urls(_exc_text)
    _exc_text, _ = redact_credentials(_exc_text)
    # Delivery detail: the budget trims the ERROR part to leave the
    # story room (a verbose backend error must not evict the walk),
    # floored at half the cap — an oversized story trims its own
    # tail past that point instead of evicting the error.
    exc_detail = append_fallback_story(_exc_text, exc, budget=_CRON_FAILURE_DETAIL_CAP)
    if _rerun_exc is not None and _rerun_text:
        # The retry's error ended the run, so it leads with its own walk right
        # after it, and the first attempt's error and walk follow: the cap
        # trims from that end.
        _rerun_text, _ = redact_exfiltration_urls(_rerun_text)
        _rerun_text, _ = redact_credentials(_rerun_text)
        _rerun_detail = append_fallback_story(
            _rerun_text, _rerun_exc, budget=_CRON_FAILURE_DETAIL_CAP
        )
        exc_detail = f"{_rerun_detail.rstrip('.')}. The first attempt failed with {exc_detail}"
        exc_detail = exc_detail[:_CRON_FAILURE_DETAIL_CAP]
        _exc_text = f"{_rerun_text.rstrip('.')}. The first attempt failed with {_exc_text}"
    # A run ``cancel()`` took is the user's stop, not a failure: it gets no tab
    # row, no alert and no charge (``cancel()`` leaves the failure count alone).
    # Any other run's tab gets how it ended, whatever the alert below holds back
    # (``silent``, a repeat); a run the reaper took says so, since the turn only
    # sees its runtime being killed.
    teardown = self.cron_svc.run_teardown(job.id) if self.cron_svc is not None else ""
    if teardown == "cancelled":
        return
    # A spent usage limit that names its reset holds the job until then, uncharged,
    # with one bell per window (the usage_limit_pause rule).
    from kiro_crew.usage_limit_cron_hold import hold_for_usage_limit
    from kiro_crew.usage_limit_pause import resolve_reset

    _limit_exc = _rerun_exc if _rerun_exc is not None else exc
    if not teardown:
        await resolve_reset(_limit_exc)  # a Kiro 402 names no reset: read usage first
    if not teardown and hold_for_usage_limit(job, _limit_exc, self.dashboard_state) is not None:
        return
    if self.dashboard_state is not None:
        ending = exc_detail
        if teardown == "reaped":
            ending = f"it ran past its time limit and was stopped ({exc_detail})"
        inject_cron_run_ending_to_dashboard(self.dashboard_state, job, ending)
    # Dedup hashes the STORY-FREE error text: the walk can differ
    # between two occurrences of the same backend error (a
    # candidate momentarily unadvertised changes `walked`; a
    # skipped walk has no story at all), and a hash keyed on it
    # would miss the duplicate and re-page the user.
    fh = _result_hash(_exc_text)
    # Kept separately from the suppression gate below: `is_dup` still
    # selects the "still failing" wording on an alert that DOES go out
    # because the reminder window has expired.
    is_dup = fh == job.last_failure_hash
    # The alert is composed before the charge lands, so it reads the count the
    # charge will leave: an exempted run must not claim a failure the counter
    # driving auto-pause never reached, and a hand-over run must not hide that
    # it is about to pause the job.
    _charges = _job_owns_failure and not _gate_counted
    streak = _streak_after_charge(job, _charges, _hand_over_streak)
    if not _failure_alert_due(job, streak, auth_expiry=_auth_expiry):
        # A held alert is still a failed run: charge it, as the dup branch does.
        if _charges:
            _charge_failure(job, _hand_over_streak, auth_expiry=_auth_expiry)
        limit = job.alert_after_limit()
        logger.info(
            "Cron '%s': failure %d of %d held below alert_after_failures",
            job.name,
            streak,
            limit,
        )
        try:
            if self.dashboard_state:
                title = f"Cron: {job.name} (failure {streak} of {limit})"
                title, _ = redact_exfiltration_urls(title)
                title, _ = redact_credentials(title)
                _no_sound_bell(
                    self.dashboard_state,
                    title,
                    f"Error: Job failed (alert held until failure {limit}):\n{exc_detail}",
                    {"job_id": job.id, "failure_hash": fh},
                    waits=_auth_expiry,
                )
        except Exception:
            logger.debug("Dashboard notify failed in cron failure hold path", exc_info=True)
        _log_held_alert(job)
        return
    if self._failure_alert_is_duplicate(job, fh):
        # record_failure() is the counter's sole owner: a suppressed
        # duplicate is still a failed run, so it must count toward
        # the auto-pause threshold like every other failure path —
        # unless the gate verdict already counted THIS run, in which
        # case counting again would pause on arithmetic rather than
        # on five distinct failures, or the failure belonged to a
        # shared runtime rather than to this job.
        if _charges:
            _charge_failure(job, _hand_over_streak, auth_expiry=_auth_expiry)
        if job.auto_paused:
            logger.warning(
                "Cron '%s' auto-paused after %d consecutive failures",
                job.name,
                job.consecutive_failures,
            )
        logger.info(
            "Cron '%s': duplicate failure #%d — suppressing Slack",
            job.name,
            job.consecutive_failures,
        )
        # Dashboard notify is best-effort — never mask the original
        # exception if notification itself fails.
        try:
            if self.dashboard_state and not job.silent:
                title = f"Cron: {job.name} (dup failure #{job.consecutive_failures})"
                title, _ = redact_exfiltration_urls(title)
                title, _ = redact_credentials(title)
                _no_sound_bell(
                    self.dashboard_state,
                    title,
                    f"Error: Job failed (suppressed — same error):\n{exc_detail}",
                    {"job_id": job.id, "failure_hash": fh},
                )
        except Exception:
            logger.debug("Dashboard notify failed in cron failure suppress path", exc_info=True)
        # SEL logging is best-effort — never mask the original
        # exception if audit logging itself fails.
        try:

            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_failure_dedup_suppress",
                outcome="suppressed",
                downstream_service="none",
            )
        except Exception:
            logger.debug(
                "SEL logging failed in cron failure suppress path",
                exc_info=True,
            )
        return
    # First failure (or fresh failure after reminder window) — alert.
    # Dashboard notify is best-effort — never mask the original
    # exception if notification itself fails.
    try:
        if self.dashboard_state and not job.silent:
            alert_title = f"Cron: {job.name}{_threshold_reached_note(job, streak)}"
            alert_title, _ = redact_exfiltration_urls(alert_title)
            alert_title, _ = redact_credentials(alert_title)
            from kiro_crew.dashboard.inbox_settle import JOB_WAITS_FIELD, JOB_WAITS_RUN

            # Carry the reason, as the suppressed-duplicate body above
            # does: the FIRST alert is the one the user actually reads.
            self.dashboard_state.notify(
                "cron",
                alert_title,
                f"Error: Job failed:\n{exc_detail}",
                meta={
                    "job_id": job.id,
                    "failure_hash": fh,
                    **({JOB_WAITS_FIELD: JOB_WAITS_RUN} if _auth_expiry else {}),
                },
                # Every run fails the same way until the person signs in again.
                waits_on_person=_auth_expiry,
            )
    except Exception:
        logger.debug("Dashboard notify failed in cron failure alert path", exc_info=True)
    # Include the machine hostname so multi-gateway setups (e.g. a
    # laptop + a cloud desktop both running Kiro Crew) can tell which
    # machine's session failed. This is framework-level: the failure DM
    # can fire before any prompt logic runs (e.g. a session-startup
    # credential failure), so the machine name must come from here,
    # not from inside the cron prompt.
    host = socket.gethostname().split(".")[0]
    # Slack PARSES entity markup here, and job.name is user-authored:
    # a job named `<!channel>` notifies the whole channel on failure.
    # Same sink and same source as the script/command alert, so it
    # goes through the one shared spelling of that hardening.
    safe_name = self._slack_safe_fenced(job.name)
    # Carry the reason here too. The dashboard body above and the
    # script/command DM both do, so leaving this one at "check logs"
    # made the DM the only failure surface that still withheld what
    # the caller already knows.
    safe_reason = self._slack_safe_fenced(exc_detail)
    if is_dup:
        fail_msg = (
            f"*Cron: {safe_name}* _Job still failing on {escape_mrkdwn(host)}"
            f" ({streak} consecutive failures)"
            f" — check logs._\n```{safe_reason}```"
        )
    else:
        fail_msg = (
            f"*Cron: {safe_name}* "
            f"_Job failed on {escape_mrkdwn(host)} — check logs._\n"
            f"```{safe_reason}```"
        )
    # Never trust interpolated content (job.name is user-controlled):
    # scrub exfiltration URLs + credentials before it reaches Slack,
    # mirroring the dashboard alert_title redaction above.
    fail_msg, _ = redact_exfiltration_urls(fail_msg)
    fail_msg, _ = redact_credentials(fail_msg)
    # Channel-neutral twin of ``fail_msg``: the same sentence with no
    # mrkdwn. Composed separately rather than reusing the escaped
    # form because Slack's markup is not another channel's dialect --
    # a fence and a ``&lt;`` would reach that reader literally -- and
    # separately from ``render_for_slack`` is how the success leg
    # composes its own channel string too.
    if is_dup:
        channel_fail_msg = (
            f"Cron: {job.name} — Job still failing on {host}"
            f" ({streak} consecutive failures)"
            f" — check logs.\n{exc_detail}"
        )
    else:
        channel_fail_msg = (
            f"Cron: {job.name} — Job failed on {host} — check logs.\n" f"{exc_detail}"
        )
    channel_fail_msg, _ = redact_exfiltration_urls(channel_fail_msg)
    channel_fail_msg, _ = redact_credentials(channel_fail_msg)
    # Silent jobs still execute but suppress notifications (UI bells
    # AND Slack DMs). The failure is still logged at warning level
    # and counted toward auto-pause above — we just skip
    # user-facing noise.
    # One spelling of the one-surface rule and both delivery legs,
    # shared with the script/command alert. `channel_fail_msg` rather
    # than `fail_msg` for the channel leg: that string is mrkdwn, no
    # other transport parses it, and the channel form also carries the
    # repeat-failure wording and both egress redaction passes.
    #
    # Placed before record_failure() deliberately: every await in this
    # handler must precede the counter, so a cancellation mid-alert
    # cannot leave the run counted twice.
    channel_delivered, slack_delivered, slack_failed = await self._deliver_failure_alert(
        job,
        mrkdwn=fail_msg,
        plain=channel_fail_msg,
        actor_key=session_key,
        silent=job.silent,
    )
    # record_failure() is the counter's sole owner: it continues an
    # accumulation another writer (gate verdict, timeout) already
    # built up instead of restarting at 1, and it is deliberately
    # NOT gated on the alert's Slack delivery above — the run
    # failed either way, and a job whose failure alerts also fail
    # must still reach the auto-pause threshold. It runs AFTER the
    # awaited Slack attempt so a timeout cancelling this handler
    # mid-alert cannot leave the run counted here AND again by the
    # timeout handler. For the same reason it defers when the gate
    # verdict already counted THIS run, or when the failure belonged
    # to a runtime this job was sharing rather than to the job.
    if _charges:
        _charge_failure(job, _hand_over_streak, auth_expiry=_auth_expiry)
    if job.auto_paused:
        logger.warning(
            "Cron '%s' auto-paused after %d consecutive failures",
            job.name,
            job.consecutive_failures,
        )
    # One spelling of the advance rule, shared with the
    # script/command alert: the anchor moves once the reason reached
    # someone, and only a REAL Slack exception holds it back.
    self._advance_failure_dedup(
        job, fh, channel_delivered=channel_delivered, slack_failed=slack_failed
    )
    # The SEL record takes `_advance_failure_dedup`'s condition, so a
    # Slack exception withholds the audit line as well as the anchor.
    # Whether the audit should be unconditional (the script/command
    # alert logs it either way) is a behaviour question, not a
    # consolidation one. Restating the condition is what makes that
    # gating visible.
    if channel_delivered or not slack_failed:
        # SEL logging is best-effort — never mask the original
        # exception if audit logging itself fails.
        try:
            # Name every surface the alert actually left on, so the
            # trail does not read "none" for a crash sent to Discord.
            surfaces = ["slack"] if slack_delivered else []
            if channel_delivered:
                # A pinned job's channel leg sent to its pin, not its origin.
                surfaces.append(job.channel_type or channel_namespace_of(job.session_key))
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_failure_alert",
                outcome="suppressed" if job.silent else "alerted",
                downstream_service=",".join(surfaces) or "none",
            )
        except Exception:
            logger.debug(
                "SEL logging failed in cron failure alert path",
                exc_info=True,
            )
