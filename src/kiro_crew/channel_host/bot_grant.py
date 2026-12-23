"""A channel server entry given to one Bot: its own chat hears and answers.

A bot entry may name a Bot record (``channel_servers.servers.<server>.bots.<name>.bot``)
instead of a session key. The Bots page writes such entries
(:mod:`kiro_crew.bot_channels`); an agent cannot, since ``config.json``
is read-only in its sandbox. The gateway then does two things for that Bot, and the
channel server does neither:

* inbound: :func:`resolve_grants` points the bot's events at the Bot's own chat
  (its pinned thread, the one the Bots page opens). Delivery stays in the gateway
  (``deliver.deliver_to_session``), so the channel server never names a session or
  a workspace and never reads one;
* outbound: :func:`bot_chat_spec` adds the entry's stdio facade to that Bot
  chat's MCP servers after its app servers (``bot_chat_app_tools.conductor_session_spec``),
  so the Bot replies with the server's own tools. The facade is not one of the
  app servers that module records and reconciles.

Session control's caller, workspace and create checks are not touched. A grant
reaches exactly the one Bot it names.

shortcut: one chat per Bot for every conversation of the entry, resolved when the
host reads its entries (at start, and at each ``boot.apply_config``); upgrade to one
gateway-opened session per conversation.
"""

from __future__ import annotations

import dataclasses
import logging
import sys
from typing import Any

from kiro_crew.channel_host.settings import ServerSpec

logger = logging.getLogger(__name__)


def _bot_chat_session(cfg: Any, crew_bot: str) -> str | None:
    """``dashboard:<slot>`` of *crew_bot*'s own chat, or ``None`` when it is no Bot. Blocking."""
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers.members import _member_thread_slot

    if crew_bot not in cfg.agents:
        return None
    slug = members_mod.member_slug(crew_bot, cfg)
    binding = members_mod.read_dm_binding(slug)
    if binding is not None:
        # A slug two Bots share is bound to one of them: the other gets no chat
        # here rather than the bound Bot's.
        return f"dashboard:{binding['slot_key']}" if binding.get("member") == crew_bot else None
    slot_key, _generation = _member_thread_slot(cfg, crew_bot, slug)
    return f"dashboard:{slot_key}"


def resolve_grants(specs: list[ServerSpec], cfg: Any) -> list[ServerSpec]:
    """*specs* with each Bot grant's session set to that Bot's own chat. Blocking.

    A grant naming no Bot is dropped with a warning; entries with a session key
    are kept as they are.
    """
    out = []
    for spec in specs:
        bots = []
        for b in spec.bots:
            if not b.crew_bot:
                bots.append(b)
                continue
            try:
                session = _bot_chat_session(cfg, b.crew_bot)
            except Exception:  # noqa: BLE001 - one bad grant must not stop the others
                logger.warning(
                    "channel host: grant %s/%s unreadable", spec.name, b.name, exc_info=True
                )
                session = None
            if session is None:
                logger.warning(
                    "channel host: %s/%s names no Bot %r; skipped", spec.name, b.name, b.crew_bot
                )
                continue
            logger.info("channel host: %s/%s delivers to Bot %r", spec.name, b.name, b.crew_bot)
            bots.append(dataclasses.replace(b, session=session))
        out.append(dataclasses.replace(spec, bots=tuple(bots)))
    return out


def facade_entry(server: str, bot: str, home: str) -> dict[str, Any]:
    """The stdio MCP entry that gives a Bot chat *server*'s tools as *bot*."""
    return {
        "command": sys.executable,
        # The facade reads this gateway's key file, never another home's.
        "env": {"KIROCREW_HOME": home},
        "args": ["-P", "-m", "kiro_crew.channel_host", "connect", "--server", server, "--bot", bot],
    }


