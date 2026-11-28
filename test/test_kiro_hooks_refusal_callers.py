"""Every handler a hooks refusal can reach fails closed for its kind.

A folder an agent makes unreadable raises a refusal in ``kiro_crew.kiro_hooks_dir``
(``HooksDirUnreadable``, ``HooksDirStalled``), and a spawn the sandbox will not start
raises ``SandboxHooksDirUnreadable``. Wherever one is caught, the caller must keep the
refusal's meaning: a turn gate refuses the tool call, a hook blocks, a spec build or a
fork refresh fails and writes nothing, a spawn fails. Nothing turns it into fewer hooks
or into "allow".

:data:`CALLERS` is the table of every such handler, found by a scan of the source
(``kiro_hooks_refusal_scan``). A handler that is not on it fails
:func:`test_every_handler_a_hooks_refusal_reaches_is_on_the_table`, and so does a row
whose handler is gone.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator
from unittest.mock import patch

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401
from kiro_hooks_refusal_scan import repository_scan
from mcp_merge_helpers import DEFAULT_MANAGED_MCPS as _DEFAULT_MANAGED_MCPS
from mcp_merge_helpers import bundled_defaults as _bundled_defaults

import kiro_crew.agent as agent_mod

#: What a caller does with a refusal, and the test that shows it.
KINDS = {
    "turn-refused": (
        "every tool call of the turn is refused",
        "test_sandbox_kiro_hooks_seal.py::test_an_unreadable_folder_on_the_way_fails_every_reader_closed",
    ),
    "no-auto-approval": (
        "no tool call is auto-approved (`('*',)`)",
        "test_sandbox_kiro_hooks_seal.py::test_an_unreadable_folder_on_the_way_fails_every_reader_closed",
    ),
    "hook-blocks": (
        "the hook is reported refused with exit 2, so it blocks its tool call",
        "test_kiro_hooks_refusal_callers.py::test_a_deny_hook_still_blocks_after_a_mode_change_mid_turn",
    ),
    "fork-failed": (
        "the fork is recorded failed, keeps its sessions blocked, and nothing is written",
        "test_kiro_hooks_refusal_callers.py::test_a_fork_refresh_under_a_refusal_writes_nothing",
    ),
    "spec-kept": (
        "the spec build raised before writing, so the spec on disk keeps the user's hooks",
        "test_sandbox_kiro_hooks_seal.py::test_an_unreadable_folder_on_the_way_fails_every_reader_closed",
    ),
    "spawn-fails": (
        "the spawn is not started and the operation it served reports a failure; no tool "
        "call and no hook verdict comes from it",
        "test_kiro_hooks_refusal_callers.py::test_a_refused_spawn_raises_out_of_every_spawn_helper",
    ),
    "operation-fails": (
        "an operation reached through a sandboxed spawn (an AWS, git or SSM call, a backup, "
        "a deploy, a provider poll) reports a failure, no data or None; it gives no hook "
        "verdict, writes no spec and grants nothing",
        "test_kiro_hooks_refusal_callers.py::test_a_refused_spawn_raises_out_of_every_spawn_helper",
    ),
    "edit-refused": (
        "the file edit is refused (`PathResolutionStalled`)",
        "test_sandbox_kiro_hooks_seal.py::test_a_stalled_hooks_folder_refuses_the_file_edit",
    ),
    "not-caught": (
        "the handler names classes the hooks refusal is not, so it propagates",
        "test_kiro_hooks_refusal_callers.py::test_a_narrow_handler_lets_the_hooks_refusal_through",
    ),
}

#: ``(module under src/kiro_crew, function, the call it guards)`` -> kind.
CALLERS = {
    ("acp/kas_agents.py", "pre_tool_hook_matchers", "read_bounded"): "no-auto-approval",
    ("acp/kas_agents.py", "pre_tool_hook_matchers", "user_hook_files"): "no-auto-approval",
    (
        "acp/node_compile_cache.py",
        "prewarm_engine_bundle_cache",
        "sandboxed_spawn_argv",
    ): "spawn-fails",
    (
        "agent_materialization/fork_refresh.py",
        "_refresh_forked_templates_locked",
        "_refresh_dynamic_fields",
    ): "fork-failed",
    (
        "agent_materialization/worker_agent.py",
        "rederive_worker_agent",
        "_install_worker_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_rebuild.py",
        "ensure_agent_materialized",
        "rebuild_agent_config",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_conductor_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_dashboard_author_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_ledger_conductor_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_mate_conductor_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_mate_worker_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_pipeline_conductor_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_research_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_security_conductor_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_team_lead_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_siblings.py",
        "_install_sibling_specs",
        "_install_worker_agent",
    ): "spec-kept",
    (
        "agent_parts/spec_upgrades.py",
        "_load_existing_config",
        "_refresh_dynamic_fields",
    ): "not-caught",
    ("agent_sdk/drivers/acp.py", "_sandboxed_acp_help", "_run_process"): "spawn-fails",
    (
        "agent_sdk/pod_child_probe.py",
        "probe_pod_child_bootstrap",
        "sandboxed_spawn_argv",
    ): "spawn-fails",
    ("agent_sdk/spec_hooks.py", "turn_spec_hooks", "merge_user_hook_files"): "turn-refused",
    ("agent_sdk/spec_hooks.py", "turn_spec_hooks", "read_bounded"): "turn-refused",
    ("apps/aws_cli_sdk.py", "_account_refusal", "run_aws"): "operation-fails",
    ("apps/backend.py", "_start_app_backend_body", "wrap_argv"): "spawn-fails",
    (
        "apps/backend_runtime/provisioning.py",
        "_provision_app_deps_locked",
        "wrap_argv",
    ): "spawn-fails",
    (
        "apps/backend_runtime/startup.py",
        "_start_backends_concurrently",
        "start_app_backend",
    ): "spawn-fails",
    (
        "apps/backend_runtime/restart.py",
        "_restart_exited_backend",
        "_start_app_backend",
    ): "spawn-fails",
    (
        "apps/backend_runtime/restart.py",
        "revive_lost_app_backends",
        "_start_app_backend",
    ): "spawn-fails",
    (
        "apps/builtins/auto_improvement/spine/agent_runner.py",
        "run",
        "_spawn_sandboxed_agent",
    ): "spawn-fails",
    (
        "apps/builtins/auto_improvement/spine/candidate_admission.py",
        "_verdict",
        "_ask",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/accounts.py",
        "classify_profile",
        "run_aws",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/accounts.py",
        "configured_region",
        "run_aws",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup.py",
        "_publish_label",
        "_authorize_upload",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup.py",
        "_publish_label",
        "put_file",
    ): "operation-fails",
    ("apps/builtins/aws_control/backend/backup.py", "_run", "other_install_ids"): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup_parts/catalog.py",
        "read_remote_label",
        "get_object_head_bytes",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup_parts/retention.py",
        "_delete_under_the_retention_gate",
        "_authorize_upload",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup_parts/retention.py",
        "_prune_remote_archives",
        "_authorize_upload",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup_parts/retention.py",
        "_prune_remote_archives",
        "_delete_under_the_retention_gate",
    ): "operation-fails",
    (
        "apps/builtins/aws_control/backend/backup_parts/retention.py",
        "_prune_remote_archives",
        "list_object_versions",
    ): "operation-fails",
    ("apps/builtins/aws_control/hooks.py", "_run_once", "find_drive"): "operation-fails",
    (
        "apps/builtins/dev_fleet/runtime.py",
        "_run_cmd",
        "_with_config_hooks_off_sandboxed",
    ): "operation-fails",
    ("apps/builtins/dev_fleet/runtime.py", "_run_cmd", "sandboxed_spawn_argv"): "spawn-fails",
    ("apps/builtins/file_explorer/server.py", "do_GET", "_dispatch"): "operation-fails",
    (
        "apps/builtins/ops_mission_control/backend/ledger_sync.py",
        "sync_safely",
        "pull",
    ): "operation-fails",
    (
        "apps/builtins/ops_mission_control/backend/ledger_sync.py",
        "sync_safely",
        "push",
    ): "operation-fails",
    (
        "apps/builtins/ops_mission_control/backend/rotation.py",
        "_roster_safely",
        "roster",
    ): "operation-fails",
    (
        "apps/builtins/ops_mission_control/backend/rotation.py",
        "_schedule_me",
        "resolve_login",
    ): "spawn-fails",
    ("apps/default_installs.py", "_install_one", "_install_transaction"): "spawn-fails",
    (
        "apps/default_installs.py",
        "reconcile_default_installs",
        "_fetch_and_cache_external_registry",
    ): "operation-fails",
    ("apps/interpreter.py", "_venv_is_usable", "wrap_argv"): "spawn-fails",
    (
        "apps/registry_pipeline/indexes.py",
        "_owner_tier_confirmed",
        "_fetch_external_registry_index",
    ): "operation-fails",
    (
        "apps/registry_pipeline/install.py",
        "install_from_registry",
        "_clone_build_app",
    ): "operation-fails",
    ("apps/registry_pipeline/install.py", "install_from_registry", "wrap_argv"): "operation-fails",
    (
        "apps/registry_pipeline/install.py",
        "install_from_registry",
        "wrap_argv_async",
    ): "operation-fails",
    (
        "apps/registry_pipeline/install_rollback.py",
        "_unpoison_rejected_checkout",
        "_run_git",
    ): "operation-fails",
    (
        "apps/registry_pipeline/store_art.py",
        "_worker",
        "_fetch_owner_tier_store_assets",
    ): "operation-fails",
    ("apps/routes_enable.py", "handle_open_app", "wrap_argv"): "operation-fails",
    (
        "apps/routes_registry.py",
        "handle_registry_install_stream",
        "_locked_install",
    ): "operation-fails",
    ("apps/routes_enable.py", "handle_open_app", "wrap_argv_async"): "operation-fails",
    (
        "apps/routes_lifecycle.py",
        "_start_backend_after_install",
        "start_app_backend",
    ): "spawn-fails",
    ("apps/session_consent.py", "_reconcile_after_ready", "rebuild_agent_config"): "spec-kept",
    ("apps/teardown.py", "teardown_app_runtime", "run_lifecycle_script"): "operation-fails",
    ("aws_consent.py", "probe_identity", "_run_aws"): "operation-fails",
    ("aws_vend/access.py", "confirmed_text", "run_aws"): "operation-fails",
    ("aws_vend/resolve.py", "credentials", "_read"): "operation-fails",
    ("cli_cloud.py", "_cloud_destroy", "delete_source"): "operation-fails",
    ("cloud/connect.py", "connect", "mint_token"): "operation-fails",
    ("cloud/ec2.py", "_cleanup_uploaded_source", "delete_source"): "operation-fails",
    ("cloud/launch_engine.py", "__init__", "start_device_login"): "operation-fails",
    ("cloud/launch_engine.py", "abort", "cancel_device_login"): "operation-fails",
    ("cloud/launch_engine.py", "run", "list_stack_events"): "operation-fails",
    ("cloud/launch_engine.py", "wait", "resume_login_daemon"): "operation-fails",
    ("cloud/launch_engine.py", "wait", "wait_until_logged_in"): "operation-fails",
    ("cloud/login.py", "_start_callback_login", "run_command"): "operation-fails",
    ("cloud/microvm/api.py", "delete_secret", "checked_json"): "operation-fails",
    ("cloud/microvm/engine.py", "_clean_up_failed_launch", "wait_terminated"): "operation-fails",
    ("cloud/microvm/engine.py", "_delete_activation", "checked_json"): "operation-fails",
    ("cloud/microvm/engine.py", "_deregister_node", "checked_json"): "operation-fails",
    ("cloud/microvm/engine.py", "reap", "teardown"): "operation-fails",
    ("cloud/microvm/engine.py", "register", "teardown"): "operation-fails",
    ("cloud/wizard.py", "_run", "deploy"): "operation-fails",
    (
        "connections/endpoint_migration.py",
        "_migrate_entry",
        "rebuild_agent_config_reporting",
    ): "spec-kept",
    (
        "connections/ownership.py",
        "remove_provider_entry",
        "rebuild_agent_config_reporting",
    ): "spec-kept",
    ("cron_script.py", "run_command_sandboxed", "_resolve_command_shell"): "spawn-fails",
    ("cron_script.py", "run_command_sandboxed", "wrap_argv"): "spawn-fails",
    (
        "dashboard/chat_turn/turn_spec_hooks.py",
        "_prepare_spec_hooks",
        "merge_user_hook_files",
    ): "turn-refused",
    (
        "dashboard/chat_turn/turn_spec_hooks.py",
        "_prepare_spec_hooks",
        "read_bounded",
    ): "turn-refused",
    ("dashboard/file_api/git_panel.py", "_run", "sandboxed_spawn_argv"): "operation-fails",
    ("dashboard/file_api/git_panel.py", "_run_git_bounded", "sandboxed_spawn_argv"): "spawn-fails",
    ("dashboard/file_api/grep.py", "_grep_rg", "wrap_argv"): "spawn-fails",
    (
        "dashboard/handlers/_shared_config_followups.py",
        "rebuild_agent_spec",
        "rebuild_agent_config_reporting",
    ): "spec-kept",
    ("dashboard/handlers/agents.py", "api_models", "_shared_catalog_fetch"): "operation-fails",
    (
        "dashboard/handlers/connections.py",
        "_refresh_client_projections",
        "rebuild_agent_config_reporting",
    ): "spec-kept",
    (
        "dashboard/handlers/core_stt_speech.py",
        "api_stt_transcribe",
        "transcribe_audio",
    ): "spawn-fails",
    ("dashboard/handlers/mcp.py", "_do_mcp_apply", "rebuild_agent_config_reporting"): "spec-kept",
    (
        "dashboard/handlers/office_slides.py",
        "api_file_office_slides",
        "_run_soffice",
    ): "spawn-fails",
    ("dashboard/handlers/sessions.py", "_fetch_usage_bg", "_refresh"): "operation-fails",
    (
        "dashboard/handlers/sessions_parts/usage_scrape.py",
        "_fetch_whoami_or_none",
        "_wrap_argv_whoami",
    ): "spawn-fails",
    (
        "dashboard/handlers/template_server_request.py",
        "_rebuild_specs",
        "rebuild_agent_config_reporting",
    ): "spec-kept",
    ("dashboard/handlers/worktree.py", "_run_git", "sandboxed_spawn_argv"): "spawn-fails",
    ("dashboard/handlers_cloud.py", "_probe_signin_on_box", "signin_state"): "operation-fails",
    ("dashboard/handlers_cloud.py", "_teardown_after_delete", "delete_source"): "operation-fails",
    ("dashboard/handlers_cloud.py", "_work", "describe"): "operation-fails",
    ("dashboard/handlers_crew_turn.py", "_read", "checked_json"): "operation-fails",
    ("dashboard/memory_index_install.py", "ensure", "_pip_install"): "spawn-fails",
    (
        "dashboard/server_runtime/config_watch.py",
        "_switch_provider",
        "rebuild_agent_config",
    ): "spec-kept",
    (
        "dashboard/source_providers/runner.py",
        "_run_provider",
        "sandboxed_spawn_argv",
    ): "operation-fails",
    (
        "dashboard/source_providers/runner.py",
        "_run_provider",
        "sandboxed_spawn_argv_async",
    ): "spawn-fails",
    ("dashboard/terminal_commands.py", "_run_probe", "_prepare_probe"): "spawn-fails",
    ("deploy/handlers.py", "_expire_manifest_best_effort", "run_aws"): "operation-fails",
    ("deploy/handlers.py", "_handle_pending_confirm", "_do_deploy"): "operation-fails",
    ("deploy/handlers_sites.py", "_do_deploy", "_write_deploy_manifest"): "operation-fails",
    ("deploy/handlers_sites.py", "_do_deploy", "recall"): "operation-fails",
    ("deploy/handlers_sites.py", "_do_deploy", "run_aws"): "operation-fails",
    ("deploy/handlers_sites.py", "_fetch_one", "list_sites"): "operation-fails",
    ("deploy/pricing.py", "_query_price", "run_aws"): "operation-fails",
    (
        "doctor_checks/install.py",
        "_toolbox_launcher_runs_this_version",
        "sandboxed_spawn_argv",
    ): "spawn-fails",
    ("gateway_cutover/host_tools.py", "run_tool", "sandboxed_spawn_argv_async"): "spawn-fails",
    ("gateway_cutover/target.py", "_listed_worktrees", "_prepare_scan"): "operation-fails",
    ("git_coord.py", "_branch_exists", "_git"): "operation-fails",
    ("git_coord.py", "_branch_history_intact", "_git"): "operation-fails",
    ("git_coord.py", "_leftover_dir_is_ours", "_git"): "operation-fails",
    ("git_coord.py", "finalize", "_git"): "operation-fails",
    ("git_coord.py", "get_state_summary", "_git"): "operation-fails",
    ("git_coord.py", "get_step_diff", "_git"): "operation-fails",
    ("git_coord.py", "reinit_workspace_for_retry", "_git"): "operation-fails",
    ("git_coord.py", "revert_step", "_git"): "operation-fails",
    ("git_coord.py", "workspace_is_valid", "_git"): "operation-fails",
    ("hook_runtime/script_hooks.py", "run_script_hook", "sandboxed_spawn_argv"): "hook-blocks",
    (
        "hook_runtime/script_hooks.py",
        "run_script_hook",
        "sandboxed_spawn_argv_async",
    ): "hook-blocks",
    (
        "instances/diagnostics.py",
        "_probe_remote_dashboard_ssm",
        "_send_over_ssm",
    ): "operation-fails",
    (
        "instances/diagnostics.py",
        "_probe_ssm_managed",
        "managed_node_ping_status",
    ): "operation-fails",
    ("instances/diagnostics.py", "diagnose_instance_ssm", "resolve_ssm_target"): "operation-fails",
    (
        "instances/ssh_tunnel_manager_transport.py",
        "_with_resolved_target",
        "resolve_ssm_target",
    ): "operation-fails",
    ("instances/ssm_token_mint.py", "mint_remote_token_ssm", "_send_over_ssm"): "operation-fails",
    ("instances/ssm_token_mint.py", "run_remote_kirocrew_ssm", "_send_over_ssm"): "operation-fails",
    ("kiro_cli.py", "_sandboxed_probe", "_run_process"): "spawn-fails",
    ("kiro_cli_path_probe.py", "_probe_and_record", "_sandboxed_version"): "spawn-fails",
    ("kiro_prerequisite_agent_specs.py", "_repair_agent_specs", "_rebuild"): "spec-kept",
    ("kiro_prerequisite_process.py", "_run_process", "_prepare_sandboxed_spawn"): "spawn-fails",
    ("knowledge/llm_pool.py", "_do_one", "send"): "operation-fails",
    ("mcp_discovery_probe.py", "probe_server", "sandboxed_spawn_argv"): "operation-fails",
    ("mcp_discovery_probe.py", "probe_server", "sandboxed_spawn_argv_async"): "spawn-fails",
    (
        "mcp_gateway/auto_share.py",
        "refresh_agent_specs",
        "rebuild_agent_config_reporting",
    ): "spec-kept",
    ("mcp_gateway/backend.py", "_sandboxed_backend_argv", "_wrap_under_policy"): "spawn-fails",
    ("mcp_gateway/backend.py", "_sandboxed_backend_argv", "wrap_argv_async"): "spawn-fails",
    ("mcp_gateway/footprint_probe.py", "_probe_on", "sandboxed_spawn_argv"): "spawn-fails",
    ("mcp_gateway/launch_resolve.py", "_refresh_agent_specs", "rebuild_agent_config"): "spec-kept",
    ("mcp_gateway/resolve_once.py", "prefetch", "ensure_resolved"): "operation-fails",
    ("mcp_npm_sign_in.py", "npm_sign_in_hint", "_configured_registry"): "spawn-fails",
    ("messaging/attachments.py", "transcribe_audio_attachments", "transcribe_audio"): "spawn-fails",
    ("publish/personal_drive.py", "_distribution_enabled", "_checked"): "operation-fails",
    ("publish/personal_drive.py", "_live_account", "_checked"): "operation-fails",
    (
        "publish/personal_drive.py",
        "_reassert_bucket_policy",
        "_put_bucket_policy",
    ): "operation-fails",
    ("publish/personal_drive.py", "_sandbox_policy_attached", "_checked"): "operation-fails",
    ("publish/personal_drive.py", "_work", "_checked"): "operation-fails",
    ("publish/personal_drive.py", "_work", "invalidate"): "operation-fails",
    ("publish/personal_drive.py", "push_version", "_work"): "operation-fails",
    (
        "security/paths.py",
        "_configured_kiro_hooks_dir_rows",
        "_configured_kiro_hooks_dir_rows_unbounded",
    ): "edit-refused",
    ("security/paths.py", "_configured_kiro_hooks_dir_rows", "read_bounded"): "edit-refused",
    ("security/ssh_config_route.py", "_run_sandboxed", "sandboxed_spawn_argv"): "spawn-fails",
    (
        "slack/code_channels/workspace/git_ops.py",
        "run_git_capped",
        "sandboxed_spawn_argv",
    ): "spawn-fails",
    ("slack/events_voice.py", "_transcribe_files", "transcribe_audio"): "spawn-fails",
    (
        "slack/gateway_runtime/cron_exec.py",
        "_cron_run_script",
        "run_script_sandboxed",
    ): "spawn-fails",
    ("slack/gateway_runtime/install_repair.py", "_repair", "_check_console_script"): "spawn-fails",
    (
        "slack/gateway_runtime/mcp_broker.py",
        "_lift_newly_routed",
        "rebuild_agent_config",
    ): "spec-kept",
    (
        "slack/gateway_runtime/process_entry.py",
        "_run_agent_scratch_sweep",
        "retry_held_conductor_specs",
    ): "spec-kept",
    (
        "slack/gateway_runtime/service_boot.py",
        "_init_services",
        "rebuild_agent_config",
    ): "spec-kept",
    (
        "slack/gateway_runtime/service_boot.py",
        "_watch_profile_projection",
        "reproject_for_profile_change",
    ): "spec-kept",
    ("slack/gateway_runtime/service_boot.py", "run", "reproject_for_ceiling_change"): "spec-kept",
    ("stt/codex_rpc.py", "start", "sandboxed_spawn_argv_async"): "spawn-fails",
    ("stt/engine.py", "decode", "_decode_handed_over"): "operation-fails",
    ("task_executor.py", "execute_single_task", "commit_step"): "operation-fails",
    ("taskrunner.py", "_execute", "_ensure_resumable_workspace"): "spawn-fails",
    ("taskrunner.py", "_execute", "_execute_tasks"): "spawn-fails",
    ("taskrunner.py", "_execute", "init_workspace"): "spawn-fails",
    ("taskrunner.py", "_retry", "_ensure_resumable_workspace"): "spawn-fails",
    ("taskrunner.py", "_retry", "_execute_tasks"): "spawn-fails",
    ("taskrunner_parts/run_lifecycle.py", "run", "_execute_tasks"): "spawn-fails",
    ("taskrunner_parts/run_lifecycle.py", "run", "init_workspace"): "spawn-fails",
    ("voice_reply.py", "_run_tts_subprocess", "sandboxed_spawn_argv_async"): "spawn-fails",
    ("voice_reply.py", "_synthesize_polly", "wrap_argv"): "operation-fails",
    ("voice_reply.py", "_synthesize_polly", "wrap_argv_async"): "operation-fails",
    ("weixin/transport.py", "_poll_forever", "receive"): "operation-fails",
    ("weixin/transport.py", "send_document", "send_message"): "operation-fails",
    ("weixin/turn_renderer.py", "_send_images", "_send"): "operation-fails",
    ("weixin/turn_renderer.py", "_typing_signal", "_account_id"): "operation-fails",
    ("weixin/turn_renderer.py", "close", "on_done"): "operation-fails",
    ("weixin/turn_renderer.py", "on_done", "_send"): "operation-fails",
}

#: ``(module, function)`` of every handler naming a hooks refusal class; each one keeps
#: its meaning (it refuses, keeps a fence, or passes the refusal on).
CLASS_HANDLERS = {
    ("agent_materialization/fork_refresh.py", "_refresh_forked_templates_locked"),
    ("agent_sdk/spec_hooks.py", "_user_hooks_dir"),
    ("agent_sdk/spec_hooks.py", "turn_spec_hooks"),
    ("dashboard/chat_turn/turn_spec_hooks.py", "_prepare_spec_hooks"),
    ("sandbox_seals.py", "_materialize_kiro_hooks_dirs"),
    ("security/paths.py", "_configured_kiro_hooks_dir_rows"),
}

_SRC = "src/kiro_crew/"
_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
_NOT_ROOT = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes"
)


@pytest.mark.xdist_group(name="tree_scan_kiro_hooks_refusal_callers")
def test_every_handler_a_hooks_refusal_reaches_is_on_the_table() -> None:
    scan = repository_scan()
    found = {
        (site.path.removeprefix(_SRC), site.function, site.callee) for site in scan.catching_sites()
    }
    assert found - set(CALLERS) == set(), "add each new handler to CALLERS with its kind"
    assert set(CALLERS) - found == set(), "remove each row whose handler is gone"
    assert set(CALLERS.values()) <= set(KINDS)
    handlers = {(path.removeprefix(_SRC), function) for path, function in scan.class_handlers()}
    assert handlers == CLASS_HANDLERS


def test_the_scan_helper_keeps_no_scan_for_the_rest_of_the_worker() -> None:
    """``release_tree_scan_memos`` empties only the caches a ``tree_scan`` group's own test
    module defines. A cache in the helper module outlives the group and holds the whole
    parsed ``src`` for every later test on the worker."""
    import kiro_hooks_refusal_scan

    cached = [
        name
        for name, value in vars(kiro_hooks_refusal_scan).items()
        if isinstance(value, functools._lru_cache_wrapper)
    ]
    assert cached == [], f"module-level caches in kiro_hooks_refusal_scan: {cached}"


#: A small tree with a hooks reader, a spawn that reaches it, and one catcher per call
#: shape the scan must see. ``other.run_aws`` shares a name with the raising
#: ``engine.run_aws`` and raises nothing, so catching it is no site.
_SHAPE_TREE = {
    "pkg/__init__.py": "",
    "pkg/kiro_hooks_dir.py": (
        "class HooksDirUnreadable(Exception):\n"
        "    pass\n\n\n"
        "def user_hook_files():\n"
        "    raise HooksDirUnreadable('/home/x/my')\n"
    ),
    "pkg/sandbox.py": (
        "from pkg.kiro_hooks_dir import user_hook_files\n\n\n"
        "def wrap_argv(argv):\n"
        "    user_hook_files()\n"
        "    return argv\n\n\n"
        "def sandboxed_spawn_argv(argv):\n"
        "    return wrap_argv(argv)\n"
    ),
    "pkg/engine.py": (
        "from pkg.sandbox import wrap_argv\n\n\n"
        "def run_aws(args):\n"
        "    return wrap_argv(args)\n"
    ),
    "pkg/other.py": "def run_aws(args):\n    return []\n",
    "pkg/git_config_hooks.py": (
        "def config_hook_disable_args_sandboxed(base, *, spawn_argv):\n"
        "    return spawn_argv([base])\n"
    ),
    "pkg/shapes.py": (
        "import asyncio\n"
        "import contextlib\n"
        "import functools\n"
        "from contextlib import suppress as quiet\n\n"
        "from pkg import engine, other\n"
        "from pkg.git_config_hooks import config_hook_disable_args_sandboxed\n"
        "from pkg.kiro_hooks_dir import user_hook_files\n"
        "from pkg.sandbox import sandboxed_spawn_argv, wrap_argv\n\n\n"
        "def s1_direct():\n"
        "    try:\n"
        "        return wrap_argv(['true'])\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "def s2_suppress():\n"
        "    with contextlib.suppress(Exception):\n"
        "        wrap_argv(['true'])\n\n\n"
        "def s3_duplicate_name():\n"
        "    try:\n"
        "        return engine.run_aws(['sts'])\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "def s4_partial():\n"
        "    try:\n"
        "        return functools.partial(sandboxed_spawn_argv, ['true'])()\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "def s5_reader():\n"
        "    try:\n"
        "        return list(user_hook_files())\n"
        "    except Exception:\n"
        "        return []\n\n\n"
        "def s6_keyword(base):\n"
        "    try:\n"
        "        return config_hook_disable_args_sandboxed(base, spawn_argv=sandboxed_spawn_argv)\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "def s7_reader_suppressed():\n"
        "    hooks = []\n"
        "    with contextlib.suppress(Exception):\n"
        "        hooks = list(user_hook_files())\n"
        "    return hooks\n\n\n"
        "def run_aws(args):\n"
        "    return list(user_hook_files())\n\n\n"
        "def s8_reused_name():\n"
        "    try:\n"
        "        return run_aws([])\n"
        "    except Exception:\n"
        "        return []\n\n\n"
        "def s9_conditional(flag):\n"
        "    try:\n"
        "        return functools.partial(wrap_argv if flag else list, ['true'])()\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "def s10_submit_read(pool):\n"
        "    future = pool.submit(wrap_argv, ['true'])\n"
        "    try:\n"
        "        return future.result()\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "async def _install():\n"
        "    return wrap_argv(['true'])\n\n\n"
        "async def s11_task_await():\n"
        "    task = asyncio.create_task(_install())\n"
        "    try:\n"
        "        return await task\n"
        "    except Exception:\n"
        "        return None\n\n\n"
        "def s12_suppress_alias():\n"
        "    with quiet(Exception):\n"
        "        wrap_argv(['true'])\n\n\n"
        "_ERRORS = (OSError, Exception)\n\n\n"
        "def s13_tuple_of_classes():\n"
        "    try:\n"
        "        return wrap_argv(['true'])\n"
        "    except _ERRORS:\n"
        "        return None\n\n\n"
        "class Reader:\n"
        "    def user_hook_files(self):\n"
        "        return []\n\n\n"
        "def s14_imported_beside_a_method():\n"
        "    try:\n"
        "        return list(user_hook_files())\n"
        "    except Exception:\n"
        "        return []\n\n\n"
        "def not_a_site_same_name_elsewhere():\n"
        "    try:\n"
        "        return other.run_aws(['sts'])\n"
        "    except Exception:\n"
        "        return None\n"
    ),
}

CALL_SHAPES = {
    "s1_direct": "wrap_argv",
    "s2_suppress": "wrap_argv",
    "s3_duplicate_name": "run_aws",
    "s4_partial": "sandboxed_spawn_argv",
    "s5_reader": "user_hook_files",
    "s6_keyword": "sandboxed_spawn_argv",
    "s7_reader_suppressed": "user_hook_files",
    "s8_reused_name": "run_aws",
    "s9_conditional": "wrap_argv",
    "s10_submit_read": "wrap_argv",
    "s11_task_await": "_install",
    "s12_suppress_alias": "wrap_argv",
    "s13_tuple_of_classes": "wrap_argv",
    "s14_imported_beside_a_method": "user_hook_files",
}


@pytest.fixture(scope="module")
def shape_sites(tmp_path_factory: pytest.TempPathFactory) -> set[tuple[str, str]]:
    from kiro_hooks_refusal_scan import Scan

    root = tmp_path_factory.mktemp("shapes")
    for name, text in _SHAPE_TREE.items():
        (root / "src" / name).parent.mkdir(parents=True, exist_ok=True)
        (root / "src" / name).write_text(text, encoding="utf-8")
    return {
        (site.function, site.callee)
        for site in Scan(root).catching_sites()
        if site.path == "src/pkg/shapes.py"
    }


@pytest.mark.parametrize("function", list(CALL_SHAPES))
def test_the_scan_finds_a_catcher_of_every_call_shape(
    shape_sites: set[tuple[str, str]], function: str
) -> None:
    assert (function, CALL_SHAPES[function]) in shape_sites


def test_the_scan_keeps_two_functions_of_one_name_apart(
    shape_sites: set[tuple[str, str]],
) -> None:
    assert {function for function, _callee in shape_sites} == set(CALL_SHAPES)


@contextmanager
def _deny_hook_layout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    from kiro_crew.config import config_path

    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "hooks").mkdir(parents=True)
    configured = home / "my" / "hooks"
    configured.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"agent": {"kiro_hooks_dir": "~/my/hooks"}}), encoding="utf-8")
    try:
        yield home
    finally:
        (home / "my").chmod(0o700)


def _run_the_real_spawn_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the hook's spawn with every pre-spawn pass of the real launcher, unlaunched.

    This host cannot build a nested user namespace, so the launch itself cannot run: the
    command runs unwrapped, as a launch that started would run it.
    """
    from kiro_crew import sandbox

    async def spawn(argv, env=None, _prepare=None, **kwargs):  # type: ignore[no-untyped-def]
        sandbox.namespace_argv(list(argv), "standard")
        return list(argv), env, None

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", spawn)


