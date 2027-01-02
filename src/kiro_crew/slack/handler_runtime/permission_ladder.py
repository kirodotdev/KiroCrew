"""How a native Slack turn answers a tool call and a permission request.

``_screen_tool_call`` warns and audits a call the provider is already running.
``_answer_permission_request`` is the enforcing ladder: the hook verdict's deny, the
agent spec's own PreToolUse hooks (``channel_spec_hooks``), the hook verdict's
auto-approve, the ``auto_approve_subagent_spawn`` rung (``_should_auto_approve_spawn``),
the approval mode, per-session Trust and owner YOLO, then the interactive prompt
(``_request_approval``) whose click ``handle_interaction`` answers. Every
``approve_tool`` and ``reject_tool`` call of the native path is in this module, with
the steer that tells the model a host refusal was not the person's
(``_steer_host_deny``) and the fallback reject that keeps a request from being
stranded (``_reject_orphaned_tool``).

Reads off the ``_SlackTurn``: the routed session and agent, the approval mode, the hook
set and the turn's status controller, task and answer stream.

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        _ACTION_APPROVE,
        _ACTION_REJECT,
        _ACTION_TRUST,
        _ACTION_TRUST_OWN,
        _APPROVAL_TIMEOUT,
        _OUTCOME_APPROVED,
        _OUTCOME_REJECTED,
        _STEER_NOTICE_BOUND_SECS,
        APPROVAL_AUTO,
        DENY_CAUSE_APPROVAL_TIMEOUT,
        DENY_CAUSE_POLICY,
        TOOL_ALLOW,
        TOOL_AUTO_APPROVE,
        TOOL_DENY,
        LLMEvent,
        LLMProvider,
        SessionManager,
        SlackClientOps,
        Stats,
        ToolHookResult,
        _build_approval_blocks,
        _grant_late_trust,
        _linked_approvals,
        _orphan_rejects,
        _pending_approvals,
        _PendingApproval,
        _resolve_linked_click,
        _safe_update,
        _SlackTurn,
        add_trusted_session,
        capabilities_of,
        event_is_spawn_run,
        grant_own_trust,
        hook_gate_busy,
        hook_gate_kwargs,
        host_reject_kwargs,
        is_allowed_user,
        is_session_trusted,
        is_shared_listed,
        is_shared_user,
        is_yolo_mode,
        logger,
        name_grant,
        redact_credentials,
        redact_exfiltration_urls,
        run_in_tool_gate_pool,
        sel,
        spec_pre_tool_refusal,
        spec_turn,
        steer_refusal_notice,
        tool_approval_timeout_secs,
        trust_permitted,
    )


def _yolo_for(turn: Any, session_key: str) -> bool:
    """A live YOLO for this turn: the gateway's, or its channel's own (``/yolo on``
    there while YOLO is per chat), read per request so a lapse stops it mid-turn."""
    from kiro_crew.dashboard import chat_yolo

    if is_yolo_mode():
        return True
    try:
        sessions = turn.sessions
    except (AttributeError, UnboundLocalError):
        return False
    return chat_yolo.slack_channel_live(sessions, session_key)


def _batch_refusal_outcome(client, request_id):
    """``(outcome, metadata)`` for a Slack SEL row when ``approve_tool`` answered
    ``False``: the batch write guard's own labels when it refused this request
    (``client.take_batch_refusal``, taken once), the transport-floor label
    otherwise. ``client`` may be ``None`` (no transport to ask)."""
    from kiro_crew import agent_sdk

    return agent_sdk.batch_guard_refusal_outcome(
        agent_sdk.take_batch_guard_refusal(client, request_id)
    )


def _should_auto_approve_spawn(context_builder, event) -> bool:
    """Check if a spawn_run tool call should be auto-approved.

    Takes the PERMISSION EVENT, not the title: the title is model-authored
    (a shell command's title can be forged to ``spawn_run``), so the check
    keys on ``event_is_spawn_run``'s canonical identity.
    """
    return bool(
        context_builder
        and context_builder.hooks
        and context_builder.hooks.auto_approve_subagent_spawn
        and event_is_spawn_run(event)
    )


async def _screen_tool_call(turn: _SlackTurn, event: LLMEvent) -> None:
    """Screen and audit a tool call the provider is already running.

    ``_run_turn``'s ``EVENT_TOOL_CALL`` branch: the hook check here can only warn,
    because the call is informational and the tool is already executing.
    """
    context_builder = turn.context_builder
    session_key = turn.session_key
    _agent = turn._agent
    answer = turn.answer
    answer.tool_gap = True
    # Check tool hooks. NOTE: EVENT_TOOL_CALL is informational —
    # the tool has already been auto-approved by the provider and
    # is executing; this branch cannot reject_tool(). The real
    # enforceable gate is EVENT_PERMISSION_REQUEST below. So we do
    # NOT arm deny-by-default here (is_shell omitted): a shell tool
    # with an unrecoverable command would otherwise render a
    # misleading "blocked" message while the tool actually runs.
    # For the same reason this site deliberately does NOT use
    # ``hook_gate_kwargs`` (the shared extraction every enforcing
    # permission-request site threads): the params/diff-path tiers
    # it would arm can also deny a call that is already executing,
    # and this warning must never claim to have blocked one. The
    # structural test in test_hooks.py names this site as the one
    # informational exception. A genuine deny-list / sensitive-path
    # match still surfaces a (best-effort, non-enforcing) warning +
    # audit.
    if context_builder:
        tool_result = await run_in_tool_gate_pool(
            context_builder.hooks.on_tool_call,
            event.title,
            # Unjudged, so nothing to warn about: this site only
            # warns on a deny and cannot stop the running tool.
            on_queue_timeout=lambda _waited: ToolHookResult(action=TOOL_ALLOW),
            session_key=session_key,
            agent=_agent or "",
            command=event.shell_command,
            mcp_server_name=event.mcp_server_name,
            mcp_tool_name=event.tool_name,
            mcp_identity_trusted=event.mcp_identity_trusted,
        )
        if tool_result.action == TOOL_DENY:
            # event.title is LLM-authored (select_tool_title prefers
            # the model's description) — never post it to Slack raw.
            _flagged_title, _ = redact_exfiltration_urls(event.title)
            _flagged_title, _ = redact_credentials(_flagged_title)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=event.title,
                tool_kind=event.tool_kind,
                outcome="flagged_unenforceable",
                error="hook_deny",
                metadata={"rule_id": tool_result.tier} if tool_result.tier else None,
            )
            await answer.on_notice(
                f"\n⚠️ _Tool `{_flagged_title}` flagged by security "
                f"hooks (already executing; cannot be stopped here)._"
            )
            return

    sel().log_tool_invocation(
        session_key=session_key,
        source="slack",
        tool_name=event.title,
        tool_kind=event.tool_kind,
        outcome="invoked",
    )
    await answer.on_tool_call(event)


async def _answer_permission_request(
    turn: _SlackTurn, client: LLMProvider, event: LLMEvent
) -> bool:
    """Answer one permission request: True when the person rejected it.

    ``_run_turn``'s ``EVENT_PERMISSION_REQUEST`` branch, the enforcing gate, in its
    order: a refusal steered and rejected (the hook verdict's deny, then the agent
    spec's own PreToolUse hooks where Crew runs them), the hook verdict's auto-approve
    by name, the ``auto_approve_subagent_spawn`` rung, the approval mode, Trust and
    YOLO, then the interactive prompt. A rejected prompt ends the stream (``True``).
    A background job's end turn runs the same order with no prompt (``slack.wake_turns``).
    """
    slack = turn.slack
    channel = turn.channel
    reply_ts = turn.reply_ts
    approval_mode = turn.approval_mode
    context_builder = turn.context_builder
    session_key = turn.session_key
    _agent = turn._agent
    answer = turn.answer
    task = turn.task
    from kiro_crew.agent_sdk.background_tasks import provider_wake_request
    from kiro_crew.slack import wake_turns

    # A turn a background job's end started, also each ask of one a typed prompt reads
    # because its drain took that turn over. In a thread whose jobs are the owner's own it
    # runs the ladder below as the owner's message does, up to the prompt: no message
    # opened it, so nobody is asked. Any other one is refused here (``slack.wake_turns``).
    _wake_ask = getattr(turn, "_wake", False) is True or provider_wake_request(
        client, event.request_id, session_key
    )
    if _wake_ask and not await asyncio.to_thread(
        wake_turns.follows_thread_settings, client, session_key
    ):
        return await wake_turns.deny_unopened_approval(turn, client, event)
    from kiro_crew import mate_held_rules, person_ask

    # A moved Bot's limit its worker could not carry exactly (``mate_held_rules``),
    # or a call no rule may approve (``person_ask``): only YOLO answers the first, and a
    # mode the AWS and plan ones (``held_past_trust``); else it reaches the prompt.
    _limits = await asyncio.to_thread(
        mate_held_rules.held_for, event, session_key=session_key, agent=_agent or ""
    )
    if _yolo_for(turn, session_key):
        _limits = mate_held_rules.past_yolo(_limits)
    _held = list(_limits) + await person_ask.held_phrases(
        event, soft_confirm=not _yolo_for(turn, session_key)
    )
    # The security gate's verdict first, then the agent spec's own PreToolUse hooks
    # where Crew runs them (``channel_spec_hooks``): a refusal from either outranks
    # every approval below, the gate's own auto-approve included.
    tool_result = None
    if context_builder:
        from kiro_crew.hooks import approver_present
        from kiro_crew.wrapper_chain import effective_agent

        # Every request but a job-end turn's can reach the Slack approval prompt below.
        with approver_present(not _wake_ask):
            tool_result = await run_in_tool_gate_pool(
                context_builder.hooks.on_tool_call,
                event.title,
                on_queue_timeout=hook_gate_busy,
                session_key=session_key,
                agent=_agent or "",
                # The agent that serves the thread, so a bound grant's launch is checked.
                served_agent=effective_agent(client),
                **hook_gate_kwargs(event),
            )
    _deny_reason: str | None = None
    _deny_error = "hook_deny"
    _deny_meta: dict[str, str] | None = None
    if tool_result is not None and tool_result.action == TOOL_DENY:
        _deny_reason = tool_result.reason
        _deny_meta = {"rule_id": tool_result.tier} if tool_result.tier else None
    elif capabilities_of(client).crew_fires_spec_hooks:
        _spec = await spec_turn(client, turn.spec_agent or "")
        _deny_reason = await spec_pre_tool_refusal(_spec, client, event, session_key)
        _deny_error = "spec_hook"
    if _deny_reason is not None:
        # Audit FIRST, then steer, then reject: the steer and
        # the reject both await the ACP pipe, and a backend that
        # stops reading stdin cancels this coroutine at the
        # turn deadline -- an SEL row sequenced after them
        # never runs (the chat runner's audit-first rule).
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="denied",
            request_id=event.request_id,
            error=_deny_error,
            metadata=_deny_meta,
        )
        # A hook deny is a HOST verdict on the call, not the
        # person's: tell the model so in-band before the reject
        # hands it kiro-cli's "User denied tool execution", and send
        # Crew's own reason with the reject where the request takes one.
        reject_kwargs = host_reject_kwargs(event, _deny_reason)
        await _steer_host_deny(
            client,
            event,
            _deny_reason,
            cause=DENY_CAUSE_POLICY,
            audited=True,
            reason_sent=bool(reject_kwargs),
        )
        await client.reject_tool(event.request_id, **reject_kwargs)
        Stats().inc_tool_denial()
        # event.title is LLM-authored — redact before posting.
        _blocked_title, _ = redact_exfiltration_urls(event.title)
        _blocked_title, _ = redact_credentials(_blocked_title)
        await answer.on_notice(f"\n🚫 _Tool `{_blocked_title}` blocked by hooks._")
        return False
    if tool_result is not None and tool_result.action == TOOL_AUTO_APPROVE and not _held:
        # The hook granted this by NAME (its `auto_approve_tools`
        # globs, or the read-only allowlist). Honour it only
        # while each program name in the command still resolves
        # to the program it appears to name; a shadowed,
        # agent-tree or unidentified resolution DOWNGRADES to
        # the remaining rungs below (spawn hook, approval mode,
        # trust/YOLO, the interactive buttons) — never a hard
        # block.
        _ng_refusal = await name_grant.refusal_for_event(event)
        if _ng_refusal is None:
            approval_sent = await client.approve_tool(event.request_id)
            if approval_sent is False:
                _outcome, _meta = _batch_refusal_outcome(client, event.request_id)
                sel().log_tool_invocation(
                    session_key=session_key,
                    source="slack",
                    tool_name=event.title,
                    tool_kind=event.tool_kind,
                    outcome=_outcome,
                    request_id=event.request_id,
                    **({"metadata": _meta} if _meta else {}),
                )
                return False
            Stats().inc_tool_auto_approved()
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=event.title,
                tool_kind=event.tool_kind,
                outcome="auto_approved",
                request_id=event.request_id,
                metadata={"reason": "hook_auto_approve"},
            )
            return False
        # Once per session for a platform-scope refusal; the audit row
        # below is still written for every call.
        if name_grant.should_log_decline(session_key, _ng_refusal):
            logger.warning(
                "declining a hook auto-approve: %s; the request "
                "falls through to the Slack handler's normal "
                "approval ladder",
                _ng_refusal.log_text,
            )
        name_grant.log_decline(
            source="slack",
            session_key=session_key,
            event=event,
            refusal=_ng_refusal,
            tier="hook_auto_approve",
            sel_factory=sel,
        )

    # auto_approve_subagent_spawn → auto-approve spawn_run tool calls
    if not _held and _should_auto_approve_spawn(context_builder, event):
        approval_sent = await client.approve_tool(event.request_id)
        if approval_sent is False:
            _outcome, _meta = _batch_refusal_outcome(client, event.request_id)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=event.title,
                tool_kind=event.tool_kind,
                outcome=_outcome,
                request_id=event.request_id,
                **({"metadata": _meta} if _meta else {}),
            )
            return False
        Stats().inc_tool_auto_approved()
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            metadata={"reason": "auto_approve_subagent_spawn"},
        )
        return False

    # What a mode leaves to a person here, as on the transport path (``person_holds``).
    from kiro_crew.messaging.person_holds import left_to_person

    _yolo_now = _yolo_for(turn, session_key)
    _trust_held = left_to_person(
        _held,
        owners_mode=bool(_held)
        and not is_shared_listed(turn.user_id)
        and (_yolo_now or is_session_trusted(session_key)),
    )
    # A job-end turn takes the thread's own Trust or YOLO below, never the install default.
    if approval_mode == APPROVAL_AUTO and not _trust_held and not _wake_ask:
        # The dispatcher folds a live YOLO into ``auto``, so ask which one answers.
        person_ask.answered_by_mode(event, "yolo" if _yolo_now else "trust")
        approval_sent = await client.approve_tool(event.request_id)
        if approval_sent is False:
            _outcome, _meta = _batch_refusal_outcome(client, event.request_id)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=event.title,
                tool_kind=event.tool_kind,
                outcome=_outcome,
                request_id=event.request_id,
                **({"metadata": _meta} if _meta else {}),
            )
            return False
        Stats().inc_tool_auto_approved()
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            metadata={"reason": "approval_mode_auto"},
        )
        return False

    # Trust mode (per-session) or YOLO mode (owner-only global) → auto-approve.
    # Session Trust is the owner's grant: a shared user's turn still asks, unless
    # that sender holds a grant of their own on this session and the call is the
    # turn's own, not a helper agent's.
    if is_shared_listed(turn.user_id):
        from kiro_crew.slack import thread_trust

        _session_trusted = thread_trust.holds_grant(
            session_key, turn.user_id
        ) and thread_trust.sender_trusted(turn.sessions, session_key, turn.user_id, event)
    else:
        _session_trusted = is_session_trusted(session_key)
    if not _trust_held and (_yolo_now or _session_trusted):
        person_ask.answered_by_mode(event, "yolo" if _yolo_now else "trust")
        approval_sent = await client.approve_tool(event.request_id)
        if approval_sent is False:
            _outcome, _meta = _batch_refusal_outcome(client, event.request_id)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=event.title,
                tool_kind=event.tool_kind,
                outcome=_outcome,
                request_id=event.request_id,
                **({"metadata": _meta} if _meta else {}),
            )
            return False
        Stats().inc_tool_auto_approved()
        logger.info(
            "Auto-approved %s (%s)",
            event.title,
            "yolo" if _yolo_now else "trust",
        )
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            metadata={"reason": "yolo" if _yolo_now else "trust"},
        )
        return False

    if _wake_ask:
        return await wake_turns.deny_unopened_approval(turn, client, event)

    # Read before the approval starts, so nothing between it and the post can raise.
    _notice = await person_ask.soft_card_line(_held, event)
    logger.info("Permission request: tool=%s req_id=%s", event.title, event.request_id)
    task.await_approval()
    # The stream-prep Slack calls below run BEFORE _request_approval
    # answers the permission. If any raises (rate-limit, network),
    # the ACP permission request would be orphaned and the
    # subprocess would wedge — reject it before propagating so the
    # turn unblocks. _request_approval guards its own post failure.
    try:
        await answer.prepare_for_approval()
    except Exception:
        from kiro_crew.deny_notice import DENY_CAUSE_APPROVAL_UNDELIVERABLE

        _why = "preparing the approval prompt in Slack failed"
        await _reject_orphaned_tool(
            client,
            event.request_id,
            reject_kwargs=host_reject_kwargs(event, _why, cause=DENY_CAUSE_APPROVAL_UNDELIVERABLE),
        )
        raise

    from kiro_crew.deny_notice import HostSaid

    outcome = await _request_approval(
        slack,
        client,
        channel,
        reply_ts,
        event,
        session_key,
        is_dm=channel.startswith("D"),
        requester=turn.user_id,
        notice=_notice,
        stopped=turn.stopped,
    )
    task.resume()
    sel().log_tool_invocation(
        session_key=session_key,
        source="slack",
        tool_name=event.title,
        tool_kind=event.tool_kind,
        outcome="approved" if outcome != _OUTCOME_REJECTED else "rejected",
        request_id=event.request_id,
        metadata=(
            {"reason": "host_declined", "cause": outcome.cause}
            if isinstance(outcome, HostSaid)
            else {"reason": "interactive"}
        ),
    )
    # After the audit row: the resume is a Slack round-trip a Stop can cancel.
    await answer.resume_after_approval()
    if outcome == _OUTCOME_REJECTED:
        await answer.on_tool_rejected()
        return True
    return False


async def _reject_orphaned_tool(
    provider: LLMProvider,
    request_id: "str | int",
    *,
    audit: bool = True,
    reject_kwargs: dict[str, str] | None = None,
) -> bool:
    """Reject a pending ACP permission request that cannot be surfaced.

    Both the pre-approval stream-prep and the approval-prompt post happen BEFORE
    the permission is answered; if either raises, the ACP request would be left
    unanswered and the agent subprocess wedges forever (every later turn blocks
    behind it). Callers invoke this on failure, then re-raise. Swallows any
    reject failure, and audit failure after a successful rejection, so the
    original error still propagates. ``audit=False`` is for a caller whose
    decision already has its SEL row (the audit-first deny sites): the wire
    still gets answered, but the ledger is append-only and a second row for
    one decision would be a duplicate nothing reconciles. *reject_kwargs* is the
    caller's ``host_reject_kwargs`` result: why the host answered the call itself.
    """
    try:
        await provider.reject_tool(request_id, **(reject_kwargs or {}))
    except Exception:
        logger.warning("Failed to reject orphaned tool %s", request_id, exc_info=True)
        return False
    # The fallback arms re-raise past the normal permission audit, so record
    # the denial here: a rejection that reached the wire but never reached the
    # audit trail is a silent gap in a security control.
    if not audit:
        return True
    try:
        sel().log_tool_invocation(
            session_key="",
            source="slack",
            tool_name="",
            outcome="rejected",
            request_id=request_id,
            metadata={"reason": "orphaned_fallback_reject"},
        )
    except Exception:
        logger.warning("Failed to audit orphaned tool %s", request_id, exc_info=True)
    return True


async def _steer_host_deny(
    provider: Any, event: Any, reason: str, *, cause: str, audited: bool, reason_sent: bool = False
) -> None:
    """Tell the model, in-band, that the HOST denied this call -- not the person.

    A rejected permission reaches the model as kiro-cli's fixed "User denied
    tool execution", so without this it reads a refusal that never happened.
    Awaited immediately BEFORE a host-deny ``reject_tool`` in this module: while
    the permission request is unanswered the turn is provably in flight, which
    is what gets the notice queued rather than dropped (``kiro_crew.deny_notice``).
    The Slack handler has two host denies -- a hook ``deny`` on the message
    path (``DENY_CAUSE_POLICY``, the hook's reason) and the approval prompt
    expiring unanswered (``DENY_CAUSE_APPROVAL_TIMEOUT``). *cause* is REQUIRED
    because the wrong noun sends the model the wrong way. The two genuine USER
    rejections (a Deny click in ``handle_interaction``) and the teardown-only
    ``_reject_orphaned_tool`` must NOT call this: there kiro-cli's wording is
    the truth, and "this was NOT a user action" would be a lie.
    ``test_messaging_deny_notice`` walks the file to keep both halves honest.

    *reason* may echo agent-authored text (a hook's reason quotes the matched
    path), so it is redacted here; the shared helper redacts the title.
    Best-effort by construction: ``steer_refusal_notice`` probes the capability
    and swallows every failure, so a backend without a steer channel behaves
    exactly as before and the caller's reject always runs.

    Cancellation mid-steer (teardown) must still answer the wire: a stranded
    ``session/request_permission`` blocks the subprocess forever and wedges
    every later turn behind it. The reject is scheduled as a strongly referenced
    referenced task and awaited through ``asyncio.shield`` so it is stepped
    while this coroutine unwinds; ``_reject_orphaned_tool`` retrieves its
    exception so teardown stays quiet. *audited* is REQUIRED and says whether
    the caller wrote the decision's SEL row BEFORE this await (the hook deny
    does) or writes it after the wire (the approval-timeout arm, whose
    caller audits both outcomes once the request is answered). The orphan
    reject audits only in the second case: the SEL ledger is append-only,
    and a decision already on it must not gain a second row nothing
    reconciles. *reason_sent* is True when the caller's reject carries
    :func:`~kiro_crew.deny_notice.host_reject_kwargs`'s reason (see
    :func:`~kiro_crew.deny_notice.build_refusal_steer_notice`).
    """
    from kiro_crew.deny_notice import told_cause

    cause = told_cause(reason, cause)  # the redactor below drops a HostSaid's
    safe_reason, _ = redact_exfiltration_urls(reason or "")
    safe_reason, _ = redact_credentials(safe_reason)
    try:
        await steer_refusal_notice(
            provider,
            str(getattr(event, "title", "") or ""),
            safe_reason,
            cause=cause,
            bound_secs=_STEER_NOTICE_BOUND_SECS,
            reason_sent=reason_sent,
        )
    except asyncio.CancelledError:
        reject = asyncio.ensure_future(
            _reject_orphaned_tool(
                provider,
                event.request_id,
                audit=not audited,
                reject_kwargs=(
                    host_reject_kwargs(event, reason, cause=cause) if reason_sent else None
                ),
            )
        )
        _orphan_rejects.add(reject)
        reject.add_done_callback(_orphan_rejects.discard)
        with contextlib.suppress(BaseException):
            if await asyncio.shield(reject):
                Stats().inc_tool_denial()
        raise


async def _request_approval(
    slack: SlackClientOps,
    provider: LLMProvider,
    channel: str,
    thread_ts: str,
    event: LLMEvent,
    session_key: str = "",
    is_dm: bool = True,
    requester: str = "",
    notice: str = "",
    stopped: Callable[[], bool] | None = None,
) -> str:
    """Post approval buttons, wait for click, return 'approved' or 'rejected'.

    *requester* is the Slack user whose turn asked, the one person besides the owner
    whose click may answer the prompt. *notice* is the card's high-risk line. *stopped* says a
    Stop ended the turn, asked while the card waits out a 429.
    """
    blocks = _build_approval_blocks(event, is_dm=is_dm, notice=notice)
    # If posting the approval prompt fails, the ACP permission request would
    # otherwise be left unanswered — the subprocess blocks forever and every
    # later turn wedges behind it. Reject the tool before re-raising so the
    # turn unblocks and the caller's error path can run. A 429 posted nothing and waits.
    from kiro_crew.deny_notice import (
        DENY_CAUSE_ANSWER_FAILED,
        DENY_CAUSE_APPROVAL_UNDELIVERABLE,
        DENY_CAUSE_TURN_ENDED,
        HostSaid,
    )
    from kiro_crew.slack.retry import post_card

    try:
        approval_ts = await post_card(
            lambda: slack.post_blocks(channel, blocks, "Manual approval required", thread_ts),
            unwanted=stopped,
        )
    except Exception:
        _why = "posting the approval prompt to Slack failed"
        await _reject_orphaned_tool(
            provider,
            event.request_id,
            reject_kwargs=host_reject_kwargs(event, _why, cause=DENY_CAUSE_APPROVAL_UNDELIVERABLE),
        )
        raise
    if approval_ts is None:
        # Stopped during that wait: no buttons go up in a turn that is ending.
        await _reject_orphaned_tool(
            provider,
            event.request_id,
            audit=False,
            reject_kwargs=host_reject_kwargs(
                event,
                "the turn was stopped before its approval prompt was posted",
                cause=DENY_CAUSE_TURN_ENDED,
            ),
        )
        return HostSaid(_OUTCOME_REJECTED, DENY_CAUSE_TURN_ENDED)

    key = f"{channel}:{approval_ts}"
    pending = _PendingApproval(
        provider,
        event.request_id,
        session_key,
        requester=requester,
        failed_yes=host_reject_kwargs(event, "", cause=DENY_CAUSE_ANSWER_FAILED),
    )
    _pending_approvals[key] = pending
    approval_timeout = (
        _APPROVAL_TIMEOUT if _APPROVAL_TIMEOUT is not None else tool_approval_timeout_secs()
    )

    try:
        # shield: on timeout, wait_for would otherwise CANCEL the future, and a
        # click that claimed the entry just before the deadline could then
        # never deliver its real outcome (its set_result guards on done()).
        outcome = await asyncio.wait_for(asyncio.shield(pending.future), timeout=approval_timeout)
    except asyncio.TimeoutError:
        outcome = HostSaid(_OUTCOME_REJECTED, DENY_CAUSE_APPROVAL_TIMEOUT)
        # Claim the decision BEFORE awaiting anything: while the entry stays
        # registered, a Slack click landing inside the steer window would take
        # the live-approval branch and answer the same permission request a
        # second time. The pop's result says who won: a click that claimed the
        # entry first is answering (or already answered) the request itself, so
        # steering "expired unanswered" then would hand the model a false
        # cause. The finally pop is idempotent, and a late click hits the
        # already-resolved path.
        claimed = _pending_approvals.pop(key, None) is not None
        _why = f"the Slack approval prompt went unanswered for {max(1, round(approval_timeout))}s"
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_APPROVAL_TIMEOUT)
        # Steer FIRST, reject SECOND: while the permission request is still
        # unanswered the turn is provably in flight, so the notice is queued
        # rather than dropped, and the model learns the denial was an expired
        # prompt instead of concluding a human refused the call, matching the
        # dashboard chat runner's host-decline arms. On Slack the driver stops
        # rendering after a rejection, so this corrects the model-side
        # transcript attribution only; the notice's continue-guidance has no
        # Slack consumer. Best-effort: _steer_host_deny (capability probe,
        # redaction, build, bounded send -- the same shared helper the
        # messaging TurnDriver uses) swallows every failure, so the reject
        # below still runs; a cancellation mid-steer schedules the orphan
        # reject itself before re-raising, so teardown still answers the wire.
        if claimed:
            await _steer_host_deny(
                provider,
                event,
                _why,
                cause=DENY_CAUSE_APPROVAL_TIMEOUT,
                # The caller audits this outcome after the wire is answered;
                # a cancellation here would skip that row, so the orphan
                # reject writes it.
                audited=False,
                reason_sent=bool(reject_kwargs),
            )
        if claimed:
            # Only the claim winner answers the wire. A lost claim means a
            # click is answering (or answered) this request itself; a second
            # answer would hit the ACP client's popped-options fallback, whose
            # cancelled outcome cancels the WHOLE turn. The click's own wire
            # failure cannot strand the request either: handle_interaction
            # answers the wire itself when its approve/reject raises.
            await provider.reject_tool(event.request_id, **reject_kwargs)
            Stats().inc_tool_denial()
        else:
            # A click beat the deadline and owns the answer. The future was
            # shielded from the timeout's cancellation, so it still carries the
            # click's REAL decision: await it until the click resolves it, and
            # report THAT. No bound and no fabricated fallback: the click is the
            # sole responder and every way it can end resolves this future --
            # its approve/reject completes (set_result in handle_interaction),
            # its write raises (handle_interaction self-answers the wire, then
            # set_result), or the backend stops reading stdin for good, which
            # the ACP client's tool-stall watchdog turns into a transport close
            # that raises out of the parked write and lands on the same path.
            # Returning "rejected" on a timer instead would close this stream
            # over a tool the person approved and that still executes.
            outcome = await asyncio.shield(pending.future)
    finally:
        _pending_approvals.pop(key, None)

    try:
        await slack.delete_message(channel, approval_ts)
    except Exception:
        status = "✅ Approved" if outcome == _OUTCOME_APPROVED else "🚫 Rejected"
        title_safe, _ = redact_exfiltration_urls(event.title)
        title_safe, _ = redact_credentials(title_safe)
        await _safe_update(slack, channel, approval_ts, f"🔐 *{title_safe}* — {status}")

    return HostSaid(outcome, DENY_CAUSE_ANSWER_FAILED) if pending.answer_failed else outcome


async def handle_interaction(
    channel: str,
    msg_ts: str,
    action_id: str,
    user_id: str = "",
    thread_ts: str = "",
    slack: SlackClientOps | None = None,
    sessions: SessionManager | None = None,
) -> str | None:
    """Handle a Block Kit button click for tool approval.

    Supports four actions:
    - approve_tool: approve this one tool call
    - trust_tool: auto-approve all tools for this session (thread); from a shared
      user on a native prompt, only that person's own turns in it
      (``grant_own_trust``), answered as ``_ACTION_TRUST_OWN``
    - reject_tool: reject this tool call

    Security: only the owner, or a shared user on the prompt their own turn posted,
    may answer, Trust included; a shared user's Trust needs that live prompt, so a
    late Trust click stays the owner's. Trust requires DM channel
    (verified via conversations.info by the gateway caller).
    """

    # Deny-by-default: reject unless positively confirmed as allowed
    if not user_id or not (is_allowed_user(user_id) or is_shared_user(user_id)):
        logger.warning(
            "Rejecting interactive action from unauthorized user %s (action=%s)", user_id, action_id
        )
        sel().log_api_access(
            caller=user_id or "unknown",
            operation="slack.interactive.approval",
            outcome="denied",
            source="slack",
            resources=action_id,
            error="unauthorized user",
        )
        return None

    key = f"{channel}:{msg_ts}"

    # A code channel a shared user opened: they answer its own session's prompts
    # there, posted in that channel, like the owner. Trust there stays the owner's:
    # the opener is never a code channel prompt's requester (below).
    if is_shared_listed(user_id) and action_id != _ACTION_TRUST:
        from kiro_crew.slack.code_channels.shared_refusal import opener_answers_prompt

        _cc_entry = _linked_approvals.get(key)
        # The slot that asked and the session its turn ran on: both must be the
        # channel's own, so a slot relinked to another session answers nothing here.
        _cc_ids = (
            (_cc_entry.slot_key or _cc_entry.session_key, _cc_entry.session_key)
            if _cc_entry
            else ("", "")
        )
        if (
            _cc_entry is not None
            and await asyncio.to_thread(opener_answers_prompt, channel, *_cc_ids, user_id)
            # Asked again with nothing awaited before the answer (the store is loaded
            # now): a removal, rebind or answer during the read above refuses.
            and _linked_approvals.get(key) is _cc_entry
            and opener_answers_prompt(channel, *_cc_ids, user_id)
        ):
            return _resolve_linked_click(_cc_entry, key, action_id, user_id, sessions)

    # A shared user (slack.shared_access) answers only the prompt their own turn
    # posted, Trust included: Trust there covers their own turns in the thread only.
    # Checked before the claim, so a refused click leaves the prompt pending for the
    # person it belongs to. A linked dashboard slot's prompt names its requester as a
    # native one does (empty: owner only), and only while its slot's running turn
    # still names that person. An answered prompt names nobody, so a shared user's
    # late Trust click is refused here.
    if is_shared_listed(user_id):
        from kiro_crew.slack.code_channels.shared_refusal import shared_user_refused_for_slot

        if key in _linked_approvals:
            # Loads the code-channel store off the loop; everything below is read
            # after this, with nothing awaited before the answer.
            await asyncio.to_thread(shared_user_refused_for_slot, "", thread_ts)
        elif action_id == _ACTION_TRUST:
            # A Trust press on a native prompt reads the code-channel store for its
            # grant, with nothing awaited before the answer: load it off the loop.
            from kiro_crew.slack.code_channels.store import store as _code_channel_store

            await asyncio.to_thread(_code_channel_store().load)
        _linked = _linked_approvals.get(key)
        _own: Any = _linked or _pending_approvals.get(key)
        _asker = str(getattr(_own, "requester", "") or "")
        _cc_slots: tuple[str, ...] = ()
        if _linked is not None:
            from kiro_crew.slack.turn_requester import live_card_requester

            _asker = live_card_requester(_linked)
            # A code channel's session is reached as a requester only by its opener,
            # a Conductor thread's by a shared user, in its own channel: a session relinked
            # to another thread keeps its requester, so the card it posts there is
            # not theirs.
            _cc_slots = tuple(s for s in (_linked.slot_key, _linked.session_key) if s)
        # An answer can settle the future before the card's registry entry is removed.
        # Check after the lookup await, with no await before a Trust grant.
        _future = getattr(_own, "future", None)
        if _future is None or _future.done():
            _asker = ""
        # Asked again here, with nothing awaited before the answer: the code
        # channel check above awaits, and a removal during it answers nothing.
        _refusal = (
            "shared access ended"
            if not is_shared_user(user_id)
            else (
                "code channel is owner-only"
                # The opener of the code channel this card is in, or a shared user
                # in a Conductor thread, still reaches its session (requester rule below). Trust
                # there stays the owner's: no sender, so no opener is admitted.
                if any(
                    shared_user_refused_for_slot(
                        s,
                        thread_ts,
                        sender="" if action_id == _ACTION_TRUST else user_id,
                        channel=channel,
                    )
                    for s in _cc_slots
                )
                else ("not the requester" if not _asker or _asker != user_id else "")
            )
        )
        if _refusal:
            sel().log_api_access(
                caller=user_id,
                operation="slack.interactive.approval",
                outcome="denied",
                source="slack",
                resources=action_id,
                error=_refusal,
            )
            return None

    # Linked-dashboard-slot approval: _on_permission_prompt (chat_turn/permission_prompt.py)
    # owns the ACP answer (it is parked on the slot's approval future). Resolve ONLY that
    # future here via state.resolve_slot_approval — do NOT call approve_tool/reject
    # (that would answer the JSON-RPC request twice). Anything that isn't an
    # explicit reject approves THIS call; a Trust click additionally widens the
    # session, and only a widening that actually took counts as an approval.
    linked_entry = _linked_approvals.get(key)
    if linked_entry is not None:
        return _resolve_linked_click(linked_entry, key, action_id, user_id, sessions)

    # Claim-before-await, symmetric with the timeout arm: popping here (not
    # at the end) means a timeout firing while this click awaits the wire
    # sees a lost claim and stays entirely off it — only the claim winner may
    # answer, because a second answer to the same request id lands in the ACP
    # client's popped-options cancelled-outcome fallback and cancels the whole
    # turn. It also means the timeout arm's own pop cannot leave this path
    # deleting a missing key.
    pending = _pending_approvals.pop(key, None)
    if not pending:
        # Approval already resolved (approved/rejected/timed out).
        # For trust clicks, still set trust using the thread as session key.
        # Replicate session_key derivation from handle_message: thread_ts,
        # then check for linked dashboard session override.
        if action_id == _ACTION_TRUST and thread_ts:
            return await _grant_late_trust(channel, thread_ts, user_id, slack, sessions)
        else:
            logger.warning("No pending approval for %s", key)
            sel().log_api_access(
                caller=user_id or "unknown",
                operation="slack.interactive.approval",
                outcome="denied",
                source="slack",
                resources=key,
                error="no_pending_approval",
            )
        return None

    # Everything below runs with the entry CLAIMED: the pop above means no
    # later claimer exists, and _request_approval's lost-claim arm is awaiting
    # ``pending.future`` unbounded on the promise that every way this click can
    # end resolves it. The wire calls kept that promise through their own
    # fallback arms, but the synchronous bookkeeping between the claim and
    # ``set_result`` (trust grant, audit, stats) could raise and return with
    # the wire unanswered and the future unresolved — parking that waiter
    # permanently. One guard over the WHOLE claimed region keeps the promise
    # on every exit; it subsumes the two per-wire-call fallback arms it
    # replaces. approve_tool pops the recorded options before sending, so the
    # guard's fallback reject can land as a cancelled outcome (ends the turn's
    # remaining tool calls) — still strictly better than a wedged subprocess.
    from kiro_crew.agent_sdk import take_floor_refusal
    from kiro_crew.deny_notice import HostSaid

    floor_refused = False
    own_press = False  # a shared user pressed Trust on their own prompt
    pressed_on: Any = None  # the running session that press was made on
    try:
        if action_id in (_ACTION_APPROVE, _ACTION_TRUST):
            # Set trust state BEFORE approving (so subsequent tools auto-approve)
            if action_id == _ACTION_TRUST:
                # A shared user reaches here only as this prompt's requester (above).
                if not (is_allowed_user(user_id) or is_shared_user(user_id)):
                    logger.error("Rejecting trust escalation from non-owner %s", user_id)
                    sel().log_api_access(
                        caller=user_id,
                        operation="slack.interactive.trust_denied",
                        outcome="denied",
                        source="slack",
                        resources=pending.session_key or "",
                        error="non-allowed user",
                    )
                    if not pending.future.done():
                        pending.future.set_result(_OUTCOME_REJECTED)
                    return _ACTION_REJECT
                elif not trust_permitted() or getattr(pending, "one_time", False):
                    # A ``permission_mode`` deny of ``trust``, or a start held for a
                    # backend guard: approve this one call only.
                    action_id = _ACTION_APPROVE
                elif is_shared_listed(user_id):
                    # A shared user's press covers their own turns in this thread,
                    # never the session. Granted below, once this tool is approved,
                    # on the session the press was made on: read before that await.
                    from kiro_crew.slack import thread_trust

                    own_press = True
                    pressed_on = thread_trust.session_binding(sessions, pending.session_key)
                    action_id = _ACTION_APPROVE
                elif pending.session_key:
                    add_trusted_session(pending.session_key, sessions)
                    logger.info(
                        "Trust mode ON for session %s (granted by %s)",
                        pending.session_key,
                        user_id,
                    )
                    sel().log_api_access(
                        caller=user_id,
                        operation="slack.interactive.trust",
                        outcome="allowed",
                        source="slack",
                        resources=pending.session_key,
                    )
                else:
                    logger.warning(
                        "No session_key on pending approval %s; approving without trust", key
                    )
            approval_sent = True
            if pending.provider:
                approval_sent = await pending.provider.approve_tool(pending.request_id)
            settled = _OUTCOME_APPROVED
            if approval_sent is False:
                # The batch write guard and the security floor both answer False;
                # the rows say which, and neither is the presser's no.
                _refused_outcome, _why = _batch_refusal_outcome(
                    pending.provider, pending.request_id
                )
                _floor = take_floor_refusal(pending.provider, pending.request_id)
                _cause = getattr(_floor, "cause", DENY_CAUSE_POLICY)
                settled = HostSaid(_OUTCOME_REJECTED, _why["cause"] if _why else _cause)
            if not pending.future.done():
                pending.future.set_result(settled)
            if own_press and approval_sent is not False:
                # After the approval, so a press whose tool the gate refused (its
                # card reads Rejected) leaves no grant, and after the future is
                # settled, so a raise here cannot make the guard below answer the
                # approved request a second time. Nothing is awaited since the
                # approval; the claim above keeps every other answer out, and the
                # grant asks again that the presser is still a shared user and that
                # the session is the one pressed on (the approval awaited). The
                # owner's turns and another shared user's still ask; where the
                # thread cannot hold the grant, the press has approved this one tool.
                own = pressed_on is not None and grant_own_trust(
                    sessions, pending.session_key, user_id, channel, thread_ts, pressed_on
                )
                sel().log_api_access(
                    caller=user_id,
                    operation="slack.interactive.trust_own",
                    outcome="allowed" if own else "denied",
                    source="slack",
                    resources=pending.session_key or "",
                    error="" if own else "own_trust_unavailable",
                )
                if own:
                    action_id = _ACTION_TRUST_OWN
            if approval_sent is not False:
                Stats().inc_tool_approval()
                _refused_outcome = "allowed"
            else:
                # The transport's gate refused the call: the card must not
                # be relabelled as approved.
                floor_refused = True
            sel().log_api_access(
                caller=user_id,
                operation="slack.interactive.approval",
                outcome=_refused_outcome,
                source="slack",
                resources=action_id,
            )
        else:
            if pending.provider:
                await pending.provider.reject_tool(pending.request_id)
            if not pending.future.done():
                pending.future.set_result(_OUTCOME_REJECTED)
            sel().log_api_access(
                caller=user_id,
                operation="slack.interactive.approval",
                outcome="denied",
                source="slack",
                resources=action_id,
            )
    except BaseException:
        # An unresolved future is the signal the exit was abnormal: both arms
        # resolve it immediately after their wire call, so reaching here with
        # it pending means the wire may be unanswered and the lost-claim
        # waiter is still parked. Answer best-effort and release the waiter
        # before propagating; _reject_orphaned_tool swallows its own failure,
        # so the original error still surfaces.
        if not pending.future.done():
            said_yes = action_id in (_ACTION_APPROVE, _ACTION_TRUST)
            if pending.provider:
                await _reject_orphaned_tool(
                    pending.provider,
                    pending.request_id,
                    reject_kwargs=pending.failed_yes if said_yes else None,
                )
            pending.answer_failed = said_yes
            pending.future.set_result(_OUTCOME_REJECTED)
        raise

    return _ACTION_REJECT if floor_refused else action_id
