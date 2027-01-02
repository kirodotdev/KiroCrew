from __future__ import annotations

import ast
from pathlib import Path

import source_corpus

# Busy-check helpers, and the slot state each one reads on its caller's behalf.
#
# A handler that delegates its refusal to a helper still consumes that state, so the
# enumeration credits the caller with what the helper reads; otherwise moving a guard
# into a helper would drop callers out of the table. Add a helper here when it becomes
# the only thing standing between a handler and a live turn.
_BUSY_HELPERS: dict[str, frozenset[str]] = {
    # Regenerate, variant switch and edit-resend: refuses on either state.
    "_destructive_history_busy": frozenset({"running", "turn_running"}),
    # Agent, model, reasoning-effort and workspace switches: refuses on the
    # RESERVATION, because ``slot.running`` is set at dispatch and so sees a
    # cold-starting first turn that no provider has registered yet.
    "_switch_target_busy": frozenset({"running"}),
    # Member Fresh start: the slot's task or the session's turn.
    "_turn_busy": frozenset({"running"}),
    # A failed create's newborn retraction: keeps a slot a turn has reserved.
    "_retract_failed_newborn": frozenset({"running"}),
    # The deferred discard's foreign-owner check: the reservation plus the
    # slot's task, minus the caller's own turn, since the turn-path consume runs
    # inside that task.
    "_a_foreign_turn_owns_the_slot": frozenset({"running"}),
    # Session-owned activity reads both turn execution and admission reservation.
    "session_activity": frozenset({"running", "turn_running"}),
    "session_activity_for_key": frozenset({"running", "turn_running"}),
}


@source_corpus.untraced()
def test_running_guarded_task_loads_null_check_task() -> None:
    """Every ``x.task`` read under an ``x.running`` guard also checks it is set."""
    dashboard = Path(__file__).parents[1] / "src" / "kiro_crew" / "dashboard"
    guarded_task_loads: list[tuple[str, int]] = []
    for path in dashboard.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            running_aliases = {
                attr.value.id
                for attr in ast.walk(node.test)
                if isinstance(attr, ast.Attribute)
                and attr.attr == "running"
                and isinstance(attr.value, ast.Name)
            }
            body_tree = ast.Module(body=node.body, type_ignores=[])
            for alias in running_aliases:
                task_loads = [
                    attr
                    for attr in ast.walk(body_tree)
                    if isinstance(attr, ast.Attribute)
                    and attr.attr == "task"
                    and isinstance(attr.value, ast.Name)
                    and attr.value.id == alias
                    and isinstance(attr.ctx, ast.Load)
                ]
                if not task_loads:
                    continue
                guarded_task_loads.append((path.name, node.lineno))
                assert f"{alias}.task is not None" in ast.unparse(node.test)

    assert len(guarded_task_loads) == 2
    assert {path for path, _line in guarded_task_loads} == {"slot_lifecycle.py"}


