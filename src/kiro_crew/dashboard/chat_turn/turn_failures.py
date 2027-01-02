"""The dashboard turn's except arms outside the ``except AcpError`` recovery ladder, and the
ladder's terminal fall-through: a cancel (``_on_cancelled``), a sign-in and a busy prompt
queue, each requeueing the message (``_on_auth_required``, ``_on_prompt_busy``), a closing
gateway (``_on_session_closing``), the ACP error card with the poisoned-conversation
escalation, whose canary probe, discard and one requeue run here with the canary's settings
(``_on_acp_error_card``), and any other error (``_on_error``). The arm for a slot whose app
agent is not loaded is ``app_agent_binding``'s.

A new arm that ends the turn goes here; one that retries, resets or replays it goes in
``acp_recovery`` (a model fallback hop in ``model_fallback``)."""

from __future__ import annotations

import asyncio
import functools
import json
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_capabilities import CapabilityError
from kiro_crew.agent_sdk import request_limit as request_limit_gate
from kiro_crew.agent_sdk.host_auth import signs_in_separately
from kiro_crew.chat_sandbox_floor import ChatBelowSandboxFloor
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_delivery import attachment_meta
from kiro_crew.dashboard.chat_utils import (
    ERROR_KIND_META_KEY,
    MODEL_UNAVAILABLE_KIND,
    THROTTLE_ERROR_KIND,
    TRANSIENT_RETRY_KIND,
    payload_for_replay,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTH_REQUIRED_KIND,
    CARRIED_USER_SEGMENT_META_KEY,
    KIRO_CLI_SIGN_IN_KIND,
    MENTION_TYPED_WORDS_META_KEY,
    TEXT_INJECTED_META_KEY,
)
from kiro_crew.dashboard.host_sandbox_refusal import host_sandbox_refusal
from kiro_crew.dashboard.host_sandbox_refusal import row_meta as host_sandbox_row_meta
from kiro_crew.dashboard.host_sandbox_refusal import row_text as host_sandbox_row_text
from kiro_crew.dashboard.mate_limited_reports import note_limit_refusal
from kiro_crew.dashboard.slot_queue_repository import PROMPT_HOOKS_RAN_META
from kiro_crew.prompt_segments import SOURCE_INJECTED, segments_of
from kiro_crew.security import redact
from kiro_crew.session_capabilities import CapabilityStartupError

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _PROJECT_CHANGED_OTHER_TEXT,
        _SESSION_START_REFUSAL_TEXT,
        STOP_REASON_CANCELLED,
        SYNTHETIC_RECOVERY_KIND,
        KiroCrewConfig,
        _MemoryUnavailable,
        acp_error_is_transient,
        logger,
        mark_signout_retained,
        run_bg_oneliner,
    )
    from kiro_crew.dashboard.chat_turn.account_identity import _mark_kiro_signed_out
    from kiro_crew.dashboard.chat_turn.eager_spawn import _is_pre_spawn_refusal
    from kiro_crew.dashboard.chat_turn.recipient import (
        MIRROR_ECHO_OWED_META_KEY,
        _deliver_linked_slack_message,
        _mirror_echo_owed,
        _prompt_typed_in_dashboard,
    )
    from kiro_crew.dashboard.chat_turn.recovery import (
        _note_cycle_failure,
        _note_cycle_start_failure,
        _requeue_after_prompt_busy,
        _requeue_auth_retry,
        _should_suppress_requeue,
        _terminal_error_meta,
        _turn_retry_outcomes,
        cycle_failure_kind,
    )
    from kiro_crew.dashboard.chat_turn.turn_entry import _session_stop_generation, _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_ledgers import (
        _prompt_hooks_ran,
        _queue_recovery,
        _user_segment_to_carry,
        _work_landed,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _persist_partial_reply


async def _on_cancelled(turn: _ChatTurn) -> None:
    """The turn was cancelled."""
    _stop_reason: str
    slot = turn.slot
    _crew_log_error = "CancelledError"
    turn._crew_log_error = _crew_log_error
    # A bare CancelledError here is either the operator's Stop press — the
    # one cancel they cause deliberately, labelled the non-fault
    # ``cancelled`` — or an involuntary cancel (tab close, idle-slot sweep,
    # shutdown, or the turn ceiling, which `_bounded_turn` converts to a
    # TimeoutError one frame above _run_chat). The involuntary cases share a neutral
    # ``error: cancelled``: recording the credits is what matters here,
    # and telling the ceiling apart from the other involuntary
    # cancels is a separate concern no row consumer here needs.
    if _stop_pressed(turn):
        _cancel_reason = STOP_REASON_CANCELLED
    else:
        _cancel_reason = "error: cancelled"
    # A bare CancelledError never reaches the EVENT_COMPLETE latch in _on_complete, so
    # _stop_reason is still "" here. The first-turn history-debt settle keys
    # ``_turn_emitted and _stop_reason != STOP_REASON_CANCELLED`` off it: once
    # output has streamed, an un-set "" would read as "not cancelled" and
    # settle the debt on a turn kiro-cli DISCARDS (the cancelled prompt
    # carried the assembled history), so the next warm turn would omit it.
    # Mark the cancel on _stop_reason too — every cancelled exit (the Stop
    # press AND the involuntary cases: tab close, idle sweep, shutdown, the
    # turn ceiling converted one frame above _run_chat) is a discarded turn whose history
    # must stay owed, so the debt correctly stays armed.
    _stop_reason = STOP_REASON_CANCELLED
    turn._stop_reason = _stop_reason
    await _persist_partial_reply(turn, _cancel_reason)
    if _cancel_reason != STOP_REASON_CANCELLED and slot.is_closing:
        # Closing the chat cut this turn off: one tab, the bulk archive or
        # ``close_target``, each of which fences the slot with ``begin_close``
        # before it cancels. Land the row a restart lands, so the chat reopened
        # from history reads as interrupted and offers Resume.
        from kiro_crew.dashboard.slot_persistence.turn_marker import (
            record_close_interruption,
        )

        record_close_interruption(slot)


async def _on_auth_required(turn: _ChatTurn, exc) -> None:
    """The session needs a sign-in."""
    _current_message = turn._current_message
    _synthetic_payload = turn._synthetic_payload
    _synthetic_recovery_turn = turn._synthetic_recovery_turn
    _turn_actor = turn._turn_actor
    slot = turn.slot
    state = turn.state
    # The signed-out CLI is discovered HERE, not by a probe: this is the
    # authoritative logout signal now that readiness is latched at boot.
    # Non-retryable — respawning hits the same wall — so never re-queue, and
    # latch the service signed-out so the fail-closed gates stop trusting a
    # stale ready value.
    _message_without_merge_cards = turn._message_without_merge_cards
    session_key = turn.session_key
    sessions = turn.sessions
    logger.warning("ACP auth required in slot %s: %s", slot.key, exc)
    # Every queued prompt would hit the same wall. Popping them one by one
    # would drain the whole queue into identical failures, leaving nothing to
    # resume after the user signs in — so hold the queue intact instead.
    # The current system input was already popped before this turn began;
    # restore it through the ordinary recovery helper so its delivery
    # callbacks, provenance, and containment stamp survive post-login retry.
    # One auth failure owns one identity. Clear any older retry before this
    # turn decides whether it produced an exact replacement row.
    for item in turn._queued_entries if _prompt_hooks_ran(turn) else ():
        item["meta"] = {**(item.get("meta") or {}), PROMPT_HOOKS_RAN_META: True}
    # A capped request ends here: its caller is told, and nothing of it runs after sign-in.
    if not turn_credit_cap.ends_on_error(turn):
        _queued_before = len(slot._queue)
        await _requeue_auth_retry(
            slot,
            _message_without_merge_cards,
            _synthetic_recovery_turn=_synthetic_recovery_turn,
            _synthetic_payload=_synthetic_payload,
            _turn_actor=_turn_actor,
            _consumed_reported=turn._consumed_reported,
            _current_message=_current_message,
            _provenance=turn._current_recovery_provenance,
            _queue_recovery=functools.partial(_queue_recovery, turn),
            _put_back_row=turn._current_replay_message,
            _queued_entries=turn._queued_entries,
            _incoming_message=turn._incoming_message,
            _directive_user_origin=turn._directive_user_origin,
            _prompt_on_channel=bool(
                getattr(turn, "_mirror_echo_posted", False) or turn._prompt_on_channel
            ),
            _attachment_meta=turn._attachment_meta,
            _prompt_depth=turn._prompt_depth,
            _message_is_typed=turn._message_is_typed,
        )
        if len(slot._queue) > _queued_before:
            # The input went back on the queue: the run after sign-in counts it.
            turn._app_turn_replayed = True
    mark_signout_retained(slot)
    _auth_required = True
    turn._auth_required = _auth_required
    needs_session_reset = True
    turn.needs_session_reset = needs_session_reset
    # Raised after output streamed only as the translation of a runtime
    # death (``session_provider_lifecycle._translate_dead``), so the post-login retry
    # ``session/load``s a log without this prompt and replays the message
    # without its card frames: the reset returns the drained cards to the
    # queue (``_native_session_lacks_the_prompt``).
    await _persist_partial_reply(turn, "error: auth required")
    _auth_msg = str(exc)
    # Stamped with a kind (live broadcast `kind`, rebuilt transcript
    # `meta.kind`) so the frontend can offer the fix -- a deep link to the
    # Kiro sign-in card -- instead of a Continue button that would hit the
    # same wall. The exception decides (from the harness that raised it)
    # whether that card IS the fix; on a harness with its own credential
    # store the row stays a plain error. The prose is unchanged.
    # Stays English: ``_auth_msg`` is the harness's own exception text, carried
    # verbatim; a token would localize no fixed frame of ours.
    slot.append("error", _auth_msg, "msg msg-err", meta=_terminal_error_meta(exc))
    if signs_in_separately(exc.backend):
        # Codex, say: it says nothing about Kiro's sign-in, and the chat offers
        # no sign-in to open, so the bell must not promise one.
        turn.died_notice = "chat_stopped_error"
    else:
        _mark_kiro_signed_out(state)
        turn.died_notice = "chat_stopped_signed_out"
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on():
        # After ``died_notice``: a bound worker whose start met Kiro's sign-out is parked by
        # the worker recovery (another host's is tried again), or reported ``blocked`` at
        # once with automatic resume off.
        from kiro_crew.dashboard.setup_failure_report import note_turn_failure  # noqa: PLC0415

        await note_turn_failure(turn, redact(_auth_msg))
    await _deliver_linked_slack_message(state, slot, sessions, session_key, _auth_msg)


async def _on_prompt_busy(turn: _ChatTurn) -> None:
    """The session's prompt queue stayed busy."""
    _prompt_depth = turn._prompt_depth
    slot = turn.slot
    # Provider was killed after prompt-busy retries exhausted — reset (and
    # re-queue only when retry-eligible; see per-branch handling below).
    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    logger.info("Prompt busy exhausted in slot %s — resetting session", slot.key)
    needs_session_reset = True  # checked in _turn_release_session (chat_turn/session_reset.py)
    turn.needs_session_reset = needs_session_reset
    await _persist_partial_reply(turn, "error: prompt busy exhausted")
    slot._prompt_busy_retries += 1
    await _requeue_after_prompt_busy(
        slot,
        _message_without_merge_cards,
        _prompt_depth=_prompt_depth,
        _turn_emitted=_work_landed(turn),
        _is_synthetic=_is_synthetic,
        _provenance=turn._current_recovery_provenance,
        _queue_recovery=functools.partial(_queue_recovery, turn),
        _stop_pressed=functools.partial(_stop_pressed, turn),
        turn=turn,
    )


# Canary probe for the poisoned-conversation escalation: before any discard,
# ONE tool-free prompt is run through an ephemeral fresh background session
# (run_bg_oneliner). Only a canary that SUCCEEDS while this conversation keeps
# failing constitutes conversation-specific rejection evidence — the exact
# incident signature ("a fresh session works instantly while this session
# fails every prompt"). A canary that also fails means the backend itself is
# down/throttled, so no discard fires and nothing is consumed; the next
# user-initiated exhausted cycle re-probes. This replaces any error-text
# classification: the ACP classifier contract forbids branching on formatted
# message wording, and the canary needs no classification at all.
_POISON_CANARY_PROMPT = "Reply with the single word OK."


_POISON_CANARY_TIMEOUT_SECS = 30.0


async def _on_acp_error_card(turn: _ChatTurn, exc) -> None:
    """Any other ACP error: the error card and the turn's failure record."""
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.usage_limit_pause import CHAT_RESOLVE_SECS, resolve_reset

    _directive_loop_gen = turn._directive_loop_gen
    _directive_loop_id = turn._directive_loop_id
    _directive_self_wake = turn._directive_self_wake
    _escalation = turn._escalation
    _message_without_merge_cards = turn._message_without_merge_cards
    _prompt_depth = turn._prompt_depth
    _turn_emitted = turn._turn_emitted
    _turn_priority = turn._turn_priority
    _turn_thought = turn._turn_thought
    client = turn.client
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    await _persist_partial_reply(turn, "error: terminal")
    # A Kiro 402 names no reset: read usage before the card's row is built, so it
    # carries one. After the partial reply is kept: a cancel here must not lose it.
    await resolve_reset(exc, timeout=CHAT_RESOLVE_SECS)
    # ── Poisoned-conversation escalation ────────────────────────────
    # A transient-classified error that reaches this terminal branch
    # with ZERO output means a full retry ladder was exhausted
    # pre-stream (the transient elif in _run_chat's except AcpError chain only goes false
    # on budget exhaustion). ONE such cycle is plausibly a momentary outage; the
    # SECOND CONSECUTIVE one — ladder exhausted, the user pressed
    # Continue (or sent a new message), fresh ladder exhausted again —
    # is the signature of a POISONED persisted conversation: the
    # backend deterministically rejects this session's native history
    # while brand-new sessions on the same gateway+model work fine
    # (observed live: a session/load'ed conversation failing pre-stream
    # identically 11 hours apart, across separate kiro-cli processes,
    # while a new session answered instantly). Retrying into that
    # conversation can never succeed and the ❌ message's own advice
    # ("retry in a moment") sends the user in circles — the only thing
    # that recovers is what a manual "start a new chat" does: a fresh
    # native conversation. So escalate exactly that, in place:
    # DISCARD the native conversation — sessions.discard_conversation()
    # clears the resume sid (sessions.reset() would session/load the
    # same poisoned conversation right back) while KEEPING the
    # session-map entry, whose Slack thread/channel linkage must
    # survive — and re-queue the message once. The successor turn
    # cold-starts a fresh conversation with the slot transcript
    # re-injected as context, preserving the dashboard session.
    # ONE-SHOT per landed turn (``_escalation``): if even the
    # fresh conversation fails (genuine prolonged outage), the streak
    # keeps counting but no further discard fires until some turn
    # actually lands — a discard loop is impossible.
    # A transient-classified error with ZERO model activity (no
    # tokens, no tool call, no thinking) that reaches this terminal
    # branch means a full retry ladder was exhausted pre-stream. A
    # turn that streamed even reasoning died MID-generation — the
    # backend was serving this conversation — so it is not the
    # poisoned signature and resets the streak below. The signature
    # is deliberately classifier-only (no error-text
    # matching — the ACP classifier contract forbids branching on
    # formatted message wording); disambiguation between "poisoned
    # conversation" and "backend-wide outage/throttle" is done by the
    # CANARY PROBE below, not by classifying the error.
    # With the request limit gate active, Kiro's per-user limit is one answer for the
    # whole account, typed on the error, so it is no evidence against this
    # conversation: it breaks the streak. Its wait can be shorter than the cool-down,
    # so two such turns must not start a canary that answers once the cool-down ends.
    _escalation.record_terminal_failure(
        emitted=_turn_emitted,
        thought=_turn_thought,
        transient=acp_error_is_transient(exc) and not request_limit_gate.paces(exc),
        single_attempt=turn_credit_cap.ends_on_error(turn),
    )
    if (
        _escalation.should_probe()
        and _prompt_depth == 0
        # A turn the agent started has no prompt to retry after the probe.
        and not turn._agent_started
        and not _should_suppress_requeue(slot)
        # Resolved Stop: the canary snapshot below is taken after the
        # Stop moved the counter (see _on_process_died in acp_recovery.py).
        and not _stop_pressed(turn)
    ):
        # ── Canary probe: conversation-specific evidence, or bust ──
        # Two exhausted ladders alone cannot distinguish a poisoned
        # persisted conversation from a sustained backend-wide outage
        # or throttle, and discarding a healthy conversation is a
        # one-way door for its native state. So reproduce the actual
        # incident signature before acting: run ONE tool-free prompt
        # through an ephemeral FRESH background session. Only "the
        # fresh conversation answers while this one has failed
        # 2×(TRANSIENT_RETRIES+1) consecutive prompts" justifies the
        # discard. A canary that fails or times out means the backend
        # itself is unhealthy: no discard, the one-shot stays
        # UNconsumed, and the streak stays accrued so the next
        # user-initiated exhausted cycle re-probes — when the outage
        # ends but this conversation still fails, the discard fires
        # then, with evidence.
        _canary_ok = False
        # Snapshot the stop generation BEFORE the (up to 30s) probe: a
        # Stop pressed while the canary runs must veto the discard and
        # the re-queue — the user just cancelled this work, and
        # re-executing it as a synthetic recovery turn would run
        # cancelled tools. Re-reading _stop_state afterwards is NOT
        # enough (teardown can drive it back to "idle" concurrently —
        # the race documented in chat_handlers._make_stop_resolver);
        # the generation only ever counts up on initiations.
        _stop_gen_before_canary = slot._stop_generation
        _session_stop_gen_before_canary = _session_stop_generation(turn)
        # The canary must run on the SAME served model as the failing
        # session — a success on any other model (the cheap background
        # default, or a rejected-model fallback) says nothing about
        # whether THIS conversation is rejected, and would discard a
        # healthy conversation during a model-specific outage. Read it
        # via the provider's PUBLIC served_model accessor (never the
        # private _client internals — those are free to move);
        # strict_model makes it a hard requirement (set_model failure
        # or rejection raises instead of degrading). No readable
        # model ⇒ the probe cannot be trusted ⇒ inconclusive ⇒ no
        # discard.
        _session_model = str(getattr(client, "served_model", "") or "").strip()
        if _session_model:
            try:
                _canary_text = await run_bg_oneliner(
                    state.sessions,
                    _POISON_CANARY_PROMPT,
                    model=_session_model,
                    strict_model=True,
                    sel_source="poisoned_canary",
                    sel_session_key="_poison_canary",
                    timeout=_POISON_CANARY_TIMEOUT_SECS,
                    # Inside the failing turn: whoever waits on it waits here.
                    start_priority=_turn_priority,
                )
                # Require actual output: an empty completion is not
                # positive evidence that fresh conversations work.
                _canary_ok = bool(_canary_text.strip())
            except Exception as _canary_exc:
                logger.info(
                    "Poisoned-conversation canary failed for slot %s on "
                    "model %s (%s) — backend/model-wide failure, not "
                    "conversation-specific; no discard this cycle",
                    slot.key,
                    _session_model,
                    _canary_exc,
                )
        else:
            logger.info(
                "Poisoned-conversation canary skipped for slot %s — "
                "session model unreadable, probe would be meaningless; "
                "no discard this cycle",
                slot.key,
            )
    else:
        _canary_ok = False
    if _canary_ok and (
        slot._stop_generation != _stop_gen_before_canary
        or _session_stop_generation(turn) != _session_stop_gen_before_canary
    ):
        # A Stop was initiated while the canary ran (even if it already
        # resolved and _stop_state is back to "idle"): the user
        # cancelled this work mid-probe, so a positive canary must not
        # discard the conversation or re-queue the cancelled message.
        # Nothing is consumed — the one-shot stays armed and the streak
        # stays accrued for a later user-INITIATED cycle.
        _canary_ok = False
        logger.info(
            "Poisoned-conversation canary succeeded for slot %s but a "
            "stop was initiated during the probe — vetoing discard/requeue",
            slot.key,
        )
    if _canary_ok and turn_credit_cap.ends_on_error(turn):
        # The rejected conversation is still discarded, so the next message starts a
        # fresh one; the capped request itself is not sent again and ends on its error.
        _escalation.arm_discard(clear_streak=False)
        needs_conversation_discard = True
        turn.needs_conversation_discard = needs_conversation_discard
        _canary_ok = False
    if _canary_ok:
        logger.warning(
            "Pre-stream transient exhaustion on %d consecutive cycles in "
            "slot %s while a fresh canary conversation succeeded — the "
            "backend is rejecting THIS conversation specifically: "
            "discarding conversation for %s and re-queueing once on a "
            "fresh one",
            _escalation.exhausted_cycles,
            slot.key,
            session_key,
        )
        # Consume the one-shot HERE, where the recovery is actually
        # enqueued (mirrors _posttoken_retry_used accounting). The
        # streak stays: this discard came from it.
        _escalation.arm_discard(clear_streak=False)
        needs_conversation_discard = True  # checked in _turn_release_session (session_reset)
        turn.needs_conversation_discard = needs_conversation_discard
        slot.append(
            "error",
            "⟳ The backend keeps rejecting this conversation — "
            "restarting the model session and retrying (this chat's "
            "messages are kept; the model rebuilds its working "
            "context from them)…",
            "msg msg-err",
            meta={
                "kind": TRANSIENT_RETRY_KIND,
                **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CONVERSATION_REJECTED_RESTARTING),
            },
        )
        # The verbatim requeue carries the retry identity forward via
        # _queue_recovery itself (one mechanism for every recovery
        # family), so this site needs no site-local re-stamp. The
        # recovery provenance is the current row's recognized owner,
        # passed explicitly rather than reconstructed from the text.
        from kiro_crew.dashboard.recovery_replays import DISCARD_ONE_SHOT

        _queue_recovery(
            turn,
            0,
            _message_without_merge_cards,
            kind=SYNTHETIC_RECOVERY_KIND,
            # Verbatim replay, tagged like its siblings: ORIGINAL for the
            # person's words, CONTINUATION for the runner's own text.
            payload=payload_for_replay(turn._is_synthetic),
            provenance=turn._current_recovery_provenance,
            charged=DISCARD_ONE_SHOT,
        )
        # Fresh conversation ⇒ fresh ladder for the recovery cycle.
        slot._transient_5xx_retries = 0
        slot._infra_retries = 0
    else:
        _err_text = redact(str(exc))
        # Fallback-chain story (agent.fallback_model): when this cycle
        # walked fallback candidates and STILL landed here, the error
        # card must tell the whole story — the primary throttled AND
        # every fallback tried was also unavailable — not just the last
        # candidate's error. Model ids come from config (LLM-reachable
        # via the MCP config-write path), so they pass the same
        # redaction as the error text.
        if slot._fallback_walked:
            _fb_story = (
                f"{slot._fallback_primary_model or 'The selected model'} throttled; "
                f"fallbacks {', '.join(slot._fallback_walked)} also unavailable. "
            )
            _fb_story = redact(_fb_story)
            _err_text = _fb_story + _err_text
        # Structural tag for a model-entitlement rejection, so the
        # frontend can render the fix (model picker / Settings -> Chat)
        # instead of a Continue that re-runs the rejection. Decided from
        # the same evidence the formatter used — the rejected id is
        # absent from the session's advertised list — never from the
        # prose, which is what a copy edit or translation would move.
        # The same seam carries the sign-in tag: a session the upstream
        # rejected gets a "Sign in to Kiro" affordance instead.
        _unentitled_meta = _terminal_error_meta(exc)
        if slot._fallback_walked:
            # A card that ends a fallback walk is judged by the SELECTED model,
            # the one a Resume returns to (the start-of-turn restore probe
            # re-selects it), not by the last candidate's error: a refused
            # primary whose candidate only throttled must not offer Resume, and
            # a throttled primary whose candidate was refused keeps it.
            _primary_refused = getattr(slot, "_fallback_walk_refused", False) is True
            _last_kind = (_unentitled_meta or {}).get("kind")
            if _primary_refused and _unentitled_meta is None:
                _unentitled_meta = {"kind": MODEL_UNAVAILABLE_KIND}
            elif not _primary_refused and _last_kind == MODEL_UNAVAILABLE_KIND:
                _unentitled_meta = None
        # Stays English: ``_err_text`` is the entitlement/startup formatter's own
        # output (the provider's rejection story), which a token cannot localize
        # without dropping that text.
        _card_text = f"Error: {_err_text}"
        _host_refusal = host_sandbox_refusal(exc)
        if _host_refusal is not None:
            # The sandbox launcher failed as the agent started: the same typed row
            # as a host with no backend, so a non-owner reads one plain line.
            _card_text = host_sandbox_row_text(_card_text)
            _unentitled_meta = {**(_unentitled_meta or {}), **host_sandbox_row_meta(_host_refusal)}
        # The transport's tag of the error the card holds, never the prose, and only on
        # the plain card that ends a prompt's spent retries: a card with a kind or notice
        # of its own already says what ended the turn, a Stop ended it on purpose, and
        # an agent-started turn retries nothing and has no row of its own.
        if (
            _unentitled_meta is None
            and getattr(exc, "throttle", None) is True
            and not turn._agent_started
            and not _stop_pressed(turn)
        ):
            _unentitled_meta = {ERROR_KIND_META_KEY: THROTTLE_ERROR_KIND}
        # A limit that refuses a wake carrying worker reports leaves them owed.
        note_limit_refusal(state, slot, _unentitled_meta or {})
        _err_row = slot.append(
            "error",
            _card_text,
            "msg msg-err",
            meta=_unentitled_meta,
        )
        if getattr(exc, "signed_in_refused", False) is True and not _turn_emitted:
            _unsent = _unsent_resend(turn, refused=True)
            slot._unsent_resends = None if _unsent is None else (_err_row, *_unsent)
        # The turn ended on a terminal provider/runtime error the user
        # must act on (a 5xx/throttle timeout, an unentitled model, a
        # malformed-request rejection). Ring the bell so an operator in
        # another session is not left to find the inline card. A row the
        # sign-in fix is offered on rings the ``AcpAuthRequired`` arm's
        # signed-out note, not an unexplained error.
        turn.died_notice = (
            "chat_stopped_signed_out"
            if (_unentitled_meta or {}).get("kind") in (AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND)
            else "chat_stopped_error"
        )
        from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

        if runtime_fabric_on():
            # A throttle or a provider 5xx an unbound chat resumes by itself on.
            from kiro_crew.dashboard import transient_resume  # noqa: PLC0415 -- on only

            # A Stop ended it on purpose: the wait's own Stop check only sees a later one.
            turn.ended_on_transient = (
                ""
                if _stop_pressed(turn)
                else transient_resume.ended_on_transient(turn, exc, _unentitled_meta)
            )
            if getattr(exc, "held_elsewhere", False) is True:
                # The engine took nothing of the message, so Resume sends it again.
                _unsent = _unsent_resend(turn, refused=True)
                slot._unsent_resends = None if _unsent is None else (_err_row, *_unsent)
        # Record a STRUCTURAL terminal outcome for this slot's last turn,
        # but ONLY for a self-driven nudge fire (``_directive_self_wake``).
        # A malformed-request rejection is deterministic in the payload's
        # SHAPE: re-sending the identical context reproduces it, so the
        # auto-nudge loop must stop re-firing rather than spend cycle
        # after cycle on the same rejection. The flag is read by the fire
        # path to STOP the loop, so it must reflect the LOOP's OWN cycle:
        # a HUMAN turn that happens to be malformed on a slot that also
        # carries an active loop must NOT set it, or the next fire would
        # stop an unrelated loop the human never drove. The nudge turn is
        # the only producer marked ``_directive_self_wake`` (gateway sets
        # it on the fire path), so gating here is exactly that scope.
        # Cleared at the start of every genuine new turn so a human
        # /clear-then-message re-arms the loop. getattr-guarded: only
        # AcpError carries the attribute, and this branch also catches
        # plain errors.
        if _directive_self_wake and getattr(exc, "structural_terminal", False):
            slot._last_turn_structural_terminal = True
            # Scope the verdict to the loop id AND the config generation
            # it fired under. The fire guard applies the stop through an
            # ATOMIC (id, generation) fence in AutoNudgeService, so a
            # stale completion of an old instruction cannot stop a loop
            # whose config advanced (A->B->A). loop id is still recorded
            # because a generation is per-loop, not globally unique.
            slot._last_turn_structural_terminal_loop_id = _directive_loop_id
            slot._last_turn_structural_terminal_loop_gen = _directive_loop_gen
        # A cycle that never obtained a model session. Only the loop's own
        # cycle counts, a recovery it queued for itself or a turn carrying its
        # steered wake included (``_wake_cycle``); any other human turn that
        # happened to be starved would otherwise spend an unrelated loop's
        # stand-down budget. The streak
        # itself lives on the loop (``notify_cycle_start_failed``), which backs
        # the loop off and eventually stands it down instead of firing cycle
        # after cycle that can only fail the same way. Read with getattr: the
        # two ACP exception families tag this fact independently and share no base.
        _wake_id, _wake_gen = turn._wake_cycle or ("", 0)
        slot._last_turn_cause = cycle_failure_kind(exc)  # For any turn: a watch's wake turn too.
        _note_cycle_start_failure(slot.key, exc, self_wake=turn._wake_cycle is not None)
        # A cycle that DID reach a model session and dispatched but then
        # died terminally here -- a backend error after retries were spent,
        # a persistent tool error, a prompt timeout. The gate (self-wake
        # only, structural / session-start / pre-dispatch excluded, scoped
        # to the fired loop's config generation) lives in the helper, which
        # _on_error (the generic ``except`` arm) also calls -- a report in only
        # one arm would miss whichever death the other serves. No row meta
        # is resolved in this arm (a structural rejection is excluded by its
        # own ``exc`` tag, and the pre-dispatch classes land in the generic
        # arm, not here), so ``err_meta`` is None.
        await _note_cycle_failure(
            slot.key,
            exc,
            self_wake=turn._wake_cycle is not None,
            loop_id=_wake_id,
            expected_generation=_wake_gen,
        )
        # This branch ENDS the retry cycle: the error is terminal and
        # nothing is re-queued. Refresh the transient-5xx budget now so the
        # NEXT cycle — the Continue press this very error message invites
        # ("retry in a moment"), or a new user message — gets the designed
        # TRANSIENT_RETRIES fresh attempts. Without this, the budget
        # consumed by a failed cycle leaks into every later cycle (the
        # happy-path reset only runs when a cycle COMPLETES), so after one
        # exhaustion ❌ a single further 5xx fails instantly with zero
        # retries until some turn happens to finish cleanly. Loop safety is
        # unchanged: the reset happens only on a NO-REQUEUE exit, so a new
        # budget always requires a new user- or system-initiated cycle —
        # automatic retry chains within a cycle stay bounded at
        # TRANSIENT_RETRIES. (_posttoken_retry_used needs no counterpart
        # here: it is already refreshed at genuine-turn start.)
        slot._transient_5xx_retries = 0
        if _prompt_depth == 0:
            _turn_retry_outcomes(slot, "exhausted")
        # Same NO-REQUEUE-exit rule for the L1 gateway-capacity count:
        # without it a cycle whose L1 continuation died here leaves the
        # slot reading "recovering" on the health panel until some later
        # turn happens to land (the happy-path reset only runs when a
        # cycle COMPLETES).
        slot._infra_retries = 0
        # Same terminal-cycle refresh for the fallback-chain walk state
        # (the sticky _active_fallback_model deliberately survives — the
        # session really is on the fallback until the restore probe
        # moves it back).
        slot._fallback_candidate_idx = 0
        slot._fallback_walked = []
        slot._fallback_walk_refused = False
        slot._fallback_walk_server_error = False
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on():
        # Last, once ``died_notice`` is decided: it tells the worker recovery whether a
        # failed start is one a retry can cure.
        from kiro_crew.dashboard.setup_failure_report import note_turn_failure  # noqa: PLC0415

        await note_turn_failure(turn, redact(str(exc)))


