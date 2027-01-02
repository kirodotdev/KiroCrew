"""Non-chat HTTP handlers — status, system, cron, lessons, spawn, logs, SSE.

System metrics (CPU, memory, network, disk) are in ``handlers_system.py``.
This module re-exports ``api_status`` and ``api_system`` for backward compat.

Six handler modules are not imported with the package: their names are read from the
owner, which is imported on first access (the end of this module), so a test that
imports the package does not also load what only those modules import.
"""

from __future__ import annotations

import importlib
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Imports accessed by submodules via late-binding (_h.X pattern)
from kiro_crew.config.loader import KiroCrewConfig, config_dir, config_path  # noqa: F401
from kiro_crew.dashboard.handlers_system import (  # noqa: F401
    api_compliance_yolo_status,
    api_governance_channels,
    api_leaked_runtimes,
    api_leaked_runtimes_reclaim,
    api_sso_ttl,
    api_status,
    api_system,
)
from kiro_crew.dashboard.origin import is_loopback  # noqa: F401
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.security import (  # noqa: F401
    is_sensitive_canonical_path,
    is_sensitive_path,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.session import _sync_kill_provider  # noqa: F401


def sel():
    """Dynamic sel() that always resolves from kiro_crew.sel for test patching."""
    from kiro_crew.sel import sel as _s

    return _s()


logger = logging.getLogger(__name__)


# ── Cron & Lessons (extracted to handlers/cron.py) ──
from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard  # noqa: E402, F401

# ── Memory (extracted to handlers/memory.py) ──
from kiro_crew.dashboard.handlers._shared import (  # noqa: E402, F401
    _blocks_reads_session,
    _get_active_workspace,
    _get_lessons,
    _get_memory,
    _get_skills,
    _is_restricted_session,
    _resolve_package_skill_path,
)

# ── Agents (extracted to handlers/agents.py) ──
from kiro_crew.dashboard.handlers.agents import (  # noqa: E402, F401
    _find_agent_config,
    _get_config_lock,
    _installed_agent_config,
    api_agent_config,
    api_agent_detail,
    api_agent_fork,
    api_agent_publish,
    api_agent_reset,
    api_agents_installed,
    api_capability_agents_install,
    api_capability_agents_list,
    api_capability_agents_uninstall,
    api_capability_mcp_install,
    api_capability_mcp_list,
    api_capability_mcp_registry,
    api_capability_mcp_uninstall,
    api_capability_plugins_list,
    api_capability_plugins_sync,
    api_capability_skills_install,
    api_capability_skills_list,
    api_capability_skills_uninstall,
    api_config_schema,
    api_default_agent,
    api_effort_levels,
    api_kirocrew_agent_avatar_get,
    api_kirocrew_agent_avatar_upload,
    api_kirocrew_agent_delete,
    api_kirocrew_agent_resolved_model,
    api_kirocrew_agent_update,
    api_kirocrew_agents,
    api_kirocrew_agents_create,
    api_kirocrew_agents_sync,
    api_models,
    api_slash_commands,
)

# ── Crew appearance library (handlers/appearances.py) ──
from kiro_crew.dashboard.handlers.appearances import (  # noqa: E402, F401
    api_appearance_delete,
    api_appearance_detail,
    api_appearance_slot,
    api_appearance_sound,
    api_appearances_import,
    api_appearances_list,
    api_appearances_petdex_fetch,
)

# ── Browser Harness: Settings -> Browser status, install job, test, disconnect
# (handlers/browser_harness_status.py). Owner-only; the internal secret is refused. ──
from kiro_crew.dashboard.handlers.browser_harness_status import (  # noqa: E402, F401
    api_browser_harness_disconnect,
    api_browser_harness_install,
    api_browser_harness_status,
    api_browser_harness_test,
    stop_browser_harness_install,
)

# ── Connections OAuth relay (handlers/connections.py) ──
from kiro_crew.dashboard.handlers.connections import (  # noqa: E402, F401
    api_connections_cancel,
    api_connections_disconnect,
    api_connections_mint,
    api_connections_mint_state,
    api_connections_oauth_callback,
    api_connections_oauth_client_delete,
    api_connections_oauth_client_put,
    api_connections_oauth_clients,
    api_connections_premint,
    api_connections_status,
    api_connections_test,
    api_mcp_oauth_relay,
)
from kiro_crew.dashboard.handlers.connections_access_token import (  # noqa: E402, F401
    api_connections_access_token_delete,
    api_connections_access_token_post,
)
from kiro_crew.dashboard.handlers.connections_app_manifest import (  # noqa: E402, F401
    api_connections_app_manifests,
)

# ── Session crew log (handlers/crew_log.py) ──
from kiro_crew.dashboard.handlers.crew_log import (  # noqa: E402, F401
    api_crew_log_resolve,
    api_crew_log_sessions,
    api_crew_log_unit_page,
    api_crew_log_unit_projection,
    api_session_crew_log,
    api_session_crew_log_projection,
    api_session_crew_log_projections,
    install_crew_log_publisher,
)
from kiro_crew.dashboard.handlers.cron import (  # noqa: E402, F401
    api_cron_ack,
    api_cron_batch_delete,
    api_cron_cancel,
    api_cron_delete,
    api_cron_enable,
    api_cron_folders,
    api_cron_folders_create,
    api_cron_folders_delete,
    api_cron_folders_update,
    api_cron_get,
    api_cron_history,
    api_cron_history_all,
    api_cron_history_detail,
    api_cron_run,
    api_cron_script_source,
    api_cron_secret_grant,
    api_cron_to_chat,
    api_cron_tools,
    api_cron_update,
    api_crons,
    api_crons_create,
    api_lessons,
    api_lessons_create,
    api_lessons_delete,
    api_lessons_trigger,
    api_lessons_update,
)

# ── Diagnostics / Report a Problem (handlers/diagnostics.py) ──
from kiro_crew.dashboard.handlers.diagnostics import (  # noqa: E402, F401
    api_diagnostics_collect,
    api_diagnostics_download,
)

# ── Files & Workspaces (extracted to handlers/files.py) ──
from kiro_crew.dashboard.handlers.files import (  # noqa: E402, F401
    _validate_dashboard_path,
    _write_file_restricted,
    api_browse_create_dir,
    api_browse_dirs,
    api_browse_files,
    api_channel_upload_file,
    api_dashboard_config,
    api_directory_upload,
    api_file_diff,
    api_file_download,
    api_file_grep,
    api_file_kinds,
    api_file_office_preview,
    api_file_raw,
    api_file_read,
    api_file_search,
    api_file_sheet,
    api_file_stream,
    api_file_watch,
    api_file_write,
    api_outbox_download,
    api_outbox_list,
    api_outbox_notify,
    api_path_complete,
    api_project_git,
    api_project_git_branch_diff,
    api_project_git_log,
    api_project_git_repos,
    api_project_git_status,
    api_project_tree,
    api_reveal_path,
    api_screenshot,
    api_slack_upload_file,
    api_upload,
    api_upload_file,
    api_workspaces,
    api_workspaces_create,
    api_workspaces_delete,
    api_workspaces_update,
)
from kiro_crew.dashboard.handlers.job_deny_rules import (  # noqa: E402, F401
    api_cron_deny_rules,
)
from kiro_crew.dashboard.handlers.kiro_prerequisite import (  # noqa: E402, F401
    api_kiro_prerequisite_repair_specs,
    api_kiro_prerequisite_status,
    api_kiro_prerequisite_update_cli,
)
from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402, F401
    _bg_mcp_probe,
    _sync_mcp_to_agent,
    api_mcp_active,
    api_mcp_apply,
    api_mcp_gateway_enable,
    api_mcp_gateway_metrics,
    api_mcp_gateway_server_launch,
    api_mcp_gateway_server_launches,
    api_mcp_gateway_servers,
    api_mcp_gateway_set_stub,
    api_mcp_gateway_status,
    api_mcp_global_scopes,
    api_mcp_measure_progress,
    api_mcp_measure_start,
    api_mcp_probe,
    api_mcp_probe_cached,
    api_mcp_probe_one,
    api_mcp_quarantine_clear,
    api_mcp_remove,
    api_mcp_resolve_refresh,
    api_mcp_server_detail,
    api_mcp_servers,
    api_mcp_sync,
    api_mcp_toggle,
    api_mcp_toggle_all,
    api_mcp_toggle_tool,
    api_mcp_unreadable_files,
)

