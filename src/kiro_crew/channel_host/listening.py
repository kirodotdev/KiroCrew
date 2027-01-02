"""Whether a Bot hears one chat event, for both stored shapes of its entry.

A ``channel_servers`` bot entry says what gets in one of two ways:

* **Legacy**: ``allow_senders`` (who) and ``allow_conversations`` (where; empty is
  every conversation). Read by every build.
* **Listening rules** (RFC ``rfc-bot-owned-mcp-subscriptions.md`` §5.2): the
  ``listen`` key, read only by a build with ``channel_servers.slack_listen_rules``
  on, on a Slack connection of the Bot's own app (not over the relay).

With the switch on, a legacy Slack entry of the Bot's own app is read by the rules
its lists say (:func:`from_legacy`), worked out at each read: the stored entry is not
changed, so an older build reads it as before.

An entry in the second shape also stores ``allow_senders: []`` and
``allow_conversations: [placeholder(bot)]`` (:func:`placeholder`). A build that does
not read ``listen`` (an older one, or this one with the switch off) then reads an
entry that hears nobody and claims one conversation id no chat app has: on a
connection two Bots share it neither takes nor blocks another Bot's traffic.

:func:`hears` is the one answer to "does this Bot hear this event"; the Slack
server's queue, its Stop side query and the gateway's free text reply
(:mod:`kiro_crew.channel_host.listen_rights`) all ask it. :func:`claims` is the one
answer to "which conversations does this Bot take" on a shared connection; every
routing reader (``ServerSpec.takes``, ``direct_message_bot``, ``claim_conflict``,
the server queue's takers) asks it.

Pure: no I/O. The followed-thread record lives in the Slack server
(``kirocrew_channel_slack.follows``) and is handed in as a callable.
"""

from __future__ import annotations

import calendar
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The verdicts of :func:`hears`. ``knock`` is a blocked DM or mention: this build
#: drops it like ``drop``; the knocks follow-up tells the Bot about it.
DELIVER, KNOCK, DROP = "deliver", "knock", "drop"
#: The one ``listen`` version this build reads. Any other is refused (hears nobody).
VERSION = 1
EVERYONE, NOBODY, NONE, ALL = "everyone", "nobody", "none", "all"
MENTIONS, ALL_MESSAGES = "mentions", "all_messages"
#: How long a thread stays followed after the last mention of the Bot or its last post.
FOLLOW_SECS = 7 * 24 * 3600
#: Caps that match the legacy lists (``settings.MAX_ALLOW_SENDERS`` and
#: ``MAX_ALLOW_CONVERSATIONS``).
MAX_PEOPLE = 500
MAX_CHANNELS = 500
_ID_MAX = 200
#: Control events for work the Bot already does: never filtered by the channel rule,
#: so a setting that changes mid-turn cannot stop a Stop (RFC §5.2 "Not filtered").
CONTROL_KINDS = frozenset({"stop", "interactive", "title"})
#: The places a Slack event comes from, by Slack's own ``channel_type`` on it
#: (``Inbox`` data ``channel_kind``): a one-to-one DM, a group DM, or a channel.
DM, GROUP_DM, CHANNEL = "dm", "group_dm", "channel"
_KINDS = {"im": DM, "mpim": GROUP_DM, "channel": CHANNEL, "group": CHANNEL}
#: The ``listen`` key of :attr:`ListenRules.listed_group_dms` (present only when set).
LISTED_GROUP_DMS = "listed_group_dms"
#: The placeholder conversation id prefix: ``:`` is in no Slack conversation id.
_PLACEHOLDER = "listen:"

#: ``followed(conversation, thread, at)``: whether *thread* was followed at time *at*.
Followed = Callable[[str, str, float], bool]
#: ``participant(conversation, thread, user)``: whether *user* wrote in *thread*.
Participant = Callable[[str, str, str], bool]


