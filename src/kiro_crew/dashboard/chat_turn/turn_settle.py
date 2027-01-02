"""Settle a chat turn's answer once its stream ends, and demote a leaked
provider weighted-token banner to a muted notice row.

Split out of ``segment_flush`` so both files stay under the per-file line cap;
the behaviour is unchanged. An owner module of the ``chat_turn`` package like
its siblings: the runner's ``compose`` binds the runner's names onto it and
rebinds its functions onto the runner's namespace, so the names these functions
read at runtime (``logger``, the flush helpers, the recovery and refusal
helpers) resolve there -- declared below under ``TYPE_CHECKING`` for the
type-checker and the import-inventory guards.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_utils import (
    _ACTIVITY_NO_REPLY_CONTINUE_MSG,
    _COMPACTION_CONTINUE_MSG,
    _EMPTY_AUTO_CONTINUE_MSG,
    _POSTTOKEN_RECOVER_MSG,
    _QUIET_END_REFUSED_CONTINUE_MSG,
    _REFUSED_CALL_NO_REPLY_CONTINUE_MSG,
    EMPTY_RUNG_CAPACITY_RETRY,
    EMPTY_RUNG_CONTINUE,
    EMPTY_RUNG_GIVE_UP,
    EMPTY_RUNG_REPLAY,
    EMPTY_TURN_NOTICE_KIND,
    EmptyTurnActivity,
    RecoveryPayload,
    RecoveryProvenance,
    classify_empty_turn,
    classify_provider_budget_banner,
    is_false_current_tool_blocker_near_miss,
    normalize_stop_reason,
    payload_for_replay,
    should_continue_after_compaction,
    strip_provider_budget_banner,
    tool_calls_are_read_only_preparation,
)
from kiro_crew.dashboard.recovery_replays import replays_of
from kiro_crew.dashboard.steer_wire_origin import person_pending_steers
from kiro_crew.llm_helpers import provider_active_model
from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE, EMPTY_TURN_NOTICE_AFTER_WORK
from kiro_crew.security import redact

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        EMPTY_TURN_NOTICE_AFTER_RECOVERY,
        STOP_REASON_CANCELLED,
        STOP_REASON_END_TURN,
        STOP_REASON_MAX_TURN_REQUESTS,
        STOP_REASON_REFUSAL,
        SYNTHETIC_RECOVERY_KIND,
        ReplayFamily,
        _ChatSlot,
        capabilities_of,
        effective_session_key,
        logger,
        read_context_tokens,
    )
    from kiro_crew.dashboard.chat_turn.host_refusals import _open_refusal_reasons
    from kiro_crew.dashboard.chat_turn.model_fallback import (
        _configured_refusal_fallback,
        _record_refused_cycle,
        _refusal_fallback_is_same_model,
        _refusal_fallback_retry,
    )
    from kiro_crew.dashboard.chat_turn.recovery import (
        _answer_text_only,
        _empty_auto_continue_enabled,
        _empty_max_auto_continues,
        _should_suppress_requeue,
        refusal_card_text,
    )
    from kiro_crew.dashboard.chat_turn.refusal_shape import (
        RefusalShapeVerdict,
        is_short_plain_reply,
        refusal_shape_verdict,
    )
    from kiro_crew.dashboard.chat_turn.segment_flush import _drop_segment_head, _flush_segment
    from kiro_crew.dashboard.chat_turn.steer_queue import _has_user_queued_followup
    from kiro_crew.dashboard.chat_turn.turn_ending import (
        _capacity_retry_owed,
        _keeps_its_conversation,
    )
    from kiro_crew.dashboard.chat_turn.turn_entry import _session_stop_generation, _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_ledgers import (
        _arm_no_reply_continuation,
        _queue_recovery,
        _report_consumed,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_marker import _gateway_shutdown_requested
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _flush_text_stream


#: English fallback for the same-model refusal-fallback notice row. The
#: dashboard renders the localized copy keyed on the gateway-notice token
#: (``refusal_fallback_same_model``); this text is what channel mirrors, SSE
#: readers and an older frontend read. Emitted as a SEPARATE ``notice`` row from
#: the terminal refusal card, so the sentence localizes without tokenizing the
#: composite card.
_REFUSAL_FALLBACK_SAME_MODEL_NOTICE = (
    "ℹ️ Automatic retry was skipped because the fallback model"
    " (`agent.refusal_fallback_model`) is the same as your current model —"
    " retrying the same model hits the same filter. Pick a different model for"
    " the fallback to retry automatically."
)


def _decline_context_tokens(client: Any) -> tuple[int, int]:
    """The ``(used, window)`` pair a decline line prints, or ``(0, 0)`` when the
    provider has not measured the context: right after a compaction it reads a
    used count of 0 and marks it unknown, and ``context=0/<window>`` would read
    as an empty context."""
    from kiro_crew.session_parts.provider_probes import _context_pct_is_unknown

    _used, _window = read_context_tokens(client)
    if not _used and _context_pct_is_unknown(client):
        return 0, 0
    return _used, _window


def _decline_log_fields(turn: _ChatTurn, model: str, context: tuple[int, int] | None = None) -> str:
    """The fields every content-filter decline WARNING ends with, from one place
    so the decline sites cannot drift: the model that declined, who started the
    turn and whether it is a queued recovery, the prompt's length in characters,
    and the context fill when the provider reports one. Never prompt text: prompts
    can carry secrets. *model* gets the redaction and 120-character bound every
    model id on this path gets. *context* is a ``(used, window)`` pair read before
    a model swap; without one the session's is read now."""
    _model = redact(str(model))[:120] or "-"
    _used, _window = context or _decline_context_tokens(turn.client)
    _fields = (
        f"model={_model!r} origin={turn._crew_log_actor} "
        f"recovery={turn._synthetic_recovery_turn} prompt_chars={len(turn.full_message)}"
    )
    return f"{_fields} context={_used}/{_window}" if _used or _window else _fields


#: A banner-only turn publishes this structural stop reason; its value equals the
#: queued recovery's provenance tag so the producer and consumer cannot drift.
_STOP_REASON_PROVIDER_BUDGET_ARTIFACT = RecoveryProvenance.PROVIDER_BUDGET_ARTIFACT.value


#: ``meta.kind`` of the muted notice row a leaked provider weighted-token
#: banner is demoted to. The row shows the banner text as received; it is never
#: the turn's answer. A ``notice``-role row, so the speech scans
#: (``system_notices.is_speech_row``), the linked-channel mirror and the Stop
#: hooks that read the answer all pass over it, and it stays in the transcript
#: after a reload. Interim, dashboard chat only; recognition moves into
#: the ACP layer beside ``AcpEvent.control_notice``, whose rule this follows: a
#: guessed notice is never dropped and never counted as the answer.
PROVIDER_BUDGET_BANNER_NOTICE_KIND = "provider_budget_artifact"


