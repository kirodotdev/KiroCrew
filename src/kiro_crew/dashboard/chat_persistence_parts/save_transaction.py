"""The dashboard slot save transaction.

``_save_slot_to_history`` (the snapshot, the refusals, the transcript lock, the
atomic replace and the witness stamping), its on-loop entry point
``save_slot_off_loop`` with the close fence it applies, the shutdown save of every
slot, and the wait for the turns ``close_all`` cut off. Composed onto
:mod:`kiro_crew.dashboard.chat_persistence`; see this package's ``__init__``. New
save-path orchestration goes here; a new rule the save consults goes to its
``slot_persistence`` owner.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_persistence import (
        TRANSCRIPT_REPLACE_BUDGET_SECONDS,
        DashboardState,
        HistoryLockBusy,
        SlotRegistry,
        TakeoverBasis,
        _ChatSlot,
        _display_verdicts,
        _keep_owed_after_refusal,
        _line_is_this_slots,
        _metadata_line,
        _queue_snapshot_is_stale,
        _record_pending_memory_mode,
        _restored_rows,
        _rotated_edit,
        _takeover_ordering,
        _transcript_merge,
        _transfer_basis_to_worker,
        _truncation_claim_scope,
        _write_guards,
        apply_pending_slot_memory_mode,
        atomic_write,
        is_channel_session_key,
        logger,
        queue_persist_signature,
        register_guarded_history_write,
        slot_history_key,
        transcript_lock_stems,
    )


def save_all_slots_to_history(state: DashboardState) -> None:
    """Save all active slots to history. Called on gateway shutdown."""
    # Which chats hold an approval mode, for the next boot's notice that the
    # restart ended it. First, because it is one small file and the per-slot
    # saves below can use up the caller's shutdown deadline.
    from kiro_crew.dashboard import chat_trust_restart
    from kiro_crew.dashboard.decision_cards_kept import hand_to_line

    chat_trust_restart.record(state)
    for key in list(state._slots.keys()):
        # Re-fetch the occupant at each turn: this sequential pass takes real
        # disk time per slot while the loop can still recreate keys, and the
        # replacement's state — not a stale snapshot entry's — is what the
        # next startup must restore. The watch opens before the occupancy
        # re-read for the same reason the flush pass orders them that way: a
        # takeover before the open changes the occupant, one after it moves
        # the watch count past the basis, so neither goes unobserved by a
        # truncating (``_pending_rewrite``) save.
        # A refusal is not a commit, and shutdown has no later pass to lean
        # on: the process exits after this loop, so a save that lost its
        # ordering claim to a takeover must be answered HERE by saving the
        # occupant that won — its unsaved rows are what the next startup
        # restores. Two attempts bound the revisit: a takeover of the
        # takeover inside one shutdown pass is logged and yielded rather
        # than chased.
        for _attempt in range(2):
            slot = state._slots.get(key)
            if slot is None:
                break
            # A decision card's record keeps its waiting answer. An older gateway started
            # next reads only the chat's file, so this last save writes it there too.
            hand_to_line(slot)
            # A clean slot's rows are already on disk: ``_dirty`` stays True until
            # a save confirms them, and a queued prompt shows as queue drift. Its
            # metadata may not be: a model pick, for one, changes only the slot.
            # So a clean slot builds its line as usual and is written only when
            # that line differs from the one on disk. Rewriting the whole
            # transcript to put the same bytes back used up the shutdown
            # deadline before the slots that do owe a write got theirs.
            clean = (
                not getattr(slot, "_dirty", True)
                and not getattr(slot, "queue_persist_pending", False)
                and not getattr(slot, "_metadata_persist_inflight", 0)
            )
            basis = SlotRegistry.open_takeover_basis(state, key)
            try:
                if state._slots.get(key) is not slot:
                    continue
                try:
                    committed = _save_slot_to_history(
                        state,
                        slot,
                        force=True,
                        takeover_basis=basis,
                        unless_unchanged=clean,
                        rotate=False,  # Seconds on a long chat: the deadline is for saves.
                    )
                except Exception:
                    logger.error("Shutdown: failed to save slot %s", slot.key, exc_info=True)
                    break
            finally:
                SlotRegistry.close_takeover_basis(state, basis)
            if committed or state._slots.get(key) is slot:
                break
            logger.warning(
                "Shutdown: save for slot %s lost its key to a takeover; saving the "
                "current occupant instead",
                key,
            )
        else:
            logger.warning(
                "Shutdown: slot %s changed hands twice during the pass; the newest "
                "occupant's window is restored from disk state at next startup",
                key,
            )
    # A chat started ahead of its use, and never used, is no conversation to come back to.
    from kiro_crew.dashboard import ready_worker

    try:
        ready_worker.forget_unused(state)
    except Exception:
        logger.debug("Shutdown: an unused chat's record was kept", exc_info=True)
    # Snapshot the open-tab set so the next startup restores them. This is
    # belt-and-braces vs the periodic flush snapshot — it ensures graceful
    # shutdown captures the very latest state, including tabs whose
    # _dirty was False but were still visually present in the sidebar.
    try:
        state._persist_open_slots()
    except Exception:
        logger.debug("Shutdown: open_slots snapshot failed", exc_info=True)
    # The rows those tabs show, read by a page that opens before the next start has
    # rebuilt them. After the saves above, so each names its transcript as it is now.
    from kiro_crew.dashboard import short_list

    short_list.save(state, force=True)
    # Same reasoning for the context-meter readings: a graceful restart is the
    # case the reopen seed exists to serve, so the last reading must reach disk
    # rather than waiting for a periodic flush that will not come.
    try:
        state._persist_context_snapshots()
    except Exception:
        logger.debug("Shutdown: context snapshot flush failed", exc_info=True)
    # Last, because the next start only reads more transcripts without it.
    log = getattr(state, "conversation_log", None)
    save_listing = getattr(log, "save_listing_index", None)
    if save_listing is not None:
        try:
            save_listing()
        except Exception:
            logger.debug("Shutdown: listing index save failed", exc_info=True)


async def wait_for_unwinding_turns(state: DashboardState | None) -> None:
    """Wait for the dashboard turns ``sessions.close_all()`` cut off to finish unwinding.

    The graceful shutdown, the update restart, the dashboard restart and the Slack
    restart each run :func:`save_all_slots_to_history`, then ``close_all()``, then
    exit or exec, and each awaits this right after ``close_all()``. A turn that was
    mid-reply saves the text its user watched stream as it unwinds, after that first
    save, and the exit or exec would otherwise beat it.

    Bounded by ``DASHBOARD_TURN_UNWIND_SECS``, and never cancelling: a turn still
    running at the deadline is left to the exit.
    """
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return
    unwinding = {
        task
        for task in (getattr(slot, "task", None) for slot in list(slots.values()))
        if isinstance(task, asyncio.Future) and not task.done()
    }
    if not unwinding:
        return
    from kiro_crew import gateway_shutdown_budget

    await asyncio.wait(unwinding, timeout=gateway_shutdown_budget.DASHBOARD_TURN_UNWIND_SECS)


# Transient/streaming roles that are never persisted (mirrors
# ``_build_message_entry``). A window-region disk line carrying one of these is
# not a real message and is never treated as a cross-process append to preserve.
# Canonically defined in ``state`` (imported above) so the trim path that must
# count durable rows shares the same set; re-exported here for this module's
# other readers (session_control, chat_handlers).


def _save_slot_to_history(
    state: DashboardState,
    slot: _ChatSlot,
    messages: list[dict] | None = None,
    *,
    closed: bool = False,
    closed_at: float | None = None,
    force: bool = False,
    rewrite: bool = False,
    expected_history_key: str | None = None,
    expected_disk_older_count: int | None = None,
    expected_rotation_generation: int | None = None,
    expected_live_tail: _rotated_edit.LiveTail | None = None,
    expected_slot_name: str | None = None,
    rows_only: bool = False,
    pending_mode_slot: _ChatSlot | None = None,
    mutes_opened_override: bool | None = None,
    muted_override: bool | None = None,
    source_links_off_override: bool | None = None,
    after_commit_under_lock: Callable[[], None] | None = None,
    refuse_stale_empty_merge: bool = False,
    turn_timeout_override: tuple[int | None] | None = None,
    autocompact_override: tuple[float | None] | None = None,
    after_commit_on_transcript: Callable[[], None] | None = None,
    retired_rows: list[dict] | None = None,
    takeover_basis: TakeoverBasis | None = None,
    unless_unchanged: bool = False,
    rotate: bool = True,
) -> bool:
    """Persist slot messages to JSONL history (append-safe).

    ``rotate=False`` (the shutdown save, and every save a turn or a request awaits)
    leaves a file that is due for rotation whole and marks the slot
    ``_rotation_owed``; the periodic flush rotates it once no turn runs.

    ``unless_unchanged`` is for a slot whose rows are already on disk (the
    shutdown save of a clean slot): the line is built as usual, and nothing is
    written when it equals the line on disk.

    The session file is a **frozen prefix** (the first ``slot._disk_older_count``
    lines, older than the in-memory window, copied verbatim and never rewritten,
    so a restart that loaded only a recent window cannot destroy older history)
    plus the **live window** ``slot.messages``, re-serialized in full on every
    save so in-place edits and ``_flush_segment`` reordering persist.

    ``rewrite=True`` (implied by an explicit *messages* snapshot) is for
    operations that truncate the window on purpose (rewind/regenerate/fork); the
    dropped tail is archived first via ``_archive_dropped_lines``.
    ``retired_rows`` names the rows such a snapshot removes on purpose, so rows
    another writer appended after the snapshot survive (see ``compose_payload``).
    An empty list says the snapshot only adds rows: it is appended when it can be.

    Concurrency: ``_flush_dirty_slots`` runs this in an executor thread while the
    event loop mutates ``slot.messages``, so it works only on a snapshot of the
    window and its matching ``_disk_older_count``. ``expected_disk_older_count``
    is that count, read in the same synchronous stretch that froze *messages*: a
    front trim in between would emit the trimmed rows twice, so drift refuses the
    save instead. Ignored without *messages*.

    ``rows_only`` leaves the metadata line's slot-owned fields as on disk (owning
    only :data:`~kiro_crew.history.ROWS_ONLY_OWNED_META_KEYS`, deferring
    :data:`~kiro_crew.history.ROWS_ONLY_DEFERRED_META_KEYS`, ``closed`` included).
    It is for the close/cleanup hand-over drain writing onto a transcript a
    same-key replacement now holds; it applies only when the line's ``tab_id``
    shows another writer, since a popped slot is never flushed again.

    ``refuse_stale_empty_merge`` lets the empty-window merge refuse a stale queue
    snapshot or a replaced slot. Only the periodic flush passes it, because it
    retries next tick; forced route saves must never report an acknowledged edit
    as refused.

    Pass ``rewrite=True`` (or an explicit *messages* snapshot, which implies it)
    for operations that INTENTIONALLY truncate the window (rewind/regenerate/
    fork): the file is rebuilt as ``meta + frozen_prefix + serialize(snapshot)``
    and the dropped window tail is archived first via ``_archive_dropped_lines``.

    Concurrency: ``_flush_dirty_slots`` runs this in an executor thread
    while ``_run_chat`` mutates ``slot.messages`` on the event loop. We snapshot
    ``list(slot.messages)`` (a single GIL-atomic attribute read) and the matching
    ``slot._disk_older_count`` up front, then operate only on that snapshot, so a
    concurrent ``_flush_segment`` reassigning ``slot.messages`` cannot interleave
    with the read-serialize-write and skip/duplicate a message.

    Operates ONLY on this slot's own single session file (``_path(history_key)``);
    tab_id chaining is 1:1 (a slot's tab_id maps to exactly one file — fork makes
    a fresh slot with its own file), so this never reads/writes a sibling and
    legacy no-tab_id sessions stay isolated.

    ``rows_only``: persist the window but leave the metadata line's slot-owned
    fields as they are on disk, keeping authority over only
    :data:`~kiro_crew.history.ROWS_ONLY_OWNED_META_KEYS`. It exists for the one
    caller whose slot is not the transcript's only writer: the close/cleanup
    hand-over drain, which writes a popped slot's unsaved rows onto a transcript a
    concurrent same-key replacement now holds. The default rebuild would revert
    whatever that replacement had already published (a folder or a pinned title
    from ``POST /api/chat/slots``, a tag, a pin), so the rows move and the line does
    not. The deferred set is
    :data:`~kiro_crew.history.ROWS_ONLY_DEFERRED_META_KEYS`, which is wider than the
    owned fields alone: a title's provenance and refresh budget describe the title
    and travel with it. It includes ``closed``/``closed_at``, so an open-shaped
    rows-only write does not erase a dismissal the replacement committed while this
    one was in flight.

    The deferral is conditional on there being another writer to defer to, decided
    from the line's ``tab_id``: a line this slot published itself, or no line at
    all, gets the ordinary rebuild. Otherwise the flag would cost the popped slot
    its own uncommitted metadata — an edit is acknowledged when it lands in memory
    and persists on a later flush, and after the pop no flush ever visits that slot
    again.

    ``expected_disk_older_count`` pairs an explicit *messages* snapshot with the
    ``slot._disk_older_count`` the caller observed in the SAME synchronous stretch
    it froze that snapshot in. A snapshot is internally consistent by
    construction, but the frozen-prefix boundary it must be written against is
    not: a concurrent ``append`` at the window cap trims the front and credits
    the trimmed rows to ``_disk_older_count``, so a snapshot frozen before that
    trim, written against the counter read after it, emits those rows twice —
    once in the frozen prefix and once at the head of the snapshot. Supplying the
    paired count makes that drift refuse the save (``False``, nothing written)
    instead of committing a duplicated transcript; a caller that reads the live
    counter itself cannot detect the drift at all. Ignored without *messages*,
    where the bounded retry below already takes both halves together.

    ``expected_rotation_generation`` is the transcript's ``rotation_generation``
    a truncating caller read before it cut its snapshot. A save that finds
    another one under the transcript lock refuses (``False``, nothing
    written): the file was rotated or rewritten since, so the cut cannot
    vouch for the rows it drops.

    ``expected_live_tail`` is what an edit of a chat with archived rows was allowed
    to drop (``rotated_edit.read``). The same check then also asks, under the
    lock, that the dropped rows are still the live file's alone.

    ``takeover_basis`` anchors a truncating write's publication-ordering claim
    to the caller's dispatch instant: a takeover watch opened while the caller
    could still vouch that this slot was the live occupant of its key. A
    takeover firing between that instant and the claim's registration has no
    claim to mark, so the registration compares the watch's count against the
    basis snapshot and a moved value makes the claim be born overtaken — the
    commit gate then refuses exactly as it does for a takeover that marks the
    claim mid-write. The dispatcher that opened the basis closes it once this
    save's outcome is in hand. ``None`` means the claim observes takeovers
    only from its registration on. Ignored for non-truncating saves.

    Returns ``False`` when the delete-won guard aborted the save because the
    session was permanently deleted while this save awaited the lock, when
    the slot's routing moved off ``expected_history_key``, when
    ``expected_disk_older_count`` drifted, or when a truncating write lost its
    publication-ordering claim because a same-name takeover began before the
    commit gate — the in-memory window was NOT persisted and must not be
    treated as durable. Every other completion (including the benign no-op
    skips) returns ``True``.
    """
    if not state.conversation_log:
        return True
    pending_mode_target = pending_mode_slot or slot
    if closed:
        from kiro_crew.dashboard.decision_cards_kept import hand_to_line

        # A closed chat has only its file: a decision card's waiting answer goes there.
        hand_to_line(slot)
    # An explicit message snapshot always means "this is the full authoritative
    # window state" → rewrite. Edit paths (rewind/regenerate/fork) pass a snapshot.
    # A slot left in _pending_rewrite by a failed inline rewrite also takes
    # the archive-safe rewrite path until it succeeds.
    if messages is not None or slot._pending_rewrite:
        rewrite = True
    if rewrite:
        # An append-shaped dispatch that turned truncating in the gap (a
        # regenerate whose inline save failed set ``_pending_rewrite`` after
        # the dispatch) raises its basis here, before the claim below, so a
        # reader asking whether this key's ordering is pending counts this
        # save from now on.
        SlotRegistry.mark_basis_truncating(state, takeover_basis)
    # Read first of all: an edit's save counts itself last, after the marks that are read
    # below, so none of its marks can move one of them while this count stays.
    edits_basis = slot._disk_edits
    # The count of the committed queue values as it stands BEFORE this save reads the
    # queue, so the guard inside the lock can tell "another writer committed since" from
    # "the queue moved since". Taken first, which is the conservative order: a
    # writer that commits between here and the read costs a refused pass, never a
    # committed value this save could not prove.
    queue_write_basis = slot._queue_commits
    # Likewise first: a save that commits between here and the copy costs one more copy.
    commits_basis = slot._disk_commits
    # Read before the copy, so the check under the lock can tell a window
    # copied before a Regenerate swap committed (see ``snapshot_predates_swap``).
    swap_basis = _write_guards.swap_basis(slot)
    # Read before the count: a count another save re-bases after this read is
    # then counted again under the lock instead of trusted.
    prefix_generation = slot._disk_older_generation
    snapshot = _write_guards.paired_window_snapshot(slot, messages, expected_disk_older_count)
    if snapshot is None:
        return False
    window, queue_snapshot, queue_candidates, disk_older = snapshot
    note_auth_key, history_key, routed_binding = _write_guards.routing_snapshot(slot)
    if expected_history_key is not None and history_key != expected_history_key:
        # The caller authorized a write against a specific transcript and the
        # slot's routing moved before this snapshot (a rebind on the event
        # loop wins any race with this worker). Writing would land the
        # caller's mutation on a transcript it never authorized -- refuse the
        # whole save instead, exactly like the delete-won guard: return False
        # with nothing written, and let the caller roll back and re-decide.
        logger.warning(
            "Slot %s save refused: routing moved from %s to %s during the write",
            slot.key,
            expected_history_key,
            history_key,
        )
        return False
    window = _write_guards.drop_notes_authorized_elsewhere(slot, window, note_auth_key)

    # The two retryable refusals, evaluated under the transcript lock by both the
    # empty-window merge and the full save below. Each returns the reason to log,
    # or ``None`` to proceed.
    def _queue_line_is_ours(meta: dict) -> bool:
        # A rows-only write over another holder's line defers the queue key to
        # that line, so it neither decides nor commits the queue.
        return not (rows_only and meta and not _line_is_this_slots(slot, meta))

    def _stale_queue_refusal(meta: dict) -> str | None:
        # The lock orders the queue writers' commits, not their reads, so a
        # writer holding an older queue can arrive here second.
        if _queue_line_is_ours(meta) and _queue_snapshot_is_stale(slot, queue_write_basis):
            return (
                "another writer committed a newer queued-prompt value "
                "while this save held an older snapshot"
            )
        return None

    def _replaced_refusal() -> str | None:
        if expected_slot_name is not None and state._slots.get(expected_slot_name) is not slot:
            return f"slot {expected_slot_name} was replaced before the write committed"
        return None

    if not window:
        # A restored row whose window is still pending has every row on disk
        # already, so anything that dirtied it is a metadata edit (a rename, a
        # colour) and the metadata-only merge is its whole save.
        if force or closed or (getattr(slot, "window_pending", False) and slot._dirty):

            def _refusal_under_lock(meta: dict) -> str | None:
                return _stale_queue_refusal(meta) or _replaced_refusal()

            window_pending, log = getattr(slot, "window_pending", False), state.conversation_log

            def _committed_under_lock() -> None:
                if after_commit_under_lock is not None:
                    after_commit_under_lock()
                # A slot whose rows are not loaded has not read the state left for it
                # yet, and one that was replaced must not touch its successor's.
                if window_pending or _replaced_refusal() is not None:
                    return
                from kiro_crew import history_turn_state

                # ``{}``: the times a reader gets now are stored again with the turn.
                history_turn_state.record(
                    log._path(history_key),
                    "{}",
                    json.dumps(log.get_metadata(history_key)),
                    slot._turn_in_flight_generation,
                    slot._turn_in_flight_anchor,
                )

            refusal = _metadata_line.merge_empty_window(
                state.conversation_log,
                slot,
                history_key,
                live_session=note_auth_key,
                queue_snapshot=queue_snapshot,
                closed=closed,
                closed_at=closed_at,
                pending_mode_target=pending_mode_target,
                # Only the periodic flush opts in. A close commits
                # unconditionally, as it does on main: its callers ignore a
                # refused save, so a refusal would leave an open-shaped line
                # that a restart resurrects.
                refusal_under_lock=(
                    _refusal_under_lock if refuse_stale_empty_merge and not closed else None
                ),
                # A route save (tag, folder, pin, transfer) is not refused, but
                # an older queue snapshot must not overwrite a newer committed
                # queue either: the route's edit commits and the queue key is
                # left as it is on disk, still owed to the next save.
                queue_deferred_under_lock=(
                    (lambda meta: _stale_queue_refusal(meta) is not None)
                    if not refuse_stale_empty_merge and not closed
                    else None
                ),
                mutes_opened_override=mutes_opened_override,
                muted_override=muted_override,
                source_links_off_override=source_links_off_override,
                after_commit_under_lock=_committed_under_lock,
                turn_timeout_override=turn_timeout_override,
                autocompact_override=autocompact_override,
                after_commit_on_transcript=after_commit_on_transcript,
                routed_binding=routed_binding,
                unless_unchanged=unless_unchanged,
            )
            if refusal is not None:
                logger.warning("Slot %s empty-window save refused: %s", slot.key, refusal)
                _keep_owed_after_refusal(slot)
                return False
        return True
    # Skip a pure no-op: a freshly resumed slot with no new AND no edited
    # messages. ``slot._dirty`` is set by both append and in-place edits
    # (update_message / _resolve_stop_event / file-change + mcp_oauth patches),
    # so a dirty slot whose length merely equals the resumed count still falls
    # through and re-serializes the window — otherwise an in-place edit after
    # resume would never reach disk. closed/force/rewrite always proceed.
    if (
        slot._resumed_count > 0
        and len(window) <= slot._resumed_count
        and not slot._dirty
        and not slot._rotation_owed
        # A queued prompt lives on the metadata line, so a slot whose window has
        # not grown since resume can still owe one. Skipping here would leave
        # that prompt with no durable copy for as long as the slot stays quiet.
        and not slot.queue_persist_pending
        and not closed
        and not force
        and not rewrite
    ):
        return True
    observed_history_key = str(getattr(slot, "_disk_meta_key", "") or "")
    if observed_history_key and not _write_guards._same_transcript(
        observed_history_key, history_key
    ):
        # A drifted save verifies the observed source A before committing target B.
        # Hold both physical lock sets across that whole check-then-write span so
        # delete_session(A) cannot unlink A after verification and let its rows be
        # published into B. locked_stems deduplicates and sorts the union, matching
        # every transcript writer's order and avoiding cross-key deadlock.
        save_lock = state.conversation_log.locked_stems(
            (
                *transcript_lock_stems(observed_history_key),
                *transcript_lock_stems(history_key),
            )
        )
    else:
        # Keep the ordinary one-transcript path on its existing lock.
        save_lock = state.conversation_log._locked(history_key)
    try:
        # Hold the SAME per-session cross-process lock that ``append`` /
        # ``append_off_loop`` / rotate / rewrite / metadata mutations take, across
        # the whole read-modify-atomic_write below (metadata read, frozen-prefix
        # read, archive-diff read, and the file-replacing ``atomic_write``).
        # Without it, a concurrent ``append_off_loop`` (e.g. a workflow/cron
        # result appended to the originating dashboard session) can land between
        # this save's snapshot of the file and its ``atomic_write`` — the save
        # then replaces the file with meta+frozen+window and silently deletes the
        # acknowledged append. The selected lock serializes the writers so neither
        # is lost. On the event loop it makes ONE non-blocking acquire per stem and
        # raises ``HistoryLockTimeout`` under contention (never blocking the loop);
        # ``save_slot_off_loop`` routes on-loop callers to a worker thread so they
        # take the patient acquire path instead of dropping the save.
        #
        # The claim scope opens BEFORE the lock and closes after it: the lock
        # serializes writers on the transcript, while the claim orders this
        # truncating write against same-key slot publication, which never takes
        # the lock (the cleanup pops ``state._slots[name]`` and the facade
        # republishes through ``SlotRegistry.put_slot`` on the event loop). The
        # decision the claim carries is consumed at the commit gate directly
        # above the payload composition, whose dropped-line archive is the
        # rewrite's first mutation.
        with (
            _truncation_claim_scope(
                state,
                slot,
                rewrite=rewrite,
                expected_slot_name=expected_slot_name,
                takeover_basis=takeover_basis,
            ) as _claim,
            save_lock,
        ):
            # ── Swap-won guard ──────────────────────────────────────────────
            # A save copies the window before it waits for this lock, and a
            # Regenerate swap publishes its commit inside this same lock. A copy
            # that predates the commit (or falls in its commit-to-memory stretch)
            # still holds the reply the swap retired, and lacks the variants it
            # gave the new reply; writing it would undo the swap on disk.
            if _write_guards.snapshot_predates_swap(slot, swap_basis):
                if messages is not None:
                    # A caller's own snapshot cannot be re-taken here: refuse,
                    # and the caller re-decides against the swapped window.
                    logger.warning(
                        "Slot %s save refused: a Regenerate swap committed after its snapshot",
                        slot.key,
                    )
                    _keep_owed_after_refusal(slot)
                    return False
                retaken = _write_guards.snapshot_under_lock(state, slot, note_auth_key)
                if retaken is None:
                    return False
                window, queue_snapshot, queue_candidates, disk_older = retaken
                # ``queue_write_basis`` stays the first copy's: an edit may have followed
                # the swap, and only the overtaken-copy guard below asks for one.
            existing_meta, _meta_readable, _line_corrupt = _write_guards.read_line_for_save(
                state.conversation_log, slot, history_key
            )

            # ── Closed-chat guard ───────────────────────────────────────────
            # The turn of a closed chat can save after the chat was opened again. The file is
            # the opened slot's then: the queue, pin and name on its line, and the rows that an
            # edit left. This save only adds the rows that it has not saved yet. A close and a
            # save that an edit of the line forces write the line themselves, and a caller that
            # asked for rows only goes by the id on the line.
            path = state.conversation_log._path(history_key)
            only_adds = (
                messages is None
                and not (closed or force or rows_only)
                and _write_guards.went_on_without(state, slot, path)
            )

            # ── Overtaken-copy guard ────────────────────────────────────────
            # Never put an older copy back. When another save of the slot committed since
            # this one copied the chat, a save that took its copy itself takes it again
            # here and goes on: refused, it would leave a finished answer out of the file,
            # or tell the person "no" for a pin, folder or tag that the other save may have
            # written. Its own count tells, not the queue alone: a save with the same queue
            # can have newer rows.
            #
            # A caller's own copy cannot be taken again. Nor does a new copy help when the
            # slot does not show what is in the file: an edit was saved since, which is in
            # the file before memory shows it, or the slot was bound to another transcript
            # (asked after the copy, because that can happen while it is made). Such a save
            # is refused when its queue is the older one: nothing is written, the queue stays
            # owed by the drift check, and the next pass decides against what exists then.
            refusal = None if only_adds else _stale_queue_refusal(existing_meta)
            if refusal is not None or (not only_adds and slot._disk_commits != commits_basis):
                if messages is None and slot._disk_edits == edits_basis:
                    # Before the copy, as for the first one.
                    generation = slot._disk_older_generation
                    retaken = _write_guards.snapshot_under_lock(state, slot, note_auth_key)
                    if retaken is None:
                        # No flush comes after the last save of a closed chat's turn, and
                        # the copy it has can be older than what the close wrote.
                        if closed or force or state._slots.get(slot.key) is slot:
                            return False
                        only_adds, refusal = True, None
                    elif slot_history_key(slot) == history_key:
                        window, queue_snapshot, queue_candidates, disk_older = retaken
                        prefix_generation, refusal = generation, None
                if refusal is not None:
                    logger.warning("Slot %s save refused: %s", slot.key, refusal)
                    _keep_owed_after_refusal(slot)
                    return False
            queue_line_is_ours = _queue_line_is_ours(existing_meta)

            if _write_guards.delete_won(
                slot,
                path,
                existing_meta,
                meta_readable=_meta_readable,
                line_corrupt=_line_corrupt,
                history_key=history_key,
                conv_log=state.conversation_log,
            ):
                return False
            # ── Recreate-won guard ──────────────────────────────────────────
            # Re-read the live occupant of the slot's map key INSIDE the lock,
            # after the patient off-loop acquire. A truncating caller checks
            # object identity before dispatching this write, but the executor
            # wait between that check and here frees the event loop, and a
            # same-name close-and-recreate is not serialized against the slot's
            # own lock (the cleanup pops ``state._slots[name]`` and
            # ``get_or_create_slot`` re-inserts, neither taking it). A recreate
            # that resumes the SAME transcript keeps ``history_key`` identical,
            # so the routing guard above waves it through. Confirming the map
            # still holds THIS slot object, at the commit boundary with no await
            # before the write, is what catches it: if the map now holds a
            # replacement the original slot is being torn down and its
            # truncation has no future, so refuse the whole save (``False``,
            # nothing written) rather than land the stale snapshot on the
            # replacement's transcript. This check covers takeovers that are
            # already PUBLISHED; a takeover still between its pop and its
            # publication — or between publication and its transcript read —
            # is what the truncation claim's commit gate below decides, since
            # no map re-read can observe a replacement that does not exist yet.
            refusal = _replaced_refusal()
            if refusal is not None:
                logger.warning("Slot %s save refused: %s", history_key, refusal)
                # A refusal is not a commit, and the periodic writer cannot tell
                # the difference: it clears ``_dirty`` on any return that did not
                # raise. Keeping the state owed is what makes this guard safe for
                # a caller whose edit lives only in memory -- the same treatment
                # the other retryable refusals in this function already apply.
                _keep_owed_after_refusal(slot)
                return False
            if only_adds:
                return _write_guards.add_unsaved_rows(
                    state.conversation_log,
                    slot,
                    history_key,
                    existing_meta,
                    live_session=note_auth_key,
                )
            path.parent.mkdir(parents=True, exist_ok=True)
            # A caller's snapshot that retires no row only adds some (a decision card's
            # answer), so its bytes are an ordinary save's: the new rows appended, or
            # the whole file when it is not the one the last save left. An edit still
            # owed (``_pending_rewrite``) is written as the edit it is.
            adds_only = retired_rows == [] and not slot._pending_rewrite
            edits = rewrite and not adds_only
            meta_line, _mode, _durable_queue, retired_drop_ids, tab_id = (
                _metadata_line.build_full_line(
                    slot,
                    existing_meta,
                    live_session=note_auth_key,
                    closed=closed,
                    closed_at=closed_at,
                    window=window,
                    queue_snapshot=queue_snapshot,
                    queue_candidates=queue_candidates,
                    rewrite=edits,
                    rows_only=rows_only,
                    mutes_opened_override=mutes_opened_override,
                    muted_override=muted_override,
                    source_links_off_override=source_links_off_override,
                    turn_timeout_override=_metadata_line.turn_timeout_fold(
                        slot, turn_timeout_override, existing_meta, routed_binding, history_key
                    ),
                    autocompact_override=_metadata_line.autocompact_fold(
                        slot, autocompact_override, routed_binding, history_key
                    ),
                )
            )
            meta_str = json.dumps(meta_line) + "\n"
            if (
                unless_unchanged
                and not retired_drop_ids
                # Re-read under the lock: an in-place row edit can land while the
                # save waits for it, and that slot owes a write after all.
                and not slot._dirty
                and not slot.queue_persist_pending
                and json.loads(meta_str) == existing_meta
            ):
                return True

            if expected_rotation_generation is not None and (
                _write_guards.rotation_generation(existing_meta) != expected_rotation_generation
                or (
                    expected_live_tail is not None
                    and not _rotated_edit.holds(
                        state.conversation_log, history_key, expected_live_tail
                    )
                )
                or (
                    expected_rotation_generation == 0
                    and _write_guards.may_have_rotated_unseen(state.conversation_log, history_key)
                )
            ):
                logger.warning(
                    "Slot %s save refused: the transcript was rotated or rewritten during the write",
                    slot.key,
                )
                _keep_owed_after_refusal(slot)
                return False

            # ── Commit gate ─────────────────────────────────────────────────
            # The single atomic decision that orders this truncating write
            # against same-key slot publication. The recreate-won guard above
            # re-reads the map at the commit boundary, but a same-name
            # close-and-recreate is not serialized against the per-session
            # lock, so the event loop can still take the key over between that
            # check and the replace below — and shrinking the gap cannot help,
            # because the replacement's harm is READING the file after the
            # replace, not being published before the check. The claim makes
            # the ordering total instead: every takeover (publication, resume
            # read start) marks the claim, and this one mutex-guarded
            # transition decides the winner. Losing here means a replacement
            # began first — its read, serialized behind the lock this save
            # holds, must find the transcript the truncation never touched, so
            # refuse the whole save with nothing written. Winning means any
            # later takeover observes ``committed`` and knowingly resumes the
            # post-rewrite transcript.
            #
            # The gate sits above EVERY mutation the rewrite performs — the
            # payload composition below archives the dropped tail, which is
            # the first one — so a refusal leaves no trace: an archive written
            # before a refusal would record still-live rows as dropped. Between
            # the decision and the file replace only this save runs (the
            # per-session lock is held throughout), so nothing can observe the
            # file inside that stretch, and a takeover arriving there reads
            # the post-rewrite transcript its ``committed`` answer promised.
            if _claim is not None and not SlotRegistry.commit_truncation_claim(state, _claim):
                # Refused at the commit gate: a same-key takeover won. The
                # owner lands the hand-over shape's unsaved rows append-safely
                # under this lock, ahead of the takeover's queued read, and
                # leaves the refused state owed.
                _takeover_ordering.refuse_overtaken_rewrite(
                    state,
                    slot,
                    history_key,
                    window,
                    note_auth_key=note_auth_key,
                    messages=messages,
                    expected_slot_name=expected_slot_name,
                )
                return False

            # A size rotation by another writer since the count was taken can
            # leave it naming rows the window holds.
            prefix_rows = _write_guards.prefix_rows_after_rotation(
                slot, path, existing_meta, prefix_generation, window
            )
            rotated_out = 0 if prefix_rows is None else max(0, disk_older - prefix_rows)
            disk_older -= rotated_out
            # Digested before any row is built, so a row mutated after this
            # point reads as changed on the next save rather than as written.
            digests = _transcript_merge.row_digests(window)
            tail = _transcript_merge.appendable_tail(
                slot,
                path,
                history_key,
                window,
                digests,
                disk_older,
                meta_str,
                rewrite=edits,
                retired_rows=retired_rows or None,
            )
            # Text from a rewrite, a byte range of the transcript on a streamed
            # rewrite; on an append, the cache's entry, possibly a range.
            frozen_prefix: str | tuple | _transcript_merge.PrefixSource | None
            if tail is None:
                # How many rows sit before the window, for a rotation another
                # writer's append starts (``ConversationLog._maybe_rotate``): it
                # moves at most these, so the window's rows stay in this file and
                # no later save writes them back next to their archived copy. An
                # append save leaves the stamp, which can then only be low (the
                # prefix grows between full writes), so it only keeps more rows.
                meta_line["rows_before_window"] = disk_older  # ROWS_BEFORE_WINDOW_KEY
                meta_str = json.dumps(meta_line) + "\n"
                # A file whose rows are not UTF-8 is repaired first (its original
                # kept, see ``repair_undecodable``): the reads composing the full
                # write decode it strictly and would raise on every save. Only
                # here, past every refusal above, and never on an append.
                # Function scope: an owner imports only what the facade imports.
                from kiro_crew.history_rewrite import repair_undecodable

                repair_undecodable(state.conversation_log, history_key)
                payload, frozen_prefix, foreign_lines, drop_archives = (
                    _transcript_merge.compose_payload(
                        state,
                        slot,
                        path,
                        history_key,
                        window,
                        disk_older,
                        meta_str,
                        rewrite=edits,
                        retired_rows=retired_rows,
                        digests=digests,
                    )
                )
            else:
                # The file already holds everything but the new rows, and its first
                # line stays as the last full write left it.
                assert slot._append_basis is not None  # ``appendable_tail`` compared it
                meta_str = slot._append_basis[3]
                # The prefix cache stays valid only while its ``disk_older`` does.
                _cache = slot._frozen_prefix_cache
                frozen_prefix = _cache[3] if _cache and _cache[2] == disk_older else None
                payload, foreign_lines, drop_archives = "".join(tail), [], lambda: None

            _preserve_mtime: float | None = None
            # A save that keeps this slot's own close is not channel activity either.
            if (closed or _metadata_line.keeps_own_close(slot, closed, existing_meta)) and (
                slot.linked_session_key or is_channel_session_key(history_key)
            ):
                # This slot shares its transcript with a channel, and the
                # reconciler decides whether a close still stands by comparing
                # the file's mtime against ``closed_at``: activity newer than the
                # close means the conversation moved on and the tab comes back.
                # Writing the close flag IS a write, so it would advance mtime
                # past ``closed_at`` and make the close outrun itself — the tab
                # would reopen on the next pass. Restore the pre-close mtime so
                # only a genuine channel append can outrun the close.
                #
                # Gated on the TRANSCRIPT, not on ``linked_session_key``: an
                # UNBOUND channel tab (the session map could not resolve its
                # stem) writes this very same shared file, so testing the binding
                # left exactly that tab unprotected — its close bumped the
                # channel file's mtime and ``_close_stands`` then rejected the
                # close, resurfacing the tab on the next reconcile. Keeping the
                # ``linked_session_key`` arm makes this strictly additive for
                # cron- and workflow-linked slots, whose keys are not channel
                # keys but which also share a transcript.
                try:
                    _preserve_mtime = path.stat().st_mtime
                except OSError:
                    _preserve_mtime = None

            # Function scope: an owner imports only what the facade imports.
            from kiro_crew import history_turn_state
            from kiro_crew.dashboard.row_digests import newest_written_row

            # What the rows leave off the first line goes beside the transcript. Not for
            # a line that stays another live slot's: that slot keeps its own state.
            keeps_turn_state = not (
                rows_only and existing_meta and not _line_is_this_slots(slot, existing_meta)
            )
            if keeps_turn_state and slot._turn_in_flight_generation <= 0:
                history_turn_state.ends_with(path, newest_written_row(window))

            # Before the write: one that fails half way has changed the file too.
            slot._disk_commits += 1
            try:
                # The rename carries the transcript budget so a Windows reader
                # holding the file open does not fail the save inside the
                # count-based retry's short window. Off the event loop (the slot
                # save offloads) the budget is spent; on the loop the retry
                # re-raises at once and never sleeps.
                if tail is not None:
                    _transcript_merge.append_tail(path, tail)
                else:
                    if edits and isinstance(payload, str):
                        # Decided from the rows this rewrite writes, against the
                        # file under the lock. A failed read fails the save like
                        # a failed write, so the retry decides again.
                        kept = _metadata_line.consolidated_rows_kept(path, meta_line, payload)
                        if kept is not None:
                            meta_line["last_consolidated"] = kept
                            kept_meta_str = json.dumps(meta_line) + "\n"
                            payload = kept_meta_str + payload[len(meta_str) :]
                            meta_str = kept_meta_str
                    # A streamed payload copies its frozen prefix from the
                    # transcript instead of holding it in memory.
                    _transcript_merge.write_payload(
                        path,
                        payload,
                        atomic_write,
                        replace_budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS,
                    )
            except BaseException:
                # A failed save keeps nothing staged: its rows stay unjudged and
                # the next save offers them again. Nor does it keep an archive of
                # rows the unchanged transcript still holds.
                _display_verdicts.take_pending()
                drop_archives()
                raise
            # The rows just written are judged for display once, now, on the
            # verdict worker (display_verdicts); a cheap hand-off, not the work.
            # The write has committed, so a failed hand-off (a worker thread that
            # cannot start) skips only the projection: the save still reports the
            # commit, and no caller takes it for a write that did not land.
            try:
                _display_verdicts.submit_committed()
            except Exception:  # noqa: BLE001 - the transcript write already landed
                logger.warning("display verdicts: hand-off after the commit failed", exc_info=True)
            # The staged value is now durable. Flip the live flag HERE, still
            # inside the transcript ``_locked`` block, so a concurrent dirty
            # flush -- which needs this same lock to serialize the slot -- cannot
            # observe the still-prior flag and overwrite the committed value.
            # This is the full-save twin of the empty-window merge's
            # ``after_commit_under_lock`` hook; one save path or the other runs,
            # never both. Both hooks run on every commit here; only the merge
            # skips the first for a rebound slot (see ``merge_empty_window``).
            if after_commit_under_lock is not None:
                after_commit_under_lock()
            if after_commit_on_transcript is not None:
                after_commit_on_transcript()
            _record_pending_memory_mode(pending_mode_target, _mode)
            if keeps_turn_state:
                history_turn_state.record(
                    path,
                    meta_str,
                    json.dumps(meta_line) + "\n",
                    slot._turn_in_flight_generation,
                    slot._turn_in_flight_anchor,
                )
            # The write committed: the deferred-note drop records it retired
            # are now safe to consume (see ``build_full_line``). Discard is
            # idempotent, and a record consumed here is not needed again —
            # the retired entry left the durable hold in the same file replace.
            for retired_id in retired_drop_ids:
                slot._dropped_note_ids.discard(retired_id)
            if _preserve_mtime is not None:
                try:
                    os.utime(path, (_preserve_mtime, _preserve_mtime))
                except OSError:
                    # Best-effort: a failure only costs a resurfaced tab on the
                    # next pass, never data.
                    logger.debug(
                        "could not restore pre-close mtime for %s", history_key, exc_info=True
                    )
            # The witnesses below describe THIS file, so stamp them only while the
            # slot still routes to it: the loop can rebind the slot (a cron
            # re-link) while this worker writes, and stamping would then clear the
            # new transcript's ``_pending_rewrite``, over-claim ``_disk_window_len``
            # and feed the delete-won guard another file's identity. Skipping
            # leaves each witness at its conservative pre-save value. Everything is
            # computed BEFORE the re-check so the stamped region is assignments
            # only (no syscall for the loop to slip a rebind into).
            #
            # The cached post-write mtime proves THIS slot was the last writer, so
            # the next save may reuse the frozen prefix and take the O(window)
            # foreign-append fast path. The foreign lines just preserved are cached
            # too: they now sit in the window region, and a bare frozen+window
            # rebuild would delete them.
            #
            # The prefix is cached as where it sits in this file, not as its
            # text: a slot that stays open would otherwise hold a second copy of
            # its whole older history for as long as it lives.
            _post_write_cache: (
                tuple[float, int, int, str | tuple[int | None, ...], list[str]] | None
            )
            try:
                _st = path.stat()
            except OSError:
                _post_write_cache = None
            else:
                _post_write_cache = (
                    None
                    if frozen_prefix is None
                    else (
                        _st.st_mtime,
                        _st.st_size,
                        disk_older,
                        _transcript_merge.post_write_span(meta_str, frozen_prefix),
                        foreign_lines,
                    )
                )
            if isinstance(payload, _transcript_merge.StreamedPayload):
                # The prefix's row count is known, so the count is stored and
                # the next consolidation check does not re-read the file.
                _transcript_merge.store_count_after_write(
                    path,
                    payload.prefix.span_after(meta_str),
                    payload.tail.splitlines(keepends=True),
                )
            # What the next save needs to append instead of rewriting: only when
            # the file holds exactly meta + prefix + this window, so no foreign line.
            _identity = _transcript_merge.file_identity(path)
            _post_write_left = None if _identity is None else (str(path), _identity, meta_str)
            _post_write_basis = (
                (
                    str(path),
                    _identity,
                    disk_older,
                    meta_str,
                    digests,
                    _transcript_merge.first_file_change_row(window),
                )
                if _identity is not None and not foreign_lines
                else None
            )
            # The disk identity this save just wrote (carried forward from
            # ``existing_meta`` when present), so the delete-won guard can
            # recognize a file recreated by another writer after a permanent
            # delete on the NEXT save.
            _post_write_created_at = str(meta_line.get("created_at") or "")
            _post_write_generation = _write_guards.rotation_generation(meta_line)
            _post_write_ids = _write_guards.written_row_ids(window)
            if slot_history_key(slot) == history_key:
                # A rewrite (archive-safe) save succeeded → clear the pending-rewrite
                # flag so later saves return to the cheap default path.
                if edits:
                    slot._pending_rewrite = False
                # The count drops by the rows the rotation took, once: only a
                # save that read it before any other save re-based it moves it. A
                # caller's own snapshot (a rewind) puts back the count it read,
                # so its re-base is left to the next save.
                if slot._disk_older_generation == prefix_generation and (
                    messages is None or not rotated_out
                ):
                    moved = min(rotated_out, slot._disk_older_count)
                    slot._disk_older_rebases += 1
                    slot._disk_older_count -= moved
                    # The position base keeps counting the rows the rotation
                    # moved (``_disk_older_durable_count`` does not move), and
                    # this part of it records them.
                    slot._disk_older_rotated_rows += moved
                    slot._disk_older_generation = _post_write_generation
                    slot._disk_older_rebases += 1
                # How many window messages are now on disk, so memory trimming can
                # safely fold leading window messages into the frozen prefix.
                slot._disk_window_len = _write_guards.saved_rows_still_held(slot, window)
                slot._disk_row_ids = _post_write_ids
                slot._disk_meta_created_at = _post_write_created_at
                # A committed save is a direct observation of the file this slot
                # writes — even when the carried-forward metadata is legacy and
                # has no ``created_at`` for the identity string above.
                slot._disk_meta_observed = True
                # The key this identity was observed under is the target just
                # written — this block is already gated on
                # ``slot_history_key(slot) == history_key``. The delete
                # witnesses compare it against the live target to tell a routing
                # drift apart from a delete-recreate.
                slot._disk_meta_key = history_key
                _saved_to = _restored_rows.TabFiles({(history_key, _post_write_created_at): True})
                _saved_to.deletes = state.conversation_log.watch_tab(tab_id or "")
                _restored_rows.note_files(slot, _saved_to)
                slot._frozen_prefix_cache = _post_write_cache
                slot._append_basis = _post_write_basis
                slot._disk_left = _post_write_left
                if queue_line_is_ours:
                    # The queued prompts are now on disk, so the flush's drift
                    # check stops reporting them as owed until the queue moves
                    # again.
                    slot._queue_persisted_sig = queue_persist_signature(_durable_queue)
                # Function scope: an owner imports only what the facade imports.
                from kiro_crew.dashboard import late_results

                late_results.committed(slot, window, digests)
            else:
                logger.warning(
                    "Slot %s was rebound from %s while its save was in flight; "
                    "leaving the persistence witnesses at their pre-save values",
                    slot.key,
                    history_key,
                )
            if edits and messages is not None:
                slot._disk_edits += 1  # the last of this save's marks: see where it is read
            # A dashboard chat grows only through this save, so it is rotated here
            # as an append is: otherwise every later whole-file write (the turn
            # marker, a metadata edit, the index rebuild) costs the chat's whole
            # life. Only the frozen prefix may leave; the window's rows stay. The
            # witnesses stamped above name the pre-rotation file's identity, so the
            # rotated file fails them and they are rebuilt. A save of a caller's own
            # snapshot (a rewind, an edit) does not rotate: its caller puts back the
            # count it read afterwards, which would then name the pre-rotation file
            # on the new generation. The next ordinary save rotates instead. Nor does
            # a save somebody waits for, or one during a turn, whose own writes would
            # wait: moving a long chat's prefix takes seconds, once.
            from time import monotonic

            left = 0
            if messages is None and (not rotate or slot.running or slot.linked_turn_running):
                from kiro_crew.history_rewrite import save_rotation_limit

                slot._rotation_owed = save_rotation_limit(path, disk_older) > 0
            elif messages is None and monotonic() < slot._rotation_retry_at:
                # A rotation that could not write waits out its gap even when an
                # edit brings a save here sooner: it stays owed and noted as failed.
                pass
            elif messages is None:
                slot._rotation_owed = False
                failed = state.conversation_log.rotation_failed
                failed.discard(path.stem)
                try:
                    left = state.conversation_log._maybe_rotate(
                        path,
                        history_key,
                        drop_at_most=disk_older,
                        may_drop=_transcript_merge.rows_before_kept_file_changes,
                    )
                except Exception:
                    failed.add(path.stem)
                    logger.warning("Could not rotate %s after its save", history_key, exc_info=True)
                if path.stem in failed:
                    # Owed still, and not on every flush: the disk may stay bad.
                    slot._rotation_owed = True
                    slot._rotation_retry_at = monotonic() + 300.0
            # The slot's count is re-based on the rotated file now, as the next save
            # would: a page read before that save checks the count against the file,
            # and a stale one sends every page to the archive-reading reader. Only a
            # count this save set is moved; any other is left to the next save.
            if (
                left
                and slot_history_key(slot) == history_key
                and slot._disk_older_count == disk_older
                and slot._disk_older_generation == _post_write_generation
            ):
                generation = state.conversation_log.rotation_generation(history_key)
                rows = _write_guards.prefix_rows_after_rotation(
                    slot,
                    path,
                    {"rotation_generation": generation},
                    _post_write_generation,
                    window,
                )
                if rows is not None and rows <= disk_older:
                    # A decrement, not ``= rows``: a window trim on the loop may have
                    # credited the count while the rotated file was read. The position
                    # base (``_disk_older_durable_count``) keeps counting the moved rows,
                    # and ``_disk_older_rotated_rows`` records them, as for an append's
                    # rotation, so a page still checks the raw count against it.
                    moved = min(disk_older - rows, slot._disk_older_count)
                    # Odd while the pair is torn, for a reader on the loop.
                    slot._disk_older_rebases += 1
                    slot._disk_older_count -= moved
                    slot._disk_older_rotated_rows += moved
                    slot._disk_older_generation = generation
                    slot._disk_older_rebases += 1
            state.conversation_log._invalidate_cache(history_key)
            state.conversation_log.note_tab_id(history_key, tab_id)
            from kiro_crew.session_names import title_stored

            title_stored(history_key)
            return True
    except HistoryLockBusy:
        # A save that asked not to wait found the chat busy; its caller retries.
        raise
    except Exception:
        logger.error("Failed to save slot %s to history", slot.key, exc_info=True)
        raise


async def save_slot_off_loop(
    state: DashboardState,
    slot: _ChatSlot,
    messages: list[dict] | None = None,
    *,
    closed: bool = False,
    closed_at: float | None = None,
    force: bool = False,
    rewrite: bool = False,
    best_effort: bool = True,
    expected_history_key: str | None = None,
    expected_slot_name: str | None = None,
    expected_disk_older_count: int | None = None,
    expected_rotation_generation: int | None = None,
    expected_live_tail: _rotated_edit.LiveTail | None = None,
    rows_only: bool = False,
    issued_by_the_retraction: bool = False,
    mutes_opened_override: bool | None = None,
    muted_override: bool | None = None,
    source_links_off_override: bool | None = None,
    after_commit_under_lock: Callable[[], None] | None = None,
    turn_timeout_override: tuple[int | None] | None = None,
    autocompact_override: tuple[float | None] | None = None,
    after_commit_on_transcript: Callable[[], None] | None = None,
    retired_rows: list[dict] | None = None,
    takeover_basis: TakeoverBasis | None = None,
    verdict_source: str | None = None,
) -> bool:
    """Persist a slot from the event loop without blocking or dropping the save.

    The history lock makes a single non-blocking acquire on the event loop and
    raises :class:`~kiro_crew.history.HistoryLockTimeout` under any concurrent
    holder, so like :func:`~kiro_crew.history.append_off_loop` this runs the save
    in a worker thread (patient acquire) on a running loop, inline otherwise.

    ``best_effort`` (default ``True``) logs a failure and marks the slot ``_dirty``
    so the periodic flush retries; the pin/folder/tag/mode endpoints rely on that
    re-arm, or a swallowed failure would lose an acknowledged edit on restart.
    Close/cleanup pass ``False`` so the exception propagates and they keep the slot.

    This helper mirrors :func:`~kiro_crew.history.append_off_loop`: on a running
    loop it dispatches the save to a worker thread so it takes the *patient*
    off-loop acquire path; off the loop it saves inline.

    ``best_effort`` (default ``True``): a lock timeout / I/O error is logged and
    the slot is marked ``_dirty`` so the periodic flush retries the write — the
    in-memory slot is the source of truth. This retry re-arm matters for the
    metadata mutation endpoints (pin / folder / tag / mode), which call this with
    ``force=True`` but do not otherwise mark the slot dirty: without it a
    swallowed failure would drop an acknowledged edit with no retry, losing it
    after a restart. Pass ``best_effort=False`` for archival paths (session
    close/cleanup) that must CONFIRM the durable write succeeded before removing
    the session: the save still runs off-loop (patient acquire), but any
    exception propagates so the caller can roll back and keep the slot.

    ``expected_history_key``: the transcript key the caller authorized its
    mutation against. The save refuses (returns ``False``, nothing written)
    when the slot's routing does not resolve to that key at write time -- a
    rebind on the event loop can land between the caller's authorization and
    the worker's routing snapshot, and without this pin the durable write
    would target a transcript the caller never authorized.

    ``expected_slot_name``: the ``state._slots`` map key the caller checked its
    slot object against before dispatching. The save refuses (returns ``False``,
    nothing written) when the map holds a different slot object at the locked
    commit boundary -- a same-name close-and-recreate that resumes the
    same transcript keeps ``expected_history_key`` identical and slips past the
    routing pin, so this object-identity recheck under the lock stops the
    truncating snapshot from landing on the replacement's transcript. The map
    recheck only sees replacements already published; the window it cannot
    cover -- a takeover that begins after the recheck and reads the file after
    the replace -- is closed by the truncating write's publication-ordering
    claim, whose commit gate refuses the write when any same-key takeover
    (publication or resume read start) marked the claim first.

    ``expected_disk_older_count``: the ``slot._disk_older_count`` read together
    with *messages*; see :func:`_save_slot_to_history`. A drift refuses the save.

    ``verdict_source``: a transcript key whose stored display verdicts
    (``display_verdicts``) the save's redaction may reuse. Fork passes its parent,
    because the child's rows are copies of the parent's. Verdicts are keyed by the
    text and the rules, not by the session, so a reused verdict is the one a scan
    would return. The scope opens inside the worker thread, because
    ``run_in_executor`` does not carry the caller's context. The scope is
    lookup-only: it writes nothing to the source's sidecar, and this slot's
    post-commit projection stores its own verdicts. It only helps when the
    source's tags were stored under the same exempt-host set the save judges
    with, so fork passes it only for a workspace with no allowed link hosts.

    ``rows_only``: write the window but leave the metadata line's slot-owned
    fields as they stand on disk when the line was published by ANOTHER slot --
    for a caller persisting a slot's rows onto a transcript another live slot now
    holds. See :func:`_save_slot_to_history` for the full contract, including the
    ``tab_id`` test that keeps the flag from deferring to the caller's own line.

    ``takeover_basis``: a caller-opened takeover watch, for dispatchers whose
    authorization instant precedes this call (the close/cleanup paths open one
    before they pop the slot, so a resume beginning during their teardown
    awaits is observed). The caller that opened it closes it; when it is
    absent, this helper opens its own for rewrite-shaped saves and its worker
    closes it once the save settles.

    Returns ``False`` only when the save was skipped WITHOUT writing: the
    session was permanently deleted while the save awaited the lock (the
    delete-won guard in :func:`_save_slot_to_history`), the routing moved
    off ``expected_history_key``, or a same-key takeover won the ordering
    (at the dispatch verify or at the commit gate). A guarded write is also
    skipped when the slot is already fenced for close, because the retraction
    of its name has passed the point where it can wait for this write --
    unless the retraction itself issued it (``issued_by_the_retraction``),
    which the handover drain does and nothing else does. Neither skip raises,
    for either ``best_effort`` mode, so a clean return does NOT prove a
    committed write. Callers that go on to republish the slot's content
    elsewhere (fork, the transfer export) must check the return. Archival
    callers (close/cleanup) may ignore a delete-won ``False`` -- the delete
    already disposed of what they were archiving -- but must not read a
    takeover refusal as success: they hold the basis they opened, and
    ``SlotRegistry.basis_moved`` is the discriminator.
    """

    # ── Dispatch verify ─────────────────────────────────────────────────
    # For callers that pin the map key, re-read the live occupant HERE, in the
    # caller's own synchronous tick. A takeover whose resume read is already in
    # flight fired its takeover note before this save could open a watch, so
    # neither the claim nor the basis below can observe it — but its pop is
    # observable, and a guarded caller's slot not being the live occupant at
    # dispatch means the key already changed hands. Refusing now is the same
    # recreate-won outcome the commit-boundary recheck delivers, one hop
    # earlier. Unguarded callers (the close/cleanup paths write popped slots
    # by design) are deliberately not checked.
    if expected_slot_name is not None and state._slots.get(expected_slot_name) is not slot:
        logger.warning(
            "Slot %s save refused at dispatch: slot %s is not the live occupant of its key",
            slot.key,
            expected_slot_name,
        )
        # The same refusal the in-lock recreate-won guard delivers, so it keeps
        # the state owed the same way: nothing was written, and the caller's
        # window must not read as persisted to the next flush pass.
        _keep_owed_after_refusal(slot)
        return False

    pending_mode_slot = slot
    current = state._slots.get(slot.key)
    if current is not None and slot_history_key(current) == slot_history_key(slot):
        pending_mode_slot = current

    # Opened at the last synchronous instant before the save leaves this tick,
    # for EVERY save the caller did not already open one for. The shape the
    # worker writes is decided there, not here: ``_save_slot_to_history`` reads
    # ``slot._pending_rewrite`` on the worker, so a save dispatched
    # append-shaped can become a truncating rewrite in the gap between this
    # tick and that read (a regenerate truncates the window and its inline
    # save fails, leaving the flag set), and a takeover landing in the same
    # gap would then be unobservable to a claim registered with no basis. A
    # basis is one dict read under the claim mutex; the claim scope consults
    # it only for a rewrite, so an append-shaped save pays the open and the
    # close and nothing else. An owned basis is closed by ``_do`` itself once
    # the save settles — closing it from this side on a cancelled await would
    # retire the watch while the executor thread is still working under it —
    # with the loop-side ``finally`` closing only when the worker provably
    # never ran (close is idempotent per basis, so the two sides cannot
    # double-release a holder).
    _basis, _owned_basis = _takeover_ordering.open_dispatch_basis(
        state,
        slot,
        takeover_basis,
        expected_slot_name=expected_slot_name,
        truncating=bool(rewrite or messages is not None or slot._pending_rewrite),
    )

    def _do() -> bool:
        try:
            if verdict_source is None:
                return _save()
            # Not preloaded: on a warm process cache the read scope never parses
            # the sidecar, and on a cold one it loads after a few misses.
            # Lookup-only: this slot's post-commit projection stores its own
            # verdicts, and a scope that never loaded the source's sidecar would
            # append strings the source already stores.
            with _display_verdicts.session(verdict_source, lookup_only=True):
                return _save()
        finally:
            SlotRegistry.close_takeover_basis(state, _owned_basis)

    def _save() -> bool:
        return _save_slot_to_history(
            state,
            slot,
            messages,
            closed=closed,
            closed_at=closed_at,
            force=force,
            rewrite=rewrite,
            expected_history_key=expected_history_key,
            expected_slot_name=expected_slot_name,
            expected_disk_older_count=expected_disk_older_count,
            expected_rotation_generation=expected_rotation_generation,
            expected_live_tail=expected_live_tail,
            rows_only=rows_only,
            pending_mode_slot=pending_mode_slot,
            mutes_opened_override=mutes_opened_override,
            muted_override=muted_override,
            source_links_off_override=source_links_off_override,
            after_commit_under_lock=after_commit_under_lock,
            turn_timeout_override=turn_timeout_override,
            autocompact_override=autocompact_override,
            after_commit_on_transcript=after_commit_on_transcript,
            retired_rows=retired_rows,
            takeover_basis=_basis,
            rotate=False,
        )

    def _begin_guarded_metadata_write() -> None:
        inflight = getattr(slot, "_metadata_persist_inflight", 0)
        # Production slots initialize this counter, while compatibility callers
        # may provide a mock that synthesizes missing attributes. Treat a
        # non-integer value as an absent counter rather than leaking it into the
        # write's cleanup path.
        slot._metadata_persist_inflight = inflight + 1 if type(inflight) is int else 1

    def _finish_guarded_metadata_write() -> None:
        inflight = getattr(slot, "_metadata_persist_inflight", 0)
        slot._metadata_persist_inflight = (
            inflight - 1 if type(inflight) is int and inflight > 0 else 0
        )

    def _register_guarded_write(save: "asyncio.Future[bool]") -> None:
        """Hold a guarded write's executor future until the WORKER completes.

        ``_finish_guarded_metadata_write`` runs in THIS coroutine's ``finally``,
        so a caller cancelled while the executor is running releases the count
        with the worker thread still on its way to the rename. The future does
        not share that fate: cancelling the awaiter either cancels the work
        before it starts, in which case nothing is written, or fails to cancel a
        thread already running and the future still completes when that thread
        returns. A retraction of this slot's name orders itself after that
        completion, which is a guarantee the count cannot give.
        """
        register_guarded_history_write(slot, save)

    # The executor future once one is submitted: ``_do`` owns the owned basis
    # close from that point on, and the outer ``finally`` reads this to tell a
    # dispatch that never submitted (nothing ran, so this side closes) from
    # one that did.
    _submitted_future: "asyncio.Future[bool] | None" = None

    async def _dispatch_to_worker(active_loop: asyncio.AbstractEventLoop) -> bool:
        if guarded_metadata and not issued_by_the_retraction and getattr(slot, "is_closing", False):
            # A retraction of this slot's name is already past its own wait for
            # the guarded writes registered below, so dispatching now would put a
            # worker thread on its way to the rename with nothing left to order
            # against it. The caller that reached here checked the same fence
            # before its own awaits, and those awaits are where the fence went
            # up; re-reading it HERE is what makes the pair decidable. There is
            # no suspension between this read and the registration below, so the
            # two possible interleavings are the only ones: fence first and this
            # write refuses, or registration first and the retraction waits.
            #
            # The fence asks whether this write races a retraction. A write the
            # retraction ITSELF issues does not: the handover drain runs inside
            # the close that raised the fence, is sequenced by it, and is the
            # last chance the original's unsaved rows have to reach disk.
            # ``issued_by_the_retraction`` is how that caller says so, and only
            # that caller passes it.
            #
            # Refusing writes nothing, which is the ``False`` contract this
            # function already documents for a write its own guards decline. The
            # close's archival save is unaffected for a second reason: it carries
            # no authorized transcript key, so it is not a guarded write.
            logger.warning(
                "Refusing a guarded history write for %s: the conversation is being closed",
                getattr(slot, "key", "?"),
            )
            # Refusing must not be silently FINAL. A metadata-only mutation
            # (recreate title, folder filing, tag, pin, mode) calls this with
            # ``force=True``, does not otherwise set ``_dirty``, and its callers
            # publish on the strength of the acknowledged edit without reading
            # this return. A close can raise the fence and then leave the slot
            # live -- it refuses on a breached wait, and the sweep raises and
            # releases the fence around a deferral -- so an edit landing in that
            # window would be dropped and the old value would come back after a
            # restart. Arming the flush is the same remedy this function's own
            # exception arms use below, and it converges once the fence is down.
            try:
                slot._dirty = True
            except Exception:  # noqa: BLE001 - a slot double may not accept it
                pass
            return False
        nonlocal _submitted_future
        save = active_loop.run_in_executor(None, _do)
        _submitted_future = save
        # ``run_in_executor`` returns an asyncio Future bound to ``active_loop``;
        # its callbacks therefore already run on that loop. Register before any
        # await so adoption follows the worker's completion even when the
        # awaiting task is cancelled, and runs before a normal awaiter resumes.
        save.add_done_callback(
            lambda _completed: apply_pending_slot_memory_mode(state, pending_mode_slot)
        )
        if guarded_metadata:
            _register_guarded_write(save)
        # Shield the FUTURE from this caller's cancellation. Cancelling an
        # asyncio future returned by ``run_in_executor`` succeeds whatever the
        # worker thread is doing -- the chained cancel of the underlying
        # concurrent future cannot stop a thread already running -- so an
        # unshielded await would resolve the registration above while the write
        # is still on its way to the rename, which is the exact blindness the
        # registration exists to remove. The thread runs on either way; shielding
        # only keeps it observable. Every executor save is shielded, not only
        # the registered ones: the worker owns the takeover-watch close, and an
        # authorized durable write completes rather than being silently dropped
        # from the queue. The cancellation still reaches the caller from the
        # shield itself.
        try:
            return await asyncio.shield(save)
        except asyncio.CancelledError:
            # The caller's unwind closes ITS basis now, while the shielded
            # worker may still be pre-registration under it — transfer the
            # close to the worker's settlement so the watch outlives every
            # takeover the running write must still observe.
            _transfer_basis_to_worker(state, takeover_basis, save)
            raise

    guarded_metadata = expected_history_key is not None
    try:
        loop: asyncio.AbstractEventLoop | None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            if best_effort:
                try:
                    return _do()
                except Exception:  # noqa: BLE001 - best-effort durable copy
                    # A swallowed failure must NOT be silently final: mark the slot
                    # dirty so the periodic flush retries the write. Metadata-only
                    # mutations (pin / folder / tag / mode) call this with
                    # ``force=True`` but do not otherwise set ``_dirty``; without this
                    # a lock timeout / I/O error would drop the change and the flush
                    # would never retry it, losing an acknowledged edit after restart.
                    slot._dirty = True
                    logger.warning(
                        "save_slot_off_loop: inline save failed slot=%s", slot.key, exc_info=True
                    )
                    return True
            return _do()
        if best_effort:
            if guarded_metadata:
                _begin_guarded_metadata_write()
            try:
                return await _dispatch_to_worker(loop)
            except Exception:  # noqa: BLE001 - best-effort durable copy
                # See the inline branch above: re-arm the periodic flush so a
                # swallowed metadata/message save is retried rather than lost.
                slot._dirty = True
                logger.warning(
                    "save_slot_off_loop: offloaded save failed slot=%s", slot.key, exc_info=True
                )
                return True
            finally:
                if guarded_metadata:
                    _finish_guarded_metadata_write()
        # Non-best-effort: propagate so the caller can roll back (do NOT remove the
        # session until the durable write is confirmed).
        if guarded_metadata:
            _begin_guarded_metadata_write()
        try:
            return await _dispatch_to_worker(loop)
        finally:
            if guarded_metadata:
                _finish_guarded_metadata_write()
    finally:
        # ``_do`` owns the close once it is submitted (the shield above keeps
        # the worker running through a caller's cancellation, so submission
        # means ``_do`` runs and its ``finally`` closes). This side releases
        # the holder only when the dispatch never submitted anything -- the
        # fence refusal, or a dispatch that raised before ``run_in_executor``;
        # the inline no-loop paths run ``_do`` synchronously, so their close
        # already happened and the idempotent close makes this a no-op there.
        if _submitted_future is None:
            SlotRegistry.close_takeover_basis(state, _owned_basis)
