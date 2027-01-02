"""The ``_ChatSlot`` class: its storage, constructor and member bindings."""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew._facade_bindings import own_methods
from kiro_crew.approval_mode_policy import session_mode_permitted
from kiro_crew.dashboard import deferred_steer
from kiro_crew.dashboard import run_clock as _run_clock
from kiro_crew.dashboard.bot_worker_jobs import note_trust_lost
from kiro_crew.dashboard.chat_trust_restart import clear_own_mode, note_trust_changed
from kiro_crew.dashboard.recovery_replays import RecoveryReplays
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.dashboard.slot_buffers import SlotBufferCoordinator
from kiro_crew.dashboard.slot_projection import SlotProjection
from kiro_crew.dashboard.slot_queue_repository import (
    SlotQueueRepository,
    durable_queue_entries,
    durable_queue_view,
    queue_persist_signature,
)
from kiro_crew.dashboard.state_parts import slot_ladder as _slot_ladder
from kiro_crew.dashboard.state_parts import slot_session as _slot_session
from kiro_crew.dashboard.state_parts import slot_sidebar as _slot_sidebar
from kiro_crew.dashboard.state_parts import slot_todo as _slot_todo
from kiro_crew.dashboard.state_parts import slot_transcript as _slot_transcript
from kiro_crew.dashboard.state_parts import slot_turns as _slot_turns
from kiro_crew.dashboard.state_parts import source_links as _source_links
from kiro_crew.dashboard.state_parts.slot_session import (
    _SLOT_KEY_TITLE_RE,
    NEW_SESSION_TITLE,
    VALID_MEMORY_MODES,
)
from kiro_crew.history import TabFiles
from kiro_crew.messaging.link import is_channel_session_key
from kiro_crew.security.credential_sources import CredentialEvidence

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.drivers.acp_turn_vocab import TurnUsage
    from kiro_crew.dashboard.deferred_approvals import DeferredApproval, LateAnswer
    from kiro_crew.dashboard.git_repo_touches import TouchCandidates
    from kiro_crew.dashboard.late_results import SlotResults
    from kiro_crew.dashboard.live_thinking import LiveThinking
    from kiro_crew.dashboard.steer_retract import SteerClear, SteerRetract
    from kiro_crew.dashboard.transcript_binding import TranscriptBinding
    from kiro_crew.subagent import SubagentDelivery
    from kiro_crew.trust_patterns import GrantDeadline


