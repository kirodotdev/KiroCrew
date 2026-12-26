"""Validate ``channel_servers.servers`` entries into :class:`ServerSpec` values.

A bad entry is skipped with a warning naming the server and the field, never a
value: an ``env`` may hold a credential reference.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: A server or bot name: it becomes a file name and an MCP server label.
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: Env keys that must hold a ``secret://`` reference, never a value.
_CREDENTIAL_SHAPED = re.compile(r"TOKEN|SECRET|PASSWORD|KEY|COOKIE", re.IGNORECASE)
#: Env keys the host sets itself; a config entry may not set them.
RESERVED_ENV_PREFIX = "CHANNEL_"
#: The one ``CHANNEL_`` key an entry may set: a server's own switch from a fake chat
#: app to the real one. The host never sets it.
ENTRY_CHANNEL_ENV = frozenset({"CHANNEL_REAL"})
#: An allow-list entry: a chat user id or a conversation id.
_USER_ID_MAX = 200
#: The most chat user ids one bot's ``allow_senders`` may list; the Bots page
#: (``kiro_crew.bot_channels``) applies the same cap.
MAX_ALLOW_SENDERS = 500
#: The most conversation ids one bot's ``allow_conversations`` may list.
MAX_ALLOW_CONVERSATIONS = 500
#: How a chat app's conversation id marks a one-to-one direct message, by
#: ``channel_type``. A chat app not named here has no direct-message rule, so a
#: bot's conversation list holds for every conversation of it.
_DM_PREFIX = {"slack": "D", "wecom": "u:"}


def entry_fingerprint(raw: dict[str, Any]) -> str:
    """One ``channel_servers.servers`` entry as a stable string, to tell two apart."""
    return json.dumps(raw, sort_keys=True, default=str)


def valid_name(value: object) -> bool:
    return isinstance(value, str) and bool(_NAME.fullmatch(value))


#: A bot id: a configured server's bot is a plain name; a Bot record's member id
#: (``members.member_slug``) runs to 80 characters, the bot messaging server's own
#: id rule (``kirocrew_channel_bot_messaging.common._ID``).
_BOT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def valid_bot_id(value: object) -> bool:
    return isinstance(value, str) and bool(_BOT_ID.fullmatch(value))


@dataclass(frozen=True)
class BotSpec:
    name: str
    session: str
    allow_senders: tuple[str, ...]
    #: The Bot record (an ``agents`` key) this entry is given to. When set, the
    #: gateway resolves ``session`` to that Bot's own chat and mounts the facade
    #: there (:mod:`kiro_crew.channel_host.bot_grant`); the entry names no session.
    crew_bot: str = ""
    #: The conversation ids this bot takes events from; empty is every conversation.
    allow_conversations: tuple[str, ...] = ()
    #: The Crew owner's own chat user id on this entry's app, as the owner wrote it
    #: on the Bot's card; "" when unset. Kept as written: the gateway's owner check
    #: (``channel_boot._channel_owner``) decides whether it is a well-formed id.
    owner_id: str = ""

    def listens_in(self, conversation: str, channel_type: str = "") -> bool:
        """Whether this bot takes an event from *conversation* of a *channel_type* app.

        A one-to-one direct message always passes: its id is not known before the person
        writes, and ``allow_senders`` already says who may write.
        """
        if not self.allow_conversations or conversation in self.allow_conversations:
            return True
        return is_direct_message(conversation, channel_type)

    def lists_channel(self, conversation: str, channel_type: str = "") -> bool:
        """Whether *conversation* is written in this bot's list and is no one-to-one
        direct message: where a ``*`` in ``allow_senders`` stands for everyone in it.

        No for every conversation of a chat app with no direct-message rule (an
        entry that names no ``channel_type`` included): a direct message there
        cannot be told from a channel.
        """
        dm = _DM_PREFIX.get(channel_type)
        return (
            dm is not None
            and conversation in self.allow_conversations
            and not conversation.startswith(dm)
        )


def is_direct_message(conversation: str, channel_type: str) -> bool:
    """Whether *conversation* is a one-to-one direct message of a *channel_type* app."""
    dm = _DM_PREFIX.get(channel_type)
    return dm is not None and conversation.startswith(dm)


@dataclass(frozen=True)
class ClaimConflict:
    """Two bots of one shared server that would both take one conversation."""

    #: ``shared_conversation`` (both list *conversation*) or ``shared_no_list``
    #: (neither lists any, so each would take what nobody lists).
    code: str
    first: BotSpec
    second: BotSpec
    conversation: str = ""


def claim_conflict(bots: tuple[BotSpec, ...]) -> ClaimConflict | None:
    """The first pair of *bots* that would take one conversation on a shared server."""
    open_bot: BotSpec | None = None
    claimed: dict[str, BotSpec] = {}
    for bot in bots:
        if not bot.allow_conversations:
            if open_bot is not None:
                return ClaimConflict("shared_no_list", open_bot, bot)
            open_bot = bot
        for conversation in bot.allow_conversations:
            if conversation in claimed and claimed[conversation] is not bot:
                return ClaimConflict(
                    "shared_conversation", claimed[conversation], bot, conversation
                )
            claimed[conversation] = bot
    return None


@dataclass(frozen=True)
class ServerSpec:
    name: str
    command: tuple[str, ...]
    env: dict[str, str]
    account: str
    bots: tuple[BotSpec, ...]
    #: The chat app this server speaks: the ``channels`` policy member.
    #: Two bots on one app are two entries (``<app>-a``, ``<app>-b``) with one type.
    channel_type: str = ""
    #: Set by the host on the one server it runs for several entries that hold the
    #: same credentials (:mod:`kiro_crew.channel_host.grouping`).
    shared: bool = False
    #: Set in code for Bot messaging, which speaks the SEP-3415 Events extension and
    #: has no Stop button. A Slack entry is read from its command instead
    #: (:func:`speaks_events`).
    push_events: bool = False

    @property
    def policy_member(self) -> str:
        return self.channel_type or self.name

    def takes(self, bot: BotSpec, conversation: str) -> bool:
        """Whether *bot* takes an event from *conversation* on this server.

        A server of one entry asks the bot's own list (:meth:`BotSpec.listens_in`).
        On a shared one each conversation goes to one bot: the bot that lists it,
        and what no bot lists, a direct message included, to the bot with no list.
        """
        if not self.shared:
            return bot.listens_in(conversation, self.policy_member)
        if bot.allow_conversations:
            return conversation in bot.allow_conversations
        return not any(conversation in other.allow_conversations for other in self.bots)

    def direct_message_bot(self) -> BotSpec | None:
        """The bot of a shared server that takes direct messages: the one with no list."""
        return next((b for b in self.bots if not b.allow_conversations), None)


def _bad(server: str, why: str) -> None:
    logger.warning("channel host: skipping server %r: %s", server, why)


def _bot(server: str, name: object, raw: object) -> BotSpec | None:
    if not valid_name(name) or not isinstance(raw, dict):
        _bad(server, "a bot name must be a plain name and its entry an object")
        return None
    assert isinstance(name, str)
    crew_bot = raw.get("bot", "")
    if not isinstance(crew_bot, str) or len(crew_bot) > 200:
        _bad(server, f"bot {name!r}: bot must name a Bot")
        return None
    session = raw.get("session", "")
    if crew_bot.strip() and session:
        _bad(server, f"bot {name!r}: name a Bot or a session key, not both")
        return None
    if not crew_bot.strip() and (
        not isinstance(session, str) or not session.strip() or len(session) > 300
    ):
        _bad(server, f"bot {name!r} needs a session key or a Bot")
        return None
    senders = raw.get("allow_senders", [])
    if not isinstance(senders, list) or not all(
        isinstance(u, str) and 0 < len(u) <= _USER_ID_MAX for u in senders
    ):
        _bad(server, f"bot {name!r}: allow_senders must be a list of user ids")
        return None
    # Refused, not cut: a cut list would drop a listed person with no word why.
    if len(senders) > MAX_ALLOW_SENDERS:
        _bad(
            server,
            f"bot {name!r}: allow_senders lists {len(senders)} ids, over {MAX_ALLOW_SENDERS}",
        )
        return None
    # A list the host cannot read skips the bot: read as empty, it would hear
    # every conversation. Ids are matched stripped, and a blank one is unreadable:
    # the Bots page shows a blank id as an empty field, which means every channel.
    conversations = raw.get("allow_conversations", [])
    if (
        not isinstance(conversations, list)
        or len(conversations) > MAX_ALLOW_CONVERSATIONS
        or not all(
            isinstance(c, str) and c.strip() and len(c) <= _USER_ID_MAX for c in conversations
        )
    ):
        _bad(server, f"bot {name!r}: allow_conversations must be a list of conversation ids")
        return None
    # An unreadable owner id names nobody and keeps the bot: it only picks a label.
    owner_id = raw.get("owner_id", "")
    if not isinstance(owner_id, str) or len(owner_id) > _USER_ID_MAX:
        logger.warning(
            "channel host: server %r bot %r: owner_id is unreadable; ignored", server, name
        )
        owner_id = ""
    return BotSpec(
        name,
        str(session).strip(),
        tuple(senders),
        crew_bot.strip(),
        tuple(c.strip() for c in conversations),
        owner_id.strip(),
    )


#: The module of Kiro Crew's Slack server, as an entry's ``command`` names it.
SLACK_MODULE = "kirocrew_channel_slack"


def speaks_events(spec: ServerSpec) -> bool:
    """Whether the server *spec* starts speaks the SEP-3415 Events extension, so the
    events shim streams it; otherwise the shim polls its ``events_poll`` tool.

    Read from what the host starts, never probed: Bot messaging's spec says so
    (``push_events``), and ``python -m kirocrew_channel_slack`` runs the Python
    server, which does, unless that module hands over to the bundled Rust build
    for this environment (``bundled_binary``), which still serves the tool.
    """
    if spec.push_events:
        return True
    command = list(spec.command)
    if SLACK_MODULE not in command or command[command.index(SLACK_MODULE) - 1] != "-m":
        return False
    from kirocrew_channel_slack.__main__ import bundled_binary

    return bundled_binary(spec.env) is None


def parse_server(name: str, raw: dict[str, Any]) -> ServerSpec | None:
    if not valid_name(name):
        _bad(name, "the server name must be a plain name")
        return None
    command = raw.get("command")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(a, str) and a for a in command)
    ):
        _bad(name, "command must be a non-empty list of strings")
        return None
    if not Path(command[0]).is_absolute():
        _bad(name, "command[0] must be an absolute path")
        return None
    env = raw.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        _bad(name, "env must map names to strings")
        return None
    for key, value in env.items():
        if key.upper().startswith(RESERVED_ENV_PREFIX) and key not in ENTRY_CHANNEL_ENV:
            _bad(name, f"env key {key!r} is set by the host")
            return None
        if _CREDENTIAL_SHAPED.search(key) and not value.startswith("secret://"):
            _bad(name, f"env key {key!r} looks like a credential; use a secret:// reference")
            return None
    account = raw.get("account", "default")
    if not valid_name(account):
        _bad(name, "account must be a plain name")
        return None
    channel_type = raw.get("channel_type", name)
    if not valid_name(channel_type):
        _bad(name, "channel_type must be a plain name")
        return None
    bots_raw = raw.get("bots", {})
    if not isinstance(bots_raw, dict):
        _bad(name, "bots must be an object")
        return None
    bots = [b for b in (_bot(name, k, v) for k, v in bots_raw.items()) if b is not None]
    return ServerSpec(name, tuple(command), dict(env), str(account), tuple(bots), str(channel_type))


def parse_servers(servers: dict[str, Any]) -> list[ServerSpec]:
    out = []
    for name, raw in servers.items():
        spec = parse_server(str(name), raw if isinstance(raw, dict) else {})
        if spec is not None:
            out.append(spec)
    return out
