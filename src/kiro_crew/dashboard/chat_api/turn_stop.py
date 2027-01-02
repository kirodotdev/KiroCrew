"""Stop and interrupt: ``stop_slot_turn`` with ``POST /api/chat/slots/{slot}/stop``, the
interrupt route, the stop-event card, and the approval rejection a stop runs first.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Collection
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    import time

    from kiro_crew.dashboard.chat_handlers import (
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
        SOUND_AUTOMATION_META_KEY,
        DashboardState,
        _app_cancel_denied,
        _ChatSlot,
        _history_key_for,
        _mark_permission_resolved,
        _orphan_in_current_turn,
        _slot_replaced_while_queued,
        _start_next_queued_turn,
        _unblock_pending_waits,
        clear_run_now_choice,
        compaction_in_flight,
        crew_steer_discarded,
        deny_app_slot_access,
        effective_session_key,
        logger,
        read_bounded_json,
        relay_archive_refusal,
        sel,
        signout_hold_active,
        slot_not_found,
        stop_declined_armed,
        teardown_hold_active,
    )


def _reject_pending_approvals(
    slot: _ChatSlot, *, open_cards_only: bool = False, keep_open_cards: bool = False
) -> None:
    """Reject all pending approval futures so the chat runner unblocks.

    When a stop/interrupt is triggered while the agent is waiting for tool
    approval, the chat runner is suspended on the approval future. Without
    resolving it, the stream generator stays paused, _turn_done never fires,
    and the cooperative cancel times out — forcing a hard kill.

    Resolving the future is not enough on its own: the ``permission`` message
    the UI renders the approval bar from must ALSO be marked resolved.
    Otherwise the future is gone while the message still reads pending, so the
    bar survives a history reload and every button on it answers
    ``404 no pending approval`` — an approval card the user cannot action.

    *open_cards_only* is for a Stop with no turn of the slot's own to end: it rejects just
    the cards an earlier turn went on from (``deferred_approvals``).

    *keep_open_cards* is for a session that is replaced while the conversation goes on: it
    rejects what a turn waits on, and leaves those cards and the late answers alone.
    """
    from kiro_crew.dashboard.deferred_approvals import drop_late_answers, is_deferred

    if not keep_open_cards:
        drop_late_answers(slot)
    for aid, fut in list(slot._approval_futures.items()):
        skipped = keep_open_cards if is_deferred(slot, aid, fut) else open_cards_only
        if not fut.done() and not skipped:
            # Mark BEFORE resolving. Resolving can wake the runner immediately,
            # and the runner reads this set where it records who decided; marking
            # after would race its own reader. The provenance is already known
            # here -- the SEL line below calls it ``rejected_on_stop`` -- and the
            # resolved value stays a plain "rejected" so no caller of this future
            # has to learn a new one.
            slot._approval_stopped.add(aid)
            _settle_approval_rejected(slot, aid, fut, "rejected_on_stop")


def _settle_approval_rejected(
    slot: _ChatSlot, aid: str, fut: asyncio.Future[str], outcome: str, *, result: str = "rejected"
) -> None:
    """Reject the pending approval *aid*, mark its card resolved and audit *outcome*.

    *result* is what the future resolves to: ``rejected``, or ``rejected_once`` for a
    rejection the runner must not carry to the rest of the tool batch.
    """
    fut.set_result(result)
    if _mark_permission_resolved(slot.messages, aid, "rejected"):
        slot._dirty = True
    sel().log_tool_invocation(
        session_key=effective_session_key(slot),
        agent=getattr(slot, "agent", "") or "kirocrew",
        source="dashboard",
        tool_name=f"approval_reject:{aid}",
        tool_kind="permission",
        outcome=outcome,
    )


def _resolve_stop_event(slot: _ChatSlot, outcome: str) -> None:
    """Update the in-flight stop_event message in place with final state."""
    stop_id = slot._stop_event_id
    logger.debug("_resolve_stop_event: outcome=%s stop_id=%r", outcome, stop_id)
    if not stop_id:
        return
    now_ts = datetime.now(tz=timezone.utc).isoformat()
    if outcome == "soft":
        final_state = "stopped"
    elif outcome == "compacting":
        # Nothing was stopped: the session's own /compact turn held it and a
        # cooperative Stop was declined. The card becomes the notice,
        # so the row the press opened tells the user what happened to it.
        final_state = "stop_declined_compacting"
    elif slot._stop_escalated_card_id == stop_id:
        # The user pressed Stop again to get this hard kill, so it did not fail.
        # Keyed on the card, not on which callback fires: the first press's own
        # timeout callback can settle this card before the forced one does.
        final_state = "force_stopped"
    else:
        final_state = "stop_failed_reset"
    found = False
    for msg in reversed(slot.messages):
        cls_val = msg.get("cls", "")
        if not cls_val:
            continue
        try:
            cls_data = json.loads(cls_val) if isinstance(cls_val, str) else None
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(cls_data, dict) or cls_data.get("kind") != "stop_event":
            continue
        if cls_data.get("id") != stop_id:
            continue
        cls_data["state"] = final_state
        cls_data["outcome"] = outcome
        cls_data["ts_end"] = now_ts
        serialized = json.dumps(cls_data)
        msg["cls"] = serialized
        msg["content"] = serialized
        slot.invalidate_source_links()
        slot._dirty = True
        found = True
        # Re-broadcast updated stop_event so frontend StopEventCard
        # transitions from "stopping" to its settled state.
        on_msg = getattr(slot, "_on_message", None)
        if on_msg:
            try:
                on_msg(slot.key, msg)
            except Exception:
                logger.debug("stop_event re-broadcast failed", exc_info=True)
        break
    if not found:
        logger.debug("_resolve_stop_event: no matching message for stop_id=%s", stop_id)
    slot._stop_event_id = None


def _rearm_stop_event(slot: _ChatSlot, stop_data: dict[str, Any]) -> bool:
    """Reset an orphaned stop card back to "stopping" in place, same id.

    A new press that finds an orphan must not sweep it and append a fresh row:
    the pane upserts stop cards by ``meta.id``, so the settled old row plus the
    new row render as TWO "[Stopped]" chips for one press. Re-arming
    the existing row keeps the id — and therefore the chip — stable, the same
    reuse the escalation path performs via ``slot._stop_escalated_card_id``.

    Returns False when no row carries the id (e.g. the window was trimmed), in
    which case the caller appends the press's one card instead.
    """
    stop_id = stop_data["id"]
    serialized = json.dumps(stop_data)
    for msg in reversed(slot.messages):
        cls_val = msg.get("cls", "")
        if not cls_val:
            continue
        try:
            cls_data = json.loads(cls_val) if isinstance(cls_val, str) else None
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(cls_data, dict) or cls_data.get("kind") != "stop_event":
            continue
        if cls_data.get("id") != stop_id:
            continue
        msg["cls"] = serialized
        msg["content"] = serialized
        slot.invalidate_source_links()
        slot._dirty = True
        # Re-broadcast so connected panes transition the existing chip back to
        # "stopping" — the same channel _resolve_stop_event settles it on.
        on_msg = getattr(slot, "_on_message", None)
        if on_msg:
            try:
                on_msg(slot.key, msg)
            except Exception:
                logger.debug("stop_event re-arm re-broadcast failed", exc_info=True)
        return True
    logger.debug("_rearm_stop_event: no matching message for stop_id=%s", stop_id)
    return False


def _open_stop_event_card(slot: _ChatSlot, state_label: str) -> str:
    """Open this press's ONE stop card and return its id.

    An orphaned card from a prior attempt is REUSED, not swept. The old
    "defensive stale-card sweep" resolved the orphan AND appended a fresh row,
    so one press put two ``stop_event`` rows on the wire and the pane — which
    upserts by ``meta.id`` — renders two "[Stopped]" chips. Re-arming
    the existing row in place keeps the single-card-per-press invariant the
    peer-bound branch of ``stop_slot_turn`` documents, mirroring the
    escalation path's reuse of the open card rather than minting a second one.

    One helper for both cancel routes (``stop_slot_turn`` and
    ``api_chat_slot_interrupt``) so the reuse rule cannot drift between them.

    Reuse is scoped to a SAME-TURN orphan: when a ``user`` row follows the
    orphan, the next turn has begun and re-arming would mutate a row sitting
    in the previous turn's block — the press's chip would then appear (and
    transition) in earlier scrollback, attributing the stop to the wrong turn.
    A cross-turn orphan is settled where it lies and this press's card is
    appended fresh, which never renders two
    ADJACENT chips.
    """
    stale_id = slot._stop_event_id
    if stale_id and not _orphan_in_current_turn(slot, stale_id):
        _resolve_stop_event(slot, "soft")  # settle it where it lies
        stale_id = None
    stop_id = stale_id or f"stop-{uuid.uuid4().hex}"
    slot._stop_event_id = stop_id
    now_ts = datetime.now(tz=timezone.utc).isoformat()
    stop_data: dict[str, Any] = {
        "kind": "stop_event",
        "id": stop_id,
        "state": state_label,
        "outcome": None,
        "ts_start": now_ts,
    }
    if state_label == "interrupting":
        # Its state settles as a Stop's does, so what the press was is kept beside it.
        stop_data["interrupt"] = True
    # cls must be JSON-encoded so parse_cls_meta() populates meta on the wire.
    # content mirrors the data for backward-compat with any consumer that only
    # reads content.
    stop_msg = json.dumps(stop_data)
    if not (stale_id and _rearm_stop_event(slot, stop_data)):
        if stale_id:
            # The re-arm found no row (lost a race with window trimming):
            # appending under the REUSED id would upsert into a client still
            # holding the old row and land the chip in old scrollback — the
            # failure mode reuse exists to avoid. Mint fresh for the append.
            stop_id = f"stop-{uuid.uuid4().hex}"
            slot._stop_event_id = stop_id
            stop_data["id"] = stop_id
            stop_msg = json.dumps(stop_data)
        # No same-turn orphan to re-arm: this press's one card is a fresh
        # append (a cross-turn or vanished orphan was settled above).
        slot.append("system", stop_msg, stop_msg)
    if stale_id and slot._stop_escalated_card_id == stale_id:
        # A stale escalation marker scoped to the REUSED id would make this
        # press's cooperative ack defer to a hard callback that already fired
        # (or never will), stranding the re-armed card at "stopping" — the
        # exact failure the id-scoped marker exists to remove. A swept card
        # never hit this because the fresh id could not match; reuse must
        # clear it explicitly.
        slot._stop_escalated_card_id = None
    return stop_id


def _make_stop_resolver(
    state: DashboardState, slot: _ChatSlot, outcome: str, card_id: str | None
) -> Callable[[], Awaitable[None]]:
    """Build the stop_turn on_soft/on_hard callback that settles the stop card.

    Key the guard on `_stop_event_id`, not on `_stop_state`. The card id is
    already the idempotency token: `_resolve_stop_event` no-ops when it is None
    and clears it once it has settled the card, so a state gate buys nothing
    there. What the state gate did buy was a bug. A turn tearing down
    concurrently drives `_stop_state` back to "idle" (`_finish_queue_cycle` in
    chat_turn/queue_cycle.py, through the `_stopping` setter in state_parts/chat_slot.py), and that
    teardown races the escalation. When teardown won, the hard callback bailed,
    `_resolve_stop_event` never ran, and the card pulsed at "stopping" for the
    rest of the session instead of settling.

    Precedence needs its own non-racy marker. A cooperative ack that arrives
    after the user escalated must not relabel a hard kill as a clean stop, and
    `_stop_state` cannot carry that fact because the same teardown resets it to
    "idle" from `killing` just as readily as from `soft_pending`. Reading it
    here would reproduce the bug one dimension over: teardown erases the
    escalation, the late soft callback sees a neutral state, and the card
    settles as "stopped" for a session that was killed. So the escalation path
    sets `slot._stop_escalated_card_id`, which teardown never touches, and only
    the soft callback defers on it. `hard` is terminal and nothing outranks it.
    The marker holds an id rather than a flag so it cannot leak onto a later
    card: a bare boolean left set would make the NEXT card's cooperative ack
    defer to a hard callback that never fires, stranding that card at
    "stopping", which is the failure this marker exists to remove.

    Bind to `card_id`, the specific card this callback was created for, and not
    to whatever card happens to be in flight when it fires. `stop_turn` awaits
    these callbacks, so one can still be pending when teardown resets the stop
    posture, a new turn starts, and a second stop opens a card of its own —
    usually a NEW id, but a same-turn orphan is RE-ARMED under this very id
    (`_open_stop_event_card`), which is why the id comparison alone is
    not per-attempt identity; see the generation paragraph below. Reading
    `slot._stop_event_id` at call time would settle the newer stop's card with
    this older outcome and clear its posture, so the newer stop's own callback
    would find nothing left to settle. Callers pass the id they just assigned.

    `card_id` may be None, for a stop that escalated before any card existed.
    Such a callback still releases the stop posture; it simply has no card to
    label. Only a mismatching non-None current id means "someone else owns
    this", so only that case returns without touching the slot.

    Also bind `slot._stop_generation`, captured at creation. Card REUSE
    (`_open_stop_event_card`) makes the id comparison insufficient by
    construction: a press that re-arms an orphaned card carries the SAME id the
    prior press's still-pending callback was bound to, so matching ids no
    longer prove matching stops — the old callback would settle the re-armed
    card with the old outcome and release the new stop's posture. The
    generation counts stop INITIATIONS (the `_stop_state` setter bumps it on
    every idle → active edge and teardown never rewinds it), so "a newer stop
    has initiated since this callback was created" is exactly `generation !=
    slot._stop_generation` — and that newer stop's own callbacks own both the
    card and the posture, including the cardless-posture-release duty above
    (an initiation that rolls back before binding callbacks, like /interrupt's
    refused-body branch, resets the posture itself — its CARD, if a prior
    press's orphan was in flight, can stay at "stopping" until the next press
    sweeps or re-arms it: the generation is monotonic and never rewound, so
    the prior resolver bails. That residual is accepted deliberately — the
    posture is safe, the strand self-corrects on the next press, and settling
    the card from the rollback would label it with an outcome the still-
    pending cancel has not produced).
    """
    generation = slot._stop_generation
    session_key = effective_session_key(slot)

    async def _resolve() -> None:
        logger.debug(
            "stop resolver (%s): card_id=%r current=%r stop_state=%r escalated=%r gen=%d/%d",
            outcome,
            card_id,
            slot._stop_event_id,
            slot._stop_state,
            slot._stop_escalated_card_id,
            generation,
            slot._stop_generation,
        )
        # A newer stop initiated after this callback was created: everything —
        # the (possibly re-armed, same-id) card AND the posture — belongs to
        # that stop's own callbacks now. See the generation paragraph above.
        if generation != slot._stop_generation:
            return
        # Bail only when a DIFFERENT card is genuinely in flight, because that
        # card belongs to a later stop that owns the posture. Do not bail merely
        # because this attempt has no card: settling a card and releasing the
        # stop posture are separate jobs, and the posture must be released even
        # when there was never a card to settle. A stop can reach a callback
        # with `card_id` None: `api_chat_slot_interrupt` claims
        # `_stop_state = "soft_pending"` before it awaits the request body and
        # only then opens its card, so a concurrent `/stop` escalates against a
        # slot that has none yet. Skipping the reset there strands `_stop_state`
        # at "killing", which permanently suppresses re-queue
        # (`_should_suppress_requeue`) and rejects every later interrupt. That
        # wedges the slot, which is worse than the mislabel this guard prevents.
        if slot._stop_event_id is not None and slot._stop_event_id != card_id:
            return
        # `card_id is None` cannot mean "escalated": the marker holds a real
        # card id, so comparing None to None would defer a callback that no
        # hard kill will ever follow, and the posture would never be released.
        if outcome == "soft" and card_id is not None and slot._stop_escalated_card_id == card_id:
            logger.debug("stop resolver (soft): escalated to hard kill, deferring to hard")
            return
        # No-ops when there is no card, which is exactly the case above.
        _resolve_stop_event(slot, outcome)
        slot._stop_state = "idle"
        if card_id is not None and slot._stop_escalated_card_id == card_id:
            slot._stop_escalated_card_id = None
        state.push_slots_update()

        from kiro_crew.dashboard import responsive_chat

        # Teardown can yield the floor while reset is still awaiting completion.
        # Only the settled stop may wake its retained priority, on that same slot.
        if responsive_chat.first_priority_id(slot):
            async with slot._lock:
                if (
                    generation == slot._stop_generation
                    and state._slots.get(slot.key) is slot
                    and effective_session_key(slot) == session_key
                    and not slot.running
                    and not slot._turn_admission_reserved
                    and not slot.is_closing
                    and not signout_hold_active(slot)
                    and slot._stop_state == "idle"
                    and not responsive_chat.pending_interaction(slot, idle=True)
                ):
                    slot._turn_admission_reserved = True
                    try:
                        await _start_next_queued_turn(state, slot)
                    finally:
                        slot._turn_admission_reserved = False
                        # The slot list read the reservation as running; a
                        # drain that started nothing has no task to publish
                        # the idle slot.
                        state.push_slots_update()

    return _resolve


def _cancel_target(slot: _ChatSlot) -> str:
    """The session a cancel on *slot* must address.

    Never ``_history_key_for(name)``: every slot carrying a
    ``linked_session_key`` — a cron-born tab (``cron:<job_id>``), a channel-born
    tab (``slack:<ts>``), a workflow-born tab — runs its turns under that key,
    while the dashboard-prefixed spelling names a session that never existed.
    ``SessionManager.stop_turn`` then finds nothing and returns ``"idle"``, the
    handler settles the card as "stopped", and the turn keeps streaming, so Stop
    is a silent no-op that reports success once per press.

    Routing alone is not enough either. A running turn owns a stable identity:
    ``_run_chat`` captures the key it acquires and keeps using that one for the
    whole turn, while
    ``linked_session_key`` remains mutable underneath it — a cron injection
    binds an already-live slot with no ``running`` gate. Re-deriving the key at
    cancel time therefore names wherever the slot routes the NEXT turn, which
    after a mid-turn rebind is not the turn the operator is trying to stop.

    Falls back to the routing when no turn is in flight (nothing to have
    captured an identity), which is also what a slot restored from disk answers
    — the field is runtime-only and empty after a restart.
    """
    return getattr(slot, "_active_turn_session_key", "") or effective_session_key(slot)


async def _cancel_cron_run(state: "DashboardState", cancel_key: str) -> bool:
    """Cancel the scheduled run on *cancel_key*, a cron tab's ``cron:<job_id>`` session.

    The cron service's own cancel, the Schedule page's: the run posts nothing and
    counts as neither a success nor a failure, where a bare turn cancel ends it as
    a normal completion that delivers its partial text. False when *cancel_key*
    names no cron job's own session or no run of it is going. Raises the cancel's
    ``CronPauseNotSaved`` (the run is cancelled; only a one-shot's pause did not
    reach the store) for the caller to report as the Schedule page does.
    """
    job_id = cancel_key.removeprefix("cron:")
    crons = getattr(state, "crons", None)
    if crons is None or job_id == cancel_key or not job_id or ":" in job_id:
        return False
    return bool(await crons.cancel(job_id))


async def _may_cancel_cron_run(
    request: web.Request, state: "DashboardState", cancel_key: str
) -> bool:
    """Whether this Stop may end a cron tab's run through the cron service's cancel.

    Only for a press on a ``cron:<job_id>`` tab, and only for a caller
    ``POST /api/crons/{id}/cancel`` itself admits: the dashboard owner, or an app
    acting on its own job. Anyone else's Stop cancels the turn alone.
    """
    job_id = cancel_key.removeprefix("cron:")
    if job_id == cancel_key or not job_id or ":" in job_id:
        return False
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.cron import _refuse_foreign_app_job

    if request.get("app") == "":
        if await require_owner_dashboard_request(request, "crons.cancel") is not None:
            return False
    return await _refuse_foreign_app_job(request, state, [job_id], "crons.cancel") is None


async def _settle_discarded_stage_deliveries(
    state: "DashboardState",
    slot: "_ChatSlot",
    contents: list[str],
) -> None:
    """Settle the queued completion debt a discarded queue owed."""
    manager = getattr(state, "subagents", None)
    if manager is None:
        return
    owed = slot.take_pending_subagent_deliveries(contents)
    if owed:
        try:
            settlement = manager.settle_queued_delivery(owed)
            if asyncio.iscoroutine(settlement):
                await settlement
        except Exception:
            logger.warning(
                "Could not settle discarded stage deliveries for slot %s",
                slot.key,
                exc_info=True,
            )


async def stop_slot_turn(
    state: "DashboardState",
    slot: "_ChatSlot",
    *,
    force: bool = False,
    source: str = "dashboard",
    cancel_key: str = "",
    escalate: bool = True,
    cron_cancel: bool = False,
    spare: Collection[str] = (),
    pressed_at: float | None = None,
    turn_opened: bool = False,
    holder: Any = None,
) -> dict[str, Any]:
    """Stop the slot's turn: cooperative cancel, hard kill on a second call.

    First call: soft cancel. A second call while the first is still pending
    escalates to a hard kill, regardless of *force* — the caller's view of the
    stop state can lag the backend's, so the backend's own ``_stop_state`` is
    what decides.

    *escalate* is how a caller says its second call may not be a second
    DECISION. It defaults to True because that is true of the Stop button this
    function was written for: a person pressing again has watched the cooperative
    stop fail to take. It is not true of an RPC, where a client that timed out
    re-sends the same request — so ``session_control.stop_target`` passes False
    for a call it cannot distinguish from a retry, and the repeat falls through to
    the no-op below instead of discarding the target's queue. It
    withholds only the ESCALATION: a stop that finds the slot running still stops
    it either way.

    Inserts a ``stop_event`` card into the slot transcript so whoever is
    watching the session sees the stop, and returns the JSON body the route
    would have sent. *source* labels the SEL audit line with who asked.

    *cancel_key* is the session the stop must land on, resolved ONCE by the
    caller. A caller that authorizes the stop has to pass the very key it
    authorized: re-deriving it here could name a different session if a rebind
    lands between the check and the cancel, which is the whole reason the route
    resolves it up front. Omitted only by callers with nothing to authorize
    against, which fall back to the slot's own routing.

    *cron_cancel*: the caller passed the cron cancel route's own checks
    (:func:`_may_cancel_cron_run`), so a linked cron run is ended by the cron
    service's cancel. Every other stop of a cron tab's run leaves it alone.

    *spare*: ids of queued entries that a hard kill leaves queued, and *pressed_at*: the
    time from which it leaves the messages that wait on disk, where that is not now.

    *turn_opened*: the caller names one turn that has already opened. A send that
    waits for admission is then a later turn, and this stop leaves it waiting.

    *holder*: the task that holds the session for that turn. ``stop_turn`` then
    touches the session only while the task still holds it.
    """
    fence: dict[str, Any] = {} if holder is None else {"holder": holder}
    name = slot.key
    cancel_key = cancel_key or _cancel_target(slot)

    # The second press after a DECLINED Stop (the session was compacting) is
    # the user's escape hatch and takes the escalation branch below, which is
    # the only path to a hard kill. The decline itself leaves ``_stop_state``
    # idle -- the queue drain reads that machine as "a stop is in progress" and
    # would persist a false "Session reset" row on the next queued turn -- so the
    # arming lives in its own marker, consumed here: the claim it makes lasts
    # exactly as long as the escalation needs it, on a press that IS a stop.
    # Gated on the caller's own ``escalate``: a caller that says its call may be
    # a retry (a board stop re-sent by a timed-out browser, the steer-containment
    # stop) must never be turned into a hard kill by a marker it did not set.
    # ...and on the compaction still holding the session: the marker is a
    # memory of a refusal, not proof the refusal still applies. Once the
    # compaction has ended, the next press is an ordinary first press and
    # takes the cooperative path; the stale marker is simply dropped.
    # Set when this press is the ESCAPE from a compaction decline (the armed
    # second press, or an explicit ``?force=true``). The hard kill below then
    # keeps the SESSION queue: on a channel-linked slot that queue is the linked
    # channel's, holding other people's messages the compaction, not the user,
    # is what the Stop is aimed at; ``stop_turn`` parks it for the successor.
    # The slot's own dashboard queue is still discarded, as on any hard kill.
    compaction_escape = False
    if slot.running and slot._stop_state == "idle" and stop_declined_armed(slot):
        if escalate and _compaction_in_flight(state, cancel_key):
            # Consumed by the press it armed. A non-escalating call (a retry, the
            # steer-containment stop) must not spend the user's hatch, and a
            # marker for a compaction that has ended is dropped as stale.
            slot._stop_declined_at = 0.0
            slot._stop_state = "soft_pending"
            compaction_escape = True
        elif not _compaction_in_flight(state, cancel_key):
            slot._stop_declined_at = 0.0
    elif (
        force
        and escalate
        and slot.running
        and slot._stop_state == "idle"
        and _compaction_in_flight(state, cancel_key)
    ):
        # An explicit ``?force=true`` on an idle stop state is the escape hatch
        # from the DECLINE only: it must reach the hard-stop escalation below
        # rather than be declined. Without a compaction, a ``force`` arriving on
        # an idle state is a retried first press whose original was lost on the
        # wire, and it keeps the cooperative path it always had.
        slot._stop_state = "soft_pending"
        compaction_escape = True

    # Escalation path: a second stop press while a cooperative cancel is
    # already pending hard-kills. We escalate on ANY second press — not only
    # when the client computed force=true — because the client derives force
    # from the WS-echoed stop_state, which may lag behind the actual state on a
    # slow connection. The backend's own _stop_state is the authoritative
    # "already soft_pending" signal, so a second press always means "kill it".
    #
    # Unless the caller told us this call may not be a second press at all
    # (*escalate*): a re-sent RPC carries no new intent, and the caller is the
    # only layer that can know whether its second call was a decision or a
    # timeout retry. A withheld escalation falls into the no-op branch below.
    if escalate and slot._stop_state == "soft_pending":
        slot._stop_state = "killing"
        # A decline settled its own card and left no open one; the hard kill
        # that follows needs a row of its own, or the last stop row the user
        # sees still reads "nothing was stopped" for a session that was reset.
        if not slot._stop_event_id:
            _open_stop_event_card(slot, "stopping")
        # Survives turn teardown, which resets _stop_state to "idle". Without
        # it a cooperative ack from the first press could still land and label
        # this hard kill a clean stop. Scoped to this card so it cannot defer
        # a later card's ack.
        slot._stop_escalated_card_id = slot._stop_event_id
        # Take the queue and empty it in one step, then settle what was taken. The
        # settle can suspend (it waits on a sub-agent's teardown and writes its
        # tombstones on a worker thread), and a send that lands meanwhile is
        # acknowledged as queued; a clear after the await would discard it with
        # nothing settled and nothing said. The kill discards what was queued
        # when it was pressed, and a later send stays queued for the next turn.
        spared = [entry for entry in slot._queue if entry.get("id") in spare]
        discarded = [entry for entry in slot._queue if entry.get("id") not in spare]
        slot._queue.clear()
        slot._queue.extend(spared)
        from kiro_crew.dashboard.queue_removal import save_removal, unsaved_removal_warning

        # The queue it saves has the spared messages in it again.
        _removal = save_removal(state, slot, discarded)
        # The webhook messages that wait on disk for this chat go with it: none that came
        # in by now is delivered from here on, and the cutoff is written once the turn is
        # stopped (``channel_servers.webhook_inbox``; a no-op while it is off).
        from datetime import datetime as _clock
        from sys import modules as _loaded

        _webhook_inbox = _loaded.get("kiro_crew.dashboard.webhook_inbox")
        # Also the ones in the chat's wake inbox, also before its reader started
        # (``channel_servers.webhook_wake_inbox``).
        from kiro_crew.dashboard import webhook_wake_inbox_boot as _wake_webhooks

        _webhook_cutoff = pressed_at or _clock.now().timestamp()
        if _webhook_inbox is not None:
            _webhook_inbox.note_hard_stop(slot.key, _webhook_cutoff)
        _wake_webhooks.note_hard_stop(slot.key, _webhook_cutoff)
        # A drop reported while the settle below suspends must find no take-back,
        # or Queue instead would queue text this kill already discarded.
        from kiro_crew.dashboard import steer_retract

        steer_retract.on_hard_stop(slot)
        # A cross-session delivery among the taken entries has a sender holding a
        # "queued, will run later" receipt; nothing else here reaches that sender.
        # Told before the settle can suspend, so a cancellation of this stop
        # cannot leave a discarded entry unreported.
        # circular import: session_control imports this package's modules at module level.
        from kiro_crew.dashboard.session_control import (
            SEND_DISCARD_HARD_STOP,
            SEND_DISCARD_HARD_STOP_STEER,
            notify_send_origin_discarded,
        )

        for _entry in discarded:
            notify_send_origin_discarded(
                state,
                entry_meta=_entry.get("meta"),
                target_slot=slot,
                text=_entry.get("content") or "",
                cause=SEND_DISCARD_HARD_STOP,
            )
        await _settle_discarded_stage_deliveries(
            state,
            slot,
            [str(entry.get("content", "")) for entry in discarded],
        )
        # A decision card's answer this kill discards unread opens its card again.
        from kiro_crew.dashboard.chat_utils_injected_rows import STEER_POSSIBLY_DELIVERED_META

        _unread_answers = [entry.get("meta") for entry in discarded]
        # Hard kill = "discard everything": drop unconsumed steers too, so the
        # end-of-turn requeue (`_hand_off_queue` in chat_turn/queue_cycle.py) has
        # nothing to resurrect.
        # Mirrors the queue clear above; a soft stop preserves both.
        #
        # Their delivery ids go with them, and that is load-bearing rather than
        # tidiness: `steer_into_running_turn` reconciles an in-flight steer by
        # asking what removed its registration, and a CONSUMED steer leaves its
        # `_steer_delivery_ids` entry in place. Dropping the entry here is
        # therefore what tells the two apart -- absence means this hard kill
        # discarded the text, so the caller is told it was not delivered instead
        # of having a row persisted for a message that never ran.
        # An owner's module imports are inert for its functions, which run on the facade's globals.
        from kiro_crew.config import live

        _config = live.snapshot()
        _peer_recovery = _config is not None and _config.agent.peer_steer_loss_recovery
        from kiro_crew.dashboard import deferred_steer

        _injected = set(slot._deferred_steer_injected.values())
        _still_held = {held.text for held in slot._deferred_steers}
        # Injected held steers the client only buffered: they never left the gateway.
        _never_sent = deferred_steer.unsent_injected(slot, getattr(slot, "_acp_client", None))
        for _discarded in slot._pending_steers:
            # With the key on a peer steer can wait for its turn's clean end, so a hard stop tells
            # its sender; one still in its RPC will answer unavailable and be queued instead. A
            # held steer injected at a boundary, marked or not, is told too whatever the key says,
            # and its receipt stops reading delivered: "discarded" when the client never sent it,
            # else "unconfirmed". One still held is told by `discard_all`.
            _admission = slot._steer_admissions.get(_discarded)
            if _discarded not in slot._steer_rpc_in_flight:
                # Not one still in its RPC: it is queued instead. One that may have run says so.
                _sent = _discarded in slot._steer_possibly_delivered
                _marks = {STEER_POSSIBLY_DELIVERED_META: True} if _sent else {}
                _unread_answers.append(
                    {**(slot._steer_attachment_meta.get(_discarded) or {}), **_marks}
                )
            _unsent = _discarded in _never_sent
            _was_injected = _discarded in _injected and _discarded not in _still_held
            if _unsent:
                deferred_steer.restamp(slot, _discarded, "discarded")
            elif _was_injected:
                deferred_steer.mark_unconfirmed(slot, _discarded)
            if (
                (_peer_recovery or _was_injected)
                and _admission
                and _discarded not in slot._steer_rpc_in_flight
            ):
                notify_send_origin_discarded(
                    state,
                    entry_meta=_admission,
                    target_slot=slot,
                    text=_discarded,
                    cause=SEND_DISCARD_HARD_STOP if _unsent else SEND_DISCARD_HARD_STOP_STEER,
                )
            slot._steer_delivery_ids.pop(_discarded, None)
            # Lockstep with the line above (see `_ChatSlot._steer_send_ids`): a hard
            # kill discards the text, so there is no requeued entry left to carry
            # the client's send id onto.
            slot._steer_send_ids.pop(_discarded, None)
            slot._steer_user_origin.pop(_discarded, None)
            slot._steer_channel_origin.pop(_discarded, None)
            slot._steer_owner_origin.pop(_discarded, None)
            slot._steer_teammate_origin.pop(_discarded, None)
            slot._steer_admissions.pop(_discarded, None)
            slot._steer_attachment_meta.pop(_discarded, None)
            slot._steer_act_now.discard(_discarded)
            slot._steer_automation.pop(_discarded, None)
            slot._steer_decision_strips.pop(_discarded, None)
            slot._steer_possibly_delivered.discard(_discarded)
            crew_steer_discarded(slot, _discarded)
        slot._pending_steers.clear()
        from kiro_crew.dashboard import decision_cards_busy

        decision_cards_busy.reopen_discarded(state, _unread_answers)
        # A hard stop discards held peer steers with the rest of the turn's pending work.
        # Each was never injected, so its sender is told it will not run, as a queued
        # delivery's sender is, and its receipt reads "discarded".
        deferred_steer.discard_all(
            slot,
            lambda held: notify_send_origin_discarded(
                state,
                entry_meta=held.origin_meta,
                target_slot=slot,
                text=held.text,
                cause=(
                    SEND_DISCARD_HARD_STOP_STEER
                    if held.steer_id in slot._deferred_steer_delivered
                    else SEND_DISCARD_HARD_STOP
                ),
            ),
        )
        state.push_slots_update()
        logger.info("Stop (force): hard-killing session for slot %s", name)

        # Escalation reuses the card the first press opened, so bind to it.
        _on_hard_force = _make_stop_resolver(state, slot, "hard", slot._stop_event_id)

        # Unblock chat runner if it's suspended waiting for tool approval or on
        # a pending ask_question card.
        _unblock_pending_waits(state, slot)
        # Stop addresses the SESSION, so it resolves through
        # effective_session_key: a channel-linked slot's turns run under its
        # linked_session_key (slack:<ts>), and handing stop_turn the
        # dashboard:<slot> key names a session no running turn owns — the stop
        # reports success and cancels nothing. The SEL record below stays on the
        # slot-derived key, which identifies the tab the operator pressed.
        await state.sessions.stop_turn(
            cancel_key,
            force=True,
            preserve_queue=compaction_escape,
            on_hard=_on_hard_force,
        )
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_stop",
            tool_kind="command",
            outcome="hard",
            # Record what the client requested (force flag) vs. the escalation
            # the backend actually performed (always a hard kill here).
            metadata={"slot": name, "via": source, "force": force, "escalated": True},
        )
        # The webhook cutoff is written first: waiting for the chat's save must
        # not delay it, or a crash in that wait would run those messages later.
        webhooks_cleared = _webhook_inbox is None or await _webhook_inbox.on_hard_stop(
            slot.key, _webhook_cutoff
        )
        if not await _wake_webhooks.on_hard_stop(slot.key, _webhook_cutoff):
            webhooks_cleared = False
        unsaved = await unsaved_removal_warning(state, slot, _removal)
        if not webhooks_cleared:
            warning = (
                "the turn stopped, but its waiting webhook messages could not be "
                "cleared: they may run after a restart"
            )
            if unsaved:
                warning = f"{warning}. {unsaved['warning']}"
            return {"ok": True, "warning": warning, "code": "webhook_messages_not_cleared"}
        return {"ok": True, **unsaved}

    # A turn another path runs on this slot's linked session (the Slack thread a
    # channel-born tab is bound to) reads as running on the dashboard but owns no
    # task here, so the stop machine below has nothing to drive. Hand the press
    # to the session it runs on, keeping the queue (it holds the channel's other
    # messages); the row settles when the channel path ends the turn and
    # releases the lease. ``stop_turn`` owns the session-side rules (it records
    # the Stop so a replay stays dropped, escalates a cancel that is never
    # acked, and declines while the session compacts); the dashboard half of the
    # compaction decline is mirrored here: a decline arms the marker, and the
    # next press -- or an explicit force -- is the hard stop.
    if slot._stop_state == "idle" and not slot.running and slot.linked_turn_running:
        from kiro_crew.cron import CronPauseNotSaved

        try:
            cron_cancelled = cron_cancel and await _cancel_cron_run(state, cancel_key)
        except CronPauseNotSaved as exc:
            return {
                "ok": False,
                "error": str(exc),
                "code": "cron_pause_not_saved",
                "retryable": False,
            }
        if cron_cancelled:
            _reject_pending_approvals(slot, open_cards_only=True)
            logger.info("Stop: cancelled the cron run on slot %s", name)
            sel().log_tool_invocation(
                session_key=_history_key_for(name),
                agent=getattr(slot, "agent", "") or "kirocrew",
                source="dashboard",
                tool_name="dashboard_stop",
                tool_kind="command",
                outcome="linked_cron_cancelled",
                metadata={"slot": name, "via": source, "session": cancel_key},
            )
            return {"ok": True, "info": "stopping linked turn"}
        if cancel_key.startswith("cron:") and not cron_cancel:
            # A caller the cron cancel route refuses leaves the run alone, and is
            # told so with that route's own code: "not running" would idle the
            # pane and hide Stop while the run goes on.
            logger.info("Stop: slot %s runs a cron this caller may not cancel", name)
            return {
                "ok": False,
                "error": "only the dashboard owner can stop a scheduled run",
                "code": "owner_only",
                "retryable": False,
            }
        # Same escape rules as the dashboard's own turn above: a hard stop is
        # only the way out of a compaction decline (the armed second press, or
        # an explicit force), and a marker for a compaction that has ended is
        # dropped, so a force re-sent after a lost reply stays cooperative.
        compacting = _compaction_in_flight(state, cancel_key)
        if not compacting:
            slot._stop_declined_at = 0.0
        hard = escalate and compacting and (force or stop_declined_armed(slot))
        logger.info(
            "Stop: %s cancel for the linked turn on slot %s",
            "hard" if hard else "cooperative",
            name,
        )
        outcome = await state.sessions.stop_turn(
            cancel_key, force=hard, preserve_queue=True, **fence
        )
        if outcome != "compacting":
            _reject_pending_approvals(slot, open_cards_only=True)
        if hard:
            slot._stop_declined_at = 0.0
        elif outcome == "compacting" and escalate:
            slot._stop_declined_at = time.monotonic()
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_stop",
            tool_kind="command",
            outcome=f"linked_{outcome}",
            metadata={"slot": name, "via": source, "session": cancel_key, "force": hard},
        )
        if outcome == "compacting":
            state.push_slots_update()
            return {"ok": True, "info": "compacting", "compacting": True}
        if outcome == "idle":
            # The lease is held but the provider has no turn to cancel yet (the
            # window before the prompt is sent). Named, like the main path's.
            return {"ok": True, "info": "no active turn"}
        return {"ok": True, "info": "stopping linked turn", "already_stopping": True}

    # Already stopping or not running — no-op (idempotent repeat press guard)
    if slot._stop_state != "idle" or not slot.running:
        if not slot.running:
            logger.info("Stop: slot %s not running, ignoring", name)
            # The turn may have ended while the press was on its way: its open cards still
            # belong to the work the person stops.
            _reject_pending_approvals(slot, open_cards_only=True)
            from kiro_crew.dashboard import browser_continue, failed_job_turns
            from kiro_crew.dashboard.crew_api_structured_output import claim_stop

            failed_job_turns.drop(state, name)
            browser_continue.forget(name)
            # The Crew API's own stops mark the request itself (``STOP_ASKED``).
            if source != "crew_api" and claim_stop(slot):
                # Between the two attempts of a request that wants its answer as data: the
                # second one does not start.
                stop_id = _open_stop_event_card(slot, "stopping")
                _resolve_stop_event(slot, "soft")
                slot._stop_event_id = None
                state.push_slots_update()
                sel().log_tool_invocation(
                    session_key=_history_key_for(name),
                    agent=getattr(slot, "agent", "") or "kirocrew",
                    source="dashboard",
                    tool_name="dashboard_stop",
                    tool_kind="command",
                    outcome="between_attempts",
                    metadata={"slot": name, "via": source, "force": force, "stop_id": stop_id},
                )
                return {"ok": True}
            _info = "not running"
            from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

            if runtime_fabric_on():
                from kiro_crew.dashboard import worker_recovery  # noqa: PLC0415 -- on only

                stopped = await worker_recovery.stop_held(state, slot)
                if stopped is False:  # as a cron pause that did not save: not on disk
                    state.push_slots_update()
                    return {
                        "ok": False,
                        "error": worker_recovery.STOP_NOT_SAVED,
                        "code": "stop_not_saved",
                        "retryable": False,
                    }
                if stopped:  # a worker's throttle retry, held off the turn: this Stop ended it
                    state.push_slots_update()
                    sel().log_tool_invocation(
                        session_key=_history_key_for(name),
                        agent=getattr(slot, "agent", "") or "kirocrew",
                        source="dashboard",
                        tool_name="dashboard_stop",
                        tool_kind="command",
                        outcome="held_retry_dropped",
                        metadata={"slot": name, "via": source},
                    )
                    return {"ok": True, "info": worker_recovery.RETRY_DROPPED}
        else:
            _info = "stop already in progress"
        _meta: dict[str, Any] = {"slot": name, "via": source, "reason": _info}
        if not escalate and slot._stop_state == "soft_pending":
            # The branch a de-duplicated retry lands on. Recorded so the audit
            # shows an escalation was WITHHELD rather than never asked for --
            # without it there is no record that a retry rather than a decision
            # caused the outcome, and an absorbed retry has to be visible too.
            _meta["escalation_withheld"] = True
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_stop",
            tool_kind="command",
            outcome="noop",
            metadata=_meta,
        )
        # ``already_stopping`` separates the two facts this branch merges: a
        # target that was never running has nothing to stop, while one whose
        # cooperative cancel is still in flight IS stopping. Both answer
        # ``info``, and a caller that renders them alike tells the second one the
        # opposite of what happened — which the de-duplicated retry above now
        # reaches routinely.
        return {"ok": True, "info": _info, "already_stopping": bool(slot.running)}

    # A cooperative Stop while the session's own automatic /compact holds it is
    # DECLINED, before any of the soft-stop side effects below run. Cancelling
    # that turn fails the compaction, and the failure arm recycles the session:
    # a user who pressed Stop on what looked like a stalled turn would lose the
    # session's memory to a restart the notice then blames on compaction.
    # The card the press would have opened is opened and settled in
    # one step, so the press still leaves a visible answer in the transcript.
    # A force stop (second press, or ?force=true) is the escape hatch and is
    # never declined: the force branch above runs first, and the decline below
    # arms ``_stop_declined_at`` so the NEXT press reaches that branch instead
    # of being declined again -- a live turn that shares the session with a
    # compaction must stay stoppable. ``_stop_state`` stays idle: nothing is
    # stopping. ``stop_turn`` repeats the compacting check for the race in
    # which a compaction starts between here and the cancel.
    if _compaction_in_flight(state, cancel_key):
        stop_id = _open_stop_event_card(slot, "stopping")
        _resolve_stop_event(slot, "compacting")
        slot._stop_event_id = None
        if escalate:
            # Only a press that could itself escalate arms the second press; a
            # caller that said "this may be a retry" must not arm a hard kill
            # for the user's next ordinary Stop.
            slot._stop_declined_at = time.monotonic()
        state.push_slots_update()
        logger.info("Stop: declined for slot %s — compaction in flight", name)
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_stop",
            tool_kind="command",
            outcome="compacting",
            metadata={"slot": name, "via": source, "force": False, "stop_id": stop_id},
        )
        return {"ok": True, "info": "compacting", "compacting": True}

    # First press: soft stop
    slot._stop_state = "soft_pending"
    # This press's identity across the ``stop_turn`` await below. A turn end
    # can reset the posture mid-await and a LATER press can claim a fresh one;
    # this press's outcome may then settle only its own claim, never that one.
    stop_generation = slot._stop_generation
    # NOTE: Do NOT clear the queue here — stop should only cancel the
    # currently running turn, leaving queued messages intact for the user
    # to process or dismiss individually.

    # One card per press: re-arm an orphaned card in place or append a fresh
    # one (see _open_stop_event_card for why sweeping the orphan rendered two
    # chips).
    stop_id = _open_stop_event_card(slot, "stopping")
    state.push_slots_update()
    logger.info("Stop: cooperative cancel for slot %s (queue=%d)", name, len(slot._queue))

    _on_soft = _make_stop_resolver(state, slot, "soft", stop_id)
    _on_hard = _make_stop_resolver(state, slot, "hard", stop_id)

    # Unblock chat runner if it's suspended waiting for tool approval or on a
    # pending ask_question card.
    _unblock_pending_waits(state, slot)

    preparing = getattr(slot, "_preparing_turn", None)
    from kiro_crew.dashboard.chat_runner import compact_command_stop_wait

    outcome = await state.sessions.stop_turn(
        cancel_key,
        force=False,
        preserve_queue=True,
        on_soft=_on_soft,
        on_hard=_on_hard,
        **fence,
        **compact_command_stop_wait(
            state, slot, pressed=source in ("dashboard", "desktop_agent") and escalate
        ),
    )
    # A genuine in-flight turn whose cooperative cancel does not confirm within
    # the budget answers ``stop_turn`` with a non-acked outcome, which that
    # method escalates to a hard reset on its own -- a dispatched, mid-execution
    # tool call that never acks is reaped there. ``"idle"`` is the opposite
    # signal: the provider holds no active turn to cancel (its model stream
    # reached the done boundary, or no session is registered for the key). When
    # the slot still reads running at that point its turn ended at the provider
    # but the slot has not seen the terminal event settle it. The orphaned card
    # is resolved and the reply names the honest state -- there is no running
    # provider turn here to report as "stopped", and no provider turn to kill.
    _idle_running = outcome == "idle" and slot.running
    if outcome == "idle" and (
        _cancel_preparing_runner(slot, preparing)
        or (not turn_opened and await _cancel_admission_wait(slot))
    ):
        # The turn had no provider turn yet: this press stopped it.
        _idle_running = False
    elif _idle_running and await _end_runner_past_its_provider_turn(
        slot, preparing, stop_generation
    ):
        # The runner outlived its provider turn by the whole budget: this press ended it.
        _idle_running = False
    # A newer press owns the card and the posture now: settling either here
    # would idle its stop, and its next press would start over instead of
    # escalating to the hard kill. So does a press that escalated this card
    # while the wait above ran: its hard kill settles it.
    _owns_posture = (
        slot._stop_generation == stop_generation and slot._stop_escalated_card_id != stop_id
    )
    if outcome == "idle" and slot._stop_event_id and _owns_posture:
        await _on_soft()
    elif outcome == "compacting" and _owns_posture:
        # The race the pre-check above cannot close: the compaction committed
        # between that read and the cancel. Same answer, and the soft-stop side
        # effects taken above are undone: ``_stop_state`` back to idle (nothing
        # is stopping), the decline marker armed so the next press escalates,
        # as on the pre-check path.
        _resolve_stop_event(slot, "compacting")
        slot._stop_event_id = None
        slot._stop_state = "idle"
        if escalate:
            slot._stop_declined_at = time.monotonic()
        state.push_slots_update()
    sel().log_tool_invocation(
        session_key=_history_key_for(name),
        agent=getattr(slot, "agent", "") or "kirocrew",
        source="dashboard",
        tool_name="dashboard_stop",
        tool_kind="command",
        outcome=outcome,
        metadata={"slot": name, "via": source, "force": False},
    )
    if outcome == "compacting":
        return {"ok": True, "info": "compacting", "compacting": True}
    if _idle_running:
        # The provider held no active turn to cancel while the slot still read
        # running: the turn ended at the provider but the slot had not settled.
        # Naming it keeps the reply from reading as "stopped a running turn".
        return {"ok": True, "info": "no active turn"}
    return {"ok": True}


def _cancel_preparing_runner(slot: "_ChatSlot", preparing: Any) -> bool:
    """End the runner a Stop found still preparing its turn; whether it did.

    ``stop_turn`` answers ``"idle"`` while a runner is still in fair admission,
    a cold start or its context build: no provider turn exists to cancel. The
    runner's own dispatch gate would refuse it once preparation ends, but until
    then it holds the slot and a second press finds nothing to escalate, so a
    wedged preparation could not be stopped. *preparing* is the slot's
    ``_preparing_turn`` record read before the press awaited. Only while it is
    still current, its own runner task (``preparing.runner``, the task running
    the exit guard, which a bounded turn keeps apart from ``slot.task``) is not
    done, and it has opened no provider stream (``reached_provider``), recorded
    no outcome, is not handed off and runs no local command, is that task
    cancelled. The record is cleared first, so a second press finds nothing to
    cancel while the runner unwinds. Its exit guard runs the tail, which hands
    the queue off.
    """
    runner = getattr(preparing, "runner", None)
    if (
        preparing is None
        or getattr(slot, "_preparing_turn", None) is not preparing
        or runner is None
        or runner.done()
        or preparing.reached_provider
        or preparing.outcome is not None
        or preparing.handed_off
        or preparing.local_command
    ):
        return False
    logger.info("Stop: ending slot %s's turn before it reached the provider", slot.key)
    slot._preparing_turn = None
    runner.cancel()
    return True


async def _end_runner_past_its_provider_turn(
    slot: "_ChatSlot", preparing: Any, stop_generation: int
) -> bool:
    """End a runner whose provider turn is over but which still holds the slot.

    ``stop_turn`` answers ``"idle"`` once the provider holds no turn. A runner that
    opened its stream normally ends a moment later by itself, and a press must not
    cut a reply that is still finishing. A runner that never ends is the
    stuck-Stop shape: each press settles a "[Stopped]" card and resets the
    posture, so no press escalates, the slot stays running and the composer never
    takes another prompt. The press waits the soft-stop budget for the runner to
    end, then cancels it as :func:`_cancel_preparing_runner` does; the exit guard
    runs the tail, which hands the queue off. Only while *preparing* is current,
    reached the provider, is not handed off and runs no local command, and while
    this press (*stop_generation*) still names the same stop initiation. A press
    that escalated meanwhile owns the card, but does not prevent ending this
    runner. Whether it cancelled.
    """
    from kiro_crew.dashboard.turn_dispatch import native_cancel_ack_timeout_secs

    def _current() -> bool:
        return (
            getattr(slot, "_preparing_turn", None) is preparing
            and not preparing.handed_off
            and slot._stop_generation == stop_generation
        )

    runner = getattr(preparing, "runner", None)
    if (
        preparing is None
        or runner is None
        or runner.done()
        or not preparing.reached_provider
        or preparing.local_command
        or not _current()
    ):
        return False
    await asyncio.wait({runner}, timeout=native_cancel_ack_timeout_secs())
    if runner.done() or not _current():
        return False
    logger.info("Stop: ending slot %s's turn, still running after its provider turn", slot.key)
    slot._preparing_turn = None
    runner.cancel()
    return True


async def _cancel_admission_wait(slot: "_ChatSlot") -> bool:
    """End a dashboard send still waiting in fair admission; whether it did.

    That wait runs before the send's runner starts, so it has no
    ``_preparing_turn`` record for :func:`_cancel_preparing_runner` to find. Its
    work is cancelled as a person's cancel instead: the turn ends unstarted and
    its own hand-off drains the queue.
    """
    from kiro_crew.shared_crew import admission_entry

    return await admission_entry.cancel_waiting_send(slot.key)


def _compaction_in_flight(state: DashboardState, cancel_key: str) -> bool:
    """The shared pre-stop probe (``session_lifecycle.compaction_in_flight``)."""
    return compaction_in_flight(state.sessions, cancel_key)


async def api_chat_slot_stop(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/stop — cooperative stop with kill fallback.

    The route is where authorization lives, because it is the only layer holding
    the ``request`` an app token rides on. ``stop_slot_turn`` is the mechanism
    and takes a slot, so every caller that reaches it by another path (session
    control) has to establish its own authority — the guard cannot be inherited
    by accident.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    request_app = request.get("app", "")
    denied = deny_app_slot_access(request_app, slot, name, "slot_stop")
    if denied is not None:
        return denied
    # Before ANY side effect — the escalation branch inside stop_slot_turn clears
    # the queue and drops pending steers, so a guard placed later would still let
    # a foreign caller mutate the slot. One target, resolved once: the session the
    # in-flight turn actually runs on, so authorization and the stop cannot
    # disagree across a mid-turn rebind.
    cancel_key = _cancel_target(slot)
    denied = _app_cancel_denied(request, slot, "chat_stop", cancel_key)
    if denied is not None:
        return denied
    force = request.query.get("force", "").lower() == "true"
    if not request_app and request.get("internal_auth") is not True:
        from kiro_crew.computer_use import desktop_agent
        from kiro_crew.dashboard.handlers.computer_use_desktop_agent import bound_agent

        desktop_agent.end_drawings("the person pressed Stop", f"dashboard:{slot.key}")
        if (agent := bound_agent(state)) is not None:
            agent.person_stopped(slot)  # no routine that waits starts right behind it
    from kiro_crew.dashboard.stop_retry import ONCE_KEY

    # The audit has to name who asked: ``stop_slot_turn`` defaults its
    # ``source`` to ``dashboard`` and logs it as the SEL line's ``via``, so the
    # default would audit an app's stop — soft, force or the escalated second
    # press — as the owner's dashboard press. This route is the only layer
    # holding the request the token rode on; the same value the deny checks
    # just authorized against is the one recorded.
    answer = await stop_slot_turn_for_person(
        state,
        slot,
        person=not request_app,
        by_agent=request.get("internal_auth") is True,
        cron_cancel_of=lambda: _may_cancel_cron_run(request, state, cancel_key),
        force=force,
        escalate=request.get(ONCE_KEY) is not True,
        cancel_key=cancel_key,
        source=f"app:{request_app}" if request_app else "dashboard",
    )
    return web.json_response(answer)


async def stop_slot_turn_for_person(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    person: bool,
    by_agent: bool = False,
    cron_cancel_of: Callable[[], Awaitable[bool]] | None = None,
    **stop_kwargs: Any,
) -> dict[str, Any]:
    """:func:`stop_slot_turn` with the holds a person's Stop sets around it.

    One sequence for the chat's Stop and Stop all's stop of a wake turn
    (``handlers/background_tasks._stop_wake``). With *person* the Stop holds a
    Bot thread's next wake and the turn's sub-agent reports, and undoes the
    report hold when the stop did not take; an app's Stop holds neither.
    *by_agent* is an agent's stop of its own chat, which the route takes as the person's.
    *cron_cancel_of*, awaited between the two holds, decides ``cron_cancel``.
    """
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import (
        kept_pause,
        mate_thread_wakes,
        stop_report_hold,
        terminal_run_wake,
    )
    from kiro_crew.undelivered_call_watch import person_stops

    if person:
        mate_thread_wakes.hold_after_stop(state, slot)
    if cron_cancel_of is not None:
        stop_kwargs["cron_cancel"] = await cron_cancel_of()
    # The turn's sub-agents keep running; a person's Stop holds their reports for
    # the tab's next turn. Set with no await before the stop, so the stopped turn's
    # own end starts none either.
    held = stop_report_hold.hold(state, slot) if person else None
    # So do the terminal commands the person ran: their ends start no turn.
    runs_held = terminal_run_wake.hold(state, slot) if person else []
    # What the stopped turn, or one before it, put off with `wait` is called off too.
    pauses = kept_pause.hold(state, slot) if person else None
    before_stop = (slot._stop_generation, slot._stop_state)
    stop = stop_slot_turn(state, slot, **stop_kwargs)
    try:
        # Its conductor, if it has one, hears of a person's Stop at once.
        told = person_stops(slot, stop) if person and not by_agent else stop
        # Nor does Resume all continue the turn.
        answer = await crew_pause.stop_for_person(slot, told)
    except BaseException:
        # Raised before the stop moved the slot's stop state, which it does before
        # any await: nothing was stopped, so nothing is held. After that it stays.
        if (slot._stop_generation, slot._stop_state) == before_stop:
            if held is not None:
                stop_report_hold.undo(slot, held)
            terminal_run_wake.undo(runs_held)
            kept_pause.undo(state, pauses)
        else:
            kept_pause.drop(state, slot, pauses)
        raise
    if answer.get("compacting"):
        # The compaction declined the stop, with no await, and the turn goes on.
        if held is not None:
            stop_report_hold.undo(slot, held)
        terminal_run_wake.undo(runs_held)
        kept_pause.undo(state, pauses)
        pauses = None
    if held is not None and len(slot._queue) < len(held):
        # An open dashboard still shows the reports the Stop set aside as queued.
        state.push_slots_update()
    await kept_pause.dropped(state, slot, pauses)
    return answer


def _unchoose_restored_card(slot: _ChatSlot, queue_id: str) -> None:
    """Undo a "run this next" mark on the restored card *queue_id*, if still queued."""
    for item in getattr(slot, "_queue", None) or []:
        if isinstance(item, dict) and item.get("id") == queue_id:
            item.pop(RESTORED_SEND_CHOSEN_KEY, None)
            return


async def _start_chosen_restored_card(
    state: DashboardState,
    slot: _ChatSlot,
    name: str,
    request: web.Request,
    queue_id: str,
    claim_generation: int,
) -> bool:
    """Start the restored card this "run this next" chose, when nothing else will.

    The turn's own end drain holds every restored card the user has not sent.
    When that turn finishes while this handler is still reading the request
    body, its drain has already run past the card before the card was marked
    chosen, and the stop then finds nothing to stop. Without this, the click
    answers 200 and the chosen card waits forever.

    Starts only the exact card named, only while it is still at the front and
    marked chosen, and only when the slot is idle, unreplaced and no later stop
    has moved the stop generation. Re-authorizes the session under the dispatch
    lock like the idle-interrupt path.
    """

    def _still_ours() -> bool:
        queue = getattr(slot, "_queue", None) or []
        head = queue[0] if queue else None
        return (
            slot._stop_generation == claim_generation
            and not slot.running
            and slot._stop_state == "idle"
            and isinstance(head, dict)
            and head.get("id") == queue_id
            and bool(head.get(RESTORED_SEND_CHOSEN_KEY))
            # A discard hold keeps the queue for the conversation that replaces
            # this one, as the turn end's own start does.
            and not teardown_hold_active(state, slot)
        )

    # A turn still running drains the chosen card itself when it ends.
    if not _still_ours():
        return False
    async with slot._lock:
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_interrupt"):
            return False
        if not _still_ours() or slot._turn_admission_reserved or slot.is_closing:
            return False
        if _app_cancel_denied(request, slot, "chat_interrupt", effective_session_key(slot)):
            return False
        slot._turn_admission_reserved = True
        try:
            started = await _start_next_queued_turn(state, slot, required_queue_id=queue_id)
        finally:
            slot._turn_admission_reserved = False
            # The slot list read the reservation as running: the frame goes out
            # whether a turn started or the drain left the slot idle.
            state.push_slots_update()
    return started


async def api_chat_slot_interrupt(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/interrupt — run a selected queued message.

    A running parent turn is stopped while its queue is preserved for the normal
    tail drain. An idle parent requires ``{"queue_id": "..."}`` and dispatches
    that selected queue card directly; this is the explicit override for a user
    who does not want to wait for attached subagents. A running parent accepts
    ``queue_id`` optionally to promote one card before the preserved queue drains.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    # Before the _stop_state claim and the queue promotion below, both of which
    # mutate the slot ahead of stop_turn.
    # Resolved once, before the request-body await below, and used for both the
    # guard and the cancel — see api_chat_slot_stop for the same rule.
    cancel_key = _cancel_target(slot)
    denied = _app_cancel_denied(request, slot, "chat_interrupt", cancel_key)
    if denied is not None:
        return denied
    # The turn to interrupt may run on the channel path (the Slack thread this
    # tab is bound to): no task here to stop, so it is cancelled on the session
    # it runs on, keeping the queue -- but only once the request has passed every
    # check that could still refuse it, so a refused interrupt never kills a
    # live turn (possibly someone else's, in a shared thread).
    linked_turn = not slot.running and slot.linked_turn_running

    from kiro_crew.cron import CronPauseNotSaved

    def _pause_not_saved(exc: CronPauseNotSaved) -> web.Response:
        # As the Schedule page's Cancel answers: the run is cancelled, its pause is not.
        return web.json_response(
            {"error": str(exc), "code": "cron_pause_not_saved", "retryable": False}, status=409
        )

    cron_cancel = linked_turn and await _may_cancel_cron_run(request, state, cancel_key)
    if cancel_key.startswith("cron:") and not cron_cancel:
        # A caller the cron cancel route refuses does not reach the run, as before.
        linked_turn = False

    async def _cancel_linked_turn() -> str:
        if cron_cancel and await _cancel_cron_run(state, cancel_key):
            outcome = "cron_cancelled"
        else:
            outcome = await state.sessions.stop_turn(cancel_key, preserve_queue=True)
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_interrupt",
            tool_kind="command",
            outcome=f"linked_{outcome}",
            metadata={"slot": name, "session": cancel_key},
        )
        return outcome

    if linked_turn and not slot._queue:
        try:
            outcome = await _cancel_linked_turn()
        except CronPauseNotSaved as exc:
            return _pause_not_saved(exc)
        if outcome == "compacting":
            return web.json_response({"ok": True, "info": "compacting", "compacting": True})
        if outcome == "idle":
            return web.json_response({"ok": True, "info": "no active turn"})
        return web.json_response({"ok": True, "info": "stopping linked turn"})
    if not slot.running:
        if not slot._queue:
            return web.json_response({"ok": True, "info": "not running"})
        refusal = relay_archive_refusal(slot)
        if refusal is not None:
            return refusal
        body, body_err = await read_bounded_json(request, allow_absent=True)
        if body_err is not None:
            return body_err
        assert body is not None  # read_bounded_json returns (dict, None) on success
        raw_queue_id = body.get("queue_id")
        if raw_queue_id is not None and not isinstance(raw_queue_id, str):
            return web.json_response(
                {"error": "queue_id must be a string", "code": "invalid_queue_id"},
                status=400,
            )
        queue_id = (raw_queue_id or "").strip() or None
        # The idle bypass is the "run THIS selected card while attached
        # subagents keep going" action, and nothing else. Requiring an explicit
        # queue_id keeps `allow_user_during_subagents=True` and the dispatch
        # itself bound to a card the user picked: without one there is no
        # selection to justify bypassing the child-work hold, and dispatching
        # whatever sits at the queue front would run — and acknowledge —
        # unselected work the user never chose. Reject rather than fall back.
        if queue_id is None:
            return web.json_response(
                {"error": "queue_id required for idle interrupt", "code": "invalid_queue_id"},
                status=400,
            )
        if linked_turn and not any(
            isinstance(item, dict) and item.get("id") == queue_id for item in slot._queue
        ):
            # The card is gone (sent, cancelled or edited away): refuse before the
            # cancel below, so a refused interrupt never stops the channel turn.
            return web.json_response(
                {
                    "error": "queued message is no longer available",
                    "code": "queue_item_unavailable",
                },
                status=409,
            )
        if linked_turn:
            # Validated: cancel the channel-path turn, then dispatch the selected
            # card below, which starts once the channel path releases the session.
            try:
                await _cancel_linked_turn()
            except CronPauseNotSaved as exc:
                return _pause_not_saved(exc)

        def _replaced() -> web.Response | None:
            # The request body and lock acquisition both yield. A close followed
            # by same-name recreation during either await must not let this stale
            # object dispatch work into the replacement's session namespace.
            if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_interrupt"):
                return slot_not_found()
            return None

        def _reauthorize() -> web.Response | None:
            # The body read above can race a cron/workflow rebind on this same
            # live slot. Re-authorize the session the queued turn will use while
            # holding the dispatch lock, immediately before starting it.
            return _app_cancel_denied(request, slot, "chat_interrupt", effective_session_key(slot))

        refused = await _dispatch_run_now_idle(
            state,
            slot,
            queue_id,
            {"slot": name, "queue_id": queue_id},
            person_selected=not bool(request.get("app", "")),
            replaced=_replaced,
            reauthorize=_reauthorize,
            refuse=lambda error, code: web.json_response(
                {"error": error, "code": code}, status=409
            ),
        )
        if refused is not None:
            return refused
        return web.json_response({"ok": True, "outcome": "started"})
    # Idempotent guard: interrupt already in progress. State alone decides —
    # do NOT also require _stop_event_id: after the early soft_pending claim
    # below, a concurrent request can arrive before the stop card is created
    # (event id still None), and a compound condition would let it through.
    if slot._stop_state != "idle":
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_interrupt",
            tool_kind="command",
            outcome="noop",
            metadata={"slot": name, "reason": "stop already in progress"},
        )
        # The body is never read, so no card is promoted: ``queue_selected``
        # tells the client to release the card it latched for this press.
        return web.json_response(
            {"ok": True, "info": "stop already in progress", "queue_selected": False}
        )
    if not slot._queue:
        return web.json_response({"error": "queue empty, use /stop instead"}, status=400)

    # An automatic compaction holds the session: the interrupt is declined
    # BEFORE the claim below mutates the running turn (``_stop_state``) and
    # before ``_unblock_pending_waits`` rejects its pending
    # approvals -- none of that may happen to a turn that is not being stopped.
    # No escalation marker: an interrupt is "run the next queued message", not
    # a Stop, and must not turn the user's next Stop press into a hard kill.
    # ``_stop_state`` stays idle.
    if _compaction_in_flight(state, cancel_key):
        _decline_compacting_interrupt(state, slot, {"slot": name})
        return web.json_response(
            {"ok": True, "outcome": "compacting", "compacting": True, "queue_selected": False}
        )

    # Claim the stop slot synchronously BEFORE the await below: the
    # idempotency guard above is check-then-act, and a concurrent /interrupt
    # arriving during the awaited body read below would otherwise still see
    # _stop_state == "idle" and slip past the guard (double stop_turn +
    # double SEL audit for one logical press). /stop is race-safe because it
    # has no await between guard and claim; this makes /interrupt match.
    #
    # Per-attempt identity for the claim itself. The stand-down guard below
    # cannot rely on the state VALUE alone: a concurrent /stop can escalate,
    # settle to idle, and a further press can re-claim "soft_pending" — a
    # LATER stop wearing the same value. The generation tells the two apart
    # (`_make_stop_resolver` already establishes it as the only per-attempt
    # identity that survives card reuse); the claim above bumped it, so any
    # later initiation moves it again.
    claim_generation = _claim_run_now(slot)

    # Optionally promote a specific queue item to front. The except is not a
    # parse guard (read_bounded_json owns that): it rolls the claimed stop
    # state back when the body read fails in transit, and the refused-body
    # branch below rolls it back the same way. The rollback is
    # conditional on our claim being intact: a concurrent /stop arriving
    # during the body await may escalate _stop_state (e.g. to "killing"),
    # and an unconditional reset to "idle" would erase that escalation and
    # admit another stop while the hard kill is still running.
    try:
        body, body_err = await read_bounded_json(request, allow_absent=True)
    except Exception:
        # Generation-guarded like the stand-down below: "soft_pending" alone
        # cannot prove the claim is OURS — an escalate-settle-repress sequence
        # during the await leaves a LATER press's live claim wearing the same
        # value, and rolling that back would idle its stop mid-cancel and
        # re-enable auto-run under a real stop.
        if slot._stop_state == "soft_pending" and slot._stop_generation == claim_generation:
            slot._stop_state = "idle"
        raise
    if body_err is not None:
        if slot._stop_state == "soft_pending" and slot._stop_generation == claim_generation:
            slot._stop_state = "idle"
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    queue_id = body.get("queue_id")
    from kiro_crew.dashboard.crew_api_app_turn import app_row_replay_refusal
    from kiro_crew.dashboard.queue_edit_hold import PASSES_KEY, WAITS_KEY, next_card

    if not queue_id and any(item.get(WAITS_KEY) is True for item in slot._queue):
        # The card at the head is meant, and it is picked by its id: the turn's end would pass over
        # one that was restored, and take the desktop panel's request that waits behind it.
        queue_id = slot._queue[0].get("id")
    entry = next((item for item in slot._queue if item.get("id") == queue_id), None)
    refusal = app_row_replay_refusal(slot, entry)
    if refusal is None and entry is not None and entry.get(WAITS_KEY) is True:
        # It starts by itself after the desktop agent's requests before it, so it stops no turn.
        refusal = web.json_response(
            {"error": "this request waits for its turn", "code": "queue_item_unavailable"},
            status=409,
        )
    if refusal is not None:
        if slot._stop_state == "soft_pending" and slot._stop_generation == claim_generation:
            slot._stop_state = "idle"
        return refusal
    # With no card named, the one that the turn's end starts next.
    chosen = entry if queue_id else next_card(slot)
    if chosen is not None and slot._stop_generation == claim_generation:
        # So it goes before a request of the desktop panel that waits in this chat, or that joins
        # while the turn is being stopped.
        chosen[PASSES_KEY] = True
    chosen_restored = False
    promoted = False
    if queue_id and slot._stop_generation == claim_generation:
        # Wire-side field is `queue_id`; stored items carry `id` (the key
        # queue_append/queue_insert write and every *_by_id helper matches).
        # The previous inline loop compared item.get("queue_id"), which is
        # None on every production item — a silent no-op that made the
        # "run this next" click land on whatever happened to be at the
        # front of the queue instead of the selected message.
        #
        # BEFORE the supersede guard below, and GENERATION-GATED, because the
        # supersessions differ: a claim superseded benignly (the running turn
        # ends during the body read, teardown resets the posture, generation
        # unmoved) must still land the user's "run this next" choice; a claim
        # superseded by a LATER stop (generation moved) must NOT — that stop's
        # own /interrupt may have promoted ITS selection, and a stale write
        # here would overwrite it. Escalation keeps the same generation and a
        # cleared queue, so promotion there is a harmless no-op.
        #
        # The turn's end drains with no card named, and that drain holds every
        # restored entry for the user. This click IS the user sending the card,
        # so mark it chosen; it keeps its restored provenance otherwise.
        promoted = slot.queue_promote_by_id(queue_id)
        if promoted:
            # Keep actor and authority provenance unchanged. False is a
            # sound-only override that can add a chime but cannot silence one.
            if not request.get("app", ""):
                meta = slot._queue[0].get("meta")
                if not isinstance(meta, dict):
                    meta = {}
                    slot._queue[0]["meta"] = meta
                meta[SOUND_AUTOMATION_META_KEY] = False
            # The person's choice outranks one an agent made earlier.
            clear_run_now_choice(slot)
            from kiro_crew.dashboard.session_control_queue import announce_queue_order

            announce_queue_order(state, slot)
        if promoted and slot._queue[0].get(RESTORED_QUEUE_KEY):
            slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True
            chosen_restored = True

    # A concurrent /stop can supersede our claim during the body await:
    # escalate it (soft_pending → killing), or escalate-settle-and-be-followed
    # by a FURTHER press whose fresh claim wears the same "soft_pending" value
    # — which is why this compares the GENERATION, our claim's per-attempt
    # identity, not just the state value. Continuing on a superseded claim
    # would open/reuse a card owned by the other stop — and the reuse path's
    # marker-clear would erase a LIVE escalation marker, letting a late
    # cooperative ack relabel the hard kill as a clean stop. The other stop
    # owns the posture now: stand down and answer like the idempotent-repeat
    # branch above. This also fires when the superseding stop has ALREADY settled
    # (state back to "idle"), including the benign case where the running
    # turn simply ended during the body read; queue promotion already
    # happened above, so nothing of the user's intent is dropped.
    if slot._stop_state != "soft_pending" or slot._stop_generation != claim_generation:
        sel().log_tool_invocation(
            session_key=_history_key_for(name),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_interrupt",
            tool_kind="command",
            outcome="noop",
            metadata={"slot": name, "reason": "stop claim superseded during body read"},
        )
        # The running turn may have ended during the body read, its drain
        # skipping the card before it was marked chosen.
        if chosen_restored:
            await _start_chosen_restored_card(
                state, slot, name, request, queue_id, claim_generation
            )
        # A later stop that moved the generation leaves the card unpromoted;
        # the client releases it rather than wait for a row that stays queued.
        return web.json_response(
            {"ok": True, "info": "stop already in progress", "queue_selected": promoted}
        )

    # The probe again, AFTER the body await and with no await between here and
    # the pending-wait rejection below. A compaction that committed during the
    # body read would otherwise have the user's pending approval or question
    # rejected (irreversible) by a Stop the compaction then declines. Same
    # answer as the pre-check: the claim is released, nothing is touched.
    if _compaction_in_flight(state, cancel_key):
        slot._stop_state = "idle"
        _decline_compacting_interrupt(
            state, slot, {"slot": name, "reason": "committed during body read"}
        )
        # A card promoted above stays at the front and the compacting turn's
        # end drains it; an unpromoted one stays where it was. A restored card
        # has no such turn end when the turn already ended, so its choice is
        # undone and the answer releases the card for another click.
        if chosen_restored:
            _unchoose_restored_card(slot, queue_id)
        return web.json_response(
            {
                "ok": True,
                "outcome": "compacting",
                "compacting": True,
                "queue_selected": promoted and not chosen_restored,
            }
        )

    # Stop current turn but preserve the queue so dequeue loop fires
    # (soft_pending already claimed above, before the request-body await)

    # Bound for the closure, which does not keep the narrowing above.
    stopped_slot, chosen_id = slot, str(queue_id or "")

    async def _after_stop(outcome: str) -> None:
        if not chosen_restored:
            return
        if outcome == "compacting":
            # Same as the second probe: a restored card's choice is undone and the
            # answer below releases it.
            _unchoose_restored_card(stopped_slot, chosen_id)
            return
        # Nothing was running to stop, or the stop settled after the turn it
        # targeted had already ended (``_finish_queue_cycle`` declines to start a
        # chosen card while this stop is in flight): either way no turn end will
        # drain the chosen card. A turn still running refuses here and drains it
        # itself when it ends.
        await _start_chosen_restored_card(
            state, stopped_slot, name, request, chosen_id, claim_generation
        )

    outcome = await _interrupt_claimed_turn(
        state,
        slot,
        cancel_key,
        claim_generation,
        {"slot": name, "queue_id": queue_id},
        after_stop=_after_stop,
    )
    if chosen_restored and outcome == "compacting":
        return web.json_response({"ok": True, "outcome": outcome, "queue_selected": False})
    return web.json_response({"ok": True, "outcome": outcome})


def _log_interrupt(slot: _ChatSlot, outcome: str, metadata: dict[str, Any]) -> None:
    """The ``dashboard_interrupt`` SEL line a Run now writes for *slot*."""
    sel().log_tool_invocation(
        session_key=_history_key_for(slot.key),
        agent=getattr(slot, "agent", "") or "kirocrew",
        source="dashboard",
        tool_name="dashboard_interrupt",
        tool_kind="command",
        outcome=outcome,
        metadata=metadata,
    )


def _decline_compacting_interrupt(
    state: DashboardState, slot: _ChatSlot, metadata: dict[str, Any]
) -> None:
    """Answer a Run now an automatic compaction holds: a settled card, nothing stopped.

    No escalation marker: a Run now is "run the next queued message", not a Stop,
    and must not turn the user's next Stop press into a hard kill.
    """
    stop_id = _open_stop_event_card(slot, "interrupting")
    _resolve_stop_event(slot, "compacting")
    slot._stop_event_id = None
    state.push_slots_update()
    _log_interrupt(slot, "compacting", {**metadata, "stop_id": stop_id})


async def _dispatch_run_now_idle(
    state: DashboardState,
    slot: _ChatSlot,
    queue_id: str,
    metadata: dict[str, Any],
    *,
    person_selected: bool = False,
    replaced: Callable[[], Any],
    reauthorize: Callable[[], Any],
    refuse: Callable[[str, str], Any],
) -> Any:
    """Start the chosen entry on an idle *slot* past the child-work hold, or refuse.

    The Run now dispatch shared by the queue card's route and
    ``session_run_queued``. Under ``slot._lock`` it asks *replaced*, re-reads
    the two states either await could have changed, asks *reauthorize* and
    dispatches. *person_selected* adds only the sound override to that entry;
    its actor and authority provenance stay unchanged. *replaced* and
    *reauthorize* return a refusal or ``None`` (or raise); *refuse* builds one
    from ``(error, code)``. Returns the refusal, or ``None`` once the entry
    started.
    """
    async with slot._lock:
        refusal = replaced()
        if refusal is not None:
            return refusal
        if slot.running:
            return refuse("slot started running", "slot_running")
        if slot._stopping or slot._stop_state != "idle":
            return refuse("a stop is in progress", "slot_stopping")
        refusal = reauthorize()
        if refusal is not None:
            return refusal
        from kiro_crew.dashboard.crew_api_app_turn import (
            APP_ROW_REPLAY_CODE,
            APP_ROW_REPLAY_MESSAGE,
            app_row_replay_refused,
        )

        entry = next((item for item in slot._queue if item.get("id") == queue_id), None)
        if app_row_replay_refused(slot, entry):
            return refuse(APP_ROW_REPLAY_MESSAGE, APP_ROW_REPLAY_CODE)
        if person_selected:
            if entry is not None:
                meta = entry.get("meta")
                if not isinstance(meta, dict):
                    meta = {}
                    entry["meta"] = meta
                meta[SOUND_AUTOMATION_META_KEY] = False
        started = await _start_next_queued_turn(
            state,
            slot,
            allow_user_during_subagents=True,
            required_queue_id=queue_id,
        )
    if not started:
        return refuse("queued message is no longer available", "queue_item_unavailable")
    _log_interrupt(slot, "started", metadata)
    state.push_slots_update()
    return None


def _claim_run_now(slot: _ChatSlot) -> int:
    """Claim *slot*'s stop for a Run now; the Stop count that names the claim.

    A retry waiting in the queue stays there: the claim is no Stop of it.
    """
    from kiro_crew.dashboard.recovery_replays import replays_of

    slot._stop_state = "soft_pending"
    replays_of(slot).let_run_now_pass(slot._stop_generation)
    return slot._stop_generation


async def _interrupt_claimed_turn(
    state: DashboardState,
    slot: _ChatSlot,
    cancel_key: str,
    claim_generation: int,
    metadata: dict[str, Any],
    *,
    after_stop: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    """Stop the running turn for a Run now that holds the ``soft_pending`` claim.

    Shared by the queue card's route and ``session_run_queued``, so the card,
    the resolvers, the cooperative cancel with the queue kept and the audit line
    are one spelling. The caller has claimed the stop (:func:`_claim_run_now`) and
    promoted its entry. *after_stop* runs once ``stop_turn`` returns, before a
    ``compacting`` outcome is settled. Returns ``stop_turn``'s outcome.
    """
    from kiro_crew.dashboard.recovery_replays import replays_of
    from kiro_crew.messaging.dispatch import session_stop_generation

    # One card per press: re-arm an orphaned card in place or append a fresh
    # one (see _open_stop_event_card for why sweeping the orphan rendered two
    # chips).
    stop_id = _open_stop_event_card(slot, "interrupting")
    state.push_slots_update()

    # Built after the card exists so each resolver is bound to this card.
    _on_soft = _make_stop_resolver(state, slot, "soft", stop_id)
    _on_hard = _make_stop_resolver(state, slot, "hard", stop_id)

    # Unblock chat runner if it's suspended waiting for tool approval or on a
    # pending ask_question card.
    _unblock_pending_waits(state, slot)

    preparing = getattr(slot, "_preparing_turn", None)
    counted = session_stop_generation(state.sessions, cancel_key)
    settle_retries = replays_of(slot).expect_run_now_stop(cancel_key, counted)
    outcome = await state.sessions.stop_turn(
        cancel_key,
        force=False,
        preserve_queue=True,
        on_soft=_on_soft,
        on_hard=_on_hard,
    )
    settle_retries(session_stop_generation(state.sessions, cancel_key))
    if outcome == "idle" and not _cancel_preparing_runner(slot, preparing):
        # Either tail drains the promoted card, as at the end of any stopped turn.
        if not await _cancel_admission_wait(slot):
            await _end_runner_past_its_provider_turn(slot, preparing, claim_generation)
    # Same ownership rules as ``stop_slot_turn``: a later press that claimed a
    # new generation during the await, or escalated this card, owns it.
    _owns_posture = (
        slot._stop_generation == claim_generation and slot._stop_escalated_card_id != stop_id
    )
    # Resolve orphaned card when provider reports no active turn
    if outcome == "idle" and slot._stop_event_id and _owns_posture:
        await _on_soft()
    if after_stop is not None:
        await after_stop(outcome)
    if outcome == "compacting":
        # The window the callers' probes cannot close: a compaction commits
        # between the last probe and ``stop_turn`` taking the registry lock,
        # with no await of theirs in between, so only another task's tick can
        # land here. Nothing was interrupted. The pending waits
        # ``_unblock_pending_waits`` rejected cannot be un-rejected, which is
        # why the probes run first. ``_stop_state`` goes back to idle; no
        # escalation marker, for the reason the pre-check gives.
        if _owns_posture:
            _resolve_stop_event(slot, "compacting")
            slot._stop_event_id = None
            slot._stop_state = "idle"
        state.push_slots_update()
    _log_interrupt(slot, outcome, metadata)
    return outcome
