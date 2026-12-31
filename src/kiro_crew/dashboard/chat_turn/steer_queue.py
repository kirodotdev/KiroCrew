"""Steer settlement, queue entry classification, the drain's admission sweep and the stream's
steer arm (``_on_steer_consumed``)."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.chat_delivery import (
    STEER_STATE_CONSUMED,
    STEER_STATE_REQUEUED,
    STEER_STATE_WRITTEN,
    attachment_meta,
    find_written_steer_row,
    knowledge_meta,
    queue_author_meta,
    queued_text_for_display,
    quote_meta,
)
from kiro_crew.dashboard.chat_utils import (
    AUTOMATION_NOTICE_KIND,
    COMPOSER_SEND_META,
    CRON_NOTIFICATION_KIND,
    MCP_APP_MESSAGE_KIND,
    STEER_POSSIBLY_DELIVERED_META,
    SUBAGENT_COMPLETION_KIND,
    RecoveryProvenance,
    _remove_queued_by_id,
    _stamped_turn_actor,
    extend_user_authority,
    has_recovery_provenance,
    is_synthetic_payload_item,
    is_system_injection_item,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTOMATION_STEER_META,
    AUTOMATION_STEER_WIRE_KEY,
    DECISION_CARD_ID_META_KEY,
    REQUEUED_STEER_ROW_MID_META,
    RESOURCE_WAKE_KIND,
    SUBAGENT_HEALTH_META,
    SUBAGENT_HEALTH_PROMPT_KIND,
    TEXT_INJECTED_META_KEY,
    WEBHOOK_MESSAGE_KIND,
    WIRE_AUTOMATION_META_KEY,
)
from kiro_crew.dashboard.deny_override import (
    OUTSIDE_TEXT_META_KEY,
    another_persons,
    is_teammate_session,
)
from kiro_crew.dashboard.session_deliver import RESOURCE_STEER_IDENTITY, WAKE_GENERATION
from kiro_crew.dashboard.slot_queue_repository import (
    LIVE_SENDER_KEY,
    RESTORED_QUEUE_KEY,
    RESTORED_SEND_CHOSEN_KEY,
    SOURCE_CHANNELS_KEY,
    source_channels_of,
    stamp_live_sender,
)
from kiro_crew.dashboard.steer_wire_origin import person_pending_steers
from kiro_crew.shared_crew.turn_sender import merge as merge_senders

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        COMMANDS_OFF_META_KEY,
        DashboardState,
        _ChatSlot,
        crew_log_emit,
        effective_session_key,
        logger,
        possibly_consumed_steers,
        settle_consumed_steers,
    )
    from kiro_crew.dashboard.chat_turn.queue_drain import _RECOVERED_WAKE_KEY
    from kiro_crew.dashboard.chat_turn.superseded_steer import (
        _requeued_steer_row,
        _retire_superseded_steer_row,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _steered_wake(nudge: "dict | None") -> "tuple[str, int] | None":
    """The ``(loop id, config generation)`` a steered wake's automation meta names.

    ``None`` for an automation steer that carries no generation.
    """
    if not nudge or nudge.get(WAKE_GENERATION) is None:
        return None
    return nudge["loop_id"], nudge[WAKE_GENERATION]


def _mark_steer_row_state(
    state: "DashboardState",
    slot: "_ChatSlot",
    message: str,
    new_state: str,
    siblings: list[str] | None = None,
) -> str:
    """Move *message*'s persisted steer row to *new_state* and tell open clients.

    Returns the patched row's ``mid``, or "" when no row was patched (none found,
    no ``mid``, or the update missed). The requeue hands that id to the queue
    entry so the drain, after it appends this turn's own row, can mark this row
    ``superseded`` and the client draws the text once.
    One writer for both lifecycle transitions, so `consumed` and `requeued` can
    never disagree about how a row is patched. Best-effort by design: a row that
    cannot be found or updated must never stop the settle or the requeue, because
    losing the message is worse than a row left in `written`.

    Reuses the existing `chat_message_update` patch rather than inventing a
    steer-specific event -- the client already applies that to a rendered row --
    and keys it on the row's `mid` where it has one, because `ts` is not an
    identity: two rows minted in the same clock tick share it, so a ts-only lookup
    takes whichever came first.
    """
    row = find_written_steer_row(slot, message, siblings)
    if row is None:
        return ""
    ts = str(row.get("ts") or "")
    new_meta = dict(row.get("meta") or {})
    new_meta["steerState"] = new_state
    _mid_raw = new_meta.get("mid")
    _mid = _mid_raw if isinstance(_mid_raw, str) and _mid_raw else None
    if not ts and not _mid:
        return ""
    # Patch by `mid` where the row has one: `ts` is not an identity, so a ts-only
    # lookup takes the FIRST row carrying it and could patch a same-tick twin.
    if slot.update_message(ts, meta=new_meta, mid=_mid) is None:
        return ""
    payload: dict[str, object] = {"slot": slot.key, "ts": ts, "meta": new_meta}
    if _mid:
        # Carried so the client resolves the same row this did; omitted when the
        # row has no mid, keeping the payload shape unchanged for legacy rows.
        payload["mid"] = _mid
    try:
        state.broadcast_ws("chat_message_update", payload)
    except Exception:
        # The row on the slot is already correct; clients reconcile from slot
        # detail on the next fetch.
        logger.warning(
            "steer state broadcast failed for slot %s (state %s)",
            slot.key,
            new_state,
            exc_info=True,
        )
    # The patch above landed, so the row is real even when the broadcast failed;
    # the update path only reaches here with a ts or a mid, and only a mid is an
    # identity the drain can resolve.
    return _mid or ""


def _steer_records(slot: "_ChatSlot") -> dict[str, dict]:
    """What a pending steer was sent with, by its text, until it is consumed or requeued."""
    from kiro_crew.dashboard.responsive_chat import turn_state

    return {
        "admission": slot._steer_admissions,
        "attachments": slot._steer_attachment_meta,
        "automation": slot._steer_automation,
        "decision": slot._steer_decision_strips,
        "user": slot._steer_user_origin,
        "channel": slot._steer_channel_origin,
        "owner": slot._steer_owner_origin,
        "teammate": slot._steer_teammate_origin,
        "wire": turn_state(slot).steers,
        "entry": turn_state(slot).steer_entries,
    }


def _settle_consumed_steers(
    slot: "_ChatSlot",
    snapshot: str,
    state: "DashboardState | None" = None,
) -> "tuple[str, int] | None":
    """Settle pending steers covered by a ``steering_consumed`` echo.

    Returns the loop wake (:func:`_steered_wake`) of the newest automation steer
    this echo settled, so the turn that took it can carry that loop's cycle.

    The parse-and-match rules live in ``steer_settle.settle_consumed_steers``,
    shared with the ``/side`` sidecar, which hands kiro-cli the same
    fire-and-forget steers and needs the same answer.

    ``state`` is optional only so existing direct callers keep working; the
    production call site passes it, and without it the settled rows keep the
    ``written`` state they were persisted with rather than being promoted to
    ``consumed``.

    """
    if not slot._pending_steers:
        return None
    # An empty echo is no evidence of consumption (``steer_settle`` says so in
    # as many words), so nothing settles and every entry stays pending. ``_requeue_unconsumed_steers`` -- wired into
    # ``_run_chat``'s outer finally, so it runs on every turn-exit path --
    # degrades a pending entry to a queue card at the head of the queue. The
    # cost is a duplicate: on a backend that injected the steer but echoed no
    # text, the steer runs again -- usually immediately, since the turn-exit
    # drain starts the next queued turn -- but it runs VISIBLY, as its own turn
    # in the transcript (and holds as a cancellable card when the drain is
    # withheld, e.g. sign-in required), unlike the silent loss that sweeping
    # the list on no evidence produces. Every sibling call site (the
    # ``_refusal_notices`` settle in the same event branch, and the ``/side``
    # sidecar) settles nothing on an empty echo too.
    previous = list(slot._pending_steers)
    # Read before the settle, which may drop an entry's automation record.
    _automation = set(getattr(slot, "_steer_automation", {}))
    from kiro_crew.dashboard import responsive_chat

    possibly_delivered = responsive_chat.settle_steers(
        slot, previous, snapshot, possibly_consumed_steers
    )
    newly_possibly_delivered = set(possibly_delivered) - slot._steer_possibly_delivered
    slot._steer_possibly_delivered.update(possibly_delivered)
    remaining = responsive_chat.settle_steers(slot, previous, snapshot, settle_consumed_steers)
    settled_count = len(previous) - len(remaining)
    logger.debug(
        "Steer consumed for slot %s (%d settled, %d still pending)",
        slot.key,
        settled_count,
        len(remaining),
    )
    if state is not None and snapshot.strip():
        # Promote ONLY on an echo that carried evidence. An empty echo settles
        # nothing, so the multiset difference below is empty and promotes
        # nothing even without this guard -- it stays as an explicit
        # fail-closed gate, mirroring ``chat_delivery``'s positive-evidence
        # discipline, so a future change to the settle rules cannot make an
        # evidence-free frame promote a row.
        # Promote exactly the entries this echo accounted for. Computed as a
        # multiset difference against `remaining` so a duplicate identical steer
        # that stayed pending does not get its row promoted by its twin's echo.
        _still = list(remaining)
        # A settled automation or resource steer is no person answering the card, and a
        # decision card's answer retires no open question (``answers_decision_card``).
        _retires_questions = False
        for _msg in slot._pending_steers:
            if _msg in _still:
                _still.remove(_msg)
                continue
            _retires_questions |= _msg not in _automation and DECISION_CARD_ID_META_KEY not in (
                slot._steer_attachment_meta.get(_msg) or {}
            )
            # Record the evidence before promoting. `chat_delivery` decides a row's
            # INITIAL state by whether its entry is still registered, and an entry
            # removed by the empty-echo sweep is indistinguishable from one removed
            # by a matched echo at that point -- so it read an empty frame as a
            # confirmed injection. Keyed on the delivery id so a later identical
            # steer cannot inherit this one's evidence.
            _cdid = getattr(slot, "_steer_delivery_ids", {}).get(_msg, "")
            if _cdid:
                _confirmed_ids = getattr(slot, "_steer_confirmed", None)
                if _confirmed_ids is None:
                    _confirmed_ids = set()
                    slot._steer_confirmed = _confirmed_ids
                _confirmed_ids.add(_cdid)
            # No ledger entry from here, and none from the delivery either: the
            # session vocabulary carries no steer type, because its POSITION needs
            # two coroutines to agree and neither of them can.
            #
            # This echo is the only positive evidence that a turn consumed the text
            # and the only site that knows which turn did, so this is where such an
            # entry would have to be written. But the text the steer INTERRUPTED
            # reaches the log later, from the handler's segment cut, which runs when
            # `client.steer()` returns. Under stdin backpressure that RPC is still
            # in `drain()` when this echo arrives, so the steer entry would take a
            # lower seq than the assistant text it cut, and a fold reads that text
            # as the reply TO the steer rather than the reply it interrupted.
            #
            # Cutting the segment from here instead trades the defect for a worse
            # one: post-steer text arriving in the same window would be flushed
            # above the steer row in the transcript. Recording it at all therefore
            # waits on a resolver that owns both facts. A reader sees the steer as a
            # `message/received` on the next turn, which is what the transcript
            # shows too.
            # `remaining + [_msg]` is the live-steer list, NOT `_pending_steers`:
            # the resolver refuses to patch when two live steers share the
            # sanitized content, and `_pending_steers` still holds this whole
            # echo's entries until the assignment below. So a redaction collision
            # whose members the echo ALL accounted for would look ambiguous and
            # both rows would keep `written` forever, understating a confirmed
            # injection. Ambiguity is about
            # attribution, and only a steer that is still PENDING can also claim
            # this row; ``steer_settle`` already draws the line this way for its
            # own keys. When a twin stayed pending the count is 2 again and the
            # refusal stands, because then which row is which is unknowable.
            _mark_steer_row_state(state, slot, _msg, STEER_STATE_CONSUMED, remaining + [_msg])
        if _retires_questions:
            # A steer row is persisted as soon as the RPC accepts it, while this
            # echo is the later authority that the running turn actually consumed
            # the user's message. The agent can post an ``ask_question`` card in
            # between. In that order the earlier row append found no card to
            # retire, so finish the same next-user-message lifecycle here.
            #
            # Keep the filter narrow: an unmatched/empty echo proves nothing,
            # and a legacy blocking ask owns a parked wait that only its
            # round-trip may resolve. ``clear_question_pending`` also broadcasts
            # the card ids and pushes the slot status, so reconnecting clients
            # cannot rehydrate the stale card.
            state.clear_question_pending(slot.key, blocking=False)
    slot._pending_steers[:] = remaining
    from kiro_crew.dashboard.chat_handlers import crew_steer_consumed
    from kiro_crew.dashboard.crew_api_owner_bot_wake import note_taken_steer

    if state is not None and any(
        DECISION_CARD_ID_META_KEY in (slot._steer_attachment_meta.get(m) or {})
        for m in previous
        if m not in remaining
    ):
        from kiro_crew.dashboard.decision_cards_busy import persist_change
        from kiro_crew.dashboard.decision_cards_kept import answer_read

        # The answer is saved until it is read: now it is.
        persist_change(state, slot)
        answer_read(
            state,
            slot,
            [{"meta": slot._steer_attachment_meta.get(m)} for m in previous if m not in remaining],
            steered=True,
        )
    consumed_wake = None
    # Send order, so the newest settled wake is the one kept.
    for settled_msg in [m for m in dict.fromkeys(previous) if m not in remaining]:
        # A person's steer into a Crew Mode crew member lands on its ledger now.
        crew_steer_consumed(state, slot, settled_msg)
        # Consumed by this turn, so no requeue will read them. The successful steer
        # RPC leaves the admission and both origin marks in place for that requeue.
        kept = _steer_records(slot)
        sent = {name: kept[name].pop(settled_msg) for name in kept if settled_msg in kept[name]}
        note_taken_steer(state, slot, settled_msg, sent, slot._steer_act_now & {settled_msg})
        slot._steer_act_now.discard(settled_msg)
        consumed_wake = _steered_wake(sent.get("automation")) or consumed_wake
        slot._steer_possibly_delivered.discard(settled_msg)
    if settled_count or newly_possibly_delivered:
        from kiro_crew.dashboard import steer_retract

        steer_retract.on_settled(slot)
    return consumed_wake


def _mark_held_steers_possibly_delivered(slot: "_ChatSlot", client: object) -> None:
    """Mark each pending steer whose held write *client* reports unanswered.

    A steer the client held while a tool ran is written later, off the steer's
    own RPC, so a stalled write never reaches ``steer_into_running_turn``'s
    ambiguous-delivery branch. Read before the turn drops its client, so
    :func:`_requeue_unconsumed_steers` stamps such an entry as possibly
    delivered. The client knows the text it was handed, so each raw entry is
    compared through its wire form; a client without the accessor marks nothing.
    A pending held steer the client reports unsent loses its delivered mark here
    too (:func:`_unmark_unsent_held_steers`).
    """
    _unmark_unsent_held_steers(slot, client)
    unanswered = getattr(client, "held_steers_possibly_delivered", None)
    if not unanswered or not isinstance(unanswered, (set, frozenset)):
        return
    from kiro_crew.dashboard import responsive_chat

    wires = responsive_chat.turn_state(slot).steers
    for message in slot._pending_steers:
        if (wires.get(message, message) or "").strip() in unanswered:
            slot._steer_possibly_delivered.add(message)


def _unmark_unsent_held_steers(slot: "_ChatSlot", client: object) -> None:
    """Drop the delivered mark of each pending held steer *client* never sent.

    A claude client buffers a steer behind an open tool call and answers True, so
    the mark is set for text the turn may never see; a stopped turn drops that
    buffer unwritten. Unmarked, the teardown queues the text as main does. Read
    with :func:`_mark_held_steers_possibly_delivered`, before the turn drops its
    client.
    """
    from kiro_crew.dashboard import deferred_steer

    for message in deferred_steer.unsent_injected(slot, client):
        for steer_id, text in list(slot._deferred_steer_delivered.items()):
            if text == message:
                slot._deferred_steer_delivered.pop(steer_id, None)


def _tell_sender_unconfirmed(state: "DashboardState", slot: "_ChatSlot", steer_msg: str) -> None:
    """Settle a marked steer's receipt as unconfirmed and tell its sender (best effort)."""
    from kiro_crew.dashboard import deferred_steer
    from kiro_crew.dashboard.session_control import (
        SEND_DISCARD_UNCONFIRMED_STEER,
        notify_send_origin_discarded,
    )

    deferred_steer.mark_unconfirmed(slot, steer_msg)
    try:
        notify_send_origin_discarded(
            state,
            entry_meta=slot._steer_admissions.get(steer_msg),
            target_slot=slot,
            text=steer_msg,
            cause=SEND_DISCARD_UNCONFIRMED_STEER,
        )
    except Exception:  # noqa: BLE001 - the teardown must finish; the notice is best-effort
        logger.warning("unconfirmed-steer notice failed (slot %s)", slot.key, exc_info=True)


