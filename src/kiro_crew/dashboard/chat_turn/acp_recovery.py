"""Recovery from an AcpError a dashboard turn raised: the post-token CONTINUE re-prompt,
whether a thinking-binding mismatch may discard the conversation and replay once, and the
except arms that recover the turn: the dead-process arm (``_on_process_died``) and the
``_on_acp_*`` arms of the ``except AcpError`` ladder. A new arm that retries, resets or
replays the turn goes here (a model fallback hop in ``model_fallback``); one that ends it
goes in ``turn_failures``.

The turn's ``except AcpError`` chain keeps the classification (which arm applies); the
arm's phase here runs that arm's redaction of error text, its retry-budget resets and its
recovery.
"""

from __future__ import annotations

import asyncio
import functools
import time
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.agent_sdk import request_limit as request_limit_gate
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_GIVE_UP_TEXT,
    TRANSIENT_NOTICE_GIVE_UP,
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_RESUMING,
    TRANSIENT_NOTICE_RETRYING,
    TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
    TRANSIENT_NOTICE_THROTTLE_RESUMING,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
    TRANSIENT_RESUMING_TEXT,
    TRANSIENT_RETRY_KIND,
    TRANSIENT_RETRYING_TEXT,
    TRANSIENT_THROTTLE_GIVE_UP_TEXT,
    TRANSIENT_THROTTLE_RESUMING_TEXT,
    TRANSIENT_THROTTLE_RETRYING_TEXT,
    RecoveryPayload,
    RecoveryProvenance,
    ResetCause,
    build_recovery_requeue,
    payload_for_replay,
)
from kiro_crew.dashboard.recovery_replays import SHARED_DEATH, replays_of
from kiro_crew.dashboard.state import retry_wait
from kiro_crew.dashboard.steer_wire_origin import person_pending_steers, person_took_over_cut_turn
from kiro_crew.llm_helpers import (
    acp_error_is_connection_failure,
    acp_error_is_pipe_death,
    acp_error_is_server_error,
    acp_error_is_throttle,
    acp_error_is_transient,
    acp_error_needs_fresh_credentials,
    connection_recovery_open,
    connection_retry_delay,
    credential_give_up_detail,
    credential_give_up_text,
    credential_retry_notice,
    provider_active_model,
)
from kiro_crew.llm_helpers_parts.model_fallback import _model_provider
from kiro_crew.recovery.ladder import SESSION_RECOVERY_MAX_ATTEMPTS
from kiro_crew.security import redact

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _POSTTOKEN_RECOVER_MSG,
        SESSION_NOT_FOUND_GIVE_UP_TEXT,
        SESSION_NOT_FOUND_RETRY_TEXT,
        SYNTHETIC_RECOVERY_KIND,
        TRANSIENT_RETRIES,
        DashboardState,
        ReplayFamily,
        _ChatSlot,
        _fallback_swap_for_turn,
        _has_user_queued_followup,
        _should_suppress_requeue,
        capabilities_of,
        claude_image_strip,
        crew_log_emit,
        effective_session_key,
        fallback_rewound_transient_budget,
        logger,
        redact_credentials,
        redact_exfiltration_urls,
        runtime_death,
        subagents_attached_async,
        throttle_retry_delay,
        transient_retry_delay,
    )
    from kiro_crew.dashboard.chat_turn.recovery import (
        _count_turn_retry,
        _discard_unanswered_attempt,
        _recovery_delay,
        _shared_dependency_delay,
        _turn_retry_outcomes,
    )
    from kiro_crew.dashboard.chat_turn.request_limit_notice import _pending_notice_tail
    from kiro_crew.dashboard.chat_turn.turn_context import _restore_skills_context_after_compaction
    from kiro_crew.dashboard.chat_turn.turn_entry import _session_stop_generation, _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_failures import _on_acp_error_card, _on_error
    from kiro_crew.dashboard.chat_turn.turn_ledgers import (
        _queue_recovery,
        _replay_owes_delivery,
        _requeue_owed_completion,
        _work_landed,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _persist_partial_reply


def _settle_first_turn_history(state: DashboardState, session_key: str) -> None:
    """Settle the first turn's history debt: its output streamed, so the live session has it."""
    try:
        state.sessions.consume_first_turn_history_owed(session_key)
    except Exception:
        logger.debug(
            "settling first-turn history debt on post-token 5xx failed",
            exc_info=True,
        )


async def _recover_posttoken_transient(
    slot: _ChatSlot,
    _msg: str,
    *,
    state: DashboardState,
    session_key: str,
    _first_turn_history_assembled: bool,
    _prompt_depth: int,
    _queue_recovery: Callable[..., str],
    _stop_pressed: Callable[[], bool],
    retry_delay: float,
    throttled: bool = False,
) -> None:
    """Resume a turn whose stream died on a transient backend error after output.

    The partial is already persisted. One CONTINUE re-prompt of the same live
    session is queued after *retry_delay* seconds, unless the user intervened during
    the wait; the one-shot allowance is spent only by a real enqueue.
    """
    # The live session already holds this turn's assembled prompt and history
    # (tokens streamed — ``_turn_emitted`` — and the ACP process stays alive across
    # the post-token 5xx). Settle the FRESH first-turn history debt NOW, before
    # branching on recover / Stop-suppress / nested-turn / follow-up takeover:
    # whichever way this resolves, the NEXT turn runs on the same live session, and
    # leaving the debt armed makes that turn (``_context_is_new`` while armed —
    # including a queued follow-up that suppresses recovery) rebuild and re-prepend
    # the full replay the provider already retained. Guard on
    # ``_first_turn_history_assembled``: a slash first turn (``/help``) streams
    # native output and can reach this arm, but it assembled no history, so it must
    # not settle a debt it never paid — the next ordinary prompt pays it.
    if _first_turn_history_assembled:
        _settle_first_turn_history(state, session_key)
    # Surface a brief recovery notice (one append). Only when the requeue
    # below will actually happen is the row a PENDING one (retry kind +
    # resuming token); otherwise nothing resumes — Stop is active or this
    # is a nested turn — so the row is terminal and says so, with the
    # give-up token so the dashboard keeps it on the ErrorCard (whose
    # Continue affordance is the way forward) instead of a soft notice
    # reading "resuming…" forever.
    _will_recover = not _should_suppress_requeue(slot) and _prompt_depth == 0
    if _will_recover:
        # A throttle is an answer, not a dropped connection.
        if throttled:
            _notice, _text = TRANSIENT_NOTICE_THROTTLE_RESUMING, TRANSIENT_THROTTLE_RESUMING_TEXT
        else:
            _notice, _text = TRANSIENT_NOTICE_RESUMING, TRANSIENT_RESUMING_TEXT
        slot.append(
            "error",
            _text,
            "msg msg-err",
            meta={"kind": TRANSIENT_RETRY_KIND, TRANSIENT_NOTICE_META_KEY: _notice},
        )
    else:
        _append_transient_give_up(slot, throttled)
    if _will_recover:
        _delay = retry_delay
        logger.info(
            "Transient backend 5xx AFTER emit in slot %s — one-shot "
            "CONTINUE re-prompt of live session in %.1fs: %s",
            slot.key,
            _delay,
            _msg[:80],
        )
        # Back off, then re-queue the CONTINUE instruction onto the SAME
        # live session (no reset). The partial + notice are already shown;
        # the model resumes from the preserved context and appends the
        # continued answer as a new message below. Consume the one-shot
        # allowance HERE — only a real enqueue burns it.
        with retry_wait(slot, _delay):
            await _recovery_delay(_delay)
        # Re-read every interrupt signal after the backoff: `_will_recover`
        # was decided before it, and an interrupt arriving during the wait
        # resolves while no prompt is active, so nothing downstream drops
        # this entry (the dispatch-point purge covers the promise-only and
        # post-compaction continuations only). The FULL set applies here,
        # unlike the verbatim same-model replay in ``_on_acp_transient_retry``, because
        # this is a CONTINUATION of a turn that already streamed: the partial is
        # persisted and on screen, so a follow-up typed during the wait is
        # the user answering it, and the continuation is inserted at the
        # HEAD — ahead of that message. An unconsumed steer is degraded to
        # a head card by `_requeue_unconsumed_steers` in this turn's
        # finally, which pushes the continuation to position 1 and would
        # have it resume the abandoned turn on a LATER drain, when the
        # intervention signal is gone. Dropping costs nothing: the partial
        # stands and the give-up row's Continue affordance is the way on.
        # A work-ledger wake is nobody's answer: it goes behind the continuation.
        _posttoken_took_over = person_took_over_cut_turn(slot)
        if _should_suppress_requeue(slot) or _stop_pressed() or _posttoken_took_over:
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- the rule matches the word "token" in "Post-token" (this arm runs on `_turn_emitted`, i.e. after the turn streamed its first token); the format string holds no secret and every interpolated value is non-sensitive: a session slot key, a float delay and a bool  # noqa: E501
            logger.info(
                "Post-token CONTINUE re-prompt dropped for slot %s — the user "
                "intervened during the %.1fs backoff (took_over=%s)",
                slot.key,
                _delay,
                _posttoken_took_over,
            )
            # The "resuming…" row above is persisted and would otherwise
            # stand as the last word on a resume that never happened, so
            # correct it with the give-up token the nested-turn and
            # Stop-already-active paths use — the ErrorCard keeps its
            # Continue affordance instead of reading "resuming…" forever.
            _append_transient_give_up(slot, throttled)
            # Nothing to hand back: this arm counts no attempt, and the
            # one-shot is consumed BELOW the wait precisely so a retry
            # that never runs cannot spend it — an allowance burned here
            # silently disarms the next real recovery. The persisted
            # partial stays (append-only).
        else:
            slot._posttoken_retry_used = True
            _queue_recovery(
                0,
                _POSTTOKEN_RECOVER_MSG,
                kind=SYNTHETIC_RECOVERY_KIND,
                payload=RecoveryPayload.CONTINUATION,
                # Same text as the provider-budget banner recovery, different
                # owner: the tag keeps banner stripping and the provider-specific
                # queue policy away from a retry that may legitimately repeat its
                # answer.
                provenance=RecoveryProvenance.TRANSIENT_RETRY,
            )
    # else: Stop active (_should_suppress_requeue) or nested turn
    # (_prompt_depth != 0) — do NOT requeue; partial + notice already
    # shown, so the streamed answer survives in the transcript. The
    # allowance is left UNconsumed so a later turn can still recover once.


async def _overflow_recovered(turn) -> bool:
    """Make an oversized conversation smaller; True when the turn may go on.

    Only claude. Images are what grow a request past the size limit, so they are
    taken out of the transcript first, which keeps every word; the rewrite runs
    when the turn releases its session. With no image to take out, ``/compact``
    is tried. The automatic continuation tries neither step again until a turn
    lands, so a conversation that stays too big ends on the error card.
    """
    client = turn.client
    if turn._prompt_depth != 0 or not capabilities_of(client).keeps_session_across_compaction:
        return False
    if _overflow_superseded(turn):
        return False
    # Read before the awaits: a Stop landing during them must veto the replay.
    turn._overflow_stop_gens = (
        getattr(turn.slot, "_stop_generation", 0),
        _session_stop_generation(turn),
    )
    sid = await _strippable_sid(turn)
    if _overflow_superseded(turn) or (not sid and turn._escalation.one_shot_spent):
        return False
    if turn_credit_cap.ends_on_error(turn):
        # Neither /compact nor the resend: each is one more billed prompt. Images
        # cost nothing to take out, so the next message still fits.
        if sid:
            turn.slot._overflow_images_stripped = True
            turn.strip_images_sid = sid
            needs_session_reset = True
            turn.needs_session_reset = needs_session_reset
        return False
    from kiro_crew.dashboard import gateway_notice as gn

    await _persist_partial_reply(turn, "error: context overflow")
    if sid:
        text = "ℹ️ This chat got too big to send. Images are removed to continue."
        token = gn.GATEWAY_NOTICE_CONTEXT_OVERFLOW_REMOVING_IMAGES
    else:
        text = "ℹ️ This chat got too big to send. It is compacted to continue."
        token = gn.GATEWAY_NOTICE_CONTEXT_OVERFLOW_COMPACTING
    # A quiet notice, since nothing is asked of the person; the retry kind keeps
    # it out of a failed wake's transcript the way other auto-retry rows are.
    turn.slot.append(
        "notice",
        text,
        "msg msg-info",
        meta={"kind": TRANSIENT_RETRY_KIND, **gn.gateway_notice_meta(token)},
    )
    if sid:
        turn.slot._overflow_images_stripped = True
        turn.strip_images_sid = sid
        needs_session_reset = True  # the rewrite needs the process down
        turn.needs_session_reset = needs_session_reset
        return True
    budget = turn.state.sessions.compact_wait_budget_secs()
    # An inline harness finishes /compact inside that turn and sends no status
    # afterwards, so the turn's own end is the verdict; a wait would hold the slot.
    verdict_wait = 0.0 if capabilities_of(client).compacts_inline else budget
    try:
        await asyncio.wait_for(client.compact(), timeout=budget)
        result = await client.wait_for_compaction(timeout=verdict_wait)
    except Exception:
        logger.warning("Overflow compaction failed for slot %s", turn.slot.key, exc_info=True)
        # It may still finish before the next prompt, which then needs the skills
        # context back; a second injection does no harm.
        _restore_skills_context_after_compaction(turn)
        return False
    if result.get("type") != "completed":
        logger.warning("Overflow compaction %s for slot %s", result.get("type"), turn.slot.key)
        return False
    _restore_skills_context_after_compaction(turn)
    # Spent only now, so a compaction that failed leaves the next turn its try.
    turn._escalation.arm_discard(clear_streak=True)
    return effective_session_key(turn.slot) == turn.session_key


def _overflow_superseded(turn) -> bool:
    """Whether a Stop or a newer message means an overflow must not go on."""
    if _replay_owes_delivery(turn):
        return False
    return bool(
        _should_suppress_requeue(turn.slot)
        or _stop_pressed(turn)
        or _has_user_queued_followup(turn.slot)
        or person_pending_steers(turn.slot)
    )


async def _strippable_sid(turn) -> str:
    """The native session whose images may be taken out now, else ``""``.

    A non-persistent chat's teardown deletes its history, and attached
    sub-agents still use the process the rewrite has to stop.
    """
    slot = turn.slot
    # The flag stops only the automatic continuation from trying again, so a
    # rewrite that failed leaves the next message a person sends its try.
    if (slot._overflow_images_stripped and turn._synthetic_recovery_turn) or getattr(
        slot, "memory_mode", "persistent"
    ) != "persistent":
        return ""
    sid = turn.state.sessions.mapped_sid(turn.session_key)
    if not sid:
        logger.info("Overflow on slot %s: no native session to take images out of", slot.key)
        return ""
    if not await asyncio.to_thread(_has_strippable_images, sid):
        return ""
    if await subagents_attached_async(turn.state, slot, turn.session_key, "context_overflow"):
        return ""
    return sid


def _has_strippable_images(sid: str) -> bool:
    try:
        path = claude_image_strip.transcript_path(sid)
        if path is None:
            logger.info("Overflow on session %s: its transcript was not found", sid)
            return False
        return claude_image_strip.has_images(path)
    except (OSError, UnicodeError):
        logger.warning("Could not read the transcript of session %s", sid, exc_info=True)
        return False


async def _binding_rebuild_allowed(turn) -> bool:
    """Whether a thinking-binding mismatch may discard and replay once.

    Only an outer turn with no model activity yet: a reply, thought or
    tool call that already landed could repeat a side effect. The
    one-shot is shared with the image-history and poisoned-conversation
    recoveries, so a failed fresh conversation cannot loop. Attached
    sub-agents still use the native conversation, so a discard waits for
    them. The probe yields, so every user-intent signal is read again
    after it; the ledger re-checks them at the drain and consume seams.
    A sub-agent completion still owed to the parent skips the intent
    vetoes, as in the image-history arm: it is requeued as the
    completion it is, so no Stop or newer message can drop it.
    """
    _escalation = turn._escalation
    _prompt_depth = turn._prompt_depth
    _turn_emitted = turn._turn_emitted
    _turn_thought = turn._turn_thought
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state

    def _intent_unchanged() -> bool:
        if _replay_owes_delivery(turn):
            return True
        return (
            not _should_suppress_requeue(slot)
            and not _stop_pressed(turn)
            and not _has_user_queued_followup(slot)
            and not person_pending_steers(slot)
        )

    if (
        _prompt_depth != 0
        or _turn_emitted
        or _turn_thought
        or turn._turn_tool_calls
        or _escalation.one_shot_spent
        or not _intent_unchanged()
    ):
        return False
    if await subagents_attached_async(state, slot, session_key, "thinking_binding_recovery"):
        return False
    return _intent_unchanged() and effective_session_key(slot) == session_key


async def _on_process_died(turn: _ChatTurn, exc) -> None:
    """The session's process died under the turn."""
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.failed_job_turns import cut_by_engine_death

    _prompt_depth = turn._prompt_depth
    slot = turn.slot
    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    client = turn.client

    logger.warning("ACP process died in slot %s: %s — resetting session", slot.key, exc)
    # The class this handler caught is a fact only this site holds, and the
    # closer in `_turn_close_crew_log` (chat_turn/crew_log_attribution.py), from `_run_chat`'s
    # `finally`, reads `_crew_log_error` for it, so naming it here is what keeps
    # `turn/failed` from reporting an unnamed failure.
    _crew_log_error = type(exc).__name__
    turn._crew_log_error = _crew_log_error
    needs_session_reset = True
    turn.needs_session_reset = needs_session_reset
    # The process died mid-answer, so kiro-cli never wrote this prompt to
    # its log and the ``session/load`` the next claim runs lacks it: the
    # reset returns a drained merge card to the queue whether or not a
    # recovery is queued below (``_native_session_lacks_the_prompt``).
    if getattr(exc, "ambiguous_delivery", False) is True:
        # Every steer written into this turn sits in the same stalled pipe as
        # its prompt, so the teardown requeues each as possibly delivered.
        slot._steer_possibly_delivered.update(slot._pending_steers)
    await _persist_partial_reply(turn, "error: process died")
    # WHOSE failure was this? A process this slot was sharing -- with a
    # sub-agent of its own, or with a co-tenant session -- died for reasons
    # this slot has no account of, and charging it to this slot's recovery
    # budget is what put "Session stuck — please start a new chat" in front
    # of users who had done nothing. The death was classified ONCE where it
    # was detected, so this reads that record rather than forming its own.
    #
    # Recovery still has to be bounded, so the attempt is counted either way
    # -- against this slot when the runtime was its own, against the
    # shared-death streak when it was not, under the SAME ladder limit. A
    # single-tenant runtime, which is every runtime at cap 1 with no
    # sub-agent on it, takes the first branch.
    _own_fault = runtime_death.caused_by_this_session(client)
    # A Stop that already resolved to idle is invisible to the suppress
    # check, and the record `_queue_recovery` arms sees only a later Stop, so
    # only this gate can see it (the same pairing as _on_acp_session_not_found).
    _stopped = _should_suppress_requeue(slot) or _stop_pressed(turn)
    if _own_fault:
        # A death during the person's Stop (a hard Stop is what kills the
        # runtime) is not charged: the turn ends here unreplayed and never
        # lands, so no landed reset would hand the charge back.
        if not _stopped:
            slot._acp_pipe_death_retries += 1
    else:
        runtime_death.note_shared_death(slot.key)
    # Both counts run side by side and the limit is tested against whichever
    # is further along, so a shared death never refunds spent budget.
    _death_attempts = max(slot._acp_pipe_death_retries, runtime_death.shared_deaths(slot.key))
    if not _own_fault:
        logger.warning(
            "slot %s lost a turn to a SHARED runtime's death (%d running) — "
            "re-queuing without charging this session",
            slot.key,
            _death_attempts,
        )
    if _stopped:
        pass
    elif (
        _prompt_depth == 0
        # A turn the agent started has no prompt to replay: it gives up below.
        and not turn._agent_started
        and not turn_credit_cap.ends_on_error(turn)
        and _death_attempts <= SESSION_RECOVERY_MAX_ATTEMPTS
    ):
        # Persisted card: reliably visible at turn-teardown (an ephemeral
        # chat_status is dropped by the frontend once the streaming turn ends).
        # slot.append already emits ONE chat_message (via _on_message /
        # _broadcast_chat_message in ws_mode) AND persists the card — do NOT
        # also broadcast_ws("chat_message") or the UI renders a duplicate card
        # until the post-turn history refresh reconciles it.
        slot.append(
            "error",
            gn.GATEWAY_CONNECTION_LOST_RETRYING_TEXT,
            "msg msg-err",
            meta={
                "kind": TRANSIENT_RETRY_KIND,
                **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CONNECTION_LOST_RETRYING),
            },
        )
        _requeue_text, _requeue_payload = build_recovery_requeue(
            _message_without_merge_cards,
            _work_landed(turn),
            cause=ResetCause.CONNECTION_LOST,
            message_is_synthetic=_is_synthetic,
            # A request-frame drain stall may have delivered the buffered
            # prompt to a kiro-cli that resumed reading; replaying it verbatim
            # would run its tools twice. Resume from restored state instead.
            ambiguous_delivery=getattr(exc, "ambiguous_delivery", False),
        )
        _queue_recovery(
            turn,
            0,
            _requeue_text,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=_requeue_payload,
            provenance=(turn._current_recovery_provenance if not _work_landed(turn) else None),
            charged="_acp_pipe_death_retries" if _own_fault else SHARED_DEATH,
        )
    elif _death_attempts > SESSION_RECOVERY_MAX_ATTEMPTS:
        # Two verdicts, because the user's next move differs. A session whose
        # OWN runtime keeps dying is stuck and a fresh chat is the fix; a
        # session riding a process that keeps being taken out from under it is
        # not stuck at all, and telling that user to start over would discard
        # a healthy conversation over someone else's fault.
        if _own_fault:
            slot.append(
                "error",
                gn.GATEWAY_SESSION_STUCK_TEXT,
                "msg msg-err",
                meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_STUCK),
            )
            turn.died_notice = "chat_stopped_connection_dropped"
        else:
            slot.append(
                "error",
                gn.GATEWAY_SHARED_RUNTIME_RESTARTING_TEXT,
                "msg msg-err",
                meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SHARED_RUNTIME_RESTARTING),
            )
            turn.died_notice = "chat_stopped_agent_restarting"
    elif cut_by_engine_death(turn):
        slot.append(
            "error",
            gn.GATEWAY_CONNECTION_LOST_RETRYING_TEXT,
            "msg msg-err",
            meta={
                "kind": TRANSIENT_RETRY_KIND,
                **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CONNECTION_LOST_RETRYING),
            },
        )
    else:
        slot.append(
            "error",
            gn.GATEWAY_CONNECTION_LOST_GIVE_UP_TEXT,
            "msg msg-err",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CONNECTION_LOST_GIVE_UP),
        )
        turn._gave_up = True
        if turn._agent_started:
            turn.died_notice = "chat_stopped_error"


