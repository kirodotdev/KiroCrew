"""Which chats a running channel host delivers to: one answer for every host.

A gateway runs up to two channel hosts (``host.ChannelHost``), and each answers from
the specs its servers run now:

* the channel servers' host (``boot._servers``) answers by chat: a grant from the Bots
  page, or an entry bound to a session key by hand, which names no Bot, delivers to
  the session its bot names;
* Bot Messaging's host (``bot_messaging.running()``) answers by Bot: a Bot it serves
  takes the posts of its home channel in its own chat, the owner's with the owner's
  provenance (``bot_messaging_boot._deliver_home``), in the chat the Bot's binding
  names at that post (``bot_messaging.open_home_session``), while its spec keeps the
  chat read when the Bot was added. So every chat of a Bot whose slug that spec holds
  counts.

A server holds a bot in its spec before the bot's shim starts
(``ChannelHost.apply_server``, ``ChannelHost.add_bot``) and drops it only once the shim
is stopped or cancelled (``ChannelHost.stop_shims``, ``ChannelHost.remove_bot``), so a
bot an update is still adding counts before any grant is recorded. The writing style
rewrite reads only :func:`delivers_to` (``member_restyle._channel_served``).
"""

from __future__ import annotations

from typing import Any


def _channel_servers() -> tuple[Any, ...]:
    """The servers the channel servers' host runs, read now. Process memory only."""
    from kiro_crew.channel_host import boot

    servers = boot._servers
    return servers() if servers is not None else ()


def _bot_messaging_servers() -> tuple[Any, ...]:
    """The servers Bot Messaging's host runs, read now. Process memory only."""
    from kiro_crew.channel_host import bot_messaging

    # Set while Bot Messaging runs; its host lists its servers from construction on.
    host = getattr(bot_messaging.running(), "host", None)
    return tuple(host.servers) if host is not None else ()


def delivers_to(slot_key: str, bot: str) -> bool:
    """Whether a bot of a running channel host delivers to the chat *slot_key* of the
    Bot whose slug is *bot* now.

    Bot Messaging names its bot for a Bot with the Bot's slug (``bot_messaging.bots_of``,
    ``members.member_slug``), so that bot matches *bot*, whatever chat its spec names.
    A channel server's bot matches by chat, with both keys folded as delivery folds
    them: a bot's session key through ``slot_key_for`` (``deliver._resolve_slot``), then
    through the fold every chat key has (``_normalize_slot_key``), which
    ``rehydrate_slot_from_history_async`` applies to a key no open tab matches. So a
    spelling that delivery folds onto this chat, such as a typographic dash, is this
    chat. False while no host runs.
    """
    from kiro_crew.dashboard.resource_wakes import slot_key_for
    from kiro_crew.dashboard.state import _normalize_slot_key

    if any(
        served.name == bot for server in _bot_messaging_servers() for served in server.spec.bots
    ):
        return True
    chat = _normalize_slot_key(slot_key)
    return any(
        _normalize_slot_key(slot_key_for(served.session)) == chat
        for server in _channel_servers()
        for served in server.spec.bots
        if served.session
    )
