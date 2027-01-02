"""The end of a dashboard turn's queue cycle: the per-exit record and its ordered tail, the
hand-off to the next queued turn, the AutoNudge turn-end signal, and the pending synthesis turn
with its re-check, and the outcome a turn records for that tail when it ends
(``_turn_record_outcome``, with the session-switch lock's hand-back and the tracked task that
stamps the turn's consumed merge cards, ``_schedule_consumed_merge_context_stamp``)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.dashboard.agent_folders import announce_moved as announce_moved_agent_folders
from kiro_crew.dashboard.chat_utils import SYNTHESIS_HELD, SYNTHESIS_UNKNOWN, TURN_END_WIRE_CLS
from kiro_crew.dashboard.external_turns import after_unsaved_turn
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY, RESTORED_SEND_CHOSEN_KEY
from kiro_crew.dashboard.state import SUBAGENT_FINAL_COMPLETION_NOTE, SUBAGENT_SYNTHESIS_PROMPT
from kiro_crew.dashboard.turn_end_event import announce_turn_end
from kiro_crew.external_message_contract import with_out_of_memory
from kiro_crew.messaging.driver import strip_steering_markers

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.drivers.acp_turn_vocab import TurnUsage
    from kiro_crew.computer_use.live_source import TurnRecord
    from kiro_crew.dashboard import desktop_run
    from kiro_crew.dashboard.chat_runner import (
        SYNTHESIS_CLEAR,
        DashboardState,
        StartPriority,
        _ChatSlot,
        _log_task_exception,
        _note_mate_wakes,
        _run_chat,
        _run_clock,
        chat_done_payload,
        effective_session_key,
        generate_session_summary,
        logger,
        signout_hold_active,
        spawn_guarded_turn,
        synthesis_fire_verdict,
        teardown_hold_active,
        title_then_refresh,
        turn_credit_cap,
    )
    from kiro_crew.dashboard.chat_turn.agent_started import (
        AGENT_STARTED_ACTOR,
        _goes_on_after_job_turn,
        _waiting_job_wake,
    )
    from kiro_crew.dashboard.chat_turn.eager_spawn import schedule_eager_spawn
    from kiro_crew.dashboard.chat_turn.queue_drain import (
        _arm_parked_queue_drain,
        _is_own_recovery,
        _next_queued_is_recovery_continuation,
        _start_next_queued_turn,
        idle_slot_admits_drain,
    )
    from kiro_crew.dashboard.chat_turn.regenerate_swap import settle_regenerate
    from kiro_crew.dashboard.chat_turn.session_reset import _consume_pending_reset
    from kiro_crew.dashboard.chat_turn.steer_queue import _requeue_unconsumed_steers
    from kiro_crew.dashboard.chat_turn.turn_context import (
        _register_consumed_merge_contexts,
        _restore_consumed_merge_contexts,
        _stamp_and_reconcile_consumed_merge_contexts,
    )
    from kiro_crew.dashboard.chat_turn.turn_end_row import _mark_turn_end, _tell_turn_end
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_marker import _gateway_shutdown_requested
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import (
        _notify_turn_tail,
        _turn_full_reply_text,
        _turn_reply_segments,
    )
    from kiro_crew.dashboard.chat_turn.turn_stats import _merge_cards_reached_the_model


# The durable ``consumed`` stamp is the record of a merge card's consumption, so
# a failed write is retried rather than logged and abandoned: the in-memory guard
# dies with this process, and a hold without the stamp re-queues the card's
# context on the next restart. The retries run here, in the tracked task nothing
# awaits -- the landing path takes one attempt and hands the rest over, rather
# than holding a turn open across their backoff. Bounded, because a transcript
# that refuses every write would otherwise retry forever.
_MERGE_STAMP_ATTEMPTS = 3
_MERGE_STAMP_RETRY_DELAY_SECS = 0.5


def _schedule_consumed_merge_context_stamp(
    state: DashboardState, identities: list[tuple[str, str]]
) -> None:
    """Stamp already-registered cards in a tracked task the finally does not await.

    A state with no conversation log is NOT short-circuited here: the task's own
    no-log branch reconciles the live twins and marks those guards, and skipping
    it would leave guards that can never resolve sitting unstamped ahead of
    genuine stamp-pending ones in the eviction order.
    """
    if not identities:
        return
    task = asyncio.create_task(
        _stamp_and_reconcile_consumed_merge_contexts(
            state, identities, attempts=_MERGE_STAMP_ATTEMPTS
        )
    )
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    task.add_done_callback(_log_task_exception)


async def _run_pending_synthesis(state: DashboardState, slot: _ChatSlot) -> None:
    """Consume and run one armed synthesis turn.

    Kiro readiness is not waited on here. Readiness is latched at boot and only
    refreshed by an explicit user action, so waiting on a stale not-ready value
    would park this waiter indefinitely instead of letting the ACP attempt
    report the real auth state. The turn runs; a signed-out CLI surfaces as an
    ``AcpAuthRequired`` error card from ``_run_chat``.
    """

    try:
        from kiro_crew import crew_pause

        # A Pause all or a close that landed after the caller's verdict holds it too, armed.
        if not slot._pending_synthesis or slot.is_closing or crew_pause.holds_automatic(slot):
            await _finish_queue_cycle(state, slot)
            return
        from kiro_crew.dashboard import stop_report_hold

        if stop_report_hold.holds(slot):
            # A person's Stop keeps it armed for the tab's next turn; what else is
            # queued still runs.
            if slot._queue and await _start_next_queued_turn(state, slot):
                return
            await _finish_queue_cycle(state, slot)
            return
        if slot._queue:
            state.push_slots_update()
            # The caller reached here only on a `clear` verdict
            # (`_launch_synthesis`), so a user message drained now ends the
            # batch: no second read.
            if await _start_next_queued_turn(state, slot, end_batch=True):
                return
            # That drain awaited: a close, a Pause all or a Stop meanwhile holds this too.
            if slot.is_closing or crew_pause.holds_automatic(slot) or stop_report_hold.holds(slot):
                await _finish_queue_cycle(state, slot)
                return
        # The fire gate's verdict was taken by the caller (`_finish_queue_cycle`
        # or the outage re-check), the one place the decision reads the store.

        # All delivery guards hold. Consume immediately before the turn begins.
        slot._pending_synthesis = False
        slot._synthesis_rechecks = 0
        slot._synthesis_completion_turns = 0
        slot._synthesis_final_turn_ran = False
        # Same successor boundary as the queue drain (see the finalize comment in
        # `_start_next_queued_turn`): this dispatch is reached from the previous
        # turn's tail without a `chat_done`, so the predecessor's streaming row
        # must be finalized before the synthesis turn's row and first chunk.
        # Every not-eligible path above already returned into
        # `_finish_queue_cycle`, whose `chat_done` stays the sole finalizer there.
        state.broadcast_ws("chat_segment", {"slot": slot.key})
        # Append the row BEFORE dispatching, matching `_start_next_queued_turn`.
        # This site bypasses that function (it runs no queue entry), and it was
        # the only turn-dispatching path that appended nothing — so the prompt
        # reached the conversation log with no dashboard row, and on replay it
        # resurfaced attributed to the USER. `inject` is the role every other
        # runner-authored continuation already uses, which is exactly what
        # SUBAGENT_SYNTHESIS_PREFIX's own docstring promises.
        # It sums up what the batch reported, so it is kept out of memory when that was.
        meta: dict[str, Any] = {"injectKind": "synthesis"}
        unsaved = after_unsaved_turn(slot.messages)
        row = slot.append(
            "inject",
            SUBAGENT_SYNTHESIS_PROMPT,
            "msg msg-inject",
            meta=with_out_of_memory(meta) if unsaved else meta,
        )
        state.push_slots_update()
        synthesis_task = spawn_guarded_turn(
            state,
            slot,
            # Declare the provenance structurally too. Without it this turn starts
            # a time-to-first-token clock whose own contract excludes synthetic
            # prompts, and `_is_synthetic` has to recover the same fact by
            # re-matching the marker string downstream. The actor is `subagent`
            # because the sub-agent completions that just landed are what makes
            # this turn run; the prompt itself is runner-authored, so `user` would
            # attribute machine orchestration to a person.
            _run_chat(
                state,
                slot,
                SUBAGENT_SYNTHESIS_PROMPT,
                _synthetic_payload=True,
                _turn_actor="subagent",
                _current_message=row if unsaved else None,
            ),
        )
        try:
            await synthesis_task
        except (asyncio.TimeoutError, TimeoutError):
            # The ceiling fired; spawn_guarded_turn's callback already rendered
            # the card naming the limit. Swallow here so the timeout does not
            # also propagate into this function's caller, which dispatches
            # fire-and-forget and would drop it unretrieved.
            pass
    finally:
        slot._synthesis_inflight = False


#: How often, and how many times, an idle slot re-asks the synthesis fire gate
#: after the task store could not be read (``SYNTHESIS_UNKNOWN``). Bounded: a
#: store that stays down past it leaves the synthesis armed for the next turn
#: end, as before.
_SYNTHESIS_RECHECK_SECS = 5.0
_SYNTHESIS_RECHECK_MAX = 12


def _launch_synthesis(state: DashboardState, slot: _ChatSlot) -> None:
    slot._synthesis_inflight = True
    task = asyncio.create_task(_run_pending_synthesis(state, slot))
    slot.task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    state.push_slots_update()


def _drop_single_turn_synthesis(slot: _ChatSlot) -> bool:
    """Consume a cleared arm whose batch was already reported.

    One counted turn (a lone sub-agent's completion, or a wave digest)
    reported every result. Two or more drop it only when the turn that took
    the last result ended successfully on reply text after its last tool call
    (``_synthesis_final_turn_ran``): that reply is the consolidated report,
    so the synthesis prompt would only ask for it again. A count of 0 fires:
    an arm nothing counted is not judged.
    """
    turns = slot._synthesis_completion_turns
    if turns != 1 and not (turns > 1 and slot._synthesis_final_turn_ran):
        return False
    slot._pending_synthesis = False
    slot._synthesis_rechecks = 0
    slot._synthesis_completion_turns = 0
    slot._synthesis_final_turn_ran = False
    return True


def _arm_synthesis_recheck(state: DashboardState, slot: _ChatSlot) -> None:
    """Re-ask the fire gate later: an unreadable store has no completion to wake it.

    One timer per slot (``slot._synthesis_recheck``), cancelled when the slot
    closes (``begin_close``), at most :data:`_SYNTHESIS_RECHECK_MAX` times per
    armed synthesis. Each attempt runs only while the slot is idle, registered
    and still armed; a real "children attached" answer stops the chain, since
    that child's own completion re-triggers the check.
    """
    if slot._synthesis_recheck is not None or slot._synthesis_rechecks >= _SYNTHESIS_RECHECK_MAX:
        return
    slot._synthesis_rechecks += 1

    async def _recheck() -> None:
        slot._synthesis_recheck = None
        from kiro_crew.dashboard import stop_report_hold

        def _still_wanted() -> bool:
            return bool(
                slot._pending_synthesis
                # A person's Stop since the timer was armed holds it too.
                and not stop_report_hold.holds(slot)
                and not slot._synthesis_inflight
                and not slot.turn_running
                and not slot._closing
                and state._slots.get(slot.key) is slot
                # This path reaches `_launch_synthesis` without passing the
                # fire site in `_finish_queue_cycle`, so the hold has to be
                # read here too or the timer drains a held queue behind the
                # synthesis turn — the loss the hold exists to stop.
                and not teardown_hold_active(state, slot)
            )

        if not _still_wanted():
            return
        verdict = await synthesis_fire_verdict(state, slot)
        if verdict == SYNTHESIS_UNKNOWN:
            _arm_synthesis_recheck(state, slot)
        elif verdict == SYNTHESIS_CLEAR and _still_wanted():
            # Re-read after the store read: the tab may have started closing.
            _launch_synthesis(state, slot)

    def _fire() -> None:
        task = asyncio.ensure_future(_recheck())
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    try:
        slot._synthesis_recheck = asyncio.get_running_loop().call_later(
            _SYNTHESIS_RECHECK_SECS, _fire
        )
    except RuntimeError:
        slot._synthesis_recheck = None


def _chosen_restored_head(slot: _ChatSlot) -> Any:
    """The queue head's id when it is a restored card a "Run now" chose, else ``None``."""
    head = slot._queue[0] if slot._queue else None
    if (
        isinstance(head, dict)
        and head.get(RESTORED_QUEUE_KEY)
        and head.get(RESTORED_SEND_CHOSEN_KEY)
    ):
        return head.get("id")
    return None


async def _start_chosen_restored_after_release(
    state: DashboardState, slot: _ChatSlot, session_key: str
) -> None:
    """Start the restored card a "Run now" chose while this cycle held the slot.

    The turn's own drain runs past a restored card the user has not chosen, and
    the click's own start (``turn_stop._start_chosen_restored_card``) refuses
    while the ending turn still holds the slot. A click landing in between would
    answer success and the card would never run. Run after the slot is released,
    under the slot's lock and the idle-slot drain checks, so this and the click's
    own start cannot both start it, and never while a stop is in flight (the
    click's stop then starts it itself) or a teardown holds the queue.
    *session_key* is the session this cycle ended; a slot rebound since is left
    to the click's own start, which re-authorizes against the new session. A card
    the drain cannot start yet (a sub-agent hold) stays chosen and the next turn end
    drains it.
    """
    try:
        async with slot._lock:
            chosen = _chosen_restored_head(slot)
            if (
                chosen is None
                or effective_session_key(slot) != session_key
                or teardown_hold_active(state, slot)
                or not idle_slot_admits_drain(state, slot)
            ):
                return
            slot._turn_admission_reserved = True
            try:
                await _start_next_queued_turn(state, slot, required_queue_id=chosen)
            finally:
                slot._turn_admission_reserved = False
                # The slot list read the reservation as running: the frame goes
                # out whether a turn started or the drain left the slot idle.
                state.push_slots_update()
    except Exception:
        # A background task: an error here would otherwise surface only at exit.
        logger.warning("chosen restored card could not start on slot %s", slot.key, exc_info=True)


async def _finish_queue_cycle(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    allow_automatic_successor: bool = True,
    drain: bool = True,
) -> None:
    """Start synthesis when eligible, otherwise mark a queue cycle idle.

    A coroutine because the terminal ``chat_done`` frame it emits asks
    :func:`chat_utils.chat_done_payload` whether the floor really goes back to
    the user, and that question reaches the task store. The finishing turn
    still holds ``slot.task`` while the frame is read, so no turn can start
    inside the read: a send queues behind it instead, and is handed the floor
    here rather than stranded on an idle slot. With ``drain`` False only an
    entry that arrived during the read gets it, and only when the sub-agent
    hold would let it run on an idle slot; the held entries stay queued, and
    the frame does not count them as work that continues. The done row, the
    release and the frame then follow with no await between them.

    Titling, the session summary and the source-status refresh run only when a
    turn of this cycle reached a provider (``slot._cycle_reached_provider``):
    a cycle of local commands and cancelled replays has no reply to title and
    no remote work to re-read."""

    from kiro_crew.dashboard import stop_report_hold

    will_synthesize = False
    verdict = SYNTHESIS_HELD
    if (
        allow_automatic_successor
        and slot._pending_synthesis
        # After a person's Stop it stays armed for the tab's next turn.
        and not stop_report_hold.holds(slot)
        and not slot._synthesis_inflight
        # A slot gone from the registry is being torn down, so it has no next
        # user turn to owe a held note to -- withholding there would lose it.
        and state._slots.get(slot.key) is slot
        and state.subagents is not None
    ):
        # Running, delivering, pending in memory, or queued in the store: the
        # one fire-gate read (`synthesis_fire_verdict`).
        verdict = await synthesis_fire_verdict(state, slot)
        from kiro_crew import crew_pause

        will_synthesize = (
            verdict == SYNTHESIS_CLEAR
            and not _drop_single_turn_synthesis(slot)
            and not teardown_hold_active(state, slot)
            # Conductor mode "Pause all" holds this session: the synthesis stays
            # armed, and the turn end after Resume all (or its Continue) fires it.
            and not crew_pause.holds_automatic(slot)
            # A closing chat starts nothing, as in the queue drain.
            and not slot.is_closing
            # A background job's turn waits unread, and a prompt would cancel it: it runs
            # once this turn lets go of the slot, and its end fires the synthesis.
            and _waiting_job_wake(state, slot) is None
        )
        if verdict == SYNTHESIS_UNKNOWN:
            _arm_synthesis_recheck(state, slot)
        if not will_synthesize and drain and slot._queue and not signout_hold_active(slot):
            # A message the user sent while the fire gate read the store found
            # the turn still running and was queued behind it. Drain it as a
            # normal turn end does (`_start_next_queued_turn` keeps its own hold
            # rules); only this await could have let it in after the turn's own
            # drain attempt. A held queue stays held: its arrivals are handed the
            # floor by the read loop below.
            state.push_slots_update()
            if await _start_next_queued_turn(state, slot):
                return

    # The cycle's end is also the end of the turn that ran it, and it is marked
    # before the held-note flush below: that note is owed to the next turn.
    # A recovery that is held at the queue's head (a sign-in) goes on with this turn: the
    # stream still hears of the boundary, and the row is marked once another turn starts.
    if _next_queued_is_recovery_continuation(slot):
        slot.push_wire_frame(TURN_END_WIRE_CLS, "")
    else:
        _mark_turn_end(slot)
    if will_synthesize:
        _tell_turn_end(slot)

    # Before any successor is dispatched. A held note's CONTEXT half drains into
    # the next turn, so flushing after that turn started would let the note shape
    # a turn its visible line appears below. Synthesis is withheld from, since a
    # note is owed to the next USER turn; the cycle after synthesis flushes it.
    # A marker is exempt from that withhold: a note is a MESSAGE owed to the next
    # user turn, but a marker is a BOUNDARY that must not move.
    # A queued recovery (one held behind an auth-required failure) CONTINUES this
    # turn, so a marker waits for its end; the notes still go now, as on base.
    recovery_next = _next_queued_is_recovery_continuation(slot)
    if not (will_synthesize and recovery_next):
        try:
            slot.flush_deferred_notes(markers_only=will_synthesize, hold_markers=recovery_next)
        except Exception:
            # Below this are the two ways a cycle ends: the synthesis dispatch and
            # the terminal append("done") / slot.task = None / chat_done. A raise
            # reaches _run_pending_synthesis, whose only handler is a narrow
            # (asyncio.TimeoutError, TimeoutError) around its await and a finally
            # that clears _synthesis_inflight -- neither emits done -- and it is
            # dispatched fire-and-forget, so the error is discarded and the slot
            # wedges with its spinner up. Log and let the cycle finish.
            logger.warning(
                "flush_deferred_notes failed at the queue-cycle end for slot %s",
                slot.key,
                exc_info=True,
            )

    if not slot._queue:
        slot._stopping = False
    if will_synthesize:
        _launch_synthesis(state, slot)
        return

    owner = slot.task
    stop_pending = slot._stop_state != "idle"
    stop_session_key = effective_session_key(slot)
    # A held queue keeps what it held when the hold was decided.
    held = {entry.get("id") for entry in slot._queue}
    while True:
        queued = [entry.get("id") for entry in slot._queue]
        # The cycle's end is also the end of the desktop agent's run, which a turn that left
        # its own retry queued kept going. Here the ending turn still holds the slot, so no
        # new run can have started.
        await _end_desktop_agent_turn(state, slot)
        payload = await chat_done_payload(state, slot, queue_held=not drain)
        if [entry.get("id") for entry in slot._queue] == queued:
            break
        # The queue moved during the read: a send that arrived queued behind the
        # still-running turn. Hand it the floor, then read again.
        if drain and slot._queue and await _start_next_queued_turn(state, slot):
            return
        arrived = next((e.get("id") for e in slot._queue if e.get("id") not in held), None)
        if (
            not drain
            and arrived
            # Naming the id here would read as an explicit request at the choke
            # point and turn the hold off, so the arrival would be answered by
            # the conversation the person asked to drop. Being their next send
            # does not change which conversation answers it. The retry drains
            # it once the discard lands.
            and not teardown_hold_active(state, slot)
            and await _start_next_queued_turn(state, slot, required_queue_id=arrived)
        ):
            return
    if slot.task is not owner:
        # This cycle ran outside ``slot.task`` and a turn took the floor during
        # the read. That turn owns the slot now and ends its own cycle.
        return
    # A stop resolver cannot drain while this owner still holds the floor.
    # If it settled during the done read, this is the final handoff opportunity.
    if (
        drain
        and stop_pending
        and slot._stop_state == "idle"
        and state._slots.get(slot.key) is slot
        and effective_session_key(slot) == stop_session_key
        and not slot.is_closing
        and not signout_hold_active(slot)
    ):
        from kiro_crew.dashboard import responsive_chat

        if (
            responsive_chat.first_priority_id(slot)
            and not responsive_chat.pending_interaction(slot, idle=True)
            and await _start_next_queued_turn(state, slot)
        ):
            return
    slot.append("done", "", "done")
    # Frontend contract: the dashboard treats the first `slots` frame reporting
    # `running: false` as the turn's end (runState settleEndedActiveTurn), so all
    # content is already out, `slot.task = None` precedes the push and the push
    # precedes `chat_done`. Pinned by test/test_finish_queue_cycle_terminal_order.py.
    slot.task = None
    state.push_slots_update()
    await _send_chat_done(state, slot, payload=payload)
    if drain and _chosen_restored_head(slot) is not None:
        # A task of its own: it takes the slot's lock, which a caller of this
        # cycle may hold.
        chosen_start = asyncio.ensure_future(
            _start_chosen_restored_after_release(state, slot, stop_session_key)
        )
        state._background_tasks.add(chosen_start)
        chosen_start.add_done_callback(state._background_tasks.discard)
    reached_provider = slot._cycle_reached_provider
    slot._cycle_reached_provider = False
    if not reached_provider:
        return
    # The turn that just finished is the most likely moment for this session's
    # PRs to have moved (opened, pushed, merged, reviewed), so re-read their
    # status now instead of leaving the sidebar chips on TTL rotation and the
    # detail panel on no refresh at all.
    state.refresh_slot_source_status(slot.key)
    # The Older Sessions listing drops open slots, so a turn cannot change it;
    # ``turn_end`` refreshes the caches a turn can write and skips that listing.
    state.push_refresh("turn_end")
    # It skips the agent catalog too: a spec file this turn wrote from a shell is
    # announced as ``agents`` by the folder check instead.
    folders_task = asyncio.create_task(announce_moved_agent_folders(state))
    state._background_tasks.add(folders_task)
    folders_task.add_done_callback(state._background_tasks.discard)
    # Chain the titling attempt into a refresh check, waiting out a
    # still-running on-send attempt first (see title_then_refresh). Both the
    # untitled and the already-titled case go through the same chain: an
    # already-locked title makes _maybe_auto_title a no-op, and the refresh
    # self-guards (origin/milestone/in-flight checks in maybe_refresh_title) —
    # the common case returns without any LLM work. Routing the titled branch
    # through the wait matters too: an on-send attempt that locked a LOW-SIGNAL
    # title (a URL/ticket-key echo — see chat_title._is_low_signal_title) can
    # still hold the in-flight guard here, and a direct maybe_refresh_title
    # would bounce off it — with no later chat_done for a one-message session
    # to catch the early milestone.
    title_task = asyncio.create_task(title_then_refresh(state, slot))
    state._background_tasks.add(title_task)
    title_task.add_done_callback(state._background_tasks.discard)

    # Intent summary for the chat summary panel. Self-guarding: the common case
    # (feature disabled) returns before any work, and an unchanged transcript is
    # served from the sidecar cache without a model call.
    summary_task = asyncio.create_task(generate_session_summary(state, slot))
    state._background_tasks.add(summary_task)
    summary_task.add_done_callback(state._background_tasks.discard)


async def _send_chat_done(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    continuing: bool = False,
    ends_turn: bool = True,
    payload: dict[str, Any] | None = None,
) -> None:
    """Send a turn-boundary ``chat_done`` frame; the runner sends no other way.

    ``payload`` is a frame the caller already read: ``_finish_queue_cycle``
    reads it while the finishing turn still holds the slot. Otherwise it is read
    here. Either way :func:`chat_utils.chat_done_payload` is awaited before the
    broadcast, so a coroutine never reaches the serializer."""
    if payload is None:
        payload = await chat_done_payload(state, slot, continuing=continuing, ends_turn=ends_turn)
    from kiro_crew.dashboard.background_slots import is_background

    if is_background(slot):
        payload["background"] = True
    _report_run_seconds(slot, payload)
    _report_run_automation(slot, payload)
    state.broadcast_ws("chat_done", payload)


def _report_run_automation(slot: _ChatSlot, payload: dict[str, Any]) -> None:
    """Report sound provenance only on the frame that reports ``run_seconds``.

    The run boundary is :func:`_report_run_seconds`'s. ``automation_started`` is
    true only when every turn and steer was positively established as automation.
    Missing or unknown provenance therefore fails toward the chime. The flag
    resets at every terminal run boundary, including one with no duration field,
    so the next run cannot inherit the prior verdict.
    """
    if "turn" not in payload or (payload.get("continuing") and not payload.get("needs_input")):
        return
    # A slot no turn or steer folded a verdict into has none to report: it chimes.
    automation_started = getattr(slot, "_run_automation_started", False)
    slot._run_automation_started = True
    if "run_seconds" in payload:
        payload["automation_started"] = automation_started


def _report_run_seconds(slot: _ChatSlot, payload: dict[str, Any]) -> None:
    """Add ``run_seconds`` to the frame that ends a run, and start the next run clean.

    A run is every turn from the first one the ``task`` setter stamped to the
    completion that hands the floor back: a frame that ends a turn (it carries
    ``turn``) and is not ``continuing``, or that pauses on a question. A
    ``continuing`` frame, whose sub-agents, workflow, loop or queue still owe
    work, and the deferred ``/compact`` acknowledgement, which ends no turn,
    leave the stamp, so a long run that ends with a short turn is measured whole.
    A run with no stamp, or whose stamp no turn passed the dispatch gates under,
    reports no field, which the dashboard reads as unknown."""
    if "turn" not in payload or (payload.get("continuing") and not payload.get("needs_input")):
        return
    started = slot._run_started_at
    slot._run_started_at = None
    slot._run_started_wall = None
    if started is not None and slot._run_started_turns != slot._turns_started:
        payload["run_seconds"] = _run_clock.seconds_since(started)


async def _hand_off_queue(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    drain: bool,
    allow_automatic_successor: bool,
    predecessor_actor: str = "",
    predecessor_turn_id: str = "",
) -> None:
    """Requeue unconsumed steers, then start the next queued turn or end the cycle.

    The last step of :func:`_end_turn_tail`, so it runs once per turn. With
    ``drain`` False the queue is held (cards stay visible and individually
    cancellable) and the cycle ends with its terminal ``chat_done``. The
    ``predecessor_*`` pair names the ending turn, so the drain marks its end
    unless the head is that turn's own recovery."""
    from kiro_crew.tracing import work as trace_work

    # Whatever comes next is not the work-ledger watch's turn, whether or not it bound.
    trace_work.end_patrol_turn()
    # Close steer admission for this turn before the hand-off's first await, held
    # steers or not: a peer steer sent while the hand-off awaits takes the queue.
    slot._deferred_steer_ended_gen = slot._turn_generation
    # Steers still held for a tool boundary this turn never reached join the queue
    # first, so the drain below starts the next turn on them in this same call.
    if slot._deferred_steers:
        from kiro_crew.dashboard import deferred_steer

        await deferred_steer.requeue_all(state, slot)
    # Steers outrank queued messages, so they go to the head before the drain.
    _requeue_unconsumed_steers(state, slot)
    slot._deferred_steer_delivered.clear()
    slot._deferred_steer_injected.clear()
    if drain and slot._queue:
        # A user message drained at a turn's end ends an armed synthesis's
        # batch only when no child of it is still out (running, delivering,
        # pending in memory, or queued in the store): the same
        # `synthesis_fire_verdict` read `_finish_queue_cycle` takes. Read here,
        # not in the drain, because the ending turn still holds `slot.task`
        # through this await (released by `_finish_queue_cycle`), so a
        # completion queues behind it and nothing can take the floor during the
        # read; the drain itself then keeps origin/main's await-free dequeue.
        # Unarmed hand-offs read no store.
        end_batch = (
            bool(slot._pending_synthesis)
            and await synthesis_fire_verdict(state, slot) == SYNTHESIS_CLEAR
        )
        state.push_slots_update()
        predecessor_actor, predecessor_turn_id = _goes_on_after_job_turn(
            slot, (predecessor_actor, predecessor_turn_id)
        )
        if await _start_next_queued_turn(
            state,
            slot,
            predecessor_actor=predecessor_actor,
            predecessor_turn_id=predecessor_turn_id,
            end_batch=end_batch,
        ):
            return
    await _finish_queue_cycle(
        state,
        slot,
        allow_automatic_successor=allow_automatic_successor,
        drain=drain,
    )


def _notify_autonudge_turn_end(
    slot: _ChatSlot,
    *,
    tool_calls: int = 0,
    tool_identities: tuple = (),
    reply_text: str = "",
    reply_flushed: bool = False,
    nudge_turn: bool = False,
) -> None:
    """(Re)arm the slot's AutoNudge idle timer; runs on every turn exit.

    A turn that ended any other way than through this would orphan the loop:
    the fire path already cleared the next due time and relies on this to set
    it again. Passed as keywords so a build whose service predates them is
    unaffected."""
    try:
        from kiro_crew.autonudge import (
            get_instance as _autonudge_get,  # circular: autonudge -> dashboard.chat -> chat_runner
        )

        _autonudge = _autonudge_get()
        if _autonudge is not None:
            _autonudge.notify_turn_complete(
                slot.key,
                tool_calls=tool_calls,
                tool_identities=tool_identities,
                reply_text=reply_text,
                reply_flushed=reply_flushed,
                nudge_turn=nudge_turn,
            )
    except Exception:
        logger.debug("autonudge.notify_turn_complete failed", exc_info=True)


def _notify_watch_turn_end(slot: _ChatSlot, *, landed: bool, facts: dict[str, Any]) -> None:
    """Tell a gated pull request watch on MCP events what its wake turn did, the facts the
    loop's judge label reads above (``mcp_watch_turns.turn_facts``). Looked up, not
    imported: without the watch module loaded no watch runs here. A failure is logged and
    never fails the turn or its hand-off."""
    import sys  # Imported here: this body runs on the chat runner module's globals.

    watch_turns = sys.modules.get("kiro_crew.dashboard.mcp_watch_turns")
    if watch_turns is None:
        return
    try:
        watch_turns.turn_facts(slot, landed=bool(landed), **facts)
    except Exception:
        logger.debug("mcp_watch_turns.turn_facts failed", exc_info=True)


def _memory_preparation_settled(state: DashboardState) -> bool:
    """Whether the turn's memory barrier would let a turn through now.

    The verdict for an exit that never reached the barrier itself
    (``memory_startup.wait_for_memory_preparation``): the shared preparation
    task, if any, finished without being cancelled, and the preparation it ran
    recorded no failure and was not stopped. Otherwise the queue is held
    instead of walking each entry into the same refusal."""
    # Deferred like the turn's own barrier import of this module.
    from kiro_crew.memory_startup import memory_prepared

    task = getattr(state, "memory_startup_task", None)
    if isinstance(task, asyncio.Future) and not (task.done() and not task.cancelled()):
        return False
    return memory_prepared()


class _TurnOutcome(NamedTuple):
    """What a turn that reached its main ``try`` learned, for its tail."""

    auth_required: bool
    memory_admitted: bool
    # The turn's start priority, for the eager respawn its pending reset may arm.
    start_priority: StartPriority
    # The keyword facts :func:`_notify_autonudge_turn_end` labels a verdict from.
    nudge_facts: dict[str, Any]
    # An applied ``nothing_to_do`` ended a turn that wrote no reply text.
    quiet_end: bool
    # The turn's newest reply row that holds text once steering acks and control
    # tags are stripped: what a crewmate's worker reports when a tool call after
    # its text left the segment since the last tool call empty.
    last_answer: str = ""


def _mate_report_text(outcome: "_TurnOutcome | None") -> str | None:
    """The reply a crewmate's worker turn reports; ``None`` for a turn that never ran."""
    if outcome is None:
        return None
    reply = outcome.nudge_facts["reply_text"]
    if strip_steering_markers(reply or "").strip():
        return reply
    return outcome.last_answer or reply


class _TurnExit:
    """How one ``_run_chat`` call ends.

    Its exit guard creates it and passes it to the turn, which records here what
    the tail needs: its depth, whether a provider saw it, the local slash
    command it is running, and -- at the top of the ``finally``, before anything
    there can be cancelled -- its outcome. The guard runs :func:`_end_turn_tail`
    from it unless the turn already did. The guard also names it on the slot
    (``_preparing_turn``) for the turn's length, which is how a Stop finds a
    runner still preparing its turn and the task to cancel."""

    __slots__ = (
        "actor",
        "bell_settled",
        "billed",
        "capped_from",
        "depth",
        "ended",
        "engine_ended",
        "failed",
        "handed_off",
        "landed",
        "live_turn",
        "local_command",
        "monitor_wake",
        "outcome",
        "ran_on",
        "reached_provider",
        "responsive_owner",
        "runner",
        "session_key",
        "stop_reason",
        "turn",
        "turn_id",
        "turn_no",
    )

    def __init__(self) -> None:
        # The turn's crew-log actor and its recovery id, so the hand-off can tell
        # this turn's own recovery from a new turn (``_start_next_queued_turn``).
        self.actor = ""
        self.turn_id = ""
        # The turn rang its own dead-turn note, or a person stopped it: its time
        # limit rings none (``_notify_turn_tail``).
        self.bell_settled = False
        # What the engine billed the turn it ended itself (``turn_end_event.note_engine_end``);
        # None for nothing.
        self.billed: TurnUsage | None = None
        # Set when the turn is a capped request's own: the row its rows start after.
        self.capped_from: str | None = None
        self.depth = 0
        # How the turn ended (``turn_end_event.RESULTS``), for its
        # ``chat.turn.completed`` frame; None while it recorded none.
        self.ended: str | None = None
        # The engine itself ended the prompt (``turn_end_event.note_engine_end``).
        self.engine_ended = False
        # An exception escaped the turn; a missing result must not imply cancellation.
        self.failed = False
        self.handed_off = False
        # The turn landed, so its transcript save ran even inside a shutdown.
        self.landed = False
        # Holds the live view's number of the turn this runner runs, written as that turn
        # starts (``live_source.track_turn``); None while the runner tracks none.
        self.live_turn: TurnRecord | None = None
        self.local_command = ""
        # A structured monitor's wake: depth 1 only to keep recovery inside the
        # watch's one turn, yet the outermost frame on its slot.
        self.monitor_wake = False
        self.outcome: _TurnOutcome | None = None
        # The model, engine and engine version that served it (``turn_end_event.served_by``).
        self.ran_on: dict[str, str] = {}
        self.reached_provider = False
        self.responsive_owner: Any = None
        # The slot's session as the turn started; a channel rebind moves the slot's own.
        self.session_key = ""
        # The terminal event's stop reason; None while the turn reached none.
        self.stop_reason: str | None = None
        # The turn, once it reached its ``finally``, for the tail's note (``_notify_turn_tail``).
        self.turn: _ChatTurn | None = None
        # The turn's crew-log turn number, set as its crew-log turn opens: the
        # ``turn`` of the Crew API's ``chat.turn.completed``. None while none opened.
        self.turn_no: int | None = None
        # The task running the exit guard, the one a Stop cancels
        # (``turn_stop._cancel_preparing_runner``). Not always ``slot.task``: a
        # bounded turn runs the guard in an inner task under ``asyncio.shield``.
        self.runner: asyncio.Task[Any] | None = None


def _end_browser_live_turn(slot: _ChatSlot) -> None:
    """Close the live browser card's turn for this slot, if one was opened."""
    try:
        from kiro_crew.browser_harness.live_hub import get_live_hub

        get_live_hub().turn_ended(slot.key)
    except Exception:  # noqa: BLE001 - the card never fails the turn's hand-off
        logger.debug("browser live turn_ended failed", exc_info=True)


def _end_computer_use_live_turn(own: TurnRecord | None) -> None:
    """End the runner's *own* turn, which the live stream reads, so the stream stops with it.

    A runner that started none, as one refused before its prompt went out, ends none.
    """
    if own is None or own.turn is None:
        return
    try:
        from kiro_crew.computer_use.live_source import driving

        driving().turn_ended(own.session_key, turn=own.turn, final=True)
    except Exception:  # noqa: BLE001 - the stream never fails the turn's hand-off
        logger.debug("computer use live turn_ended failed", exc_info=True)


def _note_owner_wake_end(
    state: DashboardState, slot: _ChatSlot, turn_exit: _TurnExit, result: str | None
) -> None:
    """Tell the owner's wake that ran as this turn, if one did, how it ended."""
    try:
        from kiro_crew.dashboard import crew_api_owner_bot_wake, wake_lineage

        wake_lineage.note_turn_end(state, slot, actor=turn_exit.actor, turn_id=turn_exit.turn_id)

        crew_api_owner_bot_wake.note_turn_end(
            state,
            slot,
            result,
            actor=turn_exit.actor,
            turn_id=turn_exit.turn_id,
            billed=turn_exit.billed,
            ran_on=turn_exit.ran_on,
        )
    except Exception:  # noqa: BLE001 - a wake's event never fails the turn's hand-off
        logger.warning("owner wake turn end not noted", exc_info=True)


async def _end_desktop_agent_turn(state: DashboardState, slot: _ChatSlot) -> None:
    """End the desktop agent's run when its chat's turn ends, so the panel shows done, or
    leave it to the sub-agents still at work (``desktop_run_end``)."""
    try:
        from kiro_crew.dashboard import desktop_run_end

        await desktop_run_end.turn_over(state, slot)
    except Exception:  # noqa: BLE001 - the panel never fails the turn's hand-off
        logger.debug("desktop agent turn_ended failed", exc_info=True)


async def _end_turn_tail(
    state: DashboardState,
    slot: _ChatSlot,
    turn_exit: _TurnExit,
    *,
    setup_failed: bool = False,
) -> None:
    """The per-exit duties of a ``_run_chat`` turn, in order, then its hand-off.

    Runs at most once per turn: at the end of the turn's ``finally``, or from
    the exit guard for every exit the ``finally`` did not finish -- a return
    above the main ``try`` (a replay cancelled at its consume seam, a blocked or
    local slash command), an exception there, or a ``finally`` cut short by a
    second cancel. Its inputs are what the turn recorded, never where it
    stopped:

    - Without ``turn_exit.outcome`` the turn never reached its ``try`` and
      acquired no session. It consumes no deferred reset and retires no wait
      state, so a refused ``/compact`` behaves as if the turn never started;
      the slot keeps the
      sign-in outcome the last turn recorded, so a queue held after a sign-in
      failure stays held; and the memory barrier's verdict comes from the
      shared preparation task.
    - ``setup_failed`` (an exception above the ``try`` outside a local slash
      command's own handler) holds the queue: the same setup would fail every
      queued entry in turn.
    """
    turn_exit.handed_off = True
    turn_credit_cap.note_ended(slot, turn_exit)
    outcome = turn_exit.outcome
    # A Regenerate replaces the previous reply only now that the turn is over
    # and before a queued successor can start (``regenerate_swap``). Whatever
    # the depth: the frame that runs this tail is the turn's end, since a
    # ``/prompts get`` re-entry (depth 1) runs it for an outer frame that handed
    # its tail off, and the hand-off below is not depth-gated either. The
    # target's generation check keeps any other turn out.
    try:
        await settle_regenerate(state, slot)
    except Exception:
        logger.warning("Regenerate settle failed", exc_info=True)
    if outcome is not None:
        # End-of-turn fallback: catches set_project and reset_conversation calls
        # that fired mid-turn, after the start-of-turn consume already ran. This
        # is the only TURN-PATH caller that may consume a queued conversation
        # discard -- the earlier consume points run just before a turn acquires
        # the session, where a teardown can land under a channel turn already
        # streaming on it. A no-channel /clear also consumes one, relying on
        # skip_if_busy for that case. Guarded because a raise here would skip the queue
        # hand-off below, silently stranding queued work at the end of an
        # otherwise successful turn.
        try:
            # A model pick the picker took during THIS turn lands first: the
            # session is idle now, so the harness's live switch can take it
            # (no teardown, no replay); where it cannot, the helper arms the
            # same deferred reset the consume below spends. Before the
            # consume for exactly that reason.
            # circular import: session_control imports this package's modules at module level.
            from kiro_crew.dashboard.session_control import apply_deferred_model_switch

            await apply_deferred_model_switch(state, slot)
            # The consume tore down the session for a mid-turn project change or
            # conversation discard; without a respawn the NEXT message pays the
            # full cold start the eager path exists to hide. Keyed on what
            # actually tore down, not on what was queued -- a discard left armed
            # behind attached sub-agents changed nothing to respawn for.
            if await _consume_pending_reset(
                state, slot, allow_discard=True, own_turn=True, holds_for_jobs=True
            ):
                schedule_eager_spawn(state, slot, start_priority=outcome.start_priority)
        except Exception:
            logger.debug("_consume_pending_reset failed", exc_info=True)
    # Drop the audience admissions with the turn they belonged to -- the peer
    # steers admitted into it and the transcript reads it made. They govern
    # whether THIS turn may publish across surfaces, which is their whole job;
    # carrying them further would judge a later turn by an authorization that
    # was never about it. Cleared on every exit, so a hard stop, a crash or a
    # gateway abort cannot leave a record behind to silence the next turn.
    slot._steer_audience_fences.clear()
    slot._steer_audience_fence_holders.clear()
    # Before the marks go: a Continue of this turn rests on everyone it ran by its end, and
    # so does what goes on by itself once the person is through with the browser.
    from kiro_crew.dashboard import browser_continue
    from kiro_crew.shared_crew.turn_sender import row_noted_at_end

    row_noted_at_end(slot)
    browser_continue.turn_ends(slot)
    if turn_exit.depth == 0:
        # A channel steer's narrowing of this turn's directive provenance ends
        # with the turn; the next turn's provenance is its own opener's.
        # Outermost frame only: the depth-1 re-entry's exit is not the turn's end.
        slot._turn_channel_narrowed = False
        slot._turn_out_of_memory = False
        slot._turn_run_from_channel = False
        slot._turn_foreign_steered = False
        slot._turn_steered = False
        slot._turn_takes_completion_steer = False
        slot._turn_channel_origin = False
        slot._turn_user_sent = False
        slot._turn_person_asked = False
        slot._turn_row = None
    # The owner mark is cleared on EVERY exit, the handed-off depth-1 exit
    # included: a `/prompts get` hand-off ends the turn from the nested frame
    # (the outermost frame runs no tail), and a mark that survived it would be
    # authority left lying on the slot. Clearing at a nested exit that was not
    # the turn's end costs only a refusal, the direction that cannot be wrong.
    slot._turn_owner_sent = False
    slot._turn_teammate_sent = False
    slot._turn_teammate_who = ()
    slot._turn_contributors = ()
    slot._turn_steer_holds = {}
    slot._turn_pre_steer = None
    slot._running_turn = None
    # The check-in mark lets a self-apply list skip a card, so it goes the same way.
    slot._turn_goal_checkin = False
    slot._turn_mode_opener = False
    # A healthy `wait` clears its own state with a final keepalive ping, but
    # that ping is best-effort and cannot run at all if the MCP subprocess died
    # mid-sleep (hard stop, crash, gateway abort). Clearing at turn end is the
    # backstop that keeps a dead wait from leaving a countdown ticking toward a
    # deadline nothing is waiting on, and drops any end request the tool never
    # collected so it cannot reach the next sleep. It also releases the
    # contested latch: that latch is deliberately turn-scoped, so this is the
    # ONLY thing that clears it. Only a turn that reached its ``try`` can have
    # run a wait: an exit above it leaves alone the wait state a sub-agent's
    # sleep keeps on this slot.
    if outcome is not None:
        slot._wait_state = None
        slot._end_wait_request = None
        slot._wait_contested = False
        slot._wait_queue_seen = frozenset()
        # Record this turn's auth outcome so the orchestrator _stage_loop, which
        # runs stages as separate _run_chat calls, can mirror this same "hold
        # the queue for post-login resume" guard on its end-of-plan handoff.
        slot._last_turn_auth_required = outcome.auth_required
    # (Re)arm the AutoNudge idle timer on EVERY exit: a turn that ends via
    # timeout, AcpProcessDied, AcpError or a cancel would otherwise orphan it.
    # Not for a turn the agent started: no loop sent its prompt, so it is none of
    # a loop's cycles, and the fire path cleared no due time for it.
    if turn_exit.actor != AGENT_STARTED_ACTOR:
        _notify_autonudge_turn_end(slot, **(outcome.nudge_facts if outcome is not None else {}))
    # Every exit, so an ended turn's entry never outlives it; one with no outcome landed nothing.
    facts = outcome.nudge_facts if outcome is not None else {}
    _notify_watch_turn_end(slot, landed=outcome is not None and turn_exit.landed, facts=facts)
    # The live browser card's turn ends with the agent's: the screencast stops,
    # the input lock opens and the card folds to its done line. The turn was
    # opened by the first ``browser`` op (``handlers/browser_ops``), so a turn
    # that never browsed has no session here and this is a no-op. Whatever the
    # depth, the frame that runs this tail is the turn's end (a ``/prompts get``
    # re-entry runs it for its outer frame), except a monitor wake its gates
    # refused: it ran nothing, so it ended no turn.
    if not turn_exit.monitor_wake or turn_exit.reached_provider or turn_exit.depth == 0:
        _end_browser_live_turn(slot)
        # The Computer Use live stream reads the same end: a session drives only
        # while its turn is open.
        _end_computer_use_live_turn(turn_exit.live_turn)
        # So does the desktop agent's run: a running run is done when its turn ends and no
        # sub-agent it started still works.
        # Not while the queue head is this turn's own retry (a throttle or a
        # transient error requeues it): that is the same turn again, and the
        # cycle's end ends the run if the retry does not start.
        if not _is_own_recovery(slot._queue[:1], turn_exit.actor, turn_exit.turn_id):
            await _end_desktop_agent_turn(state, slot)
    # A monitor wake ends its turn too, once it reached the provider: a wake its
    # gates refused ran nothing and must not replace a report already pending.
    if turn_exit.depth == 0 or (turn_exit.monitor_wake and turn_exit.reached_provider):
        slot._turn_wrote_text = False
        # A crewmate's worker reports back to the crewmate's thread on its own.
        _note_mate_wakes(
            state,
            slot,
            _mate_report_text(outcome),
            quiet_end=outcome.quiet_end if outcome else False,
        )
        # A crewmate session owed a reload onto an updated spec while it was busy.
        from kiro_crew.dashboard.crewmate_worker_reload import note_turn_end

        note_turn_end(state, slot)
    if turn_exit.reached_provider:
        slot._cycle_reached_provider = True
    memory_admitted = (
        outcome.memory_admitted if outcome is not None else _memory_preparation_settled(state)
    )
    # After startup admission, the successor's own ACP attempt remains the
    # authority for a later sign-out. A turn cancelled while waiting on shared
    # preparation retains the queue instead of walking every item through the
    # same unfinished or cancelled gateway task.
    #
    # A recorded sign-in failure is the one other hold: the CLI is signed out,
    # so every queued prompt would fail identically. The queue is left intact
    # and resumes on the user's next send after they log in -- the no-loss rule,
    # without a readiness waiter to strand it.
    if slot._queue and not memory_admitted:
        # Refused or stopped at the admission seam: the queue behind this turn
        # is retained, so make sure preparation's completion starts it rather
        # than waiting for the user's next send.
        _arm_parked_queue_drain(state, slot, notice=False)
    if slot._responsive is not None and slot._responsive.owner is turn_exit.responsive_owner:
        slot._responsive.owner = None
        slot._responsive.cancel_grace()
    # The turn's rows are in the slot and its successor has not started, so a read
    # made on this frame returns the reply and turn N's frame precedes turn N+1's.
    result = announce_turn_end(state, slot, turn_exit)
    _note_owner_wake_end(state, slot, turn_exit, result)
    if turn_exit.turn_no is not None:
        # The live turn stream ends with the turn's own result, after its rows.
        from kiro_crew.dashboard import crew_api_chat_stream

        result = crew_api_chat_stream.close_turn(state, slot.key, turn_exit.turn_no, result)
    if result is not None and turn_exit.turn_no is not None:
        # Queued here, in turn order, and written off the loop: turn N's event is
        # on the Crew API's streams before turn N+1's, and nothing here can stop
        # the hand-off below.
        # It first opens a chat the list events have not opened yet.
        from kiro_crew.dashboard import crew_api_chat_turn_events

        crew_api_chat_turn_events.publish_chat_turn_end(state, slot, turn_exit.turn_no, result)
        # The chat's own stream: ``message.created`` when the turn wrote a reply,
        # then ``turn.completed``, after the instance stream's end on the same chain.
        from kiro_crew.dashboard import crew_api_chat_events

        crew_api_chat_events.turn_ended(
            state,
            slot,
            turn_exit.turn_no,
            result,
            replied=bool((_mate_report_text(turn_exit.outcome) or "").strip()),
        )
    generation = getattr(slot, "_turn_generation", None)
    await _hand_off_queue(
        state,
        slot,
        drain=memory_admitted and not signout_hold_active(slot) and not setup_failed,
        allow_automatic_successor=memory_admitted and not setup_failed,
        predecessor_actor=turn_exit.actor,
        predecessor_turn_id=turn_exit.turn_id,
    )
    # Taken off the record, which the turn holds too: the cycle would keep an ended turn
    # and its client alive until a collection.
    turn, turn_exit.turn = turn_exit.turn, None
    # After the hand-off: a chat whose next turn started has not stopped.
    if getattr(slot, "_turn_generation", None) == generation:
        _notify_turn_tail(state, slot, turn_exit, turn)


def _hand_off_unstarted_turn(
    state: DashboardState,
    slot: _ChatSlot,
    task: "asyncio.Task",  # type: ignore[type-arg]
) -> None:
    """End the queue cycle of a dispatch that held *slot* but never started its turn.

    Every ``_run_chat`` exit hands the queue off (:func:`_end_turn_tail`), but a
    dispatch can end without entering ``_run_chat``: a dashboard monitor wake
    refused before its runner (``nudge_dashboard_fire._run_dashboard_turn``), or
    an unattended turn whose wait for a background-turn permit gave up or was
    cancelled (``DashboardState.run_background_turn``). It held ``slot.task``
    while it waited, so a send queued behind it; without this, that entry waits
    for the next send (on an app-owned slot with no other sender, indefinitely)
    and the cycle never sends ``chat_done``.

    Called from the dispatch's done callback (``turn_dispatch.spawn_guarded_turn``),
    so *task* has ended. Owed only while *task* still holds ``slot.task``, the
    exit marked its turn unstarted (``turn_dispatch.mark_turn_unstarted``), no
    send has reserved the floor, and the slot is still the registered, open,
    local one. Never while the gateway is going away: the queue stays for the
    history save, as the parked drain leaves it. The cycle's end runs on a task
    that takes ``slot.task`` before this returns, as :func:`_launch_synthesis`
    does, so a send arriving meanwhile queues behind it and
    :func:`_finish_queue_cycle` hands it the floor.
    """
    if (
        slot.task is not task
        or slot._unstarted_generation != slot._turn_generation
        # *task* has ended, so this reads a send's admission reservation.
        or slot.running
        or state._slots.get(slot.key) is not slot
        or slot.is_closing
        or slot.executor == "remote"
        or _gateway_shutdown_requested(state)
    ):
        return
    cycle_end = asyncio.create_task(_end_unstarted_cycle(state, slot))
    slot.task = cycle_end
    state._background_tasks.add(cycle_end)
    cycle_end.add_done_callback(state._background_tasks.discard)


async def _end_unstarted_cycle(state: DashboardState, slot: _ChatSlot) -> None:
    """The queue hand-off :func:`_end_turn_tail` gives a turn with no outcome, alone.

    The rest of that tail does not apply: no session was acquired, so there is
    no reset to consume, wait to retire or sign-in outcome to record, and the
    AutoNudge re-arm stays with the fire that dispatched the turn, which settles
    its own result. The holds are the tail's: memory preparation that is still
    running or did not succeed holds the queue and parks it for preparation's
    end, and a recorded sign-in failure holds it until the next send.
    """
    try:
        memory_admitted = _memory_preparation_settled(state)
        if slot._queue and not memory_admitted:
            _arm_parked_queue_drain(state, slot, notice=False)
        await _hand_off_queue(
            state,
            slot,
            drain=memory_admitted and not signout_hold_active(slot),
            allow_automatic_successor=memory_admitted,
        )
    except Exception:
        logger.warning(
            "queue hand-off after an unstarted turn failed for slot %s",
            slot.key,
            exc_info=True,
        )


#: Meta key on the error row of a turn that raised before its main ``try``. The
#: cycle still ends with a ``done`` row, so an HTTP reader that waits for
#: ``done`` reads this key to report the failure instead of an empty reply.
TURN_FAILED_META = "turn_failed"


def _note_failed_before_the_try(slot: _ChatSlot, turn_exit: _TurnExit) -> None:
    """Show the user an exit that raised before the turn reached its main ``try``.

    Nothing else answers it: the dispatcher only logs the exception."""
    from kiro_crew.dashboard import gateway_notice as gn

    if turn_exit.local_command:
        slot.append(
            "error",
            f"⚠️ `{turn_exit.local_command}` failed. The gateway log has the details.",
            "msg msg-err",
            meta={
                TURN_FAILED_META: True,
                **gn.gateway_notice_meta(
                    gn.GATEWAY_NOTICE_LOCAL_COMMAND_FAILED_BEFORE_START,
                    command=turn_exit.local_command,
                ),
            },
        )
    else:
        note_message_failed_before_start(slot, turn_failed=True)


def note_message_failed_before_start(slot: _ChatSlot, *, turn_failed: bool) -> None:
    """Append the error row of a message whose turn never started.

    Also posted when the idle sweep resets a session whose newest message has
    waited over a minute for its turn to take it (``session_events._on_idle_expired``).
    That turn may still run, so it passes ``turn_failed=False``: the row omits
    ``TURN_FAILED_META`` and a reply the turn goes on to give still answers."""
    from kiro_crew.dashboard import gateway_notice as gn

    meta = gn.gateway_notice_meta(gn.GATEWAY_NOTICE_TURN_FAILED_BEFORE_START)
    if turn_failed:
        meta = {TURN_FAILED_META: True, **meta}
    slot.append(
        "error",
        "⚠️ This message failed before it started. The gateway log has the details.",
        "msg msg-err",
        meta=meta,
    )


async def _turn_record_outcome(turn: _ChatTurn) -> None:
    """Hand back the session-switch lock and record the turn's outcome for its tail."""
    _directive_self_wake = turn._directive_self_wake
    _turn_flushed_visible_text = turn._turn_flushed_visible_text
    _turn_priority = turn._turn_priority
    _turn_tool_calls = turn._turn_tool_calls
    _turn_tool_identities = turn._turn_tool_identities
    slot = turn.slot
    state = turn.state
    turn_exit = turn.turn_exit
    # Cards registered in the process guard whose durable stamp this phase still
    # owes, started once the lock handback and outcome record below are done.
    _pending_merge_stamp: list[tuple[str, str]] = []
    if turn._drained_merge_contexts and not turn._merge_contexts_completed:
        if not _merge_cards_reached_the_model(turn):
            # The prompt never went out, kiro-cli did not keep it (a Stop,
            # an empty-response re-queue), or the session the next turn
            # runs on does not hold it: reset before the model finished
            # answering, discarded, or replaced after a runtime death
            # (``_native_session_lacks_the_prompt``). The next turn
            # re-sends it.
            _restore_consumed_merge_contexts(slot, turn._drained_merge_contexts)
        else:
            # The prompt was kept and the session the next turn runs on
            # still holds it, but the turn left before the landing write (a
            # backend error or an exception after output streamed), or a
            # landed turn's stamp was cancelled or did not land. Register
            # every card in the process guard synchronously -- that is the
            # replay guard a twin reads while the stamp is in flight -- and
            # leave the durable stamp to the tracked task started after the
            # lock handback and outcome record below: this phase and the ones
            # before it in _run_chat's finally let no cancel out ahead of them
            # (the stream's close holds its own), because it would skip them. A
            # later full save removes the hold with row proof.
            _pending_merge_stamp = _register_consumed_merge_contexts(
                state, turn._drained_merge_contexts
            )
    slot._inflight_merge_contexts = []
    if getattr(turn, "_desktop_run_told", ()) and _merge_cards_reached_the_model(turn):
        desktop_run.delivered(turn)
    # First: hand back the session-switch lock if this turn exited between
    # its acquire and its post-registration release. Before anything that
    # can await, and before _restore_refusal_fallback (chat_turn/model_fallback.py) takes the
    # same lock -- otherwise a turn that failed to register would block
    # every switch on its session until the gateway restarts.
    if turn._dispatch_lock_held:
        turn._dispatch_lock_held = False
        turn._dispatch_lock.release()
    # Second: record this turn's outcome for its tail. Everything the tail
    # needs is known by now, and any later step of _run_chat's finally can raise or
    # be cut short by a second cancel; recorded first, the exit guard then runs the
    # tail with THIS turn's policy rather than an early exit's.
    # The AutoNudge facts are the ones only this frame holds: what the turn
    # dispatched and what it answered. The wake judge's feedback loop labels
    # its own verdict from them -- a woken turn that changed nothing and
    # answered short is the quiet-cycle shape the judge should have
    # suppressed. The IDENTITIES go with the count because a count alone
    # cannot tell a read from a write, which made that label constant-true;
    # this is the same tuple the read-only-preparation check already reads,
    # so the names cost nothing extra to collect. None is retained: the
    # service reduces them to one boolean and two numbers. The landing includes
    # a quiet repeat whose cancelled prompt the provider confirmed it kept.
    # A synthetic completion settles the monitor but cannot label the verdict.
    turn_exit.outcome = _TurnOutcome(
        auth_required=turn._auth_required,
        memory_admitted=turn._memory_preparation_admitted,
        start_priority=_turn_priority,
        nudge_facts={
            "tool_calls": _turn_tool_calls,
            "tool_identities": tuple(_turn_tool_identities),
            "reply_text": turn.assistant_text if isinstance(turn.assistant_text, str) else "",
            "reply_flushed": _turn_flushed_visible_text,
            "nudge_turn": _directive_self_wake and turn._turn_landed,
        },
        quiet_end=turn._terminal_directive_applied
        and not strip_steering_markers(_turn_full_reply_text(turn)[0]).strip(),
        last_answer=next((s for s in reversed(_turn_reply_segments(turn)) if s.strip()), ""),
    )
    # Every turn end rewrites this, so it describes the newest turn: one that
    # took the arming result and ended successfully on reply text written
    # after its last tool call has written the consolidated report
    # (``_drop_single_turn_synthesis``, read only after the fire gate's store
    # read answers clear); a quiet end (``nothing_to_do``), a failed or refused
    # turn, or a turn whose only text is narration before a tool call has none.
    # ``turn.assistant_text`` is that trailing segment: every tool boundary
    # flushes and resets it, and the end-of-turn flush leaves it in place.
    # The final note also reaches a turn as a completion steered into it
    # (`completion_steer`).
    slot._synthesis_final_turn_ran = (
        (
            turn._incoming_message.rstrip().endswith(SUBAGENT_FINAL_COMPLETION_NOTE)
            or slot._turn_took_final_completion_steer
        )
        # Text written before a final steer answers what came before it: the cut
        # it owes (`_steer_break_owed`) clears only at text after it.
        and (not slot._turn_took_final_completion_steer or turn._steer_break_owed is None)
        and turn._turn_landed
        and turn._stop_class.is_success
        and isinstance(turn.assistant_text, str)
        and bool(turn.assistant_text.strip())
    )
    # Third: the durable consumption stamp this turn still owes -- after the
    # handback and the record above, so nothing this stamp does can cost
    # them, and in a tracked task because this phase awaits nothing. Its
    # retries are bounded; a card left unstamped re-delivers its context
    # once on the next restart.
    if _pending_merge_stamp:
        _schedule_consumed_merge_context_stamp(state, _pending_merge_stamp)