def _gate(turn: object) -> str | None:
    from kiro_crew.hook_runtime.hook_dispatch import permission_pre_tool_block
    from kiro_crew.hook_runtime.script_hooks import ScriptHookStore

    return asyncio.run(
        permission_pre_tool_block(
            ScriptHookStore(load=False),
            turn.hooks,  # type: ignore[attr-defined]
            turn.cwd,  # type: ignore[attr-defined]
            "Editing",
            raw_tool_params={"path": "x"},
        )
    )


@_POSIX
@_NOT_ROOT
@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.parametrize("source", ["user-file", "agent-spec"])
def test_a_deny_hook_still_blocks_after_a_mode_change_mid_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str
) -> None:
    import kiro_crew.config.paths as paths_mod
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    with _deny_hook_layout(monkeypatch, tmp_path) as home:
        agents = tmp_path / "agents"
        agents.mkdir()
        spec: dict[str, object] = {"name": "a1", "prompt": "p"}
        if source == "agent-spec":
            spec["hooks"] = {"preToolUse": [{"command": "echo spec-says-no >&2; exit 2"}]}
        else:
            deny = {
                "name": "deny",
                "trigger": "PreToolUse",
                "action": {"type": "command", "command": "echo person-says-no >&2; exit 2"},
            }
            (home / "my" / "hooks" / "gate.json").write_text(
                json.dumps({"version": "v1", "hooks": [deny]}), encoding="utf-8"
            )
        (agents / "a1.json").write_text(json.dumps(spec), encoding="utf-8")
        monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
        _run_the_real_spawn_checks(monkeypatch)
        kas = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), cwd="")
        spec_hooks._user_file_cache.clear()
        turn = asyncio.run(spec_hooks.turn_spec_hooks(kas, "a1"))
        assert not turn.unreadable and turn.hooks
        assert _gate(turn) is not None  # the control: the deny hook blocks

        # The agent's one shell call, after its turn loaded the hooks.
        (home / "my").chmod(0)
        try:
            assert _gate(turn) is not None
        finally:
            (home / "my").chmod(0o700)