async def _on_acp_retryable(turn: _ChatTurn, exc) -> None:
    """An ACP error the turn retries on a fresh session."""
    from kiro_crew.dashboard import gateway_notice as gn

    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    _msg = turn._msg
    _prompt_depth = turn._prompt_depth
    client = turn.client
    slot = turn.slot

    logger.info(
        "ACP transient (%s) in slot %s — resetting session",
        _msg[:80],
        slot.key,
    )
    # The ACP subprocess is dead (pipe death) or busy — always reset the
    # session and count the failure, regardless of depth (mirrors the
    # AcpProcessDied / PromptBusyExhaustedError handlers). Only the
    # re-queue is depth-0-gated. Gating this whole block on
    # `_prompt_depth == 0` would let a depth>0 pipe-death fall through to
    # `_on_acp_error_card`: no reset (the next turn hits the dead process)
    # and the failure never counting toward the exhaustion threshold.
    needs_session_reset = True  # checked in _turn_release_session (chat_turn/session_reset.py)
    turn.needs_session_reset = needs_session_reset
    await _persist_partial_reply(turn, "error: process died")
    # Option Y: pipe-death ("process exited"/"not running") shares the
    # _acp_pipe_death_retries counter with the AcpProcessDied handler;
    # genuine "already in progress" busy uses _prompt_busy_retries.
    _is_pipe_death = acp_error_is_pipe_death(exc)
    # Bound BEFORE the branch, not inside it. Both arms below fall
    # through to the same `elif _exhausted:` reporting, which reads this
    # flag -- so binding it only where a death is involved leaves the
    # genuine-busy path reading an unbound local and raising
    # UnboundLocalError *inside* an except handler, which escapes past
    # _run_chat's finally and replaces the terminal card with nothing. True is
    # also the right answer for busy: nothing shared died, the slot's own
    # conversation is occupied, so the pre-existing "start a new chat"
    # verdict is the correct one and stays unchanged.
    _own_fault = True
    # A Stop in flight or already resolved: see the same gate in _on_process_died.
    _stopped = _should_suppress_requeue(slot) or _stop_pressed(turn)
    if _is_pipe_death:
        # The pipe death that arrives as a plain AcpError is the same
        # mid-answer death the typed arm handles: the reloaded native
        # session lacks this prompt, so the reset returns a drained
        # merge card to the queue (``_native_session_lacks_the_prompt``).
        # A busy session refused the prompt before any output, so there
        # the restore follows from nothing having streamed.
        # Same attribution question as `_on_process_died`,
        # and the same answer: this arm catches the pipe-death that
        # arrives as an AcpError instead of a typed one, so a shared
        # process's death must not land on this slot's budget here
        # either. A single-tenant runtime takes the first branch and is
        # unchanged.
        _own_fault = runtime_death.caused_by_this_session(client)
        if _own_fault:
            # Not charged during a Stop, as in _on_process_died.
            if not _stopped:
                slot._acp_pipe_death_retries += 1
        else:
            runtime_death.note_shared_death(slot.key)
        _exhausted = (
            max(slot._acp_pipe_death_retries, runtime_death.shared_deaths(slot.key))
            > SESSION_RECOVERY_MAX_ATTEMPTS
        )
        _status = gn.GATEWAY_CONNECTION_LOST_RETRYING_TEXT
        turn._status = _status
        _retry_notice = gn.GATEWAY_NOTICE_CONNECTION_LOST_RETRYING
    else:
        slot._prompt_busy_retries += 1
        _exhausted = slot._prompt_busy_retries > 3
        _status = gn.GATEWAY_SESSION_BUSY_RETRYING_TEXT
        turn._status = _status
        _retry_notice = gn.GATEWAY_NOTICE_SESSION_BUSY_RETRYING
    if _stopped:
        pass
    elif _exhausted:
        logger.info("Retry budget exhausted for slot %s (own_fault=%s)", slot.key, _own_fault)
        # Same two verdicts as the sibling arms: telling a user whose
        # conversation is healthy to discard it, because a process it
        # merely shared kept dying, is the harm this whole change removes
        # -- and this arm reaches the same users, just via a plain
        # AcpError rather than the typed death.
        if _own_fault:
            slot.append(
                "error",
                gn.GATEWAY_SESSION_STUCK_TEXT,
                "msg msg-err",
                meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_STUCK),
            )
            turn.died_notice = (
                "chat_stopped_connection_dropped" if _is_pipe_death else "chat_stopped_unrecovered"
            )
        else:
            slot.append(
                "error",
                gn.GATEWAY_SHARED_RUNTIME_RESTARTING_TEXT,
                "msg msg-err",
                meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SHARED_RUNTIME_RESTARTING),
            )
            turn.died_notice = "chat_stopped_agent_restarting"
    elif _prompt_depth == 0 and not turn_credit_cap.ends_on_error(turn):
        # Single emit (see the _on_process_died note): slot.append persists +
        # broadcasts one chat_message via _on_message; no explicit broadcast_ws.
        logger.info(
            "Re-queuing slot %s after transient (pipe_death=%s, attempt %d)",
            slot.key,
            _is_pipe_death,
            (
                max(slot._acp_pipe_death_retries, runtime_death.shared_deaths(slot.key))
                if _is_pipe_death
                else slot._prompt_busy_retries
            ),
        )
        slot.append(
            "error",
            turn._status,
            "msg msg-err",
            meta={"kind": TRANSIENT_RETRY_KIND, **gn.gateway_notice_meta(_retry_notice)},
        )
        _requeue_text, _requeue_payload = build_recovery_requeue(
            _message_without_merge_cards,
            _work_landed(turn),
            # Shared branch: `_status` above already told the user
            # which of the two happened, so the continuation must
            # agree with it rather than pick one.
            cause=(ResetCause.CONNECTION_LOST if _is_pipe_death else ResetCause.SESSION_BUSY),
            message_is_synthetic=_is_synthetic,
        )
        _queue_recovery(
            turn,
            0,
            _requeue_text,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=_requeue_payload,
            provenance=(turn._current_recovery_provenance if not _work_landed(turn) else None),
            charged=(
                "_prompt_busy_retries"
                if not _is_pipe_death
                else "_acp_pipe_death_retries" if _own_fault else SHARED_DEATH
            ),
        )
    else:
        # depth>0 with budget remaining: session already reset + failure
        # counted above; do NOT re-queue (mirrors AcpProcessDied /
        # PromptBusyExhaustedError) — surface feedback so the nested turn
        # doesn't fail silently against the now-dead process.
        if _is_pipe_death:
            _retry_msg = gn.GATEWAY_CONNECTION_LOST_GIVE_UP_TEXT
            _give_up = gn.GATEWAY_NOTICE_CONNECTION_LOST_GIVE_UP
        else:
            _retry_msg = gn.GATEWAY_SESSION_BUSY_GIVE_UP_TEXT
            _give_up = gn.GATEWAY_NOTICE_SESSION_BUSY_GIVE_UP
        slot.append("error", _retry_msg, "msg msg-err", meta=gn.gateway_notice_meta(_give_up))
        turn._gave_up = True