# ── Crew Members (handlers/members.py) ──
from kiro_crew.dashboard.handlers.members import (  # noqa: E402, F401
    api_member_activity,
    api_member_briefing,
    api_member_fresh_start,
    api_member_greet,
    api_member_projections,
    api_member_rules_get,
    api_member_rules_put,
    api_member_soul_get,
    api_member_soul_put,
    api_member_thread,
    api_member_wake,
    api_members,
)
from kiro_crew.dashboard.handlers.memory import (  # noqa: E402, F401
    _get_vector_store,
    _redact_memory_field,
    _set_migrated,
    api_memory_carve,
    api_memory_consolidate,
    api_memory_context_preview,
    api_memory_disable_embeddings,
    api_memory_embedding_model,
    api_memory_embedding_status,
    api_memory_enable_embeddings,
    api_memory_episodic_delete,
    api_memory_episodic_list,
    api_memory_episodic_search,
    api_memory_events,
    api_memory_graph,
    api_memory_history,
    api_memory_import,
    api_memory_migrate,
    api_memory_observability,
    api_memory_preferences,
    api_memory_projects,
    api_memory_promote,
    api_memory_semantic,
    api_memory_semantic_delete,
    api_memory_semantic_write,
    api_memory_settings,
    api_memory_stats,
)

# ── Memory store administration (handlers/memory_admin.py) ──
from kiro_crew.dashboard.handlers.memory_admin import (  # noqa: E402, F401
    api_memory_backup,
    api_memory_backups,
    api_memory_ownerless_stores,
    api_memory_restore,
    api_memory_restore_cancel,
    api_memory_retired,
    api_memory_retired_restore,
    api_memory_stores,
)
from kiro_crew.dashboard.handlers.memory_copy_jobs import (  # noqa: E402, F401
    api_memory_copy_job_start,
    api_memory_copy_job_undo,
    api_memory_copy_jobs,
    api_memory_copy_jobs_outgoing,
)
from kiro_crew.dashboard.handlers.memory_edit import (  # noqa: E402, F401
    api_memory_bulk_apply,
    api_memory_bulk_preview,
    api_memory_record_history,
    api_memory_records,
    api_memory_records_refresh,
)
from kiro_crew.dashboard.handlers.memory_graph_layout_api import (  # noqa: E402, F401
    api_memory_graph_nodes,
    api_memory_graph_overview,
    api_memory_graph_search,
    api_memory_graph_select,
)
from kiro_crew.dashboard.handlers.memory_kiro import (  # noqa: E402, F401
    api_memory_kiro_item,
    api_memory_kiro_list,
    api_memory_kiro_sync,
)
from kiro_crew.dashboard.handlers.memory_member import (  # noqa: E402, F401
    api_memory_recall,
    api_memory_seed,
)

# ── Memory providers (handlers/memory_provider.py) ──
from kiro_crew.dashboard.handlers.memory_provider import (  # noqa: E402, F401
    api_memory_provider_conformance,
    api_memory_provider_get,
    api_memory_provider_item,
    api_memory_provider_item_revisions,
    api_memory_provider_items,
    api_memory_provider_items_create,
    api_memory_provider_put,
)
from kiro_crew.dashboard.handlers.memory_provider_bench import (  # noqa: E402, F401
    api_bench_compare,
    api_bench_evalset,
    api_bench_evalsets,
    api_bench_run,
    api_bench_run_report,
    api_bench_run_resume,
    api_bench_runs,
    api_bench_suite_fetch,
    api_bench_suites,
)
from kiro_crew.dashboard.handlers.memory_provider_migrations import (  # noqa: E402, F401
    api_memory_provider_export,
    api_memory_provider_import,
    api_memory_provider_migration,
    api_memory_provider_migration_resume,
    api_memory_provider_migration_rollback,
    api_memory_provider_migrations,
)

# ── Messaging (extracted to handlers/messaging.py) ──
from kiro_crew.dashboard.handlers.messaging import (  # noqa: E402, F401
    _redact,
    _resolve_session_target,
    _sanitize_blocks,
    api_channel_folder_backfill,
    api_delete_message,
    api_discord_config_get,
    api_discord_config_save,
    api_discord_intents_get,
    api_feishu_config_get,
    api_feishu_config_save,
    api_feishu_sdk_install,
    api_imessage_config_get,
    api_imessage_config_save,
    api_notification_ack,
    api_notification_agent_dismiss,
    api_notification_agent_push,
    api_notification_bot_rules_delete,
    api_notification_bot_rules_get,
    api_notification_channel_settings,
    api_notification_channels,
    api_notification_delete,
    api_notification_dnd_get,
    api_notification_dnd_put,
    api_notification_feedback,
    api_notification_inbox_dismiss,
    api_notification_mute,
    api_notification_unack,
    api_notifications,
    api_notifications_ack_all,
    api_notifications_clear,
    api_send_message,
    api_slack_code_channel_agents,
    api_slack_config_get,
    api_slack_config_save,
    api_slack_history,
    api_slack_manifest,
    api_slack_manifest_status,
    api_slack_owner_claim_cancel,
    api_slack_owner_claim_confirm,
    api_slack_owner_claim_get,
    api_slack_owner_claim_start,
    api_slack_pins,
    api_slack_profile,
    api_slack_reactions,
    api_slack_reconnect,
    api_spawn,
    api_spawn_continue,
    api_spawn_delete,
    api_spawn_list,
    api_spawn_lost,
    api_spawn_mark_collected,
    api_spawn_release,
    api_spawn_retry,
    api_spawn_status,
    api_spawn_steer,
    api_spawn_stop_all,
    api_teams_activity,
    api_teams_config_get,
    api_teams_config_save,
    api_telegram_config_get,
    api_telegram_config_save,
    api_update_message,
    api_webex_config_get,
    api_webex_config_save,
    api_wecom_config_get,
    api_wecom_config_save,
)

