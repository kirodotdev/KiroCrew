"""The in-flight turn marker a dashboard turn writes so a restart can offer Resume."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.chat_persistence import local_turn_prompt_within_bounds
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _is_turn_inject, durable_row_count, row_mid
from kiro_crew.dashboard.system_notices import is_system_notice
from kiro_crew.history_schema import DELAYED_DELIVERY_META_KEY
from kiro_crew.session import process_shutdown_requested

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        _ChatSlot,
        logger,
        run_to_completion,
        save_slot_off_loop,
    )
    from kiro_crew.dashboard.chat_turn.queue_drain import _next_queued_is_recovery_continuation
    from kiro_crew.dashboard.chat_turn.regenerate_swap import regenerate_replaced_rows
    from kiro_crew.dashboard.chat_turn.turn_end_row import _patch_turn_end, _stamp_turn_end
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _local_turn_generation_for(slot: _ChatSlot) -> int:
    """The generation the marker for this dispatch is written under.

    ``slot.task`` is installed before ``_run_chat`` gets its first loop step, so
    ``_turn_generation`` already names this exact dispatch. Read into a local
    BEFORE the marker save is awaited: a cancellation landing inside that await
    (a tab close) must still leave the finally a generation it can retire, or
    the save commits after the cancel and nothing ever clears it.
    """
    return max(1, slot._turn_generation)


# Keys of the opening row copied into the marker: the row's identity (``mid`` and
# the client's ``sendId``), its attachment lists, for an inject the kind that
# makes the classifier count it as a turn opener, the marks that say whose text the
# row is, and the inbox deliveries it took (``session_deliver.DELIVERY_ID_META_KEY``),
# so the inbox finds a restored row and does not deliver it again. Mirrors
# ``_LOCAL_TURN_PROMPT_META_KEYS`` in ``slot_persistence/turn_marker.py``, which
# re-checks each one at restore.
# Everything else about the row is recomputed by ``_ChatSlot.append``, belongs to
# the process that wrote it, or grants the row something (the person-typed mark).
_LOCAL_TURN_PROMPT_META_KEYS = (
    "mid",
    "files",
    "dirs",
    "injectKind",
    "sendId",
    DELAYED_DELIVERY_META_KEY,
    "exclude_from_recap",
    "textInjected",
    "cardOrigin",
    "slackText",
    "personAuthorityWithheld",
    "channelOrigin",
    "turnActor",
    "appLabel",
    "webhookLabel",
    "outOfMemory",
    "author",
    "inboxDeliveryId",
)


#: Roles whose row opens a turn by itself. ``inject`` opens one only with a
#: dispatching ``injectKind`` (``_is_turn_inject``). Mirrors
#: ``_LOCAL_TURN_PROMPT_ROLES`` in ``slot_persistence/turn_marker.py`` minus ``inject``. A
#: drained sub-agent completion opens its own turn too; without its copy a crash
#: before the flush loses the row, and the interrupted-turn restore would walk
#: past it to the previous, already-answered request.
#: Roles the dispatcher starts a turn from, beside a dispatching ``inject``.
_LOCAL_TURN_OPENER_ROLES = frozenset({"user", "nudge", "subagent"})

#: Observers of local turns: ``(admitted, retired)`` pairs. ``admitted(slot, row)``
#: is awaited at admission with the row the dispatcher started the turn from
#: (this process's own copy, or ``None``); ``retired(slot)`` runs when that
#: turn's marker is retired. Each decides for itself whether *slot* concerns it
#: and does nothing otherwise; a failure in one is logged and never refuses or
#: delays the turn beyond its own await.
_TURN_OBSERVERS: list[tuple[Any, Any]] = []


def register_turn_observer(admitted: Any, retired: Any) -> None:
    """Add one ``(admitted, retired)`` pair once (see :data:`_TURN_OBSERVERS`)."""
    if (admitted, retired) not in _TURN_OBSERVERS:
        _TURN_OBSERVERS.append((admitted, retired))


async def _turn_admitted(slot: _ChatSlot, row: "dict[str, Any] | None") -> None:
    for admitted, _ in tuple(_TURN_OBSERVERS):
        try:
            await admitted(slot, row)
        except Exception:
            logger.warning("turn observer failed at admission for %s", slot.key, exc_info=True)


def _turn_retired(slot: _ChatSlot) -> None:
    for _, retired in tuple(_TURN_OBSERVERS):
        try:
            retired(slot)
        except Exception:
            logger.warning("turn observer failed at retirement for %s", slot.key, exc_info=True)


def _turn_opener(
    slot: _ChatSlot, opener: "dict[str, Any] | None" = None
) -> "dict[str, Any] | None":
    """The window's own row that opened the turn being admitted.

    *opener* is the row the dispatcher started this turn from (the queue drain's
    or a dashboard send's own row, handed to the turn as ``_current_message``).
    When it is still in the window it is the opener, whatever came after it: a
    message queued behind the turn writes its row on arrival, and a steer lands
    mid-turn, so neither may stand in for the row the turn was started from.
    Without one, the walk below finds it.

    Walks back from the window tail to the newest row that opens a turn: a
    ``user`` row, a ``nudge`` row (a monitor loop's cycle, which always
    dispatches) or a dispatching ``inject`` (``_is_turn_inject``). Stops at
    the first conversational assistant row, since a turn whose opener already
    has an answer is not the one being admitted. Returns ``None`` when the
    window holds no such row (a slot whose opener was consumed by an earlier
    save-and-trim, or a test stub with an empty window).
    """
    rows: "list[dict[str, Any]]" = slot.messages
    if opener is not None and any(row is opener for row in rows):
        rows = [opener]
    for row in reversed(rows):
        role = row.get("role")
        if role == "assistant" and row.get("content"):
            return None
        if role in _LOCAL_TURN_OPENER_ROLES or (
            role == "inject" and _is_turn_inject(row.get("meta"))
        ):
            return row
    return None


def _local_turn_opening_row(
    slot: _ChatSlot, opener: "dict[str, Any] | None" = None
) -> "dict[str, Any] | None":
    """A copy of :func:`_turn_opener`'s row, for this process's readers of the turn.

    It carries role, content, the ordering ``ts``, the identity ``mid``
    and ``sendId``, the attachment lists and the marks that say whose text it
    is. ``delayed_delivery`` and ``exclude_from_recap`` are display marks, not
    directives. They preserve the recap's verdict without saving a sender or
    restoring authority. The copy carries no generation, person-typed mark or directive
    flag. A copy outside ``local_turn_prompt_within_bounds`` (serialized size,
    attachment count, per-field length) is not carried at all.
    """
    row = _turn_opener(slot, opener)
    if row is None:
        return None
    role, meta = row.get("role"), row.get("meta")
    kept_meta = {
        key: meta[key]
        for key in _LOCAL_TURN_PROMPT_META_KEYS
        if isinstance(meta, dict)
        and key in meta
        and key not in (DELAYED_DELIVERY_META_KEY, "exclude_from_recap")
    }
    if role == "user" and isinstance(meta, dict):
        # Lazy import: this writer is composed by the runner at module load.
        from kiro_crew.dashboard.handlers.crew_worker_recap import task_envelope

        _, exclude, delayed = task_envelope(str(row.get("content") or ""), meta)
        if exclude:
            kept_meta["exclude_from_recap"] = True
        if delayed:
            kept_meta[DELAYED_DELIVERY_META_KEY] = True
    # No ``cls``: a cron inject's in-memory ``cls`` is JSON that the emit path
    # would parse into ``meta`` over the row's real ``mid`` / ``injectKind``.
    copy = {
        "role": role,
        "content": str(row.get("content") or ""),
        "ts": str(row.get("ts") or ""),
        "meta": kept_meta,
    }
    return copy if local_turn_prompt_within_bounds(copy) else None


def unanswered_turn_opener(slot: _ChatSlot) -> "dict[str, Any] | None":
    """The newest row of *slot* when it opens a turn that nothing came back for.

    A queued follow-up's placeholder and assistant system notices are looked
    through; any other row (a reply, a streamed chunk, a tool row, an error, a
    ``notice`` such as the empty-response one, a Stop card, a cycle's ``done``)
    means the turn ran.
    """
    for row in reversed(slot.messages):
        role = row.get("role")
        meta = row.get("meta")
        if role == "queued" or is_system_notice(role, meta):
            continue
        if role in _LOCAL_TURN_OPENER_ROLES or (role == "inject" and _is_turn_inject(meta)):
            return row
        return None
    return None


#: Shown on the error row of a turn :func:`_begin_local_turn_marker` refused.
_NOT_SAVED_TEXT = "Kiro Crew could not save this message to disk, so it did not run it."


def _took_a_delivery(row: "dict[str, Any] | None") -> bool:
    """Whether *row* carries the id of a message an inbox delivered."""
    # Lazy import: ``session_deliver`` imports the runner this module is part of.
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    meta = (row or {}).get("meta")
    return isinstance(meta, dict) and bool(meta.get(DELIVERY_ID_META_KEY))


async def _begin_local_turn_marker(
    state: DashboardState,
    slot: _ChatSlot,
    generation: int,
    opener: "dict[str, Any] | None" = None,
) -> None:
    """Save the row that opened this turn, and that the turn is running, before dispatch.

    The transcript cannot record a process death: a turn cut by a force exit
    leaves partial assistant prose and finished tool rows, the same shape as a
    clean answer, and the restore heuristic reads it as finished. Recording the
    generation BEFORE any provider work begins means no output can outrun it,
    and every restore path turns a leftover value into the interruption row.

    One ordinary slot save does both: it appends the rows not saved yet, the
    opener among them, and then puts the generation and :func:`_turn_anchor` in
    ``history_turn_state``. So a death at any point after it keeps what the person
    sent. The opener is then on disk before the prompt is built; the builder leaves
    it out of the history it reads (:func:`turn_rows_on_disk`).

    The save is awaited to completion under cancellation, however
    many times it is delivered (``run_to_completion``: a graceful shutdown
    escalating after its timeout cancels the runner more than once), so the
    teardown clear that follows a cancelled turn is always ordered after it.
    Best-effort: a failure leaves the slot dirty for the next save and does not
    refuse the turn, but for the case below.

    A turn that took an inbox delivery must have that delivery's id, which its row
    carries, on disk before the model gets it, or a restart delivers the message
    again. When that save fails, the turn ends with an error instead.

    It is fenced to THIS slot incarnation. A tab closed mid-turn and
    reopened under the same key (``close_slot`` pops the slot, then waits up to
    2 s for the cancelled runner) resumes the same transcript, so the routing
    pin alone cannot tell the two apart; ``expected_slot_name`` rechecks
    ``state._slots`` under the owner lock and refuses once the map holds a
    different object, and the save registers itself for a close to wait on, so a
    cancelled runner that outlives its replacement never writes over it.
    A restricted session (``memory_mode`` other than ``persistent``) is saved like
    any other: every reader that learns gates on the line's ``memory_mode``.

    With *generation* ``0`` only the rows are saved, and the turn is not marked as running:
    a report wake asks for that, and marks it just before its prompt is sent
    (``mate_limited_reports.before_send``).
    """
    await _save_local_turn_marker(state, slot, generation, opener, required=False)


async def _save_local_turn_marker(
    state: DashboardState,
    slot: _ChatSlot,
    generation: int,
    opener: "dict[str, Any] | None",
    *,
    required: bool,
) -> None:
    """:func:`_begin_local_turn_marker`'s save. With *required* the turn ends with an error
    when it fails, as one that took a delivery does."""
    row = _turn_opener(slot, opener)
    slot._turn_in_flight_generation = generation
    slot._turn_in_flight_anchor = _turn_anchor(slot, row)
    slot._turn_in_flight_prompt = _local_turn_opening_row(slot, opener)
    if generation > 0:
        await _turn_admitted(slot, slot._turn_in_flight_prompt)
    if state.conversation_log is None:
        return
    # A close has raised its fence: it saves the window itself, and a write from
    # here would have nothing left to order against it.
    if getattr(slot, "is_closing", False):
        slot._dirty = True
        if required:
            raise RuntimeError(_NOT_SAVED_TEXT)
        return
    required = required or _took_a_delivery(opener or row)
    saved = False
    try:
        # A save that a newer queue save overtook writes nothing and says so: try again.
        for _attempt in range(3 if required else 1):
            saved = saved or await run_to_completion(
                save_slot_off_loop(
                    state,
                    slot,
                    force=True,
                    best_effort=not required,
                    expected_history_key=slot_history_key(slot),
                    expected_slot_name=slot.key,
                )
            )
    except Exception as exc:
        slot._dirty = True
        raise RuntimeError(_NOT_SAVED_TEXT) from exc
    if required and not saved:
        raise RuntimeError(_NOT_SAVED_TEXT)


def _turn_anchor(slot: _ChatSlot, opener: "dict[str, Any] | None") -> dict[str, str]:
    """The rows that tell a restore which turn this is (``history_turn_state``).

    ``mid`` and ``ts`` are the opener's. ``after_mid`` is the newest other row the
    transcript will hold when the turn starts: a Regenerate opens on a row whose old,
    finished reply comes after it.
    """
    before = next(
        (
            mid
            for row in reversed(slot.messages)
            if row is not opener and durable_row_count((row,)) and (mid := row_mid(row))
        ),
        "",
    )
    return {
        "mid": (row_mid(opener) or "") if opener else "",
        "ts": str(opener.get("ts") or "") if opener else "",
        "after_mid": before,
    }


def turn_rows_on_disk(slot: _ChatSlot, *, unstarted: int = 1) -> int:
    """How many of the transcript's last rows belong to the turn being prepared.

    A history read for the prompt skips them: the opener travels as the prompt
    itself, a message waiting behind it has its own turn, and the reply a Regenerate
    replaces must not come back as an answer. ``0`` when the opener was not saved,
    or when other work follows it, which a skip would drop from the history.
    *unstarted* is the answer for a slot no turn was started on.
    """
    anchor = getattr(slot, "_turn_in_flight_anchor", None)
    if not isinstance(anchor, dict):
        return unstarted
    replaced = {id(row) for row in regenerate_replaced_rows(slot)}
    skipped = 0
    for row in reversed(slot.messages[: slot._disk_window_len]):
        if not durable_row_count((row,)):
            continue
        skipped += 1
        if anchor["mid"] and row_mid(row) == anchor["mid"]:
            return skipped
        if row.get("role") in ("assistant", "tool") and id(row) not in replaced:
            return 0
    return 0


def _retire_local_turn_marker(slot: _ChatSlot, generation: int) -> bool:
    """Clear the in-memory marker for one turn without touching a successor's.

    Returns whether this call cleared it. A successor can be admitted in the
    same slot before this turn's teardown finishes (the queue drain installs a
    new task with its own generation), so only the generation that wrote the
    marker may retire it.
    """
    if generation <= 0 or slot._turn_in_flight_generation != generation:
        return False
    slot._turn_in_flight_generation = 0
    slot._turn_in_flight_prompt = None
    slot._turn_in_flight_anchor = None
    _turn_retired(slot)
    return True


def land_turn_end(turn: _ChatTurn) -> None:
    """Mark a turn's newest row as its end, ahead of the save that keeps the reply.

    The mark otherwise comes with the queue hand-off (``turn_end_row._mark_turn_end``),
    after that save, and changing a saved row costs a rewrite of the whole transcript.
    Not for a turn that already knows it goes on. A continuation queued after this, by
    the Stop hook, takes the mark back (:func:`reopen_turn_end`).
    """
    slot = turn.slot
    if turn._prompt_depth == 0 and not (
        turn._recovering_promise
        or turn._recovering_compaction
        or turn._recovering_provider_artifact
        or turn._recovering_infra
        or turn._noticed_leak
        or turn._queued_own_recovery
        or _next_queued_is_recovery_continuation(slot)
    ):
        turn._landed_end_row = _stamp_turn_end(slot)


def reopen_turn_end(turn: _ChatTurn) -> None:
    """Take :func:`land_turn_end`'s mark back: *turn* queued its own continuation."""
    row = getattr(turn, "_landed_end_row", None)
    if row is None:
        return
    turn._landed_end_row = None
    row["meta"] = {key: value for key, value in row["meta"].items() if key != "turn_end"}
    turn.slot._dirty = True
    _patch_turn_end(turn.slot, row, False)


async def _clear_local_turn_marker(
    state: DashboardState, slot: _ChatSlot, generation: int, turn: "_ChatTurn | None" = None
) -> None:
    """Durably clear one turn's marker on an exit that wrote no other save.

    The landed path retires the marker in memory right before its own transcript
    save, so the omission rides that write. Every other exit -- an error card,
    a Stop, a recovery re-queue -- reaches here and pays one forced save, since
    a restart before the periodic flush would otherwise read the stale value
    and flag a turn that ended in plain sight as interrupted.
    """
    if not _retire_local_turn_marker(slot, generation):
        return
    if turn is not None:
        # In this save, or the queue hand-off changes a saved row just after it.
        land_turn_end(turn)
    # ``best_effort`` re-arms ``_dirty`` on failure so the flush retries the
    # omission; until then a stale on-disk value fails safe to one extra
    # recovery prompt rather than a missed interruption. The identity pins
    # refuse the write when a same-key replacement now owns the transcript
    # (see ``_begin_local_turn_marker``): the replacement's own saves carry
    # its marker state, and the live window is the replacement's, not this one.
    await save_slot_off_loop(
        state,
        slot,
        force=True,
        expected_history_key=slot_history_key(slot),
        expected_slot_name=slot.key,
    )
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on() and state._slots.get(slot.key) is not slot:
        from kiro_crew.dashboard import open_tabs_fabric  # noqa: PLC0415 -- on only

        await open_tabs_fabric.forget_turn(state, slot)  # That save was refused.


def _gateway_shutdown_requested(state: DashboardState) -> bool:
    """Whether the process is going away, read without retaining the event.

    A signal shutdown sets ``shutdown_event``. The in-app restart (dashboard
    restart and update apply) never does: it drains with ``close_all()`` and
    re-execs. Both end turns because the process is ending, so both count.
    """
    return process_shutdown_requested(state.sessions)
