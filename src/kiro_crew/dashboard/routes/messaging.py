"""Route registration for Slack and Teams settings, script hooks, inbound webhook management.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import handlers, slack_shared_access
from kiro_crew.dashboard.handlers import event_watches, webhook_connections


def register(app: web.Application) -> None:
    """Register the messaging routes on *app*."""
    # Slack settings (dashboard-only, NOT in _register_mcp_routes: that set is
    # also mounted on the token-less API-only server, and these endpoints
    # write credentials / expose config state, so they must sit behind the
    # dashboard's token auth in addition to the direct-local write gate).
    app.router.add_get("/api/slack/config", handlers.api_slack_config_get)
    app.router.add_put("/api/slack/config", handlers.api_slack_config_save)
    app.router.add_post("/api/slack/reconnect", handlers.api_slack_reconnect)
    app.router.add_get("/api/slack/owner-claim", handlers.api_slack_owner_claim_get)
    app.router.add_post("/api/slack/owner-claim/start", handlers.api_slack_owner_claim_start)
    app.router.add_post("/api/slack/owner-claim/cancel", handlers.api_slack_owner_claim_cancel)
    app.router.add_post("/api/slack/owner-claim/confirm", handlers.api_slack_owner_claim_confirm)
    app.router.add_get("/api/slack/manifest", handlers.api_slack_manifest)
    app.router.add_get("/api/slack/manifest/status", handlers.api_slack_manifest_status)
    app.router.add_get("/api/slack/code-channel-agents", handlers.api_slack_code_channel_agents)
    slack_shared_access.register(app)
    app.router.add_get("/api/discord/config", handlers.api_discord_config_get)
    app.router.add_put("/api/discord/config", handlers.api_discord_config_save)
    app.router.add_get("/api/discord/intents", handlers.api_discord_intents_get)
    app.router.add_get("/api/telegram/config", handlers.api_telegram_config_get)
    app.router.add_put("/api/telegram/config", handlers.api_telegram_config_save)
    app.router.add_get("/api/webex/config", handlers.api_webex_config_get)
    app.router.add_put("/api/webex/config", handlers.api_webex_config_save)
    app.router.add_get("/api/imessage/config", handlers.api_imessage_config_get)
    app.router.add_put("/api/imessage/config", handlers.api_imessage_config_save)
    app.router.add_get("/api/signal/config", handlers.api_signal_config_get)
    app.router.add_put("/api/signal/config", handlers.api_signal_config_save)
    app.router.add_get("/api/wecom/config", handlers.api_wecom_config_get)
    app.router.add_put("/api/wecom/config", handlers.api_wecom_config_save)
    app.router.add_get("/api/feishu/config", handlers.api_feishu_config_get)
    app.router.add_put("/api/feishu/config", handlers.api_feishu_config_save)
    app.router.add_post("/api/feishu/sdk/install", handlers.api_feishu_sdk_install)
    # Microsoft Teams: inbound Bot Framework webhook (self-authenticating via
    # JWT; exempt from the cookie gate) + read-only status for the settings UI.
    app.router.add_post("/api/messaging/teams", handlers.api_teams_activity)
    app.router.add_get("/api/teams/config", handlers.api_teams_config_get)
    app.router.add_put("/api/teams/config", handlers.api_teams_config_save)

    # Cross-channel: file a channel's already-existing conversations into its
    # configured session folder. One literal path shared by every channel panel,
    # with the namespace in the body -- deliberately NOT under "/api/channels/",
    # which the connections routes already own for a different kind of channel.
    app.router.add_post("/api/channel-folders/backfill", handlers.api_channel_folder_backfill)

    # Script Hooks
    app.router.add_get("/api/hooks", handlers.api_hooks)
    app.router.add_get("/api/kiro-hooks", handlers.api_kiro_hooks)
    app.router.add_post("/api/kiro-hooks/rescan", handlers.api_kiro_hooks_rescan)
    app.router.add_post("/api/hooks", handlers.api_hooks_create)
    app.router.add_put("/api/hooks/{hook_id}", handlers.api_hook_detail)
    app.router.add_delete("/api/hooks/{hook_id}", handlers.api_hook_detail)
    app.router.add_post("/api/hooks/{hook_id}/toggle", handlers.api_hook_toggle)
    app.router.add_post("/api/hooks/{hook_id}/test", handlers.api_hook_test)

    # Inbound webhook management (dashboard-authed — the webhook token itself
    # only ever authenticates POST /api/hooks/agent, never these).
    app.router.add_get("/api/webhooks", handlers.api_webhooks)
    app.router.add_post("/api/webhooks/tokens", handlers.api_webhook_token_create)
    app.router.add_patch("/api/webhooks/tokens/{token_id}", handlers.api_webhook_token_update)
    app.router.add_delete("/api/webhooks/tokens/{token_id}", handlers.api_webhook_token_delete)
    app.router.add_post(
        "/api/webhooks/tokens/{token_id}/rotate", webhook_connections.api_webhook_token_rotate
    )
    app.router.add_delete("/api/webhooks/contexts/{hook_id}", handlers.api_webhook_context_delete)
    app.router.add_post("/api/webhooks/test", handlers.api_webhook_test)
    app.router.add_post("/api/webhooks/switch", handlers.api_webhooks_switch)

    # Event watches: the owner's local polls that wake a chat or Bot.
    app.router.add_get("/api/watches", event_watches.api_watches)
    app.router.add_post("/api/watches", event_watches.api_watch_create)
    app.router.add_get("/api/watches/tools", event_watches.api_watch_tools)
    app.router.add_post("/api/watches/test", event_watches.api_watch_test)
    app.router.add_patch("/api/watches/{watch_id}", event_watches.api_watch_update)
    app.router.add_delete("/api/watches/{watch_id}", event_watches.api_watch_delete)