# ── Rendered slides for the file panel (handlers/office_slides.py, office_deck.py) ──
from kiro_crew.dashboard.handlers.office_deck import api_file_office_deck  # noqa: E402, F401
from kiro_crew.dashboard.handlers.office_slides import (  # noqa: E402, F401
    api_file_office_slide,
    api_file_office_slides,
)
from kiro_crew.dashboard.handlers.prompts import (  # noqa: E402, F401
    MAX_PROMPT_BYTES,
    _extract_sop_description,
    _find_prompt,
    _gated_sop_description,
    _local_prompt_scan_root,
    _plain_stem_ok,
    _prompt_read_root,
    _prompt_read_within_root,
    _redact_prompt,
    _resolve_prompt_dir,
    api_prompt_detail,
    api_prompts,
    api_prompts_create,
    api_skill_detail,
    api_skill_file,
    api_skill_inject_on_trigger,
    api_skill_pending_approve,
    api_skill_pending_detail,
    api_skill_pending_dismiss,
    api_skill_pin,
    api_skill_restore_builtin,
    api_skill_tree,
    api_skills,
    api_skills_create,
    api_skills_pending,
    api_skills_pending_dismiss_all,
    api_skills_trust,
    api_skills_trust_grant,
    api_skills_trust_revoke,
    api_skills_uninstalled,
)

# ── Session work ledger (handlers/session_ledger.py) ──
from kiro_crew.dashboard.handlers.session_ledger import (  # noqa: E402, F401
    api_session_ledger_get,
    api_session_ledger_record,
)

# ── Sessions (extracted to handlers/sessions.py) ──
from kiro_crew.dashboard.handlers.sessions import (  # noqa: E402, F401
    _SHUTDOWN_TIMEOUT_SECS,
    _fetch_usage_bg,
    _parse_usage,
    _remove_slot_for_history_key,
    _reset_all_sessions,
    api_approval_resolve,
    api_approvals,
    api_session_archive_list,
    api_session_archive_read,
    api_session_delete,
    api_session_detail,
    api_session_directive,
    api_session_keepalive,
    api_session_meta,
    api_session_tool_policy,
    api_sessions,
    api_sessions_clear,
    api_sessions_clearable_count,
    api_sessions_health,
    api_sessions_memory,
    api_sessions_restart,
    api_sessions_search,
    api_sessions_search_messages,
    api_sessions_summarize,
    api_sessions_usage,
    api_sessions_usage_refresh,
)

# ── Skill context budget (extracted to handlers/skill_budget.py) ──
from kiro_crew.dashboard.handlers.skill_budget import (  # noqa: E402, F401
    api_skills_budget,
)

# ── Skill overlap audit (handlers/skills_audit.py) ──
from kiro_crew.dashboard.handlers.skills_audit import api_skills_audit  # noqa: E402, F401
from kiro_crew.dashboard.handlers.sso_login import (  # noqa: E402, F401
    api_sso_login_ws,
)
from kiro_crew.dashboard.handlers.steering import (  # noqa: E402, F401
    STEERING_FILE_MAX_BYTES,
    api_steering,
    api_steering_create,
    api_steering_detail,
    list_steering_blocking,
    resolve_steering_file,
    steering_roots,
)
from kiro_crew.dashboard.handlers.tailnet import (  # noqa: E402, F401
    api_tailnet_status,
)
from kiro_crew.dashboard.handlers.tailnet_mobile import (  # noqa: E402, F401
    api_tailnet_mobile_clear_overrides,
    api_tailnet_mobile_configure,
    api_tailnet_mobile_publish,
    api_tailnet_mobile_qr,
    api_tailnet_mobile_status,
    api_tailnet_mobile_unpublish,
)

# ── Crewmate teams (handlers/teams.py) ──
from kiro_crew.dashboard.handlers.teams import (  # noqa: E402, F401
    api_teams_create,
    api_teams_delete,
    api_teams_list,
    api_teams_update,
)

# ── MCP Apps message/call endpoints (handlers/mcp_apps.py) ──
# DELIBERATELY NOT IMPORTED HERE. MCP Apps are feature-gated behind
# ``mcp_gateway.apps_enabled``, and the module imports the gateway backend at
# module scope — an eager import here would put the entire optional gateway
# subsystem on the dashboard boot path, which ``no-new-work-on-gateway-boot-path``
# clause 5 forbids ("gate the import, not just the handler"). ``server._deferred``
# binds the two routes at boot and imports this module on the first request,
# exactly as the work_ledger and session-control routes do.


# ── Durable task queue + capacity view (handlers/tasks.py) ──
async def api_task_action(request):
    from kiro_crew.dashboard.handlers.tasks import api_task_action as handler

    return await handler(request)


async def api_task_cancel(request):
    from kiro_crew.dashboard.handlers.tasks import api_task_cancel as handler

    return await handler(request)


async def api_task_detail(request):
    from kiro_crew.dashboard.handlers.tasks import api_task_detail as handler

    return await handler(request)


async def api_task_timeline(request):
    from kiro_crew.dashboard.handlers.tasks import api_task_timeline as handler

    return await handler(request)


async def api_tasks_list(request):
    from kiro_crew.dashboard.handlers.tasks import api_tasks_list as handler

    return await handler(request)


async def api_tasks_summary(request):
    from kiro_crew.dashboard.handlers.tasks import api_tasks_summary as handler

    return await handler(request)