class ListenError(ValueError):
    """A ``listen`` value this build cannot read. The message names a field, never a value."""


@dataclass(frozen=True)
class ChannelRule:
    channel: str
    hear: str


@dataclass(frozen=True)
class ListenRules:
    #: ``everyone``, ``nobody`` or ``listed`` (then :attr:`people` names who).
    direct_messages: str
    people: frozenset[str]
    #: Empty for ``"none"``.
    channels: tuple[ChannelRule, ...]
    #: None: a group DM follows the DM rule. A set, empty included: rules worked out
    #: from a non-empty old conversation list (or stored from them), and a group DM
    #: is heard only when its id is in it, as that channel rule says, as the old list
    #: heard it; any other group DM is not heard, as the old list did not hear it.
    #: Rules the owner writes new hold None.
    listed_group_dms: frozenset[str] | None = None

    def closed_group_dm(self, conversation: str) -> bool:
        """Whether a group DM *conversation* is one the old list did not name."""
        marks = self.listed_group_dms
        return marks is not None and conversation not in marks

    def dm_allows(self, user_id: str) -> bool:
        if self.direct_messages == EVERYONE:
            return bool(user_id)
        return self.direct_messages == "listed" and user_id in self.people

    def rule_for(self, conversation: str) -> ChannelRule | None:
        """The rule for *conversation*: its own entry, else the ``all`` entry."""
        for rule in self.channels:
            if rule.channel == conversation:
                return rule
        return next((r for r in self.channels if r.channel == ALL), None)

    def as_json(self) -> dict[str, Any]:
        """The stored shape, which :func:`parse` reads back to these rules."""
        dms: Any = sorted(self.people) if self.direct_messages == "listed" else self.direct_messages
        channels: Any = (
            [{"channel": r.channel, "hear": r.hear} for r in self.channels]
            if self.channels
            else NONE
        )
        out: dict[str, Any] = {"v": VERSION, "direct_messages": dms, "channels": channels}
        if self.listed_group_dms is not None:
            out[LISTED_GROUP_DMS] = sorted(self.listed_group_dms)
        return out


def placeholder(bot: str) -> str:
    """The one conversation id a rules entry stores in ``allow_conversations``."""
    return _PLACEHOLDER + bot


def _id(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _ID_MAX:
        raise ListenError(f"{field} must hold ids")
    if value != value.strip() or ":" in value:
        raise ListenError(f"{field} must hold ids")
    return value


def parse(raw: object) -> ListenRules:
    """The rules in a stored ``listen`` value. Raises :class:`ListenError`.

    Strict: a missing field, an unknown key (``expires_at`` included, which this
    build cannot honour) or a value outside §5.2 is refused, never read as ``all``."""
    if not isinstance(raw, dict) or set(raw) - {LISTED_GROUP_DMS} != {
        "v",
        "direct_messages",
        "channels",
    }:
        raise ListenError("listen must hold exactly v, direct_messages and channels")
    if raw["v"] != VERSION or isinstance(raw["v"], bool):
        raise ListenError("listen has a version this build does not read")
    dms = raw["direct_messages"]
    people: frozenset[str] = frozenset()
    if isinstance(dms, list):
        if not dms or len(dms) > MAX_PEOPLE:
            raise ListenError("direct_messages must list 1 to 500 ids")
        people = frozenset(_id(p, "direct_messages") for p in dms)
        if len(people) != len(dms):
            raise ListenError("direct_messages lists an id twice")
        mode = "listed"
    elif dms in (EVERYONE, NOBODY):
        mode = str(dms)
    else:
        raise ListenError("direct_messages must be everyone, nobody or a list of ids")
    channels = raw["channels"]
    rules: list[ChannelRule] = []
    if channels != NONE:
        if not isinstance(channels, list) or not channels or len(channels) > MAX_CHANNELS:
            raise ListenError("channels must be none or a list of 1 to 500 entries")
        for entry in channels:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"channel", "hear"}
                or entry["hear"] not in (MENTIONS, ALL_MESSAGES)
            ):
                raise ListenError("each channels entry must hold channel and hear")
            channel = _id(entry["channel"], "channels")
            # A one-to-one DM id is direct_messages' business, never a channel.
            if channel.startswith("D"):
                raise ListenError("channels must not name a direct message")
            rules.append(ChannelRule(channel, str(entry["hear"])))
        names = [r.channel for r in rules]
        if len(set(names)) != len(names):
            raise ListenError("channels names a channel twice")
        if ALL in names and len(names) > 1:
            raise ListenError("an all entry stands alone in channels")
    if LISTED_GROUP_DMS not in raw:
        return ListenRules(mode, people, tuple(rules))
    groups = raw[LISTED_GROUP_DMS]
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        raise ListenError(f"{LISTED_GROUP_DMS} must be a list of channel ids")
    # Only ones the rules still name (a channel taken off by hand takes its group DM
    # with it): narrower, never wider. An empty list still closes other group DMs.
    named = {r.channel for r in rules if r.channel != ALL}
    return ListenRules(mode, people, tuple(rules), frozenset(groups) & frozenset(named))