def _append_provider_budget_notice(slot: _ChatSlot, banner_text: str) -> None:
    """Persist the stripped provider-budget banner as a muted notice row.

    *banner_text* is the exact leading banner the strip removed. The row is
    demoted, not deleted: it holds the text as received so nothing the model
    wrote is lost, but as a ``notice`` row it is never read as the turn's
    answer, never mirrored to a linked channel, and survives a reload.
    """
    text = banner_text.strip()
    if not text:
        return
    slot.append(
        "notice",
        text,
        "msg msg-info",
        meta={"kind": PROVIDER_BUDGET_BANNER_NOTICE_KIND},
    )


def _drain_pending_provider_budget_notice(turn: _ChatTurn) -> None:
    """Append a kept-answer turn's stashed banner notice AFTER its segment flush.

    ``_classify_turn_banner`` stashes the banner text on the turn instead of
    appending the notice row inline, because ``_flush_segment``'s backward chunk
    scan stops at the first non-chunk/tool/stop row: a notice appended before
    the flush strands the segment's banner chunks in the in-memory window, which
    a slot-detail reload renders as a duplicate ``streaming`` bubble that
    re-exposes the banner. The banner-only arm flushes before it appends and
    needs no stash, so only the kept-answer arm sets this; a no-op when unset.
    """
    text = turn._pending_budget_notice_text
    if text is None:
        return
    turn._pending_budget_notice_text = None
    _append_provider_budget_notice(turn.slot, text)


def _turn_tool_result_texts(turn: _ChatTurn) -> list[str]:
    """The output of every tool row THIS turn delivered.

    The banner's count in one of them is evidence the model is echoing a tool
    result the person asked it to repeat, so the banner-shaped reply stays the
    answer. "This turn" is a row whose ``ts`` is not among the rows present
    before the turn began.
    """
    before = set(turn._rows_before_turn)
    out: list[str] = []
    for row in turn.slot.messages:
        if row.get("role") == "tool" and str(row.get("ts") or "") not in before:
            meta = row.get("meta")
            out.append(str((meta.get("output") if isinstance(meta, dict) else "") or ""))
    return out


def _refusal_echo_texts(turn: _ChatTurn) -> list[str]:
    """The text a final reply could be echoing: tool outputs, the person's
    message, and the user steers this turn consumed.

    ``_user_authority_text`` holds the steers the session's own person consumed
    (``steer_queue`` extends it), which the original message alone does not.
    """
    texts = _turn_tool_result_texts(turn)
    if turn.user_typed_message:
        texts.append(turn.user_typed_message)
    if turn._user_authority_text:
        texts.append(turn._user_authority_text)
    return texts


def _log_refusal_shape_shadow(
    turn: _ChatTurn, answer_text: str, stop_reason: str, tool_calls: int
) -> None:
    """Shadow-only refusal-shape check for an answer on a plain ``end_turn``.

    A harness can deliver a provider's canned refusal as ordinary text with
    ``stop_reason: end_turn`` and no structured refusal, so the turn settles as
    a successful answer. When the final segment has the refusal shape, log a
    closed-field WARNING (no text) so the detector can be measured before
    anything user-visible changes. This never alters the turn.
    """
    if stop_reason != STOP_REASON_END_TURN or turn._terminal_directive_applied:
        return
    if turn._user_authority_overflowed:
        # A steer the size bound dropped leaves the echo evidence incomplete,
        # so this turn cannot tell an echo from a real refusal.
        return
    if _stop_pressed(turn) or not is_short_plain_reply(answer_text):
        return
    quoted_texts = _refusal_echo_texts(turn)
    earlier_replies = [
        str(row.get("content") or "")
        for row in turn.slot.messages
        if row.get("role") == "assistant"
    ]
    verdict: RefusalShapeVerdict = refusal_shape_verdict(
        answer_text,
        after_tool_use=tool_calls > 0,
        quoted_texts=quoted_texts,
        earlier_replies=earlier_replies,
    )
    if not verdict.matched:
        return
    logger.warning(
        "Refusal-shaped reply on end_turn for slot %s — shadow only, turn "
        "unchanged [short_plain=%s after_tool_use=%s quoted=%s "
        "refusal_phrase=%s repeated=%s] %s",
        turn.slot.key,
        verdict.short_plain,
        verdict.after_tool_use,
        verdict.quoted,
        verdict.refusal_phrase,
        verdict.repeated,
        _decline_log_fields(turn, provider_active_model(turn.client)),
    )


def _classify_turn_banner(turn: _ChatTurn) -> int:
    """Classify a leaked provider weighted-token banner at the head of the reply.

    Interim, dashboard chat only: recognising the banner at the ACP layer beside
    ``AcpEvent.control_notice``, for every consumer of the stream, is a
    separate follow-up.

    A model backend may leak its private budget reminder as answer text. This
    runs before answer detection, persistence, Stop hooks and cross-surface
    delivery. A typed provider-budget recovery strips the prefix and keeps the
    answer; an ordinary turn strips only a banner-only tail after visible output.
    The checks that keep the text visible (a typed transient retry, a capacity
    request in the human's words, the banner's count in those words this turn or
    in a tool result this turn) are ``classify_provider_budget_banner``'s; the
    tool results it reads are :func:`_turn_tool_result_texts`. No completeness
    check is needed: nothing matched is deleted, only demoted to a muted
    notice row (:func:`_append_provider_budget_notice`).

    A banner-only final segment is finalized away here (its streamed chunks
    dropped) and its text kept as the notice row, then recovered by the settle's
    provider-budget arm. When an answer follows the banner, the banner is cut off
    the slot's raw segment copy too, so the flush saves the answer rather than
    the banner, and the banner goes into the same notice row. Returns how many
    characters were cut off the head of ``assistant_text``, so the caller can
    move its compaction offset by the same amount.
    """
    slot = turn.slot
    turn._provider_budget_banner = False
    turn._recovering_provider_artifact = False
    turn._pending_budget_notice_text = None
    raw_assistant_text = turn.assistant_text
    if not strip_provider_budget_banner(raw_assistant_text)[1]:
        return 0
    kept, banner = classify_provider_budget_banner(
        raw_assistant_text,
        turn._user_authority_text,
        is_provider_recovery=turn._provider_budget_recovery_owned,
        is_transient_recovery=turn._transient_recovery_owned,
        prior_visible_output=turn._turn_flushed_visible_text,
        tool_results=_turn_tool_result_texts(turn),
        authority_overflowed=turn._user_authority_overflowed,
    )
    if not banner:
        return 0
    turn._provider_budget_banner = True
    # A banner-only tail after an applied terminal directive is activity after
    # the quiet end the model asked for, not a turn that gave no answer: the
    # quiet end stands as a landed turn, so the recovery arm leaves it alone.
    turn._recovering_provider_artifact = bool(not kept and not turn._terminal_directive_applied)
    # The exact banner the strip removed, demoted to a muted notice row (the
    # SAME row in both cases) so nothing the model wrote is dropped.
    banner_notice_text = raw_assistant_text[: len(raw_assistant_text) - len(kept)]
    if kept:
        # The redactor still holds the tail of the KEPT answer, not banner, so
        # the answer branch's final flush must emit it: resetting here would drop
        # the answer's last word from every chunk-built reply.
        turn.assistant_text = _drop_segment_head(slot, raw_assistant_text, kept)
        logger.warning("Suppressed provider budget banner for slot %s", slot.key)
        # Hold the notice until AFTER the kept answer's segment flush. Appending
        # it here makes _flush_segment's backward chunk scan stop at the notice
        # row and strand this segment's banner chunks in the window, where a
        # slot-detail reload renders them as a duplicate streaming bubble that
        # re-exposes the banner. _turn_settle_answer drains it once the answer
        # has flushed (_drain_pending_provider_budget_notice).
        turn._pending_budget_notice_text = banner_notice_text
        return len(raw_assistant_text) - len(kept)
    # Banner-only: everything the redactor withholds is banner.
    turn._wsred.reset()
    # A regeneration still holding its prior answers persists its selector row
    # through this flush, and that append's own frame replaces the streamed
    # banner on the live client.
    _regeneration_row_persisted = bool(slot._pending_variants)
    _flush_segment(
        turn.state,
        slot,
        raw_assistant_text,
        broadcast=False,
        strip_provider_banner=True,
    )
    # After the flush, which consumed the raw segment copy with the banner.
    turn.assistant_text = ""
    if not _regeneration_row_persisted:
        # The live client may already hold the streamed banner. An
        # authoritative empty assistant frame replaces that streaming row
        # before the queue boundary's chat_segment can finalize or speak it;
        # the continuation's chat_done refresh removes the temporary empty row
        # because no such row is persisted server-side.
        turn.state.broadcast_ws(
            "chat_message",
            {"slot": slot.key, "role": "assistant", "content": ""},
        )
    # The flush dropped the streamed banner chunks; keep the text as a muted
    # notice row so it is not deleted, only demoted off the answer path.
    _append_provider_budget_notice(slot, banner_notice_text)
    return len(raw_assistant_text)


