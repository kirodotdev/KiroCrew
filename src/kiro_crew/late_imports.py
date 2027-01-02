"""Load early what a running gateway would import for the first time long after its start.

An update can replace or remove the folder a gateway runs from at any time while it runs,
and a process whose files are gone can import nothing new. A stop, a restart and the
overnight update import most of what they run where they use it, so in a gateway that
nobody used, the restart into the new version was the first to ask for some of it. The
gateway also says ready with only the chats on screen back, and an import that fails in
the rest of the start ends it. :func:`load_after_start` imports all of it once, within
a second or so of ready. A start that installs an armed update calls :func:`load` before
it does.

A function on one of those paths that imports a module names the module here.
``test_late_imports.py`` reads the paths and says which one is missing.
"""

from __future__ import annotations

import asyncio
import logging
from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.dashboard.tab_restore import _StopSignal

logger = logging.getLogger(__name__)

#: How long after ready the loading waits for the saved chats at most. It takes the event
#: loop up to 0.3 s, and a page that opens at once has its list and its first chat by then.
CHATS_WAIT_S = 1.0

#: The rest of the start, which goes on behind the ready line: the other saved chats, seconds
#: in a home with many, and what waits until they are back.
BEHIND_READY = (
    "kiro_crew.dashboard.start_announcement",
    "kiro_crew.dashboard.change_cards",
    "kiro_crew.dashboard.guide_runs",
    "kiro_crew.dashboard.tag_vocabulary_read",
    "kiro_crew.reply_language",
    "kiro_crew.worker_trigger_skills",
    "kiro_crew.dashboard.crewmate_approval",
    "kiro_crew.dashboard.effective_mode",
    "kiro_crew.dashboard.member_slot_retry",
    "kiro_crew.dashboard.late_merges",
    "kiro_crew.dashboard.crew_mode_migration",
    "kiro_crew.acp.kas_engine_startup",
    "kiro_crew.gc_tuning",
    "kiro_crew.crew_log.slot_backfill_child",
    "kiro_crew.live_checkout",
    "kiro_crew.workspace_root_lock",
    "kiro_crew.notifications.cron_mcp_check_note",
    "kiro_crew.apps.session_consent",
    "kiro_crew.bot_chat_app_tools",
    "kiro_crew.skill_first_read",
    "kiro_crew.compile_caches",
    "kiro_crew.mcp_gateway.admission",
    "kiro_crew.mcp_gateway.auto_share",
    "kiro_crew.notifications.mcp_share_paused_note",
    "kiro_crew.start_gate_widening",
    "kiro_crew.memory_dream",
    "kiro_crew.slack.code_channels.dispatch_record",
    "kiro_crew.slack.code_channels.resume",
    "kiro_crew.dashboard_agentic",
    "kiro_crew.metrics.inventory_gauges",
    "kiro_crew.owner_actions.notes",
    "kiro_crew.monitoring.controller",
    "kiro_crew.conductor_wake",
    "kiro_crew.dashboard.patrol_shadow",
    "kiro_crew.channel_host.patrol_keep",
    "kiro_crew.crew_log.resolve",
    "kiro_crew.dashboard.handlers.remote_puller",
    "kiro_crew.dashboard.cloud_app_hosts_sweep",
    "kiro_crew.dashboard.page_refresh",
    "kiro_crew.channel_host.bot_id",
    "kiro_crew.channel_host.inbox_worker",
    "kiro_crew.scheduling.chat_wakes",
    "kiro_crew.channel_host.wake_receiver",
    "kiro_crew.scheduling.default_store",
    "kiro_crew.dashboard.webhook_inbox",
    "kiro_crew.dashboard.webhook_wake_inbox_boot",
    "kiro_crew.computer_use.driver_removal_migration",
    # A step before ready has loaded these in most starts; they cost nothing then.
    "kiro_crew.dashboard.crew_work",
    "kiro_crew.dashboard.early_posture",
    "kiro_crew.dashboard.headless",
    "kiro_crew.dashboard.pending_modes",
    "kiro_crew.dashboard.restore_batches",
    "kiro_crew.dashboard.screen_restore",
    "kiro_crew.dashboard.session_control",
    "kiro_crew.dashboard.yolo_migration",
    "kiro_crew.data_home_owner",
    "kiro_crew.eventlog.types",
    "kiro_crew.history_first_lines",
    "kiro_crew.shared_crew.host_hooks",
    "kiro_crew.shared_crew.wiring",
    "kiro_crew.taskq.adapters.runner",
)
#: The end of the start, which waits for every MCP server's first answer, and the first
#: look the config watch takes at its files.
END_OF_START = (
    "kiro_crew.config.config_history_writes",
    "kiro_crew.config.live_last_good",
    "kiro_crew.config.unstatable",
    "kiro_crew.mcp_gateway.evaluate",
    "kiro_crew.slack.owner_claim",
    "kiro_crew.slack.reconnect",
)
#: Every new agent process: its environment, in a gateway under a central policy, its
#: sign-in, the OAuth client of a connected MCP server, and the lookup of a server's
#: command in the desktop app's current runtime.
EACH_AGENT = (
    "kiro_crew.auth.bridge",
    "kiro_crew.auth.provider",
    "kiro_crew.connections.crew_oauth",
    "kiro_crew.connections.oauth_clients",
    "kiro_crew.moved_bundle_command",
    "kiro_crew.platform.enterprise_policy_fetch",
)
#: The rest of a turn that runs while the files go: whether its next tool call may run, the
#: rows and the result of that call, what waits in its queue, and its end.
REST_OF_A_TURN = (
    "kiro_crew.agent_sdk.kas_child_finished",
    "kiro_crew.apps.agent_turn_limits",
    "kiro_crew.apps.crew_api_grant",
    "kiro_crew.computer_use.card_control",
    "kiro_crew.computer_use.desktop_agent",
    "kiro_crew.dashboard.approval_card_wait",
    "kiro_crew.dashboard.command_pictures",
    "kiro_crew.dashboard.completion_steer",
    "kiro_crew.dashboard.computer_card",
    "kiro_crew.dashboard.crewmate_worker_reload",
    "kiro_crew.dashboard.decision_cards_busy",
    "kiro_crew.dashboard.desktop_run_end",
    "kiro_crew.dashboard.engine_subagent_record",
    "kiro_crew.dashboard.handlers.work_ledger",
    "kiro_crew.dashboard.kas_workflow_triggers",
    "kiro_crew.dashboard.live_voice_cards",
    "kiro_crew.dashboard.mcp_watch_turns",
    "kiro_crew.dashboard.relay_spans",
    "kiro_crew.dashboard.resource_wake_held",
    "kiro_crew.dashboard.mcp_wake_held",
    "kiro_crew.dashboard.session_send_receipts",
    "kiro_crew.dashboard.steer_retract",
    "kiro_crew.dashboard.typed_commands",
    "kiro_crew.dashboard.workflow_step_mode",
    "kiro_crew.hook_approval_events",
    "kiro_crew.hook_scope",
    "kiro_crew.notifications.bridge_approval_note",
    "kiro_crew.person_ask",
    "kiro_crew.security.self_kill_scratch_var",
    "kiro_crew.shell_grant_match",
    "kiro_crew.subagent_manager.health_notice",
    "kiro_crew.undelivered_call_watch",
    "kiro_crew.channel_host.card_notice",
    "kiro_crew.channel_host.reply_grant",
)
#: The first start of an app that nobody has used yet, on the gateway's side.
FIRST_START_OF_AN_APP = (
    "kiro_crew.apps.backend_settings_env",
    "kiro_crew.windows_lifetime_job",
)
#: The jobs that wait for a quiet page (``dashboard.quiet_queue``), or for half a minute or two.
HELD_JOBS = (
    "kiro_crew.apps.host_pods_sdk",
    "kiro_crew.apps.hosts_attach",
    "kiro_crew.apps.hosts_sdk",
    "kiro_crew.history_index_worker",
    "kiro_crew.history_vectors_fill",
    "kiro_crew.memory_self_repair",
    "kiro_crew.memory_startup_prebuild",
    "kiro_crew.notifications.agent_overrides_note",
    "kiro_crew.notifications.config_history_note",
    "kiro_crew.notifications.config_loss_notes",
    "kiro_crew.recall_pool",
)
#: A stop, a restart, an update installed at a start and the overnight one, and the
#: sign-in check of the request that asks for one.
THE_END = (
    "kiro_crew._durable_vouch",
    "kiro_crew.adaptive.controller",
    "kiro_crew.apps.pane_ports",
    "kiro_crew.apps.sandboxed_child_host",
    "kiro_crew.channel_host.auto_boot",
    "kiro_crew.channel_host.boot",
    "kiro_crew.channel_host.bot_messaging",
    "kiro_crew.channel_host.bot_messaging_boot",
    "kiro_crew.cloud.host_pod_transport",
    "kiro_crew.computer_use.display_awake",
    "kiro_crew.connected_computers.broker",
    "kiro_crew.connected_computers.disable",
    "kiro_crew.connections.warm",
    "kiro_crew.dashboard.goal_reminder",
    "kiro_crew.dashboard.mcp_subscription_switches",
    "kiro_crew.dashboard.pending_restart",
    "kiro_crew.dashboard.stale_wake",
    "kiro_crew.dashboard.stop_report_hold",
    "kiro_crew.diag.recorder",
    "kiro_crew.eventlog_hooks",
    "kiro_crew.kas_workflows.launch_setting",
    "kiro_crew.kas_workflows.router",
    "kiro_crew.kas_workflows.wire",
    "kiro_crew.mcp_gateway.overlay_refresh",
    "kiro_crew.memory_graph_service",
    "kiro_crew.platform.desktop_installer_update",
    "kiro_crew.platform.policy_distribution",
    "kiro_crew.platform.update_channel_move",
    "kiro_crew.platform.wheel_apply",
    "kiro_crew.platform.wheel_engine",
    "kiro_crew.slack.restart_in_place",
    "kiro_crew.slack.sent_log",
    "kiro_crew.stt.session",
    "kiro_crew.subagent_restart_resume",
)
MODULES = (
    BEHIND_READY
    + END_OF_START
    + EACH_AGENT
    + REST_OF_A_TURN
    + FIRST_START_OF_AN_APP
    + HELD_JOBS
    + THE_END
)