async def _on_acp_session_not_found(turn: _ChatTurn, exc) -> None:
    """The session the turn spoke to is gone."""
    from kiro_crew.dashboard import gateway_notice as gn

    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    _prompt_depth = turn._prompt_depth
    _turn_emitted = turn._turn_emitted
    session_key = turn.session_key
    slot = turn.slot
    # The backend process is alive but holds no session under the id this
    # chat is bound to, so the dead-provider eviction never fires and a
    # plain retry draws the same answer. Reset drops the live binding and
    # keeps the session-map entry, so the next claim spawns a fresh
    # process that session/loads the SAME backend id (falling back to a
    # new session plus history replay only when that load fails). ONE
    # retry per landed turn: a backend that loses it again ends here.
    # A credential failure rides the same path, worded for its cause.
    # So does a prompt Kiro refused with a token Crew has since renewed: this engine
    # did not ask for the new one.
    _creds = acp_error_needs_fresh_credentials(exc)
    _refused = getattr(exc, "signed_in_refused", False) is True
    logger.warning(
        "Backend %s for slot %s — re-loading on a fresh runtime",
        (
            "was refused with a sign-in since renewed"
            if _refused
            else "could not load its cloud credentials" if _creds else "lost the session"
        ),
        slot.key,
    )
    needs_session_reset = True  # checked in _turn_release_session (chat_turn/session_reset.py)
    turn.needs_session_reset = needs_session_reset
    # Either cause replaces the process before the model answered, so
    # nothing it reloads holds this prompt: the reset returns a drained
    # merge card to the queue (``_native_session_lacks_the_prompt``).
    await _persist_partial_reply(
        turn,
        (
            "error: sign-in refused"
            if _refused
            else "error: cloud credentials not loaded" if _creds else "error: session not found"
        ),
    )
    if (
        _refused
        and not _turn_emitted
        and _prompt_depth == 0
        and not slot._session_not_found_retry_used
        and not turn_credit_cap.ends_on_error(turn)
        and not (_should_suppress_requeue(slot) or _stop_pressed(turn))
    ):
        # KAS stored the refused prompt, and the new process loads that history. Before
        # the Stop read below, since it awaits an answer.
        await _discard_unanswered_attempt(turn)
    # A Stop that already resolved to idle is invisible to the suppress
    # check; the replay snapshots below are post-Stop, so only this gate
    # can see it. It also keeps an owed completion's discard: no signal here
    # tells a hard kill that settled back to idle from a soft Stop, and a kill
    # discards it with the rest of the queue.
    # shortcut: a soft Stop on the turn drops an owed completion too; upgrade if
    # the stop machine gains a kill-only counter.
    if _should_suppress_requeue(slot) or _stop_pressed(turn):
        pass
    elif (
        _prompt_depth == 0
        and not slot._session_not_found_retry_used
        and not turn_credit_cap.ends_on_error(turn)
    ):
        slot._session_not_found_retry_used = True
        slot.append(
            "error",
            credential_retry_notice(exc) if _creds else SESSION_NOT_FOUND_RETRY_TEXT,
            "msg msg-err",
            meta={
                "kind": TRANSIENT_RETRY_KIND,
                **gn.gateway_notice_meta(
                    gn.GATEWAY_NOTICE_SIGN_IN_RENEWED_RETRYING
                    if _refused
                    else (
                        gn.GATEWAY_NOTICE_CREDENTIALS_RELOADING
                        if _creds
                        else gn.GATEWAY_NOTICE_SESSION_RECONNECTING
                    )
                ),
            },
        )
        # A sub-agent completion the model never read is still owed to the
        # parent: as in the binding and image-history arms, it is queued as the
        # completion it is, with no replay record a newer message could revoke.
        if _replay_owes_delivery(turn):
            _requeue_owed_completion(turn)
            return
        _requeue_text, _requeue_payload = build_recovery_requeue(
            _message_without_merge_cards,
            _work_landed(turn),
            cause=ResetCause.CONNECTION_LOST,
            message_is_synthetic=_is_synthetic,
        )
        # Snapshot BEFORE the enqueue: the reset in _turn_release_session
        # (chat_turn/session_reset.py) is awaited, and a Stop landing there must veto the replay.
        _snf_stop_gen = getattr(slot, "_stop_generation", 0)
        _snf_session_stop_gen = _session_stop_generation(turn)
        _snf_qid = _queue_recovery(
            turn,
            0,
            _requeue_text,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=_requeue_payload,
            provenance=(turn._current_recovery_provenance if not _work_landed(turn) else None),
        )
        replays_of(slot).arm(
            ReplayFamily.SESSION_NOT_FOUND,
            entry_id=_snf_qid or "",
            session_key=session_key,
            stop_gen=_snf_stop_gen,
            session_stop_gen=_snf_session_stop_gen,
        )
    elif _refused:
        await _on_acp_error_card(turn, exc)
    elif _creds:
        # The fresh process failed too, so the helper itself is broken
        # and a new chat would fail the same way: the provider's own
        # instruction is the only actionable line. The token words the card in
        # the reader's language and carries that instruction verbatim as its
        # detail; the English stays for the log and the channel mirrors.
        _give_up = f"Error: {credential_give_up_text(exc)} Then send your message again."
        slot.append(
            "error",
            _give_up,
            "msg msg-err",
            meta=gn.gateway_notice_meta(
                gn.GATEWAY_NOTICE_CREDENTIALS_RELOAD_FAILED,
                detail=credential_give_up_detail(exc),
            ),
        )
        turn.died_notice = "chat_stopped_error"
    else:
        slot.append(
            "error",
            SESSION_NOT_FOUND_GIVE_UP_TEXT,
            "msg msg-err",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_RECONNECT_GIVE_UP),
        )
        turn.died_notice = "chat_stopped_error"


