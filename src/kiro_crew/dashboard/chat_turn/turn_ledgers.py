"""What a dashboard turn records about itself: its consumption reports, the recovery it queues
and the completion it owes, the terminal directive, and the coding-activity cadence."""

from __future__ import annotations

import inspect
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import deferred_approvals, turn_credit_cap
from kiro_crew.dashboard.approval_opener import opener_it_had, opener_of_retry
from kiro_crew.dashboard.chat_delivery import (
    EXPANSIONS_OFF_META_KEY,
    MIRROR_REPLY_ONLY_META_KEY,
    SOUND_AUTOMATION_META_KEY,
    attachment_meta,
)
from kiro_crew.dashboard.chat_utils import (
    RECOVERY_PROVENANCE_META_KEY,
    STEER_POSSIBLY_DELIVERED_META,
    RecoveryPayload,
    RecoveryProvenance,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    CARRIED_USER_SEGMENT_META_KEY,
    DRAINS_ALONE_META,
    MENTION_TYPED_WORDS_META_KEY,
    TEXT_INJECTED_META_KEY,
)
from kiro_crew.dashboard.deny_override import (
    OUTSIDE_TEXT_META_KEY,
    turn_follows_chat_mode,
    turn_is_listed_senders,
)
from kiro_crew.dashboard.recovery_replays import replays_of
from kiro_crew.dashboard.session_directive_apply import QUIET_END_REFUSED_USER_TURN
from kiro_crew.dashboard.slot_queue_repository import (
    PROMPT_HOOKS_RAN_META,
    RECOVERY_SENDER_KEY,
    stamp_approval_opener,
    stamp_channel_replies,
    stamp_listed_sender,
    stamp_live_sender,
    stamp_source_channels,
)
from kiro_crew.prompt_segments import SOURCE_INJECTED, segments_of, sole_user_segment
from kiro_crew.shared_crew.turn_sender import of_retry
from kiro_crew.wakatime.heartbeats import CADENCE_MIN_INTERVAL_SECS

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        COMMANDS_OFF_META_KEY,
        START_BACKGROUND_META_KEY,
        SUBAGENT_COMPLETION_KIND,
        SYNTHETIC_RECOVERY_KIND,
        KiroCrewConfig,
        ReplayFamily,
        _redact_tool_field,
        logger,
        note_coding_cadence,
    )
    from kiro_crew.dashboard.chat_turn.file_changes import _turn_line_changes
    from kiro_crew.dashboard.chat_turn.kas_workflow_turn import _router_sent
    from kiro_crew.dashboard.chat_turn.queue_drain import (
        _JOB_WAKE_RETRY_KEY,
        _RECOVERED_WAKE_KEY,
        _RECOVERY_TURN_META_KEY,
        _REPLAYS_COMPLETION_KEY,
        _RESTORED_RETRY_KEY,
        TURN_ACTOR_META_KEY,
    )
    from kiro_crew.dashboard.chat_turn.queue_report import (
        stamp_reported_agent,
        turn_reported_agent,
    )
    from kiro_crew.dashboard.chat_turn.recipient import (
        MIRROR_ECHO_OWED_META_KEY,
        _mirror_echo_owed,
    )
    from kiro_crew.dashboard.chat_turn.recovery import _session_stop_generation_for
    from kiro_crew.dashboard.chat_turn.regenerate_swap import carry_regenerate_target
    from kiro_crew.dashboard.chat_turn.turn_entry import (
        _directive_reply_optional,
        _session_stop_generation,
    )
    from kiro_crew.dashboard.chat_turn.turn_marker import reopen_turn_end
    from kiro_crew.dashboard.session_directive_apply import DirectiveOutcome