def _wanted() -> tuple[str, ...]:
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return MODULES
    # What the same paths ask for with the fabric on.
    return (
        *MODULES,
        "kiro_crew.acp.fabric_kas_hook_coverage",
        "kiro_crew.agent_budget",
        "kiro_crew.cpu_lane",
        "kiro_crew.dashboard.cautious_boot_fabric",
        "kiro_crew.dashboard.memory_guard_report",
        "kiro_crew.dashboard.setup_failure_report",
        "kiro_crew.dashboard.tool_rows_fabric",
        "kiro_crew.dashboard.turn_order_fabric",
        "kiro_crew.dashboard.worker_recovery",
        "kiro_crew.learned_throttle_cap",
        "kiro_crew.limits_off",
        "kiro_crew.slack.mcp_broker_early_fabric",
        "kiro_crew.slack.mcp_broker_fabric",
        "kiro_crew.turn_facts_fabric",
    )


def _imported(name: str) -> bool:
    try:
        import_module(name)
    except Exception:  # noqa: BLE001 -- its own user meets the error, as without this
        return False
    return True


def _named(failed: list[str]) -> list[str]:
    if failed:
        logger.warning("Could not load ahead of their first use: %s", ", ".join(failed))
    return failed


def load() -> list[str]:
    """Import :data:`MODULES` now; the names that failed. One costs only itself."""
    return _named([name for name in _wanted() if not _imported(name)])


async def load_after_start(state: DashboardState | None, stop: _StopSignal) -> None:
    """:func:`load` once the saved chats are back, or :data:`CHATS_WAIT_S` after ready.

    Not later in a home with many chats: the rest of the start waits for the last of them,
    and it is the first to need this. On the event loop, which is free between two modules,
    like the imports of the start that still runs beside it: on a thread of its own, two
    halves of an import cycle could each meet the other half loaded.
    """
    from kiro_crew.dashboard import tab_restore

    try:
        chats = tab_restore.wait_until_over(state, stop)
        if await asyncio.wait_for(chats, CHATS_WAIT_S) != tab_restore.DONE:
            return  # the gateway ends, and its files are there
    except asyncio.TimeoutError:
        pass
    failed = []
    for name in _wanted():
        if not _imported(name):
            failed.append(name)
        await asyncio.sleep(0)
    _named(failed)
