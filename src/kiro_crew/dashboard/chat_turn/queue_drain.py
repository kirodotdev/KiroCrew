"""Draining a dashboard slot's queue into its next turn: delivery settlement, the memory-
preparation parking, the stall drain and the next queued turn itself."""

from __future__ import annotations

import asyncio
import inspect
import json
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.channel_prompt import PROMPT_ON_CHANNEL_META_KEY, batch_prompt_on_channel
from kiro_crew.dashboard.chat_delivery import (
    BACKGROUND_START_TASKS,
    EXPANSIONS_OFF_META_KEY,
    MIRROR_REPLY_ONLY_META_KEY,
    SOUND_AUTOMATION_META_KEY,
    START_BACKGROUND_META_KEY,
)
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY as _TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_delivery import (
    TURN_SOUND_AUTOMATION_ACTORS,
    attachment_meta,
    banner_meta,
    queue_entry_is_user_origin,
    queued_text_for_display,
    quote_meta,
)
from kiro_crew.dashboard.chat_paste_meta import PASTES_META_KEY, merged_pastes
from kiro_crew.dashboard.chat_title import RESTORED_TURN_META_KEY
from kiro_crew.dashboard.chat_utils import (
    AUTOMATION_NOTICE_KIND,
    COMPOSER_SEND_META,
    MCP_APP_MESSAGE_KIND,
    STEER_POSSIBLY_DELIVERED_META,
    SUBAGENT_DELIVERY_KINDS,
    TURN_END_WIRE_CLS,
    _remove_queued_by_id,
    app_inject_row,
    is_synthetic_payload_item,
    is_synthetic_recovery_item,
    is_system_injection_item,
    releases_past_subagent_hold,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTOMATION_STEER_META,
    CARRIED_USER_SEGMENT_META_KEY,
    GATEWAY_PROMPT_INJECT_KINDS,
    MENTION_TYPED_WORDS_META_KEY,
    REQUEUED_STEER_ROW_MID_META,
    RESOURCE_WAKE_KIND,
    TEXT_INJECTED_META_KEY,
    WIRE_AUTOMATION_META_KEY,
    resource_inject_row,
)
from kiro_crew.dashboard.recovery_replays import replays_of
from kiro_crew.dashboard.session_directive_apply import (
    REFUSAL_SELF_WAKE_META_KEY,
    REFUSAL_WAKE_LOOP_ID_META_KEY,
)
from kiro_crew.dashboard.slot_queue_repository import (
    APPROVAL_OPENER_KEY,
    RECOVERY_SENDER_KEY,
    RESTORED_QUEUE_KEY,
    RESTORED_SEND_CHOSEN_KEY,
    batch_channel_replies,
    batch_live_sender,
    source_channels_of,
)
from kiro_crew.dashboard.state import (
    CRON_NOTIFY_RE,
    SUBAGENT_COMPLETION_PREFIXES,
    _displaying_slot,
)
from kiro_crew.history_schema import DELAYED_DELIVERY_META_KEY, HUMAN_TURN_META_KEY
from kiro_crew.shared_crew.turn_sender import merge as merge_senders

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import (
        _PARKED_FOR_MEMORY,
        COMMANDS_OFF_META_KEY,
        CRON_NOTIFICATION_KIND,
        CRON_NOTIFY_PREFIX,
        SUBAGENT_COMPLETION_KIND,
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        _dequeue_next_message,
        _dequeue_next_system_message,
        _run_chat,
        append_and_surface,
        logger,
        redact_credentials,
        redact_exfiltration_urls,
        shutdown_event,
        signout_hold_active,
        spawn_guarded_turn,
    )
    from kiro_crew.dashboard.chat_turn.queue_hold import _throttle_hold, _user_hold
    from kiro_crew.dashboard.chat_turn.recipient import (
        MIRROR_ECHO_OWED_META_KEY,
        _batch_recovery_echo_owed,
    )
    from kiro_crew.dashboard.chat_turn.recovery import (
        _drop_revoked_replays,
        _forget_swept_replays,
        _purge_superseded_continuations,
    )
    from kiro_crew.dashboard.chat_turn.regenerate_swap import adopt_regenerate_target
    from kiro_crew.dashboard.chat_turn.steer_queue import (
        _actor_for_queue_items,
        _drop_stale_admissions,
        _drop_stale_health_notices,
        _drop_stale_resource_wakes,
    )
    from kiro_crew.dashboard.chat_turn.superseded_steer import (
        _carry_superseded_steer_meta,
        _requeued_steer_row,
        _retire_superseded_steer_row,
    )
    from kiro_crew.dashboard.chat_turn.turn_marker import _gateway_shutdown_requested


def _arm_queued_delivery_settlement(
    state: DashboardState,
    slot: _ChatSlot,
    task: "asyncio.Task",
    contents: list[str],
    consumed: list[bool],
) -> None:
    """Open the retention window on a drained completion once its turn has RUN.

    The gateway records the owed agent ids on the slot when it has to QUEUE a
    sub-agent completion (``GatewayOrchestrator._defer_queued_delivery`` in
    ``slack/gateway_runtime/subagent_injection.py``), keyed on the announce content, which is what keeps each ``result.txt`` alive for as long as
    the row waits. This is the other half — but it deliberately does not fire at
    dispatch.

    A ``delivered`` tombstone is durable and excludes the folder from restart
    orphan reconciliation, while a dispatched turn is not yet durable: the
    injected row is still being persisted and the model has not necessarily
    consumed the prompt. Writing the tombstone at dispatch would mean a crash in
    that window loses the completion for good (no queue row left, no folder to
    recover, and the result pruned one TTL later). Waiting for the task to finish
    makes the failure mode fail-safe instead: nothing is written, so the next
    start's reconciliation still sees the folder and re-delivers it.

    Nothing is settled until the model has CONSUMED the prompt, and that is the
    only condition. ``_run_chat`` handles a signed-out CLI, a dead provider,
    exhausted prompt-busy retries, a transient backend error and a stall by
    rendering a card and RETURNING NORMALLY, several of them after re-queueing the
    prompt itself for a later retry — so the task's outcome says nothing either way.
    *consumed* is the evidence that does: ``_on_complete`` (turn_stats) sets it on the provider's
    turn-complete event for a real end-of-turn, ``_run_chat`` on the first streamed token, and
    ``_on_tool_call`` (tool_rows) on a fired tool call. Those triggers are exactly the states
    in which the announce will NOT be replayed. An EMPTY response splits: the FIRST one
    re-queues this same announce verbatim and RETRACTS the report, so the clock
    waits for the replay that lands; the second re-queues a continuation instead
    and stays consumed.

    Consumption is one-way, so a turn cancelled or failed after it still settles:
    the result is in the model's context either way, and withholding the tombstone
    would have the next start re-announce a completion the parent already read.

    *consumed* is a cell owned by THIS armed turn, never slot-wide state: a turn's
    tail-drain starts its successor before the predecessor's callback runs, so a
    shared field would be reset by the successor and leave the earlier — already
    consumed — completion unsettled and re-injected after a restart. The tab
    route's failure notice reads this same cell (``_STARTED_TURN_CONSUMPTION``).

    An unconsumed turn settles nothing, which is the fail-safe side: the folder
    survives for the replay to read and the next start's reconciliation recovers
    it, where a premature tombstone would have the reaper delete a result the
    parent never saw.
    """

    def _on_turn_done(finished: "asyncio.Task") -> None:  # type: ignore[type-arg]
        # Consumption is the whole predicate, and it is one-way: once the model has
        # the prompt, nothing later un-delivers it. A turn cancelled or failed AFTER
        # that point (session close, shutdown, the turn ceiling) does not replay the
        # announce -- ``build_recovery_requeue`` switches to a continuation once
        # anything was emitted, a stop suppresses the requeue outright, and the
        # guarded-turn error path only renders a card -- so skipping settlement
        # there would leave a consumed result to be re-announced as an orphan by
        # the next start. The task's own outcome is therefore not consulted.
        if not consumed[0]:
            return
        try:
            owed = slot.take_pending_subagent_deliveries(contents)
        except Exception:
            logger.debug("Could not claim queued sub-agent delivery marks", exc_info=True)
            return
        if not owed:
            return
        # The manager owns the write: it holds each tombstone until that run's
        # teardown has finished, so one can never hide a child that is still being
        # killed from restart reconciliation. There is no second path -- the debt
        # only ever exists because the manager's own completion callback created
        # it, so a state without a manager cannot have one to settle. If the call
        # does not hand back a coroutine (a stubbed manager), skip rather than
        # invent a write that would bypass the teardown gate; the folder stays
        # recoverable by the next start's reconciliation.
        mgr = getattr(state, "subagents", None)
        settle = getattr(mgr, "settle_queued_delivery", None) if mgr is not None else None
        work = None
        if settle is not None:
            try:
                candidate = settle(owed)
            except Exception:
                logger.debug("Manager-side delivery settlement refused", exc_info=True)
            else:
                work = candidate if asyncio.iscoroutine(candidate) else None
        if work is None:
            logger.debug(
                "No sub-agent manager to settle queued delivery for %s; "
                "leaving the folder for restart reconciliation",
                owed,
            )
            return
        writer = asyncio.create_task(work)
        bg = getattr(state, "_background_tasks", None)
        if isinstance(bg, set):
            bg.add(writer)
            writer.add_done_callback(bg.discard)

    try:
        task.add_done_callback(_on_turn_done)
    except Exception:
        logger.debug("Could not arm queued sub-agent delivery settlement", exc_info=True)