def test_a_refused_spawn_raises_out_of_every_spawn_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import sandbox

    def refuse(**_: object) -> object:
        raise sandbox.SandboxHooksDirUnreadable("/home/x/my")

    monkeypatch.setattr(sandbox, "_materialize_kiro_hooks_dirs", refuse)
    with pytest.raises(sandbox.SandboxHooksDirUnreadable):
        sandbox.namespace_argv(["true"], "standard")


def test_a_hook_whose_spawn_is_refused_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import sandbox
    from kiro_crew.hook_runtime import script_hooks
    from kiro_crew.hooks import ScriptHook

    async def refuse(*_: object, **__: object) -> object:
        raise sandbox.SandboxHooksDirUnreadable("/home/x/my")

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", refuse)
    hook = ScriptHook(name="gate", event="PreToolUse", command="exit 0", spec_origin="user")
    result = asyncio.run(script_hooks.run_script_hook(hook, "", {"session_key": ""}))
    result.from_spec = True
    assert (result.exit_code, result.refused, result.pre_tool_blocks) == (2, True, True)
    assert hook.last_status == "blocked"


@contextmanager
def _fork_env(tmp_path: Path, home: Path) -> Iterator[Path]:
    cfg_dir = _bundled_defaults(tmp_path)
    kiro_dir = tmp_path / "kiro_agents"
    kiro_dir.mkdir(exist_ok=True)
    explicit = home / "bin" / "explicit-guard.sh"
    explicit.parent.mkdir(parents=True)
    explicit.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    explicit.chmod(0o700)
    mc_config = tmp_path / "mc_config.json"
    mc_config.write_text(
        json.dumps(
            {
                "agent": {
                    "kiro_hooks_dir": "~/my/hooks",
                    "kiro_hooks": {"preToolUse": [{"command": str(explicit)}]},
                }
            }
        ),
        encoding="utf-8",
    )
    patches = [
        patch.multiple(
            "kiro_crew.agent",
            KIRO_AGENTS_DIR=kiro_dir,
            _BUNDLED_CFG_DIR=cfg_dir,
            _KIROCREW_BIN="/usr/bin/kirocrew",
            _MANAGED_MCP_SERVERS=_DEFAULT_MANAGED_MCPS,
            _KIRO_MCP_JSON=tmp_path / "fake_kiro_mcp.json",
            _CC_MCP_JSON=tmp_path / "fake_cc_mcp.json",
            _DEFAULT_KIRO_HOOKS_DIR=home / ".kiro" / "hooks",
        ),
        patch("kiro_crew.agent._user_dir", lambda: tmp_path / "kirocrew_home"),
        patch("kiro_crew.agent._prompt_path", return_value=cfg_dir / "prompt.md"),
        patch("kiro_crew.agent._shipped_defaults", return_value=cfg_dir / "defaults.json"),
        patch("kiro_crew.agent._project_dir", return_value=None),
        patch("kiro_crew.agent._aim_skill_paths", return_value=[]),
        patch("kiro_crew.agent.shutil.which", side_effect=lambda c, **kw: c),
        patch("kiro_crew.agent._mc_config_path", return_value=mc_config),
    ]
    with ExitStack() as stack:
        for each in patches:
            stack.enter_context(each)
        yield kiro_dir


