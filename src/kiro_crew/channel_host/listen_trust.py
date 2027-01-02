"""The Trust a legacy Slack entry's lists gave, kept frozen when the entry is written
in the rules form (``listen``).

A rules entry's rules give no Trust (RFC §5.2, ``listen_rights``). A legacy entry
read by the rules its lists say keeps its lists' Trust (``BotSpec.moved``). When such
an entry is written in the rules form (``bot_channels_listen.store_listen_rules``),
that Trust is stored beside ``listen`` as ``listen_trust``::

    {"v": 1, "people": [ids], "dm_people": [ids], "group_dms": [ids] | "all",
     "channels": [ids] | "all", "everyone": bool, "mac": hex}

* ``people``: the ids the old ``allow_senders`` named (``*`` left out).
* ``dm_people``: those of ``people`` the rules first written let DM this Bot (none
  for a shared connection's Bot that lists channels, which takes no DMs). Only they
  can have Trust in a DM, and only while they stay on the DM rule: someone let DM the
  Bot later, by name or by ``"everyone"``, gets no DM Trust, whatever ``people`` says.
* ``group_dms``: the group DMs where ``dm_people`` had Trust: ``"all"`` for an entry
  with no list (it heard every conversation), else the ids its list named. A group
  DM the old list did not name gives no Trust, though the rules hear it by speaker.
* ``channels``: where those people had Trust in a channel and the rules first written
  heard it: the old channel list as named there, or ``"all"`` for an entry with no
  list whose rules hear every channel (``*``). Named people with no list hear no
  channel, so theirs is empty: an ``all`` entry added later gives nothing.
* ``everyone``: ``*`` was in the old list; then everyone has Trust in ``channels``,
  which is then a list (``*`` with no list gave Trust nowhere).

What it gives (:meth:`TrustCarry.admits`), never more than the lists did:

* In a DM: a person in ``dm_people`` the rules let DM the Bot. In a group DM, the
  same, only in ``group_dms``. ``*`` never.
* In a channel: a channel in ``channels`` the rules still name by its id (for
  ``"all"``: the rules' ``all`` entry covers it), to a person in ``people``, or anyone
  when ``everyone``. A channel added later, or named only through ``all``, gives none.

Frozen: only :func:`prune` changes a record, and only to a narrower one. A write that
changes the rules prunes it against them (a person in ``dm_people`` taken off the
DM rule leaves both lists, a channel taken off leaves ``channels``), so adding one
back later gives back nothing. A person only ever heard through a channel (a shared connection's Bot
that lists channels, which takes no DMs) keeps Trust only in ``channels`` and loses it
with them. ``mac`` binds the record to its server entry, its bot and the exact rules
it was written with, under a key the gateway holds (``token_signing.key``): a missing,
malformed or hand-edited record, or one beside rules changed by hand, gives no Trust.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from kiro_crew.channel_host import listening
from kiro_crew.channel_host.listening import ListenRules

logger = logging.getLogger(__name__)

#: The ``bots`` entry key the record is stored under, beside ``listen``.
KEY = "listen_trust"
VERSION = 1
#: A label of its own, so no other signature made with the key reads as one of these.
_LABEL = b"kirocrew/slack-listen-trust/v1"
_FIELDS = frozenset({"v", "people", "dm_people", "group_dms", "channels", "everyone", "mac"})


@dataclass(frozen=True)
class TrustCarry:
    people: frozenset[str]
    #: The people who may have Trust in a DM: a subset of :attr:`people`.
    dm_people: frozenset[str]
    #: Channel ids, or None for ``"all"``.
    channels: frozenset[str] | None
    everyone: bool
    #: The group DMs where :attr:`dm_people` may have Trust, or None for ``"all"``.
    group_dms: frozenset[str] | None

    def empty(self) -> bool:
        """Whether it gives Trust to nobody anywhere."""
        return not self.people and not (self.everyone and self.channels)

    def admits(self, rules: ListenRules, data: Mapping[str, Any]) -> Callable[[str], bool]:
        """The senders this record gives Trust to for *data*, under the *rules* the entry
        is read by now."""
        where = listening.place(data)
        conversation = str(data.get("conversation_id") or "")
        if where == listening.GROUP_DM and conversation in (rules.listed_group_dms or ()):
            # Heard as the channel its old list named it as: Trust as in that channel,
            # ``*``'s included, as the old list gave it.
            where = listening.CHANNEL
        if where == listening.GROUP_DM and not (
            self.group_dms is None or conversation in self.group_dms
        ):
            return lambda user: False
        if where in (listening.DM, listening.GROUP_DM):
            return lambda user: user in self.dm_people and rules.dm_allows(user)
        if self.channels is None:
            rule = rules.rule_for(conversation)
            covered = where == listening.CHANNEL and rule is not None and rule.channel == "all"
        else:
            covered = conversation in self.channels and any(
                r.channel == conversation for r in rules.channels
            )
        if not covered:
            return lambda user: False
        return lambda user: bool(user) and user != "*" and (self.everyone or user in self.people)

    def as_json(self) -> dict[str, Any]:
        channels: Any = "all" if self.channels is None else sorted(self.channels)
        groups: Any = "all" if self.group_dms is None else sorted(self.group_dms)
        return {
            "v": VERSION,
            "people": sorted(self.people),
            "dm_people": sorted(self.dm_people),
            "group_dms": groups,
            "channels": channels,
            "everyone": self.everyone,
        }


def from_lists(
    senders: tuple[str, ...], conversations: tuple[str, ...], rules: ListenRules
) -> TrustCarry:
    """The Trust a legacy entry's lists give (``boot.admits`` on a moved entry), kept
    to what *rules*, the rules first written from them, let in."""
    people = frozenset(s for s in senders if s != "*")
    dm_people = frozenset(p for p in people if rules.dm_allows(p))
    named = {r.channel for r in rules.channels}
    if not conversations:
        # No list: a named person had Trust wherever heard, ``*`` nowhere. Only an
        # ``all`` entry hears channels here.
        everywhere: frozenset[str] | None = None if "all" in named else frozenset()
        return TrustCarry(people, dm_people, everywhere, False, None)
    listed = frozenset(c for c in conversations if c in named)
    # A group DM shares its first letter with a private channel: every id the list
    # named may be one, and none it did not name is.
    groups = frozenset(c for c in conversations if not c.startswith("D"))
    return TrustCarry(people, dm_people, listed, "*" in senders, groups)


def prune(carry: TrustCarry, new: ListenRules) -> TrustCarry:
    """*carry* after the rules change to *new*: never wider. A person in ``dm_people``
    whom *new* does not let DM the Bot leaves both lists; a channel *new* does not
    name leaves ``channels``."""
    gone = frozenset(p for p in carry.dm_people if not new.dm_allows(p))
    people, dm_people = carry.people - gone, carry.dm_people - gone
    if carry.channels is None:
        keep_all = any(r.channel == "all" for r in new.channels)
        return TrustCarry(
            people, dm_people, None if keep_all else frozenset(), carry.everyone, carry.group_dms
        )
    named = {r.channel for r in new.channels}
    channels = frozenset(c for c in carry.channels if c in named)
    # A listed group DM taken off the rules takes its Trust with it, as a channel does.
    groups = None if carry.group_dms is None else carry.group_dms & frozenset(named)
    return TrustCarry(people, dm_people, channels, carry.everyone, groups)


def _key() -> bytes | None:
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        secret = get_persisted_secret()
    except Exception:  # noqa: BLE001 - no key means no Trust
        logger.debug("listen trust: no persisted signing key", exc_info=True)
        return None
    return hmac.new(secret, _LABEL, hashlib.sha256).digest()


def can_sign() -> bool:
    """Whether this gateway holds its persisted signing key, so a record can be read
    and written."""
    return _key() is not None


def _mac(key: bytes, server: str, bot: str, rules: ListenRules, carry: TrustCarry) -> str:
    said = json.dumps(
        [server, bot, rules.as_json(), carry.as_json()], sort_keys=True, separators=(",", ":")
    )
    return hmac.new(key, said.encode(), hashlib.sha256).hexdigest()


def signed(server: str, bot: str, rules: ListenRules, carry: TrustCarry) -> dict[str, Any] | None:
    """The stored record, or None when the gateway holds no persisted key."""
    key = _key()
    if key is None:
        return None
    return {**carry.as_json(), "mac": _mac(key, server, bot, rules, carry)}


def read(raw: object, server: str, bot: str, rules: ListenRules) -> TrustCarry | None:
    """The record stored beside *rules*, or None (no Trust) for one that is missing,
    malformed, signed for another entry, bot or rules, or not signed with this key."""
    if raw is None:
        return None
    carry = _shape(raw)
    key = _key() if carry is not None else None
    if carry is None or key is None:
        logger.warning("channel host: server %r bot %r: listen_trust unreadable", server, bot)
        return None
    assert isinstance(raw, dict)
    mac = raw["mac"]
    if not hmac.compare_digest(_mac(key, server, bot, rules, carry).encode(), mac.encode()):
        logger.warning("channel host: server %r bot %r: listen_trust not signed", server, bot)
        return None
    return carry


def _shape(raw: object) -> TrustCarry | None:
    if not isinstance(raw, dict) or set(raw) != _FIELDS or raw["v"] != VERSION:
        return None
    people, dm_people = raw["people"], raw["dm_people"]
    channels, everyone, mac = raw["channels"], raw["everyone"], raw["mac"]
    found = raw["group_dms"]
    if found == "all":
        groups: frozenset[str] | None = None
    elif isinstance(found, list) and all(isinstance(g, str) and g for g in found):
        groups = frozenset(found)
    else:
        return None
    if not isinstance(mac, str) or not mac.isascii() or not isinstance(everyone, bool):
        return None
    for ids in (people, dm_people):
        if not isinstance(ids, list) or not all(isinstance(p, str) and p for p in ids):
            return None
    if not set(dm_people) <= set(people):
        return None
    if channels == "all":
        if everyone:
            return None
        return TrustCarry(frozenset(people), frozenset(dm_people), None, False, groups)
    if not isinstance(channels, list) or not all(isinstance(c, str) and c for c in channels):
        return None
    return TrustCarry(
        frozenset(people), frozenset(dm_people), frozenset(channels), everyone, groups
    )