from kiro_crew.dashboard.handlers.prompt_as_sent import (  # noqa: E402, F401
    api_prompt_as_sent,
)
from kiro_crew.dashboard.handlers.telemetry import (  # noqa: E402, F401
    api_beacon_status,
    api_collection_status,
    api_context_trace,
    api_telemetry_startup,
    api_usage_turns,
)
from kiro_crew.dashboard.handlers.telemetry_app_view import (  # noqa: E402, F401
    api_app_view,
)
from kiro_crew.dashboard.handlers.telemetry_chat_spend import (  # noqa: E402, F401
    api_usage_chat_spend,
)
from kiro_crew.dashboard.handlers.telemetry_onboarding_step import (  # noqa: E402, F401
    api_onboarding_step,
)
from kiro_crew.dashboard.handlers.telemetry_ui_control import (  # noqa: E402, F401
    api_ui_control_clicked,
)
from kiro_crew.dashboard.handlers.terminal import (  # noqa: E402, F401
    api_terminal_complete,
    api_terminal_create,
    api_terminal_delete,
    api_terminal_list,
    api_terminal_redact,
    api_terminal_ws,
    poll_terminal_titles,
    reap_orphaned_terminals,
)

# ── Themes: HTTP handlers (extracted to handlers/themes.py) ──
from kiro_crew.dashboard.handlers.themes import (  # noqa: E402, F401
    api_theme_asset,
    api_theme_detail,
    api_theme_overlay,
    api_theme_topbar,
    api_themes,
    api_themes_create,
    api_themes_install,
    api_themes_install_zip,
    api_themes_refresh,
)

# ── Browser UI preference backup (extracted to handlers/ui_prefs.py) ──
from kiro_crew.dashboard.handlers.ui_prefs import (  # noqa: E402, F401
    api_ui_prefs,
)

# ── Updates & Logs (extracted to handlers/updates.py) ──
# NOTE: api_stream passes update_available= to status_snapshot (see updates_streams.py)
from kiro_crew.dashboard.handlers.updates import (  # noqa: E402, F401
    _UPDATE_CHECK_INTERVAL,
    _do_update_check,
    _log_ring,
    _QueueLogHandler,
    _RingLogHandler,
    _update_info,
    _version_key,
    api_changelog,
    api_gateway_restart,
    api_gateway_restart_census,
    api_log_level,
    api_log_level_get,
    api_logs,
    api_releases,
    api_stream,
    api_update_apply,
    api_update_approve,
    api_update_arm,
    api_update_arm_status,
    api_update_auto,
    api_update_auto_pin,
    api_update_cancel,
    api_update_channel,
    api_update_check,
    api_update_check_now,
    api_update_disarm,
    api_update_revalidate,
    api_update_simulate,
    get_update_info,
    install_log_ring_handler,
)
from kiro_crew.dashboard.handlers.usage import (  # noqa: E402, F401
    api_kiro_usage,
    api_usage,
)
from kiro_crew.dashboard.handlers.usage_series import api_usage_series  # noqa: E402, F401
from kiro_crew.dashboard.handlers.usage_wrapped import api_usage_wrapped  # noqa: E402, F401
from kiro_crew.dashboard.handlers.wakatime import (  # noqa: E402, F401
    api_wakatime_export,
    api_wakatime_oauth_authorize,
    api_wakatime_oauth_callback,
    api_wakatime_oauth_disconnect,
    api_wakatime_oauth_status,
    api_wakatime_stats,
)

# ── Themes: validation/parsing core (extracted to theme_validate.py) ──
from kiro_crew.dashboard.theme_validate import (  # noqa: E402, F401
    _CSS_VALUE_ALLOWED_RE,
    _THEME_CSS_VARS_SET,
    _sanitize_css_value,
    _slugify_theme_name,
    _strip_to_allowed_vars,
    _validate_theme_data,
)

# ── Conductor work ledger (handlers/work_ledger.py) ──
# DELIBERATELY NOT IMPORTED HERE. ``kirocrew-work`` is an opt-in MCP server, so its
# four handlers are an optional subsystem, and an eager import would put them on the
# gateway boot path — which ``no-new-work-on-gateway-boot-path`` clause 5 forbids
# ("gate the import, not just the handler"). ``server._deferred_work_ledger`` binds
# the routes at boot and imports the module on the first request instead, exactly as
# ``_deferred`` does for the feature-flagged session-control routes.


# ── Prompts & Skills (extracted to handlers/prompts.py) ──


_PROMPT_CACHE_TTL_SECS = 5.0
_prompt_cache: list[dict[str, Any]] | None = None
_prompt_cache_ts: float = 0


def _invalidate_prompt_cache() -> None:
    """Drop the prompt-list cache so the next ``/api/prompts`` read reflects a
    write immediately instead of after the TTL expires."""
    global _prompt_cache  # noqa: PLW0603
    _prompt_cache = None