async def _on_session_closing(turn: _ChatTurn) -> None:
    """The gateway is shutting down under the turn."""
    slot = turn.slot
    # Shutdown race, not a turn failure: the SessionManager began closing
    # while this turn was still in prep — get_or_create's registration gate
    # re-checks _closing under its lock and refuses to register a session
    # behind the shutdown snapshot (the provider it had already started is
    # hard-killed by the allocation path's own cleanup, logged as "killed
    # PID … for leaked provider"). Mirror the in-turn begin_turn gate in
    # _turn_dispatch_gates: log quietly, append no error card, and record no session
    # failure — nothing about this session is unhealthy, the gateway is
    # exiting, and the user's next send lands on the restarted process.
    logger.info("Aborting turn for %s — gateway is shutting down", slot.key)
    # This arm carries no `as exc` binding, so the class is named literally
    # -- the same shape as _on_cancelled. It is read only when the turn had
    # already opened; the documented raise happens in turn prep, which leaves
    # `_crew_log_turn_open` False and _turn_close_crew_log
    # (chat_turn/crew_log_attribution.py) emits nothing at all. Naming it here
    # is what keeps a turn closed by a shutdown from
    # being recorded as an unnamed failure.
    _crew_log_error = "SessionClosingError"
    turn._crew_log_error = _crew_log_error


