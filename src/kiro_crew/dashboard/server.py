"""Dashboard aiohttp application factory and startup."""

from __future__ import annotations

import asyncio
import contextlib
import errno  # noqa: F401
import faulthandler
import functools
import logging
import os
import socket  # noqa: F401
import stat  # noqa: F401
import sys  # noqa: F401
import time
from collections.abc import Awaitable, Callable, Sequence  # noqa: F401
from importlib import import_module  # noqa: F401
from pathlib import Path, PureWindowsPath  # noqa: F401
from typing import TYPE_CHECKING, Any, NamedTuple  # noqa: F401
from urllib.parse import quote  # noqa: F401

from aiohttp import web

from kiro_crew import platform_compat, port_resolution, served_dist, shutdown_event  # noqa: F401
from kiro_crew._facade_compose import compose as _facade_compose
from kiro_crew.agent_sdk import kas_bundle as _kas_bundle  # noqa: F401
from kiro_crew.apps import boot_start
from kiro_crew.apps.backend import (  # noqa: F401
    _RESTART_STEADY_INTERVAL,
    revive_lost_app_backends,
    start_enabled_app_backends,
    vet_enabled_apps,
)
from kiro_crew.apps.frame_sources import frame_src_extra as _app_frame_src_extra  # noqa: F401
from kiro_crew.apps.hook_reconcile import init_hook_reconciler, stop_hook_reconciler  # noqa: F401
from kiro_crew.apps.hooks_integration import (  # noqa: F401
    _stop_spawned_backends,
    init_hooks_system,
    on_gateway_shutdown,
    on_gateway_startup,
)
from kiro_crew.apps.manager import (  # noqa: F401
    cleanup_migrated_builtin,
    register_builtin_apps,
)
from kiro_crew.autonudge import get_instance as _autonudge_get  # noqa: F401
from kiro_crew.autonudge_authz import authorize_and_add_nudge  # noqa: F401
from kiro_crew.channel_transcript_migration import migrate_channel_transcripts  # noqa: F401
from kiro_crew.config import data_home
from kiro_crew.config.loader import (  # noqa: F401
    STT_PROVIDER_LOCAL,
    KiroCrewConfig,
    PendingEditBlocksSave,
    consume_managed_service_launch_environment,
    degraded_config_files,
    load_loop_stall_exit_after,
    refresh_config_meta_stamp,
    refresh_materialized_agents,
    resolve_loop_stall_exit_after,
    tailnet_effective_allowed_logins,
    tailnet_identity_unknown,
)
from kiro_crew.crewmate_prune_migration import prune_synced_crewmates  # noqa: F401
from kiro_crew.dashboard import (  # noqa: F401
    agent_ipc,
    cautious_boot,
    channel_slots,
    chat,
    crewmate_feed,
    handlers,
    members_roster_goals,
    slot_retention,
    tailnet,
    tailnet_live,
    tailnet_serve,
    watchdog_reasons,
)
from kiro_crew.dashboard.agent_ipc import (  # noqa: F401
    AGENT_SOCKET_HOLDER_KEY,
    register_agent_site_cleanup,
    start_agent_site,
)
from kiro_crew.dashboard.approval_posture import trust_reaches_subagents  # noqa: F401
from kiro_crew.dashboard.chat_runner import install_acquire_identity_check
from kiro_crew.dashboard.chat_utils import (  # noqa: F401
    effective_session_key,
    wire_session_subagent_probe,
)
from kiro_crew.dashboard.crash_dump_store import (  # noqa: F401
    claim_dump_notification,
    dump_age_seconds,
    dump_fired_at,
    dump_replay_lines,
    newest_dump_with_stacks,
    open_dump_file,
    record_healthy_boot,
    rotate_dumps,
    sweep_stale_dumps,
)
from kiro_crew.dashboard.crew_api_auth import bearer_without_session_cookie  # noqa: F401
from kiro_crew.dashboard.dist_file_response import (  # noqa: F401
    _AIOHTTP_CONTENT_TYPES,
    DistFileResponse,
)
from kiro_crew.dashboard.handlers.artifacts import (  # noqa: F401
    api_artifact_asset,
    api_artifact_comments,
    api_artifact_delete,
    api_artifact_delete_comment,
    api_artifact_detail,
    api_artifact_docx,
    api_artifact_edit_comment,
    api_artifact_events,
    api_artifact_folder_create,
    api_artifact_folder_delete,
    api_artifact_folder_update,
    api_artifact_folders,
    api_artifact_mark_review,
    api_artifact_materialize,
    api_artifact_overwrite_remote,
    api_artifact_post_comment,
    api_artifact_publish,
    api_artifact_publish_providers,
    api_artifact_pull_latest,
    api_artifact_record_event,
    api_artifact_refresh_sharing,
    api_artifact_relocate,
    api_artifact_reopen_comment,
    api_artifact_reply_comment,
    api_artifact_reprobe_notice,
    api_artifact_resolve_comment,
    api_artifact_session_docs,
    api_artifact_set_folder,
    api_artifact_set_pinned,
    api_artifact_settle_blank,
    api_artifact_unpublish,
    api_artifact_update,
    api_artifact_update_sharing,
    api_artifact_upstream_status,
    api_artifact_version_detail,
    api_artifact_versions,
    api_artifacts_create,
    api_artifacts_list,
    api_remote_artifact_comments,
    api_remote_artifact_delete_comment,
    api_remote_artifact_get,
    api_remote_artifact_mark_review,
    api_remote_artifact_post_comment,
    api_remote_artifact_reply_comment,
    api_remote_artifacts_browse,
    api_remote_artifacts_clone,
    api_remote_artifacts_fork,
)
from kiro_crew.dashboard.handlers.feedback import setup_feedback_routes
from kiro_crew.dashboard.handlers.knowledge import setup_knowledge_routes
from kiro_crew.dashboard.handlers.link_meta import setup_link_meta_routes
from kiro_crew.dashboard.handlers.secrets import setup_secrets_routes
from kiro_crew.dashboard.handlers.source_providers import (  # noqa: F401
    register_status_delta_sink,
    unregister_status_delta_sink,
)
from kiro_crew.dashboard.handlers.spawn_resume import setup_spawn_resume_routes  # noqa: F401
from kiro_crew.dashboard.handlers.weixin_qr import setup_weixin_routes
from kiro_crew.dashboard.handlers.whatsapp_setup import setup_whatsapp_routes
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller  # noqa: F401
from kiro_crew.dashboard.kiro_relay.ingress import (  # noqa: F401
    RELAY_INGRESS_APP_KEY,
    RelayIngress,
    install_relay_ingress,
    relay_ingress_middleware,
)
from kiro_crew.dashboard.listener_guard import (  # noqa: F401
    LISTENER_LOST_EXIT_CODE,
    ListenerGuard,
    release_site,
)
from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog  # noqa: F401
from kiro_crew.dashboard.loop_watchdog import (  # noqa: F401
    PAGING_GRACE_MAX_SECS_MACOS,
    host_memory_stalled,
    read_loop_pageins_under_pressure,
    read_process_pagefaults_under_pressure,
)
from kiro_crew.dashboard.origin import (  # noqa: F401
    AUDIT_CLAIMED_KEY,
    PROBE_PATHS,
    TRUSTED_FRONT_AUDIT_LABEL,
    TRUSTED_FRONT_MODE_ENV,
    bind_address_for,
    build_allowed_origins,
    check_host,
    check_origin,
    dashboard_socket_path,
    frame_ancestors_value,
    is_proxied_request,
    is_trusted_front_request,
    mark_audit_claimed,
    resolve_dashboard_host,
    should_canonicalize_host,
)
from kiro_crew.dashboard.port_reclaim import (  # noqa: F401
    BOOTING_PEER,
    FOREIGN_HOLDER,
    HEALTHY_PEER,
    NO_HOLDER,
    RECLAIM_FAILED,
    RECLAIMED,
    reclaim_stale_gateway_port,
)
from kiro_crew.dashboard.refresh_tokens import bears_session_cookie_for_host  # noqa: F401
from kiro_crew.dashboard.relay_headers import relay_header_strip_middleware  # noqa: F401
from kiro_crew.dashboard.routes import register_all
from kiro_crew.dashboard.server_internal_paths import (  # noqa: F401
    _MIXED_INTERNAL_API_PATHS,
    _STRICT_INTERNAL_API_PATHS,
)
from kiro_crew.dashboard.server_listener_values import (  # noqa: F401
    _CLIENT_MAX_SIZE,
    _CSRF_SAFE_METHODS,
    _MAX_HEADER_FIELD_SIZE,
    _PRE_AUDIT_DENY_STATUSES,
    _TIME_WAIT_BUDGET_SECS,
    _VIA_PROXY_SUFFIX,
    _WSAEACCES,
    AMBIGUOUS_LOOPBACK_HOSTS,
    SECONDARY_LOOPBACK_FOR,
)
from kiro_crew.dashboard.server_response_headers import (  # noqa: F401
    _BASE_CSP,
    _IMMUTABLE_CACHE_CONTROL,
    _IMMUTABLE_PATH_PREFIXES,
    _INSTANCES_FRAME_SRC_EXTRA,
    _LOOPBACK_FRAME_SRC,
    _NO_STORE_CACHE_CONTROL,
    _PERMISSIONS_POLICY,
    _PNA_REQUEST_HEADER,
    _PNA_RESPONSE_HEADER,
    _VENDOR_CORS_HEADER_VALUE,
    _VENDOR_PATH_PREFIX,
    _VENDOR_PREFLIGHT_MAX_AGE_SECS,
    _WORKER_ASSET_MARKER,
    _WORKER_CACHE_CONTROL,
)
from kiro_crew.dashboard.server_runtime import api_entrypoint as _owner_api_entrypoint
from kiro_crew.dashboard.server_runtime import app_platform as _owner_app_platform
from kiro_crew.dashboard.server_runtime import boot_files as _owner_boot_files
from kiro_crew.dashboard.server_runtime import browser_lifecycle as _owner_browser_lifecycle
from kiro_crew.dashboard.server_runtime import config_watch as _owner_config_watch
from kiro_crew.dashboard.server_runtime import crewmate_prune as _owner_crewmate_prune
from kiro_crew.dashboard.server_runtime import diagnostics as _owner_diagnostics
from kiro_crew.dashboard.server_runtime import heartbeat as _owner_heartbeat
from kiro_crew.dashboard.server_runtime import inherited_trust as _owner_inherited_trust
from kiro_crew.dashboard.server_runtime import instances_lifecycle as _owner_instances_lifecycle
from kiro_crew.dashboard.server_runtime import listener as _owner_listener
from kiro_crew.dashboard.server_runtime import listener_claims as _owner_listener_claims
from kiro_crew.dashboard.server_runtime import maintenance as _owner_maintenance
from kiro_crew.dashboard.server_runtime import mcp_routes as _owner_mcp_routes
from kiro_crew.dashboard.server_runtime import middleware_chain as _owner_middleware_chain
from kiro_crew.dashboard.server_runtime import owner_notices as _owner_owner_notices
from kiro_crew.dashboard.server_runtime import prevent_sleep as _owner_prevent_sleep
from kiro_crew.dashboard.server_runtime import safety_grants as _owner_safety_grants
from kiro_crew.dashboard.server_runtime import security_headers as _owner_security_headers
from kiro_crew.dashboard.server_runtime import security_middleware as _owner_security_middleware
from kiro_crew.dashboard.server_runtime import service_hooks as _owner_service_hooks
from kiro_crew.dashboard.server_runtime import session_restore as _owner_session_restore
from kiro_crew.dashboard.server_runtime import skill_learning as _owner_skill_learning
from kiro_crew.dashboard.server_runtime import start_around_tabs as _owner_start_around_tabs
from kiro_crew.dashboard.server_runtime import static_assets as _owner_static_assets
from kiro_crew.dashboard.server_runtime import stt_hooks as _owner_stt_hooks
from kiro_crew.dashboard.server_runtime import tunnel as _owner_tunnel
from kiro_crew.dashboard.server_runtime import workflow_startup as _owner_workflow_startup
from kiro_crew.dashboard.server_runtime.api_entrypoint import (  # noqa: F401
    start_api_server,
)
from kiro_crew.dashboard.server_runtime.app_platform import (  # noqa: F401
    _app_hook_services,
    _apply_builtin_adoptions,
    _kick_app_backend_backstop,
    _kick_app_start,
    _kick_builtin_adoption_staging,
    _kick_default_app_installs,
    _kick_interrupted_update_sweep,
    _retire_migrated_builtins,
    _settle_apps,
    _warm_builtin_app_names,
    _warm_materialized_agents,
)
from kiro_crew.dashboard.server_runtime.boot_files import (  # noqa: F401
    _install_deploy_skills,
    _load_dashboard_records,
)
from kiro_crew.dashboard.server_runtime.browser_lifecycle import (  # noqa: F401
    _register_browser_harness_lifecycle,
)
from kiro_crew.dashboard.server_runtime.config_watch import (  # noqa: F401
    _kick_config_watch,
    _register_config_watch,
)
from kiro_crew.dashboard.server_runtime.crewmate_prune import (  # noqa: F401
    _claimed_dashboard_slots,
    _converge_channel_transcripts,
    _crewmate_prune_gate_holds_path,
    _kick_crewmate_prune,
    _kick_deferred_transcript_removal,
    _register_change_card_hook,
    _register_crewmate_prune_gate,
    await_crewmate_prune_settled,
)
from kiro_crew.dashboard.server_runtime.diagnostics import (  # noqa: F401
    _kick_ready_records,
    _precompute_telemetry,
    _register_diag_recorder_shutdown,
    _start_diag_recorder,
)
from kiro_crew.dashboard.server_runtime.heartbeat import (  # noqa: F401
    _dispatch_healthy_boot_marker,
    _open_loop_watchdog,
    _register_watchdog_shutdown,
    _report_prior_crash_dump,
    _spawn_watchdog_reasons,
    _start_loop_heartbeat,
)
from kiro_crew.dashboard.server_runtime.inherited_trust import (  # noqa: F401
    _clear_override_derived_trust,
    _drop_policy_denied_trust,
    _suspend_override_derived_trust,
)
from kiro_crew.dashboard.server_runtime.instances_lifecycle import (  # noqa: F401
    _register_instances_hooks,
    _retake_hops_then_revive,
    _revive_intended_instances,
)
from kiro_crew.dashboard.server_runtime.listener import (  # noqa: F401
    SecondaryLoopback,
    _bind_once,
    _export_bound_port,
    _export_reserved_bind_evidence,
    _holds_every_loopback_family,
    _host_lacks_address,
    _is_windows_port_refusal,
    _log_port_refused,
    _log_port_still_in_use,
    _port_wait_message,
    _register_unix_socket_cleanup,
    _remove_stale_unix_socket,
    _reserve_dashboard_port,
    _resolved_bound_host,
    _resolved_bound_port,
    _start_dashboard_unix_site,
    _start_secondary_loopback_site,
    _start_site,
    _start_unix_site,
)
from kiro_crew.dashboard.server_runtime.listener_claims import (  # noqa: F401
    _arm_entry_listener_guards,
    _arm_listener_guard,
    _arm_secondary_listener_guard,
    _close_entry_port,
    _entry_listener_probe,
    _listener_closed_before_arming,
    _listener_lost,
    _listener_restored,
    _live_sibling_port,
    _login_host_lock,
    _loopback_literal,
    _note_listener_sidecar,
    _reclose_entry_listeners,
    _reconcile_listener_publication,
    _register_listener_guard_shutdown,
    _republish_listener_sidecar,
    _request_listener_lost_exit,
    _secondary_listener_given_up,
    _sync_login_host,
    _withdraw_listener_sidecar,
    _write_instance_credentials,
    _write_secret_file,
)
from kiro_crew.dashboard.server_runtime.maintenance import (  # noqa: F401
    _kick_connections_warm_scavenge,
    _kick_display_verdicts,
    _kick_driver_removal,
    _kick_kiro_cli_carry_over,
    _kick_knowledge_orphan_reclaim,
    _kick_local_decision_model,
    _kick_otel_crew_log_subscriber,
    _kick_owner_only_sweep,
    _kick_pinned_order_load,
    _kick_session_search_index,
    _kick_tab_index_warm,
    _own_host_warm_done,
    _prebuild_memory_after_preparation,
    _prebuild_memory_in_thread,
    _register_connections_warm_lifecycle,
    _register_own_host_warm,
)
from kiro_crew.dashboard.server_runtime.mcp_routes import (  # noqa: F401
    _deferred,
    _deferred_instances,
    _deferred_work_ledger,
    _register_mcp_routes,
)
from kiro_crew.dashboard.server_runtime.middleware_chain import (  # noqa: F401
    _dashboard_canonical_redirect,
    _insert_lts_gate,
    _install_api_middlewares,
    _install_dashboard_middlewares,
    _relay_origin_middleware,
    _resolve_tailnet_trust,
    _tailnet_origin_enabled,
)
from kiro_crew.dashboard.server_runtime.owner_notices import (  # noqa: F401
    _dispatch_owner_dm,
    _dm_owner,
    _notify_owner_channels,
)
from kiro_crew.dashboard.server_runtime.prevent_sleep import (  # noqa: F401
    _arm_prevent_sleep_poll,
    _register_prevent_sleep_shutdown,
    _release_sleep_block,
    _should_prevent_sleep,
    _tailnet_publish_keeps_awake,
)
from kiro_crew.dashboard.server_runtime.safety_grants import (  # noqa: F401
    _apply_startup_yolo,
    _armed_unattended_loops,
    _dispatch_override_expiry_notification,
    _notify_restart_dropped_grant,
    _notify_slack_override_expired,
    _notify_unattended_expiry,
    _override_expiry_dm_text,
    _take_prior_dropped_grant,
    _unattended_expiry_text,
)
from kiro_crew.dashboard.server_runtime.security_headers import (  # noqa: F401
    _apply_security_headers,
    _asset_cache_control,
    _embed_parent_port,
    _extra_frame_ancestors,
    _finalize_asset_cache_control,
    _install_asset_cache_control_finalizer,
    _vendor_preflight_handler,
    parent_port_frame_ancestors,
)
from kiro_crew.dashboard.server_runtime.security_middleware import (  # noqa: F401
    _audit_denied,
    _make_csrf_middleware,
    _make_deny_audit_middleware,
    _make_host_validation_middleware,
    _mixed_internal_api_paths,
    _strict_internal_api_paths,
    _would_soften_a_strict_path,
    audit_actor,
    build_host_canonical_redirect,
)
from kiro_crew.dashboard.server_runtime.service_hooks import (  # noqa: F401
    _register_kiro_service_shutdown,
    _sweep_remote_closes,
    _wire_status_delta_sink,
)
from kiro_crew.dashboard.server_runtime.session_restore import (  # noqa: F401
    _restore_dashboard_sessions,
)
from kiro_crew.dashboard.server_runtime.skill_learning import (  # noqa: F401
    _auto_create_consolidator,
    _pending_skill_notification,
    _register_lesson_change_hook,
    _register_pending_skill_hooks,
)
from kiro_crew.dashboard.server_runtime.start_around_tabs import (  # noqa: F401
    _run_start_passes,
    _start_after_tabs,
    _start_beside_tabs,
)
from kiro_crew.dashboard.server_runtime.static_assets import (  # noqa: F401
    _dist_file_handler,
    _is_anchored,
    _register_build_folders,
    _register_dist_static_routes,
    _resolve_dist_file,
    _serve_dist_file,
    _window_entry_handler,
    discover_app_window_entries,
)
from kiro_crew.dashboard.server_runtime.stt_hooks import (  # noqa: F401
    _import_stt_engine,
    _log_prewarm_outcome,
    _register_stt_hooks,
    _stt_idle_sweep,
    _stt_startup_prewarm,
)
from kiro_crew.dashboard.server_runtime.tunnel import (  # noqa: F401
    _start_aea_tunnel,
    _wire_tunnel_shutdown,
)
from kiro_crew.dashboard.server_runtime.workflow_startup import (  # noqa: F401
    _initialize_workflow_service,
    _install_kas_workflow_hooks,
    _kick_workflow_initialization,
    _register_workflow_lifecycle,
    workflow_not_ready,
)
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware  # noqa: F401
from kiro_crew.dashboard.slowloris import (  # noqa: F401
    build_hardened_runner,
    reject_compressed_body_middleware,
)
from kiro_crew.dashboard.state import (  # noqa: F401
    _DEFAULT_PORT,
    DashboardState,
    _load_notifications,
    hold_file_to_ring,
)
from kiro_crew.dashboard.token_auth import (  # noqa: F401
    _cookie_port_from_host,
    _is_spa_shell_request,
    internal_path_matches,
    is_csrf_exempt,
    is_pane_relay_bypass,
    redact_capability_in_path,
    token_auth_middleware,
    token_embed_parent_port,
    warm_auth_singletons,
)
from kiro_crew.deploy import _register_core_skills as _register_deploy_skills  # noqa: F401
from kiro_crew.deploy.handlers import register_routes as _register_deploy_routes
from kiro_crew.executors import static_asset_executor  # noqa: F401
from kiro_crew.executors import subprocess_executor
from kiro_crew.hooks import ScriptHookStore, set_global_hook_store
from kiro_crew.instances import run_marker  # noqa: F401
from kiro_crew.instances.registry import InstanceDisabledError, InstancesRegistry  # noqa: F401
from kiro_crew.instances.ssh_tunnel_manager import SshTunnelManager, TunnelState  # noqa: F401
from kiro_crew.lesson_events import set_lessons_changed_hook  # noqa: F401
from kiro_crew.mate_config_migration import migrate_existing_crewmates  # noqa: F401
from kiro_crew.mcp_gateway.socketsec import chmod_socket_0600  # noqa: F401
from kiro_crew.metrics.http_metrics import (  # noqa: F401
    make_route_latency_middleware,
    record_boot_to_ready,
)
from kiro_crew.owner_only_files import tighten_data_home  # noqa: F401
from kiro_crew.platform import (
    async_safe_context_call,
    current_context,
    safe_context_call,
)
from kiro_crew.power import SleepInhibitor  # noqa: F401
from kiro_crew.pre_exec_stops import register_pre_exec_stop  # noqa: F401
from kiro_crew.safety_override import (  # noqa: F401
    POLICY_REVOKED_SOURCE,
    apply_config_duration,
    describe_dropped_grant,
    grant_declared_yolo,
    safety_override,
    take_dropped_grant,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls  # noqa: F401
from kiro_crew.security.argv_floor import warm_own_host_names  # noqa: F401
from kiro_crew.sel import sel, sel_is_warm, warm_sel_singleton  # noqa: F401
from kiro_crew.sel_request_provenance import bind_request_forwarded  # noqa: F401
from kiro_crew.session_memory_guard_hold import TreeHold  # noqa: F401
from kiro_crew.skill_usage import register_skill_read_observer
from kiro_crew.skills import (  # noqa: F401
    SkillsLoader,
    set_pending_consumed_hook,
    set_pending_staged_hook,
)
from kiro_crew.skills_drafting import set_skill_drafting_hook  # noqa: F401
from kiro_crew.stall_attribution import attribute_dump, describe  # noqa: F401
from kiro_crew.tunnel.setup import setup_tunnel  # noqa: F401
from kiro_crew.update_boot_apply import hosted_by_desktop  # noqa: F401

if TYPE_CHECKING:
    from kiro_crew.dashboard._types import (  # noqa: F401
        ContextBuilder,
        ConversationLog,
        CronService,
        HistoryConsolidator,
        LessonStore,
        SessionManager,
        SubagentManager,
        TaskRunner,
    )
    from kiro_crew.dashboard.first_stage import FirstStage
    from kiro_crew.dashboard.low_battery_notice import LowBatteryNotifier  # noqa: F401
    from kiro_crew.dashboard.ssm_gate import GateRef as SsmGateRef
    from kiro_crew.dashboard.tailnet_direct import DirectGate, GateRef  # noqa: F401
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

logger = logging.getLogger(__name__)

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_DIST_DIR = served_dist.dist_dir()

# How often the prevent-sleep poll re-evaluates whether the host should be kept
# awake. It only needs to beat OS idle-sleep timers (minutes), so a coarse
# interval keeps the overhead negligible; a turn shorter than one interval never
# outlasts a sleep timer, so not catching it is harmless.
_PREVENT_SLEEP_POLL_INTERVAL_SECS = 15.0

# How long the speech idle-sweep task waits before importing the recogniser package.
# Its only job is to keep boot clean: the import pulls numpy and the binding, and the
# hook that starts this task runs before either socket binds. Anything past the first
# few seconds of boot works, since the sweep's own interval is a minute.
_STT_SWEEP_BOOT_DELAY_SECS = 30.0

# How long the boot prewarm waits before loading the speech model. Shorter than the
# sweep's delay because this one is racing a user: its whole purpose is to be resident
# BEFORE the first dictation, and someone who opens the dashboard to dictate does it
# within seconds. Still non-zero, so the load never competes with binding the
# listener, serving the first page, or restoring sessions.
_STT_PREWARM_BOOT_DELAY_SECS = 5.0

# How recent a real decode must be for the boot prewarm to load the speech model.
# The weights are one anonymous native buffer (1.6 GB for large-v3-turbo) held for
# `stt.idle_evict_secs`, so a host that does not dictate skips the boot warm and keeps
# the pointer-down prewarm.
_STT_BOOT_PREWARM_RECENT_USE_SECS = 14 * 86400


#: The tailnet publish state is a subprocess round trip (`tailscale serve
#: status`), and the prevent-sleep poll runs every 15s — far too often to spawn a
#: CLI each time. Cached SEPARATELY from the mobile-access card's own reads, which
#: stay live on purpose: a stale awake decision costs at most one window of
#: battery, while a stale card would show the operator the wrong next action.
_TAILNET_AWAKE_TTL_SECS = 60.0

#: ``(monotonic expiry, published)``. Module-level so both server entrypoints
#: share one cache rather than each paying its own subprocess.
_tailnet_awake_cache: tuple[float, bool] = (0.0, False)


# Upper bound on the tunnel teardown at shutdown. The provider behind the
# ``TunnelProvider`` seam may talk to a remote control plane (or supervise a
# child process), so an unbounded await here could hang ``runner.cleanup()``
# forever and wedge the whole gateway exit. 5s is generous for a local
# teardown and still well inside the desktop app's shutdown window.
_TUNNEL_STOP_TIMEOUT_SECS = 5.0


# URL prefix for app-shipped standalone HTML windows. One namespace keeps app
# window URLs from colliding with the SPA's own routes, and the two path segments
# after it mirror the on-disk `<app>/<name>.html` exactly — see
# `discover_app_window_entries` for what the previous flat scheme cost.
APP_WINDOW_URL_PREFIX = "app-windows"


#: Where Vite mirrors each app's standalone window entries inside the build.
_APP_WINDOWS_SUBDIR = "src/apps"


_UNATTENDED_EXPIRY_TITLE = "Auto-approve expired while an unattended run was in progress"


# How long a mutating request waits for the startup crewmate prune before it is
# answered 503. The pass is marker-gated and runs immediately after the bind, so
# on every boot but the first after the upgrade the wait is the few milliseconds
# the pass takes to find the marker; on that first boot it is one config read
# and one read of each candidate's DM transcript.
_CREWMATE_PRUNE_GATE_TIMEOUT_S = 60.0
_CREWMATE_PRUNE_GATE_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
#: Held whatever the method, so the roster is read once the pass has settled
#: and never lists a row the pass is removing. ``GET /api/members`` is not a
#: pure read either: it calls ``MemberEventLogService.ensure`` for every row
#: and ``reconcile_member_config`` appends to the member log. Every
#: ``/api/members`` route (and its Crew API twin) reaches the same rows, so both wait.
#: ``/v1/crew/bots`` lists the same rows to an app and waits for the same reason.
_CREWMATE_PRUNE_GATE_HELD_PREFIXES = ("/api/members", "/v1/crew/owner/bots", "/v1/crew/bots")


# Strong references to in-flight warm tasks, so the loop cannot collect one
# before it finishes.
_OWN_HOST_WARM_TASKS: "set[asyncio.Future[None]]" = set()


async def start_dashboard(
    sessions: SessionManager,
    crons: CronService,
    lessons: LessonStore,
    port: int = _DEFAULT_PORT,
    subagents: SubagentManager | None = None,
    context_builder: ContextBuilder | None = None,
    conversation_log: ConversationLog | None = None,
    consolidator: HistoryConsolidator | None = None,
    task_runner: TaskRunner | None = None,
    slack_connected: bool = False,
    local_only: bool = True,
    configured_host: str = "",
    dashboard_url: str = "",
    slack_client: Any = None,
    owner_id: str = "",
    assume_kiro_ready: bool = False,
    kiro_prerequisite_service: "KiroPrerequisiteService | None" = None,
    defer_channel_agent_resume: bool = False,
    schedule_memory_preparation: "Callable[[DashboardState], asyncio.Task[None] | None] | None" = None,
    approval_mode: str | None = None,
    headless: bool = False,
    gateway_approval_mode: str = "",  # --approval; empty follows agent.approval_mode live
    builtin_skills_sync_task: "asyncio.Future[Any] | None" = None,
    agent_specs_ready: "Callable[[], Awaitable[None]] | None" = None,
    on_page_ready: "Callable[[int], None] | None" = None,
    on_serving: "Callable[[web.AppRunner, DashboardState, int], None] | None" = None,
    restore_in_background: bool = False,
    listener: "FirstStage | None" = None,
) -> tuple[web.AppRunner, DashboardState]:
    """Start the dashboard web server.  Returns ``(runner, state)``.

    *headless* serves the API alone (``dashboard/headless.py``). *agent_specs_ready*
    waits for the gateway's agent specs (``slack.gateway_runtime.spec_boot``); nothing
    above that wait may read a spec or start a child that does. *on_page_ready* gets the
    bound port once a page has saved chats to show (``dashboard/page_open.py``).
    *on_serving* gets what this will return, and the bound port, as soon as the listener
    accepts, for a stop that comes before it returns (``slack.gateway_runtime.start_stop``).

    With *restore_in_background* this returns, and the server is ready, once the chats on
    screen are back. The caller must then wait for ``tab_restore.wait_until_over`` before
    it starts anything that works without a person. Without it every chat is back.

    *listener* is a staged start's: it is bound, published and guarded, and answers a page
    already (``dashboard/first_stage.py``). This start uses it instead of its own, with the
    dashboard state it reads the saved chats from, and the application built here answers
    nothing until it takes over, once the chats on screen are back.
    """
    # Channels retain this same runner on the gateway, independently of state.
    # Close shared admission before the first startup await, not just the UI pointer.
    if task_runner is not None:
        task_runner.defer_workflow_attachment()
    # The service and supervised markers describe this launch, not every
    # process the dashboard may later spawn. Snapshot them before starting app
    # backends or child terminals, then use only that snapshot to choose the
    # watchdog grace.
    _launch_environment = consume_managed_service_launch_environment()

    # Auto-create consolidator if conversation_log available but no consolidator
    if consolidator is None and conversation_log is not None:
        consolidator = _auto_create_consolidator(
            sessions, lessons, context_builder, conversation_log
        )

    if listener is None:
        state = DashboardState(
            sessions=sessions,
            crons=crons,
            lessons=lessons,
            start_time=time.time(),
            subagents=subagents,
            context_builder=context_builder,
            conversation_log=conversation_log,
            consolidator=consolidator,
            task_runner=task_runner,
            slack_client=slack_client,
            owner_id=owner_id,
            # Off-loop: a file no trim has reached can be far past its cap.
            notifications=await asyncio.to_thread(_load_notifications),
        )
    else:
        # The one its page reads its chats from already.
        state = listener.dashboard_state
        state.attach_services(
            sessions=sessions,
            crons=crons,
            lessons=lessons,
            subagents=subagents,
            context_builder=context_builder,
            consolidator=consolidator,
            task_runner=task_runner,
            slack_client=slack_client,
        )
    state.builtin_skills_sync_task = builtin_skills_sync_task
    state.gateway_approval_mode = gateway_approval_mode  # a model's workflow start reads it
    if listener is None:  # else it has begun (``first_stage_chat.open_state``)
        # Before anything can serve a request: until _restore_dashboard_sessions has
        # rebuilt the slot set, a list read here would be missing every tab it has
        # not reached yet.
        state.begin_slot_list_rebuild()
    from kiro_crew.dashboard.chat_trust_restart import expect_record

    # Likewise: until the restore arms the chats record, a widening pick is refused.
    expect_record(state)

    # --- Pending-skill approval notifications ---
    _register_pending_skill_hooks(state)
    # --- Lesson-store change signal for apps that declare `lessons` ---
    _register_lesson_change_hook(state)

    state._hook_store = ScriptHookStore()
    set_global_hook_store(state._hook_store)
    from kiro_crew.dashboard.handlers._shared import install_hook_scope_projects

    install_hook_scope_projects(state)

    # Credit the skill-usage ledger for skill bodies the model reads directly
    # (a file-read tool or `cat`), which bypass the loader entirely.
    register_skill_read_observer(state.context_builder)

    # Wire script hooks into subagent tool execution path
    if state.subagents is not None:
        state.subagents.hook_store = state._hook_store

    # Visible notice + pct reset when auto-compaction fires on a dashboard session
    state.wire_session_compact_callback()
    # Visible notice when the watchdog recycles a dashboard session (e.g. RSS)
    state.wire_session_recycle_callback()
    # The RSS ceiling must not recycle a parent whose sub-agents are still
    # running on its runtime; the manager cannot see them without this probe.
    wire_session_subagent_probe(state)
    # Visible notice in a channel that just lost its session-resume binding
    state.wire_session_unbind_listener()
    # Crew-log class record for a binding that just COMMITTED, taken before anything
    # can be routed through it
    state.wire_session_bind_listener()
    # Lands a waiting model pick when a channel or cron turn ends, a boundary
    # no dashboard turn passes
    state.wire_session_release_listener()

    app = web.Application(client_max_size=_CLIENT_MAX_SIZE)
    app["state"] = state

    # Bind the serving loop once, here: this runs ON that loop, so every
    # surface that later hands work in from a foreign thread -- slots
    # coalescing, an off-loop websocket send, the log handler's fan-out --
    # resolves the same loop instead of each latching its own copy from
    # whichever thread happens to arrive first.
    state.bind_serving_loop(asyncio.get_running_loop())
    crewmate_feed.start(state)  # the goal and waiting folds a crewmate's page reads
    # The roster's has_goal / heartbeat_on re-read after every goal write.
    members_roster_goals.start_roster_refresh(state)
    # ── Tunnel teardown (FIRST cleanup hook, deliberately) ───────────────────
    # aiohttp dispatches ``on_cleanup`` in registration order and gateway
    # shutdown has a hard deadline, so this is registered ahead of every other
    # cleanup hook: behind them it can be starved — instances cleanup waiting on
    # SSH children that ignore SIGTERM eats the deadline, the gateway
    # force-exits, and the tunnel is never stopped. Safe this early: the hook
    # only reads ``state.tunnel_manager`` lazily at shutdown, long after
    # ``setup_tunnel`` assigns it further below, and this is still well before
    # ``runner.setup()`` freezes the signal lists. See ``_wire_tunnel_shutdown``.
    _wire_tunnel_shutdown(app, state)
    # LTS build only: no kiro sign-in, no Crew. Checked here, still before
    # the bind, on the one LTS sign-in (Crew's vault sign-in) that
    # the rules fetch read. A plain store read, so a repeat costs nothing. A
    # failure exits non-zero.
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService
    from kiro_crew.lts_boot import require_kiro_login

    await require_kiro_login(assume_ready=assume_kiro_ready)
    if kiro_prerequisite_service is None:
        kiro_prerequisite_service = await asyncio.to_thread(
            KiroPrerequisiteService,
            assume_ready=assume_kiro_ready,
        )
    app["kiro_prerequisite_service"] = kiro_prerequisite_service
    state.kiro_prerequisite_service = app["kiro_prerequisite_service"]
    from kiro_crew.dashboard import usage_limit_refresh

    usage_limit_refresh.bind(state)  # the usage read a Kiro 402 waits for, before any poll
    # LTS build only: the gate starts open on that sign-in and closes if
    # it is lost. The middleware chain installed below reads it.
    from kiro_crew.dashboard.lts_gate_middleware import (
        install_lts_gate,
        lts_login_source,
    )

    install_lts_gate(app, await lts_login_source())
    # A signed-out bundled kiro-cli-chat fails a prompt as a bare connection
    # error; the ACP layer asks this service's whoami verdict to tell it apart.
    from kiro_crew.kiro_prerequisite import register_turn_auth_service

    register_turn_auth_service(state.kiro_prerequisite_service)
    # Seed the retirement baseline with the account on disk RIGHT NOW, before
    # anything can spawn a kiro-backed child. Every child postdates this read,
    # so the once-per-lifetime unset-baseline boot sweep -- which on a live
    # gateway can never satisfy its completion precondition and degenerates
    # into a retire/respawn loop -- is unnecessary: a real account change after
    # this still compares unequal and sweeps. A store that cannot be
    # fingerprinted refuses the seed and keeps the fail-safe sweep.
    await app["kiro_prerequisite_service"].seed_sessions_baseline()
    # Stamp every kiro-backed spawn with the account the store holds at that
    # moment: the turn gate compares those stamps against its fresh read, so a
    # child from an account round trip NO read ever observed -- the one case
    # the seeded baseline and the interim latch are both blind to -- is still
    # retired before reuse (see flag_identity_stamp_mismatches). Unwired (the
    # CLI, tests), spawns stay unstamped and keep the pre-stamping behavior.
    state.sessions.spawn_identity_reader = app["kiro_prerequisite_service"].read_spawn_identity
    # Every session acquire then runs the account check first, unattended, so a
    # task step, a channel turn or a cron run cannot reuse a session left on a
    # previous Kiro account. The dashboard chat turn runs its own check.
    install_acquire_identity_check(state)
    await _load_dashboard_records(state)
    app["port"] = port
    app["dashboard_url"] = dashboard_url

    # Route pull-request status deltas to owner websockets. Extracted so the
    # register + shutdown-cleanup contract is unit-testable without booting the
    # whole gateway (see test_wire_status_delta_sink_registers_and_cleans_up).
    _wire_status_delta_sink(app, state)

    # The last step that reads and writes no agent spec is above. Adoption, the app
    # pass and every child below use the specs, or the mcp.json the rebuild merged.
    if agent_specs_ready is not None:
        await agent_specs_ready()

    # Probe Kiro readiness now, not on the first status request: the cold probe spawns
    # sandboxed CLI children and can take seconds. Fire-and-forget: never a boot
    # dependency, and the service's shutdown hook cancels it.
    app["kiro_prerequisite_service"].warm_up()

    # Former built-in adoption, BEFORE any route is registered: a released wheel
    # copy must not mount its routes beside the adopted one (app-kit-platform.md
    # § Former built-in adoption).
    await _apply_builtin_adoptions()

    # Read the spec folders for the materialized-agent snapshot while the routes are
    # registered. Awaited before ``_settle_apps``, the next step that writes them.
    _agents_warm = asyncio.create_task(_warm_materialized_agents())
    state._background_tasks.add(_agents_warm)
    _agents_warm.add_done_callback(state._background_tasks.discard)

    # MCP tool routes (shared with start_api_server)
    _register_mcp_routes(app)

    # Install persistent log ring buffer (captures logs even when Logs page is closed)
    ring_handler = handlers.install_log_ring_handler()
    if ring_handler:
        ring_handler.set_state(state)

    # Page routes
    # The route table lives in ``dashboard/routes/``, one module per section.
    # aiohttp resolves in REGISTRATION order and several routes rely on a literal
    # path preceding a pattern that would swallow it, so ``register_all`` calls the
    # slices in the table's original sequence -- see that package's docstring.
    register_all(app)

    # Shared Crew is preview-only: without KIROCREW_SHARED_CREW_PREVIEW=1 none of
    # its modules is imported on the boot path (no-new-work-on-gateway-boot-path).
    from kiro_crew.shared_crew.preview import no_maintenance, preview_enabled

    _shared_crew_preview = preview_enabled()
    start_shared_crew_maintenance: Callable[[], None] = no_maintenance
    if _shared_crew_preview:
        from kiro_crew.shared_crew import lifecycle

        start_shared_crew_maintenance = lifecycle.install_lifecycle(app)

    # Register built-in apps (idempotent — surfaces baked-in features in App Store).
    # Runs on the executor: escalation cleanup can traverse/delete legacy app
    # dirs, which must not block the event loop during startup.
    await asyncio.get_running_loop().run_in_executor(subprocess_executor(), register_builtin_apps)

    # Warm the gate's builtin app names on the executor. Enabled apps' resources are
    # reconciled once, after each app's vet, by ``vet_enabled_apps`` (``_settle_apps``
    # below).
    await _warm_builtin_app_names()
    await _retire_migrated_builtins()

    # Core deploy module routes (folded from deploy_web app)
    _register_deploy_routes(app)

    await _install_deploy_skills()

    # Knowledge Library. ``setup_knowledge_routes`` reads the lazy store, whose
    # constructor prepares and opens SQLite files (owner-only preparation,
    # schema DDL, migrations): that is file I/O, so it is built on a worker
    # here and route registration finds it ready. Same work, off the loop.
    await asyncio.to_thread(lambda: state.knowledge_store)
    setup_knowledge_routes(app)
    setup_weixin_routes(app)
    setup_feedback_routes(app)
    setup_secrets_routes(app)
    setup_whatsapp_routes(app)

    # Link previews (chat unfurl). Route is always registered; the handler gates
    # itself on cfg.dashboard.link_previews, so toggling the feature needs no
    # gateway restart.
    setup_link_meta_routes(app)

    # Reserve the dashboard port BEFORE any app backend is spawned, and
    # publish the reserved socket's REAL name as bound-port evidence (the
    # origin/proof injection in apps.backend is fail-closed on
    # KIROCREW_BOUND_PORT). Bound-and-LISTENING is the point: this gateway
    # OWNS the port kernel-hard — a squatter cannot overlap-bind it while
    # backends spawn trusting its value, which is what made exporting the mere
    # CONFIGURED port a credential-exposure window (a backend would present
    # its X-App-Secret to whatever answered there). Nothing is served yet:
    # connections queue in the backlog until the runner wraps this socket and
    # starts accepting, so no HTTP lifecycle handler can race _settle_apps.
    # Binding here also makes --port auto (port == 0) real before the spawn:
    # every boot-spawned backend gets the true origin, fixed and auto alike.
    from kiro_crew.dashboard.headless import bind_address

    state._bind_asked = bind_address(headless, bind_address_for(local_only))
    runner: web.AppRunner | None = None
    if listener is None:
        _dashboard_sock = await _reserve_dashboard_port(state._bind_asked, port)
    else:
        _dashboard_sock, runner = listener.sock, listener.runner
        # Armed since its accept: whatever closes the listener stops them first.
        listener.hand_over_to(state)
    try:
        _bind_ip = (
            _export_reserved_bind_evidence(_dashboard_sock)
            if listener is None
            else listener.bind_ip
        )
        # The port this gateway serves on. Under --port auto the requested port is
        # 0, which names no listener. app["port"] keeps the requested port because
        # it is the auth-cookie name fallback (mc_token_<port> when the Host header
        # has no port), and changing it would stop reading cookies set under it.
        _served_port = (
            port or _dashboard_sock.getsockname()[1] if listener is None else listener.served_port
        )
        app["served_port"] = _served_port

        # Loaded here, so a dashboard.entry_port value that can never be served
        # stops the start before any app is touched
        # and before the gateway's own port serves. The bind, and its refusal of a
        # port in use, stay in entry_gate.start after the gateway's own site.
        # Off the loop: the load reads and validates config.json from disk.
        _cfg = await asyncio.to_thread(KiroCrewConfig.load)
        from kiro_crew.dashboard import entry_gate

        # The SSM port counts only when its listener is configured to run.
        _entry_ssm_port = (
            _cfg.dashboard.shared_crew.ssm_port
            if _shared_crew_preview and _cfg.dashboard.shared_crew.ssm
            else None
        )
        entry_gate.configured_port(_cfg.dashboard.entry_port, _served_port, _entry_ssm_port)
        # The trusted-front port's deployment settings, read at the same point for
        # the same reason: a value that cannot be served stops the start here. Only
        # when the environment names a mode: otherwise nothing of the feature is
        # imported, held or put in the chain (no-new-work-on-gateway-boot-path).
        _front: Any = None
        _front_sites: list[Any] = []
        if os.environ.get(TRUSTED_FRONT_MODE_ENV, "") not in ("", "off"):
            from kiro_crew.dashboard import trusted_front

            # In a worker: the origin policy it asks reads the audit store.
            _front_settings = await asyncio.to_thread(trusted_front.load_settings, os.environ)
            _front_taken = {
                "the gateway's own port": _served_port,
                "dashboard.entry_port": _cfg.dashboard.entry_port,
                "dashboard.shared_crew.ssm_port": _entry_ssm_port,
            }
            trusted_front.check_ports(_front_settings, _front_taken)
            if _front_settings.mode != trusted_front.MODE_OFF:
                _front = trusted_front

        await _agents_warm
        await _settle_apps(app, state)

        # Edition-contributed dashboard routes + background services (CPP
        # DashboardContributor seam). The Default contributes nothing, so the public
        # dashboard is unchanged. Routes are mounted HERE — before the SPA static
        # catch-all below and well before ``runner.setup()`` freezes the route table
        # and the on_startup/on_cleanup signal lists (see _register_instances_hooks).
        # Fail-closed: a non-standalone host that cannot compose its companion raises.
        safe_context_call(
            lambda: current_context().dashboard.contribute_routes(app),
            fallback=None,
            log_message="dashboard.contribute_routes failed; no edition routes mounted",
        )

        # The service lifecycle hooks are async; they route through
        # ``async_safe_context_call`` so they share the SAME fail-closed discipline as
        # every sync seam call (re-raise ``PlatformCompositionError`` from a host that
        # could not compose its companion; degrade any other transient service error,
        # logged, rather than bricking the gateway start/stop) — kept in one place so
        # a future fail-closed policy change cannot diverge per hand-written copy.
        async def _contrib_startup(app_: web.Application) -> None:
            await async_safe_context_call(
                lambda: current_context().dashboard.start_services(app_),
                fallback=None,
                log_message="dashboard.start_services failed; no edition services",
            )

        async def _contrib_shutdown(app_: web.Application) -> None:
            await async_safe_context_call(
                lambda: current_context().dashboard.stop_services(app_),
                fallback=None,
                log_message="dashboard.stop_services failed",
            )

        app.on_startup.append(_contrib_startup)
        app.on_cleanup.append(_contrib_shutdown)

        # The registry loopback site has its own runner, stopped with this app.
        from kiro_crew.dashboard import registry_loopback_boot as registry_loopback

        registry_loopback.register_shutdown(app)

        # Static files — the React dist/ build, registered whether or not it is
        # built yet (each route resolves static/dist per request), then static/.
        _register_dist_static_routes(app, _DIST_DIR)
        if _STATIC_DIR.is_dir():
            app.router.add_static(
                "/static",
                _STATIC_DIR,
                show_index=False,
                append_version=True,
            )
        else:
            logger.warning("Static dir not found: %s", _STATIC_DIR)

        # ── Middleware ────────────────────────────────────────────────────────────

        # The static handler's FileResponse decides 200-vs-404 only in prepare(),
        # after the header middleware has already stamped immutable. This hook sees
        # the final status and strips immutable from any /assets/ error.
        _install_asset_cache_control_finalizer(app)

        # Tailnet origin (RFC §4): this machine's own MagicDNS name, so
        # `tailscale serve` works without the operator hand-writing dashboard.url.
        # Off by default; resolved in a thread so the daemon call cannot stall the
        # loop; "" whenever Tailscale is absent, stopped, or produced nothing that
        # validated.
        _ts_cfg = _cfg.dashboard.tailscale
        _tailnet_host = await tailnet.resolve_tailnet_host(_ts_cfg.enabled)
        _tailnet_https_port = _ts_cfg.https_port
        _tailnet_trust = await _resolve_tailnet_trust(_cfg)
        # Shared Crew: record the tailnet path. The middleware chain carries an
        # empty holder for the direct tailnet listener's gate (off by default);
        # the daemon read that fills it runs after the bind.
        _direct: GateRef | None = None
        _ssm_ref: SsmGateRef | None = None
        if _shared_crew_preview:
            if _cfg.dashboard.shared_crew.ssm:
                # Only an SSM-enabled launch loads the SSM modules before the bind.
                from kiro_crew.dashboard import ssm_gate

                _ssm_ref = ssm_gate.GateRef()

            from kiro_crew.dashboard import tailnet_direct_listener

            if not headless:
                _direct = tailnet_direct_listener.prepare_at_start(
                    _cfg, host=_tailnet_host, trust=_tailnet_trust, local_only=local_only
                )

                async def _stop_direct_tls(_app: web.Application) -> None:
                    if _direct is not None:
                        await tailnet_direct_listener.stop_https_renewal(_direct)

                app.on_cleanup.append(_stop_direct_tls)
            else:
                # Headless: the same tailnet path and access set, and no direct
                # tailnet site. Its bind is loopback whatever local_only says.
                tailnet_direct_listener.prepare_tailnet_path(
                    _cfg, host=_tailnet_host, trust=_tailnet_trust, local_only=True
                )
        if _tailnet_host:
            logger.info(
                "tailnet access enabled: trusting origin %s (bind and auth unchanged)",
                tailnet.tailnet_https_origin(_tailnet_host, _tailnet_https_port),
            )
        # Keep the initial snapshot on both startup surfaces for compatibility.
        # Runtime-aware handlers read the mutable state installed below, which can
        # acquire one validated origin after a Tailscale/Gateway boot race.
        app["tailnet_host"] = _tailnet_host
        app["tailnet_resolved_at"] = int(time.time()) if _tailnet_host else 0
        # The governance-filtered identity trust, held for the middleware and for the
        # handlers it lets through (POST /api/auth/refresh must re-bind a rotated
        # access token to the same verified peer identity), and followed live.
        _held_trust = tailnet_live.install(app, _tailnet_trust, resolve=_resolve_tailnet_trust)
        # The pane-relay capability store's slot (RFC rfc-remote-crew-pane-relay),
        # reserved while the app is built so its typed AppKey is never written
        # after aiohttp freezes the application. The store is created on first
        # use, so a gateway with the relay off imports and builds none of it.
        from kiro_crew.dashboard.instance_pane_store_slot import PANE_STORE_SLOT_KEY, PaneStoreSlot

        app[PANE_STORE_SLOT_KEY] = PaneStoreSlot()
        # The relay client's door into this app (dashboard/kiro_relay). Built off
        # unless tunnel.relay_enabled is set, and always off in an LTS build,
        # which ignores that local switch with the rest of the tunnel control. Either
        # way the ingress middleware hands every request that is not a verified
        # handover on to the client-sent relay-header strip.
        install_relay_ingress(app, _cfg)
        app["allowed_origins"] = build_allowed_origins(
            port,
            local_only,
            configured_host,
            tailnet_host=_tailnet_host,
            tailnet_https_port=_tailnet_https_port,
        )
        if _served_port != port:
            # Added to the requested port's set, never in place of it, so nothing
            # the set admitted before is dropped.
            app["allowed_origins"] |= build_allowed_origins(
                _served_port,
                local_only,
                configured_host,
                tailnet_host=_tailnet_host,
                tailnet_https_port=_tailnet_https_port,
            )
        # Exposed to handlers (e.g. knowledge.pick_folder) that only make sense when
        # the browser and gateway are co-located on localhost.
        app["local_only"] = local_only

        # DNS-rebinding defense-in-depth — shared factory (single source of truth
        # for the barrier AND the PROBE_PATHS exemption; see
        # _make_host_validation_middleware).
        host_validation_middleware = _make_host_validation_middleware("dashboard_user")
        # Same factory as the headless server's barrier, so the CSRF exemption set is
        # one decision rather than two (see _make_csrf_middleware).
        # The listener holders are the ones token auth gets: on those listeners a
        # bearer is not what admits the request, so it keeps the Origin check.
        csrf_middleware = _make_csrf_middleware(
            "dashboard_user", tailnet_direct=_direct, ssm_gate=_ssm_ref
        )
        # Audit boundary for refusals raised before sel_audit_middleware runs. Same
        # factory as the headless server's, so the guarantee cannot hold on one
        # entrypoint and not the other (see _make_deny_audit_middleware).
        deny_audit_middleware = _make_deny_audit_middleware("dashboard_user")

        # Generate per-session secret for local app / IPC authentication.
        # NOTE: file write (and parent mkdir) deferred until after port bind
        # succeeds — both live in _write_secret_file, offloaded below — to avoid
        # poisoning the secret file when a second instance fails to start and to
        # keep blocking fs I/O off the event loop.
        _secret_path = data_home() / ".local_secret"
        _internal_secret = os.urandom(16).hex()
        if listener is not None:
            _internal_secret = listener.secret  # this run's too, and published already
        app["local_secret"] = _internal_secret

        host_canonical_redirect = _dashboard_canonical_redirect(local_only, state)

        # Warm the auth singletons (signing secret + revoked-nonce store) off the
        # event loop BEFORE building the middleware chain, so no blocking key-file
        # I/O lands on the loop on the first auth op.
        await warm_auth_singletons()

        # Warm the SecurityEventLog singleton off the loop before any handler or
        # middleware can be its first touch, so a first ``log_api_access`` is a
        # non-blocking enqueue on every path — call sites need no per-site
        # ``asyncio.to_thread`` hop. Best-effort inside the helper: a
        # failed warm never blocks readiness.
        await warm_sel_singleton()

        if headless:
            from kiro_crew.dashboard.headless import HEADLESS_KEY

            app[HEADLESS_KEY] = True

        # The entry port's gate holder, empty until the port is bound after the
        # gateway's own (dashboard/entry_gate.py).
        _entry_ref = app[entry_gate.ENTRY_GATE_APP_KEY] = entry_gate.GateRef()
        # The trusted-front port's gate holder, filled in the same way
        # (dashboard/trusted_front.py). Present only when a mode is set: the chain
        # installs the port's layer when it finds the holder.
        if _front is not None:
            _front_ref = app[_front.TRUSTED_FRONT_APP_KEY] = _front.GateRef()
            app.on_response_prepare.append(_front.note_socket)

        # The ordered chain and the dashboard_url token-auth invariant live with the
        # headless chain in one owner, so the two cannot drift apart unseen.
        _install_dashboard_middlewares(
            app,
            deny_audit_middleware=deny_audit_middleware,
            host_canonical_redirect=host_canonical_redirect,
            host_validation_middleware=host_validation_middleware,
            csrf_middleware=csrf_middleware,
            internal_secret=_internal_secret,
            port=port,
            local_only=local_only,
            tailnet_trust=_held_trust,
            tailnet_host=_tailnet_host,
            tailnet_https_port=_tailnet_https_port,
            configured_host=configured_host,
            dashboard_url=dashboard_url,
            tailnet_direct=_direct,
            ssm_gate=_ssm_ref,
        )

        # Register only after the final allowed-origin set is selected.  The startup
        # hook schedules a sleeping background task and returns immediately, so this
        # cannot extend listener startup; cleanup owns cancellation before aiohttp
        # freezes the signal lists in runner.setup().
        tailnet.install_tailnet_origin_recovery(
            app,
            enabled=_ts_cfg.enabled,
            initial_host=_tailnet_host,
            load_enabled=_tailnet_origin_enabled,
            https_port=_tailnet_https_port,
        )

        # ── Loop stall watchdog and diagnostic recorder shutdown ─────────────────
        # Registered HERE, before ``runner.setup()`` freezes the app's signal lists;
        # both are created after setup and resolved lazily when the hooks fire.
        _register_watchdog_shutdown(app, state)
        _register_diag_recorder_shutdown(app)

        # ── Prevent-sleep inhibitor shutdown ─────────────────────────────────────
        # Registered HERE (before runner.setup freezes the signal lists) for the
        # same reason as the watchdog hook above. The inhibitor + poll task are
        # created after runner.setup by _arm_prevent_sleep_poll and released here.
        _register_prevent_sleep_shutdown(app, state)
        # Listener guard detach hook -- same ordering constraint; the guard itself
        # is armed after the TCP site binds (below).
        _register_listener_guard_shutdown(app, state)

        _register_kiro_service_shutdown(app)

        # Releases the resident speech model (148MB default, 1.6GB largest) when idle
        # and at shutdown. Registered here, before runner.setup freezes the signal lists.
        _register_stt_hooks(app)
        # Own-address read for the ssh self-target floor, started at boot.
        _register_own_host_warm(app)
        # Live config: one poller for every writer (dashboard, CLI, $EDITOR), started
        # on_startup because it needs the running loop; primed with this boot's config.
        _register_config_watch(app, state, _cfg)

        # ── Instances (multi-instance management) ────────────────────────────────
        # Register the opt-in instances startup/cleanup hooks HERE, before
        # ``runner.setup()`` freezes the app's signal lists. See
        # ``_register_instances_hooks`` for why ordering matters.
        _register_instances_hooks(app, state, _served_port)
        _register_browser_harness_lifecycle(app, state)
        # Computer Use's driver child and private desktop stop with the gateway.
        from kiro_crew.computer_use import lifecycle_hooks as _cu_lifecycle_hooks

        _cu_lifecycle_hooks.register(app)
        _register_connections_warm_lifecycle(app, state)
        _register_workflow_lifecycle(app, state)
        _register_crewmate_prune_gate(app, state)
        # Shared Crew team-config gate for tailnet people.
        if _shared_crew_preview:
            from kiro_crew.shared_crew import lifecycle

            lifecycle.install(app)
        _register_change_card_hook(app)
        # Innermost: what only the Crew's owner may do (shared_crew.teammate_rules).
        from kiro_crew.shared_crew import teammate_gate

        teammate_gate.install(app)

        # Unix-socket cleanup hook — registered before runner.setup freezes the
        # signal lists; the path itself only becomes known as the site starts
        # (below), hence the holder indirection.
        _register_unix_socket_cleanup(app, {"path": None})

        # Hardened runner: bounds the request-line/header read time (slowloris /
        # CWE-400) and reaps idle keep-alive connections. See dashboard.slowloris.
        # max_field_size is raised from aiohttp's 8190 default so the accumulated
        # shared per-port cookie jar can't 400 at the parser before a handler
        # prunes it (see refresh_tokens.foreign_port_cookies).
        if listener is None:
            runner = build_hardened_runner(app, max_field_size=_MAX_HEADER_FIELD_SIZE)
            await runner.setup()
            # Serve on the socket reserved above (_reserve_dashboard_port): it is
            # already listening, so SockSite.start()'s create_server re-listen is a
            # harmless backlog update. The origin evidence the app backends get is
            # this socket's own kernel-assigned name.
            site = web.SockSite(runner, _dashboard_sock, **agent_ipc.fabric_backlog())
            await site.start()
        else:
            runner = listener.runner
            await listener.runner.set_up_whole(app)
        # The entry port, when the owner set one. Inside this guard: a port that
        # cannot be bound stops the start, and the cleanup below closes what was
        # opened.
        _entry_sites = await entry_gate.start(
            _entry_ref,
            runner,
            _cfg.dashboard.entry_port,
            _served_port,
            ssm_port=_entry_ssm_port,
        )
        # The trusted-front port, when the deployment set one. Inside this guard
        # for the same reason.
        if _front is not None:
            _front_sites = await _front.start(_front_ref, runner, _front_settings, _front_taken)
    except BaseException:
        # Every post-reservation failure must give back what this start took before
        # another process can claim its trusted origin: the apps it holds as starting,
        # a backend a request started since the accept, and the socket.
        if listener is not None:
            listener.stop_guards()
        if runner is not None:
            with contextlib.suppress(Exception):
                await runner.cleanup()
        with contextlib.suppress(Exception):
            await boot_start.stop()
        with contextlib.suppress(Exception):
            await _stop_spawned_backends()
        _dashboard_sock.close()
        raise
    # From here an app a person enables creates the Schedule folder its cron names
    # through the dashboard's own folder service. The apps' own start creates none.
    from kiro_crew.dashboard.handlers.cron import wire_app_cron_folder_creator

    wire_app_cron_folder_creator(state)
    # The listener is up -- keep it up. One failed accept() on Windows would
    # otherwise close it for the life of the process (see listener_guard).
    if listener is None:
        _arm_listener_guard(state, runner, site)
    _arm_entry_listener_guards(state, runner, _entry_sites, _entry_ref)
    # The entry binds above are awaits, so a listener may have died before its
    # guard was armed. Such a guard has no name to rebind: stop here, before
    # anything is published. The gateway's own listener exits as a guard that
    # cannot rebind does; an entry listener stops the start as an entry port that
    # cannot be bound does.
    _closed = _listener_closed_before_arming(state)
    if _closed:
        logger.critical(
            "The %s listener closed during startup, before its guard was armed; "
            "the gateway does not start",
            "gateway's own" if _closed == "primary" else "entry port's",
        )
        # Before the first await: a guard still armed would rebind a listener
        # while the cleanup closes it. Newest first; the cleanup hook's second
        # stop of each guard does nothing.
        for _armed in (
            state._secondary_listener_guard,
            *reversed(state._entry_listener_guards),
            state._listener_guard,
        ):
            if _armed is not None:
                _armed.stop()
        with contextlib.suppress(Exception):
            await runner.cleanup()
        with contextlib.suppress(Exception):
            await _stop_spawned_backends()
        _dashboard_sock.close()
        if _closed == "primary":
            raise SystemExit(LISTENER_LOST_EXIT_CODE)
        raise entry_gate.EntryPortError(
            "an entry port listener closed before the gateway finished starting"
        )
    # The start is past the entry port: a note an earlier run left, saying the
    # port is closed, is untrue. After the check above, so nothing is
    # awaited between a listener's start and the question about it.
    await entry_gate.clear_closed_note(state)
    # The trusted-front port's listeners get their guards here: after the entry
    # port's and before the second loopback's, the order they are stopped in.
    if _front is not None:
        _front.arm_listener_guards(runner, _front_sites, _front_ref)
    # Read which tabs were open, in a worker thread beside the rest of the start. The
    # restore below builds from this one read.
    from kiro_crew.dashboard import boot_tabs

    boot_tabs.kick(state)
    if on_serving is not None:
        on_serving(runner, state, _served_port)
    start_shared_crew_maintenance()
    # One-time prune of the crewmates an enrol-on-mount agent sync generated
    # from the user's own specs (see crewmate_prune_migration). Kicked here,
    # right after the bind, as a tracked background task -- its cost scales
    # with the session count, so it stays off the boot path and nothing here
    # awaits it -- while the gate armed before the bind holds every mutating
    # request until it settles.
    _kick_crewmate_prune(state)
    _kick_pinned_order_load(state)
    # (No _export_bound_port republish here: the reservation above already
    # exported this same socket's name before the spawn pass — the one
    # authoritative write on this path. The headless entrypoint, which spawns
    # no app backends before it serves, still exports post-listen.)
    # Resolved ONCE, and used for the unix socket's name, the second bind and the
    # publication below. Under `--port auto` the requested port is 0 and stays 0:
    # a socket named for it is one no client dials (they name the real port), and
    # binding the second family on it lands on an unrelated ephemeral port while
    # the sidecar is filed under the real one -- which would publish coverage for
    # an address nothing listens on and leave the real one free for anyone to take.
    # It is the port of the socket this gateway reserved, not the first address of
    # the runner: the runner holds other listeners too, in an order a rebind changes.
    _bound_port = _served_port
    # The gateway announces this to the MCP gateway daemon it owns.
    state._listener_bound_port = _bound_port
    # These two share nothing with the binds and the credential write below, so they run
    # beside them; each is waited for where its result is used.
    # Additional kernel-verifiable transport for the internal API (POSIX only;
    # degrades to TCP-only on any failure — see _start_unix_site).
    _unix_site = asyncio.create_task(_start_unix_site(runner, _bound_port))
    # The loop stall watchdog's dump file and exit budget (see the heartbeat owner).
    _watchdog_open = asyncio.create_task(_open_loop_watchdog(_launch_environment))
    # Hold the OTHER loopback family too, so a client dialling a NAME cannot be
    # answered by anyone else -- see _start_secondary_loopback_site. None when
    # there is no second listener, and the client then signs in explicitly.
    _second_loopback = (
        await _start_secondary_loopback_site(runner, _bound_port, _bind_ip)
        if listener is None
        else listener.second
    )
    # The direct tailnet sites, on the same port; nothing when the gate is off.
    if _direct is not None:
        from kiro_crew.dashboard import tailnet_direct_listener

        await tailnet_direct_listener.start_after_bind(
            app, runner, _bound_port, _cfg, _direct, local_only=local_only
        )
    elif _shared_crew_preview:
        # Headless: finish the access set the placeholder stands in for.
        from kiro_crew.dashboard import tailnet_direct_listener

        await tailnet_direct_listener.finish_access_set()
    # The SSM site, on its own loopback port; nothing when it is off.
    if _ssm_ref is not None:
        from kiro_crew.dashboard import ssm_gate

        await ssm_gate.start_after_bind(
            app, runner, _cfg.dashboard.shared_crew, _bound_port, _ssm_ref
        )
    # The loopback site an MCP-registry account's catalog points Crew's servers
    # at, imported and bound only where registry mode is declared; a held port
    # is logged and only costs governed KAS sessions those servers.
    await registry_loopback.start_if_declared(_cfg)

    # A staged start published and claimed them right after its accept.
    if listener is None:
        # Port bind succeeded — now safe to write the secret file. Offloaded:
        # _write_secret_file does blocking fs I/O (os.open/os.close, plus the
        # owner-only lockdown on Windows), so it must not run on the
        # event loop (no-blocking-call-on-event-loop). The port is passed so the
        # credential is published per listener, not only into the shared file every
        # gateway in this data home writes (see _write_instance_credentials). The
        # bound ADDRESS goes with it because a port number names a set of listeners:
        # the same port on another address is a different party, and a client that
        # dialled one must not resolve the other's credential.
        _publishing = asyncio.get_running_loop().run_in_executor(
            subprocess_executor(),
            _write_instance_credentials,
            _secret_path,
            _bound_port,
            _bind_ip,
            _internal_secret,
            (_second_loopback.address,) if _second_loopback else (),
        )
        try:
            await asyncio.shield(_publishing)
        except asyncio.CancelledError:
            await asyncio.wait({_publishing})  # else it writes behind the exit's clearing
            raise
        except OSError:
            _watchdog_open.cancel()
            # The cleanup below unlinks this socket, so it must be up, or have failed, first.
            await _unix_site
            await runner.cleanup()
            raise

        # Published -- now the guards may maintain those claims. Recorded after the
        # write, so a claim that never landed is never withdrawn or re-published.
        _note_listener_sidecar(state, "primary", _bound_port, _bind_ip, _internal_secret)
        # The publication above ran in an executor, so it is an AWAIT between each bind
        # and the line that records its claim -- and one failed accept() on Windows
        # closes a LISTEN socket for good while the process lives on. A death inside
        # that await is invisible to both halves: for the second family the guard is
        # not armed yet, and for the primary the guard IS armed but has no claim to
        # withdraw, which a withdrawal answers True without touching the file. Either
        # way the sidecar advertises an address this gateway does not hold, and arming
        # earlier only moves the hole, because the write is in flight either way. So
        # every claim is reconciled against its live socket the moment it is recorded.
        _reconcile_listener_publication(state, "primary", _bound_port, _bind_ip)
        if _second_loopback is not None:
            _note_listener_sidecar(
                state, "secondary", _bound_port, _second_loopback.address, _internal_secret
            )
            _arm_secondary_listener_guard(state, runner, _second_loopback, _bound_port)
            _reconcile_listener_publication(
                state, "secondary", _bound_port, _second_loopback.address
            )
    await _unix_site
    # A page can sign in from here on, and has chats to show once the tabs are known.
    from kiro_crew.dashboard import page_open

    page_open.kick(state, _bound_port, on_page_ready)

    # The listener is bound and the credentials are published. Not held until the start's
    # passes are over, as the jobs of ``_start_beside_tabs`` are: a turn attaches only to a
    # workflow service that exists, and a setting saved from here on takes effect.
    _kick_workflow_initialization(state)
    _kick_tab_index_warm(state)
    _kick_config_watch(app, state)
    # Bind the crew-log push to this loop and register it with the session emitter,
    # once the listener is serving: installing it imports and builds the publisher,
    # which the crew log's default-on flag would otherwise put in front of the bind.
    # It is installed here rather than on a first request because the frame exists
    # so a watching client learns of a growth it did not ask for.
    handlers.install_crew_log_publisher(state)

    # Event-loop heartbeat and its off-loop stall watchdog (see the heartbeat owner).
    _loop_watchdog = await _watchdog_open
    _heap_trim_maintainer = platform_compat.HeapTrimMaintainer()
    # Held on ``state`` so the task is not collected.
    state._loop_heartbeat = _start_loop_heartbeat(state, _loop_watchdog, _heap_trim_maintainer)

    # ── Prevent-sleep poll ───────────────────────────────────────────────────
    # Keep the host awake while a turn is in flight (opt-in via
    # dashboard.prevent_sleep), or while the dashboard is published on the
    # tailnet (opt-out via dashboard.tailscale.keep_awake). Shared with the
    # headless --slack-only entrypoint. The bound port: the poll asks whether
    # `tailscale serve` fronts THIS listener, which `--port auto`'s 0 never names.
    _arm_prevent_sleep_poll(state, _bound_port)

    # Arm the stall watchdog only when faulthandler is enabled — i.e. under the
    # real gateway entrypoint (see cli `gateway` dispatch). Tests that spin up
    # the dashboard directly don't enable faulthandler, so they don't leak a
    # watchdog thread; the heartbeat still beats it harmlessly.
    if faulthandler.is_enabled():
        _loop_watchdog.start()
    # Stopped on shutdown via the ``_watchdog_shutdown`` on_cleanup hook,
    # which is registered before ``runner.setup()`` freezes the signal lists.

    # ── Diagnostic recorder ──────────────────────────────────────────────────
    # On by default, per the design: the recorder starts no process-killing timer,
    # and a test that spins the dashboard up directly gets a task it cancels on
    # cleanup rather than a leaked thread. The switch is read HERE, before the
    # import, so an operator who turned it off pays neither the import nor the
    # construction on the boot path. The off values are spelled out rather than
    # imported from the module, because importing it is the cost being avoided.
    _diag_off = os.environ.get("KIROCREW_DIAG_RECORDER", "").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
    )
    if not _diag_off:
        _start_diag_recorder(state)
    state._loop_watchdog = _loop_watchdog  # prevent GC; stop on cleanup

    # Surface any prior crash dump from a previous gateway session.
    await _report_prior_crash_dump(state)

    # Post-bind, after the config watcher's prime: learned Bot note rules, while on.
    from kiro_crew.dashboard.notification_coordinator import load_rules_soon

    load_rules_soon(state)

    # Refresh config.json's meta stamp when an upgrade left it naming the
    # previous build. Post-bind and fire-and-forget (never awaited on
    # the boot path), and the file I/O runs in a thread so the version check —
    # one small fixed-path file, O(1), rewrite only on mismatch — never holds
    # the event loop. Two locks cover both writer generations: the refresh
    # itself goes through update_config_locked (sidecar advisory lock), and
    # the loop-side asyncio config lock is held around the off-thread call so
    # the legacy writers that serialize on that lock alone cannot land inside
    # the refresh's read→write window. Best-effort: a stale stamp is a
    # diagnostic blemish, so a failure here is logged and boot proceeds.
    async def _refresh_meta_stamp() -> None:
        try:
            async with handlers._get_config_lock():
                await asyncio.to_thread(refresh_config_meta_stamp)  # logs its own rewrite
        except Exception:
            logger.debug("config meta stamp refresh failed", exc_info=True)

    _stamp_task = asyncio.create_task(_refresh_meta_stamp())
    state._background_tasks.add(_stamp_task)
    _stamp_task.add_done_callback(state._background_tasks.discard)

    # Start terminal orphan reaper (kills PTYs with no WS past the reaper window)
    _reaper = asyncio.create_task(handlers.reap_orphaned_terminals(app))
    _reaper.add_done_callback(lambda t: t.result() if not t.cancelled() else None)
    state._terminal_reaper = _reaper  # prevent GC

    _title_poller = asyncio.create_task(handlers.poll_terminal_titles(app))
    _title_poller.add_done_callback(lambda t: t.result() if not t.cancelled() else None)
    state._terminal_title_poller = _title_poller  # prevent GC

    # Start periodic flush loop for crash protection (saves dirty slots every 5s)
    state.start_flush_loop()

    # Restore sessions — always restore foldered/pinned sessions; optionally restore recent ones.
    # NOTE: Even with restore_sessions=false, foldered and pinned sessions are restored
    # so the Explorer tree stays populated.  Users can unpin or remove from folder to dismiss.
    cfg = KiroCrewConfig.load()
    # Offloaded: arming has a fail-closed ``approval_modes`` gate, so
    # ``grant_declared_yolo`` resolves governance -- an ``iterdir`` + per-file
    # ``stat`` walk of the profiles dir. We are inside ``async def start_dashboard``,
    # so running it inline stalls the gateway's loop, and on slow storage it stalls
    # the heartbeat with it.
    await asyncio.to_thread(_apply_startup_yolo, state, cfg, approval_mode)

    # Wire safety override expiry notifications
    def _on_override_expired(source: str) -> None:
        """Notify all interfaces when safety override expires.

        Runs the inherited-trust teardown first so a TTL lapse -- which reaches this
        directly, with no separate synchronous call -- still clears everything. A
        policy revocation has already run it inline by the time this fires, and it is
        idempotent, so the two paths need no branch between them.
        """
        _clear_override_derived_trust(state, source)
        state.broadcast_ws("yolo_expired", {"source": source})
        state.push_slots_update()
        # Slack notification (prevent GC with background_tasks set)
        _dispatch_override_expiry_notification(
            state, functools.partial(_notify_slack_override_expired, state), source
        )
        # An expiry that lands on an unattended run is the one case that cannot
        # self-report: nobody is present to answer the prompts it produces.
        _notify_unattended_expiry(state, source)

    safety_override().on_expired = _on_override_expired
    # The synchronous half, for the one caller that cannot wait for the loop: a
    # ceiling install that denies ``yolo`` revokes from whatever thread installed it.
    safety_override().on_policy_revoked = functools.partial(_clear_override_derived_trust, state)
    # The pre-publication half: suspend inherited slot trust while a new ceiling is
    # being resolved, and get it back if the ceiling still permits.
    safety_override().on_policy_suspend = functools.partial(_suspend_override_derived_trust, state)
    # A ``permission_mode`` deny of ``trust`` / ``trust_reads`` drops the slot grants it
    # forbids at the install that resolves it, the same moment a ``yolo`` deny revokes.
    from kiro_crew.approval_mode_policy import register_deny_hook

    register_deny_hook("dashboard", functools.partial(_drop_policy_denied_trust, state))
    # Which KAS sessions may keep approve-for-me on: the ones a person turned it on
    # for here, while no Trust, Reads, YOLO or policy deny says otherwise.
    from kiro_crew.dashboard import approve_for_me

    approve_for_me.install(state)
    # The account's hidden models can change on another Kiro client, or land after
    # a picker's first read; an open picker then reads again.
    from kiro_crew.agent_sdk import kas_model_catalog
    from kiro_crew.dashboard.handlers.models_cold_probe import MODELS_CHANGED_EVENT

    kas_model_catalog.on_hidden_models_changed(
        functools.partial(state.broadcast_ws, MODELS_CHANGED_EVENT, {})
    )
    # A per-chat session's capture filled or changed a harness's list.
    from kiro_crew import model_registry

    model_registry.on_advertised_models_changed(
        functools.partial(state.broadcast_ws, MODELS_CHANGED_EVENT, {})
    )

    await _notify_restart_dropped_grant(state)

    # Imported here, so the server's own namespace, which its composition contract test
    # freezes, gains no name.
    from kiro_crew.dashboard import quiet_queue, tab_restore

    restoring = tab_restore.start(
        state,
        lambda on_screen: _restore_dashboard_sessions(
            state,
            cfg,
            passes=functools.partial(_run_start_passes, state, cfg, schedule_memory_preparation),
            on_screen=on_screen,
        ),
    )
    if restore_in_background:
        await tab_restore.wait_for_screen(state)
    else:
        await restoring
    if listener is not None:
        # What a page asks for next is here: the chats on screen and all that serves them.
        listener.take_over()
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on():
        from kiro_crew import poll_clock_fabric  # noqa: PLC0415 -- on only
        from kiro_crew.dashboard.tab_index_warm_fabric import (  # noqa: PLC0415 -- on only
            kick_tool_lists_warm,
        )
        from kiro_crew.gateway_rest_fabric import watch  # noqa: PLC0415 -- on only

        poll_clock_fabric.watch(state)
        kick_tool_lists_warm(state, cfg.agent)
        watch(state)

    # Relaunch agents in non-archived channels. A gateway defers this batch
    # until its restore/open task completes; a standalone dashboard preserves
    # the existing immediate behavior.
    from kiro_crew.channel import ChannelManager, run_channel_agent
    from kiro_crew.dashboard.handlers_channel import _spawn_agent_task

    mgr = ChannelManager(
        broadcast_fn=state.broadcast_ws,
        max_channels=cfg.agent.max_channels,
        max_agents=cfg.agent.max_channel_agents,
    )
    state.channel_manager = mgr
    restored_agents = [
        (channel.id, agent_id, agent)
        for channel in mgr._channels.values()
        for agent_id, agent in channel.members.items()
    ]

    def _resume_channel_agents() -> None:
        for channel_id, agent_id, restored_agent in restored_agents:
            channel = mgr.get(channel_id)
            if channel is None:
                continue
            agent = channel.members.get(agent_id)
            # A handler may add, dismiss, replace or start an agent while the
            # gateway prepares memory. Resume only the exact object loaded at
            # construction, and never start one a live request already owned.
            if agent is not restored_agent or agent._task is not None:
                continue
            agent.state = "pending"
            _spawn_agent_task(
                agent,
                run_channel_agent(agent, channel, state.sessions, is_yolo=lambda: state._yolo),
            )

    if defer_channel_agent_resume:
        # The gateway resumes them after its memory barrier, behind
        # ``await_crewmate_prune_settled`` (GatewayOrchestrator.run).
        state.resume_channel_agents = _resume_channel_agents
    else:
        # A resumed channel agent binds its crewmate to a session; the prune
        # must have judged every candidate before that binding can appear.
        await await_crewmate_prune_settled(state, before="channel agent resume")
        _resume_channel_agents()

    # ── AEA Tunnel ───────────────────────────────────────────────────────────
    await _start_aea_tunnel(app, state, cfg, port)

    # The jobs nobody waits for stay held until every chat is back.
    quiet_queue.hold(state)
    # Its task is there when ready turns true, for an edition that then waits for it.
    _kick_default_app_installs(state)
    # The dashboard's own part of the start is complete, and ``/api/ready`` answers 200
    # from here. In the background the other chats may still be coming back.
    state.ready = True
    _kick_ready_records(state, server="dashboard")
    tab_restore.serving(state, functools.partial(_start_after_tabs, state))
    return runner, state


# Every function the owners define runs on this module's globals, so a patch of
# ``kiro_crew.dashboard.server.<name>`` reaches it wherever it lives; see
# ``kiro_crew.dashboard.server_runtime``. Run once, after this body has bound every
# name.
_facade_compose(
    globals(),
    (
        _owner_api_entrypoint,
        _owner_app_platform,
        _owner_boot_files,
        _owner_browser_lifecycle,
        _owner_config_watch,
        _owner_crewmate_prune,
        _owner_diagnostics,
        _owner_heartbeat,
        _owner_inherited_trust,
        _owner_instances_lifecycle,
        _owner_listener,
        _owner_listener_claims,
        _owner_maintenance,
        _owner_mcp_routes,
        _owner_middleware_chain,
        _owner_owner_notices,
        _owner_prevent_sleep,
        _owner_safety_grants,
        _owner_security_headers,
        _owner_security_middleware,
        _owner_service_hooks,
        _owner_session_restore,
        _owner_skill_learning,
        _owner_start_around_tabs,
        _owner_static_assets,
        _owner_stt_hooks,
        _owner_tunnel,
        _owner_workflow_startup,
    ),
)