async def _report_consumed(turn, consumed: bool = True, *, irreversible: bool = False) -> None:
    _on_consumed = turn._on_consumed
    _on_irreversibly_consumed = turn._on_irreversibly_consumed
    slot = turn.slot
    marker_dropped = False
    if irreversible and not turn._irreversible_consumption_reported:
        turn._irreversible_consumption_reported = True
        if turn._first_turn_history_assembled:
            # The engine answered the prompt that carried the first turn's history.
            try:
                marker_dropped = (
                    turn.state.sessions.note_first_turn_history_held(turn.session_key) is True
                )
            except Exception:
                logger.debug("first-turn history mark not dropped for %s", slot.key, exc_info=True)
        if _on_irreversibly_consumed is not None:
            try:
                result = _on_irreversibly_consumed()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.debug(
                    "irreversible consumption report failed for slot %s",
                    slot.key,
                    exc_info=True,
                )
    if turn._consumed_reported != consumed:
        turn._consumed_reported = consumed
        if _on_consumed is not None:
            try:
                _on_consumed(consumed)
            except Exception:
                logger.debug("consumption report failed for slot %s", slot.key, exc_info=True)
    if marker_dropped:
        # The drop lands before the answer is shown, as the marker landed before
        # the prompt was sent (turn_admission.py). A failed write leaves the
        # marker on disk, the safe state: a restart then replays the history as
        # it would without the drop, so the answered turn goes on and the map
        # stays owed the write.
        try:
            await turn.state.sessions.aflush()
        except Exception:
            logger.warning("first-turn history mark not written for %s", slot.key, exc_info=True)


def _prompt_hooks_ran(turn) -> bool:
    """Whether the prompt hooks already ran for an attempt of this turn's prompt.

    True once this attempt's UserPromptSubmit fire ran, or when the row the drain
    handed this turn carries the stamp an earlier attempt's requeue wrote. A
    person's message whose first attempt died before its fire (a cold start or a
    session claim that failed) has neither, so its re-send is their first fire.
    """
    if turn._prompt_hooks_fired or any(
        (e.get("meta") or {}).get(PROMPT_HOOKS_RAN_META) is True
        for e in getattr(turn, "_queued_entries", ())
    ):
        return True
    row = turn._current_message
    meta = row.get("meta") if isinstance(row, dict) else None
    return isinstance(meta, dict) and meta.get(PROMPT_HOOKS_RAN_META) is True


def _user_segment_to_carry(turn) -> str | None:
    """The one user segment this turn's retry carries, else ``None``.

    The value the turn carried in, on a retry that is itself retried; on the first
    attempt, the single user segment of a message its producer marked as partly
    context (an API request's last user message). A package prompt's typed words
    ride their own key.
    """
    if isinstance(turn._carried_user_segment, str):
        return turn._carried_user_segment
    if turn._mention_typed_words is not None:
        return None
    return sole_user_segment(getattr(turn, "_incoming_message", ""))