def settle_drained_subagent_notices(state: Any, slot: Any, notices: list[str]) -> None:
    """Settle the delivery debt of notices drained from ``_pending_subagent_failures``.

    A notice whose run owes a ``delivered`` tombstone is recorded on the slot's
    ledger under its own text when it is queued, and that run's folder stays
    untombstoned until this settles, so a restart before it leaves the run to
    the next start's orphan reconciliation. The parent's turn that took the list
    calls this once the model has consumed its prompt (``_turn_settle_debts``
    in ``chat_turn/prompt_assembly.py``). The manager writes the tombstones on a
    tracked task, behind the same teardown gate as a queued announce. With no running
    loop (an app's synchronous ``discard_queued``) it claims nothing: the next start announces.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("No running loop to settle drained notices on; leaving them owed")
        return
    try:
        owed = slot.take_pending_subagent_deliveries(notices)
    except Exception:
        logger.debug("Could not claim drained sub-agent notice deliveries", exc_info=True)
        return
    if not owed:
        return
    mgr = getattr(state, "subagents", None)
    settle = getattr(mgr, "settle_queued_delivery", None) if mgr is not None else None
    work = None
    if settle is not None:
        try:
            candidate = settle(owed)
        except Exception:
            logger.debug("Manager-side notice settlement refused", exc_info=True)
        else:
            work = candidate if asyncio.iscoroutine(candidate) else None
    if work is None:
        logger.debug(
            "No sub-agent manager to settle drained notices for %s; "
            "leaving the folder for restart reconciliation",
            owed,
        )
        return
    writer = asyncio.create_task(work)
    bg = getattr(state, "_background_tasks", None)
    if isinstance(bg, set):
        bg.add(writer)
        writer.add_done_callback(bg.discard)


def read_tab_notices(
    state: Any, session_key: str
) -> tuple[list[str], Callable[[bool], None]] | None:
    """The sub-agent notices queued on the tab that shows *session_key*, for its turn.

    The builder's ``tab_notices_for_session``: a turn started in a channel
    conversation's own thread builds its prompt in ``build_message``, never in
    ``_turn_build_prompt``, so this is how it reads the queue a turn in the
    conversation's tab drains. Returns a copy of the notices and the call the turn's
    settle makes. They stay queued until that call says the turn landed, which takes
    them off the front and writes their delivery debts, so a turn that never landed,
    or never settled, leaves them for the next one. ``None`` when nothing is queued.
    The tab is the open one showing the session (``_displaying_slot``), so a Task
    Runner result chat and a workflow result tab drain their notices too. A note about an
    approval card says nothing of the call: the reader is the channel's sender.
    """
    from kiro_crew.dashboard.approval_news import for_turn
    from kiro_crew.messaging.link import channel_driver
    from kiro_crew.owner_actions import notes

    # An owner action's line kept for this session, or for the channel driving it.
    keys = [key for key in (session_key, channel_driver(session_key)) if key]
    slot = _displaying_slot(state, session_key)
    pending = getattr(slot, "_pending_subagent_failures", None)
    if not isinstance(pending, list):
        held = notes.take_held(state, keys)
        return held and (for_turn(held[0], chats_own=False), held[1])
    for key in keys:
        notes.adopt(state, slot, key)
    if not pending:
        return None
    notices = pending[:]

    def _settle(landed: bool) -> None:
        # Still at the front unless a turn in the tab drained them, which settles them.
        if landed and pending[: len(notices)] == notices:
            del pending[: len(notices)]
            settle_drained_subagent_notices(state, slot, notices)

    return for_turn(notices, chats_own=False), _settle


#: Where a requeue stamps the actor of the turn it is retrying. Re-exported from
#: ``chat_delivery``, which assembles queue-entry meta, so the producers that stamp
#: it and the drain below that reads it cannot drift onto two spellings.
TURN_ACTOR_META_KEY = _TURN_ACTOR_META_KEY


MEMORY_PREPARATION_PARKED_TEXT = (
    "ℹ️ Memory is still being prepared after the gateway restart. "
    "Queued messages will run when it is ready."
)


def _memory_preparation_pending(state: DashboardState) -> bool:
    """Whether the gateway's shared memory preparation is still running.

    A finished task (completed, failed or cancelled) is not pending: a failed
    or cancelled preparation is refused by the turn itself with its own error,
    which is a permanent answer rather than a wait.
    """
    task = getattr(state, "memory_startup_task", None)
    return task is not None and not task.done()


def _arm_parked_queue_drain(state: DashboardState, slot: _ChatSlot, *, notice: bool) -> None:
    """Record *slot* as parked on memory preparation and arm the drain.

    The first call per task adds the done-callback; later calls only record
    the slot. Only recorded slots are drained, so a queue this mechanism did
    not park (one restored from disk at boot, say) waits for its user's
    next send. With *notice*, the slot gets one notice row per
    task so the user can see why its queued cards are not running.
    """
    from kiro_crew.dashboard import gateway_notice as gn

    task = getattr(state, "memory_startup_task", None)
    if task is None or task.done():
        return
    parked = _PARKED_FOR_MEMORY.get(task)
    if parked is None:
        parked = {}
        _PARKED_FOR_MEMORY[task] = parked

        def _on_prepared(_done: Any) -> None:
            if not _parked_queue_drain_admitted():
                return
            drain = asyncio.ensure_future(_drain_parked_queues(state, list(parked)))
            state._background_tasks.add(drain)
            drain.add_done_callback(state._background_tasks.discard)

        task.add_done_callback(_on_prepared)
    noticed = parked.get(slot.key, False)
    parked[slot.key] = noticed or notice
    if notice and not noticed:
        slot.append(
            "notice",
            MEMORY_PREPARATION_PARKED_TEXT,
            "msg msg-info",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_MEMORY_PREPARING),
        )
        state.push_slots_update()


def _parked_queue_drain_admitted() -> bool:
    """Whether a parked queue may be dequeued now that preparation has ended.

    The task ending is not the same as memory being ready: a shutdown, a
    stopped startup or a recorded recovery failure all end it too, and each
    makes `_run_chat` refuse the turn after it has been popped. In those cases
    the queue stays as it is, so the history save keeps it for the next start.
    """
    if shutdown_event.is_set():
        return False
    from kiro_crew.memory_startup import MemoryStartupUnavailable, require_memory_prepared

    try:
        require_memory_prepared()
    except MemoryStartupUnavailable:
        return False
    return True


# Recovery turns and memory-ready callbacks inherit only their accepted card ids.
_RESTORED_DRAIN_IDS: ContextVar[dict[str, frozenset[str]]] = ContextVar(
    "restored_drain_ids", default={}
)

# An idle delivery collects the ids of the entries its drain started here, so it
# can tell its own entry starting from a sweep dropping it while another starts.
_STARTED_QUEUE_IDS: ContextVar[list[str] | None] = ContextVar("started_queue_ids", default=None)

# Beside those ids, each started entry's consumption cell, by entry id: the very
# cell ``_arm_queued_delivery_settlement`` reads, so the tab route's failure
# notice reads the evidence the ``delivered`` tombstone does. Only a turn the
# drain wired a consumption hook for has a cell.
_STARTED_TURN_CONSUMPTION: ContextVar[dict[str, list[bool]] | None] = ContextVar(
    "started_turn_consumption", default=None
)


async def _drain_parked_queues(
    state: DashboardState, slot_keys: list[str], *, signout_drain: bool = False
) -> None:
    """Start the next queued turn on each parked slot that is still idle.

    Runs once when memory preparation finishes. Each slot is re-checked under
    its own lock, the same guard the dispatch routes take, so a send or a
    Continue that landed in the meantime is never doubled: a running slot
    drains its own queue at its turn end. A slot that started closing after
    the caller scheduled this drain keeps its queue, so teardown never races
    a turn it would have to cancel.
    """
    for key in slot_keys:
        slot = state._slots.get(key)
        if slot is None or not slot._queue or slot.executor == "remote":
            continue
        try:
            async with slot._lock:
                if (
                    state._slots.get(slot.key) is not slot
                    or not slot._queue
                    or slot.running
                    or slot.is_closing
                    or slot._stop_state != "idle"
                    or (signout_hold_active(slot) and not signout_drain)
                ):
                    continue
                if not _memory_preparation_pending(state) and not _parked_queue_drain_admitted():
                    return
                started = await _start_next_queued_turn(state, slot, signout_drain=signout_drain)
            if started:
                state.push_slots_update()
        except Exception:
            logger.warning(
                "Could not drain the parked queue for slot %s after memory preparation",
                slot.key,
                exc_info=True,
            )


async def drain_idle_parent_queue_for_stall(state: DashboardState, parent_session_key: str) -> None:
    """Drain one idle parent slot's queue after its only live child stalled.

    ``subagents_hold_user_messages`` already lets a stalled child's queue drain,
    but that rule only fires when something *starts* a drain: the next user send,
    or a child's completion turn. A message queued BEFORE the reaper flagged the
    child ``stalled`` has neither — it sits until the next send or the 30-minute
    wall-clock reap. The ``subagent_stalled`` event is the missing trigger: when
    the flag is set, kick the parent slot's drain so the parked message starts.

    Resolves the parent slot and hands it to :func:`_drain_parked_queues`, which
    owns the lock-guarded, admission-checked drain: a send or Continue that
    landed meanwhile is never doubled, a running slot drains its own queue at its
    turn end, ``_start_next_queued_turn`` re-reads the hold so a live sibling
    keeps the queue parked, and a stall arriving mid-shutdown leaves the message
    queued rather than popping it into a refused turn.
    """
    from kiro_crew.dashboard.handlers.messaging import _slot_for_parent

    slot = _slot_for_parent(state, parent_session_key)
    if slot is None or not slot._queue or slot.executor == "remote":
        return
    await _drain_parked_queues(state, [slot.key])


def _turn_end_row(slot: _ChatSlot) -> "dict | None":
    """The row that says a turn ended there: the newest one the transcript keeps. A
    message that waits in the queue has a row too, which goes when it is sent."""
    from kiro_crew.dashboard.state import _TRANSIENT_ROLES

    return next((m for m in reversed(slot.messages) if m.get("role") not in _TRANSIENT_ROLES), None)


def _mark_turn_end(slot: _ChatSlot) -> None:
    """Mark on ``slot._pending`` that the turn that just ended is over.

    Pushed at a turn's end before the queue drain or the cycle's end writes
    anything (a held note, a drop notice, a successor's first row), never before
    a recovery the ending turn queued for itself. The end of the whole queue
    cycle is ``done``; this boundary is where an app's stream on a user's
    session stops (``chat_handlers.api_chat``), and every other reader skips it,
    so a repeated boundary is harmless.

    The newest row that stays takes the same mark (``meta.turn_end``, read by the page's live cards
    in ``endsRunTurn``). No row of the turn's own can say it: one of any kind, an error
    too, may be written while a turn goes on, and a reply's footer is also written on a
    turn whose own recovery then takes it up again. A turn that landed has the mark
    already (``turn_marker.land_turn_end``). A turn whose in-flight marker is kept did
    not end: the process is going away, and the next start says it was cut.
    """
    slot.push_wire_frame(TURN_END_WIRE_CLS, "")
    if slot._turn_in_flight_generation > 0 or _stamp_turn_end(slot) is None:
        return
    if slot._queue:
        _tell_turn_end(slot)


def _stamp_turn_end(slot: _ChatSlot) -> "dict | None":
    """Put the mark on the newest row that stays, and return that row."""
    row = _turn_end_row(slot)
    if row is None:
        return None
    meta = row.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    if not meta.get("turn_end"):
        row["meta"] = {**meta, "turn_end": True}
        slot._dirty = True
    return row


def _tell_turn_end(slot: _ChatSlot) -> None:
    """Patch the mark on that row of open pages, when another turn follows.

    They read it in the refresh that ``chat_done`` starts, but a turn with work behind it
    hands the slot on with no ``chat_done``. A repeated patch changes nothing.
    """
    row = _turn_end_row(slot)
    if row is not None and (row.get("meta") or {}).get("turn_end"):
        _patch_turn_end(slot, row, True)


def _patch_turn_end(slot: _ChatSlot, row: dict, ended: bool) -> None:
    mid = row["meta"].get("mid") or ""
    patch = {"slot": slot.key, "ts": str(row.get("ts") or ""), "mid": mid}
    state = getattr(getattr(slot, "_on_message", None), "__self__", None)
    if state is None or not (patch["ts"] or patch["mid"]):
        return
    try:
        state.broadcast_ws("chat_message_update", {**patch, "meta": {"turn_end": ended}})
    except Exception:
        # The stored row holds it; an open page reads it with its next refresh.
        logger.debug("a turn's end was not sent for slot %s", slot.key, exc_info=True)


_RECOVERY_TURN_META_KEY = "recoveryTurnId"


def _is_own_recovery(items: "list[dict]", predecessor_actor: str, predecessor_turn_id: str) -> bool:
    """Only a retry stamped by the exact ending turn continues its stream.

    Actor equality alone also admits an older, held retry of the same app.
    Missing or restored provenance cannot attest to this turn's identity.
    """
    return (
        bool(predecessor_actor)
        and bool(predecessor_turn_id)
        and len(items) == 1
        and is_synthetic_recovery_item(items[0])
        and not items[0].get(RESTORED_QUEUE_KEY)
        and isinstance(items[0].get("meta"), dict)
        and items[0]["meta"].get(_RECOVERY_TURN_META_KEY) == predecessor_turn_id
        and _actor_for_queue_items(items) == predecessor_actor
    )


#: Process-local key on a synthetic-recovery queue entry that is a verbatim
#: requeue of a sub-agent completion. Never persisted: a kinded entry is not
#: durable (``slot_queue_repository._is_durable_queue_entry``).
_REPLAYS_COMPLETION_KEY = "_replays_completion"

#: Process-local key on a synthetic-recovery queue entry that a loop's own cycle
#: queued for itself, or on a requeued automation steer (a loop's steered wake):
#: that loop's ``(id, config generation)``, so the turn's fault is charged to the
#: loop like the cycle it carries. Never persisted: it is not a durable queue key.
_RECOVERED_WAKE_KEY = "_recovered_wake"

#: Process-local key on a synthetic-recovery queue entry that a restored turn
#: queued for itself: the retry runs with ``_turn_provenance_restored`` like the
#: turn it repeats. Not :data:`RESTORED_QUEUE_KEY`, which holds an entry as an
#: unsent card. Never persisted: a kinded entry is not durable.
_RESTORED_RETRY_KEY = "_restored_retry"

#: Process-local key on a synthetic-recovery queue entry that a background job's wake Kiro
#: Crew started queued for itself: the retry runs with ``_job_wake`` too. Never persisted.
_JOB_WAKE_RETRY_KEY = "_job_wake_retry"


def idle_slot_admits_drain(state: DashboardState, slot: _ChatSlot) -> bool:
    """Whether an injector may start the queued head of an idle *slot* now.

    Read under ``slot._lock``. The slot is still the one registered under its
    key, owns no turn (its task, when set, is done), holds no send's admission
    reservation, is not closing, is not held for sign-in and has no Stop in
    flight. Shutdown and memory preparation are refused by
    :func:`_start_next_queued_turn` itself.
    """
    task = slot.task
    return (
        state.get_slot(slot.key) is slot
        and not slot.running
        and (task is None or task.done())
        and not slot._turn_admission_reserved
        and not slot.is_closing
        and not signout_hold_active(slot)
        and not slot._stopping
        and slot._stop_state == "idle"
    )


def subagents_hold_user_messages(state: DashboardState, session_key: str) -> bool:
    """Whether a live child of *session_key* should keep user messages queued.

    A child the reaper has flagged ``stalled`` (see
    ``_maybe_flag_stall_impl``) does not hold the queue: a child that died
    before its completion path ran never sets ``done``, so counting it parks
    every user message until the wall-clock timeout. The flag clears when the
    child streams again, and the hold with it.

    A child parked on its spawn approval does not hold either. It has no
    process, and the reaper never flags it stalled, so an unanswered card
    would otherwise park every user message indefinitely. Once approved it
    holds like any running child.
    """
    subs = state.subagents
    if subs is None:
        return False
    agents = subs.running_agents_for(session_key) or []
    return any(
        not (isinstance(a, dict) and (a.get("stalled") or a.get("awaitingSpawnApproval")))
        for a in agents
    )


def _record_queued_crew_steers(state: DashboardState, consumed: list[dict]) -> None:
    """Record the person's queued steers into a Crew Mode worker as they are delivered.

    A send the person typed into a busy worker is queued with ``(root, worker)``
    on its entry (``crew_steer.mark_crew_steer``). The ``steer`` event is written
    HERE, when the drain hands the entry to the worker, from the entry's text as it
    is now (an edit while queued is what the worker gets), so a cancelled entry
    records nothing. Off the drain's path: a tracked task, and a fault never
    blocks the turn. The marker is in memory only, so an entry a restart restores
    is delivered and never recorded.
    """
    from kiro_crew.dashboard.chat_handlers import CREW_STEER_QUEUE_KEY

    for item in consumed:
        marker = item.pop(CREW_STEER_QUEUE_KEY, None)
        if not (isinstance(marker, tuple) and len(marker) == 2):
            continue
        root, worker = marker
        text = item.get("content")
        if not isinstance(text, str) or not text:
            continue
        try:
            from kiro_crew.dashboard.chat_handlers import record_crew_steer_later

            # The one ordered path every steer record takes, so this one lands
            # after the worker's earlier steers and a failure reaches the composer.
            record_crew_steer_later(state, root, worker, text)
        except Exception:
            logger.warning("crew steer: a queued steer was not recorded", exc_info=True)


def _next_queued_is_recovery_continuation(slot: _ChatSlot) -> bool:
    """Whether the head of the queue continues THIS turn rather than succeeding it.

    A recovery re-queue (a continuation or a false-tool-blocker replay): the reply
    it produces is the one a pending boundary CLOSES, not the first row of the next
    unit of work. Releasing a held marker ahead of it would therefore place the
    boundary one row too early, and permanently — the row is in the transcript.

    Distinct from the origin-tag withhold beside it, which asks whether the successor
    is a USER turn. A cron notification IS a successor whose rows a boundary precedes;
    this one is not a successor at all.
    """
    if not slot._queue:
        return False
    return is_synthetic_recovery_item(slot._queue[0])


async def _start_next_queued_turn(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    allow_user_during_subagents: bool = False,
    signout_drain: bool = False,
    required_queue_id: str | None = None,
    predecessor_actor: str = "",
    predecessor_turn_id: str = "",
    end_batch: bool = False,
    before_dispatch: Callable[[], bool] | None = None,
) -> bool:
    """Dequeue and start one ready Kiro turn, preserving queue semantics.

    ``allow_user_during_subagents`` is the explicit queued-card Run-now path. It
    bypasses only the child-work hold; an active stage still owns dispatch.
    ``required_queue_id`` binds the action to the selected card after admission
    revalidation, so a stale click never starts a different queued message.
    ``predecessor_actor`` and ``predecessor_turn_id`` identify the ending turn,
    so only a recovery stamped by that exact turn avoids a new-turn boundary
    (:func:`_mark_turn_end`). ``end_batch`` says the caller read the synthesis
    fire gate as ``clear`` with the floor held, so a user message drained here
    also zeroes the batch's completion-turn count; the drain itself reads no
    store.
    """

    from kiro_crew.dashboard import gateway_notice as gn

    # Nothing starts while the process is going away. The successor would write
    # its own in-flight marker before the session gate refuses it, and that marker
    # is what the next start reads in place of the ending turn's: the restart would
    # show the recovery's row, not the cut reply. The queue stays as it is, so the
    # history save keeps it for the next start, as the parked drain already does.
    # A closing chat is the same: its session is about to go, so a turn started here
    # is cut off, and the close's own save keeps the queue for when it is opened again.
    if _gateway_shutdown_requested(state) or slot.is_closing:
        return False

    # After a person's Stop no sub-agent report starts a turn: each waits aside for
    # the tab's next turn (``stop_report_hold``).
    from kiro_crew.dashboard import stop_report_hold

    if stop_report_hold.set_aside(state, slot):
        state.push_slots_update()

    # A conductor mode "Pause all" holds the root and every member it stopped: the
    # queue stays as it is until Resume all (or the member's own Continue) lets it go.
    # Imported here: this module's functions run on the composing module's globals.
    from kiro_crew import crew_pause

    # While that Resume still owes the stopped turn, automatic entries wait behind it.
    if slot._queue and (crew_pause.holds_queue(slot) or _throttle_hold(state, slot)):
        return False

    # A drain that follows a turn's end marks that end before it writes anything:
    # the drop notices, the held-note flush and the cancellation notices below
    # belong to what comes next, not to the turn that ended. Held back only while
    # the queue head is that turn's own recovery; the dequeue re-decides then.
    turn_ended = False
    if predecessor_actor and not _is_own_recovery(
        slot._queue[:1], predecessor_actor, predecessor_turn_id
    ):
        _mark_turn_end(slot)
        turn_ended = True

    # Ahead of any dequeue: while the gateway's memory preparation is still
    # running, a dispatched turn only waits at `_run_chat`'s admission seam and,
    # past its grace period, is refused. Popping the entry and writing its row
    # first would consume input that never runs, so leave the queue as it is
    # (cards stay visible, order unchanged) and let the preparation task's
    # completion drain it (`_arm_parked_queue_drain`).
    if slot._queue and _memory_preparation_pending(state):
        _arm_parked_queue_drain(state, slot, notice=True)
        return False

    # A card whose parked Shared Crew work a person stopped never runs. This and
    # the read after it are the only awaits in the drain that suspend, so they come
    # before the sweep below: every decision from there to the dequeue reads the
    # slot as it is at the pop.
    from kiro_crew.shared_crew.admission_entry import queued_work_ids
    from kiro_crew.shared_crew.admission_gate import installed_service

    service = installed_service()
    if service is not None:
        for item in list(slot._queue):
            work_ids = queued_work_ids([item])
            if work_ids and await service._cancelled_parked(work_ids) is not None:
                slot.queue_remove_by_id(item["id"])
                state.broadcast_ws("queue_pop", {"slot": slot.key, "queue_id": item["id"]})

    # What the store says of the webhook connections the queue names, for the two
    # sweeps below. Read last, so access cut during the probes above is seen. A turn
    # another drain started while the file was read runs first: this queue drains at
    # its end.
    from kiro_crew.dashboard import webhook_queue

    task_before = slot.task
    connections = await webhook_queue.read_connections(slot)
    if connections and (slot.task is not task_before or slot.is_closing):
        return False

    # Queued app text cannot be re-admitted on an ordinary reopened slot.
    # Automatic drains have no HTTP caller: settle the refused card with the
    # same notice, so it cannot hold a new message the owner typed behind it.
    from kiro_crew.dashboard.crew_api_app_turn import (
        APP_ROW_REPLAY_CODE,
        APP_ROW_REPLAY_MESSAGE,
        app_row_replay_refused,
    )

    refused_selected = False
    for item in list(slot._queue):
        if app_row_replay_refused(slot, item):
            refused_selected |= item.get("id") == required_queue_id
            slot.queue_remove_by_id(item["id"])
            state.broadcast_ws("queue_pop", {"slot": slot.key, "queue_id": item["id"]})
            slot.append("error", APP_ROW_REPLAY_MESSAGE, meta={"code": APP_ROW_REPLAY_CODE})
    if refused_selected:
        state.push_slots_update()
        return False

    # Then, before anything else reads the queue: re-assert each entry's
    # admission-time containment and drop every entry that has stopped
    # qualifying.
    # Everything below — the note flush peeking at queue[0], the user-intervention
    # purge, the dequeue itself — must see only entries that may still deliver.
    _drop_stale_admissions(state, slot, selected_id=required_queue_id)
    _drop_stale_resource_wakes(state, slot)
    webhook_queue.drop_ended(state, slot, connections)
    # The sweep may have dropped that recovery, leaving a new turn at the head.
    if (
        predecessor_actor
        and not turn_ended
        and not _is_own_recovery(slot._queue[:1], predecessor_actor, predecessor_turn_id)
    ):
        _mark_turn_end(slot)
        turn_ended = True

    # The admission sweep above (and any other queue removal) can drop a
    # replay's entry WITHOUT touching the ledger, and the empty-queue early return
    # below would skip the re-checks entirely: forget such a record here, before
    # the queue is read for dispatch, so a later entry cannot inherit it.
    _forget_swept_replays(slot)

    # The promise-only recovery continuation is queue_insert(0)'d at
    # the promising turn's completion, but a Stop, a queued user follow-up, or a
    # late steer can intervene afterward. `_requeue_unconsumed_steers` degrades an
    # unconsumed steer to a queue card at the HEAD in _run_chat's finally BEFORE
    # this drain, pushing the continuation to position 1: the steer dequeues and
    # runs first, and the orphaned continuation would then dispatch the announced
    # action on a LATER drain, when the intervention signal is already gone. So
    # purge every promise-only continuation from the queue UP FRONT whenever ANY
    # user intervention is present — a stop, a pending steer, or any non-synthetic
    # (user-authored) queue item — BEFORE the dequeue, so an orphaned continuation
    # can never survive a turn to dispatch later. No await before the decision =>
    # atomic on the single event loop.
    #
    # Identity is STRUCTURAL, never content alone. Fixed runner-authored
    # continuations require a synthetic payload plus one of their fixed bodies. The
    # dynamic false-blocker replay carries ORIGINAL user text, so its unforgeable
    # dedicated kind is the purge marker. A user pasting either body or choosing
    # the same words carries neither structural marker and is never purged.
    #
    # A Stop pressed AND resolved back to idle in the post-turn awaits (between the
    # continuation's enqueue and this drain) is invisible to `_should_suppress_requeue`
    # / `_stopping` (both snap back to idle), so compare the monotonic stop counter
    # against its value AT ENQUEUE (the continuation record in `slot.replays`): any
    # increment means a Stop happened while the continuation waited, and the
    # announced action must not be dispatched.
    # Same comparison for the session-scoped count: a stop issued on a linked
    # channel surface moves only that one.
    superseded = bool(slot._queue) and await _purge_superseded_continuations(state, slot)
    # The purge may have dropped that recovery too: the boundary goes before the flush.
    if (
        predecessor_actor
        and not turn_ended
        and not _is_own_recovery(slot._queue[:1], predecessor_actor, predecessor_turn_id)
    ):
        _mark_turn_end(slot)
        turn_ended = True

    # Above the dequeue, so a held note lands before this turn's user row. Read after the
    # purge, which can drop a recovery (it continues this turn, so nothing is due before it).
    held_for_recovery = _next_queued_is_recovery_continuation(slot)
    if not held_for_recovery:
        # Notes wait out a tagged successor (cron, runner prompt); a marker is a boundary.
        structural_next = bool(slot._queue and slot._queue[0].get("kind"))
        try:
            slot.flush_deferred_notes(markers_only=structural_next)
        except Exception:
            # A raise here would strand the queued work, so the held rows wait instead.
            logger.warning(
                "flush_deferred_notes failed before the queue drain for slot %s",
                slot.key,
                exc_info=True,
            )

    if not slot._queue or superseded:
        return False

    # The self-queued replays (the model-access swap, the lost-session reconnect,
    # the image-history recovery and the content-filter retry) carry the same
    # hazard on their own records: each was queued at index 0 BEFORE any Stop or
    # correction that landed while it waited, and the awaits that follow some of
    # their enqueues (a session reset, a conversation discard) are exactly the
    # window a soft Stop lands in, one that preserves the queue and leaves
    # `_stopping` back at idle. A mid-episode session rebind is not among the
    # stop/user-input signals the continuation guard above gates on, so this
    # runs at the top level of the drain. Each is identified by its queue id --
    # the content is the user's own words or a recovery prompt, never a fixed
    # text -- and dropped when the ledger revokes it.
    if await _drop_revoked_replays(state, slot):
        return False

    # A subscription removal or pause can commit during any await since the first
    # sweep, so this last synchronous point before the dequeue checks the wakes again,
    # and with them a health notice whose child ended or resumed while it waited.
    _drop_stale_resource_wakes(state, slot)
    webhook_queue.drop_ended(state, slot, connections)
    _drop_stale_health_notices(state, slot)
    accepted = _RESTORED_DRAIN_IDS.get().get(slot.key, frozenset())
    if not webhook_queue.hold_unread(state, slot, connections, required_queue_id, accepted):
        return False
    if not slot._queue:
        return False

    # Asked again after the parked-work probes above: a Pause all published
    # during them holds this drain too, with the queue left as it is. So does a close
    # that began during them.
    if slot.is_closing or (slot._queue and crew_pause.holds_queue(slot)):
        return False

    try:
        from kiro_crew.config import load_memo

        merge = load_memo.memoized(
            "dashboard.merge_queued_messages",
            KiroCrewConfig.load,
            lambda cfg: cfg.dashboard.merge_queued_messages,
        )
    except Exception:
        logger.warning(
            "Failed to load config; falling back to sequential dequeue",
            exc_info=True,
        )
        merge = False

    from kiro_crew.dashboard import responsive_chat

    priority_id = responsive_chat.first_priority_id(slot)
    if priority_id and (slot._stopping or slot._stop_state != "idle"):
        return False
    # Picked here rather than asked for by a card: the person's waiting sends
    # are one conversation, so a leading run of them drains as one turn.
    hold = _user_hold(
        state,
        slot,
        allow_user_during_subagents=allow_user_during_subagents,
        signout_drain=signout_drain,
        required_queue_id=required_queue_id,
        priority_id=priority_id,
    )
    teardown_held, edit_held, auto_priority = hold.teardown, hold.edit, hold.auto_priority
    required_queue_id, allow_user_during_subagents = hold.required_queue_id, hold.allow_user
    explicit_request, hold_users = hold.explicit, hold.users
    restored_ids = _RESTORED_DRAIN_IDS.get().get(slot.key)
    if restored_ids is not None and not required_queue_id and not hold_users:
        # The opening sweep left every unsent restored card unjudged, and the
        # restore path stripped its containment snapshot. Judge the card picked
        # here against this slot's current constraints before it runs: a card
        # the sweep drops is gone, and the next eligible entry is picked.
        while True:
            required_queue_id = next(
                (
                    item["id"]
                    for item in slot._queue
                    if (not item.get(RESTORED_QUEUE_KEY) or item["id"] in restored_ids)
                    and not webhook_queue.is_held(item)
                ),
                None,
            )
            if required_queue_id is None:
                return False
            _drop_stale_admissions(state, slot, selected_id=required_queue_id)
            _forget_swept_replays(slot)
            if any(item.get("id") == required_queue_id for item in slot._queue):
                break

    if required_queue_id and hold_users:
        # The hold dequeues only entries it releases, so a held card could start
        # a different entry than the one asked for: that card stays queued. A
        # card the hold releases (the session's own composer send) runs, and
        # promotion below puts it first so the hold's dequeue takes exactly it.
        # An open editor's or a deferred discard's hold releases no composer
        # send: only Run now passes the editor, and ``edit_held`` is already False
        # for that; the discard's dequeue is system-only.
        _required = next((q for q in slot._queue if q.get("id") == required_queue_id), None)
        if (
            _required is None
            or edit_held
            or teardown_held
            or not releases_past_subagent_hold(_required)
        ):
            return False
    if required_queue_id and not slot.queue_promote_by_id(required_queue_id):
        return False
    # The caller's last word (a worker's sign-in resume claims its pick here), after the
    # one suspending await and every sweep, with no await before the dequeue below.
    if before_dispatch is not None and not before_dispatch():
        return False
    if hold_users:
        # Sub-agent completions / recovery still flow while user messages wait.
        # Under the teardown hold the selection narrows to structurally tagged
        # injections: the sub-agent hold also releases a queued steer, which is
        # a person's words and would be answered by the conversation they asked
        # to drop. An open editor's hold narrows it the same way: a composer send
        # waits behind the card being edited, whatever its mark.
        next_msg, consumed = _dequeue_next_system_message(
            slot, system_only=teardown_held or edit_held
        )
    elif auto_priority and (run := responsive_chat.dequeue_waiting_run(slot)) is not None:
        next_msg, consumed = run
    elif not required_queue_id and any(item.get(RESTORED_QUEUE_KEY) for item in slot._queue):
        # Restored entries are handed back as cards the user sends, edits or
        # deletes: their turn may have run un-persisted, so no drain resends
        # them on its own (a turn's end, a Resume's recovery). Only a card the
        # user sent runs one: named here (``required_queue_id``), or marked
        # chosen by a "run this next" that stopped a running turn. Entries
        # queued in this process still drain, in order, past the waiting cards.
        # Judge the entry picked here against the slot's current constraints,
        # with no await between that check and the pop; an entry the check
        # drops is gone and the next one is picked.
        while True:
            live = next(
                (
                    i
                    for i, item in enumerate(slot._queue)
                    if (not item.get(RESTORED_QUEUE_KEY) or item.get(RESTORED_SEND_CHOSEN_KEY))
                    and not webhook_queue.is_held(item)
                ),
                None,
            )
            if live is None:
                break
            picked_id = slot._queue[live].get("id")
            _drop_stale_admissions(state, slot, selected_id=picked_id)
            _forget_swept_replays(slot)
            live = next(
                (i for i, item in enumerate(slot._queue) if item.get("id") == picked_id), None
            )
            if live is not None:
                break
        if live is None:
            next_msg, consumed = None, []
        else:
            popped = slot.queue_pop(live)
            next_msg, consumed = popped["content"], [popped]
    else:
        # ``required_queue_id`` is an explicit request to run exactly one card.
        # Promotion selects it; merging here would consume unrelated queued user
        # prompts in the same turn and falsely acknowledge work the user did not
        # choose.
        # Restored entries have no trustworthy actor. Drain sequentially while
        # any remain, so their title exclusion never swallows fresh user words
        # and a fresh row never launders restored text into a title prompt.
        next_msg, consumed = _dequeue_next_message(
            slot,
            merge_enabled=merge
            and not required_queue_id
            and not any(item.get(RESTORED_QUEUE_KEY) for item in slot._queue),
            selected=explicit_request,
        )
    if next_msg is None:
        return False
    started_queue_ids = _STARTED_QUEUE_IDS.get()
    if started_queue_ids is not None:
        started_queue_ids.extend(item["id"] for item in consumed)
        # The turn spawned below copies this context, and its own drains report to nobody.
        _STARTED_QUEUE_IDS.set(None)
    started_consumption = _STARTED_TURN_CONSUMPTION.get()
    if started_consumption is not None:
        _STARTED_TURN_CONSUMPTION.set(None)
    _record_queued_crew_steers(state, consumed)

    # A successor turn is now certain to dispatch (every no-successor path above
    # already returned False), so the predecessor turn's assistant bubble must be
    # finalized on the clients NOW, before the successor's row and first chunk
    # reach them. The end-of-turn flush suppresses ``chat_segment``
    # (``broadcast=False``), deferring the finalize to the ``chat_done`` that
    # ``_finish_queue_cycle`` emits -- but on this path no ``chat_done`` follows.
    # The flush's ``slot.append`` does emit a ``chat_message{role:assistant}``
    # frame whose reducer branch also finalizes, but that frame is CONDITIONAL:
    # suppressed while an HTTP SSE reader drains the slot (``_has_reader``),
    # absent when the turn's final segment is empty (text already flushed at a
    # tool boundary), and droppable client-side by the mid-keyed redelivery
    # guard. Without an unconditional finalize the successor's chunks append
    # into the still-open ``streaming`` row: two turns render as one bubble,
    # and a line-final ``[OPTIONS: ...]`` marker in the first turn loses its
    # end-of-line anchor and degrades to prose. ``chat_segment`` is that
    # unconditional finalize, and it is idempotent on the reducer (no live
    # ``streaming`` row -> no-op), so clients that already finalized are
    # unaffected. The queue-empty and dropped-entry paths keep
    # ``_finish_queue_cycle``'s ``chat_done`` as their sole finalizer -- no
    # double finalize on any path.
    state.broadcast_ws("chat_segment", {"slot": slot.key})

    is_recovery = any(is_synthetic_recovery_item(item) for item in consumed)
    # Orthogonal to `is_recovery`, which decides how the row renders: this decides
    # whether the runner may mirror the text to a linked thread as user speech.
    # They diverge on a recovery that replays the user's own message.
    synthetic_payload = any(is_synthetic_payload_item(item) for item in consumed)
    is_system_injection = any(is_system_injection_item(item) for item in consumed)
    # Before the successor writes its first row, unless the drain's top already
    # marked it. A recovery the ending turn queued for itself is the same turn
    # retried, so its reply belongs before the boundary.
    if not turn_ended and not _is_own_recovery(consumed, predecessor_actor, predecessor_turn_id):
        if is_recovery and not predecessor_turn_id:
            # Held since that turn ended (a sign-in): it goes on with it, so no row says so.
            slot.push_wire_frame(TURN_END_WIRE_CLS, "")
        else:
            _mark_turn_end(slot)
            _tell_turn_end(slot)
    if held_for_recovery and not is_recovery:
        # The recovery held for above was dropped, so the hold is due after the
        # ending turn's boundary and ahead of the entry that actually runs.
        dispatched_structural = bool(consumed and consumed[0].get("kind"))
        try:
            slot.flush_deferred_notes(markers_only=dispatched_structural)
        except Exception:
            logger.warning(
                "flush_deferred_notes failed before the dispatched turn for slot %s",
                slot.key,
                exc_info=True,
            )
    from kiro_crew.dashboard import approval_opener

    approval_opener.narrow_queued(slot, consumed)
    directive_user_origin = bool(consumed) and all(
        item.get("_directive_user_origin") is True for item in consumed
    )
    # Channel authority is the narrower credential boundary. If batching combines
    # channel and dashboard entries, the whole turn must retain that boundary so a
    # directive derived from either message cannot inherit dashboard-owner secrets.
    directive_channel_origin = bool(consumed) and any(
        item.get("_directive_channel_origin") is True for item in consumed
    )
    # The owner mark reduces like the user one: EVERY consumed entry must carry
    # it, since a batch that folds another dashboard user's words in with the
    # owner's would otherwise run them under the owner's crew-read authority.
    directive_owner_origin = bool(consumed) and all(
        item.get("_directive_owner_origin") is True for item in consumed
    )
    # A batch of the owner's and teammates' words holds the owner's turn rights in a
    # session (``turn_entry`` adopts it): every entry is one or the other, and the
    # turn names every teammate whose words it runs, each checked at every tool call.
    directive_teammate_origin = (
        merge_senders(*(item.get("_directive_teammate_origin") for item in consumed))
        if bool(consumed)
        and not directive_owner_origin
        and all(
            item.get("_directive_owner_origin") is True
            or bool(merge_senders(item.get("_directive_teammate_origin")))
            for item in consumed
        )
        else ()
    )
    if slot._stopping and not is_system_injection:
        slot.append(
            "error",
            "⟳ Session reset — processing next message with conversation history",
            "msg msg-err",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_RESET_CONTINUING),
        )
        slot._stopping = False

    # The session's own human's queued text is delivered AS TYPED, the same rule
    # an ordinary idle send and a steer already follow: a `role == "user"` row is
    # stored and served unredacted (chat_persistence), and here the drained entry
    # becomes BOTH that row and the turn's LLM input, so redacting it would strip
    # a link the human pasted from the model that a straight send would receive.
    # `queue_entry_is_user_origin` is the exact discriminator the pending card
    # uses: user-stamped, not channel-stamped, and carrying no
    # producer `kind` -- so a cron / subagent / MCP-app / peer / disk-restored
    # entry (none of them the reader's own words) never reaches this arm and is
    # redacted as before. A merge folds only user sends together, so requiring
    # EVERY consumed entry to qualify keeps a mixed batch on the redacted path.
    deliver_as_typed = bool(consumed) and all(queue_entry_is_user_origin(item) for item in consumed)
    if not deliver_as_typed:
        next_msg, _ = redact_exfiltration_urls(next_msg)
        next_msg, _ = redact_credentials(next_msg)
    # An entry an app sent is never a cron or sub-agent event, whatever its text
    # opens with: the actor comes from the enqueue-time kind or stamp, the same
    # structural source the MCP-App case below reads. Nor is a restored entry:
    # only plain prompts persist (`slot_queue_repository._is_durable_queue_entry`),
    # and the restore drops the actor stamp, so the text is all that is left and
    # it cannot name an event.
    _not_an_event = (
        _actor_for_queue_items(consumed) in ("app", "resource")
        or any(item.get(RESTORED_QUEUE_KEY) for item in consumed)
        or any(responsive_chat.priority_entry(item) for item in consumed)
    )
    is_cron = not _not_an_event and next_msg.startswith(CRON_NOTIFY_PREFIX)
    is_subagent = not _not_an_event and next_msg.startswith(SUBAGENT_COMPLETION_PREFIXES)
    # STRUCTURAL, not prefix: an MCP-App message's text is app-authored, so
    # deriving its row from the text would let (and did let) it fall through to
    # role "user" — persisted and broadcast as human speech — while the
    # idle-slot twin writes an `inject` row with `injectKind: mcp_app`. The
    # enqueue-time kind is the unforgeable source (a user typing the banner
    # text has no kind tag and still correctly drains as user speech). An app
    # message never merges (it is a system-injection kind, so the merge stops
    # at it), so `consumed` holds it alone.
    is_app_message = any(item.get("kind") == MCP_APP_MESSAGE_KIND for item in consumed)
    # A queued MCP resource-subscription wake: the same structural rule as the app
    # message above, for the same reason (its URI is server-written).
    is_resource_wake = any(item.get("kind") == RESOURCE_WAKE_KIND for item in consumed)
    # A re-routed automation refusal (``session_directive_apply``): structural
    # kind, like the app message above, so it drains as an ``inject`` row the
    # crewmate's turn carries rather than a ``user`` row shown as the person's
    # own bubble. Never merges (a system-injection kind), so ``consumed`` holds
    # it alone.
    is_automation_notice = any(item.get("kind") == AUTOMATION_NOTICE_KIND for item in consumed)
    # A gateway prompt (the follow-up after a workflow result, a heartbeat
    # prompt): structural kind again, so it drains as the same `inject` row its
    # idle twin writes (`_ChatSlot.enqueue_or_run_prompt`). Never merges (a
    # system-injection kind), so `consumed` holds it alone.
    gateway_inject_kind = next(
        (
            GATEWAY_PROMPT_INJECT_KINDS[item["kind"]]
            for item in consumed
            if item.get("kind") in GATEWAY_PROMPT_INJECT_KINDS
        ),
        None,
    )
    is_gateway_prompt = gateway_inject_kind is not None
    # A requeued automation steer (a work-ledger wake the turn never took): its
    # entry names the `meta.nudge` its row carries, so it drains as the same
    # nudge row it was steered as, never as the person's `user` row. Never
    # merges (`_dequeue_next_message` stops at it), so `consumed` holds it alone.
    automation_nudge = next(
        (
            (item.get("meta") or {}).get(AUTOMATION_STEER_META)
            for item in consumed
            if isinstance((item.get("meta") or {}).get(AUTOMATION_STEER_META), dict)
        ),
        None,
    )
    is_automation_steer = automation_nudge is not None
    # A steer the RPC accepted already has its transcript row; the turn that was
    # meant to take it ended first, so the requeue marked that row `requeued` and
    # named it on the entry. This turn still writes its own row below, AFTER the
    # stop card, so turn grouping and the interrupted/stopped tail walks see the
    # same shape as any other queued send. The old row is retired once that row
    # lands, so the text shows once. Only when the entry drains ALONE and the old
    # row still holds exactly the text this turn runs: an edited card, a merge
    # with later sends, or a redaction that changed the text keep both rows,
    # because then the old row holds different text from what runs. And only when
    # this drain writes a row of the old row's own role: a `user` row for the
    # person's or a peer's steer, a `nudge` row for an automation steer (a
    # work-ledger wake). Typed text that opens with a cron or sub-agent prefix
    # drains as an event row, and hiding the old row would leave no copy drawn as
    # the person's own words.
    _drains_as_user = not (
        is_cron
        or is_subagent
        or is_recovery
        or is_app_message
        or is_resource_wake
        or is_automation_notice
        or is_automation_steer
        or is_gateway_prompt
    )
    # A requeued steered resource wake is the exception to the same-role rule: its
    # old row is the steer's `nudge` row and this drain writes the queued wake's
    # `inject` row, which draws the same wake, so the old row is retired too.
    _steer_row_role = "nudge" if is_automation_steer or is_resource_wake else "user"
    superseded_steer_row = (
        _requeued_steer_row(slot, consumed, next_msg, _steer_row_role)
        # A cron's unread steer (requeued as a cron card) drains in place of its
        # steer row; typed text that only opens with the cron prefix keeps its own.
        if _drains_as_user
        or is_automation_steer
        or is_resource_wake
        or (is_cron and all(item.get("kind") == CRON_NOTIFICATION_KIND for item in consumed))
        else None
    )
    if _drains_as_user:
        # A user message after the last completion takes over from the armed
        # synthesis and ends its batch, so its count starts over. Only the
        # caller that read the fire gate as `clear` with the floor held says so
        # (`_hand_off_queue`, `_run_pending_synthesis`); every other drain
        # keeps the count. A `held` or `unknown` verdict means a child may
        # still be out -- running, delivering, pending in memory, or queued in
        # the store -- and that batch's later results still earn the synthesis
        # they would without the message. A stale count costs at most one extra
        # synthesis; clearing a live batch's count loses its one.
        if end_batch:
            slot._synthesis_completion_turns = 0
            slot._synthesis_final_turn_ran = False
        slot._pending_synthesis = False
        slot._synthesis_rechecks = 0

    for item in consumed:
        content, _ = redact_exfiltration_urls(item["content"])
        content, _ = redact_credentials(content)
        # The client rebuilds this entry as a user row from the frame alone (no
        # `chat_message` echo follows for a user row), so the attachment lists
        # the entry carries travel with it -- without them the rebuilt row
        # resolves `[attached_file N]` markers by whitespace and a spaced path
        # is truncated until the next reload. The text follows the row this
        # drain writes from `next_msg`: as typed when this is the session's own
        # human's send (`deliver_as_typed`, matching the pending card and the
        # row/input the turn receives), redacted otherwise.
        _pop: dict = {
            "slot": slot.key,
            "content": queued_text_for_display(
                item["content"] if deliver_as_typed else content,
                user_origin=deliver_as_typed,
            ),
            "queue_id": item["id"],
            # The DRAIN's own verdict rides the pop: True when this drain
            # writes its own row for the turn these entries become (inject /
            # subagent), so the reducer must NOT rebuild the popped entry as
            # a user row — doing so shows the text twice, once attributed to
            # the human. Computed here from the same classification the row
            # write uses, so the client cannot drift from the server (an
            # EDITED cron card whose text lacks the cron prefix drains as
            # a real user row, and this flag correctly says "rebuild").
            "drain_writes_row": is_cron
            or is_subagent
            or is_recovery
            or is_app_message
            or is_resource_wake
            or is_automation_notice
            or is_automation_steer
            or is_gateway_prompt
            or responsive_chat.reusable_row(slot, consumed, next_msg) is not None,
        }
        # The client rebuilds the drained entry as a user row from this frame
        # alone (no `chat_message` echo follows for a user row), so the lists
        # AND the quote ride it: without the quote the rebuilt row shows the
        # blockquote as text until a reload.
        _pop_meta = {
            **attachment_meta(item.get("meta")),
            **quote_meta(item.get("meta"), user_origin=queue_entry_is_user_origin(item)),
            **banner_meta(item.get("meta")),
        }
        from kiro_crew.dashboard.chat_delivery import normalize_send_id

        _pop_send_id = normalize_send_id((item.get("meta") or {}).get("sendId"))
        if _pop_send_id:
            _pop_meta["sendId"] = _pop_send_id
        # The entry's server-stamped Shared Crew author, so the rebuilt row
        # names its sender as the stored row and a `chat_message` echo do.
        # Without it a teammate's queued send shows no byline on an open tab
        # until a reload.
        from kiro_crew.shared_crew.attribution import author_stamp, message_author
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

        if isinstance((item.get("meta") or {}).get(MESSAGE_AUTHOR_META_KEY), dict):
            _pop_meta[MESSAGE_AUTHOR_META_KEY] = author_stamp(message_author(item["meta"]))
        # A peer's queued ``session_send`` names its sender (``meta.relay``, set
        # only by the gateway's delivery path; an edit drops it). The rebuilt row
        # is that one entry's text, so its own sender rides its own pop, and the
        # live row draws the same incoming card a reload does. Rebuilt, never
        # copied: an entry restored from disk is data (``relay_spans.relay_for``).
        _pop_relay = (item.get("meta") or {}).get("relay")
        if _pop_relay is not None:
            from kiro_crew.dashboard import relay_spans
            from kiro_crew.dashboard.session_control import _SEND_PROVENANCE

            _pop_relay_record = relay_spans.relay_for(
                str(_pop.get("content") or ""), [_pop_relay], _SEND_PROVENANCE
            )
            if _pop_relay_record is not None:
                _pop_meta["relay"] = _pop_relay_record
        if superseded_steer_row is not None:
            # The rebuilt row must carry these before the drain hides the old row.
            _carry_superseded_steer_meta(superseded_steer_row, _pop_meta)
        if _pop_meta:
            _pop["meta"] = _pop_meta
        state.broadcast_ws("queue_pop", _pop)
        _remove_queued_by_id(slot.messages, item["id"])

    match = CRON_NOTIFY_RE.match(next_msg) if is_cron else None
    cron_label = match.group(1) if match else "cron"
    cron_label, _ = redact_exfiltration_urls(cron_label)
    cron_label, _ = redact_credentials(cron_label)
    # The app label for a drained MCP-App message: read from the meta the
    # producer stamped on the entry — the banner is written in one place and
    # parsed in none (display only; classification stayed structural above).
    app_label = ""
    if is_app_message:
        for item in consumed:
            if item.get("kind") == MCP_APP_MESSAGE_KIND:
                _lbl = (item.get("meta") or {}).get("appLabel")
                if isinstance(_lbl, str):
                    app_label = _lbl
                break
        app_label, _ = redact_exfiltration_urls(app_label)
        app_label, _ = redact_credentials(app_label)
    if is_automation_steer:
        row_role = "nudge"
    elif is_subagent:
        row_role = "subagent"
    elif (
        is_cron
        or is_recovery
        or is_app_message
        or is_resource_wake
        or is_automation_notice
        or is_gateway_prompt
    ):
        row_role = "inject"
    else:
        row_role = "user"
    if is_automation_steer:
        row_cls = "msg msg-nudge"
    elif is_cron:
        # A cron row's `cls` slot carries a JSON payload, not a CSS class name:
        # `cronLabel` is structured data the frontend reads off the row.
        row_cls = json.dumps({"cronLabel": cron_label})
    elif is_app_message:
        # The ONE row shape both delivery paths share (`app_inject_row`):
        # plain CSS cls, identity in meta.
        row_cls = app_inject_row(app_label or "app")[1]
    elif is_resource_wake:
        row_cls = resource_inject_row("", "")[1]
    elif is_recovery or is_automation_notice or is_gateway_prompt:
        row_cls = "msg msg-inject"
    else:
        row_cls = "msg msg-u"
    # Provenance a producer attached to the queue entry belongs on the row the
    # drain writes, not only on the entry that is about to disappear.
    _drained_meta: dict = {}
    # Delivery ids ACCUMULATE; everything else is last-writer-wins. A merge folds
    # several queued messages into one row, and each may carry its own steer's id —
    # a plain `update` would keep only the last, and every other caller would see
    # no row for its delivery and append a duplicate. The row stands for all of
    # them, so it has to name all of them.
    #
    # Accumulating generally does not undo the narrow rule above: per-entry
    # subagent facts would be meaningless on a merged row, but a subagent
    # completion never merges (it drains alone and breaks any user-message
    # merge), so a merged row cannot carry them in the first place.
    _drained_ids: list[str] = []
    # Client send-correlation ids accumulate for the same reason: a merged row
    # stands for every queued send folded into it, and a sender proving its own
    # delivery by identity must be able to find its id on that row even when it
    # was not the last writer. The single-entry case (the overwhelmingly common
    # one) keeps the plain-send shape -- `sendId` alone -- so a client reading
    # only that key sees exactly what a dispatched send's row carries.
    _drained_send_ids: list[str] = []
    # Spec decision delivery ids accumulate for the same reason: a merged row
    # stands for every queued decision answer folded into it, and the spec
    # builder's outbox proves an answer relayed by finding a row carrying its id.
    # A plain union would keep only the last, so every earlier answer's outbox
    # record would see no row and redispatch it. The single-entry case keeps the
    # plain scalar so a reader of only that key is unchanged.
    _drained_decision_ids: list[str] = []
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import (
        CHANNEL_RECIPIENT_META_KEY,
        QUEUED_CONTAINMENT_META_KEY,
        SEND_ORIGIN_META_KEY,
        SESSION_SEND_QUEUED_META,
        audit_queued_allow,
    )

    # The ALLOW side of the drain's permission decision: these entries
    # passed re-validation and are now becoming a turn. Audited at consumption —
    # not per sweep pass — so an entry that waits across several drains yields
    # one row when it actually executes. Exempt kinds were never subject to the
    # decision, so they are not counted as one.
    _revalidated_ids = [
        item["id"]
        for item in consumed
        if item.get("kind") not in (CRON_NOTIFICATION_KIND, SUBAGENT_COMPLETION_KIND)
        # A cron's requeued steer was re-validated too (`_drop_stale_admissions`).
        or (item.get("meta") or {}).get(WIRE_AUTOMATION_META_KEY)
    ]
    if _revalidated_ids:
        audit_queued_allow(slot, _revalidated_ids)

    for item in consumed:
        _item_meta = item.get("meta")
        if isinstance(_item_meta, dict):
            _one = _item_meta.get("steer_delivery_id")
            if isinstance(_one, str) and _one:
                _drained_ids.append(_one)
            _many = _item_meta.get("steer_delivery_ids")
            if isinstance(_many, list):
                _drained_ids.extend(x for x in _many if isinstance(x, str) and x)
            _sid = _item_meta.get("sendId")
            if isinstance(_sid, str) and _sid and _sid not in _drained_send_ids:
                _drained_send_ids.append(_sid)
            _did = _item_meta.get("spec_decision_delivery_id")
            if isinstance(_did, str) and _did and _did not in _drained_decision_ids:
                _drained_decision_ids.append(_did)
            _dids = _item_meta.get("spec_decision_delivery_ids")
            if isinstance(_dids, list):
                _drained_decision_ids.extend(
                    x for x in _dids if isinstance(x, str) and x and x not in _drained_decision_ids
                )
            # The admission-time containment snapshot is queue plumbing,
            # consumed by _drop_stale_admissions above; it says nothing about the
            # ROW, so it must not ride into the persisted transcript meta.
            _drained_meta.update(
                (k, v) for k, v in _item_meta.items() if k != QUEUED_CONTAINMENT_META_KEY
            )

    # A drop-notice address names the one sender whose text the notice quotes.
    # A merged row's text is every entry's, so the row keeps an address only
    # when every consumed entry carries that same address; otherwise the union's
    # last writer would be quoted another sender's words. A code channel's
    # Slack sender (``slack_sender``) names the person whose words the row
    # holds, so it follows the same rule.
    # ``relay`` (the cross-session sender for the incoming card) is a per-sender
    # address like the ones beside it: a merged row of different senders' queued
    # sends must not wear one sender's card, so it is dropped unless every entry
    # agrees. It is compared by its SENDER alone: one session's ``session_send``
    # and its ``session_broadcast`` differ only in the verb and are still that
    # sender's.
    def _address_of(item: dict, key: str) -> object:
        meta = item.get("meta")
        value = meta.get(key) if isinstance(meta, dict) else None
        if key == "relay":
            return value.get("senderKey") if isinstance(value, dict) else None
        return value

    for _address_key in (
        CHANNEL_RECIPIENT_META_KEY,
        SEND_ORIGIN_META_KEY,
        "author",
        "slack_sender",
        "relay",
    ):
        _addresses = [_address_of(item, _address_key) for item in consumed]
        if any(_address != _addresses[0] for _address in _addresses):
            _drained_meta.pop(_address_key, None)
    if "relay" in _drained_meta:
        # Every consumed entry is the same sender's send (above), so the row is
        # their texts: rebuild its relay with one envelope span per send, so the
        # bubble drops each provenance line by position (``relay_spans``).
        from kiro_crew.dashboard import relay_spans
        from kiro_crew.dashboard.session_control import _SEND_PROVENANCE

        _row_relay = relay_spans.relay_for(
            next_msg,
            [(item.get("meta") or {}).get("relay") for item in consumed],
            _SEND_PROVENANCE,
        )
        if _row_relay is None:
            _drained_meta.pop("relay", None)
        else:
            _drained_meta["relay"] = _row_relay
    # Model input only: the row keeps the user's text as typed.
    _possibly_delivered_steer = bool(_drained_meta.pop(STEER_POSSIBLY_DELIVERED_META, False))
    # Queue plumbing for the sub-agent hold only; says nothing about the row.
    _drained_meta.pop(COMPOSER_SEND_META, None)
    # Queue plumbing too: the row says it as `meta.nudge`, the key the chip reads.
    _drained_meta.pop(AUTOMATION_STEER_META, None)
    # Read off the consumed entries for the turn's sound verdict (below); the
    # transcript row has no use for it.
    _drained_meta.pop(SOUND_AUTOMATION_META_KEY, None)
    if automation_nudge is not None:
        _drained_meta["nudge"] = dict(automation_nudge)
    # Read off the consumed entries (``_batch_recovery_echo_owed``); the merged
    # row's union says nothing about each entry, so it does not ride along.
    _drained_meta.pop(MIRROR_ECHO_OWED_META_KEY, None)
    # Read off the consumed entries too (``batch_prompt_on_channel``).
    _drained_meta.pop(PROMPT_ON_CHANNEL_META_KEY, None)
    # Queue plumbing: read above to pick the row, never part of a row's meta.
    _drained_meta.pop(REQUEUED_STEER_ROW_MID_META, None)
    # Queue plumbing for ``session_queue``'s ownership read; never row meta.
    _drained_meta.pop(SESSION_SEND_QUEUED_META, None)
    # Queue plumbing like the steer mark above, read the way the channel origin is:
    # ANY consumed entry a channel hand-off stamped keeps the merged text content,
    # so a batch cannot smuggle a channel's "/clear" into a command by sitting
    # behind a dashboard entry. Popped so it does not ride into the row's meta.
    _commands_off = bool(_drained_meta.pop(COMMANDS_OFF_META_KEY, False)) or any(
        (item.get("meta") or {}).get(COMMANDS_OFF_META_KEY) is True for item in consumed
    )
    # A chat option tap's label, read the same way: a merge never mixes stamped
    # and unstamped entries, so typed mentions are never kept as text.
    _expansions_off = bool(_drained_meta.pop(EXPANSIONS_OFF_META_KEY, False)) or any(
        (item.get("meta") or {}).get(EXPANSIONS_OFF_META_KEY) is True for item in consumed
    )
    # Text the person did not write, read the same way: its turn is injected context.
    _text_injected = bool(_drained_meta.pop(TEXT_INJECTED_META_KEY, False)) or any(
        (item.get("meta") or {}).get(TEXT_INJECTED_META_KEY) is True for item in consumed
    )
    if _text_injected:
        # Its row keeps the mark: after a restart it is a user row, and Regenerate reads it.
        _drained_meta[TEXT_INJECTED_META_KEY] = True
    # The retry of an @mention whose prompt body is context: only the words typed
    # beside the mention are the person's. Queue plumbing, never row meta.
    _mention_typed_words = _drained_meta.pop(MENTION_TYPED_WORDS_META_KEY, None)
    if _text_injected or not isinstance(_mention_typed_words, str):
        _mention_typed_words = None
    elif not deliver_as_typed:
        # The replayed text above was redacted because it is not the person's own
        # send; redact the retained typed words the same way, so the suffix match in
        # _context_but_typed_words still finds them and a picture the person typed
        # beside the mention keeps attaching on a redacted retry.
        _mention_typed_words, _ = redact_exfiltration_urls(_mention_typed_words)
        _mention_typed_words, _ = redact_credentials(_mention_typed_words)
    # The retry of an API request: its last user message, the only text its skill
    # expansion reads. Queue plumbing, never row meta; kept on an injected entry,
    # which this is, and redacted as the typed words are, so the turn-start hook
    # gets only text the replayed message still holds.
    _carried_segment = _drained_meta.pop(CARRIED_USER_SEGMENT_META_KEY, None)
    if not isinstance(_carried_segment, str) or len(consumed) != 1:
        _carried_segment = None
    elif not deliver_as_typed:
        _carried_segment, _ = redact_exfiltration_urls(_carried_segment)
        _carried_segment, _ = redact_credentials(_carried_segment)
    # Start and mirror plumbing too, read per entry below; neither says anything about the row.
    _drained_meta.pop(START_BACKGROUND_META_KEY, None)
    _drained_meta.pop(MIRROR_REPLY_ONLY_META_KEY, None)
    _drained_meta.pop(webhook_queue.CONNECTION_META_KEY, None)
    _drained_meta.pop(webhook_queue.CUT_META_KEY, None)
    if "quote" in _drained_meta:
        # The row's quote record follows the row's text: as typed only when
        # every consumed entry is the human's own (`deliver_as_typed`), else
        # redacted -- a restored entry carries no origin stamp and the user-row
        # emit path keeps `meta.quote` as stored, so this is where its form
        # is decided. A record the bound refuses is dropped whole.
        _drained_meta.update(
            quote_meta({"quote": _drained_meta.pop("quote")}, user_origin=deliver_as_typed)
        )
    if superseded_steer_row is not None:
        # The old row is about to be hidden, so the row that stays drawn takes its
        # carried meta. The quote is already in its stored form for this text.
        _carry_superseded_steer_meta(superseded_steer_row, _drained_meta)
    if _drained_ids:
        _drained_meta.pop("steer_delivery_id", None)
        _drained_meta["steer_delivery_ids"] = _drained_ids
    if len(_drained_send_ids) > 1:
        # A merged row: `sendId` stays as the union left it (last writer) so the
        # key is never absent when any entry had one, and `sendIds` names every
        # send the row stands for. Membership in `sendIds` is the proof a client
        # should read on a merged row; on a plain row `sendId` is the whole story.
        _drained_meta["sendIds"] = _drained_send_ids
    if _row_pastes := merged_pastes(consumed):
        _drained_meta[PASTES_META_KEY] = _row_pastes
    if len(_drained_decision_ids) > 1:
        # A merged row: `spec_decision_delivery_id` stays as the union left it
        # (last writer) and `spec_decision_delivery_ids` names every decision
        # answer the row stands for, so the outbox can find a row for each id.
        # A single answer keeps the plain scalar (no list), unchanged.
        _drained_meta["spec_decision_delivery_ids"] = _drained_decision_ids
    # Durable provenance for every `inject` row. `cls` is NOT persisted for this
    # role (chat_persistence only keeps it for `role == "system"`), and the
    # frontend's `meta.cronLabel` exists on the wire only because parse_cls_meta
    # synthesizes it at emit time — so anything keyed on it silently disappears
    # after a flush + rehydrate. `meta` IS persisted and restored, so the render
    # side can ask what a row IS instead of guessing from what its text is not.
    #
    # The recovery split matters: build_recovery_requeue replays the USER'S OWN
    # message verbatim when the turn emitted nothing, and that row must keep
    # rendering as speech. `synthetic_payload` is the existing answer to exactly
    # that question, so reuse it rather than inventing a second signal.
    #
    # Folded into the drained meta rather than a separate `_row_meta`: this drain
    # now unions the meta of EVERY consumed entry (a merged row names all of its
    # steer delivery ids), so the drained mapping is the one the row write reads.
    # An `inject` row and a `subagent` row are mutually exclusive by `row_role`,
    # so these two provenance blocks can never both fire on one row.
    if row_role == "inject":
        if is_cron:
            _inject_kind = "cron"
        elif is_app_message:
            # Before the synthetic_payload arm: an app entry IS a synthetic
            # payload (that is what suppresses the channel mirror), but its
            # inject identity is its own, matching the direct-dispatch twin.
            _inject_kind = "mcp_app"
        elif is_resource_wake:
            _inject_kind = "resource"
        elif is_automation_notice:
            _inject_kind = "automation_notice"
        elif gateway_inject_kind is not None:
            _inject_kind = gateway_inject_kind
        elif synthetic_payload:
            _inject_kind = "recovery"
        else:
            _inject_kind = "user_replay"
        _inject_meta: dict = {"injectKind": _inject_kind}
        if is_cron:
            _inject_meta["cronLabel"] = cron_label
        elif is_app_message:
            _inject_meta["appLabel"] = app_label or "app"
        elif is_resource_wake:
            # The identity the producer stamped on the entry: the keys
            # `resource_inject_row` gives a resource wake's row.
            _resource_meta = next(
                (
                    item.get("meta") or {}
                    for item in consumed
                    if item.get("kind") == RESOURCE_WAKE_KIND
                ),
                {},
            )
            for _field in ("resourceServer", "resourceSubscription"):
                if isinstance(_resource_meta.get(_field), str):
                    _inject_meta[_field] = _resource_meta[_field]
        _drained_meta.update(_inject_meta)
    elif row_role == "user" and directive_user_origin:
        # The direct-send path stamps HUMAN_TURN_META_KEY on a user row whenever
        # the send is human-authored (chat_handlers: ``if not request_app``). A
        # message that arrives while the slot is busy is QUEUED and later drained
        # here instead, so without this it would write an UNMARKED user row and
        # the last-human-turn ranking gate (chat_persistence, keyed on this
        # marker) would skip it, staling ``last_user_at`` for a genuine human
        # turn. ``directive_user_origin`` is that same ``not request_app`` signal
        # carried on the queue entry (see ``_directive_user_origin``), so stamp
        # it here on exactly the human-origin drain. It fails closed: a drain
        # with any non-human (app) entry, or the ``inject`` branch above, never
        # reaches here and stays unmarked.
        _drained_meta[HUMAN_TURN_META_KEY] = True
    if row_role == "user" and any(item.get(RESTORED_QUEUE_KEY) for item in consumed):
        # This is a loss-of-provenance marker, never authority recovered from disk.
        # Persist it on the row so auto-titling and refresh rebase both exclude it.
        _drained_meta[RESTORED_TURN_META_KEY] = True
    responsive_chat.stamp_turn_began(slot, consumed)
    current_row = responsive_chat.reusable_row(slot, consumed, next_msg)
    if current_row is not None:
        from kiro_crew.dashboard.external_turns import free_waiting_rows

        free_waiting_rows(slot, consumed, current_row)
    else:
        if row_role == "user" and "relay" in _drained_meta:
            _drained_meta[DELAYED_DELIVERY_META_KEY] = True
        if is_automation_steer:
            current_row = append_and_surface(
                state, slot, row_role, next_msg, row_cls, meta=_drained_meta or None
            )
        else:
            current_row = slot.append(
                row_role,
                next_msg,
                row_cls,
                meta=_drained_meta or None,
            )
    if superseded_steer_row is not None and superseded_steer_row is not current_row:
        _retire_superseded_steer_row(state, slot, superseded_steer_row, current_row)

    # Per-turn consumption cell for a drained sub-agent completion (see
    # _arm_queued_delivery_settlement): owned by THIS turn, so a successor turn
    # started by this one's tail-drain cannot reset it. The hook is passed ONLY
    # for a completion row, so every other row's turn is dispatched exactly as
    # before.
    #
    # Settleable rows are selected by their STRUCTURAL kind, never by the text
    # prefix ``is_subagent`` reads: the delivery ledger is content-keyed, so a row
    # whose text merely LOOKS like an announce (a user pasting one back) would
    # otherwise claim the genuine row's debt and start its retention clock early.
    # ``chat_utils.is_system_injection_item`` documents the kind tag as the
    # unforgeable classifier for exactly this reason -- a user-typed row cannot
    # carry one. Recovery rows are included because a completion that failed before
    # the model consumed it is re-queued verbatim under that kind.
    _consumed: list[bool] = [False]
    _settleable = [
        item["content"] for item in consumed if item.get("kind") in SUBAGENT_DELIVERY_KINDS
    ]

    if _settleable and not slot.owes_subagent_delivery(_settleable):
        # Owes nothing (every ordinary recovery replay, and any completion whose
        # debt was already settled): dispatch this row unchanged.
        _settleable = []

    _delivery_callbacks = [
        callback for item in consumed if callable(callback := item.get("_on_consumed"))
    ]
    _irreversible_delivery_callbacks = [
        callback for item in consumed if callable(callback := item.get("_on_irreversibly_consumed"))
    ]

    def _note_consumed(consumed: bool = True) -> None:
        # False is a RETRACTION: the runner re-queued this exact announce verbatim
        # (first empty response), so the delivery that counts has not happened yet.
        _consumed[0] = consumed
        for callback in _delivery_callbacks:
            callback(consumed)

    async def _note_irreversibly_consumed() -> None:
        for callback in _irreversible_delivery_callbacks:
            result = callback()
            if inspect.isawaitable(result):
                await result

    # Sound provenance reduces independently per entry. The actor helper returns
    # the first mapped actor for a batch, so using it on the whole list would let
    # one cron or peer silence a person's message merged beside it. A person's
    # queue edit stamps False, which wins over that entry's unchanged actor.
    _sound_automation = bool(consumed) and all(
        (item.get("meta") or {}).get(SOUND_AUTOMATION_META_KEY) is True
        or (
            (item.get("meta") or {}).get(SOUND_AUTOMATION_META_KEY) is not False
            and _actor_for_queue_items([item]) in TURN_SOUND_AUTOMATION_ACTORS
        )
        for item in consumed
    )
    _run_kwargs: dict[str, Any] = {
        "_current_message": current_row,
        # Also what says whose words these are (``deny_override.opener_is_outside``).
        "_queued_entries": tuple(consumed),
        "_synthetic_payload": synthetic_payload,
        "_directive_user_origin": directive_user_origin,
        "_directive_channel_origin": directive_channel_origin,
        "_sound_automation": _sound_automation,
    }
    # Every channel a consumed entry was typed in, so admission checks the batch
    # against each one's configured agent. Set only when an entry carries one.
    _source_channels = tuple(sorted({ch for item in consumed for ch in source_channels_of(item)}))
    if _source_channels:
        _run_kwargs["_directive_source_channels"] = _source_channels
    if _live_sender := batch_live_sender(consumed):
        _run_kwargs["_live_sender_key"] = _live_sender
    if _replies := batch_channel_replies(consumed):
        _run_kwargs["_channel_replies"] = _replies
    # A late approval answers the turn it was passed on to alone, so never a batch.
    if len(consumed) == 1 and (_opener := consumed[0].get(APPROVAL_OPENER_KEY)):
        _run_kwargs["_approval_opener"] = _opener
    if any(responsive_chat.priority_entry(item) for item in consumed):
        _run_kwargs["_responsive_human"] = True
        _run_kwargs["_responsive_protected"] = any(
            item.get("_responsive_protected") is True for item in consumed
        )
    if _commands_off:
        _run_kwargs["_commands_off"] = True
    if _expansions_off:
        _run_kwargs["_expansions_off"] = True
    if _text_injected:
        _run_kwargs["_text_injected"] = True
    elif _mention_typed_words is not None:
        _run_kwargs["_typed_beside_mention"] = _mention_typed_words
    if _carried_segment is not None:
        _run_kwargs["_carried_user_segment"] = _carried_segment
    # A verbatim replay of a dashboard prompt that died before its mirror echo:
    # set only when every consumed entry carries the stamp, so it is echoed once.
    if _batch_recovery_echo_owed(consumed):
        _run_kwargs["_recovery_echo_owed"] = True
    # A channel challenge link's prompt is already in the thread it came from.
    if batch_prompt_on_channel(consumed):
        _run_kwargs["_prompt_on_channel"] = True
    # A recovery of a Dashboard card's reply is still that card's words. ANY consumed
    # entry carrying the mark makes the whole drained turn untrusted (it can only
    # add prompts, never remove one), and it survives a restart because a stamp
    # added by an edited file can only tighten the turn.
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    if any((item.get("meta") or {}).get(CARD_ORIGIN_META_KEY) is True for item in consumed):
        _run_kwargs["_card_origin"] = True
    # The person typed every consumed entry in the composer. A restore strips the
    # mark and a recovery requeue never writes it, so neither entry counts.
    if consumed and all(
        (item.get("meta") or {}).get(COMPOSER_SEND_META) is True for item in consumed
    ):
        _run_kwargs["_from_composer"] = True
    # Provenance for the session's log, from the enqueue-time ``kind`` tag — the
    # same unforgeable source ``is_system_injection_item`` classifies on, and for
    # the same reason: the banner these injections wrap their text in is something
    # a user can type. Left unset when no consumed entry carries a mapped kind,
    # which the crew log records as a user turn.
    _queue_actor = _actor_for_queue_items(consumed)
    if _queue_actor:
        _run_kwargs["_turn_actor"] = _queue_actor
    # Provenance this process did not establish. A restored entry has no actor by
    # construction (`sanitize_restored_queue` drops the stamp with the directive
    # flags), and an absent actor reads as `user` below -- so without this the one
    # arm that spends on an actor of `user` would take a turn whose author is
    # whoever could write the session file. A restored turn's own retry carries
    # the `user` fallback as its stamp, so it is marked at requeue instead.
    if any(item.get(RESTORED_QUEUE_KEY) or item.get(_RESTORED_RETRY_KEY) for item in consumed):
        _run_kwargs["_turn_provenance_restored"] = True
    # A BACKGROUND start only when EVERY consumed entry asked for one: a person's
    # typed message drained in the same batch keeps its FOREGROUND start.
    if consumed and all(
        (item.get("meta") or {}).get(START_BACKGROUND_META_KEY) is True for item in consumed
    ):
        _run_kwargs["_turn_start_background"] = True
    # Likewise a Heartbeat wake's retry mirrors only its reply, as the wake did.
    if consumed and all(
        (item.get("meta") or {}).get(MIRROR_REPLY_ONLY_META_KEY) is True for item in consumed
    ):
        _run_kwargs["_mirror_reply_only"] = True
    if _settleable or _delivery_callbacks:
        _run_kwargs["_on_consumed"] = _note_consumed
        if started_consumption is not None:
            started_consumption.update((item["id"], _consumed) for item in consumed)
    if _irreversible_delivery_callbacks:
        _run_kwargs["_on_irreversibly_consumed"] = _note_irreversibly_consumed
    # The row this turn runs carried its attachment lists through the queue, and this
    # is the site that has the item, so the crew log's ids come from here. Collected
    # across `consumed` because a row that carries attachments drains ALONE
    # (`carries_attachments`), so there is exactly one such row to read.
    _drained_attachment_meta: dict[str, list[str]] = {}
    for item in consumed:
        for _meta_key, _meta_paths in attachment_meta(item.get("meta")).items():
            _drained_attachment_meta.setdefault(_meta_key, []).extend(_meta_paths)
    _drained_attachments = [path for paths in _drained_attachment_meta.values() for path in paths]
    if _drained_attachments:
        _run_kwargs["_attachments"] = _drained_attachments
        # The typed form rides along so the refusal replay can rebuild the
        # entry's meta without retyping ``dirs`` entries as files.
        _run_kwargs["_attachment_meta"] = _drained_attachment_meta
    # Replay identity rides as a parameter, matched by queue-entry id at the one
    # site that still has the entry. The replay must have drained ALONE: a merge
    # folding user input into the same dispatch is a correction, not the retry.
    _claimed_replays = replays_of(slot).claim(consumed)
    if _claimed_replays:
        _run_kwargs["_replay"] = _claimed_replays
    if is_recovery:
        _run_kwargs["_synthetic_recovery_turn"] = True
        if len(consumed) == 1 and consumed[0].get(_REPLAYS_COMPLETION_KEY) is True:
            _run_kwargs["_replays_completion"] = True
        if len(consumed) == 1 and consumed[0].get(_JOB_WAKE_RETRY_KEY) is True:
            _run_kwargs["_job_wake"] = True
        if len(consumed) == 1 and isinstance(consumed[0].get(RECOVERY_SENDER_KEY), str):
            _run_kwargs["_recovery_sender"] = consumed[0][RECOVERY_SENDER_KEY]
    # Read only while the entry is still the recovery or the wake: a person's edit
    # takes the automation origin off a requeued wake, and its words charge no loop.
    if (is_recovery or is_automation_steer) and len(consumed) == 1:
        if consumed[0].get(_RECOVERED_WAKE_KEY):
            _run_kwargs["_recovered_wake"] = consumed[0][_RECOVERED_WAKE_KEY]
    if _possibly_delivered_steer:
        _run_kwargs["_steer_possibly_delivered"] = True
    # A re-routed automation refusal carries the originating wake's provenance
    # on its (non-durable, live-only) entry meta, so the successor turn it opens
    # inherits `_directive_self_wake` / `_directive_loop_id`. Without it, a
    # crewmate that retries `monitor_stop` from this turn would present an empty
    # wake id, skip the stale-wake guard, and remove a paused loop record a
    # person kept. Read from the live entry only (the entry carries a `kind`, so
    # it never persists), so forged wake authority cannot ride in from disk.
    if is_automation_notice:
        for item in consumed:
            _meta = item.get("meta")
            if isinstance(_meta, dict) and _meta.get(REFUSAL_SELF_WAKE_META_KEY) is True:
                _run_kwargs["_directive_self_wake"] = True
                _loop_id = _meta.get(REFUSAL_WAKE_LOOP_ID_META_KEY)
                if isinstance(_loop_id, str) and _loop_id:
                    _run_kwargs["_directive_loop_id"] = _loop_id
                break
    # Shared Crew: the drained turn is charged to the person who queued it, read
    # from the server-stamped author on the entries. Entries restored from disk
    # or written by different people name no one, so the turn falls to the
    # bounded Unknown or automation budget (shared_crew.turn_gate).
    from kiro_crew.shared_crew.turn_gate import (
        independent_turn,
        initiated_by,
        note_turn_opener,
        queued_initiator,
        queued_work,
    )

    # The owner mark is the dispatcher's fact about who queued the words; it rides
    # this turn's own call, so it ends with this dispatch (``turn_entry`` adopts
    # it only for a user-sent opener).
    _run_kwargs["_directive_owner_origin"] = directive_owner_origin
    _run_kwargs["_directive_teammate_origin"] = directive_teammate_origin
    from kiro_crew.tracing import steps as trace_steps
    from kiro_crew.tracing import subagents as trace_subagents
    from kiro_crew.tracing import workflows as trace_workflows

    # The sub-agent results, or the workflow run, these entries deliver: the
    # turn's trace joins that run's. Their queue wait and senders ride its turn span.
    with (
        independent_turn(),
        initiated_by(queued_initiator(consumed)),
        queued_work(consumed),
        trace_subagents.delivered(item.get("id") for item in consumed),
        trace_workflows.delivering(trace_workflows.run_of(consumed)),
        trace_steps.drained(consumed),
    ):
        task = spawn_guarded_turn(
            state,
            slot,
            _run_chat(state, slot, next_msg, **_run_kwargs),
        )
    # A retry the ending turn queued for itself (``_is_own_recovery``) is that
    # turn again under a new generation: it keeps the turn's first generation.
    lineage = slot._turn_lineage_generation()
    own_retry = _is_own_recovery(consumed, predecessor_actor, predecessor_turn_id)
    slot.task = task
    note_turn_opener(slot, _run_kwargs)
    if own_retry:
        slot._turn_lineage = (slot._turn_generation, lineage)
    if _run_kwargs.get("_turn_start_background"):
        BACKGROUND_START_TASKS.add(task)
    # A recovery replay of a Regenerate's message takes over its target now
    # that ``slot.task`` gave it the slot's generation.
    adopt_regenerate_target(slot, consumed, task)
    if _settleable:
        # Open the retention clock on the result files this row promises — but
        # only once the turn has actually run and the model has consumed the
        # prompt, since a "delivered" tombstone is durable and hides the folder
        # from restart recovery. The gateway deliberately left them un-tombstoned
        # while the row waited in the queue, because that clock would otherwise
        # expire before the row was ever consumed. Claimed by the
        # row's CONTENT, which is what a pre-consumption retry re-queues: its
        # queue-entry id is freshly minted and would match no debt.
        _arm_queued_delivery_settlement(state, slot, task, _settleable, _consumed)
    # The slot now reads running. A turn started on an IDLE slot has no other
    # push until its own end (``_finish_queue_cycle``), so the Sessions list
    # would show it idle for the whole turn. Coalesced per window, so
    # a caller that also pushes adds no extra broadcast. The suspend block logs
    # a failing flush instead of raising it: the turn has already started.
    with state.suspend_slots_push():
        state.push_slots_update()
    return True