def _prompt_dir_entry(path: Path, root_real: Path, src: str) -> dict[str, Any] | None:
    """A user-prompt entry for *path* under *root_real*, or ``None`` to refuse it.

    *root_real* is the prompt root RESOLVED ONCE by the caller, for the whole
    enumeration, never the root as the caller addressed it. Re-resolving that name
    here is what a directory swap defeats: with the root replaced by a link, both
    sides of the containment comparison resolve into the link's destination and
    every file under the directory the swap named looks confined. Compared against
    a value pinned before the swap, they are all refused instead — see
    ``prompts._local_prompt_scan_root``, which is where the pin is taken and where
    the window before it is closed.

    Every user-prompt entry is minted here — by the directory scan and by the
    exact-name lookup alike — so "the file a prompt names is a plain file inside
    that prompt's own directory" is a property of the entry rather than something
    each consumer has to re-establish. That matters because a consumer of the
    entry reads ``path``: the listing publishes its description, and an
    ``@mention`` injects the whole file into an agent turn.

    A project's ``.kiro/prompts`` is content the user CLONED, not content they
    authored, so the entry is refused when the name does not RESOLVE to a plain
    file still inside *prompts_dir*, or resolves onto an ``is_sensitive_path``
    target. Without that, a repository shipping
    ``creds.md -> ~/.aws/credentials`` gets that file's first heading published
    as a prompt description and the whole file injected on ``@creds`` — a file
    the agent's own read gate refuses outright. The same predicate the edition
    SOP walk above applies to its own entries; the difference is only that a
    project directory has an untrusted author.

    Refusals are narrow on purpose, because this decides whether a prompt EXISTS
    at all:

    * A linked ENTRY is refused, whatever it points at, and the test is
      ``is_link_or_junction`` — lstat-based, so nothing is dereferenced to reach
      the verdict, and a Windows junction (which ``is_symlink`` calls False) is
      covered. This is the SAME predicate the scoped read and both write verbs
      apply, and matching it is the point: those verbs refuse every link in
      either scope, so an entry this listing kept because the link happened to
      stay inside the directory named a file no other verb on this API would
      open, edit or delete. Refusing it here is what makes the LOCAL half of the
      listing offer exactly the names the local scoped read, update and delete
      can address. The cost is a hand-symlinked individual prompt under
      ``~/.kiro/prompts`` no longer appearing; a symlinked ``~/.kiro`` or a
      symlinked project root, the shapes a dotfile manager actually produces,
      are ancestor links rather than entry links and are unaffected.
    * Containment is compared resolved-to-resolved, because an ancestor link the
      user chose (that dotfile-managed ``~/.kiro``) must keep working — the same
      tolerance ``_local_prompt_dir_in_project`` sets.

      This gate deliberately says NOTHING about whether the root it is handed
      belongs where the caller thinks: a link is transparent to a resolved-to-
      resolved comparison, exactly as ``_linked_prompt_root`` documents. Deciding
      that a redirected root may not be served is therefore its callers' job, and
      for the local scope both of them do it — ``_list_aim_prompts`` and
      ``prompts._local_prompt_entry`` gate AND pin the root through
      ``prompts._local_prompt_scan_root`` first, so a checkout shipping
      ``.kiro/prompts -> ~/Documents`` yields an empty local library rather than a
      published one. The GLOBAL root is NOT symmetric: the global scoped read
      refuses a symlinked ``~/.kiro/prompts`` while ``_build_prompt_base`` still
      lists through it. That asymmetry predates the per-slot resolution and is left
      alone on purpose — ``~/.kiro/prompts`` is a location the OPERATOR chose, not
      one a cloned repository can name, and refusing it would withdraw the whole
      global library from anyone who stows that directory. It is still PINNED for
      the duration of the scan, which costs that scope nothing and keeps a swap
      landing mid-scan from redirecting it.
    * ``st_nlink > 1`` is refused: nothing legitimately hardlinks a prompt, and
      the scoped read already refuses a hardlinked prompt outright, so a listing
      that offered one would advertise a file its own scope will not serve.
    * An unreadable file is NOT refused. It keeps its entry with an empty
      description: a bad mode or a transient I/O error must surface as the read
      path's own error, not as a prompt silently vanishing from the user's
      library.
    * The stem must satisfy ``_plain_stem_ok``, the single predicate create, the
      scoped read and both write verbs already address a prompt by. A stem it
      rejects is one every other verb on this API answers ``invalid_name`` for, so
      listing it advertised a name nothing could open, edit or delete.

    A refusal to name one file must never be able to become an error for the
    library around it, so every filesystem call is wrapped and ``RuntimeError``
    is caught alongside ``OSError`` and ``ValueError``. The link refusal is what
    keeps a cloned project's ``loop.md -> loop.md`` out of ``resolve()`` in the
    first place — lstat sees a link and stops, dereferencing nothing — but
    ``resolve()`` signals a symlink loop with ``RuntimeError``, which is NOT an
    ``OSError``, so the ordinary catch would let an entry swapped for a loop
    between that lstat and this resolve take the whole listing down with a 500.
    """
    if not _plain_stem_ok(path.stem):
        return None
    try:
        if is_link_or_junction(path):
            return None
        resolved = path.resolve()
        if resolved.parent != root_real:
            return None
        # Not a link, so ``is_file`` dereferences nothing beyond the ancestor
        # links the containment check above has already vetted; it answers False
        # for a directory or a device node.
        if not path.is_file() or path.stat().st_nlink > 1:
            return None
        if is_sensitive_canonical_path(str(resolved)):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return {
        "name": path.stem,
        "fullName": path.stem,
        # Read through the no-link gate, pinned inside the ROOT this entry was
        # gated against: opening by name would re-resolve the path, so an entry
        # swapped for a link between the lstat above and that open would publish
        # its TARGET's heading here. The pinned root rather than the addressed one,
        # because the gate realpaths what it is given. See _gated_sop_description.
        "description": _gated_sop_description(path, root_real),
        # The as-addressed path, not the resolved one: the write paths address
        # this same name, and ``api_prompts`` displays it with ``$HOME`` folded to
        # ``~``, which a resolved path under a linked ``~/.kiro`` would defeat.
        "path": str(path),
        "package": "",
        "source": src,
    }


def _scan_prompt_dir(prompts_dir: Path, root_real: Path, src: str) -> list[dict[str, Any]]:
    """Emit prompt entries for every ``*.md`` under ``prompts_dir`` tagged ``src``.

    *prompts_dir* is the root as ADDRESSED, which is what must be walked — the
    entry reports that spelling, and ``api_prompts`` folds ``$HOME`` to ``~`` in
    it. *root_real* is the same root RESOLVED once by the caller, and it is the
    only thing every entry's containment is compared against; the two differ under
    a link, which is the whole reason the caller resolves it rather than this
    walk. Entries are minted by :func:`_prompt_dir_entry`, whose ``None`` is a
    refusal to name the file at all rather than a missing description.
    """
    entries: list[dict[str, Any]] = []
    if not prompts_dir.is_dir():
        return entries
    for f in sorted(prompts_dir.glob("*.md")):
        entry = _prompt_dir_entry(f, root_real, src)
        if entry is not None:
            entries.append(entry)
    return entries


