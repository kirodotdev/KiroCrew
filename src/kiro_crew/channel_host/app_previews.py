"""Which chat apps' channel servers this gateway runs, and which entries it holds back.

Each chat app's servers have their own Feature Preview: Slack's is the host's own
switch (``boot.PREVIEW_NAME``, ``slack_v2``), WeCom's is ``wecom_v2``. A chat app not
named in :data:`APP_PREVIEWS` follows Slack's, as every entry did before WeCom had one.
Each requires ``mcp_events`` (``config.sections_dashboard.FEATURE_PREVIEW_REQUIRES``).

An entry is also held back when it would share one WeCom AI bot with the built-in
WeCom channel, or with another Bot's WeCom entry: WeCom keeps one live connection
per bot, so the two would take the bot from each other. The Bots page says which,
and what to do.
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
SAME_BOT_TWICE = "same_bot_twice"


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
    specs: Collection[ServerSpec],
    on: frozenset[str],
    host_preview: str,
    orch: Any,
    running: Collection[str] = (),
) -> dict[str, str]:
    """``{entry name: why}`` for each of *specs* the host does not start now. Blocking.

    Of two entries on one WeCom AI bot, the one in *running* keeps it, so a save never
    takes the bot from the Bot that has it; else the first by name.
    shortcut: a restart forgets who ran, so name order decides then; keep a record of
    the owner if that ever matters."""
    builtin_bot = str(getattr(orch, "_wecom_bot_id", "") or "")
    builtin_on = bool(getattr(orch, "_wecom_enabled", False)) and bool(builtin_bot)
    held: dict[str, str] = {}
    #: WeCom bot id -> the entry that runs it: one connection per AI bot.
    taken: dict[str, str] = {}
    for spec in sorted(specs, key=lambda s: (s.name not in running, s.name)):
        member = spec.policy_member
        bot_id = _bot_id(spec.env) if member == "wecom" else ""
        if preview_for(member, host_preview) not in on:
            held[spec.name] = PREVIEW_OFF
        elif member == "wecom" and bot_id and bot_id in taken:
            # A second Bot on one WeCom AI bot would take it from the first, in every
            # Slack transport: it is refused, never grouped (``grouping.NEVER_GROUPED``).
            held[spec.name] = SAME_BOT_TWICE
            logger.warning(
                "channel host: not starting %s: %s already uses the same WeCom AI bot; "
                "give each Bot its own",
                spec.name,
                taken[bot_id],
            )
        elif member == "wecom" and builtin_on and bot_id == builtin_bot:
            held[spec.name] = BUILTIN_SAME_BOT
            logger.warning(
                "channel host: not starting %s: the built-in WeCom channel uses the same AI "
                "bot, and WeCom keeps one connection per bot; give it another bot or turn "
                "the built-in WeCom off",
                spec.name,
            )
        elif bot_id:
            taken[bot_id] = spec.name
    return held
