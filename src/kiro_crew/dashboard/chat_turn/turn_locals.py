"""The state one dashboard chat turn shares across its phases: :class:`_ChatTurn`, and
:class:`_Flow`, how a phase tells ``_run_chat`` to go on after it.

``kiro_crew.dashboard.chat_runner._run_chat`` builds one ``_ChatTurn`` per call, as its first
statement, and every value of the turn that a function it calls with the turn writes, or reads
after the turn rebinds it, lives on it rather than in a local of one function: such an input of
the turn, and such a value the turn computes. A function that writes such a value (the steer cut
writes the reply text from the steer handler's task) writes the attribute; the turn reads the
attribute; so every reader and writer shares one storage cell.

An attribute is declared on the class and set where the turn first binds the value, never
earlier, so reading one before the turn bound it raises ``UnboundLocalError``, with the message
reading the unbound local raised. A read of a closure cell nothing had bound raised
``NameError``; ``UnboundLocalError`` is a ``NameError``, so a handler of either still catches it.
The declarations are strings: the class body evaluates nothing, so a test that rebinds a name on
the runner still reaches every reader.
"""

from __future__ import annotations

import enum
from typing import TYPE_CHECKING

# The one join of a reply segment's chunks; a module name so a test can count its input.
_join_segments = "".join

if TYPE_CHECKING:
    import asyncio
    import contextvars
    from asyncio import Task, TimerHandle
    from asyncio.locks import Lock
    from collections.abc import Awaitable, Callable
    from typing import Any

    from kiro_crew.agent_sdk.drivers.acp_vocab import EngineFallbackWalk
    from kiro_crew.agent_sdk.spec_hooks import PostToolIdentity
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        LLMEvent,
        MonitorCompletionHook,
        RefusalInfo,
        ReplayFamily,
        StopClass,
        StructuredStatus,
        _ChatSlot,
        _TurnExit,
    )
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _TurnDiedNote
    from kiro_crew.dashboard.chat_turn.turn_stats import _FirstVisibleClock
    from kiro_crew.dashboard.chat_utils import RecoveryProvenance
    from kiro_crew.dashboard.deferred_approvals import LateAnswer
    from kiro_crew.dashboard.deny_override import DenyOverrideOffer
    from kiro_crew.dashboard.poisoned_escalation import PoisonedConversationEscalation
    from kiro_crew.dashboard.responsive_chat import ResponsiveTurn
    from kiro_crew.execution_context import ExecutionContext
    from kiro_crew.repeat_loop import RepeatLoopTracker
    from kiro_crew.security import StreamRedactor
    from kiro_crew.shared_crew.turn_sender import Senders
    from kiro_crew.shell_parse_hint import ShellParseHint
    from kiro_crew.start_priority import StartPriority


class _Flow(enum.Enum):
    """How a phase cut from ``_run_chat`` tells the turn to go on: the statement it ran."""

    #: ``return``: ``_run_chat`` returns at the call; a ``finally`` around the call still runs.
    END = "end"
    #: ``break``: the stream loop stops.
    BREAK = "break"
    #: ``continue``: the stream loop takes the next event.
    CONTINUE = "continue"


