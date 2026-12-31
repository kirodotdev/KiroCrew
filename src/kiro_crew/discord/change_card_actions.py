"""Change cards in Discord: drawn for Discord, posted where the owner asked.

A change card the owner's own typed Discord message raised (``discord.change_card_turns``,
admitted by ``dashboard.handlers.guide_channel_origin``) is posted in that direct
message or allowed thread (:func:`post_for_turn`) with Apply, Decline and Undo buttons,
and redrawn on every change of the card, wherever it was answered. The buttons'
``custom_id`` is the card spec's action id (``kc_card_<op>_<card_id>``,
``dashboard.change_card_channel``), drawn through ``messaging.cards.render`` for
Discord. A press reaches :func:`handle_press` through
``DiscordDispatcher.on_interaction``, after its acknowledgement and its channel and
roster gates. Which message shows a card, the redraws and the press are
``dashboard.change_card_channel_posts``'s, which the Slack half shares; this module
draws the card for Discord and makes the Discord calls.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from typing import Any

from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_card_channel_posts as posts
from kiro_crew.dashboard import change_card_channel_press as channel_press
from kiro_crew.discord import change_card_turns

logger = logging.getLogger(__name__)

_CHANNEL = "discord"


def is_card_action(custom_id: str) -> bool:
    return isinstance(custom_id, str) and custom_id.startswith(change_card_channel.ACTION_PREFIX)


def audit_off_roster(itx: Any) -> None:
    """Record a change card press from someone off the roster. Nothing answers it."""
    if not is_card_action(str(getattr(itx, "custom_id", "") or "")):
        return
    channel_press.audit(
        channel_press.ChannelPresser(_CHANNEL, str(getattr(itx, "user_id", "") or ""), False),
        "denied",
        f"channel={getattr(itx, 'channel_id', '')}",
        "unauthorized user",
    )


def _session_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return str(effective_session_key(slot) or "")


async def _drawn(card: dict[str, Any]) -> change_card_channel.Drawn | None:
    """*card* drawn for Discord, or ``None`` when it cannot be shown.

    A card whose full text is over Discord's cap is drawn with a shorter reason, and
    one whose rows do not fit is drawn too long to press there.
    """
    from kiro_crew.messaging.cards import Platform

    links = await asyncio.to_thread(change_card_channel.links_for, card, channel=_CHANNEL)
    return change_card_channel.drawn(card, links, Platform.DISCORD)


class _DiscordHalf:
    """One Discord gateway's drawing and transport (``change_card_channel_posts.Half``)
    for a card a session's turn raised."""

    channel = _CHANNEL

    def __init__(self, dispatcher: Any, session_key: str) -> None:
        # Weak: a stopped gateway's dispatcher is not kept alive by a card it showed.
        self._dispatcher = weakref.ref(dispatcher)
        self._session_key = session_key

    async def outbound_permitted(self) -> bool:
        """Discord may be written, and the session has not disconnected its
        conversation (``delivery_is_muted``, as every reply checks).

        The pause lookup holds the session map's lock, which a worker's map write
        can hold, so it runs in a worker thread and only this card waits."""
        from kiro_crew.messaging.dispatch import delivery_is_muted
        from kiro_crew.messaging.identity import channel_outbound_permitted

        dispatcher = self._dispatcher()
        if dispatcher is None or not await channel_outbound_permitted(_CHANNEL):
            return False
        sessions = getattr(dispatcher, "sessions", None)
        return not await asyncio.to_thread(delivery_is_muted, sessions, self._session_key, _CHANNEL)

    async def draw(self, card: dict[str, Any]) -> change_card_channel.Drawn | None:
        return await _drawn(card)

    async def edit(self, where: str, message: str, drawn: change_card_channel.Drawn) -> bool:
        client = getattr(self._dispatcher(), "client", None)
        if client is None:
            return False
        out = drawn.rendered
        return bool(
            await client.edit_message(where, message, out.content, components=out.components)
        )


async def post_for_turn(state: Any, slot: Any, card: dict[str, Any]) -> bool:
    """Post *card* where the owner's message that runs *slot*'s session's turn was.

    False, and nothing posted, unless the owner's own typed Discord message opened that
    turn and still runs it with nothing steered in (``change_card_turns.owner_turn``).
    """
    session_key = _session_key(slot)
    turn = change_card_turns.owner_turn(session_key)
    dispatcher = turn.dispatcher() if turn is not None else None
    client = getattr(dispatcher, "client", None)
    if turn is None or client is None:
        return False

    async def send(drawn: change_card_channel.Drawn) -> Any:
        out = drawn.rendered
        return await client.send_message(turn.channel_id, out.content, components=out.components)

    return await posts.post(
        _DiscordHalf(dispatcher, session_key),
        state,
        card,
        caller=session_key,
        where=turn.channel_id,
        still_asked=lambda: change_card_turns.owner_turn(session_key) is turn,
        send=send,
    )


def _dashboard_state(dispatcher: Any) -> Any:
    state = getattr(getattr(dispatcher, "_session_resume", None), "dashboard_state", None)
    return state if state is not None else getattr(dispatcher, "dashboard_state", None)


async def handle_press(dispatcher: Any, itx: Any) -> None:
    """A press on a change card's button. Only the owner's press on a card shown here runs.

    Called after the press was acknowledged and passed the channel's governance and
    roster gates. Every answer is private to the presser.
    """
    client = dispatcher.client
    channel_id = str(getattr(itx, "channel_id", "") or "")
    user_id = str(getattr(itx, "user_id", "") or "")

    async def tell(text: str) -> None:
        try:
            await client.send_interaction_followup(
                itx.interaction_token, text, destination=channel_id
            )
        except Exception:
            logger.debug("change card press reply failed", exc_info=True)

    await posts.handle_press(
        _dashboard_state(dispatcher),
        channel_press.ChannelPresser(_CHANNEL, user_id, dispatcher._is_owner(user_id)),
        str(getattr(itx, "custom_id", "") or ""),
        where=channel_id,
        message=str(getattr(itx, "message_id", "") or ""),
        tell=tell,
    )