def _release_delivered_peer_steer(slot: "_ChatSlot", steer_msg: str) -> None:
    """Drop every per-text record of a steer that is not being requeued."""
    for kept in (slot._steer_delivery_ids, slot._steer_send_ids, *_steer_records(slot).values()):
        kept.pop(steer_msg, None)
    slot._steer_act_now.discard(steer_msg)
    slot._steer_possibly_delivered.discard(steer_msg)


def _requeue_unconsumed_steers(state: "DashboardState", slot: "_ChatSlot") -> None:
    """Degrade unconsumed mid-turn steers into ordinary queue cards.

    The first step of :func:`_hand_off_queue`, so it runs once on every turn
    exit. A steer that kiro-cli never confirmed via ``steering_consumed`` died
    with the turn (stall-cancel, soft STOP, error, or a steer racing the
    turn's natural end); without this it would vanish silently.

    Requeues at the HEAD of the slot queue — steers were meant to be injected
    before any queued item ran — preserving their relative order (automation's
    steer goes behind the continue of a turn that was cut before it read the steer), and
    broadcasts a ``queue_push`` per message so open clients render the card.
    The card is visible and individually cancellable: a user whose STOP meant
    "discard" dismisses it with one click; nothing is ever silently lost.
    A hard kill never reaches here with pending steers (the force-stop
    handler clears ``_pending_steers`` alongside ``_queue``).

    A steer the person is taking back is settled first
    (``steer_retract.on_turn_ending``): an Unsend or an Edit never reached the
    turn, so it is not requeued, and a Queue instead is left to this requeue.
    """
    from kiro_crew.dashboard import steer_retract

    steer_retract.on_turn_ending(state, slot)
    if not slot._pending_steers:
        return
    from kiro_crew.dashboard import deferred_steer, responsive_chat

    requeued = slot._pending_steers[:]
    slot._pending_steers.clear()
    for steer_msg in reversed(requeued):
        if steer_msg in slot._deferred_steer_delivered.values():
            # A held peer steer marked delivered before its injection
            # (``dashboard.deferred_steer``): the harness may have acted on it, so it
            # is not queued back -- it never runs a second time. Its sender is told
            # it may not have run, its receipt reads "unconfirmed", and its per-text
            # records are released with it.
            _tell_sender_unconfirmed(state, slot, steer_msg)
            _release_delivered_peer_steer(slot, steer_msg)
            continue
        # An injected held steer that is not marked runs from the queue: its receipt
        # says so.
        deferred_steer.restamp(slot, steer_msg, deferred_steer.QUEUED)
        # The turn is over and never confirmed this steer, so the row persisted at
        # write time is now WRONG if it still reads as a successful injection.
        # Correct it before the queue card goes out, so the transcript and the card
        # tell the same story: this message did not redirect that turn, it runs as
        # its own. Done for every requeued entry, including the ones whose
        # delivery id below is still live -- the row is the user-facing claim and it
        # has to be corrected either way.
        # `requeued` is passed as the live-steer list because `_pending_steers` was
        # cleared above: the resolver needs to know how many steers in THIS batch
        # share the sanitized content before it trusts the newest matching row.
        _row_mid = _mark_steer_row_state(state, slot, steer_msg, STEER_STATE_REQUEUED, requeued)
        # Raw-at-rest by design: slot._queue is a DELIVERY payload (the drained
        # entry becomes the next turn's LLM input), matching every other queue
        # producer (queue_append in chat_handlers / messaging). The dashboard
        # egresses go through `queued_text_for_display`: the session's own
        # human's text is shown as typed, like an ordinary send's row, and every
        # other origin is display-redacted. Sanitizing at insert would corrupt the
        # delivered message relative to the normal queue path.
        #
        # Carry the delivery id the steer registered under. The drain unions every
        # consumed entry's meta onto the row it writes, so this reaches the row even
        # when several queued items are merged into one — which is the only way the
        # steer's caller can tell "already persisted by the drain" from "consumed by
        # the turn" after both bookkeeping lists have emptied.
        #
        # Stamp the containment snapshot too: a requeued steer is plain
        # user speech re-entering the queue, and this requeue is the last moment
        # its admission is re-affirmed — a link appearing between here and the
        # drain must drop it like any other queued prompt, while a session that
        # was ALREADY channel-born keeps its steers.
        #
        # The snapshot comes from the SEND's gate, never from reading the slot here:
        # this requeue runs in the teardown, past the steer RPC's suspension, so a
        # slot read would fold a mirror linked during that suspension into the
        # baseline and the drain would then read the widened audience as admitted.
        # `steer_into_running_turn` requires the stamp from every caller, so the
        # absent case is a steer registered by code that predates it; that entry
        # carries NO containment key and the drain checks it against every currently
        # held constraint, which is the documented fail-closed floor.
        _recorded = getattr(slot, "_steer_admissions", {}).pop(steer_msg, None)
        _meta: dict = dict(_recorded) if _recorded else {}
        _did = getattr(slot, "_steer_delivery_ids", {}).pop(steer_msg, "")
        if _did:
            _meta["steer_delivery_id"] = _did
        # Carry the client's `sendId` the same way, for the same reason one step
        # further on. The drain unions this meta onto the row it writes, so
        # this is what gives a REQUEUED steer's row the `meta.sendId` an ACCEPTED
        # steer's row already gets from `steer_into_running_turn` -- without it the
        # row is id-less, `mergePreservedThinking` has no id to resolve the
        # optimistic bubble against, and the pre-steer thinking chip strands at the
        # tail until a reload. Popped in lockstep with the delivery id above so the
        # two maps never disagree about what is still in flight. Additive: a steer
        # whose POST carried no id stores nothing here and its entry meta keeps the
        # exact prior shape.
        _sid = getattr(slot, "_steer_send_ids", {}).pop(steer_msg, "")
        if _sid:
            _meta["sendId"] = _sid
        _meta.update(getattr(slot, "_steer_attachment_meta", {}).pop(steer_msg, {}))
        # A cron's unread steer goes back as the cron notification it would have
        # been without `steer`, so every reader of a cron card applies to it. Its
        # mark stays: the admission sweep re-checks it against its send's audience.
        _kind = CRON_NOTIFICATION_KIND if _meta.get(WIRE_AUTOMATION_META_KEY) else ""
        # The composer's human asked this to act now; the turn ended before taking
        # it. The mark lets the sub-agent hold release it rather than park it
        # behind a wave its sender chose not to wait for.
        _act_now: set[str] = getattr(slot, "_steer_act_now", set())
        if steer_msg in _act_now:
            _act_now.discard(steer_msg)
            _meta[COMPOSER_SEND_META] = True
        # An automation steer (a work-ledger wake) keeps its origin on the entry,
        # so the drain writes it as a nudge row, alone, and never merges it into
        # the person's own queued text. Its loop wake leaves the meta, which is
        # persisted and becomes the row's `meta.nudge`, for the entry's
        # process-local `_RECOVERED_WAKE_KEY` below.
        _nudge = getattr(slot, "_steer_automation", {}).pop(steer_msg, None)
        _wake = _steered_wake(_nudge)
        # A steered resource wake requeues as the queued resource wake it would
        # have been (``session_deliver._queue_entry``): its kind names the
        # `resource` actor, and its identity lets an unsubscribe drop it.
        _resource = (_nudge or {}).get(RESOURCE_STEER_IDENTITY)
        if isinstance(_resource, dict):
            _kind, _nudge = RESOURCE_WAKE_KIND, None
            _meta.update(_resource)
        if _nudge is not None:
            _meta[AUTOMATION_STEER_META] = {k: v for k, v in _nudge.items() if k != WAKE_GENERATION}
            # Automation wake text is context, not the owner's words, on its own turn too.
            _meta[TEXT_INJECTED_META_KEY] = True
        # The text already has a row: the RPC accepted it, the persisting tail
        # wrote it, and the patch above just marked it `requeued` ("runs as its
        # own message"). Name that row on the entry so the drain, after it appends
        # this turn's own row, marks the old one `superseded` and the client stops
        # drawing it. Without this the user sees their message twice. "" means no
        # row was patched (the steer was requeued before any row existed), and then
        # the drain only appends.
        if _row_mid:
            _meta[REQUEUED_STEER_ROW_MID_META] = _row_mid
        # The decision receipt rides the entry for the same reason the two ids do:
        # the drain unions a consumed entry's meta onto the row it writes, so this is
        # the only writer a requeued steer has. Both outcomes a `message.steer`
        # decision can CHOOSE already stamp it -- the steer path on its persisted row,
        # `queue_for_next_turn` on its entry -- and this is the third path, the race
        # where the turn ended while the RPC was suspended. Popped in lockstep with the
        # maps above. Additive: a manual steer recorded nothing and its entry meta
        # keeps the exact prior shape.
        _strip = getattr(slot, "_steer_decision_strips", {}).pop(steer_msg, None)
        if _strip:
            _meta["decisions_strip"] = _strip
        # Provenance is REPORTED by the steer's caller, not derived from the slot.
        # `steer_into_running_turn`'s callers differ on exactly this point: the
        # api_chat composer branch, whose text its session's own human typed, and
        # `session_send`, whose text a peer sent (a channel conversation resumed
        # into the session reports as the composer does -- its owner gate makes the
        # author the session's own human). The slot cannot tell them apart, and the
        # difference is the whole point of the flag:
        # `directive_user_origin` exempts the entry from the drain's LINKED drop
        # because "the author typed into the session's own surface", which is true
        # of the composer and false of a peer. Deriving it would hand a peer the
        # human's exemption, so a link appearing while the steer RPC was suspended
        # would let the peer's text run and mirror to an audience
        # `authorize_target` refuses outright.
        #
        # Absent means NOT the session's own human: an unrecorded steer fails closed
        # into the ordinary drop rather than inheriting the exemption. An app slot's
        # steers stay unexempted as before.
        _origin = bool(getattr(slot, "_steer_user_origin", {}).pop(steer_msg, False))
        _requeue_user_origin = _origin and not bool(getattr(slot, "_app", ""))
        # The channel mark rides the same way, from its own lockstep map: a
        # requeued steer runs as its own turn, so a channel human's text keeps the
        # narrower channel authority a queued channel message carries. Absent means
        # not through a channel.
        _channel = bool(getattr(slot, "_steer_channel_origin", {}).pop(steer_msg, False))
        # The owner mark rides the same way, from its own lockstep map: the
        # requeued steer's turn may read a peer crew's sessions only if the
        # owner sent it. Absent means not the owner.
        _owner = bool(getattr(slot, "_steer_owner_origin", {}).pop(steer_msg, False))
        # A teammate's mark too, as who sent it: the requeued turn holds the owner's
        # turn rights in a session while they are admitted. Absent means not a teammate.
        _teammate = merge_senders(getattr(slot, "_steer_teammate_origin", {}).pop(steer_msg, ()))
        if _channel:
            # A channel steer that re-enters the queue runs as its own turn, so it
            # takes the mark the hand-off's queued entry carries: the text is the
            # sender's words, never a dashboard command to run on drain.
            _meta[COMMANDS_OFF_META_KEY] = True
        # A teammate's words in a session are the owner's (``is_teammate_session``).
        _rights = _owner or (bool(_teammate) and is_teammate_session(slot))
        # The creator's own steer that alone ended the turn's chat mode keeps its proof.
        from kiro_crew.dashboard import approve_for_me_lineage

        _proved = approve_for_me_lineage.steer_proved(slot, _meta.get(LIVE_SENDER_KEY, ""))
        if another_persons(_origin, _owner, _channel, _rights) or (
            not _rights and getattr(slot, "_turn_foreign_steered", False) is True and not _proved
        ):
            # Another person's words take no chat mode as their own turn either: a dashboard
            # user's, or, in a turn such words reached, any text that is not the owner's.
            _meta[OUTSIDE_TEXT_META_KEY] = True
        _maybe_delivered: set[str] = getattr(slot, "_steer_possibly_delivered", set())
        # An RPC still in flight counts too: its frame may already be in the
        # pipe, and its verdict lands after this entry may have drained.
        if steer_msg in _maybe_delivered or steer_msg in getattr(
            slot, "_steer_rpc_in_flight", set()
        ):
            _maybe_delivered.discard(steer_msg)
            _meta[STEER_POSSIBLY_DELIVERED_META] = True
        responsive_meta = responsive_chat.turn_state(slot).steer_entries.get(steer_msg)
        if responsive_meta is not None:
            _meta.update(responsive_meta)
            _requeue_user_origin = True
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

        if _meta.get(CARD_ORIGIN_META_KEY) is True:
            # A decision card's answer runs as its own turn as it does sent idle: a
            # card's turn, with neither the person's nor the owner's directive mark.
            _requeue_user_origin = False
        # When it was sent rides the entry, not its meta (``dequeue_waiting_run``).
        _sent = _meta.pop(responsive_chat.SENT_KEY, None)
        # So does the verified creator that sent it, which must never reach the file.
        _live_sender = _meta.pop(LIVE_SENDER_KEY, "")
        # A channel hand-off's admission names the channels admission judges the
        # text by (``channel_handoff``). They belong on the entry, not its meta,
        # which the drain unions onto the row, and are on it when it joins the queue.
        _source_channels = source_channels_of(_meta)
        _meta.pop(SOURCE_CHANNELS_KEY, None)
        _channels: dict[str, Any] = (
            {"source_channels": _source_channels} if _source_channels else {}
        )
        # Automation's steer (a wake, or a cron's or a resource's, which carry a kind)
        # runs behind the continue of the turn that was cut before it read the steer.
        # In front, its turn would finish the cut work and leave the continue nothing.
        _index = 0
        if _kind or _nudge is not None:
            for _at, _item in enumerate(slot._queue):
                if has_recovery_provenance(_item, RecoveryProvenance.TRANSIENT_RETRY):
                    _index = _at + 1
                    break
        qid = slot.queue_insert(
            _index,
            steer_msg,
            kind=_kind,
            meta=_meta,
            directive_user_origin=_requeue_user_origin,
            directive_channel_origin=_channel,
            directive_owner_origin=_owner and _requeue_user_origin,
            directive_teammate_origin=_teammate if _requeue_user_origin else (),
            **_channels,
        )
        stamp_live_sender(slot, qid, _live_sender)
        if _wake is not None:
            # The turn this entry drains into carries the loop's wake, so its fault
            # is charged to that loop; not a durable queue key, so never persisted.
            next(item for item in slot._queue if item["id"] == qid)[_RECOVERED_WAKE_KEY] = _wake
        from kiro_crew.dashboard.chat_handlers import crew_steer_requeued

        # A person's unread steer into a crew member is recorded when the drain
        # delivers this entry, never if the person cancels it first.
        crew_steer_requeued(
            slot, steer_msg, next((item for item in slot._queue if item.get("id") == qid), None)
        )
        if responsive_chat.forget_steer(slot, steer_msg):
            entry = next(item for item in slot._queue if item["id"] == qid)
            entry[responsive_chat.RESPONSIVE_KEY] = True
            entry[responsive_chat.SENT_KEY] = _sent
            entry["_responsive_protected"] = True
            responsive_chat.remember_row(
                slot,
                entry,
                next(
                    (
                        row
                        for row in reversed(slot.messages)
                        if (row.get("meta") or {}).get("steer_delivery_id")
                        == _meta.get("steer_delivery_id")
                    ),
                    None,
                ),
            )
        try:
            _push: dict = {
                "slot": slot.key,
                # As typed only for the session's own human -- the rule the queue view
                # applies to the entry (``queue_entry_is_user_origin``), which reads
                # the channel stamp too.
                "content": queued_text_for_display(
                    steer_msg, user_origin=_requeue_user_origin and not _channel
                ),
                "ts": datetime.now(timezone.utc).isoformat(),
                "queue_id": qid,
            }
            # The requeued steer's attachment lists and quote were folded into
            # `_meta` above; the card drawn from this frame is what a cancel
            # restores, and a frame without the quote would show the raw
            # blockquote as text until a reload.
            from kiro_crew.dashboard.decision_card_face import frame_card_meta

            _push_meta: dict[str, object] = {
                **attachment_meta(_meta),
                # Same rule the entry's text follows (`queue_entry_is_user_origin`):
                # the human's own words stay as typed, anyone else's are redacted.
                **quote_meta(_meta, user_origin=_requeue_user_origin and not _channel),
                **knowledge_meta(_meta),
                **queue_author_meta(_meta),
                **frame_card_meta(_meta),
            }
            from kiro_crew.dashboard.chat_delivery import normalize_send_id

            _push_send_id = normalize_send_id(_meta.get("sendId"))
            if _push_send_id:
                _push_meta["sendId"] = _push_send_id
            # Says this card is a requeued steer, so the client's drain of THIS
            # card (matched by `queue_id`) can tie its row to the steer row. A
            # card only: the entry and the row it drains into never carry it.
            _push_meta["requeuedSteer"] = True
            if _kind:
                _push_meta["kind"] = _kind
            if _nudge is not None:
                # Automation text: a crewmate chat must not draw its card as the
                # person's own bubble (`queue_entry_view` tags a listed entry alike).
                _push_meta[AUTOMATION_STEER_WIRE_KEY] = True
            _push["meta"] = _push_meta
            from kiro_crew.dashboard import responsive_chat as _rc

            _rc.mark_written_on_push(slot, qid, _push)
            state.broadcast_ws("queue_push", _push)
        except Exception:
            # Broadcast is best-effort — the message is already safely in the
            # queue; clients reconcile from slot detail on next fetch.
            logger.warning(
                "queue_push broadcast failed for requeued steer (slot %s)",
                slot.key,
                exc_info=True,
            )
    if slot._answers_kept:
        from kiro_crew.dashboard.decision_cards_kept import queue_changed

        queue_changed(state, slot)  # these go before what waited already
    logger.info(
        "Requeued %d unconsumed steer(s) for slot %s (turn ended before consumption)",
        len(requeued),
        slot.key,
    )


