"""Route registration for notifications, restart, update, search, app platform and builtin apps.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

import importlib
import logging
import os

from aiohttp import web

# A restart asks ``stop_report_hold`` what a queue holds, when an installer may have removed
# the files this gateway runs from, so it is loaded with the restart's route.
import kiro_crew.dashboard.stop_report_hold  # noqa: F401
from kiro_crew.apps.builtin_unavailable import record_unavailable_builtin
from kiro_crew.apps.builtins import BUILTIN_NAMES
from kiro_crew.apps.routes import register_app_routes
from kiro_crew.constants import env_flag_enabled
from kiro_crew.dashboard import app_token_denials, handlers, handlers_hosts_attach
from kiro_crew.dashboard.handlers import agent_plugins_list
from kiro_crew.dashboard.handlers import automations as automations_handlers
from kiro_crew.dashboard.handlers import gateway_cutover as gateway_cutover_handlers
from kiro_crew.dashboard.handlers import redaction as redaction_handlers
from kiro_crew.dashboard.handlers import restart_gate as restart_gate_handlers
from kiro_crew.dashboard.handlers import webhook_connections
from kiro_crew.dashboard.handlers.deny_scope_route import api_denied_commands_scope
from kiro_crew.dashboard.handlers.remote_control import (
    api_remote_control_get,
    api_remote_control_put,
)
from kiro_crew.dashboard.handlers.sel_failures import api_sel_recurring_failures
from kiro_crew.dashboard.handlers.soft_confirm_rows import (
    api_soft_confirm_all,
    api_soft_confirm_allows,
    api_soft_confirm_list,
    api_soft_confirm_toggle,
)
from kiro_crew.dashboard.handlers.tunnel import api_tunnel_status
from kiro_crew.dashboard.token_auth_paths import AGENT_HOOK_STATUS_PATH, SEND_HOOK_PATH
from kiro_crew.edition_locks import local_enable_locked

_log = logging.getLogger(__name__)

#: The ``BUILTIN_NAMES`` packages whose wheel copy is released on this boot
#: (``builtin_adoption.released_builtin_packages``). ``start_dashboard`` sets it
#: off the event loop, after APPLY and before ``register_all``; absent, every
#: package registers as before.
RELEASED_BUILTIN_PACKAGES = web.AppKey("released_builtin_packages", frozenset)


async def _desktop_agent_opened(request: web.Request) -> web.StreamResponse:
    """The panel's answer to an ``open_in_app``. Its module loads with the first open, as the
    session tools' own routes do, never at gateway boot."""
    from kiro_crew.dashboard.handlers.desktop_agent_sessions_routes import (
        api_desktop_agent_opened,
    )

    return await api_desktop_agent_opened(request)


#: ``handlers.notification_inbox.PATH``, spelled here so registering the route imports
#: nothing (``test_notification_inbox_route`` checks the two agree).
NOTIFICATION_INBOX_PATH = "/api/notifications/inbox"


async def _lazy_notification_inbox(request: web.Request) -> web.Response:
    """The Smart notification inbox, imported on its first request.

    The setting is off by default, so the route's module graph stays off the gateway's
    boot path until a device reads it.
    """
    from kiro_crew.dashboard.handlers import notification_inbox

    return await notification_inbox.api_notification_inbox(request)


async def _voice_session(request: web.Request) -> web.StreamResponse:
    """The duplex voice routes' module, too, loads with the first request."""
    from kiro_crew.dashboard.handlers import desktop_agent_voice

    return await desktop_agent_voice.api_desktop_agent_voice(request)