def from_legacy(
    senders: Iterable[str], conversations: Iterable[str], shared: bool = False
) -> ListenRules | None:
    """The rules a legacy Slack entry (no ``listen``) is read by while the switch is on,
    worked out at each read and never written (RFC §7, the import table).

    DMs: ``*`` is everyone, else the named people. Channels: each listed one hears all
    messages; ``*`` with no list is ``all``. On a *shared* connection a Bot that lists
    conversations took no DMs and takes none.

    None (the entry stays on its legacy lists, which say the same) for an empty sender
    list, and for a list these rules cannot name exactly: an id they refuse; a DM id on
    a shared connection, which routes that DM to this Bot; and named people with no
    list, who are heard in every channel today, where the rules would hear them in none.

    Any listed id may be a group DM (Slack gives one a ``G`` or a ``C`` id; only the
    event's ``mpim`` tells): the old list heard it as a channel, so the rules keep
    hearing it so there, and hear no group DM it did not name
    (:attr:`ListenRules.listed_group_dms`)."""
    senders, listed = tuple(senders), tuple(dict.fromkeys(conversations))
    if not senders:
        return None
    channels: list[ChannelRule] = []
    everyone = "*" in senders
    if not listed and not everyone:
        return None
    for conversation in listed:
        if conversation.startswith("D"):
            if shared:
                return None
            continue  # a one-to-one DM follows the DM rule, as it always passed
        try:
            _id(conversation, "channels")
        except ListenError:
            return None
        if conversation == ALL:
            return None
        channels.append(ChannelRule(conversation, ALL_MESSAGES))
    if not listed and everyone:
        channels = [ChannelRule(ALL, ALL_MESSAGES)]
    people = frozenset(s for s in senders if s != "*")
    try:
        for person in people:
            _id(person, "direct_messages")
    except ListenError:
        return None
    if shared and listed:
        dms = NOBODY
    else:
        dms = EVERYONE if everyone else "listed"
    # A non-empty list heard no group DM it did not name; with no list, none is closed.
    kept = frozenset(r.channel for r in channels if r.channel != ALL) if listed else None
    return ListenRules(dms, people if dms == "listed" else frozenset(), tuple(channels), kept)