def put_back_consumed_steers(state: "DashboardState", slot: "_ChatSlot", taken: list) -> None:
    """Queue again, as unread ones, the steers a turn had *taken* whose retry is dropped. One
    at a time, newest first: their records are kept by text, and two can be alike."""
    _requeue_unconsumed_steers(state, slot)  # the ones sent after them
    for text, sent, act_now in reversed(taken):
        for name, value in sent.items():
            _steer_records(slot)[name][text] = value
        slot._steer_act_now |= act_now
        if row := find_written_steer_row(slot, text, [text], STEER_STATE_CONSUMED):
            row["meta"] = {**row["meta"], "steerState": STEER_STATE_WRITTEN}
        slot._pending_steers.append(text)
        _requeue_unconsumed_steers(state, slot)


def _queue_entry_is_orchestration(item: dict) -> bool:
    """True when a queue entry is runner/system orchestration, not user speech.

    Used only by the promise-only guards (via `_has_user_queued_followup`) to
    decide "did the USER intervene". A background cron notification or sub-agent
    completion queued mid-turn is orchestration, not a user "don't do that", so it
    must NOT block or purge a pending recovery.

    Classification is PURELY STRUCTURAL — the `kind` tag stamped at enqueue, never
    the message text. `is_system_injection_item` covers the three orchestration
    kinds (`CRON_NOTIFICATION_KIND`, `SUBAGENT_COMPLETION_KIND`,
    `SYNTHETIC_RECOVERY_KIND`); `is_synthetic_payload_item` additionally covers a
    recovery entry that replays runner-authored text. There is deliberately NO
    content match: a `CRON_NOTIFY_RE.match` / prefix test is prefix-anchored and
    therefore spoofable — a user could queue
    `[Cron notification from "x"]\ndon't delete it` during a promise-only turn and
    have their intervention silently ignored while the announced action dispatches
    anyway. A user message carries no enqueue tag, so it correctly counts as a
    user follow-up and aborts the pending recovery; real cron / sub-agent events
    are tagged at their injection sites and stay excluded."""
    return is_synthetic_payload_item(item) or is_system_injection_item(item)


