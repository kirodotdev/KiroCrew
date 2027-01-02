"""Data for the Runtime Fabric switch guards (``scripts/rf_switch_guards.py``).

This module IS the seam table. Each lane adds its seams, its new ``_fabric`` modules
and its Guard 3 reasons here, from its hand-over note; nothing else holds a copy. Its
main-side values are main's at ``MAIN_BASE``.
"""

from __future__ import annotations

from pathlib import Path

#: Main's commit: Guard 3 runs main's version of each test file from here, and the
#: ``--against-base`` start of Guard 2 compares with main's ``sys.modules``.
MAIN_BASE = "82d0a0a4c472"

#: True while the lanes are still reworking: the whole-tree guard tests are expected
#: red and are marked xfail. The final L10 sets it False, and they must pass.
DRAFT_RED = False

#: Modules with no main code in them: nothing on main's path may load them off.
#: Any module whose last name part ends in ``_fabric`` (seam pattern d) counts too.
FABRIC_ONLY: dict[str, str] = {
    "kiro_crew.acp.child_spawn_record": "L3",
    "kiro_crew.acp.engine_native_leave": "L5b-1",
    "kiro_crew.acp.joined_session_folder": "L6b",
    "kiro_crew.acp.kas_app_loader": "L5b-1",
    "kiro_crew.acp.kas_engine_native": "L5b-1",
    "kiro_crew.agent_sdk.kas_engine_native": "L5b-1",
    "kiro_crew.acp.kas_mcp_lazy_launch": "L5b-1",
    "kiro_crew.acp.kas_mcp_list_ask": "L5b-1",
    "kiro_crew.acp.kas_mcp_session_scope": "L5b-1",
    "kiro_crew.acp.person_background": "L6b",
    "kiro_crew.acp.turn_park": "L6b",
    "kiro_crew.agent_budget": "L0",
    "kiro_crew.agent_budget_price": "L3",
    "kiro_crew.agent_budget_records": "L0",
    "kiro_crew.agent_sdk.kas_mcp_sessions": "L5b-1",
    "kiro_crew.agent_sdk.person_background": "L6b",
    "kiro_crew.automated_mcp_scope": "L5b-2",
    "kiro_crew.budget_report": "L3",
    "kiro_crew.call_origin": "L3",
    "kiro_crew.cpu_lane": "L3",
    "kiro_crew.crew_log.slot_index_file": "L7a",
    "kiro_crew.dashboard.continue_mcp_grant": "L5b-2",
    "kiro_crew.dashboard.handlers.agent_ask_watch": "L9",
    "kiro_crew.dashboard.handlers.work_grant_mcp": "L5b-2",
    "kiro_crew.dashboard.quiet_workers": "L7b",
    "kiro_crew.fabric_engine_capacity": "L3",
    "kiro_crew.fabric_worker_mcp_servers": "L5b-2",
    "kiro_crew.dashboard.setup_failure_report": "L8b",
    "kiro_crew.dashboard.spawn_mcp_scope": "L5b-2",
    "kiro_crew.dashboard.transient_resume": "L8a",
    "kiro_crew.dashboard.work_dispatch_batch": "L8a",
    "kiro_crew.dashboard.worker_orphans": "L8a",
    "kiro_crew.dashboard.worker_recovery": "L8a",
    "kiro_crew.dashboard.ws_quiet_scope": "L9",
    "kiro_crew.eventlog.activity_index": "L7a",
    "kiro_crew.kas_mcp_lazy": "L5b-1",
    "kiro_crew.kas_mcp_lazy_records": "L5b-1",
    "kiro_crew.kas_mcp_lazy_windows_job": "L5b-1",
    "kiro_crew.learned_throttle_cap": "L3",
    "kiro_crew.limits_off": "L0",
    "kiro_crew.fabric_person_background_turns": "L6b",
    "kiro_crew.mcp_ask_watch": "L5b-2",
    "kiro_crew.mcp_gateway.crew_placement": "L5a",
    "kiro_crew.mcp_gateway.http_front": "L5a",
    "kiro_crew.mcp_gateway.http_front_accept": "L5a",
    "kiro_crew.mcp_gateway.http_front_budget": "L5a",
    "kiro_crew.mcp_gateway.http_front_carry": "L5a",
    "kiro_crew.mcp_gateway.http_front_events": "L5a",
    "kiro_crew.mcp_gateway.http_front_handshakes": "L5a",
    "kiro_crew.mcp_gateway.http_front_probes": "L5a",
    "kiro_crew.mcp_gateway.http_front_stop": "L5a",
    "kiro_crew.mcp_gateway.http_front_stream": "L5a",
    "kiro_crew.mcp_gateway.http_listener": "L5a",
    "kiro_crew.mcp_gateway.http_per_chat": "L5a",
    "kiro_crew.mcp_gateway.http_rule": "L5a",
    "kiro_crew.mcp_gateway.http_session": "L5a",
    "kiro_crew.mcp_gateway.live_bound": "L5a",
    "kiro_crew.mcp_gateway.per_chat_copy": "L5a",
    "kiro_crew.mcp_gateway.per_chat_record": "L5a",
    "kiro_crew.mcp_grant_record": "L5b-2",
    "kiro_crew.mcp_shared_dispatch_queue": "L5a",
    "kiro_crew.mcp_work_eval": "L8a",
    "kiro_crew.mcp_work_grant_mcp": "L5b-2",
    "kiro_crew.platform_compat_fdwait": "L5a",
    "kiro_crew.platform_compat_stopped": "L5a",
    "kiro_crew.platform_compat_tree_end": "L6b",
    "kiro_crew.proc_walk_shared": "L7b",
    "kiro_crew.runtime_spare": "L6b",
    "kiro_crew.runtime_spread": "L6b",
    "kiro_crew.session_hibernate": "L7b",
    "kiro_crew.start_pause": "L3",
    "kiro_crew.subagent_manager.admission.start_backend": "L4",
    "kiro_crew.subagent_manager.turn_off_cap": "L4",
    "kiro_crew.turn_class": "L3",
    "kiro_crew.turn_timing_probe": "L9",
    "kiro_crew.work_board_summary": "L8a",
    "kiro_crew.worker_mcp_selection": "L5b-2",
}

#: Fabric-only data files (not modules: no import guard sees them). Only on-only code
#: may read them; Guard 2 cannot check that, the owning lane's seam test does.
FABRIC_ONLY_DATA: dict[str, str] = {
    "src/kiro_crew/cli.py": "L1",
    "src/kiro_crew/cli_config.py": "L1",
    "src/kiro_crew/config/resolution.py": "L1",
    "src/kiro_crew/config/schema.py": "L1",
    "src/kiro_crew/crewmate_prompts_fabric.json": "L2",
    "src/kiro_crew/dashboard/handlers/agents.py": "L1",
    "src/kiro_crew/dashboard/config_all_settings.py": "L1",
    "src/kiro_crew/dashboard/handlers/fabric_work_ledger_conductor.py": "L8a",
    "src/kiro_crew/dashboard/handlers/fabric_work_ledger_grant.py": "L8a",
    "src/kiro_crew/dashboard/handlers/fabric_work_ledger_read.py": "L8a",
    "src/kiro_crew/data/mcp_tool_titles_fabric.json": "L2",
}

#: Fabric-only modules a lane creates under another name than ``*_fabric`` (A8).
FABRIC_ONLY_PLANNED: dict[str, str] = {
    # L6a-2 renamed acp/liveness_owner.py; the prefix rule finds the other eight.
    "kiro_crew.acp.fabric_liveness_owner": "L6a",
    "kiro_crew.dashboard.handlers.fabric_work_ledger_conductor": "L8a",
    "kiro_crew.dashboard.handlers.fabric_work_ledger_grant": "L8a",
    "kiro_crew.dashboard.handlers.fabric_work_ledger_read": "L8a",
    "kiro_crew.fabric_texts_on": "L2",
    "kiro_crew.fabric_fields_on": "L2",
}

#: Added modules that hold main's code moved verbatim: not fabric-only.
BYTE_MOVE: dict[str, str] = {
    "kiro_crew.acp.session_handle_mcp_queue_wait": "L5a",
    "kiro_crew.context_assembly.turn_message_rails": "L9",
    "kiro_crew.acp.harness.kas_projection": "L1",
    "kiro_crew.acp.session_late_probe": "L6b",
    "kiro_crew.acp.session_mode_refusal": "L6b",
    "kiro_crew.acp.session_provider_lifecycle": "L6b",
    "kiro_crew.acp.session_provider_mcp_hooks": "L6b",
    "kiro_crew.acp.session_provider_models": "L6b",
    "kiro_crew.acp.session_provider_stream": "L6b",
    "kiro_crew.acp.session_start_withheld": "L6b",
    "kiro_crew.channel_containment": "L5b-2",
    "kiro_crew.acp.launch_readback": "L3",
    "kiro_crew.config.sections_agent_permissions": "L1",
    "kiro_crew.crew_log.session_tree_cycles": "L8b",
    "kiro_crew.dashboard.chat_api.slot_ownership": "L9",
    "kiro_crew.dashboard.chat_fork_withdraw": "L8b",
    "kiro_crew.dashboard.chat_turn.overflow": "L9",
    "kiro_crew.dashboard.chat_turn.prompt_mentions": "L9",
    "kiro_crew.dashboard.chat_turn.turn_channel_pin": "L9",
    "kiro_crew.dashboard.handlers.taskrunner_run_names": "L4",
    "kiro_crew.dashboard.handlers.work_ledger_bind_checks": "L8a",
    "kiro_crew.dashboard.handlers.work_ledger_store_route": "L8a",
    "kiro_crew.dashboard.session_control_parts.spawn_edge": "L8b",
    "kiro_crew.dashboard.state_parts.slots_patch": "L9",
    "kiro_crew.executor_timeouts": "L3",
    "kiro_crew.mcp_gateway.daemon.telemetry": "L5a",
    "kiro_crew.mcp_gateway.manager_http_regrant": "L5a",
    "kiro_crew.mcp_shared_dispatch_requests": "L5a",
    "kiro_crew.mcp_shared_dispatch_wake": "L5a",
    "kiro_crew.runtime_ownership_leases": "L6b",
    "kiro_crew.sandbox_slice_reclaim": "L3",
    "kiro_crew.session_cleanup_idle": "L7b",
    "kiro_crew.session_cleanup_reconcile": "L7b",
    "kiro_crew.session_cleanup_sweeps": "L7b",
    "kiro_crew.subagent_manager.admission.gate_memory_read": "L4",
    "kiro_crew.workflows.runner_errors": "L4",
}

#: Added modules that answer main's value off and hold no fabric state (none now: the
#: three it held load only on, rf/rw-gw-mem2).
SEAM_STUBS: dict[str, str] = {}

#: Guard 2, the ONE allowlist: modules a switch-off start may load that main's own
#: start does not. Everything else new in ``sys.modules`` off is a red.
#: Main modules a real switch-off gateway boot loads that main's boot does not
#: (``int-3-check.md`` S1), each with the line that loads it. None is fabric-only, and
#: no import at module scope loads any of them, in this tree or in main's.
OFF_BOOT_EXCEPTIONS: dict[str, str] = {
    "kiro_crew.dashboard.stop_report_hold": (
        "imported only inside main's own functions (chat_turn/queue_cycle.py:115, :246, :363,"
        " and 14 more files, the same files as on main)"
    ),
    "kiro_crew.memory_self_repair": (
        "imported only inside main's own functions (memory_lifecycle.py:467,"
        " vector_memory_inventory.py:182)"
    ),
    "kiro_crew.notifications.web_push": (
        "imported only inside main's own functions (dashboard_services.py:941, :976)"
    ),
}

OFF_LOAD_ALLOWED: frozenset[str] = frozenset(
    {"kiro_crew.edition_locks", "kiro_crew.config.live"}
    | set(SEAM_STUBS)
    | set(BYTE_MOVE)
    | set(OFF_BOOT_EXCEPTIONS)
)