def _queue_recovery(
    turn,
    index: int,
    content: str,
    *,
    kind: str,
    payload: str = "",
    extra_meta: dict | None = None,
    keep_merge_cards: bool = False,
    provenance: RecoveryProvenance | None = None,
    charged: str = "",
) -> str:
    """Queue a retry without losing a producer's consumption settlement.

    A verbatim requeue of this turn's ``message`` goes out as
    ``_message_without_merge_cards``: a turn that does not land puts its
    merge-card contexts back on the queue in the finally, and the replay
    turn drains them, so a replay still carrying the card's frame would
    hand the model the same card twice in one prompt. The thinking-binding
    rebuild passes ``message``, so this substitution is what strips its
    frame. The other arms pass ``_message_without_merge_cards`` themselves
    (the false-tool-blocker replay passes the pre-enrichment
    ``_incoming_message``, which carries no frame either; the auth-retry
    helper must, because it compares the text it is handed with the queue
    before queueing). The one caller that keeps the frames, the refusal
    fallback's replay, says so with ``keep_merge_cards``.

    Stamps FRESH admission context: a recovery entry replays
    externally admitted content verbatim under a new queue id, so without
    its own stamp the drain would either wave it past a link that appeared
    during the retry window (exemption) or destroy every recovery in a
    channel-born session (fail-closed). The requeue is the moment its
    admission is re-affirmed, and the turn's directive provenance rides
    along so the audience exemption follows the original author.

    A requeue of the sender's own text, unchanged, also keeps the sender's
    drop-notice addresses (the channel conversation or the sending session),
    so a retry the drain drops is reported to the same sender the first
    queueing would have told. The text is compared with the row the drain
    handed this turn, never with ``message``: the runner prepends context
    and failure notes to ``message`` before streaming, and a notice quoting
    that text would show the sender words that are not theirs. The
    addresses are read only off that handed row, which this process
    admitted; a row found by scanning the transcript may have been restored
    from disk, and a write target is never taken from there.

    *charged* names the slot's retry counter the caller spent on this retry
    (``DISCARD_ONE_SHOT`` for the conversation discard, ``SHARED_DEATH`` for the death
    of a runtime it shared): a Stop that cancels the
    retry hands that one attempt back.
    """
    if turn._agent_started:
        # Every recovery replays or continues the prompt a turn answered, and a
        # turn the agent started answered none: queueing one would send the
        # agent a prompt no one wrote. Returns no queue id. The arms that
        # announce a retry skip such a turn before they reach here (they take
        # their nested-turn give-up), so a caller that still asks is one that
        # announced nothing, such as a Stop hook's block.
        logger.info("No recovery queued for agent-started turn on slot %s", turn.slot.key)
        return ""
    turn._app_turn_replayed = True
    reopen_turn_end(turn)
    _commands_off = turn._commands_off
    _crew_log_actor = turn._crew_log_actor
    _current_message = turn._current_message
    _current_replay_message = turn._current_replay_message
    _directive_channel_origin = turn._directive_channel_origin
    _directive_user_origin = turn._directive_user_origin
    # The owner mark is read off the SLOT, not the turn's call: it is the
    # dispatcher's `_directive_owner_origin` as the turn's entry adopted it and as
    # any non-owner steer since has narrowed it, and the turn's end clears it. A recovery is a
    # second turn of the same request, so it carries the mark exactly as it
    # stands now -- a retried owner lookup keeps its authority, and a turn a
    # peer steered into does not regain the authority that steer took away.
    # Never wider than the user mark, which is the rule everywhere the owner
    # mark is written.
    _recovery_owner_origin = getattr(turn.slot, "_turn_owner_sent", False) is True and bool(
        _directive_user_origin
    )
    # The teammate mark the same way, with who sent it: the retry of a teammate's turn
    # in a session keeps the owner's turn rights it held while they are admitted, and
    # rests on everyone the turn ran (``turn_sender.of_retry``).
    _recovery_teammate_origin = of_retry(turn.slot, _directive_user_origin)
    _on_consumed = turn._on_consumed
    _on_irreversibly_consumed = turn._on_irreversibly_consumed
    _recovery_turn_id = turn._recovery_turn_id
    _turn_is_completion = turn._turn_is_completion
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import (
        CHANNEL_RECIPIENT_META_KEY,
        SEND_ORIGIN_META_KEY,
        containment_meta,
    )

    if content == turn.message and not keep_merge_cards:
        content = turn._message_without_merge_cards
    _replays_this_turn = content in (turn.message, turn._message_without_merge_cards)
    # The sender line is the prompt's, not the person's words: it leaves the
    # requeued text and rides the entry, so the retry stamps it before the text
    # again instead of carrying it inside the text its scrub reads.
    _restamp = turn._sender_stamp if turn._sender_stamp in content else ""
    if _restamp:
        content = content.replace(_restamp, "", 1)
    _address_keys = (CHANNEL_RECIPIENT_META_KEY, SEND_ORIGIN_META_KEY)
    _recovery_meta = containment_meta(state, slot)
    # A caller's extra meta can be the handed row's whole meta, so its
    # addresses are dropped here: the comparison below is their one writer.
    _recovery_meta.update((k, v) for k, v in (extra_meta or {}).items() if k not in _address_keys)
    if isinstance(_current_message, dict) and content == _current_message.get("content"):
        _row_meta = _current_message.get("meta")
        if isinstance(_row_meta, dict):
            for _key in _address_keys:
                if _key in _row_meta:
                    _recovery_meta[_key] = _row_meta[_key]
    # The Slack sender line names whose request the turn ran, so only a retry of
    # that request keeps it: the message the turn was given, or the row's own text
    # (which shows a secret redacted). Runner-written text queued after it names nobody.
    from kiro_crew.slack.sender_label import SENDER_META_KEY, label_of

    _recovery_meta.pop(SENDER_META_KEY, None)
    _slack_sender = label_of(_current_replay_message)
    if _slack_sender and (
        _replays_this_turn or content == (_current_replay_message or {}).get("content")
    ):
        _recovery_meta[SENDER_META_KEY] = _slack_sender
        # A channel server's row keeps the host's decision with it
        # (``sender_label.channel_server_door``), so the retry carries the same block.
        from kiro_crew.slack.sender_label import channel_server_door

        if channel_server_door(_current_replay_message) is not None:
            _recovery_meta["slack_sender"] = _current_replay_message["meta"]["slack_sender"]
    if _commands_off:
        # A recovery is a second turn of the SAME message: a channel entry that
        # arrived as turn content stays turn content when its retry drains, or
        # the retry would run the words the original turn was told not to.
        _recovery_meta[COMMANDS_OFF_META_KEY] = True
    if turn._expansions_off:
        # The same holds for a tap's mentions: the retry keeps them as text.
        _recovery_meta[EXPANSIONS_OFF_META_KEY] = True
    if turn._text_injected or any(
        source == SOURCE_INJECTED
        for source, _ in segments_of(getattr(turn, "_incoming_message", ""))
    ):
        # And for text the person did not write, or did not write all of (an API
        # request's history): the retry is injected context too.
        _recovery_meta[TEXT_INJECTED_META_KEY] = True
    elif turn._mention_typed_words is not None:
        # And for a prompt body that is context: only the words typed beside its
        # mention stay the person's on the retry.
        _recovery_meta[MENTION_TYPED_WORDS_META_KEY] = turn._mention_typed_words
    _carried = _user_segment_to_carry(turn)
    if _carried is not None and _replays_this_turn:
        # The requeued text is a plain string, which does not say which part of it
        # is the person's: the retry of an API request reads only its last user
        # message for `$skill` and skill triggers, as the first attempt did.
        _recovery_meta[CARRIED_USER_SEGMENT_META_KEY] = _carried
    if _replays_this_turn and turn._steer_possibly_delivered:
        # The agent may have acted on this text before the turn that failed now: say so again.
        _recovery_meta[STEER_POSSIBLY_DELIVERED_META] = True
    if _replays_this_turn and _router_sent(turn):
        # A retry of a reconnect or observe marker the workflow router sent is still
        # the router's, so on a chat now on another harness the router answers it
        # instead of the model getting its text.
        _recovery_meta[DRAINS_ALONE_META] = True
    if turn._turn_start_background:
        # The same holds for a BACKGROUND start a bulk Resume asked for: nobody
        # waits on its retry either, so the retry starts BACKGROUND too.
        _recovery_meta[START_BACKGROUND_META_KEY] = True
    if turn._mirror_reply_only and (
        not _directive_channel_origin or _directive_reply_optional(turn)
    ):
        # A steered channel turn's retry owes a reply and the normal mirror.
        # A Heartbeat retry still mirrors only its reply.
        _recovery_meta[MIRROR_REPLY_ONLY_META_KEY] = True
    if turn._card_origin:
        # A recovery is a second turn of the SAME card reply: it stays untrusted,
        # or a retry would run the page's words with the thread's auto-approval.
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

        _recovery_meta[CARD_ORIGIN_META_KEY] = True
    # And it is the same person's: charged to them, and its cards name them. An author read
    # back from disk is nobody's word, so a restored turn's retry names none.
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

    _asked_by = ((_current_replay_message or {}).get("meta") or {}).get(MESSAGE_AUTHOR_META_KEY)
    if turn._turn_provenance_restored:
        _recovery_meta.pop(MESSAGE_AUTHOR_META_KEY, None)
    elif isinstance(_asked_by, dict):
        _recovery_meta[MESSAGE_AUTHOR_META_KEY] = dict(_asked_by)
    # A retry follows no mode when the turn it repeats followed none. Said either way:
    # a crew's steer takes the owner mark off this entry, and its text is still the crew's.
    _recovery_meta[OUTSIDE_TEXT_META_KEY] = not turn_follows_chat_mode(slot)
    if turn._sound_automation is not None:
        # A queue batch's explicit verdict and a peer's server mark survive a
        # retry. True keeps the peer quiet; False tells the drain not to fall
        # back to an unchanged automation actor. Restore trusts only False.
        _recovery_meta[SOUND_AUTOMATION_META_KEY] = turn._sound_automation
    # Host-minted recovery ownership (see RecoveryProvenance). Callers that
    # requeue within the current recovery episode pass its recognized owner; a
    # producer that starts a new episode omits it, and an intentional ownership
    # change names its tag.
    if provenance is not None:
        _recovery_meta[RECOVERY_PROVENANCE_META_KEY] = provenance.value
    if payload == RecoveryPayload.ORIGINAL and isinstance(_current_replay_message, dict):
        # ORIGINAL replays must preserve the triggering row's attachment
        # lists. The provider prompt already carries the full markers, but
        # without these lists the replayed transcript row falls back to a
        # whitespace-bounded path and truncates spaced attachment names.
        _recovery_meta.update(attachment_meta(_current_replay_message.get("meta")))
    if _prompt_hooks_ran(turn):
        # The next attempt is a replay for its prompt hooks only when one of this
        # prompt's attempts ran them; the stamp rides the requeue chain until then.
        _recovery_meta[PROMPT_HOOKS_RAN_META] = True
    from kiro_crew.dashboard.cut_turn import RETRY_META_KEY, retry_meta

    _recovery_meta.pop(RETRY_META_KEY, None)
    _recovery_meta.update(
        retry_meta(
            slot,
            _current_replay_message,
            continuation=turn._synthetic_recovery_turn,
            carried=bool(turn._interrupted_turn_preamble),
        )
    )
    if payload == RecoveryPayload.ORIGINAL and _mirror_echo_owed(turn):
        # The person's own words, replayed because the turn died before its
        # mirror echo point: the replay owes that echo (``_prompt_typed_in_dashboard``).
        _recovery_meta[MIRROR_ECHO_OWED_META_KEY] = True
    # A retry of a workflow run's completion turn reports the same run: its entry
    # names it the way the first queueing did (tracing/workflows.py).
    from kiro_crew.tracing import workflows as trace_workflows

    turn._queued_own_recovery = True
    _recovery_qid = slot.queue_insert(
        index,
        content,
        kind=kind,
        payload=payload,
        # The turn's actor rides along with the admission stamp, and for the
        # same reason: a recovery is a SECOND TURN OF THE SAME ACTOR, so
        # letting it fall back to the default would record an autonudge's or a
        # cron's retry as a user turn. The requeue is the only moment that
        # actor is still known -- the drain sees a fresh queue id and, for a
        # recovery, no kind that names a producer. The ORIGINAL-replay
        # attachment lists merged above ride along in _recovery_meta.
        meta={
            **_recovery_meta,
            **trace_workflows.recovery_meta(_recovery_turn_id),
            TURN_ACTOR_META_KEY: _crew_log_actor,
            _RECOVERY_TURN_META_KEY: _recovery_turn_id,
        },
        on_consumed=_on_consumed if not turn._consumed_reported else None,
        on_irreversibly_consumed=(
            _on_irreversibly_consumed if not turn._irreversible_consumption_reported else None
        ),
        directive_user_origin=_directive_user_origin,
        directive_channel_origin=_directive_channel_origin,
        directive_owner_origin=_recovery_owner_origin,
        directive_teammate_origin=_recovery_teammate_origin,
    )
    # A recovery a Regenerate turn queues before it has any reply (a replay of
    # its message or a continuation) is the same Regenerate's next attempt: it
    # settles the previous reply, not this turn.
    carry_regenerate_target(slot, _recovery_qid)
    # Whoever the turn rested on, whatever its retry's own marks say: what it starts
    # rests on them too (``turn_sender.RESTS_ON_KEY``).
    from kiro_crew.shared_crew.turn_sender import RESTS_ON_KEY, of_turn

    for _item in slot._queue:
        if _item.get("id") == _recovery_qid and of_turn(slot):
            _item[RESTS_ON_KEY] = of_turn(slot)
    turn_credit_cap.mark_continuation(turn, _recovery_qid)
    # A retry of a completion turn still reports on the same sub-agent runs, so
    # its trace joins theirs (tracing/subagents.py).
    from kiro_crew.tracing import subagents as trace_subagents

    trace_subagents.requeue(_recovery_turn_id, _recovery_qid)
    # A recovery of a channel message is still that channel's words: it keeps
    # the channels admission judges it by. A restriction only, so it is kept
    # even on a turn whose channel-origin flag a restart removed.
    stamp_source_channels(slot, _recovery_qid, getattr(turn, "_directive_source_channels", ()))
    # And a retry of the creator's send is still the creator's.
    stamp_live_sender(slot, _recovery_qid, turn._vouched_sender)
    if (
        _replays_this_turn
        and content == (_current_replay_message or {}).get("content")
        and turn._listed_sender is True
        and turn_is_listed_senders(slot)
    ):
        # Only the sender's own text keeps the right; prepended context gets none.
        stamp_listed_sender(slot, _recovery_qid)
    if _replays_this_turn:
        # The same message again: it may still be answered where it came from, as the
        # client that retries it mounts that facade (``channel_host.reply_grant``).
        stamp_channel_replies(slot, _recovery_qid, frozenset(turn._channel_replies))
    # And a late approval of this turn's call is its retry's to use.
    stamp_approval_opener(slot, _recovery_qid, opener_of_retry(slot, turn))
    if _restamp:
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[RECOVERY_SENDER_KEY] = _restamp
                break
    if _replays_this_turn and _turn_is_completion:
        # A verbatim requeue still replays the completion; runner-written
        # text queued after it (a continuation, a retry prompt) does not.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_REPLAYS_COMPLETION_KEY] = True
                break
        # And it reports as the agent the completion did.
        stamp_reported_agent(slot, _recovery_qid, turn_reported_agent(turn))
    if turn._wake_cycle:
        # A loop's own cycle retried is still that cycle: its fault charges the loop.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_RECOVERED_WAKE_KEY] = turn._wake_cycle
                break
    if turn._job_wake:
        # A job's wake retried is still that wake: its cards and its mark follow it.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_JOB_WAKE_RETRY_KEY] = True
                break
    if turn._turn_provenance_restored:
        # A restored turn retried is still that turn: the `user` stamped above is
        # only the fallback, so the retry keeps the restored mark too.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_RESTORED_RETRY_KEY] = True
                break
    # Before any Stop count is read below. The teardown takes the live session away, and
    # a linked channel's Stop on a key with no session is otherwise not counted.
    _keep = getattr(getattr(state, "sessions", None), "keep_stops_recordable", None)
    if callable(_keep):
        _keep(session_key)
    if turn._is_refusal_retry_turn and index == 0 and _replays_this_turn:
        # A verbatim requeue of the refusal retry's own message REPLACES
        # the consumed replay, whichever recovery family issued it: carry
        # the retry identity and fresh stop snapshots onto the new entry.
        # The per-family guards run at REQUEUE time and cannot see a
        # correction or Stop landing in the requeue-to-dispatch window;
        # the identity puts the requeued entry under the drain's
        # refusal-specific validation (stop generations, rebind,
        # supersession) and the consume-seam re-check, and the re-run
        # stays the episode's one retry (allowance spent) instead of
        # presenting as a genuine turn. It keeps the binding the swap ran
        # under (``_refusal_fallback_session_key``).
        _refusal_key = getattr(slot, "_refusal_fallback_session_key", "")
        replays_of(slot).arm(
            ReplayFamily.CONTENT_FILTER,
            entry_id=_recovery_qid,
            session_key=_refusal_key,
            stop_gen=getattr(slot, "_stop_generation", 0),
            session_stop_gen=_session_stop_generation_for(
                getattr(state, "sessions", None), _refusal_key or session_key
            ),
        )
    if ReplayFamily.NO_REPLY in turn._replay and index == 0 and _replays_this_turn:
        # The same for a no-reply continuation put back before the model used it (a
        # signed-out CLI): what the person sends meanwhile still wins over it.
        _arm_no_reply_continuation(turn, _recovery_qid)
    if (
        kind == SYNTHETIC_RECOVERY_KIND
        and _engine_is_gone(turn)
        and not (_replays_this_turn and _turn_is_completion and not turn._consumed_reported)
    ):
        # The teardown in _turn_release_session (chat_turn/session_reset.py) is awaited
        # before this entry drains, and can wait for the old engine's commands to end.
        # A Stop landing there keeps the queue, so only these counts can veto the retry.
        # A sub-agent completion the model has not read is never cancelled, one restored
        # from disk without its callback included (``stop_report_hold`` sets it aside).
        replays_of(slot).arm(
            ReplayFamily.ENGINE_RETRY,
            entry_id=_recovery_qid,
            session_key=session_key,
            stop_gen=getattr(slot, "_stop_generation", 0),
            session_stop_gen=_session_stop_generation(turn),
            charged=charged,
        )
    # A queued continuation means the turn is NOT a terminal dead end: it will
    # run on this same slot. Retract any dead-turn bell a terminal arm set
    # earlier this turn (a refusal arm whose Stop-hook continuation is queued
    # afterward, a transient give-up that is then re-queued), so the finally
    # choke point does not ring "a chat stopped" while the chat continues. The
    # turn's tail rings it if the queue drops this entry (``_notify_turn_tail``). A
    # turn that landed has none to ring: only its follow-up is lost, and the chat says so.
    _earlier = turn._queued_recovery
    _note = turn.died_notice or (_earlier[1] if _earlier else None)
    if _note is None and not turn._turn_lands:
        _note = "chat_stopped_error"
    for _entry in slot._queue:
        if _entry.get("id") == _recovery_qid:
            turn._queued_recovery = (_entry, _note)
            break
    turn.died_notice = None
    return _recovery_qid