#: Which turn actor an enqueue-time queue ``kind`` names. The tag is stamped by
#: the producer at ``queue_append`` and is not derivable from the entry's text,
#: which is the point: the banners these two injections wrap their text in
#: (``CRON_NOTIFY_PREFIX``, ``SUBAGENT_COMPLETION_PREFIXES``) are strings a user
#: can type, and attributing a turn in the session's log is a claim a reader
#: takes as fact. Same source, same reason as ``is_system_injection_item``.
#:
#: ``SYNTHETIC_RECOVERY_KIND`` is deliberately absent: a recovery's actor is
#: whoever caused the ORIGINAL turn, which no kind can name, so it travels in the
#: entry's meta instead (:data:`TURN_ACTOR_META_KEY`).
_QUEUE_KIND_ACTORS: dict[str, str] = {
    CRON_NOTIFICATION_KIND: "cron",
    SUBAGENT_COMPLETION_KIND: "subagent",
    MCP_APP_MESSAGE_KIND: "app",
    RESOURCE_WAKE_KIND: "resource",
    # Work an outside program started, as a resource wake is.
    WEBHOOK_MESSAGE_KIND: "resource",
    # A re-routed automation or person-only refusal is the runtime talking, so
    # the turn it rides is attributed to the autonudge actor, never the person.
    AUTOMATION_NOTICE_KIND: "autonudge",
    # A sub-agent health notice is the runtime talking too: the crew log and the
    # turn's sound read it as automation, and no person-only path runs for it.
    SUBAGENT_HEALTH_PROMPT_KIND: "autonudge",
}


