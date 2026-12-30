"""Entries and a vault for the shared-connection tests. Plain module, never collected."""

from __future__ import annotations

import sys
from typing import Any

from kiro_crew import bot_channels
from kiro_crew.channel_host import settings

#: What the vault holds: three references to one app's tokens, and another app's.
VAULT = {
    "momo-bot": "xoxb-one-app-bot-value",
    "momo-app": "xapp-one-app-app-value",
    "nana-bot": "xoxb-one-app-bot-value",
    "nana-app": "xapp-one-app-app-value",
    "pipi-bot": "xoxb-one-app-bot-value",
    "pipi-app": "xapp-one-app-app-value",
    "other-bot": "xoxb-other-app-bot-value",
    "other-app": "xapp-other-app-app-value",
}
TOKENS = sorted(set(VAULT.values()))
MOMO_CHANNEL, NANA_CHANNEL = "C0MOMO", "C0NANA"
DIRECT = "D0DIRECT"


def resolve(env: dict[str, str]) -> dict[str, str]:
    """*env* with each ``secret://`` reference read from :data:`VAULT`."""
    return {
        k: VAULT[v.removeprefix("secret://")] if v.startswith("secret://") else v
        for k, v in env.items()
    }


def entry(
    bot: str,
    conversations: list[str] | None = None,
    *,
    tokens: str = "",
    senders: tuple[str, ...] = ("U1",),
    app_tokens: str = "",
) -> dict[str, Any]:
    """Bot *bot*'s own entry, as the Bots page writes it: one entry, one Bot.

    *tokens* names whose vault references it holds (its own by default), and
    *app_tokens* whose app-level token, when that differs.
    """
    grant: dict[str, Any] = {"bot": bot.capitalize(), "allow_senders": list(senders)}
    if conversations:
        grant["allow_conversations"] = conversations
    return {
        "command": [sys.executable, "-P", "-m", "kirocrew_channel_slack"],
        "env": {
            "CHANNEL_REAL": "1",
            "SLACK_BOT_TOKEN": f"secret://{tokens or bot}-bot",
            "SLACK_APP_TOKEN": f"secret://{app_tokens or tokens or bot}-app",
        },
        "account": bot,
        "channel_type": "slack",
        "managed_by": bot_channels.MANAGED_BY,
        "bots": {bot: grant},
    }


def specs(servers: dict[str, Any]) -> list[settings.ServerSpec]:
    return settings.parse_servers(servers)
