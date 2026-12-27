"""Every call site that decides a backend or obtains a session has a disposition.

The position table of ``test_spawn_backend_guards.py``, in its own module.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

#: The primitives that decide a backend or obtain a session.
_PRIMITIVES = frozenset(
    {
        "select_provider_backend",
        "subagent_start_backend",
        "get_or_create",
        "_create_shared_session",
        "open_task_session",
        "new_conversation",
    }
)

CHECKED = "delegated, checked"
OUTSIDE = "chat start, outside the rule"
READER = "reader only"
INTERNAL = "session layer itself"

#: Every call site of a primitive in ``src/kiro_crew``, by file and enclosing function.
_POSITIONS: dict[tuple[str, str, str], str] = {
    # Delegated sessions: judged where they are obtained.
    ("subagent_manager/turn_session.py", "_start_session", "_create_shared_session"): CHECKED,
    ("subagent_manager/turn_session.py", "_start_session._claim", "get_or_create"): CHECKED,
    ("subagent_manager/turn_session.py", "_start_session._fallback_claim", "get_or_create"): (
        CHECKED
    ),
    ("workflows/shared_nodes.py", "_acquire_step_session", "get_or_create"): CHECKED,
    ("workflows/shared_nodes.py", "_acquire_step_session", "open_task_session"): CHECKED,
    ("workflows/agent_pool.py", "build_pooled_agent_fn._run_unpooled", "get_or_create"): CHECKED,
    # A warm worker's fresh conversation: judged before its first prompt.
    ("workflows/agent_pool.py", "_WorkflowSessionWorker.reset", "new_conversation"): CHECKED,
    # Reads of what a start would select, deciding nothing themselves.
    ("subagent_backend_guards.py", "_dedicated_backend", "subagent_start_backend"): READER,
    ("subagent_backend_guards.py", "configured_backends", "subagent_start_backend"): READER,
    ("subagent_backend_guards.py", "_configured_for", "select_provider_backend"): READER,
    ("subagent_manager/run_turn.py", "_run_inner_impl", "subagent_start_backend"): READER,
    (
        "dashboard/chat_api/slot_effort.py",
        "configured_backend_for_session",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_api/slot_model.py",
        "_model_rejected_reason._backend_of",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_api/slot_settings.py",
        "_slot_harness_managed_backend",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/agent_admin/crew_records.py",
        "api_kirocrew_agent_resolved_model._crew_harness_readout",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_turn/turn_failures.py",
        "_chat_harness_name",
        "select_provider_backend",
    ): READER,
    ("channel_host/auto_detect.py", "_cold_session_harness", "select_provider_backend"): READER,
    (
        "dashboard/chat_turn/slash_commands.py",
        "_slash_command_backend",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_turn/slash_commands.py",
        "_turn_slash_gate",
        "select_provider_backend",
    ): READER,
    (
        "dashboard/handlers/template_server_request.py",
        "_caller_backend",
        "select_provider_backend",
    ): READER,  # noqa: E501
    ("dashboard/member_harness_notice.py", "harnesses_apart", "select_provider_backend"): READER,
    (
        "dashboard/session_control_parts/model_switch.py",
        "set_model_target",
        "select_provider_backend",
    ): READER,  # noqa: E501
    ("dashboard/session_transfer_layers.py", "_slot_starts_on", "select_provider_backend"): READER,
    (
        "session_allocation_parts/scratch_cwd.py",
        "_stored_cwd_is_hidden_scratch",
        "select_provider_backend",
    ): READER,  # noqa: E501
    ("session_parts/policy.py", "_session_model", "select_provider_backend"): READER,
    ("workflows/shared_nodes.py", "_dedicated_start_is_kas", "select_provider_backend"): READER,
    ("apps/agent_launch.py", "app_agent_turn_backend", "select_provider_backend"): READER,
    # The factory every start goes through; the delegated callers above judge it.
    (
        "config/loader_config.py",
        "KiroCrewConfig.create_provider_factory._acp",
        "select_provider_backend",
    ): INTERNAL,  # noqa: E501
    ("session_parts/claims.py", "get_or_create", "get_or_create"): INTERNAL,
    ("session_allocation_parts/get_or_create.py", "_get_or_create_impl", "get_or_create"): INTERNAL,
    (
        "session_allocation.py",
        "SessionAllocationService.open_task_session",
        "get_or_create",
    ): INTERNAL,  # noqa: E501
    (
        "session_allocation.py",
        "SessionAllocationService.open_task_session",
        "open_task_session",
    ): INTERNAL,  # noqa: E501
    ("session_parts/runtimes.py", "open_task_session", "open_task_session"): INTERNAL,
    ("providers/acp.py", "AcpProvider.new_conversation", "new_conversation"): INTERNAL,
    ("session_lifecycle_parts/teardown.py", "swap_conversation", "new_conversation"): INTERNAL,
    # The shared background session, after a prompt it never ended.
    (
        "session_background.py",
        "leave_unanswered_prompt",
        "new_conversation",
    ): INTERNAL,
    # A knowledge pool worker's empty session on the process it already runs.
    ("knowledge/llm_pool_reset.py", "reset_conversation", "new_conversation"): INTERNAL,
    # The background session's empty conversation, on the process it already runs.
    (
        "session_background.py",
        "BackgroundSessionRuntime._start_new_conversation",
        "new_conversation",
    ): INTERNAL,
    ("agent_sdk/spec_hooks_reproject.py", "acquire_with_token", "get_or_create"): INTERNAL,
    ("session_compaction.py", "CompactionCoordinator._restart_held", "get_or_create"): INTERNAL,
    (
        "session_lifecycle_parts/parked_queue.py",
        "hand_queue_to_successor",
        "get_or_create",
    ): INTERNAL,  # noqa: E501
    ("session_lifecycle_parts/turn_stop.py", "_eager_respawn", "get_or_create"): INTERNAL,
    ("session_lifecycle_parts/turn_stop.py", "_respawn_as", "get_or_create"): INTERNAL,
    ("mcp_gateway/gatewayd.py", "_acquire_backend", "get_or_create"): INTERNAL,
    # A chat, channel, cron, app, hook or task-runner turn: not a delegated run.
    ("apps/agent_turn_sdk.py", "AgentTurnSDK._gated_turn", "get_or_create"): OUTSIDE,
    ("apps/agent_turn_sdk.py", "AgentTurnSDK.run_member_turn", "get_or_create"): OUTSIDE,
    ("apps/agent_turn_sdk.py", "AgentTurnSDK.run_oneshot._call", "get_or_create"): OUTSIDE,
    ("channel.py", "_reacquire_cleared_session", "get_or_create"): OUTSIDE,
    ("channel.py", "_reset_busy_session", "get_or_create"): OUTSIDE,
    ("channel.py", "run_channel_agent", "get_or_create"): OUTSIDE,
    # A listed Slack sender granted nothing: a read-only session like a reply thread's.
    ("channel_host/read_only_turn.py", "answer", "get_or_create"): OUTSIDE,
    ("channel_host/read_only_turn.py", "_bot_backend", "select_provider_backend"): OUTSIDE,
    ("dashboard/chat_threads.py", "_thread_turn_body", "get_or_create"): OUTSIDE,
    (
        "dashboard/chat_turn/eager_spawn.py",
        "_slot_session_start",
        "select_provider_backend",
    ): OUTSIDE,
    ("dashboard/chat_turn/eager_spawn.py", "_spawn_admitted_prefetch", "get_or_create"): OUTSIDE,
    (
        "dashboard/chat_turn/turn_admission.py",
        "_turn_admit._claim_session",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("dashboard/handlers/hooks.py", "_run_hook_inner", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/kas_workflows.py", "_claim_chat_session", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/member_export.py", "_draft_turn", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/optimizer.py", "handle_optimize", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/side.py", "_run_side_turn", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/taskrunner.py", "_run_refine", "get_or_create"): OUTSIDE,
    ("decisions/impl_llm.py", "_call_on_own_session", "get_or_create"): OUTSIDE,
    ("llm_helpers_parts/background_turns.py", "background_turn", "get_or_create"): OUTSIDE,
    (
        "llm_helpers_parts/background_turns.py",
        "_fresh_member_conversation",
        "new_conversation",
    ): OUTSIDE,
    (
        "llm_helpers_parts/background_turns.py",
        "_start_fresh_conversation",
        "new_conversation",
    ): OUTSIDE,
    (
        "slack/gateway_runtime/cron_fire.py",
        "_acquire_with_model_fallback",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    (
        "slack/gateway_runtime/heartbeat_turns.py",
        "_init_heartbeat._heartbeat_task",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    (
        "slack/gateway_runtime/nudge_channel_fire.py",
        "_fire_slack_inner_nudge",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("slack/gateway_runtime/runtime_charge.py", "_inject_with_retry", "get_or_create"): OUTSIDE,
    (
        "slack/gateway_runtime/subagent_injection.py",
        "_finish_subagent_cron_or_notify",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    (
        "slack/gateway_runtime/subagent_injection.py",
        "_inject_subagent_into_channel_parent",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("slack/handler_runtime/turn.py", "_run_turn", "get_or_create"): OUTSIDE,
    ("task_executor.py", "execute_task._claim", "open_task_session"): OUTSIDE,
    ("task_executor.py", "self_review", "open_task_session"): OUTSIDE,
    ("task_planner.py", "decompose", "open_task_session"): OUTSIDE,
    ("taskrunner_parts/run_reporting.py", "_call_llm_for_lesson", "get_or_create"): OUTSIDE,
    ("taskrunner_parts/run_reporting.py", "_call_llm_for_lesson", "open_task_session"): OUTSIDE,
    ("workflows/service.py", "WorkflowService.author", "get_or_create"): OUTSIDE,
}


def _call_sites() -> set[tuple[str, str, str]]:
    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    sites: set[tuple[str, str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack: list[str] = []

        class _Visit(ast.NodeVisitor):
            def _scoped(self, node: Any) -> None:
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

            def visit_Call(self, node: ast.Call) -> None:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if name in _PRIMITIVES:
                    sites.add((rel, ".".join(stack) or "<module>", name))
                self.generic_visit(node)

        _Visit().visit(tree)
    return sites


def test_every_site_that_decides_a_backend_or_obtains_a_session_has_a_disposition():
    found = _call_sites()
    assert sorted(found - set(_POSITIONS)) == [], "a new site needs a row in _POSITIONS"
    assert sorted(set(_POSITIONS) - found) == [], "a row names a site that is gone"