def _mark_quiet_end_settled(turn: _ChatTurn) -> None:
    """Record on the turn's newest tool row that a quiet end settled the turn.

    Needed only when that row is not the quiet end itself: the model kept working, or
    sent both calls at once. ``is_turn_interrupted`` and its page twin then cannot tell
    the turn from one cut in that later work. ``meta.turn_end`` cannot tell them either,
    since a turn cut by closing its chat gets it too. So only an engine's own
    ``end_turn``, or the end the runner makes of a repeated quiet end, writes the mark.
    A person who stepped in is owed a reply the quiet end does not give, so their turn
    gets none. The mark is saved with the turn; an open page reads it in the refresh
    that ``chat_done`` starts.
    """
    if not turn._terminal_directive_applied:
        return
    if turn._person_steered_turn or person_pending_steers(turn.slot):
        return
    ended = turn._stop_reason == STOP_REASON_END_TURN and not turn._terminal_synthetic
    # A repeat's cancel can be answered by an end that was already on its way (max_tokens).
    repeated = turn._quiet_repeat and turn._stop_reason == STOP_REASON_CANCELLED
    if not (ended or repeated):
        return
    from kiro_crew.dashboard.state import is_quiet_end_row

    slot = turn.slot
    row = next((m for m in reversed(slot.messages) if m.get("role") == "tool"), None)
    if row is None or is_quiet_end_row(row) or str(row.get("ts") or "") in turn._rows_before_turn:
        return
    row["meta"] = {**(row.get("meta") or {}), "quiet_end_settled": True}
    slot._dirty = True


def _cancelled_unasked(turn: _ChatTurn) -> bool:
    """Whether a turn that did work came back ``cancelled`` with no stop behind it.

    A Stop on any surface, a close, a restart and every other end Kiro Crew makes answer
    False, and the turn stays silent: each moves the Stop count, fences the chat, takes
    the session from the turn, or sends the cancel itself (``engine_cancelled`` False).
    True says only that a reply is owed. The empty-response ladder continues the turn when
    the engine is known to have ended it, and only shows the notice when it is not.
    """
    slot = turn.slot
    state = turn.state
    return (
        turn._stop_reason == STOP_REASON_CANCELLED
        and turn._engine_cancelled is not False
        and not turn._terminal_synthetic
        # An observe turn sent no prompt, so there is no request to continue.
        and not turn._kas_observe
        # A continuation that did nothing still follows work: its notice said "continuing".
        and (
            turn._turn_flushed_visible_text
            or turn._turn_tool_calls > 0
            or turn._turn_thought
            or slot._empty_episode_productive
            or turn_credit_cap.cancel_continued(turn)
        )
        and not _stop_pressed(turn)
        and not slot.is_closing
        and state._slots.get(slot.key) is slot
        and not _gateway_shutdown_requested(state)
        and state.sessions.get_provider(turn.session_key) is turn.client
    )


def _cancel_answered(turn: _ChatTurn, answer_text: str) -> bool:
    """Whether a cancelled turn, or its one continuation, replied around a compaction: the
    reply was saved as the compaction ended, or is still in the segment it began in."""
    return (
        turn._stop_reason == STOP_REASON_CANCELLED or turn_credit_cap.cancel_continued(turn)
    ) and (turn._compaction_flushed_reply or bool(answer_text.strip()))


def _may_continue_cancelled(turn: _ChatTurn) -> bool:
    """Whether a cancelled turn may be continued: the engine ended it, and its harness
    keeps a cancelled turn, so the next prompt still knows the request and the work."""
    return turn._engine_cancelled is True and capabilities_of(turn.client).keeps_history_on_cancel


def _continue_limit(turn: _ChatTurn) -> int:
    """How many continuations the episode may have: one after a cancel, because the engine
    can cancel again."""
    if turn_credit_cap.cancel_continued(turn):
        return 0
    return 1 if turn._stop_reason == STOP_REASON_CANCELLED else _empty_max_auto_continues()