def _harness_unsupported_text(session_key: str) -> str:
    """The ``capability_harness_unsupported`` row's text, its remedy taken from how
    *session_key*'s backend was chosen.

    The bare code names neither the setting nor the saved spec. A crewmate's worker is
    refused for its kit, which only some member backends carry, so it gets the
    kit's own refusal (``mate_worker.worker_kit_backend_refusal``). Any other chat
    gets the fix for the tier of the selection gate that chose its backend: its
    own pick, its Bot's pin (which outranks agent.member_acp_backend), the harness
    a Bot's DM inherits (``mate_worker.inherited_harness_remedy``), or
    Settings -> Agent Harness for a chat that is not a Bot's DM.
    """
    from kiro_crew.crewmate_harness import crewmate_for_session
    from kiro_crew.members import is_crewmate_worker_session

    member_text = (
        "This bot has saved capabilities, and the harness its chats run on cannot load "
        "them. Reset the member's Capabilities page, then start a new chat."
    )
    if is_crewmate_worker_session(session_key):
        from kiro_crew.mate_worker import crewmate_worker_backend, worker_kit_backend_refusal

        try:
            cfg = KiroCrewConfig.load()
            crew = crewmate_for_session(cfg, session_key)
            reason = worker_kit_backend_refusal(crewmate_worker_backend(cfg, crew), cfg, crew)
        except Exception as exc:  # noqa: BLE001 - the row must still be written
            reason = str(exc)
        return reason or member_text
    from kiro_crew.acp_backends import (
        ACP_BACKENDS_MEMBER_CAPABILITIES,
        backend_to_stored,
        resolve_selected_backend,
        selectable_backends,
    )
    from kiro_crew.crewmate_harness import (
        crewmate_harnesses,
        crewmate_pin_for,
        harness_label,
        pin_remedy,
    )
    from kiro_crew.mate_worker import inherited_harness_remedy
    from kiro_crew.members import is_member_session_key, session_backend_pick

    try:
        cfg = KiroCrewConfig.load()
        pin = crewmate_pin_for(cfg, crewmate_for_session(cfg, session_key))
        if session_backend_pick(session_key) is not None:
            remedy = "start a new chat on a harness that can"
        elif pin is not None:
            member_route = resolve_selected_backend(cfg.agent.member_acp_backend)
            remedy = pin_remedy(
                pin,
                crewmate_harnesses(cfg),
                clearing_helps=member_route in ACP_BACKENDS_MEMBER_CAPABILITIES,
            )
        elif is_member_session_key(session_key):
            remedy = inherited_harness_remedy(cfg, crewmate_harnesses(cfg))
        else:
            able = ", ".join(
                sorted(
                    harness_label(backend_to_stored(b))
                    for b in ACP_BACKENDS_MEMBER_CAPABILITIES & selectable_backends()
                )
            )
            remedy = f"in Settings → Agent Harness pick a harness that can ({able})"
    except Exception:  # noqa: BLE001 - the row must still be written
        logger.debug("Reading %s's harness pin failed", session_key, exc_info=True)
        return member_text
    return (
        "This bot has saved capabilities, and the harness its chats run on cannot "
        f"load them; {remedy}, or reset the member's Capabilities page, then start a "
        "new chat."
    )