def _list_aim_prompts(project_dir: Path | None = None) -> list[dict[str, Any]]:
    """Discover agent SOPs from edition-contributed prompt roots and user prompts.

    Edition SOP roots come from ``PromptSourceProvider.prompt_source_roots()`` (CPP
    seam; public Default ``[]``), read fail-closed through ``safe_context_call``.
    Each root is walked generically (``rglob('*.sop.md')``) — no ``~/.aim``
    package layout or eventId resolution — and every SOP is emitted with
    ``source: "package"``. User-authored prompts under ``~/.kiro/prompts`` are
    still discovered (``source: "global"``).

    ``project_dir`` is the caller's already-resolved local project (or ``None``).
    The caller resolves it — ``slot.project`` on the chat surface,
    ``prompts._prompt_local_project`` on the HTTP surface — because this function
    is shared by callers whose notion of "the current project" differs, and the
    process-wide ``KIROCREW_PROJECT_DIR`` is neither of them. Resolving in the
    caller is also what lets ``list`` and ``create`` be handed the SAME project
    and so agree on where "local" is. When ``project_dir`` is given, its
    ``.kiro/prompts`` are emitted with ``source: "local"``.

    Caching: only the project-independent portion (package SOPs + global user
    prompts, i.e. the ``project_dir is None`` result) is cached under the
    5s TTL. When ``project_dir`` is supplied the cached global portion is reused
    (or built) but the local prompts are appended fresh and the combined result
    is never cached — otherwise a cached answer for one project would be served
    to a caller that resolved a different one.
    """
    global _prompt_cache, _prompt_cache_ts  # noqa: PLW0603
    now = time.monotonic()
    if _prompt_cache is not None and now - _prompt_cache_ts < _PROMPT_CACHE_TTL_SECS:
        base = [dict(p) for p in _prompt_cache]
    else:
        base = _build_prompt_base()
        _prompt_cache = base
        _prompt_cache_ts = now
        base = [dict(p) for p in base]

    if project_dir is not None:
        # Append this project's local prompts fresh; never cache the COMBINED
        # result under the single-slot _prompt_cache above — that slot is keyed by
        # nothing, so one project's local prompts stored in it are served to a
        # caller that resolved another. Keying a second cache by path would be
        # sound; it is left out because the invalidation surface is what costs:
        # every create/update/delete would have to invalidate the right key, and
        # a stale key is a prompt the user just wrote not appearing. The scan
        # itself is one directory's glob('*.md') plus a short read per file, so
        # the cache buys little. Every caller that reaches this branch is off the
        # event loop — the HTTP listers in an executor job, the palette build in
        # asyncio.to_thread — which is what makes an uncached scan affordable here.
        # The one PER-TURN caller, chat_runner's @mention expansion, deliberately
        # does NOT reach it: a scan there would cost a description read per prompt
        # in the directory on every turn beginning with '@', so it resolves its
        # single local candidate by exact name through prompts._local_prompt_entry
        # instead of scanning.
        #
        # The ROOT goes through _local_prompt_scan_root, which gates it with the
        # same _resolve_prompt_dir the scoped read and both write verbs use and
        # then PINS the inode that gate approved, rather than joining
        # ".kiro/prompts" onto the project. _prompt_dir_entry gates an ENTRY
        # against the root it is given, which by construction says nothing about
        # whether that root belongs to the project: a checkout shipping
        # ".kiro/prompts -> ~/Documents" makes every path inside it look
        # confined, so the listing would publish the filename and first heading
        # of every *.md in a directory the repository named, and @<stem> would
        # inject its contents — while every serving verb answers
        # linked_prompt_root for the same name. Pinning is what extends that to a
        # root swapped AFTER the gate ran: the entries then resolve outside the
        # pinned value and are refused. Either way a redirected root is a local
        # library with NO entries, which is what makes "listed" and "serveable"
        # one set for this scope.
        local_roots = _local_prompt_scan_root(Path(project_dir))
        if local_roots is not None:
            base.extend(_scan_prompt_dir(local_roots[0], local_roots[1], "local"))
    return base


def _build_prompt_base() -> list[dict[str, Any]]:
    """Build the project-independent prompt list: edition SOP roots + global user
    prompts under ``~/.kiro/prompts``. This portion is safe to cache because it
    does not depend on any caller's project."""
    result: list[dict[str, Any]] = []

    # Edition-contributed prompt/SOP roots (CPP seam). Deferred import (sel.py
    # pattern) so this package never imports the platform package at module load.
    from kiro_crew.platform.context import current_context, safe_context_call

    roots: list[Path] = safe_context_call(
        lambda: list(current_context().prompt_sources.prompt_source_roots()),
        fallback_factory=list,
        log_message="prompt_source_roots lookup failed; using none",
    )
    for root in roots:
        root = Path(root)
        try:
            if not root.is_dir():
                continue
            sop_files = sorted(root.rglob("*.sop.md"))
        except OSError:
            logger.debug("Skipping unreadable prompt root: %s", root)
            continue
        for sop_file in sop_files:
            try:
                resolved = str(sop_file.resolve())
            except OSError:
                continue
            if is_sensitive_canonical_path(resolved):
                logger.debug("Skipping sensitive path: %s", sop_file)
                continue
            name = sop_file.stem.removesuffix(".sop")
            result.append(
                {
                    "name": name,
                    "fullName": f"agent-sop:{name}",
                    "description": _extract_sop_description(sop_file),
                    "path": resolved,
                    "package": root.name,
                    "source": "package",
                }
            )

    # Also scan ~/.kiro/prompts/ for user-created global prompts (project-independent).
    # The root is resolved ONCE and every entry is contained against that value,
    # not against a name re-resolved per entry. This scope deliberately does NOT
    # refuse a linked root — that directory is a location the operator chose, and
    # refusing it would withdraw the whole global library from anyone who stows it
    # — so the resolution FOLLOWS the operator's link and its destination is the
    # root. Pinning it still costs nothing and denies a swap landing mid-scan, and
    # a resolve that cannot answer (a cyclic ~/.kiro, which raises RuntimeError
    # rather than OSError) yields no global entries instead of an unaudited 500.
    home = Path.home()
    global_dir = home / ".kiro" / "prompts"
    try:
        global_real = global_dir.resolve()
    except (OSError, RuntimeError):
        return result
    result.extend(_scan_prompt_dir(global_dir, global_real, "global"))
    return result


# Paid-AWS-service consent — the operator's confirmation surface for Amazon
# Polly (TTS) and Amazon Transcribe (STT). Sole writer of the keystone grant.
from kiro_crew.dashboard.handlers.aws_consent import (  # noqa: E402, F401
    api_aws_consent_delete,
    api_aws_consent_get,
    api_aws_consent_post,
)

# Project AWS profile binding (aws.project_profiles) — the composer's project
# chip reads and sets which named profile a project's sessions start with.
from kiro_crew.dashboard.handlers.aws_project_profile import (  # noqa: E402, F401
    api_aws_project_profile_get,
    api_aws_project_profile_put,
)

# The card for Bots that something else took out of config.json (Settings > Security).
from kiro_crew.dashboard.handlers.bots_missing import (  # noqa: E402, F401
    api_bots_missing,
    api_bots_missing_keep,
    api_bots_missing_put_back,
    api_bots_missing_undo,
)

# Quick asks: the parked ``ask`` op's poll (internal) and the owner's answer.
from kiro_crew.dashboard.handlers.browser_ask import (  # noqa: E402, F401
    api_browser_ask_answer,
    api_browser_ask_poll,
)

# The live browser card's owner-only legs: visibility, frame acks, takeover
# (claim / release / event) and open-in-browser. Cookie-authed; the internal
# secret is refused in the handler.
from kiro_crew.dashboard.handlers.browser_live import (  # noqa: E402, F401
    api_browser_input_claim,
    api_browser_input_event,
    api_browser_input_release,
    api_browser_live_ack,
    api_browser_live_close,
    api_browser_live_open_in_browser,
    api_browser_live_reopen,
    api_browser_live_visibility,
    bind_live_hub,
)

# The owner's media buttons on an app page (play, pause, seek, volume), owner-only.
from kiro_crew.dashboard.handlers.browser_media import api_browser_media  # noqa: E402, F401

# ── Browser ops: the ``browser`` MCP tool's forwarding leg (handlers/browser_ops.py) ──
from kiro_crew.dashboard.handlers.browser_ops import (  # noqa: E402, F401
    api_browser_handback,
    api_browser_op,
)

