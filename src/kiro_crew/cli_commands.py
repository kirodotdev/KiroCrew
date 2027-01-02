"""The facade over the CLI subcommand handlers, each held by a ``cli_commands_<command>`` owner."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import importlib
import importlib.util
import inspect
import json
import logging
import os
import re
import shutil
import stat
import sys
import time as _time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Error as StdlibSQLiteError
from typing import TYPE_CHECKING, NoReturn
from zoneinfo import ZoneInfo

import kiro_crew._facade_mirror as _facade_mirror
from kiro_crew import (
    __version__,
    app_lifecycle_client,
    beacon,
    crew_teams,
    model_registry,
    platform_compat,
)
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.agent import reset_agent_model
from kiro_crew.agent_sdk.provider_identity import is_claude_code
from kiro_crew.apps.backend import recorded_backend_port
from kiro_crew.apps.bridges import (
    SessionPointerCleanup,
    deregister_app,
    deregister_app_crons_from_service,
    discard_app_session_pointers,
    register_app,
    register_app_crons_with_service,
)
from kiro_crew.apps.manager import (
    disable_app,
    enable_app,
    get_app,
    get_app_manifest,
    install_app,
    list_apps,
    trust_grant_removal_blocked,
    uninstall_app,
)
from kiro_crew.apps.plugin_import import (
    PluginImportError,
    convert_plugin_package,
    find_plugin_manifest,
    normalize_app_name,
    read_manifest_name,
)
from kiro_crew.apps.scaffold import scaffold_app
from kiro_crew.config import config_dir
from kiro_crew.config.loader import (
    ConfigReadError,
    KiroCrewAgentConfig,
    KiroCrewConfig,
    WorkspaceConfig,
    WorkspaceDirUnusable,
    build_provider_factory,
    coerce_dict_section,
    config_local_path,
    config_path,
    materialize_workspace_dir,
    read_config_for_update,
    read_config_text,
    read_local_secret,
    update_config_locked,
)
from kiro_crew.config.sections import normalize_agent_model
from kiro_crew.cron import (
    _JOB_TIMEOUT_SECS,
    _SUBPROC_CLEANUP_ALLOWANCE_SECS,
    CronSchedule,
    CronService,
    CronStoreBusy,
    CronStoreUnreadable,
    format_schedule,
    get_local_tz,
    is_valid_timezone,
    lookup_cron_folder_id,
    parse_time_string,
    validate_managed_by,
)
from kiro_crew.cron_script import resolve_script_path
from kiro_crew.cron_trigger import trigger_cron_job
from kiro_crew.dashboard import tailnet, tailnet_serve
from kiro_crew.dashboard.origin import parse_dashboard_url
from kiro_crew.embeddings import (
    get_shared_embedder,
    make_sync_embed_fn,
    model_file_present,
    store_embedding_space_is_stale,
)
from kiro_crew.eval.judge import LLMJudge
from kiro_crew.eval.runner import EvalRunner, format_results, score_by_dimension
from kiro_crew.eval.scenario import AssertionType, load_scenario, load_scenarios
from kiro_crew.external_text import external_text_requires_redaction
from kiro_crew.hidden_leaf_staging import EnvStagingRefused
from kiro_crew.history import ConversationLog
from kiro_crew.hooks import safe_read_file
from kiro_crew.learn import LessonStore
from kiro_crew.loopback_http import loopback_urlopen
from kiro_crew.mcp_cron import (
    _vet_cron_capability_governance,
    _vet_script_file,
    _vet_shell_command,
)
from kiro_crew.member_memory_auth import require_member_memory_creation
from kiro_crew.member_workspace import (
    MemberWorkspaceUnavailable,
    provision_member_workspace,
    retire_unpublished_workspace,
)
from kiro_crew.members import (
    MemberNameError,
    check_crew_label,
    key_new_crew,
    validate_member_name,
)
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_stores import (
    DEFAULT_MEMORY_STORE,
    UnknownMemoryStore,
    memory_store_binding_defect,
    memory_store_namespace_lock,
    memory_store_version,
    named_store_or_empty,
    owned_store_path,
    persist_member_config,
    provision_member_memory,
    require_memory_store,
    resolve_declared_store,
    retire_unpublished_allocation,
)
from kiro_crew.platform import redact_log_via_context
from kiro_crew.port_resolution import _marker_port, resolve_client_port, resolve_client_port_ex
from kiro_crew.project_scope import scope_is_admissible, scope_selector_is_inadmissible
from kiro_crew.secrets.migrate import (
    MigrationConflictError,
    format_report,
    migrate_env_secrets,
)
from kiro_crew.security import (
    BUILTIN_DENIED_RULES,
    BUILTIN_DENY_PATTERNS,
    is_sensitive_path,
    redact,
    redact_credentials,
    redact_exfiltration_urls,
    scan_history,
    scan_memory,
)
from kiro_crew.sel import sel
from kiro_crew.subagent_wait_reasons import queued_wait_text
from kiro_crew.terminal_safe import _TERMINAL_CTRL_RE, safe_terminal_line
from kiro_crew.validation import (
    _AGENT_NAME_RE,
    _MODEL_NAME_RE,
    CHANNEL_ID_RE,
    CHANNEL_MAX_LEN,
    CRON_ADD_SCHEMA,
    MAX_SHORT_STRING,
    TEMPLATE_NAME_RE,
    WORKSPACE_NAME_RE,
    normalize_lesson_category,
)
from kiro_crew.vector_memory import (
    LessonWriteOutcome,
    VectorMemoryStore,
    _lesson_display_text,
    _lesson_scope,
    _lesson_scope_unusable,
    declared_store,
)

# Every command's handler lives in an owner below, a ``cli_commands_<command>`` module
# beside this one. Every name this module held still resolves as
# ``kiro_crew.cli_commands.<name>``: an owner's name is served from the owner that binds
# it, and a write through this module (``monkeypatch.setattr``, ``mock.patch``) reaches
# every owner holding the name (``kiro_crew._facade_mirror``).
# Owners never import this module; one imports another only from an earlier entry.
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.cli_commands_workspace",
    "kiro_crew.cli_commands_memory",
    "kiro_crew.cli_commands_gateway_api",
    "kiro_crew.cli_commands_app",
    "kiro_crew.cli_commands_agent",
    "kiro_crew.cli_commands_cron",
    "kiro_crew.cli_commands_security",
    "kiro_crew.cli_commands_eval",
    "kiro_crew.cli_commands_learn",
    "kiro_crew.cli_commands_secrets",
    "kiro_crew.cli_commands_usage",
    "kiro_crew.cli_commands_tailnet",
    "kiro_crew.cli_commands_telemetry",
    "kiro_crew.cli_commands_pod",
)
for _owner in _OWNERS:
    importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(sys.modules[__name__], _OWNERS, excluded=()).served)
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace
#: (``TYPE_CHECKING`` is the manifest's glue, not one of them).
__all__ = sorted(
    n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_") and n != "TYPE_CHECKING"
)

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.cli_commands_agent import (  # noqa: F401
        _LEFTOVER_FAILED,
        _agent_backend_or_exit,
        _agent_list_label,
        _agent_list_model,
        _agent_model_or_exit,
        _agent_reset_model,
        _handle_agent,
        _kiro_agent_or_exit,
        _memory_store_or_exit,
        _remove_deleted_agent_leftovers,
    )
    from kiro_crew.cli_commands_app import (  # noqa: F401
        _CHANNEL_APPROVE_ROUTE,
        _CHANNELS_DESC,
        _CHANNELS_LASTING_DESC,
        _DASHBOARD_REMEDY_BY_ACTION,
        _MEMBER_THREADS_DESC,
        _SESSION_APPROVAL_CONSENT_REQUIRED,
        _SESSION_APPROVAL_DESC,
        _app_already_gone,
        _app_declares_backend,
        _apply_through_gateway,
        _audit_file_only_toggle,
        _calls_channel_approve,
        _cleanup_app_crons_from_scheduler,
        _config_get_phase,
        _deregister_or_report,
        _handle_app,
        _handle_app_config,
        _handle_app_import,
        _install_app_through_gateway,
        _leave_attached_hosts,
        _print_file_only_app_result,
        _print_git_update_hint,
        _print_not_given,
        _print_pointer_cleanup,
        _refuse_sandboxed_app_cron_write,
        _refuse_session_approval_from_cli,
        _refuse_unsafe_app_name,
        _register_app_crons_to_scheduler,
        _register_unrecorded_builtin,
        _release_app_dependencies,
        _resolve_install_source,
        _run_app_action_through_gateway,
        _run_app_mcp_server,
        _set_app_config_value,
        _set_folded_app_switch,
        _source_manifest,
        _warn_backend_not_stopped,
        _warn_hooks_need_restart,
    )
    from kiro_crew.cli_commands_cron import (  # noqa: F401
        _CHANNEL_ID_HINT,
        _CRON_LIST_ERROR_CHARS,
        _CRON_LIST_UNGROUPED,
        _cron,
        _cron_add,
        _cron_add_bounds,
        _cron_add_fail,
        _cron_dispatch,
        _cron_folder_label,
        _cron_folder_ref,
        _cron_list_cell,
        _cron_list_clip,
        _cron_list_health_note,
        _cron_model,
        _cron_preview,
        _cron_update_not_found,
        _format_schedule,
        _ownerless_hint,
        _running_since,
    )
    from kiro_crew.cli_commands_eval import (  # noqa: F401
        _EVAL_RUN_ONLY,
        _SCENARIO_ONLY,
        _eval_provider_kwargs,
        _eval_run_flag_refusal,
        _judge_results,
        _load_eval_scenarios,
        _load_failure,
        _load_user_scenarios,
        _note_judge,
        _read_user_scenario,
        _run_eval,
        _run_eval_tasks,
        write_eval_artifacts,
    )
    from kiro_crew.cli_commands_gateway_api import (  # noqa: F401
        _SPAWN_WAIT_SECS,
        _artifact,
        _client_port,
        _create_cron_folder,
        _gateway_send,
        _internal_secret,
        _peer_refusal,
        _refusal_text,
        _RunStopper,
        _spawn,
        _spawn_done_status,
        _spawn_row_text,
        _spawn_run,
        _stop_cron_run,
    )
    from kiro_crew.cli_commands_learn import (  # noqa: F401
        _LEARN_DEDUP_NOTE,
        _LEARN_EMBED_NOTE,
        _learn,
        _lesson_scope_suffix,
    )
    from kiro_crew.cli_commands_memory import (  # noqa: F401
        _EXPORT_EPISODIC_LIMIT,
        _EXPORT_EVENTS_LIMIT,
        _FORGET_PREVIEW_CHARS,
        _IMPORT_EMBED_NOTE,
        _IMPORT_FACET_KEYS,
        _IMPORTED_COLLECTIONS,
        _SEARCH_KEYWORD_ONLY_NO_MODEL,
        _SEARCH_KEYWORD_ONLY_NOT_READY,
        _SEARCH_KEYWORD_ONLY_PENDING_ROWS,
        _SEARCH_KEYWORD_ONLY_STALE_SPACE,
        _SEARCH_MODEL_LOAD_TIMEOUT_SECS,
        _TEXT_LINE_MAX,
        _admitted_store_path,
        _dream_row_texts,
        _finding_store_suffix,
        _forget_shown_value,
        _import_skip_hint,
        _interactive_terminal,
        _markdown_memory_store,
        _marked_cut,
        _memory_backup_cmd,
        _memory_carve,
        _memory_cmd,
        _memory_create_store,
        _memory_dream,
        _memory_dream_label,
        _memory_forget,
        _memory_forget_file,
        _memory_search_embedding,
        _memory_search_history,
        _memory_shadow,
        _memory_show,
        _memory_shown,
        _memory_verb,
        _refuse_forget_outside_owner_terminal,
        _refuse_v2_import_destination,
        _settle_created_database,
    )
    from kiro_crew.cli_commands_pod import _pod  # noqa: F401
    from kiro_crew.cli_commands_secrets import (  # noqa: F401
        _authorize_txn,
        _handle_secrets,
        _handle_secrets_authorize,
        _publish_secret_request_policy,
        _spawn_precreates_policy_directory,
    )
    from kiro_crew.cli_commands_security import (  # noqa: F401
        _POLICY_RESTART_NOTE,
        _TIME_SELECTOR_RE,
        _TIME_SELECTOR_UNITS,
        _control_text,
        _explain_batch,
        _explain_record,
        _policy,
        _policy_fetch,
        _print_denied_command_summary,
        _print_policy_source,
        _print_type_counts,
        _security,
        _window_text,
        parse_time_selector,
    )
    from kiro_crew.cli_commands_tailnet import (  # noqa: F401
        _assert_config_sections_are_objects,
        _container_valued_sections,
        _tailnet,
    )
    from kiro_crew.cli_commands_telemetry import (  # noqa: F401
        _export_posture,
        _format_recording_status,
        _kiro_telemetry_listed,
        _print_recording_stays_on,
        _report_env_pin,
        _telemetry,
    )
    from kiro_crew.cli_commands_usage import (  # noqa: F401
        _MONEY_DECIMALS,
        _UNATTRIBUTED_LABEL,
        _figure,
        _print_table,
        _usage_report,
        _window_days,
    )
    from kiro_crew.cli_commands_workspace import (  # noqa: F401
        _WS_DIR_OUTSIDE_HOME,
        _cli_validated_workspace_dst,
        _CliConflict,
        _dir_identity,
        _handle_workspace,
        _locked_config_write,
        _ws_dir_composed,
        _ws_dir_error,
        _ws_dir_in_use,
        _ws_dir_resolves_inside_home,
    )