@_POSIX
@_NOT_ROOT
@pytest.mark.parametrize("toggled", [False, True], ids=["control", "folder-unsearchable"])
def test_a_fork_refresh_under_a_refusal_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, toggled: bool
) -> None:
    from kiro_crew import agent_state
    from kiro_crew.agent_materialization import fork_refresh
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "hooks").mkdir(parents=True)
    script = home / "my" / "hooks" / "gate.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n# event: preToolUse\nexit 2\n", encoding="utf-8")
    script.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    with _fork_env(tmp_path, home) as kiro_dir:
        spec = kiro_dir / "my-crew.json"
        spec.write_text(
            json.dumps({"name": "my-crew", "prompt": "p", "mcpServers": {}, "hooks": {}}),
            encoding="utf-8",
        )
        before = spec.read_bytes()
        agent_state.set_fork_info("my-crew", forked_from="kirocrew", private_to="my-crew")
        cfg = KiroCrewConfig()
        cfg.agents = {"my-crew": KiroCrewAgentConfig(kiro_agent="my-crew")}
        cfg.save()
        if toggled:
            (home / "my").chmod(0)
        try:
            agent_mod._refresh_forked_templates(gated_off=frozenset())
        finally:
            (home / "my").chmod(0o700)
        failed = set(fork_refresh._fork_refresh_failed)
    if toggled:
        assert "my-crew" in failed
        assert spec.read_bytes() == before
    else:
        assert "my-crew" not in failed
        assert str(script) in spec.read_text(encoding="utf-8")