def _actor_for_queue_items(items: "list[dict]") -> str:
    """The turn actor the consumed queue entries name, or ``""`` for none.

    First mapped kind or requeued automation steer wins, then a stamped actor. A
    merge run never mixes them -- it stops AT a system injection or an automation
    steer (``_dequeue_next_message``), so a merged batch is either all plain user
    messages or one such entry alone.
    """
    for item in items:
        actor = _QUEUE_KIND_ACTORS.get(item.get("kind", ""))
        if actor:
            return actor
        # A work-ledger wake the running turn never took is the loop's own wake,
        # as its unsteered fire is. An edit drops the mark, so edited words stay the editor's.
        if isinstance((item.get("meta") or {}).get(AUTOMATION_STEER_META), dict):
            return "autonudge"
    for item in items:
        stamped = _stamped_turn_actor(item)
        if isinstance(stamped, str) and stamped in crew_log_emit.ACTORS:
            return stamped
    return ""


def _has_user_queued_followup(slot: "_ChatSlot") -> bool:
    """True when the slot queue holds a USER-authored follow-up message.

    The promise-only guards use this to decide "did the USER intervene". Every
    entry that is runner/system orchestration (`_queue_entry_is_orchestration`) is
    excluded; anything left is user speech, which must block or purge a pending
    recovery so the user's intent wins.

    A restored card the user has not sent is excluded too: no drain runs it, so
    it is not a follow-up that takes over from a retry, continuation or replay.
    Counting it would switch those off for as long as the card waits. A restored
    card the user chose to run counts like any other entry."""
    return any(
        not _queue_entry_is_orchestration(q)
        and not (q.get(RESTORED_QUEUE_KEY) and not q.get(RESTORED_SEND_CHOSEN_KEY))
        for q in getattr(slot, "_queue", [])
    )


