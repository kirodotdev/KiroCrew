"""Rebuilding the dashboard's chat slots from persisted sessions at startup."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        DashboardState,
        KiroCrewConfig,
        cautious_boot,
        channel_slots,
        chat,
        logger,
        slot_retention,
    )


async def _restore_dashboard_sessions(state: DashboardState, cfg: KiroCrewConfig) -> None:
    """Rebuild the dashboard's slots from the sessions it held, then surface channel ones.

    Restore exactly the tabs the user had open at last shutdown — these
    come back regardless of mtime, so long-running tabs don't silently
    fall off into History on every gateway restart. Closed tabs (meta.closed)
    are still excluded by the rehydrate guard. restore_open_slots() logs
    its own info line on success, so no caller-side log here.
    Awaited (not called bare) so the restore yields to the loop between tabs and
    the stall watchdog keeps getting its heartbeat — a user with many large tabs
    would otherwise block here long enough to trip the 25s watchdog and crash-loop the
    gateway before it finished starting.

    Both restores run inside suspend_slots_push() so the per-slot broadcasts do not
    each go out: get_or_create_slot() pushes the whole slot list on every call, which
    makes bulk restore O(N²) in serialization work. Inside the block the list is sent
    in batches instead (``publish_restored_slots``, paced by ``restore_batches``), so
    a slow restore shows its chats as they come back. Each batch moves the mint
    counter first, past the tabs still owed too, so clients never see slots under a
    counter that could still re-mint a colliding index. Kept approval modes come back
    after both restores, as before (``restore_or_report``); until they are back, a
    mode pick in the dashboard is refused (``mode_scope.refuse_while_restoring``).

    Slot lists are labelled partial while this runs (see
    ``DashboardState.begin_slot_list_rebuild``). The channel conversations belong
    to the set being rebuilt too, so once their reconciler task is started it
    owns the finish: it calls ``finish_slot_list_rebuild`` after each complete
    pass, off the boot path. Only when no task was started, because channel
    surfacing is off, restore raised first, or task creation failed, is the finish
    called here, once. Either call clears the label only while no DROPPED open tab
    (one whose read or rehydrate failed, per ``unrestored_slot_notice``) is still
    absent from the slot list; a remote-only reopen seed never holds it. A hold that
    never clears ends at ``_SLOT_LIST_PARTIAL_DEADLINE_S``, armed here.

    ``restore_progress`` (the ``slotsRestoring`` field) says the restore is still
    adding chats. It ends with the reconciler's first pass, or here when no
    reconciler was started (``end_restore_progress``).
    """
    reconciler_started = False
    state.arm_slot_list_rebuild_deadline()
    from kiro_crew.shared_crew.wiring import prepare_gateway

    await prepare_gateway(state)
    try:
        from kiro_crew.dashboard import chat_trust_restart, kept_wake_marks

        # The chats that held an approval mode when the previous process stopped,
        # read before the restore rebuilds them without it (``chat_trust_restart``);
        # from here on a mode change is recorded as it happens.
        held_modes = await asyncio.to_thread(chat_trust_restart.arm, state)
        chat_trust_restart.start_prompt_writer(state)
        clean_chats = await asyncio.to_thread(kept_wake_marks.take)
        from kiro_crew.dashboard import chat_yolo

        # Each chat's own YOLO comes back before the chats do, so a restored turn
        # that resumes under it finds it on.
        await asyncio.to_thread(chat_yolo.restore_at_boot)
        # Re-derive the stored policies after each per-chat YOLO change, and watch
        # expiry. ``chat_yolo`` calls back from any thread, often under its lock:
        # the resync is scheduled on this loop, never run there. The watch task
        # ends a lapsed grant the moment nobody reads it (``chat_yolo.sweep``).
        from kiro_crew.dashboard.chat_handlers import sync_session_policies

        _loop = asyncio.get_running_loop()

        def _resync() -> None:
            sync_session_policies(state)
            state.push_slots_update()

        def _yolo_changed() -> None:
            _loop.call_soon_threadsafe(_resync)

        chat_yolo.set_change_callback(_yolo_changed)
        # A chat's own Trust keeps the "auto" it wrote while its YOLO is masked.
        from kiro_crew.dashboard.approval_posture import session_trust_writes_auto

        chat_yolo.set_trust_reader(lambda session: session_trust_writes_auto(state, session))
        _yolo_watch = asyncio.create_task(chat_yolo.watch(), name="chat-yolo-watch")
        state._background_tasks.add(_yolo_watch)
        _yolo_watch.add_done_callback(state._background_tasks.discard)
        # Session restores spawn a kiro-cli process per restored tab — the last
        # large group of the startup battery, so it too gets a cautious-boot window.
        await cautious_boot.pause_before("session restore")
        from kiro_crew.dashboard.restore_batches import restored_slots_publisher
        from kiro_crew.history_first_lines import hold_first_lines
        from kiro_crew.shared_crew.host_hooks import mark_sessions_restored

        publish = restored_slots_publisher(state)

        try:
            # Both restores and the listing between them need every first line.
            with hold_first_lines(state.conversation_log), state.suspend_slots_push():
                await chat.restore_open_slots_async(state, on_restored=publish)
                restored = await chat.restore_recent_sessions_async(
                    state,
                    cfg.dashboard.restore_window_minutes if cfg.dashboard.restore_sessions else 0,
                    folders_only=not cfg.dashboard.restore_sessions,
                    on_restored=publish,
                )
                if restored:
                    logger.info("Restored %d session(s)", restored)

                # Both restore paths above rehydrate tabs under their original
                # "chat-<N>-<ts>" keys but leave _slot_counter at its boot value of 0.
                # Reseed it past the highest restored index so the next new chat can't
                # re-mint a colliding low index (which scrambles the tab -> session map).
                state.reseed_slot_counter()
        finally:
            # Restart notes reconciliation owes a session land only once the slots
            # the restore builds exist (``shared_crew.host_hooks``).
            mark_sessions_restored(state)

        # Read the restored tabs' saved worker records in the background, so a Bot's
        # worker is known as one (``worker_identity_unresolved``) without waiting for
        # the next session verb. A failed read leaves that slot unresolved: refused.
        async def _read_restored_workers() -> None:
            # From the session verbs' module, which every server owner imports lazily,
            # so this read opens no new module-level import (composition contract).
            from kiro_crew.dashboard.session_control import count_restored_workers

            try:
                await count_restored_workers(state)
            except Exception:  # noqa: BLE001 -- unresolved slots stay refused
                logger.warning("Could not read restored worker records", exc_info=True)

        _workers_read = asyncio.create_task(
            _read_restored_workers(), name="restored-worker-records"
        )
        state._background_tasks.add(_workers_read)
        _workers_read.add_done_callback(state._background_tasks.discard)

        # An unstarted chat's greeting is not persisted (``agent_welcome``): read it
        # again in the background: a read stalled on a project's mount must not hold the boot.
        from kiro_crew.dashboard.agent_welcome import refresh_restored_welcome_previews

        _greet = asyncio.create_task(refresh_restored_welcome_previews(state), name="welcome-reads")
        state._background_tasks.add(_greet)
        _greet.add_done_callback(state._background_tasks.discard)

        kept_wake_marks.give_back(state, clean_chats)
        # Give the kept ones their mode back, and tell the owner which came back
        # without it.
        await chat_trust_restart.restore_or_report(state, held_modes)
        from kiro_crew.dashboard import yolo_migration

        # An old YOLO the YOLO restore moved to Trust on all chats, once the chats
        # are back (whichever of the two finishes last applies it).
        await yolo_migration.apply_pending(state)
        # Every kept mode is back: from here a mode pick cannot race the restore.
        state.mode_picks_held = False

        from kiro_crew.dashboard.member_slot_retry import schedule_member_slot_retry
        from kiro_crew.dashboard.slot_queue_repository import drain_restored_parked_sends

        # A crewmate thread the restore deferred is built once more after boot.
        schedule_member_slot_retry(state)
        await drain_restored_parked_sends(state)

        from kiro_crew.dashboard import decision_cards_gate

        # A decision card the last run left ``sending`` is settled from its thread on disk.
        # The store module loads only with the preview on.
        if decision_cards_gate.enabled():
            from kiro_crew.dashboard import decision_cards

            decision_cards.schedule_settle(state, 0.0)

        if state._dynamic_cards is not None:
            state._dynamic_cards.seed_open_sessions()

        # Archive idle tabs on a timer: past their folder's Chat expiry time, and
        # the rest once the live count nears the slot cap, so a dashboard nobody
        # cleans up never reaches the point where new chats fail. Started whatever
        # ``idle_slot_sweep_days`` says: a folder can set an expiry at any time.
        _sweep = asyncio.create_task(
            slot_retention.idle_slot_sweep_loop(state, cfg.dashboard.idle_slot_sweep_days)
        )
        state._background_tasks.add(_sweep)
        _sweep.add_done_callback(state._background_tasks.discard)

        # Surface conversations started on Slack/Discord/Teams (etc.) in the chat
        # list. These persist under channel-namespaced keys (``slack:<ts>``), which
        # neither restore path above builds slots for — without this they exist only
        # in the sidebar's collapsed History pane. Runs immediately, then on a timer
        # so a channel conversation started while the dashboard is open still shows
        # up without a restart. The task calls the partial-list finish after each
        # complete pass; nothing on the boot path waits for that pass.
        if cfg.dashboard.surface_channel_sessions:
            _chan_reconciler = asyncio.create_task(
                channel_slots.channel_slot_reconciler(state, cfg.dashboard.restore_window_minutes)
            )
            state._channel_slot_reconciler = _chan_reconciler  # prevent GC
            reconciler_started = True
    finally:
        # Every pass that can rebuild an owed tab has run (or the restore raised).
        state.restoring_open_slot_keys = frozenset()
        state.owed_slot_keys_known.set()
        state.mode_picks_held = False
        if not reconciler_started:
            state.replace_channel_slot_holds((), hold_channels=False)
            state.finish_slot_list_rebuild()
            state.end_restore_progress()