def test_a_narrow_handler_lets_the_hooks_refusal_through() -> None:
    from kiro_crew.kiro_hooks_dir import HooksDirStalled, HooksDirUnreadable

    # ``spec_upgrades._load_existing_config`` catches these three and rebuilds from the
    # defaults; the hooks refusal is none of them, so it reaches the spec writer's caller.
    for refusal in (HooksDirUnreadable("/x"), HooksDirStalled()):
        assert not isinstance(refusal, (AttributeError, TypeError, RuntimeError))


@pytest.mark.parametrize("backend", ["goose", "opencode"])
def test_a_harness_that_merges_no_user_hook_files_never_waits_on_the_hooks_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, backend: str
) -> None:
    """Every hooks-folder read slot held by a wedged read leaves such a harness's turn gated as usual."""
    import threading

    import kiro_crew.config.paths as paths_mod
    from kiro_crew import kiro_hooks_dir
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    capabilities = capabilities_for(backend)
    assert capabilities.crew_fires_spec_hooks and not capabilities.crew_merges_user_hook_files
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "a1.json").write_text(json.dumps({"name": "a1", "prompt": "p"}), encoding="utf-8")
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *a, **k: None)
    monkeypatch.setattr(kiro_hooks_dir, "READ_BUDGET_SECS", 0.05)  # flake-ok: slots held
    client = SimpleNamespace(capabilities=capabilities, cwd="")
    released = threading.Event()
    started = threading.Semaphore(0)

    def held() -> None:
        started.release()
        released.wait(FALLBACK_TIMEOUT_SECS)

    try:
        for _ in range(kiro_hooks_dir._READ_WORKERS):
            with pytest.raises(kiro_hooks_dir.HooksDirStalled):
                kiro_hooks_dir.read_bounded(held)
        for _ in range(kiro_hooks_dir._READ_WORKERS):
            assert started.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        assert asyncio.run(spec_hooks.turn_spec_hooks(client, "a1")).unreadable is False
        _hooks, unreadable, _cwd = asyncio.run(
            chat_runner._prepare_spec_hooks(
                SimpleNamespace(), SimpleNamespace(), client, "a1", is_new=False
            )
        )
        assert unreadable is False
    finally:
        released.set()
        taken = []
        for _ in range(kiro_hooks_dir._READ_WORKERS):
            assert kiro_hooks_dir._read_slots.acquire(timeout=FALLBACK_TIMEOUT_SECS)
            taken.append(None)
        for _ in taken:
            kiro_hooks_dir._read_slots.release()