def _engine_is_gone(turn) -> bool:
    """Whether the engine this turn ran on died, stalled, or is about to be replaced."""
    if turn.needs_session_reset or turn.needs_conversation_discard:
        return True
    # A turn that failed before its stream started has not bound it, and reading it raises.
    stop_class = vars(turn).get("_stop_class")
    return stop_class is not None and (stop_class.retryable or stop_class.recoverable)


def _arm_no_reply_continuation(turn, queue_id: str) -> None:
    """Record the no-reply continuation queued as *queue_id*, for both ledger seams."""
    slot = turn.slot
    replays_of(slot).arm(
        ReplayFamily.NO_REPLY,
        entry_id=queue_id,
        session_key=turn.session_key,
        stop_gen=getattr(slot, "_stop_generation", 0),
        session_stop_gen=_session_stop_generation(turn),
    )


def _work_landed(turn) -> bool:
    """Whether this turn's prompt may have been worked on, so its retry is a continuation.

    A backend's own notice ("Compacting...") counts as output, but not for a sub-agent
    completion the model has not read: a continuation would leave that result out.
    """
    _unread = turn._turn_is_completion and not turn._consumed_reported
    return turn._turn_emitted and not _unread


def _replay_owes_delivery(turn) -> bool:
    """Whether a verbatim requeue of this turn replays a completion still owed.

    Decided once, at the requeue. A sub-agent completion the model never
    consumed is a result the parent is still owed, so its replay is queued
    as the completion it is (``SUBAGENT_COMPLETION_KIND``, as the sign-in
    retry does) with no recovery-family record: no Stop, rebind or newer
    message cancels it, the admission sweep exempts it, and it runs like
    any queued completion. Only a turn whose message IS the completion
    (``_turn_is_completion``) qualifies: the synthesis turn, a continuation
    or a retry prompt is runner-written, and a turn after the completion
    was consumed owes nothing, so each stays an ordinary, cancellable
    recovery. A hard kill discards it like everything else queued.
    """
    _on_consumed = turn._on_consumed
    _turn_is_completion = turn._turn_is_completion
    slot = turn.slot
    return (
        _turn_is_completion
        and _on_consumed is not None
        and not turn._consumed_reported
        and slot._stop_state != "killing"
    )