#: Guard 1, the seam table: (module, function) pairs that may read the switch.
#: ``function`` is the dotted qualified name (``Class.method``); lanes add theirs (pattern h).
#: Guard 1: functions that ``return runtime_fabric_on()``, by name -> home module. A call
#: to one is a switch read at its caller, which must then be on ``SWITCH_SEAMS``.
SWITCH_PROXIES: dict[str, str] = {
    "_fabric_on": "kiro_crew.crew_log.session_tree_projection_seed",
    # Off False; on, ``limits_off``'s answer: main's code asks it for every limit.
    "limit_lifted": "kiro_crew.edition_locks",
}

#: Functions whose returned value is the switch AND something (``and``/``or``/``not``/
#: ``bool()``), or a method proxy: Guard 1 reads none by name, so every main-module caller is
#: a row (``test_every_caller_of_a_switch_valued_function_is_pinned``).
SWITCH_VALUE_PROXIES: frozenset[tuple[str, str]] = frozenset(
    {
        ("kiro_crew.spec_env_launch_hints", "launch_hint"),
        ("kiro_crew.fabric_fields", "tool_off"),
        # Fabric modules: their callers are fabric modules.
        ("kiro_crew.agent_budget", "AgentBudget.enabled"),
        ("kiro_crew.worker_mcp_selection", "takes_default"),
        ("kiro_crew.worker_mcp_selection", "bare_of"),
        # Seams that return ``x if runtime_fabric_on() else y`` (main's value off).
        ("kiro_crew.acp.chat_runtime_sharing_fabric", "_chat_floor"),
        ("kiro_crew.acp.kas_engine_subagents", "engine_subagents_on"),
        ("kiro_crew.acp.kas_subagent_sharing", "parent_places_capped"),
        ("kiro_crew.dashboard.deferred_approvals", "stop_holds"),
        ("kiro_crew.dashboard.listen_backlog", "dashboard_listen_backlog"),
        ("kiro_crew.executors", "_embed_workers"),
        ("kiro_crew.llm_helpers_parts.backend_errors", "wide_fanout_transient_retries"),
        ("kiro_crew.mcp_gateway.shutdown_budget", "copy_scope_stops_secs"),
        ("kiro_crew.metrics.chat_runtime_share", "tenants_bucket"),
        ("kiro_crew.session_lifecycle_parts.turn_stop", "_shared_child_tokens"),
        ("kiro_crew.validation_parts.input_bounds", "max_broadcast_targets"),
        ("kiro_crew.work_ledger_records", "max_goal_concurrency_cap"),
        ("kiro_crew.work_ledger_records", "max_items_per_conductor"),
        ("kiro_crew.work_vocab", "work_stored_item_limit"),
        ("kiro_crew.worker_mcp_selection", "guard_scope"),
    }
)