def event_time(data: Mapping[str, Any]) -> float:
    """When *data*'s message was sent, from its ``raw_ts`` (0 when unreadable)."""
    try:
        return float(calendar.timegm(time.strptime(str(data.get("raw_ts")), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, OverflowError):
        return 0.0


def _never(*_args: str | float) -> bool:
    return False


def place(data: Mapping[str, Any]) -> str:
    """Where *data* came from: :data:`DM`, :data:`GROUP_DM`, :data:`CHANNEL` or ""
    when Slack named no kind. A one-to-one DM is told by its ``D`` id, as every
    Slack reader here tells it; a group DM only by Slack's ``mpim`` on the event,
    never by the id, whose first letter a group DM shares with private channels."""
    if str(data.get("conversation_id") or "").startswith("D"):
        return DM
    return _KINDS.get(str(data.get("channel_kind") or ""), "")


def decide(
    rules: ListenRules,
    data: Mapping[str, Any],
    followed: Followed = _never,
    participant: Participant = _never,
) -> str:
    """The rules' verdict on one Slack event *data* (an ``Inbox`` event's ``data``)."""
    kind = str(data.get("kind") or "message")
    conversation = str(data.get("conversation_id") or "")
    user = str(data.get("user_id") or "")
    thread = str(data.get("thread_id") or "")
    person = data.get("sender_is_bot") != "true"
    where = place(data)
    closed = where == GROUP_DM and rules.closed_group_dm(conversation)
    if where == GROUP_DM and not closed and rules.listed_group_dms is not None:
        # An old list named it: every kind of event there is judged as that channel,
        # as the list heard it (messages, reactions, Stop and button presses alike).
        where = CHANNEL
    mention = data.get("is_mention") == "true"
    if kind in CONTROL_KINDS:
        # Where the Bot listens, or from someone who wrote in that thread: a Stop
        # still reaches the Bot after its channel was taken off the list mid-turn.
        # A control event names no channel_type, so only a channel the rules name
        # by id counts as a place here; ``all`` would take in group DMs.
        if closed:
            allowed = False
        elif where in (DM, GROUP_DM):
            allowed = rules.dm_allows(user)
        else:
            allowed = any(r.channel == conversation for r in rules.channels) or (
                where == CHANNEL and rules.rule_for(conversation) is not None
            )
        key = thread or str(data.get("message_id") or "")
        return DELIVER if allowed or participant(conversation, key, user) else DROP
    if where == DM:
        if kind in ("message", "reaction") and rules.dm_allows(user):
            return DELIVER
        # A bot never knocks: two bots could otherwise wake each other without end.
        return KNOCK if kind == "message" and person else DROP
    if closed:
        # A group DM a non-empty old list did not name: not heard, as that list did
        # not hear it, whoever writes, mention or followed thread (RFC §7).
        return DROP
    if where == GROUP_DM:
        # By speaker, under the DM rule: someone who may DM the Bot is heard when
        # they mention it or write in a thread it follows; others in the group are
        # not. ``channels``, ``all`` included, never reaches a group DM.
        if kind != "message":
            return DROP
        if rules.dm_allows(user) and (
            mention or (thread and followed(conversation, thread, event_time(data)))
        ):
            return DELIVER
        # The remedy for this knock is the DM rule, not a channel entry.
        return KNOCK if mention and person else DROP
    if where != CHANNEL:
        # Slack named no kind: an ``app_mention`` in a private channel (the app hears
        # no ``message.groups``), or one that came before its typed copy. It may be a
        # group DM, which ``all`` must not open. A mention in a conversation the rules
        # name by id is delivered: the owner chose that id. Only mentions arrive so,
        # so ``all_messages`` there gives mentions too. Any other person's mention
        # knocks; nothing else is heard.
        if kind != "message" or not mention:
            return DROP
        if any(r.channel == conversation for r in rules.channels):
            return DELIVER
        # What it is, the rules would deliver it either way: that widens nothing (an
        # ``all`` Bot whose DMs are everyone's, as an old ``*`` with no list reads).
        as_channel = decide(rules, {**data, "channel_kind": "channel"}, followed, participant)
        as_group = decide(rules, {**data, "channel_kind": "mpim"}, followed, participant)
        if as_channel == DELIVER and as_group == DELIVER:
            return DELIVER
        return KNOCK if person else DROP
    rule = rules.rule_for(conversation)
    if kind == "reaction":
        # shortcut: under "mentions" a reaction on the Bot's own message or in a
        # followed thread is dropped too; that needs the messages seen per thread,
        # and the shipped Slack app hears no reactions (no reactions:read).
        return DELIVER if rule is not None and rule.hear == ALL_MESSAGES else DROP
    if kind != "message":
        return DROP
    if rule is None:
        return KNOCK if mention and person else DROP
    if rule.hear == ALL_MESSAGES or mention:
        return DELIVER
    if thread and followed(conversation, thread, event_time(data)):
        return DELIVER
    return DROP


def legacy_hears(allowed: frozenset[str], data: Mapping[str, Any]) -> bool:
    """The legacy sender check: ``"*"`` is every sender, a person or another bot (the
    gateway bounds how many posts in a row a thread takes from bots heard only
    through it). ``kirocrew_channel_kit.inbox._hears`` is this function."""
    return data.get("user_id") in allowed or "*" in allowed


def hears(
    allowed: frozenset[str],
    rules: ListenRules | None,
    data: Mapping[str, Any],
    followed: Followed = _never,
    participant: Participant = _never,
) -> str:
    """Whether a Bot hears *data*: :func:`decide` under *rules*, else the legacy
    sender check on *allowed* (deliver or drop, exactly as before)."""
    if rules is None:
        return DELIVER if legacy_hears(allowed, data) else DROP
    return decide(rules, data, followed, participant)


@dataclass(frozen=True)
class Claims:
    """Which conversations a Bot takes on a shared connection."""

    #: Conversation ids the Bot names, in stored order.
    named: tuple[str, ...]
    #: It takes what no Bot names: a legacy empty list, or a rules ``all`` entry.
    rest: bool
    #: It takes direct messages no Bot names: a legacy empty list, or rules whose
    #: ``direct_messages`` is not ``nobody``.
    direct: bool
    #: Whether these claims come from rules (names the conflict code).
    rules: bool = False


def claims(allow_conversations: Iterable[str], rules: ListenRules | None) -> Claims:
    if rules is None:
        named = tuple(allow_conversations)
        return Claims(named, not named, not named)
    return Claims(
        tuple(r.channel for r in rules.channels if r.channel != ALL),
        any(r.channel == ALL for r in rules.channels),
        rules.direct_messages != NOBODY,
        True,
    )


def route(claimed: Mapping[Any, Claims], conversation: str, direct: bool) -> list[Any]:
    """The Bots that take *conversation*: the one that names it, else, when *direct*
    (a one-to-one DM, or a group DM while a Bot there is read by rules), the DM
    taker, else the one that takes the rest."""
    named = [bot for bot, c in claimed.items() if conversation in c.named]
    if named:
        return named
    if direct:
        return [bot for bot, c in claimed.items() if c.direct]
    return [bot for bot, c in claimed.items() if c.rest]


def conflict(claimed: Iterable[tuple[Any, Claims]]) -> tuple[str, Any, Any, str] | None:
    """The first pair that would take one conversation twice: ``(code, first,
    second, conversation)``. Codes: ``shared_conversation`` (both name it),
    ``shared_no_list`` (two legacy Bots with no list), ``shared_all`` (two take
    the rest, one by rules), ``shared_direct_messages`` (two take DMs)."""
    rest: tuple[Any, Claims] | None = None
    direct: tuple[Any, Claims] | None = None
    named: dict[str, Any] = {}
    for bot, c in claimed:
        if c.rest:
            if rest is not None:
                code = "shared_all" if c.rules or rest[1].rules else "shared_no_list"
                return code, rest[0], bot, ""
            rest = (bot, c)
        if c.direct:
            if direct is not None:
                return "shared_direct_messages", direct[0], bot, ""
            direct = (bot, c)
        for conversation in c.named:
            if conversation in named and named[conversation] is not bot:
                return "shared_conversation", named[conversation], bot, conversation
            named[conversation] = bot
    return None