def _requeue_owed_completion(turn) -> None:
    """Queue this turn's owed completion again, as a completion.

    Without its merge-card frames: the finally puts the cards' contexts back
    on the queue and the replay turn drains them.
    """
    _current_message = turn._current_message
    _queue_recovery(
        turn,
        0,
        turn._message_without_merge_cards,
        kind=SUBAGENT_COMPLETION_KIND,
        extra_meta=(
            _current_message.get("meta")
            if _current_message is not None and isinstance(_current_message.get("meta"), dict)
            else None
        ),
        provenance=turn._current_recovery_provenance,
    )


def _record_terminal_directive(turn, kind: str, outcome: DirectiveOutcome, tcid: str) -> None:
    _terminal_directive_tcids = turn._terminal_directive_tcids
    if not outcome.ends_turn:
        if outcome.text == QUIET_END_REFUSED_USER_TURN:
            turn._terminal_directive_refused = True
        return
    if tcid:
        _terminal_directive_tcids.add(_redact_tool_field(tcid))
    if not turn._terminal_directive_applied:
        turn._terminal_directive_applied = True
        turn._terminal_directive_kind = kind
        # A Bot's Heartbeat wake mirrors only a real reply: no outcome line.
        turn._terminal_directive_text = "" if turn._mirror_reply_only else outcome.text