SWITCH_SEAMS: frozenset[tuple[str, str]] = frozenset(
    {
        # Seams of the three fabric modules (listen_backlog, fabric_fields, fabric_texts):
        # each answers main's value off, and nothing imports them off (Guard 2 (i)).
        ("kiro_crew.dashboard.listen_backlog", "dashboard_listen_backlog"),
        ("kiro_crew.fabric_fields", "narrowed"),
        ("kiro_crew.fabric_fields", "tool_off"),
        # The driver's re-send relay: None off, so TurnDriver._drive iterates main's events.
        ("kiro_crew.messaging.dispatch_recovery", "resent"),
        # Off sites that load no fabric module (rf/rw-gw-mem2): each reads the switch and
        # runs main's line off.
        ("kiro_crew.acp.kas_agents", "to_client_custom_agent"),
        ("kiro_crew.agent_materialization.conductor_agents", "_conductor_shipped_grants"),
        ("kiro_crew.agent_materialization.conductor_agents", "_conductor_spec"),
        ("kiro_crew.agent_materialization.service_agents", "_mount_team_lead_dispatch"),
        ("kiro_crew.agent_materialization.service_agents", "_install_team_lead_agent"),
        ("kiro_crew.agent_materialization.worker_agent", "worker_prompt"),
        ("kiro_crew.context_assembly.member", "ledger_rules_block"),
        ("kiro_crew.crewmate_prompts", "text"),
        ("kiro_crew.dashboard.agent_ipc", "fabric_backlog"),
        ("kiro_crew.ledger_wake", "wake_turn_text"),
        ("kiro_crew.mate_worker_conducts", "conducting_worker_kit"),
        ("kiro_crew.mcp_tools.table", "ToolTable.validate"),
        ("kiro_crew.fabric_texts", "sections"),
        ("kiro_crew.fabric_texts", "text"),
        # Base reads no lane owns.
        ("kiro_crew.validation_parts.input_bounds", "max_broadcast_targets"),
        # A shared goose session's state: off, main's marker.
        ("kiro_crew.acp.harness.goose", "GooseHarness.prepare_session"),
        ("kiro_crew.acp.harness.goose", "GooseHarness.resolve_spawn"),
        # The dsh release a shared process runs, kept for its floor: off, not kept.
        ("kiro_crew.acp.harness.deepseek", "DeepseekHarness.resolve_spawn"),
        # A codex session's MCP launches made its own: off, the array as main sends it.
        ("kiro_crew.acp.harness.codex", "CodexHarness.session_request"),
        # A server the gateway serves, judged by its declared entry: off, as main records it.
        ("kiro_crew.acp.harness.base", "HarnessAdapter.note_mcp_servers"),
        # L1, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.acp.harness.kas", "KasHarness.session_extras"),
        ("kiro_crew.acp.harness.kas_projection", "project"),
        ("kiro_crew.acp.harness.kas_spec_projection", "resolve_projected_spec"),
        ("kiro_crew.cli", "main"),
        ("kiro_crew.config.integration_sections", "_resolve_stub_base"),
        ("kiro_crew.config.live", "adopted"),
        ("kiro_crew.config.loader_builders", "_agent_section_fields"),
        ("kiro_crew.config.migration", "_adopt_in_memory"),
        ("kiro_crew.config.resolution", "drop_fabric_fields"),
        ("kiro_crew.config.schema", "_served_help"),
        ("kiro_crew.config.schema", "served"),
        ("kiro_crew.metrics.chat_runtime_share", "record_refused"),
        ("kiro_crew.metrics.chat_runtime_share", "tenants_bucket"),
        ("kiro_crew.session_idle_clock", "hibernate_limit"),
        # L2, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.agent_materialization.conductor_agents", "_governed_grants"),
        ("kiro_crew.context_assembly.budget", "_prompt_build_embedding_deadline"),
        ("kiro_crew.context_assembly.turn", "rail_parts"),
        ("kiro_crew.fabric_fields", "granted"),
        ("kiro_crew.fabric_fields", "schema_of"),
        ("kiro_crew.fabric_fields", "table_served"),
        # Main's ToolTable.call with the seam at its top, pinned so a change to it is seen.
        ("kiro_crew.mcp_tools.table", "ToolTable.call"),
        ("kiro_crew.fabric_texts", "_on_text"),
        ("kiro_crew.fabric_texts", "rules_block"),
        ("kiro_crew.mcp_dashboard_tool_list", "_list_tools"),
        ("kiro_crew.mcp_tool_titles", "declared_tool_title"),
        ("kiro_crew.mcp_tools.catalog.workflows", "schemas"),
        ("kiro_crew.mcp_tools.control_parts.schemas", "schemas"),
        ("kiro_crew.mcp_tools.spawn_parts.schemas", "schemas"),
        ("kiro_crew.mcp_work_tool_list", "_base_tool_definitions"),
        ("kiro_crew.security_posture_controls", "_tool_schema_items"),
        ("kiro_crew.validation_parts.field_engine", "validate_tool_args"),
        # L3, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.acp.kas_subagent_sharing", "parent_places_capped"),
        ("kiro_crew.acp.launch", "launch"),
        ("kiro_crew.acp.runtime_spawn_launch", "_engine_scope_argv"),
        ("kiro_crew.acp.runtime_spawn_launch", "_handshake_client_capabilities"),
        (
            "kiro_crew.session_allocation_parts.scratch_ownership",
            "_recorded_tree_of_own_session_tree",
        ),
        ("kiro_crew.session_allocation_parts.joined_start", "_wait_for_joined_start"),
        ("kiro_crew.acp.runtime_spawn_launch", "_spawn_admitted"),
        ("kiro_crew.acp.runtime_spawn_launch", "_with_return_gate"),
        ("kiro_crew.cold_start_sizing", "_resolve"),
        ("kiro_crew.cold_start_sizing", "unshared_permit"),
        ("kiro_crew.cold_start_sizing", "unshared_width"),
        ("kiro_crew.embeddings_settings", "query_priority"),
        ("kiro_crew.executors", "_embed_workers"),
        ("kiro_crew.executors", "_loop_admission"),
        ("kiro_crew.executors", "_run_admitted"),
        ("kiro_crew.executors", "acquire_embed_admission"),
        ("kiro_crew.executors", "configure_default_executor"),
        ("kiro_crew.recall_pool", "RecallPool._free_memory_mb_now"),
        ("kiro_crew.resource_status", "admission_check"),
        ("kiro_crew.resource_status", "adaptive_state"),
        ("kiro_crew.resource_status", "inject_xdist_auto_cap"),
        ("kiro_crew.resource_status", "prewarm_allowance"),
        ("kiro_crew.sandbox_cgroup", "_scope_memory_high_mb"),
        ("kiro_crew.sandbox_cgroup", "_with_host_room"),
        ("kiro_crew.sandbox_slice", "_default_slice_memory_high_mb"),
        ("kiro_crew.sandbox_slice", "_desired_slice_memory_high"),
        ("kiro_crew.sandbox_slice", "_warn_windows_inert_resource_limits_once"),
        ("kiro_crew.sandbox_slice", "background_scope_argv"),
        ("kiro_crew.sandbox_slice", "check_agents_slice_pressure"),
        ("kiro_crew.session_parts.claims", "get_or_create"),
        ("kiro_crew.session_parts.claims", "mark_lifecycle_lease"),
        ("kiro_crew.session_parts.claims", "release"),
        ("kiro_crew.session_parts.claims", "try_acquire"),
        ("kiro_crew.session_parts.config_apply", "_resize_cold_start_queues"),
        ("kiro_crew.session_parts.config_apply", "widen_cold_start_queues"),
        ("kiro_crew.session_parts.runtimes", "open_task_session"),
        # L4, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.agent_discovery_parts.agent_roster", "agent_welcome_message"),
        ("kiro_crew.dashboard.handlers.spawn_resume", "_budget_report"),
        ("kiro_crew.dashboard.handlers.spawn_resume", "api_spawn_adaptive"),
        ("kiro_crew.dashboard.handlers.taskrunner", "api_taskrunner_start"),
        ("kiro_crew.dashboard.handlers.workflows", "api_workflow_run"),
        ("kiro_crew.dashboard.handlers.workflows", "api_workflow_run_intent"),
        # Which harness reports a shared kirocrew-core's reply, and the status read
        # that asks for the report (spawn_receipts_fabric).
        ("kiro_crew.dashboard.messaging_api.run_control", "_flag_collected_inline"),
        ("kiro_crew.subagent_read_collected", "answer_full_read"),
        # A long reply's digest is taken in the form KAS sends (spawn_reply_cut_fabric).
        ("kiro_crew.spawn_call_receipts", "reply_digest"),
        # A finished run's whole answer is read from disk before its tombstone exists.
        ("kiro_crew.dashboard.messaging_api.run_views", "api_spawn_status"),
        ("kiro_crew.dashboard.messaging_api.spawn", "api_spawn"),
        ("kiro_crew.dashboard.messaging_api.spawn", "api_spawn_continue"),
        ("kiro_crew.dashboard.server_runtime.workflow_startup", "_initialize_workflow_service"),
        ("kiro_crew.mcp_tools.spawn", "resource_status"),
        ("kiro_crew.mcp_tools.spawn", "spawn_continue"),
        ("kiro_crew.mcp_tools.spawn", "spawn_run"),
        ("kiro_crew.mcp_tools.spawn", "spawn_run._submit_one"),
        ("kiro_crew.mcp_tools.spawn_parts.wave", "_SubAgentsStep._collect"),
        ("kiro_crew.mcp_tools.spawn_parts.wave", "_SubAgentsStep._submit_one"),
        ("kiro_crew.mcp_tools.spawn_parts.wave", "spawn_sub_agents"),
        ("kiro_crew.subagent_manager.admission.fairness", "_FairnessMixin.floor_lifted_for"),
        ("kiro_crew.subagent_manager.admission.fairness", "_FairnessMixin.keep_start_backend"),
        ("kiro_crew.subagent_manager.admission.fairness", "_FairnessMixin.pick_window_index"),
        ("kiro_crew.subagent_manager.admission.fairness", "_FairnessMixin.pressure_for"),
        ("kiro_crew.subagent_manager.admission.fairness", "_FairnessMixin.resume_ready"),
        ("kiro_crew.subagent_manager.admission.fairness", "_FairnessMixin.root_start_ok"),
        ("kiro_crew.subagent_manager.admission.gate_execution", "floor_lifted"),
        ("kiro_crew.subagent_manager.admission.gate_execution", "lean_price"),
        ("kiro_crew.subagent_manager.admission.gate_pressure", "_memory_pressure_hold_impl"),
        ("kiro_crew.subagent_manager.run_lifecycle", "_run_impl"),
        ("kiro_crew.subagent_manager.run_start", "_create_shared_session_impl"),
        ("kiro_crew.subagent_manager.run_start", "_ensure_dedicated_start_priced_impl"),
        ("kiro_crew.subagent_manager.run_start", "_sharing_plan_impl"),
        ("kiro_crew.subagent_manager.run_start", "_should_use_session_sharing_impl"),
        ("kiro_crew.subagent_manager.turn_session", "acquire_session"),
        ("kiro_crew.subagent_manager.turn_session", "may_take_slot"),
        ("kiro_crew.subagent_manager.turn_session", "park_for_dependency"),
        ("kiro_crew.subagent_manager.turn_session", "refuse_unheld_mcp_selection"),
        ("kiro_crew.subagent_manager.turn_session", "sleep_before_retry"),
        ("kiro_crew.subagent_manager.turn_session", "start_kwargs"),
        ("kiro_crew.subagent_manager.turn_session", "teach_throttle"),
        ("kiro_crew.subagent_parts.admission_surface", "_spawn_after_memory_read"),
        ("kiro_crew.subagent_parts.admission_surface", "prepare_spawn"),
        ("kiro_crew.subagent_parts.admission_surface", "spawn"),
        ("kiro_crew.subagent_parts.config_surface", "_sizing_fields"),
        ("kiro_crew.subagent_parts.host_memory", "_auto_ceiling"),
        ("kiro_crew.subagent_parts.host_memory", "compute_memory_sized_parallel_cap"),
        ("kiro_crew.subagent_parts.manager", "SubagentManager.__init__"),
        ("kiro_crew.subagent_parts.run_record", "_admitting_latch"),
        ("kiro_crew.taskrunner_parts.run_inputs", "_clamp_parallel_steps"),
        ("kiro_crew.taskrunner_parts.run_lifecycle", "start_background"),
        ("kiro_crew.workflow_memory", "WorkflowScope.prepare"),
        ("kiro_crew.workflows.agent_exec", "build_agent_fn.agent_fn"),
        ("kiro_crew.workflows.agent_pool", "_WorkflowSessionWorker.__init__"),
        (
            "kiro_crew.workflows.agent_pool",
            "_WorkflowSessionWorker._configured_delete_delay._configured",
        ),
        ("kiro_crew.workflows.agent_pool", "_WorkflowSessionWorker._idle"),
        ("kiro_crew.workflows.agent_pool", "_WorkflowSessionWorker.reset"),
        ("kiro_crew.workflows.agent_pool", "_WorkflowSessionWorker.send_message"),
        ("kiro_crew.workflows.agent_pool", "_WorkflowSessionWorker.start"),
        ("kiro_crew.workflows.agent_pool", "build_pooled_agent_fn"),
        ("kiro_crew.workflows.agent_pool", "build_pooled_agent_fn._make_pool._factory"),
        ("kiro_crew.workflows.agent_pool", "build_pooled_agent_fn._run_unpooled"),
        ("kiro_crew.workflows.runner", "WorkflowRunner.run"),
        ("kiro_crew.workflows.runner", "_RunContext.agent"),
        ("kiro_crew.workflows.runner", "_refuse_oversized_fanout"),
        ("kiro_crew.workflows.runner", "run_width"),
        ("kiro_crew.workflows.shared_nodes", "_acquire_step_session"),
        ("kiro_crew.workflows.service", "WorkflowService._runner"),
        ("kiro_crew.workflows.service", "WorkflowService.author"),
        # L5a, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.mcp_gateway.folder_scope", "forget_session_folders"),
        ("kiro_crew.mcp_gateway.backend", "spawn_backend"),
        ("kiro_crew.mcp_gateway.backend_caller_scope", "_prepare_tab"),
        ("kiro_crew.mcp_gateway.backend_caller_scope", "forget_stub"),
        ("kiro_crew.mcp_gateway.backend_caller_scope", "scope_reply"),
        ("kiro_crew.mcp_gateway.backend_record", "publish"),
        ("kiro_crew.mcp_gateway.backend_record", "reap"),
        ("kiro_crew.mcp_gateway.backend_liveness", "_broadcast_backend_gone"),
        ("kiro_crew.mcp_gateway.backend_routing", "_route_backend_message"),
        ("kiro_crew.mcp_gateway.backend_stubs", "forward_from_stub"),
        ("kiro_crew.mcp_gateway.claim", "_evict_dead_bindings_over_cap"),
        ("kiro_crew.mcp_gateway.claim", "_remember_claim"),
        ("kiro_crew.mcp_gateway.claim", "send_claim"),
        ("kiro_crew.mcp_gateway.daemon.admission_protocol", "_refuse_ensure_backend"),
        ("kiro_crew.mcp_gateway.daemon.connection", "_handle_connection"),
        ("kiro_crew.mcp_gateway.daemon.control", "_apply_abort"),
        ("kiro_crew.mcp_gateway.daemon.control", "_apply_claim"),
        ("kiro_crew.mcp_gateway.daemon.control", "_apply_stand_down"),
        ("kiro_crew.mcp_gateway.daemon.control", "_granted_for"),
        ("kiro_crew.mcp_gateway.daemon.control", "_pong_payload"),
        ("kiro_crew.mcp_gateway.daemon.control", "_serve_control_frame"),
        ("kiro_crew.mcp_gateway.daemon.identity", "_bind_agents"),
        ("kiro_crew.mcp_gateway.daemon.identity", "_bind_token"),
        ("kiro_crew.mcp_gateway.daemon.identity", "_caller_from_register"),
        ("kiro_crew.mcp_gateway.daemon.identity", "_resolve_register_identity"),
        ("kiro_crew.mcp_gateway.daemon.replacement", "_respawn_backend_for_stub_unrecorded"),
        ("kiro_crew.mcp_gateway.daemon.spawn", "_acquire_backend"),
        ("kiro_crew.mcp_gateway.daemon.spawn", "_acquire_backend._spawn_admitted"),
        ("kiro_crew.mcp_gateway.daemon.sweepers", "_backend_record_writer"),
        ("kiro_crew.mcp_gateway.daemon.sweepers", "_heartbeat_sweeper"),
        ("kiro_crew.mcp_gateway.daemon.sweepers", "_idle_sweeper"),
        ("kiro_crew.mcp_gateway.daemon.warm_pool", "_drain_and_rewarm_on_credential_change"),
        ("kiro_crew.mcp_gateway.daemon.wire", "_drain_inbox_to_stub"),
        ("kiro_crew.mcp_gateway.folder_scope", "record_session_folder"),
        # A kept daemon target is not a share new chats get (rewriter_fabric.mounted_stems).
        ("kiro_crew.dashboard.handlers.gateway_footprint", "api_mcp_gateway_footprint"),
        ("kiro_crew.mcp_gateway.footprint", "measure"),
        ("kiro_crew.mcp_gateway.footprint_probe", "_read_line"),
        ("kiro_crew.mcp_gateway.gatewayd", "_has_outstanding_work"),
        ("kiro_crew.mcp_gateway.gatewayd", "run_gatewayd"),
        ("kiro_crew.mcp_gateway.host_budget", "resolve_limits"),
        # A server a roots request withdrew keeps its daemon target (rewriter_fabric).
        ("kiro_crew.mcp_gateway.rewriter", "rewrite_agents"),
        ("kiro_crew.mcp_gateway.rewriter", "rewrite_agents._mate_half._publish_mate"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._code_drift"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._request_stand_down"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "_replay_on"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "adopt_or_restart"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "incumbent"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "launch"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "note_spawned"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "note_http_start"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "reconcile_http_grants"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "replay_bindings_when_ready"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "spawn_args"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "wait_between_pings"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "zombie_grace_secs"),
        ("kiro_crew.mcp_gateway.shutdown_budget", "copy_scope_stops_secs"),
        ("kiro_crew.mcp_gateway.stub", "_amain"),
        ("kiro_crew.mcp_gateway.stub", "main"),
        ("kiro_crew.mcp_gateway.stub_fallback", "fallback_exec"),
        ("kiro_crew.mcp_gateway.stub_register", "build_register_payload"),
        # L5a-2, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.mcp_caller", "CallerContext.from_meta"),
        ("kiro_crew.mcp_caller", "build_caller_meta"),
        ("kiro_crew.mcp_crew_log", "run_mcp_server"),
        ("kiro_crew.mcp_debug", "run_mcp_server"),
        ("kiro_crew.mcp_discovery_managed", "managed_tool_names_for_policy"),
        ("kiro_crew.mcp_secrets", "run_mcp_server"),
        ("kiro_crew.mcp_shared_dispatch", "_run_stdio_dispatch_loop"),
        ("kiro_crew.mcp_shared_dispatch", "_run_stdio_dispatch_loop._maybe_report_inflight"),
        ("kiro_crew.mcp_shared_policy", "_resolve_tool_policy"),
        ("kiro_crew.mcp_shared_wire", "_frame_within"),
        ("kiro_crew.mcp_shared_wire", "_start_stdin_pump._pump"),
        ("kiro_crew.slack.gateway_runtime.mcp_broker", "_apply_mcp_gateway_enabled"),
        ("kiro_crew.slack.gateway_runtime.start_stop", "_keep_mcp_handshakes"),
        ("kiro_crew.subprocess_pool.executor", "_Child.request"),
        ("kiro_crew.subprocess_pool.executor", "_read_exactly"),
        # L5b-1, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.acp.client_mcp_array", "_begin_session_report"),
        ("kiro_crew.acp.client_mcp_array", "_guard_unresolved_mcp_refs"),
        ("kiro_crew.acp.client_mcp_array", "_pooled_broker_stubs"),
        ("kiro_crew.acp.client_mcp_array", "_resolve_session_mcp_servers"),
        ("kiro_crew.acp.kas_agents_mcp_servers", "_project_mcp_servers"),
        ("kiro_crew.acp.kas_legacy_negotiation", "_pin_legacy_negotiation"),
        ("kiro_crew.acp.mcp_projection_fingerprint", "projection_fingerprint"),
        ("kiro_crew.acp.mcp_reattempt", "is_front_connection_failure"),
        ("kiro_crew.acp.mcp_reattempt", "is_passing_shortage"),
        ("kiro_crew.acp.mcp_reattempt", "note_shortage"),
        ("kiro_crew.acp.mcp_reattempt", "note_start_status"),
        ("kiro_crew.acp.mcp_reattempt", "shortage_holds"),
        ("kiro_crew.acp.mcp_reattempt", "start_reattempt_reason"),
        ("kiro_crew.acp.mcp_spawn_gate_read", "through_gateway"),
        ("kiro_crew.acp.mcp_start_wait", "_moved_onto_session"),
        ("kiro_crew.acp.session_mcp_crewmate", "_crewmate_worker_spec"),
        ("kiro_crew.acp.session_provider_new_conversation", "new_conversation"),
        # The ungated-edit fixes (rf/rw-ungated F1, F2, F4, F5a, F6): each reads the switch.
        ("kiro_crew._durable_vouch", "forget_durable_vouch"),
        ("kiro_crew.crew_log.projection_readers", "_read_workers_locked"),
        ("kiro_crew.dashboard.chat_turn.native_cards", "_on_subagent_list"),
        ("kiro_crew.messaging.dispatch_admission", "person_turn_kwargs"),
        ("kiro_crew.acp.session_provider_mcp_reinject", "_apply_pending_mcp_reinjection"),
        ("kiro_crew.acp.session_provider_mcp_reinject", "apply_pending_mcp_reinjection"),
        (
            "kiro_crew.acp.session_provider_mcp_reinject",
            "_apply_pending_mcp_reinjection._send_if_changed",
        ),
        ("kiro_crew.agent_sdk.mcp_problems", "session_mcp_states"),
        ("kiro_crew.agent_sdk.mcp_problems", "unattended_mcp_wait"),
        ("kiro_crew.agent_sdk.worker_session_spec", "worker_session_spec"),
        ("kiro_crew.spec_env_launch_hints", "launch_hint"),
        ("kiro_crew.providers.base", "LLMProvider.runtime_abort_target"),
        ("kiro_crew.providers.mirrors.identity", "control_plane_instance_env"),
        # L5b-2, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew._durable_vouch", "_off_form"),
        ("kiro_crew.apps.manager_lookup", "_declared_reader"),
        ("kiro_crew.channel", "_blocked_tool_named"),
        ("kiro_crew.context_assembly.worker_mcp", "turn_block"),
        ("kiro_crew.dashboard.handlers.worker_capabilities", "_answer"),
        ("kiro_crew.dashboard.server_runtime.mcp_routes", "_register_mcp_routes"),
        ("kiro_crew.execution_context", "ExecutionContext._compared"),
        ("kiro_crew.execution_context", "_vouch"),
        # The MCP generation mark (execution_context_fabric): stamped where a carrier's
        # payload is written, read where a session's record is read.
        ("kiro_crew.execution_context", "read_session_execution"),
        ("kiro_crew.history_projection", "metadata_record_for_update"),
        ("kiro_crew.subagent_persistence_state", "create_agent_folder"),
        ("kiro_crew.subagent_persistence_state", "read_run_execution"),
        ("kiro_crew.subagent_persistence_state", "update_execution_context"),
        ("kiro_crew.hook_runtime.hook_manager", "HookManager.judge"),
        ("kiro_crew.mate_capability_catalog", "_lookup_names"),
        ("kiro_crew.mate_capability_catalog", "lookup"),
        # An app's backend keeps main's soft memory ceiling on.
        ("kiro_crew.apps.backend_runtime.launch", "_scope_argv"),
        # The one line a session that hibernated early is told on return.
        ("kiro_crew.context_assembly.turn_message_rails", "append_rail_blocks"),
        # A worker another session opened never reads as the owner's.
        ("kiro_crew.shared_crew.attribution", "_another_session_opened"),
        # A worker reopened from history is labelled as its history row is.
        ("kiro_crew.shared_crew.attribution", "_creator_claim"),
        ("kiro_crew.mcp_tools.browser", "_card_wait"),
        ("kiro_crew.mcp_tools.control", "_await_ask_outcome"),
        ("kiro_crew.mcp_tools.control", "task_run"),
        ("kiro_crew.mcp_tools.workflows", "_step_receipt"),
        ("kiro_crew.members_parts.member_sessions", "_member_session_element"),
        # L6a-2, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.acp.liveness_cleanup", "_ShellCleanupMixin.__new__"),
        ("kiro_crew.acp.liveness", "consult_offloaded"),
        # An engine that ended on a full JavaScript heap says so (engine_heap_fabric).
        ("kiro_crew.acp.runtime_liveness", "_drain_stderr"),
        ("kiro_crew.acp.runtime_liveness", "_exit_reason"),
        ("kiro_crew.acp.runtime_process_tree", "_capture_child_records"),
        ("kiro_crew.acp.runtime_process_tree", "_direct_children"),
        ("kiro_crew.acp.runtime_process_tree", "_read_basename"),
        ("kiro_crew.acp.runtime_process_tree", "guarded_tree_pass"),
        ("kiro_crew.acp.runtime_tree_kill", "_record_tree_in_background"),
        ("kiro_crew.acp.runtime_spawn_entry", "spawn"),
        ("kiro_crew.acp.runtime_wire", "_busy_probe"),
        ("kiro_crew.acp.runtime_wire", "_write_request_bounded"),
        ("kiro_crew.acp.runtime_wire", "send_notification"),
        ("kiro_crew.acp.session_handle_dispatch", "_dispatch_events"),
        ("kiro_crew.acp.session_handle_updates", "_handle_update_frame"),
        ("kiro_crew.acp.session_handle_updates", "_no_tool_in_flight"),
        ("kiro_crew.acp.session_handle_updates", "_note_park"),
        ("kiro_crew.acp.session_handle_watchdog", "_end_stalled_tool"),
        ("kiro_crew.acp.session_handle_watchdog", "turn_opens"),
        # L6b-l1b, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.acp.session_handle_agent_turns", "_rearm_agent_turn"),
        ("kiro_crew.acp.worker_pool", "WorkerPool._get_or_create"),
        ("kiro_crew.acp.session_handle_agent_turns", "new_session_queue"),
        ("kiro_crew.acp.session_handle_native_children", "_note_never_parks"),
        ("kiro_crew.acp.chat_runtime_sharing", "chat_runtime_sharing_enabled"),
        ("kiro_crew.acp.chat_runtime_sharing", "engine_shares_chats"),
        ("kiro_crew.acp.kas_engine_subagents", "engine_subagents_on"),
        ("kiro_crew.acp.kas_hook_coverage", "hook_held_grants"),
        ("kiro_crew.acp.runtime_reader_loop", "_reader_loop"),
        # A shell call's scratch binding: the chat's own folder on (session_scratch_fabric).
        ("kiro_crew.acp.client_permissions", "_build_permission_event"),
        ("kiro_crew.acp.session_handle_permissions", "_build_permission_event"),
        # A sign-in that waits in line takes its hold when it starts.
        ("kiro_crew.acp.session_handle_mcp_ask", "_offer_mcp_sign_in"),
        ("kiro_crew.acp.session_handle_mcp", "record_mcp_launches"),
        ("kiro_crew.acp.runtime_session_create", "_finish_create_session"),
        ("kiro_crew.acp.runtime_session_create", "create_session"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "revoked_on_failed_start.wrapper"),
        ("kiro_crew.acp.runtime_session_load", "_wait_managed_mcp"),
        ("kiro_crew.acp.runtime_session_load", "load_session"),
        ("kiro_crew.acp.session_handle_watchdog", "start_watchdog_settings"),
        ("kiro_crew.agent_sdk.session_mounts", "mounted_mcp_entries"),
        ("kiro_crew.acp.runtime_session_registry", "evict_session"),
        ("kiro_crew.acp.runtime_session_registry", "mark_turn_active"),
        ("kiro_crew.acp.runtime_session_registry", "unregister_session"),
        ("kiro_crew.acp.runtime_session_setup", "_kas_custom_agents"),
        ("kiro_crew.acp.runtime_session_setup", "_mirrored_session_mcp"),
        ("kiro_crew.acp.runtime_session_setup", "_mirrored_session_mcp._project_all"),
        ("kiro_crew.acp.runtime_session_setup", "_narrowed_for_guard"),
        ("kiro_crew.acp.runtime_session_setup", "_own_stub_session"),
        ("kiro_crew.acp.runtime_session_setup", "_refuse_if_loader_unreachable"),
        ("kiro_crew.acp.runtime_session_setup", "_session_work_dir"),
        ("kiro_crew.acp.session_handle_kas", "_answer_kas_hooks_request"),
        ("kiro_crew.acp.session_handle_kas", "_held_kind"),
        ("kiro_crew.acp.session_handle_kas", "_release_held_list"),
        ("kiro_crew.acp.session_handle_native_children", "_handle_kas_subagent"),
        ("kiro_crew.acp.session_handle_native_children", "_note_native_child"),
        ("kiro_crew.acp.session_handle_native_children", "kas_asking_subagent"),
        ("kiro_crew.acp.session_handle_turn", "_run_turn"),
        ("kiro_crew.acp.session_provider", "AcpSessionProvider._work_dir"),
        ("kiro_crew.acp.session_provider_shared", "shutdown_shared"),
        ("kiro_crew.acp.session_start_withheld", "withheld_for_scope"),
        ("kiro_crew.agent_sdk.kas_project_hooks", "person_turn_reprojects"),
        ("kiro_crew.consolidation_gate", "keys"),
        ("kiro_crew.llm_helpers_parts.backend_errors", "throttle_retry_delay"),
        ("kiro_crew.llm_helpers_parts.backend_errors", "transient_retry_delay"),
        ("kiro_crew.llm_helpers_parts.backend_errors", "wide_fanout_transient_retries"),
        ("kiro_crew.llm_helpers_parts.background_turns", "_open_person_background"),
        ("kiro_crew.llm_helpers_parts.background_turns", "background_turn"),
        ("kiro_crew.llm_helpers_parts.background_turns", "run_bg_oneliner"),
        ("kiro_crew.llm_helpers_parts.turn_stream", "stream_and_collect"),
        ("kiro_crew.providers.acp", "AcpProvider.is_session_sharing_eligible"),
        ("kiro_crew.providers.acp", "AcpProvider.session_sharing_refusal"),
        ("kiro_crew.providers.acp_runtime_start", "_start_kiro_runtime_impl"),
        ("kiro_crew.acp.kas_agents_session_hoist", "_managed_first"),
        ("kiro_crew.providers.chat_share", "resolve_chat_share"),
        ("kiro_crew.runtime_ownership", "authorize_runtime_kill"),
        ("kiro_crew.runtime_ownership", "prewarm_place"),
        ("kiro_crew.runtime_ownership", "table"),
        ("kiro_crew.background_backend", "empty_reason"),
        ("kiro_crew.background_backend", "note_in_use"),
        ("kiro_crew.session_lifecycle_parts.fleet", "close_all"),
        ("kiro_crew.session_lifecycle_parts.parent_end", "_cancel_parent_children"),
        ("kiro_crew.session_lifecycle_parts.teardown", "_pid_is_still_held"),
        ("kiro_crew.session_lifecycle_parts.teardown", "reset"),
        ("kiro_crew.session_lifecycle_parts.turn_stop", "_shared_child_tokens"),
        ("kiro_crew.session_lifecycle_parts.turn_stop", "_send_abort_for_session"),
        ("kiro_crew.session_lifecycle_parts.turn_stop", "retire_turn_permit"),
        # L7b, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.adaptive.controller", "probe_host"),
        ("kiro_crew.agent_parts.spec_lookup", "_scanned_name"),
        ("kiro_crew.dashboard.crewmate_worker_reload", "reload_if_idle"),
        ("kiro_crew.agent_scratch_trees", "_admit_tree_binding"),
        # Where a chat's scratch files still are: its writer and its hold.
        ("kiro_crew.session_allocation_parts.scratch_cwd", "_note_moved_scratch"),
        ("kiro_crew.session_allocation_parts.scratch_ownership", "_settle_ownership"),
        ("kiro_crew.slack.gateway_runtime.process_entry", "run_gateway._run_agent_scratch_sweep"),
        ("kiro_crew.agent_scratch_trees", "_read_index_document"),
        ("kiro_crew.agent_scratch_trees", "record_tree"),
        ("kiro_crew.auth.bridge", "vault_identity_claims"),
        ("kiro_crew.crew_log.projection_otel_session_tree", "_otel_session_tree_step"),
        ("kiro_crew.crew_log.projection_workers", "_workers_step"),
        ("kiro_crew.crew_log.projection_budget", "slot_fold_cell_bytes"),
        ("kiro_crew.crew_log.projection_registry", "_slot_row"),
        ("kiro_crew.crew_log.store_units", "session_units_by_slot"),
        ("kiro_crew.crew_log.emit_surfaces", "on_work_recorded"),
        ("kiro_crew.crew_log.writer", "CrewLogWriter._drain_once"),
        ("kiro_crew.cron_service.service.run_execution", "_execute_with_timeout"),
        ("kiro_crew.slack.gateway_runtime.cron_turn", "_cron_run_single"),
        ("kiro_crew.slack.gateway_runtime.cron_turn_sequence", "_cron_run_sequence"),
        ("kiro_crew.cron_service.service.run_execution", "_wait_awake"),
        ("kiro_crew.cron_service.service.run_kill", "_reset_and_kill_once"),
        ("kiro_crew.cron_service.service.run_teardown", "_reaper_loop"),
        ("kiro_crew.dashboard.handlers.session_memory_scope", "_session_child_map"),
        ("kiro_crew.dashboard.loop_watchdog", "LoopStallWatchdog._defer_exit_while_paging"),
        ("kiro_crew.dashboard.loop_watchdog", "LoopStallWatchdog._rearm_alarm"),
        ("kiro_crew.dashboard.loop_watchdog", "LoopStallWatchdog.check"),
        ("kiro_crew.dashboard.listener_guard", "ListenerGuard._new_site"),
        ("kiro_crew.dashboard.server_runtime.api_entrypoint", "start_api_server"),
        ("kiro_crew.dashboard.server_runtime.heartbeat", "_open_loop_watchdog"),
        ("kiro_crew.dashboard.server_runtime.maintenance", "_kick_tab_index_warm"),
        ("kiro_crew.dashboard.boot_tabs", "_within_budget"),
        ("kiro_crew.dashboard.first_stage", "FirstStage.begin"),
        ("kiro_crew.dashboard.server_runtime.start_around_tabs", "_start_after_tabs"),
        ("kiro_crew.execution_context", "_execution_of"),
        ("kiro_crew.gateway_entry", "start"),
        ("kiro_crew.history_listing_store", "_rules"),
        ("kiro_crew.late_imports", "_wanted"),
        ("kiro_crew.slack.gateway_runtime.process_entry", "run_gateway"),
        ("kiro_crew.dashboard.session_memory", "_host_children"),
        # /api/status names the frozen switch while it is on; off adds no key.
        ("kiro_crew.dashboard.handlers_system", "api_status"),
        ("kiro_crew.dashboard.state_parts.session_events", "wire_session_recycle_callback"),
        ("kiro_crew.history_append", "append"),
        ("kiro_crew.history", "ConversationLog._rebuild_tab_id_index"),
        ("kiro_crew.history", "ConversationLog.note_tab_id"),
        ("kiro_crew.history_consolidation", "HistoryConsolidator._count_rows"),
        ("kiro_crew.history_consolidation", "HistoryConsolidator._scan_unconsolidated_transcripts"),
        ("kiro_crew.history_consolidation", "HistoryConsolidator._session_end_eligibility"),
        ("kiro_crew.history_listing_index", "SessionListingIndex._build"),
        ("kiro_crew.history_listing_index", "SessionListingIndex._listing"),
        ("kiro_crew.history_listing_index", "SessionListingIndex._reset"),
        ("kiro_crew.history_listing_index", "SessionListingIndex._stop"),
        ("kiro_crew.history_listing_index", "_byte_budget"),
        ("kiro_crew.history_projection", "SessionMetadataProjection.update_metadata"),
        ("kiro_crew.history_projection", "SessionMetadataProjection.update_metadata_if"),
        ("kiro_crew.members_parts.member_activity", "record_activity"),
        ("kiro_crew.messaging.link", "telemetry_channel_of"),
        ("kiro_crew.platform.governance_profiles", "resolve_active_scope"),
        ("kiro_crew.sel", "_infer_source"),
        ("kiro_crew.session", "_stateless_keys"),
        ("kiro_crew.session_allocation", "SessionAllocationService.open_task_session"),
        ("kiro_crew.start_priority", "registry_lock"),
        ("kiro_crew.session_cleanup", "SessionCleanup._expire_idle"),
        # An engine over its RSS ceiling is emptied in one pass (session_rss_drain_fabric).
        ("kiro_crew.session_cleanup", "SessionCleanup._rss_threshold_check"),
        ("kiro_crew.session_cleanup", "SessionCleanup._run_cleanup_ticks"),
        ("kiro_crew.session_cleanup_spare", "rss_limit_for"),
        ("kiro_crew.session_pid_rss", "_build_child_map"),
        # L8a-1, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.work_ledger_records", "ConductorRecord.to_dict"),
        (
            "kiro_crew.dashboard.handlers.work_ledger_conductor",
            "_record_conductor_write._under_board",
        ),
        ("kiro_crew.dashboard.handlers.work_ledger_conductor", "_work_ledger_record"),
        ("kiro_crew.dashboard.handlers.work_ledger_conductor", "api_work_dispatch_batch"),
        ("kiro_crew.dashboard.handlers.work_ledger_read", "_read_options"),
        ("kiro_crew.dashboard.handlers.work_ledger_read", "api_work_ledger_get"),
        ("kiro_crew.dashboard.handlers.work_ledger_worker", "_work_report"),
        (
            "kiro_crew.dashboard.handlers.work_ledger_worker",
            "_work_report._under_board._commit_and_record",
        ),
        ("kiro_crew.dashboard.ready_worker", "open_after_goal"),
        ("kiro_crew.messaging.dispatch_admission", "end_person_window"),
        ("kiro_crew.messaging.dispatch_admission", "person_window"),
        # L8a, the work fold's item bound (integration fix 2d).
        ("kiro_crew.crew_log.projection_work", "_item_limit"),
        ("kiro_crew.crew_log.projection_work", "_work_add_event"),
        # L8a-2, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.autonudge_service.boot_pacer", "probe_host_posture"),
        ("kiro_crew.autonudge_service.firing", "_tick_prologue"),
        ("kiro_crew.autonudge_service.firing", "_tick_rules"),
        ("kiro_crew.autonudge_service.firing", "fire_now"),
        ("kiro_crew.autonudge_service.tick_bounds", "_tick_bounds"),
        ("kiro_crew.conductor_patrol", "_shipped_patrol_messages"),
        ("kiro_crew.conductor_patrol", "fire_text"),
        ("kiro_crew.conductor_wake", "_repeats_status"),
        ("kiro_crew.ledger_wake", "_max_rate_bytes"),
        ("kiro_crew.ledger_wake", "_max_tracked_items"),
        ("kiro_crew.ledger_wake", "_read_for_write"),
        ("kiro_crew.ledger_wake", "_read_shared"),
        ("kiro_crew.ledger_wake", "note_wake"),
        ("kiro_crew.ledger_wake", "_write_rate"),
        ("kiro_crew.ledger_wake", "repeats_wait"),
        ("kiro_crew.mcp_dashboard_session_runs", "_create_session"),
        ("kiro_crew.mcp_dashboard_session_runs", "_dispatch_cleanup"),
        ("kiro_crew.mcp_dashboard_session_runs", "_dispatch_create_fields"),
        ("kiro_crew.mcp_dashboard_session_runs", "_mcp_receipt_line"),
        ("kiro_crew.mcp_dashboard_session_runs", "_run_session_create"),
        ("kiro_crew.mcp_dashboard_session_runs", "_run_session_stop"),
        ("kiro_crew.mcp_dashboard_session_runs", "_run_work_dispatch"),
        ("kiro_crew.mcp_work", "_call_tool_inner"),
        ("kiro_crew.mcp_work", "_fit_answers"),
        ("kiro_crew.mcp_work", "_read_fields"),
        ("kiro_crew.mcp_work", "_screen_file_item"),
        ("kiro_crew.mcp_work", "_write_deadline"),
        ("kiro_crew.probes.work_ledger", "_repeats_status"),
        ("kiro_crew.slack.gateway_runtime.nudge_dashboard_fire", "_start_dashboard_wake_turn"),
        ("kiro_crew.work_ledger", "rebuild_from_projection"),
        ("kiro_crew.work_ledger_records", "default_goal_concurrency_cap"),
        ("kiro_crew.work_ledger_records", "max_goal_concurrency_cap"),
        ("kiro_crew.work_ledger_records", "max_items_per_conductor"),
        ("kiro_crew.work_ledger_store", "_append_event_locked"),
        ("kiro_crew.work_ledger_writes", "_admit_create_locked"),
        ("kiro_crew.work_ledger_writes", "_write_goal"),
        ("kiro_crew.work_ledger_writes", "_write_item_action"),
        ("kiro_crew.work_vocab", "work_stored_item_limit"),
        # L8b, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.crew_log.session_tree", "SessionTree._records_with_fault"),
        (
            "kiro_crew.crew_log.session_tree_projection",
            "SessionTreeProjection._evict_spawned_to_cap_locked",
        ),
        ("kiro_crew.crew_log.session_tree_projection_seed", "_fabric_on"),
        # Callers of the switch proxy _fabric_on (SWITCH_PROXIES): Guard 1 reads each call.
        ("kiro_crew.crew_log.session_tree_projection", "SessionTreeProjection.created"),
        ("kiro_crew.crew_log.session_tree_projection", "SessionTreeProjection._reconcile_spawned"),
        ("kiro_crew.crew_log.session_tree_projection", "creator_of"),
        ("kiro_crew.crew_log.session_tree_projection", "created_children"),
        ("kiro_crew.crew_log.session_tree_projection_seed", "_replay_tail"),
        ("kiro_crew.crew_log.session_tree_projection_seed", "_install_seed_spawned_locked"),
        ("kiro_crew.crew_log.session_tree_projection_seed", "_read_unit"),
        ("kiro_crew.crew_log.store_retention", "find_spawned_entries"),
        ("kiro_crew.dashboard.chat_fork", "_bind_fork_execution"),
        ("kiro_crew.dashboard.chat_fork_withdraw", "_withdraw_fork_child"),
        ("kiro_crew.dashboard.chat_fork", "api_chat_slot_fork"),
        ("kiro_crew.dashboard.chat_fork", "fork_slot"),
        ("kiro_crew.dashboard.chat_persistence_parts.restore_drivers", "_restore_open_slots_steps"),
        ("kiro_crew.dashboard.chat_persistence_parts.restore_drivers", "restore_open_slots_async"),
        ("kiro_crew.dashboard.chat_turn.recovery", "_item_hears_error"),
        ("kiro_crew.dashboard.chat_turn.turn_reply_seams", "_notify_turn_died"),
        ("kiro_crew.dashboard.chat_turn.turn_reply_seams", "_person_wait_over"),
        ("kiro_crew.dashboard.handlers.crew_log", "CrewLogPublisher.bind"),
        ("kiro_crew.dashboard.handlers.crew_log", "CrewLogPublisher.on_crew_work"),
        ("kiro_crew.dashboard.session_control_replay", "answered"),
        ("kiro_crew.dashboard.session_control_replay", "before_create"),
        ("kiro_crew.dashboard.session_control_replay", "create_asks"),
        ("kiro_crew.dashboard.session_control_replay", "create_ended"),
        ("kiro_crew.dashboard.session_control_replay", "delivery"),
        ("kiro_crew.dashboard.session_control_replay", "noted"),
        ("kiro_crew.dashboard.ready_worker", "take"),
        ("kiro_crew.dashboard.session_control_parts.session_create", "create_session"),
        ("kiro_crew.dashboard.session_control_parts.session_handoff", "_move_tree_edge"),
        ("kiro_crew.dashboard.session_control_parts.session_handoff", "handoff_target"),
        ("kiro_crew.dashboard.session_control_parts.session_revive", "revive_session"),
        ("kiro_crew.dashboard.session_control_parts.session_revive", "revive_session._containment"),
        ("kiro_crew.dashboard.session_control_parts.session_revive", "revive_session._final_check"),
        ("kiro_crew.dashboard.session_control_parts.session_tree", "_slot_tree_parent"),
        ("kiro_crew.dashboard.session_control_parts.session_tree", "adopt_target"),
        ("kiro_crew.dashboard.session_control_parts.session_tree", "fork_session"),
        ("kiro_crew.dashboard.session_control_parts.session_tree", "fork_session._recheck"),
        ("kiro_crew.dashboard.slot_retention", "note_foreground"),
        ("kiro_crew.dashboard.slot_retention", "sweep_idle_slots"),
        ("kiro_crew.messaging.dispatch", "ChannelTurns._run"),
        ("kiro_crew.messaging.channel_fair_admission", "run_admitted._run"),
        ("kiro_crew.messaging.dispatch_recovery", "conv_gen_at_claim"),
        ("kiro_crew.messaging.dispatch_recovery", "turn_still_due"),
        ("kiro_crew.messaging.driver", "TurnDriver._drive"),
        ("kiro_crew.slack.handler_runtime.turn", "_run_turn"),
        ("kiro_crew.slack.transport_dispatch", "handle_message_transport"),
        ("kiro_crew.telegram.dispatch.turn_engine", "_run_turn"),
        # L9, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.dashboard.chat_turn.slash_commands", "_answer_slash_for_harness"),
        ("kiro_crew.dashboard.chat_api.chat_send", "_api_chat_send"),
        ("kiro_crew.dashboard.chat_api.resume", "_resume_slot_from_history_noted"),
        ("kiro_crew.dashboard.chat_api.resume", "api_chat_slot_resume"),
        ("kiro_crew.dashboard.chat_api.slot_lifecycle", "_close_slot"),
        ("kiro_crew.dashboard.chat_api.turn_stop", "stop_slot_turn"),
        ("kiro_crew.dashboard.chat_summary", "generate_session_summary"),
        ("kiro_crew.dashboard.chat_turn.acp_recovery", "_on_acp_posttoken_transient"),
        ("kiro_crew.dashboard.chat_turn.acp_recovery", "_on_acp_session_not_found"),
        # A dead shared engine's chats: the retry row, the wave they come back in, their
        # streak rows, their workflow runs, and the engine folder they hold.
        ("kiro_crew.acp.kas_bundle", "remove_version"),
        ("kiro_crew.dashboard.chat_turn.acp_recovery", "_on_acp_retryable"),
        ("kiro_crew.dashboard.chat_turn.acp_recovery", "_on_process_died"),
        ("kiro_crew.dashboard.chat_turn.stop_recovery", "_turn_stop_recovery"),
        ("kiro_crew.dashboard.kas_workflow_triggers", "install_kas_workflow_triggers"),
        ("kiro_crew.dashboard.kas_workflow_triggers", "reconnect_after_process_exit.one"),
        ("kiro_crew.runtime_death", "note_shared_death"),
        ("kiro_crew.dashboard.chat_turn.acp_recovery", "_on_acp_transient_retry"),
        ("kiro_crew.dashboard.chat_turn.crew_log_attribution", "_slot_predecessor_store"),
        ("kiro_crew.dashboard.chat_turn.eager_spawn", "_eager_spawn"),
        ("kiro_crew.dashboard.chat_turn.eager_spawn", "_spawn_admitted_prefetch"),
        ("kiro_crew.dashboard.deferred_approvals", "stop_holds"),
        ("kiro_crew.dashboard.chat_turn.prompt_assembly", "_embed_startup_query_off_loop"),
        ("kiro_crew.dashboard.chat_turn.prompt_assembly", "_prefetch_session_memory_off_loop"),
        ("kiro_crew.dashboard.chat_turn.queue_hold", "_throttle_hold"),
        ("kiro_crew.dashboard.chat_turn.recovery", "_shared_dependency_delay"),
        ("kiro_crew.dashboard.chat_turn.turn_admission", "_turn_admit"),
        ("kiro_crew.dashboard.chat_turn.turn_entry", "_turn_flush_file_changes"),
        # Main's live-session block, which holds two of _turn_admit's timing marks.
        ("kiro_crew.dashboard.chat_turn.live_session_settle", "_settle_live_session"),
        ("kiro_crew.dashboard.chat_turn.turn_failures", "_on_acp_error_card"),
        ("kiro_crew.dashboard.chat_turn.turn_failures", "_on_auth_required"),
        ("kiro_crew.dashboard.chat_turn.turn_failures", "_on_error"),
        ("kiro_crew.dashboard.create_rate_limit", "allow_create"),
        ("kiro_crew.dashboard.create_rate_limit", "has_create_budget"),
        ("kiro_crew.dashboard.create_rate_limit", "wait_for_create"),
        # The places the chat list keeps follow the list's length on (lifted live cap).
        ("kiro_crew.dashboard.crew_api_chats", "_list_chats"),
        ("kiro_crew.dashboard.server", "start_dashboard"),
        ("kiro_crew.shared_crew.identity", "_derive_actor"),
        ("kiro_crew.turn_timing", "_line"),
        ("kiro_crew.turn_timing", "begin"),
        ("kiro_crew.turn_timing", "fabric_mark"),
        ("kiro_crew.turn_timing", "fabric_phase"),
        ("kiro_crew.turn_timing", "fabric_start_step"),
        ("kiro_crew.turn_timing", "lap"),
        ("kiro_crew.turn_timing", "lap_start"),
        ("kiro_crew.turn_timing", "note_attended"),
        ("kiro_crew.turn_timing", "note_runtime"),
        ("kiro_crew.turn_timing", "own_first_ready"),
        ("kiro_crew.turn_timing", "pool_call"),
        ("kiro_crew.turn_timing", "prep_window_close"),
        ("kiro_crew.turn_timing", "prep_window_open"),
        ("kiro_crew.turn_timing", "segment"),
        ("kiro_crew.turn_timing", "tool_event"),
        # L9-2, from its hand-over and its tip's switch reads (Guard 4 rows beside).
        ("kiro_crew.dashboard.slot_registry", "SlotRegistry.creator_slot_count"),
        ("kiro_crew.dashboard.slot_registry", "SlotRegistry.live_slot_count"),
        ("kiro_crew.dashboard.crew_api_chat_list_events", "observe_soon"),
        ("kiro_crew.dashboard.state_parts.dashboard_services", "run_background_turn"),
        ("kiro_crew.dashboard.state_parts.dashboard_state", "DashboardState.__init__"),
        ("kiro_crew.dashboard.state_parts.slot_directory", "creator_slot_cap_refusal"),
        ("kiro_crew.dashboard.state_parts.slot_directory", "live_slot_cap"),
        ("kiro_crew.dashboard.state_parts.slot_directory", "max_slots_per_creator"),
        ("kiro_crew.dashboard.state_parts.slot_directory", "mint_scope"),
        ("kiro_crew.dashboard.state_parts.slots_frame", "_finish_rows"),
        ("kiro_crew.dashboard.state_parts.slots_patch", "push_lineage_patch"),
        ("kiro_crew.dashboard.state_parts.slots_patch", "push_slot_patch"),
        ("kiro_crew.dashboard.state_parts.slots_patch", "push_slot_removed"),
        ("kiro_crew.dashboard.state_parts.slots_patch", "push_subagent_patch"),
        ("kiro_crew.dashboard.state_parts.slots_push", "_do_slots_broadcast"),
        ("kiro_crew.dashboard.state_parts.slots_push", "_trailing_slots_flush"),
        ("kiro_crew.dashboard.state_parts.slots_push", "push_slots_update"),
        # The signature class: main's signatures, the fabric reached through one seam each.
        ("kiro_crew.dashboard.chat_api.slot_create", "api_chat_slot_create"),
        ("kiro_crew.dashboard.chat_api.source_links", "_apply_source_link_unlink._publish"),
        ("kiro_crew.dashboard.state_parts.slot_directory", "get_or_create_slot"),
        ("kiro_crew.dashboard.state_parts.slots_push", "broadcast"),
        ("kiro_crew.dashboard.state_parts.slots_push", "push_slots_reading_failure"),
        ("kiro_crew.dashboard.websocket_hub", "WebSocketHub._send_ws_all"),
        ("kiro_crew.dashboard.websocket_hub", "WebSocketHub.broadcast_ws_owners"),
        ("kiro_crew.dashboard.websocket_hub", "WebSocketHub.set_chunk_watch"),
        # Main's holder rule runs first, and alone off; on, an engine one person's chats
        # share also names the holder that called (kas_mcp_lazy_sign_in_fabric).
        ("kiro_crew.acp.kas_mcp_lazy_sign_in", "deliver_mid_session_consent"),
        # On, an app view's call is noted, so the sign-in it meets is shown in its chat
        # (kas_mcp_open_calls_fabric.note_view_call).
        ("kiro_crew.acp.kas_mcp_apps", "AppChannel.send_for_answer"),
        # On, a shown sign-in's end without success also closes that engine to new chats
        # (kas_mcp_lazy_sign_in_fabric.close_after_failed_sign_in); off, main's end alone.
        ("kiro_crew.acp.kas_mcp_lazy_sign_in", "settle_mid_session_sign_in"),
        # On, a renewed sign-in also closes the engines served the refused token to new
        # chats (kas_refused_engines_fabric.close_to_new_chats); off, main's retry alone.
        ("kiro_crew.acp.kas_refused_sign_in", "_checked"),
        # On, a sign-in that finds the engine's one slot taken waits in line and starts when
        # it is free (kas_mcp_sign_in_line_fabric); off, main's refusal alone.
        ("kiro_crew.acp.runtime_host_requests", "_run_mcp_reattempt"),
        ("kiro_crew.acp.runtime_host_requests", "_run_mcp_sign_in"),
        ("kiro_crew.acp.runtime_host_requests", "begin_mcp_sign_in"),
        ("kiro_crew.acp.runtime_host_requests", "mcp_sign_in_holds"),
        # On, chats that wait for a sign-in another chat shows get a row that names it
        # (mcp_sign_in_elsewhere_fabric), and a failed card names a new chat.
        ("kiro_crew.dashboard.chat_turn.mcp_session", "_mark_mcp_oauth_completed"),
        ("kiro_crew.dashboard.chat_turn.mcp_session", "_publish_session_mcp_report"),
        ("kiro_crew.dashboard.chat_turn.mcp_session", "_show_mcp_oauth_request"),
        ("kiro_crew.dashboard.token_auth_callers", "_live_session_keys_on_chain"),
        ("kiro_crew.messaging.identity", "_sessions_on_pid"),
        ("kiro_crew.acp.batch_guard", "note_dispatched"),
        ("kiro_crew.acp.batch_guard", "note_refined"),
        ("kiro_crew.acp.batch_guard", "screen_approval"),
        ("kiro_crew.acp.batch_guard_tokens", "_pieces"),
        ("kiro_crew.dashboard.handlers.work_ledger_worker", "_report"),
        ("kiro_crew.dashboard.session_control_replay", "once"),
        ("kiro_crew.dashboard.state_parts.slots_push", "_broadcast"),
        ("kiro_crew.dashboard.state_parts.slots_push", "broadcast_ws"),
        ("kiro_crew.mcp_gateway.daemon.connection", "_teardown_connection"),
        ("kiro_crew.mcp_shared_listing", "_listing_policy"),
        ("kiro_crew.mcp_shared_listing", "caller_tool_policy"),
        ("kiro_crew.dashboard.chat_turn.acp_recovery", "_pre_token_transient_step"),
        ("kiro_crew.subagent_manager.run_turn", "_run_inner_impl"),
        ("kiro_crew.subagent_manager.turn_session", "no_model_clears"),
        ("kiro_crew.dashboard.handlers.browser_harness_status", "_warm_wanted"),
        ("kiro_crew.dashboard.handlers.browser_windows", "window_call._call"),
        (
            "kiro_crew.dashboard.server_runtime.browser_lifecycle",
            "_register_browser_harness_lifecycle",
        ),
        ("kiro_crew.dashboard.crew_api_chat_list_events", "turn_lines"),
        ("kiro_crew.dashboard.chat_turn.request_limit_notice", "_bind_request_limit"),
        ("kiro_crew.dashboard.handlers.crew_pause", "_hand_back"),
        ("kiro_crew.dashboard.chat_tool_data", "_rows_of"),
        ("kiro_crew.dashboard.chat_turn.segment_flush", "_flush_segment"),
        ("kiro_crew.dashboard.chat_turn.tool_results", "_on_tool_result"),
        ("kiro_crew.dashboard.chat_turn.file_change_shapes", "_snapshots_before_write"),
        ("kiro_crew.dashboard.chat_turn.tool_rows", "_note_turn_tool_rows"),
        ("kiro_crew.dashboard.chat_turn.tool_rows", "_rows_of_other_sessions"),
        ("kiro_crew.security.redaction", "_credential_redaction_plan"),
        ("kiro_crew.dashboard.chat_tool_data", "_patch"),
        ("kiro_crew.dashboard.chat_tool_data", "note"),
        ("kiro_crew.hook_runtime.script_hooks", "ScriptHookStore.fire"),
        ("kiro_crew.hook_runtime.script_hooks", "run_script_hook"),
        ("kiro_crew.lesson_triggers_runtime", "configured_mode"),
        ("kiro_crew.messaging.renderer", "Renderer.dispatch"),
        ("kiro_crew.subagent_manager.card_tool_results", "CardToolResults.finish"),
        ("kiro_crew.agent_parts.spec_lookup", "_spec_path_shape_refusal"),
        ("kiro_crew.crew_log.store_paths", "_checked_crew_log_root"),
        ("kiro_crew.crew_log.writer", "CrewLogWriter._run_job"),
        ("kiro_crew.mcp_file_save", "read_settled"),
        ("kiro_crew.resolved_pass", "resolved_pass"),
        ("kiro_crew.session_ledger_layout", "resolved_within_once"),
        ("kiro_crew.work_ledger_store", "binding_path"),
        ("kiro_crew.work_ledger_store", "undelivered_path"),
        ("kiro_crew.agent_sdk.background_tasks", "BackgroundTaskStore._drop"),
        ("kiro_crew.agent_sdk.background_tasks", "BackgroundTaskStore.bind"),
        ("kiro_crew.agent_sdk.background_tasks", "BackgroundTaskStore.running_for_key"),
        ("kiro_crew.dashboard.short_list", "_keep"),
        ("kiro_crew.ledger_attention", "rows"),
        ("kiro_crew.probes.work_ledger", "WorkLedgerProbe._item_observations"),
        ("kiro_crew.probes.work_ledger", "WorkLedgerProbe.observe"),
        ("kiro_crew.dashboard.slot_projection", "SlotProjection.to_dict"),
        ("kiro_crew.dashboard.state_parts.slots_frame", "_build_rows"),
        ("kiro_crew.dashboard.state_parts.slots_frame", "_row_memo_context"),
        ("kiro_crew.agent_sdk.mcp_problems", "TurnMcpStatesReader.__call__"),
        ("kiro_crew.context_assembly.mcp_servers", "_block"),
        ("kiro_crew.metrics.schema", "validate_attrs"),
        ("kiro_crew.apps.dev_mode", "_watch_loop"),
        ("kiro_crew.dashboard.handlers.terminal", "api_terminal_ws"),
        ("kiro_crew.dashboard.handlers.terminal", "poll_terminal_titles"),
        ("kiro_crew.dashboard.websocket_hub", "WebSocketHub.register_ws"),
        ("kiro_crew.diag.threads", "_Probe._run"),
        ("kiro_crew.diag.threads", "_Probe.stop"),
        ("kiro_crew.diag.threads", "_distribution"),
        ("kiro_crew.diag.threads", "ledger_now"),
        ("kiro_crew.diag.threads", "sample"),
        ("kiro_crew.subprocess_pool.executor", "SubprocessPoolExecutor._reap"),
        ("kiro_crew.acp.runtime_session_registry", "delete_session_record"),
        ("kiro_crew.acp.runtime_session_registry", "terminate_session"),
        ("kiro_crew.kas_record_files", "_held"),
        ("kiro_crew.kas_record_files", "_owns_dependents"),
        ("kiro_crew.kas_record_files", "delete_unheld"),
        ("kiro_crew.released_sessions", "sweep"),
        ("kiro_crew.config.load_memo", "own_copy"),
        ("kiro_crew.config.loader_config", "KiroCrewConfig.load"),
        ("kiro_crew.config.loader_pipeline", "persist_write_back"),
        ("kiro_crew.platform.bootstrap", "bootstrap_context"),
        ("kiro_crew.acp.harness.kas", "KasHarness._bundle_spawn_plan"),
        ("kiro_crew.agent_sdk.kas_bundle", "engine_edits_line"),
        ("kiro_crew.context_assembly.replay", "_partial_turn_output"),
        ("kiro_crew.dashboard.chat_turn.prompt_assembly", "_turn_build_prompt"),
        ("kiro_crew.task_executor", "execute_task"),
        ("kiro_crew.mcp_gateway.daemon.launch", "_coherent_env_sidecars"),
        ("kiro_crew.acp.runtime_liveness", "_exit_watch_loop"),
        ("kiro_crew.config.live", "ConfigWatch._run"),
        ("kiro_crew.dashboard.chat_yolo", "watch"),
        (
            "kiro_crew.dashboard.dashboard_persistence",
            "DashboardPersistenceCoordinator._flush_loop",
        ),
        (
            "kiro_crew.dashboard.server_runtime.maintenance",
            "_kick_session_search_index._session_index_supervisor",
        ),
        (
            "kiro_crew.metrics.http_metrics",
            "make_route_latency_middleware.route_latency_middleware",
        ),
        ("kiro_crew.metrics.inventory_gauges", "_read_installed_skills_uncached"),
        ("kiro_crew.crew_log.eager", "_await_wake"),
        ("kiro_crew.crew_log.eager", "_fold_batch"),
        ("kiro_crew.crew_log.eager", "_run"),
        ("kiro_crew.crew_log.eager", "_slot_of"),
        ("kiro_crew.crew_log.emit_runtime", "drain_for_shutdown"),
        ("kiro_crew.crew_log.projection_kernel", "projection_of"),
        ("kiro_crew.crew_log.projection_session_memo", "_remember_session_fold"),
        ("kiro_crew.crew_log.projection_slot_memo", "_remember_slot_fold"),
        ("kiro_crew.crew_log.session_tree_projection_checkpoint", "_schedule_checkpoint"),
        ("kiro_crew.crew_log.store_segment_reads", "_read_first_entry_seq"),
        ("kiro_crew.crew_log.store_segment_reads", "_read_header_line"),
        ("kiro_crew.crew_log.store_segment_reads", "read_head"),
        ("kiro_crew.dashboard.handlers.crew_log", "CrewLogPublisher._watched_boards"),
        ("kiro_crew.dashboard.handlers.crew_log", "CrewLogPublisher.sync_slot_subscriptions"),
        ("kiro_crew.projection.registry", "ProjectionRegistry._fold_tail_resumed"),
        ("kiro_crew.acp.runtime_spawn_launch", "_known_server_tool_names"),
        ("kiro_crew.dashboard.handlers.mcp_probe", "_bg_mcp_probe"),
        ("kiro_crew.dashboard.handlers.mcp_probe", "api_mcp_servers"),
        (
            "kiro_crew.dashboard.server_runtime.start_around_tabs",
            "_start_after_tabs._probe_mcp_servers",
        ),
        ("kiro_crew.mcp_discovery", "probe_all._guarded"),
        ("kiro_crew.slack.gateway_runtime.service_boot", "run._probe_before_sessions"),
        ("kiro_crew.slack.gateway_runtime.service_boot", "run._start_bg_session"),
        ("kiro_crew.autonudge_service.timers", "_arm_and_announce_deadline"),
        (
            "kiro_crew.dashboard.session_control_parts.turn_control",
            "close_target._reassert_closeable",
        ),
        ("kiro_crew.dashboard.remote_ended", "_drop_queued"),
        ("kiro_crew.cron_service.service.wake_timer", "_arm_timer"),
        ("kiro_crew.dashboard.session_control_parts.caller_access", "_sel_off_loop"),
        ("kiro_crew.mcp_gateway.daemon.control", "_apply_replace_targets"),
        ("kiro_crew.mcp_gateway.daemon.launch", "_resolve_target_off_loop"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._start_locked"),
        ("kiro_crew.mcp_gateway.manager_http_regrant", "spawn_and_confirm"),
        ("kiro_crew.slack.gateway_runtime.mcp_broker", "_auto_share_mcp_servers"),
        ("kiro_crew.slack.gateway_runtime.mcp_broker", "_init_mcp_gateway"),
        ("kiro_crew.acp.client_timeouts", "_effective_prompt_timeout_async"),
        ("kiro_crew.acp.client_timeouts", "resolve_prompt_timeout"),
        ("kiro_crew.acp.session_handle_turn", "prompt._build"),
        ("kiro_crew.agent_sdk.spec_hooks", "crew_fired_spec_hooks"),
        ("kiro_crew.agent_sdk.spec_hooks", "hook_projection_stale"),
        ("kiro_crew.agent_sdk.spec_hooks", "user_hook_files"),
        ("kiro_crew.agent_sdk.spec_hooks_reproject", "_reproject"),
        ("kiro_crew.chat_names", "usable"),
        ("kiro_crew.chat_sandbox_floor", "restore_saved_floor"),
        ("kiro_crew.dashboard.chat_turn.model_fallback", "_inherited_default_model"),
        ("kiro_crew.dashboard.chat_turn.prompt_assembly", "_turn_reply_language"),
        ("kiro_crew.dashboard.chat_turn.recipient", "_mirror_echo_text"),
        ("kiro_crew.dashboard.chat_turn.turn_spec_hooks", "_prepare_spec_hooks"),
        ("kiro_crew.dashboard.chat_turn.turn_spec_hooks", "_surface_kas_project_hooks"),
        ("kiro_crew.execution_context", "read_session_execution_off_loop"),
        ("kiro_crew.kiro_prerequisite_identity_tracking", "_read_identity_fingerprint"),
        ("kiro_crew.messaging.identity", "_publish_session_token"),
        ("kiro_crew.messaging.identity", "publish_pid_tenants"),
        ("kiro_crew.project_hooks_consent", "_decide"),
        ("kiro_crew.acp.node_compile_cache", "_validated_cache_entry"),
        ("kiro_crew.acp.node_compile_cache", "prewarm_engine_bundle_cache"),
        ("kiro_crew.dashboard.ws", "_handle_slot_focused"),
    }
)

#: Stored per-run copies of the switch. Guard 2 (i) accepts an import under a test on
#: one; Guard 4 folds it off like a read, and a function that reads one is a Guard 4
#: seam even when it never calls the switch itself.
SWITCH_COPIES: dict[str, frozenset[str]] = {
    # Set once per run from runtime_fabric_on() (build_pooled_agent_fn); _holds_slot
    # is only ever True when _fabric is (L4, check item S3).
    "kiro_crew.workflows.agent_pool": frozenset({"self._fabric", "self._holds_slot"}),
}

#: Guard 4: main functions that read no switch but carry a ruled off-inert shape
#: (default-valued plumbing a seam passes on): pinned like a seam so they stay put.
OFF_PINNED: frozenset[tuple[str, str]] = frozenset(
    {
        # L5a, check item S4 (ruled: default-valued plumbing, inert off).
        # L4: _send holds main's send_message body after its provider check (its
        # caller's row, _WorkflowSessionWorker.send_message, reads only the call).
        ("kiro_crew.workflows.agent_pool", "_WorkflowSessionWorker._send"),
        ("kiro_crew.mcp_gateway.abort", "RuntimeAbortTarget.build"),
        ("kiro_crew.mcp_gateway.abort", "schedule_abort_for"),
        ("kiro_crew.mcp_gateway.abort", "build_abort_frame"),
        ("kiro_crew.mcp_gateway.abort", "_send_abort_inner"),
        ("kiro_crew.mcp_gateway.abort", "send_abort"),
        ("kiro_crew.mcp_gateway.backend_record", "render"),
        ("kiro_crew.mcp_gateway.backend_record", "reap"),
        ("kiro_crew.mcp_gateway.backend_stubs", "forward_from_stub"),
        ("kiro_crew.mcp_gateway.backend_caller_scope", "_audit_tab_call"),
        ("kiro_crew.mcp_gateway.backend_mcp_apps", "_audit_visibility_withhold"),
        ("kiro_crew.mcp_gateway.daemon.cli", "_build_argparser"),
        ("kiro_crew.mcp_gateway.daemon.cli", "_amain"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._repair_or_adopt"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._spawn_and_confirm"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._shutdown_locked"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._request_stand_down"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._run_watchdog"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._liveness_probe_loop"),
        ("kiro_crew.mcp_gateway.manager", "GatewayManager._spawn_once"),
        # Callers of a switch-valued function (SWITCH_VALUE_PROXIES).
        ("kiro_crew.dashboard.chat_turn.permission_prompt", "_on_permission_prompt"),
        ("kiro_crew.env_spec", "sanitize_spec_env"),
        ("kiro_crew.mcp_tools.table", "ToolTable.list"),
        ("kiro_crew.mcp_tools.table", "ToolTable.validate"),
        # Readers of switch-derived state: _spare_evicted and _spawns_cut are written
        # True only with the switch on.
        ("kiro_crew.crew_log.session_tree_projection", "SessionTreeProjection.forget"),
        ("kiro_crew.crew_log.session_tree_projection_seed", "_install_seed_locked"),
        ("kiro_crew.crew_log.session_tree_projection_seed", "_seed_inner"),
        # Callees of a parameter a seam fills from the switch (False or unread off).
        ("kiro_crew.shared_crew.identity", "derive_principal"),
        ("kiro_crew.work_ledger_records", "ConductorRecord._as_dict"),
        ("kiro_crew.mcp_shared", "run_mcp_stdio_loop"),
        # Bodies a written exception's off path calls (S8, S9, S11, S13 phase keys).
        ("kiro_crew.mcp_shared_policy", "_drop_retired"),
        ("kiro_crew.turn_timing", "mark"),
        ("kiro_crew.turn_timing", "phase"),
        ("kiro_crew.acp.harness.kas_spec_projection", "withheld_servers"),
        ("kiro_crew.acp.kas_agents", "_project_tools"),
        # Main callers of the ternary seams (S-c).
        ("kiro_crew.acp.kas_engine_subagents", "contract_engine_subagent_mode"),
        ("kiro_crew.acp.kas_native_batch", "native_batch"),
        ("kiro_crew.dashboard.handlers.session_control", "_broadcast"),
        ("kiro_crew.dashboard.listen_backlog", "site_backlog_kwargs"),
        ("kiro_crew.dashboard.server_runtime.listener", "_bind_once"),
        ("kiro_crew.dashboard.session_control_parts.session_messaging", "_too_many_targets"),
        ("kiro_crew.dashboard.session_control_parts.session_messaging", "broadcast_to_targets"),
        ("kiro_crew.executors", "embed_executor"),
        ("kiro_crew.executors", "recall_executor"),
        ("kiro_crew.metrics.chat_runtime_share", "record_kas_queued"),
        ("kiro_crew.metrics.chat_runtime_share", "record_placed"),
        ("kiro_crew.metrics.chat_runtime_share", "record_process_died"),
        ("kiro_crew.metrics.chat_runtime_share", "record_rss_sample"),
        ("kiro_crew.metrics.chat_runtime_share", "record_turn_ended"),
        ("kiro_crew.metrics.chat_runtime_share", "record_turn_started"),
        ("kiro_crew.work_ledger_records", "_stored_concurrency_cap"),
        ("kiro_crew.work_ledger_writes", "_admit_create_on"),
        ("kiro_crew.workflows.agent_pool", "_run_step"),
    }
)

#: Guard 2 (i): ruled exceptions, (module, function, fabric module) -> reason. An
#: import here is not under a switch read but under a value only a seam makes.
G2_EXCEPTIONS: dict[tuple[str, str, str], str] = {
    (
        "kiro_crew.acp.transport_framing",
        "await_under_no_progress_bound",
        "kiro_crew.acp.fabric_runtime_wire",
    ): "ruled (L6a fix check S2): the import sits under `if busy is not None:`; only "
    "runtime_wire._busy_probe makes busy non-None, and it reads the switch first",
    (
        "kiro_crew.mcp_gateway.backend_record",
        "write_loop",
        "kiro_crew.mcp_gateway.per_chat_copy",
    ): "round 19 (main's 729399f51ee, #53794, made the record writer one loop): the "
    "import sits in write_loop, whose one caller is sweepers._backend_record_writer under "
    "`if runtime_fabric_on():`; off that writer runs main's loop and never calls it",
    (
        "kiro_crew.edition_locks",
        "limit_lifted",
        "kiro_crew.limits_off",
    ): "the import sits after `if not runtime_fabric_on(): return False` in the switch's own "
    "module, where the guard binds no imported switch name; off it returns False",
}

#: ``off-settings``: the one settings path the head serves off that main's registry at
#: MAIN_BASE lacks (exception S1, the switch's own key).
OFF_SETTINGS_EXTRA: frozenset[str] = frozenset({"dashboard.feature_previews.runtime_fabric"})

#: Guard 2 (ii): the entry modules main's import-only baseline loaded.
OFF_START_ENTRIES: tuple[str, ...] = (
    "kiro_crew._bootstrap",
    "kiro_crew.cli",
    "kiro_crew.cli_server",
    "kiro_crew.dashboard.state",
)

#: Guard 2 (ii), one process at a time: the modules a Kiro Crew server or child starts
#: from (a ``python -m`` target, an MCP server the CLI starts). Each loads few modules, so
#: a new module-scope import shows only when its entry is probed alone.
OFF_PROCESS_ENTRIES: tuple[str, ...] = (
    "kiro_crew.dashboard.server",
    "kiro_crew.acp.runtime_spawn_entry",
    "kiro_crew.apps.deps_boot",
    "kiro_crew.channel_host",
    "kiro_crew.computer_use.permission_probe",
    "kiro_crew.consolidation_write_child",
    "kiro_crew.crew_log.slot_backfill_child",
    "kiro_crew.embeddings_child",
    "kiro_crew.frontend",
    "kiro_crew.hook_runtime",
    "kiro_crew.kas_env_shim",
    "kiro_crew.managed_env.mint_and_attach",
    "kiro_crew.mcp_core",
    "kiro_crew.mcp_cron",
    "kiro_crew.mcp_dashboard",
    "kiro_crew.mcp_gateway.gatewayd",
    "kiro_crew.mcp_gateway.stub",
    "kiro_crew.mcp_guide",
    "kiro_crew.mcp_panel",
    "kiro_crew.mcp_shared",
    "kiro_crew.mcp_work",
    "kiro_crew.memory_graph_build_child",
    "kiro_crew.pdf_extract_child",
    "kiro_crew.recall_pool",
    "kiro_crew.sandbox_pin_scan_child",
    "kiro_crew.stt.decoder",
)

#: With the switch off, the names a module's ``__all__`` lists that the ``__all__`` of the
#: main this tree holds does not. Most of these modules derive ``__all__`` from every public
#: name they bind or serve from their owners, so a name this PR binds there is listed: an
#: owner's module-scope switch import, a module or typing name it imports, a helper its
#: fabric twin or its callers reach through it. The others list a name this PR exports.
#: Main's names stay, in main's order, and each added name resolves.
#: ``test_off_all_is_mains_plus_the_written_additions`` pins this exactly.
OFF_ALL_ADDED: dict[str, frozenset[str]] = {
    "kiro_crew.agent_sdk.kas_bundle": frozenset({"engine_edits_line"}),
    "kiro_crew.agent_sdk.kas_subagent_runs": frozenset(
        {"own_agents_keep_their_servers", "parent_places_capped", "settled_unconfirmed_teardowns"}
    ),
    "kiro_crew.apps.manager": frozenset({"runtime_fabric_on"}),
    "kiro_crew.config.sections": frozenset(
        {
            "DEFAULT_CHAT_RUNTIME_SHARING_MAX_SESSIONS",
            "DEFAULT_SUBAGENT_AUTO_MAX",
            "FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS",
            "FABRIC_MAX_PER_CREATOR",
            "FABRIC_SUBAGENT_AUTO_MAX",
            "RUNTIME_FABRIC_PREVIEW",
            "resolve_effort",
            "resolve_model",
        }
    ),
    "kiro_crew.crew_log.store": frozenset({"SpawnWindow"}),
    "kiro_crew.dashboard.crew_api_responses": frozenset({"live_slot_cap"}),
    "kiro_crew.dashboard.handlers.crew_log": frozenset({"runtime_fabric_on"}),
    "kiro_crew.dashboard.handlers.work_ledger": frozenset(
        {"api_work_dispatch_batch", "runtime_fabric_on"}
    ),
    "kiro_crew.dashboard.session_control": frozenset(
        {"functools", "max_broadcast_targets", "mint_scope", "runtime_fabric_on", "spawn_edge"}
    ),
    "kiro_crew.dashboard.session_transfer": frozenset({"live_slot_cap"}),
    "kiro_crew.dashboard.stall_enrichment": frozenset({"describe_busy_threads"}),
    "kiro_crew.dashboard.state": frozenset(
        {
            "SLOT_PASS_SLICE_S",
            "broadcast",
            "live_slot_cap",
            "mint_scope",
            "push_slots_reading_failure",
        }
    ),
    "kiro_crew.embeddings": frozenset({"query_priority"}),
    "kiro_crew.history": frozenset({"runtime_fabric_on"}),
    "kiro_crew.history_consolidation": frozenset({"runtime_fabric_on"}),
    "kiro_crew.history_listing_index": frozenset({"OFF_RETRY_SECS"}),
    "kiro_crew.history_projection": frozenset({"runtime_fabric_on"}),
    "kiro_crew.llm_helpers": frozenset(
        {
            "TRANSIENT_DELAY_CAP",
            "WIDE_FANOUT_TRANSIENT_RETRIES",
            "acp_error_resume_cause",
            "contextlib",
            "runtime_fabric_on",
            "wide_fanout_transient_retries",
        }
    ),
    "kiro_crew.mcp_dashboard": frozenset({"runtime_fabric_on"}),
    "kiro_crew.mcp_shared": frozenset({"PENDING_CALL_WAIT_MAX_SECONDS"}),
    "kiro_crew.mcp_tools.control": frozenset({"runtime_fabric_on"}),
    "kiro_crew.mcp_tools.spawn": frozenset({"runtime_fabric_on"}),
    "kiro_crew.messaging.dispatch": frozenset(
        {
            "cast",
            "contextlib",
            "continue_timed_out_calls",
            "conv_gen_at_claim",
            "end_person_window",
            "person_turn_kwargs",
            "person_window",
            "resent",
            "turn_still_due",
        }
    ),
    "kiro_crew.platform_compat": frozenset({"leave_own_console"}),
    "kiro_crew.runtime_ownership": frozenset({"table"}),
    "kiro_crew.sandbox": frozenset(
        {"background_scope_argv", "scope_parent_slice_name", "scope_slice_of"}
    ),
    "kiro_crew.session_allocation": frozenset({"registry_lock", "runtime_fabric_on"}),
    "kiro_crew.validation": frozenset(
        {"FABRIC_MAX_BROADCAST_TARGETS", "max_broadcast_targets", "runtime_fabric_on"}
    ),
    "kiro_crew.work_ledger": frozenset(
        {
            "FABRIC_DEFAULT_GOAL_CONCURRENCY_CAP",
            "FABRIC_MAX_GOAL_CONCURRENCY_CAP",
            "FABRIC_MAX_ITEMS_PER_CONDUCTOR",
            "PAST_DEFAULTS_GOAL_CONCURRENCY_CAP",
            "UNSHARED_MAX_ITEMS_PER_CONDUCTOR",
            "apply_recovery_report",
            "apply_setup_failure_report",
            "default_goal_concurrency_cap",
            "max_goal_concurrency_cap",
            "max_items_per_conductor",
            "runtime_fabric_on",
        }
    ),
}

#: Which lane owns each product file, for the per-lane report (audit rows, M5 sites,
#: the added-module table): one "file, tab, lane" row each. A file with no row reports as ``?``.
FILE_LANE: dict[str, str] = dict(
    row.split("\t")
    for row in Path(__file__)
    .with_name("runtime_fabric_file_lanes.tsv")
    .read_text(encoding="utf-8")
    .splitlines()
)

#: Guard 3: main's failing ids with the switch off at the head.
#: ``MUST_BE_ZERO`` classes may not fail after the rework; the others may stay with
#: the reason given, and each lane removes its own as they pass.
MUST_BE_ZERO = frozenset({"OFF-BEHAVIOUR", "UNKNOWN"})
GUARD3_KNOWN: tuple[tuple[str, str, str, str], ...] = tuple(
    # (test id, class, lane, reason): one reviewed row per line in the TSV beside this.
    tuple(line.split("\t"))  # type: ignore[misc]
    for line in (
        Path(__file__)
        .with_name("runtime_fabric_guard3_ids.tsv")
        .read_text(encoding="utf-8")
        .splitlines()[1:]
    )
    if line
)
#: Guard 3: the files whose main copy may run no test on the heavy box (each test
#: skipped), path -> reason. Any other file that runs no test is red (``not_run``): a
#: collection error or an all-skip proves nothing. A row whose file runs a test is red
#: too (``skip_runs``), until it is dropped.
GUARD3_ALL_SKIP: dict[str, str] = {}
