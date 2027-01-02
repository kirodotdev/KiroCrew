"""What a message may do once a Bot's Slack listening rules let it in.

One place for the rights of an entry read by its ``listen`` rules
(:mod:`kiro_crew.channel_host.listening`); ``channel_host.boot`` asks here:

* **Free text reply.** A plain message the rules delivered carries the reply mark
  (``replies_to``) because it was delivered: no sender list is asked again. The mark
  keeps what it means today: a plain message on a page the running server vouched
  for, text only, back into that conversation, with every check in
  ``reply_grant.allows``. A knock, a reaction or a button press carries none.
* **Trust.** None for an entry that stores ``listen``. The rules say what gets in,
  never who is trusted (RFC §5.2); a listed sender's Trust stays with the legacy
  sender list and its recorded decision, and this narrow default stands until that
  decision's maintainer rules on it. A legacy entry read by the rules its lists say
  (``BotSpec.moved``) keeps its lists' Trust and never more: a named person's, and
  ``*``'s only in a conversation the list names, a group DM included, never in a DM
  (:func:`sender_admits`). Someone those rules newly let in gets none. Written in
  the rules form, the entry keeps that Trust frozen beside ``listen``
  (:mod:`kiro_crew.channel_host.listen_trust`), and never more.
* **Owner label.** It rides on Trust: the owner's verified message keeps the label
  where the kept Trust holds, and gets none elsewhere.
* **Bot turn limit.** Every bot the stored sender list does not name counts. A rules
  entry written from old lists stores none, so the bots its kept record names are
  not counted either, where that record still holds (:func:`named_bot`).

With the switch off every legacy entry keeps today's answer exactly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from kiro_crew.channel_host import listening
from kiro_crew.channel_host.settings import BotSpec, ServerSpec

logger = logging.getLogger(__name__)

#: The Developer switch these rules are read under, as the gateway started with it.
SWITCH = "channel_servers.slack_listen_rules"


def switch_on() -> bool:
    """Whether this gateway started with :data:`SWITCH` on (off outside a gateway)."""
    from kiro_crew.dashboard.dev_switches_at_start import started_on

    return started_on(SWITCH)


def ruled(bot: BotSpec | None) -> bool:
    """Whether *bot* is read by its listening rules now."""
    return bot is not None and bot.listen is not None


def trusts(bot: BotSpec | None) -> bool:
    """Whether a message to *bot* may be given Trust at all (legacy lists decide who)."""
    return not ruled(bot) or (bot is not None and (bot.moved or bot.trust_carry is not None))


def sender_admits(
    bot: BotSpec, named: frozenset[str], channel_type: str, data: Mapping[str, Any]
) -> Callable[[str], bool]:
    """Whether a sender id is one *named* (*bot*'s ``allow_senders``) admits for *data*'s
    conversation: by name, or ``*`` in a conversation *bot*'s list names, never a
    one-to-one DM (``BotSpec.lists_channel``). While the rules read a moved bot, a
    named person has Trust in any conversation but a DM only where the old lists heard
    it: no conversation list, or one that names it."""
    if bot.listen is not None and not bot.moved:
        # A rules entry: only the Trust it kept from the lists it was written from, and
        # only while it names a Bot, as the old lists' own index (``boot.index``): an
        # entry bound to a session key by hand keeps every turn untrusted.
        carry = bot.trust_carry
        if carry is None or not bot.crew_bot:
            return lambda user_id: False
        return carry.admits(bot.listen, data)
    conversation = str(data.get("conversation_id") or "")
    if (
        ruled(bot)
        and listening.place(data) != listening.DM
        and bot.allow_conversations
        and conversation not in bot.allow_conversations
    ):
        # A group DM the rules hear by speaker, or a mention Slack named no kind for:
        # the old list never heard it, so no Trust there.
        return lambda user_id: False
    # ``*`` in a conversation the list names, a group DM included, as the old lists
    # gave it (the recorded decision on ``*``); never in a one-to-one DM.
    everyone = "*" in named and bot.lists_channel(conversation, channel_type)
    return lambda user_id: user_id != "*" and (user_id in named or everyone)


def named_bot(bot: BotSpec, data: Mapping[str, Any]) -> bool:
    """Whether *data*'s poster is one the owner named by id, which the wildcard bot
    turn limit does not count: on *bot*'s stored sender list, or, for a rules entry
    written from old lists, on its kept record where that record still holds."""
    user = str(data.get("user_id") or "")
    if user in bot.allow_senders:
        return True
    carry = bot.trust_carry
    if not user or carry is None or bot.listen is None or user not in carry.people:
        return False
    return carry.admits(bot.listen, data)(user)


def reply_admits(bot: BotSpec | None, legacy: Callable[[str], bool]) -> Callable[[str], bool]:
    """The senders whose plain message carries the reply mark: under rules, whoever the
    server delivered (it delivers only what the rules let in), else *legacy*."""
    if ruled(bot):
        return lambda user_id: bool(user_id) and user_id != "*"
    return legacy


def switched(spec: ServerSpec, on: bool) -> ServerSpec:
    """*spec* as a gateway with ``channel_servers.slack_listen_rules`` *on* runs it:
    each bot with valid rules read by them, and each legacy Slack bot by the rules its
    lists say (:func:`listening.from_legacy`). Off, it stays as parsed: a rules entry
    hears nobody and a legacy one is read by its lists."""
    if not on:
        return spec
    # Two or more Bots in one entry (written by hand) each hear on their own by their
    # lists; moving one would change what the others hear, so none is moved.
    alone = len(spec.bots) == 1
    bots = tuple(_switched(b, spec, alone) for b in spec.bots)
    return spec if bots == spec.bots else replace(spec, bots=bots)


def _switched(bot: BotSpec, spec: ServerSpec, alone: bool) -> BotSpec:
    if bot.listen_read is not None:
        return replace(bot, listen=bot.listen_read, listen_refused="")
    if bot.listen_refused or spec.channel_type != "slack" or not alone or not enforces(spec):
        return bot
    # A legacy entry: read by the rules its lists say, the stored entry untouched.
    rules = listening.from_legacy(bot.allow_senders, bot.allow_conversations, spec.shared)
    if rules is None:
        return bot
    return replace(bot, listen=rules, listen_read=rules, moved=True)


def enforces(spec: ServerSpec) -> bool:
    """Whether *spec*'s server applies the rules it is handed (``CHANNEL_LISTEN``): the
    Python Slack launcher, ``-m kirocrew_channel_slack``, which also runs the Python
    server in place of the Rust build while rules are set. A command that starts another
    server (the Rust build itself, say) reads only the sender lists, so a legacy entry
    there keeps them and the gateway's own conversation filter."""
    command = spec.command
    return any(a == "-m" and b == "kirocrew_channel_slack" for a, b in zip(command, command[1:]))


def off_relay(spec: ServerSpec) -> ServerSpec:
    """*spec* as the relay path runs it: no bot read by rules. Such a bot keeps its
    stored lists, which hear nobody (``unsupported_filter``), or for a moved legacy
    entry are read as before."""
    if not any(ruled(b) for b in spec.bots):
        return spec
    for bot in spec.bots:
        # A moved legacy entry is not moved over the relay: it keeps its lists.
        if ruled(bot) and not bot.moved:
            logger.warning(
                "channel host: server %r bot %r hears nobody over the relay: " "unsupported_filter",
                spec.name,
                bot.name,
            )
    return replace(
        spec,
        bots=tuple(
            (
                (
                    replace(b, listen=None)
                    if b.moved
                    else replace(b, listen=None, listen_refused="unsupported_filter")
                )
                if ruled(b)
                else b
            )
            for b in spec.bots
        ),
    )