def grant_facades(specs: list[ServerSpec], home: str) -> dict[str, dict[str, dict[str, Any]]]:
    """``{Bot name: {alias: facade entry}}`` for the grants in *specs*.

    *specs* are the servers the host runs, after :func:`resolve_grants` (so a grant
    naming no Bot is gone) and the policy check (so a denied server is gone). The
    alias is the entry's ``channel_type`` (so the Bot's tools read ``slack/...``),
    or the server name when two grants to one Bot share a type. Further collisions
    use the server and local bot name without taking another server's alias.
    """
    out: dict[str, dict[str, dict[str, Any]]] = {}
    reserved = {s.policy_member for s in specs} | {s.name for s in specs}
    for spec in specs:
        for b in spec.bots:
            if not b.crew_bot:
                continue
            mine = out.setdefault(b.crew_bot, {})
            alias = spec.policy_member if spec.policy_member not in mine else spec.name
            if alias in mine:
                base = alias = f"{spec.name}-{b.name}"
                suffix = 2
                while alias in mine or alias in reserved:
                    alias = f"{base}-{suffix}"
                    suffix += 1
            mine[alias] = facade_entry(spec.name, b.name, home)
    return out


def granted_servers(bot: str) -> dict[str, dict[str, Any]]:
    """``{alias: facade entry}`` for every grant to the Bot named *bot*. Never raises.

    Read from the grants the running host serves (``boot.host_grants``, set at its
    start and at each ``boot.apply_config``), never the live config: a grant written
    since, or one the policy denied, has no server to answer it yet. Matched by the
    Bot's exact name. Empty while no host runs.
    """
    from kiro_crew.channel_host import boot

    return {alias: dict(entry) for alias, entry in boot.host_grants.get(bot, {}).items()}


def with_granted_servers(spec: dict[str, Any], session_key: str) -> dict[str, Any]:
    """*spec* plus the facades granted to the Bot whose own chat *session_key* is. Blocking.

    Kept apart from the app servers ``bot_chat_app_tools`` records and reconciles: a
    grant changes only at a restart (the host reads it at start), so an app change
    never reads a grant as taken away. A server of the same name in *spec* wins.
    Never raises and never narrows.
    """
    try:
        from kiro_crew.members import member_identity_for_session

        ident = member_identity_for_session(session_key)
        granted = granted_servers(ident["name"]) if ident else {}
    except Exception:  # noqa: BLE001 - an unreadable grant mounts nothing
        logger.warning("channel host: grants for %s unreadable", session_key, exc_info=True)
        return spec
    mounted = dict(spec.get("mcpServers") or {})
    added = {alias: entry for alias, entry in granted.items() if alias not in mounted}
    if not added:
        return spec
    tools = list(spec.get("tools") or [])
    tools += [f"@{a}" for a in added if "*" not in tools and f"@{a}" not in tools]
    return {**spec, "mcpServers": {**mounted, **added}, "tools": tools}


#: The Slack seat's brief in a Bot's own chat (``slack_chat_brief``). The Slack
#: line itself (``deliver.event_text``) carries none: bot messaging shares it.
SLACK_BRIEF = (
    "This chat also hears Slack: a line that starts with [Channel message, ...] came from "
    "Slack. Text you write outside a tool call reaches no one on Slack; only this chat shows "
    "it. Answer such a message with the slack tools: reply_in_thread in the message's "
    "thread (the thread: id its line names, else the message's own id; a (reaction) "
    "line names no thread, so its message may be a reply: find its thread before you post). "
    "Reply when you are asked or can clearly help; otherwise end the turn without posting."
)


def slack_chat_brief(bot: str) -> str:
    """:data:`SLACK_BRIEF` when the Bot named *bot* hears a Slack grant, else ``""``.

    The first Slack grant to a Bot mounts as ``slack`` (:func:`grant_facades`), so
    that alias answers. Read from the running host's grants, as the mount is.
    """
    return SLACK_BRIEF if "slack" in granted_servers(bot) else ""


def bot_chat_spec(spec: dict[str, Any], session_key: str) -> dict[str, Any]:
    """A Bot's own chat spec: the app servers its owner turned on, then its grants,
    then bot messaging's tools for its home channel."""
    from kiro_crew.bot_chat_app_tools import conductor_session_spec
    from kiro_crew.channel_host.bot_messaging_session import home_chat_spec

    granted = with_granted_servers(conductor_session_spec(spec, session_key), session_key)
    return home_chat_spec(granted, session_key)
