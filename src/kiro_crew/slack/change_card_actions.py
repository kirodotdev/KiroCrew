"""Change cards in Slack: drawn for Slack, posted where the owner asked.

A change card the owner's own Slack message raised
(``dashboard.handlers.guide_channel_origin``), in a linked dashboard chat or on
Slack's own session (a DM, a thread no chat is linked to), is posted where that
message was (:func:`post_for_turn`) and redrawn on every change of the card,
wherever it was answered, while the session's Slack thread stays connected. A press
on its Apply, Decline or Undo button (``kc_card_<op>_r<revision>_<card_id>``,
``dashboard.change_card_channel``) reaches :func:`handle_press`. Which message shows
a card, the redraws and the press are ``dashboard.change_card_channel_posts``'s, which
the Discord half shares; this module draws the card for Slack and makes the Slack
calls.

Where the card is posted: in the thread the turn answers in, a linked DM thread's or
a channel thread's; a top-level channel message gets the card in its own thread, and
a DM's top level is the owner's own.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_card_channel_posts as posts
from kiro_crew.dashboard import change_card_channel_press as channel_press

logger = logging.getLogger(__name__)

_CHANNEL = "slack"


def is_card_action(action_id: str) -> bool:
    return isinstance(action_id, str) and action_id.startswith(change_card_channel.ACTION_PREFIX)


def _session_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return str(effective_session_key(slot) or "")


def _thread_of(opener: Any) -> str | None:
    """Where a card for *opener*'s turn is posted (see the module docstring)."""
    if opener.post_thread_ts or opener.dm:
        return opener.post_thread_ts
    return opener.reply_ts or None


class _SlackHalf:
    """Slack's drawing and transport (``change_card_channel_posts.Half``) for a card a
    session's turn raised."""

    channel = _CHANNEL

    def __init__(self, state: Any, session_key: str) -> None:
        self._state = state
        self._session_key = session_key

    async def outbound_permitted(self) -> bool:
        """Slack may be written, and the session has not disconnected its thread
        (``slack_mirror_is_paused``, as every mirrored reply checks).

        The pause lookup holds the session map's lock, which a worker's map write
        can hold, so it runs in a worker thread and only this card waits."""
        from kiro_crew.dashboard.chat_utils_slack_options import slack_mirror_is_paused
        from kiro_crew.slack.code_channels import surface

        if not await surface.outbound_permitted():
            return False
        return not await asyncio.to_thread(slack_mirror_is_paused, self._state, self._session_key)

    async def draw(self, card: dict[str, Any]) -> change_card_channel.Drawn | None:
        """*card* drawn for Slack, or ``None`` when it cannot be shown."""
        from kiro_crew.messaging.cards import Platform

        links = await asyncio.to_thread(change_card_channel.links_for, card)
        return change_card_channel.drawn(card, links, Platform.SLACK)

    async def edit(self, where: str, message: str, drawn: change_card_channel.Drawn) -> bool:
        from kiro_crew.slack.agent_sessions.fence import turn_muted
        from kiro_crew.slack.code_channels import surface

        slack = surface.slack()
        # The client drops an edit of a muted turn's message without a word.
        if slack is None or turn_muted(where, ts=message):
            return False
        blocks = drawn.rendered.blocks
        await slack.update_message(where, message, _fallback_text(blocks), blocks)
        return True


def _fallback_text(blocks: list[dict[str, Any]]) -> str:
    """The title section, as rendered: redacted and escaped like every block. A title
    drawn as written (``plain_text``) is escaped here, since this text is mrkdwn."""
    from kiro_crew.slack.format import escape_mrkdwn

    title = blocks[0]["text"]
    text = str(title["text"])
    return escape_mrkdwn(text) if title.get("type") == "plain_text" else text


async def post_for_turn(state: Any, slot: Any, card: dict[str, Any]) -> bool:
    """Post *card* in the thread of the owner's message that runs *slot*'s turn.

    False, and nothing posted, unless the owner's own typed Slack message opened the
    turn and still runs it, and nothing was steered into it (``permission_cards.card_turn``).
    """
    from kiro_crew.slack.code_channels import surface
    from kiro_crew.slack.permission_cards import card_turn

    session_key = _session_key(slot)
    opener = card_turn(session_key)
    slack = surface.slack()
    if opener is None or slack is None:
        return False
    thread_ts = _thread_of(opener)

    async def send(drawn: change_card_channel.Drawn) -> Any:
        blocks = drawn.rendered.blocks
        return await slack.post_blocks(
            opener.channel, blocks, _fallback_text(blocks), thread_ts=thread_ts
        )

    return await posts.post(
        _SlackHalf(state, session_key),
        state,
        card,
        caller=session_key,
        where=opener.channel,
        still_asked=lambda: card_turn(session_key) is opener,
        send=send,
    )


async def handle_press(orch: Any, payload: dict[str, Any]) -> bool:
    """A press on a change card's button. Only the owner's press on a card shown here runs."""
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    channel = str((payload.get("channel") or {}).get("id") or "")
    user = str((payload.get("user") or {}).get("id") or "")
    message = payload.get("message") or {}
    thread_ts = str(message.get("thread_ts") or "") or None
    action = (payload.get("actions") or [{}])[0] or {}
    slack = surface.slack()

    async def tell(text: str) -> None:
        if slack is None or not (channel and user):
            return
        try:
            await slack.post_ephemeral(channel, user, text, thread_ts=thread_ts)
        except Exception:
            logger.debug("change card press reply failed", exc_info=True)

    await posts.handle_press(
        handler.get_dashboard_state(),
        channel_press.ChannelPresser(_CHANNEL, user, handler.is_owner(user)),
        str(action.get("action_id") or ""),
        where=channel,
        message=str(message.get("ts") or ""),
        tell=tell,
        value=str(action.get("value") or ""),
    )
    return True