def _drop_stale_admissions(
    state: DashboardState, slot: _ChatSlot, *, selected_id: str | None = None
) -> None:
    """Drop queued entries whose admission-time containment has lapsed.

    A restored card the user has not sent is left out: no drain runs it, and
    the restore path strips its containment snapshot, so judging it here would
    delete a card the user is meant to send, edit or delete. It is judged when
    the user sends it: a card marked chosen, or the one ``selected_id`` names.

    Authorization is decided when a prompt is ADMITTED (`authorize_target` for
    `session_send`, the authenticated composer for a human typing into a busy
    session), but delivery happens later, at this drain — and the target-side
    containment those decisions rest on can change in between: a target
    authorized while unlinked can be given a channel or mirror link before its
    queue drains, and the queued prompt would then execute and republish to an
    audience its admission never contemplated.

    Producers of plain (user-speech) entries stamp the containment snapshot at
    enqueue (`session_control.containment_meta`); this sweep recomputes the same
    constraints and drops any entry for which a constraint holds NOW that did
    not hold at admission — including a WORKSPACE change, which swaps the
    memory/lessons/project context under a waiting prompt. An unmarked plain
    entry fails closed against the boolean constraint set, so an untagged
    producer can never ride a queued prompt past a boundary the tagged paths
    respect.

    Entries carrying `_directive_user_origin` (authenticated-human provenance)
    are exempt from the LINKED constraint only: the author typed into the
    session's own surface and linking it is that owner's deliberate act, so
    composer input into a just-linked session is designed behaviour. A NEW
    outbound mirror still drops them — the author does not control mirror
    links — as do all other constraints (see
    `session_control.newly_held_constraints`).

    Structural exemption is narrow: cron notifications and sub-agent
    completions only (`CRON_NOTIFICATION_KIND` / `SUBAGENT_COMPLETION_KIND`) —
    runner machinery minted fresh by trusted internal producers, which
    channel-born sessions receive by design. Synthetic-recovery entries are
    NOT exempt: a recovery replays externally admitted content verbatim, so it
    is re-validated like any plain entry against the admission stamp its
    requeue recorded (`_queue_recovery`), failing closed when unmarked.

    Runs at the top of the drain with no suspension point between the snapshot
    and the dequeue (everything below is synchronous on the event loop), so the
    decision cannot go stale before the surviving entry becomes a turn. A drop
    is never silent: the queue card is retracted, a visible notice naming the
    changed constraint lands in the transcript, and the drop is written to the
    SEL. For an entry with a Shared Crew work record, that waits until the queue is
    saved without it (`queue_removal`), so a crash cannot bring back a message
    already announced as dropped; the entry itself is off the queue when this returns.

    A CROSS-SESSION delivery is reported in both directions. The entry carries
    the sending session as a slot key plus that slot's tab identity
    (`session_control.send_origin_meta`, stamped at admission beside the
    containment snapshot), so the sender gets its own notice naming
    the target and the changed constraint
    (`session_control.notify_send_origin_dropped`) and the SEL row names it as
    the drop's origin. Without that the sender's last word on the message is the
    `started: False` receipt it got when the target queued it, and the outcome it
    most needs — the message will never run — would reach only the target's
    transcript. A human-typed entry carries no stamp and is unaffected.
    """
    if not slot._queue:
        return
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard import session_control as _sc
    from kiro_crew.dashboard.queue_removal import save_removal, when_removal_known

    now = _sc.containment_snapshot(state, slot, on_probe_failure=True)
    _mirror_unverified = bool(now.get("mirror_unverified"))
    doomed: list[tuple[dict, list[str]]] = []
    for q in slot._queue:
        # Exempt ONLY cron notifications and sub-agent completions: both are
        # minted fresh by trusted internal producers for THIS slot's own turn
        # lifecycle, and channel-born sessions receive them by design. A
        # synthetic-recovery entry is deliberately NOT exempt — it replays
        # externally admitted content verbatim under a fresh queue id, so an
        # exemption would let the retry ride past a link that appeared during
        # the recovery window. Every recovery producer stamps admission context
        # at requeue (`_queue_recovery`, the manual continue), so a recovery in
        # a channel-born session still drains: its stamp records linked=True.
        # A cron's requeued unread steer is not fresh: it was admitted under the
        # audience recorded when it was sent, so it is re-checked like a plain entry.
        if q.get("kind") in (CRON_NOTIFICATION_KIND, SUBAGENT_COMPLETION_KIND) and not (
            (q.get("meta") or {}).get(WIRE_AUTOMATION_META_KEY)
        ):
            continue
        if (
            q.get(RESTORED_QUEUE_KEY)
            and not q.get(RESTORED_SEND_CHOSEN_KEY)
            and (selected_id is None or q.get("id") != selected_id)
        ):
            continue
        changed = _sc.newly_held_constraints(
            now,
            q.get("meta"),
            directive_user_origin=q.get("_directive_user_origin") is True,
        )
        if changed:
            doomed.append((q, changed))
    if doomed:
        from kiro_crew.dashboard import decision_cards_busy

        decision_cards_busy.reopen_discarded(state, [q.get("meta") for q, _ in doomed])
    for q, changed in doomed:
        slot.queue_remove_by_id(q["id"])
        _remove_queued_by_id(slot.messages, q["id"])
        removal = save_removal(state, slot, [q])
        # Announced once the save is known, which is now when none is needed.
        when_removal_known(
            removal,
            partial(
                _publish_admission_drop,
                state,
                slot,
                q,
                changed,
                mirror_unverified=_mirror_unverified,
                waited=removal is not None,
            ),
        )