def _chat_harness_name(session_key: str) -> str:
    """The name of the harness *session_key* runs on, for the tool-limits row.

    Asked of the one selection gate, as the slash-command reader asks it: the
    session's own pick, else its Bot's pin, else the member route or the default.
    """
    from kiro_crew.acp_backends import backend_to_stored
    from kiro_crew.crewmate_harness import crewmate_backend_pin, harness_label
    from kiro_crew.members import select_provider_backend, session_backend_pick

    try:
        cfg = KiroCrewConfig.load()
        pick = session_backend_pick(session_key)
        backend = select_provider_backend(
            session_key,
            cfg.agent.member_acp_backend,
            cfg.agent.acp_backend,
            backend_override=pick,
            crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
            required_pick=None,
        )
    except Exception:  # noqa: BLE001 - the row must still be written
        logger.debug("Reading %s's harness failed", session_key, exc_info=True)
        return "an unknown harness"
    return harness_label(backend_to_stored(backend))


def _chat_crewmate(session_key: str) -> str:
    """The bot *session_key* runs as, or ``""`` when it is none or cannot be read."""
    from kiro_crew.crewmate_harness import crewmate_for_session

    try:
        return crewmate_for_session(KiroCrewConfig.load(), session_key)
    except Exception:  # noqa: BLE001 - the row must still be written
        logger.debug("Reading %s's bot failed", session_key, exc_info=True)
        return ""


