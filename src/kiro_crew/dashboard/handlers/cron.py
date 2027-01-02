"""Cron job and Lessons CRUD API handlers."""

from __future__ import annotations

import importlib as _importlib
import sys as _sys
from typing import TYPE_CHECKING

from kiro_crew import _facade_mirror

# This module is the facade of the cron and lesson routes: every name is reached through
# it as ``kiro_crew.dashboard.handlers.cron.<name>``. A read is served by the owner that
# binds the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` -- reaches every
# owner holding it (:mod:`kiro_crew._facade_mirror`). Owners never import this module. New
# work goes to the owner of its responsibility:
#   ``cron_shared`` -- the refusals, limits and caller checks several cron routes share
#   ``cron_caller_session`` -- recognizing the session a member-scoped call comes from
#   ``cron_lesson_supersede`` -- retiring the lessons a new rule contradicts
#   ``cron_lesson_autopin`` -- pinning a lesson a person taught to the chat they taught it in
#   ``cron_lesson_agent_profile`` -- whether the agent a lesson or pinned memory save comes from may write
#   ``cron_lessons`` -- the lesson routes: create, delete and list
#   ``cron_app_agent`` -- the app a caller's session runs for, and whether its job names an agent
#   ``cron_jobs`` -- creating, updating, enabling and deleting jobs, and the cron tools route
#   ``cron_script_source`` -- reading and rendering a script job's source
#   ``cron_secret_grants`` -- approving, denying and revoking a job's secret grant
#   ``cron_runs`` -- running, cancelling and acknowledging a job, and its run history
#   ``cron_board`` -- the job list and the folders it is grouped into
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.dashboard.handlers.cron_shared",
    "kiro_crew.dashboard.handlers.cron_caller_session",
    "kiro_crew.dashboard.handlers.cron_lesson_supersede",
    "kiro_crew.dashboard.handlers.cron_lesson_autopin",
    "kiro_crew.dashboard.handlers.cron_lesson_agent_profile",
    "kiro_crew.dashboard.handlers.cron_lessons",
    "kiro_crew.dashboard.handlers.cron_app_agent",
    "kiro_crew.dashboard.handlers.cron_jobs",
    "kiro_crew.dashboard.handlers.cron_script_source",
    "kiro_crew.dashboard.handlers.cron_secret_grants",
    "kiro_crew.dashboard.handlers.cron_runs",
    "kiro_crew.dashboard.handlers.cron_board",
)  # the loop below imports them in this order
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.dashboard.handlers.cron_app_agent import (  # noqa: F401
        _app_tool_schedule_lacks_agent,
        _session_app,
    )
    from kiro_crew.dashboard.handlers.cron_board import (  # noqa: F401
        _FOLDER_ID_SHAPE,
        _LIST_TEXT_PREVIEW,
        _LIST_WAIT_SECS,
        _cron_folders_lock,
        _get_cron_folders_lock,
        _job_snapshot,
        _jobs_response,
        api_cron_folders,
        api_cron_folders_create,
        api_cron_folders_delete,
        api_cron_folders_update,
        api_cron_get,
        api_crons,
        create_or_adopt_cron_folder,
        logger,
        wire_app_cron_folder_creator,
    )
    from kiro_crew.dashboard.handlers.cron_caller_session import (  # noqa: F401
        _headless_mode_refusal,
        _is_temporary_transcript,
        _recognize_session,
    )
    from kiro_crew.dashboard.handlers.cron_jobs import (  # noqa: F401
        _APP_AUTO_RESETTING_FIELDS,
        _COERCED_BOOL_FLAGS,
        _CREW_API_SCHEDULE_UNUSED,
        _ENABLED_IGNORED_WARNING,
        _MAX_BATCH_DELETE,
        _MAX_CRON_BODY_BYTES,
        _T,
        _approval_write_refusal,
        _channel_target_kwargs,
        _ChatFolderGone,
        _coerce_bool_flag,
        _invalid_new_chat_per_run,
        _member_store,
        _persist_holding_folder,
        _refuse_app_auto_approval,
        _refuse_crew_api_schedule_settings,
        _refuse_mate_home_chat_folder,
        _removal_actor,
        _resolve_chat_folder_id,
        _resolve_one_shot_at,
        _resolve_target_session,
        _schema_field,
        _slack_channel_of,
        _target_session_refusal,
        _unknown_chat_folder_response,
        _warn_only_bool_flag,
        _with_schedule_warnings,
        api_cron_batch_delete,
        api_cron_delete,
        api_cron_enable,
        api_cron_tools,
        api_cron_update,
        api_crons_create,
    )
    from kiro_crew.dashboard.handlers.cron_lesson_agent_profile import (  # noqa: F401
        _agent_memory_writes_refusal,
        _agents_deny_memory_writes,
    )
    from kiro_crew.dashboard.handlers.cron_lesson_autopin import (  # noqa: F401
        _STANDING,
        _person_in_turn,
        _read_by_turn,
        _stored_tier,
        maybe_pin,
    )
    from kiro_crew.dashboard.handlers.cron_lesson_supersede import (  # noqa: F401
        _APOSTROPHE_CHARS,
        _ASCII_PROSE_PUNCT,
        _CJK_SEPARATOR_PUNCT,
        _CLOSE_BOUNDARY_CHARS,
        _CONTRADICTION_MODEL,
        _CONTRADICTION_NOTICE_CAP,
        _CONTRADICTION_NOTICES,
        _CONTRADICTION_NOTICES_DROPPED,
        _CONTRADICTION_PROMPT,
        _CONTRADICTION_TIMEOUT,
        _LIST_MARKER_RE,
        _OPEN_BOUNDARY_CHARS,
        _PAIRED_DELIMITERS,
        _PLACEHOLDER_SITUATIONS,
        _PROSE_CLOSE_DELIMS,
        _PROSE_EMPHASIS_PATTERNS,
        _TERMINAL_SENTENCE_PUNCT,
        LESSON_SWEPT_KIND,
        _action_comparison_key,
        _candidate_sweepable_source,
        _classify_contradiction,
        _contradiction_verdict,
        _extract_code_spans,
        _has_word_boundary,
        _is_word_char,
        _lesson_sweep_notice_shown,
        _normalize_verdict_text,
        _quote_in_rule,
        _record_contradiction_notice,
        _resolve_and_supersede,
        _resolve_contradictions,
        _show_removal_in_saving_chat,
        _situation_key,
        _strip_invisible_nfc,
        _strip_outer_punctuation,
        _strip_prose_emphasis,
        _take_contradiction_notices,
        _unique_key_object,
        _unwrap_paired_backticks,
        _verdict_words,
    )
    from kiro_crew.dashboard.handlers.cron_lessons import (  # noqa: F401
        _LESSON_EMBED_DEADLINE_SECS,
        _candidate_applies,
        _embed_lesson_bounded,
        _is_operator_browser,
        _lesson_jsonl_store,
        _lesson_list_page,
        _lesson_replace_refusal,
        _lesson_scope_selector,
        _load_workspace_lessons,
        _parse_lesson_replaces,
        _prepare_member_lesson_store,
        _stamp_agent_page,
        _surface_lesson_saved,
        _vector_tier_populated,
        api_lessons,
        api_lessons_create,
        api_lessons_delete,
        api_lessons_trigger,
        api_lessons_update,
    )
    from kiro_crew.dashboard.handlers.cron_runs import (  # noqa: F401
        _HISTORY_PAGE_MAX,
        _audit_sandboxed_ack_denial,
        _audit_store_unconfirmed,
        _cron_write,
        _foreign_job_refusal,
        _history_page,
        _member_own_job_guard,
        _note_not_saved,
        _run_target_missing,
        _sandboxed_caller,
        _sandboxed_own_jobs,
        _store_unconfirmed,
        api_cron_ack,
        api_cron_cancel,
        api_cron_history,
        api_cron_history_all,
        api_cron_history_detail,
        api_cron_run,
        api_cron_to_chat,
    )
    from kiro_crew.dashboard.handlers.cron_script_source import (  # noqa: F401
        _SCRIPT_SOURCE_MAX_BYTES,
        _display_source,
        _read_script_source_sync,
        api_cron_script_source,
    )
    from kiro_crew.dashboard.handlers.cron_secret_grants import (  # noqa: F401
        _SHA256_HEX_RE,
        _expected_ts_value,
        _is_str_mapping,
        _promote_pending_grant,
        _unrepresentable_ts_response,
        api_cron_secret_grant,
    )
    from kiro_crew.dashboard.handlers.cron_shared import (  # noqa: F401
        _CRON_BUSY_BODY,
        _CRON_BUSY_STATUS,
        _OWN_SESSION_OPERATIONS,
        ROUTINE_OWNER_ONLY,
        _app_caller,
        _audit_app_cron,
        _audit_unavailable_response,
        _cron_unreadable_response,
        _invalid_path_id_response,
        _redacted_grant_map,
        _refuse_foreign_app_job,
        _refuse_teammate_routine,
        _sel,
    )