async def _on_acp_binding_mismatch(turn: _ChatTurn, exc) -> None:
    """The conversation is bound to another session."""
    from kiro_crew.dashboard import gateway_notice as gn

    _attachment_meta = turn._attachment_meta
    _attachments = turn._attachments
    _escalation = turn._escalation
    _is_synthetic = turn._is_synthetic
    message = turn.message
    session_key = turn.session_key
    slot = turn.slot
    # The provider rejected preserved thinking that is bound to another
    # conversation prefix. Resending the same native conversation repeats
    # the rejection, so this is the image-history recovery's shape: discard
    # only the resume SID once, replay the turn from Kiro Crew's transcript
    # on a fresh conversation, and let the ledger veto the replay on a
    # later Stop, steer, queued follow-up or rebind. A refused rebuild
    # falls through to the terminal error in `_on_acp_error_card`.
    await _persist_partial_reply(turn, "error: thinking binding mismatch")
    # Not a transient outage cycle: no retry, fallback or streak
    # bookkeeping may leak into the rebuilt conversation.
    _escalation.arm_discard(clear_streak=True)
    needs_conversation_discard = True
    turn.needs_conversation_discard = needs_conversation_discard
    slot._transient_5xx_retries = 0
    slot._infra_retries = 0
    slot._fallback_candidate_idx = 0
    slot._fallback_walked = []
    slot._fallback_walk_excluded_providers = frozenset()
    if turn_credit_cap.ends_on_error(turn):
        # The conversation is still discarded, so the next message starts a fresh one.
        await _on_acp_error_card(turn, exc)
        return
    slot.append(
        "error",
        "⟳ Preserved model reasoning no longer matches this conversation — "
        "rebuilding the model session from this chat and retrying once…",
        "msg msg-err",
        meta={
            "kind": TRANSIENT_RETRY_KIND,
            **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_REASONING_MISMATCH_REBUILDING),
        },
    )
    if _replay_owes_delivery(turn):
        # An owed sub-agent completion is queued as the completion it
        # is: no recovery record, so nothing cancels it before it runs
        # and the parent still receives the result.
        _requeue_owed_completion(turn)
    else:
        _binding_replay_meta: dict[str, Any] | None = None
        if _attachment_meta:
            _binding_replay_meta = {k: list(v) for k, v in _attachment_meta.items()}
        elif _attachments:
            _binding_replay_meta = {"files": list(_attachments)}
        # Snapshot BEFORE the enqueue: the discard in _turn_release_session
        # (chat_turn/session_reset.py) is awaited, and a Stop landing there must veto the replay.
        _binding_stop_gen = getattr(slot, "_stop_generation", 0)
        _binding_session_stop_gen = _session_stop_generation(turn)
        _binding_qid = _queue_recovery(
            turn,
            0,
            message,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=payload_for_replay(_is_synthetic),
            extra_meta=_binding_replay_meta,
            provenance=(turn._current_recovery_provenance if not turn._turn_emitted else None),
        )
        replays_of(slot).arm(
            ReplayFamily.THINKING_BINDING,
            entry_id=_binding_qid or "",
            session_key=session_key,
            stop_gen=_binding_stop_gen,
            session_stop_gen=_binding_session_stop_gen,
        )