def _tool_limits_harnesses(session_key: str, *, bot_setting: bool) -> list[str]:
    """The stored ids of the harnesses that would carry *session_key*'s tool limits.

    Read from the set its start refused on (``crewmate_harness.tool_limits_harnesses``);
    empty when none can be read. The dashboard names them and drops the ones its
    Agent Harness page shows no row for. Blocking.
    """
    from kiro_crew.crewmate_harness import tool_limits_harnesses
    from kiro_crew.members import is_crewmate_worker_session

    try:
        return tool_limits_harnesses(
            KiroCrewConfig.load(),
            worker=is_crewmate_worker_session(session_key),
            bot_setting=bot_setting,
        )
    except Exception:  # noqa: BLE001 - the row must still be written
        logger.debug("Reading %s's tool-limit harnesses failed", session_key, exc_info=True)
        return []


async def _tool_limits_row(session_key: str, exc: BaseException) -> tuple[str, dict[str, object]]:
    """The ``capability_tool_limits_unsupported`` row's text and meta for *session_key*.

    A chat that picked its own harness keeps it whatever the bot's setting says
    (``_chat_harness_name``), and the dashboard starts a new chat on the harness
    Settings names, so it is sent there; only a bot's chat, which never carries
    such a pick, gets the bot's setting and the card's button (``member``).
    ``harnesses`` holds the stored ids of the harnesses that can, as a JSON list
    the dashboard names and joins in the reader's language; the English text and
    a row without it give the step without names.
    """
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.members import session_backend_pick

    harness = await asyncio.to_thread(_chat_harness_name, session_key)
    # Only a bot's own chat (its DM or worker) follows the bot's harness
    # setting; any other chat, picked or not, is sent to Settings → Agent
    # Harness, the harness its next new chat starts on.
    has_pick = session_backend_pick(session_key) is not None
    bot = "" if has_pick else await asyncio.to_thread(_chat_crewmate, session_key)
    picked = has_pick or not bot
    ids = await asyncio.to_thread(_tool_limits_harnesses, session_key, bot_setting=not picked)
    step = (
        "Pick another agent harness, then start a new chat."
        if picked
        else "In this bot's settings, pick another agent harness, then send your message again."
    )
    text = (
        f"capability_tool_limits_unsupported: {harness} can't apply this bot's "
        "tool limits. " + step
    )
    args: dict[str, str | int] = {"setting": harness}
    if picked:
        args["picked"] = 1
    if ids:
        args["harnesses"] = json.dumps(ids)
    meta: dict[str, object] = dict(_terminal_error_meta(exc) or {})
    meta.update(
        gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CAPABILITY_TOOL_LIMITS_UNSUPPORTED, **args)
    )
    if bot:
        meta["member"] = bot
    return text, meta


