"""What a dashboard turn's session reports about itself mid-turn: a compaction's progress
(``_on_compaction_status``), a native clear (``_on_clear_status``, then
``_keep_cleared_turns``), an agent switch (``_on_agent_switched``), its todo list
(``_on_todo_update``), a model fallback hop (``_on_model_fallback``, whose refusal hop
drops the refused model's text, put back by the end-of-turn ``_restore_refused_text``)
and a notice its harness reported (``_on_harness_notice``, with the end-of-turn
``_finish_harness_notices``), or that its stream sent nothing for a minute after the
prompt (``_arm_first_event_notice``)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal

from kiro_crew.agent_sdk.drivers.acp_vocab import NOTICE_KIND_ADAPTER
from kiro_crew.crew_mode import slot_is_crew_mode_root as crew_mode_is_root
from kiro_crew.dashboard import engine_fallback as _engine_fallback
from kiro_crew.dashboard.chat_utils import (
    _broadcast_compaction_result,
    drained_to_thread,
    has_leaked_tool_call,
    slot_history_key,
)
from kiro_crew.dashboard.harness_notice_rows import notice_row
from kiro_crew.platform import redact_log_via_context
from kiro_crew.runtime_ownership import is_shared_chat_runtime
from kiro_crew.security import redact

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from typing import Any

    from kiro_crew.dashboard.chat_runner import (
        STOP_REASON_REFUSAL,
        KiroCrewConfig,
        append_and_surface,
        crew_log_emit,
        logger,
        record_provider_agent_switch,
        refuse_stale_switch,
        restore_agent_selection,
        save_slot_off_loop,
        sel,
    )
    from kiro_crew.dashboard.chat_turn.background_compaction import (
        _drop_background_summary,
    )
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _steer_repeat_loop_notice
    from kiro_crew.dashboard.chat_turn.recovery import _answer_text_only
    from kiro_crew.dashboard.chat_turn.segment_flush import (
        _TOOL_GROUP_ROLES,
        _cleared_segment_text,
        _flush_segment,
        _redact_segment_unkept,
        _reset_segment_text,
    )
    from kiro_crew.dashboard.chat_turn.turn_admission import (
        _current_binding,
        _require_current_binding,
    )
    from kiro_crew.dashboard.chat_turn.turn_context import _restore_skills_context_after_compaction
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import (
        _drop_wire_tail,
        _flush_text_stream,
        _person_wait_over,
    )
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import (
        _prepare_spec_hooks,
        _surface_agent_welcome,
    )


async def _on_compaction_status(turn: _ChatTurn, event) -> None:
    """A compaction's progress the session reports mid-turn."""
    _compaction_completed = turn._compaction_completed
    _compaction_dropped_leak = turn._compaction_dropped_leak
    _compaction_started = turn._compaction_started
    _turn_flushed_visible_text = turn._turn_flushed_visible_text
    _wsred = turn._wsred
    saw_compaction = turn.saw_compaction
    slot = turn.slot
    state = turn.state
    logger.debug("Main loop: compaction event text=%r", event.text)
    if event.text in ("completed", "failed"):
        # The compaction's end settles the proven notice the output after it
        # dropped. The runner settles the held ones before a synthesized end
        # (``stream_chunks._settle_held_before``).
        turn._notice_dropped = None
    if event.text in ("completed", "failed") and not event.synthesized:
        # A reported end is also the end of the notices held for it and after
        # it, so its card stands for them.
        turn._notices_held.clear()
        turn._compaction_end_seen = True
    elif event.text == "started":
        turn._compaction_end_seen = False
    # A harness that compacts on its own runs the summary inside this prompt; a
    # responsive send's cancel would abort it, so the send waits until a terminal.
    harness = getattr(turn.client, "harness_managed_compaction_backend", None)
    if isinstance(harness, str) and harness:
        turn._responsive_turn.harness_compacting = event.text == "started"
    if event.text == "started":
        # Show the compacting state (input disabled, hourglass) for
        # an AUTOMATIC mid-turn compaction too, not only from the
        # `/compact` branch in _turn_compact_command: a backend that compacts on its
        # own would otherwise leave the UI looking like an ordinary
        # long turn. The terminal notice appended
        # by _broadcast_compaction_result clears the state, and the
        # provider layer guarantees a terminal arrives — the claude
        # backend's automatic compaction has none of its own, so
        # AcpClient synthesizes one at turn end.
        _compaction_started = True
        turn._compaction_started = _compaction_started
        _compaction_text_offset = len(turn.assistant_text)
        turn._compaction_text_offset = _compaction_text_offset
        state.broadcast_ws(
            "chat_message",
            {"slot": slot.key, "role": "compacting", "content": ""},
        )
    # Finalize the accumulated segment BEFORE the terminal notice is
    # appended. _broadcast_compaction_result appends an `assistant`
    # notice row, and _flush_segment's cleanup walks back only to the
    # first non-chunk/non-tool row — so flushing after the notice
    # would stop at it and put this segment's reply below the
    # notice. Any text streamed before the terminal
    # is finalized here: a harness that compacts on its own can do so
    # AFTER the model answered (KAS streams the reply, then summarizes,
    # then its own continuation says the request is done), so that text
    # is the reply to the prompt, and resetting it would leave the prompt
    # unanswered. A segment a cut was deferred over is finalized whether or
    # not its construct has closed since; text that does not start with
    # that deferred segment keeps the plain reset below. The
    # redactor's withheld tail is emitted first so the wire stream
    # carries the whole segment before the reset discards the
    # buffer. The leaked-call scan reads the accumulator here too,
    # since the reset below empties it before the turn-end gates run.
    if (
        not event.synthesized
        and event.text in ("completed", "failed")
        and turn.assistant_text.strip()
        and turn.assistant_text.startswith(turn._deferred_cut_text)
    ):
        _compaction_dropped_leak = _compaction_dropped_leak or has_leaked_tool_call(
            turn.assistant_text
        )
        turn._compaction_dropped_leak = _compaction_dropped_leak
        _flush_text_stream(turn)
        answered = turn._answer_before_notice
        turn._answer_before_notice = False
        if _answer_text_only(turn.assistant_text, turn._compaction_notice_chunks).strip():
            turn._compaction_flushed_reply = True
        _flush_segment(state, slot, turn.assistant_text, broadcast=False, answered=answered)
        turn.assistant_text = ""
        turn._deferred_cut_text = ""
        _turn_flushed_visible_text = True
        turn._turn_flushed_visible_text = _turn_flushed_visible_text
        _wsred.reset()
    if _broadcast_compaction_result(state, slot, event):
        saw_compaction = True
        turn.saw_compaction = saw_compaction
        if event.text == "completed":
            _compaction_completed = True
            turn._compaction_completed = _compaction_completed
            # The session's history changed under its background summary.
            _drop_background_summary(turn.session_key, "kas_compacted_first")
            _restore_skills_context_after_compaction(turn)
            # The rest of this turn runs on the summary: send the session's
            # pinned memory now, not only on the next prompt. Scheduled, so this
            # phase stays free of suspension points.
            _schedule_pinned_memory(turn, event)
        turn._produced_visible_output = True
        if not event.synthesized:
            # A REAL mid-turn terminal IS a segment boundary: text
            # streamed before it belongs to the window that was just
            # summarized, so it must not carry into the segment
            # flushed afterwards. A SYNTHESIZED terminal is not a
            # boundary — it is manufactured once the turn has ended,
            # so every chunk of the turn already sits in
            # `assistant_text`, and clearing it here would delete the
            # answer a backend produced AFTER compacting.
            #
            # The deferred-text flush ran just above, BEFORE
            # _broadcast_compaction_result appended its notice, so it
            # could remove that segment's chunk rows without stopping
            # at the notice. When it ran, it also emptied
            # `assistant_text` and reset `_wsred`.
            #
            # Scan for a leaked tool call BEFORE the reset: the
            # turn-end leak gates read this accumulator, so a leak
            # that streamed before the boundary is invisible to them
            # once it is cleared. OR-accumulated so a leak dropped at
            # an earlier boundary is not un-reported by a later clean
            # segment. When the hoisted path already emptied the
            # accumulator this reads "" and records nothing new; it
            # is the no-text terminal that relies on the scan here.
            _compaction_dropped_leak = _compaction_dropped_leak or has_leaked_tool_call(
                turn.assistant_text
            )
            turn._compaction_dropped_leak = _compaction_dropped_leak
            _drop_wire_tail(turn)
            turn.assistant_text = _cleared_segment_text(slot)
            # Text that did not start with the deferred segment is dropped
            # here, so that deferral ends here too (see _cut_segment).
            turn._deferred_cut_text = ""


