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
from collections.abc import Collection, Mapping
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


def entry_bot_id(env: dict[str, str]) -> str:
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


def wecom_bot_user(servers: Mapping[str, Any], bot_id: str, skip: str) -> str:
    """The name of an entry in *servers* other than *skip* that signs in as WeCom
    *bot_id* (a ``secret://`` reference is read), or ``""``. Blocking."""
    for name, raw in sorted(servers.items()):
        # A hand-written entry with no channel_type runs as its name says (parse_server).
        if name == skip or not isinstance(raw, dict) or raw.get("channel_type", name) != "wecom":
            continue
        env = raw.get("env")
        if (
            isinstance(env, dict)
            and bot_id
            and entry_bot_id({str(k): str(v) for k, v in env.items()}) == bot_id
        ):
            return str(name)
    return ""


def held_back(
    specs: Collection[ServerSpec],
    on: frozenset[str],
    host_preview: str,
    orch: Any,
    running: Mapping[str, ServerSpec] | None = None,
    holders: dict[str, str] | None = None,
    started: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """``{entry name: why}`` for each of *specs* the host does not start now. Blocking.

    *holders*, when given, gets ``{entry name: the entry that has its bot id}`` for each
    one held as :data:`SAME_BOT_TWICE`, so the Bots page names who has it.

    A WeCom AI bot belongs to the entry *running* (``{name: the spec it runs}``) has on
    that bot id now, so a save never takes it from the Bot that has it, even when the
    saved entry runs too, on another bot. Name order decides only when neither runs on it.
    *started* (``ChannelHost.signed_in``) is the Bot ID each running server was started
    on: it wins over what the entry's reference reads now, for the running server and
    for an unchanged saved entry it runs, so a vault edit never frees a bot in use.
    shortcut: a restart forgets who ran, so name order decides then; keep a record of
    the owner if that ever matters."""
    builtin_bot = str(getattr(orch, "_wecom_bot_id", "") or "")
    builtin_on = bool(getattr(orch, "_wecom_enabled", False)) and bool(builtin_bot)
    held: dict[str, str] = {}
    #: WeCom bot id -> the entry that runs it: one connection per AI bot.
    taken: dict[str, str] = {}
    owners: dict[str, str] = {}
    started = started or {}
    running = running or {}

    def bot_id_of(spec: ServerSpec) -> str:
        if spec.policy_member != "wecom":
            return ""
        if spec.name in started and running.get(spec.name) == spec:
            return started[spec.name]
        return entry_bot_id(spec.env)

    for name, ran in sorted(running.items()):
        ran_id = started.get(name) or bot_id_of(ran)
        if ran_id:
            owners.setdefault(ran_id, name)
    ids = {s.name: bot_id_of(s) for s in specs}
    for spec in sorted(specs, key=lambda s: (owners.get(ids[s.name]) != s.name, s.name)):
        member = spec.policy_member
        bot_id = ids[spec.name]
        if preview_for(member, host_preview) not in on:
            held[spec.name] = PREVIEW_OFF
        elif member == "wecom" and bot_id and bot_id in taken:
            # A second Bot on one WeCom AI bot would take it from the first, in every
            # Slack transport: it is refused, never grouped (``grouping.NEVER_GROUPED``).
            held[spec.name] = SAME_BOT_TWICE
            if holders is not None:
                holders[spec.name] = taken[bot_id]
            logger.warning(
                "channel host: not starting %s: %s already uses the same WeCom AI bot; "
                "give each Bot its own",
                spec.name,
                taken[bot_id],
            )
        elif member == "wecom" and builtin_on and builtin_bot in (bot_id, entry_bot_id(spec.env)):
            # The id it runs on, or the one its next start reads: either signs out the
            # built-in channel.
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