def _settle_provider_budget_banner(turn: _ChatTurn) -> None:
    """The banner-only turn's recovery: one continuation, then a notice.

    The banner is provider metadata, not a user-facing answer. Publish a
    structural stop reason, then resume exactly once on the SAME live
    conversation with the established post-token continuation. An applied
    terminal directive (``nothing_to_do``) outranks all of it: the turn ended
    as sanctioned, so no stop reason, no recovery and no notice.
    """
    slot = turn.slot
    _stop_reason = turn._stop_reason
    if turn._terminal_directive_applied:
        return
    if _capacity_retry_owed(turn):
        # The L1 retry repeats the refused call, or says its attempts are spent.
        turn._recovering_provider_artifact = False
        return
    # Only a turn the engine itself ended (`end_turn`) may be republished as a
    # provider-budget artifact; a cancelled or otherwise-terminal turn keeps the
    # engine's own stop reason. Overwriting a cancelled turn here would make the
    # crew API read it as having ended itself, so a pressed Stop reports as not
    # taking effect, and a landed `end_turn` with a shown answer would settle as
    # non-`end_turn` and be skipped by chat_summary. An observe turn answers no
    # prompt, so it can never synthesize a continuation.
    _ended_itself = _stop_reason == STOP_REASON_END_TURN
    _can_recover_budget_banner = (
        _ended_itself
        and not turn._kas_observe
        and turn._prompt_depth == 0
        and _keeps_its_conversation(turn)
        and not _open_refusal_reasons(turn)
        and not _should_suppress_requeue(slot)
        and not _stop_pressed(turn)
        and not _has_user_queued_followup(slot)
        and not person_pending_steers(slot)
        and not slot._posttoken_retry_used
        and not turn_credit_cap.cancel_continued(turn)
    )
    if _can_recover_budget_banner:
        slot._last_stop_reason = _STOP_REASON_PROVIDER_BUDGET_ARTIFACT
        slot._posttoken_retry_used = True
        _queue_recovery(
            turn,
            0,
            _POSTTOKEN_RECOVER_MSG,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=RecoveryPayload.CONTINUATION,
            provenance=RecoveryProvenance.PROVIDER_BUDGET_ARTIFACT,
        )
        # Snapshot for the dispatch-point purge, same as the promise-only and
        # compaction arms: a Stop, a rebind or a queued user message arriving
        # before the drain purges it. The approval mode does not gate it: the
        # continuation re-drives the same request a post-token 5xx retry
        # re-drives, under the same modes.
        replays_of(slot).arm(
            ReplayFamily.CONTINUATION,
            entry_id="",
            session_key=effective_session_key(slot),
            stop_gen=getattr(slot, "_stop_generation", 0),
            session_stop_gen=_session_stop_generation(turn),
        )
    else:
        # Nothing re-runs. A turn that showed its answer in earlier segments
        # landed, so it settles as one (reply notification, budgets, success)
        # and gets no give-up notice: the answer is not missing, and asking the
        # person to resend would re-run finished work. A turn that showed
        # nothing stays unacted.
        if turn._turn_flushed_visible_text:
            turn._recovering_provider_artifact = False
        elif _stop_reason != STOP_REASON_CANCELLED and not _should_suppress_requeue(slot):
            from kiro_crew.dashboard import gateway_notice as gn

            # The turn ended itself with only a banner and showed nothing, so it
            # produced no answer: record the structural stop reason. A non-
            # `end_turn` terminal (e.g. max_turn_requests) keeps its own reason.
            if _ended_itself:
                slot._last_stop_reason = _STOP_REASON_PROVIDER_BUDGET_ARTIFACT
            # One retry is the hard bound. If the recovery itself produces the
            # same artifact, do not loop; make the missing answer explicit.
            slot.append(
                "notice",
                "ℹ The model returned an internal status instead of an answer, and "
                "the automatic continuation is unavailable or already spent. "
                "Send your request again to get the answer.",
                "msg msg-info",
                meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_PROVIDER_BUDGET_ARTIFACT_GIVE_UP),
            )


