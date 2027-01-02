"""A dashboard turn's prompt and the gates it passes before its stream starts."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_files import ASSISTANT_MEMBER_NAME
from kiro_crew.context_blocks import (
    PHASE_PER_TURN,
    PHASE_SESSION_START,
    USER_LABEL,
    attributable_user_chars,
    split_blocks,
)
from kiro_crew.dashboard.chat_utils import (
    _SYNTHETIC_RECOVERY_MSGS,
    STEER_POSSIBLY_DELIVERED_NOTE,
    slack_mirror_is_paused,
)
from kiro_crew.dashboard.recovery_replays import (
    ReplayRevocation,
    cancel_notice,
    cancel_notice_meta,
    replays_of,
)
from kiro_crew.dashboard.slack_reconnect_wait import wait_for_slack_reconnect
from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY
from kiro_crew.dashboard.state import row_mid
from kiro_crew.dashboard.steer_wire_origin import person_pending_steers
from kiro_crew.hooks import HOOK_EVENT_AGENT_SPAWN, HOOK_EVENT_USER_PROMPT_SUBMIT
from kiro_crew.members import DM_SLOT_MODE
from kiro_crew.metrics.feature_usage import record_approval_mode_turn, record_context_composition
from kiro_crew.milestones import record_user_turn
from kiro_crew.prompt_segments import SOURCE_USER, hook_context_block, segments_of

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        RefusalInfo,
        ReplayFamily,
        SessionClosingError,
        StructuredStatus,
        _run_clock,
        classify_stop_reason,
        code_channel_post_thread,
        crew_log_emit,
        injection_receipts,
        logger,
        memory_usage,
        notify_code_channel_turn_start,
        read_context_tokens,
        sel,
        telemetry_channel_of,
    )
    from kiro_crew.dashboard.chat_turn.agent_started import _agent_turn_still_pending
    from kiro_crew.dashboard.chat_turn.crew_log_attribution import _crew_log_model
    from kiro_crew.dashboard.chat_turn.decisions_hooks import (
        _jev_route_armed,
        _route_model_for_turn,
        _turn_approval_mode,
    )
    from kiro_crew.dashboard.chat_turn.model_fallback import _probe_fallback_restore_for_slot
    from kiro_crew.dashboard.chat_turn.prompt_assembly import (
        _checklist_resync,
        _expand_dollar_skills,
        _scrub_dashboard_prefix,
    )
    from kiro_crew.dashboard.chat_turn.recipient import (
        _MIRROR_THINKING,
        _deliver_cross_surface_user_message,
        _mirror_echo_text,
        _prepare_mirror_msg,
        _prompt_typed_in_dashboard,
        app_link_verdicts,
    )
    from kiro_crew.dashboard.chat_turn.recovery import _replay_vetoed_at_consume
    from kiro_crew.dashboard.chat_turn.steer_queue import _has_user_queued_followup
    from kiro_crew.dashboard.chat_turn.turn_context import _detach_appended_context
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_kind_effort import apply_turn_kind_effort
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _prompt_hooks_ran
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _person_wait_over
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _crew_fires_agent_spawn, _fire


async def _turn_dispatch_prep(turn: _ChatTurn) -> None:
    """Load a person's recovery context, expand the input's skill mentions and settle the replay before the prompt is built."""
    from kiro_crew import turn_timing  # noqa: PLC0415 -- not at import

    slot_ctx_blocks: dict[str, int]
    slot_ctx_omitted: dict[str, dict[str, Any]]
    slot_ctx_receipts: dict[str, dict[str, Any]]
    from kiro_crew.dashboard import responsive_chat

    _prompt_depth = turn._prompt_depth
    _replay_pending = turn._replay_pending
    _request_prefix_context = turn._request_prefix_context
    _responsive_human = turn._responsive_human
    _responsive_recovery = turn._responsive_recovery
    _turn_project = turn._turn_project
    client = turn.client
    is_slash = turn.is_slash
    message = turn.message
    prompt_expanded = turn.prompt_expanded
    resumed = turn.resumed
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # A turn the agent started sends no prompt, so nothing this function reads
    # into one (the recovery context, a change card's or an undo's report) may be
    # taken by it: the next prompt still owes them.
    _sends_prompt = not turn._agent_started
    if _sends_prompt and not is_slash and (_responsive_human or _responsive_recovery):
        _request_prefix_context = await asyncio.to_thread(
            responsive_chat.prompt_context, _responsive_recovery
        )
        turn._request_prefix_context = _request_prefix_context
        turn_timing.lap("prompt", "to_thread_prompt_context")

    # What the person asked. A message its producer marked as partly context (an API
    # request's earlier messages ahead of its last user message) is theirs only in its
    # user segment, so nothing else in it expands a `$skill` or triggers a skill; a
    # retry inside the same request carries that segment, as its text is plain. A
    # package `@prompt` (typed words beside a mention) is read whole.
    _asked = message
    if isinstance(turn._carried_user_segment, str):
        _asked = turn._carried_user_segment
    elif turn._mention_typed_words is None:
        _own = [text for source, text in segments_of(message) if source == SOURCE_USER]
        _asked = _own[0] if len(_own) == 1 else message

    # ── $skill expansion: resolve $name tokens anywhere → load skill body ──
    # Operates ONLY on the user's typed message, never on @prompt-substituted
    # content: `prompt_expanded` is True when an @prompt body replaced `message`
    # in _turn_admit (at the same _prompt_depth=0), so we skip $skill here to prevent a
    # prompt author's embedded $tokens from silently loading extra skills into
    # the context (expand-what-the-user-typed, principle of least surprise).
    # Skipped for slash commands; _prompt_depth<1 blocks the recursive _run_chat
    # path. Token is left literal; resolved bodies are appended. Skipped for a
    # chat option tap too (`_expansions_off`): the model wrote that label. And in a
    # guest's session, which takes the message as typed.
    if (
        "$" in _asked
        and not is_slash
        and not prompt_expanded
        and _prompt_depth < 1
        and not turn._expansions_off
        and not turn._guest_session
    ):
        # Offloaded: expansion walks the skills tree(s) and reads skill
        # bodies, which is filesystem work that must not run on the event
        # loop — a large tree would stall the gateway heartbeat and every
        # other chat. The walk predates project-aware resolution; adding a
        # trusted project's own root made an existing on-loop cost worse
        # rather than introducing it, so the fix is to move the whole call
        # off the loop instead of narrowing what it may discover.
        expanded_message, _n_skills = await asyncio.to_thread(
            _expand_dollar_skills, _asked, state, slot, session_key, _turn_project
        )
        turn_timing.lap("prompt", "to_thread__expand_dollar_skills")
        _asked, skill_context = _detach_appended_context(_asked, expanded_message)
        _request_prefix_context += skill_context
        turn._request_prefix_context = _request_prefix_context
        turn.skill_expanded = bool(_n_skills)
        if _n_skills:
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name="skill_dollar_expansion",
                tool_kind="prompt",
                outcome="ok",
                metadata={"count": str(_n_skills), "slot": slot.key},
            )

    # Change-card outcomes since this slot's last turn (a card proposed here
    # was applied, cancelled, undone...). Read and marked heard in one step,
    # so the next turn does not repeat them. Reference data only: it never
    # starts a turn of its own, and a card never carries a secret value. A card
    # still open now may be pressed while this turn runs, which neither this
    # block nor the model the turn starts on can show, so the block says so.
    # An observe turn sends no prompt either (see _turn_build_prompt), and a guest's
    # session is not told of them, so these three blocks wait for the chat's next prompt.
    if (
        _sends_prompt
        and not is_slash
        and not turn._kas_observe
        and not turn._guest_session
        and _prompt_depth < 1
    ):
        try:
            from kiro_crew.context_blocks import render_change_card_results
            from kiro_crew.dashboard.change_cards import card_store_for

            _card_store = card_store_for(state)
            await _card_store.warm()
            turn_timing.lap("prompt", "warm")
            _card_outcomes = _card_store.take_unreported(slot.key)
            _card_block = render_change_card_results(
                _card_outcomes, open_cards=_card_store.holds_open_card(slot.key)
            )
            if _card_block:
                _request_prefix_context += _card_block
                turn._request_prefix_context = _request_prefix_context
            if _card_outcomes:
                await _card_store.flush()
                turn_timing.lap("prompt", "flush")
        except Exception:
            logger.debug("change-card results block skipped", exc_info=True)
        # Likewise an Undo the user pressed on a change the crewmate made to
        # itself (``update_self``): told once, as reference data, so the next
        # reply does not speak of a face or name the user took back.
        try:
            from kiro_crew.context_blocks import render_self_change_undos
            from kiro_crew.dashboard import member_self_changes

            _self_undos = member_self_changes.take_unreported_undos(slot.key)
            if _self_undos:
                _request_prefix_context += render_self_change_undos(_self_undos)
                turn._request_prefix_context = _request_prefix_context
        except Exception:
            logger.debug("self-change undo block skipped", exc_info=True)
        # Memories the user sent into this bot's memory with a ``memory.send``
        # card: told once, as counts only, so the bot knows they are there.
        try:
            from kiro_crew.context_blocks import render_memory_received
            from kiro_crew.dashboard import memory_send_notice

            # Counted again now: copies an undo, a delete or an edit took away
            # since the send are not named.
            _received, _dropped = await memory_send_notice.take_live(turn.state, slot.key)
            turn_timing.lap("prompt", "take_live")
            if _received or _dropped:
                _request_prefix_context += render_memory_received(_received, _dropped)
                turn._request_prefix_context = _request_prefix_context
        except Exception:
            logger.debug("memory received block skipped", exc_info=True)

    # Ensure the mirror-source message is always bound before both the Slack
    # and channel-neutral user-message mirror legs run. The assignment in _turn_build_prompt's
    # context build that refines it only executes for non-slash turns that have a
    # context_builder; without this default, a non-slash turn with no
    # context_builder would hit UnboundLocalError at the mirror legs.
    _user_msg_for_mirror = message
    turn._user_msg_for_mirror = _user_msg_for_mirror

    # What the PERSON asked (`_asked`, an API request's last user message), before
    # any prepend this runner authors -- no cancelled-turn preamble, no sub-agent
    # failure text, no app context -- so the consented history budget is the only
    # prior transcript `model.route` can ever see.
    _jev_route_text = _asked
    turn._jev_route_text = _jev_route_text

    # Per-turn injection breakdown, recorded on the usage row at turn end.
    # Empty when this turn injected nothing (no context builder / raw path).
    # Annotated at this phase's head, initialized in _turn_open; a plain reassignment here.
    slot_ctx_blocks = {}
    turn.slot_ctx_blocks = slot_ctx_blocks
    slot_ctx_phase = ""
    turn.slot_ctx_phase = slot_ctx_phase
    slot_ctx_omitted = {}
    turn.slot_ctx_omitted = slot_ctx_omitted
    slot_ctx_receipts = {}
    turn.slot_ctx_receipts = slot_ctx_receipts
    turn.slot_ctx_uses = {}
    # Chars this turn prepends between the request header and the user's
    # text; set in _turn_build_prompt's context_builder branch, 0 elsewhere.
    _user_prepend_offset = 0
    turn._user_prepend_offset = _user_prepend_offset
    # Exact bounds of the user's text in the final prompt, reported by
    # build_message. Empty on the non-context-builder paths. The probe/base
    # pair re-derives the bounds after the later prepends (see _turn_dispatch_gates).
    _user_span: list[int] = []
    turn._user_span = _user_span
    _span_probe = ""
    turn._span_probe = _span_probe
    _span_base_len = -1
    turn._span_base_len = _span_base_len
    # build_message's provenance segments for the prompt it returned, before
    # the dashboard's own prefixes; empty when no context builder ran.
    _prompt_segments: tuple = ()
    turn._prompt_segments = _prompt_segments
    # Snapshot the ContextBuilder output before any dashboard-only prefixes
    # are added. Final prefix scrubbing can then preserve this trusted tail
    # (including its sole minted reply-format marker) byte-for-byte.
    _trusted_prompt_tail: str | None = None
    turn._trusted_prompt_tail = _trusted_prompt_tail
    # The (id, text, completed) rows of the checklist sync block this turn's
    # prompt carries, to be marked stated once the provider starts
    # answering. Empty = none.
    _todo_sync_rendered: tuple[tuple[str, str, bool], ...] = ()
    turn._todo_sync_rendered = _todo_sync_rendered
    # True when THIS turn's prompt carries the cold-start recovery block, so
    # the debt is settled only by the turn that delivers it. A slash command
    # or a warm turn never carries it and must not clear it.
    _todo_recovery_carried = False
    turn._todo_recovery_carried = _todo_recovery_carried
    # The interrupted turn a natively resumed session lost (see the restore in
    # _turn_build_prompt's context build); minted after the egress scrub.
    _interrupted_turn_preamble = ""
    turn._interrupted_turn_preamble = _interrupted_turn_preamble
    _provider_has_history = resumed
    turn._provider_has_history = _provider_has_history
    if _replay_pending:
        # A replay lease means the native session does NOT hold this
        # conversation: allocation arms it only when the provider started
        # fresh (a Tool Search resume that replaced session/load, a failed
        # load, or a provider switch). A ``resumed`` observation cannot
        # outrank it, or the turn takes the slim-resume path, drops the owed
        # replay, and tells the model its history was restored.
        _provider_has_history = False
        turn._provider_has_history = _provider_has_history
    elif not _provider_has_history:
        # An ACP provider exposes its native client; ``resumed`` is True only
        # after a successful session/load. ``is True`` keeps a mock's truthy
        # attribute from counting as a resume.
        if getattr(getattr(client, "client", None), "resumed", None) is True:
            _provider_has_history = True
            turn._provider_has_history = _provider_has_history


async def _turn_dispatch_gates(turn: _ChatTurn) -> _Flow | None:
    """Pass the dispatch gates from the session's first turn up to the stream's start."""
    from kiro_crew import turn_timing  # noqa: PLC0415 -- not at import

    _person_wait_over(turn, build=True)
    turn_timing.note_runtime(turn.client)
    # Every gate below reads synchronously; the stored conductor mode pause is read
    # (off the loop, once per data home) before any of them, so a turn right
    # after a restart is still held by a crew paused before it.
    from kiro_crew import crew_pause as _crew_pause

    await _crew_pause.ensure_loaded()
    injected: list[str]
    _attachments = turn._attachments
    _context_is_new = turn._context_is_new
    _crew_log_sid = turn._crew_log_sid
    _crew_log_step = turn._crew_log_step
    _crew_log_turn_no = turn._crew_log_turn_no
    _interrupted_turn_preamble = turn._interrupted_turn_preamble
    _is_refusal_retry_turn = turn._is_refusal_retry_turn
    _is_synthetic = turn._is_synthetic
    _jev_route_text = turn._jev_route_text
    _mirror_chan = turn._mirror_chan
    _mirror_thread = turn._mirror_thread
    _prompt_depth = turn._prompt_depth
    _provider_has_history = turn._provider_has_history
    _span_base_len = turn._span_base_len
    _span_probe = turn._span_probe
    _steer_possibly_delivered = turn._steer_possibly_delivered
    _stop_reason = turn._stop_reason
    _synthetic_recovery_turn = turn._synthetic_recovery_turn
    _slash_withholds_mirror = turn._slash_withholds_mirror
    _todo_recovery_carried = turn._todo_recovery_carried
    _todo_sync_rendered = turn._todo_sync_rendered
    _trusted_prompt_tail = turn._trusted_prompt_tail
    _turn_msg_boundary = turn._turn_msg_boundary
    _turn_provenance_restored = turn._turn_provenance_restored
    _user_msg_for_mirror = turn._user_msg_for_mirror
    _user_prepend_offset = turn._user_prepend_offset
    _user_span = turn._user_span
    agent_model = turn.agent_model
    client = turn.client
    full_message = turn.full_message
    is_new = turn.is_new
    is_slash = turn.is_slash
    message = turn.message
    monitor_completion = turn.monitor_completion
    prompt_expanded = turn.prompt_expanded
    provider_name = turn.provider_name
    regenerate_hint = turn.regenerate_hint
    session_key = turn.session_key
    slot = turn.slot
    slot_ctx_blocks = turn.slot_ctx_blocks
    slot_ctx_omitted = turn.slot_ctx_omitted
    slot_ctx_receipts = turn.slot_ctx_receipts
    slot_ctx_phase = turn.slot_ctx_phase
    state = turn.state
    turn_exit = turn.turn_exit
    user_typed_len = turn.user_typed_len
    user_typed_message = turn.user_typed_message
    # A turn the agent started sends no prompt: nothing below that writes one, or
    # tells another surface one was sent, runs for it. It reads a turn the session
    # already holds, so one whose session holds none (a prompt read it first, or
    # the claim cold-started a new process) ends here, before it opens.
    _sends_prompt = not turn._agent_started
    if not _sends_prompt and not _agent_turn_still_pending(client):
        return _Flow.END
    if is_new and _sends_prompt:
        spawn_injected = await _fire(turn, HOOK_EVENT_AGENT_SPAWN, session_key)
        # Defensive on the accessor, like ``turn_bracket.consume_reinjection``.
        remember = getattr(state.sessions, "remember_agent_spawn_context", None)
        if callable(remember):
            remember(session_key, spawn_injected)
        if turn._kas_observe and not turn.resumed:
            # An observe turn sends no prompt, so the session's next prompt sends the
            # kept output: a fresh session's on this mark, a resumed one's on the
            # re-injection its claim set (_turn_admit).
            state.sessions.mark_agent_spawn_context_owed(session_key)
        # The output goes with this prompt (a command goes bare), so a retry's rewind
        # that drops the prompt owes it to the re-send (_discard_unanswered_attempt).
        turn._agent_spawn_context_sent = bool(spawn_injected) and not (
            turn._kas_observe or is_slash
        )
    elif (
        _sends_prompt
        and _crew_fires_agent_spawn(client)
        and (
            turn._needs_reinjection
            or (
                not is_slash
                and not turn._kas_observe
                and state.sessions.agent_spawn_context_owed_pending(session_key) is True
            )
        )
    ):
        # kiro-cli runs the spec's hooks itself and sends the agentSpawn output
        # with every request. Where Crew fires the hook instead, the output lives
        # only in the history, which a compaction summarized away. Send the kept
        # output once more, on this first turn after it, unrun; on the first
        # prompt after a first claim that ran the hooks and sent nothing; and on
        # the re-send of a prompt that sent it and that a retry's rewind dropped.
        read_kept = getattr(state.sessions, "agent_spawn_context", None)
        kept = read_kept(session_key) if callable(read_kept) else ()
        spawn_injected = list(kept) if isinstance(kept, tuple) else []
        turn._agent_spawn_context_sent = True
    else:
        spawn_injected = []

    # A re-send of a prompt whose prompt hooks already ran for an earlier attempt
    # tells them so (``"replay": true``), so one person turn is not taken for two.
    # A runner continuation (``_synthetic_payload``) is not a re-send, and nor is
    # a requeue whose earlier attempt died before this fire (``_prompt_hooks_ran``).
    _resent = _synthetic_recovery_turn or any(e.get(PUT_BACK_KEY) for e in turn._queued_entries)
    _replays_prompt = _resent and not turn._synthetic_payload and _prompt_hooks_ran(turn)
    # An observe turn is not a prompt the person submitted (see _turn_build_prompt).
    if _sends_prompt and not turn._kas_observe:
        injected = await _fire(turn, HOOK_EVENT_USER_PROMPT_SUBMIT, message, replay=_replays_prompt)
        turn._prompt_hooks_fired = True
    else:
        injected = []
    # The hooks run for what the owner typed; what they print stays out of a session others read.
    all_injected = [] if turn._shared_session else spawn_injected + injected
    if all_injected:
        hook_ctx = "\n\n".join(all_injected)
        if turn._sender_tags:
            # A prompt hook can echo the message it was given.
            from kiro_crew.context_assembly.markers import neutralize_sender_tag

            hook_ctx = neutralize_sender_tag(hook_ctx)
        full_message = hook_context_block(hook_ctx) + full_message
        turn.full_message = full_message

    if regenerate_hint:
        full_message = f"[System: {regenerate_hint}]\n\n{full_message}"
        turn.full_message = full_message

    # Enforce every structural boundary once more at provider egress.
    # ContextBuilder owns its trusted tail; everything added here is a pure
    # PREPEND. Scrub that complete dashboard-only prefix in one off-loop
    # pass so history, hook output, and future prepend sources cannot forge
    # reply, request, critical-rules, or session-context authority.
    if _sends_prompt and not is_slash:
        full_message = await _scrub_dashboard_prefix(full_message, _trusted_prompt_tail)
        turn.full_message = full_message

    if _interrupted_turn_preamble:
        _restored_turn = _interrupted_turn_preamble
        if turn._sender_tags:
            # It replays the interrupted request as the person typed it.
            from kiro_crew.context_assembly.markers import neutralize_sender_tag

            _restored_turn = neutralize_sender_tag(_restored_turn)
        full_message = f"{_restored_turn}\n\n{full_message}"
        turn.full_message = full_message
    if _steer_possibly_delivered and not is_slash:
        # Model input only: dispatch, the mirror legs and the row read the
        # user's own text.
        full_message = STEER_POSSIBLY_DELIVERED_NOTE + full_message
        turn.full_message = full_message

    # Checklist resync. The pill's snapshot outlives the native conversation
    # that produced it (agent switch, failed session/load, poisoned discard,
    # /clear all cold-start a fresh one), and kiro-cli's todo_list state lives
    # in that conversation. Same gate as the transcript replay in _turn_build_prompt's
    # context build — a cold start the provider did not resume itself — because
    # that is exactly when the agent's own list is empty while the pill is not.
    #
    # On a warm turn the agent still holds its list, so it gets only the rows
    # the person ticked in the pill since its last snapshot (todo_sync_prompt),
    # which is how a click reaches a live agent instead of being reverted by
    # its next full snapshot. A harness that keeps its checklist itself gets
    # neither (see _checklist_resync), nor does a guest's session, which has no list.
    if _sends_prompt and not is_slash and not turn._kas_observe and not turn._guest_session:
        full_message, _todo_sync_rendered, _todo_recovery_carried = await _checklist_resync(
            slot,
            full_message,
            _context_is_new=_context_is_new,
            _provider_has_history=_provider_has_history,
            _todo_sync_rendered=_todo_sync_rendered,
            _todo_recovery_carried=_todo_recovery_carried,
            client=client,
        )
        turn._todo_recovery_carried = _todo_recovery_carried
        turn._todo_sync_rendered = _todo_sync_rendered
        turn.full_message = full_message

    # Slash commands use _kiro.dev/commands/execute for full native output;
    # regular messages use session/prompt.
    # The prompt was assembled on the model serving before this probe and the Jev
    # routing below, and either can move the session; its [ACTIVE MODEL] line is
    # restated after both, before the prompt is attributed. Only build_message's
    # own segments can carry the line.
    from kiro_crew.llm_helpers import ActiveModelLine
    from kiro_crew.prompt_segments import SegmentedPrompt, segments_of

    _assembled = getattr(turn, "_prompt_segments", ())
    _assembled_line = ActiveModelLine(SegmentedPrompt(_assembled), client) if _assembled else None

    # ── Model-fallback restore probe (agent.fallback_model) ──
    # A prior turn's throttle fallback is sticky for the session; at the
    # start of each GENUINE user turn try once to move back to the primary.
    # Quiet on success — recovery is the expected state (log only, no chat
    # card); a still-throttled primary keeps the fallback for this turn.
    # Two guards keep the probe off recovery turns: a mid-cycle fallback
    # replay arrives with a non-zero `_fallback_candidate_idx` (the walk
    # state resets only when the cycle lands or terminates), and a
    # post-token CONTINUE replay is a runner-authored continuation of an
    # interrupted turn — restoring there would swap the model mid-answer.
    # The first prompt after a model-access swap is that swap's own replay
    # (the user's message, or an owed completion requeued as a completion),
    # and its walk index is 0 because that swap is no chain walk: restoring
    # there would re-send it to the model that just refused the account.
    _model_access_unserved = _sends_prompt and slot._model_access_swap_unserved
    if _sends_prompt:
        slot._model_access_swap_unserved = False
    if (
        _sends_prompt
        and slot._active_fallback_model
        and slot._fallback_candidate_idx == 0
        and message not in _SYNTHETIC_RECOVERY_MSGS
        and not _model_access_unserved
    ):
        await _probe_fallback_restore_for_slot(slot, client)

    # ── Jev model routing (decisions/points/model_route.py) ──
    # For a slot the owner chose not to pin -- the owner picked "Auto (decision model)", or
    # the slot is on plain ``auto`` while the preview is on -- and only for a
    # NORMAL chat turn: `_crew_log_actor` is the turn's structural origin, so
    # cron deliveries, sub-agent turns, crew-relayed turns, app injections and
    # autonudge wakes are all excluded -- none has an owner watching the price
    # of the answer, and each already resolves its model through its own tier. A
    # runner-authored recovery continuation and a harness slash command are
    # excluded too: neither is a request whose difficulty is a question, and
    # re-routing mid-answer would swap the model under a turn already in
    # progress.
    # `_jev_route_armed` is in-memory; whether the PREVIEW is on is a keystone
    # read and is asked off the loop inside `_route_model_for_turn`, which is
    # also the refusal that keeps the shipped default free.
    # ``_directive_user_origin`` is deliberately NOT a condition, so a turn
    # delivered into this slot by its conductor (`session_send`, which queues
    # with `user_origin=False`) routes like one typed into the composer. The two
    # facts routing actually spends against are both the owner's and neither is
    # agent-writable: the keystone the preview reads, and the `decisions.
    # model_route` tier map that names every model a turn may land on. An agent
    # that can write its own slot's model cannot widen either, and the actor
    # check beside this still excludes every producer that declares itself.
    # The text sent is ``_jev_route_text``, not ``message``: Jev classifies the
    # difficulty of what the PERSON asked, and by here ``message`` carries every
    # prepend this turn made -- a cancelled-turn preamble, sub-agent failure text,
    # the drained app context. The mirror's own snapshot is taken after the first
    # two, so it is not the right source either: a preamble is prior transcript,
    # and prior transcript reaches this send only through the consented history
    # budget, whose shipped value is 0.
    # ``_synthetic_recovery_turn`` rides beside the text check for the reason its
    # _run_chat parameter comment gives and the two sibling guards apply: a runner
    # requeue of the USER'S OWN words is a recovery turn that fixed-text
    # membership cannot recognize, and re-routing it would re-answer a turn
    # already in progress on a model the owner is billed for twice.
    if (
        _jev_route_armed(slot)
        and turn._crew_log_actor == "user"
        and not _turn_provenance_restored
        and not _is_synthetic
        and not is_slash
        and not turn._kas_observe
        and message not in _SYNTHETIC_RECOVERY_MSGS
        and not _synthetic_recovery_turn
    ):
        # Two texts, kept apart on purpose: the person's own words are what the
        # tier is classified from, and ``full_message`` is what the turn SENDS, so
        # it is what the fit rule has to size.
        # A regenerate is the same request asked again, which is what
        # derived-tier escalation steps up on (``retried``); it changes
        # nothing while ``decisions.model_route_derive`` is off.
        await _route_model_for_turn(
            state,
            slot,
            client,
            _jev_route_text,
            session_key,
            prompt=full_message,
            retried=bool(regenerate_hint),
        )

    # The session's effort for this turn's kind: a Bot's thread runs a turn no
    # person sent at the background role effort. After the fallback restore and
    # the routing above, either of which can re-apply a stored level.
    await apply_turn_kind_effort(turn)

    if _assembled_line is not None:
        # Every step after build_message is a pure prepend, so the assembled
        # prompt is the sent tail, and the runner re-applies its segments.
        _restated = _assembled_line.restate_tail(full_message)
        if _restated is not None:
            full_message = _restated[0]
            turn.full_message = full_message
            _prompt_segments = segments_of(_restated[1])
            turn._prompt_segments = _prompt_segments

    # Attribute the FINAL prompt back to the blocks that produced it, after every
    # prefix from _turn_build_prompt's context build and this phase is applied. Classifying
    # the OUTPUT rather than counting at each of the ~30 append sites means the
    # breakdown cannot drift from what was actually sent, and an unrecognised
    # block surfaces as `unclassified` instead of being folded into a neighbour.
    ctx_len = len(full_message) - len(message)
    if ctx_len > 0:
        # Re-derive the user span against the FINAL prompt: everything added
        # after build_message is a pure prepend, so the whole shift is the
        # length delta. Accept it only when the shifted slice still holds the
        # same text — otherwise fall back to the reconstruction below.
        _span_arg: tuple[int, int] | None = None
        if len(_user_span) == 2 and _span_base_len >= 0:
            _shift = len(full_message) - _span_base_len
            _s, _e = _user_span[0] + _shift, _user_span[1] + _shift
            if 0 <= _s <= _e <= len(full_message) and full_message[_s:_e] == _span_probe:
                _span_arg = (_s, _e)
            else:
                logger.warning(
                    "context breakdown: user span did not survive post-assembly "
                    "prefixes (shift=%d); falling back to reconstruction",
                    _shift,
                )
        slot_ctx_blocks = split_blocks(
            full_message,
            user_chars=attributable_user_chars(user_typed_len, prompt_expanded=prompt_expanded),
            user_offset=_user_prepend_offset,
            user_span=_span_arg,
        )
        turn.slot_ctx_blocks = slot_ctx_blocks
        slot_ctx_phase = PHASE_SESSION_START if _context_is_new else PHASE_PER_TURN
        turn.slot_ctx_phase = slot_ctx_phase
        # Named rather than counted: naming only four blocks by hand
        # under-describes most of the bytes being reported.
        _named = ", ".join(
            label.replace("_", " ")
            for label, _ in sorted(slot_ctx_blocks.items(), key=lambda kv: -kv[1])
            if label != USER_LABEL
        )
        state.broadcast_ws(
            "activity_event",
            {
                "slot": slot.key,
                "kind": "context",
                "text": (
                    f"Injected {ctx_len:,} chars of context ({_named})"
                    if _named
                    else f"Injected {ctx_len:,} chars of context"
                ),
            },
        )

    state.broadcast_ws("chat_status", {"slot": slot.key, "status": "Thinking…"})
    state.broadcast_ws("activity_event", {"slot": slot.key, "kind": "status", "text": "Thinking…"})

    # ── Bidirectional sync: mirror user message to linked Slack thread ──
    # Resolving the link is deliberately NOT gated on syntheticness — only the
    # user ECHO below is runner-authored. A recovery continuation still owes its
    # ANSWER to the thread that asked: gating the whole setup leaves
    # `_mirror_thread` empty, the reply leg downstream silently no-ops, and the
    # question already sitting on Slack is never answered at all.
    # A DISCONNECTED thread stops here and nowhere else: `_mirror_thread` and
    # `_mirror_chan` stay empty, which is what silences the echo, the tool
    # stream, the assistant reply and the stream teardown together. Disconnect
    # is the user saying "not into this conversation", which applies to the
    # answer as much as to the echo — so it is one gate, not four. A turn the
    # agent started resolves it too: its reply is owed to the thread, and the
    # echo below skips it (``_prompt_typed_in_dashboard`` reads actor ``agent``).
    # A Slack reconnect clears the client for its window: a linked turn waits for
    # that attempt and mirrors through the client it publishes.
    if (
        not state.slack_client
        and not _slash_withholds_mirror
        and not slack_mirror_is_paused(state, session_key)
        and all(state.sessions.get_slack_link(session_key))
    ):
        await wait_for_slack_reconnect(state)
    # A thread an app linked (``ctx.slack.link_thread``) takes this turn only while a post
    # of the app's there would still pass: asked here, off the loop, for the session's
    # link and the slot's own, until a read after the asks finds each answered, with no
    # await from that read to the mirror read below; the approval prompt reads it too
    # (``recipient.app_link_verdicts``).
    turn._slack_link_verdicts = await app_link_verdicts(state, slot, session_key)
    if (
        state.slack_client
        and not _slash_withholds_mirror
        and not slack_mirror_is_paused(state, session_key)
    ):
        _mirror_thread, _mirror_chan = state.sessions.get_slack_link(session_key)
        turn._mirror_chan = _mirror_chan
        turn._mirror_thread = _mirror_thread
        if _mirror_thread and turn._slack_link_verdicts.get(
            (_mirror_thread, _mirror_chan or ""), True
        ):
            # Withheld here, it is withheld for every leg below, as a disconnect is.
            _mirror_thread, _mirror_chan = None, None
            turn._mirror_chan = _mirror_chan
            turn._mirror_thread = _mirror_thread
        _mirror_post_ts = code_channel_post_thread(_mirror_chan, _mirror_thread)
        turn._mirror_post_ts = _mirror_post_ts
        if _mirror_thread and _mirror_chan:

            def _owe_code_channel_turn_end() -> None:
                # Recorded before the start subscribers run, so a cancel that
                # lands inside them still gets its end in the session hand-back.
                turn._code_channel_turn = True

            try:
                turn._code_channel_turn = await notify_code_channel_turn_start(
                    _mirror_chan,
                    _mirror_thread,
                    session_key,
                    source="slack" if slot._turn_channel_origin else "dashboard",
                    on_bound=_owe_code_channel_turn_end,
                    # What the person asked, without this runner's prepends: a
                    # cancelled-turn preamble may quote an older prompt.
                    prompt=str(turn._jev_route_text or ""),
                )
            except Exception:
                logger.debug("code channel turn-start hooks failed", exc_info=True)
            try:
                # Only a prompt a person typed in the dashboard is quoted into
                # the thread (see `_prompt_typed_in_dashboard`): a patrol wake,
                # cron run, peer `session_send` or a message typed in Slack
                # itself is never echoed. The placeholder and answer still post.
                if _prompt_typed_in_dashboard(turn):
                    from kiro_crew.slack.format import (  # circular: slack.format -> dashboard.state -> chat
                        mirror_prompt_echo,
                    )

                    # The prompt is not only the operator's keystrokes (a
                    # session_send peer lands here too), and Slack parses
                    # <!channel> / <@U…> in `text`, so escape at this sink:
                    # links and channel refs stay live, a user mention is
                    # flattened so the echo never re-pings, and a broadcast
                    # or stray bracket is escaped. Redaction runs first.
                    await state.slack_client.post_message(
                        _mirror_chan,
                        mirror_prompt_echo(
                            _prepare_mirror_msg(await _mirror_echo_text(turn, _user_msg_for_mirror))
                        ),
                        _mirror_post_ts,
                    )
                # A separate placeholder, not the task stream's opening text:
                # a stream only appends, so a "Thinking…" written into it stays
                # above Slack's own "Thinking completed" plan header for good.
                # The stream opens on the first tool call instead, and the
                # placeholder is deleted then, before the answer is posted, or
                # at turn end, whichever comes first. A Bot's Heartbeat wake
                # (``_mirror_reply_only``) posts no placeholder: only its reply.
                if not turn._mirror_reply_only:
                    turn._mirror_thinking_ts = (
                        await state.slack_client.post_message(
                            _mirror_chan, _MIRROR_THINKING, _mirror_post_ts
                        )
                        or ""
                    )
            except Exception:
                logger.debug("Failed to mirror user message to Slack", exc_info=True)
            # The Slack leg is done: a cancel landing in the cross-surface leg
            # below must not have a requeue quote the question here twice.
            turn._mirror_echo_posted = True

    # Channel-neutral leg: mirror the user message to a linked non-Slack
    # proactive channel (e.g. Telegram) so the remote conversation reads
    # coherently (question then reply), matching the Slack echo above.
    if not _slash_withholds_mirror and _prompt_typed_in_dashboard(turn):
        _echo = await _mirror_echo_text(turn, _user_msg_for_mirror)
        await _deliver_cross_surface_user_message(state, session_key, _echo)
    # Past this point every echo this turn owes has been made (or the surfaces it
    # would go to were unlinked), so a recovery requeue of it owes none.
    turn._mirror_echo_posted = True

    _stop_reason = ""
    turn._stop_reason = _stop_reason
    # Class of the turn's completion (acp.types.classify_stop_reason); the
    # absent-reason default is `succeeded`, refined on EVENT_COMPLETE.
    _stop_class = classify_stop_reason("")
    turn._stop_class = _stop_class
    # Cleared at turn START so post-turn consumers never read the PREVIOUS
    # turn's value: a turn that dies before EVENT_COMPLETE (ACP crash, auth
    # expiry, transport drop) never reaches the assignment in _on_complete (turn_stats), and a
    # stale "end_turn" from the last successful turn would make the failed
    # turn look cleanly finished (e.g. to the session-summary gate).
    slot._last_stop_reason = ""
    # Tool-stall metadata forwarded by the ACP watchdog on its terminal
    # event (title / redacted command / evidence) — feeds the dedicated
    # tool-stall recovery nudge in _turn_stop_recovery (stop_recovery).
    _stall_tool_title = ""
    turn._stall_tool_title = _stall_tool_title
    _stall_command = ""
    turn._stall_command = _stall_command
    _stall_evidence = ""
    turn._stall_evidence = _stall_evidence
    _stall_status: StructuredStatus | None = None
    turn._stall_status = _stall_status
    # Structured refusal forwarded on the terminal (``AcpEvent.refusal``).
    # ``None`` unless the turn ended in a model-side refusal; read by the refusal card of
    # _turn_settle_answer (segment_flush), which renders the same shape for every harness.
    _turn_refusal: RefusalInfo | None = None
    turn._turn_refusal = _turn_refusal

    # ── Per-turn stats (elapsed / credits) ──
    # The turn's wall clock keeps the start ``_turn_open`` set when the message
    # reached the runner: it must not restart here, after the session claim and
    # the prompt build, or the footer leaves out a cold start's engine and MCP
    # start the person sat through. kiro (acp) leaves TurnUsage.duration_ms
    # at 0, so elapsed is measured from that start; claude_code's API-reported
    # duration_ms is preferred when present. Captured at EVENT_COMPLETE and
    # attached to the final assistant message via _attach_turn_stats so the
    # dashboard shows the same end-of-turn stats kiro-cli prints natively.
    # _turn_msg_boundary scopes the attach to THIS turn's messages so an
    # error-only turn can't overwrite the previous turn's stats.
    _turn_elapsed_ms = 0
    turn._turn_elapsed_ms = _turn_elapsed_ms
    _turn_credits = 0.0
    turn._turn_credits = _turn_credits
    _turn_cost_usd = 0.0
    turn._turn_cost_usd = _turn_cost_usd
    _turn_model = ""
    turn._turn_model = _turn_model
    # Set at EVENT_COMPLETE when the turn rebuilt the prompt cache (``cache_rewrite``).
    turn._turn_cache_rewrite = False
    turn._turn_cache_likely = False
    # None = not captured yet (read live); "" = captured, harness reported none.
    turn._turn_reasoning_effort = None
    # Set once EVENT_COMPLETE has filled the four figures above.
    _turn_stats_captured = False
    turn._turn_stats_captured = _turn_stats_captured
    _turn_msg_boundary = len(slot.messages)
    turn._turn_msg_boundary = _turn_msg_boundary
    _turn_boundary_set = True
    turn._turn_boundary_set = _turn_boundary_set
    _turn_start_mid = row_mid(slot.messages[-1]) if slot.messages else ""
    turn._turn_start_mid = _turn_start_mid
    # The crew log ordinal is the ABSOLUTE durable position, not the window
    # length. `slot.messages` is front-trimmed at `_MAX_SLOT_MESSAGES`, so past
    # that cap its length stops growing and every later turn drew the SAME
    # ordinal -- the emitter then read distinct turns as retries of one and
    # incremented `attempt`, quietly merging a long session's whole tail into
    # one turn. `_disk_older_durable_count` is a position base with no disk
    # contract: it counts the entire evicted slice, including rows that never
    # reached disk, precisely so a later absolute position cannot shift down.
    # It is restored with the slot, so the ordinal also survives a resume, which
    # a per-process counter would not.
    #
    # `_turn_msg_boundary` stays the WINDOW index above: it slices this turn's
    # messages for the stats attach, which is a different question from which
    # turn this is. The two were already decoupled once, for the stats bug.
    #
    # Rewind keeps its retry semantics for free: it truncates the window before
    # dispatching, so _turn_admit's hoisted expression returns the ordinal of
    # the turn being re-run and the emitter's `attempt` increments. Regenerate
    # keeps the previous reply live until its turn ends, so the ordinal is
    # computed without it (``rows_before_regenerate_target``) to the same effect.
    # `durable_row_count` is the SHARED counting rule every site that sets or
    # advances that base uses, so the ordinal cannot disagree with the base
    # about which rows are durable. It is resolved ONCE, in _turn_admit above its
    # @prompt expansion gate (see the hoist there), and reused here because the
    # accepted path may append one or more durable rows between the two points (the
    # @prompt chip and the $skill load row); recomputing here could therefore
    # read a different value, so the single pre-expansion ordinal is shared on
    # purpose.

    # Append-only the session's log: the body the gateway accepted. This names
    # ``_crew_log_turn_no``, the one ordinal every entry of this turn uses, and
    # is written BEFORE the dispatch gates below -- so even a refused turn still
    # shows what was asked, which is exactly the turn a reader most needs
    # explained. The two facts DERIVED from this request (``request/configured``
    # and ``context/composed``) are NOT written here: they are emitted past the
    # gates (see the block below where ``on_request_configured`` /
    # ``on_context_composed`` are called), because a refused dispatch assembled a
    # prompt nothing ever saw and must not publish a composition for it.
    if _sends_prompt:
        crew_log_emit.on_message_received(
            _crew_log_sid,
            _crew_log_turn_no,
            role="user",
            text=user_typed_message,
            source=telemetry_channel_of(session_key),
            attachments=_attachments,
        )
    # Lease-dispatch race gate: this session's semaphore lease was taken
    # by get_or_create in _turn_admit, but the provider turn only opens on
    # the first iteration of _run_chat's stream loop. If a gateway restart / Make-Live
    # cutover moved the SessionManager into the closing state during the
    # async prep between, dispatching now would open a turn ABSENT from the
    # shutdown drain snapshot → killed mid-turn with its native lock held
    # (empty-response bug). Re-check SYNCHRONOUSLY here — no await between
    # this check and _run_chat's async-for — so the _closing read and the stream's
    # turn registration (AcpClient.stream_events clears _turn_done before its
    # first await) are one atomic span, strictly ordered w.r.t. close_all's
    # _closing set. Abort (lease released by _turn_release_session in
    # chat_turn/session_reset.py, from _run_chat's finally) if closing.
    try:
        if monitor_completion is not None:
            if not await monitor_completion.authorize():
                crew_log_emit.on_turn_refused(
                    _crew_log_sid,
                    _crew_log_turn_no,
                    "not_authorized",
                    turn._crew_log_actor,
                    depth=_prompt_depth,
                )
                return _Flow.END
        state.sessions.begin_turn(session_key)
    except SessionClosingError:
        logger.info("Aborting dispatch for %s — gateway is shutting down", session_key)
        crew_log_emit.on_turn_refused(
            _crew_log_sid,
            _crew_log_turn_no,
            "gateway_closing",
            turn._crew_log_actor,
            depth=_prompt_depth,
        )
        return _Flow.END
    # Stop-before-dispatch gate: a Stop pressed during the turn's async prep
    # (session cold start, context build) finds no session to cancel —
    # SessionManager.stop_turn answers "idle" and the stop card resolves —
    # so nothing downstream would ever honor it and the turn would open and
    # stream to completion behind a card that says stopped. The
    # point-in-time _stop_state is useless here (the idle resolution has
    # already snapped it back), so read the live Stop signal, which compares
    # the monotonic stop generations (slot-scoped and session-scoped, so a
    # stop issued on a linked channel surface counts) against their
    # turn-entry snapshots — the same durable signal the stop-hook
    # suppression uses. Synchronous, beside the begin_turn gate, so no await
    # separates the read from the stream's turn registration.
    if _stop_pressed(turn) and turn._agent_started:
        # The agent's cycle is already running natively, and only its open
        # stream gives the cancel a turn to stop, so this turn opens it and
        # sends the cancel at its first event instead of ending here.
        logger.info(
            "Stop was pressed while the agent-started turn for %s was being "
            "prepared; cancelling it once its stream is open",
            session_key,
        )
        turn._agent_cancel_owed = True
    elif _stop_pressed(turn):
        logger.info(
            "Aborting dispatch for %s — Stop was pressed while the turn "
            "was still being prepared (no session existed to cancel yet)",
            session_key,
        )
        crew_log_emit.on_turn_refused(
            _crew_log_sid,
            _crew_log_turn_no,
            "stopped_before_dispatch",
            turn._crew_log_actor,
            depth=_prompt_depth,
        )
        return _Flow.END
    # Conductor mode "Pause all" holds this session: whichever path reached here (a
    # linked thread, Regenerate, Rewind, Edit & Resend, an API send), no turn
    # starts until Resume all or the session's own Continue lifts the hold, both
    # of which lift it before they dispatch. Read synchronously, beside the stop
    # gate; only the refusal path awaits (it records the turn as owed).
    from kiro_crew import crew_pause

    if (
        turn._agent_started
        and slot._turn_kas_wake_sid
        and (crew_pause.holds_slot(slot) or crew_pause.resume_in_flight(slot.key))
    ):
        # A Bot's job wake while the Bot is paused or its Resume runs: the engine
        # already runs it, so its stream opens only to cancel it, as a Stop pressed
        # while it was prepared does. Nothing continues it; the job's record stays.
        logger.info("Cancelling the job wake for %s: its Bot is paused", session_key)
        turn._agent_cancel_owed = True
    elif crew_pause.holds_slot(slot):
        logger.info("Aborting dispatch for %s: its conductor mode crew is paused", session_key)
        # Its prompt is already in the transcript: Resume all must continue it,
        # whatever the pause's own Stop of this session answered.
        owner = turn._directive_owner_origin is True
        void = not owner and crew_pause.voids_turn(slot.key)
        try:
            owed = await asyncio.to_thread(
                crew_pause.owe_turn, slot.key, asked=not turn._agent_started, owner=owner
            )
        except Exception:
            owed = True  # end it, as the hold says; Continue still reaches it
            logger.warning("crew pause: could not record the turn owed to %s", slot.key)
        ends = void or owed or crew_pause.holds_slot(slot) or _stop_pressed(turn)
        if ends and not void:
            # Also a turn that got here after Resume all read what the pause stopped.
            from kiro_crew.dashboard import pause_cut_note

            pause_cut_note.mark(slot)
        if ends and turn._agent_started:
            # The engine already runs it (the end of a job, one that the pause stopped
            # included), so ending it here would let it work through the pause: its
            # stream opens only to cancel it, as for a Bot's wake above.
            turn._agent_cancel_owed = True
        elif ends:
            crew_log_emit.on_turn_refused(
                _crew_log_sid,
                _crew_log_turn_no,
                "crew_paused",
                turn._crew_log_actor,
                depth=_prompt_depth,
            )
            return _Flow.END
        else:
            # Resume all lifted the hold before the obligation was written, so
            # nothing would continue this turn: it runs now instead of ending.
            logger.info("crew pause: lifted while %s waited at dispatch; running it", session_key)
    # The consume-seam supersession check ran at turn ENTRY, but the whole
    # preparation path (session acquisition, prompt assembly) is awaited
    # between there and this point. A correction the user queued during
    # that window must win over the refusal replay — a stale replay
    # dispatching first could run destructive tools the correction
    # cancelled. Synchronous, beside the stop gate, before the stream
    # registers the turn. Stops are already covered by _stop_pressed above.
    if _is_refusal_retry_turn and (
        bool(person_pending_steers(slot)) or _has_user_queued_followup(slot)
    ):
        replays_of(slot).disarm(ReplayFamily.CONTENT_FILTER)
        slot.append(
            "notice",
            cancel_notice(ReplayFamily.CONTENT_FILTER, ReplayRevocation(superseded=True)),
            "msg msg-info",
            meta=cancel_notice_meta(ReplayFamily.CONTENT_FILTER, ReplayRevocation(superseded=True)),
        )
        logger.info(
            "Aborting refusal replay for %s — a correction was queued while "
            "the turn was being prepared",
            session_key,
        )
        crew_log_emit.on_turn_refused(
            _crew_log_sid,
            _crew_log_turn_no,
            "replay_superseded_before_dispatch",
            turn._crew_log_actor,
            depth=_prompt_depth,
        )
        # This phase runs inside _run_chat's try: its finally's tail runs the newer message.
        return _Flow.END
    if ReplayFamily.NO_REPLY in turn._replay:
        # Its record is still armed (``consume_keeps_record``), so the same re-check covers
        # the preparation. Accepted here, its prompt goes out and its budget is spent.
        _no_reply = frozenset({ReplayFamily.NO_REPLY})
        if await _replay_vetoed_at_consume(state, slot, _no_reply, "before_allowances"):
            crew_log_emit.on_turn_refused(
                _crew_log_sid,
                _crew_log_turn_no,
                "replay_superseded_before_dispatch",
                turn._crew_log_actor,
                depth=_prompt_depth,
            )
            return _Flow.END
        replays_of(slot).disarm(ReplayFamily.NO_REPLY)
    if monitor_completion is not None:
        monitor_completion.mark_accepted()
    # Append-only the session's log (flag-gated, fail-soft). Emitted HERE, after
    # every gate above has passed, because ``turn/started`` asserts that the
    # turn RAN: a start written before authorization leaves an orphan for each
    # refusal, and the interrupted-turn repair would later close it as though
    # the turn had died mid-flight. Each refusing gate records its own
    # ``turn/refused`` instead, so a refused turn is still visible and still
    # says which gate refused it. This adds no suspension point between the
    # stop-generation read above and the turn registration in _run_chat's stream loop --
    # the emitter hands the write to its own thread and returns -- so the
    # atomic span those two gates rely on is unchanged.
    #
    # The two request facts are emitted HERE for the same reason, and not where the
    # prompt is assembled in _turn_build_prompt's context build. ``context/composed`` states
    # what the gateway PUT IN FRONT OF THE MODEL, so a refused dispatch must not write one: the
    # prompt was built, but nothing ever saw it. Written before the gates, every
    # refusal left a composition the ``usage`` fold published as a per-turn row, and
    # the Context chart drew a bar for a turn that never ran -- with no way to
    # retract it, since ``USAGE_TYPES`` carries no ``turn/refused``. _turn_admit's
    # expansion gate already states this contract for itself ("the contract on a
    # refusal is the accepted input plus the refusal, not facts derived from a
    # request that was never assembled"); these two writes now honour it at the
    # later gates too. The previous guard was the completion-gated row store, which
    # only ever wrote a composition for a turn that finished.
    #
    # ``request/configured`` stays immediately ahead of ``context/composed``: the
    # fold reads the configured window from it to stamp each composition row, so the
    # order between these two is load-bearing even though their order against
    # ``turn/started`` is not. Neither adds a suspension point, for the reason above.
    crew_log_emit.on_request_configured(
        _crew_log_sid,
        _crew_log_turn_no,
        model=_crew_log_model(slot, slot.model or agent_model),
        provider=provider_name,
        context_window=read_context_tokens(client)[1],
    )
    crew_log_emit.on_context_composed(
        _crew_log_sid,
        _crew_log_turn_no,
        blocks=slot_ctx_blocks,
        phase=slot_ctx_phase,
        omitted=slot_ctx_omitted,
    )
    # Memory and lesson use, for the same reason: only an admitted turn's
    # composition reached the model. An in-memory add; never raises.
    record_context_composition(slot_ctx_blocks, slot_ctx_receipts)
    # The approval mode this turn runs under, counted here for the same reason: a
    # refused dispatch ran under none. Memory reads and an in-memory add; never raises.
    record_approval_mode_turn(_turn_approval_mode(turn))
    # Which lessons this composition carried, for the same reason the composition
    # is written here: only an ADMITTED turn put them in front of the model. The
    # write goes to a worker thread, so this adds no suspension point either.
    if slot_ctx_receipts and injection_receipts.records_session(getattr(slot, "memory_mode", "")):
        injection_receipts.schedule_write(
            injection_receipts.build_line(
                slot_ctx_receipts,
                session_key=session_key,
                turn_index=_crew_log_turn_no,
                user_msg_id=injection_receipts.user_row_mid(turn._current_replay_message),
                model=_crew_log_model(slot, slot.model or agent_model),
                agent=getattr(slot, "agent", "") or "",
                phase=slot_ctx_phase,
                store=str(turn.memory_store or ""),
            )
        )
        if slot_ctx_phase == PHASE_SESSION_START:
            # The owner's memory graph flashes what the session started with; sync
            # and non-raising, so no suspension point either.
            from kiro_crew import memory_graph_activity

            memory_graph_activity.announce(
                turn.state,
                str(turn.memory_store or ""),
                memory_graph_activity.SESSION_START,
                [
                    key
                    for kind in (injection_receipts.LESSONS, injection_receipts.FINDINGS)
                    for key in (slot_ctx_receipts.get(kind) or {}).get("ids") or ()
                ],
            )
    # The memories the composition used, for the same reason; keep drops them for
    # an incognito or temporary session. An in-memory add; never raises.
    memory_usage.keep(turn.slot_ctx_uses, getattr(slot, "memory_mode", ""))
    turn.slot_ctx_uses = {}
    # Refusal retries, synthetic recovery and replay turns re-run a turn already
    # started.
    _rerun = _is_refusal_retry_turn or turn._synthetic_recovery_turn or bool(turn._replay)
    # A depth-0 turn that is not a re-run: the only kind counted below.
    _new_turn = _prompt_depth == 0 and not _rerun
    # A person's message: a new turn a human sent from a dashboard or channel
    # opener. ``_directive_user_origin`` alone is not enough: it is a flag a
    # dispatcher passes, so the turn's structural actor must also be ``user`` (as
    # the attended-turn checks above require), whoever set the flag.
    # And a late approval passed on (``_approval_opener``) is no new message.
    _persons_message = (
        _new_turn
        and turn._directive_user_origin is True
        and turn._crew_log_actor == "user"
        and not turn._approval_opener
    )
    if not turn._agent_cancel_owed:
        # A stopped agent-started turn opens only to send its cancel: not a turn.
        from kiro_crew import worker_ended

        if not _rerun or turn._synthetic_recovery_turn:
            worker_ended.forget(slot.key)  # A Continue counts: the worker runs again.
        if not _rerun:
            from kiro_crew.dashboard import mate_thread_wakes

            # The thread is active again, a saved prompt's depth-1 turn included,
            # so a Stop's hold ends: this turn's end delivers what was held.
            mate_thread_wakes.release_stop_hold(turn.state, slot.key)
            from kiro_crew.dashboard import stop_report_hold

            # The sub-agent reports a Stop held follow this turn, as above. A /clear
            # is not handed them: its confirmed clear drops them (``_run_chat``).
            if not turn._this_turn_is_clear:
                stop_report_hold.release(turn.state, slot)
        if _persons_message:
            from kiro_crew.dashboard import browser_continue, terminal_run_wake

            # A turn the gateway or an agent started leaves this hold in place.
            terminal_run_wake.release(turn.state, slot)
            browser_continue.forget(slot.key)  # their message is the turn
            # A person's message starts a new run, timed from this turn's own
            # start, so work an earlier run waited on that then ended with no turn
            # (a loop switched off, a failed activity probe, a cancelled child)
            # leaves no stamp this run is measured from. Every other turn
            # continues the open run, or starts one (the ``task`` setter).
            started, started_wall = slot._task_started_at, slot._task_started_wall
            if started is None or started_wall is None:
                started, started_wall = _run_clock.now(), _run_clock.wall_now()
            restamped = started_wall != slot._run_started_wall
            slot.stamp_run_start(started, started_wall)
            if restamped:
                # The row went out before this restamp, with no stamp or an older one.
                turn.state.push_slots_update()
        slot._turns_started += 1
    crew_log_emit.on_turn_started(
        _crew_log_sid,
        _crew_log_turn_no,
        turn._crew_log_actor,
        depth=_prompt_depth,
    )
    # Milestones count a person's message (above) in a persistent session, never a
    # restricted one. The write runs off-loop and never raises, adding no
    # suspension point here.
    from kiro_crew.dashboard.handlers._shared import is_restricted_session_key

    if _persons_message and not is_restricted_session_key(turn.state, session_key):
        record_user_turn(
            mate_thread=(
                getattr(slot, "mode", "") == DM_SLOT_MODE
                and getattr(slot, "agent", "") == ASSISTANT_MEMBER_NAME
            ),
            crew_mode=bool(getattr(slot, "crew_mode_agent", "")),
        )
    # From here the turn owes a closer, and _turn_close_crew_log
    # (chat_turn/crew_log_attribution.py), from _run_chat's finally, is what pays it: a
    # `turn/started` left open in the file is read as a turn whose writer died,
    # which this process being alive contradicts.
    _crew_log_turn_open = True
    turn._crew_log_turn_open = _crew_log_turn_open
    # And the cycle has a provider-backed reply to title and summarize.
    turn_exit.reached_provider = True
    turn_exit.turn_no = _crew_log_turn_no
    # The Crew API's ``chat.turn.started``, for the turn ``chat.turn.completed``
    # will end: queued in order, written off the loop, no suspension point. Imported
    # here: this function runs on ``chat_runner``'s globals.
    from kiro_crew.dashboard import (
        crew_api_app_chats,
        crew_api_chat_list_events,
        crew_api_chat_stream,
    )

    # The live turn stream's record first, so a reader told of the start finds it.
    crew_api_chat_stream.open_turn(
        turn.state,
        slot,
        _crew_log_turn_no,
        _turn_start_mid or "",
        crew_api_chat_stream.sent_ids(turn),
        getattr(slot, "_active_turn_session_key", ""),
        crew_api_app_chats.turn_starter(turn),
    )
    crew_api_chat_list_events.publish_turn_started(turn.state, slot, _crew_log_turn_no)
    # The chat goes on, so the bell's note that it had stopped waits for nothing.
    from kiro_crew.dashboard.inbox_settle import settle_stopped_chat

    settle_stopped_chat(turn.state, slot.key)
    # And the chat's own stream's ``turn.started``, when a caller opened it.
    from kiro_crew.dashboard import crew_api_chat_events

    crew_api_chat_events.turn_started(turn.state, slot, _crew_log_turn_no)
    # The turn's first model call, opened only once the turn is AUTHORIZED and
    # immediately before the stream. Written any earlier, every refused
    # dispatch would leave a step/started for a model call that never ran and
    # never completes -- the same reason turn/started waits for the gates -- and
    # the step's duration would include the time the gates took.
    _crew_log_step = crew_log_emit.on_step_started(_crew_log_sid, _crew_log_turn_no)
    turn._crew_log_step = _crew_log_step
    _crew_log_step_t0 = time.monotonic()
    turn._crew_log_step_t0 = _crew_log_step_t0
    return None
