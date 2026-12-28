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


def facade_of(entry: Any, home: str) -> tuple[str, str] | None:
    """``(server, bot)`` when MCP entry *entry* is a facade :func:`facade_entry` built
    for the gateway whose data home is *home*, as a client mounted it (a dict, or an
    array element with the same fields and its ``env`` as name and value pairs),
    alone or scoped with ``--only-conversation`` and ``--owner``."""
    if not isinstance(entry, dict) or _entry_env(entry).get("KIROCREW_HOME") != home:
        return None
    args = entry.get("args")
    if entry.get("command") != sys.executable or not isinstance(args, list):
        return None
    head = ["-P", "-m", "kiro_crew.channel_host", "connect", "--server"]
    if len(args) not in (8, 12) or args[:5] != head or args[6] != "--bot":
        return None
    if len(args) == 12 and (args[8], args[10]) != ("--only-conversation", "--owner"):
        # Scoped to one conversation and its owning Bot (a WeCom group's session):
        # the facade itself refuses every other one (``facade_bridge``). Any other
        # extra is no facade.
        return None
    server, bot = args[5], args[7]
    return (server, bot) if isinstance(server, str) and isinstance(bot, str) else None


def _entry_env(entry: dict[str, Any]) -> dict[str, Any]:
    """An MCP entry's environment, from a map or from ``[{"name", "value"}]`` pairs."""
    env = entry.get("env")
    if isinstance(env, dict):
        return env
    pairs = env if isinstance(env, list) else []
    return {
        str(p["name"]): p.get("value")
        for p in pairs
        if isinstance(p, dict) and isinstance(p.get("name"), str)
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


def takes_home_name(bot: str) -> bool:
    """Whether a channel server granted to the Bot named *bot* is named as its home
    channel's facade, so its chat keeps that server and gets no home-channel tools
    (:func:`granted_chat_spec`). Never raises.

    shortcut: only a grant is seen, not a server of the same name in the Bot's own
    agent spec (that needs the spec built); upgrade if such a spec is reported.
    """
    from kiro_crew.channel_host import bot_messaging

    return bool(bot) and bot_messaging.SERVER in granted_servers(bot)


def with_granted_servers(spec: dict[str, Any], session_key: str) -> dict[str, Any]:
    """*spec* plus the facades granted to the Bot whose own chat *session_key* is. Blocking.

    Kept apart from the app servers ``bot_chat_app_tools`` records and reconciles: a
    grant changes only at a restart (the host reads it at start), so an app change
    never reads a grant as taken away. Never raises and never narrows.

    The spec's own choices hold, since it may be an agent of the owner's own: a
    server of the same name wins, and a spec that grants no tool, or that limits the
    alias (:func:`_limits_server`; not every harness can hold a facade to single
    tools), does not get that grant.
    """
    try:
        from kiro_crew.members import member_identity_for_session

        ident = member_identity_for_session(session_key)
        granted = granted_servers(ident["name"]) if ident else {}
    except Exception:  # noqa: BLE001 - an unreadable grant mounts nothing
        logger.warning("channel host: grants for %s unreadable", session_key, exc_info=True)
        return spec
    if not granted or not _grants_tools(spec.get("tools")):
        return spec
    mounted = dict(spec.get("mcpServers") or {})
    added = {
        alias: entry
        for alias, entry in granted.items()
        if alias not in mounted and not _limits_server(spec, alias)
    }
    if not added:
        return spec
    # A scalar ``"*"`` is written as the list every reader takes for every tool.
    tools = ["*"] if spec["tools"] == "*" else list(spec["tools"])
    tools += [f"@{a}" for a in added if "*" not in tools and f"@{a}" not in tools]
    return {**spec, "mcpServers": {**mounted, **added}, "tools": tools}


def _grants_tools(declared: Any) -> bool:
    """Whether a spec's ``tools`` value grants any tool: ``"*"`` or a non-empty list.
    A missing key or an empty list grants none, so a channel adds none either."""
    return declared == "*" or (isinstance(declared, list) and bool(declared))


def _limits_server(spec: dict[str, Any], alias: str) -> bool:
    """Whether *spec* excludes or denies server *alias* or any tool of it
    (``spec_narrows_server_tools``: ``excludedTools`` and ``permissions`` deny rules,
    globs and ``@*`` included), or selects single ``@<alias>/<tool>`` entries: a
    facade added there would widen that limit on a harness that mounts a server
    whole. ``*``, ``@<alias>`` or ``@<alias>/*`` already grant the whole server, so
    a single-tool entry beside one of them limits nothing.
    """
    from kiro_crew.agent_sdk import spec_narrows_server_tools, spec_withholds_server_whole

    if spec_withholds_server_whole(spec, alias) or spec_narrows_server_tools(spec, alias):
        return True
    tools = spec.get("tools")
    selected = tools if isinstance(tools, list) else []
    if {"*", f"@{alias}", f"@{alias}/*"} & {str(t) for t in selected}:
        return False
    return any(str(t).startswith(f"@{alias}/") for t in selected)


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


def chat_harness_without_tools(cfg: Any, bot: str) -> str:
    """The stored harness the Bot named *bot* chats on when that harness cannot mount
    a grant's tools, else ``""``. Blocking.

    Only the harnesses that carry a per-session spec (``ACP_BACKENDS_MATE_WORKER_KIT``)
    mount a Bot chat's extra servers; on any other the chat would hear the grant's
    messages and have no tool to answer with. The backend is the one a cold start of
    the Bot's own chat selects (``configured_backend_for_session``). ``""`` too when
    the Bot has no chat here or its harness cannot start at all, which other checks
    report.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MATE_WORKER_KIT, backend_to_stored
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

    session = _bot_chat_session(cfg, bot)
    if session is None:
        return ""
    try:
        backend = configured_backend_for_session(session, cfg)
    except CrewmateHarnessUnavailable:
        return ""
    return "" if backend in ACP_BACKENDS_MATE_WORKER_KIT else backend_to_stored(backend)


def reply_harness_labels(cfg: Any) -> list[str]:
    """The readable names of the harnesses a Bot can be switched to here whose chat
    mounts its grants, sorted. Blocking (a pin check can probe for a sandbox).

    The Bot's harness picker offers :func:`crewmate_harnesses`, and a save refuses a
    pin :func:`harness_pin_rejected` names, so only a harness both allow is offered,
    and of those the ones that carry a per-session spec (``worker_harnesses``).
    """
    from kiro_crew.crewmate_harness import (
        crewmate_harnesses,
        harness_label,
        harness_pin_rejected,
        worker_harnesses,
    )

    offered = set(crewmate_harnesses(cfg))
    return sorted(
        harness_label(h)
        for h in worker_harnesses(cfg)
        if h in offered and harness_pin_rejected(h, cfg) is None
    )


def slack_chat_brief(bot: str) -> str:
    """:data:`SLACK_BRIEF` when the Bot named *bot* hears a Slack grant whose tools its
    chat mounts, else ``""``.

    The first Slack grant to a Bot mounts as ``slack`` (:func:`grant_facades`), so
    that alias answers. Read from the running host's grants, as the mount is. A chat
    on a harness that mounts no grant (:func:`chat_harness_without_tools`) is not
    told to answer with tools it does not have.
    """
    if "slack" not in granted_servers(bot):
        return ""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        if chat_harness_without_tools(KiroCrewConfig.load(), bot):
            return ""
    except Exception:  # noqa: BLE001 - an unread harness keeps the brief the mount follows
        logger.warning("channel host: harness of Bot %r unreadable", bot, exc_info=True)
    return SLACK_BRIEF


def granted_chat_spec(spec: dict[str, Any], session_key: str) -> dict[str, Any]:
    """*spec* plus the channel servers given to the Bot whose own chat *session_key*
    is: its grants, then bot messaging's tools for its home channel. Blocking.

    Whatever agent the chat runs on: the reserved ``default`` member and a Bot bound
    to an agent of the owner's own get them as the shared conductor does. Any other
    session's *spec* is returned unchanged. Never raises and never narrows.
    """
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.channel_host.bot_messaging_session import home_chat_spec
    from kiro_crew.members import is_member_session_key

    if not is_member_session_key(session_key):
        return spec
    granted = with_granted_servers(spec, session_key)
    # A spec that grants no tool stays that way, a server of the owner's own under the
    # home facade's name is not replaced by it, and a limit on it is not widened.
    if (
        not _grants_tools(spec.get("tools"))
        or bot_messaging.SERVER in (spec.get("mcpServers") or {})
        or _limits_server(spec, bot_messaging.SERVER)
    ):
        return granted
    if bot_messaging.SERVER in (granted.get("mcpServers") or {}):
        # A channel server granted to this Bot under the home facade's name keeps
        # that name and its tools; the Bot's home channel gets no tools here, and
        # the record says so, so a home post after the grant goes waits for a
        # reload instead of reaching this chat.
        logger.warning(
            'bot messaging: another connection of this Bot already uses the name "%s", '
            "so its chat gets no home-channel tools; remove that connection from the Bot",
            bot_messaging.SERVER,
        )
        chat = bot_messaging.running()
        if chat is not None:
            chat.mounted[session_key] = False
        return granted
    return home_chat_spec(granted, session_key)


def bot_chat_spec(spec: dict[str, Any], session_key: str) -> dict[str, Any]:
    """A Bot's own chat spec on the shared conductor: the app servers its owner turned
    on, then its channel servers (:func:`granted_chat_spec`)."""
    from kiro_crew.bot_chat_app_tools import conductor_session_spec

    return granted_chat_spec(conductor_session_spec(spec, session_key), session_key)