#: Tool calls of the interrupted turn named to the fresh conversation.
_OVERFLOW_LISTED_CALLS = 30


async def _on_acp_context_overflow(turn: _ChatTurn, exc) -> None:
    """Carry on after :func:`_overflow_recovered` made the conversation fit."""
    from kiro_crew.dashboard.chat_utils_injected_rows import POSTTOKEN_RECOVERY_PREFIX

    slot = turn.slot
    if _replay_owes_delivery(turn):
        _requeue_owed_completion(turn)
        return
    if _work_landed(turn) or turn._turn_thought or turn._turn_tool_calls:
        # Work already landed, so the request is not sent again.
        text = (
            f"{POSTTOKEN_RECOVERY_PREFIX}\n"
            "The conversation grew too big for one request and was made smaller. Old images "
            "and long tool results may be gone. Check the current state before repeating "
            "anything that changes it, read large files and images in small parts, then "
            "finish the request."
        )
        payload = RecoveryPayload.CONTINUATION
        extra_meta = provenance = None
    else:
        text = turn._message_without_merge_cards
        payload = payload_for_replay(turn._is_synthetic)
        provenance = turn._current_recovery_provenance
        extra_meta = None
        if turn._attachment_meta:
            extra_meta = {k: list(v) for k, v in turn._attachment_meta.items()}
        elif turn._attachments:
            extra_meta = {"files": list(turn._attachments)}
    qid = _queue_recovery(
        turn,
        0,
        text,
        kind=SYNTHETIC_RECOVERY_KIND,
        payload=payload,
        extra_meta=extra_meta,
        provenance=provenance,
    )
    stop_gen, session_stop_gen = turn._overflow_stop_gens
    replays_of(slot).arm(
        ReplayFamily.CONTEXT_OVERFLOW,
        entry_id=qid or "",
        session_key=turn.session_key,
        stop_gen=stop_gen,
        session_stop_gen=session_stop_gen,
    )


async def _on_acp_image_unsupported(turn: _ChatTurn, exc, _image_replay_owed) -> None:
    """The model refused the turn's image format."""
    from kiro_crew.dashboard import gateway_notice as gn

    _escalation = turn._escalation
    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    session_key = turn.session_key
    slot = turn.slot
    # Kiro accepted this turn with no new attachment, then rejected an
    # image carried by the native conversation. Retrying that same
    # session is deterministic; discard only its resume SID so the
    # dashboard/channel identity and text transcript survive. The fresh
    # session receives Kiro Crew's bounded text replay, never native
    # binary image blocks. One-shot accounting is shared with the
    # canary-based poison recovery, so a failed fresh attempt cannot
    # enter a discard loop.
    #
    # "No new image" is TWO facts, not one. `_attachments` covers the
    # dashboard upload lists, but a channel turn (and a dashboard turn
    # that types a path) carries its image as a bare path inside the
    # message TEXT, which `build_prompt_blocks` inlines as a real image
    # block for the CURRENT turn while `_attachments` stays empty. Such a
    # rejection is of the image the user just sent: discarding the
    # conversation would clear a healthy resume SID and the verbatim
    # replay would re-inline the same bytes, so it must fall through to
    # the terminal error in `_on_acp_error_card`, whose formatted text
    # already says to remove or re-encode the attachment.
    await _persist_partial_reply(turn, "error: terminal")
    _escalation.arm_discard(clear_streak=True)
    needs_conversation_discard = True
    turn.needs_conversation_discard = needs_conversation_discard
    if turn_credit_cap.ends_on_error(turn):
        # As in _on_acp_binding_mismatch: discarded, and not sent again.
        await _on_acp_error_card(turn, exc)
        return
    if _work_landed(turn):
        # A tool or assistant output already landed. Continue from the
        # persisted transcript rather than replaying the original user
        # request and potentially repeating a completed side effect.
        _image_recovery_text = _POSTTOKEN_RECOVER_MSG
        _image_recovery_payload = RecoveryPayload.CONTINUATION
    else:
        # No model activity landed, so the current text is safe to
        # replay verbatim after removing the poisoned native history.
        # Without its merge-card frames: the finally puts the cards'
        # contexts back on the queue and the replay turn drains them.
        _image_recovery_text = _message_without_merge_cards
        _image_recovery_payload = payload_for_replay(_is_synthetic)
    slot.append(
        "error",
        "⟳ The backend retained an image it can no longer process — "
        "restarting the model session without binary image history and "
        "continuing…",
        "msg msg-err",
        meta={
            "kind": TRANSIENT_RETRY_KIND,
            **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_IMAGE_HISTORY_RESTARTING),
        },
    )
    if _image_replay_owed:
        # An owed completion is queued as the completion it is: no
        # recovery record, so nothing cancels it before it runs.
        _requeue_owed_completion(turn)
    else:
        # Snapshot the stop counters and the binding BEFORE the enqueue:
        # the conversation discard and the pending-reset consume are
        # awaited between here and the drain's dispatch, and a soft Stop
        # landing in that window preserves the queue while `_stopping`
        # snaps back to idle. A SYNTHETIC_RECOVERY_KIND item carries no
        # family record of its own, so without these the drain would
        # dispatch a cancelled turn and re-run a remaining destructive
        # step. Same guard, same words, as the sibling
        # poisoned-conversation canary recovery.
        _image_stop_gen = getattr(slot, "_stop_generation", 0)
        _image_session_stop_gen = _session_stop_generation(turn)
        _image_qid = _queue_recovery(
            turn,
            0,
            _image_recovery_text,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=_image_recovery_payload,
            provenance=(turn._current_recovery_provenance if not _work_landed(turn) else None),
        )
        replays_of(slot).arm(
            ReplayFamily.IMAGE_HISTORY,
            entry_id=_image_qid or "",
            session_key=session_key,
            stop_gen=_image_stop_gen,
            session_stop_gen=_image_session_stop_gen,
        )


def _throttle_retry_base_delay(exc: BaseException, attempt: int) -> float:
    """The ladder's wait before re-sending a throttled turn, before the shared floor.

    Kiro's per-user limit waits only what is left of the request limit gate's
    cool-down, because the gate holds the re-send for the rest of it; with no active
    gate it is the ladder's own curve. The curve's attempt is clamped to
    ``TRANSIENT_RETRIES``: that limit's window can run past it by hundreds of
    attempts, and the curve's power of two overflows a float past attempt 1024.
    """
    delay = throttle_retry_delay(min(attempt, TRANSIENT_RETRIES))
    if request_limit_gate.paces(exc):
        delay = request_limit_gate.retry_delay(delay)
    return delay


def _ladder_started(slot: _ChatSlot) -> float:
    """When the slot's open retry ladder took its first retry, or ``0.0`` when none is open.

    The start stays on the slot after a ladder ends, so a ladder with no retry yet
    reads as one that starts now.
    """
    return slot._transient_ladder_started if slot._transient_5xx_retries > 0 else 0.0


def _paced_resend_open(slot: _ChatSlot, exc: BaseException, delay: float) -> bool:
    """Whether a turn that the request limit gate paces still has time for a re-send.

    The re-send goes in *delay* seconds, when the cool-down ends, and that has to be
    inside the turn's wait.
    """
    return request_limit_gate.recovery_open(exc, _ladder_started(slot), delay=delay)


def _keeps_pending_row(exc: BaseException, in_recovery_window: bool) -> bool:
    """Whether a re-send keeps the standing pending row instead of adding one more.

    Inside the recovery window one row covers the outage. With the request limit gate
    active, a per-user throttle keeps one row from its first re-send, because the
    gate's hold can show that row before Kiro throttles the prompt.
    """
    if in_recovery_window:
        return True
    return request_limit_gate.paces(exc)


