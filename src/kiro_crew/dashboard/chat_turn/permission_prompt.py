"""A permission request a dashboard turn puts to its user: the batch-rejection cascade's
auto-reject, the approval card, the wait and what the answer does."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal

from kiro_crew.dashboard.chat_utils import (
    HOST_DECLINE_CAUSE_META_KEY,
    _tool_identity_fields,
    slack_mirror_is_paused,
)
from kiro_crew.dashboard.deny_override import (
    deny_key_note_label,
    deny_override_enabled,
    hold_exact_key,
    override_decision,
    slot_takes_chat_mode,
)
from kiro_crew.dashboard.grant_answers import (
    ANSWERED_BY_SESSION,
    answered_by_a_mode,
    override_answered_by,
    swept_by_yolo,
    takes_answers,
    turn_grant,
)
from kiro_crew.dashboard.slack_reconnect_wait import (
    APPROVAL_NOTICE,
    slack_reply_client,
    wait_for_slack_reconnect,
)
from kiro_crew.dashboard.state import (
    DENY_CAUSE_APPROVAL_NO_BUDGET,
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_APPROVAL_UNDELIVERABLE,
    DENY_CAUSE_BATCH_CASCADE,
    _mark_permission_resolved,
    row_mid,
)
from kiro_crew.dashboard.turn_dispatch import (
    APPROVAL_EXPIRED_NOTE_TITLE,
    format_approval_expired_note,
    format_approval_no_budget_card,
    format_approval_timeout_card,
)
from kiro_crew.deny_notice import host_reject_kwargs
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, hook_tool_input, reads_unfamiliar_share
from kiro_crew.safety_override import yolo_policy_permits
from kiro_crew.security.deny_scope import applies_under_yolo
from kiro_crew.security.readonly_bash import (
    command_invokes_git,
    is_read_only_bash,
    unsafe_bash_reason,
)
from kiro_crew.shared_crew.decisions import open_slot_approval, settle_slot_approval
from kiro_crew.slack.handler import resolve_linked_approval
from kiro_crew.tool_row_prefix import tool_row
from kiro_crew.trust_patterns import (
    approval_command,
    approval_display_command,
)
from kiro_crew.trust_patterns import extract_bash_command as _extract_bash_command
from kiro_crew.trust_patterns import (
    path_trust_target,
    path_trust_unresolved,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _MAX_TOOL_PURPOSE,
        _extract_base_command,
        _extract_full_command,
        _redact_tool_field,
        _validate_tool_name,
        code_channel_post_thread,
        crew_log_emit,
        finish_worker_approval,
        keep_code_channel_card,
        logger,
        pin_human_approval,
        post_linked_approval,
        read_effective_agent,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
        start_worker_approval_relay,
        tool_approval_timeout_secs,
    )
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_attributed,
        _reject_hook_blocked,
        _reject_hook_error,
        _reject_invalid_tool,
        _steer_policy_notice,
    )
    from kiro_crew.dashboard.chat_turn.grant_override import _judge_past_rules
    from kiro_crew.dashboard.chat_turn.override_card import (
        _deny_override_card_meta,
        _keep_session_answer,
        _note_deny_kind,
        _note_override_used,
        _note_session_scope,
        _override_waivers,
        _session_card_lead,
    )
    from kiro_crew.dashboard.chat_turn.pre_tool_gate import _steer_pre_tool_hook_notes
    from kiro_crew.dashboard.chat_turn.recipient import slack_approval_withheld
    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _audit_approve_refused,
        _deny_waiver_kwargs,
        _pre_tool_hooks_should_block,
        _refuse_overridden_call,
    )
    from kiro_crew.dashboard.chat_turn.tool_rows import _tool_meta
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _wt_note_approved
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _fire


async def _on_permission_prompt(
    turn: _ChatTurn, event
) -> Literal[_Flow.BREAK, _Flow.CONTINUE] | None:
    """Put a permission request to the user: the approval card, the wait and what the answer does."""
    _batch_cascade_steered = turn._batch_cascade_steered
    _child_lf_warning = turn._child_lf_warning
    # What a Slack copy of the card says before the title: a yes that covers more than
    # this call says so there too.
    _slack_lead = f"{_child_lf_warning}{_session_card_lead(turn)}"
    _crew_log_sid = turn._crew_log_sid
    _crew_log_turn_no = turn._crew_log_turn_no
    _declined_grant_notices = turn._declined_grant_notices
    _refusal_notices = turn._refusal_notices
    _refusal_reasons = turn._refusal_reasons
    client = turn.client
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # The title is model-written and can carry a secret the log filter's narrow
    # patterns miss, so every log line below uses this redacted copy.
    _log_title = _redact_display_text(event.title or "")
    # Auto-reject remaining tools after one rejection in a batch
    if getattr(slot, "_batch_rejected", False):
        _cascade_offer = getattr(turn, "_deny_override", None)
        if _cascade_offer is not None:
            # A deny-rules refusal that would have had an override card: the batch
            # cascade shows no card, and the agent reads the rule's own refusal,
            # never the cascade's "User denied" (rfc-deny-session-override.md).
            await _refuse_overridden_call(turn, event, _cascade_offer.reason, why="batch_rejection")
            return _Flow.CONTINUE
        _title = _redact_display_text(event.title)
        _cascade_cause = getattr(slot, "_batch_rejected_cause", "")
        # Audit FIRST, before any wire I/O for this decision (see
        # _reject_hook_blocked): a stalled ACP reader cancels this
        # coroutine at the turn deadline, and an SEL write sequenced
        # after the awaits never runs.
        sel().log_tool_invocation(
            session_key=session_key,
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name=_title,
            tool_kind=event.tool_kind,
            outcome="rejected",
            request_id=event.request_id,
            # Additive provenance: an auditor separating "the user
            # refused this group" from "a host auto-decline cut it
            # short" needs the cause on the cascaded members too.
            metadata=(
                {"reason": "batch_rejection", "cause": _cascade_cause}
                if _cascade_cause
                else {"reason": "batch_rejection"}
            ),
        )
        # A host-caused cascade's reject also carries Crew's own reason where the
        # request takes one (KAS), so each member's tool result says "not the user".
        _cascade_reject = (
            host_reject_kwargs(event, _cascade_cause, cause=DENY_CAUSE_BATCH_CASCADE)
            if _cascade_cause
            else {}
        )
        if _cascade_cause and not _batch_cascade_steered:
            # Host-caused cascade: the batch's originating decline
            # was an auto-decline (approval timeout, no budget,
            # Slack delivery failure), so kiro-cli's "User denied
            # tool execution" is FALSE for every cascaded member.
            # Steer the real cause in-band, BEFORE the rejection
            # goes on the wire (the unanswered permission request is
            # what keeps the steer queued instead of dropped). One
            # notice covers the whole cascaded remainder; the latch
            # is the steer's own return value, so later members skip
            # the send once a notice is actually on the wire, while
            # a failed or refused attempt leaves the latch clear and
            # the next member retries. A throwaway notices list on
            # purpose — the batch's ORIGINAL decline already renders
            # its own card, and a best-effort correction of cascade
            # attribution is not worth a second billed recovery turn
            # when steering is unavailable (that leaves exactly
            # today's behaviour). slot/state withheld for the same
            # reason: each cascaded tool already appends a visible
            # Refused: row, and the inject card's summary line is keyed on
            # causes this one is not.
            _batch_cascade_steered = await _steer_policy_notice(
                client,
                _title,
                _cascade_cause,
                [],
                cause=DENY_CAUSE_BATCH_CASCADE,
                reason_sent=bool(_cascade_reject),
                checkin_slot=slot,
            )
            turn._batch_cascade_steered = _batch_cascade_steered
        # User-originated cascade. When the
        # person themselves denied the tool that started this
        # cascade, that refusal covers the group they refused, so
        # kiro-cli's "User denied tool execution" is the TRUE
        # attribution for the cascaded remainder and steering a
        # host notice would re-attribute the user's own decision.
        # Host-caused cascades are corrected by the
        # provenance-gated steer above.
        await _reject_attributed(
            client,
            event.request_id,
            attribution="exempt: user-originated cascade",
            reason=_cascade_reject.get("reason", ""),
        )
        slot.append(
            "tool",
            tool_row("refused", f"{_title} (rejected)"),
            "msg msg-tool",
            meta=_tool_meta(event),
        )
        # Mark the permission as resolved so UI shows rejection
        perm_meta: dict[str, str] = {
            "request_id": str(event.request_id),
            "tool_call_id": event.tool_call_id or "",
            "resolved": "rejected",
        }
        slot.append("permission", _title, json.dumps(perm_meta))
        logger.warning("AUTO-REJECTED tool=%r (batch rejection)", _log_title)
        return _Flow.CONTINUE
    # Interactive approval — send to frontend, wait for decision
    #
    # WHO/WHAT declines this tool, when it is declined. Both stay
    # empty for an interactive user refusal; each host-side
    # auto-decline below (Slack delivery failure, no turn budget,
    # approval timeout) overwrites the cause with its DENY_CAUSE_*
    # constant and the reason with a short host-authored sentence.
    # The cause gates the provenance steer at the shared reject
    # branch below, and the batch setter at the bottom copies the
    # reason onto ``slot._batch_rejected_cause`` so the cascade
    # site can tell a person's refusal from a host auto-decline.
    _host_deny_cause = ""
    _host_deny_reason = ""
    # A turn cancelled mid-approval (slot deletion cancels the task)
    # unwinds through the ``finally`` below with no cause set, so the
    # decision would read as an anonymous rejection -- which the ledger
    # scores as a person's answer. This flag lets that path attribute
    # the decision to the host, the way the timeout and no-budget
    # declines already do.
    _host_cancelled = False
    # Holds a value once the owner's yes on another card answered this one.
    _by_session: list[bool] = []
    # Imported here: this body runs on the chat runner module's globals.
    from kiro_crew.dashboard import chat_tool_data, crew_tool_data

    _shown_ask = await chat_tool_data.ask(turn, event)
    perm_meta = {
        "request_id": str(event.request_id),
        "tool_call_id": event.tool_call_id or "",
    }
    if event.tool_purpose:
        perm_meta["tool_purpose"] = _redact_tool_field(event.tool_purpose, limit=_MAX_TOOL_PURPOSE)
    if event.tool_input:
        # Security: scan for exfiltration URLs and credentials
        sanitized, _ = redact_exfiltration_urls(event.tool_input)
        sanitized, _ = redact_credentials(sanitized)
        perm_meta["tool_input"] = sanitized
    # Flag read-only bash commands for context-aware buttons
    cmd = _extract_bash_command(event.tool_input) if event.is_shell and event.tool_input else ""
    if cmd:
        # Same rule as _on_permission_request's trust-reads branch, so the
        # card never offers a trust-reads grant that would not cover git or a
        # Windows share read.
        perm_meta["is_read_only"] = (
            "1"
            if is_read_only_bash(cmd)
            and not command_invokes_git(cmd)
            and not await asyncio.to_thread(
                reads_unfamiliar_share, cmd, project_dir=getattr(event, "session_cwd", "") or ""
            )
            else ""
        )
    # Pre-compute consent fields for the TrustDropdown.  The title
    # is presentation text and can be model-authored; shell grant
    # scope therefore comes only from the canonical command in
    # ``tool_input``.  Redaction-changing values are displayed but
    # are not grantable: a user cannot consent to hidden bytes.
    _safe_title, _ = redact_exfiltration_urls(event.title)
    _safe_title, _ = redact_credentials(_safe_title)
    perm_meta["tool_title"] = _safe_title
    perm_meta["is_shell"] = "1" if event.is_shell else ""
    # Kind + trusted identity let the approval card derive the same
    # human title the tool row shows (utils/toolCallTitle). All
    # optional there: a card missing them still renders its command.
    perm_meta["tool_kind"] = _redact_tool_field(event.tool_kind or "", limit=64)
    perm_meta.update(_tool_identity_fields(event))
    # Imported here: this body runs on the chat runner module's globals.
    from kiro_crew.dashboard.engine_subagent_cards import APPROVAL_TASK_MAX, approval_card_fields
    from kiro_crew.security import redact_and_truncate

    # Display only: a KAS engine sub-agent's task, or the sub-agent that asked.
    # Model-written, so redacted before the cut, like every field of the card.
    perm_meta.update(
        {
            key: redact_and_truncate(value, APPROVAL_TASK_MAX)
            for key, value in approval_card_fields(turn, event).items()
        }
    )
    # A file grant is offered only for a path that names no link on this host,
    # read off the loop (it touches the file system); the trusted-pattern tier
    # checks the same before it honours one.
    _path_scope_trusted = event.path_scope_trusted
    if _path_scope_trusted:
        _grant_path = path_trust_target(
            event.tool_name, event.mcp_server_name, event.raw_tool_params
        )
        if _grant_path:
            _path_scope_trusted = not await asyncio.to_thread(path_trust_unresolved, _grant_path)
    # The chat's own browser call: its grant is the host of the page it acts on.
    # Imported here: this body runs on the chat runner module's globals.
    from kiro_crew import browser_host_trust

    _browser_page = browser_host_trust.page_url_for(event, session_key, client, state)
    _trust_key = approval_command(
        event.tool_input or "",
        is_shell=event.is_shell,
        tool_name=event.tool_name,
        mcp_server_name=event.mcp_server_name,
        raw_tool_params=event.raw_tool_params,
        path_scope_trusted=_path_scope_trusted,
        browser_page_url=_browser_page,
    )
    # Read before the card is answered: only a grant made by the answer is checked.
    _site_granted_before = browser_host_trust.site_grant_covers(_trust_key, slot)
    _display_command = approval_display_command(
        event.tool_input or "",
        is_shell=event.is_shell,
        tool_name=event.tool_name,
        mcp_server_name=event.mcp_server_name,
        raw_tool_params=event.raw_tool_params,
        path_scope_trusted=_path_scope_trusted,
        browser_page_url=_browser_page,
    )
    _full = _extract_full_command(_display_command)
    _safe_full, _ = redact_exfiltration_urls(_full)
    _safe_full, _ = redact_credentials(_safe_full)
    # ``tool_input`` is already display-redacted by both ACP
    # transports.  Re-running the redactors cannot reveal that
    # upstream removed secret bytes, so retain and enforce the
    # transport's boolean provenance as well.  It contains no
    # secret itself and prevents two different hidden commands
    # from collapsing to one durable trust pattern.
    # Imported here: this body runs on the chat runner module's globals.
    from kiro_crew.security.exfil import refuses

    def _shown(text: str) -> str:
        return redact_credentials(redact_exfiltration_urls(text)[0])[0]

    # A grant names these bytes, so the refusal every gate reads decides: a
    # credential read in full whatever the setting, or a URL the exfil scan flags.
    _command_grantable = (
        bool(_full)
        and bool(_trust_key)
        and not event.tool_input_redacted
        and not refuses(_full, _shown)
    )
    if _command_grantable:
        perm_meta["full_command"] = _safe_full
        # Authorization authority stays distinct from the
        # wire-compatible display label.  MCP server/tool names may
        # both contain ``__``; the internal key component-encodes
        # them so two different pairs cannot share a durable grant.
        perm_meta["trust_command_key"] = _trust_key
        perm_meta["trust_command_grantable"] = "1"
        if browser_host_trust.is_host_key(_trust_key):
            # The card words the row as a site grant, read or act, not a command.
            perm_meta["browser_trust_class"] = _trust_key.rsplit(":", 1)[1]
    # A broad per-slot Trust click is still a durable grant, so it
    # carries an explicit server proof: an alternate approval
    # surface must not offer it merely because it received a
    # pending card.  The proof is deliberately NOT conditioned on
    # ``_command_grantable``.  The session grant names no command —
    # it auto-approves whatever this slot asks for next — so the
    # bytes of THIS call are not what the user consents to, and
    # their derivability cannot bear on it.  Conditioning it there
    # removed the entire Trust menu, every tier, from any card
    # whose command the transport redacted or could not
    # canonicalize; a plain ``cd`` request then rendered with
    # allow-once and reject alone.  The command-scoped tiers above
    # stay gated, because those DO name the bytes being consented
    # to.  This matches the fidelity split already documented on
    # ``child_unconditional_grant_eligible``, where trust-all is an
    # unconditional grant and only content-matching paths need the
    # canonical command.
    perm_meta["trust_grantable"] = "1"
    _override_offer = getattr(turn, "_deny_override", None)
    if _override_offer is None:
        # "Always allow this tool": the verified ``@server/tool`` this card may
        # grant, or why not. Read off the loop (config and governance reads).
        # Imported here: this body runs on the chat runner module's globals.
        from kiro_crew.dashboard import always_allow_tool

        # The agent that serves this turn, as the gate reads it for the grant
        # (``ToolCall.resolved_agent``), never the slot's alias.
        perm_meta.update(
            await asyncio.to_thread(
                always_allow_tool.card_fields,
                event,
                resolved_agent=read_effective_agent(client),
                session_key=session_key,
            )
        )
    if event.takes_rejection_reason and _override_offer is None:
        # The card may ask why: this backend hands a rejection's reason to the
        # model. Not on a deny-rule override card, whose rejection is the rule's
        # own refusal (``_refuse_overridden_call``) and carries no reason.
        perm_meta["rejection_reason_accepted"] = "1"
    _base = _extract_base_command(_trust_key) if event.is_shell else ""
    _safe_base, _ = redact_exfiltration_urls(_base)
    _safe_base, _ = redact_credentials(_safe_base)
    if _command_grantable and _base and not refuses(_base, _shown):
        perm_meta["base_command"] = _safe_base
        perm_meta["trust_base_grantable"] = "1"
    from kiro_crew import person_ask
    from kiro_crew.dashboard import session_approvals
    from kiro_crew.dashboard.session_approvals import deny_kind

    _soft_mark = await person_ask.soft_card_mark(turn._web_ask, event, turn._session_allowed)
    # A deny-rules refusal the person may override (tool_approval): the card
    # names the rule and offers no standing grant.
    if _override_offer is not None:
        _deny_override_card_meta(perm_meta, _override_offer, _soft_mark)
        if _safe_full:
            # The card shows the refused command itself, redacted as the
            # label is, so the person reads what an allow would run.
            perm_meta["deny_override_command"] = _safe_full
    _note_session_scope(turn, perm_meta, _override_offer)
    if person_ask.aws_card_mark(turn._web_ask):
        # A person's yes to a first-use AWS card is theirs, whatever mode the turn read.
        # On a card drawn for anything else, the mode's answer to that ask stands.
        person_ask.answered_by_mode(event, "")
    if turn._web_ask or turn._bot_limit_held:
        # A call no rule may approve: a later grant's sweep of pending cards answers it
        # only where the mode would have drawn no card (the marks below), and a
        # first-use AWS card offers no standing grant.
        perm_meta[person_ask.CARD_META_KEY] = "1"
        person_ask.strip_standing_grants(turn._web_ask, perm_meta)
        perm_meta.update(person_ask.aws_card_mark(turn._web_ask))
        if _override_offer is None:
            # A deny-rule override card keeps its own actions: a soft-confirm allow
            # would be read as a refusal there (``deny_override.override_decision``).
            perm_meta.update(_soft_mark)
        from kiro_crew.dashboard.deny_override import slot_is_owners, turn_is_owners

        if "soft_confirm" in perm_meta and slot_is_owners(slot) and turn_is_owners(slot):
            # Always allow writes the owner's keystone: only the owner's own chat offers it.
            perm_meta["soft_confirm_always"] = "1"
            from kiro_crew.security import soft_confirm as _soft_confirm

            _tiers = await _soft_confirm.tier_labels(event, turn._session_allowed)
            if _tiers.pop("soft_confirm", "") != perm_meta["soft_confirm"]:
                # The owner's choices moved between the two reads: no tier names
                # a row other than the one this card holds.
                _tiers = {}
            _exact = _tiers.pop("soft_confirm_exact", "")
            # The whole-rule and root tiers name the catalog's own words.
            perm_meta.update(_tiers)
            # The exact tier names this call's bytes, so it follows the command
            # grant's own rule: none for a redacted command or one a gate refuses.
            if (
                _exact
                and not event.tool_input_redacted
                and _shown(_exact) == _exact
                and not refuses(_exact, _shown)
            ):
                perm_meta["soft_confirm_exact"] = _exact
    from kiro_crew.dashboard import grant_answers

    if turn._card_origin:
        # The turn takes no auto-approval, and a later switch of the chat to Trust
        # or YOLO does not answer its waiting card either (``slot_approval``'s sweep).
        perm_meta[grant_answers.CARD_TURN_META_KEY] = "1"
    if (turn._no_auto_approve or _override_offer is not None) and (
        grant_answers.yolo_would_answer(slot, turn, override_card=_override_offer is not None)
    ):
        # A card a live YOLO would not have drawn: turning YOLO on answers it.
        perm_meta[grant_answers.YOLO_ANSWERS_META_KEY] = "1"
    if _override_offer is None and grant_answers.trust_would_answer(slot, turn):
        perm_meta[grant_answers.TRUST_ANSWERS_META_KEY] = "1"
    # A decline known before the row exists is born into the row. Spec:
    # docs/system-specs/modules/app-notifications.md, "Sound events" (permission row).
    from kiro_crew.computer_use.desktop_agent import approval_declined

    _desktop_declined = approval_declined(session_key)
    # Imported here: this body runs on the chat runner module's globals.
    from kiro_crew.dashboard import background_tasks as _bg_tasks
    from kiro_crew.deny_notice import DENY_CAUSE_BOT_WAKE_NO_ASKER

    # A job's wake turn in a Bot's chat asks nobody: its card is born declined, so it
    # is not mirrored, relayed or waited on, and the decline is named below.
    _wake_unasked = _bg_tasks.wake_asks_nobody(turn, slot)
    # Fabric on: declined while a Stop is on its way; an open card would hold its cancel.
    _fabric_on = runtime_fabric_on()
    _stop_overtook = _fabric_on and slot._stopping
    if tool_approval_timeout_secs() <= 0 or _desktop_declined or _wake_unasked or _stop_overtook:
        perm_meta["resolved"] = "rejected"
    else:
        # Only a card someone can still answer gets the held notices.
        for _notice in _declined_grant_notices.values():
            slot.append("system", _notice, "msg msg-info")
    if (
        # A reconnect took the client this turn mirrors through: wait for it
        # BEFORE the card's future exists, so a turn cancelled in the wait leaves
        # no approval pending, and the card then posts through the client it
        # publishes. A turn that started with no client has no live mirror
        # (``turn._mirror_chan``) and neither waits nor is told. The post's own
        # checks below run again after the wait.
        "resolved" not in perm_meta
        and _override_offer is None
        and turn._mirror_chan
        and turn._mirror_thread
        and slot._slack_linked
        and slot._slack_channel
        and slot._slack_thread_ts
        and not state.slack_client
        and not slack_mirror_is_paused(state, session_key)
    ):
        await wait_for_slack_reconnect(state)
        if not slack_mirror_is_paused(state, session_key):
            slack_reply_client(
                state, session_key, slot._slack_channel, turn=turn, notice=APPROVAL_NOTICE
            )
    # A thread an app linked takes the prompt only while a post of the app's there would
    # pass. Asked here, BEFORE the card's future exists, as the reconnect wait is. The
    # answer is for the destination the slot holds when the ask returns, and there is no
    # await from there to the post below, so the destination asked is the one posted to.
    _approval_link_withheld = bool(
        "resolved" not in perm_meta
        and _override_offer is None
        and slot._slack_linked
        and slot._slack_channel
        and slot._slack_thread_ts
        and state.slack_client
        and await slack_approval_withheld(turn, slot)
    )
    permission_row = slot.append(
        "permission",
        f"{_child_lf_warning}{_safe_title}" if _child_lf_warning else _safe_title,
        json.dumps(perm_meta),
    )
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[str] = loop.create_future()
    crew_tool_data.hold_ask(fut, _shown_ask)
    if _override_offer is not None:
        # The card shows its rule key redacted; a YOLO sweep reads the stop of the
        # rule that drew it by the exact key, kept with the future in memory only.
        hold_exact_key(fut, _override_offer.key)
    slot.register_approval(str(event.request_id), fut, permission_row)
    if _wake_unasked:
        # Settled before any slots update, so no window ever counts it as waiting.
        fut.set_result("rejected")
    elif _desktop_declined or approval_declined(session_key):
        # A desktop agent request whose run is not running or paused is declined as a
        # stop declines it. Asked again here, with no await since the registration,
        # because the person's Stop may have rejected the pending approvals while
        # this request was on its way to the row.
        perm_meta.setdefault("resolved", "rejected")
        slot._approval_stopped.add(str(event.request_id))
        fut.set_result("rejected")
        from kiro_crew.computer_use.desktop_agent import approval_declined_as_ended

        if approval_declined_as_ended(session_key):
            # Nobody's act: the request had ended, so the model is told that, never
            # that the person refused the call. A stop for this chat keeps no cause.
            from kiro_crew.deny_notice import DENY_CAUSE_DESKTOP_RUN_ENDED

            _host_deny_cause = DENY_CAUSE_DESKTOP_RUN_ENDED
            _host_deny_reason = "the desktop request had already ended"
    elif _stop_overtook or (_fabric_on and slot._stopping):
        # Read again: the Stop may have landed on an await above, before this future.
        perm_meta.setdefault("resolved", "rejected")
        slot._approval_stopped.add(str(event.request_id))
        fut.set_result("rejected")
    from kiro_crew.tracing import steps as trace_steps

    # Answerable from here: its trace span starts now, though it opens below beside
    # the crew-log request, after the cancellable Slack post (tracing/steps.py).
    _trace_asked = trace_steps.asked_now()
    _decision_id = (
        "" if "resolved" in perm_meta else open_slot_approval(state, slot, str(event.request_id))
    )
    # Push via global SSE AFTER registering the future, so the
    # slot dict reflects pending_approval=true and Board cards
    # move into the Blocked lane without a browser refresh.
    state.push_slots_update()
    # Mirror the prompt to the linked Slack thread so a user driving
    # this session from Slack can actually answer it. Without this,
    # the prompt only renders in the dashboard and a Slack-only user
    # never sees it — the turn then parks here for the whole approval
    # window, holding the slot lock and silently dropping inbound
    # messages.
    # The Slack click resolves THIS future on this slot (request ids recur
    # across slots); we remain the sole caller of approve_tool/reject_tool below.
    _slack_approval_ts: str | None = None
    if (
        # A row pre-declined at its append is not mirrored. The
        # post is the one cancellable await between the future's
        # registration above and the ``try``/``finally`` below
        # that pops it, and its ``except Exception`` cannot see
        # the ``CancelledError`` a turn ceiling raises inside it:
        # a pre-declined prompt that went through the post could
        # leave a future nothing resolves -- the Board keeps the
        # session Blocked and Continue answers 409 until a reload
        # or a slot switch rejects it -- for a card the
        # ``finally`` would delete the moment the post returned.
        # Skipping the post leaves nothing on this path that
        # awaits before that ``finally``, so the decline is
        # recorded and the future popped exactly as the
        # interactive path does it.
        "resolved" not in perm_meta
        # An override is answered on the dashboard alone.
        and _override_offer is None
        and slot._slack_linked
        and slot._slack_channel
        and slot._slack_thread_ts
        and state.slack_client
        # An approval prompt is turn output too, and it asks for a
        # decision. Posting one into a thread the user disconnected
        # would solicit an answer where they are not looking;
        # the dashboard carries the same prompt.
        and not slack_mirror_is_paused(state, session_key)
        # Nor into a thread an app linked whose rules withhold it (asked above).
        and not _approval_link_withheld
    ):
        try:
            # A Slack Code channel's own session posts top-level,
            # where its replies go (the mirror's own rule, read
            # from the same helper); every other linked thread
            # keeps threading under ``_slack_thread_ts``.
            _approval_thread = code_channel_post_thread(slot._slack_channel, slot._slack_thread_ts)
            # A Conductor thread's own conductor offers "Trust this thread", as
            # its workers' cards do; the click's owner gates decide the grant.
            from kiro_crew.slack.code_channels.thread_runtime import (
                conductor_thread_of as _conductor_thread_of,
            )

            try:
                _thread_trust = (
                    _approval_thread is not None and _conductor_thread_of(slot) is not None
                )
            except Exception:
                # Never let the offer cost the prompt its delivery.
                _thread_trust = False
            # Imported here: this body runs on the chat runner module's globals.
            from kiro_crew.slack.turn_requester import turn_requester as _slack_turn_requester

            _slack_approval_ts = await post_linked_approval(
                state.slack_client,
                slot._slack_channel,
                _approval_thread,
                event.request_id,
                session_key,
                (f"{_slack_lead}{event.title}" if _slack_lead else event.title),
                event.tool_input or "",
                # The identity as the event carries it: the Slack card names the
                # server only when the flag proves the pair.
                mcp_server_name=event.mcp_server_name,
                tool_name=event.tool_name,
                mcp_identity_trusted=event.mcp_identity_trusted,
                slot_key=slot.key,
                future=fut,
                channel_trust=_approval_thread is None or _thread_trust,
                thread_trust=_thread_trust,
                # No other grant's button beside a yes that covers the session.
                offer_trust=not turn._session_kinds,
                # The shared user whose message alone opened this turn may answer
                # its own call too. A code channel's own session stays the owner's,
                # and so does a child's call: a background child can outlive the
                # turn that started it and ask under a later one. Only a backend
                # that marks its children's calls can tell them apart
                # (``child_calls_marked``, as ``deny_override`` requires).
                requester=(
                    _slack_turn_requester(slot)
                    if _approval_thread is not None
                    and getattr(event, "child_calls_marked", False) is True
                    and not getattr(event, "sub_session_id", "")
                    and not getattr(event, "native_child_call", False)
                    else ""
                ),
            )
            if _slack_approval_ts is None and not fut.done():
                # Delivery failed — do not park for the whole
                # approval window.
                # Resolve the future now (reject) and tell the user
                # the prompt could not be delivered, so they retry
                # rather than wait. The dashboard still rendered the
                # prompt, so a dashboard user could also answer; but
                # resolving keeps a Slack-only user from being stuck.
                # The card is retired on every window by the
                # ``approval_resolved`` frame the ``finally`` sends
                # the moment this decline is recorded.
                logger.warning(
                    "Linked approval delivery to Slack failed; auto-rejecting tool %r",
                    _log_title,
                )
                slot.append(
                    "assistant",
                    "\u26a0\ufe0f A tool approval was required but I couldn't post it to "
                    "this Slack thread, so I auto-declined it. Please retry, or "
                    "approve from the dashboard.",
                    "msg msg-a",
                    meta={HOST_DECLINE_CAUSE_META_KEY: DENY_CAUSE_APPROVAL_UNDELIVERABLE},
                )
                state.push_slots_update()
                fut.set_result("rejected")
                _host_deny_cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
                _host_deny_reason = "the approval prompt could not be delivered to Slack"
            elif _slack_approval_ts is None:
                # Delivery failed, but the dashboard answered the
                # prompt while the post was in flight: that answer
                # stands, the runner declines nothing, and the user
                # gets no notice saying the prompt was auto-declined.
                logger.warning(
                    "Linked approval delivery to Slack failed after the prompt "
                    "was answered from the dashboard; keeping that answer for "
                    "tool %r",
                    _log_title,
                )
        except Exception:
            # Any failure before the future is resolved (ImportError,
            # post_linked_approval raising, slot.append/push raising in
            # the delivery-failure branch) would otherwise fall through
            # to the approval wait_for with an unresolved future and wedge
            # the turn. Auto-reject so the turn unblocks,
            # mirroring the _slack_approval_ts is None branch.
            logger.warning("Error mirroring approval prompt to Slack", exc_info=True)
            if not fut.done():
                fut.set_result("rejected")
                _host_deny_cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
                _host_deny_reason = "the approval prompt could not be delivered to Slack"
    # A worker that a Slack Code channel's session created asks in that
    # channel too (top-level, owner-only); the dashboard prompt stays.
    # Started, not awaited: nothing here may await before the `try`. An override
    # is answered on the dashboard alone, as the linked mirror above rules: a
    # Slack Approve would be read as a decline.
    _worker_relay = (
        start_worker_approval_relay(
            state,
            slot,
            session_key,
            event.request_id,
            # The same title the linked card carries, warning included.
            (f"{_slack_lead}{event.title}" if _slack_lead else event.title),
            event.tool_input or "",
            fut,
            perm_meta=perm_meta,
            linked_ts=_slack_approval_ts,
            # The card names the proven MCP server/tool, as the linked card does.
            mcp_server_name=event.mcp_server_name,
            tool_name=event.tool_name,
            mcp_identity_trusted=event.mcp_identity_trusted,
        )
        if _override_offer is None
        else None
    )
    # Pre-seeded so the `finally` backstop below is total over EVERY
    # exit from the await — including CancelledError, which slot
    # deletion / cleanup endpoints raise by cancelling slot.task.
    # Assigning only inside try/except would leave `outcome` unbound
    # on that path: the finally would raise UnboundLocalError,
    # replacing the CancelledError with a spurious exception and
    # skipping both the message marking and the Slack cleanup —
    # reintroducing the orphan-card bug on the cancel path.
    # "rejected" is the correct reading: a cancelled turn never
    # obtained consent.
    #
    # The wait below first consumes an answer that ALREADY arrived
    # (``fut.done()``): the row was published before the Slack post
    # and a person can answer it while the post is in flight, and
    # the window is computed only after the post from the budget
    # left then. Without that read, a post slow enough to exhaust
    # the budget let the no-budget decline overrule a decision the
    # resolver had already recorded and answer the model with a
    # rejection the transcript shows as approved. The
    # delivery-failure arms above guard their own auto-reject the
    # same way (``if not fut.done()``).
    outcome = "rejected"
    # Per-SLOT, not the global config: `approval_timeout_for` is what
    # gives an app-owned worker with no human responder the background
    # deny-fast instead of parking for the attended window and being
    # denied anyway. See DashboardState.approval_timeout_for.
    #
    # But it is only ONE of the two bounds. `approval_timeout_for`
    # returns a flat constant, so on its own it can outlive the turn
    # it belongs to: the attended 7200s dwarfs the configurable
    # `tool_approval_timeout_secs()` (600s by default), and neither is
    # clamped to what is LEFT of a long agentic turn. The outer
    # `_bounded_turn` then cancels first and the timeout branch below
    # never runs — no card, no decline line, just a turn that dies
    # mid-prompt. Taking the MINIMUM keeps both properties: the
    # unattended deny-fast, and the double bound (ceiling and
    # remaining budget) that `tool_approval_timeout_secs` applies —
    # including its 0.0, which is what the no-budget branch reads.
    # Recorded before the window computation below, and deliberately
    # not at the future's registration further up. Everything between
    # the two is cancellable -- the Slack mirror awaits a network post,
    # and its `except Exception` cannot catch the CancelledError that
    # slot deletion raises -- so an entry written up there could escape
    # the try below entirely and leave a request that is never decided,
    # in a file nothing rewrites. Written here the pair is bound by
    # control flow: nothing between this call and that `try` awaits, so
    # either both halves land or neither does. The trade is that a
    # prompt cancelled during its Slack delivery goes unrecorded, which
    # is a fact the log is missing rather than a pair it gets wrong. It
    # is still before the decision on every surviving path, including
    # the delivery failure that auto-decides above: that branch only
    # resolves the future, and no decision is recorded until this try's
    # `finally`.
    #
    # The source pin on this branch is `test_refusal_inband_notice.py`'s: it
    # anchors on the timeout card's call, not on the window assignment below.
    crew_log_emit.on_approval_requested(
        _crew_log_sid,
        _crew_log_turn_no,
        approval_id=str(event.request_id),
        tool=event.tool_name or "",
        reason=event.title or "",
    )
    # Its span, closed beside the decision below; never awaits.
    _trace_approval = trace_steps.approval_opened(
        str(event.request_id),
        session_key=session_key,
        tool_call_id=event.tool_call_id or "",
        since=_trace_asked,
    )
    _approval_window = min(state.approval_timeout_for(slot), tool_approval_timeout_secs())
    # Whether turning YOLO on would have answered this prompt, for the timeout
    # card's advice. Read before the wait from what is already in scope. Not when
    # YOLO is already active, since the prompt still reached a person (the grant
    # does not reach this chat, or skipped this call); not when policy does not
    # permit YOLO, which then cannot be turned on; not when YOLO draws this card too (a
    # card's turn, an organisation's web ``ask``, a rule held for a person).
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.security.deny_scope import STOP_YOLO, applies_in

    _yolo_covers = not (
        # A chat's own YOLO counts only when it is this chat's.
        (
            state.is_yolo_active()
            and (chat_yolo.scope() == chat_yolo.SCOPE_GATEWAY or state.yolo_reaches(slot))
        )
        or not yolo_policy_permits()
        or not grant_answers.yolo_would_answer(
            slot, turn, override_card=_override_offer is not None
        )
        or (_override_offer is not None and applies_in(_override_offer.stop, STOP_YOLO))
    )
    _unattended_wait = slot.unattended
    _approval_card: str | None = None
    try:
        if _wake_unasked:
            # Declined with no await, so no answer can land while the approval is
            # registered; the linked thread is told after the rejection is sent.
            logger.warning("Declining approval for %r: a Bot's job wake turn", _log_title)
            _approval_card = _bg_tasks.WAKE_DECLINE_NOTICE
            _host_deny_cause = DENY_CAUSE_BOT_WAKE_NO_ASKER
            _host_deny_reason = _bg_tasks.WAKE_DECLINE_REASON
            if _override_offer is not None:
                # A deny-rule override card: the host decline names the rule's refusal too.
                _host_deny_reason += f" (a rule also refused it: {_override_offer.reason})"
        elif fut.done():
            outcome = fut.result()  # answered during the Slack post; see above
        elif _approval_window <= 0:
            # Too little of the turn left to both wait and report.
            # Waiting anyway guarantees the ceiling fires first and
            # relabels the unanswered approval as a turn timeout.
            logger.warning(
                "Declining approval for %r without waiting: no turn budget left",
                _log_title,
            )
            _approval_card = format_approval_no_budget_card()
            _host_deny_cause = DENY_CAUSE_APPROVAL_NO_BUDGET
            _host_deny_reason = "the turn had no budget left to wait for approval"
        else:
            # Only a prompt that will really wait is bridged: one declined above for
            # lack of budget, or already answered, is not pending. One plain call,
            # never awaited, inside the try whose finally cleans the approval up.
            from kiro_crew.messaging.renderer import trusted_mcp_identity
            from kiro_crew.notifications.bridge_approval_note import schedule_pending_approval

            schedule_pending_approval(
                state,
                fut,
                slot_key=slot.key,
                session_key=session_key,
                request_id=str(event.request_id),
                tool_title=event.tool_name or "",
                session_title=slot.display_title,
                slack_card=_slack_approval_ts is not None,
                # A yes there covers this one call, whatever the card's own button covers.
                approval_detail="\n".join(
                    filter(
                        None,
                        [person_ask.soft_card_text(_soft_mark), event.tool_input or event.title],
                    )
                ),
                # The host's high-risk line once more, as a field of its own: a sink
                # that hides the input still shows it, and tool input cannot spell it.
                approval_risk=person_ask.soft_card_text(_soft_mark),
                # The proven MCP server and tool, as the linked Slack card names them.
                mcp_identity=trusted_mcp_identity(event),
                # An override card is answered on the dashboard alone, and an
                # unverified child request shows only agent-authored text.
                answerable=_override_offer is None and not _child_lf_warning,
                ttl_s=_approval_window,
                crew_log_session=_crew_log_sid,
                turn=_crew_log_turn_no,
            )
            # The chat's own Crew API stream: ``approval.requested`` once the request
            # has its ``apr_`` id, and ``approval.decided`` once the index stored its
            # end. Only a prompt that waits is announced: one declined or answered
            # above is unregistered before its record could be read.
            from kiro_crew.dashboard import crew_api_chat_events

            crew_api_chat_events.approval_raised(state, slot, str(event.request_id), fut)

            def _answer_by_session() -> None:
                if state.resolve_slot_approval(
                    slot, str(event.request_id), True, expected_future=fut, by_session=True
                ):
                    _by_session.append(True)

            # A yes to the same kinds on a sub-agent's card answers this one, on a turn an
            # earlier yes may answer.
            _shared = turn._session_kinds if takes_answers(slot, turn) else ()
            with session_approvals.answered_with(slot, _shared, _answer_by_session):
                outcome = await asyncio.wait_for(fut, timeout=_approval_window)
    except asyncio.TimeoutError:
        outcome = "rejected"
        # Name the real cause: an unanswered prompt is otherwise
        # indistinguishable from a generic turn timeout whenever the
        # window outlives the turn ceiling and the turn dies first
        # — an unattended run burns the full ceiling and the user
        # is never told an approval was waiting.
        logger.warning(
            "Tool approval for %r went unanswered for %.0fs; declining",
            _log_title,
            _approval_window,
        )
        # Named as ``_note_override_used`` names it: redacted, then labelled.
        _override_rule = (
            deny_key_note_label(_redact_display_text(_override_offer.key))
            if _override_offer is not None
            else ""
        )
        _approval_card = format_approval_timeout_card(
            _approval_window, yolo_covers=_yolo_covers, rule=_override_rule
        )
        _host_deny_cause = DENY_CAUSE_APPROVAL_TIMEOUT
        _host_deny_reason = (
            "the approval prompt went unanswered for " f"{max(1, round(_approval_window))}s"
        )
        # The in-band correction for this expired prompt is
        # steered ONCE at the shared reject branch below, keyed on
        # _host_deny_cause — the same site that corrects the other
        # host auto-declines (no budget, Slack delivery failure).
        # Steering here as well would tell the model the same fact
        # twice in one turn.
        if _unattended_wait:
            # The card is for the human; this line is for the AGENT.
            # A denial it cannot read makes it retry the same tool
            # forever, because nothing in its transcript explains the
            # refusal.
            slot.append(
                "assistant",
                "\u26a0\ufe0f A tool needed approval and no one answered within "
                f"{int(_approval_window)}s, so it was declined. This session is "
                "running unattended — ask for the permission you need instead of "
                "retrying the same call.",
                "msg msg-a",
            )
        # Tell any monitoring loop bound to this slot that a cycle
        # could not obtain approval. This branch IS the evidence a
        # reactive stop needs: the prompt ran its full window with no
        # decision, which an auto-approved tool never reaches. The
        # loop stops on its next wake instead of spending the rest of
        # its cap on cycles that cannot act. Best-effort and
        # non-blocking — a monitoring convenience must never change
        # how this turn's denial is reported.
        try:
            from kiro_crew.autonudge import (
                get_instance as _autonudge_get,  # circular: autonudge -> dashboard.chat -> chat_runner
            )

            _autonudge = _autonudge_get()
            if _autonudge is not None:
                _autonudge.notify_approval_stalled(slot.key)
        except Exception:
            logger.debug("autonudge.notify_approval_stalled failed", exc_info=True)
        # The card above reaches only someone looking at this session.
        # The bell note reaches the rest of the dashboard. It carries no
        # publisher session, so muting this session does not hide it:
        # it is a gateway report about the session, not the session's
        # own note.
        try:
            state.notify(
                "agent",
                APPROVAL_EXPIRED_NOTE_TITLE,
                format_approval_expired_note(
                    event.tool_name or "", slot.display_title, _approval_window
                ),
                meta={"slot": slot.key},
            )
        except Exception:
            logger.warning("approval-expiry notification failed", exc_info=True)
    except asyncio.CancelledError:
        # The task itself was cancelled (slot deletion, shutdown) while
        # the prompt was still open. The decision is host-driven, not a
        # person's; flag it so the ``finally`` attributes it to the host
        # rather than emitting an anonymous rejection, then re-raise so
        # the cancellation is never swallowed.
        _host_cancelled = True
        raise
    finally:
        # Turning YOLO on answered this card (``grant_answers``): no person did,
        # so the approval below pins nothing and is audited as YOLO's.
        _swept_by_yolo = swept_by_yolo(permission_row)
        # The grant that answered it with no press on this card.
        _granted_by = "yolo" if _swept_by_yolo else ANSWERED_BY_SESSION if _by_session else ""
        # Turning a mode on, or a card's own Trust press, answered it: not this card's yes.
        _swept_by_mode = bool(_granted_by) or answered_by_a_mode(permission_row)
        _session_yes = session_approvals.is_session_yes(fut)
        if _override_offer is not None:
            # Only the owner's own override click approves this card; every
            # other answer, a trust sweep's "approved" included, refuses.
            outcome, _override_offer.scope = override_decision(outcome)
        if _approval_card is not None:
            try:
                # Stays English: ``_approval_card`` is the approval formatter's
                # own output (the tool and its decision), carried verbatim.
                slot.append(
                    "error",
                    _approval_card,
                    "msg msg-err",
                    meta={HOST_DECLINE_CAUSE_META_KEY: _host_deny_cause},
                )
            except Exception:
                logger.debug("Failed to render approval card", exc_info=True)
        _owns_approval = slot.unregister_approval(str(event.request_id), fut)
        # Taken on every path out, so a reason never outlives its request.
        _rejection_reason = slot.take_rejection_reason(str(event.request_id), fut)
        if _owns_approval and _decision_id:
            settle_slot_approval(state, _decision_id, fut, withdrawn=_host_cancelled)
        # The decision is final here and nowhere earlier: every path
        # out of the await above converges on this ``finally`` -- the
        # human's answer, the window expiring, the no-budget decline,
        # a failed Slack delivery, and a cancelled turn. Recording it
        # at the one convergence point is what keeps a single request
        # from being closed twice under two seqs.
        #
        # ``by`` is written only for a decision the HOST made, which
        # is the one attribution this site can prove:
        # ``_host_deny_cause`` is set exactly by the gateway's own
        # auto-declines, ``_host_cancelled`` marks the task being
        # cancelled out from under an open prompt, and
        # ``_approval_stopped`` carries the ids a STOP rejected. A
        # decision that arrived through the future by none of those
        # routes came from a person at the dashboard or in Slack and
        # this site cannot tell which, so it names nobody rather than
        # guessing "user".
        #
        # A stop resolves the future with an ordinary "rejected" and
        # raises nothing, so it is invisible to both flags; the id is
        # recorded where the stop resolves the future instead. Read
        # ONCE and discarded here, so a later human rejection on this
        # slot cannot inherit the host attribution. No ``cause`` is
        # written for it: the cause vocabulary is the user-facing
        # denial-message set whose lookup falls back to the policy
        # text, so borrowing a name from it would put a sentence about
        # policy in front of someone who simply pressed Stop.
        _approval_id = str(event.request_id)
        _host_stopped = _approval_id in slot._approval_stopped
        slot._approval_stopped.discard(_approval_id)
        #
        # ``decision`` is the coarse ledger enum, not the resolving
        # surface's wording: the future can carry ``approved_trust_reads``
        # (a scoped-trust approval), which the schema does not list, so
        # it folds to ``approved`` here -- the same reading the UI-mark
        # below takes. Emitting an unlisted value is schema-refused and
        # drops the closer entirely. ``rejected_once`` IS in the enum,
        # so it is carried through as itself: the UI-mark below keeps
        # that outcome distinct too, and folding it into ``rejected``
        # would discard a distinction both the schema and this site's
        # own paths hold.
        if outcome in ("approved", "approved_trust_reads"):
            _crew_log_decision = "approved"
        elif outcome == "rejected_once":
            _crew_log_decision = "rejected_once"
        else:
            _crew_log_decision = "rejected"
        crew_log_emit.on_approval_decided(
            _crew_log_sid,
            _crew_log_turn_no,
            approval_id=_approval_id,
            decision=_crew_log_decision,
            by=("host" if (_host_deny_cause or _host_cancelled or _host_stopped) else ""),
            cause=_host_deny_cause,
        )
        trace_steps.approval_closed(
            _trace_approval,
            approved=_crew_log_decision == "approved",
            by=trace_steps.decided_by(
                host=_host_cancelled or _host_stopped, cause=_host_deny_cause
            ),
        )
        # The same attribution decides the approval hold: a decision
        # no host route made came from a person, and a loop paused for
        # approval on this slot resumes because someone is back.
        if not (_host_deny_cause or _host_cancelled or _host_stopped):
            from kiro_crew.autonudge import release_approval_hold_for

            release_approval_hold_for(slot.key, why="an approval was answered")
            # The same person answer is what a worker's "waits on an approval"
            # report asked for: record it on the worker's item, so its "needs
            # you" clears without waiting for the worker's next report.
            from kiro_crew.dashboard.handlers import work_ledger

            work_ledger.note_approval_answered(state, slot.key)
        # Backstop: the future is now gone, so the permission
        # message MUST NOT be left reading pending — the UI would
        # keep rendering an approval bar whose every button answers
        # 404, and a history reload would resurrect it. The primary
        # resolvers (HTTP slot-approve, Slack click) already mark it
        # and record richer decisions like "trust"/"yolo", so only
        # write when still pending. This is the sole marker for the
        # paths that resolve the future in-process: the approval
        # timeout above (2h attended / 180s unattended), the
        # Slack-delivery auto-reject branches, and a no-budget
        # decline the pre-check at the row's append did not already
        # write into the row. The ``approval_resolved`` frame below
        # is what retires the card on every window for those paths.
        _approved = outcome in ("approved", "approved_trust_reads")
        if _owns_approval and _mark_permission_resolved(
            [permission_row],
            str(event.request_id),
            "approved" if _approved else "rejected",
            only_if_pending=True,
        ):
            slot._dirty = True
            # Imported here: the runner does not bind this helper.
            from kiro_crew.dashboard.interaction_coordinator import native_resolution_target

            _resolved_mid = row_mid(permission_row)
            state.broadcast_ws(
                "approval_resolved",
                {
                    "id": str(event.request_id),
                    "approved": _approved,
                    # Keys the frame for the slot-scoped WS gate.
                    "slot": slot.key,
                    # The runner's own request, named by its row.
                    **native_resolution_target(_resolved_mid),
                },
            )
            state.push_slots_update()
        elif _owns_approval and "resolved" in perm_meta:
            # A row born resolved (the no-budget pre-check at its
            # append) needs neither the mark nor an
            # ``approval_resolved`` frame -- but the future it
            # registered is gone only now, and the slots snapshot
            # that announced pending_approval=true has to be
            # superseded or the Board keeps the session Blocked.
            state.push_slots_update()
        # Clean up the Slack prompt: remove the registry entry and
        # delete the buttons message now the decision is in.
        if _slack_approval_ts is not None:
            try:
                resolve_linked_approval(slot._slack_channel, _slack_approval_ts)
                # A code-channel card its Trust answered says so in
                # place; every other card goes once decided.
                # A reconnect may have taken the client the card posted with.
                await wait_for_slack_reconnect(state)
                if state.slack_client and not keep_code_channel_card(
                    slot._slack_channel, _slack_approval_ts
                ):
                    await state.slack_client.delete_message(slot._slack_channel, _slack_approval_ts)
            except Exception:
                logger.debug(
                    "Failed to clean up linked Slack approval message",
                    exc_info=True,
                )
        # A relayed worker card says how it was answered (never raises).
        await finish_worker_approval(
            _worker_relay,
            outcome,
            deny_cause=_host_deny_cause,
            host_ended=bool(_host_cancelled or _host_stopped),
        )
    if (
        _override_offer is not None
        and not _wake_unasked
        and (
            outcome != "approved"
            or not deny_override_enabled()
            # Turning YOLO on answered it, but the rule is now at the YOLO stop.
            or (_swept_by_yolo and await asyncio.to_thread(applies_under_yolo, _override_offer.key))
        )
    ):
        # Declined, timed out, answered by anything but an override click, or
        # agent.deny_override turned off while the card was showing: the
        # call is refused as the policy refusal it was, never as a person's
        # "User denied", and it starts no batch cascade, as before the card.
        await _refuse_overridden_call(
            turn, event, _override_offer.reason, why="deny_override_declined"
        )
        return _Flow.CONTINUE
    if outcome == "approved_trust_reads":
        slot._trust_reads = True
        # A person chose this slot's mode: its creator's changes stop reaching it.
        slot._posture_inherited = False
        from kiro_crew.dashboard import mode_scope

        # On disk before the approved call runs; a refused write raises the not-saved notice.
        await mode_scope.record_or_notify(state)
        # A Kiro Workflows step that asked under this chat's previous mode is
        # judged again. The answer approves this one request and no other held
        # call, the chat's own or a step's.
        from kiro_crew.dashboard.kas_workflow_triggers import recheck_step_approvals

        await recheck_step_approvals()
        outcome = "approved"
    if outcome == "approved" and _override_offer is not None:
        # The click lets the named rule step aside, not the whole gate: judge the
        # call again with its key waived, so any other rule still refuses, but one of a
        # kind this yes covers for the session, or one the chat's mode answers.
        _covered = turn._session_kinds if _override_offer.scope == "session" else ()
        # What only a person could answer is answered: a further rule meets the mode the
        # chat is on now, and only a card's turn still takes none.
        turn._no_auto_approve = turn._card_origin
        turn._grant = turn_grant(state, slot, turn)
        _still_denied, _next_offer = await _judge_past_rules(
            turn,
            event,
            _override_offer,
            lambda key, stop: (
                ANSWERED_BY_SESSION
                if deny_kind(key) in _covered
                else override_answered_by(state, slot, turn, key, event, stop=stop)
            ),
        )
        if _next_offer is not None and turn._grant and slot_takes_chat_mode(slot):
            # The command also breaks a rule that needs its own yes: under a mode this one
            # is kept, and that rule's card is drawn with the ones passed waived for the call.
            if not _swept_by_mode:
                _keep_session_answer(turn, _override_offer, _session_yes)
            turn._deny_override = _next_offer
            turn._session_kinds = ()
            _note_deny_kind(turn, _next_offer.key)
            return await _on_permission_prompt(turn, event)
        if _still_denied is not None:
            # Nothing is kept: a session override is stored only for a call the
            # second judgement allowed, so a refused call leaves no waiver behind.
            await _refuse_overridden_call(
                turn,
                event,
                (_still_denied.reason or "blocked").strip(),
                why="deny_override_still_denied",
            )
            return _Flow.CONTINUE
    if outcome == "approved" and not _swept_by_mode:
        # Kept on the slot only now, after an override's second judgement allowed the
        # call it was granted for (the owner's ruling); a later hook or transport
        # refusal of this call does not take the scope back.
        _keep_session_answer(turn, _override_offer, _session_yes)
    if outcome == "approved":
        try:
            validated_tool = _validate_tool_name(
                event.title,
                is_shell=event.is_shell,
                canonical_name=event.tool_name,
            )
        except ValueError as e:
            await _reject_invalid_tool(
                client,
                slot,
                event,
                session_key=session_key,
                error=e,
                metadata={"reason": "interactive"},
                refusal_reasons=_refusal_reasons,
                refusal_notices=_refusal_notices,
                state=state,
            )
            return _Flow.BREAK
        # When the gate fired this call's PreToolUse hooks before the card and they
        # passed, the answer does not run them a second time. A deny-rules override
        # card is drawn before that fire, and with no context builder the gate never
        # runs, so those calls fire them here.
        pre_hook_results: list[str] = []
        if not turn._pre_tool_hooks_fired:
            _parsed_input = hook_tool_input(
                event.raw_tool_params,
                event.tool_input,
                mcp_server=event.mcp_server_name,
                tool_identity=event.tool_name,
            )
            try:
                pre_hook_results = await _fire(
                    turn,
                    HOOK_EVENT_PRE_TOOL_USE,
                    tool_name=validated_tool,
                    tool_input=_parsed_input,
                    tool_id=event.harness_tool_id,
                    tool_identity=event.tool_name,
                    mcp_server=event.mcp_server_name,
                )
            except Exception as hook_exc:
                await _reject_hook_error(
                    client,
                    slot,
                    event,
                    session_key=session_key,
                    error=str(hook_exc),
                    metadata={"reason": "interactive"},
                    refusal_reasons=_refusal_reasons,
                    refusal_notices=_refusal_notices,
                    state=state,
                )
                return _Flow.BREAK
        if _pre_tool_hooks_should_block(pre_hook_results):
            await _reject_hook_blocked(
                client,
                slot,
                event,
                session_key=session_key,
                pre_hook_results=pre_hook_results,
                refusal_reasons=_refusal_reasons,
                refusal_notices=_refusal_notices,
                metadata={"reason": "interactive"},
                refusal_causes=turn._refusal_causes,
            )
        else:
            # BEFORE approve_tool, not after: the approval response
            # is what starts execution, so a file swapped in that
            # window would be the one pinned -- recording a file the
            # human never saw. Off-loop because it digests the file.
            #
            # Scope kept to `cmd`, the command _on_permission_request's
            # tiers also extract. Falling back to `event.shell_command` would
            # stop a structured approval of a non-system program from
            # re-prompting, but that wider form is an undisclosed
            # persistent grant: between "prompts once more than it
            # needs to" and "records an identity from a surface the
            # human may not read as durable", the extra prompt is the
            # safe side, so the narrower form is the one that ships.
            #
            # `is_shell` is tested explicitly because
            # `extract_bash_command` reads a `command` key out of ANY
            # structured input and falls back to the raw string, so a
            # NON-shell MCP call carrying `{"command": "gh ..."}` would
            # otherwise mint a witness for the shell program `gh` --
            # a durable grant from an approval that was never about
            # running `gh` at all. Same reason the trusted-pattern tier
            # in _on_permission_request tests it.
            if event.is_shell and cmd and not _granted_by:
                await asyncio.to_thread(
                    pin_human_approval,
                    cmd,
                    shell_loads_no_profile=getattr(event, "shell_loads_no_profile", False) is True,
                )
            # The transport floor judges the call again, so it gets the keys the
            # gate was judged with: an override's, or the session's overrides
            # (none for almost every call, which then goes through unchanged).
            _floor_waivers = (
                {"deny_waivers": _override_waivers(turn, _override_offer)}
                if _override_offer is not None
                else _deny_waiver_kwargs(turn)
            )
            # This click made the site grant (none covered the call when the card
            # was drawn, one does now): the op route checks the tab is still on
            # that host. A plain approval runs as it always has.
            if not _site_granted_before and browser_host_trust.site_grant_covers(_trust_key, slot):
                browser_host_trust.note_host_approval(
                    session_key, _trust_key, event.raw_tool_params
                )
            approval_sent = await client.approve_tool(event.request_id, **_floor_waivers)
            if approval_sent is False:
                _audit_approve_refused(turn, sel, event)
                return _Flow.CONTINUE
            _wt_note_approved(turn, event)
            if _override_offer is not None:
                # Written only once the transport took the approval: the line says
                # a call ran with a security rule stepped aside.
                _note_override_used(slot, _override_offer)
            _approved_title = _redact_display_text(event.title)
            slot.append(
                "tool",
                tool_row("approved", _approved_title),
                "msg msg-tool",
                meta=_tool_meta(event),
            )
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name=_approved_title,
                tool_kind=event.tool_kind,
                outcome="auto_approved" if _granted_by else "approved",
                request_id=event.request_id,
                metadata=(
                    {"reason": _granted_by or "interactive"}
                    if _override_offer is None
                    else {
                        "reason": "deny_override",
                        "scope": _override_offer.scope,
                        "rule": _redact_display_text(_override_offer.key),
                        **({"answered_by": _granted_by} if _granted_by else {}),
                    }
                ),
            )
            # After the audit row and the transcript row: a turn cancelled while
            # the note is steered must not lose the approval's record.
            await _steer_pre_tool_hook_notes(turn)
    else:
        # Explain WHY when the command tripped the read-only safety
        # gate, so the pill reads "Cancelled due to unsafe shell
        # pattern …" instead of the bare adapter default.
        # unsafe_bash_reason() embeds fragments of the LLM-supplied
        # command (base name / pipe target), so redact it — and the
        # title — before it reaches the dashboard or SEL metadata.
        _safety_reason = unsafe_bash_reason(cmd) if cmd else ""
        if _safety_reason:
            _safety_reason, _ = redact_exfiltration_urls(_safety_reason)
            _safety_reason, _ = redact_credentials(_safety_reason)
        _safe_reject_title, _ = redact_exfiltration_urls(event.title)
        _safe_reject_title, _ = redact_credentials(_safe_reject_title)
        # Audit FIRST, before the rejection goes on the wire (see
        # _reject_hook_blocked): a stalled ACP reader cancels this
        # coroutine at the turn deadline, and an SEL write sequenced
        # after the await never runs.
        sel().log_tool_invocation(
            session_key=session_key,
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name=_safe_reject_title,
            tool_kind=event.tool_kind,
            outcome="rejected_once" if outcome == "rejected_once" else "rejected",
            request_id=event.request_id,
            # A host decline is nobody's answer: the row names the host's cause
            # (an expired prompt as the headless funnel's does), not the person's
            # no or the read-only allowlist, which only says why a card was shown.
            metadata={
                "reason": (
                    "approval_expired"
                    if _host_deny_cause == DENY_CAUSE_APPROVAL_TIMEOUT
                    else _host_deny_cause or _safety_reason or "interactive"
                )
            },
        )
        # Host-originated auto-declines (approval timeout, no
        # turn budget, Slack delivery failure) funnel into this
        # shared reject, where kiro-cli's "User denied tool
        # execution" is FALSE: nobody judged the call. Each arm
        # records its cause upstream where it is known; this one
        # steer, gated on that provenance, corrects the attribution
        # for whichever arm declined — BEFORE the rejection goes on
        # the wire, because the still-unanswered permission request
        # is what keeps the notice queued instead of dropped.
        #
        # A THROWAWAY list, deliberately not _refusal_notices: these
        # paths append no _refusal_reasons entry (a host
        # auto-decline is answered as an ordinary rejection, never
        # by a recovery continuation), and
        # should_queue_refusal_recovery compares the two lists by
        # COUNT, not by pairing. No slot/state either: the cards the
        # arms render are already the human's explanation, so the
        # display row the policy paths add would paint the same
        # event twice.
        # A host auto-decline sends Crew's own reason (KAS only): the tool
        # result then says "not the user" itself, and the notice says so. It
        # never becomes _sent_reason below, so nothing treats it as someone's words.
        _host_reason = (
            host_reject_kwargs(event, _host_deny_reason, cause=_host_deny_cause).get("reason", "")
            if _host_deny_cause
            else ""
        )
        if _host_deny_cause:
            await _steer_policy_notice(
                client,
                _safe_reject_title,
                _host_deny_reason,
                [],
                cause=_host_deny_cause,
                reason_sent=bool(_host_reason),
                checkin_slot=slot,
            )
        # Interactive user denial. The person
        # clicked Reject (or "reject once"), so kiro-cli's "User
        # denied tool execution" is the true and correct attribution
        # here — the sharpest case in the class, because steering a
        # policy notice would tell the model a rule blocked a call
        # the user personally refused. A genuine user refusal leaves
        # _host_deny_cause empty, so the provenance-gated steer
        # above never fires for it and this exemption stays true for
        # exactly the branch it covers; the host auto-declines are
        # that steer's job, not this marker's.
        # The person's own words go with their own rejection only: a host
        # auto-decline carries none, and only a request that takes one gets it.
        _sent_reason = (
            _rejection_reason if event.takes_rejection_reason and not _host_deny_cause else ""
        )
        if _sent_reason:
            # A reason is typed on the dashboard card, never by a linked Slack
            # opener (a Slack click carries none): someone else's words now reach
            # this turn, so its prompts go back to the owner alone.
            from kiro_crew.slack.turn_requester import forget_turn_requester

            forget_turn_requester(slot)
        await _reject_attributed(
            client,
            event.request_id,
            attribution="exempt: interactive user denial",
            reason=_sent_reason or _host_reason,
        )
        if _host_deny_cause:
            # The host declined (timeout, no budget, Slack delivery): name that,
            # not the read-only allowlist, which only says why a card was shown.
            _reject_label = tool_row(
                "refused", f"{_safe_reject_title} (declined: {_host_deny_reason})"
            )
        elif _safety_reason:
            _reject_label = tool_row(
                "refused", f"{_safe_reject_title} (cancelled — {_safety_reason})"
            )
        elif outcome == "rejected_once":
            _reject_label = tool_row("refused", f"{_safe_reject_title} (rejected — this call only)")
        else:
            _reject_label = tool_row("refused", f"{_safe_reject_title} (rejected)")
        slot.append("tool", _reject_label, "msg msg-tool")
        if _wake_unasked:
            # After the rejection is on the wire: the Bot's linked thread hears it too.
            await _bg_tasks.tell_linked_thread(state, slot, session_key)
            # No batch cascade: each later card of the batch is born declined too,
            # with its own decline and notice, an override card's included.
            return _Flow.CONTINUE
        # NOTE: Do NOT append to _refusal_reasons here.
        # This is an interactive user denial — the user chose to reject
        # the tool. Refusal-recovery is only for system-side blocks —
        # the hook-deny (TOOL_DENY) path, which is the other site that
        # appends to _refusal_reasons.

    if outcome == "rejected_once":
        # Deny this one tool but do NOT cascade to remaining batch
        logger.info(
            "PERM REJECTED ONCE tool=%r — remaining batch unaffected",
            _log_title,
        )
        return _Flow.CONTINUE
    if outcome != "approved":
        # mark batch_rejected as true and continue _run_chat's stream loop instead of breaking
        # This will allow for marking other batched approval requests as rejected too
        slot._batch_rejected = True
        # Provenance travels with the flag: empty means the person
        # refused this tool themselves, non-empty names the host
        # auto-decline that did. The cascade site branches on it —
        # a user's refusal keeps kiro-cli's "User denied tool
        # execution" true for the remainder, a host cause makes it
        # false and worth an in-band correction. A sentence (not the
        # DENY_CAUSE_* constant) because the cascade notice embeds
        # it verbatim as the reason the model reads — and it is
        # batch-framed here because that notice shows it under the
        # CASCADED member's title, where the bare reason would claim
        # the member's own prompt failed when it was never prompted.
        # The conditional is load-bearing: a user refusal must copy
        # "" so the cascade stays exempt, never a framed empty.
        slot._batch_rejected_cause = (
            f"the host declined an earlier tool of this batch ({_host_deny_reason})"
            if _host_deny_reason
            else ""
        )
        # New denied batch, fresh notice budget for its cascade.
        _batch_cascade_steered = False
        turn._batch_cascade_steered = _batch_cascade_steered
        logger.warning(
            "PERM REJECTED tool=%r outcome=%r — auto-rejecting remaining batch",
            _log_title,
            outcome,
        )
        return _Flow.CONTINUE
    return None
