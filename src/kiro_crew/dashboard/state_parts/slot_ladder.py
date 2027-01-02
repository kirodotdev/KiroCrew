"""Per-slot bookkeeping the chat runner keeps between turns.

Recovery-ladder budgets and their exhaustion latches, the model-fallback walk,
steer delivery and its audience fences, subagent synthesis and the wait tool.
The chat runner reads and writes these; this module declares their defaults.

Instance fields of ``_ChatSlot`` this module reads and writes:

Writes: ``_acp_pipe_death_retries``, ``_active_fallback_model``, ``_batch_rejected``,
``_asked_words``, ``_typed_for_check``, ``_batch_rejected_cause``, ``_carried_ttft_clock``, ``_compact_command_turn``,
``_compaction_continue_retries``,
``_compaction_fail_cooldown_until``, ``_compaction_fail_streak``,
``_compaction_failed_retries``, ``_empty_episode_productive``, ``_empty_episode_refused``,
``_empty_response_retries``, ``_end_wait_by``, ``_end_wait_request``,
``_fallback_candidate_idx``, ``_fallback_client_pick_epoch``, ``_fallback_pick_gen``,
``_fallback_primary_model``, ``_fallback_slot_model``, ``_fallback_walk_refused``,
``_fallback_walked``,
``_infra_retries``, ``_last_turn_model_refused_loop_gen``,
``_last_turn_model_refused_loop_id``, ``_last_turn_structural_terminal``,
``_last_turn_structural_terminal_loop_gen``, ``_last_turn_structural_terminal_loop_id``,
``_model_access_fallback_used``, ``_model_access_swap_unserved``, ``_native_subagent_output``,
``_native_subagent_tracker``, ``_notice_segment_cut``, ``_pending_steers``, ``_pending_subagent_failures``,
``_pending_synthesis``, ``_poisoned_reset_used``, ``_posttoken_retry_used``,
``_prestream_exhausted_cycles``, ``_prev_turn_ctx_session``, ``_prev_turn_ctx_used``, ``_prev_turn_ended_at``, ``_promise_only_retries``, ``_prompt_busy_retries``,
``_refusal_client_pick_epoch``, ``_refusal_fallback_attempted``,
``_refusal_fallback_candidate``, ``_refusal_fallback_primary``,
``_refusal_fallback_session_key``, ``_refusal_pick_gen``, ``_retry_wait_until``, ``_reports_held``, ``_held_reports``,
``_person_stops``,
``_answers_kept``, ``_answers_saving``, ``_deferred_flush_dirty``, ``_deferred_flush_task``, ``_deferred_steer_delivered``, ``_deferred_steer_injected``,
``_deferred_steer_ended_gen``, ``_deferred_steer_receipts``, ``_deferred_steers``,
``_session_not_found_retry_used``, ``_stale_recovery_exhausted_emitted``,
``_stale_recovery_retries``, ``_steer_act_now``, ``_steer_admissions``,
``_steer_attachment_meta``, ``_steer_audience_fence_holders``,
``_steer_audience_fences``, ``_steer_automation``, ``_steer_channel_origin``,
``_steer_clear``, ``_steer_confirmed``,
``_steer_decision_strips``, ``_steer_delivery_ids``, ``_steer_owner_origin``,
``_steer_possibly_delivered``,
``_steer_retract``, ``_steer_rpc_in_flight``, ``_steer_segment_cut``, ``_steer_send_ids``,
``_steer_teammate_origin``,
``_steer_user_origin``, ``_subagent_deliveries_inflight``,
``_subagents_inline_collected``, ``_synthesis_armers``,
``_synthesis_completion_turns``, ``_synthesis_final_turn_ran``, ``_synthesis_inflight``,
``_synthesis_recheck``, ``_synthesis_rechecks``,
``_tool_stall_exhausted_emitted``, ``_tool_stall_retries``, ``_transient_5xx_retries``,
``_transient_ladder_paced``, ``_transient_ladder_started``, ``_turn_agent_started``,
``_turn_channel_narrowed``,
``_turn_channel_origin``, ``_turn_out_of_memory``, ``_turn_owner_sent``, ``_turn_retries``,
``_turn_row``, ``_turn_run_from_channel``, ``_turn_steered``, ``_turn_teammate_sent``,
``_turn_teammate_who``, ``_turn_contributors``, ``_row_senders``, ``_turn_steer_holds``,
``_turn_pre_steer``,
``_turn_user_sent``, ``_turn_person_asked``, ``_run_automation_started``, ``_turn_wrote_text``,
``_wait_contested``, ``_wait_last_ping``,
``_wait_queue_seen``, ``_wait_state``, ``_wait_steer_baseline``, ``replays``.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from kiro_crew.dashboard.recovery_replays import RecoveryReplays

if TYPE_CHECKING:
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot


@contextmanager
def retry_wait(slot: _ChatSlot, secs: float) -> Iterator[None]:
    """Mark *slot* as waiting *secs* for a scheduled retry, for the enclosed wait."""
    slot._retry_wait_until = time.monotonic() + max(0.0, secs)
    try:
        yield
    finally:
        # A wait cut short (a Stop) ends now, not at its planned time.
        slot._retry_wait_until = min(slot._retry_wait_until, time.monotonic())


def init_ladder_fields(self: _ChatSlot) -> None:
    """Set this module's slot fields to their defaults (``_ChatSlot.__init__``)."""
    self._pending_subagent_failures = []
    # Armed by gateway when the LAST sub-agent of a fan-out
    # completes; consumed once by chat_runner's drain/idle branch to fire a
    # single post-fan-out synthesis turn. Cleared if a user message drains
    # first (user takes over).
    self._pending_synthesis = False
    # The sub-agent ids whose completions armed the current _pending_synthesis.
    # An inline-collected skip removes only its own id and disarms once none
    # is left, so a result the blocking spawn tool returned cannot cancel a
    # synthesis an unrelated background child armed.
    self._synthesis_armers = set()
    # True while chat_runner owns the one readiness-wait/synthesis task.
    # Kept separate from _pending_synthesis so readiness loss does not
    # consume the one-shot request or permit duplicate waiters.
    self._synthesis_inflight = False
    # The fire gate's outage re-check (chat_runner._arm_synthesis_recheck):
    # its pending timer, cancelled by begin_close, and how many it ran.
    self._synthesis_recheck = None
    self._synthesis_rechecks = 0
    # Sub-agent completion turns handed to this slot: one per completion
    # the gateway queues or launches (a wave digest is one). Zeroed when
    # the synthesis runs or is dropped, and when a user message drained at
    # a turn's end disarms it after the fire gate answered clear
    # (`_hand_off_queue` reads; the drain itself does not); other disarms
    # keep the count. Exactly 1 means one turn already reported every
    # result, so the turn-end fire gate drops the arm instead of running a
    # synthesis that restates it.
    self._synthesis_completion_turns = 0
    # The newest turn took the batch's last result and ended on visible reply
    # text (set by `_turn_record_outcome`, read by the same fire gate).
    self._synthesis_final_turn_ran = False
    # Race guard: number of sub-agent completion deliveries
    # currently in flight for this slot (incremented in subagent_wiring._subagent_done
    # from entry until the completion is queued/launched). The synthesis
    # fire-gate requires this to be 0 so a concurrently-finishing sibling
    # can't let an earlier turn fire synthesis before its result lands.
    self._subagent_deliveries_inflight = 0
    # A person's Stop holds the tab's sub-agent reports until its next turn
    # (``dashboard/stop_report_hold.py``).
    self._reports_held = False
    self._held_reports = []
    # How many Stops of a person this Bot thread has had, the ones that found it held
    # too: a restart's own Stop is told from a later one by it (``crew_api_owner_bot_restart``).
    self._person_stops = 0
    # IDs of sub-agents whose results were already delivered inline via the
    # blocking spawn_sub_agents MCP tool.  _subagent_done skips injection
    # for these to prevent a duplicate turn that clobbers [OPTIONS:] buttons.
    self._subagents_inline_collected = set()
    self._prompt_busy_retries = 0
    self._acp_pipe_death_retries = 0
    # Auto-recovery of a genuinely-wedged (stale) turn: bumped when the ACP
    # layer signals STOP_REASON_STALE_RECOVER; bounded (3) so a permanently
    # broken session surfaces "start a new chat" instead of looping. Reset on
    # a completed turn (alongside the other retry budgets).
    self._stale_recovery_retries = 0
    # Tool-stall recovery: bumped when the ACP layer ends a turn with
    # STOP_REASON_TOOL_STALL. A SEPARATE budget from pipe-death (the legacy
    # path charged stalls against _acp_pipe_death_retries and re-queued the
    # original message verbatim — one false positive burned the whole
    # session budget). Bounded (3); reset on a completed turn.
    self._tool_stall_retries = 0
    # Telemetry dedup for the exhausted outcome: set when outcome=exhausted
    # is emitted for the corresponding budget, cleared when the budget
    # resets on a completed turn. Keeps a repeatedly-stalling wedged slot
    # from re-emitting "exhausted" every stall, and keeps a later ok turn
    # from mis-emitting "recovered" for an already-exhausted cycle —
    # WITHOUT mutating the budget itself (a wedged slot stays terminal
    # until a turn actually completes; it never re-enters a fresh
    # recovery cycle just because the metric fired).
    self._stale_recovery_exhausted_emitted = False
    self._tool_stall_exhausted_emitted = False
    # Transient backend 5xx (InternalServerError / DispatchFailure /
    # ConnectionReset) retries on the interactive stream path. Distinct
    # budget from prompt-busy / pipe-death; reset on a completed turn.
    self._transient_5xx_retries = 0
    # The turn a crash cut, as a Resume's prompt carries it, until such a prompt lands
    # (``cut_turn``). In memory only: a restarted gateway builds it again.
    self._owed_cut_turn = ("", "")
    # time.monotonic() at the current transient ladder's first retry, the
    # start of the network-drop recovery window. Re-stamped whenever the
    # ladder starts from zero, so it needs no reset of its own.
    self._transient_ladder_started = 0.0
    # True once the request limit gate paced a retry of the current ladder (a
    # Kiro per-user throttle). Only such a ladder's re-send has a wait expiry at
    # the gate. Set again whenever the ladder starts from zero, as above.
    self._transient_ladder_paced = False
    # time.monotonic() when the latest scheduled retry wait ends (``retry_wait``),
    # read by session health so that a wait is not counted as a stall.
    self._retry_wait_until = 0.0
    # Re-sends of the current user turn after a pre-output transient error,
    # by mechanism (``throttle`` / ``transient_5xx``). A plain count, not a
    # budget: _transient_5xx_retries is rewound by a fallback swap, this is
    # not. Read by the landed turn's footer stats and recovery telemetry;
    # emptied when a top-level turn that is not a recovery starts.
    self._turn_retries = {}
    # L1 gateway-capacity retries: how many times THIS cycle waited out an
    # infrastructure refusal of a tool call (the ladder owns the budget; this
    # is the slot-visible count the health panel classifies as recovering).
    # Deliberately NOT _transient_5xx_retries: that one is a live budget read
    # by the re-prompt gate, the backoff seed and the model-fallback
    # threshold, so spending it here shortens the next real 5xx ladder and
    # brings the fallback swap closer over a wait the primary model had no
    # part in.
    self._infra_retries = 0
    # Throttle-exhaustion model-fallback walk state (agent.fallback_model).
    # _fallback_candidate_idx / _fallback_walked are PER-CYCLE (next chain
    # position to try + candidates already tried this logical turn, for the
    # chain-exhausted error story); both reset with the other retry budgets
    # on a landed turn. _active_fallback_model / _fallback_primary_model are
    # STICKY session state: set when a fallback swap lands, kept across
    # turns until the start-of-turn restore probe moves the session back to
    # the primary (deliberately NOT reset on turn completion).
    self._fallback_candidate_idx = 0
    self._fallback_walked = []
    # Whether the SELECTED model's own ladder, the one that started the current
    # walk, ended on a capacity/rollout refusal (``AcpError.model_unavailable``).
    # Written at the walk's first swap and read only while ``_fallback_walked``
    # is non-empty, so the terminal card is judged by the model a Resume would
    # go back to (the restore probe re-selects the primary), not by whichever
    # candidate failed last.
    self._fallback_walk_refused = False
    # Same first-swap snapshot: whether that ladder ended on a provider 5xx. The swap
    # notice names the selected model, so it describes that model's failure.
    self._fallback_walk_server_error = False
    # Provider prefixes (from ``<provider>/<model>``) already skipped for a spent
    # usage limit in this walk, so a later hop cannot return to a spent provider.
    self._fallback_walk_excluded_providers = frozenset()
    self._active_fallback_model = ""
    self._fallback_primary_model = ""
    # Snapshot of slot.model taken when the fallback activated; it heals
    # slot.model if the automatic provider backfill wrote the fallback id
    # into an empty slot while the fallback was active (slot.model is
    # re-sent as a set_model override on resume, so leaving the fallback
    # there would re-pin it after the primary recovered).
    self._fallback_slot_model = ""
    self._fallback_pick_gen = 0
    # The shared client's explicit-pick epoch at fallback activation. The
    # slot-local _fallback_pick_gen is invisible to a pick made through a
    # session alias (a channel-born slot and its dashboard twin share one
    # wire session and one client object); the restore probe compares this
    # shared epoch so an alias's explicit pick is not silently overwritten,
    # mirroring _refusal_client_pick_epoch on the refusal path.
    self._fallback_client_pick_epoch = 0
    # Content-filter (refusal) fallback state (agent.refusal_fallback_model).
    # _refusal_fallback_primary/_refusal_fallback_candidate are the models
    # to restore/verify at the start of the NEXT genuine turn after a
    # refusal retry swapped the live session (single-message semantics —
    # unlike the throttle fallback above, this swap never sticks).
    # _refusal_fallback_attempted is the one-attempt-per-user-message
    # guard: a refusal from the fallback too is terminal.
    self._refusal_fallback_primary = ""
    self._refusal_fallback_candidate = ""
    # The session binding the refusal swap ran under, captured ONCE at
    # swap time. The restore locks on THIS key (not a re-derived one) so
    # both seams always share one lock domain, and the retry replay is
    # recorded under it, so the drain purges the replay when the live
    # binding differs — a cron result binding an unbound slot mid-turn must
    # not route the replay onto the newly bound session.
    self._refusal_fallback_session_key = ""
    self._refusal_fallback_attempted = False
    # _model_pick_gen snapshot taken at refusal-swap time: a gen that moved
    # means an explicit user pick landed after the swap, and the restore
    # must respect it instead of stomping it with the old primary (same
    # rule as _fallback_pick_gen on the throttle path).
    self._refusal_pick_gen = 0
    # Snapshot of the shared CLIENT's explicit-pick epoch at refusal-swap
    # time: a pick through a session alias moves the client epoch without
    # touching this slot's generation, and the restore must see it.
    self._refusal_client_pick_epoch = 0
    #: The recovery replays this slot queued for itself -- the model-access
    #: swap, the lost-session reconnect, the image-history recovery, the
    #: content-filter retry and the auto-continuations -- each with the queue
    #: entry it is, the Stop counts and the session binding it was queued
    #: under. The drain and the turn's consume seam re-check them; see
    #: ``dashboard/recovery_replays.py``.
    self.replays = RecoveryReplays()
    # One-shot guard for the reactive model-access-denial fallback: a new
    # conversation whose configured model (commonly the "auto" sentinel) is
    # refused for entitlement, not throttled, is re-prompted at most ONCE on
    # the first advertised model this account can run, rather than failing
    # the first reply. One attempt only, so an account entitled to nothing
    # falls through to the terminal entitlement error naming what was tried
    # instead of looping. Refreshed at the start of a genuine user turn but
    # NOT when the incoming turn is the swap's own replay (the drain claims
    # it by its queue id in ``replays``), so a still-unentitled candidate
    # cannot trigger a second swap.
    self._model_access_fallback_used = False
    # True from the replay a landed model-access swap queues until the next
    # turn that sends a prompt reaches the throttle restore probe: that turn is
    # the swap's own replay (the user's message, or an owed sub-agent
    # completion requeued as a completion), and the probe must not move it
    # back onto the model that just refused the account. A cancelled replay
    # clears it (the MODEL_ACCESS refunds in ``recovery_replays``).
    self._model_access_swap_unserved = False
    # One-shot guard for the post-token (text-only) transient retry: a turn
    # that has already streamed answer tokens may be re-prompted at most
    # ONCE on a transient 5xx (and only when no tool call fired). Reset on a
    # completed turn alongside _transient_5xx_retries.
    self._posttoken_retry_used = False
    # True after the slot's LAST turn ended on a STRUCTURAL terminal error
    # (a malformed-request rejection: the backend refused the payload's
    # SHAPE, so re-sending the identical context reproduces it). Read by the
    # auto-nudge fire path to STOP a self-prompting loop instead of firing
    # the same doomed context every interval; cleared at the start of every
    # genuine new turn (see chat_runner) so a human /clear-then-message, or
    # any turn with different context, re-arms the loop. Not persisted: a
    # gateway restart re-derives it from the next turn's outcome, and a loop
    # reloaded active simply fires once and re-learns the verdict.
    self._last_turn_structural_terminal = False
    # The id of the loop whose delivered wake set the flag above, so the fire
    # guard scopes the verdict to that loop and cannot deactivate a DIFFERENT
    # loop armed later on the same slot. Empty when the flag is False.
    self._last_turn_structural_terminal_loop_id = ""
    # The loop's config generation the malformed turn fired under; the fire
    # guard passes it to AutoNudgeService.update(expected_generation=...) so
    # the stop is applied under an atomic (id, generation) fence.
    self._last_turn_structural_terminal_loop_gen = 0
    # The loop whose own delivered cycle ended on a content refusal that
    # nothing retried, and the config generation it fired under. Empty when
    # the last turn was not such a cycle. The auto-nudge fire guard reads the
    # pair and stops that loop with ``model_refused`` instead of firing the
    # same prompt into the same model again; cleared at the start of every
    # genuine new turn, like the structural verdict above. Not persisted, for
    # the same reason as that verdict.
    self._last_turn_model_refused_loop_id = ""
    self._last_turn_model_refused_loop_gen = 0
    # What ended the last turn, for any turn (``recovery.cycle_failure_kind``, a refusal):
    # a pull request watch's wake turn reads it when it ends. Cleared like the pair above.
    self._last_turn_cause = ""
    # Poisoned-conversation escalation (cross-cycle). Both cells below are
    # written only through ``poisoned_escalation.PoisonedConversationEscalation``,
    # the recovery-replay ledger's refund included. A cycle that EXHAUSTS
    # the transient-5xx ladder with ZERO output counts one pre-stream
    # exhaustion; consecutive exhausted cycles indicate the backend is
    # deterministically rejecting this session's persisted conversation
    # (not a momentary blip — a fresh session on the same gateway works).
    # At the threshold, chat_runner discards the native conversation
    # (clearing the poisoned resume sid, keeping the session-map entry)
    # and re-queues once. Streak broken only by a LANDED turn or a
    # non-matching terminal error.
    self._prestream_exhausted_cycles = 0
    # One-shot guard for that discard+retry: consumed when a discard is
    # enqueued, re-armed only by a LANDED turn — so a genuine prolonged
    # outage gets at most one fresh-conversation attempt, never a
    # discard loop.
    self._poisoned_reset_used = False
    # The automatic continuation takes images out once until a turn lands.
    self._overflow_images_stripped = False
    # One-shot guard for the lost-backend-session recovery: a live backend
    # answering 'Session not found' gets ONE fresh process that re-loads the
    # mapped id and one retry of the turn. Re-armed only by a LANDED turn,
    # so a backend that keeps losing the session ends on a clear error.
    self._session_not_found_retry_used = False
    self._empty_response_retries = 0
    # True once any turn of the CURRENT empty-turn episode was productive.
    self._empty_episode_productive = False
    # True once a turn of that episode had a tool call blocked and was told why.
    self._empty_episode_refused = False
    # First-token clock of the last top-level turn, reused by its recovery
    # turns until one saves the row (``chat_turn.turn_stats._turn_clock``).
    self._carried_ttft_clock = None
    # Context size the last completed turn ended at, in memory only, and the
    # backend session it was read in: the next turn's cache-rewrite check compares
    # against it only in that same session (``cache_rewrite``). 0 means no previous
    # turn, so the first turn after a restart is never flagged.
    self._prev_turn_ctx_used = 0
    self._prev_turn_ctx_session = ""
    self._prev_turn_ended_at = 0.0  # monotonic clock reading of that turn's end; 0.0 unknown
    # One bounded synthetic continuation when a turn ended on a promise-only
    # final message (announced an immediate action, then yielded with no tool
    # call). Reset like the other per-turn retry budgets on a landed turn.
    self._promise_only_retries = 0
    # One bounded synthetic continuation when the BACKEND compacted the
    # conversation mid-turn and then ended the turn without finishing the
    # work (see COMPACTION_RECOVERY_PREFIX). Bounded separately from the
    # promise-only budget: the two failure modes are independent, and a turn
    # that hits one must not be denied recovery from the other. Reset like
    # the other per-turn retry budgets on a landed turn.
    self._compaction_continue_retries = 0
    self._batch_rejected = False
    # WHO/WHAT set ``_batch_rejected``: empty for an interactive user
    # decline, else a short host-authored sentence naming the auto-decline
    # (approval timeout, no turn budget, Slack delivery failure). The
    # cascade site reads it to decide attribution: a user's refusal makes
    # kiro-cli's "User denied tool execution" TRUE for the cascaded
    # remainder, while a host-caused decline makes it false and worth a
    # cause-specific in-band correction. Same lifetime as the flag itself —
    # set together, cleared together.
    self._batch_rejected_cause = ""
    # Per-turn compaction-status failure tracking. Distinct from
    # SessionManager._compact_cooldown_until, which only gates the
    # *proactive* session-level auto-compact trigger — this gates the
    # per-turn EVENT_COMPACTION_STATUS notice path in chat_runner, which
    # without a backoff appends one near-identical "Compaction failed:
    # unknown error" message per turn indefinitely.
    # Retry budget for a turn the backend abandoned after a TRANSIENT
    # compaction failure. Distinct from _compaction_fail_streak above,
    # which only paces the NOTICE: this one bounds how many times the
    # abandoned message is re-queued. Reset on a landed turn alongside the
    # other recovery budgets.
    self._compaction_failed_retries = 0
    self._compaction_fail_streak = 0
    self._compaction_fail_cooldown_until = 0.0
    # Sync callable published by _run_chat alongside _acp_client (both cleared in
    # _turn_release_handles): flushes the turn's accumulated text as a finalized
    # assistant segment NOW. The steer handler calls it right BEFORE
    # persisting the steer user message, so the transcript order is
    # [assistant(pre-steer), user(steer), assistant(post-steer)] — matching
    # what the client rendered live — instead of the whole segment landing
    # BELOW the steer bubble at end-of-turn (and stranding the pre-steer
    # chunk entries above it, which _flush_segment's trailing-run walk could
    # then never reclaim). None when idle.
    self._steer_segment_cut = None
    # The cut a session notice makes before its row while the reply goes on
    # (``_notice_segment_cut``): it keeps the wire redactor's withheld run for the
    # text after the notice. None when idle.
    self._notice_segment_cut = None
    # True while this slot's turn runs a manual /compact (``_begin_compact_command``,
    # cleared in _turn_release_handles): the turn runs no prompt, so a steer queues.
    self._compact_command_turn = False
    # A segment cut a permission request owes: paid by ``append`` before the
    # next durable row, dropped when the request lands none. None when idle.
    self._owed_segment_cut = None
    # True while the in-flight turn is a KAS workflow observe turn (published
    # and cleared with _acp_client): a steer is refused and the message queues.
    self._kas_observing = False
    # Native kiro-cli subagents run inside the parent ACP turn. Keep their
    # live and terminal state on the slot so reconnects can hydrate cards.
    self._native_subagent_tracker = {}
    self._native_subagent_output = {}
    # Delivery ids whose steer a NON-EMPTY echo actually accounted for. An
    # entry can leave `_pending_steers` for reasons that look identical
    # afterwards, and only a matched, non-empty echo is evidence of
    # consumption. `chat_delivery` therefore infers `consumed` from
    # positive evidence rather than from the entry being gone, so no
    # remover -- present or added later -- can turn an evidence-free frame
    # into a confirmed injection. Keyed on the delivery id, not the text,
    # so a later identical steer cannot inherit an earlier one's evidence.
    self._steer_confirmed = set()
    # Mid-turn steers handed to the backend but not yet confirmed consumed
    # (no steering_consumed / EVENT_STEER_CONSUMED echo yet). Appended by
    # the dashboard steer handler BEFORE the steer RPC's await (so a turn
    # dying mid-write still sees it), settled by _on_steer_consumed (steer_queue)
    # when the consumed echo arrives (matched against the echo's snapshot text),
    # and — the point of the mechanism — REQUEUED as ordinary queue cards
    # by _run_chat's finally when the turn dies first (stall-cancel, user
    # STOP, error). Without this, a steer swallowed by a dying turn
    # vanished with no trace (see the requeue site).
    self._pending_steers = []
    # Opaque id per in-flight steer, keyed by its text (the one-per-text
    # rule in chat_delivery makes that key unique). The requeue moves the id
    # onto the queue entry and the drain unions entry meta onto the row it
    # writes, which is how a caller can tell a delivery the drain already
    # persisted from one the running turn consumed — a distinction the bare
    # text cannot make.
    self._steer_delivery_ids = {}
    # The client's `sendId` for an in-flight steer that supplied one, keyed by
    # the same message text as `_steer_delivery_ids`. Kept in LOCKSTEP with
    # that map -- every site that removes a delivery id removes this too -- so
    # "present here" always implies "present there" and no reader has to ask
    # which of the two a half-finished path left behind. Only the requeue reads
    # it: it moves the id onto the queue entry's meta so the drained row
    # carries `meta.sendId` like an accepted steer's row does. A steer
    # that persists its own row stamps the id directly and drops this entry.
    self._steer_send_ids = {}
    # Whether an in-flight steer was typed by the session's OWN human, keyed by
    # the same message text as the two maps above. Unlike them it is held past
    # the steer RPC's acknowledgement while the steer is still pending: the
    # running turn reads it when the consumption echo settles the steer, to
    # extend the turn's user authority, and that settle releases it.
    # The requeue reads it to decide `directive_user_origin`, which exempts a
    # queue entry from the drain's LINKED drop. That exemption exists because
    # "the author typed into the session's own surface" -- true of the composer,
    # false of a `session_send` steer from a peer -- so the requeue cannot
    # derive it from the slot and has to be told. Absent means NOT the session's
    # own human: an unrecorded steer fails closed into the ordinary drop.
    self._steer_user_origin = {}
    # Whether an in-flight steer arrived through a MESSAGING CHANNEL rather than
    # this slot's own composer, keyed and kept in the same LOCKSTEP as the map
    # above. The requeue reads it for `directive_channel_origin`: a requeued
    # steer runs as its own turn, and channel authority is the narrower
    # credential boundary (a directive that turn issues is filed as
    # channel-created, as a queued channel message's is). A steer the running
    # turn consumes never reads it -- an injected steer runs under that turn's
    # provenance, narrowed by the flag below. Absent means "not through a
    # channel", the composer's case.
    self._steer_channel_origin = {}
    # Whether an in-flight steer was sent by the OWNER's own dashboard request
    # (`is_owner_dashboard_request`), keyed and kept in the same LOCKSTEP as the
    # two maps above. The requeue reads it for `directive_owner_origin`: a
    # requeued steer runs as its own turn, and the owner mark decides whether
    # that turn may read a peer crew's sessions (`_turn_owner_sent` below).
    # Absent means NOT the owner, which fails closed.
    self._steer_owner_origin = {}
    # Who, when a Shared Crew teammate's own dashboard request sent it (the owner
    # gate admitted it, the machine owner did not send it; `turn_sender.Senders`), in
    # the same lockstep. The requeue reads it for `directive_teammate_origin`. Absent
    # or empty means not a teammate, which fails closed.
    self._steer_teammate_origin = {}
    # Whether a CHANNEL steer has been admitted into the turn this slot is
    # running. Set by `steer_into_running_turn(channel_origin=True)` at
    # admission -- before its RPC, since the client can inject the text and the
    # model can act on it before the RPC returns -- and read by the turn wherever
    # it stamps a directive's producer (`apply_session_directive`'s
    # `producer_is_channel`), so every directive the model emits after channel
    # text reached it is filed as channel-created, the narrower authority a
    # channel-origin turn's directives carry. The turn's opener provenance
    # (`_directive_channel_origin`) is a per-turn argument and cannot change
    # mid-turn; this flag is the slot-level seam that can. Held for the rest of
    # the turn, a declined or requeued steer included (narrowing is the direction
    # that cannot be wrong); the turn resets it at its end and at the next start.
    self._turn_channel_narrowed = False
    # Whether a webhook message opened the running turn, so nothing of it may reach
    # memory (`external_turns`). Set at the turn's start, reset beside
    # `_turn_channel_narrowed`.
    self._turn_out_of_memory = False
    # Whether the app's running turn is no app's from here: the owner's steer joined it, or
    # its Crew API record passed its bound (``crew_api_chat_stream``). Every row it writes
    # from then until it ends is marked. Reset at the turn's open and close.
    self._app_rows_end = False
    # Whether an app's text, or under the Shared Crew preview a teammate's, was
    # steered into the turn this slot runs (`steer_into_running_turn`): it then stops
    # following the chat's mode (`deny_override.turn_follows_chat_mode`). So does one
    # that reads the end of a Kiro Workflows run no mode answers for. Reset beside
    # `_turn_channel_narrowed`.
    self._turn_foreign_steered = False
    # Whether any text at all was steered into it, the owner's included: a card's late
    # answer then has no one asker (`approval_opener.opener_of`). Reset with it too.
    self._turn_steered = False
    # Whether the running turn's prompt was a sub-agent completion and so may take
    # another completion steered into it (`completion_steer`); set at the turn's start,
    # cleared at its end beside `_turn_steered`.
    self._turn_takes_completion_steer = False
    # The completions steered into the running turn and not yet settled.
    self._completion_steers = []
    # Whether a completion steered into the running turn carried the batch's final
    # note: that turn's reply is then the one the synthesis gate judges. Reset at the
    # turn's start.
    self._turn_took_final_completion_steer = False
    # Whether the running turn's opener lets it follow the chat's mode: its own YOLO,
    # and its deny-rule refusals (`deny_override.turn_opens_in_chat_mode`); set at the
    # turn's start, cleared with `_turn_owner_sent` at every exit.
    self._turn_mode_opener = False
    # The running turn itself, for a grant answer read outside its stream (an owner
    # action an app's tool asks for: ``owner_actions.modes``); set at the turn's start
    # and cleared with `_turn_owner_sent` at every exit.
    self._running_turn = None
    # Whether a turn that did not follow the chat's mode ran here, or such text was
    # steered in, since the slot was made. Read only under the Shared Crew preview,
    # where a teammate may stand behind it (`deny_override.others_may_steer`). In
    # memory only; a restored slot starts True.
    self._others_wrote = False
    self._yolo_creator = None
    # Whether anyone but the owner and the chat's verified creator
    # (`background_tasks.creator_vouches`) wrote here: read only by a job's wake
    # under the Shared Crew preview (`background_tasks.wake_withholds_grants`). In
    # memory only, as `_others_wrote` is.
    self._wake_foreign_wrote = False
    # The ``cron:<job id>`` key of the script cron that minted this chat in this process:
    # its own sends leave the wake mark as it is (`deny_override.note_turn_opener`).
    # Never restored: ``created_by`` is read back from an editable file.
    self._cron_opener = ""
    # True only from a restore (`metadata_codec`) until a writer marks the chat
    # (`deny_override.mark_wake_foreign`): the boot restore of a kept Trust may then
    # give back the clean mark its signed kept-grant record holds
    # (`chat_trust_restart`). In memory only.
    self._wake_mark_restored = False
    # Whether a Dashboard card's or an untrusted channel sender's turn ran here and a job
    # it may have started is not over: a job's wake then takes no Trust or YOLO
    # (`background_tasks.wake_withholds_grants`, `end_outside_mark`). In memory only: no
    # job outlives the engine, so a restored slot has no job such a turn started.
    self._wake_card_wrote = False
    # Whether the running turn is one KAS started for a background job (`turn_entry`).
    self._turn_job_wake = False
    # How many times a writer marked the chat's job wakes (`deny_override
    # .mark_wake_foreign`), counted even when already marked: an owner's pick clears
    # the mark only if none came since the pick began. In memory only.
    self._wake_foreign_writes = 0
    # The running turn's OPENER provenance: True while a turn a channel message
    # opened (`_run_chat(_directive_channel_origin=True)`) is in flight. Set at
    # the turn's outermost start and cleared at its end, beside
    # `_turn_channel_narrowed`; read by gateway routes a tool call reaches
    # mid-turn (the guide routes refuse a channel turn), which have
    # no other way to learn where the turn came from.
    self._turn_channel_origin = False
    # The running turn reads the end of a workflow run channel content started,
    # or of one whose origin the router did not keep: an observe turn
    # (`kas_workflow_turn`), or a turn the run ended during (`handlers/kas_workflows`
    # `_mark_running_turn`, as Kiro Agent folds the end into that turn). Read
    # only by the `--approval yolo` grant's reach (`yolo_reaches`), by the
    # origin a run the turn's model starts is kept with (`kas_step_mode`), by
    # `grant_answers.grant_answering` and `yolo_would_answer`, and by the YOLO
    # sweep's override check (`slot_approval`), so the turn keeps that grant
    # away as the run's own steps do, and neither YOLO nor the owner's Trust
    # answers a deny-rules override or a confirm-only ask on it, nor passes one for a
    # sub-agent it spawns (`deny_override.spawned_child_follows_chat_mode`).
    # Cleared beside `_turn_channel_narrowed`.
    self._turn_run_from_channel = False
    # Whether the running turn is one the person sent from the dashboard
    # (`_run_chat(_directive_user_origin=True)` and not a channel's): set at
    # the turn's outermost start and cleared at its end beside
    # `_turn_channel_origin`. A loop wake, a cron or app injection, a
    # `session_send` and a sub-agent completion never set it, and a steer
    # that is not the user's clears it (`chat_delivery`), so the guide routes
    # that act for the user refuse them.
    self._turn_user_sent = False
    # Whether the running turn holds a request of the person: it is user-sent, or a steer
    # of theirs went into it. Unlike `_turn_user_sent` it is no authority, so another
    # session's steer never clears it. A conductor's close reads it
    # (`person_message_open`). Reset beside `_turn_user_sent`.
    self._turn_person_asked = False
    # Sound provenance fails toward the chime. It stays True only while every
    # turn (`turn_entry._turn_open`) and steer (`chat_delivery`) in the run is
    # positively known automation. The run's final `chat_done` reports it as
    # `automation_started` and resets it (`queue_cycle._report_run_automation`).
    self._run_automation_started = True
    # Whether the RUNNING turn's words are the OWNER's: the person whose dashboard
    # claim `is_owner_dashboard_request` accepts, not any holder of a dashboard
    # token (a channel user allow-listed for `/kirocrew dashboard` holds one too,
    # and `_turn_user_sent` counts their turn as a person's). Set at the turn's
    # outermost entry from that turn's own `_run_chat(_directive_owner_origin=)`
    # -- passed by the dashboard send, regenerate and rewind handlers and by the
    # queue drain from the consumed entries' marks -- and only when the opener is
    # also `_turn_user_sent`, so a dispatch that does not declare (`openai_compat`,
    # the spec-builder runtime, a loop wake, a cron) starts from False and a
    # dispatch that never started leaves nothing behind. A steer that is not the owner's clears it
    # (`chat_delivery`), and EVERY turn exit clears it (`queue_cycle`), the
    # handed-off depth-1 exit included -- unlike the two flags above, which the
    # outermost exit alone resets, because a stale value here is authority and
    # the only cost of clearing early is a refusal. Read by the crew-scoped
    # session reads (`handlers_instances_crew_reads`), whose peer transcripts
    # only the owner may see.
    self._turn_owner_sent = False
    # Whether the RUNNING turn is a Shared Crew teammate's in a session (not a
    # Bot's chat): it gets the owner's turn rights (`deny_override.turn_is_owners`,
    # the decision record "a Shared Crew teammate gets the owner's permission settings and turn rights in a session")
    # but not `_turn_owner_sent`, so a crew-scoped read and `crew=` dispatch stay the
    # owner's. Set and cleared exactly where `_turn_owner_sent` is, with who sent it
    # (`_turn_teammate_who`), which each tool call checks is still admitted.
    self._turn_teammate_sent = False
    self._turn_teammate_who = ()
    # Every teammate whose words the running turn runs, whoever opened it.
    self._turn_contributors = ()
    # Who each row's turn rested on, by the row's ``mid`` (``turn_sender.note_row``):
    # a Continue or Regenerate of the row runs their words again.
    self._row_senders = {}
    # The running turn's steers not refused so far (``turn_sender.steer_reached``).
    self._turn_steer_holds = {}
    self._turn_pre_steer = None
    # One of a Bot's own check-ins; set at the turn's open, cleared at every exit.
    self._turn_goal_checkin = False
    # Set by every outermost turn's open, so it describes the turn running now.
    self._turn_agent_started = False
    self._turn_kas_wake_sid = ""
    self._kas_typed_mark = None
    self._job_wake_read = None
    # Whether the turn running now has streamed reply text. Reset by every
    # outermost turn's open and exit, set by the text-chunk handler.
    self._turn_wrote_text = False
    # The row the running turn answers, read for who started it (a message queued
    # behind the turn can own the newest user row). Set at every outermost open;
    # cleared by the outermost exit tail, which a handed-off turn does not run.
    self._turn_row = None
    self._asked_words = ""
    self._typed_for_check = None
    # The containment that held when an in-flight steer was AUTHORIZED, keyed by
    # the same message text and kept in the same LOCKSTEP. The requeue stamps it
    # on the queue entry instead of reading the slot again: its own moment is the
    # turn's teardown, on the far side of the steer RPC's suspension, so a mirror
    # linked during that suspension would be folded into the baseline and then
    # read as "held at admission" by the drain -- which is exactly the audience
    # the authorization refused. Absent means the entry carries NO containment
    # key, which puts it on the drain's fail-closed floor: checked against every
    # currently held constraint rather than against a baseline built at teardown.
    self._steer_admissions = {}
    # The `message.steer` decision row that chose the STEER path for an
    # in-flight steer, keyed by the same message text as the maps above and
    # kept in the same LOCKSTEP. Only the requeue reads it: the receipt is
    # stamped on the persisted row by the steer path itself and on the queue
    # entry by `queue_for_next_turn`, but a steer the turn's teardown requeues
    # takes neither of those writers -- the teardown is a different coroutine
    # that never sees the caller's argument -- so without this map the one
    # outcome a decision did choose lands as a queue entry with no receipt.
    # Absent for a manual steer, which has none to carry.
    self._steer_decision_strips = {}
    # Steers whose RPC died ambiguously (``AcpProcessDied.ambiguous_delivery``):
    # the frame may already have reached the turn. Left pending, so the
    # turn's teardown requeues them, and that requeue says they may already
    # have been delivered instead of re-sending the text as fresh.
    self._steer_possibly_delivered = set()
    # Steers whose ``client.steer()`` RPC has not returned yet. A turn that
    # ends meanwhile requeues them as possibly delivered: the frame may
    # already be in the pipe, and the RPC's own verdict arrives too late to
    # mark an entry the drain may already have run.
    self._steer_rpc_in_flight = set()
    # Native-card ids with a /question/steer delivery in flight. Off the card
    # record on purpose, so a steer claim never rides a serialized pending card.
    self._native_steer_in_flight = set()
    # A pending steer the person is taking back, and the ``_session/steer/clear``
    # written for it whose drop kiro-cli has not reported yet. Both live for one
    # turn at most: the turn's report or its teardown settles them
    # (``dashboard/steer_retract.py``). None when nothing is being taken back.
    self._steer_retract = None
    self._steer_clear = None
    # Admission snapshots of the peer steers that influenced THIS turn, keyed by
    # an opaque token. The turn consults them before publishing its CROSS-SURFACE
    # reply leg and withholds it when a constraint newly holds:
    # the steer RPC suspends on `stdin.drain()`, `_deliver_cross_surface_reply`
    # resolves the mirror live at reply-delivery time, and a fast turn can deliver
    # before the sender's post-RPC check resumes -- so reacting after the fact
    # cannot stop a reply that is already sent. An entry is recorded BEFORE the
    # RPC, synchronously with the authorization that admitted the send.
    #
    # The entry is RETAINED for the whole turn rather than released once the
    # sender's own check passes: the reply publishes later still, and a mirror
    # bound between that check and the publication would be just as unauthorized.
    # Keeping the admission here lets the decision be made where it can be exact
    # -- synchronously at delivery, against the containment holding THEN -- which
    # is also why an ordinary steer costs the channel audience nothing.
    #
    # TURN-SCOPED: the turn's teardown empties it, so one turn's withheld reply
    # never silences the next, whose authorization is its own.
    #
    # A second writer records the same shape for the opposite direction:
    # ``session_control.record_audience_admission`` stamps the CALLER's own
    # containment here from the caller-side admission gates (every
    # session-control verb's, and the work ledger's), because what a verb
    # returns becomes part of this slot's reply and the same publisher resolves
    # the mirror live at delivery -- a mirror gained or retargeted between the
    # admission and the reply would publish a peer's transcript or a ledger to an
    # audience the admission never saw. One entry per distinct audience per turn,
    # keyed by the snapshot under ``AUDIENCE_ADMISSION_KEY_PREFIX`` so polling
    # does not grow it. One record, one publisher check, both directions.
    self._steer_audience_fences = {}
    # How many channel steers hold each AUDIENCE-keyed fence above. A channel
    # hand-off records one fence per distinct containment snapshot per turn
    # (`channel_handoff.audience_fence_key`), so several messages share one
    # record; each admission counts a holder, and a steer whose text does not
    # enter the running turn (declined, unavailable, requeued) releases its
    # hold. The record is popped only when no holder remains, so a fence a
    # landed sibling relies on survives a sibling's decline, while a fence
    # nothing holds does not withhold the reply of a turn that never received
    # the channel text. The peer path's per-token fences are not counted here.
    # Cleared with the fences at the turn's teardown.
    self._steer_audience_fence_holders = {}
    # Peer steers that could not be injected at send time, retried at each tool
    # boundary of the running turn (``dashboard.deferred_steer``), and the settled
    # ones' receipts. The list is emptied by the turn's hand-off or a hard stop.
    self._deferred_steers = []
    self._answers_saving = []
    self._answers_kept = {}
    self._deferred_steer_receipts = {}
    self._deferred_steer_delivered = {}
    self._deferred_steer_injected = {}
    self._deferred_steer_ended_gen = -1
    self._deferred_flush_task = None
    self._deferred_flush_dirty = False
    # Validated attachment lists for a pending steer. Requeue moves them
    # to the queue entry; a consumption echo releases them after an accepted
    # steer has stamped its own row.
    self._steer_attachment_meta = {}
    # Pending steers the composer's own human sent, held with the lists above
    # and released the same ways. Requeue stamps ``COMPOSER_SEND_META`` on the
    # entry, so the sub-agent hold lets it drain instead of parking it.
    self._steer_act_now = set()
    # Pending AUTOMATION steers (a work-ledger wake), each with the
    # ``meta.nudge`` its row carries plus the loop's generation, which no row
    # carries. Requeue stamps the nudge on the entry (``AUTOMATION_STEER_META``),
    # so the drained row is a nudge row too.
    self._steer_automation = {}
    # In-flight `wait` tool sleep, as reported by the tool's own keepalive
    # ping: {"wait_id": str, "seconds": int, "deadline_ts": float}. The
    # deadline is on the dashboard's clock (see api_session_keepalive) so
    # the browser can count down against it directly. None whenever no wait
    # is sleeping.
    self._wait_state = None
    # wait_id the user asked to end early, parked here until the sleeping
    # tool collects it on its next poll. Consumed exactly once.
    self._end_wait_request = None
    # Slot key of the session that parked ``_end_wait_request`` through
    # ``session_end_wait``; "" when the End-wait button parked it. Both
    # writers set it together with the request, so it is only ever read
    # alongside a request it describes and needs no clearing of its own.
    self._end_wait_by = ""
    # Wall clock of the tracked wait's last keepalive ping. Server-side only
    # (deliberately NOT in to_dict): it is the heartbeat that distinguishes a
    # sleep that ended from one that is still running, which is how
    # _service_wait_ping tells a legitimate hand-over from two concurrent
    # waits colliding on one session key.
    self._wait_last_ping = 0.0
    # The session's steer stamp as it read when the tracked wait was minted.
    # Server-side only (deliberately NOT in to_dict). A steer newer than
    # this baseline is what ends the sleep early; re-reading it per sleep is
    # what stops ONE unconsumed steer from ending every subsequent sleep in
    # the turn and handing the model a `wait` that returns instantly.
    self._wait_steer_baseline = 0.0
    # Queued entry ids that already ended a sleep this turn, so one entry ends
    # one sleep and a repeated `wait` still sleeps. Cleared at turn end.
    self._wait_queue_seen = frozenset()
    # True once two sleeps have been seen sharing this slot: neither may be
    # tracked or ended, because there is no way to know which one the user is
    # looking at. Latched for the rest of the turn and cleared by the same
    # turn-end block that clears the two fields above, never on a timer: an
    # expiry would let whichever sleep pinged first re-publish its deadline
    # onto the other's pill.
    self._wait_contested = False