@source_corpus.untraced()
def test_running_and_turn_running_slot_readers_are_enumerated() -> None:
    """Every slot reader declares whether it needs reservation or execution state."""
    dashboard = Path(__file__).parents[1] / "src" / "kiro_crew" / "dashboard"
    actual: dict[tuple[str, str], frozenset[str]] = {}
    publishers: set[tuple[str, str]] = set()
    for path in sorted(dashboard.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        definitions: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                definitions.append((node.name, node))
            elif isinstance(node, ast.ClassDef):
                definitions.extend(
                    (f"{node.name}.{child.name}", child)
                    for child in node.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
        for symbol, definition in definitions:
            aliases = {"slot", "removed"}
            params = definition.args.args
            # A class method, or an owner's function the class binds (``self: _ChatSlot``).
            if symbol.startswith("_ChatSlot.") or (
                params
                and params[0].arg == "self"
                and isinstance(params[0].annotation, ast.Name)
                and params[0].annotation.id == "_ChatSlot"
            ):
                aliases.add("self")
            site = (path.relative_to(dashboard).as_posix(), symbol)
            for assignment in ast.walk(definition):
                if isinstance(assignment, ast.Assign):
                    targets = assignment.targets
                    value = assignment.value
                elif isinstance(assignment, ast.AnnAssign):
                    targets = [assignment.target]
                    value = assignment.value
                else:
                    continue
                if isinstance(value, ast.Constant) and value.value is None:
                    continue
                if any(
                    isinstance(target, ast.Attribute)
                    and target.attr == "task"
                    and isinstance(target.value, ast.Name)
                    and target.value.id in aliases
                    for target in targets
                ):
                    publishers.add(site)
            predicates = {
                attr.attr
                for attr in ast.walk(definition)
                if isinstance(attr, ast.Attribute)
                and attr.attr in {"running", "turn_running"}
                and isinstance(attr.value, ast.Name)
                and attr.value.id in aliases
                and isinstance(attr.ctx, ast.Load)
            }
            for call in ast.walk(definition):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
                    predicates.update(_BUSY_HELPERS.get(call.func.id, frozenset()))
            if predicates:
                actual[site] = frozenset(predicates)

    reservation = frozenset({"running"})
    execution = frozenset({"turn_running"})
    both = frozenset({"running", "turn_running"})
    expected = {
        **{
            site: reservation
            for site in {
                # The desktop agent's run: a turn, also one still in admission, ends it
                # itself, so the watch waits for that end.
                ("desktop_run_end.py", "_watch"),
                # A Stop on the chat page: the end of the turn it finds ends the desktop
                # run, and with none this does.
                ("stop_report_hold.py", "hold"),
                # A crewmate's first greeting (Mate's, or a new crewmate's goal
                # question) must not land on a slot a send has already reserved,
                # so it reads the reservation, not the turn.
                ("mate_welcome.py", "maybe_start_first_greeting"),
                # A goal check-in skips its run rather than land on a slot a send
                # has already reserved; it asks again after reading the ledger.
                ("goal_reminder.py", "_idle_thread"),
                # A worker report, the upgrade notice or an app's wake waits for
                # the crewmate's thread to be free, reservation included.
                ("mate_thread_wakes.py", "_idle"),
                # So does the turn a finished terminal command or a change card's
                # outcome starts.
                ("gateway_wake.py", "free"),
                # The app's Bot list reports a reserved thread as busy, like the
                # owner's roster does.
                ("handlers/members_app.py", "app_bot_list"),
                # The Crew API's Bot list reports it the same way.
                ("crew_api_bots.py", "_list_bots"),
                # A chat's items look up the running turn's opening row while a
                # send holds the reservation, so the turn's own rows are left out.
                ("crew_api_chat_items.py", "_turn_start"),
                # A cron run opens no stream record in a tab running a turn of its
                # own, reserved included.
                ("crew_api_chat_stream.py", "open_run"),
                # A routine waits while a desktop chat has a turn, or a send that reserved one.
                ("desktop_routine.py", "in_use"),
                # Its run is open for a card alone once no turn of its chat works or is to.
                ("desktop_run_end.py", "waits_at_card"),
                # The live voice steers a turn or a send that reserved one, and closes a chat it
                # made only while nothing holds it.
                ("live_voice_tasks.py", "Desk._message"),
                ("live_voice_tasks.py", "Desk._unused_closes"),
                # A request that waits for the desktop agent starts once no desktop chat
                # has a turn, or a send that reserved one.
                ("desktop_queue.py", "Line.in_use"),
                # A summon starts the panel's chat ahead only while no send has
                # reserved it: that send starts the session itself.
                ("handlers/computer_use_desktop_agent.py", "_start_ahead"),
                # The Crew API's stop asks what the dashboard's Stop asks: a turn holds
                # the slot. Which turn it is, its open stream record says.
                ("crew_api_chat_cancel.py", "_stopped"),
                ("chat_folders.py", "_switch_slot_mode"),
                ("chat_api/slot_guards.py", "_switch_target_busy"),
                ("chat_turn/session_reset.py", "_arm_pending_reset_retry"),
                # The deferred discard's own consume: it re-reads the
                # RESERVATION after its awaited probes, because a turn that
                # reserved during one of them has not acquired the session yet,
                # so `skip_if_busy` cannot see it.
                ("chat_turn/session_reset.py", "_consume_pending_reset"),
                # The create's retraction of a newborn it answers with a
                # failure, through _retract_failed_newborn: it reads the
                # RESERVATION, because a turn that started on the slot during
                # the create's awaits keeps it.
                ("chat_api/slot_create.py", "_retract_failed_newborn"),
                ("chat_api/slot_create.py", "api_chat_slot_create"),
                # A resumed create seeds only a newborn no send has reserved: it reads
                # the RESERVATION, as the retraction it pairs with does.
                ("app_chat_launch_resume.py", "_newborn_taken_reason"),
                ("handlers/members_thread_turns.py", "_turn_busy"),
                ("handlers/members_thread_turns.py", "_turn_ends_within"),
                # A webhook message to a busy chat is kept on disk first, and a new chat
                # that cannot start its turn is released only while nothing runs on it.
                ("handlers/webhook_connections.py", "_deliver_kept"),
                ("handlers/webhook_connections.py", "_refuse_new_chat"),
                # Through the chat's wake inbox: a busy chat's message is kept first, and
                # one whose chat has no inbox address yet is refused while a turn runs.
                ("webhook_wake_inbox.py", "send"),
                # The agent route's transaction; the in-turn /agent command shares it.
                ("chat_api/agent_switch.py", "switch_slot_agent"),
                # A send's agent check, split out of _api_chat_send: an agent is
                # not bound onto a slot a send has already reserved.
                ("chat_api/send_agent_guard.py", "_agent_binding_refusal"),
                ("chat_api/turn_stop.py", "api_chat_slot_interrupt"),
                # The idle Run now dispatch split out of the route above, shared
                # with session_run_queued, re-reading the same state under the lock.
                ("chat_api/turn_stop.py", "_dispatch_run_now_idle"),
                # "Run this next" starts the chosen restored card itself only on
                # an unreserved slot; a reserved one drains it at the turn's end.
                ("chat_api/turn_stop.py", "_start_chosen_restored_card"),
                # The model route's transaction; the in-turn /model <id> on KAS shares it.
                ("chat_api/slot_model.py", "switch_slot_model"),
                # The project route arms a deferred reset when a start carrying
                # the old cwd is already in flight; slot.running (the
                # reservation) catches a cold-starting turn no provider has
                # registered yet.
                ("chat_api/session_relaunch.py", "api_chat_slot_project"),
                ("chat_api/slot_effort.py", "api_chat_slot_reasoning_effort"),
                # The ultracode and Fast mode routes' shared writer.
                ("chat_api/slot_effort.py", "_write_session_switch"),
                # The approve-for-me route restarts only an idle session; a running
                # turn refuses the switch with 409 and changes nothing.
                ("chat_api/slot_effort.py", "api_chat_slot_approve_for_me"),
                # A mode change ends approve-for-me but never resets a session a
                # turn holds or that waits on a person; the restart waits for idle.
                ("chat_api/slot_effort.py", "_restart_for_approve_for_me"),
                # All chats' Approve for me re-pick skips a chat a send holds, as
                # the approve-for-me route refuses one.
                ("mode_scope.py", "approve_for_me_eligible"),
                # Reload refuses a reserved slot or sibling alias through
                # _switch_target_busy, as the session_reload verb does.
                ("chat_api/session_relaunch.py", "api_chat_slot_reload"),
                # The reload's closing row: a dispatched turn with no registered
                # provider yet is the one starting the agent, and its reply or
                # error card says how that went, so the reload posts no row. It
                # reads the reservation because that turn may not execute yet.
                ("chat_api/session_relaunch.py", "_report_reload_respawn"),
                # The owner's restart reloads through the same _switch_target_busy
                # check as the dashboard's Reload session.
                ("crew_api_owner_bot_restart.py", "_reload"),
                # A crewmate's worker reload waits for a reserved worker slot the
                # same way, through _switch_target_busy.
                ("crewmate_worker_reload.py", "_is_busy"),
                # A crewmate's harness change reloads its DM chat the same way,
                # refusing the save while that slot is reserved.
                ("agent_admin/crew_update.py", "api_kirocrew_agent_update"),
                ("chat_api/slot_repair.py", "api_chat_slot_reset_conversation"),
                # Image repair rebuilds the session through the shared
                # reload_slot_session path, so it refuses a reserved slot via
                # _slot_replaced_while_queued before re-issuing the turn, the
                # same reservation read reset_conversation and reload make.
                ("chat_api/slot_repair.py", "api_chat_slot_repair_images"),
                # Discard refuses a reserved slot, before the close and again at
                # its pre-pop re-check: a dispatched first turn is not empty.
                ("chat_api/slot_discard.py", "api_chat_slot_discard"),
                ("chat_api/resume.py", "api_chat_slot_resume"),
                ("chat_api/session_relaunch.py", "api_chat_slot_workspace"),
                ("chat_api/slot_lifecycle.py", "api_chat_slots_cleanup"),
                ("chat_api/slot_model.py", "api_chat_slots_model"),
                # The bulk switch's effort-only pass: a reserved slot is skipped,
                # or deferred when the caller asked not to skip running slots.
                ("chat_api/slot_model.py", "_bulk_effort_only_switch"),
                ("chat_api/continue_turn.py", "continue_slot_turn"),
                # A run of a waiting chat message looks for the end of the turn it stopped; a
                # reserved slot is about to start the next one.
                ("crew_api_chat_queue.py", "_came_of"),
                # The same run refuses while the chat's own turn is a typed /compact.
                ("crew_api_chat_queue.py", "_run_now"),
                # An app's close and run in its own chat wait for no turn, reserved or not.
                ("crew_api_app_chats.py", "turn_runs"),
                # A message that asks to wait waits for a turn that is reserved too.
                ("crew_api_chat_when_busy.py", "cannot_wait"),
                # A paused member's own Continue drains what queued for it only
                # on an unreserved slot, as continue_slot_turn below refuses one.
                ("chat_api/continue_turn.py", "api_chat_slot_continue"),
                # Resume all hands back only a slot no turn has reserved.
                ("handlers/crew_pause.py", "_hand_back"),
                # A stop that was refused counts only while the slot still has a turn.
                ("handlers/crew_pause.py", "_pause"),
                # Worker recovery retries a stopped worker's turn, or starts its
                # held retry, only on a slot no turn has reserved.
                ("worker_recovery.py", "_Recovery._release_hold"),
                ("worker_recovery.py", "_Recovery._resume"),
                # The held-queue drain Resume and a member's Continue share starts
                # a turn only on an unreserved slot, under its lock.
                ("handlers/crew_pause.py", "drain_held_queue"),
                # What waited for a Resume starts at its end only on an unreserved slot.
                ("handlers/crew_pause.py", "_drain_waiting"),
                # The end of a remote credential stops a reserved turn too, and is not
                # done while the slot still has one.
                ("remote_woken.py", "_nothing_left"),
                ("chat_api/slot_note.py", "deliver_note"),
                # A held merge card is delivered at once only to a slot no turn owns.
                ("chat_api/slot_note.py", "_flush_held_notes_if_idle"),
                ("chat_api/turn_stop.py", "stop_slot_turn"),
                # Stop settlement wakes retained priority only on an unreserved slot.
                ("chat_api/turn_stop.py", "_make_stop_resolver"),
                # Merge-back sends its card to the parent slot that is working,
                # because that slot's turn owns the transcript's tail.
                ("chat_merge_back.py", "_live_parent"),
                ("chat_rewind.py", "api_chat_slot_rewind"),
                # A turn the agent started claims the slot only when no send
                # has reserved it: a reserved slot's turn reads those frames.
                ("chat_turn/agent_started.py", "_on_agent_turn"),
                # The memory-ready queue drain starts a turn only on a slot no
                # dispatch has reserved, the same guard the dispatch routes take.
                ("chat_turn/queue_drain.py", "_drain_parked_queues"),
                # An injector starts an idle slot's queued head only on a slot no
                # dispatch has reserved.
                ("chat_turn/queue_drain.py", "idle_slot_admits_drain"),
                # The hand-off for a dispatch that never ran a turn's tail: that
                # task has ended, so this reads a send's reservation.
                ("chat_turn/queue_cycle.py", "_hand_off_unstarted_turn"),
                ("chat_turn/eager_spawn.py", "_eager_spawn"),
                # A start outside a turn stands down once a send reserves the
                # slot while its bindings are read.
                ("chat_turn/eager_spawn.py", "_slot_session_start"),
                ("chat_turn/eager_spawn.py", "_prefetch_ttl"),
                # The context cap's idle check trims only a chat no turn runs in
                # or has reserved, and reads it again under the switch lock.
                ("chat_turn/context_cap.py", "_idle_cap_held"),
                # The launch route lands an owed reset only while no turn holds
                # or has reserved the chat, as the background start does.
                ("handlers/kas_workflows.py", "_live_chat_provider"),
                # An idle compaction never starts on a slot a send has reserved,
                # even before its model turn begins.
                ("chat_utils_completion.py", "idle_compaction_blocker"),
                ("handlers/autonudge.py", "api_autonudge_fire"),
                # A native-card answer steers into the turn only when one runs;
                # on a reserved-but-not-executing slot slot.running is still
                # true, so this reads the reservation like the routes above. No
                # running turn -> it reports unavailable and the embed hands the
                # answer back.
                ("handlers/slot_question.py", "api_chat_slot_question_steer"),
                # Stop all stops the agent's turn as the chat's Stop does: a slot
                # with no reserved or running turn has nothing to stop.
                ("handlers/background_tasks.py", "_stop_wake"),
                ("handlers/members_thread_turns.py", "api_member_fresh_start"),
                ("handlers/members_thread.py", "_open_thread"),
                ("handlers/members_roster.py", "_live_fields"),
                # The session-side delivery entry point: idle queues and drains,
                # a reserved slot gets the queue or a steer.
                ("session_deliver.py", "deliver"),
                # A peer's steer needs a running turn to cut into.
                ("session_deliver.py", "_deliver_peer"),
                # A resource steer that did not land queues as deliver's
                # running path does, and only while that path still applies.
                ("session_deliver.py", "_steer_resource_wake"),
                ("session_control_parts/session_create.py", "create_session"),
                # A ready worker is handed to a dispatch only while nothing has
                # reserved it: a send that has begun makes it a used session.
                ("ready_worker.py", "is_unused"),
                # The queue verb reports liveness beside the listing, for the
                # same reason.
                ("session_control_queue.py", "queue_target"),
                # Picks the card's running or idle Run now path, as the route does.
                ("session_control_run_queued.py", "run_queued_target"),
                ("session_control_parts/session_messaging.py", "send_to_target"),
                # Pre-pick idle check via _switch_target_busy (idle-only tool contract).
                ("session_control_parts/model_switch.py", "set_model_target"),
                # A pick waiting for a channel turn's end is left to the slot's
                # own dashboard turn from the moment a send reserves the slot.
                ("session_control_parts/model_switch.py", "land_model_pick_after_channel_turn"),
                ("state_parts/session_events.py", "wire_session_release_listener"),
                # The idle sweep keeps a session whose turn was admitted onto it and
                # has not yet taken it, and only while the slot's turn is running, so
                # a marker a failed teardown left keeps nothing.
                ("state_parts/session_events.py", "wire_session_recycle_callback"),
                ("openai_compat.py", "api_completions"),
                # A session the engine refused is retracted through
                # _retract_failed_newborn, which leaves a reserved one alone.
                ("crew_api_responses.py", "_run"),
                # Idle-only teardown: the same pre-lock and in-lock probe via
                # _switch_target_busy, so a reserved slot between stages is busy.
                ("session_control_parts/turn_control.py", "reload_target"),
                # The idle sweep never picks or pops a slot holding a reservation.
                ("slot_retention.py", "_still_idle_check"),
                ("slot_retention.py", "select_idle_slot_keys"),
                # The idle window release leaves a slot a send has reserved alone:
                # the turn it admits reads the window it would shorten.
                ("slot_window_release.py", "release_idle_windows"),
                # A slow tool's result waits for the next row only while a turn may
                # still add one. The turn's last save, reserved or not, writes it.
                ("late_results.py", "ride"),
                ("state_parts/slot_turns.py", "enqueue_or_run_prompt"),
                # A return brief must not start or publish after a send has
                # reserved the slot, even before its model turn begins.
                ("warm_task_brief.py", "_run_warm_task_brief"),
                # A worker holding a reservation is in-flight work for the
                # thread that created it, even before its model turn begins.
                ("warm_task_brief.py", "_running_workers"),
                ("warm_task_brief.py", "_settled"),
                ("warm_task_brief.py", "_still_current"),
                ("warm_task_brief.py", "_wait_for_idle_turn"),
                ("ws.py", "_handle_slot_focused"),
                # A slot a send has reserved is past the moment a read ahead of
                # its first message could help.
                ("skill_read_ahead.py", "read_ahead"),
                # The row's `running` and `interrupted`: a send's reservation is
                # a turn on its way, so its trailing user row is not a turn a
                # restart cut off. Bulk Resume's candidate set
                # (chat_resume_all.collect_interrupted_idle) reads this same
                # predicate, so the banner's count and the server's total agree.
                ("slot_projection.py", "turn_in_flight"),
                # Size rotation waits for a slot no send has reserved, so the turn
                # on its way does not wait for the rotation's transcript lock.
                ("chat_persistence_parts/save_transaction.py", "_save_slot_to_history"),
                ("dashboard_persistence.py", "DashboardPersistenceCoordinator.flush_slot_now"),
            }
        },
        **{
            site: execution
            for site in {
                # A picture is kept for the turn that runs and gave it. A message that only
                # waits to start does not keep a stopped turn's picture welcome.
                ("command_pictures.py", "hand"),
                # A conductor's close asks whether the turn that runs answers the person.
                ("person_message_open.py", "person_message_running"),
                # An accepted worker's close waits for the turn that executes. A
                # reservation alone has no task to wait for, so it is looked at again.
                ("worker_closes_fabric.py", "_close"),
                # Health tells whether a turn runs. A reservation alone has no turn to
                # describe.
                ("crew_api_owner_bot_health.py", "_turn"),
                ("crew_api_owner_bot_health.py", "_watch"),
                # The owner's restart stops only a turn that executes; a reservation
                # alone has no turn to stop.
                ("crew_api_owner_bot_restart.py", "_restarted"),
                ("crew_api_owner_bot_restart.py", "_stop_then_reload"),
                # A card send is refused while a turn executes. It also reads the
                # reservation directly (`_turn_admission_reserved`), which this
                # table does not enumerate.
                ("card_send.py", "_thread_is_idle"),
                ("channel_slots.py", "_window_refresh_is_safe"),
                ("chat_slack.py", "drain_slack_backfill"),
                # A Bot's home channel row says whether its own chat runs a turn now.
                ("crew_api_bot_messaging.py", "_working"),
                # A Crew API send asks to join the turn executing now, as the composer
                # does; ``chat_send`` still settles the reservation.
                ("crew_api_chat_when_busy.py", "delivery_fields"),
                # The gateway's Connect card is raised for the refused tool call of
                # the turn executing now, the same admission as the guide caller's.
                ("connect_card_raise.py", "dashboard_user_turn_slot"),
                # The synthesis outage re-check fires only on an idle slot: a
                # running TURN, not a reservation, is what it must not overlap.
                ("chat_turn/queue_cycle.py", "_arm_synthesis_recheck"),
                # A sub-agent's card stands under a row of the turn that spawned it,
                # which is one executing now: a reservation has spawned nothing.
                ("computer_use_live_runs.py", "spawn_place"),
                # A guide or card tool call is admitted only from the turn this
                # slot is executing; a reservation has no tool call yet.
                ("handlers/guide.py", "_resolve_agent_caller"),
                # A schedule is set from inside the turn that calls, not from a reservation.
                ("handlers/automation.py", "_running_slots"),
                # A responsive steer needs a turn executing now; a reserved
                # slot keeps the queue path.
                ("responsive_chat.py", "_steer_ready"),
                # A choice is open only while no turn runs: the send that asks has the
                # slot reserved itself, so the reservation says nothing here.
                ("chat_api/send_gates.py", "_wait_over_refusal"),
                # A restored note hold is flushed only while no turn executes:
                # the caller's own reservation must not hold the note back.
                ("slot_buffers.py", "flush_restored_hold"),
                ("slot_projection.py", "SlotProjection.to_dict"),
                # The running turn's project names only a turn that has claimed
                # its session; a reservation has none yet.
                ("slot_projection.py", "_running_turn_pin"),
                ("slot_registry.py", "SlotRegistry.running_session_keys"),
                ("state_parts/chat_slot.py", "_ChatSlot.running"),
            }
        },
        **{
            site: both
            for site in {
                # Through session_activity: whether the voice's task still works.
                ("live_voice_tasks.py", "Desk._runs_by_itself"),
                ("live_voice_tasks.py", "Desk._can_be_stopped"),
                # And what of a task a pause of all left going works beside its turn.
                ("live_voice_tasks.py", "Desk._goes_on_beside"),
                ("live_voice_tasks.py", "Desk._state_of"),
                # Status readers share the activity snapshot: admission and
                # execution both keep a session working, and its `turn` kind
                # reports the model-turn fact in their response.
                ("session_control_parts/session_status.py", "created_session_status"),
                ("session_control_parts/session_status.py", "read_messages"),
                ("session_control_parts/session_status.py", "read_summary"),
                # The same snapshot supplies the worker list, its timeline lanes,
                # the board and keyed work-ledger probes. Even a turn-only answer
                # reads both facts while constructing that shared snapshot.
                ("handlers/crew_workers.py", "api_crew_workers"),
                ("handlers/crew_workers.py", "_lane_head"),
                # A Bot thread's list reads its app wake turns' live rows the same way.
                ("handlers/crew_workers.py", "_wake_rows"),
                ("handlers/work_ledger_board.py", "_build_board"),
                ("handlers/work_ledger_read.py", "_slot_running"),
                ("handlers/work_ledger_read.py", "_slot_pending"),
                ("handlers/work_ledger_read.py", "_slot_turn_running"),
                # Which of the owner's wakes are at work: a worker whose turn is only
                # reserved is not at rest, so both facts count.
                ("wake_lineage.py", "_at_work"),
                # A worker's report asks whether a background job's turn runs now,
                # through the same snapshot's `turn` kind.
                ("handlers/work_ledger_worker.py", "_in_job_wake_turn"),
                # The sign-in poll waits while the canary's turn is admitted but not
                # running yet; a running turn is the test.
                ("worker_recovery.py", "_Recovery._canary_out"),
                ("session_activity.py", "session_activity_for_key"),
                # A conductor's close preview asks the same snapshot whether the
                # workers its close takes still own work.
                ("chat_api/conductor_close.py", "_workers_busy"),
                # An accepted worker's chat is not closed over a reserved turn or one
                # that executes, and only the second has a start its time counts from.
                ("worker_closes_fabric.py", "_turn_left"),
                # The desktop agent's report reads the snapshot's workflow, sub-agent and
                # loop kinds only: a running turn it takes from the row, as the sidebar.
                ("desktop_agent_sessions_state.py", "session_states"),
                # The side panel's steer into a Crew Mode worker: a RUNNING turn takes
                # it as a steer, and only an unreserved slot has its queued text
                # started now, the composer's own two questions.
                ("handlers/crew_workers.py", "_deliver_as_person"),
                ("chat_api/slot_detail.py", "_slot_detail"),
                ("chat_api/chat_send.py", "_api_chat_send"),
                ("responsive_chat.py", "accept"),
                ("chat_regenerate.py", "_destructive_history_busy"),
                ("chat_regenerate.py", "api_chat_slot_edit_resend"),
                ("chat_regenerate.py", "api_chat_slot_regenerate"),
                ("chat_regenerate.py", "api_chat_slot_switch_variant"),
            }
        },
    }
    assert actual == expected
    assert publishers == {
        # A crewmate's first-open greeting: a gateway-authored turn, started the
        # way api_send_message starts one (spawn_guarded_turn, then slot.task).
        # The Daily Goal Reminder's hidden turn shares the same publisher.
        ("mate_welcome.py", "dispatch_hidden_turn"),
        ("chat_api/chat_send.py", "_api_chat_send"),
        ("chat_regenerate.py", "api_chat_slot_edit_resend"),
        ("chat_regenerate.py", "api_chat_slot_regenerate"),
        ("chat_rewind.py", "api_chat_slot_rewind"),
        # A turn the agent started between prompts, claimed like a drained one.
        ("chat_turn/agent_started.py", "_spawn_agent_turn"),
        ("chat_turn/queue_cycle.py", "_launch_synthesis"),
        # The cycle end of a dispatch that never ran a turn's tail holds the
        # floor the way the synthesis launch does.
        ("chat_turn/queue_cycle.py", "_hand_off_unstarted_turn"),
        ("chat_turn/queue_drain.py", "_start_next_queued_turn"),
        ("handlers/taskrunner.py", "api_taskrunner_to_chat"),
        ("openai_compat.py", "api_completions"),
        # One request's turn, started as the dashboard send starts one.
        ("crew_api_responses.py", "_run"),
        # A json_schema turn's one retry on the same session, started as _run starts it.
        ("crew_api_responses.py", "_start_nudge"),
        # One schedule run's turn, started as a POST /v1/responses turn is.
        ("crew_api_schedule_runs.py", "_turn"),
        # One wake's turn, started as a grant's POST /v1/responses turn is.
        ("crew_api_bot_wake.py", "_run_turn"),
        ("state_parts/slot_turns.py", "enqueue_or_run_prompt"),
    }