async def _on_acp_transient_retry(turn: _ChatTurn, exc) -> None:
    """A transient error before the first token: retry the turn."""
    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    _msg = turn._msg
    _prompt_depth = turn._prompt_depth
    slot = turn.slot
    # Transient backend 5xx (InternalServerError / DispatchFailure /
    # ConnectionReset, JSON-RPC -32603): the kiro-cli process is ALIVE —
    # only the model backend hiccupped — so do NOT reset the session
    # (needs_session_reset stays False). Re-prompt the SAME live session
    # with bounded backoff, reusing the llm_helpers transient classifier
    # + backoff curve landed for unattended callers.
    # _run_chat's `not _turn_emitted` guard means no assistant tokens
    # or tool calls have been delivered this turn, so re-prompting can't
    # double-stream output or re-run a side-effecting tool. Auth/validation
    # errors are excluded by the classifier and fall through to the bare
    # error in `_on_acp_error_card` (fail-fast). On budget exhaustion the
    # elif for this arm goes false and the next arm in chat_runner tries a
    # fallback-model swap first (`_fallback_swap_for_turn` ->
    # `_on_acp_transient_exhausted`). Only when no fallback applies does
    # `_on_acp_error_card` surface a clean ❌ on a still-resumable session —
    # unless CONSECUTIVE cycles exhaust this way, in which case it escalates
    # to a session destroy (poisoned persisted conversation; see its
    # escalation block).
    #
    # A connection failure (the network path dropped, no provider
    # answer) may run past TRANSIENT_RETRIES while the recovery window
    # opened at the ladder's first retry is still open, on a backoff
    # capped at CONNECTION_RETRY_MAX_DELAY, so a short outage resumes
    # the turn instead of ending it. Past the window it falls through to
    # the same branches as an exhausted provider-error ladder.
    #
    # A throttle waits on its own, longer curve (one KAS attempt is ~6s of
    # the engine's own retries). Every re-send first rewinds the failed
    # prompt, which KAS stored before the model failed, so the model reads
    # one copy instead of one per attempt.
    if slot._transient_5xx_retries == 0:
        slot._transient_ladder_started = time.monotonic()
        slot._transient_ladder_paced = False
    slot._transient_5xx_retries += 1
    _in_recovery_window = slot._transient_5xx_retries > TRANSIENT_RETRIES
    _throttled = acp_error_is_throttle(exc)
    if acp_error_is_connection_failure(exc):
        _base_delay = connection_retry_delay(slot._transient_5xx_retries)
    elif _throttled:
        _base_delay = _throttle_retry_base_delay(exc, slot._transient_5xx_retries)
    else:
        _base_delay = transient_retry_delay(slot._transient_5xx_retries)
    # Local curve, floored by the dependency coordinator's shared
    # cooldown for this provider scope (one schedule per scope, RFC
    # §4.4); a typed throttle is reported to the adaptive controller.
    _delay = _shared_dependency_delay(exc, _base_delay, slot_key=slot.key)
    # With the request limit gate active, the backoff before a per-user re-send never
    # runs past the turn's wait. A re-send it chose then waits at the gate for no
    # more than the rest of the wait, when Resume could send its message again
    # (_bind_request_limit reads the paced flag).
    _paced = request_limit_gate.paces(exc)
    if _paced:
        slot._transient_ladder_paced = True
        _delay = min(_delay, request_limit_gate.recovery_left(slot._transient_ladder_started))
    logger.info(
        "Transient backend error in slot %s (attempt %d/%d%s) — re-prompting "
        "live session in %.1fs: %s",
        slot.key,
        slot._transient_5xx_retries,
        TRANSIENT_RETRIES,
        ", connection recovery window" if _in_recovery_window else "",
        _delay,
        _msg[:80],
    )
    # No tokens streamed (guarded in _run_chat's elif), so no chunk message exists;
    # strip defensively before re-queue all the same.
    slot.purge_chunks()
    if _should_suppress_requeue(slot) or _stop_pressed(turn):
        # A Stop still resolving, or one already resolved: skip the "retrying"
        # card the post-backoff re-read would only withdraw (see
        # _on_process_died). This ends the turn with no requeue, so it owes
        # the same per-turn budget refresh as the post-backoff drop arm below:
        # the attempts counted above would otherwise shorten the next turn's
        # ladder and keep its fallback walk mid-chain.
        slot._transient_5xx_retries = 0
        slot._turn_retries = {}
        slot._infra_retries = 0
        slot._fallback_candidate_idx = 0
        slot._fallback_walked = []
        slot._fallback_walk_excluded_providers = frozenset()
    elif _prompt_depth == 0:
        # Single emit (see the _on_process_died note): slot.append persists +
        # broadcasts one chat_message; no explicit broadcast_ws. Back off,
        # then re-queue — _run_chat's finally dequeues onto the SAME live
        # session (no reset), preserving conversation state.
        # The notice is PENDING, not terminal (the tag stops the UI
        # re-offering a choice that re-runs itself); the post-backoff
        # re-read below is the one path that can leave it standing for a
        # retry that never happened, and it corrects the row in place.
        # Inside the recovery window one standing notice covers the
        # outage: a retrying row is not repeated when only the replays
        # of this same turn have been appended since it. With the request
        # limit gate active, a per-user throttle keeps the row from its first
        # re-send, which can be the row the gate's hold showed.
        # A throttle is an answer, not a dropped connection, so
        # its row says so.
        if _throttled:
            _notice, _notice_text = (
                TRANSIENT_NOTICE_THROTTLE_RETRYING,
                TRANSIENT_THROTTLE_RETRYING_TEXT,
            )
        else:
            _notice, _notice_text = TRANSIENT_NOTICE_RETRYING, TRANSIENT_RETRYING_TEXT
        if not (
            _keeps_pending_row(exc, _in_recovery_window)
            and _pending_notice_tail(slot, _notice) is not None
        ):
            slot.append(
                "error",
                _notice_text,
                "msg msg-err",
                meta={
                    "kind": TRANSIENT_RETRY_KIND,
                    TRANSIENT_NOTICE_META_KEY: _notice,
                },
            )
        with retry_wait(slot, _delay):
            await _recovery_delay(_delay)
        # The rewind awaits a KAS answer, so it runs BEFORE the Stop
        # re-read below: a Stop landing during it still drops the re-send.
        if not (_should_suppress_requeue(slot) or _stop_pressed(turn)):
            if request_limit_gate.paces(exc) and not _paced_resend_open(
                slot, exc, request_limit_gate.cool_left()
            ):
                # A throttle of another session moved the cool-down past this turn's
                # wait during the backoff. End before the rewind: the engine then still
                # holds the request that Resume asks it to finish.
                await _on_acp_error_card(turn, exc)
                return
            await _discard_unanswered_attempt(turn)
        # Re-read the STOP signals after the multi-second backoff: the
        # guard above ran before the wait, and a Stop pressed during it
        # resolves while no prompt is active, so nothing downstream
        # catches this entry (the dispatch-point purge covers the
        # promise-only and post-compaction continuations only). Both
        # signals are needed: the live suppress state for a stop still
        # resolving, and `_stop_pressed()` for one that pressed and
        # already snapped back to "idle" during the wait — which is also
        # the only one that sees a stop issued on a LINKED CHANNEL
        # surface, since that moves the session-scoped count alone.
        #
        # Deliberately NOT the steer / follow-up half of the L1 and
        # post-token re-reads. What is re-queued here is a VERBATIM
        # replay of the user's own message on the `not _turn_emitted`
        # path: no token and no tool call landed, so there is nothing for
        # a correction to contradict, and dropping it would erase the
        # request itself with no output anywhere in the transcript. It is
        # inserted at the HEAD, so a follow-up typed during the backoff
        # simply runs after it — the order the user sent them — and an
        # unconsumed steer is degraded to a head card by
        # `_requeue_unconsumed_steers` in this turn's finally, which
        # dequeues BEFORE the replay. Same two signals, same reason, as
        # `_on_acp_transient_exhausted` (the throttle-exhaustion arm), which
        # replays this identical message.
        if _should_suppress_requeue(slot) or _stop_pressed(turn):
            logger.info(
                "Transient re-prompt dropped for slot %s — stop during the " "%.1fs backoff",
                slot.key,
                _delay,
            )
            _append_transient_give_up(slot, _throttled)
            # A NO-REQUEUE exit ENDS the turn, so this arm owes the same
            # per-turn budget refresh as `_on_acp_error_card` and the landed arm in
            # _turn_persist_and_settle — the refresh the requeue chain would otherwise have reached.
            # The whole ladder, not `-= 1`: a landed turn hands back every
            # attempt, and decrementing alone would leave a slot that had
            # already spent attempts 1..2 permanently short — while a
            # count left standing shortens the next real ladder, inflates
            # its backoff seed and brings the fallback swap closer.
            slot._transient_5xx_retries = 0
            slot._turn_retries = {}
            slot._infra_retries = 0
            slot._fallback_candidate_idx = 0
            slot._fallback_walked = []
            slot._fallback_walk_excluded_providers = frozenset()
        else:
            _count_turn_retry(slot, exc)
            _queue_recovery(
                turn,
                0,
                _message_without_merge_cards,
                kind=SYNTHETIC_RECOVERY_KIND,
                # Verbatim replay: ORIGINAL only if the incoming text was
                # the user's. On a recovery turn it is the runner's
                # continuation.
                payload=payload_for_replay(_is_synthetic),
                provenance=turn._current_recovery_provenance,
            )
    else:
        # depth>0 (nested turn): don't re-queue — surface a clean
        # transient status; the live session stays resumable.
        _append_transient_give_up(slot, _throttled)


def _append_transient_give_up(slot, throttled: bool) -> dict:
    """Append the terminal row of a pre-token retry ladder and return it.

    A throttle ladder names the throttle, not the connection, so the row a
    reader sees last agrees with the retrying rows above it.
    """
    if throttled:
        notice, text = TRANSIENT_NOTICE_THROTTLE_GIVE_UP, TRANSIENT_THROTTLE_GIVE_UP_TEXT
    else:
        notice, text = TRANSIENT_NOTICE_GIVE_UP, TRANSIENT_GIVE_UP_TEXT
    return slot.append("error", text, "msg msg-err", meta={TRANSIENT_NOTICE_META_KEY: notice})