def _schedule_pinned_memory(turn: _ChatTurn, event) -> bool:
    """Start :func:`_steer_pinned_memory` after a real ``completed`` compaction terminal.

    A synthesized terminal is made once the turn has ended, so there is no running
    turn to steer into. A person's own ``/compact`` has none either: the turn is
    the compaction, so the steer waits in the backend and reaches the next prompt
    as a message from the person. That prompt sends the block anyway. The task is
    held by the gateway's task set.
    """
    if event.text != "completed" or event.synthesized:
        return False
    if getattr(getattr(turn, "slot", None), "_compact_command_turn", False) is True:
        return False
    task = asyncio.create_task(_steer_pinned_memory(turn))
    tasks = getattr(turn.state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    return True


async def _steer_pinned_memory(turn: _ChatTurn) -> bool:
    """Steer the session's pinned memory into the turn a backend compacted mid-turn.

    The host-notice path (``_steer_repeat_loop_notice``, which holds the capability
    gate): ``client.steer`` with the automation origin, bounded by
    ``STEER_NOTICE_BOUND_SECS``, and only where the client says it can steer a
    running turn (``supports_refusal_steer``). Never ``steer_into_running_turn``,
    which changes the turn's owner flags and writes a ``nudge`` row. Best effort:
    the next prompt re-sends them either way.
    """
    from kiro_crew import pinned_memory

    client = turn.client
    if not turn.session_key:
        return False
    # A temporary session reads nothing; an incognito one reads its set like the
    # next prompt does, so only the read block withholds it here.
    if getattr(turn.slot, "blocks_reads", False):
        return False
    try:
        text = await asyncio.to_thread(pinned_memory.midturn_text, turn.session_key)
    except Exception:
        logger.debug("pinned memory could not be read", exc_info=True)
        return False
    return await _steer_repeat_loop_notice(client, text)


def _foreign_shared_clear(turn: _ChatTurn, event) -> bool:
    """A co-tenant's /clear fanned out by a shared chat runtime, so not ours.

    Chat sharing (``runtime_fabric`` preview): kiro-cli's clear frame names no session,
    so a shared runtime fans it to every co-tenant marked ``runtime_global``.
    Unless THIS turn typed /clear, the frame came from a peer.
    """
    return (
        getattr(event, "runtime_global", False)
        and not turn._this_turn_is_clear
        and is_shared_chat_runtime(turn.client)
    )


async def _on_clear_status(turn: _ChatTurn, event) -> bool:
    """A native clear the session confirms; returns whether the clear is this session's."""
    if _foreign_shared_clear(turn, event):
        return False
    _replay_accepted_this_turn = turn._replay_accepted_this_turn
    _replay_pending = turn._replay_pending
    session_key = turn.session_key
    state = turn.state
    # A confirmed native clear is the one destructive slash command:
    # replaying the persisted Kiro Crew history afterwards would undo
    # the user's clear. Retire either an unconsumed slash lease or the
    # consumed-turn marker before any terminal can re-arm it.
    if _replay_pending or _replay_accepted_this_turn:
        state.sessions.commit_provider_switch_replay_sid(session_key)
    if _replay_pending:
        state.sessions.consume_provider_switch_replay(session_key)
        _replay_pending = False
        turn._replay_pending = _replay_pending
    _replay_accepted_this_turn = False
    turn._replay_accepted_this_turn = _replay_accepted_this_turn
    # The FRESH first-turn history debt is armed before the slash
    # branch, and a slash turn never reaches the context-assembly
    # settle, so retire it here too: a fresh `/clear` otherwise leaves
    # the debt armed and the next ordinary prompt rebuilds the very
    # history the user asked to drop.
    state.sessions.consume_first_turn_history_owed(session_key)
    # The boundary was captured against the pre-clear message
    # count; the clear folds rows off the front of the window, so reset it
    # to 0 or the clear-confirmation appended after them would fall outside
    # the turn-stats scan slice and the completed turn would drop its
    # elapsed/credits stats.
    _turn_msg_boundary = 0
    turn._turn_msg_boundary = _turn_msg_boundary
    _turn_start_mid = ""
    turn._turn_start_mid = _turn_start_mid
    return True


async def _keep_cleared_turns(turn: _ChatTurn) -> None:
    """Fold a confirmed clear's saved rows out of the live window into the frozen prefix."""
    slot = turn.slot
    state = turn.state
    # The window's last row before the save below (the first suspension
    # point): a row another task appends meanwhile lands after it and stays in
    # the window, and a cap trim meanwhile removes and credits rows before it.
    last = slot.messages[-1] if slot.messages else None
    # The clear keeps the transcript: save the window first, so its unsaved rows
    # (usually the typed `/clear` row among them) reach disk and fold with the
    # rest. The save re-raises a cancellation, which leaves the pane with its
    # turns and loses no row.
    await save_slot_off_loop(
        state,
        slot,
        expected_history_key=slot_history_key(slot),
        expected_slot_name=slot.key,
    )
    evicted = next(
        (i + 1 for i in range(len(slot.messages) - 1, -1, -1) if slot.messages[i] is last),
        0,
    )
    # Fold the rows up to `last` that `_disk_window_len` counts as saved
    # (normally all of them) into the frozen prefix through the trim's own fold,
    # so they are read from the transcript like the trim's. A refused or failed
    # save does not raise that count, and the rows past it stay in the window for
    # the next flush, as do the rows that arrived during the save. The other
    # writers' lines the prefix cache holds are disk lines and positions too,
    # read off it before the fold drops it; beside a row that stays, they keep
    # every row in the window for the next flush. The "not saved" row stays too: it
    # is in no file, and it is as true after the clear.
    from kiro_crew.dashboard import unsaved_notice

    folded = min(evicted, slot._disk_window_len, unsaved_notice.row_index(slot))
    kept = len(slot.messages) - folded
    cache = slot._frozen_prefix_cache
    foreign = len(cache[4]) if cache is not None else 0
    if kept and foreign:
        # The save merged those lines among the window's rows by time, so no
        # count of folded rows is the prefix boundary, and crediting them could
        # put a kept row's own disk copy in the prefix too. Fold nothing.
        logger.warning(
            "Slot %s: %d row(s) stay in the window after the clear's save beside "
            "%d foreign line(s); folding none of its rows into the prefix",
            slot.key,
            kept,
            foreign,
        )
        folded = foreign = 0
    elif cache is not None and cache[2] != slot._disk_older_count:
        foreign = 0
    slot._fold_head(folded)
    slot._disk_older_count += foreign
    slot._disk_older_durable_count += foreign
    _drop_wire_tail(turn)
    # Imported here: this function runs on chat_runner's globals.
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

    _live_stream.drop(state, slot.key)
    _reset_segment_text(turn)
    turn._produced_visible_output = True
    # slot_clear FIRST: it wipes the client's message list, so the
    # confirmation row must be delivered after it on every path
    # (append's own broadcast and the reader-suppressed frame alike)
    # or the wipe erases the confirmation it announces.
    state.broadcast_ws("slot_clear", {"slot": slot.key})
    # /clear abandons the plan too. Keeping the pill would make the
    # next cold start rebuild the cleared checklist into the fresh
    # conversation (todo_recovery_prompt), so the person could never
    # shed it.
    # Not on an ownerless frame: a shared runtime fans those out to
    # every peer runner, and a peer's checklist is not what this
    # session's /clear cleared.
    # Gated on THIS turn being the /clear, not on frame ownership: a
    # shared runtime marks the frame ownerless whenever a subagent is
    # registered, which is also true for the session that typed it.
    if turn._this_turn_is_clear and slot.set_todo(None):
        state.broadcast_ws("todo_update", {"slot": slot.key, "todo": None})
    append_and_surface(state, slot, "assistant", "🗑️ Conversation cleared.", "msg msg-a")


async def _on_agent_switched(turn: _ChatTurn, event) -> Literal[_Flow.BREAK] | None:
    """An agent switch the session reports mid-turn."""
    from kiro_crew.dashboard import gateway_notice as gn

    _spec_hooks: list
    _spec_hooks_cwd: str | None
    _turn_project = turn._turn_project
    client = turn.client
    needs_session_reset = turn.needs_session_reset
    private_member = turn.private_member
    selected_binding = turn.selected_binding
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    new_agent = redact(event.text)
    if new_agent and (private_member or (slot.mode == "member" and new_agent != slot.agent)):
        pinned_member = private_member or slot.agent
        # V2 turns are pinned in every slot mode. Any provider-side
        # switch ends the turn, including a template whose spelling
        # happens to equal the member alias. HTTP guards cannot
        # reach this writer: kiro-cli has
        # ALREADY switched its own session's agent by the time this
        # event arrives. Veto by keeping slot.agent (no broadcast —
        # nothing changed for the UI) and forcing a session reset,
        # so the next turn cold-starts from the slot's bindings on
        # the pinned crew instead of continuing on the switched one.
        logger.warning(
            "agent switch to %r vetoed on member thread %s (pinned to %r)",
            new_agent,
            slot.key,
            pinned_member,
        )
        # SEL: this veto is a permission denial — the one pin
        # enforcement site the HTTP guards cannot reach (kiro-cli
        # already switched) — so it must land in the immutable
        # audit chain like every other member-pin refusal, not
        # only in the mutable process log above.
        sel().log_api_access(
            caller=f"slot={slot.key}",
            operation="chat_runner.agent_switch",
            outcome="denied",
            source="member_pin",
            resources=f"slot={slot.key} agent={new_agent}",
            error=f"member thread pinned to {pinned_member}",
        )
        # The veto must be VISIBLE: kiro-cli has already switched,
        # so the remainder of this turn executes as the foreign
        # agent — on a thread whose whole value is identity, a
        # silent veto reads as the pinned member speaking. Role
        # "notice" (the same channel the runner's other inline
        # banners use) keeps it out of the transcript the model
        # replays as its own prior output.
        slot.append(
            "notice",
            f"📌 Agent switch to {new_agent} was blocked — this thread is "
            f"pinned to {pinned_member}. The next turn restarts on the pinned crew.",
            "msg msg-info",
            meta=gn.gateway_notice_meta(
                gn.GATEWAY_NOTICE_AGENT_SWITCH_BLOCKED_PINNED,
                agent=str(new_agent),
                member=str(pinned_member),
            ),
        )
        needs_session_reset = True
        turn.needs_session_reset = needs_session_reset
        # The stream is broken off below with no terminal, so this
        # turn lands, yet the reset kills a runtime that may still
        # be mid-answer and the reloaded session may lack the
        # prompt: a drained merge card goes back to the queue
        # (``_merge_cards_reached_the_model`` lets a reset before a
        # real ``end_turn`` win over landing).
        # The vetoed turn DID produce visible output (the notice
        # above) — and more importantly, tool calls completed
        # BEFORE the switch event may have had real side effects.
        # Without this flag the empty-response recovery would
        # requeue the prompt and replay those non-idempotent
        # actions on the reset session.
        turn._produced_visible_output = True
        # Terminate the stream NOW: kiro-cli has already switched,
        # so every further event of this turn — text and tool
        # calls alike — would execute as the foreign agent inside
        # the pinned thread. Returning BREAK ends _run_chat's stream loop and
        # the session reset in _turn_release_session (chat_turn/session_reset.py) tears the
        # switched session down, the same way the tool-rejection paths in
        # _on_permission_prompt bail out of a turn that must not continue.
        return _Flow.BREAK
    elif new_agent and new_agent != slot.agent and crew_mode_is_root(slot):
        # Crew Mode is locked once the chat has a message, and a turn
        # means it has one (``crew_mode_locked`` on every switch
        # route): the backend switching its own agent mid-turn would
        # take the chat off its conductor by the one door the HTTP
        # lock cannot reach. Vetoed like a member pin: the slot keeps
        # its agent, the denial is audited and shown, and the session
        # resets so the next turn starts on the conductor again.
        # A gate-side log line reads the context-aware redactor, so a
        # loaded companion's patterns apply (test_security_posture).
        _crew_veto_agent = redact_log_via_context(event.text or "")
        logger.warning(
            "agent switch to %r vetoed on conductor mode chat %s",
            _crew_veto_agent,
            slot.key,
        )
        sel().log_api_access(
            caller=f"slot={slot.key}",
            operation="chat_runner.agent_switch",
            outcome="denied",
            source="crew_mode_locked",
            resources=f"slot={slot.key} agent={_crew_veto_agent}",
            error="a conductor mode chat stays on its own agent",
        )
        slot.append(
            "notice",
            f"📌 Agent switch to {new_agent} was blocked — this chat is in "
            "conductor mode, which stays on its own agent. The next turn restarts "
            "on that agent.",
            "msg msg-info",
            meta=gn.gateway_notice_meta(
                gn.GATEWAY_NOTICE_AGENT_SWITCH_BLOCKED_CREW_MODE, agent=str(new_agent)
            ),
        )
        needs_session_reset = True
        turn.needs_session_reset = needs_session_reset
        turn._produced_visible_output = True
        return _Flow.BREAK
    elif (
        new_agent
        and (_pinned := _channel_pin_blocks(slot, new_agent, _turn_source_channels(turn)))
        is not None
    ):
        # A session linked to a thread of a Slack channel that names its own
        # agent is served only by that agent (the switch routes refuse the
        # same move). kiro-cli has already switched, so veto like a member pin.
        _announce_channel_pinned_veto(slot, new_agent, _pinned, gn)
        needs_session_reset = True
        turn.needs_session_reset = needs_session_reset
        turn._produced_visible_output = True
        return _Flow.BREAK
    elif new_agent and (
        not getattr(event, "runtime_global", False) or not is_shared_chat_runtime(client)
    ):
        # The vetoes above stay unconditional: a frame fanned out by a shared
        # chat runtime (``runtime_fabric`` preview) may still be this
        # session's own switch, and a pinned thread must never run on as a
        # foreign agent. Recording the switch is gated: a co-tenant's switch
        # names no session and must not move this slot's agent.
        # A live provider event can change a template selection.
        # Restore cannot infer that authority from a different
        # transcript name, including a partially persisted switch.
        needs_session_reset = True
        turn.needs_session_reset = needs_session_reset
        turn._produced_visible_output = True
        # The switched-to agent's permissions were fixed when the
        # session started; if they auto-approve what its hooks cover,
        # stop the turn here, before the switch is recorded, so the
        # slot keeps its agent and the reset re-projects the next turn.
        await refuse_stale_switch(client, new_agent)
        _require_current_binding(turn, project_may_be_staged=True)
        switch_cfg = await asyncio.to_thread(KiroCrewConfig.load)
        _require_current_binding(turn, project_may_be_staged=True)
        switch_writer = asyncio.create_task(
            asyncio.to_thread(
                record_provider_agent_switch,
                switch_cfg,
                session_key,
                slot.agent or None,
                new_agent,
                # The project this turn runs in, not a pick staged
                # for the next turn: the switch is resolved and
                # recorded where kiro-cli actually switched.
                _turn_project or None,
            )
        )
        switch_change = None
        switch_cancelled = None
        try:
            while True:
                try:
                    switch_change = await asyncio.shield(switch_writer)
                    break
                except asyncio.CancelledError as exc:
                    if switch_writer.cancelled():
                        raise
                    # Closing the turn cannot abandon a thread that
                    # may still publish a different durable agent.
                    switch_cancelled = exc
            if switch_cancelled is not None:
                raise switch_cancelled
            _require_current_binding(turn, project_may_be_staged=True)
        except (Exception, asyncio.CancelledError):
            await drained_to_thread(restore_agent_selection, session_key, switch_change)
            raise
        # The channel pin, read again with no await before the commit: the slot
        # may have been linked to a pinned channel while the switch was written.
        _late_pin = _channel_pin_blocks(slot, new_agent, _turn_source_channels(turn))
        if _late_pin is not None:
            await drained_to_thread(restore_agent_selection, session_key, switch_change)
            _announce_channel_pinned_veto(slot, new_agent, _late_pin, gn)
            return _Flow.BREAK
        slot.agent = new_agent
        # The rest of this turn runs as the new agent, so its tool
        # calls meet the new agent's spec hooks, never the old one's.
        (
            _spec_hooks,
            _spec_hooks_unreadable,
            _spec_hooks_cwd,
        ) = await _prepare_spec_hooks(state, slot, client, new_agent, is_new=False)
        turn._spec_hooks = _spec_hooks
        turn._spec_hooks_cwd = _spec_hooks_cwd
        turn._spec_hooks_unreadable = _spec_hooks_unreadable
        turn._spec_hooks_cwd = _spec_hooks_cwd
        turn._spec_hooks = _spec_hooks
        turn._spec_hooks_unreadable = _spec_hooks_unreadable
        turn._spec_hooks_cwd = _spec_hooks_cwd
        # Re-baseline on the new agent, keeping the turn's own
        # project: a staged pick must not become this turn's.
        _rebased = _current_binding(turn)
        selected_binding = _rebased[:1] + selected_binding[1:2] + _rebased[2:]
        turn.selected_binding = selected_binding
        _drop_wire_tail(turn)
        # Imported here: this function runs on chat_runner's globals.
        from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

        _live_stream.drop(state, slot.key)
        _reset_segment_text(turn)
        turn._produced_visible_output = True
        slot.append(
            "assistant",
            f"🔄 Switched to agent: {new_agent}",
            "msg msg-a",
        )
        # The new agent's own greeting, beside the line announcing
        # it. After the switch row so the two read in causal order,
        # and after `slot.agent` is set so the guard is keyed on the
        # agent now active.
        await _surface_agent_welcome(state, slot, new_agent)
        state.broadcast_ws(
            "slot_agent_switch",
            {"slot": slot.key, "agent": new_agent},
        )
    return None


async def _on_todo_update(turn: _ChatTurn, event) -> None:
    """The session's todo list changed."""
    _crew_log_sid = turn._crew_log_sid
    _crew_log_turn_no = turn._crew_log_turn_no
    slot = turn.slot
    state = turn.state
    # Agent's own TODO list. Store on the slot (so /api/chat/slots
    # and the WS `slots` snapshot rehydrate it after a reconnect),
    # then push a lightweight delta so the pill updates mid-turn
    # instead of waiting for the next full slots snapshot.
    if slot.set_todo(event.todo):
        state.broadcast_ws(
            "todo_update",
            {"slot": slot.key, "todo": slot.todo_payload()},
        )
        # Gated on set_todo's own change test, which is what keeps a
        # turn that echoes an identical snapshot on several tool
        # results from writing the same list repeatedly. Inside the
        # gate the entry is a real change to the agent's plan.
        crew_log_emit.on_plan_updated(
            _crew_log_sid,
            _crew_log_turn_no,
            items=(event.todo or {}).get("tasks"),
        )


def _on_model_fallback(turn: _ChatTurn, event) -> None:
    """kiro-cli moved this turn onto another model, or could not.

    The handle already moved the resolved model; the slot follows a promotion, and
    ``_run_chat``'s finally ends the walk with one notice. On a content-filter refusal
    kiro-cli streams the refused model's text, then a ``model_fallback`` hop
    (``cause: refused``), then the fallback's answer
    (``test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl``). The refused text
    is not the answer: it leaves the open segment, its chunk rows and the live tail,
    so the flush saves only the fallback's text, and its ``chat_message`` overwrites
    the tab's streamed copy. A promotion, or a hop with another cause, moves nothing
    visible. The native Slack turn's rule (``_AnswerStream.on_model_fallback``).
    """
    notice = event.model_fallback
    if notice is None:
        return
    _engine_fallback.record_engine_fallback(
        turn.state, turn.slot, turn.client, turn._engine_fallback_walk, notice
    )
    if notice.promoted or notice.cause != "refused" or not turn.has_assistant_text:
        return
    slot = turn.slot
    slot.purge_chunks()
    _drop_wire_tail(turn)
    # Imported here: this function runs on chat_runner's globals.
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

    _live_stream.drop(turn.state, slot.key)
    if turn.assistant_text.strip():
        # Kept, so a refusal nothing recovered still shows the provider's own words.
        turn._refused_segment = (
            turn.assistant_text,
            slot.segment_raw_text,
            slot.segment_shown_sha,
            slot.segment_removed,
        )
    _reset_segment_text(turn)


def _restore_refused_text(turn: _ChatTurn) -> None:
    """Put the dropped refused text back on a refusal terminal no model answered after.

    ``_on_text_chunk`` forgets the kept copy at the first answer text after the hop.
    """
    if turn._refused_segment is None or turn._stop_reason != STOP_REASON_REFUSAL:
        return
    slot = turn.slot
    (
        turn.assistant_text,
        slot.segment_raw_text,
        slot.segment_shown_sha,
        slot.segment_removed,
    ) = turn._refused_segment
    # The hop withdrew it from the Crew API chat stream too; it is the reply again,
    # redacted as one text as its saved row will be: per-delta redaction can leave a
    # value split across two deltas whole. That pass empties the segment's raw copy,
    # which the turn's final flush still redacts from, so the copy is put back, and
    # its reveal handles go to a map nobody keeps: the flush mints the row's own.
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

    copy = slot.segment_raw_text, slot.segment_shown_sha, slot.segment_removed
    shown, _ = _redact_segment_unkept(slot, turn.assistant_text, _reveal_pending={})
    slot.segment_raw_text, slot.segment_shown_sha, slot.segment_removed = copy
    _live_stream.note_text(turn.state, slot.key, shown)


#: Harness notice rows a turn holds while a reply segment is open. A notice past it
#: is counted (``_held_harness_notices_dropped``) and said once, when the held rows land.
MAX_HELD_HARNESS_NOTICES = 32


def _segment_open(turn: _ChatTurn) -> bool:
    """Whether the reply's current text segment is open: its text, or chunk rows of it."""
    if turn.has_assistant_text:
        return True
    for row in reversed(turn.slot.messages):
        role = row.get("role", "")
        if role == "chunk":
            return True
        if role not in _TOOL_GROUP_ROLES:
            return False
    return False


def _release_harness_notices(turn: _ChatTurn) -> None:
    """Append the turn's held harness notice rows, oldest first, and forget them."""
    held = list(turn._held_harness_notices)
    turn._held_harness_notices.clear()
    if turn._held_harness_notices_dropped:
        logger.warning(
            "%d harness notice(s) for %s past the %d held during a reply segment " "were dropped",
            turn._held_harness_notices_dropped,
            turn.slot.key,
            MAX_HELD_HARNESS_NOTICES,
        )
        turn._held_harness_notices_dropped = 0
    for content, meta in held:
        append_and_surface(turn.state, turn.slot, "notice", content, "msg msg-info", meta=meta)


def _on_harness_notice(turn: _ChatTurn, event) -> bool:
    """A notice the session's harness reported mid-turn, as a notice row.

    True when *event* carried one and this took it. An adapter's advisory reaches here
    on the text chunk it rides, and is shown as a notice row instead of reply text. It
    counts as the turn's visible output, as its text form does for every text reader
    (``acp.harness_notices.text_chunk``): a turn a hook ended with only that advisory
    answered the prompt, so it is not an empty response to replay. A mode change is
    not the turn's output and counts as nothing.

    A row lands between text segments only. One appended while a segment is open
    would end up above the segment's reply, because ``_flush_segment``
    walks back only to the first other row; so it is held, and
    appended with the next notice that lands between segments, or after the reply's
    last segment (``_finish_harness_notices``).
    """
    notice = getattr(event, "harness_notice", None)
    row = notice_row(notice) if notice is not None else None
    if notice is None or row is None:
        return False
    if notice.kind == NOTICE_KIND_ADAPTER:
        turn._produced_visible_output = True
    _hold_notice_row(turn, *row)
    return True


def _hold_notice_row(turn: _ChatTurn, content: str, meta: dict[str, Any] | None = None) -> bool:
    """Append a mid-turn notice row between reply segments, held while one is open
    (see :func:`_on_harness_notice`). False when the full held rows refused it."""
    held = len(turn._held_harness_notices) < MAX_HELD_HARNESS_NOTICES
    if held:
        turn._held_harness_notices.append((content, meta))
    else:
        turn._held_harness_notices_dropped += 1
    if not _segment_open(turn):
        _release_harness_notices(turn)
    return held


def _finish_harness_notices(turn: _ChatTurn) -> None:
    """Append the harness notices still held once the reply's last segment is flushed.

    Called after ``_turn_settle_answer``, so the rows are saved with the turn, and
    again from the turn's teardown for an exit that skipped it; the second call finds
    nothing held. Never raises: in the teardown an exception would mask the one that
    ended the turn."""
    try:
        _release_harness_notices(turn)
    except Exception:  # noqa: BLE001 - teardown must not raise
        logger.warning("harness notice rows failed for %s", turn.slot.key, exc_info=True)


#: Seconds a prompt's stream may stay without any event before the turn says so.
FIRST_EVENT_NOTICE_S = 60.0


def _arm_first_event_notice(turn: _ChatTurn) -> None:
    """Start the wait after which a turn whose stream sent nothing gets a notice row.

    Armed when the prompt's stream opens, so admission, a cold start and the prompt
    build, which come before it, never set it off. Any stream event disarms it
    (``_disarm_first_event_notice``): a text or thinking chunk, a tool call, a
    permission request, or a harness notice such as Claude Code's retry row, which
    already tells the person the harness is alive. Every exit of the turn disarms it
    too. It fires at most once and only says so: no retry, no cancel. The wait is on
    ``platform_compat.awake_now()``, which a host sleep does not advance.
    """
    from kiro_crew import platform_compat

    turn._first_event_wait = asyncio.get_running_loop().call_later(
        FIRST_EVENT_NOTICE_S, _post_first_event_notice, turn, platform_compat.awake_now()
    )


async def _disarming_first_event_notice(
    turn: _ChatTurn, events: AsyncIterator[Any]
) -> AsyncIterator[Any]:
    """*events*, with the first-event notice disarmed the moment the stream ends.

    A stream that fails or ends before its first event leaves the loop for a
    recovery arm that can wait for a backoff longer than the notice's wait. The
    stream did not stay silent there, so the notice must not land in that wait:
    this ``finally`` runs before the error or the end reaches the runner. It closes
    *events* too, for a runner that leaves this stream early (``_close_event_stream``).
    """
    try:
        async for event in events:
            yield event
    finally:
        _disarm_first_event_notice(turn)
        close = getattr(events, "aclose", None)
        if close is not None:
            await close()


def _disarm_first_event_notice(turn: _ChatTurn) -> None:
    """Cancel a pending first-event notice; nothing when none is pending."""
    _person_wait_over(turn, build=True, frame=True)
    wait = turn._first_event_wait
    if wait is not None:
        turn._first_event_wait = None
        wait.cancel()


def _post_first_event_notice(turn: _ChatTurn, armed_at: float) -> None:
    """The notice row for a stream that sent nothing for ``FIRST_EVENT_NOTICE_S``.

    Held like a harness notice, so it never lands inside an open reply segment
    (a recovery turn's slot can still end in one). Its sentence stays true after
    the model answers, because the row stays in the transcript as the record of
    the wait. Runs as a loop callback, so it never raises.
    """
    from kiro_crew import platform_compat
    from kiro_crew.dashboard import gateway_notice as gn

    # The loop's timer counts a host sleep on Windows, so it can fire early.
    left = FIRST_EVENT_NOTICE_S - (platform_compat.awake_now() - armed_at)
    if left > 0:
        turn._first_event_wait = asyncio.get_running_loop().call_later(
            left, _post_first_event_notice, turn, armed_at
        )
        return
    turn._first_event_wait = None
    seconds = int(FIRST_EVENT_NOTICE_S)
    try:
        turn._held_harness_notices.append(
            (
                f"ℹ️ The model sent nothing back for {seconds} s after the message was sent.",
                gn.gateway_notice_meta(gn.GATEWAY_NOTICE_FIRST_EVENT_WAIT, seconds=seconds),
            )
        )
        if not _segment_open(turn):
            _release_harness_notices(turn)
    except Exception:  # noqa: BLE001 - a loop callback must not raise
        logger.warning("first-event notice failed for %s", turn.slot.key, exc_info=True)


def _announce_channel_pinned_veto(slot, new_agent: str, pinned: str, gn) -> None:
    """Audit and show a provider switch vetoed on a session linked to a pinned
    Slack channel; the caller keeps the slot's agent, resets and ends the turn."""
    logger.warning("agent switch vetoed on Slack-pinned chat %s", slot.key)
    sel().log_api_access(
        caller=f"slot={slot.key}",
        operation="chat_runner.agent_switch",
        outcome="denied",
        source="channel_agent_pinned",
        resources=f"slot={slot.key}",
        error="a session linked to a pinned Slack channel stays on its agent",
    )
    slot.append(
        "notice",
        f"📌 Agent switch to {new_agent} was blocked — this chat is linked to a"
        f" Slack channel served by {pinned}. The next turn restarts on that agent.",
        "msg msg-info",
        meta=gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_AGENT_SWITCH_BLOCKED_CHANNEL,
            agent=str(new_agent),
            channel_agent=str(pinned),
        ),
    )