def _unsent_resend(turn: _ChatTurn, *, refused: bool = False) -> tuple[str, dict[str, Any]] | None:
    """The text and queue meta Resume may resend for this failed turn, or None.

    Recorded with a ``memory_unavailable`` error row in the slot's
    ``_unsent_resends`` so the Continue endpoint resends that message instead of
    asking the agent to finish "the most recent request", which in its own
    session is the one before. Only a person's own dashboard prompt qualifies,
    or a verbatim replay of one that Resume queued, because the resend runs as
    the presser's own turn. A turn the agent already consumed records nothing.

    *refused* says Kiro refused the prompt before any answer
    (``AcpError.signed_in_refused``): it was handed over, but nothing says the
    engine kept it, so Resume sends it again rather than name a request the agent
    may not hold. An engine that did keep it reads it twice.

    Everything is taken from what this process handed the runner, never from a
    transcript row: the text is ``_incoming_message``, the ``message`` argument
    bound before the turn's first await, and the attachment lists are the
    runner's own ``_attachment_meta`` / ``_attachments`` arguments, which the
    send handler and the queue drain build from the request and the queue entry.
    A row can be rewritten, or rebuilt from disk under the same ``mid``; these
    cannot.
    """
    if turn._consumed_reported or turn._commands_off or turn._prompt_depth != 0:
        return None
    slot = turn.slot
    if not refused and getattr(slot, "_handoff_generation", None) == getattr(
        slot, "_turn_generation", None
    ):
        # The prompt stream already opened, so the agent's session may hold it.
        return None
    verbatim_user_resend = (
        turn._synthetic_recovery_turn
        and not turn._synthetic_payload
        and turn._directive_user_origin
        and not turn._directive_channel_origin
        and turn._crew_log_actor == "user"
        and not turn._turn_provenance_restored
    )
    if not (verbatim_user_resend or _prompt_typed_in_dashboard(turn)):
        return None
    text = getattr(turn, "_incoming_message", None)
    # A turn with no triggering row (an expanded /prompts body) is not one message's words.
    if getattr(turn, "_current_replay_message", None) is None:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    if turn._attachment_meta:
        meta: dict[str, Any] = dict(attachment_meta(turn._attachment_meta))
    else:
        meta = dict(attachment_meta({"files": list(turn._attachments or ())}))
    if _mirror_echo_owed(turn):
        # Without the echo flag the linked channel gets the answer with no question.
        meta[MIRROR_ECHO_OWED_META_KEY] = True
    if _prompt_hooks_ran(turn):
        # A re-send whose earlier attempt ran the prompt hooks is still a replay to them.
        meta[PROMPT_HOOKS_RAN_META] = True
    if turn._text_injected or any(source == SOURCE_INJECTED for source, _ in segments_of(text)):
        # Text the person did not write, or did not write all of (an API request's
        # earlier messages), goes out as context again: the queue can hand it back as
        # plain text, which would read as the person's own.
        meta[TEXT_INJECTED_META_KEY] = True
        if (carried := _user_segment_to_carry(turn)) is not None:
            # Resent as plain text, it does not say which part is the person's: the
            # resend reads only an API request's last user message for skills.
            meta[CARRIED_USER_SEGMENT_META_KEY] = carried
    elif (typed_words := getattr(turn, "_mention_typed_words", None)) is not None:
        # A prompt body that is context stays context: only the words typed beside
        # its mention are the person's on the re-send too.
        meta[MENTION_TYPED_WORDS_META_KEY] = typed_words
    return text, meta