if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    from kiro_crew import (  # noqa: F401
        model_registry,
    )
    from kiro_crew.config.fields import _coerce_bool  # noqa: F401
    from kiro_crew.config.loader import (  # noqa: F401
        KiroCrewConfig,
        config_dir,
    )
    from kiro_crew.config.memory_sections import (  # noqa: F401
        memory_writes_off_key,
    )
    from kiro_crew.context import (  # noqa: F401
        ContextBuilder,
    )
    from kiro_crew.cron import (  # noqa: F401
        CronPauseNotSaved,
        CronPendingMismatch,
        CronStoreBusy,
        CronStoreUnreadable,
        is_valid_timezone,
        never_fires_warning,
        parse_time_string,
    )
    from kiro_crew.cron_history import history_job_name  # noqa: F401
    from kiro_crew.cron_script import (  # noqa: F401
        _read_script_body,
        bump_grant_epoch,
        commit_grant_epoch,
        compute_secret_env_pin,
        delivery_fingerprint,
        peek_grant_epoch,
        resolve_script_path,
        validate_secret_env_grant,
    )
    from kiro_crew.cron_service.model import (  # noqa: F401
        validate_alert_after_failures,
        validate_auto_pause_after_failures,
    )
    from kiro_crew.cron_service.removed_runs import end_removed_runs  # noqa: F401
    from kiro_crew.dashboard.chat_persistence import (  # noqa: F401
        _restore_dismissed_source_links,
    )
    from kiro_crew.dashboard.cron_inject import (  # noqa: F401
        apply_cron_source_links_off,
        apply_cron_turn_timeout,
        chat_folder_exists,
        chat_folder_move_refuses_store,
        chat_folder_refuses_store,
        hydrate_slot_from_history,
        inject_cron_result_to_dashboard,
        move_cron_job_tab,
        prefetch_cron_dismissed,
        read_cron_tab_rows,
        restore_cron_turn_timeout,
        seed_minted_cron_tab,
        stored_cron_line,
        take_stored_created_at,
    )
    from kiro_crew.dashboard.cron_note_ack import (  # noqa: F401
        clear_cron_item_recorded,
        cron_ack_pending,
        cron_item_pending,
        cron_note_transition,
        mark_cron_item_recorded,
        new_ack_id,
        recorded_cron_item,
    )
    from kiro_crew.dashboard.cron_timeout_field import (  # noqa: F401
        timeout_secs_from_body,
    )
    from kiro_crew.dashboard.external_turns import (  # noqa: F401
        EXTERNAL_TURN_CODE,
        external_turn_active,
        external_turn_refusal,
    )
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard  # noqa: F401
    from kiro_crew.dashboard.handlers._shared import (  # noqa: F401
        RouteGuard,
        _audit_member_scope_decision,
        _blocks_reads_session,
        _get_active_workspace,
        _get_lessons,
        _get_memory,
        _is_restricted_session,
        _owner_denial_response,
        _probe_persisted_session,
        _redact_memory_field,
        closed_dashboard_session_blocks_reads,
        dashboard_owner_surface_guard,
        guard_owner_surface_routes,
        internal_memory_scope,
        member_request_scope,
        member_scope_denied_refusal,
        owner_surface_guard,
        read_bounded_json,
        require_owner_dashboard_request,
        require_owner_for_dashboard_caller,
        resolve_lesson_memory_store,
    )
    from kiro_crew.dashboard.handlers.source_providers import (  # noqa: F401
        is_owner_dashboard_request,
    )
    from kiro_crew.dashboard.notification_coordinator import unsaved  # noqa: F401
    from kiro_crew.dashboard.slot_ownership import (  # noqa: F401
        app_holds_gateway_key,
    )
    from kiro_crew.dashboard.slot_persistence.metadata_values import (  # noqa: F401
        _mark_source_links_off_unread,
    )
    from kiro_crew.dashboard.state import (  # noqa: F401
        DashboardState,
        SlotOrigin,
        append_and_surface,
        note_crew_log_class,
    )
    from kiro_crew.dashboard.token_auth_callers import (  # noqa: F401
        effective_request_app,
    )
    from kiro_crew.executors import (  # noqa: F401
        discovery_executor,
    )
    from kiro_crew.history import (  # noqa: F401
        is_incognito_transcript,
    )
    from kiro_crew.hooks import (  # noqa: F401
        FileTooLargeError,
        safe_read_file_bytes_nolink,
    )
    from kiro_crew.lesson_events import (  # noqa: F401
        LESSON_REMOVED,
        LESSON_SOURCE_USER,
        LESSON_UPDATED,
        emit_lessons_changed,
        lesson_write_action,
        lesson_writer_is_automatic,
    )
    from kiro_crew.lesson_validation import (  # noqa: F401
        LESSON_APPLIES_ON_TOPIC,
        LESSON_APPLIES_UNSTATED,
        LESSON_APPLIES_VALUES,
        LESSON_REFUSED_AT_CAPACITY,
    )
    from kiro_crew.lesson_validation import (  # noqa: F401
        authored_lesson_applies as _authored_lesson_applies,
    )
    from kiro_crew.lesson_validation import (  # noqa: F401
        contains_volatile_lesson_fact,
    )
    from kiro_crew.llm_helpers import (  # noqa: F401
        run_bg_oneliner,
    )
    from kiro_crew.loop_lock import (  # noqa: F401
        LoopBoundLock,
    )
    from kiro_crew.messaging.link import (  # noqa: F401
        is_channel_session_key,
    )
    from kiro_crew.notifications import (  # noqa: F401
        inbox,
    )
    from kiro_crew.project_scope import (  # noqa: F401
        canonical_scope,
        scope_is_admissible,
        scope_selector_is_inadmissible,
    )
    from kiro_crew.secrets import (  # noqa: F401
        SecretVault,
    )
    from kiro_crew.security import (  # noqa: F401
        redact_credentials,
        redact_exfiltration_urls,
        refuses,
    )
    from kiro_crew.shared_crew.admission_entry import run_initiator  # noqa: F401
    from kiro_crew.usage_limit_cron_hold import usage_limit_wait  # noqa: F401
    from kiro_crew.validation import (  # noqa: F401
        _MODEL_NAME_RE,
        ALLOWED_LESSON_SCOPES,
        CHANNEL_ID_RE,
        CHANNEL_MAX_LEN,
        CRON_ADD_SCHEMA,
        LEARN_ADD_SCHEMA,
        LEARN_UPDATE_SCHEMA,
        LESSON_LIST_LIMIT,
        LESSON_LIST_LIMIT_MAX,
        MAX_CRON_MESSAGE,
        MAX_SHORT_STRING,
        SLACK_THREAD_TS_RE,
        WORKSPACE_NAME_RE,
        FieldSpec,
        ValidationError,
        clamp_query_offset,
        normalize_lesson_category,
        validate_string_field,
        validate_tool_args,
    )
    from kiro_crew.vector_memory_constants import (  # noqa: F401
        _DEFAULT_IGNORABLE_RE as _INVISIBLE_RE,
    )