class _ChatSlot:
    """Independent chat session that runs server-side."""

    __slots__ = (
        "_buffers",
        "_projection",
        "_queue_repository",
        "_source_links_cache",
        "_source_links_revision",
        "_dismissed_source_links",
        "_dismissed_hydrated",
        "_dismissed_txn_depth",
        "_dismissed_txn_pending",
        "source_links_off",
        "_source_links_off_hydrated",
        "_closing",
        "_close_recorded",
        "_handed_over_ids",
        "credential_evidence",
        "segment_raw_text",
        "segment_shown_sha",
        "segment_removed",
        "segment_message_id",
        "key",
        "title",
        "backend",
        "trigger_skills",
        "context_withheld",
        "workflow_launch",
        "app_agent_owner",
        "reply_language",
        "session_title_notice",
        "_model_withheld",
        "_model_withheld_for",
        "served_model",
        "_engine_promoted_model",
        "_session_requested_model",
        "_panel_model_due",
        "_crew_log_previous_sid",
        "_crew_log_previous_undecided",
        "_crew_log_previous_from_mapping",
        "_crew_log_opened_sid",
        "_crew_log_pending_channel",
        "mode",
        "_memory_assignment_from_history",
        "_binding",
        "created_at",
        "_messages",
        "_lazy_window",
        "_lazy_tail",
        "_window_loader_thread",
        "total_messages",
        "_task",
        "_turn_admission_reserved",
        "_desktop_stopping",
        "_desktop_ask",
        "_named_origins",
        "_turn_generation",
        "_run_started_at",
        "_run_started_wall",
        "_run_started_turns",
        "_task_started_at",
        "_task_started_wall",
        "_replaced_turn_started_wall",
        "_turn_lineage",
        "_turns_started",
        "_unstarted_generation",
        "_stopped_generation",
        "_pause_cut_owed",
        "_stopped_turn_ended",
        "_stopped_on",
        "_stop_check",
        "_background_waits",
        "_handoff_generation",
        "_handoff_mark",
        "_unsent_resends",
        "_wake_starting_task",
        "_session_starting",
        "_turn_project_pin",
        "_chunk_seq",
        "event",
        "_pending",
        "_pending_consumers",
        "_pending_release_deferred",
        "_stream_epoch",
        "_stream_handoffs",
        "_queue",
        "_queue_persisted_raw",
        "_queue_commits",
        "_queue_persist_inflight",
        "_queue_persist_owed",
        "_last_enqueue_ts",
        "_approval_futures",
        "_approval_instances",
        "_approval_stopped",
        "_rejection_reasons",
        "_deferred_approvals",
        "_late_answers",
        "_card_answers_out",
        "_cards_refused",
        "_trust_held",
        "_trust_card_scoped",
        "_trust_owner_set",
        "_mode_own_pick",
        "_own_mode",
        "_panel_mode",
        "_trust_scope",
        "_trust_reads_held",
        "_posture_inherited",
        "_member_approval_seeded",
        "_member_approval_from",
        "_trusted_patterns",
        "_trusted_pattern_deadlines",
        "_deny_waivers",
        "_session_approvals",
        "_titled",
        "_title_origin",
        "_title_epoch",
        "_title_refresh_mark",
        "_title_low_signal",
        "_auto_tagged",
        "_title_in_flight",
        "_title_retry_pending",
        "_title_task",
        "_fork_title_spent",
        "_summary_in_flight",
        "_summary_pass_owed",
        "_summary_turn_mark",
        "_summary_turn_generation",
        "_detail_render_lock",
        "_live_thinking",
        "_last_stop_reason",
        "_billed_usage",
        "_max_credits",
        "_credit_stopped",
        "_request_credits",
        "_request_error",
        "_request_unstarted_row",
        "_created_by",
        "_sandboxed_opener",
        "_attribution",
        "_participants",
        "_participants_dropped",
        "_created_by_sid",
        "_saved_created_by",
        "_unconfirmed_creator",
        "_lineage_minted",
        "_workspace_from_bot",
        "_nest_parent",
        "_nest_minted",
        "_reports_to_creator",
        "_work_aggregate",
        "_revived_by",
        "_artifact",
        "_channel_folder_filed",
        "_resumed_count",
        "_hook_continuation_depth",
        "_refusal_recovery_depth",
        "_todo",
        "_todo_overrides",
        "_todo_sync_rendered",
        "_todo_recovery_pending",
        "_todo_rebuild_expected",
        "_mcp_report",
        "_mcp_report_panel",
        "_mcp_report_session_id",
        "_tool_row_sessions",
        "_mcp_banner_shown",
        "_hidden_scratch_notice_shown",
        "_mcp_sign_in_notice_shown",
        "_telemetry_notice_shown",
        "_project_hook_files_notice_shown",
        "_session_notice_marks",
        "_project_hooks_last_shown",
        "_on_message",
        "_on_row",
        "_on_card_event",
        "_dashboard_card_identity",
        "_dashboard_card_exempt",
        "_on_question_retired",
        "_coordinator_approvals",
        "_full_chat_waits",
        "_linked_session_busy",
        "_linked_session_provider",
        "_has_reader_flag",
        "_compacting",
        "_preparing_count",
        "_preparing_texts",
        "_stop_declined_at",
        "_stop_state_raw",
        "_stop_generation",
        "_stop_event_id",
        "_stop_escalated_card_id",
        "_pending_reset_history_key",
        "_pending_reset_clears_cwd",
        "_pending_reset_project_only",
        "_pending_discard_conversation_key",
        "_pending_discard_from_wake",
        "_pending_discard_drops_plan",
        "_pending_model_pick",
        "_eager_spawn_task",
        "_eager_spawn_reported_resume",
        "_eager_spawn_failures",
        "_eager_spawn_retry_at",
        "_approve_for_me_missed_restarts",
        "_prefetch_ttl_task",
        "_dirty_flag",
        "_dirty_gen",
        "_metadata_persist_inflight",
        "_guarded_history_writes",
        "_last_turn_auth_required",
        "_cycle_reached_provider",
        "_preparing_turn",
        "_slack_linked",
        "_slack_channel",
        "_slack_thread_ts",
        "_pending_thread_parent",
        "channel_origin",
        "_channel_runtime_origin",
        "folder_id",
        "_folder_changed",
        "_folder_suggested",
        "pinned",
        "mutes_opened",
        "muted",
        "tags",
        "_hidden_tag_ids",
        "tags_revision",
        "_pending_subagent_failures",
        "_pending_synthesis",
        "_synthesis_armers",
        "_synthesis_inflight",
        "_synthesis_recheck",
        "_synthesis_rechecks",
        "_synthesis_completion_turns",
        "_synthesis_final_turn_ran",
        "_subagent_deliveries_inflight",
        "_reports_held",
        "_held_reports",
        "_person_stops",
        "_subagents_inline_collected",
        "_subagent_delivery_pending",
        "_prompt_busy_retries",
        "_acp_pipe_death_retries",
        "_stale_recovery_retries",
        "_stale_recovery_exhausted_emitted",
        "_tool_stall_retries",
        "_tool_stall_exhausted_emitted",
        "_transient_5xx_retries",
        "_owed_cut_turn",
        "_transient_ladder_started",
        "_transient_ladder_paced",
        "_retry_wait_until",
        "_turn_retries",
        "_infra_retries",
        "_fallback_candidate_idx",
        "_fallback_walked",
        "_fallback_walk_refused",
        "_fallback_walk_server_error",
        "_active_fallback_model",
        "_fallback_primary_model",
        "_fallback_slot_model",
        "_fallback_pick_gen",
        "_fallback_client_pick_epoch",
        "_refusal_fallback_primary",
        "_refusal_fallback_candidate",
        "_refusal_fallback_session_key",
        "_refusal_fallback_attempted",
        "_refusal_pick_gen",
        "_refusal_client_pick_epoch",
        "replays",
        "_model_access_fallback_used",
        "_model_access_swap_unserved",
        "_posttoken_retry_used",
        "_last_turn_structural_terminal",
        "_last_turn_structural_terminal_loop_id",
        "_last_turn_structural_terminal_loop_gen",
        "_last_turn_model_refused_loop_id",
        "_last_turn_model_refused_loop_gen",
        "_last_turn_cause",
        "_prestream_exhausted_cycles",
        "_poisoned_reset_used",
        "_overflow_images_stripped",
        "_session_not_found_retry_used",
        "_empty_response_retries",
        "_empty_episode_productive",
        "_empty_episode_refused",
        "_carried_ttft_clock",
        "_prev_turn_ctx_used",
        "_prev_turn_ctx_session",
        "_prev_turn_ended_at",
        "_promise_only_retries",
        "_compaction_continue_retries",
        "_batch_rejected",
        "_batch_rejected_cause",
        "_compaction_failed_retries",
        "_compaction_fail_streak",
        "_compaction_fail_cooldown_until",
        "color_index",
        "color_hex",
        "color_theme",
        "theme_consent",
        "theme_consent_sha",
        "memory_mode",
        "_pending_memory_mode",
        "_ephemeral",
        "_pending_context",
        "_inflight_merge_contexts",
        "_desktop_run",
        "_deferred_notes",
        "_dropped_note_ids",
        "_app",
        "_grant_stop",
        "_human_seen",
        "_origin",
        "_pending_variants",
        "_regenerate_target",
        "_swap_in_flight",
        "_window_swap_epoch",
        "_window_swap_applying",
        "_lock",
        "forked_from",
        "forked_from_created_at",
        "fork_copy_end_mid",
        "fork_point_mid",
        "fork_point_ts",
        "fork_direction",
        "_fork_lock",
        "_model_pick_lock",
        "_tab_id",
        "_channel_window_mtime",
        "_disk_older_count",
        "_disk_older_generation",
        "_disk_older_durable_count",
        "_disk_older_rotated_rows",
        "_disk_older_chained_rows",
        "_disk_tab_files",
        "_disk_older_rebases",
        "_disk_commits",
        "_disk_edits",
        "_rotation_owed",
        "_rotation_retry_at",
        "_unknown_row_fields_bytes",
        "_disk_window_len",
        "_disk_row_ids",
        "_disk_meta_created_at",
        "_disk_meta_observed",
        "_disk_meta_key",
        "_disk_tail_ts",
        "_frozen_prefix_cache",
        "_append_basis",
        "_disk_left",
        "_late_results",
        "_foreign_reported",
        "_pending_rewrite",
        "_file_changes",
        "_git_repos",
        "_git_repos_evicted",
        "_git_repos_evicted_overflow",
        "_git_repos_seeded",
        "_git_repos_incomplete",
        "_git_repo_touch_overflow",
        "_git_repo_touch_pending",
        "_git_repo_touch_terminal",
        "_git_repo_walk_pending",
        "_git_repo_walk_task",
        "_turn_reply_mids",
        "_file_changes_flush",
        "linked_session_key",
        # Relay-archive marker: an older build ran this slot's turns on a peer
        # crew. See ``dashboard/relay_archive.py``.
        "executor",
        "instance_id",
        "remote_slot",
        # A cron run's transcript reopened from History with nothing to save to.
        "cron_run_read_only",
        "_turn_in_flight_generation",
        "_turn_in_flight_prompt",
        "_turn_in_flight_anchor",
        "_restored_turn_marker",
        "_active_turn_session_key",
        "_active_turn_history_key",
        "_responsive",
        "_side",
        "_acp_client",
        "_last_turn_awaiting_permission",
        "_last_turn_children_announced",
        "_crew_dispatch_notice_turn_gen",
        "_steer_segment_cut",
        "_notice_segment_cut",
        "_compact_command_turn",
        "_owed_segment_cut",
        "_kas_observing",
        "_native_subagent_tracker",
        "_native_subagent_output",
        "_steer_confirmed",
        "_pending_steers",
        "_steer_delivery_ids",
        "_steer_send_ids",
        "_steer_user_origin",
        "_steer_channel_origin",
        "_steer_owner_origin",
        "_steer_teammate_origin",
        "_turn_channel_narrowed",
        "_turn_out_of_memory",
        "_app_rows_end",
        "_turn_foreign_steered",
        "_turn_steered",
        "_turn_takes_completion_steer",
        "_completion_steers",
        "_turn_took_final_completion_steer",
        "_turn_mode_opener",
        "_running_turn",
        "_others_wrote",
        "_yolo_creator",
        "_wake_foreign_wrote",
        "_cron_opener",
        "_wake_mark_restored",
        "_wake_card_wrote",
        "_turn_job_wake",
        "_wake_foreign_writes",
        "_turn_channel_origin",
        "_turn_run_from_channel",
        "_turn_user_sent",
        "_turn_person_asked",
        "_run_automation_started",
        "_turn_owner_sent",
        "_turn_teammate_sent",
        "_turn_teammate_who",
        "_turn_contributors",
        "_row_senders",
        "_sender_rows",
        "_turn_steer_holds",
        "_turn_pre_steer",
        "_turn_goal_checkin",
        "_turn_agent_started",
        "_turn_kas_wake_sid",
        "_job_wake_read",
        "_kas_typed_mark",
        "_turn_wrote_text",
        "_turn_row",
        "_asked_words",
        "_typed_for_check",
        "_steer_admissions",
        "_steer_decision_strips",
        "_steer_possibly_delivered",
        "_steer_rpc_in_flight",
        "_native_steer_in_flight",
        "_steer_retract",
        "_steer_clear",
        "_steer_audience_fences",
        "_steer_audience_fence_holders",
        "_deferred_steers",
        "_answers_saving",
        "_answers_kept",
        "_deferred_steer_receipts",
        "_deferred_steer_delivered",
        "_deferred_steer_injected",
        "_deferred_steer_ended_gen",
        "_deferred_flush_task",
        "_deferred_flush_dirty",
        "_steer_attachment_meta",
        "_steer_act_now",
        "_steer_automation",
        "_wait_state",
        "_end_wait_request",
        "_end_wait_by",
        "_wait_last_ping",
        "_wait_steer_baseline",
        "_wait_queue_seen",
        "_wait_contested",
        "_question_pending",
        "_embed_question_polled_at",
        "_welcomed_agent",
        "_welcome_preview",
        # Sidebar-row memos (``dashboard/slot_row_memo.py``); ``None`` means no memo.
        "_row_summary_memo",
        "_row_redacted_memo",
        "_row_links_memo",
        "_slot_links_memo",
        # When its last reply came, if that may hand the owner a command
        # (``dashboard/run_yourself_fence.py``).
        "_run_yourself_ts",
        # The pictures its Bot drew for commands (``dashboard/command_pictures.py``).
        "_command_pictures",
        # A per-slot record kept outside the slot (the code-channel sender record)
        # holds it weakly, so a closed slot is freed with everything it carries.
        "__weakref__",
    )

    # Initialised by state_parts/source_links.py.
    _projection: SlotProjection
    _source_links_revision: int
    _source_links_cache: tuple[tuple[int, int, int], list[dict]] | None
    _dismissed_source_links: set[str]
    _dismissed_hydrated: bool
    _dismissed_txn_depth: int
    _dismissed_txn_pending: set[str]
    source_links_off: bool
    _source_links_off_hydrated: bool
    # Initialised by state_parts/slot_transcript.py; see dashboard/slot_row_memo.py.
    _row_summary_memo: tuple[Any, ...] | None
    _row_redacted_memo: tuple[Any, ...] | None
    _row_links_memo: tuple[list[dict], list[dict]] | None
    _slot_links_memo: tuple[Any, ...] | None
    _run_yourself_ts: str | None
    _command_pictures: dict[str, Any]

    # Initialised by state_parts/slot_sidebar.py.
    _artifact: str
    _channel_folder_filed: bool
    folder_id: str
    _folder_changed: bool
    _folder_suggested: bool
    pinned: bool
    mutes_opened: bool
    muted: bool
    tags: list[str]
    _hidden_tag_ids: list[str]
    tags_revision: str
    color_index: int | None
    color_hex: str | None
    color_theme: str
    theme_consent: bool
    theme_consent_sha: str | None

    # Initialised by state_parts/slot_todo.py.
    _todo: dict[str, Any] | None
    _todo_overrides: dict[str, dict[str, Any]]
    _todo_sync_rendered: tuple[tuple[str, str, bool], ...]
    _todo_recovery_pending: bool
    _todo_rebuild_expected: bool

    # Initialised by state_parts/slot_session.py.
    backend: str
    trigger_skills: tuple[str, ...] | None
    context_withheld: frozenset[str]
    workflow_launch: str
    app_agent_owner: str
    reply_language: str
    session_title_notice: dict[str, str] | None
    _welcomed_agent: str
    _welcome_preview: tuple[str, str, str, str]
    _model_withheld: bool
    _model_withheld_for: str
    _session_requested_model: str | None
    _panel_model_due: bool
    _crew_log_previous_sid: str
    _crew_log_previous_undecided: bool | None
    _crew_log_previous_from_mapping: bool
    _crew_log_opened_sid: str
    _crew_log_pending_channel: bool
    served_model: str
    _engine_promoted_model: str
    _memory_assignment_from_history: bool
    _binding: TranscriptBinding
    executor: str
    instance_id: str
    remote_slot: str
    cron_run_read_only: bool
    created_at: str
    _titled: bool
    _title_origin: str
    _title_epoch: int
    _title_refresh_mark: int
    _title_low_signal: bool
    _auto_tagged: bool
    _title_in_flight: bool
    _title_task: asyncio.Task[None] | None
    _title_retry_pending: bool
    _fork_title_spent: bool
    _summary_in_flight: bool
    _summary_pass_owed: bool
    _detail_render_lock: asyncio.Lock
    _live_thinking: LiveThinking
    _summary_turn_mark: int
    _summary_turn_generation: int
    _last_stop_reason: str
    _billed_usage: TurnUsage | None
    _max_credits: float | None
    _credit_stopped: bool
    _request_credits: float
    _request_error: str | None
    _request_unstarted_row: str | None
    _created_by: str
    _sandboxed_opener: str
    _attribution: Any
    _participants: list[dict[str, Any]]
    _participants_dropped: dict[str, Any]
    _created_by_sid: str
    _saved_created_by: str
    _unconfirmed_creator: str
    _lineage_minted: bool
    _workspace_from_bot: bool
    _nest_parent: str
    _nest_minted: bool
    _reports_to_creator: bool
    _work_aggregate: dict[str, Any] | None
    _revived_by: str
    _mcp_report: dict[str, Any] | None
    _mcp_report_panel: dict[str, Any] | None
    _mcp_report_session_id: str
    _tool_row_sessions: dict[str, str]
    _mcp_banner_shown: dict[str, tuple[str, int, str]]
    # Whether this chat already showed the hidden-scratch-folder start notice in
    # this gateway run; in memory only, so a restart shows it once more.
    _hidden_scratch_notice_shown: bool
    # Whether this chat has shown its "waiting for a sign-in" notice during this
    # gateway run; in memory only. After a restart a row still among the chat's
    # restored rows keeps a server it names from being named again here.
    _mcp_sign_in_notice_shown: bool
    # A mark of the last KAS telemetry notice this chat showed, "" for none; saved
    # on the metadata line, so a restart does not show the same notice again.
    _telemetry_notice_shown: str
    # A mark of the project folder and hook-file names whose withheld-files notice
    # this chat last showed, "" for none; saved on the metadata line like the above.
    _project_hook_files_notice_shown: str
    # Marks of the session-start spec notices this chat showed, oldest first
    # (``dashboard.session_notice_marks``); saved on the metadata line.
    _session_notice_marks: list[str]
    # Per folder, the project-hooks state this chat last showed, or a click in its
    # own card (``turn_spec_hooks._surface_kas_project_hooks``); memory only.
    _project_hooks_last_shown: dict[str, Any]
    _pending_reset_history_key: str | None
    _pending_reset_clears_cwd: bool
    _pending_reset_project_only: bool
    _pending_discard_conversation_key: str | None
    _pending_discard_from_wake: bool
    _pending_discard_drops_plan: bool
    _pending_model_pick: Any
    _eager_spawn_task: asyncio.Task[None] | None
    _eager_spawn_reported_resume: bool
    _eager_spawn_failures: int
    _eager_spawn_retry_at: float
    _approve_for_me_missed_restarts: int
    _prefetch_ttl_task: asyncio.Task[None] | None
    _slack_linked: bool
    _slack_channel: str
    _slack_thread_ts: str
    #: ``(channel, thread_ts, parent text)`` of the Slack thread this new session
    #: joined (``chat_slack._seed_thread_parent``), handed to each prompt built
    #: until the session holds a reply, then dropped.
    _pending_thread_parent: tuple[str, str, str] | None
    _pending_memory_mode: str | None
    _app: str
    #: In an app's own chat, why its grant ran no turn at the latest turn's admission.
    _grant_stop: str
    _human_seen: bool
    _origin: str
    forked_from: str | None
    forked_from_created_at: str
    fork_copy_end_mid: str | None
    fork_point_mid: str | None
    fork_point_ts: str | None
    fork_direction: str | None
    _fork_lock: asyncio.Lock
    _model_pick_lock: asyncio.Lock
    _tab_id: str
    channel_origin: bool
    _channel_runtime_origin: bool

    # Initialised by state_parts/slot_turns.py.
    _turn_in_flight_generation: int
    _turn_in_flight_prompt: dict[str, Any] | None
    _turn_in_flight_anchor: dict[str, str] | None
    # What a restore found in a marker that outlived its process, kept after the
    # marker itself is cleared (``slot_persistence.turn_marker``); None otherwise.
    _restored_turn_marker: dict[str, Any] | None
    _buffers: SlotBufferCoordinator
    _queue_repository: SlotQueueRepository
    _closing: int
    _close_recorded: bool
    _handed_over_ids: frozenset[str] | None
    credential_evidence: CredentialEvidence
    segment_raw_text: str | None
    segment_shown_sha: Any  # a ``hashlib.sha256()`` object
    segment_removed: dict[str, str]
    segment_message_id: str
    _task: asyncio.Task[Any] | None
    _turn_admission_reserved: bool
    #: A Stop still ends what this chat's desktop request started (``desktop_run_end``).
    _desktop_stopping: bool
    #: The desktop panel's newest ask of this chat, until its words' turn (``desktop_run.Ask``).
    _desktop_ask: Any
    #: The local ``host:port`` the owner named here, each after the session key that the chat
    #: had then (``named_addresses``).
    _named_origins: tuple[tuple[str, str], ...]
    _turn_generation: int
    # ``run_clock.now()`` when the first turn of the running run started, or
    # None between runs; the run's final ``chat_done`` reads and clears it.
    _run_started_at: float | None
    # ``run_clock.wall_now()`` read with ``_run_started_at``: the epoch second the
    # run started, which the row carries as ``run_started_ts``.
    _run_started_wall: float | None
    # ``_turns_started`` when ``_run_started_at`` was stamped. While the two are
    # equal no turn of the run has passed the dispatch gates yet.
    _run_started_turns: int
    # ``run_clock.now()`` when the task holding the slot was set, or None.
    _task_started_at: float | None
    # ``run_clock.wall_now()`` read with ``_task_started_at``.
    _task_started_wall: float | None
    # :meth:`turn_started_wall` of the task the ``task`` setter last replaced: the
    # start that task's own retry keeps.
    _replaced_turn_started_wall: float | None
    # ``(generation, first generation)`` of a dispatch that retried the turn
    # before it (``queue_drain``); read through :meth:`_turn_lineage_generation`.
    _turn_lineage: tuple[int, int]
    _turns_started: int
    _unstarted_generation: int
    _stopped_generation: int
    _pause_cut_owed: bool
    _stopped_turn_ended: bool
    _stopped_on: Callable[[], object | None] | None
    _stop_check: Callable[[], bool] | None
    _background_waits: int
    _handoff_generation: int
    _handoff_mark: asyncio.Future[None] | None
    _unsent_resends: tuple[dict[str, Any], str, dict[str, Any]] | None
    _wake_starting_task: asyncio.Task[Any] | None
    _session_starting: bool
    _turn_project_pin: tuple[int, str, str] | None
    _chunk_seq: int
    event: asyncio.Event
    _pending: list[dict[str, str]]
    _pending_consumers: int
    _pending_release_deferred: bool
    _stream_epoch: int
    _stream_handoffs: dict[int, list[dict[str, str]]]
    _queue: list[dict[str, Any]]
    _queue_persisted_raw: str
    _queue_commits: int
    _queue_persist_inflight: bool
    _queue_persist_owed: bool
    _last_enqueue_ts: str
    _approval_futures: dict[str, asyncio.Future[str]]
    _approval_instances: dict[str, tuple[asyncio.Future[str], str]]
    _approval_stopped: set[str]
    _rejection_reasons: dict[str, tuple[asyncio.Future[str], str]]
    _deferred_approvals: dict[str, DeferredApproval]
    _late_answers: dict[str, LateAnswer]
    _card_answers_out: int
    _cards_refused: int
    _trust_held: bool
    _trust_card_scoped: bool
    _trust_owner_set: bool
    _mode_own_pick: bool
    _own_mode: str
    _panel_mode: str | None
    _trust_scope: str
    _trust_reads_held: bool
    _posture_inherited: bool
    _member_approval_seeded: bool
    _member_approval_from: str | None
    _trusted_patterns: set[str]
    _trusted_pattern_deadlines: dict[str, GrantDeadline]
    _deny_waivers: set[str]
    _session_approvals: set[str]
    _hook_continuation_depth: int
    _refusal_recovery_depth: int
    _on_message: Callable[[str, dict], None] | None
    _on_row: object | None
    _on_card_event: object | None
    _dashboard_card_identity: str
    _dashboard_card_exempt: bool
    _on_question_retired: object | None
    _coordinator_approvals: Callable[[str], list[dict]] | None
    _full_chat_waits: Callable[[str], bool] | None
    _linked_session_busy: Callable[[str], bool] | None
    _linked_session_provider: Callable[[str], object | None] | None
    _has_reader_flag: bool
    _compacting: bool
    _preparing_count: int
    _preparing_texts: list[tuple[str, str]]
    _stop_declined_at: float
    _stop_state_raw: str
    _stop_generation: int
    _stop_event_id: str | None
    _stop_escalated_card_id: str | None
    _last_turn_auth_required: bool
    _cycle_reached_provider: bool
    _preparing_turn: Any
    _subagent_delivery_pending: dict[str, list[SubagentDelivery]]
    _pending_context: list[dict[str, Any]]
    _inflight_merge_contexts: list[dict[str, Any]]
    # What fast desktop runs did, until a prompt carried it (``desktop_run``).
    _desktop_run: tuple[dict[str, Any], ...]
    _deferred_notes: list[dict[str, Any]]
    _dropped_note_ids: set[str]
    _pending_variants: list[dict]
    # ``chat_turn.regenerate_swap.RegenerateTarget`` while a Regenerate turn runs.
    _regenerate_target: Any
    # Bumped under the transcript lock by each committed Regenerate swap, and
    # the swap memory does not show yet (``slot_persistence.write_guards``):
    # a save whose window copy predates the swap re-takes it.
    _window_swap_epoch: int
    # A Regenerate swap is between its snapshot and its memory update: the
    # window's front trim waits (``slot_transcript.append``).
    _swap_in_flight: bool
    _window_swap_applying: Any
    _lock: asyncio.Lock
    _file_changes: list[dict[str, Any]]
    _git_repos: list[str]
    _git_repos_evicted: list[str]
    _git_repos_evicted_overflow: int
    _git_repos_seeded: bool
    _git_repos_incomplete: bool
    _git_repo_touch_overflow: bool
    _git_repo_touch_pending: dict[str, TouchCandidates]
    _git_repo_touch_terminal: dict[str, str]
    _git_repo_walk_pending: list[str]
    _git_repo_walk_task: asyncio.Task[None] | None
    _turn_reply_mids: list[str]
    _file_changes_flush: asyncio.Future[None] | None
    linked_session_key: str
    _active_turn_session_key: str
    _active_turn_history_key: str
    _responsive: Any
    _side: SideState | None
    _acp_client: None
    _last_turn_awaiting_permission: bool
    _last_turn_children_announced: bool
    #: The ``_turn_generation`` a Crew Mode dispatch notice was last written for
    #: (``crew_dispatch_notice``). One notice per person turn: the first
    #: successful ``session_create`` of a turn stamps this, and the rest of that
    #: turn's dispatches see the generation already stamped and write nothing.
    #: ``-1`` means none written yet; in-memory only, so a restart starts fresh.
    _crew_dispatch_notice_turn_gen: int
    _question_pending: dict[str, dict]
    _embed_question_polled_at: float | None

    # Initialised by state_parts/slot_ladder.py.
    _pending_subagent_failures: list[str]
    _pending_synthesis: bool
    _synthesis_armers: set[str]
    _synthesis_inflight: bool
    _synthesis_recheck: asyncio.TimerHandle | None
    _synthesis_rechecks: int
    _synthesis_completion_turns: int
    _synthesis_final_turn_ran: bool
    _subagent_deliveries_inflight: int
    _reports_held: bool
    _held_reports: list[dict[str, Any]]
    _person_stops: int
    _subagents_inline_collected: set[str]
    _prompt_busy_retries: int
    _acp_pipe_death_retries: int
    _stale_recovery_retries: int
    _tool_stall_retries: int
    _stale_recovery_exhausted_emitted: bool
    _tool_stall_exhausted_emitted: bool
    _transient_5xx_retries: int
    _owed_cut_turn: tuple[str, str]
    _transient_ladder_started: float
    _transient_ladder_paced: bool
    _retry_wait_until: float
    _turn_retries: dict[str, int]
    _infra_retries: int
    _fallback_candidate_idx: int
    _fallback_walked: list[str]
    _fallback_walk_refused: bool
    _fallback_walk_server_error: bool
    _active_fallback_model: str
    _fallback_primary_model: str
    _fallback_slot_model: str
    _fallback_pick_gen: int
    _fallback_client_pick_epoch: int
    _refusal_fallback_primary: str
    _refusal_fallback_candidate: str
    _refusal_fallback_session_key: str
    _refusal_fallback_attempted: bool
    _refusal_pick_gen: int
    _refusal_client_pick_epoch: int
    replays: RecoveryReplays
    _model_access_fallback_used: bool
    _model_access_swap_unserved: bool
    _posttoken_retry_used: bool
    _last_turn_structural_terminal: bool
    _last_turn_structural_terminal_loop_id: str
    _last_turn_structural_terminal_loop_gen: int
    _last_turn_model_refused_loop_id: str
    _last_turn_model_refused_loop_gen: int
    _last_turn_cause: str
    _prestream_exhausted_cycles: float
    _poisoned_reset_used: bool
    _overflow_images_stripped: bool
    _session_not_found_retry_used: bool
    _empty_response_retries: int
    _empty_episode_productive: bool
    _empty_episode_refused: bool
    _carried_ttft_clock: Any
    _prev_turn_ctx_used: int
    _prev_turn_ctx_session: str
    _prev_turn_ended_at: float
    _promise_only_retries: int
    _compaction_continue_retries: int
    _batch_rejected: bool
    _batch_rejected_cause: str
    _compaction_failed_retries: int
    _compaction_fail_streak: int
    _compaction_fail_cooldown_until: float
    _steer_segment_cut: Callable[[], None] | None
    _notice_segment_cut: Callable[[], None] | None
    _compact_command_turn: bool
    _owed_segment_cut: Callable[[], None] | None
    _kas_observing: bool
    _native_subagent_tracker: dict[str, dict[str, Any]]
    _native_subagent_output: dict[str, list[str]]
    _steer_confirmed: set[str]
    _pending_steers: list[str]
    _steer_delivery_ids: dict[str, str]
    _steer_send_ids: dict[str, str]
    _steer_user_origin: dict[str, bool]
    _steer_channel_origin: dict[str, bool]
    _steer_owner_origin: dict[str, bool]
    _steer_teammate_origin: dict[str, tuple[str, ...]]
    _turn_channel_narrowed: bool
    _turn_out_of_memory: bool
    _app_rows_end: bool
    _turn_foreign_steered: bool
    _turn_steered: bool
    _turn_takes_completion_steer: bool
    _completion_steers: list[Any]
    _turn_took_final_completion_steer: bool
    _turn_mode_opener: bool
    _running_turn: Any
    _others_wrote: bool
    #: The chat whose agent created this one (``yolo_lineage``). Memory only.
    _yolo_creator: "weakref.ref[Any] | None"
    _wake_foreign_wrote: bool
    _cron_opener: str
    _wake_mark_restored: bool
    _wake_card_wrote: bool
    _turn_job_wake: bool
    _wake_foreign_writes: int
    _turn_channel_origin: bool
    _turn_run_from_channel: bool
    _turn_user_sent: bool
    _turn_person_asked: bool
    # True until a turn or steer not positively established as automation runs.
    # The final ``chat_done`` reports and resets it as ``automation_started``.
    _run_automation_started: bool
    _turn_owner_sent: bool
    _turn_teammate_sent: bool
    #: Who sent the running teammate turn's words (``turn_sender.Senders``): its
    #: rights hold only while each is still admitted (``deny_override.turn_is_owners``).
    _turn_teammate_who: tuple[str, ...]
    #: Every teammate whose words the running turn runs, whoever opened it: its mode
    #: holds only while each is still admitted (``deny_override.turn_follows_chat_mode``).
    _turn_contributors: tuple[str, ...]
    #: Who each row's turn rested on, by the row's ``mid`` (``turn_sender.note_row``).
    _row_senders: dict[str, tuple[str, ...]]
    #: The ``mid`` of each row that opened an untrusted sender's turn (``card_send``).
    _sender_rows: dict[str, None]
    #: The running turn's steers whose delivery is still open, and its marks before the
    #: first (``turn_sender.steer_reached``): a refused one takes back only its own
    #: senders; a settled one folds into those marks.
    _turn_steer_holds: dict[object, list[Any]]
    _turn_pre_steer: tuple[bool, bool, tuple[str, ...], tuple[str, ...]] | None
    #: The turn running now is one of a Bot's own check-ins (``goal_reminder.fire``).
    _turn_goal_checkin: bool
    #: The turn running now is one the agent started on its own between prompts
    #: (``chat_turn.agent_started``); its assistant rows carry ``meta.origin``.
    _turn_agent_started: bool
    # The ACP session of a turn KAS started for a background job, else "": its
    # reply row names why (``agent_started.agent_origin_meta``).
    _turn_kas_wake_sid: str
    # A Bot's last typed turn's wake mark (``background_tasks.note_typed_turn``).
    _kas_typed_mark: "tuple[str, tuple[int, int]] | None"
    #: The job's wake the queue last let go first (``chat_turn.agent_started``).
    _job_wake_read: "object | None"
    #: The turn running now has streamed reply text (``chat_turn.stream_chunks``);
    #: ``POST /api/session-directive`` reports it to the directive tool.
    _turn_wrote_text: bool
    #: The row the running turn answers (its frozen ``_current_replay_message``);
    #: ``shared_crew.decisions.running_turn_initiator`` reads it.
    _turn_row: dict[str, Any] | None
    #: What the person typed for the last prompt sent, kept in this process for a retry of
    #: it (``turn_own_words.with_asked_words``), or ``""``.
    _asked_words: str
    #: The last turn's ``_typed_for_check``, kept in this process for a Continue of it.
    _typed_for_check: "str | None"
    _steer_admissions: dict[str, dict]
    _steer_decision_strips: dict[str, dict]
    _steer_possibly_delivered: set[str]
    _steer_rpc_in_flight: set[str]
    #: Native-card ids with a /question/steer delivery in flight (handlers/slot_question).
    #: A SEPARATE set, never on the card's pending record, so a steer claim is never
    #: serialized out through GET .../question or a question_card broadcast.
    _native_steer_in_flight: set[str]
    _steer_retract: SteerRetract | None
    _steer_clear: SteerClear | None
    _steer_audience_fences: dict[str, dict]
    _steer_audience_fence_holders: dict[str, int]
    #: Steers held for the next tool boundary and the receipts of settled ones
    #: (``dashboard.deferred_steer``).
    _deferred_steers: list[Any]
    #: Decision-card answers being saved before the turn or the queue takes them
    #: (``dashboard.decision_cards_busy.save_answer``).
    _answers_saving: list[dict[str, Any]]
    #: Which place answers for each waiting answer (``dashboard.decision_cards_kept``): the
    #: card store while its card's record does, so a save leaves it off the first line, and
    #: ``None`` once this chat's own file does. Replaced whole, never changed while it is read.
    _answers_kept: dict[tuple[str, Any], Any]
    _deferred_steer_receipts: dict[str, dict[str, Any]]
    #: Ids of held steers marked delivered before their injection; the teardown
    #: requeue skips them, so none runs a second time.
    _deferred_steer_delivered: dict[str, str]
    #: Id -> text of every held steer injected at a boundary, marked or not, while its
    #: text may still be pending; a hard stop reads it to tell the sender.
    _deferred_steer_injected: dict[str, str]
    #: The turn generation whose hand-off has begun: nothing is held for it any more.
    _deferred_steer_ended_gen: int
    #: The one running boundary flush (``dashboard.deferred_steer.schedule_flush``).
    _deferred_flush_task: Any
    #: A boundary arrived while that flush ran: it runs one more pass when it finishes.
    _deferred_flush_dirty: bool
    _steer_attachment_meta: dict[str, dict[str, Any]]
    _steer_act_now: set[str]
    _steer_automation: dict[str, dict]
    _wait_state: dict | None
    _end_wait_request: str | None
    _end_wait_by: str
    _wait_last_ping: float
    _wait_steer_baseline: float
    _wait_queue_seen: frozenset[str]
    _wait_contested: bool

    # Initialised by state_parts/slot_transcript.py.
    _messages: list[dict[str, Any]]
    _lazy_window: Callable[[_ChatSlot], None] | None
    _lazy_tail: list[dict[str, Any]] | None
    _window_loader_thread: int | None
    total_messages: int
    _resumed_count: int
    _dirty_flag: bool
    _dirty_gen: int
    _metadata_persist_inflight: int
    _guarded_history_writes: set[Any]
    _channel_window_mtime: float
    _disk_older_count: int
    _disk_older_generation: int
    _unknown_row_fields_bytes: int
    _disk_older_durable_count: int
    _disk_older_rotated_rows: int
    _disk_older_chained_rows: int
    _disk_tab_files: TabFiles
    _disk_older_rebases: int
    _disk_commits: int
    _disk_edits: int
    _rotation_owed: bool
    _rotation_retry_at: float
    _disk_window_len: int
    _disk_row_ids: list[tuple[str | None, str | None]] | None
    _disk_tail_ts: str | None
    # The prefix entry is its text, or ``(offset, size[, crc, msgs])`` in the file.
    _frozen_prefix_cache: tuple[float, int, int, str | tuple[int | None, ...], list[str]] | None
    _append_basis: tuple[str, tuple[int, int, int, int], int, str, list[bytes], int] | None
    _disk_left: tuple[str, tuple[int, int, int, int], str] | None
    _late_results: SlotResults
    _foreign_reported: frozenset[int]
    _pending_rewrite: bool

    def __init__(
        self,
        key: str,
        title: str = "",
        agent: str = "",
        workspace: str = "default",
        model: str = "",
        mode: str = "",
        memory_mode: str = "persistent",
        ephemeral: bool = False,
        reasoning_effort: str = "",
    ) -> None:
        self.key = key
        self.title = title or key
        _slot_session.init_session_fields(self)
        self._binding.agent, self._binding.workspace = agent, workspace
        # Not through the property: a model a tab is born with is not a choice (``model_set``).
        self._binding.model = model
        # The same for the effort a tab is born with (a favorite's level).
        self._binding.reasoning_effort = reasoning_effort
        # "" = default chat; app workers may carry their own mode (apps/seams.py)
        self.mode = mode
        _slot_turns.init_turns_fields(self)
        _slot_transcript.init_transcript_fields(self)
        _source_links.init_source_links_fields(self)
        _slot_sidebar.init_sidebar_fields(self)
        _slot_todo.init_todo_fields(self)
        _slot_ladder.init_ladder_fields(self)
        if memory_mode not in VALID_MEMORY_MODES:
            raise ValueError(
                f"invalid memory_mode {memory_mode!r}, must be one of {VALID_MEMORY_MODES}"
            )
        self.memory_mode: str = memory_mode
        self._ephemeral: bool = ephemeral  # Incognito mode: no memory writes
        # The ``created_at`` of the on-disk metadata line this slot LAST
        # OBSERVED (at restore or at its own save). This is the session file's
        # identity: ``delete_session`` removes the file and a later writer
        # (e.g. a channel/cron ``append_off_loop``) creates a FRESH one with a
        # new ``created_at``, so a pending save comparing the current on-disk
        # value against this field can tell "the same file I knew" from "a
        # different file born after my session was permanently deleted" — the
        # delete-won guard in ``_save_slot_to_history`` refuses to merge the
        # deleted window into the latter. Empty means "never observed a disk
        # identity" (fresh slot), which the guard treats as no evidence.
        self._disk_meta_created_at: str = ""
        # Whether this slot has OBSERVED its transcript's metadata on disk at
        # all — set wherever ``_disk_meta_created_at`` is recorded (hydrate
        # sites and committed saves). Legacy metadata carries no
        # ``created_at``, which leaves the identity string above EMPTY even
        # though the file was genuinely observed; without this bit the
        # delete-won guard would read that empty identity as "fresh slot, no
        # evidence" and let a save racing a permanent delete recreate the
        # deleted transcript. The bit supplies the missing-file witness for
        # legacy sessions; the identity COMPARISON still requires a non-empty
        # ``created_at`` on both sides.
        self._disk_meta_observed: bool = False
        # The transcript key under which the identity above was observed. The
        # delete witnesses resolve the CURRENT write target with
        # ``slot_history_key(slot)``, which can drift to a different file than
        # the one observed (a cron-born slot whose ``linked_session_key``
        # lapses falls back to the ``dashboard:`` spelling). When this recorded
        # key differs from the current target, the observed identity
        # describes a different file, so a ``created_at`` mismatch is "different
        # file", not "deleted and recreated". Empty means the
        # observation predates this field; the guards then keep prior behavior.
        self._disk_meta_key: str = ""

    @property
    def created_at_for_new_record(self) -> str:
        """``created_at`` while this slot has never seen its transcript on disk, else "".

        A record the slot's agent selection creates carries it, so a new chat has one
        creation time. Once the slot has seen its file, that file's time is the
        identity the delete guards compare, and a record recreated after a delete
        must not take it back.
        """
        if self._disk_meta_created_at or self._disk_meta_observed:
            return ""
        return self.created_at

    @property
    def project(self) -> str:
        """The session's project directory, held in the binding aliases share.

        Live slots on one transcript run one session with one working directory, so
        they hold one value: a write on any of them is the group's write
        (``dashboard/transcript_binding.py``).
        """
        return self._binding.project

    @project.setter
    def project(self, value: str) -> None:
        from kiro_crew.dashboard.transcript_binding import write_project

        write_project(self._binding, value)

    @property
    def _project_picked(self) -> bool:
        """Whether a person picked the project, held in the binding beside it.

        A Bot worker keeps a picked project instead of moving to the Bot's worktree
        (``crewmate_worktree_scope``). Any write that changes the project clears it.
        """
        return self._binding.picked

    @_project_picked.setter
    def _project_picked(self, value: bool) -> None:
        self._binding.picked = value

    @property
    def autocompact_pct(self) -> float | None:
        """The session's compaction threshold override, held in the binding aliases share."""
        return self._binding.autocompact_pct

    @autocompact_pct.setter
    def autocompact_pct(self, value: float | None) -> None:
        self._binding.autocompact_pct = value
        self._binding.autocompact_set = True

    @property
    def turn_timeout_secs(self) -> int | None:
        """The session's own turn time limit, held in the binding aliases share."""
        return self._binding.turn_timeout_secs

    @turn_timeout_secs.setter
    def turn_timeout_secs(self, value: int | None) -> None:
        self._binding.turn_timeout_secs = value
        self._binding.turn_timeout_hydrated = True

    @property
    def _turn_timeout_hydrated(self) -> bool:
        """False until the shared limit is read from the transcript or set."""
        return self._binding.turn_timeout_hydrated

    @_turn_timeout_hydrated.setter
    def _turn_timeout_hydrated(self, value: bool) -> None:
        self._binding.turn_timeout_hydrated = value

    # The agent unit (``transcript_binding.AGENT_UNIT``), held in the binding aliases share.
    @property
    def agent(self) -> str:
        return self._binding.agent

    @agent.setter
    def agent(self, value: str) -> None:
        self._binding.agent = value

    @property
    def agent_kind(self) -> str:
        return self._binding.agent_kind

    @agent_kind.setter
    def agent_kind(self, value: str) -> None:
        self._binding.agent_kind = value

    @property
    def crew_mode_agent(self) -> str:
        return self._binding.crew_mode_agent

    @crew_mode_agent.setter
    def crew_mode_agent(self, value: str) -> None:
        self._binding.crew_mode_agent = value

    @property
    def workspace(self) -> str:
        return self._binding.workspace

    @workspace.setter
    def workspace(self, value: str) -> None:
        self._binding.workspace = value
        self._workspace_from_bot = False

    @property
    def memory_store(self) -> str:
        return self._binding.memory_store

    @memory_store.setter
    def memory_store(self, value: str) -> None:
        self._binding.memory_store = value

    # The model unit (``transcript_binding.MODEL_UNIT``), held in the binding aliases
    # share. A write through any of these marks the unit chosen.
    @property
    def model(self) -> str:
        return self._binding.model

    @model.setter
    def model(self, value: str) -> None:
        self._binding.model, self._binding.model_set = value, True

    @property
    def jev_route(self) -> bool:
        return self._binding.jev_route

    @jev_route.setter
    def jev_route(self, value: bool) -> None:
        self._binding.jev_route, self._binding.model_set = value, True

    @property
    def reasoning_effort(self) -> str:
        """The session's reasoning effort: "" = provider default, else a level."""
        return self._binding.reasoning_effort

    @reasoning_effort.setter
    def reasoning_effort(self, value: str) -> None:
        # Bumped on every write that changes the level, rollbacks included: a
        # rollback that lands while a session_set_model effort is pending drops
        # that pick rather than letting it overwrite a level the user touched.
        # A same-value write is not a new choice (the dropdown route re-commits
        # the level it already wrote after awaiting its live push), so it must
        # not drop a pick queued during that await; the route's explicit
        # same-level fast path bumps the generation itself.
        binding = self._binding
        if value != binding.reasoning_effort:
            binding.effort_pick_gen += 1
        binding.reasoning_effort, binding.model_set = value, True

    @property
    def _effort_overlay_clear(self) -> bool:
        return self._binding.effort_overlay_clear

    @_effort_overlay_clear.setter
    def _effort_overlay_clear(self, value: bool) -> None:
        self._binding.effort_overlay_clear, self._binding.model_set = value, True

    @property
    def _model_pick_gen(self) -> int:
        return self._binding.model_pick_gen

    @_model_pick_gen.setter
    def _model_pick_gen(self, value: int) -> None:
        self._binding.model_pick_gen, self._binding.model_set = value, True

    @property
    def _effort_pick_gen(self) -> int:
        return self._binding.effort_pick_gen

    @_effort_pick_gen.setter
    def _effort_pick_gen(self, value: int) -> None:
        self._binding.effort_pick_gen, self._binding.model_set = value, True

    @property
    def _deferred_model_switch_key(self) -> str:
        return self._binding.deferred_model_switch_key

    @_deferred_model_switch_key.setter
    def _deferred_model_switch_key(self, value: str) -> None:
        self._binding.deferred_model_switch_key, self._binding.model_set = value, True

    @property
    def _turn_pick_gen(self) -> int:
        return self._binding.turn_pick_gen

    @_turn_pick_gen.setter
    def _turn_pick_gen(self, value: int) -> None:
        self._binding.turn_pick_gen, self._binding.model_set = value, True

    @property
    def _model_runtime_pick_gen(self) -> int | None:
        return self._binding.model_runtime_pick_gen

    @_model_runtime_pick_gen.setter
    def _model_runtime_pick_gen(self, value: int | None) -> None:
        self._binding.model_runtime_pick_gen, self._binding.model_set = value, True

    @property
    def is_closing(self) -> bool:
        """Whether slot teardown currently fences new monitor admission."""
        return self._closing > 0

    @property
    def _dirty(self) -> bool:
        """True while this slot holds state not yet confirmed on disk.

        Deliberately a property so that ``_dirty_gen`` is bumped centrally by the
        ~20 existing ``slot._dirty = True`` sites without editing any of them.

        Two independent readers depend on this staying True for the WHOLE
        duration of a save, not just until the save starts:

        * ``chat_fork`` treats it as "unpersisted in-memory state exists". A False
          read makes it skip both the in-memory tail append and the durable
          pre-fork save, so it forks from stale disk and the new session silently
          omits the newest messages.
        * ``_save_slot_to_history``'s resumed-slot no-op guard skips when
          ``_resumed_count > 0 and len(window) <= _resumed_count and not _dirty``;
          its comment states the assumption directly — "a dirty slot whose length
          merely equals the resumed count still falls through ... otherwise an
          in-place edit after resume would never reach disk."

        So the periodic flush must NOT clear this early to protect itself against
        clobbering a concurrent mark. It compares ``_dirty_gen`` instead.
        """
        return self._dirty_flag

    @_dirty.setter
    def _dirty(self, value: bool) -> None:
        self._dirty_flag = value
        if value:
            # Monotonic: only ever advances, so a wrapped-around compare is
            # impossible and a missed bump can only cause an extra (harmless)
            # flush, never a skipped one.
            self._dirty_gen += 1

    @property
    def _queue_persisted_sig(self) -> str:
        """The signature of the queue value that this slot's file has.

        A property so that ``_queue_commits`` counts each change of it, whichever writer
        commits. A save asks the count whether its queue is the older one: two commits can
        bring the value back to the one it read.
        """
        return self._queue_persisted_raw

    @_queue_persisted_sig.setter
    def _queue_persisted_sig(self, value: str) -> None:
        if value != self._queue_persisted_raw:
            self._queue_commits += 1
        self._queue_persisted_raw = value

    @property
    def _stop_state(self) -> str:
        return self._stop_state_raw

    @_stop_state.setter
    def _stop_state(self, value: str) -> None:
        # Count stop INITIATIONS (idle → active edge) in a monotonic
        # generation that teardown never rewinds — see __init__ comment.
        # Escalations (soft_pending → killing) and resets (→ idle) are not
        # new initiations and do not bump it.
        if value != "idle" and self._stop_state_raw == "idle":
            self._stop_generation += 1
        self._stop_state_raw = value

    @property
    def _stopping(self) -> bool:
        return self._stop_state != "idle"

    @_stopping.setter
    def _stopping(self, value: bool) -> None:
        self._stop_state = "soft_pending" if value else "idle"

    @property
    def todo_sync_rendered(self) -> tuple[tuple[str, str, bool], ...]:
        """The ``(id, text, completed)`` rows the last :meth:`todo_sync_prompt` rendered."""
        return getattr(self, "_todo_sync_rendered", ())

    @property
    def todo_recovery_pending(self) -> bool:
        """True when a built recovery block has not yet been confirmed delivered."""
        return getattr(self, "_todo_recovery_pending", False)

    @property
    def pending_has_consumer(self) -> bool:
        """True while something can still deliver rows out of the pending queue."""
        return self._buffers.pending_has_consumer(self)

    # ``_trust`` / ``_trust_reads`` read back only what the policy lets a session hold
    # now (``approval_mode_policy``), so a grant set before a ``permission_mode`` deny
    # landed is not honoured by any reader: tool approval, inheritance, the stored
    # session policy and the picker all read these. A write of a denied grant holds
    # nothing, so a grant committed late (after an await, past the deny teardown)
    # cannot come back when a later policy allows the mode again.
    @property
    def _trust(self) -> bool:
        return self._trust_held and session_mode_permitted("trust")

    # A change is reported to ``chat_trust_restart``, which records the chats holding a
    # mode right away, so a grant ended just before a crash is not kept by the next boot.
    @_trust.setter
    def _trust(self, value: bool) -> None:
        clear_own_mode(self, "trust", value)
        was = getattr(self, "_trust_held", False)
        self._trust_held = bool(value) and session_mode_permitted("trust")
        if self._trust_held != was:
            note_trust_changed()
            if was:
                note_trust_lost(self)

    @property
    def _trust_reads(self) -> bool:
        return self._trust_reads_held and session_mode_permitted("trust_reads")

    @_trust_reads.setter
    def _trust_reads(self, value: bool) -> None:
        clear_own_mode(self, "trust_reads", value)
        was = getattr(self, "_trust_reads_held", False)
        self._trust_reads_held = bool(value) and session_mode_permitted("trust_reads")
        if self._trust_reads_held != was:
            note_trust_changed()

    @property
    def _has_reader(self) -> bool:
        """True while an HTTP SSE stream is draining this slot."""
        return self._has_reader_flag

    @_has_reader.setter
    def _has_reader(self, value: bool) -> None:
        was = self._has_reader_flag
        self._has_reader_flag = bool(value)
        if was and not self._has_reader_flag:
            self._retry_deferred_release()

    def durable_source(self) -> list[dict[str, Any]]:
        """The list the durable queue writer persists from: the held peer steers
        (``deferred_steer.saved_queue_entries``), then ``_queue``. A decision card's
        answer steered but not read yet goes before ``_queue``, and one being saved
        goes last (``decision_cards_busy``).

        Every check that judges whether a queued prompt is kept
        (``warn_if_not_durable``, ``refused_durable_ids``) reads this rather than
        ``_queue`` alone, so a prompt the held steers push past the count cap or
        the byte budget is reported and marked as one the queue pushes out is.
        """
        held = deferred_steer.saved_queue_entries(self)
        if not (self._pending_steers or self._answers_saving):
            return held + self._queue
        # circular import: decision_cards_busy reaches the slot's own module.
        from kiro_crew.dashboard import decision_cards_busy

        source = held + decision_cards_busy.saved_ahead(self) + self._queue
        return source + decision_cards_busy.saved_behind(self, source)

    def durable_queue_entries(self) -> list[dict[str, Any]]:
        """The queued user prompts that are kept through a restart right now, on the
        chat's first line or (a decision card's answer) on the card's own record.

        The held peer steers come first (``deferred_steer.saved_queue_entries``),
        each as the queued peer send the turn's end would make of it, so a restart
        hands it back as a queue card. The drift check reads this too, so a hold
        or a settle owes a save as a queue change does.
        """
        return durable_queue_entries(self.durable_source())

    def durable_queue_view(self) -> tuple[list[dict[str, Any]], int]:
        """The queued prompts the chat's first line is to hold and the candidate count,
        from one read. An answer its card keeps is in neither.

        Used where the two are SUBTRACTED (the save's over-cap report), so the
        difference describes one observation of the queue rather than two. The
        held peer steers lead, as in :meth:`durable_queue_entries`.
        """
        entries, candidates = durable_queue_view(self.durable_source())
        if not self._answers_kept:
            return entries, candidates
        # circular import: decision_cards_kept is read by the slot's own module.
        from kiro_crew.dashboard.decision_cards_kept import line_entries

        line = line_entries(self, entries)
        return line, candidates - (len(entries) - len(line))

    @property
    def queue_persist_pending(self) -> bool:
        """True while a queued user prompt differs from what is on disk.

        A queued prompt is the user's own words with NO other copy: the
        transcript row for it is written by the drain, not by the enqueue, so
        until a save carries the queue itself the only record is this process's
        memory. The periodic flush reads this beside ``_dirty`` so an enqueue
        (or any in-place queue mutation) reaches disk on the next pass.
        """
        return queue_persist_signature(self.durable_queue_view()[0]) != self._queue_persisted_sig

    @property
    def task(self) -> asyncio.Task[Any] | None:
        return self._task

    @task.setter
    def task(self, value: asyncio.Task[Any] | None) -> None:
        if value is not self._task:
            # A stamp is the run's once one of its turns passed the dispatch
            # gates. Before that it belongs to the task holding the slot, so an
            # app reservation or a drain that leaves with no such turn takes it
            # along, and the next run is not measured from it.
            if self._run_started_turns == self._turns_started:
                self._run_started_at = None
                self._run_started_wall = None
            self._replaced_turn_started_wall = self.turn_started_wall()
            self._task_started_at = None
            self._task_started_wall = None
            if value is not None:
                self._turn_generation += 1
                # Every turn starts here, so the earliest turn of a run stamps it
                # and the run's final ``chat_done`` (``queue_cycle._send_chat_done``)
                # reports the whole run, whichever window is watching. A person's
                # message restamps from ``_task_started_at`` at the dispatch gates.
                now = _run_clock.now()
                wall = _run_clock.wall_now()
                self._task_started_at = now
                self._task_started_wall = wall
                if self._run_started_at is None:
                    self.stamp_run_start(now, wall)
        self._task = value

    def stamp_run_start(self, started: float, started_wall: float) -> None:
        """Stamp the run as started at *started* (``run_clock.now()``) and
        *started_wall* (``run_clock.wall_now()``, read with it)."""
        self._run_started_at = started
        self._run_started_wall = started_wall
        self._run_started_turns = self._turns_started

    def turn_started_wall(self) -> float | None:
        """The epoch second (``run_clock.wall_now()``) the running turn started, the
        start the chat's live clock counts up from; None while no task holds the slot.

        The turn is the task holding the slot, unless that dispatch is an own
        retry of the turn before it (``_turn_lineage``), which is that turn again
        and keeps its start. A loop's wake and a person's message are turns of
        their own, whether their run continues or restarts (``_run_started_at``).
        """
        if self._task is None:
            return None
        generation, _first = self._turn_lineage
        if generation == self._turn_generation and self._replaced_turn_started_wall is not None:
            return self._replaced_turn_started_wall
        return self._task_started_wall

    def _turn_lineage_generation(self) -> int:
        """The generation that started the turn of the latest dispatch: that
        dispatch's own, unless it was the previous turn's own retry."""
        generation, first = self._turn_lineage
        return first if generation == self._turn_generation else self._turn_generation

    @property
    def turn_running(self) -> bool:
        """Whether an active model turn still owns the slot."""
        task = self.task
        return bool(task is not None and not task.done())

    @property
    def linked_turn_running(self) -> bool:
        """Whether a turn this slot did NOT start holds its linked session.

        A channel-born slot is bound to the channel session (``slack:<ts>``)
        whose turns normally run on the CHANNEL path: the Slack/Discord/...
        handler holds that session's turn lease (``SessionManager.is_busy``)
        and writes the user row into the shared transcript, which the
        reconciler pulls into this window. ``turn_running`` sees only this
        slot's own task, so without this read the projection summarised that
        in-flight turn as interrupted. The lease is released when the turn
        ends, however it ends, and does not survive a restart, so a turn cut
        short still reads as interrupted once it is gone.

        A cron-born tab is the same shape: the scheduler runs the job on the
        tab's ``cron:<id>`` session with no task here.

        Unbound slots never consult the probe; a probe that is unwired or
        raises answers False, leaving the slot's own task as the only signal.
        Only a CHANNEL or CRON session key is read: those are the bindings whose
        turns run elsewhere, and the ones whose lease flips push a slots update
        (``channel_slots._linked_running_flipped``, and the release observer for
        every linked tab). Other bindings (a workflow
        slot, a resumed session) hold the same lease for runs of their own.
        A compaction on the linked session holds it too and reads as running,
        on purpose: Stop during it is the compaction escape
        (``stop_slot_turn``'s declined-then-forced press).
        """
        key = self.linked_session_key
        probe = self._linked_session_busy
        if not key or probe is None:
            return False
        if not (is_channel_session_key(key) or key.startswith("cron:")):
            return False
        try:
            return probe(key) is True
        except Exception:
            return False

    @property
    def running(self) -> bool:
        """Admission/reservation predicate; use ``turn_running`` for execution.

        See ``docs/system-specs/modules/session.md``.
        """
        return bool(self.turn_running or self._turn_admission_reserved)

    @property
    def queue_depth(self) -> int:
        """Number of prompts currently queued behind the active turn."""
        return len(self._queue)

    @property
    def model_withheld(self) -> bool | None:
        """Whether the live session withholds this slot's pinned model.

        Tri-state, and the third state carries as much information as the other
        two: ``True`` the account cannot run the pin (the spawn withheld it and
        the session is on the backend default), ``False`` it can, ``None``
        **unknown** -- no session has advertised a comparable list for this pin
        yet. The frontend must fail open on ``None`` (see ``displayModel``);
        unknown is not denied.

        Recorded per model id, not per slot: the verdict answers a question
        about ONE pin, so it is reported only while the slot still carries the
        model it was computed for. That makes every writer of ``slot.model``
        (the picker, the bulk pick, the rollback, the restore paths, the
        canonical backfill) invalidate it for free -- a stale verdict outliving
        a re-pin would be a display that names the wrong model, and there are
        too many writers to keep an explicit reset at each one.

        Read for display and for the model a turn's usage row names
        (``turn_stats``). This is never a write source: the pin is deliberately
        KEPT when withheld (it is inert and self-heals on re-upgrade), and the
        pin-to-agent row writes ``slot.model`` itself.
        """
        if not self.model or self._model_withheld_for != self.model:
            return None
        return self._model_withheld

    @property
    def is_restricted(self) -> bool:
        """True when memory writes (consolidation, lessons) are blocked."""
        return self.memory_mode != "persistent"

    @property
    def blocks_reads(self) -> bool:
        """True when memory-context injection into this session is blocked."""
        return self.memory_mode == "temporary"

    @property
    def unattended(self) -> bool:
        """True when no human is driving this session's turns.

        FIX 1 + FIX 2 share this predicate: it decides which slots get the
        deny-fast approval window (:meth:`DashboardState.approval_timeout_for`)
        and which turns are charged against the background concurrency cap
        (:meth:`DashboardState.run_background_turn`).

        ``_app`` is the whole test, plus the ``_human_seen`` escape hatch. Why
        app-ownership and not ``_trust``:

        * ``_trust`` is False *by construction* wherever this predicate is
          consulted. The runner auto-approves and ``continue``s while trust
          holds, so a tool only reaches the interactive wait once trust is
          absent — and trust is in-memory, so a gateway restart clears it on
          every app worker. A ``_trust``-based detector reads False in exactly
          the situation it exists to detect.
        * ``_app`` is set only by an app creating the slot (App Kit §5.2), is
          persisted in the session metadata, and is already the ownership axis
          every other isolation decision in these files keys on. A session a
          person created has ``_app == ""`` and is therefore never affected —
          which is what keeps interactive behaviour byte-identical.

        Both halves are persisted, and they have to be: ``_app`` surviving a
        restart while ``_human_seen`` did not is what made an attended app tab
        silently revert to the deny-fast window after every upgrade.
        """
        return bool(self._app) and not self._human_seen

    @property
    def display_title(self) -> str:
        """Title for UI display. Shows ``NEW_SESSION_TITLE`` while the slot is
        still on its untouched default key (untitled) — covering brand-new
        empty sessions and the window before the LLM title lands — otherwise
        the real title. Slots with a meaningful non-key title (plan, cron,
        fork, slack) are unaffected since their title != key.
        """
        if not self._titled and (
            not self.title or self.title == self.key or _SLOT_KEY_TITLE_RE.match(self.title)
        ):
            return NEW_SESSION_TITLE
        return self.title

    @property
    def messages(self) -> list[dict[str, Any]]:
        """The in-memory transcript window, loaded on first read for a lazy row.

        Every reader goes through here, so the first one of a sidebar row
        restored at startup loads the window before it sees a single row. The
        sidebar summary uses :meth:`sidebar_messages` and the save path
        :meth:`loaded_messages`, so neither forces a load.
        """
        if getattr(self, "_lazy_window", None) is not None:
            self.load_window()
        return self._messages

    @messages.setter
    def messages(self, value: list[dict[str, Any]]) -> None:
        # A wholesale replacement is a decision about the window, so it ends a
        # pending lazy load rather than letting the load land on top of it.
        if getattr(self, "_lazy_window", None) is not None:
            self._lazy_window = None
            self._lazy_tail = None
        self._messages = value

    @property
    def window_pending(self) -> bool:
        """Whether this slot is a restored row whose window is not loaded yet."""
        return getattr(self, "_lazy_window", None) is not None

    # state_parts/source_links.py
    invalidate_source_links = _source_links.invalidate_source_links
    dismiss_source_link = _source_links.dismiss_source_link
    mentions_source_identity = _source_links.mentions_source_identity
    _pr_source_links = _source_links._pr_source_links
    source_links_payload = _source_links.source_links_payload
    _summary_source_links = _source_links._summary_source_links
    source_links_view = _source_links.source_links_view

    # state_parts/slot_sidebar.py
    bump_tags_revision = _slot_sidebar.bump_tags_revision

    # state_parts/slot_todo.py
    set_todo = _slot_todo.set_todo
    _todo_override_row_matches = _slot_todo._todo_override_row_matches
    todo_payload = _slot_todo.todo_payload
    todo_task_text = _slot_todo.todo_task_text
    set_todo_task_completed = _slot_todo.set_todo_task_completed
    todo_sync_prompt = _slot_todo.todo_sync_prompt
    mark_todo_edits_stated = _slot_todo.mark_todo_edits_stated
    _todo_text_line = staticmethod(_slot_todo._todo_text_line)
    pin_completed_todo_rows = _slot_todo.pin_completed_todo_rows
    mark_todo_recovery_pending = _slot_todo.mark_todo_recovery_pending
    clear_todo_recovery_pending = _slot_todo.clear_todo_recovery_pending
    todo_recovery_prompt = _slot_todo.todo_recovery_prompt

    # state_parts/slot_session.py
    set_mcp_report = _slot_session.set_mcp_report
    clear_mcp_report = _slot_session.clear_mcp_report
    mcp_report_payload = _slot_session.mcp_report_payload
    mcp_report_panel_payload = _slot_session.mcp_report_panel_payload
    record_model_withheld = _slot_session.record_model_withheld
    record_served_model = _slot_session.record_served_model
    latch_crew_log_previous = _slot_session.latch_crew_log_previous
    take_crew_log_previous = _slot_session.take_crew_log_previous
    forget_session_model_state = _slot_session.forget_session_model_state

    # state_parts/slot_turns.py
    enqueue_or_run_prompt = _slot_turns.enqueue_or_run_prompt
    begin_close = _slot_turns.begin_close
    cancel_close = _slot_turns.cancel_close
    note_close_recorded = _slot_turns.note_close_recorded
    push_wire_frame = _slot_turns.push_wire_frame
    drain = _slot_turns.drain
    _retry_deferred_release = _slot_turns._retry_deferred_release
    pending_consumer = _slot_turns.pending_consumer
    release_pending_chunks = _slot_turns.release_pending_chunks
    purge_chunks = _slot_turns.purge_chunks
    has_pending_context_seat = _slot_turns.has_pending_context_seat
    append_pending_context = _slot_turns.append_pending_context
    drop_foreign_authorized_notes = _slot_turns.drop_foreign_authorized_notes
    deferred_context_count = _slot_turns.deferred_context_count
    flush_deferred_notes = _slot_turns.flush_deferred_notes
    register_approval = _slot_turns.register_approval
    approval_instance = _slot_turns.approval_instance
    unregister_approval = _slot_turns.unregister_approval
    set_rejection_reason = _slot_turns.set_rejection_reason
    take_rejection_reason = _slot_turns.take_rejection_reason
    mark_permission_resolved = _slot_turns.mark_permission_resolved
    queue_append = _slot_turns.queue_append
    _note_enqueue = _slot_turns._note_enqueue
    queue_insert = _slot_turns.queue_insert
    queue_restore = _slot_turns.queue_restore
    queue_pop = _slot_turns.queue_pop
    note_pending_subagent_delivery = _slot_turns.note_pending_subagent_delivery
    owes_subagent_delivery = _slot_turns.owes_subagent_delivery
    take_pending_subagent_deliveries = _slot_turns.take_pending_subagent_deliveries
    queue_remove_by_id = _slot_turns.queue_remove_by_id
    queue_edit_by_id = _slot_turns.queue_edit_by_id
    queue_promote_by_id = _slot_turns.queue_promote_by_id

    # state_parts/slot_transcript.py
    note_disk_tail = _slot_transcript.note_disk_tail
    append = _slot_transcript.append
    update_message = _slot_transcript.update_message
    load_window = _slot_transcript.load_window
    loaded_messages = _slot_transcript.loaded_messages
    release_saved_head = _slot_transcript.release_saved_head
    _fold_head = _slot_transcript._fold_head
    sidebar_messages = _slot_transcript.sidebar_messages
    to_dict = _slot_transcript.to_dict


#: The owners whose functions :class:`_ChatSlot` binds as its members, this shell included.
_MEMBER_OWNERS = frozenset(
    {
        "kiro_crew.dashboard.state_parts.chat_slot",
        "kiro_crew.dashboard.state_parts.slot_session",
        "kiro_crew.dashboard.state_parts.slot_sidebar",
        "kiro_crew.dashboard.state_parts.slot_todo",
        "kiro_crew.dashboard.state_parts.slot_transcript",
        "kiro_crew.dashboard.state_parts.slot_turns",
        "kiro_crew.dashboard.state_parts.source_links",
    }
)

own_methods(_ChatSlot, _MEMBER_OWNERS)
