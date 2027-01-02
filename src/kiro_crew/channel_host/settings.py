"""Validate ``channel_servers.servers`` entries into :class:`ServerSpec` values.

A bad entry is skipped with a warning naming the server and the field, never a
value: an ``env`` may hold a credential reference.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from kiro_crew.channel_host import listen_trust, listening
from kiro_crew.channel_host.listen_trust import TrustCarry
from kiro_crew.channel_host.listening import Claims, ListenRules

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
#: Chat apps whose group chats a bot takes only when its list names them: there an
#: empty list is one-to-one chats only, since a WeCom group is any room of the company.
GROUPS_NEED_LIST = frozenset({"wecom"})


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
    #: The listening rules this bot is read by (:mod:`kiro_crew.channel_host.listening`):
    #: set only for a valid ``listen`` entry while ``channel_servers.slack_listen_rules``
    #: is on. None reads the legacy lists, which such an entry stores as hearing nobody.
    listen: ListenRules | None = None
    #: Why an entry that holds ``listen`` is not read by it, "" otherwise:
    #: ``listen_off`` (the switch is off), ``invalid_listen``, ``listen_with_senders``,
    #: ``listen_with_conversations`` or ``unsupported_filter`` (not a Slack entry of
    #: the Bot's own app). Each hears nobody.
    listen_refused: str = ""
    #: The valid rules the entry holds, read whatever the switch says; :attr:`listen`
    #: is set from it only with the switch on (``listen_rights.switched``).
    listen_read: ListenRules | None = None
    #: True when the rules are worked out from the legacy lists with the switch on
    #: (``listen_rights.switched``, :func:`listening.from_legacy`). The lists stay as
    #: stored: they keep each sender's Trust (``listen_rights.trusts``).
    moved: bool = False
    #: The Trust a rules entry keeps from the legacy lists it was written from
    #: (:mod:`kiro_crew.channel_host.listen_trust`), None for none: a missing, malformed
    #: or unsigned record, and every entry that stores no ``listen``.
    trust_carry: TrustCarry | None = None

    def claims(self) -> Claims:
        """The conversations this bot takes on a shared connection, in either shape."""
        return listening.claims(self.allow_conversations, self.listen)

    def listens_in(self, conversation: str, channel_type: str = "") -> bool:
        """Whether this bot takes an event from *conversation* of a *channel_type* app.

        A one-to-one direct message always passes the legacy list: its id is not known
        before the person writes, and ``allow_senders`` already says who may write. An
        empty list is every conversation, except on a chat app in
        :data:`GROUPS_NEED_LIST`. Under listening rules every conversation passes: the
        server delivers only what the rules let in (:func:`listening.hears`), and only
        it knows a group DM and a followed thread.
        """
        if self.listen is not None:
            return True
        if conversation in self.allow_conversations or is_direct_message(
            conversation, channel_type
        ):
            return True
        return not self.allow_conversations and channel_type not in GROUPS_NEED_LIST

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

    #: ``shared_conversation`` (both list *conversation*), ``shared_no_list``
    #: (neither lists any, so each would take what nobody lists), ``shared_all``
    #: (two take what nobody names, one by its listening rules) or
    #: ``shared_direct_messages`` (two take direct messages).
    code: str
    first: BotSpec
    second: BotSpec
    conversation: str = ""


def claim_conflict(bots: tuple[BotSpec, ...]) -> ClaimConflict | None:
    """The first pair of *bots* that would take one conversation on a shared server
    (:func:`listening.conflict`, which reads each bot in its own shape)."""
    found = listening.conflict((bot, grouped(bot).claims()) for bot in bots)
    if found is None:
        return None
    code, first, second, conversation = found
    return ClaimConflict(code, first, second, conversation)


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
    #: The server answers ``message.stop``, the Stop side query the shim asks while a
    #: message is held: every Slack server; Bot messaging has no Stop button.
    stops: bool = True

    def __post_init__(self) -> None:
        if self.shared:
            # One place, so the gateway's routing and the server's (``CHANNEL_LISTEN``)
            # read every shared spec's moved bots the same way.
            object.__setattr__(self, "bots", tuple(grouped(b) for b in self.bots))

    @property
    def policy_member(self) -> str:
        return self.channel_type or self.name

    @property
    def routes(self) -> bool:
        """Whether each conversation goes to one bot (:func:`listening.route`): a shared
        server, or one entry of two or more bots one of which listening rules read. An
        entry of legacy bots only lets each bot's own list decide, as before."""
        return self.shared or (len(self.bots) > 1 and any(b.listen is not None for b in self.bots))

    def takes(self, bot: BotSpec, conversation: str, channel_kind: str = "") -> bool:
        """Whether *bot* takes an event from *conversation* on this server.

        A server that does not route (:attr:`routes`) asks the bot's own list
        (:meth:`BotSpec.listens_in`). On one that does, each conversation goes to one
        bot (:func:`listening.route`):
        the bot that names it; else a direct message to the bot that takes them, and
        any other conversation to the bot that takes the rest. A legacy bot with no
        list takes both; under listening rules ``all`` takes the rest and a
        ``direct_messages`` other than ``nobody`` takes direct messages.
        """
        if not self.routes:
            return bot.listens_in(conversation, self.policy_member)
        claimed = {id(b): b.claims() for b in self.bots}
        return id(bot) in listening.route(
            claimed, conversation, self.direct(conversation, channel_kind)
        )

    def direct(self, conversation: str, channel_kind: str = "") -> bool:
        """Whether *conversation* goes to the bot that takes direct messages: a
        one-to-one DM, or a group DM (Slack's ``mpim``, *channel_kind*) once a bot
        here is read by listening rules. A group of legacy bots keeps sending group
        DMs with the rest, as before."""
        if is_direct_message(conversation, self.policy_member):
            return True
        return channel_kind == "mpim" and any(b.listen is not None for b in self.bots)

    def direct_message_bot(self) -> BotSpec | None:
        """The bot of a shared server that takes direct messages: the legacy one with
        no list, or the one whose listening rules take them."""
        return next((b for b in self.bots if b.claims().direct), None)


