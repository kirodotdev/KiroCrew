"""Session lifecycle, usage, search, approvals, and reset handlers."""

from __future__ import annotations

import importlib as _importlib
import logging
import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.providers.base import LLMProvider  # noqa: F811

    # ``sessions_parts.restart`` annotates with LLMProvider and reads it from here: this
    # file keeps the family's one provider-layer import, the edge the agent-sdk baseline counts.
    _RESTART_PROVIDER_TYPE = LLMProvider
    # What the mirror at the bottom of this module serves, for type checkers and IDEs:
    # every name an owner defines, then every project name an owner imports.
    from kiro_crew.dashboard.handlers.sessions_parts.usage_scrape import (  # noqa: F401
        USAGE_SCRAPE_ENGINE,
        _ANSI_ESCAPE_RE,
        _BONUS_COLON_RE,
        _BONUS_DASH_RE,
        _BONUS_USED_RE,
        _MAX_BONUS_CREDITS,
        _MAX_BONUS_DAYS_LEFT,
        _MAX_BONUS_GRANTS,
        _MAX_BONUS_NAME_CHARS,
        _REASON_ACCOUNT_UNPROVEN,
        _REASON_API_KEY,
        _REASON_API_KEY_NO_CREDITS,
        _REASON_PLAN_WITHOUT_LIMIT,
        _REASON_SIGNIN_REQUIRED,
        _WHOAMI_DIFFERENT,
        _WHOAMI_SAME,
        _WHOAMI_UNPROVEN,
        _account_type_only,
        _arnless_email_fields,
        _credential_rejected,
        _fetch_whoami,
        _fetch_whoami_or_none,
        _identity_matches_account,
        _kiro_api_key_configured,
        _kiro_cli_child_env,
        _normalize_text_usage,
        _parse_usage,
        _redact_strings,
        _safe_float,
        _safe_int,
        _same_identity,
        _text_scrape_regresses_api_value,
        _unavailable_reason,
        _usage_scrape_argv,
        _whoami_agreement,
        _whoami_says_signed_out,
        _windows_reading_is_current,
        _wrap_argv_at_configured_tier,
        _wrap_argv_usage_scrape,
        _wrap_argv_whoami,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.vault_usage import (  # noqa: F401
        _vault_owns_usage,
        _vault_owns_usage_sync,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.usage_refresh import (  # noqa: F401
        _SKIPPED_SCRAPE_PARKED,
        _STAMPED_REASONS,
        _USAGE_FETCH_DEADLINE_SECS,
        _USAGE_REFRESH_SECS,
        _USAGE_SCRAPE_BACKOFF_SECS,
        _USAGE_SCRAPE_FAILURE_THRESHOLD,
        _USAGE_SIGN_INS,
        _alert_on_cached_reading,
        _cache_transient_failure,
        _cache_vault_failure,
        _cache_without_scrape,
        _cached_reading_is_foreign,
        _drop_for_account_change,
        _fetch_usage_bg,
        _fetch_usage_then_alert,
        _names_account,
        _note_account,
        _publish_account_unproven,
        _publish_usage,
        _reading_not_servable,
        _record_scrape_outcome,
        _refresh_from_vault,
        _scrape_in_backoff,
        _signin_marker_is_stale,
        _usage_account_fp,
        _usage_account_tag,
        _usage_cache,
        _usage_cache_ts,
        _usage_cache_user_id,
        _usage_cache_vault_fp,
        _usage_fetching,
        _usage_scrape_backoff_until,
        _usage_scrape_failures,
        _vault_fingerprint,
        _vault_signin_marker,
        _vault_write_stamp,
        api_sessions_usage,
        api_sessions_usage_refresh,
        cached_usage_for_current_signin,
        fetch_local_identity,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.app_scope import (  # noqa: F401
        _NOT_TRANSCRIPT_OWNER,
        _STATE_APPROVALS_NOT_APP_VISIBLE,
        _app_bulk_history_refusal,
        _app_may_claim_transcript,
        _app_not_found,
        _app_owned_messages,
        _app_owned_sessions,
        _app_owns_transcript,
        _app_transcript_busy,
        _app_transcript_refusal,
        _audit_app_allow,
        _audit_app_decision,
        _audit_app_denial,
        _sel,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.history_reads import (  # noqa: F401
        _DASHBOARD_SLOT_STEM_RE,
        _GUARDED_TAIL_MAX_MESSAGES,
        _MACHINE_NAMESPACES,
        _SHORT_SLOT_NAME_RE,
        _AppOwnedKeys,
        _app_search,
        _detail_corpus_unreadable,
        _filed_in_folder,
        _guarded_tail_wanted,
        _is_machine_only_session,
        _is_user_listed_row,
        _mark_open_sessions,
        _open_row_test,
        _open_slot_transcript_keys,
        _search_excluding_incognito,
        _session_meta_row,
        _sessions_named,
        _wants_incognito_excluded,
        api_session_archive_list,
        api_session_archive_read,
        api_session_detail,
        api_session_meta,
        api_sessions,
        api_sessions_search,
        user_hidden_modes,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.summaries import (  # noqa: F401
        _SUMMARIZE_MAX_SESSIONS,
        _SUMMARIZE_MODEL,
        _SUMMARIZE_MSG_LIMIT,
        _SUMMARIZE_NARRATION_PREFIXES,
        _SUMMARIZE_PROMPT,
        _SUMMARIZE_PROSE_MAX_UNSPACED_CHARS,
        _SUMMARIZE_PROSE_MAX_WORDS,
        _SUMMARIZE_PROSE_OPENERS,
        _SUMMARIZE_REFUSAL_MARKERS,
        _SUMMARIZE_TIMEOUT_SECS,
        _build_summary_prompt,
        _summarize_one,
        _summary_is_narrated_refusal,
        api_sessions_summarize,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.delete_claim import (  # noqa: F401
        _CLOSED_ROW_FLUSH_SECS,
        _CRON_RELEASE_ATTEMPTS,
        _CRON_RELEASE_BACKOFF_SECS,
        CRON_OWNERSHIP_UNKNOWN_CODE,
        CRON_STORE_BUSY_CODE,
        CRON_STORE_UNREADABLE_CODE,
        LEDGER_EXCLUSION_UNWRITABLE_CODE,
        _AppOwnershipLost,
        _HistoryDeleteClaim,
        _OwnerKeyUnreadable,
        _capture_history_delete_claim,
        _closed_row_units,
        _cron_ownership_unknown_refusal,
        _cron_store_refusal,
        _delete_history_session,
        _exclude_slot_units,
        _history_delete_candidate_keys,
        _ledger_rollback_refusal,
        _linkable_stems_for_history_key,
        _linked_session_key_for_history_key,
        _live_slot_sid,
        _owner_keys_after_unlink,
        _owner_keys_bound_to_transcript,
        _release_cron_ownership,
        _resolve_history_delete_claim,
        _rollback_ledger_exclusion,
        _row_crew_log_slots,
        _row_slot_spellings,
        _stranded_job_ids,
        _unstrand_shared_ledger_unit,
        _warn_stranded_cron_ownership,
        _warn_unprovable_channel_binding,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.slot_teardown import (  # noqa: F401
        _CREW_LOG_TEARDOWN_FLUSH_SECONDS,
        _live_session_units,
        _remove_browser_recordings,
        _remove_session_crew_logs,
        _remove_slot_for_history_key,
        _retire_deleted_scratch_binding,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.delete_routes import (  # noqa: F401
        _STACKED_PREFIX_DEPTH,
        WORKER_RELEASE_UNRECORDED_CODE,
        _another_transcript_shares_worker,
        _claim_history_delete,
        _clear_history_rows,
        _clearable_history_keys,
        _delete_claimed_session,
        _forget_saved_copies,
        _release_work_binding,
        _user_only_query,
        api_session_delete,
        api_sessions_clear,
        api_sessions_clearable_count,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.live_turn import (  # noqa: F401
        _HEARTBEAT_ID_MAX_CHARS,
        _HEARTBEAT_SUBAGENTS_MAX,
        _MODEL_THINK_WINDOW_DEFAULT_SECS,
        _end_on_own_job,
        _keepalive_body,
        _model_think_window,
        _note_tool_heartbeat,
        _forget_wait,
        _own_job_ended,
        _own_job_reason,
        _provider_steer_stamp,
        _refuse_override_answer,
        _resolve_app_approval,
        _run_keepalive,
        _service_wait_ping,
        _queued_ids,
        _subagent_activity_at,
        _wait_end_reason,
        api_approval_resolve,
        api_approvals,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import (  # noqa: F401
        _TOOL_POLICY_MEMO,
        _UNREADABLE_SPEC_WARNED,
        _UNREADABLE_SPEC_WARNED_MAX,
        EXCLUDE_SERVERS_KEY,
        HONOUR_TOOL_REFS_KEY,
        INCLUDE_LIST_SERVERS,
        POLICY_INCLUDE_KEY,
        ManagedToolPolicyUnreadable,
        _ambiguous_spec_reason,
        _policy_answer,
        _policy_of_spec,
        _prefill_managed_tool_policies,
        _read_managed_tool_policy_sync,
        _read_managed_tool_policy_uncached,
        _refuse_if_any_spec_is_unreadable,
        _spec_failure_kind,
        _unreadable_spec_remedy,
        _warn_unreadable_spec_once,
        _with_command_picture,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.restart import (  # noqa: F401
        _SHUTDOWN_TIMEOUT_SECS,
        _reset_all_sessions,
        _restart_mcp_broker,
        api_sessions_restart,
        reset_sessions,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.memory_route import (  # noqa: F401
        _memory_sampler,
        api_sessions_memory,
    )
    from kiro_crew.dashboard.session_memory import SessionMemorySampler  # noqa: F401
    from kiro_crew.dashboard.handlers.sessions_parts.health import (  # noqa: F401
        _HEALTH_REFRESH_SECS,
        _empty_health_payload,
        _health_cache,
        _health_cache_ts,
        _health_lock,
        api_sessions_health,
        refresh_session_health,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.message_search import (  # noqa: F401
        _BAD_TIME,
        _ROW_FIELDS,
        MAX_HITS_PER_SESSION,
        MAX_SESSIONS,
        ROLE_FILTERS,
        SNIPPET_LEAD,
        SNIPPET_MAX,
        SNIPPET_TRAIL,
        _epoch_param,
        _excerpt,
        _keeps_session,
        _limit_param,
        _iso_epoch,
        _read_chain,
        _redacted,
        _search,
        api_sessions_search_messages,
        MessageQuery,
        message_hits,
        message_query,
    )
    import kiro_crew.dashboard.handlers as _h  # noqa: F401
    from kiro_crew import agent_spec_pins  # noqa: F401
    from kiro_crew import hooks  # noqa: F401
    from kiro_crew import history_search  # noqa: F401
    from kiro_crew import session_directive  # noqa: F401
    from kiro_crew.agent_discovery import AgentsDirMemo  # noqa: F401
    from kiro_crew.agent_discovery import AmbiguousAgentSpecError  # noqa: F401
    from kiro_crew.agent_discovery import SensitiveAgentSpecPathError  # noqa: F401
    from kiro_crew.agent_discovery import _AGENTS_DIR_MEMO_MAX_KEYS  # noqa: F401
    from kiro_crew.agent_discovery import _SpecReadRefused  # noqa: F401
    from kiro_crew.agent_discovery import iter_declared_specs  # noqa: F401
    from kiro_crew.agent_discovery import plain_markdown_document  # noqa: F401
    from kiro_crew.agent_discovery import read_agent_spec_strict  # noqa: F401
    from kiro_crew.agent_discovery import spec_by_declared_name  # noqa: F401
    from kiro_crew.agent_sdk import background_tasks as bt  # noqa: F401
    from kiro_crew.agent_sdk import kas_bundle as _kas_bundle  # noqa: F401
    from kiro_crew.agent_sdk.mcp_problems import mcp_server_state  # noqa: F401
    from kiro_crew.agent_sdk.mcp_refs import per_tool_grants  # noqa: F401
    from kiro_crew.agent_spec_format import agent_spec_candidates  # noqa: F401
    from kiro_crew.agent_spec_format import is_markdown_spec  # noqa: F401
    from kiro_crew.agent_spec_format import iter_agent_spec_files  # noqa: F401
    from kiro_crew.agent_spec_pins import pinned_memo_key  # noqa: F401
    from kiro_crew.channel_transcript_migration import _orphan_target_stem  # noqa: F401
    from kiro_crew.cloud.login_target import parse_whoami_output  # noqa: F401
    from kiro_crew.config.loader import inject_kiro_cli_api_key  # noqa: F401
    from kiro_crew.config.paths import kiro_agents_dir  # noqa: F401
    from kiro_crew.context_assembly.replay import REPLAY_ROLES  # noqa: F401
    from kiro_crew.cron import CronStoreBusy  # noqa: F401
    from kiro_crew.cron import CronStoreUnreadable  # noqa: F401
    from kiro_crew.cron import cron_owner_matches  # noqa: F401
    from kiro_crew.cron_service.identity import is_stateless_cron_run_key  # noqa: F401
    from kiro_crew.dashboard import directive_queue  # noqa: F401
    from kiro_crew.dashboard import kept_pause  # noqa: F401
    from kiro_crew.dashboard.body_numbers import body_int  # noqa: F401
    from kiro_crew.dashboard.chat_utils import effective_session_key  # noqa: F401
    from kiro_crew.dashboard.chat_utils import slot_history_key  # noqa: F401
    from kiro_crew.dashboard.crew_tool_data import line_without_tool_data  # noqa: F401
    from kiro_crew.dashboard.crew_tool_data import rows_without_tool_data  # noqa: F401
    from kiro_crew.dashboard.handlers._shared import SESSION_SEARCH_TEXT_FIELDS  # noqa: F401
    from kiro_crew.dashboard.handlers._shared import internal_memory_scope  # noqa: F401
    from kiro_crew.dashboard.handlers._shared import (  # noqa: F401
        require_owner_for_dashboard_caller,
    )
    from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ACTIONS  # noqa: F401
    from kiro_crew.dashboard.interaction_coordinator import _slot_decision  # noqa: F401
    from kiro_crew.dashboard.interaction_coordinator import is_override_record  # noqa: F401
    from kiro_crew.dashboard.state import _displaying_slot  # noqa: F401
    from kiro_crew.dashboard.state import _normalize_slot_key  # noqa: F401
    from kiro_crew.history import ConversationLog  # noqa: F401
    from kiro_crew.history import INCOGNITO_EXCLUDED_HEADER  # noqa: F401
    from kiro_crew.history import HistoryLockTimeout  # noqa: F401
    from kiro_crew.history import SEARCH_MIN_CHARS  # noqa: F401
    from kiro_crew.history import TranscriptBusy  # noqa: F401
    from kiro_crew.history import TranscriptWithheld  # noqa: F401
    from kiro_crew.history import _archive_dir  # noqa: F401
    from kiro_crew.history import is_incognito_transcript  # noqa: F401
    from kiro_crew.history import transcript_lock_stems  # noqa: F401
    from kiro_crew.history import transcript_stem  # noqa: F401
    from kiro_crew.history import transcript_stems  # noqa: F401
    from kiro_crew.history import transcript_withholds_derivation  # noqa: F401
    from kiro_crew.history_listing_async import list_sessions_indexed  # noqa: F401
    from kiro_crew.history_listing_async import run_on_listing_pool  # noqa: F401
    from kiro_crew.history_search import SearchRows  # noqa: F401
    from kiro_crew.history_search import _has_user_content  # noqa: F401
    from kiro_crew.history_search import search_candidate_cap  # noqa: F401
    from kiro_crew.history_search import search_coverage  # noqa: F401
    from kiro_crew.history_search import semantic_incomplete  # noqa: F401
    from kiro_crew.kiro_cli import chat_agent_engines_at  # noqa: F401
    from kiro_crew.kiro_cli import pin_kiro_cli  # noqa: F401
    from kiro_crew.label_guard import PROSE_OPENERS  # noqa: F401
    from kiro_crew.label_guard import TITLE_WRAP_CHARS  # noqa: F401
    from kiro_crew.label_guard import is_verdict_reply  # noqa: F401
    from kiro_crew.label_guard import looks_like_prose  # noqa: F401
    from kiro_crew.llm_helpers import run_bg_oneliner  # noqa: F401
    from kiro_crew.loop_lock import LoopBoundLock  # noqa: F401
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS  # noqa: F401
    from kiro_crew.mcp_discovery import sync_discovered_servers  # noqa: F401
    from kiro_crew.mcp_listing_gateway import session_listing_body  # noqa: F401
    from kiro_crew.mcp_listing_relay import CODE_PARAM  # noqa: F401
    from kiro_crew.mcp_listing_relay import LISTING_PARAM  # noqa: F401
    from kiro_crew.mcp_listing_relay import PLACE_PARAM  # noqa: F401
    from kiro_crew.mcp_shared_policy import ID_PATTERN_STARTS  # noqa: F401
    from kiro_crew.messaging.link import _in_namespace  # noqa: F401
    from kiro_crew.messaging.link import canonical_key  # noqa: F401
    from kiro_crew.platform import redact_log_via_context  # noqa: F401
    from kiro_crew.runtime_ownership import release_session_lease  # noqa: F401
    from kiro_crew.sandbox import configured_sandbox_mode  # noqa: F401
    from kiro_crew.sandbox import scrub_agent_subprocess_env  # noqa: F401
    from kiro_crew.sandbox import wrap_argv  # noqa: F401
    from kiro_crew.search_shown_text import installed_text, rules_added, shown_text  # noqa: F401
    from kiro_crew.security import redact  # noqa: F401
    from kiro_crew.security import redact_credentials  # noqa: F401
    from kiro_crew.security import redact_exfiltration_urls  # noqa: F401
    from kiro_crew.validation import sanitize_string  # noqa: F401
    from kiro_crew.validation_parts.core_agent_schemas import SPAWN_BATCH_MEMBERS_MAX  # noqa: F401
    from kiro_crew import usage_limit_pause  # noqa: F401
    from kiro_crew import workload_identity as _workload_identity  # noqa: F401
    from kiro_crew.agent_sdk import engine_sign_in  # noqa: F401
    from kiro_crew.agent_sdk.drivers.acp import (  # noqa: F401
        resolve_kiro_bin_for_spawn as _resolve_kiro_bin_for_spawn,
    )
    from kiro_crew.agent_sdk.kas_machine import person_vault_fenced  # noqa: F401
    from kiro_crew.dashboard import decision_cards_kept  # noqa: F401
    from kiro_crew.dashboard import usage_limit_refresh as _limit_refresh  # noqa: F401
    from kiro_crew.dashboard.handlers import kiro_usage_api  # noqa: F401
    from kiro_crew.dashboard.handlers import kiro_usage_api_key  # noqa: F401
    from kiro_crew.dashboard.handlers import plan_credit_alerts  # noqa: F401
    from kiro_crew.dashboard.handlers.kiro_usage_fields import has_reading  # noqa: F401
    from kiro_crew.dashboard.handlers.kiro_usage_fields import names_reading  # noqa: F401
    from kiro_crew.dashboard.handlers.kiro_vault_identity import vault_identity  # noqa: F401
    from kiro_crew.dashboard.handlers.kiro_vault_identity import (  # noqa: F401
        vault_identity_snapshot,
    )
    from kiro_crew.dashboard.kiro_readiness import _POLL_GATE_MAX_AGE_SECS  # noqa: F401
    from kiro_crew.dashboard.kiro_readiness import reject_if_kiro_unverified  # noqa: F401
    from kiro_crew.dashboard.kiro_readiness import track_kiro_identity  # noqa: F401
    from kiro_crew.dashboard.state import DashboardState  # noqa: F401
    from kiro_crew.executors import subprocess_executor  # noqa: F401
    from kiro_crew.kiro_prerequisite import _whoami_skip_allowed  # noqa: F401
    from kiro_crew.kiro_prerequisite import identity_stamp_mismatch  # noqa: F401
    from kiro_crew.kiro_prerequisite import spawn_supervised_oneshot  # noqa: F401
    from kiro_crew.platform_compat import _SUBPROCESS_NO_WINDOW  # noqa: F401
    from kiro_crew.platform_compat import awake_now  # noqa: F401
    from kiro_crew.platform_compat import kill_and_reap  # noqa: F401
    from kiro_crew.sandbox import cgroup_scope_argv  # noqa: F401
    from kiro_crew.sandbox_wrap import held_wrap  # noqa: F401

from kiro_crew import _facade_mirror
from kiro_crew.dashboard.handlers._shared import guard_owner_surface_routes

logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")

# ``kiro_crew.dashboard.handlers.sessions`` stays the import path and the patch surface
# of the session routes. It keeps no code of its own: the code lives in the owner modules
# below, one responsibility each, lowest layer first: the first owner that binds a name
# answers a read of it. ``_facade_mirror`` keeps a patch whole -- a write or delete of a
# name through this module lands in every owner that binds it, and here too when this
# module binds it -- and no owner imports this module at run time.
_OWNERS = (
    "kiro_crew.dashboard.handlers.sessions_parts.usage_scrape",
    "kiro_crew.dashboard.handlers.sessions_parts.vault_usage",
    "kiro_crew.dashboard.handlers.sessions_parts.usage_refresh",
    "kiro_crew.dashboard.handlers.sessions_parts.app_scope",
    "kiro_crew.dashboard.handlers.sessions_parts.history_reads",
    "kiro_crew.dashboard.handlers.sessions_parts.summaries",
    "kiro_crew.dashboard.handlers.sessions_parts.delete_claim",
    "kiro_crew.dashboard.handlers.sessions_parts.slot_teardown",
    "kiro_crew.dashboard.handlers.sessions_parts.delete_routes",
    "kiro_crew.dashboard.handlers.sessions_parts.live_turn",
    "kiro_crew.dashboard.handlers.sessions_parts.tool_policy",
    "kiro_crew.dashboard.handlers.sessions_parts.restart",
    "kiro_crew.dashboard.handlers.sessions_parts.message_search",
    "kiro_crew.dashboard.handlers.sessions_parts.memory_route",
    "kiro_crew.dashboard.handlers.sessions_parts.health",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
# The three routes that verify and scope their own caller, bound here so the guard at the
# bottom of this module can name them as the ones it leaves unwrapped.
from kiro_crew.dashboard.handlers.sessions_parts.live_turn import (  # noqa: E402, F401
    api_session_directive,
    api_session_keepalive,
)
from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import (  # noqa: E402, F401
    api_session_tool_policy,
)

#: Name this module serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the family, as the one module bound it.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))


# Every ``api_session*`` handler is an owner surface, so a private member's
# internal call is refused before it runs (audit label = handler name). These
# three verify and scope their own caller instead.
guard_owner_surface_routes(
    globals(),
    prefix="api_session",
    member_scoped=frozenset(
        {"api_session_directive", "api_session_keepalive", "api_session_tool_policy"}
    ),
)