# The turn replay's owner-only read legs (list, one turn, one masked frame).
from kiro_crew.dashboard.handlers.browser_recordings import (  # noqa: E402, F401
    api_browser_recording_frame,
    api_browser_recording_get,
    api_browser_recordings_list,
)

# Computer use — the Settings config pair (browser, cookie-authed) plus the two
# loopback legs: ``invoke`` (the ``kirocrew-computer`` MCP shim's forward) and
# ``frame`` (the live-view mirror of an already-captured screenshot).
from kiro_crew.dashboard.handlers.computer_use import (  # noqa: E402, F401
    api_computer_use_config_get,
    api_computer_use_config_save,
    api_computer_use_frame,
    api_computer_use_invoke,
)

# The owner's desktop agent panel on macOS: its state, summon, ask, the run controls,
# and the panel's own input marks.
from kiro_crew.dashboard.handlers.computer_use_desktop_agent import (  # noqa: E402, F401
    api_desktop_agent_ask,
    api_desktop_agent_panel_input,
    api_desktop_agent_pause,
    api_desktop_agent_read,
    api_desktop_agent_resume,
    api_desktop_agent_stop,
    api_desktop_agent_summon,
    bind_desktop_agent,
)

# The owner's Computer Use live stream: the panel's visibility and frame acks.
from kiro_crew.dashboard.handlers.computer_use_live import (  # noqa: E402, F401
    api_computer_use_live_ack,
    api_computer_use_live_visibility,
    bind_computer_use_live_hub,
)

# System Settings' window frame for the macOS app's permission guide.
from kiro_crew.dashboard.handlers.computer_use_settings_window import (  # noqa: E402, F401
    api_desktop_agent_settings_window,
)

# Computer use setup (the first-use dialog and the Settings status card).
from kiro_crew.dashboard.handlers.computer_use_setup import (  # noqa: E402, F401
    api_computer_use_setup_get,
    api_computer_use_setup_post,
)

# Owner review of a hand-edited sealed keystone file (Settings > Security).
from kiro_crew.dashboard.handlers.config_pending import (  # noqa: E402, F401
    api_config_pending_apply,
    api_config_pending_discard,
    api_config_pending_list,
)

# ── Core (extracted to handlers/core.py) ──
from kiro_crew.dashboard.handlers.core import (  # noqa: E402, F401
    _DIST_DIR,
    _STATIC_DIR,
    _stt_prereq_commands,
    api_app_token,
    api_branding,
    api_health,
    api_kirocrew_config,
    api_kirocrew_config_patch,
    api_live,
    api_logout,
    api_logout_link,
    api_ready,
    api_security_posture,
    api_security_stats,
    api_sel_events,
    api_sel_verify,
    api_session_agent_result,
    api_session_agent_stream,
    api_session_agents_list,
    api_shutdown,
    api_stt_config,
    api_stt_ffmpeg_download,
    api_stt_polish,
    api_stt_prepare,
    api_stt_prewarm,
    api_stt_status,
    api_stt_transcribe,
    api_stt_vocabularies,
    api_theme_boot,
    api_theme_config,
    api_token_local,
    api_version,
    index,
    logo,
    pwa_file,
)

# Credential-redaction switch — owner-gated, and the ONLY writer of
# ``credential_redaction.json`` (see ``security.redaction_switch``).
from kiro_crew.dashboard.handlers.credential_redaction import (  # noqa: E402, F401
    api_credential_redaction_get,
    api_credential_redaction_put,
)

# Decision seam — the operator's switch for sending conversation state to Jev
# (sole writer of the ``decisions_consent.json`` keystone), plus the chat strip's
# verdict writer and folded report.
from kiro_crew.dashboard.handlers.decisions import (  # noqa: E402, F401
    api_decisions_consent_get,
    api_decisions_consent_put,
    api_decisions_feedback,
    api_decisions_local_model_delete,
    api_decisions_local_model_status,
    api_decisions_provider_get,
    api_decisions_provider_put,
)
from kiro_crew.dashboard.handlers.decisions_sagemaker import (  # noqa: E402, F401
    api_decisions_provider_sagemaker_test,
)

# MCP message-body fields — owner-gated, and the ONLY writer of
# ``mcp_body_fields.json`` (see ``security.mcp_body_fields``).
from kiro_crew.dashboard.handlers.mcp_body_fields import (  # noqa: E402, F401
    api_mcp_body_fields_add,
    api_mcp_body_fields_get,
    api_mcp_body_fields_remove,
)
from kiro_crew.dashboard.handlers.notifications_push import (  # noqa: E402, F401
    api_own_notification_ack,
    api_own_notifications,
    api_push_notification,
    api_push_subscribe,
    api_push_unsubscribe,
    api_vapid_public_key,
)
from kiro_crew.dashboard.handlers.onboarding_import import (  # noqa: E402, F401
    api_onboarding_import_apply,
    api_onboarding_import_scan,
    api_onboarding_import_state,
)
from kiro_crew.dashboard.handlers.optimizer import (  # noqa: E402, F401
    handle_optimize,
    handle_optimizer_instructions,
)

# The per-folder project-hooks choice (see ``kiro_crew.project_hooks_consent``).
from kiro_crew.dashboard.handlers.project_hooks_consent import (  # noqa: E402, F401
    api_project_hooks_consent_get,
    api_project_hooks_consent_put,
)

# Owner reveal of a removed credential -- the ONE reader of the in-memory
# ``security.reveal_store``; refuses every agent, app and non-owner caller.
from kiro_crew.dashboard.handlers.redacted_reveal import (  # noqa: E402, F401
    api_owner_value_reveal,
)

# MCP safety switches — owner-gated, the one dashboard writer of
# ``mcp.protect_kiro_permission_rules`` and ``mcp.honour_auto_approve``.
from kiro_crew.dashboard.handlers.safety_switches import (  # noqa: E402, F401
    api_safety_switches_get,
    api_safety_switches_put,
)

# SSH_AUTH_SOCK forward consent -- owner-gated, the ONLY in-tree writer of
# ``ssh_auth_sock_consent.json``. Grant is one owner POST, revoke one DELETE.
from kiro_crew.dashboard.handlers.ssh_auth_sock_consent import (  # noqa: E402, F401
    api_ssh_agent_consent_delete,
    api_ssh_agent_consent_get,
    api_ssh_agent_consent_post,
)
from kiro_crew.dashboard.handlers.tool_grants import (  # noqa: E402, F401
    api_tool_grant_add,
    api_tool_grant_remove,
    api_tool_grants_later,
    api_tool_grants_list,
)