def _bad(server: str, why: str) -> None:
    logger.warning("channel host: skipping server %r: %s", server, why)


def _bot(server: str, name: object, raw: object, channel_type: str = "") -> BotSpec | None:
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
    # An unreadable owner id names nobody and keeps the bot: it grants nothing.
    owner_id = raw.get("owner_id", "")
    if not isinstance(owner_id, str) or len(owner_id) > _USER_ID_MAX:
        logger.warning(
            "channel host: server %r bot %r: owner_id is unreadable; ignored", server, name
        )
        owner_id = ""
    spec = BotSpec(
        name,
        str(session).strip(),
        tuple(senders),
        crew_bot.strip(),
        tuple(c.strip() for c in conversations),
        owner_id.strip(),
    )
    if "listen" in raw:
        return _with_listen(server, spec, raw["listen"], channel_type, raw.get(listen_trust.KEY))
    return spec


def grouped(bot: BotSpec) -> BotSpec:
    """*bot* as a server shared with other Bots reads it: a moved legacy entry's rules
    worked out for a shared connection (:func:`listening.from_legacy`), so each Bot
    keeps the DMs and conversations it takes today. Else *bot* itself."""
    if not bot.moved:
        return bot
    rules = listening.from_legacy(bot.allow_senders, bot.allow_conversations, shared=True)
    if rules == bot.listen_read:
        return bot
    if rules is None:
        return replace(bot, listen=None, listen_read=None, moved=False)
    return replace(bot, listen_read=rules, listen=rules if bot.listen is not None else None)


def _with_listen(
    server: str, spec: BotSpec, raw: object, channel_type: str, trust: object = None
) -> BotSpec:
    """*spec* as hearing nobody, with its valid rules kept for the switch
    (:attr:`BotSpec.listen_read`) or why they are refused.

    A rules entry stores ``allow_senders: []`` and the one placeholder conversation
    (:func:`listening.placeholder`), so a build that does not read ``listen`` hears
    nobody through it. Any other stored list beside ``listen`` (a hand edit) is
    refused here too: read by its legacy lists, an older build would hear those
    senders."""
    nobody = replace(
        spec, allow_senders=(), allow_conversations=(listening.placeholder(spec.name),)
    )
    refused = ""
    rules: ListenRules | None = None
    if channel_type != "slack":
        refused = "unsupported_filter"
    elif spec.allow_senders:
        refused = "listen_with_senders"
    elif spec.allow_conversations != (listening.placeholder(spec.name),):
        refused = "listen_with_conversations"
    else:
        try:
            rules = listening.parse(raw)
        except listening.ListenError as exc:
            refused = "invalid_listen"
            logger.warning("channel host: server %r bot %r: %s", server, spec.name, exc)
    if refused:
        logger.warning(
            "channel host: server %r bot %r hears nobody: %s", server, spec.name, refused
        )
        return replace(nobody, listen_refused=refused)
    assert rules is not None
    carry = listen_trust.read(trust, server, spec.name, rules)
    return replace(nobody, listen_refused="listen_off", listen_read=rules, trust_carry=carry)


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
    bots = [
        b
        for b in (_bot(name, k, v, str(channel_type)) for k, v in bots_raw.items())
        if b is not None
    ]
    return ServerSpec(name, tuple(command), dict(env), str(account), tuple(bots), str(channel_type))


def parse_servers(servers: dict[str, Any]) -> list[ServerSpec]:
    out = []
    for name, raw in servers.items():
        spec = parse_server(str(name), raw if isinstance(raw, dict) else {})
        if spec is not None:
            out.append(spec)
    return out