def _channel_pin_blocks(
    slot: object, new_agent: str, source_channels: tuple[str, ...] = ()
) -> str | None:
    """The agent a Slack channel requires when a provider switch to *new_agent*
    (a template) is not it.

    The channels are the one *slot* is linked to, plus *source_channels*: the
    channels the running turn's words came from, which hold whether or not the
    slot is still linked. A source channel that could not be read blocks.
    The provider names the kiro-cli agent it switched to, so it is a template.
    ``"its own agent"`` stands in when the channel's agent cannot be named.
    """
    from kiro_crew.dashboard.slot_queue_repository import UNREADABLE_SOURCE_CHANNEL

    channels = [ch for ch in source_channels if isinstance(ch, str) and ch]
    if getattr(slot, "_slack_linked", False):
        linked = getattr(slot, "_slack_channel", "") or ""
        if linked:
            channels.append(linked)
    if not channels:
        return None
    from kiro_crew.slack.handler import channel_agent_mismatch

    for channel in channels:
        if channel == UNREADABLE_SOURCE_CHANNEL:
            return "its own agent"
        required = channel_agent_mismatch(channel, new_agent, "template")
        if required is not None:
            return required if required != "<unknown>" else "its own agent"
    return None


def _turn_source_channels(turn: object) -> tuple[str, ...]:
    """The source channels stamped on *turn*; empty when none are."""
    raw = getattr(turn, "_directive_source_channels", ()) or ()
    return tuple(raw) if isinstance(raw, tuple) else ()