# ── Read from the owner on first access (PEP 562) ──
# Each module below loads modules no other import of this package loads, so the
# package leaves them out; ``handlers.X`` still reaches every name. Nothing is cached,
# so a patch of the owner's name is what the package answers while it lasts. A name
# a function of this module reads stays an eager import above (a module's own global
# lookups bypass ``__getattr__``), and so does a name tests patch through the package
# (``monkeypatch``'s undo writes the original into this module).
if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.hooks import (  # noqa: F401
        _get_hook_store,
        _load_hook_context,
        _run_hook_agent,
        _run_hook_inner,
        _verify_hook_token,
        api_hook_detail,
        api_hook_test,
        api_hook_toggle,
        api_hooks,
        api_hooks_agent,
        api_hooks_agent_status,
        api_hooks_create,
        api_kiro_hooks,
        api_kiro_hooks_rescan,
        api_webhook_context_delete,
        api_webhook_test,
        api_webhook_token_create,
        api_webhook_token_delete,
        api_webhook_token_update,
        api_webhooks,
        api_webhooks_switch,
    )
    from kiro_crew.dashboard.handlers.members import (  # noqa: F401
        api_member_writing_style_delete,
        api_member_writing_style_get,
        api_member_writing_style_put,
    )
    from kiro_crew.dashboard.handlers.portability import (  # noqa: F401
        api_portability_export,
        api_portability_import,
        api_portability_preview,
    )
    from kiro_crew.dashboard.handlers.security import (  # noqa: F401
        api_denied_command_builtin_toggle,
        api_denied_command_user_add,
        api_denied_command_user_delete,
        api_denied_command_user_toggle,
        api_denied_commands_disable_all,
        api_denied_commands_list,
        api_governance_policy,
        api_trusted_app_grant,
        api_trusted_app_revoke,
        api_trusted_apps_allow_all,
        api_trusted_apps_list,
        api_trusted_registries_list,
        api_trusted_registry_grant,
        api_trusted_registry_revoke,
    )
    from kiro_crew.dashboard.handlers.session_storage import (  # noqa: F401
        api_session_inventory,
        api_session_inventory_detail,
        api_session_inventory_trash,
        api_session_storage,
        api_session_storage_cleanup,
        api_session_storage_empty,
        api_session_storage_empty_status,
        api_session_storage_restore,
    )
    from kiro_crew.dashboard.handlers.side import (  # noqa: F401
        api_side_close,
        api_side_open,
        api_side_queue_cancel,
        api_side_queue_edit,
        api_side_state,
        api_side_stop,
        api_side_tools,
        api_side_turn,
    )
    from kiro_crew.dashboard.handlers.taskrunner import (  # noqa: F401
        _run_refine,
        api_taskrunner_cancel,
        api_taskrunner_delete,
        api_taskrunner_execute_plan,
        api_taskrunner_export_yaml,
        api_taskrunner_from_chat,
        api_taskrunner_pause,
        api_taskrunner_plan,
        api_taskrunner_plan_cancel,
        api_taskrunner_plan_context,
        api_taskrunner_refine,
        api_taskrunner_refine_answer,
        api_taskrunner_refine_cancel,
        api_taskrunner_refine_status,
        api_taskrunner_rename,
        api_taskrunner_retry,
        api_taskrunner_start,
        api_taskrunner_status,
        api_taskrunner_to_chat,
        api_taskrunner_update_plan,
        api_taskrunner_update_task,
    )

_LAZY: dict[str, tuple[str, ...]] = {
    "kiro_crew.dashboard.handlers.hooks": (
        "_get_hook_store",
        "_load_hook_context",
        "_run_hook_agent",
        "_run_hook_inner",
        "_verify_hook_token",
        "api_hook_detail",
        "api_hook_test",
        "api_hook_toggle",
        "api_hooks",
        "api_hooks_agent",
        "api_hooks_agent_status",
        "api_hooks_create",
        "api_kiro_hooks",
        "api_kiro_hooks_rescan",
        "api_webhook_context_delete",
        "api_webhook_test",
        "api_webhook_token_create",
        "api_webhook_token_delete",
        "api_webhook_token_update",
        "api_webhooks",
        "api_webhooks_switch",
    ),
    # Read through the members facade, whose writing style owner is lazy (members.py).
    "kiro_crew.dashboard.handlers.members": (
        "api_member_writing_style_delete",
        "api_member_writing_style_get",
        "api_member_writing_style_put",
    ),
    "kiro_crew.dashboard.handlers.portability": (
        "api_portability_export",
        "api_portability_import",
        "api_portability_preview",
    ),
    "kiro_crew.dashboard.handlers.security": (
        "api_denied_command_builtin_toggle",
        "api_denied_command_user_add",
        "api_denied_command_user_delete",
        "api_denied_command_user_toggle",
        "api_denied_commands_disable_all",
        "api_denied_commands_list",
        "api_governance_policy",
        "api_trusted_app_grant",
        "api_trusted_app_revoke",
        "api_trusted_apps_allow_all",
        "api_trusted_apps_list",
        "api_trusted_registries_list",
        "api_trusted_registry_grant",
        "api_trusted_registry_revoke",
    ),
    "kiro_crew.dashboard.handlers.session_storage": (
        "api_session_inventory",
        "api_session_inventory_detail",
        "api_session_inventory_trash",
        "api_session_storage",
        "api_session_storage_cleanup",
        "api_session_storage_empty",
        "api_session_storage_empty_status",
        "api_session_storage_restore",
    ),
    "kiro_crew.dashboard.handlers.side": (
        "api_side_close",
        "api_side_open",
        "api_side_queue_cancel",
        "api_side_queue_edit",
        "api_side_state",
        "api_side_stop",
        "api_side_tools",
        "api_side_turn",
    ),
    "kiro_crew.dashboard.handlers.taskrunner": (
        "_run_refine",
        "api_taskrunner_cancel",
        "api_taskrunner_delete",
        "api_taskrunner_execute_plan",
        "api_taskrunner_export_yaml",
        "api_taskrunner_from_chat",
        "api_taskrunner_pause",
        "api_taskrunner_plan",
        "api_taskrunner_plan_cancel",
        "api_taskrunner_plan_context",
        "api_taskrunner_refine",
        "api_taskrunner_refine_answer",
        "api_taskrunner_refine_cancel",
        "api_taskrunner_refine_status",
        "api_taskrunner_rename",
        "api_taskrunner_retry",
        "api_taskrunner_start",
        "api_taskrunner_status",
        "api_taskrunner_to_chat",
        "api_taskrunner_update_plan",
        "api_taskrunner_update_task",
    ),
}
_OWNERS = {name: owner for owner, owned in _LAZY.items() for name in owned}

# Hidden from type checkers, as in ``acp/__init__.py``: they see the names through the
# ``TYPE_CHECKING`` imports above instead.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        if name not in _OWNERS:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        return getattr(importlib.import_module(_OWNERS[name]), name)


def __dir__() -> list[str]:
    return sorted({*globals(), *_OWNERS})
