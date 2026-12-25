"""Which chat apps' channel servers this gateway runs, and which entries it holds back.

Each chat app's servers have their own Feature Preview: Slack's is the host's own
switch (``boot.PREVIEW_NAME``, ``slack_v2``), WeCom's is ``wecom_v2``. A chat app not
named in :data:`APP_PREVIEWS` follows Slack's, as every entry did before WeCom had one.
Each requires ``mcp_events`` (``config.sections_dashboard.FEATURE_PREVIEW_REQUIRES``).

An entry is also held back when it would share one WeCom AI bot with the built-in
WeCom channel: WeCom keeps one live connection per bot, so the two would take the
bot from each other. The Bots page says which, and what to do.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.channel_host.settings import ServerSpec

logger = logging.getLogger(__name__)

#: ``channel_type`` -> its servers' Feature Preview, when not Slack's.
APP_PREVIEWS = {"wecom": "wecom_v2"}
#: Why an entry is held back, as the Bots page reads it.
PREVIEW_OFF = "preview_off"
BUILTIN_SAME_BOT = "builtin_same_bot"


def wecom_owner(user_id: str, workspace: str, entry_owner: str) -> bool:
    """Whether a WeCom sender is the Crew owner: the owner id the Bot's own entry
    holds, on a message whose server proved the bot it signed in as (*workspace*).

    A WeCom user id names one person in one company, and an AI bot belongs to one
    company, so the id is matched as written. Words for the model only.
    """
    return bool(workspace) and bool(entry_owner) and user_id == entry_owner


def preview_for(member: str, host_preview: str) -> str:
    """The Feature Preview that runs *member*'s servers."""
    return APP_PREVIEWS.get(member, host_preview)


def previews_on(root: Any, host_preview: str) -> frozenset[str]:
    """The channel-server previews on and in force in *root*, as read at start."""
    from kiro_crew.edition_locks import preview_gate

    names = {host_preview, *APP_PREVIEWS.values()}
    return frozenset(n for n in names if preview_gate(n, root, logger))


def _bot_id(env: dict[str, str]) -> str:
    """The WeCom bot id an entry signs in as; a ``secret://`` reference is read. Blocking."""
    value = env.get("WECOM_BOT_ID", "")
    if not value.startswith("secret://"):
        return value
    from kiro_crew.config.paths import data_home
    from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris

    try:
        return resolve_secret_uris({"WECOM_BOT_ID": value}, data_home(), subject="channel server")[
            0
        ].get("WECOM_BOT_ID", "")
    except Exception:
        # Unreadable: the server cannot sign in either, so there is no clash to name.
        return ""


def held_back(
    specs: Collection[ServerSpec], on: frozenset[str], host_preview: str, orch: Any
) -> dict[str, str]:
    """``{entry name: why}`` for each of *specs* the host does not start now. Blocking."""
    builtin_bot = str(getattr(orch, "_wecom_bot_id", "") or "")
    builtin_on = bool(getattr(orch, "_wecom_enabled", False)) and bool(builtin_bot)
    held: dict[str, str] = {}
    for spec in specs:
        member = spec.policy_member
        if preview_for(member, host_preview) not in on:
            held[spec.name] = PREVIEW_OFF
        elif member == "wecom" and builtin_on and _bot_id(spec.env) == builtin_bot:
            held[spec.name] = BUILTIN_SAME_BOT
            logger.warning(
                "channel host: not starting %s: the built-in WeCom channel uses the same AI "
                "bot, and WeCom keeps one connection per bot; give it another bot or turn "
                "the built-in WeCom off",
                spec.name,
            )
    return held
