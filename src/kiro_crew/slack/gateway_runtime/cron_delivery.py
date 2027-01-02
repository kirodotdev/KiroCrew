"""Deliver an agent cron result to where the job belongs.

The duplicate and silent paths, the dashboard tab and bell, the channel the job was
scheduled from, and the Slack post with its uploads; the dedup anchor advances only
on a confirmed delivery, except that a silent run records its result hash.

Orchestrator fields read: ``dashboard_state``, ``sessions``, ``slack``.
Orchestrator fields written: none.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import time

    from kiro_crew.slack.gateway import (
        _SUCCESS_REMINDER_SECS,
        Any,
        CronJob,
        GatewayOrchestrator,
        LLMProvider,
        build_cron_ack_block,
        ensure_cron_slot,
        escape_mrkdwn,
        inject_cron_result_to_dashboard,
        logger,
        prefetch_cron_history,
        redact_credentials,
        redact_exfiltration_urls,
        render_for_slack,
        sel,
    )


async def _deliver_cron_agent_result(
    self: GatewayOrchestrator,
    job: CronJob,
    session_key: str,
    client: LLMProvider,
    result_text: str,
    rh: str,
    _ctx_reading: Any,
    _turn_stats: dict[str, Any] | None,
    *,
    mcp_report: dict[str, Any] | None = None,
    quiet_end: bool = False,
) -> str:
    """Deliver an agent cron result: dedup, silent, dashboard, channel, Slack.

    The result of a single-agent run, or of a multi-agent run's last agent, with
    *session_key* and *client* that agent's. On the single-agent path this runs
    inside the turn's ``try``, so a delivery error reaches the turn's failure
    handler as before. Returns the result the job stores.

    *mcp_report* is that session's MCP report payload, read while the session was
    live by a caller that delivers after its reset (a multi-agent run, whose last
    step resets its session first), since the reset clears the report. ``None``
    reads it from *client* here.

    *quiet_end* is the run's quiet end (``_cron_quiet_end``): it ended on
    ``nothing_to_do`` and wrote no reply, so it reports to no Bot thread. Every
    other leg delivers it as before.

    A run reported to its Bot's thread is delivered by that report: only a
    destination the job pinned still gets a post.
    """
    from kiro_crew.cron_service.execution import runs_once
    from kiro_crew.slack.retry import post_answer

    # No later run tells the person a one-shot's result, so its notes wait on them, as a
    # reminder does. A failed run only reports.
    last_word = runs_once(job) and job.last_status != "error"
    # One that is removed after such a run offers Done on them: an Acknowledge has no
    # later run to apply to. A failed one is kept.
    one_shot = {"one_shot": True} if job.delete_after_run and job.last_status != "error" else {}

    async def _report_to_bot(text: str) -> bool:
        # A crewmate's scheduled turn reaches that crewmate's thread as one of its
        # worker reports; a quiet end, or a cron that is no crewmate's, wakes nobody.
        # The session's own MCP report rides along, so the report names a server
        # of the crewmate's that this scheduled turn could not use.
        if not self.dashboard_state:
            return False
        from kiro_crew.dashboard.mate_thread_wakes import note_cron_result, provider_mcp_payload

        return await note_cron_result(
            self.dashboard_state,
            job,
            session_key,
            text,
            mcp_report=provider_mcp_payload(client) if mcp_report is None else mcp_report,
            quiet_end=quiet_end,
        )

    # Only a changed result reports; an identical one wakes nobody.
    reported = rh != job.last_posted_hash and await _report_to_bot(result_text)
    # A silent job posts nothing, so it has no repeat to hold back and no reminder to send.
    if rh == job.last_posted_hash and not job.silent:
        job.consecutive_dupes += 1
        # Time-based reminder: re-post after 24h so persistent identical
        # results don't go unnoticed indefinitely.
        if time.time() - job.last_posted_at >= _SUCCESS_REMINDER_SECS:
            # NB: consecutive_dupes is captured here before the reset
            # at the post-delivery state update further below.
            result_text = (
                f"Warning: Cron '{job.name}' has produced the same result"
                f" {job.consecutive_dupes} times in a row:\n\n{result_text}"
            )
            # The reminder goes where the result went: a crewmate's thread.
            reported = await _report_to_bot(result_text)
        else:
            logger.info(
                "Cron '%s': duplicate result #%d — suppressing delivery",
                job.name,
                job.consecutive_dupes,
            )
            if self.dashboard_state:
                redacted_for_dash, _ = redact_exfiltration_urls(result_text)
                redacted_for_dash, _ = redact_credentials(redacted_for_dash)
                title = f"Cron: {job.name} (dup #{job.consecutive_dupes})"
                title, _ = redact_exfiltration_urls(title)
                title, _ = redact_credentials(title)
                self.dashboard_state.notify(
                    "cron",
                    title,
                    redacted_for_dash,
                    meta={"job_id": job.id, "result_ts": job.last_result_ts},
                    waits_on_person=last_word,
                )

            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_dedup_suppress",
                outcome="suppressed",
                downstream_service="none",
            )
            # Still inject into dashboard slot even when Slack is suppressed
            if (
                self.dashboard_state
                and job.persistent_session
                and not job.hide_in_chat
                and self.dashboard_state.has_slot(f"cron-{job.id}")
            ):
                inject_cron_result_to_dashboard(
                    self.dashboard_state,
                    job,
                    result_text,
                    history=await prefetch_cron_history(self.dashboard_state, job.id),
                    context_reading=_ctx_reading,
                    turn_stats=_turn_stats,
                )
            return result_text

    if job.silent:
        logger.info("Cron job '%s' silent — suppressing auto-delivery", job.name)

        sel().log_tool_invocation(
            session_key=f"cron:{job.id}",
            tool_name="cron_silent_suppress",
            outcome="suppressed",
            downstream_service="none",
        )
        # Still inject into dashboard slot even when silent
        if (
            self.dashboard_state
            and job.persistent_session
            and not job.hide_in_chat
            and self.dashboard_state.has_slot(f"cron-{job.id}")
        ):
            inject_cron_result_to_dashboard(
                self.dashboard_state,
                job,
                result_text,
                history=await prefetch_cron_history(self.dashboard_state, job.id),
                context_reading=_ctx_reading,
                turn_stats=_turn_stats,
            )
        # Delivered nowhere, but the next run's changed-result check above reads
        # this hash. No post time goes with it: should the job stop being silent,
        # a repeat of this unposted result is posted as a reminder, never held back.
        # An early run of a one-time job leaves no hash (_record_cron_delivery).
        if not job.run_before_due:
            job.last_posted_hash = rh
            job.last_posted_at = 0.0
        return result_text

    # A crewmate reads its own scheduled turn's report and decides what to tell
    # its owner, so that report is the delivery: the scheduling conversation and
    # the owner's DM stand down, as after any confirmed delivery. A destination
    # the job pinned (``channel``, or ``channel_type`` with ``target_id``) still
    # gets its post, so a crewmate's job that should also post sets one. The
    # owner's DM is never a pinned destination's fallback here: the report
    # already reached the crewmate. A pinned destination advances the hash only
    # after its own delivery succeeds, so a failed post is retried next run.
    chat_pinned = bool(job.channel_type and job.target_id)
    if reported and not (job.channel or chat_pinned):
        self._record_cron_delivery(job, rh)
    if self.dashboard_state:
        # The line of a tab closed mid-run, whose folder and marks a re-mint restores.
        from kiro_crew.dashboard.cron_inject import stored_cron_line

        # Inject into slot BEFORE notification so has_slot() is true for notify_meta.
        # hide_in_chat=True keeps the cron out of the active session list — the
        # result still reaches Slack/bell below, and the run stays visible in the
        # History tab via the cron execution-history store (CronHistoryStore, written
        # unconditionally by the executor and surfaced at GET /api/crons/{id}/history).
        # NOTE: the cron:{id} dashboard conversation_log is written ONLY by
        # inject_cron_result_to_dashboard (gated off here for hidden crons), so it is
        # intentionally empty for a hidden cron — it exists solely to feed a dashboard
        # follow-up turn, which a no-slot cron never has. Do NOT rely on cron:{id} for
        # hidden-cron result persistence; get_history() is the source of truth.
        # This is the only slot *creator* site (get_or_create_slot); the dedup/silent
        # paths above only re-inject into an already-existing slot via has_slot(), so
        # they self-no-op when hide_in_chat is True.
        if job.persistent_session and not job.hide_in_chat:
            # A tab closed during the run is bound and its line restored first, as
            # at run start, so the injection below never publishes it before its
            # stored settings are read back. Best-effort: on failure the injection
            # binds it as before, and its saves still keep the stored values.
            try:
                await ensure_cron_slot(self.dashboard_state, job)
            except Exception:
                logger.warning(
                    "Cron '%s': tab bind before delivery failed", job.name, exc_info=True
                )
            inject_cron_result_to_dashboard(
                self.dashboard_state,
                job,
                result_text,
                history=await prefetch_cron_history(
                    self.dashboard_state, job.id, fresh=job.on_tab_close == "fresh"
                ),
                context_reading=_ctx_reading,
                turn_stats=_turn_stats,
                stored_line=await stored_cron_line(self.dashboard_state, job.id),
            )
        if job.target_session_key and not job.hide_in_chat:
            from kiro_crew.dashboard.cron_inject import post_result_to_target_session

            # Best-effort: the job's own tab and the bell still carry the result.
            try:
                if await post_result_to_target_session(self.dashboard_state, job, result_text):
                    # A note written or held durably reached the chat: a repeat
                    # result is then suppressed like any delivered one.
                    self._record_cron_delivery(job, rh)
            except Exception:
                logger.warning(
                    "Cron '%s': posting into the target chat failed", job.name, exc_info=True
                )
        run_tab = ""
        if job.new_chat_per_run and not job.persistent_session and not job.hide_in_chat:
            # The run's own tab, on the run's own session (``new_chat_per_run``).
            from kiro_crew.dashboard.cron_inject import cron_tab_name

            # A tab is a chat the reader keeps, so the run transcript is re-tagged
            # out of run_residue's prune BEFORE the tab is published. A failed
            # write withholds the tab: the notification still carries the result.
            # shortcut: an app holding the tab name keeps the re-tagged transcript
            # unpruned; untag it if that case is ever seen.
            log = self.dashboard_state.conversation_log
            try:
                if log is not None:
                    await asyncio.to_thread(log.update_metadata, session_key, {"cron_run": "tab"})
            except Exception:
                from kiro_crew.terminal_safe import safe_terminal_line

                # The name is agent-authored: one line, no controls, in the log.
                logger.warning(
                    "Cron '%s': could not keep run transcript %s; no tab opened",
                    safe_terminal_line(job.name),
                    session_key,
                    exc_info=True,
                )
            else:
                inject_cron_result_to_dashboard(
                    self.dashboard_state,
                    job,
                    result_text,
                    history=await prefetch_cron_history(self.dashboard_state, job.id, session_key),
                    context_reading=_ctx_reading,
                    turn_stats=_turn_stats,
                    session_key=session_key,
                )
            if self.dashboard_state.has_slot(cron_tab_name(session_key)):
                run_tab = cron_tab_name(session_key)
        redacted_for_dash, _ = redact_exfiltration_urls(result_text)
        redacted_for_dash, _ = redact_credentials(redacted_for_dash)
        safe_name, _ = redact_exfiltration_urls(job.name)
        safe_name, _ = redact_credentials(safe_name)
        notify_meta: dict[str, str | float | bool] = {"job_id": job.id, **one_shot}
        # `result_ts` names the stored result this note carries, so the dashboard
        # can tell whether the job's current `last_result` is still that one. A
        # 24h repeat reminder carries a rewritten text, so it names none.
        if result_text == job.last_result:
            notify_meta["result_ts"] = job.last_result_ts
        # Gate the slot linkage on not hide_in_chat for parity with the
        # three inject sites above. Without this, a job flipped to
        # hide_in_chat=True that still owns an older cron-{id} slot would
        # keep emitting meta.slot (has_slot stays True) → the notification
        # CTA shows "Continue session" pointing at a slot that has
        # stopped receiving results. Gating here forces the no-slot "View last
        # result" CTA, which lazily rebuilds from CronHistoryStore.
        if (
            job.persistent_session
            and not job.hide_in_chat
            and self.dashboard_state.has_slot(f"cron-{job.id}")
        ):
            notify_meta["slot"] = f"cron-{job.id}"
        elif run_tab:
            notify_meta["slot"] = run_tab
        self.dashboard_state.notify(
            "cron",
            f"Cron: {safe_name}",
            redacted_for_dash,
            meta=notify_meta,
            waits_on_person=last_word,
        )
    # The job's own caption replaces the default one on both chat legs ("" = none).
    caption = job.header if isinstance(job.header, str) else None
    # A job belongs to ONE surface: the conversation that scheduled
    # it. Delivering to both would notify an operator twice for one
    # run, which is how notifications become noise people stop
    # reading. So the channel leg is attempted FIRST and Slack stands
    # down only on a CONFIRMED delivery: a predicate saying a channel
    # *would* take it is not the same claim, and standing Slack down
    # on that loses the result outright when the channel send is
    # refused by governance or fails on the wire. An explicit
    # `job.channel` is a destination the user pinned, so it wins over
    # both. Every job that exists today has no channel origin, so
    # this is inert for current installs.
    channel_delivered = False
    if not job.channel and (not reported or chat_pinned):
        channel_caption = f"Cron: {job.name}" if caption is None else caption
        try:
            channel_delivered = await self._deliver_cron_to_channel(
                job.session_key,
                f"{channel_caption}\n\n{result_text}" if channel_caption else result_text,
                actor_key=session_key,
                pin=(job.channel_type, job.target_id),
                markdown=True,
            )
        except Exception:
            # The job SUCCEEDED. Letting a delivery error reach the
            # outer handler would record a failure and march the job
            # toward auto-pause on a messaging fault. Slack still
            # runs below, because nothing was delivered here.
            logger.error(
                "Cron job '%s': channel delivery failed (job succeeded)",
                job.name,
                exc_info=True,
            )
    if channel_delivered:
        # Same dedup contract as the Slack leg: the hash advances
        # once the result reached someone. Without this a Slack-less
        # install never advances it, so the suppression branch can
        # never fire and an unchanged result is re-delivered forever.
        self._record_cron_delivery(job, rh)
        # No reply-anchor write to mirror the Slack branch's
        # set_thread/set_channel below, deliberately. Those two record
        # where a Slack cron post LANDED so a later subagent completion
        # under ``cron:{id}`` can be threaded onto it; the channel leg
        # learns nothing equivalent at send time -- its conversation was
        # already resolved FROM the creating session's own durable
        # origin/mirror link, which every later delivery re-reads.
        # Routing a cron's subagent completions back to the creating
        # channel needs a ``cron:{id}`` -> creating-key edge instead,
        # which is its own change; half of it here would look like
        # parity without being it.
    if self.slack and not channel_delivered and (not reported or job.channel):
        try:
            # Retry only open_dm (transient Slack API errors).
            # Delivery (post_blocks/post_message) is sent again only after a 429,
            # which posted nothing; any other failure is NOT retried, to avoid
            # duplicates.
            channel = job.channel
            dm_user = self._cron_dm_user(job)
            if not channel and dm_user:
                channel = await self._open_dm_with_retry(dm_user, job.name)
            if channel:
                # ── Extract embedded local images and upload them
                # natively (mirror the chat renderer's on_done seal).
                # The cron delivery path posts text only; without
                # this an inline ![alt](/abs/path.png) in the reply
                # ships as literal Markdown and Slack shows nothing.
                # within_root is the cron session's resolved cwd
                # (client.cwd — the agent's workspace), which bounds
                # extraction to files the session may read.
                # extract_outbound_with_audit is the SAME admission
                # seal the renderer uses: it writes the mandatory SEL
                # record for both admitted and refused files and folds
                # any refusal note into the text, so a cron's file
                # egress leaves the same audit trail as a chat reply.
                #
                # ``_cron_body`` is a SEPARATE Slack-only local: the
                # extraction strips the local path and may fold in a
                # refusal note, neither of which belongs in the value
                # the callback RETURNS. That return value is the job's
                # stored result and feeds the next run's "[Previous
                # run result]" prompt, so ``result_text`` is left
                # untouched and only the delivered body is rewritten.
                _cron_upload_files: list = []
                _cron_root = getattr(client, "cwd", "") or ""
                _cron_body = result_text
                if _cron_root:
                    from kiro_crew.slack.files import (
                        extract_outbound_with_audit,
                    )

                    _cron_body, _cron_files, _ = await extract_outbound_with_audit(
                        result_text,
                        within_root=_cron_root,
                        audit_caller=session_key or channel or "cron",
                    )
                    _cron_upload_files = list(_cron_files)
                # The caption is redacted-but-not-converted by
                # render_for_slack's header= seam, which also charges
                # it against the limit. Doing it there rather than
                # here is the point: a cron name is LLM-authored (the
                # agent can create crons via cron_add), and the
                # hand-rolled version of this had already forgotten to
                # redact it once.
                #
                # A table here stays bullets, on purpose, unlike an
                # uncaptioned reply (post_reply_text): the mrkdwn caption
                # and the ack button share the first part's section.
                #
                # The name goes through the Slack display sink (control-tag
                # strip, credential mask, ``@`` defang) and is escaped last: a
                # credential pattern matches ``<`` and ``>``, never their
                # entities. A ``password=<value>`` ending the name reads as a
                # placeholder alone, and the caption's closing ``*`` is what
                # lets the mask read it as a value, so the raw caption is masked
                # too. That pass may drop the caption's markup or take its
                # closing ``*`` along, so its text is used only when it masks
                # more than the name-alone pass: with every ``[REDACTED: ...]``
                # tag and every ``*``, ``_``, ``~`` and backtick taken out, it
                # differs from the name-alone text taken out the same way. The
                # bold is then rebuilt around it. A control-tag line counts
                # only at the end of the text, so the name loses it before the
                # caption wraps it.
                import re

                from kiro_crew.constants import strip_control_comments
                from kiro_crew.messaging.display_safety import redact_for_display
                from kiro_crew.messaging.renderer import display_safe_for
                from kiro_crew.platform.context import redact_via_context
                from kiro_crew.slack.transport import SLACK_CAPABILITIES

                shown_name = display_safe_for(
                    job.name, SLACK_CAPABILITIES, redactor=redact_via_context
                )
                masked_name, _ = redact_for_display(
                    strip_control_comments(job.name), redact_via_context
                )
                wrapped = display_safe_for(
                    f"⏰ *Cron: {masked_name}*\n\n",
                    SLACK_CAPABILITIES,
                    redactor=redact_via_context,
                ).removesuffix("\n\n")
                bold = wrapped.startswith("⏰ *Cron: ")
                inner = wrapped.removeprefix("⏰ *Cron: " if bold else "⏰ Cron: ")
                bare = re.compile(r"\[REDACTED: [^\]]*\]|[*_~`]")
                if bare.sub("", inner) != bare.sub("", shown_name):
                    shown_name = inner.removesuffix("*") if bold else inner
                default_header = f"⏰ *Cron: {escape_mrkdwn(shown_name)}*\n\n"
                if caption is None:
                    slack_header = default_header
                else:
                    slack_header = f"{caption}\n\n" if caption else ""
                # With no caption, a result that was only images has no text
                # left, so the default caption gives the ack button its message.
                parts = render_for_slack(
                    _cron_body, limit=_CRON_MSG_LIMIT, header=slack_header
                ) or render_for_slack(_cron_body, limit=_CRON_MSG_LIMIT, header=default_header)
                # First part as Block Kit message with ack button
                blocks: list[dict] = [
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": parts[0]},
                    },
                ] + build_cron_ack_block(job.id)
                slack = self.slack
                parent_ts = await post_answer(
                    lambda: slack.post_blocks(channel, blocks, parts[0], job.thread_ts)
                )
                thread_root = job.thread_ts or parent_ts
                # Store the thread so subagents can route replies here
                # -- but CLAIM the thread for inbound routing only when
                # the cron POSTED it itself (no ``job.thread_ts``, so
                # ``thread_root`` is this run's own ``parent_ts``).
                #
                # ``set_thread`` -> ``set_slack_link("cron:<id>", ts)``
                # is a NON-self-derived claim (``cron:`` is not in
                # ``CHANNEL_SESSION_NAMESPACES``), so it EVICTS whatever
                # else owns ``ts`` in ``_thread_to_session``. For an
                # inherited/explicit ``job.thread_ts`` -- a human's own
                # Slack thread, keyed ``slack:<ts>`` -- that eviction is
                # permanent: the self-link that would restore the owner
                # (``transport_dispatch.py``) only fires on an UNCLAIMED
                # thread, so the human's next message in their own thread
                # would run in ``cron:<id>`` forever. A cron must never
                # take over a thread it did not create. The channel bind
                # is harmless (``set_channel`` writes an empty ``ts`` for
                # an unclaimed cron, which never evicts) and overflow
                # parts below still thread under ``thread_root``.
                if thread_root and self.sessions:
                    if not job.thread_ts:
                        await self.sessions.set_thread(session_key, thread_root)
                    else:
                        # An inherited/explicit ``job.thread_ts`` must
                        # not be stored as ``cron:<id>``'s anchor (the
                        # claim above evicts the human owner), and any
                        # anchor a prior top-level run left is cleared
                        # to empty so ``set_channel`` keeps it empty
                        # and the readers resolve the job's own
                        # ``thread_ts`` through ``_cron_outbound_thread``
                        # instead of a stale ts. ``set_thread(key, "")``
                        # is an empty, unindexed anchor and evicts no
                        # owner.
                        await self.sessions.set_thread(session_key, "")
                    await self.sessions.set_channel(session_key, channel)
                # Overflow parts as threaded follow-up messages
                for part in parts[1:]:
                    await post_answer(lambda: slack.post_message(channel, part, thread_root))
                # Upload any extracted local images natively into the
                # same thread (bytes travel, not the path — every gate
                # in outbound_files was already applied). The reporting
                # variant posts a redacted note into the thread for any
                # upload Slack refuses, so a failed upload is never a
                # silent loss (the image markup is already stripped).
                if _cron_upload_files:
                    from kiro_crew.slack.files import (
                        upload_outbound_files_reporting,
                    )

                    await upload_outbound_files_reporting(
                        self.slack,
                        channel,
                        thread_root or "",
                        _cron_upload_files,
                    )
                # Dedup state: only advance after confirmed delivery.
                self._record_cron_delivery(job, rh)
            else:
                logger.warning("Cron '%s': no channel resolved, skipping notification", job.name)
        except Exception as slack_exc:
            logger.error(
                "Cron job '%s': Slack delivery failed (job succeeded)",
                job.name,
                exc_info=True,
            )
            if self.dashboard_state:
                exc_msg, _ = redact_exfiltration_urls(str(slack_exc))
                exc_msg, _ = redact_credentials(exc_msg)
                self.dashboard_state.notify(
                    "cron",
                    f"Cron: {job.name}",
                    f"Warning: Job completed but Slack delivery failed: {exc_msg}",
                    meta={"job_id": job.id, **one_shot},
                    waits_on_person=last_word,
                )
    return result_text


async def _deliver_cron_reminder(self: GatewayOrchestrator, job: CronJob) -> str:
    """Deliver a ``notify_only`` job's message as written: no agent turn, no tool.

    The dashboard bell, then the channel the job was scheduled from, else Slack
    (the job's channel or its owner's DM), the same legs an agent result takes.
    The run is a success only once a leg delivered: a Slack send that fails with
    no channel leg delivered, or no leg at all, records a failed run, so a
    one-shot reminder is kept for its retry instead of consumed unseen.
    """
    from kiro_crew.slack.retry import post_answer

    text, _ = redact_exfiltration_urls(job.message)
    text, _ = redact_credentials(text)
    job.set_run_result(text)

    def _record(error: str) -> str:
        # A success, or a failure named by *error*; the text either way.
        if error:
            job.last_status = "error"
            job.last_error = error
            job.record_failure()
        else:
            job.last_status = "ok"
            job.last_error = ""
            job.record_success()
        sel().log_tool_invocation(
            session_key=f"cron:{job.id}",
            tool_name="cron_reminder_deliver",
            tool_kind="cron_message",
            outcome="error" if error else "ok",
            downstream_service="none",
        )
        return text

    if job.silent or not text.strip():
        return _record("")
    bell = False
    if self.dashboard_state:
        title, _ = redact_exfiltration_urls(f"Reminder: {job.name}")
        title, _ = redact_credentials(title)
        # A one-time reminder is not run again, so its note offers Done. The note is
        # the reminder delivered, so it keeps Done when a failed Slack send below
        # fails the run.
        meta: dict[str, str | bool] = {"job_id": job.id}
        if job.delete_after_run:
            meta["one_shot"] = True
        # A reminder is what the person asked to be told, one-time or recurring.
        self.dashboard_state.notify("cron", title, text, meta=meta, waits_on_person=True)
        bell = True
    delivered = False
    if not job.channel:
        try:
            delivered = await self._deliver_cron_to_channel(
                job.session_key,
                f"Reminder: {job.name}\n\n{text}",
                actor_key=f"cron:{job.id}",
                pin=(job.channel_type, job.target_id),
            )
        except Exception:
            logger.error("Cron reminder '%s': channel delivery failed", job.name, exc_info=True)
    slack_failed = False
    if self.slack and not delivered:
        try:
            channel = job.channel
            dm_user = self._cron_dm_user(job)
            if not channel and dm_user:
                channel = await self._open_dm_with_retry(dm_user, job.name)
            if channel:
                # A table stays bullets here too: the mrkdwn caption leads the post.
                # The name is shown as the result caption shows it.
                import re

                from kiro_crew.constants import strip_control_comments
                from kiro_crew.messaging.display_safety import redact_for_display
                from kiro_crew.messaging.renderer import display_safe_for
                from kiro_crew.platform.context import redact_via_context
                from kiro_crew.slack.transport import SLACK_CAPABILITIES

                shown_name = display_safe_for(
                    job.name, SLACK_CAPABILITIES, redactor=redact_via_context
                )
                masked_name, _ = redact_for_display(
                    strip_control_comments(job.name), redact_via_context
                )
                wrapped = display_safe_for(
                    f"⏰ *Reminder: {masked_name}*\n\n",
                    SLACK_CAPABILITIES,
                    redactor=redact_via_context,
                ).removesuffix("\n\n")
                bold = wrapped.startswith("⏰ *Reminder: ")
                inner = wrapped.removeprefix("⏰ *Reminder: " if bold else "⏰ Reminder: ")
                bare = re.compile(r"\[REDACTED: [^\]]*\]|[*_~`]")
                if bare.sub("", inner) != bare.sub("", shown_name):
                    shown_name = inner.removesuffix("*") if bold else inner
                header = f"⏰ *Reminder: {escape_mrkdwn(shown_name)}*\n\n"
                parts = render_for_slack(text, limit=_CRON_MSG_LIMIT, header=header)
                slack = self.slack
                root = await post_answer(
                    lambda: slack.post_message(channel, parts[0], job.thread_ts)
                )
                for part in parts[1:]:
                    await post_answer(
                        lambda: slack.post_message(channel, part, job.thread_ts or root)
                    )
                delivered = True
        except Exception:
            slack_failed = True
            logger.error("Cron reminder '%s': Slack delivery failed", job.name, exc_info=True)
    if delivered or (bell and not slack_failed):
        return _record("")
    return _record("reminder was not delivered")


# Slack Block Kit section.text hard limit is 3000 chars.
# We split cron output at this boundary so each chunk fits in a section block.
_CRON_MSG_LIMIT = 3000