async def _turn_settle_answer(turn: _ChatTurn) -> None:
    """Settle the answer: terminal directive, final segment, refusal hop, continuation, empty ladder."""
    _activity_after_terminal = turn._activity_after_terminal
    _builtin_identity_trusted = turn._builtin_identity_trusted
    _compaction_completed = turn._compaction_completed
    _compaction_notice_chunks = turn._compaction_notice_chunks
    _compaction_started = turn._compaction_started
    _compaction_text_offset = turn._compaction_text_offset
    _is_synthetic = turn._is_synthetic
    _prompt_depth = turn._prompt_depth
    _recovering_compaction = turn._recovering_compaction
    _open_refusals = _open_refusal_reasons(turn)
    _retrying_empty = turn._retrying_empty
    _saw_terminal_event = turn._saw_terminal_event
    _saw_text_chunk = turn._saw_text_chunk
    _stop_reason = turn._stop_reason
    _terminal_synthetic = turn._terminal_synthetic
    _turn_billed = turn._turn_billed
    _turn_credits = turn._turn_credits
    _turn_flushed_visible_text = turn._turn_flushed_visible_text
    _turn_refusal = turn._turn_refusal
    _turn_successful_tool_call_ids = turn._turn_successful_tool_call_ids
    _turn_thought = turn._turn_thought
    _turn_tool_calls = turn._turn_tool_calls
    _turn_tool_identities = turn._turn_tool_identities
    first_word = turn.first_word
    is_new = turn.is_new
    resumed = turn.resumed
    slot = turn.slot
    state = turn.state
    from kiro_crew.dashboard import gateway_notice as gn

    # What the turn produced OF ITS OWN: `assistant_text` minus any backend
    # control notice that arrived as assistant text (the claude adapter's
    # "Compacting..."). A notice it shows stays in `assistant_text` — it is real
    # output and must stream, flush and persist — but it is not an answer,
    # and the branch below is what decides whether one was given. A proven
    # notice (`AcpEvent.notice_proven`) is shown only where no card stands for
    # it (`stream_chunks._settle_held_notices`); elsewhere it never gets here.
    #
    # A run the live stream held at the turn's last tool call or approval
    # prompt is settled first: nothing more will join it, and it either goes
    # back on the row it was cut from or opens this segment's text.
    if turn._held_runs:
        _flush_text_stream(turn)
    # The banner cut moves the reply's head, so the compaction offset into it
    # moves by the same amount.
    _compaction_text_offset = max(0, _compaction_text_offset - _classify_turn_banner(turn))
    turn._compaction_text_offset = _compaction_text_offset
    _answer_text = _answer_text_only(turn.assistant_text, _compaction_notice_chunks)
    turn._answer_text = _answer_text
    _continuation_answer_text = _answer_text_only(
        turn.assistant_text[_compaction_text_offset:], _compaction_notice_chunks
    )
    # A refusal's explanation answers the turn wherever it streamed: one that
    # arrived before a compaction still takes the streamed-explanation refusal
    # path below, instead of the no-text refusal branch, which would retry the
    # message on the fallback model and word its card as if nothing was said.
    _branch_answer_text = (
        _answer_text if _stop_reason == STOP_REASON_REFUSAL else _continuation_answer_text
    )
    # Shadow only: a provider's canned refusal that arrived as plain text on an
    # end_turn is logged here for measurement; the turn settles unchanged.
    _log_refusal_shape_shadow(turn, _branch_answer_text, _stop_reason, _turn_tool_calls)

    # A turn with no answer after compaction still has to preserve every
    # pre-compaction fragment and control notice, but it must not take the
    # answer branch:
    # the post-compaction continuation is an `elif` UNDER that branch, so
    # entering it would shadow the continuation and leave the request
    # unanswered, a hang. Flush here and fall
    # through to the chain. (This is also why the notice cannot simply be
    # kept out of `assistant_text`: the answer branch owns the only terminal
    # `_flush_text_stream`, and the rolling redactor withholds the notice
    # until something flushes it, so a skipped notice was emitted nowhere.)
    if turn.assistant_text and not _branch_answer_text:
        _flush_text_stream(turn)
        _flush_segment(state, slot, turn.assistant_text, broadcast=False)
        turn._reply_flushed = True
        _drain_pending_provider_budget_notice(turn)

    if turn._terminal_directive_applied and _activity_after_terminal:
        # Turn-end contract: a terminal directive is the LAST thing in its
        # turn. Text or a tool call after it is the model's violation, not
        # the runner's — the turn still ends cleanly and recovery stays
        # off (re-arming it would turn a quiet end into a notice card),
        # so this is reported once and nowhere else. Late text was dropped
        # at arrival (see _on_text_chunk in stream_chunks), so this count is the
        # only trace it leaves. Counts only, by contract: no text, no tool
        # names.
        logger.warning(
            "Turn-end contract violation for slot %s: %d model event(s) "
            "(text chunks or tool calls) after the terminal directive %r applied.",
            slot.key,
            _activity_after_terminal,
            turn._terminal_directive_kind,
        )
    _mark_quiet_end_settled(turn)

    if _branch_answer_text:
        _flush_text_stream(turn)
        _flush_segment(state, slot, turn.assistant_text, broadcast=False)
        turn._reply_flushed = True
        _drain_pending_provider_budget_notice(turn)
        # A refusal terminal means the engine did not answer this turn: a turn
        # its in-turn fallback recovered ends `end_turn` on both engines (KAS
        # reports it so, and a V2 refusal hop drops the refusal it moved off;
        # see acp/engine_fallback._drop_superseded_refusal). So no extra gate:
        # a recovered turn never reaches Crew's refusal card or retry, and the
        # engine-fallback notice is the only account of the walk.
        if _stop_reason == STOP_REASON_REFUSAL:
            # The Kiro service's content filter STREAMS its canned
            # explanation as assistant text and then ends the turn, so the
            # refusal reaches this (answered) branch rather than the
            # text-less one below. The text is kept -- it is what the
            # provider said. When agent.refusal_fallback_model names a
            # different model, this ONE message is retried on it (the
            # notice card replaces the terminal card); otherwise the
            # structured card follows the text so the user sees the
            # category and knows a same-model retry will not help.
            if await _refusal_fallback_retry(turn):
                pass
            else:
                _record_refused_cycle(turn)
                logger.warning(
                    "Model refusal for slot %s (category=%s) after "
                    "streamed explanation — not retrying %s",
                    slot.key,
                    (_turn_refusal.category or "-") if _turn_refusal else "-",
                    _decline_log_fields(turn, provider_active_model(turn.client)),
                )
                _refusal_card = refusal_card_text(
                    _turn_refusal,
                    streamed_text=turn.assistant_text,
                    fallback_off=not _configured_refusal_fallback(),
                )
                if slot._refusal_fallback_attempted:
                    # This refusal came from the retry turn itself: the
                    # configured fallback also declined. Say so — the card
                    # alone would read as though no retry ever ran — and
                    # name the model, so the user knows what to reconfigure.
                    # Same redaction + bound as the retry notice: the id
                    # comes from config or the provider envelope.
                    _fb = slot._refusal_fallback_candidate
                    if _fb:
                        _fb = redact(str(_fb))
                        _fb = _fb[:120]
                    _refusal_card += (
                        f" The configured fallback model ('{_fb}') also declined this request."
                        if _fb
                        else " The configured fallback model also declined this request."
                    )
                slot.append(
                    "error",
                    # Stays English: ``_refusal_card`` is the refusal formatter's
                    # own output (the model's refusal), carried verbatim.
                    _refusal_card,
                    "msg msg-err",
                )
                if (
                    _prompt_depth == 0
                    and turn._crew_log_actor == "user"
                    and not slot._refusal_fallback_attempted
                    and _refusal_fallback_is_same_model(turn.client, _turn_refusal)
                ):
                    # A fallback is set but equals the refusing model, so the
                    # swap was skipped. Post a localized notice row keyed on its
                    # gateway-notice token; the card itself stays un-tokenized.
                    # Gated to the same turns the retry itself runs on
                    # (interactive, top-level, actor user): an unattended or
                    # nested turn never retries, so the advice to pick a
                    # different fallback would not apply to it.
                    slot.append(
                        "notice",
                        _REFUSAL_FALLBACK_SAME_MODEL_NOTICE,
                        "msg msg-info",
                        meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_REFUSAL_FALLBACK_SAME_MODEL),
                    )
                turn.died_notice = "chat_stopped_refused"
    elif _stop_reason == STOP_REASON_REFUSAL:
        # Model-side content refusal with no accompanying text: Anthropic's
        # bare `refusal` stop reason (passed through by every harness), or
        # the Kiro service's filter when kiro-cli surfaced only the
        # `_kiro.dev/metadata` envelope. The ACP layer folds both onto
        # STOP_REASON_REFUSAL + `AcpEvent.refusal`. This is
        # DETERMINISTIC FOR ONE MODEL — a blind same-model retry just
        # re-hits the same refusal and burns credits — so either retry the
        # message once on the configured refusal-fallback MODEL (a
        # different family routinely accepts what another's filter
        # declined), or surface a distinct, non-retried card. A refusal
        # on turn 1 with zero tool calls and no visible output usually points
        # at what we PREPENDED (persona / injected context / replay), not the
        # user's text; log the turn shape at WARNING. The prompt text
        # itself — even redacted and truncated — stays out of the service
        # log: prompts can carry secrets, and the shape fields answer the
        # prepended-vs-user-text question without the content.
        if await _refusal_fallback_retry(turn):
            pass
        else:
            _record_refused_cycle(turn)
            logger.warning(
                "Model refusal for slot %s (category=%s) — not retrying "
                "[is_new=%s resumed=%s tool_calls=%d visible_output=%s] %s",
                slot.key,
                (_turn_refusal.category or "-") if _turn_refusal else "-",
                is_new,
                resumed,
                _turn_tool_calls,
                turn._produced_visible_output,
                _decline_log_fields(turn, provider_active_model(turn.client)),
            )
            _refusal_card = refusal_card_text(
                _turn_refusal, fallback_off=not _configured_refusal_fallback()
            )
            if slot._refusal_fallback_attempted:
                # This refusal came from the retry turn itself: the
                # configured fallback also declined. Say so — the card
                # alone would read as though no retry ever ran — and
                # name the model, so the user knows what to reconfigure.
                # Same redaction + bound as the streamed-refusal branch:
                # the id comes from config or the provider envelope.
                _fb = slot._refusal_fallback_candidate
                if _fb:
                    _fb = redact(str(_fb))
                    _fb = _fb[:120]
                _refusal_card += (
                    f" The configured fallback model ('{_fb}') also declined this request."
                    if _fb
                    else " The configured fallback model also declined this request."
                )
            slot.append(
                "error",
                _refusal_card,
                "msg msg-err",
            )
            if (
                _prompt_depth == 0
                and turn._crew_log_actor == "user"
                and not slot._refusal_fallback_attempted
                and _refusal_fallback_is_same_model(turn.client, _turn_refusal)
            ):
                # A fallback is set but equals the refusing model, so the swap
                # was skipped. Post a localized notice row keyed on its
                # gateway-notice token; the card stays un-tokenized. Gated to
                # the same turns the retry itself runs on (interactive,
                # top-level, actor user): an unattended or nested turn never
                # retries, so the advice to pick a different fallback would not
                # apply to it.
                slot.append(
                    "notice",
                    _REFUSAL_FALLBACK_SAME_MODEL_NOTICE,
                    "msg msg-info",
                    meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_REFUSAL_FALLBACK_SAME_MODEL),
                )
            turn.died_notice = "chat_stopped_refused"
    elif turn._agent_started:
        # A turn the agent started answers no prompt, so neither recovery below
        # (the post-compaction continuation, the empty-response ladder, the
        # budget-banner continuation) has a prompt to continue or replay: it
        # ends as it stands. A stripped banner tail after a shown answer still
        # landed, so it settles as one, as `_settle_provider_budget_banner` does.
        if turn._turn_flushed_visible_text:
            turn._recovering_provider_artifact = False
    elif turn._provider_budget_banner and not turn.assistant_text:
        _settle_provider_budget_banner(turn)
    elif not turn._terminal_directive_applied and should_continue_after_compaction(
        # A turn that ended on an applied terminal directive is answered by
        # that directive, whatever compaction happened before it: the empty
        # segment that the late-text drop in _on_text_chunk (stream_chunks) leaves is
        # the quiet end, not an abandoned request, so no continuation — same guard as the
        # empty-response arm below.
        # The context window filled mid-turn, the backend summarized, and the
        # turn then ended without finishing the request — the "hangs after
        # Compacting..." symptom. kiro-cli self-heals (it re-sends the pending
        # request once compaction settles, see `handle_compaction_loop_event`);
        # the Claude backend does NOT, so the resume has to be injected here.
        #
        # Placed BEFORE the empty-response ladder below deliberately: that
        # ladder's first rung silently replays the ORIGINAL prompt, which on a
        # compaction-interrupted turn restarts work that already completed and
        # is out of context now. This arm goes straight to a CONTINUATION
        # payload instead, telling the model the summary above is authoritative.
        compaction_started=_compaction_started,
        # COMPLETED only, never merely "settled": a failed compaction also
        # reaches a terminal, and continuing after one would tell the model a
        # summary it can rely on exists when the context was never summarized.
        compaction_settled=_compaction_completed,
        # An explicit `/compact` IS the user's whole request; it ended exactly
        # as asked, so there is nothing pending to continue.
        user_requested_compaction=(first_word == "/compact"),
        # The turn's own answer (see `_answer_text` above), not the raw
        # segment: this gate must not mistake "the backend said it was
        # compacting" for "the request was answered".
        final_segment_text=_continuation_answer_text,
        stop_reason=_stop_reason,
        end_turn_reason=STOP_REASON_END_TURN,
        prompt_depth=_prompt_depth,
        taken=turn._kas_observe
        or _capacity_retry_owed(turn)
        or not _keeps_its_conversation(turn)
        or turn_credit_cap.cancel_continued(turn),
        compaction_continue_retries=slot._compaction_continue_retries,
        is_cancelled=(_stop_reason == STOP_REASON_CANCELLED),
        refusal_reasons=_open_refusals,
        # Same user-intent gates as the promise-only arm in _turn_ending_chain,
        # for the same reasons: a Stop pressed during compaction can surface here
        # as a plain end_turn, and a user follow-up already queued must win over
        # a synthetic continuation rather than be jumped ahead of.
        stop_in_progress=_should_suppress_requeue(slot),
        # The live Stop signal every end-of-turn gate shares: the slot's own
        # counter AND the session-scoped one, so a stop issued on a linked
        # channel surface is seen here too.
        stop_generation_unchanged=not _stop_pressed(turn),
        queue_empty=not _has_user_queued_followup(slot),
        no_pending_steers=not person_pending_steers(slot),
    ):
        slot._compaction_continue_retries += 1
        logger.info(
            "Post-compaction stall for slot %s — context was summarized "
            "mid-turn and the turn ended without finishing; injecting one "
            "continuation (tool_calls=%d credits=%.4f)",
            slot.key,
            _turn_tool_calls,
            _turn_credits,
        )
        from kiro_crew.dashboard import gateway_notice as gn

        slot.append(
            "notice",
            "ℹ️ The context was compacted mid-turn and the response stopped "
            "there — continuing automatically.",
            "msg msg-info",
            meta={
                "kind": EMPTY_TURN_NOTICE_KIND,
                **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_COMPACTION_CONTINUING),
            },
        )
        _queue_recovery(
            turn,
            0,
            _COMPACTION_CONTINUE_MSG,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=RecoveryPayload.CONTINUATION,
        )
        # Snapshot for the dispatch-point purge, same as the promise-only arm
        # in _turn_ending_chain: catches a Stop that pressed AND resolved back
        # to idle while the continuation sat in the queue.
        replays_of(slot).arm(
            ReplayFamily.CONTINUATION,
            entry_id="",
            session_key=effective_session_key(slot),
            stop_gen=getattr(slot, "_stop_generation", 0),
            session_stop_gen=_session_stop_generation(turn),
        )
        _recovering_compaction = True
        turn._recovering_compaction = _recovering_compaction
    elif (
        turn._kas_observe
        and _stop_reason != STOP_REASON_CANCELLED
        and not turn._produced_visible_output
        and not turn._terminal_directive_applied
        and not _open_refusals
    ):
        # An observe turn sent nothing, so an empty one is not a model that
        # failed to answer: KAS ran no turn here (its nudge went to a busy
        # session's next turn, or there was none) or its turn only ran tools.
        # Neither retry rung applies -- replaying the observe message reads
        # nothing again, and a continuation would be a REAL prompt nobody
        # asked for. Say so once when nothing at all happened.
        if _turn_tool_calls == 0:
            from kiro_crew.dashboard import gateway_notice as gn

            slot.append(
                "notice",
                "ℹ Kiro Agent did not reply to the workflow in this chat.",
                "msg msg-info",
                meta={
                    "kind": EMPTY_TURN_NOTICE_KIND,
                    **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_WORKFLOW_NO_REPLY),
                },
            )
    elif (
        (_stop_reason != STOP_REASON_CANCELLED or _cancelled_unasked(turn))
        and not _cancel_answered(turn, _answer_text)
        # A turn cut at the request cap gets its own card in
        # _turn_ending_chain; an automatic continue would spend another cap.
        and _stop_reason != STOP_REASON_MAX_TURN_REQUESTS
        and (
            not turn._produced_visible_output
            # A compaction's card is not a reply. The continuation above takes an
            # ``end_turn`` only, and not the one turn a cancelled turn is owed.
            or (
                (_stop_reason == STOP_REASON_CANCELLED or turn_credit_cap.cancel_continued(turn))
                and turn.saw_compaction
                and first_word != "/compact"
                and not _continuation_answer_text.strip()
            )
        )
        and not turn._terminal_directive_applied
        and not _open_refusals
    ):
        _had_empty_response_verdict = True
        turn._had_empty_response_verdict = _had_empty_response_verdict
        # Model returned an empty response — retry once, then notify user.
        # Precedence: a turn that ended on a recoverable tool refusal also has
        # empty assistant_text when the model went straight to the blocked
        # tool with no preamble. That is NOT a blind-retry case — re-running
        # the same message just re-hits the same gate. The `not _open_refusals`
        # guard lets it fall through to _turn_stop_hook's refusal-recovery path,
        # which hands the model the reason so it can adapt instead of looping.
        # A refusal the model was already told about in-band gets no such
        # recovery, so it stays here and takes the continuation rung.
        #
        # "Empty" here means only "the final assistant segment is empty", and
        # that is NOT the same as "the turn did nothing". `assistant_text` is
        # reset at every tool boundary, so a turn that answered and then called
        # a tool arrives here with its answer already flushed, persisted and
        # read — and `_produced_visible_output` does not cover that, by design
        # (its narrow meaning is load-bearing for the promise-only guard).
        # A tool-only turn arrives here too. The activity snapshot below is what
        # separates those from a provider that genuinely returned nothing.
        _empty_activity = EmptyTurnActivity(
            saw_terminal=_saw_terminal_event,
            terminal_synthetic=_terminal_synthetic,
            stop_reason=normalize_stop_reason(_stop_reason),
            saw_text=_saw_text_chunk,
            flushed_visible=_turn_flushed_visible_text,
            # A refused call was dispatched too: replaying the message re-hits its gate.
            had_tools=_turn_tool_calls > 0 or bool(turn._refusal_reasons),
            had_thinking=_turn_thought,
            billed=_turn_billed,
        )
        turn._empty_verdict_left_prompt_unanswered = not _empty_activity.productive
        _empty_cause = classify_empty_turn(_empty_activity)
        # Snapshot BEFORE the rungs, each of which may increment the counter.
        # This is the ordinal of the turn just observed, which is what the
        # predecessor warning reported.
        _empty_attempt = slot._empty_response_retries + 1
        from kiro_crew.dashboard import gateway_notice as gn

        # THE load-bearing guard. A productive turn must never have its
        # originating message replayed verbatim: rung 1 below re-queues
        # `message` itself, which on such a turn re-runs tool calls that
        # already completed (a second `send_message`, a second write, a second
        # PR) and re-derives an answer the user has already read. A productive
        # turn skips to the continuation rung, which tells the model the work
        # above already happened.
        _may_replay_verbatim = (
            not _empty_activity.productive and not turn_credit_cap.cancel_continued(turn)
        )
        if _prompt_depth == 0 and slot._empty_response_retries < 1 and _may_replay_verbatim:
            _empty_rung = EMPTY_RUNG_REPLAY
            # Seamless self-heal: silently re-queue on the first empty
            # response. An ephemeral status indicator is not used here — it
            # is emitted at turn-teardown and the frontend drops it once the
            # streaming turn ends (so it never surfaces). Only the second
            # consecutive empty surfaces a persisted notice card below.
            slot._empty_response_retries += 1
            # Retract BEFORE building the retry entry. The entry copies an
            # unsettled consumption callback; copying while the preceding
            # turn-complete report is still True would drop that callback
            # and strand a durable producer after the replay succeeds.
            await _report_consumed(turn, False)
            # Without this turn's merge-card frames: _retrying_empty keeps
            # the turn from landing, so _run_chat's finally puts those contexts
            # back and the replay turn drains them itself.
            _queue_recovery(
                turn,
                0,
                turn._message_without_merge_cards,
                kind=SYNTHETIC_RECOVERY_KIND,
                # Verbatim replay: ORIGINAL only if the incoming text was the
                # user's. On a recovery turn it is the runner's continuation.
                payload=payload_for_replay(_is_synthetic),
                provenance=turn._current_recovery_provenance,
            )
            _retrying_empty = True
            turn._retrying_empty = _retrying_empty
        elif _capacity_retry_owed(turn):
            _empty_rung = EMPTY_RUNG_CAPACITY_RETRY
        elif (
            _prompt_depth == 0
            and max(slot._empty_response_retries - 1, 0) < _continue_limit(turn)
            and (_stop_reason != STOP_REASON_CANCELLED or _may_continue_cancelled(turn))
            # The user-intent gates of every continuation: a Stop on any surface, or
            # words the user already sent, win over a prompt the runner writes.
            and not _should_suppress_requeue(slot)
            and not _stop_pressed(turn)
            and not _has_user_queued_followup(slot)
            and not person_pending_steers(slot)
            and _keeps_its_conversation(turn)
            and _empty_auto_continue_enabled()
        ):
            # Second consecutive empty: the silent SAME-message re-queue
            # also produced nothing. Re-sending the identical prompt tends
            # to reproduce the identical empty generation, but a DIFFERENT
            # message reliably recovers (observed repeatedly in the field —
            # the user typing "continue" broke the pattern every time). So
            # auto-send a synthetic continue nudge on the same live
            # session, with a transcript-visible notice so the recovery is
            # never invisible. The budget is
            # session.empty_response_max_continues (default 1 — one nudge,
            # the original behavior); when it is spent, the give-up notice
            # below fires — bounded, no loop.
            # A productive turn skipped the verbatim-replay rung entirely,
            # so its counter jumps past the replay slot (0 → 2) on its
            # first continuation and counts normally from there. That
            # keeps the give-up arithmetic uniform across both paths —
            # replay-or-jump plus the continue budget — and at the default
            # budget it is exactly the old jump-to-2: the single
            # continuation consumes the remaining budget, so a counter
            # left at 1 would run `_EMPTY_AUTO_CONTINUE_MSG` next,
            # contradicting both the notice ("continuing once") and the
            # side-effect boundary this branch protects.
            _max_continues = _continue_limit(turn)
            if _empty_activity.productive:
                slot._empty_response_retries = max(slot._empty_response_retries + 1, 2)
                # This turn's tools landed; later turns of the episode must know.
                slot._empty_episode_productive = True
                if turn._refusal_reasons:
                    slot._empty_episode_refused = True
            else:
                slot._empty_response_retries += 1
            # Ordinal of THIS continuation (1-based): the counter minus the
            # replay slot. Shown in the notice when the budget exceeds one,
            # so a user watching repeated recoveries sees the ladder
            # advancing, not looping.
            _continue_no = max(slot._empty_response_retries - 1, 1)
            # The localized copy names the ordinal only when the budget exceeds one.
            _continue_args: dict = (
                {} if _max_continues == 1 else {"n": _continue_no, "max": _max_continues}
            )
            _empty_rung = EMPTY_RUNG_CONTINUE
            if _empty_activity.productive or slot._empty_episode_productive:
                # Same rung, different words, because the words are read by
                # the MODEL and by the user. "returned nothing twice" is
                # false for a turn that streamed an answer or ran tools, and
                # telling a model its completed work produced no output is an
                # invitation to redo it — the side-effect duplication this
                # path exists to avoid. The split is per episode, like the
                # give-up rung's: a continuation that streamed nothing still
                # follows a turn that did work.
                slot.append(
                    "notice",
                    (
                        "ℹ️ The turn ended without a closing reply — continuing "
                        "once from what already ran."
                        if _max_continues == 1
                        else "ℹ️ The turn ended without a closing reply — "
                        "continuing from what already ran "
                        f"(recovery {_continue_no} of {_max_continues})."
                    ),
                    "msg msg-info",
                    meta={
                        "kind": EMPTY_TURN_NOTICE_KIND,
                        **gn.gateway_notice_meta(
                            gn.GATEWAY_NOTICE_EMPTY_TURN_CONTINUING_AFTER_WORK, **_continue_args
                        ),
                    },
                )
                # The blocked call first: the other two bodies say everything already ran.
                # Per episode, since a later silent turn need not have a blocked call.
                if slot._empty_episode_refused:
                    _empty_continue_msg = _REFUSED_CALL_NO_REPLY_CONTINUE_MSG
                elif turn._terminal_directive_refused:
                    _empty_continue_msg = _QUIET_END_REFUSED_CONTINUE_MSG
                else:
                    _empty_continue_msg = _ACTIVITY_NO_REPLY_CONTINUE_MSG
            else:
                slot.append(
                    "notice",
                    (
                        "ℹ️ The model returned nothing twice — auto-continuing once."
                        if _max_continues == 1
                        else "ℹ️ The model returned nothing — auto-continuing "
                        f"(recovery {_continue_no} of {_max_continues})."
                    ),
                    "msg msg-info",
                    meta={
                        "kind": EMPTY_TURN_NOTICE_KIND,
                        **gn.gateway_notice_meta(
                            gn.GATEWAY_NOTICE_EMPTY_TURN_CONTINUING, **_continue_args
                        ),
                    },
                )
                _empty_continue_msg = _EMPTY_AUTO_CONTINUE_MSG
            _continue_qid = _queue_recovery(
                turn,
                0,
                _empty_continue_msg,
                kind=SYNTHETIC_RECOVERY_KIND,
                payload=RecoveryPayload.CONTINUATION,
            )
            if _stop_reason == STOP_REASON_CANCELLED:
                turn_credit_cap.mark_cancel_continuation(turn, _continue_qid)
            _arm_no_reply_continuation(turn, _continue_qid)
            _retrying_empty = True
            turn._retrying_empty = _retrying_empty
        else:
            _empty_rung = EMPTY_RUNG_GIVE_UP
            # Recoverable, usually-transient: surface a soft "notice" card
            # (not a red "error" card) so a self-healing event doesn't read
            # like a crash. Single emit (see the note in _on_process_died):
            # slot.append persists + broadcasts one chat_message via
            # _on_message; no explicit broadcast_ws. Same rung, different
            # words, for the same reason as the continue rung above: the
            # card is read by the MODEL (via the transcript) and by the
            # user. "returned nothing" is false for a productive turn and
            # invites a redo of work whose side effects already landed,
            # and a recovery claim is false on the paths that reach
            # give-up with the recovery counter still at zero (nested
            # depth>0 turns; a gate-off zero-counter give-up is only
            # reachable productive and takes the productive wording). The
            # counter counts budget spent, not which rungs ran (flag-off
            # reaches give-up at one with no auto-continue; a productive
            # turn's continuation reaches it at two with no verbatim
            # retry), so the non-zero clause claims only that automatic
            # recovery was attempted. The sentences are the channel driver's
            # empty-turn verdict too (``messaging.empty_turn_copy``), so a
            # channel thread mirrored into this transcript reads one story.
            if (
                _empty_activity.productive
                or slot._empty_episode_productive
                or turn_credit_cap.cancel_continued(turn)
            ):
                _empty_msg = EMPTY_TURN_NOTICE_AFTER_WORK
                _empty_notice = gn.GATEWAY_NOTICE_EMPTY_TURN_AFTER_WORK
            elif slot._empty_response_retries > 0:
                _empty_msg = EMPTY_TURN_NOTICE_AFTER_RECOVERY
                _empty_notice = gn.GATEWAY_NOTICE_EMPTY_TURN_AFTER_RECOVERY
            else:
                _empty_msg = EMPTY_TURN_NOTICE
                _empty_notice = gn.GATEWAY_NOTICE_EMPTY_TURN
            slot.append(
                "notice",
                _empty_msg,
                "msg msg-info",
                meta={"kind": EMPTY_TURN_NOTICE_KIND, **gn.gateway_notice_meta(_empty_notice)},
            )
        # ONE warning per empty verdict, emitted AFTER the rung is chosen so
        # the log line carries the decision rather than only the symptom. It
        # must distinguish a provider that generated nothing from a turn
        # whose answer a tool boundary flushed away, from a turn no terminal
        # event ever closed — three different faults with three different
        # owners, which can all occur in consecutive attempts of one turn.
        # Every field here is a closed value or a bool by
        # construction (see EmptyTurnActivity): no prompt, no response, no
        # thinking, no tool arguments or results, no paths, no identities, no
        # token counts and no costs.
        logger.warning(
            "Empty model response for slot %s (attempt %d) cause=%s rung=%s "
            "stop_reason=%s terminal=%s synthetic=%s text=%s flushed_visible=%s "
            "tools=%s thinking=%s billed=%s",
            slot.key,
            _empty_attempt,
            _empty_cause,
            _empty_rung,
            _empty_activity.stop_reason,
            _empty_activity.saw_terminal,
            _empty_activity.terminal_synthetic,
            _empty_activity.saw_text,
            _empty_activity.flushed_visible,
            _empty_activity.had_tools,
            _empty_activity.had_thinking,
            _empty_activity.billed,
        )
    # Diagnostic-only drift sensor: exact matching stays the replay authority,
    # while a blocker-adjacent near miss after proven read-only Kiro work is
    # observable for future grammar decisions. Never log the model text.
    if (
        _stop_reason == STOP_REASON_END_TURN
        and not turn._refusal_reasons
        and tool_calls_are_read_only_preparation(
            _turn_tool_calls,
            tuple(_turn_tool_identities),
            frozenset(_turn_successful_tool_call_ids),
            builtin_identity_trusted=_builtin_identity_trusted,
        )
        and is_false_current_tool_blocker_near_miss(turn.assistant_text)
    ):
        logger.warning(
            "False tool-blocker wording drift after %d proven read-only call(s) "
            "for slot %s; replay skipped",
            _turn_tool_calls,
            slot.key,
        )