async def _voice_provider_get(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers import desktop_agent_voice

    return await desktop_agent_voice.api_voice_provider_get(request)


async def _voice_provider_put(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers import desktop_agent_voice

    return await desktop_agent_voice.api_voice_provider_put(request)


def register(app: web.Application) -> None:
    """Register the system routes on *app*."""
    # Every trigger store, for the Automations tab (Feature Preview ``automations``).
    automations_handlers.register(app)
    # Blocked link cards: allowed hosts (Settings -> Security).
    app.router.add_get(
        "/api/redaction/allowed-hosts", redaction_handlers.api_redaction_allowed_hosts
    )
    app.router.add_post("/api/redaction/allowed-hosts", redaction_handlers.api_redaction_allow_host)
    app.router.add_delete(
        "/api/redaction/allowed-hosts", redaction_handlers.api_redaction_revoke_host
    )
    # Misc (notifications GET/clear and send-message via _register_mcp_routes)
    app.router.add_get("/api/notifications", handlers.api_notifications)
    app.router.add_delete("/api/notifications", handlers.api_notification_delete)
    app.router.add_post("/api/notifications/ack", handlers.api_notification_ack)
    app.router.add_post("/api/notifications/unack", handlers.api_notification_unack)
    app.router.add_post("/api/notifications/ack-all", handlers.api_notifications_ack_all)
    app.router.add_get("/api/notifications/channels", handlers.api_notification_channels)
    app.router.add_put(
        "/api/notifications/channels/settings", handlers.api_notification_channel_settings
    )
    app.router.add_get("/api/notifications/dnd", handlers.api_notification_dnd_get)
    app.router.add_put("/api/notifications/dnd", handlers.api_notification_dnd_put)
    # Smart notification's waiting list for a phone or another device: a literal
    # path, so it needs no place before a pattern.
    app.router.add_get(NOTIFICATION_INBOX_PATH, _lazy_notification_inbox)
    # Web Push (dashboard-user): browser subscription lifecycle + VAPID key.
    app.router.add_get("/api/notifications/push/vapid-public-key", handlers.api_vapid_public_key)
    app.router.add_post("/api/notifications/push/subscribe", handlers.api_push_subscribe)
    app.router.add_post("/api/notifications/push/unsubscribe", handlers.api_push_unsubscribe)
    app.router.add_get("/api/update/check", handlers.api_update_check)
    # A click in About: may fetch with the owner's own git config.
    app.router.add_post("/api/update/check", handlers.api_update_check_now)
    app.router.add_get("/api/changelog", handlers.api_changelog)
    app.router.add_get("/api/releases", handlers.api_releases)
    app.router.add_post("/api/update", handlers.api_update_apply)
    app.router.add_get("/api/update/auto", handlers.api_update_auto_pin)
    app.router.add_post("/api/update/auto", handlers.api_update_auto)
    app.router.add_post("/api/update/channel", handlers.api_update_channel)
    # A terminal `kirocrew update` on a git checkout pokes this so the running
    # gateway drops its stale update verdict and re-checks now, instead of the
    # About badge waiting up to 12h for the next poll. Self-authenticates over
    # loopback + the local secret (the token-auth middleware lets the POST
    # through via its method-scoped bypass), like /api/logout.
    app.router.add_post("/api/update/revalidate", handlers.api_update_revalidate)
    app.router.add_post("/api/update/cancel", handlers.api_update_cancel)
    # In-app wheel update step-up (RFC OQ7): the SPA arms, only the host
    # approves. Arm/status are ordinary authenticated routes; approve
    # additionally requires the nonce written to the data home, which a
    # remote dashboard bearer cannot read.
    app.router.add_post("/api/update/arm", handlers.api_update_arm)
    app.router.add_get("/api/update/arm", handlers.api_update_arm_status)
    # Declining a packaged-app request. SPA-callable like arm: it removes a
    # nudge, grants nothing, and the side of the decision that says "no" must
    # not be the harder one to reach.
    app.router.add_delete("/api/update/arm", handlers.api_update_disarm)
    app.router.add_post("/api/update/approve", handlers.api_update_approve)
    # Restart with no update. Sibling of /api/update rather than a mode of it:
    # /api/update refuses every layout that is not a git checkout, while a
    # restart is valid everywhere and is how a wheel install picks up code a
    # terminal-run installer already replaced on disk.
    app.router.add_post("/api/restart", handlers.api_gateway_restart)
    # What a restart now would cut, restarting nothing: the desktop app's own
    # restart asks it before it stops the gateway.
    app.router.add_get("/api/restart", handlers.api_gateway_restart_census)
    # The idle check `kirocrew restart --when-idle` asks before restarting.
    # Host-only: a strict internal path, re-asserted by the handler.
    app.router.add_post("/api/restart/when-idle", restart_gate_handlers.api_restart_when_idle)
    # The live-target cutover and the pointer state and removal lease beside it
    # (handlers/gateway_cutover.py). The cutover is the machine owner's alone; the
    # other two answer only an app token holding the route's exact entry.
    gateway_cutover_handlers.register(app)
    # Attach a machine the owner already has for an app, list, check and detach it
    # (dashboard/handlers_hosts_attach.py): the machine owner's own session alone.
    handlers_hosts_attach.register(app)
    # The one step of an owner action card (dashboard/handlers/owner_actions.py): it runs
    # only as a step of that card, which the change-card hook admits for the owner alone.
    from kiro_crew.dashboard.handlers import owner_actions as owner_action_routes

    app.router.add_post("/api/owner-actions/perform", owner_action_routes.api_owner_action_perform)
    # Standing grants: listed and ended on the app's page, made only by a grant card.
    app.router.add_get("/api/owner-actions/grants", owner_action_routes.api_owner_action_grants)
    app.router.add_post("/api/owner-actions/grants", owner_action_routes.api_owner_action_grant)
    app.router.add_post(
        "/api/owner-actions/grants/revoke", owner_action_routes.api_owner_action_revoke
    )
    # Only expose the simulation endpoint in dev/debug environments. Both are local
    # developer switches, which an LTS build ignores (RFC D3).
    _is_dev_env = os.environ.get("KIROCREW_HOME", "").endswith("-dev")
    if (_is_dev_env or env_flag_enabled("KIROCREW_DEV_MODE")) and not local_enable_locked(
        "developer_mode"
    ):
        app.router.add_post("/api/update/simulate", handlers.api_update_simulate)
    app.router.add_get("/api/sessions", handlers.api_sessions)
    app.router.add_delete("/api/sessions", handlers.api_sessions_clear)
    app.router.add_get("/api/sessions/memory", handlers.api_sessions_memory)
    app.router.add_get("/api/sessions/health", handlers.api_sessions_health)
    app.router.add_get("/api/sessions/usage", handlers.api_sessions_usage)
    # The account modal's Refresh button: runs the same free API-then-/usage
    # refresh the timer runs, now. The handler applies the kiro-unverified check
    # the GET applies and refuses a second refresh while one is in flight (409).
    app.router.add_post("/api/sessions/usage/refresh", handlers.api_sessions_usage_refresh)
    # Durable task queue + capacity view. The literal /summary is registered
    # before the /{task_id} pattern for the same reason /sessions/search is.
    app.router.add_get("/api/tasks", handlers.api_tasks_list)
    app.router.add_get("/api/tasks/summary", handlers.api_tasks_summary)
    app.router.add_get("/api/tasks/{task_id}", handlers.api_task_detail)
    app.router.add_get("/api/tasks/{task_id}/timeline", handlers.api_task_timeline)
    app.router.add_post("/api/tasks/{task_id}", handlers.api_task_action)
    app.router.add_post("/api/tasks/{task_id}/cancel", handlers.api_task_cancel)
    app.router.add_get("/api/usage/kiro", handlers.api_kiro_usage)
    app.router.add_get("/api/usage/wrapped", handlers.api_usage_wrapped)
    app.router.add_get("/api/usage", handlers.api_usage)
    app.router.add_get("/api/usage/series", handlers.api_usage_series)
    app.router.add_get("/api/telemetry/startup", handlers.api_telemetry_startup)
    app.router.add_get("/api/telemetry/context-trace", handlers.api_context_trace)
    app.router.add_get("/api/telemetry/prompt-as-sent", handlers.api_prompt_as_sent)
    app.router.add_get("/api/usage/turns", handlers.api_usage_turns)
    app.router.add_get("/api/wakatime/stats", handlers.api_wakatime_stats)
    app.router.add_get("/api/wakatime/export", handlers.api_wakatime_export)
    app.router.add_post("/api/wakatime/oauth/authorize", handlers.api_wakatime_oauth_authorize)
    app.router.add_get("/api/wakatime/oauth/callback", handlers.api_wakatime_oauth_callback)
    app.router.add_post("/api/wakatime/oauth/disconnect", handlers.api_wakatime_oauth_disconnect)
    app.router.add_get("/api/wakatime/oauth/status", handlers.api_wakatime_oauth_status)
    app.router.add_get("/api/telemetry/beacon", handlers.api_beacon_status)
    app.router.add_get("/api/telemetry/collection", handlers.api_collection_status)
    # Owner-only, closed one-field body, no disk write (handlers/telemetry_ui_control.py).
    app.router.add_post("/api/telemetry/ui-control", handlers.api_ui_control_clicked)
    # Owner-only, 256-byte closed body, no disk write (handlers/telemetry_app_view.py).
    app.router.add_post("/api/telemetry/app-view", handlers.api_app_view)
    # Owner-only, closed two-field body, no disk write (handlers/telemetry_onboarding_step.py).
    app.router.add_post("/api/telemetry/onboarding-step", handlers.api_onboarding_step)
    app.router.add_get("/api/tailnet/status", handlers.api_tailnet_status)
    # Mobile access: a LIVE probe (the status route above reports the startup
    # value) plus setup/publish/withdraw mutations and the QR mint. Registered
    # here rather than in a tailnet-specific module because these share the
    # system routes' owner.
    app.router.add_get("/api/tailnet/mobile", handlers.api_tailnet_mobile_status)
    app.router.add_post("/api/tailnet/mobile/configure", handlers.api_tailnet_mobile_configure)
    app.router.add_post(
        "/api/tailnet/mobile/clear-overrides", handlers.api_tailnet_mobile_clear_overrides
    )
    app.router.add_post("/api/tailnet/mobile/publish", handlers.api_tailnet_mobile_publish)
    app.router.add_post("/api/tailnet/mobile/unpublish", handlers.api_tailnet_mobile_unpublish)
    app.router.add_post("/api/tailnet/mobile/qr", handlers.api_tailnet_mobile_qr)
    app.router.add_post("/api/sessions/restart", handlers.api_sessions_restart)
    # NOTE: /search must be registered before /{key} to avoid the path param catching "search"
    app.router.add_get("/api/sessions/search", handlers.api_sessions_search)
    app.router.add_get("/api/sessions/search/messages", handlers.api_sessions_search_messages)
    app.router.add_post("/api/sessions/summarize", handlers.api_sessions_summarize)
    # Two segments, so /{key} (a single segment) cannot catch it — but registered
    # ahead of /{key} anyway, matching the ordering discipline the note above sets.
    app.router.add_get("/api/sessions/clearable/count", handlers.api_sessions_clearable_count)
    app.router.add_get("/api/sessions/{key}", handlers.api_session_detail)
    app.router.add_get("/api/sessions/{key}/meta", handlers.api_session_meta)
    app.router.add_delete("/api/sessions/{key}", handlers.api_session_delete)
    app.router.add_get("/api/logs", handlers.api_logs)
    app.router.add_get("/api/logs/level", handlers.api_log_level_get)
    app.router.add_post("/api/logs/level", handlers.api_log_level)
    app.router.add_get("/api/sel/events", handlers.api_sel_events)
    app.router.add_get("/api/sel/recurring-failures", api_sel_recurring_failures)
    app.router.add_get("/api/sel/verify", handlers.api_sel_verify)
    app.router.add_get("/api/security/stats", handlers.api_security_stats)
    app.router.add_get("/api/security/posture", handlers.api_security_posture)
    app.router.add_get("/api/security/denied-commands", handlers.api_denied_commands_list)
    app.router.add_get("/api/security/soft-confirm", api_soft_confirm_list)
    app.router.add_patch("/api/security/soft-confirm/{id}", api_soft_confirm_toggle)
    app.router.add_patch("/api/security/soft-confirm-all", api_soft_confirm_all)
    app.router.add_patch("/api/security/soft-confirm-allows", api_soft_confirm_allows)
    app.router.add_patch(
        "/api/security/denied-commands/disable-all", handlers.api_denied_commands_disable_all
    )
    app.router.add_patch(
        "/api/security/denied-commands/builtins/{id}", handlers.api_denied_command_builtin_toggle
    )
    app.router.add_patch("/api/security/denied-commands/scope", api_denied_commands_scope)
    app.router.add_post("/api/security/denied-commands/user", handlers.api_denied_command_user_add)
    app.router.add_patch(
        "/api/security/denied-commands/user/{id}", handlers.api_denied_command_user_toggle
    )
    app.router.add_delete(
        "/api/security/denied-commands/user/{id}", handlers.api_denied_command_user_delete
    )
    # Owner review of a hand-edited sealed keystone file: owner-gated, CSRF-guarded,
    # never reachable by an agent or MCP tool (handlers/config_pending.py).
    app.router.add_get("/api/security/config-pending", handlers.api_config_pending_list)
    app.router.add_post(
        "/api/security/config-pending/{leaf}/apply", handlers.api_config_pending_apply
    )
    app.router.add_post(
        "/api/security/config-pending/{leaf}/discard", handlers.api_config_pending_discard
    )
    # Put back the settings from before something else took Bots out of config.json:
    # machine owner only, never reachable by an agent or MCP tool (handlers/bots_missing.py).
    app.router.add_get("/api/security/bots-missing", handlers.api_bots_missing)
    app.router.add_post("/api/security/bots-missing/put-back", handlers.api_bots_missing_put_back)
    app.router.add_post("/api/security/bots-missing/undo", handlers.api_bots_missing_undo)
    app.router.add_post("/api/security/bots-missing/keep", handlers.api_bots_missing_keep)
    # Per-app third-party execution grants (Settings > Security opt-IN). The
    # blanket flag is a PUT on a fixed sub-path; grant/revoke are POST/DELETE on
    # {name}, so the two never collide on method+path.
    app.router.add_get("/api/security/trusted-apps", handlers.api_trusted_apps_list)
    app.router.add_put("/api/security/trusted-apps/allow-all", handlers.api_trusted_apps_allow_all)
    app.router.add_post("/api/security/trusted-apps/{name}", handlers.api_trusted_app_grant)
    app.router.add_delete("/api/security/trusted-apps/{name}", handlers.api_trusted_app_revoke)
    app.router.add_get("/api/security/trusted-registries", handlers.api_trusted_registries_list)
    app.router.add_post("/api/security/trusted-registries", handlers.api_trusted_registry_grant)
    app.router.add_post(
        "/api/security/trusted-registries/revoke", handlers.api_trusted_registry_revoke
    )
    # Per-tool "Always allow" grants: the MCP tool list's toggle and the
    # approval card's "Always allow this tool" (dashboard.always_allow_tool).
    app.router.add_get("/api/security/tool-grants", handlers.api_tool_grants_list)
    app.router.add_post("/api/security/tool-grants", handlers.api_tool_grant_add)
    app.router.add_post("/api/security/tool-grants/remove", handlers.api_tool_grant_remove)
    # Read-only governance policy viewer — effective Level-1 ∩ Level-2 ceiling
    # across every governed scope (no write path; the ceiling is file-authored).
    app.router.add_get("/api/governance/policy", handlers.api_governance_policy)

    # Computer use (Settings > Computer Use). Browser-called and cookie-authed,
    # like the browser-config pair — deliberately NOT in
    # ``_STRICT_INTERNAL_API_PATHS``. The machine-only ``invoke`` leg IS in that
    # set and is registered in ``_register_mcp_routes``.
    app.router.add_get("/api/computer-use/config", handlers.api_computer_use_config_get)
    app.router.add_put("/api/computer-use/config", handlers.api_computer_use_config_save)
    # The setup document behind the first-use dialog: same trust model, owner only.
    app.router.add_get("/api/computer-use/setup", handlers.api_computer_use_setup_get)
    app.router.add_post("/api/computer-use/setup", handlers.api_computer_use_setup_post)
    # The owner's live stream of the window the agent drives: the machine owner's
    # alone, refused to teammates by path (``handlers/computer_use_live.py``). The hub
    # sends only to host-owner sockets and stops with the app.
    app.router.add_post(
        "/api/computer-use/live/visibility", handlers.api_computer_use_live_visibility
    )
    app.router.add_post("/api/computer-use/live/ack", handlers.api_computer_use_live_ack)
    handlers.bind_computer_use_live_hub(app)
    # The owner's desktop agent panel (macOS): the machine owner's own session only,
    # refused to teammates by path and 404 off macOS
    # (``handlers/computer_use_desktop_agent.py``).
    app.router.add_get("/api/computer-use/desktop-agent", handlers.api_desktop_agent_read)
    app.router.add_post("/api/computer-use/desktop-agent/summon", handlers.api_desktop_agent_summon)
    app.router.add_post("/api/computer-use/desktop-agent/ask", handlers.api_desktop_agent_ask)
    app.router.add_post("/api/computer-use/desktop-agent/stop", handlers.api_desktop_agent_stop)
    app.router.add_post("/api/computer-use/desktop-agent/pause", handlers.api_desktop_agent_pause)
    app.router.add_post("/api/computer-use/desktop-agent/resume", handlers.api_desktop_agent_resume)
    app.router.add_post(
        "/api/computer-use/desktop-agent/panel-input", handlers.api_desktop_agent_panel_input
    )
    app.router.add_post(
        "/api/computer-use/desktop-agent/addressed", handlers.api_desktop_agent_addressed
    )
    app.router.add_post("/api/computer-use/desktop-agent/opened", _desktop_agent_opened)
    # The duplex voice session and its provider, same gate (``handlers/desktop_agent_voice.py``).
    app.router.add_get("/api/computer-use/desktop-agent/voice", _voice_session)
    app.router.add_get("/api/computer-use/desktop-agent/voice-provider", _voice_provider_get)
    app.router.add_put("/api/computer-use/desktop-agent/voice-provider", _voice_provider_put)
    # System Settings' window frame for the permission guide, under the same gate
    # (``handlers/computer_use_settings_window.py``).
    app.router.add_get(
        "/api/computer-use/desktop-agent/settings-window",
        handlers.api_desktop_agent_settings_window,
    )
    handlers.bind_desktop_agent(app)

    # Paid-AWS-service consent (Settings > Voice). Browser-called and
    # cookie-authed like the computer-use pair above, and for the same reason:
    # this is the operator's out-of-band surface for an authorization the agent
    # must not be able to grant itself.
    app.router.add_get("/api/aws/consent", handlers.api_aws_consent_get)
    app.router.add_post("/api/aws/consent", handlers.api_aws_consent_post)
    app.router.add_delete("/api/aws/consent", handlers.api_aws_consent_delete)
    # Agent Plugins list (Customize > Kiro Powers). Read-only and owner-gated in
    # the handler: it names each plugin's stdio server commands. There is
    # no write route; turning a plugin on is held (agent-plugins spec §6).
    app.router.add_get("/api/agent-plugins", agent_plugins_list.api_agent_plugins_get)
    # SSH_AUTH_SOCK forward consent: the same one-act grant / revoke shape as the
    # AWS consent above, owner-gated in the handler.
    app.router.add_get("/api/ssh-agent/consent", handlers.api_ssh_agent_consent_get)
    app.router.add_post("/api/ssh-agent/consent", handlers.api_ssh_agent_consent_post)
    app.router.add_delete("/api/ssh-agent/consent", handlers.api_ssh_agent_consent_delete)
    # Project AWS profile binding (the composer's project chip). Owner-gated in
    # the handler and browser-called like the consent pair: which account an
    # agent's AWS commands reach by default is the operator's choice.
    app.router.add_get("/api/aws/project-profile", handlers.api_aws_project_profile_get)
    app.router.add_put("/api/aws/project-profile", handlers.api_aws_project_profile_put)
    # Decision-seam consent (Settings > Developer > Feature Previews). Owner-gated
    # in the handler and browser-called like the AWS pair above, for the same
    # reason: it is the operator's out-of-band surface for an egress
    # authorization the agent must not be able to grant itself.
    app.router.add_get("/api/decisions/consent", handlers.api_decisions_consent_get)
    app.router.add_put("/api/decisions/consent", handlers.api_decisions_consent_put)
    # Which System One server the seam asks: hosted Jev, a local preset or a SageMaker
    # endpoint. Owner-gated in the handler and the only dashboard writer of
    # `decisions.provider.*`.
    app.router.add_get("/api/decisions/provider", handlers.api_decisions_provider_get)
    app.router.add_put("/api/decisions/provider", handlers.api_decisions_provider_put)
    # One fixed question to a SageMaker endpoint the owner typed; writes nothing.
    app.router.add_post(
        "/api/decisions/provider/sagemaker-test", handlers.api_decisions_provider_sagemaker_test
    )
    app.router.add_get(
        "/api/decisions/local-models/status", handlers.api_decisions_local_model_status
    )
    app.router.add_delete(
        "/api/decisions/local-models/{id}", handlers.api_decisions_local_model_delete
    )
    # The decision strip's own pair, owner-gated in the same handler module: a
    # verdict on one turn (a WRITE of the decision log) and the folded report the
    # strip's tooltip reads. Browser-called by the chat surface, like the consent
    # pair above.
    app.router.add_post("/api/decisions/feedback", handlers.api_decisions_feedback)
    # Credential-redaction switch. Owner-gated in the handler: its only
    # legitimate caller is the owner's browser.
    app.router.add_get("/api/security/credential-redaction", handlers.api_credential_redaction_get)
    app.router.add_put("/api/security/credential-redaction", handlers.api_credential_redaction_put)
    # MCP safety switches, owner-gated in the handler like the redaction switch.
    app.router.add_get("/api/security/safety-switches", handlers.api_safety_switches_get)
    app.router.add_put("/api/security/safety-switches", handlers.api_safety_switches_put)
    app.router.add_get("/api/project-hooks/consent", handlers.api_project_hooks_consent_get)
    app.router.add_put("/api/project-hooks/consent", handlers.api_project_hooks_consent_put)
    # MCP message-body fields. Owner-gated in the handler, and the only writer of
    # ``mcp_body_fields.json``; no MCP tool reaches it.
    app.router.add_get("/api/security/mcp-body-fields", handlers.api_mcp_body_fields_get)
    app.router.add_post("/api/security/mcp-body-fields", handlers.api_mcp_body_fields_add)
    app.router.add_delete("/api/security/mcp-body-fields", handlers.api_mcp_body_fields_remove)
    app.router.add_post("/api/security/redacted-value", handlers.api_owner_value_reveal)
    app.router.add_get("/api/approvals", handlers.api_approvals)
    app.router.add_post("/api/approvals/{id}/{action}", handlers.api_approval_resolve)

    # Local token bootstrap (file-based secret auth in handler, bypasses middleware)
    app.router.add_get("/api/token/local", handlers.api_token_local)

    # Tunnel status
    app.router.add_get("/api/tunnel/status", api_tunnel_status)
    # Personal Remote Control: the setting, its notice and one-click off. Owner-only.
    app.router.add_get("/api/remote-control", api_remote_control_get)
    app.router.add_put("/api/remote-control", api_remote_control_put)

    # Session revocation (called by `kirocrew logout` CLI)
    app.router.add_post("/api/logout", handlers.api_logout)
    # One link's revocation (`kirocrew logout --link`): its own route, so a gateway
    # that predates it answers 404 instead of revoking every session.
    app.router.add_post("/api/logout/link", handlers.api_logout_link)
    app.router.add_post("/api/shutdown", handlers.api_shutdown)

    # Webhook hooks (external triggers)
    app.router.add_post("/api/hooks/agent", handlers.api_hooks_agent)
    app.router.add_get(AGENT_HOOK_STATUS_PATH, handlers.api_hooks_agent_status)
    app.router.add_post(SEND_HOOK_PATH, webhook_connections.api_hooks_send)

    # App Platform
    register_app_routes(app)

    # Built-in app routes — register at startup (handlers check enabled state).
    # A released package (its app adopted from its own repository, or uninstalled
    # after that) registers nothing: its routes, and its on_startup/on_cleanup
    # callbacks, would otherwise serve beside the app that owns the name.
    _released = app.get(RELEASED_BUILTIN_PACKAGES, frozenset())
    for _builtin_name in BUILTIN_NAMES:
        if _builtin_name in _released:
            continue
        try:
            _mod = importlib.import_module(f"kiro_crew.apps.builtins.{_builtin_name}")
            # A package may serve ``register_routes`` through a lazy module
            # ``__getattr__`` that imports its routes file on first access, so the
            # lookup reads files too and belongs inside the same guard.
            _register = getattr(_mod, "register_routes", None)
        except ModuleNotFoundError as exc:
            if exc.name != f"kiro_crew.apps.builtins.{_builtin_name}":
                raise
            continue
        except OSError as exc:
            # One optional app whose files cannot be READ -- an endpoint security
            # agent denying a path, a damaged install -- must not take the gateway,
            # the dashboard and every session down with it. Its routes stay
            # unregistered and the reason is logged; every other app still loads.
            # Only the import and the ``register_routes`` lookup are guarded: an
            # error while registering routes would leave the app half-registered,
            # so it still aborts boot.
            _log.warning(
                "built-in app %r is unavailable: reading it failed (%s: %s); its routes "
                "are not registered and the gateway continues without it",
                _builtin_name,
                type(exc).__name__,
                exc,
            )
            # The App Store reads this to show the app as unavailable, with why.
            record_unavailable_builtin(app, _builtin_name, exc)
            continue
        if _register is not None:
            _register(app)

    # App token exchange (App Kit §5.1 — must be before auth middleware bypass)
    app.router.add_post("/api/apps/{name}/token", handlers.api_app_token)
    # Refusals it is still counting are written before the process exits.
    app_token_denials.install(app)
