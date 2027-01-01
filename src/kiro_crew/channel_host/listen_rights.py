"""What a message may do once a Bot's Slack listening rules let it in.

One place for the rights of an entry read by its ``listen`` rules
(:mod:`kiro_crew.channel_host.listening`); ``channel_host.boot`` asks here:

* **Free text reply.** A plain message the rules delivered carries the reply mark
  (``replies_to``) because it was delivered: no sender list is asked again. The mark
  keeps what it means today: a plain message on a page the running server vouched
  for, text only, back into that conversation, with every check in
  ``reply_grant.allows``. A knock, a reaction or a button press carries none.
* **Trust.** None. The rules say what gets in, never who is trusted (RFC §5.2); a
  listed sender's Trust stays with the legacy sender list and its recorded decision,
  and this narrow default stands until that decision's maintainer rules on it.
* **Owner label.** None: it rides on Trust.
* **Bot turn limit.** Unchanged: no bot is listed, so every other bot counts.

A legacy entry (no ``listen``, or the switch off) keeps today's answer exactly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace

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
    return not ruled(bot)


def reply_admits(bot: BotSpec | None, legacy: Callable[[str], bool]) -> Callable[[str], bool]:
    """The senders whose plain message carries the reply mark: under rules, whoever the
    server delivered (it delivers only what the rules let in), else *legacy*."""
    if ruled(bot):
        return lambda user_id: bool(user_id) and user_id != "*"
    return legacy


def switched(spec: ServerSpec, on: bool) -> ServerSpec:
    """*spec* as a gateway with ``channel_servers.slack_listen_rules`` *on* runs it:
    each bot with valid rules read by them. Off, it stays as parsed: hearing nobody."""
    if not on or not any(b.listen_read is not None for b in spec.bots):
        return spec
    return replace(
        spec,
        bots=tuple(
            replace(b, listen=b.listen_read, listen_refused="") if b.listen_read else b
            for b in spec.bots
        ),
    )


def off_relay(spec: ServerSpec) -> ServerSpec:
    """*spec* as the relay path runs it: no bot read by rules. Such a bot keeps its
    stored lists, which hear nobody (``unsupported_filter``)."""
    if not any(ruled(b) for b in spec.bots):
        return spec
    for bot in spec.bots:
        if ruled(bot):
            logger.warning(
                "channel host: server %r bot %r hears nobody over the relay: " "unsupported_filter",
                spec.name,
                bot.name,
            )
    return replace(
        spec,
        bots=tuple(
            replace(b, listen=None, listen_refused="unsupported_filter") if ruled(b) else b
            for b in spec.bots
        ),
    )
