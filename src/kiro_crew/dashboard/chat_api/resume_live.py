"""Answering a resume that an open slot already satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _RESUME_APP_NOT_FOUND,
        DashboardState,
        ResumeOutcome,
        ResumeRefusal,
        _collapse_wire_rows,
        _history_key_for,
        _live_child_instance,
        _prepare_messages,
        _reconcile_slot_window,
        channel_slot_name,
        deny_app_slot_session_access,
        effective_session_key,
        is_channel_session_key,
        load_window_off_loop,
        members_mod,
        queue_view,
        refused_durable_ids,
        sel,
        slot_history_key,
        transcripts_share_file,
    )


def _resume_session_identity(state: DashboardState, history_key: str) -> str:
    """The session a transcript runs under, spelled as a slot spells its own.

    Counterpart to :func:`effective_session_key`, for the caller that holds a
    history key and no slot. A channel-born transcript's session is the
    channel's own, read from the session map because ``history._safe_key``
    folds every ``:`` to ``_`` irreversibly — ``discord_a_b_c`` cannot be
    unfolded by guessing, and a guess would name a session the channel never
    reads. An unmapped channel key falls back to the dashboard spelling, the
    same "leave it unbound" outcome the restore path takes.
    """
    if is_channel_session_key(history_key) and state.sessions:
        real_key = state.sessions.channel_key_for_stem(channel_slot_name(history_key))
        if isinstance(real_key, str) and is_channel_session_key(real_key):
            return real_key
    return _history_key_for(history_key)


async def _live_slot_for_resume(
    state, request_app: str, history_key: str, name: str, caller_label: str = ""
) -> "ResumeOutcome | None":
    """Answer a resume that a live slot already satisfies, else return None.

    Returns the app-isolation 404 refusal when the caller's app does not own
    the slot, the ``member_pin_mismatch`` 409 when a member thread's stored pin is
    not dispatchable (``caller_label`` is what SEL records), otherwise the dedup
    outcome carrying the EXISTING slot. Called on
    BOTH sides of the threaded transcript read: that await lets a concurrent
    resume publish the slot in between, and ``get_or_create_slot`` would then
    hand it back having never applied this ownership gate for the second
    caller's app.
    """
    canonical = _resume_session_identity(state, history_key)
    existing = state._slots.get(name)
    if not existing:
        for slot in state._slots.values():
            if effective_session_key(slot) == canonical or transcripts_share_file(
                slot_history_key(slot), history_key
            ):
                existing = slot
                break
    if existing:
        if (
            deny_app_slot_session_access(request_app, existing, existing.key, "slot_resume")
            is not None
        ):
            return ResumeOutcome(refusal=_RESUME_APP_NOT_FOUND)
        if (
            existing.mode == members_mod.DM_SLOT_MODE
            and not members_mod.is_dispatchable_member_name(existing.agent)
        ):
            sel().log_api_access(
                caller=caller_label,
                operation="chat_resume",
                outcome="denied",
                source="member_pin",
                resources=f"slot={existing.key}",
                error="stored member pin is not dispatchable",
            )
            return ResumeOutcome(
                refusal=ResumeRefusal(
                    "this thread's crew name cannot be dispatched", "member_pin_mismatch", 409
                )
            )
        return ResumeOutcome(slot=existing, already_live=True)
    return None


async def _live_slot_resume_payload(state, existing) -> dict:
    """The resume endpoint's dedup body: the already-open slot's live window."""
    # Call-time import: this module's functions run in ``chat_handlers``' namespace.
    from kiro_crew.apps.hidden_sessions import listed_surface
    from kiro_crew.dashboard.restored_rows import chained_older

    # The live slot a resume resolves to can be a restored sidebar row, under a
    # name the per-slot route's own lookup did not match (``dashboard:<key>``):
    # its window loads here, with the read off the loop, before anything reads it.
    await load_window_off_loop(existing)
    await _reconcile_slot_window(state, existing)
    window = _collapse_wire_rows(existing.messages)
    total = len(window)
    recent = window[-200:] if total > 200 else window
    # One read of the count and the generation it was taken on: a save that
    # rotates during the awaits below re-bases both, and this cursor keeps the old.
    # The save re-bases them in a worker thread, so a read between its two writes
    # is torn (the counter is odd or moved): no generation then, and the corpus
    # places the page, whatever count was read.
    rebases = getattr(existing, "_disk_older_rebases", 0)
    older = chained_older(existing)
    older_generation = getattr(existing, "_disk_older_generation", None)
    if rebases % 2 or getattr(existing, "_disk_older_rebases", 0) != rebases:
        older_generation = None
    next_before = older + (total - len(recent))
    # The page slot detail serves: none of the rows the tab's display floor hides.
    from kiro_crew.dashboard.display_floor import clip_page_off_loop

    recent, next_before, floor_reached = await clip_page_off_loop(
        state.conversation_log, slot_history_key(existing), recent, next_before
    )
    # The client sends this cursor back to slot detail, which pages the corpus.
    from kiro_crew.dashboard.archived_prefix import live_offset

    archived = await live_offset(
        state.conversation_log,
        existing,
        slot_history_key(existing),
        older + total,
        recent,
        window_may_predate_rotation=True,
        generation=older_generation,
    )
    next_before, total = next_before + archived, total + archived
    prepared = _prepare_messages(
        recent,
        existing.running,
        live_child=_live_child_instance(state, existing),
        workspace=existing.workspace,
    )
    from kiro_crew.dashboard.responsive_chat import written_queue_ids

    return {
        "ok": True,
        "key": existing.key,
        "history_key": slot_history_key(existing),
        "messages": prepared,
        "queue": queue_view(
            existing._queue,
            refused_durable_ids(existing.durable_source()),
            written_queue_ids(existing),
        ),
        "total": total,
        "has_more": next_before > 0 and not floor_reached,
        "next_before": next_before,
        "memory_mode": existing.memory_mode,
        "mode": existing.mode,
        "surface": listed_surface(existing.mode),
        "folder_id": existing.folder_id,
    }