def _announce_fallback_swap(turn: _ChatTurn, exc, _fb_candidate: str) -> None:
    """Record and announce that ``_fallback_swap_for_turn`` moved the turn onto a fallback.

    Both swap arms call it: before the first token (``_on_acp_transient_exhausted``) and
    after output streamed (``_on_acp_posttoken_transient``).
    """
    from kiro_crew.dashboard import gateway_notice as gn

    slot = turn.slot
    # Append-only the session's log (flag-gated, fail-soft). Emitted HERE,
    # in the branch body, so it runs after _fallback_swap_for_turn has
    # released slot._model_pick_lock rather than while it is held. This
    # is the one model decision a transcript cannot answer afterwards:
    # the user picked the primary and the turn ran somewhere else.
    crew_log_emit.on_model_selected(
        turn._crew_log_sid, _fb_candidate, "fallback", turn=turn._crew_log_turn_no
    )
    if len(slot._fallback_walked) == 1:
        # The walk's first swap: `exc` is the SELECTED model's own error. Record
        # whether it was a capacity/rollout refusal, so a card the walk ends on
        # is judged by that model (a Resume returns to it) and not by the last
        # candidate's error (see `_on_acp_error_card`).
        slot._fallback_walk_refused = getattr(exc, "model_unavailable", False) is True
        slot._fallback_walk_server_error = acp_error_is_server_error(exc)
    _fb_primary_safe, _ = redact_exfiltration_urls(
        slot._fallback_primary_model or "the selected model"
    )
    _fb_primary_safe, _ = redact_credentials(_fb_primary_safe)
    _fb_cand_safe = redact(_fb_candidate)
    # Persisted notice card (withheld-pin pattern): the explanation has
    # to survive a reload because the state it explains does (the
    # session stays on the fallback until the restore probe succeeds).

    # Name the selected model's own failure (recorded at the walk's first swap): a
    # provider 5xx throttled nothing, so its row says so. Every other transient keeps
    # the "throttled" row it had.
    def _fb_meta(token: str) -> dict | None:
        # No primary name to show: the row keeps its English wording.
        if not slot._fallback_primary_model:
            return None
        return gn.gateway_notice_meta(token, primary=_fb_primary_safe, fallback=_fb_cand_safe)

    if slot._fallback_walk_server_error:
        slot.append(
            "notice",
            f"⚠️ {_fb_primary_safe} keeps returning server errors — running on "
            f"{_fb_cand_safe} until {_fb_primary_safe} recovers.",
            "msg msg-info",
            meta=_fb_meta(gn.GATEWAY_NOTICE_MODEL_SERVER_ERROR_FALLBACK),
        )
    else:
        slot.append(
            "notice",
            f"⚠️ {_fb_primary_safe} is throttled — running on {_fb_cand_safe} "
            f"until {_fb_primary_safe} recovers.",
            "msg msg-info",
            meta=_fb_meta(gn.GATEWAY_NOTICE_MODEL_THROTTLED_FALLBACK),
        )
    logger.info(
        "Re-queuing slot %s on fallback model %s (candidate %d of chain)",
        slot.key,
        _fb_candidate,
        slot._fallback_candidate_idx,
    )


async def _on_acp_transient_exhausted(turn: _ChatTurn, exc, _fb_candidate) -> None:
    """A transient error before the first token, with the retries spent."""
    _is_synthetic = turn._is_synthetic
    _message_without_merge_cards = turn._message_without_merge_cards
    slot = turn.slot
    # ── Throttle-exhaustion model fallback (agent.fallback_model) ──
    # The same-model budget of `_on_acp_transient_retry` is spent and the error is still
    # transient (throttle/capacity). _fallback_swap_for_turn already
    # moved the live session onto `_fb_candidate` via the substitute
    # set_model path (and returned None — falling through to the
    # terminal arm in `_on_acp_error_card` — when the chain is empty,
    # exhausted, or unusable). Announce the swap visibly (never
    # silent: the user picked the primary, so running elsewhere must
    # be said out loud), then re-queue the SAME message on the SAME
    # live session, exactly like the same-model retry in `_on_acp_transient_retry`.
    #
    # Attempt budget: rewinding the counter grants the candidate
    # exactly one more pass through the same-model arm (`_on_acp_transient_retry`), so
    # each candidate gets FALLBACK_CANDIDATE_ATTEMPTS attempts (this
    # re-queued one + the rewound passes) before the next exhaustion
    # lands back here and advances the chain. The rewind value is
    # derived in ONE place with the unattended surfaces' budget — see
    # llm_helpers.fallback_rewound_transient_budget /
    # FallbackState.should_retry_active. Nested turns
    # (_prompt_depth > 0) get no fallback
    # in v1 and Stop-suppressed cycles never swap (both guarded in
    # _run_chat's elif condition before the side-effecting swap runs).
    slot.purge_chunks()
    _announce_fallback_swap(turn, exc, _fb_candidate)
    slot._transient_5xx_retries = fallback_rewound_transient_budget()
    await asyncio.sleep(transient_retry_delay(1))
    # The rewind runs before the Stop guard below, as in _on_acp_transient_retry.
    if not (_should_suppress_requeue(slot) or _stop_pressed(turn)):
        await _discard_unanswered_attempt(turn)
    # Stop guard AFTER the sleep: a Stop
    # pressed during this backoff resolves while no prompt is active,
    # so without this check the cancelled prompt would be requeued and
    # execute on the fallback anyway. Same two signals the sibling
    # requeue paths use: live suppress state, plus the live Stop signal
    # (monotonic stop generations, slot- and session-scoped, vs. their
    # turn-entry snapshots -- catches a Stop that already resolved back
    # to "idle" during the sleep, from any surface). Skips ONLY the
    # insert — the branch's fall-through bookkeeping is unchanged.
    if _should_suppress_requeue(slot) or _stop_pressed(turn):
        logger.info(
            "model fallback: dropping re-queue on slot %s — stop during backoff",
            slot.key,
        )
        # This arm ENDS the turn, so mirror the per-turn resets of
        # `_on_acp_error_card` and the landed arm in _turn_persist_and_settle that the
        # requeue chain would otherwise have reached: without them the
        # next genuine user turn inherits a near-exhausted transient
        # budget (premature fallback swap + spurious throttle notice)
        # and a restore probe suppressed by the stale walk index.
        slot._transient_5xx_retries = 0
        slot._turn_retries = {}
        slot._infra_retries = 0
        slot._fallback_candidate_idx = 0
        slot._fallback_walked = []
        slot._fallback_walk_excluded_providers = frozenset()
    else:
        # Through _queue_recovery like every other retry: a direct
        # queue_insert carries no admission stamp, so the drain's
        # fail-closed re-check would destroy this fallback-model retry in
        # every channel-linked or unattended session — exactly the
        # long-running jobs most likely to hit throttle fallback.
        _count_turn_retry(slot, exc)
        _queue_recovery(
            turn,
            0,
            _message_without_merge_cards,
            kind=SYNTHETIC_RECOVERY_KIND,
            # Verbatim replay, same rule as in _on_acp_transient_retry.
            payload=payload_for_replay(_is_synthetic),
            provenance=turn._current_recovery_provenance,
        )


async def _pre_token_transient_step(turn: _ChatTurn, exc: BaseException) -> bool:
    """Take the pre-token transient ladder's next step: a retry, or a fallback-model swap.

    False when neither applies: output streamed, the error is not transient
    (unless a spent usage limit on a ``<provider>/<model>`` id can move to a
    fallback of another provider), or the same-model budget is spent and no
    fallback takes the turn.
    """
    slot = turn.slot
    if turn._turn_emitted:
        return False
    if getattr(exc, "usage_limit", False) is True:
        # A spent usage limit is terminal for the provider serving this model:
        # skip same-model retries and try only a fallback naming another provider.
        active = (
            provider_active_model(turn.client)
            or str(getattr(slot, "served_model", "") or "").strip()
            or str(getattr(slot, "_fallback_primary_model", "") or "").strip()
        )
        active_provider = _model_provider(active)
        if (
            not active_provider
            or turn._prompt_depth != 0
            or turn.client is None
            or getattr(exc, "user_rate_limit", False) is True
            or _should_suppress_requeue(slot)
        ):
            return False
        has_excluded_attr = hasattr(slot, "_fallback_walk_excluded_providers")
        prev_excluded: frozenset[str] = getattr(
            slot, "_fallback_walk_excluded_providers", frozenset()
        )
        prior_excluded: frozenset[str] = (
            prev_excluded if getattr(slot, "_fallback_walked", None) else frozenset()
        )
        excluded = frozenset((*prior_excluded, active_provider))
        if has_excluded_attr:
            slot._fallback_walk_excluded_providers = excluded
        try:
            candidate = await _fallback_swap_for_turn(slot, turn.client)
        except BaseException:
            if has_excluded_attr and not getattr(slot, "_fallback_walked", None):
                slot._fallback_walk_excluded_providers = prev_excluded
            raise
        if candidate is None:
            if has_excluded_attr:
                slot._fallback_walk_excluded_providers = prev_excluded
            return False
        await _on_acp_transient_exhausted(turn, exc, candidate)
        return True
    if not acp_error_is_transient(exc):
        return False
    if request_limit_gate.paces(exc):
        # Kiro's per-user limit with the request limit gate active: the wait is the
        # turn's one budget. The turn re-sends only when the gate's hold ends before it.
        retry = _paced_resend_open(slot, exc, request_limit_gate.retry_delay(0.0))
    else:
        retry = slot._transient_5xx_retries < TRANSIENT_RETRIES or connection_recovery_open(
            exc, slot._transient_ladder_started
        )
    if retry:
        await _on_acp_transient_retry(turn, exc)
        return True
    if (
        turn._prompt_depth == 0
        # A failed claim has no session to swap and still holds the dispatch lock,
        # which the swap takes too.
        and turn.client is not None
        # Kiro's per-user rate limit is shared by every model: a swap cannot
        # clear it, so the turn ends on its own error row instead.
        and getattr(exc, "user_rate_limit", False) is not True
        and not _should_suppress_requeue(slot)
        and (candidate := await _fallback_swap_for_turn(slot, turn.client)) is not None
    ):
        await _on_acp_transient_exhausted(turn, exc, candidate)
        return True
    return False