def _wt_maybe_cadence(turn) -> None:
    """Emit a throttled cadence heartbeat for CONFIRMED coding activity.

    Fires only after a coding call is confirmed by an approved permission
    decision, never at pre-decision announcement, so a denied tool never
    produces a row. Same scope as the end-of-turn beat: interactive user
    turns only, never a restricted or app slot, and never a gateway-restart
    replay whose actor stamp was lost. Throttled per turn so a burst of
    coding calls yields one beat, giving WakaTime intra-turn timestamps to
    accrue duration without flooding its ~2-minute buckets.
    """
    _crew_log_actor = turn._crew_log_actor
    _turn_provenance_restored = turn._turn_provenance_restored
    slot = turn.slot
    if _crew_log_actor != "user" or _turn_provenance_restored or slot.is_restricted or slot._app:
        return
    _wt_now = time.monotonic()
    if turn._wt_last_cadence == 0.0 or _wt_now - turn._wt_last_cadence >= CADENCE_MIN_INTERVAL_SECS:
        turn._wt_last_cadence = _wt_now
        note_coding_cadence(turn._turn_project or None)


def _wt_note_approved(turn, event) -> None:  # noqa: ANN001 -- ACP event union
    """Count one approved coding call without retaining its id, and spend the answer a
    person gave this call after an earlier turn went on without it."""
    slot = turn.slot
    if getattr(slot, "_deferred_approvals", None) or getattr(slot, "_late_answers", None):
        deferred_approvals.note_call_approved(slot, event, opener_it_had(slot, turn))
    if turn._wt_deciding_coding:
        turn._wt_coded_this_turn = True
        _wt_maybe_cadence(turn)
    turn._wt_deciding_coding = False


# The opt-in gate, config load, per-file snapshot reads,
# and line-change diff touch disk or run quadratic work,
# so they run off the event loop. Destination credentials
# are deliberately resolved later, inside the send task.
def _wt_collect(turn) -> tuple[Any, int] | None:
    slot = turn.slot
    _cfg = KiroCrewConfig.load()
    if not (_cfg.wakatime.enabled and _cfg.wakatime.send_heartbeats):
        return None
    return _cfg, _turn_line_changes(getattr(slot, "_file_changes", None))