def _publish_admission_drop(
    state: DashboardState,
    slot: _ChatSlot,
    q: dict,
    changed: list[str],
    saved: bool,
    *,
    mirror_unverified: bool,
    waited: bool,
) -> None:
    """Announce that :func:`_drop_stale_admissions` dropped *q*, already off the queue.

    *saved* is False when a crash can still bring the entry back, and the chat is
    told so. *waited* says this runs after the sweep returned: the chat may have
    closed or been replaced by then, and such a chat gets no row.
    """
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard import session_control as _sc
    from kiro_crew.dashboard.chat_slack import slot_is_live
    from kiro_crew.dashboard.queue_removal import tell_unsaved_removal

    # The broadcast is unconditional: the frontend's queue card was created
    # by the producer's queue_push, not by a transcript placeholder row, so
    # gating retraction on the (rare) placeholder existing would leave a
    # card on screen for a message the server discarded.
    state.broadcast_ws("queue_pop", {"slot": slot.key, "content": "", "queue_id": q["id"]})
    _change = _sc.describe_containment_change(changed, mirror_unverified=mirror_unverified)
    # Another session's message, or a channel conversation's, has a sender
    # who is told on its own transcript or in its channel (below), so the
    # notice here offers no resend step; a message typed in this chat keeps it.
    _from_session = (
        _sc.send_origin_slot(q.get("meta")) not in ("", slot.key)
        or _sc.channel_recipient_of(q.get("meta")) is not None
    )
    if not waited or slot_is_live(state, slot):
        slot.append(
            "notice",
            f"⚠️ Queued message dropped: {_change} after it was queued, so the "
            "authorization that admitted it no longer holds.",
            "msg msg-info",
            meta=gn.gateway_notice_meta(
                gn.GATEWAY_NOTICE_QUEUED_MESSAGE_DROPPED,
                change=_change,
                **({"from_session": 1} if _from_session else {}),
            ),
        )
    if not saved:
        tell_unsaved_removal(state, slot)
    # A cross-session delivery has a SENDER waiting on it, and the notice
    # above is on the target's transcript, which that sender does not read.
    # It was told at admission that the message was queued, so without this
    # the one outcome it most needs — the message will never run — is the one
    # it is never told. Read off the entry's own stamp, which is empty for a
    # human-typed entry and for an entry restored after a restart: the
    # restore path strips the stamp deliberately, because it names a write
    # target and the metadata line is editable, so a delivery that outlives a
    # restart is dropped without a report rather than reported to whoever an
    # edited stamp named.
    #
    # The stamp's TAB identity rides along so the notice can only reach the
    # slot object that sent the message. Named slot keys are reused, and the
    # notifier refuses a key whose current occupant is a different tab.
    _meta = q.get("meta")
    _origin = _sc.send_origin_slot(_meta)
    _sc.notify_send_origin_dropped(
        state,
        origin=_origin,
        origin_tab=_sc.send_origin_tab(_meta),
        target_slot=slot,
        text=q.get("content") or "",
        constraints=changed,
        mirror_unverified=mirror_unverified,
    )
    # A message a CHANNEL conversation queued here (a resumed dashboard
    # session's Discord DM) has the same reader problem one step further
    # out: it was told "queued" in the channel and reads neither this
    # transcript nor the SEL. Same stamp discipline -- read off the entry,
    # stripped on restore -- and the notice re-runs the outbound recipient
    # check before anything is sent.
    _sc.notify_channel_recipient_dropped(
        state,
        entry_meta=_meta,
        target_slot=slot,
        text=q.get("content") or "",
        constraints=changed,
        mirror_unverified=mirror_unverified,
    )
    _sc.audit_queued_drop(slot, q["id"], changed, origin=_origin)
    _log = logger.warning if mirror_unverified and "mirrored" in changed else logger.info
    _log(
        "Dropped queued entry %s for slot %s at drain re-validation " "(newly held: %s%s)",
        q["id"],
        slot.key,
        ",".join(changed),
        (
            "; mirror probe FAILED — refusal is fail-closed, not an observed link"
            if mirror_unverified and "mirrored" in changed
            else ""
        ),
    )