async def _on_error(turn: _ChatTurn, exc) -> None:
    """Any other error the turn raised."""
    from kiro_crew.usage_limit_pause import CHAT_RESOLVE_SECS, resolve_reset

    # As in _on_acp_error_card: a recovery the loop's cycle queued, or a turn that
    # carries its steered wake, is that cycle.
    _wake_id, _wake_gen = turn._wake_cycle or ("", 0)
    slot = turn.slot
    state = turn.state
    _memory_preparation_admitted = turn._memory_preparation_admitted
    session_key = turn.session_key
    if isinstance(exc, ChatBelowSandboxFloor):
        logger.warning("Dashboard chat refused in slot %s: %s", slot.key, exc)
        _crew_log_error = type(exc).__name__
        turn._crew_log_error = _crew_log_error
        from kiro_crew.dashboard import gateway_notice as gn

        # The row's text names the tier; the dashboard shows this translated notice instead.
        # shortcut: it does not name the tier; a notice of its own would.
        _refusal_meta = gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_STUCK)
        _refusal_meta["code"] = exc.code
        slot.append("error", redact(str(exc)), "msg msg-err", meta=_refusal_meta)
        # A fixed floor cannot be repaired by retrying or resetting this process.
        return
    if _is_pre_spawn_refusal(exc):
        # An expected refusal before any agent process ran: the reason is
        # the whole story, and a traceback would read as a crash.
        logger.warning("Dashboard chat refused in slot %s: %s", slot.key, exc)
    else:
        logger.exception("Dashboard chat error in slot %s", slot.key)
    _crew_log_error = type(exc).__name__
    turn._crew_log_error = _crew_log_error
    turn._gave_up = True
    # A prompt timeout from the shared runtime (AcpRequestTimeout) and any
    # other non-AcpError end land here: keep what streamed as the
    # interrupted reply, with its footer and usage row, like every other
    # abnormal end. Guarded so a failure here can never cost the error card.
    try:
        await _persist_partial_reply(turn, "error: terminal")
    except Exception:
        logger.debug("Keeping the partial reply failed for slot %s", slot.key, exc_info=True)
    await resolve_reset(exc, timeout=CHAT_RESOLVE_SECS)  # as in _on_acp_error_card
    _err_text = redact(str(exc))
    from kiro_crew.memory_startup import MemoryStartupUnavailable
    from kiro_crew.memory_stores import UnknownMemoryStore  # noqa: F811

    _err_meta: dict | None = None
    _unsent: tuple[str, dict[str, Any]] | None = None
    _host_refusal = host_sandbox_refusal(exc)
    if isinstance(exc, (_MemoryUnavailable, UnknownMemoryStore)):
        _err_meta = {"code": "memory_unavailable"}
        _unsent = _unsent_resend(turn)
    elif _host_refusal is not None:
        # The host cannot build an OS sandbox, so no agent can start. Checked before
        # the capability arms, which a wrapped refusal would otherwise reach untyped.
        # The row keeps the owner's whole diagnostic and is typed, so a reader who
        # is not the machine owner gets one plain line instead (``host_sandbox_refusal``).
        _err_text = host_sandbox_row_text(redact(str(_host_refusal)))
        _err_meta = host_sandbox_row_meta(_host_refusal)
    elif isinstance(exc, CapabilityError) and exc.code in _SESSION_START_REFUSAL_TEXT:
        # A session-start capability refusal a retry repeats unchanged. The
        # row names the code's own fix, and the card offers that fix (or
        # none) instead of Resume.
        _refusal_text = _SESSION_START_REFUSAL_TEXT[exc.code]
        if exc.code == "project_identity_changed" and not exc.project:
            _refusal_text = _PROJECT_CHANGED_OTHER_TEXT
        _err_text = f"{exc.code}: {_refusal_text.format(file=exc.file, project=exc.project)}"
        _err_meta = {"code": exc.code, "member": exc.member}
        if exc.file:
            _err_meta["file"] = exc.file
        if exc.project:
            _err_meta["project"] = exc.project
    elif isinstance(exc, CapabilityStartupError) and str(exc) == "capability_harness_unsupported":
        _err_text = "capability_harness_unsupported: " + _harness_unsupported_text(session_key)
        _err_meta = _terminal_error_meta(exc)
    elif (
        isinstance(exc, CapabilityStartupError) and str(exc) == "capability_tool_limits_unsupported"
    ):
        _err_text, _err_meta = await _tool_limits_row(session_key, exc)
    else:
        # A session start on the SHARED runtime lands here (see the sibling
        # note below), and its ``session_start_failed`` tag is what lets the
        # Continue endpoint count consecutive failed starts: the start
        # registered no session, so ``record_failure`` a few lines down
        # returns False and counts nothing. Every other exception reaching
        # this arm carries none of the tags and keeps its plain row.
        _err_meta = _terminal_error_meta(exc)
    _err_row = slot.append("error", _err_text, "msg msg-err", meta=_err_meta)
    # Bound to this exact row object: a window rebuilt from disk holds new ones.
    slot._unsent_resends = None if _unsent is None else (_err_row, *_unsent)
    # Ring the dead-turn bell for a GENUINE runtime death that lands here -- a
    # shared-runtime prompt timeout / session-start timeout (AcpRequestTimeout /
    # AcpSessionStartTimeout, which descend from AcpRuntimeError, not AcpError,
    # so they skip the arms above) or a plain terminal Exception. NOT for a
    # deterministic config refusal: a memory-unavailable end and a
    # capability/session-start refusal (`_err_meta["code"]`) carry their own
    # guided-fix card and a retry repeats them unchanged, so they are not the
    # "work silently stopped" case the bell exists for. A host that cannot build a
    # sandbox still rings it: the owner is the one who can fix it. With Smart
    # notification on, the bell is the list of everything that waits on the person, and
    # such a chat waits on the fix its card offers, so it rings for that end too.
    from kiro_crew.notifications import inbox

    if (
        _host_refusal is not None
        or not (isinstance(_err_meta, dict) and _err_meta.get("code"))
        or inbox.enabled()
    ):
        turn.died_notice = "chat_stopped_error"
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on():
        # After ``died_notice``: the worker recovery retries only a start it rang for.
        from kiro_crew.dashboard.setup_failure_report import note_turn_failure  # noqa: PLC0415

        await note_turn_failure(turn, redact(str(exc)))
    # The SIBLING of the tagged-start report in the AcpError branch (_on_acp_error_card).
    # A session start on the SHARED runtime raises AcpRequestTimeout /
    # AcpSessionStartTimeout, which descend from AcpRuntimeError and not from
    # AcpError, so they land here -- and a member slot is exactly the
    # population that runs there. Reporting only in the AcpError branch would
    # leave the loops this bound exists for never backing off.
    # For any turn, a watch's wake turn too, read as the loop's report below reads it.
    slot._last_turn_cause = cycle_failure_kind(exc, _err_meta)
    _note_cycle_start_failure(slot.key, exc, self_wake=turn._wake_cycle is not None)
    # The SIBLING of the failed-cycle report in the AcpError branch (_on_acp_error_card),
    # for the same reason the start-failure report is duplicated here: a
    # cycle that reached a session and dispatched but then died does not
    # always raise an AcpError. A prompt timeout (AcpRequestTimeout) and a
    # wedged session (AcpSessionStartTimeout) descend from AcpRuntimeError,
    # not AcpError, so they land in THIS arm, and an exhausted retry or a
    # plain Exception does too. Charging the streak only in the AcpError
    # branch would leave a loop failing this way firing cycle after cycle
    # that only fails the same way -- the exact waste this bound ends. The
    # gate is the helper's: same self-wake scope and the structural /
    # session-start exclusions as the AcpError arm, PLUS the pre-dispatch
    # exclusion that only this arm needs. A memory store that would not open
    # (``memory_unavailable``) and a member agent file changed out of band
    # (``materialization_changed``) never reached a session at all, so the
    # "reached a session and then died" stand-down -- and the operator notice
    # that names a backend/tool/timeout cause -- must not fire for them. They
    # are identified by the ``_err_meta`` resolved just above, passed through
    # so the helper needs no new classification. A plain internal bug keeps
    # charging: a self-wake cycle that dispatches and raises the same bug
    # every interval is exactly the no-progress waste this bound ends.
    await _note_cycle_failure(
        slot.key,
        exc,
        self_wake=turn._wake_cycle is not None,
        loop_id=_wake_id,
        expected_generation=_wake_gen,
        err_meta=_err_meta,
    )
    if not (isinstance(exc, MemoryStartupUnavailable) and not _memory_preparation_admitted):
        await state.sessions.record_failure(session_key)


def _tell_conductor_not_started(turn: _ChatTurn) -> None:
    """Tell a worker's conductor that this turn failed before the agent got its prompt.

    Only for a turn that gave up on its own: one that goes on in a retry, one a person
    stopped and one the agent began itself are left out. Never raises.
    """
    slot = turn.slot
    try:
        if not (turn.died_notice or turn._gave_up) or turn._agent_started:
            return
        if getattr(turn, "goes_on_later", False):
            return  # the worker recovery starts it again, and reports it when it cannot
        if slot._handoff_generation == slot._turn_generation or _stop_pressed(turn):
            return
        from kiro_crew import worker_ended
        from kiro_crew.undelivered_call_watch import worker_turn_not_started

        key = turn.session_key or ""
        earlier = worker_ended.current(key)
        task = asyncio.create_task(worker_turn_not_started(key, asyncio.current_task(), earlier))
        turn.state._background_tasks.add(task)
        task.add_done_callback(turn.state._background_tasks.discard)
    except Exception:  # noqa: BLE001 -- bookkeeping must not cost the turn's end
        logger.debug("a failed start was not told to the conductor", exc_info=True)