async def _on_request_timeout(turn: _ChatTurn, exc: BaseException, *, single_attempt: bool) -> None:
    """A control-plane request timed out: before any token it takes the transient ladder.

    A session-start or MCP-readiness timeout keeps its own counters and card, so it
    goes straight to the error row, as does any timeout once output streamed. So does
    any timeout of a *single_attempt* turn, which is never sent again.
    """
    on_ladder = not (
        single_attempt
        or turn._turn_emitted
        or getattr(exc, "session_start_failed", False) is True
        or getattr(exc, "mcp_readiness_timeout", False) is True
    )
    if on_ladder and await _pre_token_transient_step(turn, exc):
        return
    await _on_error(turn, exc)
    # The error row ends the cycle, whichever timeout ended it: the next one gets a
    # fresh ladder.
    slot = turn.slot
    slot._transient_5xx_retries = 0
    if turn._prompt_depth == 0:
        _turn_retry_outcomes(slot, "exhausted")
    slot._turn_retries = {}
    slot._infra_retries = 0
    slot._fallback_candidate_idx = 0
    slot._fallback_walked = []
    slot._fallback_walk_excluded_providers = frozenset()


async def _on_acp_posttoken_fallback(turn: _ChatTurn, exc) -> None:
    """A capacity or throttle error after output, with this turn's one continue spent.

    The partial is persisted while the live session is still on the model that wrote
    it, so its usage row and footer name that model; then ``_fallback_swap_for_turn``
    moves the session onto the next candidate, which gets its own continue. A spent or
    unusable chain ends on the error card, whose own persist finds the partial saved.
    """
    await _persist_partial_reply(turn, "error: transient attempt")
    _fb_candidate = await _fallback_swap_for_turn(turn.slot, turn.client)
    if _fb_candidate is None:
        await _on_acp_error_card(turn, exc)
        return
    await _on_acp_posttoken_transient(turn, exc, _fb_candidate)


async def _on_acp_posttoken_transient(turn: _ChatTurn, exc, _fb_candidate: str = "") -> None:
    """A transient error after the turn streamed output.

    With *_fb_candidate*, ``_on_acp_posttoken_fallback`` already persisted the partial
    and moved the live session onto that fallback: the swap is announced and the
    candidate gets its own continue.
    """
    _first_turn_history_assembled = turn._first_turn_history_assembled
    _msg = turn._msg
    _prompt_depth = turn._prompt_depth
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # Post-token transient 5xx: assistant tokens and/or tool calls
    # already streamed this turn (_turn_emitted). Rather than fail-fast,
    # we RECOVER by re-prompting the SAME live session with a CONTINUE
    # instruction. The live ACP/kiro-cli process is still alive and holds
    # the interrupted turn's full context — original prompt, streamed
    # partial text, and any completed tool results — so the model resumes
    # from where it stopped instead of restarting. This is why the
    # tool-call case is not fail-fast: the continue prompt tells the
    # model NOT to re-run tools that already completed, so a post-tool
    # transient recovers safely (the model reads prior tool results and
    # continues) instead of double-running a side-effecting tool. We allow
    # EXACTLY ONE such retry per turn and model (_posttoken_retry_used one-shot; a
    # fallback swap after a capacity or throttle error re-arms it for the candidate).
    # Kiro's per-user limit is the one exception while the gate paces it
    # (request_limit_gate.paces): each throttle after output continues again. A long
    # turn makes many model calls and Kiro can refuse any of them, so one continue
    # does not carry it to its end. Kiro refuses a call before that call answers, so
    # the output since the last continue came from calls it accepted: every continue
    # moved the turn forward. The gate holds each one until the cool-down ends, and
    # Stop and the turn credit cap still end the turn.
    #
    # PARITY NOTE: the subagent path carries a hand-maintained copy of
    # this ladder (subagent.py `_stream_with_transient_retry`) with
    # intentionally identical semantics — same activity predicate,
    # same one-shot post-activity rule. A fix to either copy's
    # predicate or budget rules must be mirrored in the other. One deliberate
    # divergence: the subagent copy sends a continue again, after a wait on the
    # dependency scope, when a throttle or capacity error ends its continue, whether
    # that continue streamed first or not, since its whole run is one turn
    # (docs/system-specs/modules/subagent.md, the in-turn ladder).
    #
    # ACCEPTED TRADEOFF (owner decision — do NOT re-add a
    # tool-call fail-fast guard): a mid-stream 5xx is rare, and the
    # CONTINUE instruction explicitly tells the model to resume rather
    # than re-run completed tools. A residual double-execution risk
    # remains only for a tool that was still IN FLIGHT (dispatched but not
    # yet completed) when the 5xx hit a side-effecting/destructive tool;
    # the owner accepts that narrow risk rather than failing the whole
    # turn fast. This is deliberate — recovering the turn is preferred.
    #
    # ONE-SHOT ACCOUNTING: the allowance is consumed ONLY
    # when a recovery is actually enqueued (set immediately before the
    # enqueue in `_recover_posttoken_transient`, AFTER the eligibility check + backoff). Setting
    # it here — before the Stop-suppressed / nested / cancel-during-sleep
    # gates — would wrongly burn the allowance on paths that never
    # recover, denying a LATER turn its one legitimate recovery. Loop
    # prevention still holds: a re-failure DURING the recovery turn takes
    # the exception path, which resets the flag only when a capacity or
    # throttle error moves the session to the next fallback candidate, and
    # the synthetic recovery turn is excluded from the per-turn reset, so
    # the flag stays True across the recovery and a repeat post-token 5xx
    # surfaces instead of re-queueing forever.
    #
    # APPEND-ONLY design: never retract the streamed partial. We PRESERVE
    # it — finalize it as a normal assistant message exactly like
    # `_on_acp_error_card` — then surface a brief recovery notice, then
    # (if eligible) auto-retry ONCE by re-queueing the CONTINUE
    # instruction (NOT the original message). The user sees an append-only
    # sequence:
    #   [partial] [recover notice] [continued answer]
    # with nothing removed. No frontend reconcile / SSE gate is needed —
    # append-only is correct for both WebSocket and SSE clients.
    # Persisting the partial BEFORE the backoff sleep means a cancel
    # (Stop) during the sleep simply leaves partial+notice shown, no loss.
    # Persist the streamed partial as a real assistant message (copy of
    # `_on_acp_error_card`'s persist pattern): redact, strip the live chunk
    # messages, then append the finalized assistant bubble.
    #
    # BILLING: record this attempt's spend HERE, at the seam, BEFORE the
    # recovery helper runs its backoff + requeue. A post-token transient
    # means the attempt already streamed credits that the live session's
    # `last_prompt_stats` still holds right now, but will NOT survive
    # forward: the next prompt on the live session runs `carry_over()`,
    # which zeroes the credit/token counters (only context state survives
    # — AcpPromptStats.carry_over), so NO continuation's EVENT_COMPLETE
    # can ever recover this attempt's billing. Recording at the seam is
    # safe from double-counting: the recovery continuation is a SEPARATE
    # `_run_chat` turn with its own fresh (zeroed-then-refilled) stats
    # object and its own `_turn_usage_persisted` guard, so it bills only
    # its own spend. This is true for BOTH the ordinary successful requeue
    # and the drop-after-backoff arm inside the helper — neither can carry
    # this attempt's credits, so the seam is the only place that bills them.
    await _persist_partial_reply(turn, "error: transient attempt")
    if _fb_candidate:
        # The partial is already on screen, so the notice reads below the text it
        # interrupts. The allowance re-arms for the candidate and is spent again only
        # by the enqueue.
        _announce_fallback_swap(turn, exc, _fb_candidate)
        slot._posttoken_retry_used = False
    if request_limit_gate.paces(exc) or slot._transient_ladder_paced:
        # The output ended the ladder of any refusal before it, whatever error came next,
        # so a continue that is refused before its own output waits on a full window, not
        # on what is left of one that opened earlier in the turn.
        slot._transient_5xx_retries = 0
    _throttled = acp_error_is_throttle(exc)
    # A throttle waits out the provider's window before the same model hears the
    # continue; a move to a fallback candidate keeps the short wait, as the
    # pre-token swap does.
    if _throttled and not _fb_candidate:
        _retry_delay = _throttle_retry_base_delay(exc, 1)
    else:
        _retry_delay = transient_retry_delay(1)
    await _recover_posttoken_transient(
        slot,
        _msg,
        state=state,
        session_key=session_key,
        _first_turn_history_assembled=_first_turn_history_assembled,
        _prompt_depth=_prompt_depth,
        _queue_recovery=functools.partial(_queue_recovery, turn),
        _stop_pressed=functools.partial(_stop_pressed, turn),
        retry_delay=_retry_delay,
        throttled=_throttled,
    )
    if _fb_candidate and not slot._posttoken_retry_used:
        # The candidate's continue was dropped (Stop, a follow-up or a steer during the
        # backoff), so this cycle ends here: refresh the walk state as the other
        # no-requeue exits do. The sticky _active_fallback_model stays: the session
        # really is on the fallback until the restore probe moves it back.
        slot._fallback_candidate_idx = 0
        slot._fallback_walked = []
        slot._fallback_walk_refused = False
        slot._fallback_walk_server_error = False
        slot._fallback_walk_excluded_providers = frozenset()