def _drop_stale_resource_wakes(state: DashboardState, slot: _ChatSlot) -> None:
    """Drop queued resource wakes that lack an active subscription.

    This runs beside the containment sweep at the drain's synchronous admission
    seam. A surviving wake therefore still belongs to this slot's effective
    session and is not paused when it becomes a turn.
    """
    if not slot._queue:
        return
    from kiro_crew.dashboard.resource_wake_held import subscription_held

    session_key = effective_session_key(slot)
    doomed: list[dict] = []
    for entry in slot._queue:
        if entry.get("kind") != RESOURCE_WAKE_KIND:
            continue
        meta = entry.get("meta")
        subscription_id = meta.get("resourceSubscription") if isinstance(meta, dict) else None
        # Only a subscription known to be held keeps its wake here.
        if subscription_held(session_key, subscription_id, need_loaded=False) is not True:
            doomed.append(entry)
    for entry in doomed:
        # A requeued steer's `nudge` row is the wake's only other copy, and no
        # turn will take it now: retire it with the entry so the client stops
        # drawing a wake that will never run.
        steer_row = _requeued_steer_row(slot, [entry], entry.get("content") or "", "nudge")
        slot.queue_remove_by_id(entry["id"])
        _remove_queued_by_id(slot.messages, entry["id"])
        state.broadcast_ws("queue_pop", {"slot": slot.key, "content": "", "queue_id": entry["id"]})
        if steer_row is not None:
            _retire_superseded_steer_row(state, slot, steer_row, None)
    if doomed:
        logger.info("Dropped %d stale queued resource wake(s) for slot %s", len(doomed), slot.key)


def _drop_stale_health_notices(state: DashboardState, slot: _ChatSlot) -> None:
    """Drop queued sub-agent health notices whose fact has passed.

    A notice says a child of this slot's session is running and, for a stall, silent.
    The child can end or stream again while the entry waits for the slot's lock, so this
    runs beside the resource-wake sweep at the drain's last synchronous point before the
    dequeue: a notice that becomes a turn is still true then, about a run that is still
    this session's child. A person's Stop that landed in that wait holds the tab
    (``stop_report_hold``), and every notice queued there is dropped with it.
    """
    if not any(entry.get("kind") == SUBAGENT_HEALTH_PROMPT_KIND for entry in slot._queue):
        return
    # Imported here: ``stop_report_hold`` imports the chat runner, which imports this.
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.subagent_manager.health_notice import notice_fact_holds

    held = stop_report_hold.holds(slot)
    subs = state.subagents
    session_key = effective_session_key(slot)
    doomed: list[dict] = []
    for entry in slot._queue:
        if entry.get("kind") != SUBAGENT_HEALTH_PROMPT_KIND:
            continue
        meta = entry.get("meta")
        fact = meta.get(SUBAGENT_HEALTH_META) if isinstance(meta, dict) else None
        run_id, reason = (
            (fact.get("id"), fact.get("reason")) if isinstance(fact, dict) else ("", "")
        )
        run = None
        if subs is not None and isinstance(run_id, str) and run_id:
            try:
                run = subs.get(run_id)
            except Exception:
                run = None
        if (
            held
            or run is None
            or not notice_fact_holds(run, reason if isinstance(reason, str) else "")
            or run.parent_session_key != session_key
        ):
            doomed.append(entry)
    for entry in doomed:
        slot.queue_remove_by_id(entry["id"])
        _remove_queued_by_id(slot.messages, entry["id"])
        state.broadcast_ws("queue_pop", {"slot": slot.key, "content": "", "queue_id": entry["id"]})
    if doomed:
        logger.info("Dropped %d stale queued health notice(s) for slot %s", len(doomed), slot.key)


async def _on_steer_dropped(turn: _ChatTurn, event) -> None:
    """kiro-cli dropped the steers it held, unread, on a take-back's clear.

    A copy fanned out to every session on the process names no owner, so it
    settles nothing here.
    """
    if getattr(event, "runtime_global", False):
        return
    from kiro_crew.dashboard import steer_retract

    await steer_retract.on_dropped(turn.state, turn.slot)


async def _on_steer_consumed(turn: _ChatTurn, event) -> None:
    """A steer the session took in mid-turn."""
    _person_steered_turn = turn._person_steered_turn
    _refusal_notices = turn._refusal_notices
    _refusal_notices_settled = turn._refusal_notices_settled
    slot = turn.slot
    state = turn.state
    _steers_before_settle = list(getattr(slot, "_pending_steers", None) or ())
    _user_steers = [s for s in _steers_before_settle if slot._steer_user_origin.get(s)]
    _person_steers_before = person_pending_steers(slot)
    _consumed_wake = _settle_consumed_steers(slot, event.text or "", state)
    if _consumed_wake is not None:
        # This turn took a loop's steered wake, so it carries that loop's cycle: a
        # fault that ends it is charged to the loop. It gains no wake authority. The
        # steer names the slot's live loop at its current generation.
        turn._wake_cycle = _consumed_wake
    # A cron's steer is not a person stepping in: it neither marks the turn as one
    # a person steered nor vetoes a stall or compaction replay of their prompt.
    _had_person_steer = bool(_person_steers_before)
    if _had_person_steer:
        # A person's steer is in this turn (kiro-cli echoes
        # consumption BEFORE the model's reply streams). Whether
        # the quiet end has already applied or comes later, the
        # post-terminal text drop must not eat their answer. Read
        # before the settle, which clears the entry.
        _person_steered_turn = True
        turn._person_steered_turn = _person_steered_turn
    # The provider-budget banner's topic/count signal, read before the settle
    # released the origin records. A consumed steer the session's own human typed
    # extends the user authority the capacity gate and the count check read; a
    # peer's or app's never does. Consumed means what the settle released:
    # registered before, gone after.
    _consumed = [_s for _s in _steers_before_settle if _s not in slot._pending_steers]
    if event.job_notice and turn._terminal_directive_applied:
        turn._held_after_job_notice = []
    if _consumed or (event.text and not event.runtime_global):
        # The text so far answers what came before the steer, whoever sent it: a person,
        # a hook's note, a job's notice. _on_text_chunk cuts it off at the next text,
        # when a person's steer normally has its own row. Text held after a quiet end is
        # old too: it is replayed right after this. An echo that names no steer (no
        # text) or no session cuts nothing.
        if turn._steer_break_owed is None:
            # Only the first one read after the text says what that text is.
            turn._answer_before_notice = event.side_notice
        turn._steer_break_owed = len(turn._echo_held) + len(turn._held_after_terminal)
    turn._user_authority_text, _authority_overflowed = extend_user_authority(
        turn._user_authority_text, (_s for _s in _user_steers if _s in _consumed)
    )
    if _authority_overflowed:
        # The size bound dropped a consumed user steer, so a capacity request or
        # the banner's count it carried is not in the authority. Remember it so
        # the settle's banner classifier fails open instead of demoting an answer.
        turn._user_authority_overflowed = True
    if _refusal_notices:
        # Same echo, same parser as the user-steer ledger: an
        # empty echo is no evidence, and treating it as delivery
        # would drop the fallback continuation and leave the model
        # holding kiro-cli's "User denied tool execution"
        # uncorrected.
        _still_pending = settle_consumed_steers(_refusal_notices, event.text or "")
        _refusal_notices_settled += len(_refusal_notices) - len(_still_pending)
        turn._refusal_notices_settled = _refusal_notices_settled
        _refusal_notices[:] = _still_pending
    if not getattr(event, "runtime_global", False) and not turn._terminal_directive_applied:
        # A sub-agent completion steered into this turn (`completion_steer`): the same
        # echo, the same equality rule. A copy fanned out to every session names no
        # owner, so it settles none, and a turn that already ended quietly drops what
        # it writes next, so its completions keep today's path.
        from kiro_crew.dashboard import completion_steer

        completion_steer.settle(slot, event.text or "")