class _ChatTurn:
    """One turn's inputs and the state its phases share; see the module docstring."""

    # The inputs of ``_run_chat`` the functions it calls with the turn read off it.
    state: "DashboardState"
    slot: "_ChatSlot"
    turn_exit: "_TurnExit"
    message: "str"
    _prompt_depth: "int"
    _attachments: "tuple[str, ...] | list[str]"
    _attachment_meta: "dict[str, list[str]] | None"
    _synthetic_payload: "bool"
    # The turn's text is not the person's (a gateway prompt), so its whole prompt
    # goes out as injected context (``chat_runner._segment_user_span``).
    _text_injected: "bool"
    # The words typed beside an @mention whose prompt body is context (a package's
    # prompt): the only text of the turn that goes out as the person's
    # (``prompt_assembly._context_but_typed_words``). ``None`` otherwise.
    _mention_typed_words: "str | None"
    #: What the person typed, in a turn whose prompt the check of Approve for me does not read
    #: to its end (a chat's first one); ``None`` in any other (``typed_commands.check_allows``).
    _typed_for_check: "str | None"
    # The one user segment a retry, Resume or Regenerate of an API request carries
    # (``queue_drain`` from the queue entry, ``chat_regenerate`` from the request's
    # row): its text is a plain string, and this is what ``_turn_dispatch_prep``
    # reads as what the person asked. ``None`` otherwise.
    _carried_user_segment: "str | None"
    _replay: "frozenset[ReplayFamily]"
    _synthetic_recovery_turn: "bool"
    _replays_completion: "bool"
    # The sender line this turn's first attempt stamped, when this turn retries a
    # person's request (``queue_drain`` from ``_queue_recovery``'s entry); else "".
    _recovery_sender: "str"
    # The sender line this turn's prompt carries, taken out of any requeued text.
    _sender_stamp: "str"
    # Look-alike sender tags are scrubbed from text people wrote (a Shared Crew,
    # or a turn with a sender line): read by every later prepend.
    _sender_tags: "bool"
    _steer_possibly_delivered: "bool"
    _responsive_human: "bool"
    _responsive_protected: "bool"
    _directive_user_origin: "bool"
    _turn_provenance_restored: "bool"
    _turn_start_background: "bool"
    _directive_self_wake: "bool"
    _directive_loop_id: "str"
    _directive_loop_gen: "int"
    # The loop whose own cycle this turn is, for its fault counts: the delivered
    # wake's, the one a recovery or requeued wake entry carried
    # (``_recovered_wake``), or a steered wake's this turn took (``steer_queue``).
    _wake_cycle: "tuple[str, int] | None"
    _skill_trigger_text: "str | None"
    _directive_channel_origin: "bool"
    _directive_source_channels: "tuple[str, ...]"
    _directive_owner_origin: "bool"
    _directive_teammate_origin: "Senders"
    _directive_rests_on: "Senders"
    _commands_off: "bool"
    _expansions_off: "bool"
    _recovery_echo_owed: "bool"
    _card_origin: "bool"
    _from_composer: "bool"
    # A refusal of this turn already carries a cron fork offer (``cron_fork_offer``).
    _cron_fork_offered: "bool"
    # Text that is not the person's was steered in (``guide_turn_origin.note_other_voice``).
    _other_voice_steered: "bool"
    _prompt_on_channel: "bool"
    _mirror_reply_only: "bool"
    _goal_checkin: "bool"
    # A job's wake Kiro Crew starts itself (``_run_chat``'s ``_job_wake``).
    _job_wake: "bool"
    _slack_voice: "tuple[str, str, bool] | None"
    _turn_actor: "str"
    _sound_automation: "bool | None"
    # A peer's live send's resolved caller slot key (``_run_chat``'s ``_live_sender_key``).
    _live_sender_key: "str"
    # The ``(server, bot, conversation)`` the turn's channel message came from: a text
    # reply into it goes without asking (``channel_host.reply_grant``). One or none.
    _channel_replies: "set[tuple[str, str, str]]"
    # That key when it vouched as the turn opened, else empty: what a retry carries on,
    # so Trust picked on the creator meanwhile does not speak for this turn's text.
    _vouched_sender: "str"
    # The one its cards' late answers are for (``approval_opener.opener_of``), empty until asked.
    _approval_opener: "str"
    _outside_text: "bool"
    # A listed channel sender's own turn, or a wake-up it set (``_run_chat``'s ``_listed_sender``).
    _listed_sender: "bool"
    # With ``_card_origin``: an untrusted chat app sender's words, not a page's.
    _outside_sender: "bool"
    regenerate_hint: "str"
    _on_consumed: "Callable[[bool], None] | None"
    _on_irreversibly_consumed: "Callable[[], Awaitable[None] | None] | None"
    monitor_completion: "MonitorCompletionHook | None"
    _current_message: "dict | None"
    # The agent started this turn on its own between prompts: it reads the
    # session's pending turn with ``stream_unsolicited`` and sends no prompt.
    _agent_started: "bool"
    # A turn KAS started for a background job: its approvals follow the
    # background-turn mode rule (``tool_approval``).
    _kas_wake: "bool"
    _kas_wake_mark: "tuple[str, tuple[int, int]] | None"
    # The turn's event stream, closed in ``_run_chat``'s ``finally``: while it is
    # open the client holds back the next prompt (``agent_started``).
    _event_stream: "Any"
    # A Stop pressed while this turn was being prepared, owed to the agent's
    # cycle once its stream is open (``agent_started._send_owed_agent_cancel``).
    _agent_cancel_owed: "bool"
    # The event that cancel was sent at; it answered the asks the client held open.
    _agent_cancel_event: "Any"
    _queued_entries: "tuple[dict, ...]"
    # The Kiro Workflows router started this turn with its marker on an idle chat.
    _router_marker: bool
    _message_is_typed: bool

    # State those functions write, or read after the turn rebinds it.
    _acquired: "bool"
    # The embed-pool admission reservation _turn_build_prompt opened for the
    # context build, settled in _turn_settle_debts. None until (and unless) the
    # context-builder branch takes one; set in __init__ so every exit can read it.
    _admission_slot: "Any"
    _activity_after_terminal: "int"
    _allocation_kwargs: "dict[str, Any]"
    # The tab shows a channel guest's conversation (``is_guest_session_key``), whichever agent
    # it names. The guest's next turn runs on this session, or resumes it, and reads what is in
    # it, so the message goes in without what the owner keeps beside the chat. Set at admission.
    _guest_session: "bool"
    # Others read this session: the guest above, or a group whose one session answers every
    # member (``is_shared_session_key``). The message goes in on the minimal build, as the channel's
    # own does, without folder, board, persona or hook output. A group's agent has its tools, so
    # its session still takes what was put into this very chat. Set at admission.
    _shared_session: "bool"
    # This attempt sent its hooks' agentSpawn output (a first prompt) or took the kept-copy
    # arm (``turn_dispatch_gates``). Set in __init__ so every exit can read it.
    _agent_spawn_context_sent: "bool"
    _answer_text: "str"
    _applied_turn_effort: "str"
    _auth_required: "bool"
    _batch_cascade_steered: "bool"
    # This turn went on without an answer to an approval card, and nobody has answered
    # one since: a further card is not waited for (``approval_defer``).
    _approval_deferred: "bool"
    #: The calls the agent makes together, until its next output (``_BATCH_REJECT_CLEARED_BY``).
    _tool_group: object
    #: The card the turn last waited at: ``(request id, future)``.
    _card_waited: "tuple[str, asyncio.Future[str]] | None"
    # The yeses each of this turn's calls had, by tool call id (``approval_defer``).
    _call_yeses: "dict[str, list[tuple[str, LateAnswer]]]"
    #: Set as the turn ends: a card it left open tells no later turn by a steer.
    _over: bool
    #: Nothing of the turn is saved to memory (``external_turns.turn_saves_nothing``).
    _saves_nothing: bool
    _builtin_identity_trusted: "bool"
    _child_lf_warning: "str"
    _compact_after_turn_noticed: "bool"
    _code_channel_turn: "bool"
    _compaction_completed: "bool"
    _compaction_flushed_reply: "bool"
    _compaction_dropped_leak: "bool"
    _compaction_notice_chunks: "list[str]"
    _compaction_started: "bool"
    _compaction_text_offset: "int"
    _consumed_reported: "bool"
    _context_is_new: "bool"
    # The last mid-turn context reading broadcast, as (used, window), and when.
    _live_context_reading: "tuple[int, int] | None"
    _live_context_at: "float"
    _crew_log_actor: "str"
    # No person started this turn: positively known automation (``turn_entry``).
    _turn_is_automation: "bool"
    _crew_log_error: "str"
    _crew_log_sid: "str"
    _crew_log_step: "int"
    _crew_log_step_t0: "float"
    _crew_log_terminal: "dict[Any, Any] | None"
    _crew_log_turn_no: "int"
    _crew_log_turn_open: "bool"
    _current_recovery_provenance: "RecoveryProvenance | None"
    _current_replay_message: "dict[Any, Any] | None"
    #: Rotation method named by the mid-turn notice, else ``""`` (set at admission).
    _rotation_method: "str"
    _declined_grant_notices: "dict[str, str]"
    _deferred_cut_text: "str"
    died_notice: "_TurnDiedNote | None"
    _gave_up: "bool"
    # A job's turn whose engine died: ``failed_job_turns`` starts the turn that goes on.
    _job_turn_cut: "bool"
    _deferred_options_expiry: "bool"
    _deny_override: "DenyOverrideOffer | None"
    # The web term an organisation's ``ask`` rule names for this request, or ""
    # (``web_ask_rule.needs_person``); set with ``_deny_override``.
    _web_ask: "str"
    # No auto-approve answers this request: a card's turn, a held Bot limit, a
    # dangerous cloud command or an organisation's web ``ask``; set with ``_web_ask``.
    _no_auto_approve: "bool"
    # The mode answering this request's turn (``grant_answers.turn_grant``), the cloud
    # services the session already allows it (none while no mode answers), and the kinds a
    # person's yes to its card covers for the session (``override_card``); all set with
    # ``_web_ask``.
    _grant: "str"
    _session_allowed: "frozenset[str]"
    _session_kinds: "tuple[str, ...]"
    # A held Bot limit covers this request (``mate_held_rules``); set with ``_web_ask``.
    _bot_limit_held: "bool"
    # Which rule kept the chat's live Trust or YOLO off this request, for its card, or
    # ""; set with ``_deny_override``.
    _mode_set_aside: "str"
    _dir_consumed_out: "dict[str, str]"
    _dispatch_lock: "Lock"
    _dispatch_lock_held: "bool"
    _drained_merge_contexts: "list[dict[str, Any]]"
    # The sub-agent notices _turn_build_prompt took off the slot's queue, settled or
    # put back in _turn_settle_debts. Set in __init__ so every exit can read it.
    _drained_subagent_notices: "list[str]"
    _empty_verdict_left_prompt_unanswered: "bool"
    _engine_fallback_walk: "EngineFallbackWalk"
    _escalation: "PoisonedConversationEscalation"
    _failed_write_calls: "set[str]"
    _first_turn_history_assembled: "bool"
    _had_empty_response_verdict: "bool"
    _held_after_terminal: "list[Any]"
    _echo_held: "list[tuple[Any, bool]]"
    # Proven compaction notices (``AcpEvent.notice_proven``) held until their
    # compaction reports its end, the first and the latest, and whether the
    # latest compaction has.
    _notices_held: "list[Any]"
    _compaction_end_seen: "bool"
    # Whether non-notice model text streamed since the prompt or the last steer it
    # took in (the adapter's next turn). A result-only replay is possible only while
    # this is false.
    _model_text_streamed: "bool"
    # The first of them the output after it dropped, kept until a compaction's
    # end: a turn that ends with none, or the next compaction's start, shows it
    # (``_settle_held_notices``).
    _notice_dropped: "LLMEvent | None"
    _held_runs: "list[tuple[dict[str, Any], str, int | None, int]]"
    # Harness notice rows ``(content, meta)`` held while a text segment is open,
    # appended by ``_finish_harness_notices``. Set in __init__ so every exit can read it.
    _held_harness_notices: "list[tuple[str, dict[str, Any] | None]]"
    # Rows refused at ``session_events.MAX_HELD_HARNESS_NOTICES``, said at release.
    _held_harness_notices_dropped: "int"
    # Causes of the engine waits this turn already showed (``_on_engine_wait``).
    _engine_waits_shown: "set[str]"
    _incoming_message: "str"
    _interrupted_turn_preamble: "str"
    _irreversible_consumption_reported: "bool"
    _is_monitor_wake: "bool"
    _is_quick_prompt: "bool"
    _is_refusal_retry_turn: "bool"
    _is_synthetic: "bool"
    _jev_route_text: "str"
    _kas_observe: "bool"
    _l1_escalated: "bool"
    _l1_interrupted: "bool"
    _leak_card_posted: "bool"
    _local_turn_marker_generation: "int"
    _member_session_start_pending: "bool"
    _memory_preparation_admitted: "bool"
    _merge_contexts_completed: "bool"
    _message_without_merge_cards: "str"
    _mirror_active_task: "str"
    _mirror_active_task_title: "str"
    # The ``tool_call`` the open step was titled from, so its refinement can rename the
    # step; None when a purpose line titles it.
    _mirror_refinable_call: "LLMEvent | None"
    _mirror_chan: "str | None"
    _mirror_post_ts: "str | None"
    _mirror_stream_ts: "str"
    # ``messages_noted()`` count when the mirror's task stream was opened; None with none open.
    _mirror_stream_messages_noted: "int | None"
    # ``stream_clock()`` reading when the mirror's live task stream opened; 0.0 with none open.
    _mirror_stream_started_at: "float"
    # Held by whatever reads or changes the mirror's stream and running step
    # (``chat_turn/mirror_stream_renewal.py``).
    _mirror_stream_lock: "Lock"
    # The timer renewing the mirror's stream before Slack's 10-minute limit; None until it opens.
    _mirror_stream_renewal: "Task[None] | None"
    _mirror_task_counter: "int"
    _mirror_thread: "str | None"
    # Whether each Slack destination the turn could post into is withheld as an app's
    # link, by (thread, channel), asked at dispatch (``recipient.app_link_verdicts``).
    _slack_link_verdicts: "dict[tuple[str, str], bool]"
    _mirror_stream_tried: "bool"
    _mirror_thinking_ts: "str"
    _mirror_echo_posted: "bool"
    _mirror_owner_told: "bool"
    _msg: "str"
    # Whether this turn's native cards are KAS engine sub-agents (``dashboard.engine_subagent_cards``);
    # ``None`` until the turn's first roster reads it.
    _engine_children: "bool | None"
    # The task each engine dispatch named, by its call id, for its approval card.
    _engine_dispatch_tasks: "dict[str, str]"
    # The opaque key this turn's engine cards carry (``engine_subagent_cards.engine_turn_key``).
    _engine_turn_key: "str"
    _native_card_output: "dict[str, list[str]]"
    _native_card_output_len: "dict[str, int]"
    _native_child_tc: "set[str]"
    _native_result_seen: "set[str]"
    _native_tc_card: "dict[str, str]"
    _native_tracker: "dict[str, dict[Any, Any]]"
    _needs_reinjection: "bool"
    _noticed_leak: "bool"
    _owner_backend: "str | None"
    _owner_host_allowed: "bool"
    _pending_dir_for_digest: "dict[str, str]"
    _pending_dir_tool: "dict[str, str]"
    _pending_input_digest: "dict[str, str]"
    _pending_tool_ids: "dict[str, PostToolIdentity]"
    _pending_tool_inputs: "dict[str, dict | None]"
    _pending_tools: "dict[str, str]"
    _person_steered_turn: "bool"
    # The turn took a steer in and no text followed yet: ``_on_text_chunk`` cuts the
    # open segment before the next text. The number is how many chunks of
    # ``_echo_held`` came before the steer; ``None`` when no cut is owed.
    _steer_break_owed: "int | None"
    # The turn read a notice about side work (``AcpEvent.side_notice``), so the text of the
    # open segment is a whole answer. The flush that saves it next (``_cut_segment``, or a
    # compaction's) marks its row and clears this; new text clears it (``_on_text_chunk``).
    _answer_before_notice: "bool"
    # This attempt ran its UserPromptSubmit fire (``turn_dispatch_gates``). Set in
    # __init__ so a turn that dies before the fire reads False.
    _prompt_hooks_fired: "bool"
    # The permission request being decided had its PreToolUse hooks fired by the
    # gate and they passed; reset at the start of each request's decision.
    _pre_tool_hooks_fired: "bool"
    # The (hook name, note) pairs the request's PreToolUse hooks left for the model
    # (``_fire``), steered once the call is approved; reset with the flag above.
    _pre_tool_hook_notes: "list[tuple[str, str]]"
    # The request being decided is a sub-agent's (its own ``sub_session_id`` or a
    # native child's call): its notes are not steered, since the steer would reach
    # this turn's own session, not the child that asked.
    _pre_tool_hook_note_child: "bool"
    _produced_visible_output: "bool"
    _pending_budget_notice_text: "str | None"
    _provider_budget_banner: "bool"
    _provider_budget_recovery_owned: "bool"
    _provider_has_history: "bool"
    _recovering_compaction: "bool"
    _recovering_infra: "bool"
    _recovering_promise: "bool"
    _queued_own_recovery: "bool"
    _queued_recovery: "tuple[dict[str, Any], _TurnDiedNote | None] | None"
    # The turn is a capped ``/v1/responses`` request's own (``turn_credit_cap.counts``).
    _counts_to_cap: "bool"
    # The same, whether or not the request has a cap.
    _runs_request: "bool"
    # The one continuation of a turn the engine cancelled (``turn_credit_cap``).
    _continues_cancelled: "bool"
    # The row ``turn_marker.land_turn_end`` marked as this turn's end, until the
    # turn queues its own continuation.
    _landed_end_row: "dict[str, Any] | None"
    _recovering_provider_artifact: "bool"
    # Another sender's words were put in front of this turn's prompt (a history
    # replay, a stopped turn's request, an interrupted request, queued notes or merge
    # cards) or reached it while it ran, so the turn does not report as a sub-agent
    # run's agent (``queue_report.turn_reported_agent``).
    _carries_others_words: "bool"
    # The slot's ``_desktop_run`` that this turn's prompt carries.
    _desktop_run_told: "tuple[dict[str, Any], ...]"
    # The desktop panel's ask that this turn's words are of, and the run they started.
    _desktop_began: "tuple[Any, Any] | None"
    _recovery_turn_id: "str"
    _refusal_notices: "list[str]"
    _refusal_notices_settled: "int"
    _refusal_reasons: "list[tuple[str, str]]"
    # The deny cause of a ``_refusal_reasons`` entry that is not a policy verdict,
    # keyed by that entry (``tool_approval._fold_host_refusals`` is the writer).
    _refusal_causes: "dict[tuple[str, str], str]"
    # The ``_refusal_reasons`` entries the transport made past the recovery cap:
    # they mark the turn as refused, and no recovery is owed for them.
    _unowed_refusals: "list[tuple[str, str]]"
    # The open segment a refusal hop dropped (``session_events._on_model_fallback``):
    # its text and the slot's raw copy, until a model writes text after the hop.
    _refused_segment: "tuple[str, str | None, Any, dict[str, str]] | None"
    _repeat_loop: "RepeatLoopTracker"
    # The once-per-turn hint for a shell command KAS could not parse (shell_parse_hint).
    _shell_parse_hint: "ShellParseHint"
    _replay_accepted_this_turn: "bool"
    _replay_admitted_incarnation: "object"
    _replay_pending: "bool"
    _reply_flushed: "bool"
    _reply_mids_snapshot: "list[str] | None"
    _request_prefix_context: "str"
    _responsive_owner: "Task[Any] | None"
    _responsive_recovery: "list[dict[str, str]]"
    _responsive_turn: "ResponsiveTurn"
    _retrying_empty: "bool"
    _rows_before_turn: "frozenset[str]"
    _saw_terminal_event: "bool"
    _saw_text_chunk: "bool"
    _seen_tool_identity: "dict[str, tuple[str, str]]"
    # The tool calls a live YOLO or the chat's Trust approved this turn: the only calls
    # whose confirm-only MCP ask that mode may accept
    # (``grant_answers.elicitation_answered_by``).
    _grant_approved_calls: "set[str]"
    _sel_tool_labels: "dict[str, tuple[str, str]]"
    _send_receipt_selectors: "dict[str, str]"
    _session_deny_waivers: "frozenset[str]"
    #: Built on the turn's first tool call (the provider is known by then).
    _undelivered_watch: "Any"
    _session_stop_gen_at_entry: "int"
    _shell_tool_calls: "set[str]"
    _slim_resume_pending: "bool"
    _span_base_len: "int"
    _span_probe: "str"
    _prompt_segments: "tuple[Any, ...]"
    _spec_hooks: "list[Any]"
    _spec_hooks_cwd: "str | None"
    _spec_hooks_unreadable: "bool | str"
    _stall_command: "str"
    _stall_evidence: "str"
    _stall_status: "StructuredStatus | None"
    _stall_tool_title: "str"
    _status: "str"
    _stop_class: "StopClass"
    _stop_gen_at_entry: "int"
    _stop_gen_turn_start: "Any | int"
    _stop_hook_calls: "list[tuple[str | None, dict]]"
    _stop_hook_calls_left_out: int
    _stop_reason: "str"
    _tcid_collapsed: "set[str]"
    _tcid_first_source: "dict[str, str]"
    _terminal_directive_applied: "bool"
    _held_quiet_calls: "dict[str, list[LLMEvent]]"
    _quiet_repeat: "bool"
    # The text chunks since the turn read a background job's notice after its quiet end,
    # None when it read none. A reply or a tool call takes the quiet end back
    # (``leave_quiet_end``).
    _held_after_job_notice: "list[Any] | None"
    _terminal_directive_kind: "str"
    _terminal_directive_refused: "bool"
    _terminal_directive_text: "str"
    _terminal_directive_tcids: "set[str]"
    _terminal_synthetic: "bool"
    _engine_cancelled: "bool | None"
    _thinkred: "StreamRedactor"
    _slash_withholds_mirror: "bool"
    _this_turn_is_clear: "bool"
    _tool_data: "dict[str, dict[str, Any]]"
    _tool_data_unsaved: "set[str]"
    _tool_data_sent: "dict[str, dict[str, str]]"
    _tool_data_ids: "dict[str, str]"
    _todo_recovery_carried: "bool"
    _todo_sync_rendered: "tuple[tuple[str, str, bool], ...]"
    _transient_recovery_owned: "bool"
    _trusted_prompt_tail: "str | None"
    _ttft_quiet_text: "bool"
    _ttft_t0: "float | None"
    _ttft_visible: "_FirstVisibleClock"
    # Stream open -> the stream's first event of any kind; never started on a turn
    # that opens no timed prompt stream.
    _first_event: "_FirstVisibleClock"
    # The pending first-event notice (``session_events._arm_first_event_notice``).
    _first_event_wait: "TimerHandle | None"
    _turn_billed: "bool"
    _turn_cache_rewrite: "bool"
    _turn_cache_likely: "bool"
    _turn_boundary_set: "bool"
    _turn_cost_usd: "float"
    _turn_credits: "float"
    _turn_elapsed_ms: "int"
    _turn_emitted: "bool"
    _turn_flushed_visible_text: "bool"
    _turn_footer_attached: "bool"
    _turn_is_completion: "bool"
    _turn_landed: "bool"
    _turn_lands: "bool"
    _turn_model: "str"
    _turn_reasoning_effort: "str | None"
    _turn_msg_boundary: "int"
    _turn_native_activity: "bool"
    _turn_priority: "StartPriority"
    _turn_project: "str"
    _turn_refusal: "RefusalInfo | None"
    _turn_start_mid: "str | None"
    _turn_started: "float"
    _turn_stats0: "object"
    _turn_stats_captured: "bool"
    _turn_successful_tool_call_ids: "set[str]"
    _turn_t0: "float"
    _turn_thought: "bool"
    _turn_tool_calls: "int"
    _turn_tool_identities: "list[tuple[str, str, str, bool]]"
    _turn_usage_noted: "bool"
    _turn_usage_persisted: "bool"
    _app_turn_counted: "bool"
    _app_turn_pending: "str"
    _app_turn_replayed: "bool"
    _user_authority_text: "str"
    # A consumed user steer was dropped from ``_user_authority_text`` by its size
    # bound, so a capacity request or count it carried is not there to read. The
    # banner classifier fails open rather than read the truncated authority as
    # proof the keep signal is absent. Bound at turn open so the settle can read
    # it on a turn that consumed no steer.
    _user_authority_overflowed: "bool"
    _user_msg_for_mirror: "str"
    _user_prepend_offset: "int"
    _user_span: "list[int]"
    # The raw text of the stream loop's chunks not fed to ``_wsred`` yet, and the
    # loop callback that sends it once the turn yields (``stream_chunks._send_queued_text``).
    _wire_queue: "list[str]"
    _wire_context: "contextvars.Context | None"
    _wire_send: "asyncio.Handle | None"
    _wsred: "StreamRedactor"
    _wt_coded_this_turn: "bool"
    _wt_deciding_coding: "bool"
    _wt_last_cadence: "float"
    _wt_pending_coding: "set[str]"
    _wt_pending_dropped: "int"
    agent_model: "str"
    # The open reply segment as the chunks that built it; read and written as
    # ``assistant_text`` (the property below), extended by ``append_assistant_text``.
    # Never holds an empty string, so an empty list is the empty segment.
    _assistant_parts: "list[str]"
    chunk_seq: "int"
    client: "Any"
    execution_context: "ExecutionContext | None"
    first_word: "str"
    full_message: "str"
    in_tool_group: "bool"
    is_new: "bool"
    is_slash: "bool"
    kiro_agent: "str | None"
    label: "str"
    memory_store: "str | None"
    needs_conversation_discard: "bool"
    #: (slot, session) Stop counts read before an overflow compaction.
    _overflow_stop_gens: "tuple[int, int]"
    #: Native session whose images are taken out once its process is down.
    strip_images_sid: "str"
    needs_session_reset: "bool"
    owner_agent: "str"
    owner_app: "str"
    private_member: "str"
    prompt_expanded: "bool"
    #: A `$skill` in the message put a skill's text in this prompt.
    skill_expanded: "bool"
    provider_name: "str"
    registered_slot: "_ChatSlot | None"
    resumed: "bool"
    saw_compaction: "bool"
    selected_binding: "tuple[Any, ...]"
    session_key: "str"
    sessions: "Any | None"
    slot_ctx_blocks: "dict[str, int]"
    slot_ctx_omitted: "dict[str, dict[str, Any]]"
    slot_ctx_receipts: "dict[str, dict[str, Any]]"
    slot_ctx_uses: "dict[int, Any]"
    slot_ctx_phase: "str"
    user_typed_len: "int"
    user_typed_message: "str"

    def __init__(
        self,
        *,
        state: "DashboardState",
        slot: "_ChatSlot",
        turn_exit: "_TurnExit",
        message: "str",
        _prompt_depth: "int",
        _attachments: "tuple[str, ...] | list[str]",
        _attachment_meta: "dict[str, list[str]] | None",
        _synthetic_payload: "bool",
        _text_injected: "bool" = False,
        _typed_beside_mention: "str | None" = None,
        _carried_user_segment: "str | None" = None,
        _replay: "frozenset[ReplayFamily]",
        _synthetic_recovery_turn: "bool",
        _replays_completion: "bool",
        _recovery_sender: "str" = "",
        _steer_possibly_delivered: "bool",
        _responsive_human: "bool",
        _responsive_protected: "bool",
        _directive_user_origin: "bool",
        _turn_provenance_restored: "bool",
        _turn_start_background: "bool",
        _directive_self_wake: "bool",
        _directive_loop_id: "str",
        _directive_loop_gen: "int",
        _recovered_wake: "tuple[str, int] | None",
        _skill_trigger_text: "str | None",
        _directive_channel_origin: "bool",
        _directive_owner_origin: "bool",
        _directive_source_channels: "tuple[str, ...]" = (),
        _directive_teammate_origin: "Senders" = (),
        _directive_rests_on: "Senders" = (),
        _commands_off: "bool",
        _expansions_off: "bool",
        _recovery_echo_owed: "bool",
        _card_origin: "bool",
        _from_composer: "bool" = False,
        _prompt_on_channel: "bool" = False,
        _mirror_reply_only: "bool" = False,
        _goal_checkin: "bool" = False,
        _job_wake: "bool" = False,
        _slack_voice: "tuple[str, str, bool] | None" = None,
        _turn_actor: "str",
        _sound_automation: "bool | None",
        _live_sender_key: "str" = "",
        _channel_replies: "frozenset[tuple[str, str, str]]" = frozenset(),
        _approval_opener: "str" = "",
        _outside_text: "bool" = False,
        _listed_sender: "bool" = False,
        _outside_sender: "bool" = False,
        regenerate_hint: "str",
        _on_consumed: "Callable[[bool], None] | None",
        _on_irreversibly_consumed: "Callable[[], Awaitable[None] | None] | None",
        monitor_completion: "MonitorCompletionHook | None",
        _current_message: "dict | None",
        _agent_started: "bool" = False,
        _queued_entries: "tuple[dict, ...]" = (),
        _router_marker: bool = False,
        _message_is_typed: bool = True,
    ) -> None:
        self.state = state
        self.slot = slot
        self.turn_exit = turn_exit
        self.message = message
        self._prompt_depth = _prompt_depth
        self._attachments = _attachments
        self._attachment_meta = _attachment_meta
        self._synthetic_payload = _synthetic_payload
        self._text_injected = _text_injected
        self._mention_typed_words = _typed_beside_mention
        self._typed_for_check = None
        self._carried_user_segment = _carried_user_segment
        self._replay = _replay
        self._synthetic_recovery_turn = _synthetic_recovery_turn
        self._replays_completion = _replays_completion
        self._recovery_sender = _recovery_sender
        self._sender_stamp = ""
        self._sender_tags = False
        self._steer_possibly_delivered = _steer_possibly_delivered
        self._responsive_human = _responsive_human
        self._responsive_protected = _responsive_protected
        self._directive_user_origin = _directive_user_origin
        self._turn_provenance_restored = _turn_provenance_restored
        self._turn_start_background = _turn_start_background
        self._directive_self_wake = _directive_self_wake
        self._directive_loop_id = _directive_loop_id
        self._directive_loop_gen = _directive_loop_gen
        self._wake_cycle = (
            (_directive_loop_id, _directive_loop_gen) if _directive_self_wake else _recovered_wake
        )
        self._skill_trigger_text = _skill_trigger_text
        self._directive_channel_origin = _directive_channel_origin
        self._directive_source_channels = tuple(_directive_source_channels)
        self._directive_owner_origin = _directive_owner_origin
        self._directive_teammate_origin = _directive_teammate_origin
        self._directive_rests_on = _directive_rests_on
        self._commands_off = _commands_off
        self._expansions_off = _expansions_off
        self._recovery_echo_owed = _recovery_echo_owed
        self._card_origin = _card_origin
        self._from_composer = _from_composer
        self._cron_fork_offered = False
        self._other_voice_steered = False
        self._prompt_on_channel = _prompt_on_channel
        self._mirror_reply_only = _mirror_reply_only
        self._goal_checkin = _goal_checkin
        self._job_wake = _job_wake
        self._slack_voice = _slack_voice
        self._turn_actor = _turn_actor
        self._sound_automation = _sound_automation
        self._live_sender_key = _live_sender_key
        self._channel_replies = set(_channel_replies)
        self._approval_opener = _approval_opener
        self._vouched_sender = ""
        self._outside_text = _outside_text
        self._listed_sender = _listed_sender
        self._outside_sender = _outside_sender
        self.regenerate_hint = regenerate_hint
        self._on_consumed = _on_consumed
        self._on_irreversibly_consumed = _on_irreversibly_consumed
        self.monitor_completion = monitor_completion
        self._current_message = _current_message
        self._agent_started = _agent_started
        self._event_stream = None
        self._held_quiet_calls = {}
        self._quiet_repeat = False
        self._agent_cancel_owed = False
        self._prompt_hooks_fired = False
        self._agent_spawn_context_sent = False
        self._guest_session = False
        self._shared_session = False
        self._applied_turn_effort = ""
        self._agent_cancel_event = None
        # No admission reservation until the context-builder branch opens one.
        self._admission_slot = None
        # No mid-turn context reading sent yet (``turn_stats._broadcast_live_context``).
        self._live_context_reading = None
        self._live_context_at = float("-inf")
        self._drained_subagent_notices = []
        self._held_harness_notices = []
        self._held_harness_notices_dropped = 0
        self._engine_waits_shown = set()
        self._first_event = _FirstVisibleClock(None)
        self._first_event_wait = None
        # Text chunks held while the open segment could still be the backend's
        # alternation placeholder, with each one's ``released`` flag: dropped or
        # replayed by ``stream_chunks._settle_echo_hold`` at the segment's end.
        self._echo_held = []
        self._notices_held = []
        self._compaction_end_seen = False
        self._model_text_streamed = False
        self._notice_dropped = None
        self._refused_segment = None
        self._queued_entries = _queued_entries
        self._carries_others_words = False
        # Read when the turn settles, also after a failure before the entry bound them.
        self._current_replay_message = _current_message
        self._interrupted_turn_preamble = ""
        self._desktop_run_told = ()
        self._desktop_began = None
        self._router_marker = _router_marker
        self._message_is_typed = _message_is_typed
        self._approval_deferred = False
        self._tool_group = object()
        self._card_waited = None
        self._call_yeses = {}
        self._over = False
        self._saves_nothing = False

    @property
    def assistant_text(self) -> str:
        """The open reply segment's text.

        A long reply arrives as tens of thousands of chunks, and ``str +=`` on an
        attribute copies the whole prefix on every chunk (CPython's in-place append
        applies only to a local). The chunks are kept as a list instead and joined
        on the first read after an append, which replaces the list with the joined
        text, so each byte is copied once per read rather than once per chunk.
        """
        parts = self.__dict__.get("_assistant_parts")
        if parts is None:
            raise UnboundLocalError(
                "cannot access local variable 'assistant_text' where it is not associated with a value"
            )
        if len(parts) > 1:
            parts[:] = [_join_segments(parts)]
        return parts[0] if parts else ""

    @assistant_text.setter
    def assistant_text(self, value: str) -> None:
        self._assistant_parts = [value] if value else []

    def append_assistant_text(self, chunk: str) -> None:
        """Extend the open segment by *chunk* without copying what it already holds."""
        if chunk:
            self._assistant_parts.append(chunk)

    def leave_quiet_end(self) -> None:
        """Take back the turn's quiet end when a job notice read after it gets output.

        With no output after the notice the quiet end stands: the model read the
        notice and ended quietly again. A later quiet end counts anew.
        """
        if self._held_after_job_notice is None:
            return
        self._held_after_job_notice = None
        self._terminal_directive_applied = False
        self._terminal_directive_kind = ""
        self._terminal_directive_text = ""

    @property
    def has_assistant_text(self) -> bool:
        """Whether the open segment holds any text, without joining its chunks."""
        return bool(self._assistant_parts)

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> object:
            # Only reached for an attribute that was never set. A declared one is a
            # value the turn has not bound yet: raise what reading that local raised.
            if name in _ChatTurn.__annotations__:
                raise UnboundLocalError(
                    f"cannot access local variable {name!r} where it is not associated with a value"
                )
            raise AttributeError(name)
