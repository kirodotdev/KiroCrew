"""Write a Bot's Slack entry in the listening rules form (``listen``).

:func:`store_listen_rules` is the one writer. It is a ``build`` for the Bots page's
config write (``dashboard.handlers.bot_channels._mutate_entry`` under
``update_config_locked``), so the owner gate, the entry's revision check and the
shared-connection check run on it as on any save. Its callers: the owner letting in
a blocked person or channel, and the rules editor.

From a legacy entry it writes exactly the rules that entry is read by now
(``listening.from_legacy``), so the Bot hears the same right after, and keeps the
Trust its lists gave frozen beside them (:mod:`kiro_crew.channel_host.listen_trust`).
The stored entry keeps the rules form's shape (``allow_senders: []`` and the
``listen:<bot>`` placeholder), so an older build hears nobody through it.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from kiro_crew.bot_channels import ChannelRequestError
from kiro_crew.channel_host import listen_trust, listening
from kiro_crew.channel_host.listening import ListenRules
from kiro_crew.channel_host.settings import parse_server
from kiro_crew.channel_host.slack_relay import relay_entry


def store_listen_rules(
    current: object,
    *,
    server: str,
    bot: str,
    switch_on: bool,
    relay: bool,
    shared: bool,
    rules: ListenRules | None = None,
    change: Callable[[ListenRules], ListenRules] | None = None,
) -> dict[str, Any]:
    """Entry *current* (server *server*) with bot *bot* stored in the rules form.

    *rules* replaces the rules the entry is read by now (None keeps them); *change*
    instead makes the new rules from those (letting in one person or channel), so
    the move and the change land in one write or not at all. Pure: it returns the new
    entry and changes nothing, so it runs inside the caller's locked config write
    (``update_config_locked``), as ``servers[server] = store_listen_rules(...)``. The kept
    Trust is pruned against *rules* (``listen_trust.prune``): never wider, and a person
    or channel taken off is not given it back later. *switch_on* is
    ``channel_servers.slack_listen_rules`` as the gateway runs it, *relay* whether the
    Slack transport is the Kiro relay, *shared* whether this entry runs on one app with
    other Bots' entries (``boot.config_shared``).

    Refuses with :class:`ChannelRequestError`, writing nothing: ``listen_off``,
    ``not_found``, ``invalid_entry``, ``unsupported_filter`` (not Slack), ``relay``,
    ``several_bots`` (an entry that holds more than one Bot: moving one would change
    what the others hear), ``invalid_listen`` (stored rules this build cannot read),
    ``no_senders`` (an old
    entry that hears nobody), ``listen_not_movable`` (a list the rules cannot name) and
    ``no_signing_key`` (Trust to keep, no key to keep it with)."""
    if not switch_on:
        raise ChannelRequestError("listen_off", "Slack listening rules are off")
    if not isinstance(current, dict) or not isinstance(current.get("bots"), dict):
        raise ChannelRequestError("not_found", "no such connection")
    if len(current["bots"]) > 1:
        raise ChannelRequestError(
            "several_bots", "this connection holds more than one Bot; edit it in config.json"
        )
    raw_bot = current["bots"].get(bot)
    spec = parse_server(server, current)
    found = [b for b in spec.bots if b.name == bot] if spec is not None else []
    if spec is None or not found or not isinstance(raw_bot, dict):
        raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
    if spec.channel_type != "slack":
        raise ChannelRequestError("unsupported_filter", "listening rules are for Slack only")
    if relay and relay_entry(spec):
        raise ChannelRequestError("relay", "listening rules do not run over the Kiro relay")
    parsed = found[0]
    if "listen" in raw_bot:
        if parsed.listen_read is None:
            raise ChannelRequestError(
                "invalid_listen", "the Bot's listening rules did not validate"
            )
        old, carry = parsed.listen_read, parsed.trust_carry
        if (
            carry is None
            and raw_bot.get(listen_trust.KEY) is not None
            and not listen_trust.can_sign()
        ):
            # A record this gateway cannot check now (no signing key): a write would
            # drop it for good, and restoring the key would not bring it back.
            raise ChannelRequestError(
                "no_signing_key", "the Trust this Bot keeps cannot be checked without its key"
            )
    else:
        if not parsed.allow_senders:
            raise ChannelRequestError("no_senders", "this connection hears nobody; nothing to keep")
        moved = listening.from_legacy(parsed.allow_senders, parsed.allow_conversations, shared)
        if moved is None:
            raise ChannelRequestError(
                "listen_not_movable", "these lists name an id listening rules cannot name"
            )
        old = moved
        carry = listen_trust.from_lists(parsed.allow_senders, parsed.allow_conversations, old)
    if rules is not None and change is not None:
        raise ValueError("pass rules or change, not both")
    new = change(old) if change is not None else old if rules is None else rules
    # A group DM an old list named stays heard as its channel while that channel is
    # still named (``ListenRules.listed_group_dms``), and never grows past the old.
    # The mark comes from the stored rules, never from *rules*: a writer that sends
    # rules without it (the page, a save of the rules read) keeps it, and only taking
    # the channel off clears it.
    # Rules from a non-empty old list keep every other group DM closed, with no
    # channel left too (``ListenRules.closed_group_dm``).
    named = {r.channel for r in new.channels}
    marks = old.listed_group_dms
    new = replace(new, listed_group_dms=None if marks is None else marks & named)
    kept = listen_trust.prune(carry, new) if carry is not None else None
    entry = copy.deepcopy(current)
    grant = entry["bots"][bot]
    grant["allow_senders"] = []
    grant["allow_conversations"] = [listening.placeholder(bot)]
    grant["listen"] = new.as_json()
    grant.pop(listen_trust.KEY, None)
    if kept is not None and not kept.empty():
        record = listen_trust.signed(server, bot, new, kept)
        if record is None:
            raise ChannelRequestError(
                "no_signing_key", "the Trust this Bot's lists give could not be kept"
            )
        grant[listen_trust.KEY] = record
    # Read back by the host's own parser: what was written is what it reads.
    check = parse_server(server, entry)
    back = [b for b in check.bots if b.name == bot] if check is not None else []
    if (
        not back
        or back[0].listen_read != new
        or (listen_trust.KEY in grant and back[0].trust_carry != kept)
    ):
        raise ChannelRequestError("invalid_listen", "the Bot's listening rules did not validate")
    return entry
